import sqlite3

import pytest

from circuitcity.parts.evidence import EvidenceCache, PartIdentity, Source

PDF = b"%PDF-1.4\nsynthetic fixture bytes; extractor is stubbed"
PART = PartIdentity("Example", "ABC123")
OTHER = PartIdentity("Example", "ABC123X")
SOURCE = Source("Example", "https://example.com/ds.pdf", "datasheet", "R1")
PAGES = ["Ordering: ABC123X only", "Ordering: ABC123\nTable 4: Vmax 12 V at 25 C"]


def test_missing_manual_resume_dedup_and_offline(tmp_path):
    cache = EvidenceCache(tmp_path, extractor=lambda _: PAGES)
    calls = []

    def fails(url):
        calls.append(url)
        raise OSError("no network")

    assert cache.acquire(PART, SOURCE, fetch=fails) is None
    assert cache.acquire(PART, SOURCE, fetch=fails) is None
    assert calls == [SOURCE.url]
    assert cache.eligibility(PART, ("vmax",)).status == "BLOCKED_MISSING_DATASHEET"
    source_id = cache.upload(PART, SOURCE, PDF)
    alternate = Source("Example", "https://example.com/mirror.pdf", "datasheet", "R1")
    assert cache.upload(OTHER, alternate, PDF) != source_id
    assert len(list(cache.blobs.glob("*.pdf"))) == 1
    assert cache.search_pages("Vmax", source_id=source_id)[0]["page"] == 2
    assert cache.eligibility(PART, ()).status == "BLOCKED_MISSING_DATASHEET"
    with pytest.raises(ValueError):
        cache.verify_applicability(PART, source_id, page=1, quote="ABC123X",
                                   reviewer="human", rationale="wrong suffix")
    with pytest.raises(ValueError):
        cache.verify_applicability(PART, source_id, page=1, quote="ABC123",
                                   reviewer="human", rationale="substring")
    cache.verify_applicability(PART, source_id, page=2, quote="Ordering: ABC123",
                               reviewer="human", rationale="Exact ordering row")
    assert cache.eligibility(PART, ("vmax",)).status == "BLOCKED_MISSING_EVIDENCE"
    assert cache.eligibility(OTHER, ()).status == "BLOCKED_MISSING_DATASHEET"
    with pytest.raises(ValueError):
        cache.propose_fact(PART, source_id, name="vmax", value="20 V", page=2,
                           locator="Table 4", quote="20 V", conditions="25 C",
                           proposed_by="model")
    fact = cache.propose_fact(PART, source_id, name="vmax", value="12 V", page=2,
                              locator="Table 4", quote="Vmax 12 V at 25 C",
                              conditions="25 C", proposed_by="model")
    assert cache.eligibility(PART, ("vmax",)).status == "BLOCKED_MISSING_EVIDENCE"
    with pytest.raises(ValueError):
        cache.verify_fact(fact, "model")
    cache.verify_fact(fact, "human")
    reopened = EvidenceCache(tmp_path, extractor=lambda _: pytest.fail("re-extraction"))
    assert reopened.acquire(PART, SOURCE, fetch=lambda _: pytest.fail("network")) == source_id
    assert reopened.eligibility(PART, ("vmax",)).status == "eligible"
    assert reopened.facts(PART)[0]["locator"] == "Table 4"
    with sqlite3.connect(cache.root / "evidence.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM documents").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == 2
    next(cache.blobs.glob("*.pdf")).unlink()
    assert reopened.eligibility(PART, ("vmax",)).status == "BLOCKED_MISSING_DATASHEET"


def test_application_note_never_satisfies_datasheet_gate(tmp_path):
    cache = EvidenceCache(tmp_path, extractor=lambda _: PAGES)
    note = Source("Example", "https://example.com/note.pdf", "application_note")
    sid = cache.upload(PART, note, PDF)
    assert cache.search_pages("ABC123", source_id=sid)
    with pytest.raises(ValueError):
        cache.verify_applicability(PART, sid, page=2, quote="Ordering: ABC123",
                                   reviewer="human", rationale="Not a datasheet")
    assert cache.eligibility(PART, ()).status == "BLOCKED_MISSING_DATASHEET"


def test_series_ordering_review(tmp_path):
    cache = EvidenceCache(tmp_path, extractor=lambda _: ["ABC family: suffix 123 = option A"])
    sid = cache.upload(PART, SOURCE, PDF)
    with pytest.raises(ValueError):
        cache.verify_applicability(PART, sid, page=1, quote="ABC family: suffix 123 = option A",
                                   reviewer="human", method="ordering_code",
                                   rationale="similar family")
    cache.verify_applicability(PART, sid, page=1, quote="ABC family: suffix 123 = option A",
                               reviewer="human", method="ordering_code",
                               rationale="ABC123 = ABC family, suffix 123, option A")
    assert cache.eligibility(PART, ()).status == "eligible"


def test_invalid_pdf_and_wrong_manufacturer(tmp_path):
    cache = EvidenceCache(tmp_path, extractor=lambda _: PAGES)
    with pytest.raises(ValueError):
        cache.upload(PART, SOURCE, b"<html>not a pdf</html>")
    with pytest.raises(ValueError):
        cache.upload(PartIdentity("Different", "ABC123"), SOURCE, PDF)
