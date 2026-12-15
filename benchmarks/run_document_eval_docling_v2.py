#!/usr/bin/env python3
"""Section/table Docling retrieval ablation over existing verified caches."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time
from uuid import NAMESPACE_URL, uuid5

from benchmarks import run_document_eval_v3 as v3
from benchmarks import run_document_eval_docling as baseline
from benchmarks import document_docling_retrieval as retrieval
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
    p.add_argument("--recover", action="store_true", help="one additional targeted call per batch")
    p.add_argument("--deterministic", action="store_true", help="screen explicit supply table rows classically")
    p.add_argument("--think", choices=("off", "on"), default="off")
    p.add_argument("--context", type=int, default=16384)
    p.add_argument("--input-tokens", type=int, default=12288)
    p.add_argument("--output-tokens", type=int, default=4096)
    p.add_argument("--evidence-bytes", type=int, default=18000)
    p.add_argument("--max-pages", type=int, default=8)
    p.add_argument("--seconds", type=int, default=180)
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
    if min(args.context,args.input_tokens,args.output_tokens,args.evidence_bytes,
           args.max_pages,args.seconds) < 1 or args.input_tokens + args.output_tokens > args.context:
        p.error("Invalid budgets")
    manifest, markdown = baseline.load_cache(args.cache, source)
    pages = [x.splitlines() for x in extract_pdf_text(raw)]
    if len(pages) != len(markdown):
        p.error("Poppler and Docling page count mismatch")
    jobs = list(v1.batches(fixture, 3))
    if set(args.batch_id) - {bid for bid, _ in jobs}:
        p.error("Unknown batch ID")
    config = {
        "fixture": fixture, "contract": contract, "docling_cache": manifest,
        "page_text_sha256": v1.digest(v1.stable(pages)),
        "script_hashes": {Path(m.__file__).name: v1.digest(Path(m.__file__).read_bytes())
                          for m in (v1,v2,v3,v4,rules,baseline,retrieval,sys.modules[__name__])},
        "model": args.model, "digest": args.digest, "version": args.version,
        "engine": "native", "recover": args.recover, "deterministic": args.deterministic,
        "thinking": args.think,
        "context": args.context, "input_tokens": args.input_tokens, "output_tokens": args.output_tokens,
        "evidence_bytes": args.evidence_bytes, "max_pages": args.max_pages, "seconds": args.seconds,
        "retrieval": "docling_section_table_rr_v2", "system": SYSTEM,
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
            "schema_version": 1, "benchmark": "docling_v2", "run_id": run_id,
            "status": "development_unscored", "qualification": False,
            "engine": "native", "model": args.model, "full_document_pages": len(pages),
            "docling_tables": manifest["tables"], "docling_pictures": manifest["pictures"],
            "expected_fields": sum(len(qs) for _,qs in jobs),
            "expected_members": sum(len(f["members"]) for f in contract["fields"].values()),
            "expected_batches": len(jobs), "attempted_batches": len(rows),
            "structurally_valid_batches": sum(r["status"]=="structurally_valid" for r in rows),
            "field_status_counts": dict(fields), "member_status_counts": dict(members),
            "complete": len(rows)==len(jobs), "batches": rows,
        })

    print(f"Report: {report_path}", flush=True)
    with closing(sqlite3.connect(":memory:")) as db:
        passages = retrieval.build_index(db, markdown, pages)
        for bid, questions in jobs:
            if bid in done or (args.batch_id and bid not in args.batch_id):
                continue
            attempt = run/"attempts"/bid
            attempt.mkdir(parents=True, exist_ok=False)
            start = time.monotonic()
            spans, evidence, traces = retrieval.retrieve(db, passages, pages, questions, contract,
                                             args.evidence_bytes, args.max_pages)
            model = v2.response_model(questions, contract)
            user = json.dumps({"part":source["mpn"],"questions":questions,
                "requested_members":{q["field_id"]:contract["fields"][q["field_id"]]["members"]
                                     for q in questions}}, ensure_ascii=False) + "\n\n" + evidence
            schema = v4.final_schema(model)
            row = {"batch_id":bid,"field_ids":[q["field_id"] for q in questions],
                "status":"failed","answers":[],"usage":None,"retrieval":traces,
                "supplied_spans":[{"page":s.page,"first_line":s.first,"last_line":s.last} for s in spans],
                "prompt_bytes":len(user.encode())+len(SYSTEM.encode()),
                "evidence_sha256":v1.digest(evidence.encode()),
                "schema_bytes":len(v1.stable(schema)),
                "retrieval_elapsed_ms":round((time.monotonic()-start)*1000)}
            diagnostics.clear()
            deadline = time.monotonic()+args.seconds
            def extract(qs, spec, selected, text, phase):
                if not selected:
                    raise ValueError("NO_RETRIEVED_EVIDENCE")
                wire = v2.response_model(qs,spec)
                schema = v4.final_schema(wire)
                prompt = json.dumps({"part":source["mpn"],"questions":qs,
                    "requested_members":{q["field_id"]:spec["fields"][q["field_id"]]["members"]
                                         for q in qs}},ensure_ascii=False)+"\n\n"+text
                (attempt/f"{phase}-evidence.txt").write_text(text)
                record = {"phase":phase,"evidence_sha256":v1.digest(text.encode()),
                          "prompt_bytes":len(prompt.encode())+len(SYSTEM.encode()),
                          "supplied_spans":[{"page":s.page,"first_line":s.first,"last_line":s.last} for s in selected]}
                row.setdefault("calls",[]).append(record)
                t = time.monotonic()
                async def call():
                    return await asyncio.wait_for(backend.chat(ChatRequest(
                        system=SYSTEM,user=prompt,schema=schema,context_tokens=args.context,
                        input_tokens=args.input_tokens,output_tokens=args.output_tokens)),
                        timeout=max(0.01,deadline-time.monotonic()))
                if deadline <= time.monotonic():
                    raise ValueError("BATCH_DEADLINE")
                try:
                    reply = asyncio.run(call())
                    record["usage"] = reply.usage.model_dump(mode="json")
                    i,o = reply.usage.input_tokens,reply.usage.output_tokens
                    if i is None or o is None or i>args.input_tokens or o>args.output_tokens:
                        raise ValueError("MISSING_OR_OVER_BUDGET_USAGE")
                    response = v2.parse_response(reply.content,wire)
                    record["status"] = "structurally_valid"
                    return rules.reconstruct(response,qs,spec,selected,pages,source)
                finally:
                    record["elapsed_ms"] = round((time.monotonic()-t)*1000)

            try:
                row["answers"] = extract(questions,contract,spans,evidence,"initial")
                row["usage"] = row["calls"][0]["usage"]
                row["initial_answers"] = row["answers"]
                if args.deterministic:
                    domains = [d["domain"] for a in row["answers"] if a["field_id"]=="supply_domains"
                               for d in a["members"]["domains"].get("value") or []]
                    t0 = retrieval.deterministic_supply(questions,contract,spans,pages,source,domains)
                    row["deterministic_candidates"] = t0
                    # Merge only non-conflicting additions; keep LLM baseline.
                    row["answers"],row["deterministic_changes"] = rules.merge_recovery(
                        row["answers"],t0,contract)
                row["status"] = "structurally_valid"
                if args.recover:
                    qs,spec = rules.recovery_plan(row["answers"],questions,contract)
                    if qs:
                        try:
                            selected,text,trace = retrieval.retrieve(db,passages,pages,qs,spec,
                                args.evidence_bytes,args.max_pages,previous=spans)
                            row["recovery_retrieval"] = trace
                            second = extract(qs,spec,selected,text,"recovery")
                            row["recovery_answers"] = second
                            row["answers"],row["recovery_changes"] = rules.merge_recovery(
                                row["answers"],second,contract)
                        except (asyncio.TimeoutError, BackendError, ValueError) as exc:
                            row["recovery_failure"] = type(exc).__name__
            except asyncio.TimeoutError:
                row["failure_code"] = "TIMEOUT"
            except BackendError as exc:
                row["failure_code"] = str(exc)
            except ValueError as exc:
                row["failure_code"] = str(exc) if type(exc) is ValueError else "INVALID_RESPONSE_SCHEMA"
            row["elapsed_ms"] = round((time.monotonic()-start)*1000)
            row["diagnostics"] = list(diagnostics)
            rows.append(row)
            save()
            print(f"{bid}: {row['status']} {row.get('failure_code','')} "
                  f"({len(spans)} spans, {row['elapsed_ms']} ms)", flush=True)
    save()
    print(report_path)
    return 0 if len(rows)==len(jobs) and all(r["status"]=="structurally_valid" for r in rows) else 1



if __name__ == "__main__":
    raise SystemExit(main())
