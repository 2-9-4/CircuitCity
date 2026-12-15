import asyncio
import time
from types import SimpleNamespace

from benchmarks import document_agent as a
from benchmarks import run_document_eval_v2 as v2
from circuitcity.contracts.tasks import Usage

def test_search_then_follow_then_read():
    pages=[["Chapter 1. Overview","See Section 2.1."],
           ["Chapter 2. Specifications","2.1. Voltage limits","Supply voltage 3.3 V"]]
    index=a.Index(pages,["",""])
    try:
        session=a.Session(index)
        sequence=[
            {"tool":"search","arguments":{"query":"voltage limits"}},
            {"tool":"follow_reference","arguments":{"kind":"section","number":"2.1"}},
            {"tool":"read_page","arguments":{"page":2}},
            {"tool":"finish","arguments":{"reason":"Found evidence"}},
        ]
        class Fake:
            async def chat(self,request):
                if len(sequence)==1:
                    assert "p2l3" in request.user
                return SimpleNamespace(content=a.dump({"action":sequence.pop(0)}),
                    usage=Usage(input_tokens=100,output_tokens=20,tool_calls=0,cost_usd_micros=0))
        trace=[]
        stop=asyncio.run(a.navigate(Fake(),session,{"question":"Supply voltage"},
            context=8192,output=512,steps=8,deadline=time.monotonic()+10,trace=trace))
        assert stop=="MODEL_FINISHED"
        assert len(trace)==4
        assert len(session.spans())==1 and session.spans()[0].page==2
    finally:
        index.close()

def test_search_does_not_grant_evidence():
    index=a.Index([["Chapter 1. Overview","Supply voltage 3.3 V"]],[""])
    try:
        s=a.Session(index)
        assert s.execute("search",a.Search(query="voltage"))["hits"]
        assert not s.spans()
        s.execute("read_page",a.ReadPage(page=1,first_line=2))
        assert s.spans()[0].first==2
    finally:
        index.close()

def test_normalize_only_empty_conditions():
    qs=[{"field_id":"x","question":"x"}]
    spec={"fields":{"x":{"members":{"value":"text"}}}}
    model=v2.response_model(qs,spec)
    raw='{"x":{"value":{"value":"a","conditions":["","  ","at 3 V"],"evidence":["p1l2"]}}}'
    result=a.normalized_response(raw,model).model_dump(mode="json")
    assert result["x"]["value"]["conditions"]==["at 3 V"]
    assert result["x"]["value"]["evidence"]==["p1l2"]


def test_toc_word_joiner_does_not_shadow_body_section():
    pages=[["Chapter 1. Contents","2.1. Voltage limits . . . . . \u20601"],
           ["Chapter 2. Specifications","2.1. Voltage limits","Supply voltage 3.3 V"]]
    index=a.Index(pages,["",""])
    try:
        session=a.Session(index)
        result=session.execute("follow_reference",a.Reference(kind="section",number="2.1"))
        assert result["section"]["first_page"]==2
        assert session.execute("read_page",a.ReadPage(page=1))["text"].find("Voltage limits")!=-1
    finally:
        index.close()


def test_section_read_spans_pages_and_repeat_is_no_progress():
    pages=[["Chapter 1. Specifications","1.1. Package","First page"],
           ["1.1.1. Dimensions","Body dimensions on second page"],
           ["1.2. Other","Not in section"]]
    index=a.Index(pages,["","",""])
    try:
        session=a.Session(index)
        args=a.ReadSection(section_id="1.1")
        first=session.execute("read_section",args)
        assert [p["page"] for p in first["pages"]]==[1,2]
        assert first["continuation"] is None
        assert "Body dimensions" in first["pages"][1]["text"]
        second=session.execute("read_section",args)
        assert second["already_read"] and second["new_lines"]==0
        assert len(session.reads)==2
        assert all("text" not in p for p in second["pages"])
    finally:
        index.close()

def test_repeated_reads_stop():
    index=a.Index([["Chapter 1. Overview","Voltage 3.3 V"]],[""])
    try:
        session=a.Session(index)
        class Fake:
            async def chat(self,request):
                return SimpleNamespace(content=a.dump({"action":{"tool":"read_page","arguments":{"page":1}}}),
                    usage=Usage(input_tokens=100,output_tokens=20,tool_calls=0,cost_usd_micros=0))
        trace=[]
        stop=asyncio.run(a.navigate(Fake(),session,{"question":"Voltage"},
            context=8192,output=512,steps=50,deadline=time.monotonic()+10,trace=trace))
        assert stop=="NO_NAVIGATION_PROGRESS"
        assert len(trace)==4
        assert len(session.reads)==1
    finally:
        index.close()

def test_provider_failure_is_traced():
    index=a.Index([["Chapter 1. Overview","Voltage 3.3 V"]],[""])
    try:
        class Fake:
            async def chat(self,request):
                raise a.BackendError("INCOMPLETE_GENERATION")
        trace=[]
        stop=asyncio.run(a.navigate(Fake(),a.Session(index),{"question":"Voltage"},
            context=8192,output=512,steps=50,deadline=time.monotonic()+10,trace=trace))
        assert stop=="INCOMPLETE_GENERATION"
        assert trace==[{"step":1,"error":"INCOMPLETE_GENERATION","phase":"provider"}]
    finally:
        index.close()


def test_replay_reads_only_real_evidence_and_reject_tampering():
    import copy
    import pytest
    index=a.Index([["Chapter 1. Overview","Voltage 3.3 V"],["Other fact"]],["",""])
    try:
        session=a.Session(index)
        read={"tool":"read_page","arguments":{"page":1}}
        result=session.execute("read_page",a.ReadPage(page=1))
        trace=[{"action":{"tool":"search","arguments":{"query":"other"}},
                "result":{"hits":[{"page":2,"first_line":1,"last_line":1}]}},
               {"action":read,"result":result}]
        replayed=a.replay_reads(a.Session(index),trace)
        assert len(replayed)==1 and replayed[0].page==1
        bad=copy.deepcopy(trace)
        bad[1]["result"]["text"]="fake"
        with pytest.raises(ValueError,match="REPLAY_SOURCE_MISMATCH"):
            a.replay_reads(a.Session(index),bad)
    finally:
        index.close()
