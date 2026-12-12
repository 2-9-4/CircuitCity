#!/usr/bin/env python3
"""Run revision-pinned extraction evaluations through the local #5 runner.

Never contacts suppliers, verifies production applicability, or promotes facts.
"""
import argparse
import asyncio
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from statistics import median
from uuid import uuid5, NAMESPACE_URL

from circuitcity.agents.runner import DirectRunner, Operations
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, TaskSpec, ToolGrant
from circuitcity.parts.evaluation import load_cases, score
from circuitcity.parts.extraction import CHECK, OP, FactProposal, check_extraction, register_extraction
from circuitcity.providers.ollama import OllamaBackend
from circuitcity.workflow.scheduler import Scheduler

ROOT = Path(__file__).resolve().parents[1] / "tests/fixtures/datasheets"


def stable(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def atomic_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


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
    args = parser.parse_args()

    cases = load_cases(ROOT)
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
              "checker": CHECK.model_dump(mode="json"), "scoring_version": 1,
              "cases": [{**asdict(case), "excerpt_sha256": sha256(excerpt.encode())}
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
    for case, manufacturer, excerpt in cases:
        path = work / (case.id + ".json")
        if path.exists():
            rows.append(json.loads(path.read_text()))
            continue
        context = stable({"manufacturer": manufacturer, "mpn": case.mpn, "page": case.page,
                          "source_id": case.sha256, "name": case.question, "excerpt": excerpt})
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
        if result is not None and result.proposal is not None:
            try:
                raw = scheduler.read_artifact(result.proposal.payload)
                proposal = FactProposal.model_validate_json(OP.validate(raw), strict=True)
            except ValueError:
                pass
        judged = score(case, excerpt, proposal, accepted=status == "succeeded")
        row = {"id": case.id, "document": case.document, "page": case.page,
               "status": status, "expected_found": case.expected_found,
               "proposal": proposal.model_dump(mode="json") if proposal is not None else None,
               "usage": result.provenance.usage.model_dump(mode="json") if result is not None else None,
               "failure_code": result.failure_code if result is not None else None,
               **asdict(judged)}
        if status != "running":
            atomic_json(path, row)
        rows.append(row)
        print(f"{case.id}: {'PASS' if judged.correct else 'FAIL'} {judged.reasons}", flush=True)
    usages = [r["usage"] for r in rows if r["usage"] is not None]
    summary = {"run_id": run_id, "cases": len(rows), "correct": sum(r["correct"] for r in rows),
               "accuracy": sum(r["correct"] for r in rows) / len(rows),
               "false_assertions": sum(r["false_assertion"] for r in rows),
               "false_acceptances": sum(r["false_acceptance"] for r in rows),
               "scheduler_accepted": sum(r["status"] == "succeeded" for r in rows),
               "positive_cases": sum(r["expected_found"] for r in rows),
               "negative_cases": sum(not r["expected_found"] for r in rows),
               "negative_false_assertions": sum(not r["expected_found"] and r["false_assertion"] for r in rows),
               "usage": {key: {"reported": len(vals), "total": sum(vals),
                               "median": median(vals) if vals else None}
                         for key in ("input_tokens", "output_tokens", "elapsed_ms")
                         for vals in [[u[key] for u in usages if u[key] is not None]]},
               "qualification": "benchmark_only_not_production_qualified"}
    atomic_json(work / "report.json", {"summary": summary, "cases": rows})
    print(json.dumps(summary, indent=2))
    print(work / "report.json")
    return 0 if summary["correct"] == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
