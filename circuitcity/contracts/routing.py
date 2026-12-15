"""Versioned execution recipes and independently scored qualification evidence."""
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from circuitcity.contracts.base import Digest, PositiveCount, Record, RelativePath, Text, sha256
from circuitcity.contracts.profiles import Capability, ExecutionProfile
from circuitcity.contracts.tasks import Budget, CheckSpec, TaskSpec, Usage

Mode = Literal["ephemeral", "resumed"]
Purpose = Literal["fixture", "task_family"]


class TaskFamily(Record):
    operation: Text
    operation_version: Text
    payload_schema: Text
    payload_schema_version: PositiveCount
    checks: tuple[CheckSpec, ...]
    risk: Literal["low", "medium", "high"]

    @classmethod
    def for_task(cls, task: TaskSpec) -> "TaskFamily":
        return cls(operation=task.operation, operation_version=task.operation_version,
                   payload_schema=task.payload_schema, payload_schema_version=task.payload_schema_version,
                   checks=task.checks, risk=task.risk)


class ExecutionRecipe(Record):
    """Trusted registration binds implementation, prompt, schemas and runtime configuration.

    contract_digest is computed by the registering application, not by the model.
    Changing any instruction, checker, tool implementation/schema, runtime or
    hardware measurement class requires a new registration and qualification.
    """
    family: TaskFamily
    profile: ExecutionProfile
    contract_digest: Digest
    mode: Mode = "ephemeral"
    budget: Budget
    tools: tuple[Text, ...] = ()
    read_paths: tuple[RelativePath, ...]
    write_paths: tuple[RelativePath, ...]
    capabilities: tuple[Capability, ...] = ()

    @model_validator(mode="after")
    def coherent(self) -> "ExecutionRecipe":
        p = self.profile
        for values in (self.tools, self.read_paths, self.write_paths, self.capabilities):
            if len(set(values)) != len(values):
                raise ValueError("Duplicate recipe entry")
        if p.engine == "deterministic":
            if self.tools or self.mode != "ephemeral" or self.capabilities or self.budget.tool_calls:
                raise ValueError("T0 must not invoke model tools")
        else:
            b = self.budget
            if (not b.input_tokens or not b.output_tokens or not b.context_tokens
                    or b.context_tokens <= b.output_tokens
                    or p.capabilities.context_tokens is None
                    or b.context_tokens > p.capabilities.context_tokens):
                raise ValueError("Explicit model context and token budgets required")
            if p.engine == "direct":
                if (p.tier != "T1" or self.tools or b.tool_calls or self.mode != "ephemeral"
                        or "structured_output" not in self.capabilities
                        or b.input_tokens + b.output_tokens > b.context_tokens):
                    raise ValueError("Direct recipe must be bounded structured inference")
            if p.engine == "pi" and (p.tier not in ("T2", "T3")
                    or "submit_result_v1" not in self.tools or not b.tool_calls
                    or "tool_calling" not in self.capabilities):
                raise ValueError("Pi recipe requires its typed submission tools")
        if any(not p.capabilities.supports(c) for c in self.capabilities):
            raise ValueError("Recipe capability not supported by profile")
        return self


class Trial(Record):
    case_id: Text
    correct: bool
    status: Literal["succeeded", "failed", "blocked", "cancelled", "stale", "awaiting_human"]
    usage: Usage | None = None
    phase: Literal["cold", "warm", "unknown"] = "unknown"
    expected_found: bool | None = None

    @model_validator(mode="after")
    def accepted_correctness(self) -> "Trial":
        if self.correct and self.status != "succeeded":
            raise ValueError("Correct trial must pass independent acceptance")
        return self


