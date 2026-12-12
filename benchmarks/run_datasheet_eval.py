#!/usr/bin/env python3
"""Run revision-pinned extraction evaluations through the local #5 runner.

Never contacts suppliers, verifies production applicability, or promotes facts.
"""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from statistics import median
from uuid import uuid4, uuid5, NAMESPACE_URL

from circuitcity.agents.runner import DirectRunner, Operations
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, TaskSpec, ToolGrant
from circuitcity.parts.evaluation import load_cases, score
from circuitcity.parts.extraction import (CHECK, OP, LineProposal, check_extraction,
                                          line_records, register_extraction, resolve_lines)
from circuitcity.providers.ollama import OllamaBackend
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
    "UNKNOWN_USAGE", "INVALID_USAGE",
})


def print_case(row, *, cached=False):
    label = "PASS" if row["correct"] else "FAIL"
    code = row.get("failure_code")
    detail = f" [{code}]" if code else ""
    origin = " (cached)" if cached else ""
    print(f"{row['id']}: {label}{detail} {tuple(row['reasons'])}{origin}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="Persistent workspace, reuse on resume")
    parser.add_argument("--model", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434")
    parser.add_argument("--confirm-cloud-disabled", action="store_true", required=True)
    parser.add_argument("--context", type=int, default=8192)
    parser.add_argument("--input-tokens", type=int, default=6144)
    parser.add_argument("--output-tokens", type=int, default=512)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--retry-no-proposal", action="store_true",
                        help="Explicitly retry terminal cases without proposals; retain original records")
    args = parser.parse_args()

    cases = load_cases(ROOT)
    document_parts = {e['id']: e['mpn'] for e in
                      json.loads((ROOT / 'manifest.json').read_text())['documents']}
    profile_id = uuid5(NAMESPACE_URL, stable([args.model, args.digest, args.version,
                                             args.endpoint, args.context]).decode())
    profile = ExecutionProfile(profile_id=profile_id, engine="direct", engine_version="1",
        backend="ollama_local", backend_version=args.version, model=args.model,
        model_revision=args.digest, auth="none", billing="local_compute", network="loopback",
        tier="T1", capabilities=Capabilities(structured_output=True, context_tokens=args.context))
    budget = Budget(wall_seconds=args.seconds, tool_calls=0, context_tokens=args.context,
                    input_tokens=args.input_tokens, output_tokens=args.output_tokens)
    backend = OllamaBackend(profile, endpoint=args.endpoint, cloud_disabled=args.confirm_cloud_disabled)
    ops = Operations()
    register_extraction(ops)
    runner = DirectRunner(backend, ops)
    config = {"profile": profile.model_dump(mode="json"), "budget": budget.model_dump(mode="json"),
              "operation": OP.version, "prompt": OP.instructions, "schema": OP.model.model_json_schema(),
              "checker": CHECK.model_dump(mode="json"), "scoring_version": 3,
              "cases": [{**asdict(case), "excerpt_sha256": sha256(excerpt.encode()),
                         "document_part": document_parts[case.document]}
                        for case, _, excerpt in cases]}
    run_id = hashlib.sha256(stable(config)).hexdigest()
    work = args.work.resolve() / run_id
    work.mkdir(parents=True, exist_ok=True)
    atomic_json(work / "config.json", config)
    scheduler = Scheduler(work / "state.sqlite3", work / "attempts", validators=ops.validators(),
                          checkers={(CHECK.check_id, CHECK.implementation_version): check_extraction})
    scheduler.recover()
    project = uuid5(NAMESPACE_URL, str(work))
    rows = []
    stop_code = None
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
        if stop_code is not None:
            # Reuse all other cached results, but do not issue further requests.
            if previous is not None:
                rows.append(previous)
                print_case(previous, cached=True)
            continue
        context = stable({"manufacturer": manufacturer, "mpn": case.mpn, "page": case.page,
                          "source_id": case.sha256, "name": case.question,
                          "document_part": document_parts[case.document], "lines": line_records(excerpt)})
        ref = ArtifactRef(artifact_id=uuid5(project, sha256(context)), sha256=sha256(context))
        input_path = "evidence/excerpt.json"
        scheduler.publish(Artifact(ref=ref, kind="evidence", media_type="application/json",
                                   size_bytes=len(context), path=input_path), context)
        task_id = uuid5(project, case.id + ":" + ref.sha256)
        task = TaskSpec(task_id=task_id, project_id=project, stage="evaluation",
                        operation=OP.operation, operation_version=OP.version,
                        inputs=ArtifactSet(artifacts=(ref,)),
                        grant=ToolGrant(task_id=task_id, read_files=(input_path,),
                                        scratch_write_files=(OP.output_path,), network="loopback"),
                        preferred_profile_id=profile.profile_id, risk="medium", preferred_tier="T1",
                        required_capabilities=("structured_output",), budget=budget, checks=(CHECK,),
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
        if status == "succeeded":
            result = scheduler.accepted(task_id)
        elif status == "queued":
            claim = scheduler.claim()
            if claim is None or claim.spec.task_id != task_id:
                raise RuntimeError("Unexpected claim in dedicated evaluation scheduler")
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
               "status": status, "expected_found": case.expected_found,
               "proposal": proposal.model_dump(mode="json") if proposal is not None else None,
               "decision": decision.model_dump(mode="json") if decision is not None else None,
               "usage": result.provenance.usage.model_dump(mode="json") if result is not None else None,
               "failure_code": result.failure_code if result is not None else None,
               **asdict(judged)}
        if status != "running":
            atomic_json(path, row)
        rows.append(row)
        print_case(row)
        if (row["failure_code"] in GLOBAL_FAILURES
                or (row["failure_code"] or "").startswith("OLLAMA_HTTP_ERROR_")):
            stop_code = row["failure_code"]
            print(f"Stopping new inference requests: {stop_code}", flush=True)
    usages = [r["usage"] for r in rows if r["usage"] is not None]
    valid = [r for r in rows if r["proposal"] is not None]
    summary = {"run_id": run_id, "cases": len(rows), "expected_cases": len(cases),
               "correct": sum(r["correct"] for r in rows),
               "accuracy": sum(r["correct"] for r in rows) / len(rows) if rows else None,
               "valid_proposals": len(valid),
               "proposal_accuracy": sum(r["correct"] for r in valid) / len(valid) if valid else None,
               "failure_codes": dict(Counter(r["failure_code"] for r in rows if r["failure_code"])),
               "stop_code": stop_code,
               "complete": len(rows) == len(cases),
               "false_assertions": sum(r["false_assertion"] for r in rows),
               "false_acceptances": sum(r["false_acceptance"] for r in rows),
               "scheduler_accepted": sum(r["status"] == "succeeded" for r in rows),
               "positive_cases": sum(r["expected_found"] for r in rows),
               "negative_cases": sum(not r["expected_found"] for r in rows),
               "positive_correct": sum(r["expected_found"] and r["correct"] for r in rows),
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
                         for key in ("input_tokens", "output_tokens", "elapsed_ms")
                         for vals in [[u[key] for u in usages if u[key] is not None]]},
               "qualification": "benchmark_only_not_production_qualified"}
    atomic_json(work / "report.json", {"summary": summary, "cases": rows})
    print(json.dumps(summary, indent=2))
    print(work / "report.json")
    return 0 if summary["correct"] == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
