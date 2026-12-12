from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

import pytest

from circuitcity.contracts.approval import CheckResult
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.contracts.tasks import (
    Budget, CheckSpec, Finding, Proposal, Provenance, RetryPolicy, TaskResult,
    TaskSpec, ToolGrant, Usage,
)
from circuitcity.storage.db import APPLICATION_IDS, migrate
from circuitcity.workflow.scheduler import Scheduler


def artifact(data, path, id=None):
    return Artifact(ref=ArtifactRef(artifact_id=id or uuid4(), sha256=sha256(data)),
                    kind="proposal", media_type="application/json", size_bytes=len(data), path=path)


def validate(data):
    assert json.loads(data)["value"] >= 0


def checker(spec, result, data, candidate):
    return CheckResult(check_id="verify", implementation_version="1", inputs=candidate, status="passed")


class Harness:
    def __init__(self, root):
        self.root = root
        self.now = 1000.0
        self.project = uuid4()
        self.scheduler = self.reopen()
        self.input = artifact(b'{"value":0}', "native/input.json")
        self.scheduler.publish(self.input, b'{"value":0}')

    def reopen(self, check=checker):
        return Scheduler(self.root / "project.sqlite3", self.root / "attempts",
                         validators={("fixture", 1): validate}, checkers={("verify", "1"): check},
                         clock=lambda: self.now)

    def spec(self, *, deps=(), source=None, risk="low", attempts=3, repairs=1, **kwargs):
        source = source or self.input
        id = uuid4()
        return TaskSpec(task_id=id, project_id=self.project, stage="test",
                        operation="fixture", operation_version="1",
                        inputs=ArtifactSet(artifacts=(source.ref,)), prerequisites=deps,
                        grant=ToolGrant(task_id=id, read_files=(source.path,),
                                        scratch_write_files=(("scratch/next.json" if source.path == "scratch/out.json" else "scratch/out.json"),)),
                        risk=risk, preferred_tier="T0", budget=Budget(wall_seconds=10, tool_calls=0),
                        retry=RetryPolicy(max_attempts=attempts, repair_attempts=repairs),
                        checks=(CheckSpec(check_id="verify", implementation_version="1"),),
                        payload_schema="fixture", payload_schema_version=1, **kwargs)

    def result(self, claim, data=b'{"value":1}', *, output_id=None, status="proposed"):
        profile = ExecutionProfile(profile_id=uuid4(), engine="deterministic", engine_version="1",
                                   backend="none", auth="none", billing="none", network="offline", tier="T0")
        now = datetime.fromtimestamp(self.now, timezone.utc)
        provenance = Provenance(profile=profile, attempt_id=claim.attempt_id, started_at=now,
                                finished_at=now, usage=Usage(tool_calls=0, cost_usd_micros=0))
        out = artifact(data, claim.spec.grant.scratch_write_files[0], output_id)
        if status == "proposed":
            (claim.directory / out.path).write_bytes(data)
        return TaskResult(result_id=uuid4(), task_id=claim.spec.task_id, task_digest=claim.spec.digest(),
                          provenance=provenance, status=status, summary="fixture",
                          proposal=Proposal(payload=out.ref, schema_name="fixture", payload_schema_version=1,
                                            format="structured_json") if status == "proposed" else None,
                          artifacts=(out,) if status == "proposed" else (),
                          failure_code=None if status == "proposed" else "TEST")


@pytest.fixture
def h(tmp_path):
    return Harness(tmp_path)


