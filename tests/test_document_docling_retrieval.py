"""No Docling, network or inference necessary."""
import sqlite3

from benchmarks import document_docling_retrieval as r


def test_exact_row_mapping():
    assert r.map_row(["IOVDD","-0.5","3.63","V"],["IOVDD   −0.5  3.63  V"]) == 1
    assert r.map_row(["IOVDD","-0.5","3.63","V"],["IOVDD -0.5 3.63 V"]*2) is None
    assert r.map_row(["IOVDD","3.63","-0.5","V"],["IOVDD -0.5 3.63 V"]) is None
    assert r.map_row(["IOVDD","3.63","V"],["IOVDD -0.5 3.63 V"]) is None


def test_section_table_retrieval_and_budget():
    pages = [
        ["1.1. Unrelated clock registers"] + ["clock register data"]*40,
        ["2.1. Recommended operating conditions","Symbol   Minimum   Maximum   Units",
         "IOVDD    1.8       3.3       V"] + ["unrelated filler"]*40,
        ["3.1. USB controller"] + ["USB PHY information"]*40,
    ]
    md = ["clock", "| Symbol | Minimum | Maximum | Units |\n| --- | --- | --- | --- |\n| IOVDD | 1.8 | 3.3 | V |", "USB"]
    qs=[{"field_id":"s","question":"IOVDD recommended operating conditions"}]
    contract={"fields":{"s":{"search_terms":["IOVDD supply voltage"]}}}
    with sqlite3.connect(":memory:") as db:
        passages=r.build_index(db,md,pages)
        assert any(x.kind=="table" and x.page==2 for x in passages)
        spans,text,_=r.retrieve(db,passages,pages,qs,contract,1200,1)
        assert spans and {s.page for s in spans}=={2}
        assert "[p2l3] IOVDD" in text
        assert len(text.encode())<=1200
        assert r.retrieve(db,passages,pages,qs,contract,1,1)[0]==[]


def test_neighbor_respects_page_cap():
    pages=[["1.1. Device supply","IOVDD voltage"] , ["continuation data"]]
    qs=[{"field_id":"s","question":"IOVDD voltage"}]
    contract={"fields":{"s":{"search_terms":[]}}}
    with sqlite3.connect(":memory:") as db:
        passages=r.build_index(db,["",""],pages)
        spans,_,_=r.retrieve(db,passages,pages,qs,contract,1000,2)
        assert {s.page for s in spans}=={1,2}
        spans,_,_=r.retrieve(db,passages,pages,qs,contract,1000,1)
        assert {s.page for s in spans}=={1}


def test_deterministic_explicit_supply_only():
    from benchmarks import run_document_eval_v2 as v2
    def fmt(*cells):
        return "".join(f"{x:<16}" for x in cells).rstrip()
    lines=["Recommended operating conditions",
           fmt("Parameter","Symbol","Minimum","Maximum","Units","Comment"),
           fmt("Supply voltage","VDD","1.8","3.3","V"),
           fmt("Input voltage","VIL","0.1","0.2","V"),
           fmt("Supply voltage","VCC","1.8","3.3","V","conditional")]
    pages=[lines]
    spans=[v2.render_span(1,1,len(lines),pages)]
    qs=[{"field_id":"operating_supply","question":"Supply voltage"}]
    spec={"fields":{"operating_supply":{"members":{"ranges":{"rows":{
        "domain":"text","minimum_v":"number?","maximum_v":"number?","nominal_v":"number?"
    },"key":["domain"],"require_any":["minimum_v","maximum_v","nominal_v"]}}}}}
    answers=r.deterministic_supply(qs,spec,spans,pages,{"document_id":"fixture","sha256":"a"*64})
    assert [x["domain"] for x in answers[0]["members"]["ranges"]["value"]]==["VDD"]
