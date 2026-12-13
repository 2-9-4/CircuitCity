"""Trusted cheap-first routing. No model selects permissions, retry or acceptance."""
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
import asyncio
from uuid import UUID

from circuitcity.agents.runner import Runner
from circuitcity.agents.pi_runner import PiRunner
from circuitcity.agents.sessions import SessionStore
from circuitcity.contracts.approval import CheckSet
from circuitcity.contracts.artifacts import ArtifactSet
from circuitcity.contracts.base import load_record
from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.contracts.routing import (ExecutionRecipe, Mode, Qualification, RouteChoice,
                                           RoutePlan, RoutePolicy, TaskFamily)
from circuitcity.contracts.tasks import Budget, RetryPolicy, TaskResult, TaskSpec, ToolGrant
from circuitcity.contracts.sessions import SessionScope
from circuitcity.providers.ollama import DIGEST, local_model
from circuitcity.workflow.scheduler import Scheduler

# Only explicit quality failures can escalate. Infrastructure, permissions, timeout,
# unknown accounting, stale input, cancellation and approvals stop instead.
QUALITY_FAILURES = frozenset({"INVALID_PAYLOAD", "INCOMPLETE_GENERATION",
                             "PI_GENERATION_TRUNCATED", "MISSING_SUBMISSION"})
RANK = {"T0": 0, "T1": 1, "T2": 2, "T3": 3}


class RoutingError(Exception):
    pass


@dataclass(frozen=True)
class Registration:
    recipe: ExecutionRecipe
    runner: Runner
    qualification: Qualification | None = None

    def __post_init__(self) -> None:
        if self.runner.profile != self.recipe.profile:
            raise ValueError("Runner identity differs from recipe")


@dataclass(frozen=True)
class RouteOutcome:
    status: str
    result: TaskResult | None
    cache_hit: bool = False


def _allowed_profile(p: ExecutionProfile) -> bool:
    if p.engine == "deterministic":
        return p.backend == "none" and p.network == "offline"
    return (p.engine in ("direct", "pi") and p.backend == "ollama_local"
            and p.auth == "none" and p.billing == "local_compute"
            and p.network == "loopback" and p.model is not None and local_model(p.model)
            and p.model_revision is not None and bool(DIGEST.fullmatch(p.model_revision))
            and p.backend_version is not None)


def _fits(budgets: Iterable[Budget], cap: Budget) -> bool:
    values = tuple(budgets)
    if sum(b.wall_seconds for b in values) > cap.wall_seconds:
        return False
    if sum(b.tool_calls for b in values) > cap.tool_calls:
        return False
    for attr in ("input_tokens", "output_tokens"):
        total = sum(getattr(b, attr) or 0 for b in values)
        maximum = getattr(cap, attr)
        if total and (maximum is None or total > maximum):
            return False
    return all(b.max_cost_usd_micros == 0 and (b.context_tokens is None or
               (cap.context_tokens is not None and b.context_tokens <= cap.context_tokens))
               for b in values)


