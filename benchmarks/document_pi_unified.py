"""Account-authenticated Pi lane for the pinned public unified benchmark.

The Pi worker owns the native model conversation. This host bridge exposes
only UnifiedSession tools, on the host event loop (SQLite thread affinity).
The existing bubblewrap/HTTPS CONNECT proxy is mandatory, never bypassed.
"""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from dataclasses import replace
import hmac
import json
from pathlib import Path
import secrets
import tempfile
import time

from benchmarks import codex_document_proxy as remote
from benchmarks import document_agent as agent
from benchmarks import document_unified as unified
from circuitcity.agents.isolation import BwrapIsolation
from circuitcity.agents.pi_runner import PI_VERSION, PiConfig, build_launch
from circuitcity.agents.process import AgentError, execute
from circuitcity.tools.mcp import host_bridge


class SessionBridge:
    def __init__(self, session, loop, deadline, trace, on_event, max_calls):
        self.session, self.loop, self.deadline = session, loop, deadline
        self.trace, self.on_event, self.max_calls = trace, on_event, max_calls
        self.token = secrets.token_hex(32)
        self.active = True

    def revoke(self):
        self.active = False

    def _authorized(self, token):
        return (self.active and time.time()<self.deadline
                and isinstance(token,str) and hmac.compare_digest(token,self.token))

    def list(self, token):
        if not self._authorized(token):
            from circuitcity.tools.registry import ToolError
            raise ToolError("UNAUTHORIZED")
        return [{"name":name,"description":desc,"inputSchema":model.model_json_schema()}
                for name,(model,desc) in self.session.registry.items()]

    async def _call(self, token, name, arguments):
        if not self._authorized(token):
            return {"ok":False,"error":"UNAUTHORIZED"}
        if len(self.trace)>=self.max_calls:
            return {"ok":False,"error":"TOOL_CALL_LIMIT"}
        result=self.session.execute(name,arguments)
        event={"step":len(self.trace)+1,"calls":[{"name":name,"arguments":arguments}],
               "results":[result],"phase":"pi_tool"}
        self.trace.append(event)
        result["member_status"]=self.session.state()
        if self.on_event:
            self.on_event(event)
        # Validation rejections are normal tool results, not transport errors.
        return {"ok":True,"result":result}

    def call(self, token, name, arguments):
        future=asyncio.run_coroutine_threadsafe(self._call(token,name,arguments),self.loop)
        try:
            return future.result(timeout=max(0.1,min(60,self.deadline-time.time())))
        except Exception:
            future.cancel()
            return {"ok":False,"error":"BRIDGE_CALL_FAILED"}


async def run(args, session, task, auth, trace, on_event, diagnostics):
    deadline=time.time()+args.seconds
    bridge=SessionBridge(session,asyncio.get_running_loop(),deadline,trace,on_event,args.steps*4)
    meter=None
    stats=None
    code="PI_WORKER_FAILED"
    with ExitStack() as stack:
        control=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="cc-pi-unified-",dir="/tmp")))
        socket=stack.enter_context(host_bridge(bridge))
        # No working repository or source PDF is mounted into the worker.
        roots=(args.worker_dir,*args.runtime_root)
        for root in roots:
            if args.work.resolve().is_relative_to(root) or args.cache.resolve().is_relative_to(root):
                raise AgentError("UNSAFE_RUNTIME_MOUNT")
        iso=BwrapIsolation(runtime_roots=roots)
        conf=PiConfig(args.node,args.worker_dir,iso,per_turn=args.output_tokens,max_requests=args.steps)
        names=tuple(session.registry)
        prompt=unified.SYSTEM+"\n"+agent.dump({"task":task,
            "contents":session.reader.doc.children(None),"initial_pending":session.pending()})
        launch=build_launch(conf,control,socket,bridge.token,args.model,args.context,
                            args.output_tokens,prompt,names)
        stats=stack.enter_context(remote.codex_proxy(control/"ollama.sock",deadline,
            max_connections=max(24,args.steps*2)))
        agentdir=control/"home"/".pi"
        agentdir.mkdir(mode=0o700)
        auth_path=agentdir/"auth.json"
        auth_path.touch(mode=0o600,exist_ok=False)
        auth_path.write_text(json.dumps(auth))
        cfg=json.loads(launch.prompt)
        cfg.update(benchmarkProvider="openai-codex",benchmarkUnified=True,
                   thinking=args.reasoning,maxRequests=args.steps)
        env=dict(launch.env,HTTP_PROXY="http://127.0.0.1:11434",
                 HTTPS_PROXY="http://127.0.0.1:11434",NODE_USE_ENV_PROXY="1",PI_TELEMETRY="0")
        launch=replace(launch,env=env,prompt=json.dumps(cfg).encode())
        wrapped=iso.wrap_document_benchmark_proxy(launch,control,socket)
        try:
            raw=await execute(wrapped,max(0,deadline-time.time()),None,bridge.revoke,
                              diagnostic=diagnostics.append)
            obj=json.loads(raw)
            if obj.get("version")!=PI_VERSION:
                raise AgentError("PI_VERSION_OR_RESULT_INVALID")
            meter=obj.get("metering")
            if session.finished:
                code="MODEL_FINISHED"
            elif obj.get("ok") is True:
                code="PI_ENDED_WITHOUT_FINISH"
            else:
                code=obj.get("code") if obj.get("code") in {
                    "PI_BUDGET_EXCEEDED","PI_MODEL_UNAVAILABLE","PI_INFERENCE_FAILED",
                    "PI_GENERATION_TRUNCATED","PI_BROKER_UNAVAILABLE","PI_TOOL_SET_MISMATCH",
                    "PI_SDK_ERROR","PI_VERSION_MISMATCH"} else "PI_REMOTE_WORKER_FAILED"
        finally:
            bridge.revoke()
    return code,meter,stats
