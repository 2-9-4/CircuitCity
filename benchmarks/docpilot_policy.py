"""Transport for the pinned upstream DocPilot agent. Benchmark only."""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import re
import secrets
import tempfile
import time

import httpx

from benchmarks import codex_document_proxy as remote
from circuitcity.agents.isolation import BwrapIsolation
from circuitcity.agents.pi_runner import PI_VERSION, PiConfig, build_launch
from circuitcity.agents.process import AgentError, execute
from circuitcity.tools.mcp import host_bridge

UPSTREAM="b8eb7246c2022fd8f03251e42facd8074bbf488a"


class EmptyBroker:
    """Policy inference has no callable host tools."""
    def __init__(self):
        self.token=secrets.token_hex(32)

    def list(self,token):
        if token!=self.token:
            raise ValueError("UNAUTHORIZED")
        return []

    def call(self,token,name,arguments):
        return {"ok":False,"error":"NO_TOOLS"}

    def revoke(self):
        self.token=None


def flatten(messages):
    """Pi one-shot policy bridge; retain ordered message labels and image mapping.

    This is not the same wire representation as native multi-turn vLLM.
    No remote URLs, filesystem paths or arbitrary image MIME types.
    """
    system=[]
    text=[]
    images=[]
    for m in messages:
        role=m["role"]
        content=m["content"]
        if role not in ("system","user","assistant","tool"):
            raise ValueError("INVALID_ROLE")
        if isinstance(content,str):
            content=[{"type":"text","text":content}]
        parts=[]
        for p in content:
            if p["type"]=="text":
                parts.append(p["text"])
            elif p["type"]=="image_url" and role!="system":
                url=p["image_url"]["url"]
                match=re.fullmatch(r"data:(image/(?:png|jpeg));base64,([A-Za-z0-9+/=\r\n]+)",url)
                if not match:
                    raise ValueError("ONLY_EMBEDDED_DOCUMENT_IMAGES")
                mime,data=match.groups()
                if len(data)>12*1024*1024:
                    raise ValueError("IMAGE_TOO_LARGE")
                base64.b64decode(data,validate=True)
                images.append({"type":"image","data":data,"mimeType":mime})
                parts.append(f"[Attached image {len(images)}]")
            else:
                raise ValueError("UNSUPPORTED_MESSAGE_PART")
        if role=="system":
            system.extend(parts)
        else:
            text.append(f"[{role.upper()}]\n"+"\n".join(parts))
    if len(images)>100:
        raise ValueError("IMAGE_LIMIT")
    return "\n\n".join(system),"\n\n".join(text),images


async def pi_policy(args,auth,messages,deadline,output):
    system,prompt,images=flatten(messages)
    broker=EmptyBroker()
    with ExitStack() as stack:
        control=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="cc-docpilot-",dir="/tmp")))
        socket=stack.enter_context(host_bridge(broker))
        roots=(args.worker_dir,*args.runtime_root)
        if any(args.work.is_relative_to(root) for root in roots):
            raise AgentError("UNSAFE_RUNTIME_MOUNT")
        iso=BwrapIsolation(runtime_roots=roots)
        conf=PiConfig(args.node,args.worker_dir,iso,per_turn=output,max_requests=2)
        launch=build_launch(conf,control,socket,broker.token,"gpt-6-luna",
                            args.context,output,prompt,())
        stack.enter_context(remote.codex_proxy(control/"ollama.sock",deadline))
        agentdir=control/"home"/".pi"
        agentdir.mkdir(mode=0o700)
        path=agentdir/"auth.json"
        path.touch(mode=0o600,exist_ok=False)
        path.write_text(json.dumps(auth))
        cfg=json.loads(launch.prompt)
        cfg.update(benchmarkProvider="openai-codex",benchmarkUnified=True,benchmarkPolicy=True,
                   policySystem=system,policyImages=images,thinking=args.reasoning,maxRequests=2)
        env=dict(launch.env,HTTP_PROXY="http://127.0.0.1:11434",HTTPS_PROXY="http://127.0.0.1:11434",
                 NODE_USE_ENV_PROXY="1",PI_TELEMETRY="0")
        wrapped=iso.wrap_document_benchmark_proxy(
            replace(launch,env=env,prompt=json.dumps(cfg).encode()),control,socket)
        raw=await execute(wrapped,min(args.turn_seconds,deadline-time.time()),None,broker.revoke)
        obj=json.loads(raw)
        if obj.get("version")!=PI_VERSION:
            raise AgentError("PI_VERSION_OR_RESULT_INVALID")
        return obj


