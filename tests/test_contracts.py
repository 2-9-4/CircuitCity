from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from circuitcity.contracts.approval import Approval, CheckResult, CheckSet
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet, EvidenceRef, NativeObject
from circuitcity.contracts.base import load_record, sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.quantities import Quantity
from circuitcity.contracts.tasks import (
    Budget, CheckSpec, Finding, Proposal, Provenance, RetryPolicy, TaskResult,
    TaskSpec, ToolCall, ToolGrant, Usage,
)

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def ref(data=b"input"):
    return ArtifactRef(artifact_id=uuid4(), sha256=sha256(data))


def profile(**kwargs):
    values = dict(profile_id=uuid4(), engine="deterministic", engine_version="1",
                  backend="none", auth="none", billing="none", network="offline", tier="T0")
    return ExecutionProfile(**(values | kwargs))


def local(**kwargs):
    return profile(**(dict(engine="codex", backend="ollama_local", model="local-test",
                           billing="local_compute", network="loopback", tier="T2",
                           capabilities=Capabilities(tool_calling=True, context_tokens=8192))
                      | kwargs))


def task(**kwargs):
    task_id = uuid4()
    values = dict(task_id=task_id, project_id=uuid4(), stage="schematic", operation="edit",
                  operation_version="1", inputs=ArtifactSet(artifacts=(ref(),)),
                  grant=ToolGrant(task_id=task_id, tools=("cad.inspect",),
                                  read_files=("native/board.kicad_sch",),
                                  scratch_write_files=("scratch/patch.json",)),
                  risk="medium", preferred_tier="T0", budget=Budget(wall_seconds=30, tool_calls=2),
                  checks=(CheckSpec(check_id="erc", implementation_version="10.0.9"),),
                  payload_schema="schematic_patch", payload_schema_version=1)
    return TaskSpec(**(values | kwargs))


def result(spec, **kwargs):
    payload = Artifact(ref=ref(b"patch"), kind="proposal", media_type="application/json",
                       size_bytes=5, path="scratch/patch.json")
    values = dict(result_id=uuid4(), task_id=spec.task_id, task_digest=spec.digest(),
                  provenance=Provenance(profile=profile(), attempt_id=uuid4(),
                                        started_at=NOW, finished_at=NOW + timedelta(seconds=1)),
                  status="proposed", summary="Proposed native edit",
                  proposal=Proposal(payload=payload.ref, schema_name=spec.payload_schema,
                                    payload_schema_version=1, format="native_patch"),
                  artifacts=(payload,))
    return TaskResult(**(values | kwargs))


def replace(model, **kwargs):
    return type(model).model_validate(model.model_dump() | kwargs)


def test_round_trip_and_json_schema():
    spec = task()
    res = result(spec)
    res.validate_for(spec)
    evidence = EvidenceRef(evidence_id=uuid4(), source=ref(), source_kind="manufacturer",
                           page=2, locator="table 3")
    finding = Finding(finding_id=uuid4(), code="TEST", severity="warning", message="Check",
                      blocking=False, evidence=(evidence,),
                      objects=(NativeObject(artifact=ref(), object_uuid=uuid4(),
                                            instance_path=(uuid4(),)),))
    for record in (spec, res, evidence, finding, local(), Quantity(value=Decimal("0.001"),
                                                                    unit="A", qualifier="typ")):
        clone = load_record(type(record), record.canonical_bytes())
        assert clone == record
        assert clone.digest() == record.digest()
        assert type(record).model_json_schema()["type"] == "object"
    assert res.artifacts[0].matches(b"patch")
    assert not res.artifacts[0].matches(b"other")


@pytest.mark.parametrize("version", [None, True, "1", 0, 2])
def test_bad_schema_version(version):
    data = task().model_dump(mode="json")
    if version is None:
        del data["schema_version"]
    else:
        data["schema_version"] = version
    with pytest.raises(ValueError):
        load_record(TaskSpec, json.dumps(data))


def test_reject_unknown_fields_duplicate_keys_and_coercion():
    spec = task()
    raw = spec.canonical_bytes().decode()
    with pytest.raises(ValueError):
        load_record(TaskSpec, raw.replace('"schema_version":1', '"schema_version":1,"schema_version":1', 1))
    data = spec.model_dump(mode="json")
    data["budget"]["wall_seconds"] = "30"
    with pytest.raises(ValidationError):
        load_record(TaskSpec, json.dumps(data))
    data = result(spec).model_dump(mode="json")
    data["provenance"]["hidden_reasoning"] = "not a permitted field"
    with pytest.raises(ValidationError):
        load_record(TaskResult, json.dumps(data))


@pytest.mark.parametrize("path", ["/etc/passwd", "../secret", "native/../secret",
                                  "native//x", "native/./x", "native/.git/config",
                                  "native/*.kicad_sch", "native\\file"])
def test_paths(path):
    with pytest.raises(ValidationError):
        ToolGrant(task_id=uuid4(), read_files=(path,))


def test_grant_and_retry_guards():
    spec = task()
    with pytest.raises(ValidationError):
        replace(spec, grant=ToolGrant(task_id=uuid4()))
    with pytest.raises(ValidationError):
        replace(spec, prerequisites=(spec.task_id,))
    with pytest.raises(ValidationError):
        ToolGrant(task_id=uuid4(), scratch_write_files=("native/board.kicad_sch",))
    with pytest.raises(ValidationError):
        RetryPolicy(max_attempts=2, repair_attempts=2)
    with pytest.raises(ValidationError):
        replace(spec, budget=Budget(wall_seconds=1, tool_calls=1, max_cost_usd_micros=1))


