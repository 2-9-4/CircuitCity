import json
from uuid import uuid4

import pytest

from benchmarks import document_navigation as n
from benchmarks import run_document_eval_v2 as v2
from circuitcity.contracts.artifacts import ArtifactRef
from circuitcity.tools.registry import ToolError


class Context:
    def __init__(self,task_id,ref,manifest):
        from types import SimpleNamespace
        self.spec=SimpleNamespace(task_id=task_id,operation=n.OPERATION,operation_version=n.VERSION,
                                  inputs=SimpleNamespace(artifacts=(ref,)))
        self.manifest=manifest
    def read(self,path,ref):
        assert path==n.INPUT_PATH and ref in self.spec.inputs.artifacts
        return self.manifest


def fixture():
    pages=[["Contents","1.1. Memory ..... 3"],["Chapter 1. Introduction","1.1. Memory",
            "Six banks of SRAM","Table 1. SRAM banks","Bank   Size","0      64 kB",
            "1.2. Power","VDD voltage"],["Chapter 2. Peripherals","2.1. DMA","12 DMA channels"]]
    doc=n.Document(pages)
    tid=uuid4()
    ref=ArtifactRef(artifact_id=uuid4(),sha256="a"*64)
    model=v2.response_model([{"field_id":"dma"}],json.loads(v2.CONTRACT.read_text()))
    nav=n.Navigation(doc,tid,ref,b"manifest",model)
    return doc,nav,Context(tid,ref,b"manifest")


def test_hierarchy_and_table_locations():
    doc,nav,ctx=fixture()
    try:
        root=nav.contents(ctx,n.Empty()).data
        assert [c["id"] for c in root["chapters"]]==["1","2"]
        ch=nav.section(ctx,n.SectionRequest(section_id="1")).data
        assert [x["id"] for x in ch["items"]]==["1.1","1.2"]
        sec=nav.section(ctx,n.SectionRequest(section_id="1.1")).data
        assert sec["section"]["first_page"]==2
        table=sec["items"][0]["id"]
        assert "64 kB" in nav.table(ctx,n.TableRequest(table_id=table)).data["text"]
        read=nav.read_section(ctx,n.ReadSectionRequest(section_id="1.1",page=2)).data
        assert "Six banks" in read["text"] and "VDD voltage" not in read["text"]
        with pytest.raises(ToolError,match="PAGE_OUTSIDE_SECTION"):
            nav.read_section(ctx,n.ReadSectionRequest(section_id="1.1",page=3))
    finally:
        doc.close()


def test_search_does_not_authorize_citation_and_scope_is_exact():
    doc,nav,ctx=fixture()
    try:
        hits=nav.search(ctx,n.SearchRequest(query="DMA channels",section_id="2")).data["hits"]
        assert hits[0]["page"]==3 and nav.spans()==[]
        nav.page(ctx,n.PageRequest(page=3,first_line=3,max_lines=1))
        assert nav.spans()[0].first==3
        with pytest.raises(ToolError,match="DOCUMENT_SCOPE_DENIED"):
            nav.contents(Context(uuid4(),nav.ref,b"manifest"),n.Empty())
        nav.max_bytes=nav.bytes
        with pytest.raises(ToolError,match="DOCUMENT_BYTE_BUDGET"):
            nav.contents(ctx,n.Empty())
    finally:
        doc.close()


def test_actual_pinned_outline():
    from circuitcity.parts.evidence import extract_pdf_text
    f=json.loads(v2.v1.FIXTURE.read_text())
    pdf=v2.v1.ROOT/"pdfs/rp2040-datasheet.pdf"
    raw=pdf.read_bytes()
    assert v2.v1.digest(raw)==f["source"]["sha256"]
    doc=n.Document([p.splitlines() for p in extract_pdf_text(raw)])
    try:
        assert len(doc.pages)==615
        assert len(doc.sections)>100
        assert doc.sections["2.6.2"].start[0]==123
        assert "SRAM" in doc.sections["2.6.2"].title
        assert doc.children(None)
        assert len(doc.captions)>100
    finally:
        doc.close()


def test_placeholder_is_not_a_proposed_answer():
    a=[{"field_id":"reset","members":{"timing_requirements":{"status":"proposed","value":"null"}}}]
    assert n.reject_text_placeholders(a)[0]["status"]=="insufficient_evidence"


def test_json_string_wire_preserves_strict_questionnaire():
    doc,nav,ctx=fixture()
    try:
        schema=nav.registry(submission_wire="json-string").get("submit_result_v1").input_schema
        assert set(schema["properties"])=={"json_text"}
        assert schema["properties"]["json_text"]["type"]=="string"
        valid={"dma":{"implemented_channel_count":{"value":12,"conditions":[],"evidence":["p3l3"]}}}
        assert n.decode_submission(n.JsonSubmission(json_text=json.dumps(valid)),nav.model).model_dump()==valid
        for bad in ['{dma: {}}', '{"dma":{} }', '{"dma":{"implemented_channel_count":null},"dma":{}}',
                    '{"dma":{"implemented_channel_count":{"value":"12","conditions":[],"evidence":["p3l3"]}}}']:
            with pytest.raises(ToolError,match="SUBMISSION_JSON_INVALID"):
                n.decode_submission(n.JsonSubmission(json_text=bad),nav.model)
    finally:
        doc.close()


def test_native_final_navigation_has_no_submission_capability():
    doc,nav,ctx=fixture()
    try:
        reg=nav.registry(submission_wire="native-final")
        assert reg.get("submit_result_v1") is None
        assert reg.get("finish_reading_v1") is not None
        with pytest.raises(ToolError,match="NO_READ_EVIDENCE"):
            nav.finish_reading(ctx,n.Empty())
        nav.page(ctx,n.PageRequest(page=3,first_line=3,max_lines=1))
        assert nav.finish_reading(ctx,n.Empty()).data=={"finished":True}
    finally:
        doc.close()
