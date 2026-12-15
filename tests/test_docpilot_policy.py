import base64
from types import SimpleNamespace
import time

import httpx
import pytest

from benchmarks import docpilot_policy as p
from benchmarks import run_document_eval_docpilot as runner
from benchmarks import run_document_eval_v2 as v2


def test_flatten_preserves_order_and_embedded_images():
    image=base64.b64encode(b"fixture").decode()
    system,body,images=p.flatten([
        {"role":"system","content":"policy"},
        {"role":"user","content":[{"type":"text","text":"page"},
            {"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+image}}]},
        {"role":"assistant","content":"<Navigate>"}])
    assert system=="policy"
    assert body.index("Attached image 1")<body.index("<Navigate>")
    assert images==[{"type":"image","data":image,"mimeType":"image/jpeg"}]
    with pytest.raises(ValueError):
        p.flatten([{"role":"user","content":[{"type":"image_url",
            "image_url":{"url":"https://example.com/a.png"}}]}])


def test_only_extracted_exact_text_is_citable():
    pages=[["Header","Voltage 3.3 V"],["Other"]]
    exact=v2.render_span(1,1,2,pages).text
    state=SimpleNamespace(evidence_store={
        "valid":SimpleNamespace(page=1,node_id="rp2040::page::1",modality="text",content=exact),
        "image":SimpleNamespace(page=2,node_id="rp2040::page::2",modality="image",content="Other"),
        "wrong":SimpleNamespace(page=2,node_id="rp2040::page::2",modality="text",content="fake")})
    assert [s.page for s in runner.extracted_spans(state,pages)]==[1]


def test_policy_transport_remote_usage_and_stop():
    args=SimpleNamespace(port=8088,requests=2,model="gpt-6-luna",provider="codex",
                         output_tokens=512,turn_seconds=10)
    trace=[]
    def reply(messages,output):
        assert output==512
        return {"ok":True,"text":"<Analyze>next_action: answer</Analyze>",
                "metering":{"input_tokens":100,"output_tokens":20,"cached_input_tokens":40,
                            "cache_write_input_tokens":0,"complete":True}}
    transport=p.PolicyTransport(args,{},trace,time.time()+10,lambda:None,remote_call=reply)
    request=httpx.Request("POST","http://127.0.0.1:8088/v1/chat/completions",json={
        "model":"gpt-6-luna","messages":[{"role":"user","content":"question"}],"stop":["</Analyze>"]})
    response=transport(request)
    assert response.json()["choices"][0]["message"]["content"]=="<Analyze>next_action: answer"
    assert trace[0]["usage"]["input_tokens"]==100
    with pytest.raises(ValueError):
        transport(httpx.Request("POST","https://example.com",json={}))


def test_ollama_policy_native_messages_and_identity():
    image=base64.b64encode(b"fixture").decode()
    calls=[]
    identity={"digest":"a"*64,"version":"0.30.0","capabilities":["completion","vision"]}
    def handler(request):
        calls.append(request.url.path)
        if request.url.path=="/api/version":
            return httpx.Response(200,json={"version":"0.30.0"})
        if request.url.path=="/api/tags":
            return httpx.Response(200,json={"models":[{"name":"docpilot:4b","digest":"a"*64,
                "details":{"format":"gguf"}}]})
        if request.url.path=="/api/show":
            return httpx.Response(200,json={"capabilities":["completion","vision"]})
        import json
        body=json.loads(request.content)
        assert request.url.path=="/api/chat"
        assert body["messages"][0]=={"role":"system","content":"policy"}
        assert body["messages"][1]["images"]==[image]
        assert body["messages"][2]["role"]=="assistant"
        assert body["options"]=={"num_ctx":32768,"num_predict":512,"temperature":0,"stop":["</Analyze>"]}
        assert "format" not in body and "tools" not in body and "think" not in body
        return httpx.Response(200,json={"model":"docpilot:4b","done":True,"done_reason":"stop",
            "message":{"content":"<Analyze>next_action: answer"},
            "prompt_eval_count":120,"eval_count":10})
    args=SimpleNamespace(port=11434,requests=2,model="docpilot:4b",provider="ollama",
        output_tokens=512,turn_seconds=10,context=32768,modality="text,image",ollama_identity=identity)
    trace=[]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        transport=p.PolicyTransport(args,None,trace,time.time()+10,lambda:None,local_client=client)
        response=transport(httpx.Request("POST","http://127.0.0.1:11434/v1/chat/completions",json={
            "model":args.model,"messages":[{"role":"system","content":"policy"},
                {"role":"user","content":[{"type":"text","text":"page"},
                    {"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+image}}]},
                {"role":"assistant","content":"earlier"}],"stop":["</Analyze>"]}))
        assert response.json()["choices"][0]["message"]["content"].startswith("<Analyze>")
        assert trace[0]["usage"]=={"input_tokens":120,"output_tokens":10}
        assert calls==["/api/version","/api/tags","/api/show","/api/chat"]
        args.modality="text"
        with pytest.raises(p.AgentError,match="UNEXPECTED_IMAGE_IN_TEXT_LANE"):
            p.ollama_completion(client,"http://127.0.0.1:11434",args,
                {"messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+image}}]}]},
                512,{},10)
        with pytest.raises(p.AgentError,match="OLLAMA_IDENTITY_CHANGED"):
            p.ollama_identity(client,"http://127.0.0.1:11434",args.model,expected={})


def test_text_nodes_have_no_image_reference():
    nodes=runner.build_nodes([["Text"]],None,SimpleNamespace)
    assert nodes[0].metadata=={}
    assert nodes[0].text=="[p1l1] Text"
