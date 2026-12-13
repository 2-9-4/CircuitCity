"""Persistent, content-addressed PDF evidence. Documents are untrusted input."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from circuitcity.storage.workspace import default_knowledge_root

DocumentKind = Literal["datasheet", "application_note", "errata", "reference_design"]
MAX_PDF_BYTES = 64 * 1024 * 1024
Extractor = Callable[[bytes], Sequence[str]]
Fetcher = Callable[[str], bytes]


@dataclass(frozen=True)
class PartIdentity:
    manufacturer: str
    mpn: str

    def __post_init__(self) -> None:
        if not self.manufacturer.strip() or not self.mpn.strip():
            raise ValueError("Exact manufacturer and MPN are required")


@dataclass(frozen=True)
class Source:
    manufacturer: str
    url: str
    kind: DocumentKind
    revision: str | None = None

    def __post_init__(self) -> None:
        if not self.manufacturer.strip() or not self.url.strip():
            raise ValueError("Source identity and original URL or manual URI required")
        if self.kind not in ("datasheet", "application_note", "errata", "reference_design"):
            raise ValueError("Invalid document kind")


@dataclass(frozen=True)
class Eligibility:
    status: Literal["eligible", "BLOCKED_MISSING_DATASHEET", "BLOCKED_MISSING_EVIDENCE"]
    source_id: str | None
    missing_facts: tuple[str, ...] = ()


SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(hash TEXT PRIMARY KEY, size INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, hash TEXT NOT NULL,
    manufacturer TEXT NOT NULL, url TEXT NOT NULL, kind TEXT NOT NULL, revision TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(hash) REFERENCES documents(hash));
CREATE INDEX IF NOT EXISTS source_lookup ON sources(manufacturer,url,kind,revision);
CREATE TABLE IF NOT EXISTS parts(manufacturer TEXT NOT NULL, mpn TEXT NOT NULL,
    PRIMARY KEY(manufacturer,mpn));
CREATE TABLE IF NOT EXISTS pages(hash TEXT NOT NULL, page INTEGER NOT NULL,
    text TEXT NOT NULL, PRIMARY KEY(hash,page));
CREATE VIRTUAL TABLE IF NOT EXISTS page_search USING fts5(hash UNINDEXED,page UNINDEXED,text);
CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY, manufacturer TEXT NOT NULL,
    mpn TEXT NOT NULL, url TEXT NOT NULL, result TEXT NOT NULL, detail TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS applicability(source_id TEXT NOT NULL, manufacturer TEXT NOT NULL,
    mpn TEXT NOT NULL, page INTEGER NOT NULL, quote TEXT NOT NULL,
    method TEXT NOT NULL, rationale TEXT NOT NULL, reviewer TEXT NOT NULL,
    PRIMARY KEY(source_id,manufacturer,mpn));
CREATE TABLE IF NOT EXISTS facts(id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
    manufacturer TEXT NOT NULL, mpn TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL,
    page INTEGER NOT NULL, locator TEXT NOT NULL, quote TEXT NOT NULL, conditions TEXT NOT NULL,
    proposed_by TEXT NOT NULL, reviewer TEXT);
CREATE INDEX IF NOT EXISTS fact_lookup ON facts(source_id,manufacturer,mpn,name,reviewer);
"""


def extract_pdf_text(data: bytes) -> Sequence[str]:
    """Poppler adapter; use a sandboxed extractor for hostile inputs in production."""
    with tempfile.TemporaryDirectory(prefix="circuitcity-pdf-") as temp:
        path = Path(temp) / "input.pdf"
        path.write_bytes(data)
        result = subprocess.run(["pdftotext", "-layout", str(path), "-"],
                                capture_output=True, check=True, timeout=60)
    text = result.stdout.decode("utf-8", errors="strict")
    pages = text.split("\f")
    if pages and pages[-1] == "":
        pages.pop()
    return pages


