#!/usr/bin/env python3
"""V4 structured questionnaire with genuine, broker-scoped Pi document navigation.

Development experiment only. Production routing and acceptance remain local-only.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import shutil
import tempfile
import time
from uuid import uuid4

from benchmarks import document_navigation as nav
from benchmarks import document_evidence_v3 as rules
from benchmarks import run_document_eval_v3 as v3
from benchmarks import codex_document_proxy as remote
from circuitcity.agents import isolation as gateway_module
from circuitcity.providers import ollama as ollama_module
from circuitcity.agents.isolation import BwrapIsolation, local_gateway, verify_local
from circuitcity.agents.pi_runner import PI_VERSION, PiConfig, build_launch, parse_worker
from circuitcity.agents.process import AgentError, execute
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, CheckSpec, TaskSpec, ToolGrant
from circuitcity.parts.evidence import extract_pdf_text
from circuitcity.tools.mcp import host_bridge
from circuitcity.tools.registry import Broker
from circuitcity.workflow.scheduler import Scheduler

v1=v3.v1
v2=v3.v2
INSTRUCTION=v3.SYSTEM+"""
Start with the supplied chapter-level contents; get_contents_v1 can repeat it.
Use get_section_v1 for relevant headings and
table captions, then read_section_v1, read_table_v1 or read_page_v1 for actual
text. search_document_v1 is a navigation aid, not evidence. Follow referenced
sections where needed. Read the actual numbered lines before citing them.
Use short focused reads to conserve the context and tool budget. Only the
assigned questionnaire fields may be answered. Stop after submit_result_v1.
Use JSON null for unresolved members, never a string such as "null" or "N/A".
No shell, web, other documents, project modifications, or task creation.
"""


def batch(args,doc,source,questions,contract,profile,auth,batch_dir):
    model=v2.response_model(questions,contract)
    manifest=v1.stable({"source":source,"page_text_sha256":v1.digest(v1.stable(doc.pages)),
                       "fields":[q["field_id"] for q in questions],
                       "schema_sha256":v1.digest(v1.stable(model.model_json_schema()))})
    # A private scheduler/broker lease is used for capabilities only. This is an
    # unapproved development result, never an accepted production TaskResult.
    batch_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
    sch=Scheduler(batch_dir/"db.sqlite3",batch_dir/"attempts",
                  validators={(nav.SCHEMA,nav.SCHEMA_VERSION):lambda raw:v2.parse_response(raw.decode(),model)})
    ref=ArtifactRef(artifact_id=uuid4(),sha256=v1.digest(manifest))
    artifact=Artifact(ref=ref,kind="evidence",media_type="application/json",size_bytes=len(manifest),path=nav.INPUT_PATH)
    sch.publish(artifact,manifest)
    tid=uuid4()
    spec=TaskSpec(task_id=tid,project_id=uuid4(),stage="document_eval",operation=nav.OPERATION,
                  operation_version=nav.VERSION,inputs=ArtifactSet(artifacts=(ref,)),
                  grant=ToolGrant(task_id=tid,tools=nav.TOOLS,read_files=(nav.INPUT_PATH,),
                      scratch_write_files=(nav.OUTPUT_PATH,),network="loopback" if profile else "offline"),
                  risk="medium",preferred_tier="T2",required_capabilities=("tool_calling",),
                  budget=Budget(wall_seconds=args.seconds,tool_calls=args.tool_calls,context_tokens=args.context,
                                input_tokens=args.input_tokens,output_tokens=args.output_tokens),
                  checks=(CheckSpec(check_id="development_only",implementation_version="1"),),
                  payload_schema=nav.SCHEMA,payload_schema_version=nav.SCHEMA_VERSION)
    sch.enqueue(spec,approval_required=True)
    claim=sch.claim(task_id=tid)
    assert claim is not None
    navigation=nav.Navigation(doc,tid,ref,manifest,model,max_bytes=args.document_bytes)
    wire=getattr(args,"submission_wire","nested")
    broker=Broker(sch,navigation.registry(submission_wire=wire))
    events=[]
    start=time.monotonic()
    result={"status":"failed","answers":[],"usage":None}
    token=broker.open(claim.attempt_id)
    gateway=None
    proxy_stats=None
    try:
        with ExitStack() as stack:
            control=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="cc-pi-doc-",dir="/tmp")))
            socket=stack.enter_context(host_bridge(broker))
            roots=(args.worker_dir,*args.runtime_root)
            if any(sch.db.is_relative_to(root) or sch.work.is_relative_to(root) for root in roots):
                raise AgentError("UNSAFE_RUNTIME_MOUNT")
            iso=BwrapIsolation(runtime_roots=roots)
            conf=PiConfig(args.node,args.worker_dir,iso,cloud_disabled=profile is not None,
                          per_turn=args.per_turn,max_requests=args.max_requests)
            prompt=INSTRUCTION+"\n"+json.dumps({
                "part":source["mpn"],"document_id":source["document_id"],
                "contents":doc.children(None),"questions":questions,
                "requested_members":{q["field_id"]:contract["fields"][q["field_id"]]["members"] for q in questions}},
                ensure_ascii=False)
            if wire=="json-string":
                prompt+="\nSubmission transport: call submit_result_v1 with exactly one string argument named json_text. Its contents must be the complete JSON object matching the schema below. Quote every JSON key. Use JSON null, not a string. No markdown fences. The tool argument itself is a string, not a nested object.\n"+json.dumps(model.model_json_schema(),ensure_ascii=False,separators=(",",":"))
            launch=build_launch(conf,control,socket,token,args.model,args.context,args.per_turn,
                                prompt,nav.TOOLS)
            if profile:
                cfg=json.loads(launch.prompt)
                cfg["benchmarkTrace"]=True
                launch=replace(launch,prompt=json.dumps(cfg).encode())
                gateway=stack.enter_context(local_gateway(control/"ollama.sock",profile,conf.endpoint,
                    grants=nav.TOOLS,input_limit=args.input_tokens,output_limit=args.output_tokens,
                    per_turn=args.per_turn,max_requests=args.max_requests,deadline=claim.deadline,
                    diagnostic=events.append,required_context=args.context))
                wrapped=iso.wrap(launch,control,socket,profile)
            else:
                # The only network route is the same isolated loopback relay
                # leading to an exact-destination HTTPS CONNECT proxy.
                proxy_stats=stack.enter_context(remote.codex_proxy(control/"ollama.sock",claim.deadline))
                agentdir=control/"home"/".pi"
                agentdir.mkdir(mode=0o700)
                auth_path=agentdir/"auth.json"
                auth_path.touch(mode=0o600,exist_ok=False)
                auth_path.write_text(json.dumps(auth))
                cfg=json.loads(launch.prompt)
                cfg.update(benchmarkProvider="openai-codex",thinking=args.thinking,
                    maxRequests=args.max_requests,inputLimit=args.input_tokens,outputLimit=args.output_tokens)
                env=dict(launch.env,HTTP_PROXY="http://127.0.0.1:11434",HTTPS_PROXY="http://127.0.0.1:11434",
                         NODE_USE_ENV_PROXY="1",PI_TELEMETRY="0")
                launch=replace(launch,env=env,prompt=json.dumps(cfg).encode())
                wrapped=iso.wrap_document_benchmark_proxy(launch,control,socket)
            out=asyncio.run(execute(wrapped,max(0,claim.deadline-time.time()),None,
                        lambda:broker.revoke(claim.attempt_id),diagnostic=events.append))
            if profile:
                obj=json.loads(out)
                result["pi_tool_trace"]=obj.get("toolTrace",[])
                if gateway.failure:
                    raise AgentError(gateway.failure)
                if obj.get("code")=="PI_NO_PROGRESS":
                    raise AgentError("PI_NO_PROGRESS")
                parse_worker(out)
                if gateway.requests==0 or gateway.requests!=gateway.completed:
                    raise AgentError("UNKNOWN_USAGE")
                verify_local(profile,conf.endpoint,claim.deadline)
            else:
                obj=json.loads(out)
                meter=obj.get("metering",{})
                result["usage"]={"input_tokens":meter.get("input_tokens"),"output_tokens":meter.get("output_tokens"),
                    "cached_input_tokens":meter.get("cached_input_tokens"),"requests":meter.get("requests"),
                    "complete":meter.get("complete"),"cost_usd_micros":None}
                if (obj.get("version")!=PI_VERSION or obj.get("ok") is not True):
                    code=obj.get("code")
                    raise AgentError(code if code in {"PI_BUDGET_EXCEEDED","PI_MODEL_UNAVAILABLE",
                        "PI_INFERENCE_FAILED","PI_GENERATION_TRUNCATED","PI_BROKER_UNAVAILABLE",
                        "PI_TOOL_SET_MISMATCH","PI_SDK_ERROR"} else "PI_REMOTE_WORKER_FAILED")
                if (meter.get("complete") is not True or not all(type(meter.get(k)) is int and meter[k]>=0
                    for k in ("requests","input_tokens","output_tokens","cached_input_tokens"))
                    or not 0<meter["requests"]<=args.max_requests
                    or meter["input_tokens"]>args.input_tokens or meter["output_tokens"]>args.output_tokens):
                    raise AgentError("REMOTE_USAGE_UNKNOWN_OR_OVER_BUDGET")
            submitted=broker.submission(claim.attempt_id)
            if submitted is None:
                raise AgentError("MISSING_SUBMISSION")
            proposal,artifacts=submitted
            if len(artifacts)!=1 or artifacts[0].ref!=proposal.payload or artifacts[0].path!=nav.OUTPUT_PATH:
                raise AgentError("INVALID_SEALED_PROPOSAL")
            raw=(sch.work/str(claim.attempt_id)/nav.OUTPUT_PATH).read_bytes()
            if not artifacts[0].matches(raw):
                raise AgentError("SEALED_PROPOSAL_CHANGED")
            response=v2.parse_response(raw.decode(),model)
            result["answers"]=nav.reject_text_placeholders(rules.reconstruct(
                response,questions,contract,navigation.spans(),doc.pages,source))
            result["status"]="structurally_valid"
    except AgentError as exc:
        result["failure_code"]=str(exc)
    except (OSError,ValueError,TypeError,KeyError):
        result["failure_code"]="CONFIG_OR_RESPONSE_INVALID"
    finally:
        broker.revoke(claim.attempt_id)
        if gateway:
            known=gateway.requests>0 and gateway.requests==gateway.completed
            result["usage"]={"input_tokens":gateway.input_tokens if known else None,
                "output_tokens":gateway.output_tokens if known else None,
                "requests":gateway.requests,"complete":known,"cost_usd_micros":0,
                "completed_requests":gateway.completed,"known_input_tokens":gateway.input_tokens,
                "known_output_tokens":gateway.output_tokens}
        result.update(elapsed_ms=round((time.monotonic()-start)*1000),
            tool_audit=broker.audit(claim.attempt_id),navigation=navigation.trace,
            delivered_bytes=navigation.bytes,
            supplied_spans=[{"page":s.page,"first_line":s.first,"last_line":s.last} for s in navigation.spans()],
            diagnostics=events,proxy=proxy_stats)
        sch.cancel(tid)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--provider",choices=("ollama","codex"),default="ollama")
    p.add_argument("--work",type=Path)
    p.add_argument("--pdf",type=Path,default=v1.ROOT/"pdfs/rp2040-datasheet.pdf")
    p.add_argument("--model")
    p.add_argument("--digest")
    p.add_argument("--version")
    p.add_argument("--confirm-cloud-disabled",action="store_true")
    p.add_argument("--confirm-remote-public-datasheet",action="store_true")
    p.add_argument("--auth-file",type=Path)
    p.add_argument("--thinking",choices=("low","medium"),default="low",help="Codex only; local Pi uses off")
    p.add_argument("--node",type=Path,default=shutil.which("node"))
    p.add_argument("--worker-dir",type=Path,default=Path(__file__).resolve().parents[1]/"pi-worker")
    p.add_argument("--runtime-root",type=Path,action="append",default=[])
    p.add_argument("--context",type=int,default=16384)
    p.add_argument("--input-tokens",type=int,default=150000,help="Aggregate per batch")
    p.add_argument("--output-tokens",type=int,default=12000,help="Aggregate per batch")
    p.add_argument("--per-turn",type=int,default=4096)
    p.add_argument("--tool-calls",type=int,default=14)
    p.add_argument("--max-requests",type=int,default=16)
    p.add_argument("--document-bytes",type=int,default=30000)
    p.add_argument("--seconds",type=int,default=240)
    p.add_argument("--batch-size",type=int,default=3)
    p.add_argument("--max-new-batches",type=int)
    p.add_argument("--batch-id",action="append",default=[],help="Run only named original batches; no rebatching")
    p.add_argument("--submission-wire",choices=("nested","json-string"),default="nested")
    args=p.parse_args()
    if not args.node or min(args.context,args.input_tokens,args.output_tokens,args.per_turn,args.tool_calls,
            args.max_requests,args.document_bytes,args.seconds)<1 or not 1<=args.batch_size<=7:
        p.error("Positive budgets and installed Node required")
    if args.per_turn>=args.context or args.per_turn>args.output_tokens or args.max_requests>32 or args.tool_calls>32:
        p.error("Invalid per-turn, context or call limit")
    if args.max_new_batches is not None and args.max_new_batches<1:
        p.error("Positive batch limit required")
    args.node=Path(args.node).resolve()
    args.worker_dir=args.worker_dir.resolve()
    args.runtime_root=[r.resolve() for r in args.runtime_root]
    if not (args.worker_dir/"node_modules/@earendil-works/pi-coding-agent/package.json").is_file():
        p.error("Run npm ci --prefix pi-worker --ignore-scripts --no-audit --no-fund")
    profile=None
    auth=None
    if args.provider=="ollama":
        if not args.confirm_cloud_disabled or not args.digest or not args.version or args.confirm_remote_public_datasheet or args.auth_file:
            p.error("Local requires digest, daemon version and --confirm-cloud-disabled only")
        args.model=args.model or "nemotron-3.5-bolt:e4b"
        profile=ExecutionProfile(profile_id=uuid4(),engine="pi",engine_version=PI_VERSION,
            backend="ollama_local",backend_version=args.version,model=args.model,model_revision=args.digest,
            auth="none",billing="local_compute",network="loopback",tier="T2",
            capabilities=Capabilities(tool_calling=True,context_tokens=args.context))
        from circuitcity.providers.ollama import DIGEST,local_model
        if not DIGEST.fullmatch(args.digest) or not local_model(args.model):
            p.error("Pinned local model required")
    else:
        if not args.confirm_remote_public_datasheet or not args.auth_file or args.confirm_cloud_disabled or args.digest or args.version:
            p.error("Codex requires explicit remote confirmation and private Pi OAuth file; no local flags")
        args.model=args.model or "gpt-6-luna"
        if args.model!="gpt-6-luna":
            p.error("Remote experiment permits only GPT-6 Luna")
        try:
            auth=remote.read_auth(args.auth_file)
        except AgentError as exc:
            p.error(str(exc))
    fixture=json.loads(v1.FIXTURE.read_text())
    contract=json.loads(v3.CONTRACT.read_text())
    source=fixture["source"]
    raw=args.pdf.read_bytes()
    if v1.digest(raw)!=source["sha256"]:
        p.error("Only the exact pinned public RP2040 PDF is authorized")
    pages=[p.splitlines() for p in extract_pdf_text(raw)]
    if len(pages)!=source["physical_pages"]:
        p.error("PDF page count mismatch")
    doc=nav.Document(pages)
    jobs=list(v1.batches(fixture,args.batch_size))
    if set(args.batch_id)-{bid for bid,_ in jobs}:
        p.error("Unknown --batch-id for the selected batch size")
    sources=[Path(__file__),Path(nav.__file__),Path(remote.__file__),Path(v3.__file__),
             Path(v2.__file__),Path(v1.__file__),Path(rules.__file__),
             Path(gateway_module.__file__),Path(ollama_module.__file__),
             args.worker_dir/"worker.mjs",args.worker_dir/"package-lock.json"]
    config={"fixture":fixture,"contract":contract,"provider":args.provider,"model":args.model,
        "model_revision":args.digest,"ollama_version":args.version,"pi_version":PI_VERSION,
        "thinking":args.thinking if not profile else "off",
        "submission_wire":args.submission_wire,
        "context":args.context,"input_tokens":args.input_tokens,"output_tokens":args.output_tokens,
        "per_turn":args.per_turn,"tool_calls":args.tool_calls,"max_requests":args.max_requests,
        "document_bytes":args.document_bytes,"seconds":args.seconds,"batch_size":args.batch_size,
        "page_text_sha256":v1.digest(v1.stable(pages)),"sources":{s.name:v1.digest(s.read_bytes()) for s in sources},
        "remote_authorized":args.provider=="codex","cloud_disabled_operator_attested":bool(profile),
        "remote_identity":"provider_model_alias_not_revision_pinned" if not profile else None,
        "instruction":INSTRUCTION,"tools":nav.TOOLS}
    # JSON serializable tuple normalization before comparison on resume.
    config=json.loads(v1.stable(config))
    run_id=v1.digest(v1.stable(config))
    work=args.work or Path(tempfile.mkdtemp(prefix="circuitcity-document-v4-",dir="/tmp"))
    run=work/run_id
    run.mkdir(parents=True,exist_ok=True,mode=0o700)
    cp=run/"config.json"
    if cp.exists() and json.loads(cp.read_text())!=config:
        p.error("Run configuration differs")
    v1.write_json(cp,config)
    v1.write_json(run/"outline.json",{"source":source,"sections":[{**s.describe(),"parent":s.parent} for s in doc.sections.values()],
                                      "captions":list(doc.captions.values())})
    report_path=run/"report.json"
    rows=json.loads(report_path.read_text())["batches"] if report_path.exists() else []
    done={row["batch_id"] for row in rows}
    def save():
        fields={}
        members={}
        for row in rows:
            for a in row["answers"]:
                fields[a["status"]]=fields.get(a["status"],0)+1
                for m in a["members"].values():
                    members[m["status"]]=members.get(m["status"],0)+1
        v1.write_json(report_path,{"schema_version":4,"run_id":run_id,"status":"development_unscored",
            "qualification":False,"provider":args.provider,"model":args.model,
            "submission_wire":args.submission_wire,
            "full_document_pages":len(pages),"outline_sections":len(doc.sections),"caption_count":len(doc.captions),
            "expected_fields":23,"expected_members":56,"expected_batches":len(jobs),"attempted_batches":len(rows),
            "structurally_valid_batches":sum(r["status"]=="structurally_valid" for r in rows),
            "field_status_counts":fields,"member_status_counts":members,"complete":len(rows)==len(jobs),"batches":rows})
    print(f"Document: {len(pages)} pages, {len(doc.sections)} sections, {len(doc.captions)} captions\nReport: {report_path}",flush=True)
    try:
        new=0
        for bid,questions in jobs:
            if args.batch_id and bid not in args.batch_id:
                continue
            if bid in done:
                print(f"{bid}: cached attempt (use a new workspace for an explicit rerun)",flush=True)
                continue
            if args.max_new_batches is not None and new>=args.max_new_batches:
                break
            # Never replay an interrupted batch implicitly; a separate attempt
            # directory leaves its staged data inert and visibly preserves history.
            path=run/"attempts"/bid
            if path.exists():
                p.error(f"Uncheckpointed batch {bid}; use a new workspace to replay explicitly")
            row=batch(args,doc,source,questions,contract,profile,auth,path)
            row.update(batch_id=bid,field_ids=[q["field_id"] for q in questions])
            rows.append(row)
            save()
            new+=1
            print(f"{bid}: {row['status']} {row.get('failure_code','')} ({len(row['navigation'])} navigation calls, {row['elapsed_ms']} ms)",flush=True)
            if row.get("failure_code") in {"PI_MODEL_UNAVAILABLE","OLLAMA_PREFLIGHT_FAILED","LOCAL_MODEL_NOT_INSTALLED",
                 "MODEL_REVISION_CHANGED","PI_SDK_ERROR","PI_REMOTE_WORKER_FAILED","ISOLATION_NAMESPACE_OR_PERMISSION",
                 "PI_DEPENDENCY_MISSING","ISOLATION_UNAVAILABLE","CONFIG_OR_RESPONSE_INVALID",
                 "OLLAMA_UPSTREAM_HTTP_ERROR","GATEWAY_IO_OR_INVALID_RESPONSE",
                 "OLLAMA_MODEL_NOT_LOADED","OLLAMA_CONTEXT_MISMATCH","OLLAMA_CONTEXT_UNVERIFIED",
                 "OLLAMA_CONTEXT_EXHAUSTED"}:
                break
    finally:
        doc.close()
    save()
    print(report_path)
    selected=set(args.batch_id) if args.batch_id else {bid for bid,_ in jobs}
    if args.max_new_batches is not None and not args.batch_id:
        # Preserve the previous partial-run exit behavior.
        selected={bid for bid,_ in jobs}
    return 0 if selected<={r["batch_id"] for r in rows if r["status"]=="structurally_valid"} else 1


if __name__=="__main__":
    raise SystemExit(main())
