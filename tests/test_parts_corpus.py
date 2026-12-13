"""Real document corpus: no downloader, no provider, no remote requests."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from circuitcity.parts.evidence import EvidenceCache, PartIdentity, Source

ROOT = Path(__file__).parent / "fixtures/datasheets"
ENTRIES = json.loads((ROOT / "manifest.json").read_text())["documents"]
PUBLIC_LOCK = json.loads((ROOT / "lock.json").read_text())["documents"]
USE_LOCAL = os.environ.get("CIRCUITCITY_TEST_LOCAL_PDFS") == "1"
LOCAL_LOCK = (json.loads((ROOT / "local/lock.json").read_text())["documents"]
              if USE_LOCAL else {})
CASES = [(entry, lock[entry["id"]], ROOT / folder / entry["filename"])
         for entry in ENTRIES
         for lock, folder in [(PUBLIC_LOCK, "pdfs")] + ([(LOCAL_LOCK, "local")] if USE_LOCAL else [])
         if entry["id"] in lock and entry["distribution"] == ("public" if folder == "pdfs" else "local")]


def test_manifest_and_pins():
    assert len({e["id"] for e in ENTRIES}) == len(ENTRIES)
    assert len({e["filename"] for e in ENTRIES}) == len(ENTRIES)
    public = {e["id"]: e for e in ENTRIES if e["distribution"] == "public"}
    assert PUBLIC_LOCK.keys() <= public.keys()
    assert {p.name for p in (ROOT / "pdfs").glob("*.pdf")} == {
        public[key]["filename"] for key in PUBLIC_LOCK}
    for entry in public.values():
        assert entry["license"] == "CC-BY-ND-4.0"
    if USE_LOCAL:
        local = {e["id"]: e for e in ENTRIES if e["distribution"] == "local"}
        assert LOCAL_LOCK.keys() <= local.keys()
        assert {p.name for p in (ROOT / "local").glob("*.pdf")} == {
            local[key]["filename"] for key in LOCAL_LOCK}


@pytest.mark.parametrize("entry,record,path", CASES, ids=[entry["id"] for entry, _, _ in CASES])
def test_real_pdf_index_and_offline_reuse(tmp_path, entry, record, path):
    data = path.read_bytes()
    assert len(data) == record["size"]
    assert hashlib.sha256(data).hexdigest() == record["sha256"]
    cache = EvidenceCache(tmp_path)
    part = PartIdentity(entry["manufacturer"], entry["mpn"])
    source = Source(entry["manufacturer"], entry["url"], entry["kind"],
                    record["revision"] or record["sha256"])
    sid = cache.upload(part, source, data)
    import sqlite3
    with sqlite3.connect(cache.root / "evidence.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM pages").fetchone()[0] == record["pages"]
    matches = cache.search_pages(entry["query"], source_id=sid)
    assert matches
    assert all(1 <= row["page"] <= record["pages"] for row in matches)
    reopened = EvidenceCache(tmp_path, extractor=lambda _: pytest.fail("Re-extraction"))
    assert reopened.acquire(part, source, fetch=lambda _: pytest.fail("Network")) == sid
    assert reopened.upload(part, source, data) == sid
    assert len(list(reopened.blobs.glob("*.pdf"))) == 1
    # A successful parser and manufacturer name do not establish applicability.
    assert reopened.eligibility(part, ()).status == "BLOCKED_MISSING_DATASHEET"
