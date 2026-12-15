import json
import sqlite3

import pytest
from pydantic import ValidationError

from benchmarks import run_document_eval_v2 as v2


def test_contract_covers_questions_and_fixed_members():
    fixture=json.loads(v2.v1.FIXTURE.read_text())
    contract=json.loads(v2.CONTRACT.read_text())
    qs=[q for _,batch in v2.v1.batches(fixture,3) for q in batch]
    assert len(qs)==23
    assert set(contract["fields"])=={q["field_id"] for q in qs}
    for _,batch in v2.v1.batches(fixture,3):
        schema=v2.response_model(batch,contract).model_json_schema()
        assert set(schema["required"])=={q["field_id"] for q in batch}
    model=v2.response_model([{"field_id":"dma"}],contract)
    assert model.model_validate({"dma":{"implemented_channel_count":None}})
    with pytest.raises(ValidationError):
        model.model_validate({"dma":{}})
    with pytest.raises(ValidationError):
        model.model_validate({"dma":{"implemented_channel_count":None,"ip_maximum":16}})
    with pytest.raises(ValidationError):
        model.model_validate({"dma":{"implemented_channel_count":{"value":"12","conditions":[],"evidence":["p1l1"]}}})


def test_retrieval_and_numeric_evidence_guard():
    pages=[["Unrelated header"],["DMA has twelve channels", "Other data 16"],["DMA overview"]]
    contract={"fields":{"dma":{"members":{"implemented_channel_count":"int"},"search_terms":["DMA channels"]}}}
    qs=[{"field_id":"dma","question":"How many DMA channels are implemented?"}]
    with sqlite3.connect(":memory:") as db:
        v2.v1.index_pages(db,pages)
        spans,traces=v2.retrieve(db,pages,qs,contract,10000)
        assert any(s.page==2 for s in spans)
        assert traces
        assert not v2.retrieve(db,pages,qs,contract,1)[0]
    model=v2.response_model(qs,contract)
    source={"document_id":"test","sha256":"a"*64}
    def member(value,evidence):
        response=model.model_validate({"dma":{"implemented_channel_count":{
            "value":value,"conditions":[],"evidence":[evidence]}}})
        return v2.reconstruct(response,qs,contract,spans,pages,source)[0]["members"]["implemented_channel_count"]
    good=member(12,"p2l1")
    assert good["status"]=="proposed" and good["evidence"][0]["quote"]==pages[1][0]
    assert member(16,"p2l1")["reason"]=="NUMERIC_VALUE_NOT_IN_CITATION"
    assert member(12,"p999l1")["reason"]=="CITATION_OUTSIDE_RETRIEVED_SPANS"
    assert member(12,"p2l1-p3l1")["reason"]=="CITATION_OUTSIDE_RETRIEVED_SPANS"
    # A literal match is not semantic verification: an unrelated 16 is still only proposed.
    assert member(16,"p2l2")["status"]=="proposed"


def test_table_and_partial_members():
    contract=json.loads(v2.CONTRACT.read_text())
    qs=[{"field_id":"operating_supply"},{"field_id":"core_regulator"}]
    model=v2.response_model(qs,contract)
    row={"domain":"VDD","minimum_v":1.2,"maximum_v":3.3,"nominal_v":None,
         "conditions":[],"evidence":["p1l1"]}
    raw={"operating_supply":{"ranges":[row,row]},
         "core_regulator":dict.fromkeys(contract["fields"]["core_regulator"]["members"])}
    raw["core_regulator"]["setting_minimum_v"]={"value":0.8,"conditions":[],"evidence":["p1l2"]}
    pages=[["VDD 1.2 to 3.3 V","Setting 0.80 V"]]
    spans=[v2.render_span(1,1,2,pages)]
    result=v2.reconstruct(model.model_validate(raw),qs,contract,spans,pages,
                          {"document_id":"test","sha256":"a"*64})
    assert result[0]["members"]["ranges"]["status"]=="partial"
    assert result[0]["members"]["ranges"]["rejected_rows"][0]["reason"]=="DUPLICATE_ROW"
    assert result[1]["status"]=="partial"
    assert result[1]["members"]["setting_minimum_v"]["value"]==0.8


def test_duplicate_keys_and_nonfinite_numbers_rejected():
    contract=json.loads(v2.CONTRACT.read_text())
    model=v2.response_model([{"field_id":"dma"}],contract)
    with pytest.raises(ValueError,match="DUPLICATE_JSON_KEY"):
        v2.parse_response('{"dma":{"implemented_channel_count":null,"implemented_channel_count":null}}',model)
    with pytest.raises(ValueError,match="NONFINITE_JSON_NUMBER"):
        v2.parse_response('{"dma":{"implemented_channel_count":NaN}}',model)
