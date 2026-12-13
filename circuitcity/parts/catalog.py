"""Versioned jlcparts source-db-v2 snapshots and offline parametric search."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass
from decimal import Decimal
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from typing import Any
from uuid import uuid4

from circuitcity.storage.workspace import default_knowledge_root

SCHEMA_VERSION = 3
PREFIX = {"": 0, "p": -12, "n": -9, "u": -6, "m": -3, "k": 3,
          "K": 3, "M": 6, "G": 9, "T": 12, "f": -15}
UNITS = {"Ω": "ohm", "Ω": "ohm", "Ohm": "ohm", "ohms": "ohm",
         "ohm": "ohm", "V": "V", "A": "A", "W": "W", "F": "F",
         "H": "H", "Hz": "Hz", "s": "s", "m": "m"}
SCALAR = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*"
                    r"([fpnumkKMGT]?)\s*(Ω|Ω|Ohm|ohms|ohm|Hz|V|A|W|F|H|s|m)")


def normalize_scalar(raw: object) -> tuple[Decimal, str] | None:
    """Only unambiguous unit-bearing scalars; ranges/conditions remain raw."""
    if not isinstance(raw, str):
        return None
    match = SCALAR.fullmatch(raw.strip().replace("µ", "u").replace("μ", "u"))
    if not match:
        return None
    value = Decimal(match[1])
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        return None
    result = Decimal((sign, digits, exponent + PREFIX[match[2]]))
    try:
        decimal_key(result)
    except ValueError:
        return None
    return result, UNITS[match[3]]


def decimal_key(value: Decimal) -> str:
    """Exact lexicographic ordering, not SQLite REAL. Bounded input representation."""
    if not value.is_finite():
        raise ValueError("Nonfinite numeric value")
    if not value:
        return "1"
    sign, digits, exponent = value.as_tuple()
    adjusted = value.adjusted()
    if not isinstance(exponent, int) or not -9999 <= adjusted <= 9999:
        raise ValueError("Decimal exponent out of range")
    significant = "".join(map(str, digits)).rstrip("0")
    if len(significant) > 50:
        raise ValueError("Decimal precision exceeds 50 significant digits")
    magnitude = f"{adjusted + 9999:05d}" + significant.ljust(50, "0")
    if sign:
        return "0" + "".join(str(9 - int(c)) for c in magnitude)
    return "2" + magnitude


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_only(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _attributes(value: str) -> dict[str, Any]:
    result = json.loads(value)
    if not isinstance(result, dict):
        raise ValueError("Expected attribute object")
    return result


@dataclass(frozen=True)
class NumericFilter:
    name: str
    unit: str
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    source: str = "jlc"

    def __post_init__(self) -> None:
        if self.source not in ("jlc", "lcsc") or self.unit not in UNITS.values():
            raise ValueError("Unknown attribute source or canonical unit")
        for bound in (self.minimum, self.maximum):
            if bound is not None:
                decimal_key(bound)
        if self.minimum is not None and self.maximum is not None:
            if self.minimum > self.maximum:
                raise ValueError("Inverted bounds")


@dataclass(frozen=True)
class RetailOffer:
    lcsc: str
    stock: int | None
    observed_at: str
    source_url: str
    # (minimum quantity, maximum or None, USD unit-price as decimal string)
    prices: tuple[tuple[int, int | None, str], ...] = ()


@dataclass(frozen=True)
class SearchResult:
    query_id: str
    snapshot: str
    candidates: tuple[dict[str, Any], ...]


INDEX = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE parts(
    lcsc TEXT PRIMARY KEY, manufacturer TEXT, mpn TEXT, category TEXT NOT NULL,
    subcategory TEXT NOT NULL, package TEXT NOT NULL, description TEXT NOT NULL,
    present INTEGER NOT NULL, assembly INTEGER, library_type TEXT NOT NULL,
    preferred INTEGER NOT NULL, assembly_stock INTEGER NOT NULL,
    fetched_at INTEGER NOT NULL, datasheet TEXT NOT NULL, last_on_stock INTEGER NOT NULL
);
CREATE TABLE attrs(lcsc TEXT NOT NULL, source TEXT NOT NULL, name TEXT NOT NULL,
    raw TEXT NOT NULL, unit TEXT, value TEXT, sort_key TEXT,
    PRIMARY KEY(lcsc, source, name));
CREATE TABLE prices(lcsc TEXT NOT NULL, channel TEXT NOT NULL, qty_from INTEGER NOT NULL,
    qty_to INTEGER, usd TEXT NOT NULL);
CREATE TABLE retail(lcsc TEXT PRIMARY KEY, stock INTEGER, observed_at TEXT NOT NULL,
    source_url TEXT NOT NULL);
"""
SECONDARY_INDEXES = """
CREATE INDEX identity_idx ON parts(manufacturer, mpn);
CREATE INDEX category_idx ON parts(category, subcategory, package);
CREATE INDEX category_order_idx ON parts(category, lcsc, present);
CREATE INDEX numeric_idx ON attrs(source, name, unit, sort_key, lcsc);
CREATE INDEX prices_lookup ON prices(lcsc, channel, qty_from);
"""
AUDIT = """
CREATE TABLE IF NOT EXISTS queries(id TEXT PRIMARY KEY, snapshot TEXT NOT NULL,
    filters TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS candidates(query_id TEXT NOT NULL, lcsc TEXT NOT NULL,
    PRIMARY KEY(query_id, lcsc));
CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY, query_id TEXT NOT NULL,
    lcsc TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
"""