def _identity(source: Source, digest: str) -> str:
    import json
    return hashlib.sha256(json.dumps([digest, source.manufacturer, source.url, source.kind,
                                     source.revision], ensure_ascii=False).encode()).hexdigest()


class EvidenceCache:
    def __init__(self, root: Path | None = None, *, extractor: Extractor = extract_pdf_text):
        self.root = (root or default_knowledge_root()) / "evidence"
        self.blobs = self.root / "blobs"
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.extractor = extractor
        with closing(self._db()) as db, db:
            db.executescript(SCHEMA)

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.root / "evidence.sqlite3")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def track(self, part: PartIdentity) -> None:
        with closing(self._db()) as db, db:
            db.execute("INSERT OR IGNORE INTO parts VALUES (?,?)", (part.manufacturer, part.mpn))

    def _attempt(self, part: PartIdentity, source: Source, result: str,
                 detail: str | None = None) -> None:
        self.track(part)
        with closing(self._db()) as db, db:
            db.execute("INSERT INTO attempts(manufacturer,mpn,url,result,detail) VALUES (?,?,?,?,?)",
                       (part.manufacturer, part.mpn, source.url, result, detail))

    def _check_source(self, part: PartIdentity, source: Source) -> None:
        if part.manufacturer != source.manufacturer:
            raise ValueError("Source manufacturer differs from exact part manufacturer")

    def upload(self, part: PartIdentity, source: Source, data: bytes) -> str:
        """Manual or explicitly acquired source. Upload does not establish applicability."""
        self._check_source(part, source)
        self.track(part)
        if not 0 < len(data) <= MAX_PDF_BYTES or not data.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF header or size")
        digest = hashlib.sha256(data).hexdigest()
        blob = self.blobs / (digest + ".pdf")
        with closing(self._db()) as db:
            exists = db.execute("SELECT 1 FROM documents WHERE hash=?", (digest,)).fetchone()
        if exists is None:
            pages = tuple(self.extractor(data))
            if not pages or any(not isinstance(page, str) for page in pages):
                raise ValueError("No valid PDF pages extracted")
            if sum(len(page) for page in pages) > 32 * 1024 * 1024:
                raise ValueError("Extracted text exceeds size limit")
        else:
            pages = ()
        if blob.exists():
            if hashlib.sha256(blob.read_bytes()).hexdigest() != digest:
                raise ValueError("Content-addressed blob corrupted")
        else:
            tmp = self.blobs / (".upload-" + uuid4().hex)
            try:
                tmp.write_bytes(data)
                tmp.replace(blob)
            finally:
                tmp.unlink(missing_ok=True)
        source_id = _identity(source, digest)
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM documents WHERE hash=?", (digest,)).fetchone():
                if not pages:
                    raise ValueError("Document record disappeared")
                db.execute("INSERT INTO documents VALUES (?,?)", (digest, len(data)))
                records = [(digest, i, text) for i, text in enumerate(pages, 1)]
                db.executemany("INSERT INTO pages VALUES (?,?,?)", records)
                db.executemany("INSERT INTO page_search(hash,page,text) VALUES (?,?,?)", records)
            db.execute("""INSERT OR IGNORE INTO sources(id,hash,manufacturer,url,kind,revision)
                VALUES (?,?,?,?,?,?)""", (source_id, digest, source.manufacturer, source.url,
                                         source.kind, source.revision))
        self._attempt(part, source, "stored", source_id)
        return source_id

    def acquire(self, part: PartIdentity, source: Source, *, fetch: Fetcher | None = None,
                retry_failed: bool = False) -> str | None:
        """Fetch only on explicit cache miss; caller owns URL allowlist and network policy."""
        self._check_source(part, source)
        self.track(part)
        with closing(self._db()) as db:
            rows = db.execute("""SELECT id,hash FROM sources WHERE manufacturer=? AND url=?
                AND kind=? AND revision IS ? ORDER BY id""",
                (source.manufacturer, source.url, source.kind, source.revision)).fetchall()
            failed = db.execute("""SELECT 1 FROM attempts WHERE manufacturer=? AND mpn=?
                AND url=? AND result='failed' LIMIT 1""",
                (part.manufacturer, part.mpn, source.url)).fetchone()
        if len(rows) > 1:
            self._attempt(part, source, "ambiguous", "Multiple cached revisions; specify source ID")
            return None
        if rows:
            digest = rows[0]["hash"]
            blob = self.blobs / (digest + ".pdf")
            if not blob.is_file() or hashlib.sha256(blob.read_bytes()).hexdigest() != digest:
                self._attempt(part, source, "corrupt", "Restore from manual upload")
                return None
            source_id = str(rows[0]["id"])
            self._attempt(part, source, "cache_hit", source_id)
            return source_id
        if fetch is None or (failed is not None and not retry_failed):
            self._attempt(part, source, "missing", "Manual upload or explicit retry required")
            return None
        parsed = urlsplit(source.url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Acquisition requires an HTTPS URL without credentials")
        try:
            return self.upload(part, source, fetch(source.url))
        except Exception as error:
            # Never store arbitrary exception messages (may contain credentials).
            self._attempt(part, source, "failed", type(error).__name__)
            return None

    def _page(self, db: sqlite3.Connection, source_id: str, page: int) -> sqlite3.Row:
        row = db.execute("""SELECT p.text,s.manufacturer,s.kind,s.hash FROM sources s
            JOIN pages p ON p.hash=s.hash WHERE s.id=? AND p.page=?""",
            (source_id, page)).fetchone()
        if not isinstance(row, sqlite3.Row):
            raise ValueError("Unknown source or page")
        return row

    def search_pages(self, query: str, *, source_id: str | None = None,
                     limit: int = 20) -> tuple[dict[str, Any], ...]:
        if not query.strip() or not 1 <= limit <= 1000:
            raise ValueError("Invalid FTS query or limit")
        with closing(self._db()) as db:
            rows = db.execute("""SELECT s.id AS source_id,p.hash,p.page,p.text
                FROM page_search p JOIN sources s ON s.hash=p.hash
                WHERE page_search MATCH ? AND (? IS NULL OR s.id=?)
                ORDER BY bm25(page_search),s.id,p.page LIMIT ?""",
                (query, source_id, source_id, limit))
            return tuple(dict(row) for row in rows)

    def verify_applicability(self, part: PartIdentity, source_id: str, *, page: int, quote: str,
                             reviewer: str, method: Literal["exact", "ordering_code"] = "exact",
                             rationale: str) -> None:
        """Trusted reviewer action, not a model output. Reviewer attests manufacturer origin."""
        if not all(s.strip() for s in (quote, reviewer, rationale)):
            raise ValueError("Applicability requires quote, reviewer and rationale")
        if method not in ("exact", "ordering_code"):
            raise ValueError("Unknown applicability method")
        self.track(part)
        with closing(self._db()) as db, db:
            row = self._page(db, source_id, page)
            if row["manufacturer"] != part.manufacturer or row["kind"] != "datasheet":
                raise ValueError("An applicable manufacturer datasheet is required")
            if quote not in row["text"]:
                raise ValueError("Applicability quote is not on cited page")
            if method == "exact":
                # A clipped quote must not turn ABC123X into the exact MPN ABC123.
                page_text = str(row["text"])
                tokens = tuple(re.finditer(
                    r"(?<![\w./+-])" + re.escape(part.mpn) + r"(?![\w./+-])", page_text))
                if not any(q.start() <= token.start() and token.end() <= q.end()
                           for q in re.finditer(re.escape(quote), page_text) for token in tokens):
                    raise ValueError("Exact ordering code not in quote")
            if method == "ordering_code" and part.mpn not in rationale:
                raise ValueError("Ordering-code rationale must identify the exact MPN")
            db.execute("INSERT INTO applicability VALUES (?,?,?,?,?,?,?,?)",
                       (source_id, part.manufacturer, part.mpn, page, quote, method,
                        rationale, reviewer))

    def propose_fact(self, part: PartIdentity, source_id: str, *, name: str, value: str,
                     page: int, locator: str, quote: str, conditions: str,
                     proposed_by: str, fact_id: str | None = None) -> str:
        """Structured extraction boundary for #5. A proposal alone never satisfies a gate."""
        if not all(s.strip() for s in (name, value, locator, quote, conditions, proposed_by)):
            raise ValueError("Fact requires value, page locator, quote and conditions")
        fact_id = fact_id or uuid4().hex
        with closing(self._db()) as db, db:
            row = self._page(db, source_id, page)
            if row["manufacturer"] != part.manufacturer or quote not in row["text"]:
                raise ValueError("Evidence is not on the claimed manufacturer page")
            if not db.execute("""SELECT 1 FROM applicability WHERE source_id=?
                    AND manufacturer=? AND mpn=?""",
                    (source_id, part.manufacturer, part.mpn)).fetchone():
                raise ValueError("Source applicability must be verified first")
            db.execute("""INSERT INTO facts(id,source_id,manufacturer,mpn,name,value,page,
                       locator,quote,conditions,proposed_by) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                       (fact_id, source_id, part.manufacturer, part.mpn, name, value,
                        page, locator, quote, conditions, proposed_by))
        return fact_id

    def verify_fact(self, fact_id: str, reviewer: str) -> None:
        """Trusted reviewer attests that the value and conditions follow from the quote."""
        if not reviewer.strip():
            raise ValueError("Reviewer identity required")
        with closing(self._db()) as db, db:
            row = db.execute("SELECT proposed_by,reviewer FROM facts WHERE id=?",
                             (fact_id,)).fetchone()
            if row is None or row["proposed_by"] == reviewer or row["reviewer"] is not None:
                raise ValueError("Independent reviewer required for an unreviewed fact")
            changed = db.execute("UPDATE facts SET reviewer=? WHERE id=? AND reviewer IS NULL",
                                 (reviewer, fact_id))
            if changed.rowcount != 1:
                raise ValueError("Fact was already reviewed")

    def facts(self, part: PartIdentity) -> tuple[dict[str, Any], ...]:
        with closing(self._db()) as db:
            return tuple(dict(row) for row in db.execute(
                "SELECT * FROM facts WHERE manufacturer=? AND mpn=? ORDER BY id",
                (part.manufacturer, part.mpn)))

    def eligibility(self, part: PartIdentity, required_facts: tuple[str, ...]) -> Eligibility:
        self.track(part)
        with closing(self._db()) as db:
            rows = db.execute("""SELECT a.source_id,s.hash FROM applicability a JOIN sources s
                ON s.id=a.source_id WHERE a.manufacturer=? AND a.mpn=?
                AND s.kind='datasheet' ORDER BY a.source_id""",
                (part.manufacturer, part.mpn)).fetchall()
            best: Eligibility | None = None
            for row in rows:
                digest = row["hash"]
                blob = self.blobs / (digest + ".pdf")
                if not blob.is_file() or hashlib.sha256(blob.read_bytes()).hexdigest() != digest:
                    continue
                source_id = str(row["source_id"])
                verified = {f[0] for f in db.execute("""SELECT name FROM facts
                    WHERE source_id=? AND manufacturer=? AND mpn=? AND reviewer IS NOT NULL""",
                    (source_id, part.manufacturer, part.mpn))}
                missing = tuple(sorted(set(required_facts) - verified))
                if not missing:
                    return Eligibility("eligible", source_id)
                candidate = Eligibility("BLOCKED_MISSING_EVIDENCE", source_id, missing)
                if best is None or len(missing) < len(best.missing_facts):
                    best = candidate
            return best or Eligibility("BLOCKED_MISSING_DATASHEET", None, required_facts)
