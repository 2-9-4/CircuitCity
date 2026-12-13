"""Real pinned Pi SDK + fake local provider, using the V4 broker and tool loop."""
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from benchmarks import run_document_eval_v4 as v4
from benchmarks import document_navigation as nav
from circuitcity.agents.isolation import local_gateway
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile

WORKER=Path(__file__).resolve().parents[1]/"pi-worker"


@pytest.mark.skipif(os.environ.get("CC_PI_SDK_TEST")!="1",reason="requires pinned Pi SDK")
@pytest.mark.parametrize("submission_wire,broken",[("nested",False),("json-string",False),("native-final",False),("nested",True)])
def test_document_sdk_fixture(tmp_path,monkeypatch,submission_wire,broken):
    # Only CI's disconnected test namespace uses this boundary.
    class Boundary:
        def __init__(self,**kwargs):
            pass
        def wrap(self,launch,control,socket,profile):
            return replace(launch,argv=(sys.executable,"-m","circuitcity.agents.netrelay",*launch.argv))
    monkeypatch.setattr(v4,"BwrapIsolation",Boundary)
    monkeypatch.setattr(v4,"verify_local",lambda *a:None)
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local",lambda *a:None)
    calls=[]
    payloads=[
        ("get_section_v1",{"section_id":"1"}),
        ("read_section_v1",{"section_id":"1.1","page":2,"first_line":3,"max_lines":1}),
        ("submit_result_v1",{"dma":{"implemented_channel_count":{
            "value":12,"conditions":[],"evidence":["p2l3"]}}})
    ]
    if submission_wire=="json-string":
        name,payload=payloads[-1]
        payloads[-1]=(name,{"json_text":json.dumps(payload)})
    if submission_wire=="native-final":
        name,payload=payloads[-1]
        payloads[-1]=("finish_reading_v1",{})
        from circuitcity.providers.base import ChatResponse
        from circuitcity.contracts.tasks import Usage
        class FinalBackend:
            def __init__(self,*a,**kw):
                pass
            async def chat(self,request):
                assert "12 DMA channels" in request.user
                assert "Chapter 1. Introduction" not in request.user
                return ChatResponse(json.dumps(payload),Usage(input_tokens=50,output_tokens=20,
                    tool_calls=0,cost_usd_micros=0))
        monkeypatch.setattr(v4.ollama_module,"OllamaBackend",FinalBackend)
    def respond(req):
        if req.url.path=="/api/ps":
            return httpx.Response(200,json={"models":[{"name":"fixture:4b","model":"fixture:4b",
                "digest":"a"*64,"context_length":8192}]})
        body=json.loads(req.content)
        assert body["model"]=="fixture:4b"
        names=nav.TOOLS[:-1]+("finish_reading_v1",) if submission_wire=="native-final" else nav.TOOLS
        assert {t["function"]["name"] for t in body["tools"]}==set(names)
        assert "authorization" not in req.headers
        step=len(calls)
        calls.append(body)
        name,args=payloads[min(step,len(payloads)-1)]
        if broken and step>=2:
            args={"wrong_key":True}
        if step==0:
            assert "Introduction" in json.dumps(body["messages"])
        if step==2:
            assert "12 DMA channels" in json.dumps(body["messages"])
        common={"id":"fixture","object":"chat.completion.chunk","created":1,"model":"fixture:4b"}
        chunks=[
            dict(common,choices=[{"index":0,"delta":{"role":"assistant","tool_calls":[{
                "index":0,"id":f"call_{step}","type":"function","function":{"name":name,"arguments":json.dumps(args)}}]},
                "finish_reason":None}]),
            dict(common,choices=[{"index":0,"delta":{},"finish_reason":"tool_calls"}]),
            dict(common,choices=[],usage={"prompt_tokens":50,"completion_tokens":20,"total_tokens":70}),
        ]
        wire="".join("data: "+json.dumps(c)+"\n\n" for c in chunks)+"data: [DONE]\n\n"
        return httpx.Response(200,headers={"content-type":"text/event-stream"},content=wire.encode())
    @contextmanager
    def gateway(*args,**kwargs):
        with local_gateway(*args,**kwargs,transport=httpx.MockTransport(respond)) as u:
            yield u
    monkeypatch.setattr(v4,"local_gateway",gateway)
    args=SimpleNamespace(node=Path(os.environ["CC_PI_NODE"]).resolve(),worker_dir=WORKER,
        runtime_root=[],model="fixture:4b",context=8192,input_tokens=20000,output_tokens=2048,
        per_turn=512,tool_calls=8,max_requests=8,document_bytes=12000,seconds=30,
        submission_wire=submission_wire)
    profile=ExecutionProfile(profile_id=uuid4(),engine="pi",engine_version=v4.PI_VERSION,
        backend="ollama_local",backend_version="fixture",model=args.model,model_revision="a"*64,
        auth="none",billing="local_compute",network="loopback",tier="T2",
        capabilities=Capabilities(tool_calling=True,context_tokens=args.context))
    doc=nav.Document([["Contents"],["Chapter 1. Introduction","1.1. DMA","12 DMA channels"]])
    contract=json.loads(v4.v3.CONTRACT.read_text())
    try:
        result=v4.batch(args,doc,{"mpn":"fixture","document_id":"fixture","sha256":"a"*64},
                         [{"field_id":"dma","question":"Implemented DMA channels?"}],contract,
                         profile,None,tmp_path/"batch")
        if broken:
            assert result["failure_code"]=="PI_NO_PROGRESS",result
            assert len(calls)<args.max_requests
            assert result["pi_tool_trace"][-1]["stalled"]>=3
            assert any(c["unknownKeyCount"]==1 for t in result["pi_tool_trace"] for c in t["calls"])
            return
        assert result["status"]=="structurally_valid",result
        assert result["answers"][0]["members"]["implemented_channel_count"]["value"]==12
        assert result["usage"]["requests"]==(4 if submission_wire=="native-final" else 3)
        if submission_wire=="native-final":
            assert result["native_final"]["status"]=="structurally_valid"
            assert result["usage"]["input_tokens"]==200
            assert result["navigation_usage"]["requests"]==3
        assert len(calls)==3
        assert [t["calls"][0]["name"] for t in result["pi_tool_trace"]]==[p[0] for p in payloads]
        assert [x["tool"] for x in result["navigation"]]==["get_section_v1","read_section_v1"]+(["finish_reading_v1"] if submission_wire=="native-final" else [])
    finally:
        doc.close()


def test_native_final_schema_citation_pattern():
    import re
    model=v4.v2.response_model([{"field_id":"package"}],json.loads(v4.v3.CONTRACT.read_text()))
    original=model.model_json_schema()
    schema=v4.final_schema(model)
    patterns=[d["properties"]["evidence"]["items"]["pattern"] for d in schema["$defs"].values()
              if "evidence" in d.get("properties",{})]
    assert patterns
    for pattern in patterns:
        assert re.fullmatch(pattern,"p584l14")
        assert re.fullmatch(pattern,"p584l14-p584l16")
        assert not re.fullmatch(pattern,"RP2040 QFN-56 package [p584l14]")
        assert not re.fullmatch(pattern,"[p584l14]")
    assert model.model_json_schema()==original
