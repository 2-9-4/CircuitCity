"""No Docling installation, network or model needed for retrieval tests."""
import sqlite3

from benchmarks import run_document_eval_docling as d


def test_docling_rank_and_original_evidence():
    md = ["Unrelated clock registers", "## SRAM\n| Capacity | 264 KB |", "USB controller"]
    pages = [["Unrelated clock registers"], ["SRAM capacity is 264 KB."], ["USB controller"]]
    qs = [{"field_id":"sram","question":"SRAM capacity"}]
    contract = {"fields":{"sram":{"search_terms":["SRAM capacity"]}}}
    with sqlite3.connect(":memory:") as db:
        d.index(db,md)
        spans,text,trace=d.retrieve(db,md,pages,qs,contract,2000,1)
        assert [s.page for s in spans]==[2]
        assert "| Capacity | 264 KB |" in text
        assert "[p2l1] SRAM capacity is 264 KB." in text
        assert trace[0]["ranked_pages"][0]==2
        assert d.retrieve(db,md,pages,qs,contract,1,1)[0]==[]


def test_round_robin_retrieval_covers_multiple_questions():
    md=["SRAM memory capacity", "USB speed mode", "SRAM memory bank"]
    qs=[{"field_id":"s","question":"SRAM"},{"field_id":"u","question":"USB"}]
    contract={"fields":{"s":{"search_terms":[]},"u":{"search_terms":[]}}}
    with sqlite3.connect(":memory:") as db:
        d.index(db,md)
        spans,_,_=d.retrieve(db,md,[[x] for x in md],qs,contract,2000,2)
        assert set(s.page for s in spans) & {1,3}
        assert 2 in [s.page for s in spans]
