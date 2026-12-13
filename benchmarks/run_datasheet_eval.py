#!/usr/bin/env python3
"""Run revision-pinned extraction evaluations through local direct or Pi inference.

Never contacts suppliers, verifies production applicability, or promotes facts.
"""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import shutil
import platform
import subprocess

import httpx
from statistics import median
from uuid import uuid4, uuid5, NAMESPACE_URL

from circuitcity.agents.runner import DirectRunner, Operations
from circuitcity.agents.isolation import BwrapIsolation
from circuitcity.agents.pi_runner import PI_VERSION, PiConfig, PiRunner
from circuitcity.parts.pi_extraction import INSTRUCTION, TOOLS, datasheet_registry
from circuitcity.tools.registry import Broker
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, TaskSpec, ToolGrant
from circuitcity.contracts.routing import ExecutionRecipe, TaskFamily
from circuitcity.parts.evaluation import load_cases, score
from circuitcity.parts.extraction import (CHECK, OP, LineProposal, check_extraction,
                                          line_records, register_extraction, resolve_lines)
from circuitcity.providers.ollama import OllamaBackend, local_origin
from circuitcity.workflow.scheduler import Scheduler

ROOT = Path(__file__).resolve().parents[1] / "tests/fixtures/datasheets"


def stable(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def atomic_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


# These are profile/provider failures, not engineering errors in a particular case.
GLOBAL_FAILURES = frozenset({
    "PROFILE_NOT_ALLOWED", "UNSUPPORTED_DIRECT_CAPABILITY", "OPERATION_NOT_REGISTERED_OR_GRANTED",
    "EXPLICIT_TOKEN_LIMITS_REQUIRED", "OLLAMA_UNAVAILABLE", "OLLAMA_HTTP_ERROR",
    "OLLAMA_VERSION_CHANGED", "LOCAL_MODEL_NOT_INSTALLED", "MODEL_REVISION_CHANGED",
    "NONLOCAL_OR_UNSUPPORTED_MODEL", "INVALID_MODEL_LIST", "MODEL_IDENTITY_MISMATCH",
    "UNKNOWN_USAGE", "INVALID_USAGE", "PI_VERSION_MISMATCH", "PI_MODEL_UNAVAILABLE",
    "PI_TOOL_SET_MISMATCH", "PI_WORKER_RUNTIME_NOT_MOUNTED", "UNSAFE_RUNTIME_MOUNT",
    "CONFIG_OR_LAUNCH_FAILED", "PROFILE_OR_BUDGET_NOT_ALLOWED", "ISOLATION_UNAVAILABLE",
    "OLLAMA_UPSTREAM_HTTP_ERROR", "OLLAMA_PREFLIGHT_FAILED", "NONLOCAL_MODEL",
})


def print_case(row, *, cached=False):
    label = "PASS" if row["correct"] else "FAIL"
    code = row.get("failure_code")
    detail = f" [{code}]" if code else ""
    origin = " (cached)" if cached else ""
    print(f"{row['id']}: {label}{detail} {tuple(row['reasons'])}{origin}", flush=True)


def measurement_phase(endpoint, model, digest):
    """Observe model residency, not a controlled cold-cache experiment."""
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=2.0) as client:
            response = client.get(local_origin(endpoint) + "/api/ps")
            response.raise_for_status()
            if len(response.content) > 1024 * 1024:
                return "unknown"
            models = response.json()["models"]
            if not isinstance(models, list):
                return "unknown"
            return "warm" if any(isinstance(m, dict) and m.get("name", m.get("model")) == model
                                 and m.get("digest") == digest for m in models) else "cold"
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return "unknown"


