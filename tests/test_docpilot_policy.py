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
