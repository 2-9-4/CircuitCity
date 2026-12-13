#!/usr/bin/env python3
"""Opt-in real Pi SDK fixture; no installs, downloads, global settings or cloud fallback."""
import argparse
import asyncio
import json
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from circuitcity.agents.pi_runner import PI_VERSION, PiConfig, PiRunner
from circuitcity.agents.sessions import SessionStore, SessionError
from circuitcity.contracts.sessions import SessionScope
from circuitcity.tools.registry import ToolError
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


def persistent_smoke(args, profile, out, config):
    # Synthetic unpredictable decision; it is never repeated in the second prompt
    # or placed in the revised input. The checker, not the agent, knows the answer.
    decision = "rail-" + uuid4().hex[:8]
    project = uuid4()
    artifact_id = uuid4()
    previous = None
    token = None
    denied_old = False
    reports = []

    def verify_session(spec, result, data, candidate):
        patch = Patch.model_validate_json(data[result.proposal.payload.artifact_id])
        good = (patch.target.ref == spec.inputs.artifacts[0]
                and patch.target.path == "native/source.txt"
                and patch.replacement_text == decision
                and all(any(c.tool == name and c.status == "ok"
                            for c in result.provenance.tool_calls) for name in TOOLS))
        return CheckResult(check_id="fixture", implementation_version="1", inputs=candidate,
                           status="passed" if good else "violations", findings=() if good else (
                Finding(finding_id=uuid4(), code="SESSION_FIXTURE_MISMATCH", severity="error",
                        blocking=True, check_id="fixture",
                        message="Expected recalled decision and exact current source revision"),))

    class ProbeBroker(Broker):
        def open(self, attempt_id):
            nonlocal token, denied_old
            fresh = super().open(attempt_id)
            if token is not None:
                assert fresh != token
                try:
                    self.list(token)
                except ToolError as exc:
                    assert exc.code == "STALE_SESSION"
                    denied_old = True
                else:
                    raise AssertionError("Previous attempt token is still live")
            token = fresh
            return fresh

    state = None
    for index in range(2):
        # Reopen all host state and launch a new isolated Pi process on each task.
        scheduler = Scheduler(out / "db.sqlite3", out / "attempts",
            validators={("fixture_patch", 1): validate_patch}, checkers={("fixture", "1"): verify_session})
        store = SessionStore(out / "private-sessions")
        raw = b"original" if index == 0 else b"revised"
        ref = ArtifactRef(artifact_id=artifact_id, sha256=sha256(raw))
        source = Artifact(ref=ref, kind="other", media_type="text/plain",
                          size_bytes=len(raw), path="native/source.txt")
        scheduler.publish(source, raw, expected=previous)
        previous = ref
        tid = uuid4()
        task = TaskSpec(task_id=tid, project_id=project, stage="fixture",
            operation="fixture", operation_version="1", inputs=ArtifactSet(artifacts=(ref,)),
            grant=ToolGrant(task_id=tid, tools=TOOLS, read_files=("native/source.txt",),
                scratch_write_files=("scratch/patch.json",), network=profile.network),
            risk="low", preferred_tier="T2", preferred_profile_id=profile.profile_id,
            required_capabilities=("tool_calling",),
            budget=Budget(wall_seconds=args.seconds, tool_calls=args.tool_calls,
                          context_tokens=args.context, input_tokens=args.input_tokens,
                          output_tokens=args.output_tokens),
            checks=(CheckSpec(check_id="fixture", implementation_version="1"),),
            payload_schema="fixture_patch", payload_schema_version=1)
        scheduler.enqueue(task)
        claim = scheduler.claim()
        assert claim is not None
        if state is None:
            state = store.create(SessionScope.for_task(task, profile, role="power", workstream="recall-fixture"))
            instruction = INSTRUCTION.replace('exactly "updated"', 'exactly "'+decision+'"')
            instruction += "\nRemember this exact replacement_text as our engineering decision for the next task."
        else:
            state = store.inspect(state.session_id)
            instruction = INSTRUCTION.replace('exactly "updated"',
                "exactly the engineering decision (replacement_text) from the preceding accepted task")
            instruction += "\nThe source has been revised. Re-read it using the current task's ref. Do not reuse the old ref."
            assert decision not in instruction
        diagnostics = []
        def diagnostic(event):
            if len(diagnostics) < 128:
                diagnostics.append(event)
        from dataclasses import replace
        broker = ProbeBroker(scheduler, fixture_registry())
        runner = PiRunner(profile, replace(config, diagnostic=diagnostic), broker,
                          {("fixture", "1"): instruction})
        try:
            turn = asyncio.run(store.run(state.session_id, state.generation, runner, claim))
        except SessionError as exc:
            reports.append({"turn":index+1,"status":"blocked","failure_code":str(exc)})
            break
        checks = scheduler.attempt_checks(claim.attempt_id)
        reports.append({"turn":index+1,"status":turn.status,"result":turn.result.model_dump(mode="json"),
            "checkpoint_committed":turn.checkpoint_committed,"generation":turn.generation,
            "source":ref.model_dump(mode="json"),"checks":checks.model_dump(mode="json") if checks else None,
            "tool_audit":broker.audit(claim.attempt_id),"diagnostics":diagnostics})
        if not turn.checkpoint_committed:
            break
    assert state is not None
    final = store.inspect(state.session_id)
    success = len(reports) == 2 and all(t["status"] == "succeeded" for t in reports) and denied_old and final.turns == 2
    report = {"status":"succeeded" if success else "failed", "profile":profile.model_dump(mode="json"),
        "session_id":str(state.session_id),"generation":final.generation,"accepted_turns":final.turns,
        "transcript_sha256":final.transcript_sha256,"previous_token_denied":denied_old,"turns":reports}
    path = out / "report.json"
    path.write_text(json.dumps(report,indent=2)+"\n")
    print(path)
    print(json.dumps(report,indent=2))
    return 0 if success else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--persistent", action="store_true", help="Run the two-task persistent recall fixture (#43)")
    parser.add_argument("--model", default="nemotron-3.5-bolt:e4b")
    parser.add_argument("--digest", required=True)
    parser.add_argument("--ollama-version", required=True)
    parser.add_argument("--confirm-cloud-disabled", action="store_true", required=True)
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434")
    parser.add_argument("--node", type=Path, default=shutil.which("node"))
    parser.add_argument("--worker-dir", type=Path, default=Path(__file__).resolve().parents[1] / "pi-worker")
    parser.add_argument("--runtime-root", type=Path, action="append", default=[],
                        help="Extra trusted read-only runtime dependencies; Node executable is mounted automatically")
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--input-tokens", type=int, default=60000)
    parser.add_argument("--output-tokens", type=int, default=4096)
    parser.add_argument("--per-turn", type=int, default=512)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--max-requests", type=int, default=12)
    parser.add_argument("--tool-calls", type=int, default=10)
    args = parser.parse_args()
    if not args.node or not args.confirm_cloud_disabled:
        parser.error("Install Node.js >=22.19, Pi SDK and confirm Ollama cloud disabled")
    worker = args.worker_dir.resolve()
    if not (worker / "node_modules/@earendil-works/pi-coding-agent/package.json").is_file():
        parser.error("Install the pinned Pi worker dependencies first: npm ci --prefix pi-worker --ignore-scripts")
    binary = Path(args.node).resolve()
    isolation = BwrapIsolation(runtime_roots=(*args.runtime_root, worker))
    profile = ExecutionProfile(profile_id=uuid4(), engine="pi", engine_version=PI_VERSION,
        backend="ollama_local", backend_version=args.ollama_version, model=args.model,
        model_revision=args.digest, auth="none", billing="local_compute", network="loopback",
        tier="T2", capabilities=Capabilities(tool_calling=True, context_tokens=args.context))
    out = Path(tempfile.mkdtemp(prefix="cc-pi-session-smoke-" if args.persistent else "cc-pi-smoke-"))
    if args.persistent:
        return persistent_smoke(args, profile, out, PiConfig(binary, worker, isolation,
            endpoint=args.endpoint, cloud_disabled=True, per_turn=args.per_turn,
            max_requests=args.max_requests))
    scheduler = Scheduler(out / "db.sqlite3", out / "attempts",
        validators={("fixture_patch", 1): validate_patch}, checkers={("fixture", "1"): verify})
    source = Artifact(ref=ArtifactRef(artifact_id=uuid4(), sha256=sha256(SOURCE)),
        kind="other", media_type="text/plain", size_bytes=len(SOURCE), path="native/source.txt")
    id = uuid4()
    scheduler.publish(source, SOURCE)
    task = TaskSpec(task_id=id, project_id=uuid4(), stage="fixture", operation="fixture",
        operation_version="1", inputs=ArtifactSet(artifacts=(source.ref,)),
        grant=ToolGrant(task_id=id, tools=TOOLS, read_files=(source.path,),
                        scratch_write_files=("scratch/patch.json",), network=profile.network),
        risk="low", preferred_tier="T2", preferred_profile_id=profile.profile_id,
        required_capabilities=("tool_calling",),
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
    runner = PiRunner(profile, PiConfig(binary, worker, isolation, endpoint=args.endpoint,
        cloud_disabled=True, per_turn=args.per_turn, max_requests=args.max_requests,
        diagnostic=diagnostic), broker, {("fixture", "1"): INSTRUCTION})
    result = asyncio.run(runner.run(claim))
    status = scheduler.complete(result)
    checks = scheduler.attempt_checks(claim.attempt_id)
    report = {"status": status, "result": result.model_dump(mode="json"),
              "checks": checks.model_dump(mode="json") if checks else None,
              "events": scheduler.events(task.task_id), "tool_audit": broker.audit(claim.attempt_id),
              "diagnostics": diagnostics}
    path = out / "report.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    print(path)
    print(json.dumps({"status": status, "failure_code": result.failure_code,
                      "usage": result.provenance.usage.model_dump(mode="json"),
                      "tool_calls": [{"name": c.tool, "status": c.status} for c in result.provenance.tool_calls],
                      "diagnostics": diagnostics, "checks": report["checks"]}, indent=2))
    return 0 if status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