def recipe_for_eval(profile, budget, runtime, args):
    # Hash source implementation as well as prompts/schemas/worker lock. The
    # evaluator and trusted registration must use exactly the same contract.
    root = Path(__file__).resolve().parents[1]
    common = ["circuitcity/agents/runner.py", "circuitcity/providers/ollama.py",
              "circuitcity/parts/extraction.py", "circuitcity/parts/evaluation.py",
              "circuitcity/workflow/scheduler.py", "circuitcity/contracts/tasks.py",
              "circuitcity/contracts/routing.py", "circuitcity/agents/routing.py",
              "benchmarks/run_datasheet_eval.py"]
    if profile.engine == "pi":
        common += ["circuitcity/agents/pi_runner.py", "circuitcity/agents/isolation.py",
                   "circuitcity/agents/process.py", "circuitcity/agents/netrelay.py",
                   "circuitcity/tools/registry.py", "circuitcity/tools/mcp.py",
                   "circuitcity/parts/pi_extraction.py"]
    contract = {"implementation_sha256": {p: sha256((root / p).read_bytes()) for p in common},
                "instruction": OP.instructions, "schema": OP.model.model_json_schema(),
                "checker": CHECK.model_dump(mode="json"), "runtime": runtime,
                "endpoint": local_origin(args.endpoint), "cloud_disabled": True,
                "measurement_class": args.hardware_label, "machine": platform.machine()}
    return ExecutionRecipe(
        family=TaskFamily(operation=OP.operation, operation_version=OP.version,
            payload_schema=OP.schema_name, payload_schema_version=OP.schema_version,
            checks=(CHECK,), risk="medium"),
        profile=profile, contract_digest=sha256(stable(contract)), budget=budget,
        tools=TOOLS if profile.engine == "pi" else (), read_paths=("evidence/datasheet_excerpt.json",),
        write_paths=(OP.output_path,),
        capabilities=("tool_calling",) if profile.engine == "pi" else ("structured_output",)), contract


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="Persistent workspace, reuse on resume")
    parser.add_argument("--engine", choices=("direct", "pi"), default="direct")
    parser.add_argument("--model", default="nemotron-3.5-bolt:e4b")
    parser.add_argument("--digest", required=True)
    parser.add_argument("--version", "--ollama-version", dest="version", required=True)
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434")
    parser.add_argument("--confirm-cloud-disabled", action="store_true", required=True)
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--input-tokens", type=int)
    parser.add_argument("--output-tokens", type=int,
                        help="Total generated tokens, including any thinking")
    parser.add_argument("--think", choices=("off", "on", "default"), default="off",
                        help="Direct Ollama only: request thinking off/on or omit the field")
    parser.add_argument("--node", type=Path, default=shutil.which("node"))
    parser.add_argument("--worker-dir", type=Path, default=Path(__file__).resolve().parents[1] / "pi-worker")
    parser.add_argument("--runtime-root", type=Path, action="append", default=[])
    parser.add_argument("--per-turn", type=int, default=512)
    parser.add_argument("--max-requests", type=int, default=12)
    parser.add_argument("--tool-calls", type=int, default=10)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--hardware-label", default="unspecified", help="Operator-defined measurement class, e.g. GPU/driver/host configuration")
    parser.add_argument("--measure-residency", action="store_true", help="Record whether the exact model was resident before each new case")
    parser.add_argument("--max-new-cases", type=int, help="Cap new inference attempts in this invocation; reuse cached results")
    parser.add_argument("--retry-no-proposal", action="store_true",
                        help="Explicitly retry terminal cases without proposals; retain original records")
    args = parser.parse_args()
    if args.max_new_cases is not None and args.max_new_cases < 1:
        parser.error("--max-new-cases must be positive")

    use_pi = args.engine == "pi"
    if args.input_tokens is None:
        args.input_tokens = 60000 if use_pi else 6144
    if args.output_tokens is None:
        args.output_tokens = 4096 if use_pi else 512
    if min(args.context, args.input_tokens, args.output_tokens) <= 0:
        parser.error("Context, input and output token budgets must be positive")
    if args.output_tokens >= args.context:
        parser.error("--output-tokens must be smaller than --context; input also needs context")
    if not use_pi and args.input_tokens + args.output_tokens > args.context:
        parser.error("Direct input + output budgets must fit --context; reduce either budget or increase context")
    if use_pi and args.think != "off":
        parser.error("--think currently applies only to direct inference; Pi has its own reasoning policy")
    runtime = {"thinking": args.think} if not use_pi else None
    if use_pi:
        worker = args.worker_dir.resolve()
        if not args.node or not (worker / "node_modules/@earendil-works/pi-coding-agent/package.json").is_file():
            parser.error("Use the installed Node and pinned Pi SDK from benchmarks/run_pi.py")
        node = Path(args.node).resolve()
        sdk = json.loads((worker / "node_modules/@earendil-works/pi-coding-agent/package.json").read_text())
        if sdk["version"] != PI_VERSION:
            parser.error("Installed Pi SDK does not match the runner pin")
        runtime = {"sdk_version": PI_VERSION, "node_version": subprocess.check_output(
                       [str(node), "--version"], text=True).strip(),
                   "worker_sha256": sha256((worker / "worker.mjs").read_bytes()),
                   "lock_sha256": sha256((worker / "package-lock.json").read_bytes()),
                   "per_turn": args.per_turn, "max_requests": args.max_requests,
                   "runtime_roots": [str(p.resolve()) for p in args.runtime_root],
                   "tool_calls": args.tool_calls, "instruction": INSTRUCTION,
                   "tool_schemas": {name: datasheet_registry().get(name).input_schema for name in TOOLS}}
    cases = load_cases(ROOT)
    document_parts = {e['id']: e['mpn'] for e in
                      json.loads((ROOT / 'manifest.json').read_text())['documents']}
    identity = [args.model, args.digest, args.version, args.endpoint, args.context]
    if use_pi:
        identity.extend(["pi", runtime])
    else:
        identity.extend(["direct", runtime])
    profile_id = uuid5(NAMESPACE_URL, stable(identity).decode())
    profile = ExecutionProfile(profile_id=profile_id, engine=args.engine,
        engine_version=PI_VERSION if use_pi else "1",
        backend="ollama_local", backend_version=args.version, model=args.model,
        model_revision=args.digest, auth="none", billing="local_compute", network="loopback",
        tier="T2" if use_pi else "T1", capabilities=Capabilities(
            tool_calling=True if use_pi else None, structured_output=None if use_pi else True,
            context_tokens=args.context))
    budget = Budget(wall_seconds=args.seconds, tool_calls=args.tool_calls if use_pi else 0, context_tokens=args.context,
                    input_tokens=args.input_tokens, output_tokens=args.output_tokens)
    ops = Operations()
    register_extraction(ops)
    config = {"profile": profile.model_dump(mode="json"), "budget": budget.model_dump(mode="json"),
              "operation": OP.version, "prompt": OP.instructions, "schema": OP.model.model_json_schema(),
              "checker": CHECK.model_dump(mode="json"), "scoring_version": 3,
              "cases": [{**asdict(case), "excerpt_sha256": sha256(excerpt.encode()),
                         "document_part": document_parts[case.document]}
                        for case, _, excerpt in cases]}
    if use_pi:
        config["pi_runtime"] = runtime
    recipe, contract = recipe_for_eval(profile, budget, runtime, args)
    config["routing_recipe"] = recipe.model_dump(mode="json")
    config["routing_contract"] = contract
    config["measurement"] = {"hardware_label": args.hardware_label,
                             "observe_residency": args.measure_residency}
    run_id = hashlib.sha256(stable(config)).hexdigest()
    work = args.work.resolve() / run_id
    work.mkdir(parents=True, exist_ok=True)
    atomic_json(work / "config.json", config)
    scheduler = Scheduler(work / "state.sqlite3", work / "attempts", validators=ops.validators(),
                          checkers={(CHECK.check_id, CHECK.implementation_version): check_extraction})
    diagnostics = []
    def diagnostic(event):
        if len(diagnostics) < 128:
            diagnostics.append(event)
    if use_pi:
        broker = Broker(scheduler, datasheet_registry())
        runner = PiRunner(profile, PiConfig(node, worker,
            BwrapIsolation(runtime_roots=(*args.runtime_root, worker)), endpoint=args.endpoint,
            cloud_disabled=args.confirm_cloud_disabled, per_turn=args.per_turn,
            max_requests=args.max_requests, diagnostic=diagnostic), broker,
            {(OP.operation, OP.version): INSTRUCTION})
    else:
        runner = DirectRunner(OllamaBackend(profile, endpoint=args.endpoint,
                             cloud_disabled=args.confirm_cloud_disabled, diagnostic=diagnostic,
                             thinking=args.think), ops)
    scheduler.recover()
    project = uuid5(NAMESPACE_URL, str(work))
    rows = []
    stop_code = None
    new_cases = 0
    for case, manufacturer, excerpt in cases:
        path = work / (case.id + ".json")
        previous = json.loads(path.read_text()) if path.exists() else None
        retry = bool(args.retry_no_proposal and previous is not None
                     and previous["proposal"] is None
                     and previous["status"] in ("failed", "blocked", "cancelled", "stale"))
        if previous is not None and not retry:
            rows.append(previous)
            print_case(previous, cached=True)
            continue
        if stop_code is not None or (args.max_new_cases is not None and new_cases >= args.max_new_cases):
            # Reuse all other cached results, but do not issue further requests.
            if previous is not None:
                rows.append(previous)
                print_case(previous, cached=True)
            continue
        context = stable({"manufacturer": manufacturer, "mpn": case.mpn, "page": case.page,
                          "source_id": case.sha256, "name": case.question,
                          "document_part": document_parts[case.document], "lines": line_records(excerpt)})
        ref = ArtifactRef(artifact_id=uuid5(project, sha256(context)), sha256=sha256(context))
        input_path = "evidence/datasheet_excerpt.json"
        scheduler.publish(Artifact(ref=ref, kind="evidence", media_type="application/json",
                                   size_bytes=len(context), path=input_path), context)
        task_id = uuid5(project, case.id + ":" + ref.sha256)
        task = TaskSpec(task_id=task_id, project_id=project, stage="evaluation",
                        operation=OP.operation, operation_version=OP.version,
                        inputs=ArtifactSet(artifacts=(ref,)),
                        grant=ToolGrant(task_id=task_id, tools=TOOLS if use_pi else (), read_files=(input_path,),
                                        scratch_write_files=(OP.output_path,), network="loopback"),
                        preferred_profile_id=profile.profile_id, risk="medium", preferred_tier=profile.tier,
                        required_capabilities=("tool_calling",) if use_pi else ("structured_output",), budget=budget, checks=(CHECK,),
                        payload_schema=OP.schema_name, payload_schema_version=OP.schema_version)
        scheduler.enqueue(task)
        status = scheduler.status(task_id)
        if retry and status in ("failed", "blocked", "cancelled", "stale"):
            history = work / "history"
            history.mkdir(exist_ok=True)
            atomic_json(history / f"{case.id}-{uuid4().hex}.json", previous)
            scheduler.revise(task)
            status = scheduler.status(task_id)
        result = None
        phase = "unknown"
        diagnostics.clear()
        if status == "succeeded":
            result = scheduler.accepted(task_id)
        elif status == "queued":
            claim = scheduler.claim()
            if claim is None or claim.spec.task_id != task_id:
                raise RuntimeError("Unexpected claim in dedicated evaluation scheduler")
            new_cases += 1
            if args.measure_residency:
                phase = measurement_phase(args.endpoint, args.model, args.digest)
            result = asyncio.run(runner.run(claim))
            status = scheduler.complete(result)
        # Failed or interrupted attempts are not automatically retried; preserve state.
        proposal = None
        decision = None
        resolution_error = False
        if result is not None and result.proposal is not None:
            try:
                raw = scheduler.read_artifact(result.proposal.payload)
                decision = LineProposal.model_validate_json(OP.validate(raw), strict=True)
                proposal = resolve_lines(decision, excerpt, case.page)
            except ValueError:
                resolution_error = decision is not None
        judged = score(case, excerpt, proposal, accepted=status == "succeeded",
                       source_locator=proposal.locator if proposal and proposal.found else None)
        if resolution_error:
            from circuitcity.parts.evaluation import Score
            judged = Score(False, bool(decision.found), False, ("invalid_source_lines",))
        row = {"id": case.id, "document": case.document, "page": case.page,
               "status": status, "expected_found": case.expected_found, "phase": phase,
               "proposal": proposal.model_dump(mode="json") if proposal is not None else None,
               "decision": decision.model_dump(mode="json") if decision is not None else None,
               "usage": result.provenance.usage.model_dump(mode="json") if result is not None else None,
               "failure_code": result.failure_code if result is not None else None,
               "tool_calls": [c.model_dump(mode="json") for c in result.provenance.tool_calls]
                             if result is not None else [],
               "diagnostics": list(diagnostics),
               "tool_audit": list(broker.audit(result.provenance.attempt_id))
                             if use_pi and result is not None else [],
               **asdict(judged)}
        if status != "running":
            atomic_json(path, row)
        rows.append(row)
        print_case(row)
        if not use_pi and row["failure_code"]:
            for event in diagnostics:
                if event.get("component") in ("direct_ollama", "direct_generation"):
                    print("  " + json.dumps(event, sort_keys=True), flush=True)
        if row["failure_code"] == "OLLAMA_UPSTREAM_HTTP_ERROR":
            for event in diagnostics:
                if event.get("code") == "OLLAMA_UPSTREAM_HTTP_ERROR":
                    print(f"  Ollama HTTP status: {event.get('http_status')}", flush=True)
        if (row["failure_code"] in GLOBAL_FAILURES
                or (row["failure_code"] or "").startswith("OLLAMA_HTTP_ERROR_")):
            stop_code = row["failure_code"]
            print(f"Stopping new inference requests: {stop_code}", flush=True)
    usages = [r["usage"] for r in rows if r["usage"] is not None]
    valid = [r for r in rows if r["proposal"] is not None]
    # Diagnostic only: a conditions mismatch is still a strict failure.
    condition_only = [r for r in rows if r["reasons"] == ["wrong_conditions"]
                      or r["reasons"] == ("wrong_conditions",)]
    core_positive = [r for r in rows if r["expected_found"] and
                     (r["correct"] or r in condition_only)]
    summary = {"run_id": run_id, "cases": len(rows), "expected_cases": len(cases),
               "correct": sum(r["correct"] for r in rows),
               "accuracy": sum(r["correct"] for r in rows) / len(rows) if rows else None,
               "valid_proposals": len(valid),
               "proposal_accuracy": sum(r["correct"] for r in valid) / len(valid) if valid else None,
               "failure_codes": dict(Counter(r["failure_code"] for r in rows if r["failure_code"])),
               "stop_code": stop_code,
               "complete": len(rows) == len(cases), "new_attempts": new_cases,
               "false_assertions": sum(r["false_assertion"] for r in rows),
               "false_acceptances": sum(r["false_acceptance"] for r in rows),
               "scheduler_accepted": sum(r["status"] == "succeeded" for r in rows),
               "positive_cases": sum(r["expected_found"] for r in rows),
               "negative_cases": sum(not r["expected_found"] for r in rows),
               "positive_correct": sum(r["expected_found"] and r["correct"] for r in rows),
               "positive_value_and_evidence_correct": len(core_positive),
               "condition_only_mismatches": len(condition_only),
               "missing_submissions": sum(r["failure_code"] == "MISSING_SUBMISSION" for r in rows),
               "negative_correct": sum(not r["expected_found"] and r["correct"] for r in rows),
               "positive_recall": (sum(r["expected_found"] and r["correct"] for r in rows)
                                   / sum(r["expected_found"] for r in rows)
                                   if any(r["expected_found"] for r in rows) else None),
               "negative_accuracy": (sum(not r["expected_found"] and r["correct"] for r in rows)
                                     / sum(not r["expected_found"] for r in rows)
                                     if any(not r["expected_found"] for r in rows) else None),
               "negative_false_assertions": sum(not r["expected_found"] and r["false_assertion"] for r in rows),
               "usage": {key: {"reported": len(vals), "total": sum(vals),
                               "median": median(vals) if vals else None}
                         for key in ("input_tokens", "output_tokens", "elapsed_ms", "tool_calls")
                         for vals in [[u[key] for u in usages if u[key] is not None]]},
               "qualification": "benchmark_only_not_production_qualified",
               "contains_explicit_retries": any((work / "history").glob("*.json"))}
    atomic_json(work / "report.json", {"summary": summary, "cases": rows})
    print(json.dumps(summary, indent=2))
    print(work / "report.json")
    return 0 if summary["correct"] == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
