import asyncio
import time

import httpx
import pytest

from benchmarks import document_agent as a
from benchmarks import document_conversation as c
from benchmarks import document_unified as u


SOURCE={"document_id":"test","sha256":"a"*64}
QUESTIONS=[{"field_id":"x","question":"Width and count"}]
CONTRACT={"fields":{"x":{"members":{"body_width_mm":"number","pin_count":"int"}}}}


@pytest.fixture
def session():
    index=a.Index([["Chapter 1. Overview","Package has 56 pins.",
                   "Body width is 7 mm.","","Land pattern width is 7.75 mm."]],[""])
    try:
        yield u.UnifiedSession(index,QUESTIONS,CONTRACT,SOURCE)
    finally:
        index.close()


def test_submit_rejection_feedback_and_correction(session):
    result=session.execute("read_page",{"page":1})
    paragraph=next(b["id"] for b in result["evidence_blocks"] if "Body width" in b["text"])
    bad=session.execute("submit_x",{"body_width_mm":{"value":7.75,"conditions":[],"evidence":[paragraph]}})
    assert bad["submission_review"]["body_width_mm"]["status"]=="rejected"
    good=session.execute("submit_x",{"body_width_mm":{"value":7.0,"conditions":[],"evidence":[paragraph]}})
    assert good["current_status"]["x"]["body_width_mm"]=="proposed"
    session.execute("submit_x",{"pin_count":{"value":56,"conditions":[],"evidence":[paragraph]}})
    assert session.state()["x"]=={"body_width_mm":"proposed","pin_count":"proposed"}
    assert session.answers[0]["members"]["body_width_mm"]["evidence"][0]["first_line"]==2


def test_unread_evidence_cannot_be_submitted(session):
    session.execute("search",{"query":"width"})
    result=session.execute("submit_x",{"body_width_mm":{"value":7.0,"conditions":[],"evidence":["p1l3"]}})
    assert result["submission_review"]["body_width_mm"]["status"]=="rejected"


def test_rejected_revision_preserves_old_proposal(session):
    session.execute("read_page",{"page":1})
    session.execute("submit_x",{"body_width_mm":{"value":7.0,"conditions":[],"evidence":["p1l3"]}})
    session.execute("submit_x",{"body_width_mm":{"value":99.0,"conditions":[],"evidence":["p1l3"]},"revise":True})
    assert session.answers[0]["members"]["body_width_mm"]["value"]==7.0
    result=session.execute("submit_x",{"body_width_mm":{"value":7.75,"conditions":[],"evidence":["p1l5"]}})
    assert result["conflicts"][0]["reason"]=="EXPLICIT_REVISION_REQUIRED"
    assert session.answers[0]["members"]["body_width_mm"]["value"]==7.0


def test_incomplete_turn_retries_without_thinking_and_keeps_roles(session):
    class Fake:
        def __init__(self):
            self.n=0
        async def turn(self,history,system,registry,schema,**kwargs):
            self.n+=1
            if self.n==1:
                assert kwargs["thinking"]
                return {"complete":False,"reason":"length","usage":c.usage(100,8192)}
            assert not kwargs["thinking"]
            if self.n==2:
                call={"name":"read_page","arguments":{"page":1}}
            elif self.n==3:
                assert [h["role"] for h in history]==["user","assistant","tool"]
                call={"name":"submit_x","arguments":{"body_width_mm":{
                    "value":7.0,"conditions":[],"evidence":["p1l3"]}}}
            else:
                assert history[-1]["result"]["current_status"]["x"]["body_width_mm"]=="proposed"
                call={"name":"finish","arguments":{"reason":"Done"}}
            return {"complete":True,"calls":[{"id":str(self.n),**call}],"usage":c.usage(100,20)}
    trace=[]
    stop=asyncio.run(u.run(Fake(),session,{},transport="native",context=16384,
        output=8192,steps=6,deadline=time.monotonic()+10,thinking=True,trace=trace))
    assert stop=="MODEL_FINISHED"
    assert trace[0]["usage"]["output_tokens"]==8192
    assert session.submissions==1
    assert trace[-2]["results"][0]["reason"]=="PENDING_MEMBER_REVIEW"


def test_provider_roles_and_cloud_opt_in():
    history=[{"role":"user","content":"task"},
        {"role":"assistant","calls":[{"id":"call1","name":"read_page","arguments":{"page":1}}]},
        {"role":"tool","id":"call1","name":"read_page","result":{"text":"source"}}]
    o=c.messages_for(history,"system","native","openai",{})
    assert o[-1]["tool_call_id"]=="call1"
    assert o[-2]["tool_calls"][0]["function"]["arguments"]=='{"page":1}'
    h=c.messages_for(history,"system","native","anthropic",{})
    assert h[-1]["content"][0]["tool_use_id"]=="call1"
    assert h[-2]["content"][0]["input"]=={"page":1}
    local=c.messages_for(history,"system","native","ollama",{})
    assert local[-1]["tool_name"]=="read_page"
    s=c.messages_for(history,"system","structured","ollama",{})
    assert [x["role"] for x in s]==["system","user","assistant","user"]
    with pytest.raises(ValueError):
        c.CloudConversation("openai","model",api_key="test")


