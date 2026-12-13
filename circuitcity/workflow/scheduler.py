"""SQLite scheduler: short serialized state transitions, isolated attempt directories."""
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import time
from uuid import UUID, uuid4

from circuitcity.contracts.approval import Approval, CheckResult, CheckSet
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import load_record, sha256
from circuitcity.contracts.routing import RoutePlan
from circuitcity.contracts.tasks import Proposal, TaskResult, TaskSpec, ToolCall
from circuitcity.storage.db import migrate

PayloadValidator = Callable[[bytes], None]
Checker = Callable[[TaskSpec, TaskResult, Mapping[UUID, bytes], ArtifactSet], CheckResult]


@dataclass(frozen=True)
class Claim:
    spec: TaskSpec
    attempt_id: UUID
    directory: Path
    deadline: float


class Scheduler:
    """Only the trusted host gets this object; runners get Claim, not database access."""

    def __init__(self, db: Path, work: Path, *,
                 validators: Mapping[tuple[str, int], PayloadValidator] | None = None,
                 checkers: Mapping[tuple[str, str], Checker] | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.db = db.resolve()
        self.work = work.resolve()
        self.work.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.validators = dict(validators or {})
        self.checkers = dict(checkers or {})
        self.clock = clock
        migrate(self.db, "project")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _task(self, c: sqlite3.Connection, id: str) -> sqlite3.Row:
        row = c.execute("SELECT * FROM workflow_tasks WHERE id=?", (id,)).fetchone()
        if not isinstance(row, sqlite3.Row):
            raise ValueError(f"Unknown task {id}")
        return row

    def _event(self, c: sqlite3.Connection, id: str, status: str, detail: str) -> None:
        c.execute("INSERT INTO workflow_events(task_id,generation,time,status,detail) VALUES(?,?,?,?,?)",
                  (id, self._task(c, id)["generation"], self.clock(), status, detail))

    def _state(self, c: sqlite3.Connection, id: str, status: str, detail: str) -> None:
        c.execute("UPDATE workflow_tasks SET status=? WHERE id=?", (status, id))
        self._event(c, id, status, detail)

    def status(self, task_id: UUID) -> str:
        with self._tx() as c:
            return str(self._task(c, str(task_id))["status"])

    def events(self, task_id: UUID) -> tuple[tuple[str, str], ...]:
        with self._tx() as c:
            return tuple((r["status"], r["detail"]) for r in c.execute(
                "SELECT status,detail FROM workflow_events WHERE task_id=? ORDER BY seq",
                (str(task_id),)))

    def _spec(self, row: sqlite3.Row) -> TaskSpec:
        return load_record(TaskSpec, row["spec"])

    def _current(self, c: sqlite3.Connection, refs: ArtifactSet) -> bool:
        for ref in refs.artifacts:
            row = c.execute("SELECT digest FROM workflow_current WHERE id=?",
                            (str(ref.artifact_id),)).fetchone()
            if row is None or row["digest"] != ref.sha256:
                return False
        return True

    def _deps_ready(self, c: sqlite3.Connection, id: str) -> bool:
        return c.execute("""SELECT 1 FROM workflow_dependencies d
            JOIN workflow_tasks t ON t.id=d.prerequisite_id
            WHERE d.task_id=? AND t.status!='succeeded' LIMIT 1""", (id,)).fetchone() is None

    def _read(self, c: sqlite3.Connection, ref: ArtifactRef) -> tuple[Artifact, bytes]:
        row = c.execute("SELECT record,data FROM workflow_artifacts WHERE id=? AND digest=?",
                        (str(ref.artifact_id), ref.sha256)).fetchone()
        if row is None:
            raise ValueError("Unknown artifact revision")
        artifact = load_record(Artifact, row["record"])
        data = bytes(row["data"])
        if artifact.ref != ref or not artifact.matches(data):
            raise ValueError("Artifact storage integrity failure")
        return artifact, data

    def read_artifact(self, ref: ArtifactRef) -> bytes:
        with self._tx() as c:
            return self._read(c, ref)[1]

    def _store(self, c: sqlite3.Connection, artifact: Artifact, data: bytes) -> None:
        if not artifact.matches(data):
            raise ValueError("Artifact bytes do not match declared revision")
        key = (str(artifact.ref.artifact_id), artifact.ref.sha256)
        existing = c.execute("SELECT record,data FROM workflow_artifacts WHERE id=? AND digest=?",
                             key).fetchone()
        if existing is not None:
            if existing["record"] != artifact.canonical_bytes() or existing["data"] != data:
                raise ValueError("Artifact metadata or bytes conflict for immutable revision")
        else:
            c.execute("INSERT INTO workflow_artifacts VALUES(?,?,?,?)",
                      (*key, artifact.canonical_bytes(), data))

    def _invalidate(self, c: sqlite3.Connection, roots: set[str], reason: str) -> set[str]:
        visited: set[str] = set()
        todo = sorted(roots)
        while todo:
            id = todo.pop()
            if id in visited:
                continue
            visited.add(id)
            row = self._task(c, id)
            if row["accepted_result"]:
                accepted = load_record(TaskResult, row["accepted_result"])
                for artifact in accepted.artifacts:
                    ref = artifact.ref
                    c.execute("DELETE FROM workflow_current WHERE id=? AND digest=?",
                              (str(ref.artifact_id), ref.sha256))
                    for other in c.execute("SELECT id,spec FROM workflow_tasks"):
                        if ref in self._spec(other).inputs.artifacts:
                            todo.append(other["id"])
            active = row["active_attempt"]
            if active:
                c.execute("UPDATE workflow_attempts SET status='stale' WHERE id=?", (active,))
            c.execute("""UPDATE workflow_tasks SET active_attempt=NULL, accepted_result=NULL,
                accepted_artifacts=NULL WHERE id=?""", (id,))
            if row["status"] != "stale":
                self._state(c, id, "stale", reason)
            c.execute("""UPDATE workflow_iterations SET status='stale' WHERE id IN
                (SELECT group_id FROM workflow_round_tasks WHERE task_id=?)""", (id,))
            todo.extend(r[0] for r in c.execute(
                "SELECT task_id FROM workflow_dependencies WHERE prerequisite_id=? UNION "
                "SELECT id FROM workflow_tasks WHERE parent_id=?", (id, id)))
        return visited

    def publish(self, artifact: Artifact, data: bytes, *, expected: ArtifactRef | None = None) -> set[str]:
        """Trusted external edit/import: CAS current pointer and invalidate affected descendants."""
        with self._tx() as c:
            id = str(artifact.ref.artifact_id)
            old = c.execute("SELECT digest FROM workflow_current WHERE id=?", (id,)).fetchone()
            if old is not None and old["digest"] == artifact.ref.sha256:
                self._store(c, artifact, data)
                return set()
            if (old is None and expected is not None) or (old is not None and
                    (expected is None or expected.artifact_id != artifact.ref.artifact_id
                     or expected.sha256 != old["digest"])):
                raise ValueError("Current artifact compare-and-swap failed")
            self._store(c, artifact, data)
            c.execute("INSERT INTO workflow_current VALUES(?,?) ON CONFLICT(id) DO UPDATE SET digest=excluded.digest",
                      (id, artifact.ref.sha256))
            roots: set[str] = set()
            for row in c.execute("SELECT * FROM workflow_tasks"):
                refs = list(self._spec(row).inputs.artifacts)
                if row["accepted_artifacts"]:
                    refs.extend(load_record(ArtifactSet, row["accepted_artifacts"]).artifacts)
                if row["active_attempt"]:
                    a = c.execute("SELECT candidate FROM workflow_attempts WHERE id=?",
                                  (row["active_attempt"],)).fetchone()
                    if a and a["candidate"]:
                        refs.extend(load_record(ArtifactSet, a["candidate"]).artifacts)
                if any(str(r.artifact_id) == id and r.sha256 != artifact.ref.sha256 for r in refs):
                    roots.add(row["id"])
            return self._invalidate(c, roots, "artifact revision changed")

    def enqueue(self, spec: TaskSpec, *, parent: UUID | None = None,
                approval_required: bool = False) -> UUID:
        """Idempotent exact registration; prerequisite tasks must already exist."""
        with self._tx() as c:
            return self._enqueue(c, spec, parent, approval_required)

    def _enqueue(self, c: sqlite3.Connection, spec: TaskSpec, parent: UUID | None,
                 approval_required: bool) -> UUID:
        id = str(spec.task_id)
        existing = c.execute("SELECT * FROM workflow_tasks WHERE id=?", (id,)).fetchone()
        bound = c.execute("SELECT value FROM project_meta WHERE key='workflow_project_id'").fetchone()
        if bound is None:
            c.execute("INSERT INTO project_meta VALUES('workflow_project_id',?)", (str(spec.project_id),))
        elif bound[0] != str(spec.project_id):
            raise ValueError("Scheduler database belongs to another project")
        required = approval_required or spec.risk == "high"
        parent_id = str(parent) if parent else None
        if existing:
            if (existing["spec"] != spec.canonical_bytes() or existing["parent_id"] != parent_id
                    or bool(existing["approval_required"]) != required):
                raise ValueError("Task ID already registered with different definition")
            return spec.task_id
        depth = 1
        if parent_id:
            p = self._task(c, parent_id)
            if p["project_id"] != str(spec.project_id):
                raise ValueError("Cross-project parent")
            depth = int(p["depth"]) + 1
        if depth > 2:
            raise ValueError("Maximum task nesting depth is two")
        for dep in spec.prerequisites:
            if self._task(c, str(dep))["project_id"] != str(spec.project_id):
                raise ValueError("Cross-project dependency")
        c.execute("""INSERT INTO workflow_tasks(id,project_id,spec,status,parent_id,depth,approval_required)
            VALUES(?,?,?,?,?,?,?)""", (id, str(spec.project_id), spec.canonical_bytes(),
            "queued", parent_id, depth, int(required)))
        c.executemany("INSERT INTO workflow_dependencies VALUES(?,?)",
                      ((id, str(dep)) for dep in spec.prerequisites))
        self._event(c, id, "queued", "registered")
        return spec.task_id

    def revise(self, spec: TaskSpec) -> None:
        """Explicit rebase of stale/blocked/failed/cancelled work; never auto-reset budgets."""
        id = str(spec.task_id)
        with self._tx() as c:
            row = self._task(c, id)
            old = self._spec(row)
            if row["status"] not in ("stale", "blocked", "failed", "cancelled"):
                raise ValueError("Task is not eligible for explicit revision")
            if c.execute("SELECT 1 FROM routing_plans WHERE task_id=?", (id,)).fetchone():
                raise ValueError("Routed tasks require a new logical task and route plan")
            if spec.project_id != old.project_id or spec.prerequisites != old.prerequisites:
                raise ValueError("Revision must preserve project and dependency identities")
            if not self._current(c, spec.inputs):
                raise ValueError("Revision inputs are not current")
            # Preserve original approval requirement; high risk can only add a gate.
            c.execute("""UPDATE workflow_tasks SET spec=?,generation=generation+1,
                attempt_count=0,repair_count=0,active_attempt=NULL,accepted_result=NULL,
                accepted_artifacts=NULL,approval_required=? WHERE id=?""",
                (spec.canonical_bytes(), int(bool(row["approval_required"]) or spec.risk == "high"), id))
            self._state(c, id, "queued", "explicit revision")

    def _retry(self, c: sqlite3.Connection, row: sqlite3.Row, reason: str,
               *, repair: bool = False) -> str:
        spec = self._spec(row)
        allowed = row["attempt_count"] < spec.retry.max_attempts
        if repair:
            allowed = allowed and row["repair_count"] < spec.retry.repair_attempts
            if allowed:
                c.execute("UPDATE workflow_tasks SET repair_count=repair_count+1 WHERE id=?", (row["id"],))
        status = "queued" if allowed else "failed"
        c.execute("UPDATE workflow_tasks SET active_attempt=NULL WHERE id=?", (row["id"],))
        self._state(c, row["id"], status, reason)
        return status

    def _expire(self, c: sqlite3.Connection) -> int:
        expired = c.execute("""SELECT t.* FROM workflow_tasks t JOIN workflow_attempts a
            ON a.id=t.active_attempt WHERE t.status='running' AND a.deadline<=?""",
            (self.clock(),)).fetchall()
        for row in expired:
            c.execute("UPDATE workflow_attempts SET status='expired' WHERE id=?", (row["active_attempt"],))
            self._retry(c, row, "attempt lease expired")
        return len(expired)

    def recover(self) -> int:
        with self._tx() as c:
            return self._expire(c)

    def claim(self, *, task_id: UUID | None = None, route_digest: str | None = None) -> Claim | None:
        with self._tx() as c:
            self._expire(c)
            if route_digest is not None:
                if task_id is None:
                    raise ValueError("Routed claim requires explicit task identity")
                route = c.execute("SELECT plan FROM routing_plans WHERE task_id=?", (str(task_id),)).fetchone()
                if route is None or sha256(route["plan"]) != route_digest:
                    raise ValueError("Routed claim requires exact registered plan")
                rows = c.execute("SELECT * FROM workflow_tasks WHERE status='queued' AND id=?",
                                 (str(task_id),)).fetchall()
            else:
                sql = """SELECT t.* FROM workflow_tasks t WHERE t.status='queued'
                    AND NOT EXISTS (SELECT 1 FROM routing_plans r WHERE r.task_id=t.id)"""
                if task_id is None:
                    rows = c.execute(sql+" ORDER BY t.rowid").fetchall()
                else:
                    rows = c.execute(sql+" AND t.id=?", (str(task_id),)).fetchall()
            for row in rows:
                spec = self._spec(row)
                id = row["id"]
                if not self._deps_ready(c, id):
                    continue
                group = c.execute("""SELECT g.status FROM workflow_round_tasks r
                    JOIN workflow_iterations g ON r.group_id=g.id WHERE r.task_id=?""",
                    (id,)).fetchone()
                if group is not None and group["status"] != "running":
                    continue
                if not self._current(c, spec.inputs):
                    self._invalidate(c, {id}, "input revisions unavailable or stale")
                    continue
                # Paid/native account execution stays disabled until real adapters enforce caps.
                if spec.allow_paid or spec.allow_native_account:
                    self._state(c, id, "blocked", "paid/account execution not enabled by scheduler")
                    continue
                if row["attempt_count"] >= spec.retry.max_attempts:
                    self._state(c, id, "failed", "attempt cap exhausted")
                    continue
                aid = uuid4()
                directory = self.work / str(aid)
                directory.mkdir(mode=0o700)
                paths: set[str] = set()
                for ref in spec.inputs.artifacts:
                    artifact, data = self._read(c, ref)
                    if artifact.path is not None and artifact.path in spec.grant.read_files:
                        if artifact.path in paths:
                            raise ValueError("Multiple inputs map to one path")
                        path = directory / artifact.path
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(data)
                        path.chmod(0o400)
                        paths.add(artifact.path)
                if paths != set(spec.grant.read_files):
                    raise ValueError("Read grant is not backed by input revisions")
                for path_name in spec.grant.scratch_write_files:
                    (directory / path_name).parent.mkdir(parents=True, exist_ok=True)
                now = self.clock()
                deadline = now + spec.budget.wall_seconds
                ordinal = row["attempt_count"] + 1
                c.execute("""INSERT INTO workflow_attempts(id,task_id,generation,ordinal,spec,
                    started,deadline,status) VALUES(?,?,?,?,?,?,?,?)""",
                    (str(aid), id, row["generation"], ordinal, spec.canonical_bytes(), now, deadline, "running"))
                c.execute("UPDATE workflow_tasks SET active_attempt=?,attempt_count=? WHERE id=?",
                          (str(aid), ordinal, id))
                self._state(c, id, "running", "attempt claimed")
                return Claim(spec, aid, directory, deadline)
            return None

    def validate_claim(self, claim: Claim) -> None:
        """Check current authoritative attempt identity, revision and lease."""
        with self._tx() as c:
            row = self._active(c, claim.spec.task_id, claim.attempt_id, "running")
            attempt = c.execute("SELECT * FROM workflow_attempts WHERE id=?",
                                (str(claim.attempt_id),)).fetchone()
            if (attempt is None or attempt["status"] != "running"
                    or attempt["deadline"] <= self.clock() or attempt["deadline"] != claim.deadline
                    or attempt["spec"] != claim.spec.canonical_bytes()
                    or self._spec(row) != claim.spec
                    or claim.directory != self.work / str(claim.attempt_id)
                    or not self._current(c, claim.spec.inputs)
                    or not self._deps_ready(c, str(claim.spec.task_id))):
                raise ValueError("Claim is stale or invalid")

    def _active(self, c: sqlite3.Connection, task_id: UUID, aid: UUID, status: str) -> sqlite3.Row:
        row = self._task(c, str(task_id))
        if row["status"] != status or row["active_attempt"] != str(aid):
            raise ValueError("Attempt is no longer active")
        return row

    def _output(self, directory: Path, artifact: Artifact) -> bytes:
        if artifact.path is None:
            raise ValueError("Output artifact must have a granted scratch path")
        path = directory / artifact.path
        if any(p.is_symlink() for p in (path, *path.parents) if p != self.work.parent):
            raise ValueError("Symlinked scratch output")
        if not path.is_file() or not path.resolve().is_relative_to(directory):
            raise ValueError("Missing or escaped scratch output")
        data = path.read_bytes()
        if not artifact.matches(data):
            raise ValueError("Scratch output digest mismatch")
        return data

    def _candidate(self, c: sqlite3.Connection, spec: TaskSpec, result: TaskResult,
                   directory: Path) -> tuple[ArtifactSet, dict[UUID, bytes]]:
        refs = list(spec.inputs.artifacts)
        data = {ref.artifact_id: self._read(c, ref)[1] for ref in refs}
        for a in result.artifacts:
            if a.ref.artifact_id in data:
                raise ValueError("Proposal cannot overwrite input artifact identity")
            blob = self._output(directory, a)
            old = c.execute("SELECT digest FROM workflow_current WHERE id=?",
                            (str(a.ref.artifact_id),)).fetchone()
            if old is not None:
                raise ValueError("Output identity already published; use a new artifact UUID")
            self._store(c, a, blob)
            refs.append(a.ref)
            data[a.ref.artifact_id] = blob
        return ArtifactSet(artifacts=tuple(refs)), data

    def _accept(self, c: sqlite3.Connection, row: sqlite3.Row, result: TaskResult,
                candidate: ArtifactSet, checks: CheckSet) -> None:
        spec = self._spec(row)
        if not self._current(c, spec.inputs) or not self._deps_ready(c, row["id"]):
            raise ValueError("Inputs/dependencies changed before acceptance")
        actual = {x.check_id: x for x in checks.checks}
        for check in spec.checks:
            found = actual.get(check.check_id)
            if (found is None or found.implementation_version != check.implementation_version
                    or found.inputs.fingerprint() != candidate.fingerprint()
                    or (check.mandatory and found.status != "passed")
                    or any(f.blocking for f in found.findings)):
                raise ValueError("Acceptance check missing, stale or failing")
        if any(f.blocking for f in result.findings):
            raise ValueError("Blocking proposal finding")
        for a in result.artifacts:
            if c.execute("SELECT 1 FROM workflow_current WHERE id=?", (str(a.ref.artifact_id),)).fetchone():
                raise ValueError("Output identity already published")
        for a in result.artifacts:
            # INSERT, not overwrite: a concurrent accepted producer cannot be clobbered.
            c.execute("INSERT INTO workflow_current VALUES(?,?)",
                      (str(a.ref.artifact_id), a.ref.sha256))
        c.execute("UPDATE workflow_attempts SET status='accepted' WHERE id=?", (row["active_attempt"],))
        c.execute("""UPDATE workflow_tasks SET accepted_result=?,accepted_artifacts=?,active_attempt=NULL
            WHERE id=?""", (result.canonical_bytes(), candidate.canonical_bytes(), row["id"]))
        self._state(c, row["id"], "succeeded", "independent gates accepted")

    def _broker_calls(self, c: sqlite3.Connection, aid: str) -> tuple[ToolCall, ...]:
        return tuple(ToolCall(tool=r["tool"], call_id=UUID(r["call_id"]),
                              status=r["status"], elapsed_ms=r["elapsed_ms"])
                     for r in c.execute("SELECT * FROM tool_audit WHERE attempt_id=? AND charged=1 ORDER BY seq", (aid,)))

    def _verify_broker(self, c: sqlite3.Connection, spec: TaskSpec, result: TaskResult, aid: str) -> None:
        session = c.execute("SELECT * FROM tool_sessions WHERE attempt_id=?", (aid,)).fetchone()
        if session is None:
            if spec.grant.tools and result.status == "proposed":
                raise ValueError("Tool-enabled task requires a broker session")
            if result.provenance.tool_calls or (result.provenance.usage.tool_calls or 0):
                raise ValueError("Reported tool use without broker session")
            return
        calls = self._broker_calls(c, aid)
        if result.provenance.tool_calls != calls or result.provenance.usage.tool_calls != len(calls):
            raise ValueError("Result does not match authoritative tool audit")
        if result.status == "proposed" and "submit_result_v1" in spec.grant.tools:
            if session["submission"] is None or result.proposal is None:
                raise ValueError("Missing broker submission")
            if load_record(Proposal, session["submission"]) != result.proposal:
                raise ValueError("Result differs from staged submission")
        if result.status == "proposed":
            for artifact in result.artifacts:
                stored = c.execute("SELECT record FROM tool_outputs WHERE attempt_id=? AND artifact_id=?",
                                   (aid, str(artifact.ref.artifact_id))).fetchone()
                if stored is None or stored["record"] != artifact.canonical_bytes():
                    raise ValueError("Result artifact was not staged by broker")

    def complete(self, result: TaskResult) -> str:
        """Validate result and bytes, run trusted checkers, persist or retry atomically."""
        with self._tx() as c:
            prior = c.execute("SELECT * FROM workflow_attempts WHERE id=?",
                              (str(result.provenance.attempt_id),)).fetchone()
            if prior is not None and prior["result"] == result.canonical_bytes():
                current = self._task(c, str(result.task_id))
                if prior["status"] == "accepted" and current["accepted_result"] == prior["result"]:
                    return "succeeded"
                if prior["status"] == "awaiting_human" and current["active_attempt"] == prior["id"]:
                    return "awaiting_human"
            row = self._active(c, result.task_id, result.provenance.attempt_id, "running")
            aid = row["active_attempt"]
            attempt = c.execute("SELECT * FROM workflow_attempts WHERE id=?", (aid,)).fetchone()
            spec = self._spec(row)
            if self.clock() >= attempt["deadline"]:
                c.execute("UPDATE workflow_attempts SET status='expired' WHERE id=?", (aid,))
                return self._retry(c, row, "late completion discarded")
            if not self._current(c, spec.inputs) or not self._deps_ready(c, row["id"]):
                self._invalidate(c, {row["id"]}, "stale completion discarded")
                return "stale"
            try:
                result.validate_for(spec)
                route = c.execute("SELECT plan,position FROM routing_plans WHERE task_id=?",
                                  (str(result.task_id),)).fetchone()
                if route is not None:
                    choice = load_record(RoutePlan, route["plan"]).choices[route["position"]]
                    if choice.task != spec or choice.recipe.profile != result.provenance.profile:
                        raise ValueError("Routed result does not match exact selected profile")
                self._verify_broker(c, spec, result, aid)
                if result.provenance.profile.billing not in ("none", "local_compute"):
                    raise ValueError("Nonlocal billing is disabled")
                if result.status == "proposed" and result.provenance.profile.tier != "T0":
                    usage = result.provenance.usage
                    if ((spec.budget.input_tokens is not None and usage.input_tokens is None)
                            or (spec.budget.output_tokens is not None and usage.output_tokens is None)
                            or (spec.budget.tool_calls and usage.tool_calls is None)):
                        raise ValueError("Required budget telemetry unavailable")
                c.execute("UPDATE workflow_attempts SET result=? WHERE id=?", (result.canonical_bytes(), aid))
                if result.status != "proposed":
                    c.execute("UPDATE workflow_attempts SET status=? WHERE id=?", (result.status, aid))
                    if result.status == "failed":
                        return self._retry(c, row, "runner failed")
                    c.execute("UPDATE workflow_tasks SET active_attempt=NULL WHERE id=?", (row["id"],))
                    self._state(c, row["id"], result.status, "runner returned terminal status")
                    return result.status
                assert result.proposal is not None
                candidate, data = self._candidate(c, spec, result, self.work / aid)
                validator = self.validators.get((spec.payload_schema, spec.payload_schema_version))
                if validator is None:
                    raise ValueError("No registered payload validator")
                validator(data[result.proposal.payload.artifact_id])
                checks: list[CheckResult] = []
                for check in spec.checks:
                    checker = self.checkers.get((check.check_id, check.implementation_version))
                    if checker is None:
                        raise ValueError("No registered independent checker")
                    rec = checker(spec, result, data, candidate)
                    if (rec.check_id != check.check_id or rec.implementation_version != check.implementation_version
                            or rec.inputs.fingerprint() != candidate.fingerprint()):
                        raise ValueError("Independent checker returned wrong identity or inputs")
                    checks.append(rec)
                checkset = CheckSet(checks=tuple(checks))
                c.execute("UPDATE workflow_attempts SET checks=?,candidate=? WHERE id=?",
                          (checkset.canonical_bytes(), candidate.canonical_bytes(), aid))
                if (any(f.blocking for f in result.findings)
                        or any((check.mandatory and rec.status != "passed")
                               or any(f.blocking for f in rec.findings)
                               for check, rec in zip(spec.checks, checks))):
                    raise ValueError("Independent acceptance gate failed")
                if self.clock() >= attempt["deadline"]:
                    raise ValueError("Attempt/check deadline exceeded")
                if row["approval_required"]:
                    c.execute("UPDATE workflow_attempts SET status='awaiting_human' WHERE id=?", (aid,))
                    self._state(c, row["id"], "awaiting_human", "verified proposal awaits approval")
                    return "awaiting_human"
                c.execute("SAVEPOINT acceptance")
                try:
                    self._accept(c, row, result, candidate, checkset)
                except BaseException:
                    c.execute("ROLLBACK TO acceptance")
                    raise
                finally:
                    c.execute("RELEASE acceptance")
                return "succeeded"
            except Exception:
                # No runner transcript/exception text goes into the durable audit log.
                c.execute("UPDATE workflow_attempts SET status='rejected' WHERE id=?", (aid,))
                return self._retry(c, row, "proposal validation or gate rejected", repair=True)

    def approve(self, task_id: UUID, attempt_id: UUID, *, reviewer_id: str,
                decision: str, rationale: str) -> Approval:
        """Trusted human-facing host call; never exposed as an agent tool."""
        with self._tx() as c:
            row = self._active(c, task_id, attempt_id, "awaiting_human")
            a = c.execute("SELECT * FROM workflow_attempts WHERE id=?", (str(attempt_id),)).fetchone()
            spec = self._spec(row)
            result = load_record(TaskResult, a["result"])
            candidate = load_record(ArtifactSet, a["candidate"])
            checks = load_record(CheckSet, a["checks"])
            if not self._current(c, spec.inputs) or not self._deps_ready(c, row["id"]):
                raise ValueError("Approval target is stale")
            approval = Approval.model_validate(dict(
                approval_id=uuid4(), project_id=spec.project_id, task_id=task_id,
                task_digest=spec.digest(), result_digest=result.digest(),
                artifact_fingerprint=candidate.fingerprint(), check_fingerprint=checks.fingerprint(),
                reviewer_id=reviewer_id, decided_at=datetime.fromtimestamp(self.clock(), timezone.utc),
                decision=decision, rationale=rationale))
            c.execute("UPDATE workflow_attempts SET approval=? WHERE id=?",
                      (approval.canonical_bytes(), str(attempt_id)))
            if approval.decision == "approved":
                self._accept(c, row, result, candidate, checks)
            else:
                c.execute("UPDATE workflow_attempts SET status='human_rejected' WHERE id=?", (str(attempt_id),))
                c.execute("UPDATE workflow_tasks SET active_attempt=NULL WHERE id=?", (row["id"],))
                self._state(c, row["id"], "blocked", "human rejected proposal")
            return approval

    def cancel(self, task_id: UUID) -> None:
        with self._tx() as c:
            row = self._task(c, str(task_id))
            if row["status"] in ("succeeded", "failed", "stale", "cancelled"):
                raise ValueError("Task is already terminal")
            if row["active_attempt"]:
                c.execute("UPDATE workflow_attempts SET status='cancelled' WHERE id=?", (row["active_attempt"],))
            c.execute("UPDATE workflow_tasks SET active_attempt=NULL WHERE id=?", (row["id"],))
            self._state(c, row["id"], "cancelled", "cancelled by host")
            children = {r[0] for r in c.execute("SELECT id FROM workflow_tasks WHERE parent_id=?", (row["id"],))}
            self._invalidate(c, children, "parent cancelled")

    def attempt_checks(self, attempt_id: UUID) -> CheckSet | None:
        """Trusted host diagnostic: check records even when a proposal was rejected."""
        with self._tx() as c:
            row = c.execute("SELECT checks FROM workflow_attempts WHERE id=?",
                            (str(attempt_id),)).fetchone()
            if row is None:
                raise ValueError("Unknown attempt")
            return load_record(CheckSet, row["checks"]) if row["checks"] else None

    def accepted(self, task_id: UUID) -> TaskResult:
        with self._tx() as c:
            row = self._task(c, str(task_id))
            if row["status"] != "succeeded":
                raise ValueError("Task has no current accepted result")
            return load_record(TaskResult, row["accepted_result"])

    def start_iteration(self, group_id: UUID, max_rounds: int) -> None:
        """SCCs are explicit bounded iterative groups, not cyclic task dependencies."""
        if type(max_rounds) is not int or max_rounds < 2:
            raise ValueError("Iteration cap must be at least two")
        with self._tx() as c:
            row = c.execute("SELECT max_rounds FROM workflow_iterations WHERE id=?", (str(group_id),)).fetchone()
            if row is not None:
                if row[0] != max_rounds:
                    raise ValueError("Iteration group already has another cap")
                return
            c.execute("INSERT INTO workflow_iterations(id,max_rounds,status) VALUES(?,?,'running')",
                      (str(group_id), max_rounds))

    def enqueue_round(self, group_id: UUID, specs: tuple[TaskSpec, ...]) -> int:
        """Atomically reserve one bounded round and register its topologically ordered tasks."""
        if not specs or len({spec.task_id for spec in specs}) != len(specs):
            raise ValueError("Round requires distinct task identities")
        with self._tx() as c:
            g = c.execute("SELECT * FROM workflow_iterations WHERE id=?", (str(group_id),)).fetchone()
            if g is None or g["status"] != "running" or g["rounds"] >= g["max_rounds"]:
                raise ValueError("Iteration group not running or cap exhausted")
            ordinal = int(g["rounds"]) + 1
            task_ids = json.dumps([str(spec.task_id) for spec in specs])
            pending = c.execute("SELECT * FROM workflow_rounds WHERE group_id=? AND ordinal=?",
                                (str(group_id), ordinal)).fetchone()
            if pending is not None:
                if pending["tasks"] != task_ids or any(
                        self._task(c, str(spec.task_id))["spec"] != spec.canonical_bytes() for spec in specs):
                    raise ValueError("Another round already reserved")
                return ordinal
            if any(c.execute("SELECT 1 FROM workflow_tasks WHERE id=?",
                             (str(spec.task_id),)).fetchone() for spec in specs):
                raise ValueError("Round must use fresh task IDs")
            c.execute("INSERT INTO workflow_rounds VALUES(?,?,?,NULL)",
                      (str(group_id), ordinal, task_ids))
            for spec in specs:
                self._enqueue(c, spec, None, False)
                c.execute("INSERT INTO workflow_round_tasks VALUES(?,?,?)",
                          (str(spec.task_id), str(group_id), ordinal))
            return ordinal

    def iteration_status(self, group_id: UUID) -> str:
        with self._tx() as c:
            g = c.execute("SELECT status FROM workflow_iterations WHERE id=?", (str(group_id),)).fetchone()
            if g is None:
                raise ValueError("Unknown iteration group")
            return str(g["status"])

    def record_round(self, group_id: UUID, tasks: tuple[UUID, ...], state: ArtifactSet) -> str:
        """Trusted planner supplies the comparable state for a completed round."""
        if not tasks or len(set(tasks)) != len(tasks) or not state.artifacts:
            raise ValueError("Round needs distinct completed tasks and comparable artifacts")
        with self._tx() as c:
            g = c.execute("SELECT * FROM workflow_iterations WHERE id=?", (str(group_id),)).fetchone()
            if g is None or g["status"] != "running":
                raise ValueError("Iteration group not running")
            ordinal = int(g["rounds"]) + 1
            pending = c.execute("SELECT * FROM workflow_rounds WHERE group_id=? AND ordinal=?",
                                (str(group_id), ordinal)).fetchone()
            if pending is None or json.loads(pending["tasks"]) != [str(t) for t in tasks]:
                raise ValueError("Round must match the reserved task identities and order")
            rows = [self._task(c, str(t)) for t in tasks]
            if any(r["status"] != "succeeded" for r in rows) or len({r["project_id"] for r in rows}) != 1:
                raise ValueError("Round tasks must all be accepted in one project")
            produced = {a.ref for r in rows for a in load_record(TaskResult, r["accepted_result"]).artifacts}
            if not set(state.artifacts) <= produced or not self._current(c, state):
                raise ValueError("Round state must be current accepted output")
            # Planner supplies stable role order; compare corresponding bytes, not new IDs.
            fingerprint = sha256(json.dumps([a.sha256 for a in state.artifacts]).encode())
            status = ("converged" if g["fingerprint"] == fingerprint else
                      "blocked" if ordinal >= g["max_rounds"] else "running")
            c.execute("UPDATE workflow_rounds SET fingerprint=? WHERE group_id=? AND ordinal=?",
                      (fingerprint, str(group_id), ordinal))
            c.execute("UPDATE workflow_iterations SET rounds=?,fingerprint=?,status=? WHERE id=?",
                      (ordinal, fingerprint, status, str(group_id)))
            return status
