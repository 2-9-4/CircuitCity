#!/usr/bin/env python3
"""Multi-step document navigation over existing verified Docling caches."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sys
import time
from uuid import NAMESPACE_URL, uuid5

from benchmarks import run_document_eval_v3 as v3
from benchmarks import run_document_eval_docling as baseline
from benchmarks import document_agent as agent
from benchmarks import document_navigation as nav
from benchmarks import run_document_eval_v2 as v2
from benchmarks import document_evidence_v3 as rules
from benchmarks import run_document_eval_v4 as v4
from circuitcity.agents.isolation import verify_local
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.parts.evidence import extract_pdf_text
from circuitcity.providers.base import BackendError, ChatRequest
from circuitcity.providers.ollama import OllamaBackend

v1 = v2.v1
ORIGIN = "http://127.0.0.1:11434"
SYSTEM = v4.FINAL_SYSTEM + """
Source lines are authoritative. Table interpretations are optional layout hints
attached to a matching original line ID, not independent evidence. Do not invent
line IDs. Use [] for no conditions, never [""] or ["[]"]. Do not infer min/max
from a nominal value or treat absolute ratings as operating limits.
"""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--pdf", type=Path, default=v1.ROOT / "pdfs/rp2040-datasheet.pdf")
    p.add_argument("--work", type=Path)
    p.add_argument("--model")
    p.add_argument("--digest")
    p.add_argument("--version")
    p.add_argument("--confirm-cloud-disabled", action="store_true")
    p.add_argument("--steps", type=int, default=24)
    p.add_argument("--fieldwise", action="store_true", help="one navigation session per questionnaire field")
    p.add_argument("--think", choices=("off", "on"), default="off")
    p.add_argument("--context", type=int, default=65536)
    p.add_argument("--output-tokens", type=int, default=8192)
    p.add_argument("--seconds", type=int, default=900)
    p.add_argument("--batch-id", action="append", default=[])
    args = p.parse_args()
    fixture = json.loads(v1.FIXTURE.read_text())
    contract = json.loads(v2.CONTRACT.read_text())
    source = fixture["source"]
    raw = args.pdf.read_bytes()
    if v1.digest(raw) != source["sha256"]:
        p.error("Exact pinned public RP2040 PDF required")
    if not (args.work and args.model and args.digest and args.version and args.confirm_cloud_disabled):
        p.error("Inference requires work/model/digest/version/--confirm-cloud-disabled")
    if min(args.context,args.output_tokens,args.steps,args.seconds) < 1 or args.output_tokens >= args.context:
        p.error("Invalid budgets")
    manifest, markdown = baseline.load_cache(args.cache, source)
    pages = [x.splitlines() for x in extract_pdf_text(raw)]
    if len(pages) != len(markdown):
        p.error("Poppler and Docling page count mismatch")
    jobs = list(v1.batches(fixture, 3))
    if args.fieldwise:
        jobs=[(f"{bid}-{q['field_id']}",[q]) for bid,qs in jobs for q in qs]
    if set(args.batch_id) - {bid for bid, _ in jobs}:
        p.error("Unknown batch ID")
    config = {
        "fixture": fixture, "contract": contract, "docling_cache": manifest,
        "page_text_sha256": v1.digest(v1.stable(pages)),
        "script_hashes": {Path(m.__file__).name: v1.digest(Path(m.__file__).read_bytes())
                          for m in (v1,v2,v3,v4,rules,baseline,agent,nav,agent.retrieval,sys.modules[__name__])},
        "model": args.model, "digest": args.digest, "version": args.version,
        "engine": "structured_action", "steps":args.steps, "fieldwise":args.fieldwise,
        "thinking": args.think,
        "context": args.context, "output_tokens": args.output_tokens, "seconds": args.seconds,
        "retrieval": "agentic_docling_v2", "system": SYSTEM, "navigation_system":agent.SYSTEM,
    }
    run_id = v1.digest(v1.stable(config))
    run = args.work.resolve() / run_id
    run.mkdir(parents=True, exist_ok=True)
    profile = ExecutionProfile(profile_id=uuid5(NAMESPACE_URL, run_id),
        engine="direct", engine_version="1", backend="ollama_local", backend_version=args.version,
        model=args.model, model_revision=args.digest, auth="none", billing="local_compute",
        network="loopback", tier="T1",
        capabilities=Capabilities(structured_output=True,context_tokens=args.context))
    diagnostics = []
    backend = OllamaBackend(profile, cloud_disabled=True, thinking=args.think, diagnostic=diagnostics.append)
    verify_local(profile, ORIGIN, time.time()+30)
    v1.write_json(run/"config.json", config)
    report_path = run/"report.json"
    rows = json.loads(report_path.read_text())["batches"] if report_path.exists() else []
    done = {row["batch_id"] for row in rows}

    def save():
        members = Counter(m["status"] for row in rows for a in row["answers"] for m in a["members"].values())
        fields = Counter(a["status"] for row in rows for a in row["answers"])
        v1.write_json(report_path, {
            "schema_version": 1, "benchmark": "docling_agentic", "run_id": run_id,
            "status": "development_unscored", "qualification": False,
            "engine": "structured_action", "model": args.model, "full_document_pages": len(pages),
            "docling_tables": manifest["tables"], "docling_pictures": manifest["pictures"],
            "expected_fields": sum(len(qs) for _,qs in jobs),
            "expected_members": sum(len(f["members"]) for f in contract["fields"].values()),
            "expected_batches": len(jobs), "attempted_batches": len(rows),
            "structurally_valid_batches": sum(r["status"]=="structurally_valid" for r in rows),
            "field_status_counts": dict(fields), "member_status_counts": dict(members),
            "complete": len(rows)==len(jobs), "batches": rows,
        })

    print(f"Report: {report_path}", flush=True)
    with closing(agent.Index(pages,markdown)) as index:
        for bid,questions in jobs:
            if bid in done or (args.batch_id and bid not in args.batch_id):
                continue
            attempt=run/"attempts"/bid
            attempt.mkdir(parents=True,exist_ok=True)
            start=time.monotonic()
            deadline=start+args.seconds
            diagnostics.clear()
            session=agent.Session(index)
            task={"part":source["mpn"],"questions":questions,
                  "requested_members":{q["field_id"]:contract["fields"][q["field_id"]]["members"] for q in questions}}
            row={"batch_id":bid,"field_ids":[q["field_id"] for q in questions],
                 "status":"failed","answers":[],"usage":None,"navigation":[],
                 "attempt_directory":str(attempt.relative_to(run))}
            try:
                # Reserve time for final extraction, not a token quota.
                nav_deadline=deadline-min(120,args.seconds/4)
                def on_step(record):
                    action=record.get("action",{})
                    result=record.get("result",{})
                    print(f"  {bid} step {record['step']}: "
                          f"{action.get('tool','invalid')} {action.get('arguments',{})} "
                          f"{result.get('error',record.get('error',''))}",flush=True)
                    v1.write_json(attempt/"navigation.json",row["navigation"])
                row["navigation_stop"]=asyncio.run(agent.navigate(
                    backend,session,task,context=args.context,output=args.output_tokens,
                    steps=args.steps,deadline=nav_deadline,trace=row["navigation"],on_step=on_step))
                print(f"  {bid} navigation stop: {row['navigation_stop']}",flush=True)
                spans=session.spans()
                row["supplied_spans"]=[{"page":s.page,"first_line":s.first,"last_line":s.last} for s in spans]
                if not spans:
                    raise ValueError("NO_READ_EVIDENCE" if row["navigation_stop"]=="MODEL_FINISHED"
                                     else "NAVIGATION_"+row["navigation_stop"])
                evidence="\n\n".join(s.render() for s in spans)
                (attempt/"evidence.txt").write_text(evidence)
                row["evidence_sha256"]=v1.digest(evidence.encode())
                model=v2.response_model(questions,contract)
                hints={}
                for event in row["navigation"]:
                    for hint in event.get("result",{}).get("layout_hints",[]):
                        hints[agent.dump(hint)]=hint
                user=agent.dump(task)+"\n\nSOURCE SPANS\n"+evidence
                if hints:
                    user+="\n\nOPTIONAL LAYOUT HINTS (not independently citable)\n"+agent.dump(list(hints.values()))
                async def extract():
                    return await asyncio.wait_for(backend.chat(ChatRequest(
                        system=SYSTEM,user=user,schema=v4.final_schema(model),
                        context_tokens=args.context,input_tokens=args.context-args.output_tokens,
                        output_tokens=args.output_tokens)),max(0.01,deadline-time.monotonic()))
                reply=asyncio.run(extract())
                row["usage"]=reply.usage.model_dump(mode="json")
                i,o=reply.usage.input_tokens,reply.usage.output_tokens
                if i is None or o is None or i>args.context-args.output_tokens or o>args.output_tokens:
                    raise ValueError("MISSING_OR_OVER_CONTEXT_USAGE")
                # Public fixture only. Preserve parsed pre-normalization values.
                raw_response=v2.parse_response(reply.content,model)
                row["raw_proposal"]=raw_response.model_dump(mode="json")
                response=agent.normalized_response(reply.content,model)
                row["answers"]=nav.reject_text_placeholders(rules.reconstruct(
                    response,questions,contract,spans,pages,source))
                row["status"]="structurally_valid"
            except asyncio.TimeoutError:
                row["failure_code"]="TIMEOUT"
            except BackendError as exc:
                row["failure_code"]=str(exc)
            except ValueError as exc:
                row["failure_code"]=str(exc) if type(exc) is ValueError else "INVALID_RESPONSE_SCHEMA"
            finally:
                v1.write_json(attempt/"navigation.json",row["navigation"])
            all_usage=[e["usage"] for e in row["navigation"] if e.get("usage") is not None]
            if row["usage"] is not None:
                all_usage.append(row["usage"])
            row["total_reported_usage"]={key:sum(u[key] for u in all_usage)
                if all(type(u.get(key)) is int for u in all_usage) and all_usage else None
                for key in ("input_tokens","output_tokens")}
            row["elapsed_ms"] = round((time.monotonic()-start)*1000)
            row["diagnostics"] = list(diagnostics)
            rows.append(row)
            save()
            print(f"{bid}: {row['status']} {row.get('failure_code','')} "
                  f"({len(row['navigation'])} steps, {row['elapsed_ms']} ms)", flush=True)
    save()
    print(report_path)
    return 0 if len(rows)==len(jobs) and all(r["status"]=="structurally_valid" for r in rows) else 1




if __name__ == "__main__":
    raise SystemExit(main())