def _price_row(lcsc: str, channel: str, start: int, end: int | None,
               raw: str) -> tuple[str, str, int, int | None, str]:
    value = Decimal(raw)
    if not value.is_finite() or value < 0 or start < 1 or (end is not None and end < start):
        raise ValueError("Invalid price break")
    # Upstream schedules can repeat a starting quantity, including conflicting
    # ranges or prices. Preserve all records; never silently overwrite a tier.
    return lcsc, channel, start, end, raw


@lru_cache(maxsize=32768)
def _normalized_text(raw: str) -> tuple[str | None, str | None, str | None]:
    parsed = normalize_scalar(raw)
    if parsed is None:
        return None, None, None
    number, unit = parsed
    return unit, str(number), decimal_key(number)


class Catalog:
    def __init__(self, root: Path | None = None):
        self.root = (root or default_knowledge_root()) / "catalog"
        self.root.mkdir(parents=True, exist_ok=True)
        self.snapshots = self.root / "snapshots"
        self.snapshots.mkdir(exist_ok=True)
        with closing(sqlite3.connect(self.root / "audit.sqlite3")) as db, db:
            db.executescript(AUDIT)

    def _activate(self, version: str) -> None:
        pointer = self.root / (".current-" + uuid4().hex)
        try:
            pointer.write_text(version + "\n", encoding="ascii")
            pointer.replace(self.root / "CURRENT")
        finally:
            pointer.unlink(missing_ok=True)

    def refresh(self, source: Path, *, source_url: str,
                retail: tuple[RetailOffer, ...] = (),
                progress: Callable[[str, int], None] | None = None) -> str:
        """Explicit local import. Publish only complete, successfully indexed snapshots."""
        if not source.is_file() or not source_url.strip():
            raise ValueError("An existing source and provenance URL are required")
        staging = Path(tempfile.mkdtemp(prefix=".build-", dir=self.snapshots))
        def report(phase: str, rows: int = 0) -> None:
            if progress is not None:
                progress(phase, rows)

        try:
            report("copy_source")
            raw = staging / "source.sqlite3"
            with closing(_read_only(source)) as upstream, closing(sqlite3.connect(raw)) as copy:
                upstream.backup(copy)
            report("hash_source")
            source_hash = _digest(raw)
            retail_json = _json([asdict(x) for x in sorted(retail, key=lambda x: x.lcsc)])
            (staging / "retail.json").write_text(retail_json, encoding="utf-8")
            version = hashlib.sha256(_json([SCHEMA_VERSION, source_hash, source_url,
                                          retail_json]).encode()).hexdigest()
            target = self.snapshots / version
            if target.is_dir():
                # The backup binds the hash to a consistent SQLite view.
                with closing(self._open(version)) as existing:
                    meta = dict(existing.execute("SELECT key,value FROM meta"))
                if (meta.get("snapshot") != version or meta.get("source_sha256") != source_hash
                        or meta.get("schema_version") != str(SCHEMA_VERSION)
                        or not (target / "source.sqlite3").is_file()
                        or (target / "retail.json").read_text(encoding="utf-8") != retail_json):
                    raise ValueError("Existing snapshot is incomplete or mismatched")
                report("reuse_snapshot")
                self._activate(version)
                return version
            report("load_rows")
            with closing(_read_only(raw)) as src, closing(sqlite3.connect(
                    staging / "index.sqlite3")) as db, db:
                fmt = src.execute("SELECT value FROM meta WHERE key='format'").fetchone()
                if fmt is None or fmt[0] != "source-db-v2":
                    raise ValueError("Expected jlcparts source-db-v2")
                db.executescript(INDEX)
                # Bounded batches; only the private staging DB is modified.
                part_rows: list[tuple[Any, ...]] = []
                attr_rows: list[tuple[Any, ...]] = []
                price_rows: list[tuple[str, str, int, int | None, str]] = []

                def flush() -> None:
                    db.executemany("INSERT INTO parts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", part_rows)
                    db.executemany("INSERT INTO attrs VALUES (?,?,?,?,?,?,?)", attr_rows)
                    db.executemany("INSERT INTO prices VALUES (?,?,?,?,?)", price_rows)
                    part_rows.clear()
                    attr_rows.clear()
                    price_rows.clear()

                count = 0
                for row in src.execute("""
                    SELECT j.*, l.manufacturer AS retail_manufacturer,
                           l.attributes AS retail_attributes
                    FROM jlc_components j LEFT JOIN lcsc_components l USING(lcsc)
                    ORDER BY j.lcsc
                """):
                    lcsc = f"C{row['lcsc']}"
                    manufacturer = (row["manufacturer"] or row["retail_manufacturer"] or "").strip()
                    mpn = row["mfr"].strip()
                    part_rows.append((
                        lcsc, manufacturer or None, mpn or None, row["category"],
                        row["subcategory"], row["package"], row["description"], row["present"],
                        row["assembly"], row["library_type"], row["preferred"], row["stock"],
                        row["fetched_at"], row["datasheet"], row["last_on_stock"]))
                    for origin, payload in (("jlc", row["attributes"]),
                                            ("lcsc", row["retail_attributes"])):
                        if payload is None:
                            continue
                        for name, attr in _attributes(payload).items():
                            unit, value, key = (_normalized_text(attr) if isinstance(attr, str)
                                                else (None, None, None))
                            attr_rows.append((lcsc, origin, name, _json(attr), unit, value, key))
                    for tier in filter(None, row["price"].split(",")):
                        bounds, price = tier.split(":")
                        start, end = bounds.split("-")
                        price_rows.append(_price_row(lcsc, "assembly", int(start),
                                                     int(end) if end else None, price))
                    count += 1
                    if len(part_rows) >= 2048 or len(attr_rows) >= 32768 or len(price_rows) >= 32768:
                        flush()
                    if count % 250000 == 0:
                        report("load_rows", count)
                flush()
                if count == 0 or count != src.execute(
                        "SELECT count(*) FROM jlc_components").fetchone()[0]:
                    raise ValueError("Empty or incomplete catalog")
                for offer in retail:
                    if not offer.source_url.strip() or not offer.observed_at.strip():
                        raise ValueError("Retail observation requires provenance")
                    if offer.stock is not None and offer.stock < 0:
                        raise ValueError("Negative retail stock")
                    if not db.execute("SELECT 1 FROM parts WHERE lcsc=?", (offer.lcsc,)).fetchone():
                        raise ValueError("Retail offer references unknown supplier ID")
                    db.execute("INSERT INTO retail VALUES (?,?,?,?)", (
                        offer.lcsc, offer.stock, offer.observed_at, offer.source_url))
                    for start_qty, end_qty, usd in offer.prices:
                        db.execute("INSERT INTO prices VALUES (?,?,?,?,?)",
                                   _price_row(offer.lcsc, "retail", start_qty, end_qty, usd))
                report("build_indexes", count)
                # Build secondary B-trees in bulk after insertion.
                for statement in SECONDARY_INDEXES.strip().split(";"):
                    if statement.strip():
                        db.execute(statement)
                report("analyze", count)
                db.execute("ANALYZE")
                db.executemany("INSERT INTO meta VALUES (?,?)", [
                    ("schema_version", str(SCHEMA_VERSION)), ("snapshot", version),
                    ("source_sha256", source_hash), ("source_url", source_url),
                    ("part_count", str(count))])
            target = self.snapshots / version
            if not target.exists():
                try:
                    staging.rename(target)
                except OSError:
                    if not target.is_dir():
                        raise
            self._activate(version)
            report("published", count)
            return version
        finally:
            if staging.exists():
                shutil.rmtree(staging)

    def current(self) -> str:
        return (self.root / "CURRENT").read_text(encoding="ascii").strip()

    def _open(self, version: str) -> sqlite3.Connection:
        if not re.fullmatch(r"[0-9a-f]{64}", version):
            raise ValueError("Invalid snapshot identifier")
        return _read_only(self.snapshots / version / "index.sqlite3")

    def search(self, *, snapshot: str | None = None, category: str | None = None,
               subcategory: str | None = None, package: str | None = None,
               manufacturer: str | None = None, mpn: str | None = None,
               lcsc: str | None = None, min_stock: int | None = None,
               numeric: tuple[NumericFilter, ...] = (), include_absent: bool = False,
               limit: int = 100, offset: int = 0) -> SearchResult:
        if not 1 <= limit <= 10000 or offset < 0 or (min_stock is not None and min_stock < 0):
            raise ValueError("Invalid pagination or stock")
        version = snapshot if snapshot is not None else self.current()
        clauses = [] if include_absent else ["p.present=1"]
        params: list[str | int] = []
        filters = {"category": category, "subcategory": subcategory, "package": package,
                   "manufacturer": manufacturer, "mpn": mpn, "lcsc": lcsc}
        for column, val in filters.items():
            if val is not None:
                clauses.append(f"p.{column}=?")
                params.append(val)
        if min_stock is not None:
            clauses.append("p.assembly_stock>=?")
            params.append(min_stock)
        for attr in numeric:
            terms = ["a.source=?", "a.name=?", "a.unit=?"]
            params.extend([attr.source, attr.name, attr.unit])
            if attr.minimum is not None:
                terms.append("a.sort_key>=?")
                params.append(decimal_key(attr.minimum))
            if attr.maximum is not None:
                terms.append("a.sort_key<=?")
                params.append(decimal_key(attr.maximum))
            clauses.append("p.lcsc IN (SELECT a.lcsc FROM attrs a WHERE "
                           + " AND ".join(terms) + ")")
        where = " AND ".join(clauses) or "1"
        with closing(self._open(version)) as db:
            candidates = tuple(dict(row) for row in db.execute(
                "SELECT p.*, r.stock AS retail_stock, r.observed_at AS retail_observed_at,"
                " r.source_url AS retail_source_url FROM parts p LEFT JOIN retail r USING(lcsc)"
                f" WHERE {where} ORDER BY p.lcsc LIMIT ? OFFSET ?", [*params, limit, offset]))
        query_id = uuid4().hex
        with closing(sqlite3.connect(self.root / "audit.sqlite3")) as audit, audit:
            audit.execute("INSERT INTO queries(id,snapshot,filters) VALUES (?,?,?)", (
                query_id, version, _json({**filters, "min_stock": min_stock,
                    "numeric": [{**asdict(f), "minimum": str(f.minimum) if f.minimum is not None
                                 else None, "maximum": str(f.maximum) if f.maximum is not None
                                 else None} for f in numeric], "include_absent": include_absent,
                    "limit": limit, "offset": offset})))
            audit.executemany("INSERT INTO candidates VALUES (?,?)",
                              [(query_id, row["lcsc"]) for row in candidates])
        return SearchResult(query_id, version, candidates)

    def details(self, snapshot: str, lcsc: str) -> dict[str, Any]:
        with closing(self._open(snapshot)) as db:
            part = db.execute("SELECT * FROM parts WHERE lcsc=?", (lcsc,)).fetchone()
            if part is None:
                raise KeyError(lcsc)
            retail = db.execute("SELECT * FROM retail WHERE lcsc=?", (lcsc,)).fetchone()
            return {**dict(part), "snapshot": snapshot,
                    "retail": dict(retail) if retail is not None else None,
                    "attributes": [dict(r) for r in db.execute(
                        "SELECT * FROM attrs WHERE lcsc=? ORDER BY source,name", (lcsc,))],
                    "prices": [dict(r) for r in db.execute(
                        "SELECT DISTINCT lcsc,channel,qty_from,qty_to,usd FROM prices WHERE lcsc=? ORDER BY channel,qty_from,qty_to,usd", (lcsc,))]}

    def reject(self, query_id: str, lcsc: str, reason: str) -> None:
        if not reason.strip():
            raise ValueError("Rejection requires a reason")
        with closing(sqlite3.connect(self.root / "audit.sqlite3")) as db, db:
            if not db.execute("SELECT 1 FROM candidates WHERE query_id=? AND lcsc=?",
                              (query_id, lcsc)).fetchone():
                raise ValueError("Candidate not returned by this query")
            db.execute("INSERT INTO decisions(query_id,lcsc,reason) VALUES (?,?,?)",
                       (query_id, lcsc, reason))
