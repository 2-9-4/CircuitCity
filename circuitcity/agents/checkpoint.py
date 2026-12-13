"""Bounded opaque Pi transcript transfer across the isolated process boundary."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat

from circuitcity.agents.process import AgentError

MAX_TRANSCRIPT = 512 * 1024


def transcript_id(raw: bytes) -> str:
    if not raw or len(raw) > MAX_TRANSCRIPT:
        raise AgentError("SESSION_TRANSCRIPT_LIMIT")
    try:
        entries = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
        header = entries[0]
        if (not isinstance(header, dict) or header.get("type") != "session"
                or not isinstance(header.get("id"), str) or not header["id"]
                or len(entries) < 2 or any(not isinstance(e, dict) for e in entries)
                or not any(e.get("type") == "message" for e in entries[1:])):
            raise ValueError("Invalid Pi session")
        return str(header["id"])
    except (ValueError, TypeError, IndexError, UnicodeError):
        raise AgentError("SESSION_TRANSCRIPT_INVALID") from None


def read_private(path: Path, maximum: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise AgentError("SESSION_FILE_INVALID")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(maximum + 1)
        if len(raw) > maximum:
            raise AgentError("SESSION_FILE_INVALID")
        return raw
    finally:
        os.close(fd)


@dataclass
class PiCheckpoint:
    previous: bytes | None
    candidate: bytes | None = None

    def prepare(self, control: Path) -> None:
        if self.previous is not None:
            transcript_id(self.previous)
            path = control / "session-input.jsonl"
            path.write_bytes(self.previous)
            path.chmod(0o600)

    def capture(self, control: Path, token: str) -> None:
        try:
            raw = read_private(control / "session-output.jsonl", MAX_TRANSCRIPT)
        except OSError:
            raise AgentError("SESSION_TRANSCRIPT_MISSING") from None
        identity = transcript_id(raw)
        if self.previous is not None and identity != transcript_id(self.previous):
            raise AgentError("SESSION_TRANSCRIPT_ID_CHANGED")
        if token.encode() in raw:
            raise AgentError("SESSION_CAPABILITY_IN_TRANSCRIPT")
        self.candidate = raw
