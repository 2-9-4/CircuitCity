"""Exercise the actual Pi broker tools against the same scheduler gate as direct inference."""
import json
from uuid import uuid4

import pytest

from circuitcity.agents.runner import Operations
from circuitcity.agents.pi_runner import PI_VERSION
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, TaskSpec, ToolGrant
from circuitcity.parts.extraction import CHECK, OP, check_extraction, line_records, register_extraction
from circuitcity.parts.pi_extraction import TOOLS, datasheet_registry
from circuitcity.tools.registry import Broker
from circuitcity.workflow.scheduler import Scheduler


@pytest.mark.parametrize("line,valid", [(2, True), (9, False)])
def test_pi_datasheet_broker(tmp_path, line, valid):
    ops = Operations()
    register_extraction(ops)
    scheduler = Scheduler(tmp_path / "state.db", tmp_path / "attempts",
        validators=ops.validators(),
        checkers={(CHECK.check_id, CHECK.implementation_version): check_extraction})
    context = {"manufacturer": "Example", "mpn": "ABC", "document_part": "ABC",
               "name": "Maximum voltage?", "page": 7,
               "lines": line_records("Table 4\n Vmax 12 V at 25 C")}
    data = json.dumps(context).encode()
    ref = ArtifactRef(artifact_id=uuid4(), sha256=sha256(data))
    path = "evidence/excerpt.json"
    scheduler.publish(Artifact(ref=ref, kind="evidence", media_type="application/json",
        size_bytes=len(data), path=path), data)
    profile = ExecutionProfile(profile_id=uuid4(), engine="pi", engine_version=PI_VERSION,
        backend="ollama_local", backend_version="1", model="test:4b", model_revision="a"*64,
        auth="none", billing="local_compute", network="loopback", tier="T2",
        capabilities=Capabilities(tool_calling=True, context_tokens=8192))
    tid = uuid4()
    task = TaskSpec(task_id=tid, project_id=uuid4(), stage="evaluation", operation=OP.operation,
        operation_version=OP.version, inputs=ArtifactSet(artifacts=(ref,)),
        grant=ToolGrant(task_id=tid, tools=TOOLS, read_files=(path,),
                        scratch_write_files=(OP.output_path,), network="loopback"),
        preferred_profile_id=profile.profile_id, risk="medium", preferred_tier="T2",
        required_capabilities=("tool_calling",),
        budget=Budget(wall_seconds=30, tool_calls=8, input_tokens=60000,
                      output_tokens=4096, context_tokens=8192),
        checks=(CHECK,), payload_schema=OP.schema_name, payload_schema_version=OP.schema_version)
    scheduler.enqueue(task)
    claim = scheduler.claim()
    broker = Broker(scheduler, datasheet_registry())
    token = broker.open(claim.attempt_id)
    listing = broker.list(token)
    assert {tool["name"] for tool in listing} == set(TOOLS)
    read_schema = next(tool["inputSchema"] for tool in listing if tool["name"] == TOOLS[0])
    assert read_schema["required"] == ["source"]
    assert read_schema["properties"]["source"]["type"] == "string"
    assert not broker.call(token, TOOLS[0], {"path": "other.txt"})["ok"]
    assert not broker.call(token, TOOLS[0], {"source": "other"})["ok"]
    read = broker.call(token, TOOLS[0], {"source": "assigned"})
    assert read["ok"] and "[2]  Vmax 12 V at 25 C" in read["result"]["text"]
    sealed = broker.call(token, TOOLS[1], {"value": "12 V", "conditions": "25 C",
                                         "first_line": line, "last_line": line})
    assert sealed["ok"]
    assert broker.list(token) == []
    assert not broker.call(token, TOOLS[1], {"value": "", "conditions": "",
                                             "first_line": 0, "last_line": 0})["ok"]
    proposal, artifacts = broker.submission(claim.attempt_id)
    from datetime import datetime, timezone
    from circuitcity.contracts.tasks import TaskResult, Provenance, Usage
    now = datetime.now(timezone.utc)
    result = TaskResult(result_id=uuid4(), task_id=tid, task_digest=task.digest(),
        provenance=Provenance(profile=profile, attempt_id=claim.attempt_id, started_at=now,
            finished_at=now, tool_calls=broker.provenance(claim.attempt_id),
            usage=Usage(input_tokens=4000, output_tokens=200, tool_calls=len(broker.provenance(claim.attempt_id)), cost_usd_micros=0)),
        status="proposed", summary="Fixture proposal", proposal=proposal, artifacts=artifacts)
    broker.revoke(claim.attempt_id)
    status = scheduler.complete(result)
    assert (status == "succeeded") == valid
