from decimal import Decimal
from pathlib import Path
import sqlite3

import pytest

from circuitcity.parts.catalog import Catalog, NumericFilter, RetailOffer, decimal_key, normalize_scalar


def make_source(path: Path, *, invalid: bool = False) -> None:
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
        INSERT INTO meta VALUES ('format','source-db-v2');
        CREATE TABLE jlc_components(lcsc INTEGER PRIMARY KEY,fetched_at INTEGER,present INTEGER,
            category TEXT,subcategory TEXT,mfr TEXT,package TEXT,manufacturer TEXT,
            library_type TEXT,preferred INTEGER,last_on_stock INTEGER,description TEXT,
            datasheet TEXT,stock INTEGER,price TEXT,attributes TEXT,assembly INTEGER);
        CREATE TABLE lcsc_components(lcsc INTEGER PRIMARY KEY,manufacturer TEXT,attributes TEXT);
        """)
        for code, raw, present in [(1,"4.7kΩ",1),(2,"4700.0000000000000001 ohm",1),
                                   (3,"4.7kΩ @ 25C",1),(4,"4.7kΩ",0)]:
            db.execute("INSERT INTO jlc_components VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (code, 100, present, "Resistors", "Chip", "R47", "0402", "Example",
                        "base", 0, 99, "resistor", "https://example.com/r.pdf", 300,
                        "bad" if invalid else "1-9:0.010,10-:0.002",
                        '{"Resistance":"' + raw + '","Other":"1mA"}', 1))
        db.execute("INSERT INTO lcsc_components VALUES (1,'Example','{\"Resistance\":\"5kΩ\"}')")


def test_numeric_normalization_exact_order():
    assert normalize_scalar("4.7kΩ") == (Decimal("4700"), "ohm")
    assert normalize_scalar("0.1 µF") == (Decimal("0.0000001"), "F")
    assert normalize_scalar("2mA") == (Decimal("0.002"), "A")
    assert normalize_scalar("2MA") == (Decimal("2000000"), "A")
    assert normalize_scalar("2-4 V") is None
    assert normalize_scalar("2V @ 25°C") is None
    assert normalize_scalar("2") is None
    values = list(map(Decimal, ["-10", "-1.00001", "-1", "-0.1", "0", "0.01", "1",
                                "1.00001", "10", "4700", "4700.0000000000000001"]))
    assert sorted(reversed(values), key=decimal_key) == values
    assert decimal_key(Decimal("4.700")) == decimal_key(Decimal("4.7"))


def test_import_search_audit_and_retail(tmp_path):
    src = tmp_path / "upstream.sqlite3"
    make_source(src)
    cat = Catalog(tmp_path / "shared")
    snapshot = cat.refresh(src, source_url="https://example.com/cache.zip",
                           retail=(RetailOffer("C1", 12, "2026-12-12T00:00:00Z",
                                               "https://example.com/retail",
                                               ((1, None, "0.03"),)),))
    exact = NumericFilter("Resistance", "ohm", Decimal("4700"), Decimal("4700"))
    result = cat.search(category="Resistors", numeric=(exact,))
    assert result.snapshot == snapshot
    assert [p["lcsc"] for p in result.candidates] == ["C1"]
    assert result.candidates[0]["retail_stock"] == 12
    assert result.candidates[0]["assembly_stock"] == 300
    assert len(cat.search(manufacturer="Example", mpn="R47").candidates) == 3
    assert len(cat.search(include_absent=True).candidates) == 4
    assert cat.search(numeric=(NumericFilter("Resistance", "ohm", Decimal("5000"),
                                             source="lcsc"),)).candidates[0]["lcsc"] == "C1"
    details = cat.details(snapshot, "C1")
    assert [p["usd"] for p in details["prices"]] == ["0.010", "0.002", "0.03"]
    assert cat.details(snapshot, "C2")["retail"] is None
    cat.reject(result.query_id, "C1", "Wrong power rating")
    with pytest.raises(ValueError):
        cat.reject(result.query_id, "C2", "not returned")
    with sqlite3.connect(cat.root / "audit.sqlite3") as db:
        assert db.execute("SELECT reason FROM decisions").fetchone()[0] == "Wrong power rating"
    src.unlink()
    assert Catalog(tmp_path / "shared").search(snapshot=snapshot).candidates
    assert (cat.snapshots / snapshot / "source.sqlite3").is_file()


def test_failed_refresh_does_not_replace_snapshot(tmp_path):
    src = tmp_path / "good.db"
    make_source(src)
    cat = Catalog(tmp_path / "shared")
    old = cat.refresh(src, source_url="fixture")
    broken = tmp_path / "broken.db"
    make_source(broken, invalid=True)
    with pytest.raises(ValueError):
        cat.refresh(broken, source_url="fixture")
    assert cat.current() == old
    with sqlite3.connect(src) as db:
        db.execute("UPDATE jlc_components SET stock=12")
    new = cat.refresh(src, source_url="fixture")
    assert new != old
    assert cat.search().candidates[0]["assembly_stock"] == 12
    assert cat.search(snapshot=old).candidates[0]["assembly_stock"] == 300


def test_catalog_benchmark_import_and_reuse(tmp_path):
    import json
    import subprocess
    import sys
    source = tmp_path / "catalog.sqlite3"
    make_source(source)
    script = Path(__file__).resolve().parents[1] / "benchmarks/run_catalog_benchmark.py"
    command = [sys.executable, str(script), "--knowledge-root", str(tmp_path / "knowledge")]
    first = json.loads(subprocess.run(command + ["--import-source", str(source),
                        "--source-url", "https://example.com/cache.zip"], check=True,
                        capture_output=True, text=True).stdout)
    assert first["part_count"] == 4 and first["network_requests"] == 0
    assert first["import_seconds"] is not None and first["queries"]
    source.unlink()
    second = json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)
    assert second["snapshot"] == first["snapshot"]
    assert second["import_seconds"] is None and second["network_requests"] == 0


def test_repeated_price_starts_preserve_conflicting_tiers(tmp_path):
    source = tmp_path / "upstream.sqlite3"
    make_source(source)
    with sqlite3.connect(source) as db:
        db.execute("UPDATE jlc_components SET price=? WHERE lcsc=1",
                   ("1-9:0.010,1-9:0.010,1-9:0.020,1-5:0.030,10-:0.002",))
    cat = Catalog(tmp_path / "shared")
    snap = cat.refresh(source, source_url="fixture", retail=(
        RetailOffer("C1", 100, "2026-12-12T00:00:00Z", "fixture",
                    ((1, None, "0.03"), (1, None, "0.04"))),))
    details = cat.details(snap, "C1")
    assembly = [p for p in details["prices"] if p["channel"] == "assembly"]
    assert {(p["qty_from"], p["qty_to"], p["usd"]) for p in assembly} == {
        (1, 9, "0.010"), (1, 9, "0.020"), (1, 5, "0.030"), (10, None, "0.002")}
    assert len(assembly) == 4
    assert len([p for p in details["prices"] if p["channel"] == "retail"]) == 2
    with sqlite3.connect(cat.snapshots / snap / "index.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM prices WHERE lcsc='C1' AND channel='assembly'").fetchone()[0] == 5
        assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "3"
    with sqlite3.connect(cat.snapshots / snap / "source.sqlite3") as db:
        assert db.execute("SELECT price FROM jlc_components WHERE lcsc=1").fetchone()[0] == "1-9:0.010,1-9:0.010,1-9:0.020,1-5:0.030,10-:0.002"


def test_refresh_reuses_existing_snapshot_and_category_index(tmp_path, monkeypatch):
    import circuitcity.parts.catalog as module
    src = tmp_path / "upstream.sqlite3"
    make_source(src)
    cat = Catalog(tmp_path / "shared")
    phases = []
    snapshot = cat.refresh(src, source_url="fixture", progress=lambda p, n: phases.append((p, n)))
    assert ("build_indexes", 4) in phases
    assert ("published", 4) in phases
    monkeypatch.setattr(module, "_attributes", lambda _: pytest.fail("unexpected re-index"))
    phases.clear()
    assert cat.refresh(src, source_url="fixture", progress=lambda p, n: phases.append((p, n))) == snapshot
    assert ("reuse_snapshot", 0) in phases
    assert cat.search(category="Resistors").candidates[0]["lcsc"] == "C1"
    with sqlite3.connect(cat.snapshots / snapshot / "index.sqlite3") as db:
        assert "category_order_idx" in {r[1] for r in db.execute("PRAGMA index_list(parts)")}
