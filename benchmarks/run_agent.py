#!/usr/bin/env python3
"""Opt-in real CLI/MCP fixture; no installs, downloads, global settings or cloud fallback."""
import argparse
import asyncio
import json
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from circuitcity.agents.external import CLIConfig, ExternalIsolation, ExternalRunner
from circuitcity.agents.isolation import BwrapIsolation
from circuitcity.contracts.approval import CheckResult
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, CheckSpec, Finding, TaskSpec, ToolGrant
from circuitcity.tools.fixtures import Patch, fixture_registry, validate_patch
from circuitcity.tools.registry import Broker
from circuitcity.workflow.scheduler import Scheduler

TOOLS = ("read_artifact_v1", "propose_patch_v1", "submit_result_v1")
SOURCE = b"original"
INSTRUCTION = """This is a deterministic integration fixture. Read the input using
read_artifact_v1 with its exact path and ref from the task below. Use propose_patch_v1
with the granted scratch path, a patch with target containing the same read request
(path and ref), and replacement_text exactly "updated". Then call submit_result_v1
with proposal containing the staged artifact's ref as payload, schema_name and
payload_schema_version from the task, and format "native_patch". Include schema_version
1 on each record if required. All three calls must succeed. Do not use any other tool.
After submission, stop. Your final text is not the result."""


def verify(spec, result, data, candidate):
    patch = Patch.model_validate_json(data[result.proposal.payload.artifact_id])
    good = (patch.target.ref == spec.inputs.artifacts[0] and patch.target.path == "native/source.txt"
            and patch.replacement_text == "updated"
            and all(any(call.tool == t and call.status == "ok" for call in result.provenance.tool_calls)
                    for t in TOOLS))
    return CheckResult(check_id="fixture", implementation_version="1", inputs=candidate,
        status="passed" if good else "violations", findings=() if good else (
            Finding(finding_id=uuid4(), code="FIXTURE_MISMATCH", severity="error", blocking=True,
                    check_id="fixture", message="Expected read, stage, seal and exact fixture patch"),))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("codex", "claude_code"), required=True)
    parser.add_argument("--binary", type=Path, help="Explicit installed executable; defaults to PATH lookup")
    parser.add_argument("--engine-version", required=True, help="Exact version number from CLI --version")
    parser.add_argument("--model", required=True)
    parser.add_argument("--digest", help="Full model SHA-256 from local /api/tags")
    parser.add_argument("--ollama-version", help="Version from local /api/version")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434")
    parser.add_argument("--confirm-cloud-disabled", action="store_true")
    parser.add_argument("--native-launcher", type=Path, help="Trusted external sandbox wrapper; native account only")
    parser.add_argument("--confirm-native-isolation", action="store_true",
                        help="Operator confirms isolated user-login, restricted egress and subscription-only policy")
    parser.add_argument("--runtime-root", type=Path, action="append", default=[],
                        help="Read-only installed CLI runtime directory for Bubblewrap (not project/home)")
    parser.add_argument("--context", type=int, default=65536)
    parser.add_argument("--input-tokens", type=int, default=60000)
    parser.add_argument("--output-tokens", type=int, default=4096)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--tool-calls", type=int, default=12)
    args = parser.parse_args()
    binary = args.binary or shutil.which("codex" if args.engine == "codex" else "claude")
    if not binary:
        parser.error("Install the selected official CLI first")
    binary = Path(binary).resolve()
    native = args.native_launcher is not None
    if native:
        if not args.confirm_native_isolation or args.digest or args.ollama_version or args.confirm_cloud_disabled:
            parser.error("Native mode requires explicit isolated native login confirmation and no local profile options")
        isolation = ExternalIsolation(args.native_launcher.resolve(), native_account_only=True)
    else:
        if args.confirm_native_isolation or not args.confirm_cloud_disabled or not args.digest or not args.ollama_version:
            parser.error("Local mode requires cloud-disabled confirmation, full installed digest and Ollama version")
        isolation = BwrapIsolation(runtime_roots=tuple(args.runtime_root))
    profile = ExecutionProfile(profile_id=uuid4(), engine=args.engine, engine_version=args.engine_version,
        backend=("openai_native" if args.engine == "codex" else "anthropic_native") if native else "ollama_local",
        backend_version=None if native else args.ollama_version, model=args.model,
        model_revision=None if native else args.digest, auth="native_account" if native else "none",
        billing="subscription" if native else "local_compute", network="restricted" if native else "loopback",
        tier="T2", capabilities=Capabilities(tool_calling=True, context_tokens=args.context))
    out = Path(tempfile.mkdtemp(prefix="cc-agent-smoke-"))
    scheduler = Scheduler(out / "db.sqlite3", out / "attempts",
        validators={("fixture_patch", 1): validate_patch}, checkers={("fixture", "1"): verify},
        native_subscription_enabled=native)
    source = Artifact(ref=ArtifactRef(artifact_id=uuid4(), sha256=sha256(SOURCE)),
        kind="other", media_type="text/plain", size_bytes=len(SOURCE), path="native/source.txt")
    scheduler.publish(source, SOURCE)
    id = uuid4()
    task = TaskSpec(task_id=id, project_id=uuid4(), stage="fixture", operation="fixture",
        operation_version="1", inputs=ArtifactSet(artifacts=(source.ref,)),
        grant=ToolGrant(task_id=id, tools=TOOLS, read_files=(source.path,),
                        scratch_write_files=("scratch/patch.json",), network=profile.network),
        risk="low", preferred_tier="T2", preferred_profile_id=profile.profile_id,
        required_capabilities=("tool_calling",), allow_native_account=native,
        budget=Budget(wall_seconds=args.seconds, tool_calls=args.tool_calls, context_tokens=args.context,
                      input_tokens=args.input_tokens, output_tokens=args.output_tokens),
        checks=(CheckSpec(check_id="fixture", implementation_version="1"),),
        payload_schema="fixture_patch", payload_schema_version=1)
    scheduler.enqueue(task)
    claim = scheduler.claim()
    assert claim is not None
    broker = Broker(scheduler, fixture_registry())
    diagnostics = []
    def diagnostic(event):
        if len(diagnostics) < 128:
            diagnostics.append(event)
    runner = ExternalRunner(profile, CLIConfig(binary, isolation, endpoint=args.endpoint,
        cloud_disabled=args.confirm_cloud_disabled, max_turns=args.max_turns,
        native_account_enabled=native, diagnostic=diagnostic), broker, {("fixture", "1"): INSTRUCTION})
    result = asyncio.run(runner.run(claim))
    status = scheduler.complete(result)
    checks = scheduler.attempt_checks(claim.attempt_id)
    report = {"status": status, "result": result.model_dump(mode="json"),
              "checks": checks.model_dump(mode="json") if checks else None,
              "events": scheduler.events(task.task_id), "tool_audit": broker.audit(claim.attempt_id),
              "diagnostics": diagnostics}
    if status == "succeeded":
        report["patch"] = json.loads(scheduler.read_artifact(result.proposal.payload))
    path = out / "report.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    print(path)
    print(json.dumps({"status": status, "failure_code": result.failure_code,
                      "profile": {"engine": profile.engine, "version": profile.engine_version,
                                  "model": profile.model, "backend": profile.backend},
                      "usage": result.provenance.usage.model_dump(mode="json"),
                      "tool_calls": [{"name": c.tool, "status": c.status} for c in result.provenance.tool_calls],
                      "checks": report["checks"], "events": report["events"],
                      "diagnostics": diagnostics}, indent=2))
    return 0 if status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