def test_migrate_existing_v1(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as c:
        c.execute(f"PRAGMA application_id={APPLICATION_IDS['project']}")
        c.execute("PRAGMA user_version=1")
        c.execute("CREATE TABLE project_meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        c.execute("INSERT INTO project_meta VALUES('existing','kept')")
    assert migrate(path, "project") == 2
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT value FROM project_meta WHERE key='existing'").fetchone()[0] == "kept"
        assert c.execute("SELECT count(*) FROM workflow_tasks").fetchone()[0] == 0


def test_parallel_claims_dependencies_and_idempotency(h):
    s = h.scheduler
    a, b = h.spec(), h.spec()
    c = h.spec(deps=(a.task_id, b.task_id))
    for t in (a, b, c):
        assert s.enqueue(t) == t.task_id
        assert s.enqueue(t) == t.task_id
    with ThreadPoolExecutor(max_workers=3) as pool:
        claims = list(pool.map(lambda _: s.claim(), range(3)))
    live = [x for x in claims if x is not None]
    assert {x.spec.task_id for x in live} == {a.task_id, b.task_id}
    assert live[0].directory != live[1].directory
    for claim in live:
        assert (claim.directory / h.input.path).read_bytes() == b'{"value":0}'
        res = h.result(claim)
        assert s.complete(res) == "succeeded"
        assert s.complete(res) == "succeeded"
        assert s.read_artifact(res.artifacts[0].ref) == b'{"value":1}'
    assert s.claim().spec.task_id == c.task_id


def test_crash_recovery_and_late_results(h):
    s = h.scheduler
    t = h.spec(attempts=2, repairs=0)
    s.enqueue(t)
    first = s.claim()
    old = h.result(first)
    reopened = h.reopen()
    assert reopened.recover() == 0
    assert reopened.claim() is None
    h.now += 11
    assert reopened.recover() == 1
    second = reopened.claim()
    assert second.attempt_id != first.attempt_id
    with pytest.raises(ValueError, match="no longer active"):
        reopened.complete(old)
    h.now += 11
    assert reopened.recover() == 1
    assert reopened.status(t.task_id) == "failed"
    assert reopened.claim() is None


def test_mandatory_gates_and_bounded_repairs(h):
    def failed(spec, result, data, candidate):
        return CheckResult(check_id="verify", implementation_version="1", inputs=candidate,
                           status="violations", findings=(Finding(finding_id=uuid4(), code="BAD",
                           severity="error", message="failure", blocking=True),))
    s = h.reopen(failed)
    t = h.spec(risk="high")
    s.enqueue(t)
    first = s.claim()
    assert s.complete(h.result(first)) == "queued"
    with pytest.raises(ValueError):
        s.approve(t.task_id, first.attempt_id, reviewer_id="human", decision="approved", rationale="override")
    second = s.claim()
    assert s.complete(h.result(second)) == "failed"
    assert s.claim() is None


def test_approval_and_staleness(h):
    s = h.scheduler
    t = h.spec(risk="high")
    s.enqueue(t)
    claim = s.claim()
    result = h.result(claim)
    assert s.complete(result) == "awaiting_human"
    assert s.complete(result) == "awaiting_human"
    s = h.reopen()
    assert s.status(t.task_id) == "awaiting_human"
    new = artifact(b'{"value":2}', h.input.path, h.input.ref.artifact_id)
    assert s.publish(new, b'{"value":2}', expected=h.input.ref) == {str(t.task_id)}
    with pytest.raises(ValueError):
        s.approve(t.task_id, claim.attempt_id, reviewer_id="human", decision="approved", rationale="stale")
    revised = TaskSpec.model_validate(t.model_dump() | {"inputs": ArtifactSet(artifacts=(new.ref,))})
    s.revise(revised)
    claim = s.claim()
    res = h.result(claim)
    assert s.complete(res) == "awaiting_human"
    approval = s.approve(t.task_id, claim.attempt_id, reviewer_id="human", decision="approved", rationale="reviewed")
    assert approval.decision == "approved"
    assert s.accepted(t.task_id) == res


def test_targeted_invalidation_and_output_consumers(h):
    s = h.scheduler
    a = h.spec()
    s.enqueue(a)
    res = h.result(s.claim())
    assert s.complete(res) == "succeeded"
    # Consumer without an explicit task edge still depends on exact output bytes.
    consumer = h.spec(source=res.artifacts[0])
    dependent = h.spec(deps=(a.task_id,))
    independent_input = artifact(b'{"value":7}', "native/other.json")
    s.publish(independent_input, b'{"value":7}')
    independent = h.spec(source=independent_input)
    for t in (consumer, dependent, independent):
        s.enqueue(t)
    new = artifact(b'{"value":3}', h.input.path, h.input.ref.artifact_id)
    changed = s.publish(new, b'{"value":3}', expected=h.input.ref)
    assert changed == {str(x.task_id) for x in (a, consumer, dependent)}
    assert s.status(independent.task_id) == "queued"
    assert s.claim().spec.task_id == independent.task_id
    assert s.read_artifact(res.artifacts[0].ref) == b'{"value":1}'
    with pytest.raises(ValueError):
        s.publish(h.input, b'{"value":0}', expected=h.input.ref)


def test_cancel_depth_and_invalid_payload(h):
    s = h.scheduler
    a, b, c = h.spec(), h.spec(), h.spec()
    s.enqueue(a)
    s.enqueue(b, parent=a.task_id)
    with pytest.raises(ValueError, match="depth"):
        s.enqueue(c, parent=b.task_id)
    claim = s.claim()
    res = h.result(claim)
    s.cancel(a.task_id)
    assert s.status(b.task_id) == "stale"
    with pytest.raises(ValueError):
        s.complete(res)
    s.enqueue(c)
    claim = s.claim()
    assert s.complete(h.result(claim, b'{"value":-1}')) == "queued"
    claim = s.claim()
    res = h.result(claim)
    (claim.directory / "scratch/out.json").write_bytes(b'tampered')
    assert s.complete(res) == "failed"


def test_conflicting_outputs_atomic_and_no_paid(h):
    s = h.scheduler
    a, b = h.spec(risk="high"), h.spec()
    s.enqueue(a)
    s.enqueue(b)
    first = s.claim()
    second = s.claim()
    shared = uuid4()
    ra = h.result(first, output_id=shared)
    rb = h.result(second, output_id=shared)
    assert s.complete(ra) == "awaiting_human"
    assert s.complete(rb) == "succeeded"
    with pytest.raises(ValueError, match="published"):
        s.approve(a.task_id, first.attempt_id, reviewer_id="human", decision="approved", rationale="reviewed")
    assert s.status(a.task_id) == "awaiting_human"
    assert s.accepted(b.task_id) == rb
    paid = h.spec(allow_native_account=True)
    s.enqueue(paid)
    assert s.claim() is None
    assert s.status(paid.task_id) == "blocked"


def test_iteration_persistence_convergence_and_cap(h):
    s = h.scheduler
    def round(group, value):
        t = h.spec()
        s.enqueue_round(group, (t,))
        result = h.result(s.claim(), json.dumps({"value": value}).encode())
        assert s.complete(result) == "succeeded"
        return s.record_round(group, (t.task_id,), ArtifactSet(artifacts=(result.artifacts[0].ref,)))
    group = uuid4()
    s.start_iteration(group, 3)
    assert round(group, 1) == "running"
    s = h.reopen()
    assert round(group, 1) == "converged"
    group = uuid4()
    s.start_iteration(group, 2)
    assert round(group, 1) == "running"
    assert round(group, 2) == "blocked"
    with pytest.raises(ValueError):
        round(group, 3)
    assert s.claim() is None


def test_budget_and_wrong_checker_identity(h):
    def wrong(spec, result, data, candidate):
        return CheckResult(check_id="verify", implementation_version="999", inputs=candidate, status="passed")
    s = h.reopen(wrong)
    t = h.spec(attempts=1, repairs=0)
    s.enqueue(t)
    assert s.complete(h.result(s.claim())) == "failed"
    t = h.spec(attempts=1, repairs=0)
    s.enqueue(t)
    claim = s.claim()
    h.now += 11
    assert s.complete(h.result(claim)) == "failed"

def test_iteration_reservation_atomic_idempotent_and_stale(h):
    s = h.scheduler
    group = uuid4()
    s.start_iteration(group, 2)
    a, b = h.spec(), h.spec()
    assert s.enqueue_round(group, (a,)) == 1
    assert s.enqueue_round(group, (a,)) == 1
    with pytest.raises(ValueError):
        s.enqueue_round(group, (b,))
    with pytest.raises(ValueError):
        s.status(b.task_id)
    claim = s.claim()
    res = h.result(claim)
    assert s.complete(res) == "succeeded"
    assert s.record_round(group, (a.task_id,), ArtifactSet(artifacts=(res.artifacts[0].ref,))) == "running"
    new = artifact(b'{"value":3}', h.input.path, h.input.ref.artifact_id)
    s.publish(new, b'{"value":3}', expected=h.input.ref)
    assert s.iteration_status(group) == "stale"
    with pytest.raises(ValueError):
        s.enqueue_round(group, (b,))