class BenchmarkEvidence(Record):
    recipe_digest: Digest
    suite_digest: Digest
    report_digest: Digest
    purpose: Purpose
    expected_cases: tuple[Text, ...]
    trials: tuple[Trial, ...]
    first_attempt_only: bool = True
    implementation_current: bool = True

    @model_validator(mode="after")
    def identities(self) -> "BenchmarkEvidence":
        expected = set(self.expected_cases)
        seen = {t.case_id for t in self.trials}
        if (not expected or len(expected) != len(self.expected_cases)
                or len(seen) != len(self.trials) or not seen.issubset(expected)):
            raise ValueError("Invalid benchmark case identities")
        return self

    @property
    def complete(self) -> bool:
        return len(self.expected_cases) == len(self.trials)

    @property
    def correct(self) -> int:
        return sum(t.correct for t in self.trials)

    @property
    def false_acceptances(self) -> int:
        # Count EVERY incorrect scheduler acceptance, including missed/negative facts.
        return sum(t.status == "succeeded" and not t.correct for t in self.trials)

    def total(self, field: str) -> int | None:
        total = 0
        for trial in self.trials:
            value: object = getattr(trial.usage, field) if trial.usage is not None else None
            if type(value) is not int:
                return None
            total += value
        return total


class Qualification(Record):
    evidence: BenchmarkEvidence
    reviewer_id: Text
    rationale: Text


class RoutePolicy(Record):
    """Conservative defaults for first task-family screens, not statistical guarantees."""
    purpose: Purpose = "task_family"
    min_cases: PositiveCount = 10
    min_accuracy_bps: Annotated[int, Field(strict=True, ge=1, le=10000)] = 9000
    max_attempts: Annotated[int, Field(strict=True, ge=1, le=4)] = 2
    allow_tier_escalation: bool = True
    max_latency_ms_per_correct: PositiveCount | None = None
    allowed_profile_ids: tuple[UUID, ...] | None = None

    def qualifies(self, recipe: ExecutionRecipe, qualification: Qualification) -> bool:
        e = qualification.evidence
        if (e.recipe_digest != recipe.digest() or e.purpose != self.purpose or not e.complete
                or not e.first_attempt_only or not e.implementation_current
                or len(e.trials) < self.min_cases or not e.correct or e.false_acceptances
                or e.correct * 10000 < self.min_accuracy_bps * len(e.trials)):
            return False
        # A completed benchmark with failed or missing telemetry is not a reliable cost estimate.
        if e.total("elapsed_ms") is None or e.total("cost_usd_micros") is None:
            return False
        if recipe.profile.engine != "deterministic" and (
                e.total("input_tokens") is None or e.total("output_tokens") is None
                or e.total("tool_calls") is None):
            return False
        if e.total("cost_usd_micros") != 0:
            return False
        for t in e.trials:
            u = t.usage
            b = recipe.budget
            if u is None or any(v is not None and limit is not None and v > limit for v, limit in (
                    (u.input_tokens, b.input_tokens), (u.output_tokens, b.output_tokens),
                    (u.tool_calls, b.tool_calls), (u.elapsed_ms, b.wall_seconds * 1000))):
                return False
        # For extraction suites with positive/negative labels, do not let one class hide the other.
        for label in (True, False):
            group = [t for t in e.trials if t.expected_found is label]
            if group and sum(t.correct for t in group) * 10000 < self.min_accuracy_bps * len(group):
                return False
        elapsed = e.total("elapsed_ms")
        return (self.max_latency_ms_per_correct is None or
                (elapsed is not None and elapsed <= self.max_latency_ms_per_correct * e.correct))


class RouteChoice(Record):
    recipe: ExecutionRecipe
    qualification_digest: Digest | None = None
    task: TaskSpec


class RoutePlan(Record):
    request: TaskSpec
    policy: RoutePolicy
    mode: Mode
    choices: Annotated[tuple[RouteChoice, ...], Field(min_length=1, max_length=4)]
    override: UUID | None = None

    def cache_key(self) -> str:
        """Content identity for explicitly looking up an existing accepted task.

        Task UUID is not semantic content. Do not clone a result to a different
        task; callers may explicitly depend on the original accepted task instead.
        """
        data = self.model_dump(mode="json")
        for task in (data["request"], *(c["task"] for c in data["choices"])):
            del task["task_id"]
            del task["grant"]["task_id"]
        return sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False, allow_nan=False).encode())