@pytest.mark.parametrize("provider",["openai","anthropic"])
def test_cloud_native_transport_mock(provider):
    def handle(request):
        payload=__import__("json").loads(request.content)
        assert payload["model"]=="test-model"
        assert len(payload["tools"])==1
        if provider=="openai":
            assert request.url.host=="api.openai.com"
            assert payload["store"] is False
            data={"model":"test-model","choices":[{"finish_reason":"tool_calls",
                "message":{"tool_calls":[{"id":"c1","function":{"name":"finish",
                "arguments":'{"reason":"done"}'}}]}}],
                "usage":{"prompt_tokens":100,"completion_tokens":10}}
        else:
            assert request.url.host=="api.anthropic.com"
            data={"model":"test-model","stop_reason":"tool_use",
                  "content":[{"type":"tool_use","id":"c1","name":"finish","input":{"reason":"done"}}],
                  "usage":{"input_tokens":100,"output_tokens":10}}
        return httpx.Response(200,json=data)
    backend=c.CloudConversation(provider,"test-model",allow_paid=True,api_key="test",
                                transport=httpx.MockTransport(handle))
    response=asyncio.run(backend.turn([{"role":"user","content":"task"}],"system",
        {"finish":a.TOOLS["finish"]},{},transport="native",context=8192,output=512,thinking=False))
    assert response["calls"][0]["arguments"]=={"reason":"done"}
    assert response["usage"]["input_tokens"]==100


def test_inline_native_schema(session):
    defs=c.tool_defs(session.registry)
    submit=next(x for x in defs if x["name"]=="submit_x")
    assert "$ref" not in __import__("json").dumps(submit)
    assert "body_width_mm" in submit["parameters"]["properties"]


def test_wrapped_paragraph_and_table_row_citations():
    pages=[["Chapter 1. Overview","The controller implements 12 independent",
            "channels.","","Name     Description","GPIO     Digital interface"]]
    index=a.Index(pages,[""])
    try:
        s=u.UnifiedSession(index,QUESTIONS,CONTRACT,SOURCE)
        blocks=s.execute("read_page",{"page":1})["evidence_blocks"]
        assert any(b["source"]=="p1l2-p1l3" and "channels." in b["text"] for b in blocks)
        assert any(b["id"].startswith("r") and b["source"]=="p1l6" for b in blocks)
    finally:
        index.close()


def test_pi_bridge_calls_on_host_event_loop(session):
    from benchmarks.document_pi_unified import SessionBridge
    async def exercise():
        trace=[]
        bridge=SessionBridge(session,asyncio.get_running_loop(),time.time()+10,trace,None,2)
        assert any(t["name"]=="submit_x" for t in bridge.list(bridge.token))
        result=await asyncio.to_thread(bridge.call,bridge.token,"read_page",{"page":1})
        assert result["ok"] and result["result"]["new_lines"]>0
        result=await asyncio.to_thread(bridge.call,bridge.token,"submit_x",
            {"body_width_mm":{"value":7.0,"conditions":[],"evidence":["p1l3"]}})
        assert result["result"]["current_status"]["x"]["body_width_mm"]=="proposed"
        result=await asyncio.to_thread(bridge.call,bridge.token,"finish",{"reason":"done"})
        assert result["error"]=="TOOL_CALL_LIMIT"
        bridge.revoke()
        result=await asyncio.to_thread(bridge.call,bridge.token,"read_page",{"page":1})
        assert result["error"]=="UNAUTHORIZED"
        assert len(trace)==2
    asyncio.run(exercise())


def test_incomplete_finish_gets_one_review_then_allows_abstention(session):
    result=session.execute("finish",{"reason":"Not found"})
    assert result["finished"] is False
    assert result["reason"]=="PENDING_MEMBER_REVIEW"
    assert not session.finished
    assert result["pending"][0]["members"]=={"body_width_mm":"unresolved","pin_count":"unresolved"}
    result=session.execute("finish",{"reason":"No supported evidence"})
    assert result["finished"] is True
    assert session.finished
    assert session.state()["x"]=={"body_width_mm":"unresolved","pin_count":"unresolved"}


def test_complete_finish_requires_no_extra_review(session):
    session.execute("read_page",{"page":1})
    session.execute("submit_x",{
        "body_width_mm":{"value":7.0,"conditions":[],"evidence":["p1l3"]},
        "pin_count":{"value":56,"conditions":[],"evidence":["p1l2"]}})
    assert session.pending()==[]
    assert session.execute("finish",{"reason":"All members sourced"})["finished"]
    assert not session.finish_reviewed


def test_completion_recovery_reads_unvisited_source():
    pages=[["Chapter 1. Overview","Package body width is not specified here."],
           ["Chapter 2. Physical dimensions","Body width is 7 mm."],
           ["Chapter 3. Pin information","Package has 56 pins."]]
    index=a.Index(pages,["","",""])
    try:
        s=u.UnifiedSession(index,QUESTIONS,CONTRACT,SOURCE)
        s.execute("read_page",{"page":1})
        result=s.execute("finish",{"reason":"Not found in overview"})
        recovery=result["recovery"]
        assert recovery["searches"]
        assert all(p["page"]!=1 for p in recovery["pages"])
        assert any(p["page"]==2 for p in recovery["pages"])
        assert len(recovery["pages"])<=6
        assert all(p["last_line"]-p["first_line"]<80 for p in recovery["pages"])
        response=s.execute("submit_x",{"body_width_mm":{
            "value":7.0,"conditions":[],"evidence":["p2l2"]}})
        assert response["current_status"]["x"]["body_width_mm"]=="proposed"
        assert s.execute("finish",{"reason":"Remaining count unknown"})["finished"]
    finally:
        index.close()
