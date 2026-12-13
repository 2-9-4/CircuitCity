#!/usr/bin/env python3
"""V3 fixed questionnaire, unit-aware evidence screening and bounded recovery."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
import inspect
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from uuid import NAMESPACE_URL, uuid5

from pydantic import ValidationError

from benchmarks import run_document_eval_v2 as v2
from benchmarks import document_evidence_v3 as rules
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.parts.evidence import extract_pdf_text
from circuitcity.providers.base import BackendError, ChatRequest
from circuitcity.providers.ollama import OllamaBackend

v1=v2.v1
CONTRACT=v2.CONTRACT
response_model=v2.response_model
parse_response=v2.parse_response
SYSTEM=v2.SYSTEM+"""
For quantity members cite the actual number with its physical unit, not a register
encoding. For supply bounds cite the actual domain data row and its min/max header,
plus the operating or absolute-rating heading. Do not fill min/max from nominal
values, regulator settings or stress ratings. Leave unsupported bounds null.
For clock limits preserve each documented alternate and its voltage as a typed
column. For recovery answer only the explicitly requested members; no new fields.
"""

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work",type=Path)
    p.add_argument("--pdf",type=Path,default=v1.ROOT/"pdfs/rp2040-datasheet.pdf")
    p.add_argument("--model",default="nemotron-3.5-bolt:e4b")
    p.add_argument("--digest",required=True)
    p.add_argument("--version",required=True)
    p.add_argument("--confirm-cloud-disabled",action="store_true",required=True)
    p.add_argument("--think",choices=("on","off","default"),default="on")
    p.add_argument("--context",type=int,default=16384)
    p.add_argument("--input-tokens",type=int,default=12288)
    p.add_argument("--output-tokens",type=int,default=4096)
    p.add_argument("--evidence-bytes",type=int,default=24000)
    p.add_argument("--batch-size",type=int,default=3)
    p.add_argument("--seconds",type=int,default=180)
    p.add_argument("--max-new-batches",type=int)
    p.add_argument("--no-recovery",action="store_true",help="Disable bounded second pass for ablation")
    args=p.parse_args()
    if (min(args.context,args.input_tokens,args.output_tokens,args.evidence_bytes,args.seconds)<1
        or args.input_tokens+args.output_tokens>args.context or not 1<=args.batch_size<=7
        or (args.max_new_batches is not None and args.max_new_batches<1)):
        p.error("Positive budgets required, input + output <= context, batch size 1..7")
    fixture=json.loads(v1.FIXTURE.read_text())
    contract=json.loads(CONTRACT.read_text())
    source=fixture["source"]
    raw=args.pdf.read_bytes()
    if v1.digest(raw)!=source["sha256"]:
        p.error("PDF revision differs from questionnaire pin")
    pages=[x.splitlines() for x in extract_pdf_text(raw)]
    if len(pages)!=source["physical_pages"] or source["allowed_pages"]!={"first":1,"last":len(pages)}:
        p.error("Full pinned PDF required")
    jobs=list(v1.batches(fixture,args.batch_size))
    if set(contract["fields"])!={q["field_id"] for _,qs in jobs for q in qs}:
        p.error("Member contract does not match questionnaire")
    models={bid:response_model(qs,contract) for bid,qs in jobs}
    config={"fixture":fixture,"contract":contract,"script_sha256":v1.digest(Path(__file__).read_bytes()),
            "v1_helpers_sha256":v1.digest(Path(v1.__file__).read_bytes()),
            "v2_helpers_sha256":v1.digest(Path(v2.__file__).read_bytes()),
            "v3_rules_sha256":v1.digest(Path(rules.__file__).read_bytes()),
            "backend_sha256":v1.digest(Path(inspect.getfile(OllamaBackend)).read_bytes()),
            "page_text_sha256":v1.digest(v1.stable(pages)),"model":args.model,"model_revision":args.digest,
            "ollama_version":args.version,"think":args.think,"context":args.context,
            "input_budget":args.input_tokens,"output_budget":args.output_tokens,
            "evidence_bytes":args.evidence_bytes,"batch_size":args.batch_size,"seconds":args.seconds,
            "recovery":not args.no_recovery,"max_calls_per_batch":1 if args.no_recovery else 2,
            "system":SYSTEM,"retrieval":"table_context_fts5_v3",
            "schemas":{bid:m.model_json_schema() for bid,m in models.items()},
            "cloud_disabled_operator_attested":True}
    run_id=v1.digest(v1.stable(config))
    work=args.work or Path(tempfile.mkdtemp(prefix="circuitcity-document-v3-",dir="/tmp"))
    run=work/run_id
    run.mkdir(parents=True,exist_ok=True)
    cp=run/"config.json"
    if cp.exists() and json.loads(cp.read_text())!=config:
        p.error("Existing run config differs")
    v1.write_json(cp,config)
    report_path=run/"report.json"
    rows=json.loads(report_path.read_text())["batches"] if report_path.exists() else []
    by_id={r["batch_id"]:r for r in rows}
    profile=ExecutionProfile(profile_id=uuid5(NAMESPACE_URL,run_id),engine="direct",
        engine_version="1",backend="ollama_local",backend_version=args.version,
        model=args.model,model_revision=args.digest,auth="none",billing="local_compute",
        network="loopback",tier="T1",capabilities=Capabilities(structured_output=True,context_tokens=args.context))
    diagnostics=[]
    backend=OllamaBackend(profile,cloud_disabled=True,thinking=args.think,diagnostic=diagnostics.append)

    async def call(user,schema):
        return await asyncio.wait_for(backend.chat(ChatRequest(system=SYSTEM,user=user,schema=schema,
            context_tokens=args.context,input_tokens=args.input_tokens,output_tokens=args.output_tokens)),
            timeout=args.seconds)

    def save():
        counts={}
        fields={}
        for row in rows:
            for answer in row.get("answers",[]):
                state=answer["status"]
                fields[state]=fields.get(state,0)+1
                for member in answer["members"].values():
                    state=member["status"]
                    counts[state]=counts.get(state,0)+1
        v1.write_json(report_path,{"schema_version":3,"run_id":run_id,"status":"development_unscored",
            "qualification":False,"full_document_pages":len(pages),"expected_fields":23,
            "expected_members":sum(len(f["members"]) for f in contract["fields"].values()),
            "expected_batches":len(jobs),"attempted_batches":len(rows),
            "structurally_valid_batches":sum(r["status"]=="structurally_valid" for r in rows),
            "field_status_counts":fields,"member_status_counts":counts,"complete":len(rows)==len(jobs),
            "contains_explicit_retries":False,
            "max_calls_per_batch":config["max_calls_per_batch"],
            "first_pass_only":args.no_recovery,
            "recovery_batches":sum(len(r["attempts"])>1 for r in rows),
            "inference_calls":sum(len(r["attempts"]) for r in rows),"batches":rows})

    print(f"Full document: {len(pages)} pages; {len(jobs)} fixed batches\nReport: {report_path}",flush=True)
    with closing(sqlite3.connect(":memory:")) as db:
        v1.index_pages(db,pages)
        new=0
        for bid,questions in jobs:
            if bid in by_id:
                print(f"{bid}: {by_id[bid]['status']} (cached)",flush=True)
                continue
            if args.max_new_batches is not None and new>=args.max_new_batches:
                break
            row={"batch_id":bid,"field_ids":[q["field_id"] for q in questions],"answers":[],"attempts":[]}
            spans,traces=rules.candidate_spans(db,pages,questions,contract,args.evidence_bytes)
            stop=False
            for n in range(2 if not args.no_recovery else 1):
                if n==0:
                    qs,sub,model=questions,contract,models[bid]
                else:
                    qs,sub=rules.recovery_plan(row["answers"],questions,contract)
                    if not qs:
                        break
                    spans,traces=rules.candidate_spans(db,pages,qs,sub,args.evidence_bytes,
                                                     previous=spans,recovery=True)
                    model=response_model(qs,sub)
                schema=model.model_json_schema()
                user=json.dumps({"part":source["mpn"],"questions":qs,
                    "requested_members":{q["field_id"]:sub["fields"][q["field_id"]]["members"] for q in qs}},
                    ensure_ascii=False)+"\n\nSOURCE SPANS\n"+"\n\n".join(s.render() for s in spans)
                diagnostics.clear()
                start=time.monotonic()
                attempt={"attempt":n+1,"phase":"initial" if n==0 else "recovery",
                         "requested_members":{q["field_id"]:list(sub["fields"][q["field_id"]]["members"]) for q in qs},
                         "retrieval":traces,"supplied_spans":[{"page":s.page,"first_line":s.first,"last_line":s.last} for s in spans],
                         "prompt_bytes":len(user.encode())+len(SYSTEM.encode()),"schema_bytes":len(v1.stable(schema))}
                try:
                    reply=asyncio.run(call(user,schema))
                    attempt["usage"]=reply.usage.model_dump(mode="json")
                    inp,out=reply.usage.input_tokens,reply.usage.output_tokens
                    if inp is None or out is None or inp>args.input_tokens or out>args.output_tokens:
                        raise ValueError("MISSING_OR_OVER_BUDGET_USAGE")
                    response=parse_response(reply.content,model)
                    answers=rules.reconstruct(response,qs,sub,spans,pages,source)
                    attempt["answers"]=answers
                    attempt["status"]="structurally_valid"
                    if n==0:
                        row["answers"]=answers
                    else:
                        row["answers"],attempt["merge_changes"]=rules.merge_recovery(
                            row["answers"],answers,contract)
                except BackendError as exc:
                    attempt.update(status="failed",failure_code=str(exc))
                    stop=str(exc)!="INCOMPLETE_GENERATION"
                except asyncio.TimeoutError:
                    attempt.update(status="failed",failure_code="TIMEOUT")
                    stop=True
                except ValidationError:
                    attempt.update(status="failed",failure_code="INVALID_RESPONSE_SCHEMA")
                except ValueError as exc:
                    attempt.update(status="failed",failure_code=str(exc))
                attempt["elapsed_ms"]=round((time.monotonic()-start)*1000)
                attempt["diagnostics"]=list(diagnostics)
                row["attempts"].append(attempt)
                if attempt["status"]!="structurally_valid":
                    break
            row["status"]=row["attempts"][0]["status"]
            row["failure_code"]=row["attempts"][0].get("failure_code")
            row["elapsed_ms"]=sum(a["elapsed_ms"] for a in row["attempts"])
            row["recovery_failure_code"]=row["attempts"][1].get("failure_code") if len(row["attempts"])>1 else None
            rows.append(row)
            new+=1
            save()
            print(f"{bid}: {row['status']} {row['failure_code'] or ''} ({len(row['attempts'])} calls, {row['elapsed_ms']} ms)",flush=True)
            if stop:
                break
    save()
    print(report_path)
    return 0 if len(rows)==len(jobs) and all(r["status"]=="structurally_valid" for r in rows) else 1


if __name__=="__main__":
    raise SystemExit(main())
