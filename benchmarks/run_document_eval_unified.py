#!/usr/bin/env python3
"""Public-fixture-only unified document research benchmark. Local by default."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import closing
import json
import shutil
from pathlib import Path
import sys
import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from benchmarks import document_agent as agent
from benchmarks import api_cost
from benchmarks import document_unified as unified
from benchmarks import document_tasks as scheduling
from benchmarks import document_conversation as conversation
from benchmarks import document_pi_unified as pi
from circuitcity.agents.process import AgentError
from benchmarks import document_evidence_v3 as rules
from benchmarks import document_navigation as nav
from benchmarks import run_document_eval_docling as baseline
from benchmarks import run_document_eval_v2 as v2
from circuitcity.agents.isolation import verify_local
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.parts.evidence import extract_pdf_text
from circuitcity.providers.ollama import OllamaBackend

v1=v2.v1


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache",type=Path,required=True)
    p.add_argument("--pdf",type=Path,default=v1.ROOT/"pdfs/rp2040-datasheet.pdf")
    p.add_argument("--work",type=Path,required=True)
    p.add_argument("--provider",choices=("ollama","codex","openai","anthropic"),default="ollama")
    p.add_argument("--transport",choices=("structured","native"))
    p.add_argument("--model",required=True)
    p.add_argument("--digest")
    p.add_argument("--version")
    p.add_argument("--confirm-cloud-disabled",action="store_true")
    p.add_argument("--allow-paid-public-benchmark",action="store_true")
    p.add_argument("--confirm-remote-public-datasheet",action="store_true")
    p.add_argument("--auth-file",type=Path)
    p.add_argument("--reasoning",choices=("low","medium"),default="low")
    p.add_argument("--node",type=Path,default=shutil.which("node"))
    p.add_argument("--worker-dir",type=Path,default=Path(__file__).resolve().parents[1]/"pi-worker")
    p.add_argument("--runtime-root",type=Path,action="append",default=[])
    p.add_argument("--think",choices=("off","on"),default="off")
    p.add_argument("--steps",type=int,default=50,help="maximum provider requests per batch, including retries")
    p.add_argument("--context",type=int,default=65536)
    p.add_argument("--output-tokens",type=int,default=8192)
    p.add_argument("--seconds",type=int,default=900)
    p.add_argument("--turn-seconds",type=int,default=180)
    p.add_argument("--batch-id",action="append",default=[],help="Original batch ID or expanded task ID")
    p.add_argument("--granularity",choices=("batch","field","member"),default="batch")
    p.add_argument("--repair-from",type=Path,help="In member mode, select only outstanding members in a previous report")
    p.add_argument("--retry-failed",action="store_true")
    p.add_argument("--api-rates",help="JSON rates in USD per million tokens: input, cached_input, output, cache_write")
    args=p.parse_args()
    try:
        rates=api_cost.rate_card(args.provider,args.model,args.api_rates)
    except ValueError as exc:
        p.error(str(exc))
    if min(args.steps,args.context,args.output_tokens,args.seconds,args.turn_seconds)<1 or args.output_tokens>=args.context:
        p.error("Invalid limits")
    transport=args.transport or ("structured" if args.provider=="ollama" else "native")
    auth=None
    if args.provider=="codex":
        if (not args.confirm_remote_public_datasheet or not args.auth_file or
                args.allow_paid_public_benchmark or args.confirm_cloud_disabled or
                args.digest or args.version or transport!="native" or args.think!="off" or
                not args.batch_id or args.model!="gpt-6-luna"):
            p.error("Codex requires gpt-6-luna, explicit public-datasheet confirmation, private Pi OAuth file and batch selection")
        if not args.node:
            p.error("Node required")
        args.node=Path(args.node).resolve()
        args.worker_dir=args.worker_dir.resolve()
        args.runtime_root=[x.resolve() for x in args.runtime_root]
        if not (args.worker_dir/"node_modules/@earendil-works/pi-coding-agent/package.json").is_file():
            p.error("Run npm ci --prefix pi-worker --ignore-scripts --no-audit --no-fund")
        try:
            auth=pi.remote.read_auth(args.auth_file)
        except AgentError as exc:
            p.error(str(exc))
    elif args.confirm_remote_public_datasheet or args.auth_file or args.runtime_root:
        p.error("Pi OAuth options require --provider codex")
    elif args.provider=="ollama":
        if not args.digest or not args.version or not args.confirm_cloud_disabled or args.allow_paid_public_benchmark:
            p.error("Local execution requires digest/version and cloud-disabled confirmation")
    else:
        if not args.allow_paid_public_benchmark or args.confirm_cloud_disabled or args.digest or args.version:
            p.error("Cloud requires explicit --allow-paid-public-benchmark and no local credentials/options")
        if transport!="native" or args.think!="off":
            p.error("Cloud uses native tools with provider-default reasoning")
        if not args.batch_id:
            p.error("Cloud requires explicit --batch-id to bound paid requests")
    fixture=json.loads(v1.FIXTURE.read_text())
    contract=json.loads(v2.CONTRACT.read_text())
    source=fixture["source"]
    raw=args.pdf.read_bytes()
    if v1.digest(raw)!=source["sha256"]:
        p.error("Exact pinned public RP2040 PDF required")
    manifest,markdown=baseline.load_cache(args.cache,source)
    pages=[x.splitlines() for x in extract_pdf_text(raw)]
    if len(pages)!=len(markdown):
        p.error("Poppler and Docling page count mismatch")
    original=list(v1.batches(fixture,3))
    tasks=scheduling.plan(original,contract,args.granularity)
    if set(args.batch_id)-({t.id for t in tasks}|{t.parent for t in tasks}):
        p.error("Unknown batch or task ID")
    selected=[t for t in tasks if not args.batch_id or t.id in args.batch_id or t.parent in args.batch_id]
    if args.repair_from:
        if args.granularity!="member":
            p.error("--repair-from requires --granularity member")
        try:
            targets=scheduling.repair_targets(json.loads(args.repair_from.read_text()),
                {m for t in tasks for m in t.members})
        except (OSError,ValueError,KeyError,TypeError) as exc:
            p.error("Invalid repair report: "+str(exc))
        selected=[t for t in selected if t.members & targets]
    if not selected:
        p.error("No selected research tasks")
    jobs=[(t.id,t.questions) for t in tasks]
    by_id={t.id:t for t in tasks}
    selected_ids={t.id for t in selected}
    config={"fixture":fixture,"contract":contract,"cache":manifest,
        "page_text_sha256":v1.digest(v1.stable(pages)),
        "script_hashes":{Path(m.__file__).name:v1.digest(Path(m.__file__).read_bytes())
            for m in (v1,v2,baseline,agent,unified,conversation,rules,nav,scheduling,agent.retrieval,sys.modules[__name__])},
        "provider":args.provider,"model":args.model,"digest":args.digest,"version":args.version,
        "transport":transport,"thinking":args.think,"steps":args.steps,"context":args.context,
        "output_tokens":args.output_tokens,"seconds":args.seconds,"turn_seconds":args.turn_seconds,
        "system":unified.SYSTEM,"benchmark":"unified_v1","granularity":args.granularity}
    if args.provider=="codex":
        config.update(pi_version=pi.PI_VERSION,reasoning=args.reasoning,
            remote_identity="provider_model_alias_not_revision_pinned",
            pi_hashes={f.name:v1.digest(f.read_bytes()) for f in
                (Path(pi.__file__),Path(pi.remote.__file__),args.worker_dir/"worker.mjs",
                 args.worker_dir/"package-lock.json")})
    run_id=v1.digest(v1.stable(config))
    run=args.work.resolve()/run_id
    run.mkdir(parents=True,exist_ok=True)
    diagnostics=[]
    if args.provider=="ollama":
        profile=ExecutionProfile(profile_id=uuid5(NAMESPACE_URL,run_id),
            engine="direct",engine_version="1",backend="ollama_local",backend_version=args.version,
            model=args.model,model_revision=args.digest,auth="none",billing="local_compute",
            network="loopback",tier="T1",capabilities=Capabilities(
                structured_output=True,tool_calling=transport=="native",context_tokens=args.context))
        verify_local(profile,"http://127.0.0.1:11434",time.time()+30)
        backend=conversation.LocalConversation(OllamaBackend(profile,cloud_disabled=True,
            diagnostic=diagnostics.append))
    elif args.provider=="codex":
        backend=None
    else:
        backend=conversation.CloudConversation(args.provider,args.model,allow_paid=True)
    v1.write_json(run/"config.json",config)
    report=run/"report.json"
    rows=json.loads(report.read_text())["batches"] if report.exists() else []
    done={row["batch_id"] for row in rows if not args.retry_failed or row["status"]=="structurally_valid"}

    def save():
        cost={}
        if args.provider!="ollama":
            cost={"api_rate_card":rates,"api_cost_estimate":api_cost.summarize(rows,rates)}
            for row in rows:
                row["api_cost_estimate"]=api_cost.estimate(row,rates)
        combined=scheduling.aggregate(rows,contract)
        members=Counter(m["status"] for a in combined for m in a["members"].values())
        fields=Counter(a["status"] for a in combined)
        v1.write_json(report,{"schema_version":1,"benchmark":"docling_unified",
            "run_id":run_id,"status":"development_unscored","qualification":False,
            "provider":args.provider,"model":args.model,"transport":transport,
            "run_provenance":{
                "script_hashes":config["script_hashes"],
                "pi_hashes":config.get("pi_hashes",{}),
                "source_sha256":source["sha256"],
                "page_text_sha256":config["page_text_sha256"],
                "contract_sha256":v1.digest(v1.stable(contract)),
                "fixture_sha256":v1.digest(v1.stable(fixture)),
                "inference_settings":{k:config[k] for k in
                    ("thinking","steps","context","output_tokens","seconds","turn_seconds","reasoning","digest","version","pi_version")
                    if k in config}},
            "full_document_pages":len(pages),"expected_batches":len(jobs),
            "granularity":args.granularity,"selected_task_ids":sorted(selected_ids),
            "selected_tasks_complete":selected_ids.issubset({r["batch_id"] for r in rows}),
            "aggregated_answers":combined,
            "expected_fields":len({q["field_id"] for _,qs in jobs for q in qs}),
            "expected_members":sum(len(f["members"]) for f in contract["fields"].values()),
            "attempted_batches":len(rows),"structurally_valid_batches":sum(
                row["status"]=="structurally_valid" for row in rows),
            "complete":len(rows)==len(jobs),"field_status_counts":dict(fields),
            "member_status_counts":dict(members),"batches":rows,**cost})

    print(f"Selected {len(selected)} of {len(tasks)} research tasks ({args.granularity})",flush=True)
    print("Report:",report,flush=True)
    save()
    with closing(agent.Index(pages,markdown)) as index:
        for bid,questions in jobs:
            if bid in done or bid not in selected_ids:
                continue
            attempt=run/"attempts"/bid
            if attempt.exists():
                attempt=attempt.with_name(f"{bid}-retry-{uuid4().hex[:8]}")
            attempt.mkdir(parents=True,exist_ok=False)
            scope=by_id[bid]
            session=unified.UnifiedSession(index,questions,scope.contract,source)
            task={"part":source["mpn"],"questions":questions,
                  "requested_members":{q["field_id"]:scope.contract["fields"][q["field_id"]]["members"] for q in questions}}
            trace=[]
            diagnostics.clear()
            start=time.monotonic()
            row={"batch_id":bid,"parent_batch_id":scope.parent,"field_ids":[q["field_id"] for q in questions],
                 "attempt_directory":str(attempt.relative_to(run)),
                 "status":"running","answers":session.answers,"navigation":trace}

            def checkpoint(event=None):
                row["answers"]=session.answers
                row["raw_proposal"]=session.raw
                row["submissions"]=session.submissions
                row["supplied_spans"]=[{"page":s.page,"first_line":s.first,"last_line":s.last}
                    for s in session.reader.spans()]
                row["elapsed_ms"]=round((time.monotonic()-start)*1000)
                row["diagnostics"]=list(diagnostics)
                row["total_reported_usage"]={k:sum(e["usage"][k] for e in trace
                    if e.get("usage") and type(e["usage"].get(k)) is int)
                    for k in ("input_tokens","output_tokens","tool_calls")}
                row["usage_unreported_turns"]=sum(not e.get("usage") or
                    any(e["usage"].get(k) is None for k in ("input_tokens","output_tokens")) for e in trace)
                if args.provider=="codex":
                    meter=row.get("pi_metering") or {}
                    row["total_reported_usage"]={
                        "input_tokens":meter.get("input_tokens"),
                        "output_tokens":meter.get("output_tokens"),
                        "tool_calls":len(trace)}
                    row["usage_unreported_turns"]=0 if meter.get("complete") is True else None
                if args.provider!="ollama":
                    row["api_cost_estimate"]=api_cost.estimate(row,rates)
                v1.write_json(attempt/"status.json",row)
                if event:
                    calls=[c["name"] for c in event.get("calls",[])]
                    counts=Counter(m["status"] for a in session.answers for m in a["members"].values())
                    print(f"  {bid} step {event['step']}: {calls} {event.get('error','')} "
                          f"{dict(counts)}",flush=True)
            print(f"{bid}: start",flush=True)
            checkpoint()
            try:
                if args.provider=="codex":
                    stop,meter,proxy=asyncio.run(pi.run(args,session,task,auth,trace,checkpoint,diagnostics))
                    row["pi_metering"]=meter
                    row["proxy"]=proxy
                else:
                    stop=asyncio.run(unified.run(backend,session,task,transport=transport,
                        context=args.context,output=args.output_tokens,steps=args.steps,
                        deadline=start+args.seconds,thinking=args.think=="on",trace=trace,
                        on_event=checkpoint,turn_seconds=args.turn_seconds))
                row["navigation_stop"]=stop
                # A finished negative-control session can deliberately abstain.
                row["status"]="structurally_valid" if session.submissions or session.finished else "failed"
                if row["status"]=="failed":
                    row["failure_code"]=stop
            except AgentError as exc:
                row["navigation_stop"]=str(exc)
                row["failure_code"]=str(exc)
                row["status"]="failed"
            except KeyboardInterrupt:
                row["status"]="interrupted"
                checkpoint()
                raise
            finally:
                checkpoint()
            (attempt/"evidence.txt").write_text("\n\n".join(s.render() for s in session.reader.spans()))
            rows[:]=[x for x in rows if x["batch_id"]!=bid]
            rows.append(row)
            save()
            print(f"{bid}: {row['status']} {row['navigation_stop']} "
                  f"({len(trace)} requests, {row['elapsed_ms']} ms)",flush=True)
            if args.provider!="ollama":
                print("  "+api_cost.display(row["api_cost_estimate"]),flush=True)
    if args.provider!="ollama":
        print("Total: "+api_cost.display(api_cost.summarize(rows,rates)),flush=True)
    print(report,flush=True)
    return 0 if all(r["status"]=="structurally_valid" for r in rows) else 1


if __name__=="__main__":
    raise SystemExit(main())