class Router:
    def __init__(self, scheduler: Scheduler, registrations: Iterable[Registration]) -> None:
        self.scheduler = scheduler
        self.registrations: dict[str, Registration] = {}
        for item in registrations:
            key = item.recipe.digest()
            if key in self.registrations:
                raise ValueError("Duplicate execution recipe")
            self.registrations[key] = item

    def plan(self, request: TaskSpec, policy: RoutePolicy = RoutePolicy(), *,
             mode: Mode = "ephemeral", override: UUID | None = None) -> RoutePlan:
        """Request is a host-authored semantic task and TOTAL resource/grant ceiling.

        Its capabilities are semantic requirements; recipes add transport-specific
        capabilities. Direct and Pi variants can narrow the tool grant, never expand it.
        """
        if request.allow_paid or request.allow_native_account or request.budget.max_cost_usd_micros:
            raise RoutingError("ROUTE_NONLOCAL_DISABLED")
        if request.preferred_profile_id is not None:
            if override is not None and request.preferred_profile_id != override:
                raise RoutingError("ROUTE_OVERRIDE_CONFLICT")
            override = request.preferred_profile_id
        if not any(c.mandatory for c in request.checks):
            raise RoutingError("ROUTE_INDEPENDENT_CHECK_REQUIRED")
        family = TaskFamily.for_task(request)
        eligible: list[tuple[tuple[int, Fraction, str], Registration]] = []
        for reg in self.registrations.values():
            recipe = reg.recipe
            p = recipe.profile
            if (reg.runner.profile != p or recipe.family != family or recipe.mode != mode or not _allowed_profile(p)
                    or recipe.read_paths != request.grant.read_files
                    or recipe.write_paths != request.grant.scratch_write_files
                    or not set(recipe.tools).issubset(request.grant.tools)
                    or not set(request.required_capabilities).issubset(recipe.capabilities)
                    or not _fits((recipe.budget,), request.budget)
                    or (override is not None and p.profile_id != override)
                    or (policy.allowed_profile_ids is not None and p.profile_id not in policy.allowed_profile_ids)
                    or (request.preferred_tier == "T0") != (p.tier == "T0")
                    or RANK[p.tier] < RANK[request.preferred_tier]
                    or (not policy.allow_tier_escalation and p.tier != request.preferred_tier)):
                continue
            if p.engine == "deterministic":
                # Trusted registered classical algorithms do not need model qualification.
                rank = (0, Fraction(0), recipe.digest())
            else:
                q = reg.qualification
                if q is None or not policy.qualifies(recipe, q):
                    continue
                elapsed = q.evidence.total("elapsed_ms")
                assert elapsed is not None
                # Local-first: no API billing. Measure total elapsed per correct result,
                # including failed cases; use tier as primary policy, cost within tier.
                rank = (RANK[p.tier], Fraction(elapsed, q.evidence.correct), recipe.digest())
            eligible.append((rank, reg))
        choices: list[RouteChoice] = []
        profiles: set[UUID] = set()
        limit = 1 if override is not None or mode == "resumed" or request.preferred_tier == "T0" else min(
            policy.max_attempts, request.retry.max_attempts)
        for _, reg in sorted(eligible, key=lambda pair: pair[0]):
            recipe = reg.recipe
            p = recipe.profile
            if p.profile_id in profiles or not _fits(
                    [c.recipe.budget for c in choices] + [recipe.budget], request.budget):
                continue
            if len(choices) >= limit:
                break
            grant = ToolGrant(task_id=request.task_id, tools=recipe.tools,
                read_files=recipe.read_paths, scratch_write_files=recipe.write_paths, network=request.grant.network)
            task = request.model_copy(update={"grant": grant, "preferred_profile_id": p.profile_id,
                "preferred_tier": p.tier, "required_capabilities": recipe.capabilities,
                "budget": recipe.budget, "retry": RetryPolicy(max_attempts=len(choices)+1)})
            # Revalidate complete TaskSpec and enforce network/auth/context capability gates.
            try:
                task = TaskSpec.model_validate(task.model_dump(mode="python"))
                task.check_profile(p)
            except ValueError:
                continue
            profiles.add(p.profile_id)
            choices.append(RouteChoice(recipe=recipe, task=task,
                qualification_digest=reg.qualification.digest() if reg.qualification else None))
        if not choices:
            raise RoutingError("NO_QUALIFIED_ROUTE")
        return RoutePlan(request=request, policy=policy, mode=mode, choices=tuple(choices), override=override)

    def _verify_plan(self, plan: RoutePlan) -> None:
        # Recompute from current trusted registrations. A forged or outdated plan
        # cannot smuggle a different profile, budget, permission or qualification.
        if self.plan(plan.request, plan.policy, mode=plan.mode, override=plan.override) != plan:
            raise RoutingError("ROUTE_PLAN_CHANGED")

    def register(self, plan: RoutePlan) -> None:
        self._verify_plan(plan)
        with self.scheduler._tx() as c:
            tid = str(plan.request.task_id)
            row = c.execute("SELECT plan FROM routing_plans WHERE task_id=?", (tid,)).fetchone()
            if row is not None:
                if row["plan"] != plan.canonical_bytes():
                    raise RoutingError("ROUTE_CACHE_KEY_CONFLICT")
                return
            # Do not adopt an unrelated existing task, even if its initial spec matches.
            if c.execute("SELECT 1 FROM workflow_tasks WHERE id=?", (tid,)).fetchone():
                raise RoutingError("ROUTE_TASK_ALREADY_EXISTS")
            self.scheduler._enqueue(c, plan.choices[0].task, None, False)
            c.execute("INSERT INTO routing_plans(task_id,plan,position,cache_key) VALUES(?,?,0,?)",
                      (tid, plan.canonical_bytes(), plan.cache_key()))

    def load(self, task_id: UUID) -> RoutePlan:
        with self.scheduler._tx() as c:
            row = c.execute("SELECT plan FROM routing_plans WHERE task_id=?", (str(task_id),)).fetchone()
            if row is None:
                raise RoutingError("ROUTE_NOT_REGISTERED")
            return load_record(RoutePlan, row["plan"])

    def cached(self, plan: RoutePlan) -> TaskResult | None:
        """Explicit lookup, never a cloned result or automatic approval.

        Resumed calls depend on opaque history and must not use this cache.
        Human-approval tasks are not reused across logical task identities.
        """
        self._verify_plan(plan)
        if plan.mode != "ephemeral" or plan.request.risk == "high":
            return None
        with self.scheduler._tx() as c:
            rows = c.execute("""SELECT t.* FROM routing_plans r JOIN workflow_tasks t ON t.id=r.task_id
                WHERE r.cache_key=? AND t.status='succeeded' AND t.approval_required=0
                ORDER BY t.rowid DESC""", (plan.cache_key(),))
            for row in rows:
                if (self.scheduler._current(c, plan.request.inputs)
                        and self.scheduler._deps_ready(c, row["id"])
                        and self.scheduler._current(c, load_record(ArtifactSet, row["accepted_artifacts"]))):
                    return load_record(TaskResult, row["accepted_result"])
        return None

    def _advance(self, plan: RoutePlan) -> tuple[str, int]:
        with self.scheduler._tx() as c:
            tid = str(plan.request.task_id)
            routing = c.execute("SELECT * FROM routing_plans WHERE task_id=?", (tid,)).fetchone()
            row = self.scheduler._task(c, tid)
            pos = int(routing["position"])
            if row["spec"] != plan.choices[pos].task.canonical_bytes():
                raise RoutingError("ROUTE_TASK_REVISED")
            status = str(row["status"])
            if status != "failed" or pos+1 >= len(plan.choices):
                return status, pos
            if (not self.scheduler._current(c, plan.request.inputs)
                    or not self.scheduler._deps_ready(c, tid)):
                return "stale", pos
            attempt = c.execute("""SELECT * FROM workflow_attempts WHERE task_id=?
                AND generation=? ORDER BY ordinal DESC LIMIT 1""",
                (tid, row["generation"])).fetchone()
            if (attempt is None or attempt["ordinal"] != pos+1 or row["attempt_count"] != pos+1
                    or attempt["spec"] != row["spec"] or attempt["result"] is None):
                return status, pos
            result = load_record(TaskResult, attempt["result"])
            if result.provenance.profile != plan.choices[pos].recipe.profile:
                return status, pos
            try:
                result.validate_for(plan.choices[pos].task)
            except ValueError:
                return status, pos
            quality = (attempt["status"] == "failed" and result.failure_code in QUALITY_FAILURES)
            repair = attempt["status"] == "rejected"
            if repair and attempt["checks"] is not None:
                checks = load_record(CheckSet, attempt["checks"]).checks
                quality = (row["repair_count"] < plan.request.retry.repair_attempts
                           and any(ch.status == "violations" for ch in checks)
                           and all(ch.status in ("passed", "violations") for ch in checks))
            if not quality:
                return status, pos
            new = plan.choices[pos+1].task
            # Same logical task; keep generation, attempt count and all original
            # dependency/approval gates. No revise() (which resets attempt counts).
            c.execute("UPDATE workflow_tasks SET spec=?,active_attempt=NULL,repair_count=repair_count+? WHERE id=?",
                      (new.canonical_bytes(), int(repair), tid))
            c.execute("UPDATE routing_plans SET position=? WHERE task_id=?", (pos+1, tid))
            self.scheduler._state(c, tid, "queued", "qualified route escalation after quality failure")
            return "queued", pos+1

    async def execute(self, plan: RoutePlan, cancel: asyncio.Event | None = None) -> RouteOutcome:
        if plan.mode != "ephemeral":
            raise RoutingError("RESUMED_ROUTE_REQUIRES_SESSION_STORE")
        if cancel is not None and cancel.is_set():
            return RouteOutcome("cancelled", None)
        self.register(plan)
        last: TaskResult | None = None
        while True:
            if cancel is not None and cancel.is_set():
                # No automatic escalation on cancellation. The scheduler remains
                # authoritative; do not cancel an unrelated worker's active claim.
                return RouteOutcome("cancelled", last)
            status, pos = self._advance(plan)
            if status == "succeeded":
                return RouteOutcome(status, self.scheduler.accepted(plan.request.task_id), last is None)
            if status != "queued":
                return RouteOutcome(status, last)
            claim = self.scheduler.claim(task_id=plan.request.task_id, route_digest=plan.digest())
            if claim is None:
                return RouteOutcome(self.scheduler.status(plan.request.task_id), last)
            # A competing host may have advanced the plan between status and claim.
            # Dispatch using the exact claimed spec rather than a stale position.
            pos = next((i for i, c in enumerate(plan.choices) if c.task == claim.spec), -1)
            if pos < 0:
                raise RoutingError("ROUTE_CLAIM_CHANGED")
            choice = plan.choices[pos]
            reg = self.registrations[choice.recipe.digest()]
            if reg.runner.profile != choice.recipe.profile:
                raise RoutingError("ROUTE_RUNNER_CHANGED")
            last = await reg.runner.run(claim, cancel)
            if last.provenance.profile != choice.recipe.profile:
                # Never let an unregistered substitution reach scheduler acceptance.
                self.scheduler.cancel(claim.spec.task_id)
                raise RoutingError("ROUTE_RESULT_PROFILE_MISMATCH")
            if pos:
                last = last.model_copy(update={"provenance": last.provenance.model_copy(update={
                    "escalation_reason": "qualified route escalation after quality failure"})})
            status = self.scheduler.complete(last)
            if status != "failed":
                return RouteOutcome(status, last)


    async def execute_session(self, plan: RoutePlan, store: SessionStore, identity: UUID,
                              generation: int, cancel: asyncio.Event | None = None) -> RouteOutcome:
        """An explicitly selected persistent session uses a single qualified recipe.

        No automatic fallback, transcript migration or cross-task cache reuse.
        SessionStore alone owns checkpoint commit and independent acceptance.
        """
        if plan.mode != "resumed" or len(plan.choices) != 1:
            raise RoutingError("ROUTE_SESSION_MODE_REQUIRED")
        choice = plan.choices[0]
        reg = self.registrations.get(choice.recipe.digest())
        if reg is None or not isinstance(reg.runner, PiRunner):
            raise RoutingError("ROUTE_SESSION_RUNNER_REQUIRED")
        state = store.inspect(identity)
        actual = SessionScope.for_task(choice.task, reg.runner.profile,
            role=state.scope.role, workstream=state.scope.workstream)
        if state.generation != generation or state.scope != actual:
            raise RoutingError("ROUTE_SESSION_IDENTITY_CHANGED")
        self.register(plan)
        if cancel is not None and cancel.is_set():
            return RouteOutcome("cancelled", None)
        claim = self.scheduler.claim(task_id=plan.request.task_id, route_digest=plan.digest())
        if claim is None:
            return RouteOutcome(self.scheduler.status(plan.request.task_id), None)
        turn = await store.run(identity, generation, reg.runner, claim, cancel)
        return RouteOutcome(turn.status, turn.result)