def test_profiles_and_fail_closed_unknowns():
    spec = task()
    with pytest.raises(ValueError):
        spec.check_profile(local())
    spec = replace(spec, preferred_tier="T2", required_capabilities=("tool_calling",),
                   grant=replace(spec.grant, network="loopback"),
                   budget=replace(spec.budget, context_tokens=4096))
    spec.check_profile(local())
    with pytest.raises(ValueError):
        spec.check_profile(local(capabilities=Capabilities(tool_calling=None)))
    with pytest.raises(ValueError):
        spec.check_profile(local(capabilities=Capabilities(tool_calling=True, context_tokens=1024)))
    with pytest.raises(ValidationError):
        local(network="restricted")
    remote = local(backend="metered_api", auth="api_key", billing="metered", network="restricted")
    spec = replace(spec, grant=replace(spec.grant, network="restricted"))
    with pytest.raises(ValueError, match="Metered"):
        spec.check_profile(remote)
    spec = replace(spec, allow_paid=True, budget=replace(spec.budget, max_cost_usd_micros=100))
    spec.check_profile(remote)
    with pytest.raises(ValidationError):
        local(backend="anthropic_native", auth="native_account", billing="subscription",
              network="restricted")


def test_result_binding_budget_and_tools():
    spec = task()
    res = result(spec)
    res.validate_for(spec)
    with pytest.raises(ValueError, match="revision"):
        res.validate_for(replace(spec, operation_version="2"))
    with pytest.raises(ValueError, match="unauthorized"):
        replace(res, provenance=replace(res.provenance, tool_calls=(
            ToolCall(tool="unknown", call_id=uuid4(), status="ok"),))).validate_for(spec)
    with pytest.raises(ValueError, match="budget"):
        replace(res, provenance=replace(res.provenance, usage=Usage(tool_calls=3))).validate_for(spec)
    with pytest.raises(ValueError, match="duration"):
        replace(res, provenance=replace(res.provenance,
                                        finished_at=NOW + timedelta(seconds=31))).validate_for(spec)
    with pytest.raises(ValueError, match="Output path"):
        replace(res, artifacts=(replace(res.artifacts[0], path="native/board.kicad_sch"),)).validate_for(spec)
    with pytest.raises(ValidationError):
        replace(res, status="succeeded")
    with pytest.raises(ValidationError):
        replace(res, artifacts=())
    with pytest.raises(ValueError, match="schema"):
        replace(res, proposal=replace(res.proposal, schema_name="other")).validate_for(spec)


def test_hash_bound_approval_and_check_status():
    spec = task()
    res = result(spec)
    artifacts = ArtifactSet(artifacts=spec.inputs.artifacts + (res.artifacts[0].ref,))
    check = CheckResult(check_id="erc", implementation_version="10.0.9",
                        inputs=artifacts, status="passed")
    approval = Approval(approval_id=uuid4(), project_id=spec.project_id, task_id=spec.task_id,
                        task_digest=spec.digest(), result_digest=res.digest(),
                        artifact_fingerprint=artifacts.fingerprint(),
                        check_fingerprint=CheckSet(checks=(check,)).fingerprint(),
                        reviewer_id="human", decided_at=NOW, decision="approved", rationale="Reviewed")
    assert approval.applies_to(spec, res, artifacts, (check,))
    assert load_record(Approval, approval.canonical_bytes()) == approval
    assert approval.applies_to(spec, res, ArtifactSet(artifacts=tuple(reversed(artifacts.artifacts))), (check,))
    changed = replace(artifacts.artifacts[0], sha256=sha256(b"human edit"))
    assert not approval.applies_to(spec, res, ArtifactSet(artifacts=(changed, artifacts.artifacts[1])), (check,))
    assert not approval.applies_to(spec, res, ArtifactSet(artifacts=()), (check,))
    assert not approval.applies_to(spec, res, artifacts, (replace(check, implementation_version="2"),))
    assert not approval.applies_to(spec, replace(res, summary="Other"), artifacts, (check,))
    assert not approval.applies_to(replace(spec, operation_version="2"), res, artifacts, (check,))
    with pytest.raises(ValidationError):
        ArtifactSet(artifacts=(changed, artifacts.artifacts[0]))
    with pytest.raises(ValidationError):
        replace(check, status="execution_failed")
    with pytest.raises(ValidationError):
        replace(check, findings=(Finding(finding_id=uuid4(), code="ERC", severity="error",
                                         message="Broken", blocking=True),))


def test_unknown_quantity_usage_and_immutability():
    unknown = Quantity(value=None, unit="V", qualifier="max", unknown_reason="not specified")
    zero = Quantity(value=Decimal("0"), unit="V", qualifier="max")
    assert unknown != zero
    assert Usage().cost_usd_micros is None
    assert Usage(cost_usd_micros=0).cost_usd_micros == 0
    with pytest.raises(ValidationError):
        Quantity(value=None, unit="V", qualifier="max")
    with pytest.raises(ValidationError):
        Quantity(value=Decimal("NaN"), unit="V", qualifier="max")
    with pytest.raises(ValidationError):
        zero.value = Decimal("1")
    with pytest.raises(ValidationError):
        task().grant.tools = ("arbitrary",)
