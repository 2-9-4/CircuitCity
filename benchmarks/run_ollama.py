#!/usr/bin/env python3
"""Opt-in real local Ollama extraction through the scheduler, with no downloads."""
import argparse
import asyncio
import json
from pathlib import Path
import tempfile
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from circuitcity.agents.runner import DirectRunner, Operation, Operations
from circuitcity.contracts.approval import CheckResult
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, CheckSpec, Finding, TaskSpec, ToolGrant
from circuitcity.providers.ollama import OllamaBackend
from circuitcity.workflow.scheduler import Scheduler


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voltage_v: float = Field(description="Nominal supply voltage in volts, as a number")
    evidence: str = Field(description="Verbatim contiguous excerpt containing the complete supporting sentence")


SOURCE = b"The nominal supply voltage is 3.3 V. The standby current is 1 mA."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Installed exact name:tag from /api/tags")
    parser.add_argument("--digest", required=True, help="Full model digest from /api/tags")
    parser.add_argument("--version", required=True, help="Daemon version from /api/version")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434")
    parser.add_argument("--confirm-cloud-disabled", action="store_true", required=True)
    parser.add_argument("--context", type=int, default=4096)
    parser.add_argument("--input-tokens", type=int, default=3072)
    parser.add_argument("--output-tokens", type=int, default=256)
    parser.add_argument("--seconds", type=int, default=120)
    args = parser.parse_args()
    profile = ExecutionProfile(profile_id=uuid4(), engine="direct", engine_version="1",
                               backend="ollama_local", backend_version=args.version, model=args.model,
                               model_revision=args.digest, auth="none", billing="local_compute",
                               network="loopback", tier="T1",
                               capabilities=Capabilities(structured_output=True, context_tokens=args.context))
    backend = OllamaBackend(profile, endpoint=args.endpoint, cloud_disabled=args.confirm_cloud_disabled)
    ops = Operations()
    ops.register(Operation("voltage_extract", "2", "voltage_extract", 1,
                           "Extract the nominal supply voltage in volts. Quote a verbatim contiguous excerpt "
                           "containing the complete supporting sentence, preferably just that sentence. "
                           "Do not paraphrase or add quotation marks.",
                           Extraction, "scratch/extraction.json"))

    def verify(spec, result, data, candidate):
        value = Extraction.model_validate_json(data[result.proposal.payload.artifact_id])
        findings = []
        if value.voltage_v != 3.3:
            findings.append(Finding(finding_id=uuid4(), code="WRONG_VOLTAGE", severity="error",
                                    message="Expected 3.3 V", blocking=True, check_id="fixture"))
        source = data[spec.inputs.artifacts[0].artifact_id].decode("utf-8")
        if (value.evidence not in source
                or "The nominal supply voltage is 3.3 V." not in value.evidence):
            findings.append(Finding(finding_id=uuid4(), code="EVIDENCE_MISMATCH", severity="error",
                                    message="Expected a verbatim source excerpt containing the supporting sentence",
                                    blocking=True, check_id="fixture"))
        return CheckResult(check_id="fixture", implementation_version="2", inputs=candidate,
                           status="violations" if findings else "passed", findings=tuple(findings))

    out = Path(tempfile.mkdtemp(prefix="cc-ollama-"))
    scheduler = Scheduler(out / "state.sqlite3", out / "attempts", validators=ops.validators(),
                          checkers={("fixture", "2"): verify})
    artifact = Artifact(ref=ArtifactRef(artifact_id=uuid4(), sha256=sha256(SOURCE)),
                        kind="evidence", media_type="text/plain", size_bytes=len(SOURCE),
                        path="native/evidence.txt")
    scheduler.publish(artifact, SOURCE)
    id = uuid4()
    spec = TaskSpec(task_id=id, project_id=uuid4(), stage="fixture", operation="voltage_extract",
                    operation_version="2", inputs=ArtifactSet(artifacts=(artifact.ref,)),
                    grant=ToolGrant(task_id=id, read_files=(artifact.path,),
                                    scratch_write_files=("scratch/extraction.json",), network="loopback"),
                    preferred_profile_id=profile.profile_id, risk="low", preferred_tier="T1",
                    required_capabilities=("structured_output",),
                    budget=Budget(wall_seconds=args.seconds, tool_calls=0, context_tokens=args.context,
                                  input_tokens=args.input_tokens, output_tokens=args.output_tokens),
                    checks=(CheckSpec(check_id="fixture", implementation_version="2"),),
                    payload_schema="voltage_extract", payload_schema_version=1)
    scheduler.enqueue(spec)
    claim = scheduler.claim()
    assert claim is not None
    result = asyncio.run(DirectRunner(backend, ops).run(claim))
    status = scheduler.complete(result)
    checks = scheduler.attempt_checks(claim.attempt_id)
    events = scheduler.events(spec.task_id)
    report = {"status": status, "result": result.model_dump(mode="json"),
              "checks": checks.model_dump(mode="json") if checks else None,
              "events": events}
    proposed = None
    if result.proposal is not None:
        artifact = next(a for a in result.artifacts if a.ref == result.proposal.payload)
        if artifact.path is not None:
            data = (claim.directory / artifact.path).read_bytes()
            if artifact.matches(data):
                proposed = json.loads(data)
                report["proposed_extraction"] = proposed
                if status == "succeeded":
                    report["extraction"] = proposed
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(out / "report.json")
    print(json.dumps({"status": status, "failure_code": result.failure_code,
                      "usage": result.provenance.usage.model_dump(mode="json"),
                      "proposed_extraction": proposed,
                      "checks": [{"id": c.check_id, "status": c.status,
                                  "findings": [f.model_dump(mode="json") for f in c.findings]}
                                 for c in checks.checks] if checks else [],
                      "events": events}, indent=2))
    return 0 if status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
