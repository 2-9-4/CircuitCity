"""Offline full-document baseline invariants; no model invocation."""
import importlib.util
from pathlib import Path
import sqlite3
import sys

import pytest

SPEC = importlib.util.spec_from_file_location("document_eval_fixture",
    Path(__file__).resolve().parents[1]/"benchmarks/run_document_eval.py")
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def test_full_document_retrieval_and_revision_citations():
    pages = [["Introduction"], ["Other content"], ["", "Maximum SPI rate 24 MHz in master mode"]]
    db = sqlite3.connect(":memory:")
    MODULE.index_pages(db,pages)
    questions = [{"field_id":"spi","question":"What is the maximum SPI rate?"}]
    spans,traces=MODULE.retrieve(db,pages,questions,10000)
    assert any(s.page==3 for s in spans)
    assert traces[0]["ranked_spans"][0]["page"]==3
    raw={"answers":[{"field_id":"spi","status":"found","unresolved":"","facts":[
        {"subject":"SPI","property":"maximum rate","value":"24","unit":"MHz",
         "rating_class":"operating_maximum","conditions":["master mode"],
         "evidence":[{"page":3,"first_line":2,"last_line":2}]}]}]}
    answer=MODULE.Response.model_validate(raw)
    source={"document_id":"fixture","sha256":"a"*64}
    result=MODULE.reconstruct(answer,questions,spans,pages,source)
    ref=result[0]["facts"][0]["evidence"][0]
    assert ref["quote"]==pages[2][1] and ref["sha256"]=="a"*64
    raw["answers"][0]["facts"][0]["evidence"][0]["page"]=1
    with pytest.raises(ValueError,match="CITATION_OUTSIDE"):
        MODULE.reconstruct(MODULE.Response.model_validate(raw),questions,spans,pages,source)
    raw["answers"][0]["field_id"]="other"
    with pytest.raises(ValueError,match="FIELD_COVERAGE"):
        MODULE.reconstruct(MODULE.Response.model_validate(raw),questions,spans,pages,source)
    assert not MODULE.retrieve(db,pages,questions,1)[0]
    db.close()


def test_questionnaire_batches_cover_exact_fields():
    import json
    fixture=json.loads(MODULE.FIXTURE.read_text())
    groups=list(MODULE.batches(fixture,3))
    ids=[q["field_id"] for _,qs in groups for q in qs]
    assert len(ids)==len(set(ids))==23
    assert all(1<=len(qs)<=3 for _,qs in groups)
