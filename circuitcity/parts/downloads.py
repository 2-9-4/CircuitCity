"""Explicit, persistent, serial acquisition. Never invoked by search or inference."""
from __future__ import annotations

from contextlib import closing
from datetime import timezone
from email.utils import parsedate_to_datetime
import fcntl
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Callable
from urllib.parse import urlsplit

import httpx

from circuitcity.storage.workspace import default_knowledge_root

# Deliberately conservative shared defaults, not a representation of vendor quotas.
INTERVAL = 30
DAILY_LIMIT = 20
DAY = 86400
MAX_BYTES = 64 * 1024 * 1024


class DownloadBlocked(RuntimeError):
    """Public reason code; no response bodies or credentials."""


def _retry_after(value: str | None, now: float) -> float:
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0, date.timestamp() - now)
        except (ValueError, OverflowError, TypeError):
            return 0


def _strong_etag(value: str | None) -> str | None:
    return value if value and re.fullmatch(r'"[^"\r\n]*"', value) else None


class DownloadCache:
    """One shared knowledge root per IP/operator; lock covers all hosts and requests.

    Exact HTTPS URL allowlist by host; never redirects, retries, probes or HEADs.
    On restart an interrupted response can resume only with a strong validator.
    """
    def __init__(self, root: Path | None = None, *, allowed_hosts: tuple[str, ...] = (),
                 clock: Callable[[], float] = time.time,
                 transport: httpx.BaseTransport | None = None):
        self.root = (root or default_knowledge_root()) / "downloads"
        self.root.mkdir(parents=True, exist_ok=True)
        self.hosts = frozenset(x.lower() for x in allowed_hosts)
        self.clock = clock
        self.transport = transport
        with closing(self._db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY,url TEXT NOT NULL,
                    started REAL NOT NULL, outcome TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cooldown(id INTEGER PRIMARY KEY CHECK(id=1),
                    until_time REAL NOT NULL);
            """)

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.root / "requests.sqlite3")

    def _block(self, db: sqlite3.Connection, now: float, delay: float) -> None:
        with db:
            db.execute("""INSERT INTO cooldown VALUES (1,?) ON CONFLICT(id)
                DO UPDATE SET until_time=max(until_time,excluded.until_time)""", (now + delay,))

    def _validate(self, url: str) -> None:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname not in self.hosts
                or parsed.port not in (None, 443) or parsed.username is not None
                or parsed.password is not None or parsed.fragment or parsed.query):
            raise DownloadBlocked("URL_NOT_ALLOWED")

    def fetch(self, url: str, *, allow_network: bool = False) -> bytes:
        """Return durable raw response before any PDF parsing; cache hits work offline.

        A call performs at most one GET. Partial response bytes and validator survive
        failure. Reinvoke explicitly after cooldown; nothing retries automatically.
        """
        self._validate(url)
        key = hashlib.sha256(url.encode()).hexdigest()
        complete = self.root / (key + ".complete")
        partial = self.root / (key + ".partial")
        metadata = self.root / (key + ".json")
        with (self.root / "acquire.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if complete.is_file():
                data = complete.read_bytes()
                if len(data) > MAX_BYTES or not data:
                    raise DownloadBlocked("BAD_CACHED_RESPONSE")
                try:
                    info = json.loads(metadata.read_text())
                    if (info["sha256"] != hashlib.sha256(data).hexdigest()
                            or info["size"] != len(data)):
                        raise ValueError("cache digest mismatch")
                except (OSError, ValueError, KeyError, TypeError):
                    raise DownloadBlocked("BAD_CACHED_RESPONSE") from None
                return data
            if not allow_network:
                raise DownloadBlocked("OFFLINE_CACHE_MISS")
            with closing(self._db()) as db:
                now = self.clock()
                cooldown = db.execute("SELECT until_time FROM cooldown WHERE id=1").fetchone()
                if cooldown and now < cooldown[0]:
                    raise DownloadBlocked("PERSISTENT_COOLDOWN")
                last = db.execute("SELECT max(started) FROM requests").fetchone()[0]
                if last is not None and now < last + INTERVAL:
                    raise DownloadBlocked("REQUEST_INTERVAL")
                count = db.execute("SELECT count(*) FROM requests WHERE started>?",
                                   (now - DAY,)).fetchone()[0]
                if count >= DAILY_LIMIT:
                    raise DownloadBlocked("DAILY_REQUEST_LIMIT")
                previous = db.execute("SELECT outcome FROM requests WHERE url=? ORDER BY id DESC LIMIT 1",
                                      (url,)).fetchone()
                if previous and re.fullmatch(r"HTTP_(?:3\d\d|4\d\d)_STOP", previous[0]):
                    if previous[0] not in ("HTTP_403_STOP", "HTTP_429_STOP"):
                        raise DownloadBlocked("CACHED_HTTP_FAILURE")
                # Reserve before contacting upstream, even if process crashes.
                with db:
                    cur = db.execute("INSERT INTO requests(url,started,outcome) VALUES (?,?,'started')",
                                     (url, now))
                    attempt = cur.lastrowid
                try:
                    data = self._transfer(url, partial, metadata, complete, db, now)
                except Exception as exc:
                    if not isinstance(exc, DownloadBlocked):
                        self._block(db, self.clock(), 3600)
                    with db:
                        db.execute("UPDATE requests SET outcome=? WHERE id=?",
                                   (str(exc) if isinstance(exc, DownloadBlocked)
                                    else type(exc).__name__, attempt))
                    if isinstance(exc, DownloadBlocked):
                        raise
                    raise DownloadBlocked("TRANSFER_INTERRUPTED") from None
                with db:
                    db.execute("UPDATE requests SET outcome='complete' WHERE id=?", (attempt,))
                return data

    def _transfer(self, url: str, partial: Path, metadata: Path, complete: Path,
                  db: sqlite3.Connection, now: float) -> bytes:
        headers = {"Accept-Encoding": "identity", "User-Agent": "CircuitCity/0.1 (manual acquisition)"}
        size = partial.stat().st_size if partial.exists() else 0
        etag = None
        if size and metadata.exists():
            try:
                info = json.loads(metadata.read_text())
                etag = _strong_etag(info.get("etag"))
            except (ValueError, AttributeError, TypeError):
                pass
        if not etag or size >= MAX_BYTES:
            size = 0
        if size:
            headers.update({"Range": f"bytes={size}-", "If-Range": str(etag)})
        with httpx.Client(transport=self.transport, trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(30, connect=10)) as client:
            with client.stream("GET", url, headers=headers) as response:
                status = response.status_code
                if status in (403, 429):
                    self._block(db, self.clock(), max(DAY, _retry_after(
                        response.headers.get("Retry-After"), self.clock())))
                    raise DownloadBlocked(f"HTTP_{status}_STOP")
                if status >= 500:
                    self._block(db, self.clock(), max(3600, _retry_after(
                        response.headers.get("Retry-After"), self.clock())))
                    raise DownloadBlocked(f"HTTP_{status}_STOP")
                if status not in (200, 206):
                    raise DownloadBlocked(f"HTTP_{status}_STOP")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise DownloadBlocked("UNSUPPORTED_CONTENT_ENCODING")
                new_etag = _strong_etag(response.headers.get("ETag"))
                total: int | None = None
                if status == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",
                                         response.headers.get("Content-Range", ""))
                    if (not size or not match or new_etag != etag or int(match[1]) != size
                            or int(match[2]) + 1 != int(match[3])):
                        raise DownloadBlocked("UNSAFE_RANGE_RESPONSE")
                    total = int(match[3])
                else:
                    size = 0
                    partial.unlink(missing_ok=True)
                    length = response.headers.get("Content-Length")
                    total = int(length) if length is not None else None
                if total is not None and not 0 < total <= MAX_BYTES:
                    raise DownloadBlocked("RESPONSE_TOO_LARGE")
                metadata.write_text(json.dumps({"url": url, "etag": new_etag}), encoding="utf-8")
                # iter_raw preserves the representation used by Range.
                with partial.open("ab" if size else "wb") as stream:
                    for chunk in response.iter_raw():
                        size += len(chunk)
                        if size > MAX_BYTES or (total is not None and size > total):
                            raise DownloadBlocked("RESPONSE_TOO_LARGE")
                        stream.write(chunk)
                if not size or (total is not None and size != total):
                    self._block(db, self.clock(), 3600)
                    raise DownloadBlocked("INCOMPLETE_RESPONSE")
                data = partial.read_bytes()
                # Publish integrity metadata before the completed-file rename.
                tmp = metadata.with_suffix(".tmp")
                tmp.write_text(json.dumps({"url": url, "etag": new_etag, "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest()}), encoding="utf-8")
                tmp.replace(metadata)
                partial.replace(complete)
                return data