class PolicyTransport:
    """SDK-compatible synchronous transport; upstream still owns all actions."""
    def __init__(self,args,auth,trace,deadline,checkpoint,*,local_client=None,remote_call=None):
        self.args,self.auth,self.trace,self.deadline,self.checkpoint=args,auth,trace,deadline,checkpoint
        self.local_client=local_client
        self.remote_call=remote_call or self._remote
        self.base_url=f"http://127.0.0.1:{args.port}/v1"

    def _remote(self,messages,output):
        # Upstream calls the synchronous SDK while its asyncio loop is running.
        # A separate thread owns the isolated worker's event loop.
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda:asyncio.run(pi_policy(
                self.args,self.auth,messages,self.deadline,output))).result()

    def __call__(self,request):
        if str(request.url)!=self.base_url+"/chat/completions" or request.method!="POST":
            raise ValueError("ONLY_LOCAL_CHAT_ENDPOINT")
        if len(self.trace)>=self.args.requests or time.time()>=self.deadline:
            raise ValueError("POLICY_REQUEST_OR_WALL_LIMIT")
        payload=json.loads(request.content)
        if payload.get("model")!=self.args.model or payload.get("stream") or payload.get("tools"):
            raise ValueError("UNEXPECTED_POLICY_REQUEST")
        # Validate the image wire even for vLLM: no remote image fetches.
        _,_,images=flatten(payload["messages"])
        output=min(self.args.output_tokens,payload.get("max_tokens") or self.args.output_tokens)
        if type(output) is not int or output<1:
            raise ValueError("INVALID_OUTPUT_LIMIT")
        payload["max_tokens"]=output
        event={"step":len(self.trace)+1,"phase":"docpilot_policy","images":len(images)}
        self.trace.append(event)
        start=time.monotonic()
        try:
            if self.args.provider=="codex":
                obj=self.remote_call(payload["messages"],output)
                meter=obj.get("metering") or {}
                event["usage"]=meter
                if obj.get("ok") is not True:
                    raise AgentError(obj.get("code","PI_POLICY_FAILED"))
                text=obj["text"]
                # Match upstream stop handling on the returned text. The
                # provider may have generated more tokens; retain full usage.
                stops=[payload["stop"]] if isinstance(payload.get("stop"),str) else payload.get("stop") or []
                for stop in stops:
                    text=text.split(stop,1)[0]
                data={"id":"cc-pi-policy","object":"chat.completion","created":int(time.time()),
                    "model":self.args.model,"choices":[{"index":0,"finish_reason":"stop",
                    "message":{"role":"assistant","content":text}}]}
            else:
                response=self.local_client.post(self.base_url+"/chat/completions",json=payload,
                    timeout=min(self.args.turn_seconds,max(.1,self.deadline-time.time())))
                response.raise_for_status()
                data=response.json()
                if data.get("model")!=self.args.model:
                    raise ValueError("MODEL_IDENTITY_MISMATCH")
                usage=data.get("usage") or {}
                event["usage"]={"input_tokens":usage.get("prompt_tokens"),
                    "output_tokens":usage.get("completion_tokens"),
                    "cached_input_tokens":(usage.get("prompt_tokens_details") or {}).get("cached_tokens")}
                if data["choices"][0].get("finish_reason")=="length":
                    raise ValueError("INCOMPLETE_GENERATION")
            event["stop"]="stop"
            return httpx.Response(200,json=data)
        except Exception as exc:
            event["error"]=type(exc).__name__
            if isinstance(exc,AgentError):
                event["failure_code"]=str(exc)
            elif isinstance(exc,httpx.HTTPStatusError):
                event["failure_code"]=f"VLLM_HTTP_{exc.response.status_code}"
            elif isinstance(exc,ValueError):
                event["failure_code"]="VLLM_OR_POLICY_RESPONSE_INVALID"
            # Never persist credentials, HTTP error bodies or raw headers.
            raise RuntimeError("DOC_PILOT_POLICY_FAILED") from None
        finally:
            event["elapsed_ms"]=round((time.monotonic()-start)*1000)
            self.checkpoint()
