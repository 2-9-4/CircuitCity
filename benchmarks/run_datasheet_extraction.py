#!/usr/bin/env python3
"""Opt-in local-only real datasheet extraction; no upstream HTTP requests."""
import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid5, NAMESPACE_URL

from circuitcity.agents.runner import DirectRunner, Operations
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget
from circuitcity.parts.evidence import EvidenceCache, PartIdentity
from circuitcity.parts.extraction import CHECK, check_extraction, prepare_extraction, register_extraction, store_proposal
from circuitcity.providers.ollama import OllamaBackend
from circuitcity.workflow.scheduler import Scheduler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manufacturer", required=True)
    parser.add_argument("--mpn", required=True)
    parser.add_argument("--source-id", required=True, help="Previously reviewed cached datasheet")
    parser.add_argument("--page", type=int, required=True)
    parser.add_argument("--fact", required=True)
    parser.add_argument("--excerpt-file", type=Path, required=True, help="Verbatim cached page excerpt")
    parser.add_argument("--work", type=Path, required=True, help="Persistent directory; reuse to resume")
    parser.add_argument("--knowledge-root", type=Path)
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
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    part = PartIdentity(args.manufacturer, args.mpn)
    cache = EvidenceCache(args.knowledge_root)
    profile_id = uuid5(NAMESPACE_URL, json.dumps([args.model, args.digest, args.version,
                                               args.context, args.endpoint]))
    profile = ExecutionProfile(profile_id=profile_id, engine="direct", engine_version="1",
        backend="ollama_local", backend_version=args.version, model=args.model,
        model_revision=args.digest, auth="none", billing="local_compute", network="loopback",
        tier="T1", capabilities=Capabilities(structured_output=True, context_tokens=args.context))
    ops = Operations()
    register_extraction(ops)
    scheduler = Scheduler(work / "state.sqlite3", work / "attempts", validators=ops.validators(),
                          checkers={(CHECK.check_id, CHECK.implementation_version): check_extraction})
    task = prepare_extraction(cache, scheduler, project_id=uuid5(NAMESPACE_URL, str(work)),
        part=part, source_id=args.source_id, page=args.page, name=args.fact,
        excerpt=args.excerpt_file.read_text(encoding="utf-8"), profile=profile,
        budget=Budget(wall_seconds=args.seconds, tool_calls=0, context_tokens=args.context,
                      input_tokens=args.input_tokens, output_tokens=args.output_tokens))
    scheduler.enqueue(task)
    if scheduler.status(task.task_id) == "succeeded":
        result = scheduler.accepted(task.task_id)
    elif scheduler.status(task.task_id) == "queued":
        claim = scheduler.claim()
        if claim is None or claim.spec.task_id != task.task_id:
            raise RuntimeError("Use a dedicated persistent workspace for this extraction")
        runner = DirectRunner(OllamaBackend(profile, endpoint=args.endpoint,
                            cloud_disabled=args.confirm_cloud_disabled), ops)
        result = asyncio.run(runner.run(claim))
        status = scheduler.complete(result)
        if status != "succeeded":
            print(json.dumps({"status": status, "failure_code": result.failure_code}))
            return 1
    else:
        print(json.dumps({"status": scheduler.status(task.task_id),
                          "detail": "Inspect persisted task; no automatic retries"}))
        return 1
    fact = store_proposal(cache, scheduler, task, result)
    print(json.dumps({"task_id": str(task.task_id), "fact_id": fact,
                     "proposal": json.loads(scheduler.read_artifact(result.proposal.payload)),
                     "eligibility": cache.eligibility(part, (args.fact,)).status,
                     "usage": result.provenance.usage.model_dump(mode="json")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
