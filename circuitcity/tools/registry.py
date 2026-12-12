"""Versioned typed tools and a transaction-bound, task-scoped capability broker."""
from collections.abc import Callable
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time
from typing import Any, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel

from circuitcity.contracts.artifacts import Artifact, ArtifactRef
from circuitcity.contracts.base import load_record, sha256, validate_path
from circuitcity.contracts.tasks import Proposal, TaskSpec, ToolCall
from circuitcity.workflow.scheduler import Scheduler

MAX_BYTES = 1024 * 1024
NAME = re.compile(r"[a-z][a-z0-9_]{0,79}_v[1-9][0-9]*")
I = TypeVar("I", bound=BaseModel)
O = TypeVar("O", bound=BaseModel)


class ToolError(Exception):
    """Stable error identifier, never a raw exception or secret."""
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def encode(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def decode(raw: bytes) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in items:
            if k in out:
                raise ValueError("Duplicate JSON key")
            out[k] = v
        return out
    def invalid(value: str) -> Any:
        raise ValueError("Nonfinite JSON constant")
    if len(raw) > MAX_BYTES:
        raise ValueError("Message too large")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    invoke: Callable[["ToolContext", bytes], BaseModel]
    network: bool


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, name: str, description: str, inputs: type[I], outputs: type[O],
                 handler: Callable[["ToolContext", I], O], *, network: bool = False) -> None:
        if (not NAME.fullmatch(name) or name in self._tools
                or any(word in name.split("_") for word in ("commit", "approve", "spawn"))
                or inputs.model_config.get("extra") != "forbid"
                or outputs.model_config.get("extra") != "forbid"):
            raise ValueError("Invalid, reserved or duplicate tool/schema")
        def call(ctx: "ToolContext", raw: bytes) -> BaseModel:
            args = inputs.model_validate_json(raw, strict=True)
            result = handler(ctx, args)
            if not isinstance(result, outputs):
                raise ValueError("Wrong output type")
            return outputs.model_validate_json(encode(result.model_dump(mode="json")), strict=True)
        self._tools[name] = Tool(name, description, inputs.model_json_schema(),
                                 outputs.model_json_schema(), call, network)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)


def _safe_open(root: Path, path: str, flags: int) -> int:
    """Linux/POSIX descriptor-relative traversal; no symlink following at any component."""
    validate_path(path)
    parts = path.split("/")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
    finally:
        os.close(fd)


class ToolContext:
    """Trusted short-running tool implementations receive only scoped artifact operations."""

    def __init__(self, scheduler: Scheduler, conn: sqlite3.Connection, spec: TaskSpec, aid: str) -> None:
        self.spec = spec
        self._scheduler = scheduler
        self._conn = conn
        self._aid = aid
        self._root = scheduler.work / aid
        self._created: list[str] = []

    def read(self, path: str, ref: ArtifactRef) -> bytes:
        if path not in self.spec.grant.read_files or ref not in self.spec.inputs.artifacts:
            raise ToolError("READ_DENIED")
        artifact, data = self._scheduler._read(self._conn, ref)
        if artifact.path != path:
            raise ToolError("READ_DENIED")
        if len(data) > MAX_BYTES:
            raise ToolError("ARTIFACT_TOO_LARGE")
        # Read the immutable scheduler snapshot, never an agent-modified working copy.
        return data

    def stage(self, path: str, data: bytes) -> Artifact:
        if path not in self.spec.grant.scratch_write_files:
            raise ToolError("WRITE_DENIED")
        if len(data) > MAX_BYTES:
            raise ToolError("ARTIFACT_TOO_LARGE")
        fd = _safe_open(self._root, path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        self._created.append(path)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        artifact = Artifact(ref=ArtifactRef(artifact_id=uuid4(), sha256=sha256(data)),
                            kind="proposal", media_type="application/json",
                            path=path, size_bytes=len(data))
        self._conn.execute("INSERT INTO tool_outputs VALUES(?,?,?,?)",
                           (self._aid, str(artifact.ref.artifact_id), path, artifact.canonical_bytes()))
        return artifact

    def rollback_files(self) -> None:
        # Only delete paths we created; the attempt is otherwise retained for diagnosis.
        for path in self._created:
            try:
                target = self._root / path
                if target.resolve().is_relative_to(self._root.resolve()) and not target.is_symlink():
                    target.unlink(missing_ok=True)
            except OSError:
                pass

    def submit(self, proposal: Proposal) -> Artifact:
        if (proposal.schema_name, proposal.payload_schema_version) != (
                self.spec.payload_schema, self.spec.payload_schema_version):
            raise ToolError("SCHEMA_MISMATCH")
        row = self._conn.execute("SELECT record FROM tool_outputs WHERE attempt_id=? AND artifact_id=?",
                                 (self._aid, str(proposal.payload.artifact_id))).fetchone()
        if row is None:
            raise ToolError("OUTPUT_NOT_STAGED")
        artifact = load_record(Artifact, row["record"])
        if artifact.ref != proposal.payload or artifact.path is None:
            raise ToolError("OUTPUT_NOT_STAGED")
        fd = _safe_open(self._root, artifact.path, os.O_RDONLY)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ToolError("UNSAFE_OUTPUT")
            data = f.read(MAX_BYTES + 1)
        if not artifact.matches(data):
            raise ToolError("OUTPUT_CHANGED")
        validator = self._scheduler.validators.get((proposal.schema_name, proposal.payload_schema_version))
        if validator is None:
            raise ToolError("SCHEMA_NOT_REGISTERED")
        validator(data)
        self._conn.execute("UPDATE tool_sessions SET submission=? WHERE attempt_id=?",
                           (proposal.canonical_bytes(), self._aid))
        return artifact


class Broker:
    """One unguessable, revocable session per active scheduler attempt, including across restarts."""
    def __init__(self, scheduler: Scheduler, registry: Registry) -> None:
        self.scheduler = scheduler
        self.registry = registry

    def open(self, attempt_id: UUID) -> str:
        token = secrets.token_urlsafe(32)
        with self.scheduler._tx() as c:
            row = c.execute("SELECT * FROM workflow_attempts WHERE id=?", (str(attempt_id),)).fetchone()
            if row is None:
                raise ToolError("STALE_SESSION")
            self._live(c, row)
            try:
                c.execute("INSERT INTO tool_sessions(attempt_id,token_hash) VALUES(?,?)",
                          (str(attempt_id), sha256(token.encode())))
            except sqlite3.IntegrityError:
                raise ToolError("SESSION_ALREADY_EXISTS") from None
        return token

    def revoke(self, attempt_id: UUID) -> None:
        with self.scheduler._tx() as c:
            c.execute("UPDATE tool_sessions SET revoked=1 WHERE attempt_id=?", (str(attempt_id),))

    def _live(self, c: sqlite3.Connection, attempt: sqlite3.Row) -> TaskSpec:
        try:
            row = self.scheduler._active(c, UUID(attempt["task_id"]), UUID(attempt["id"]), "running")
        except ValueError:
            raise ToolError("STALE_SESSION") from None
        spec = self.scheduler._spec(row)
        if (attempt["status"] != "running" or attempt["deadline"] <= self.scheduler.clock()
                or attempt["spec"] != spec.canonical_bytes()
                or not self.scheduler._current(c, spec.inputs)
                or not self.scheduler._deps_ready(c, row["id"])):
            raise ToolError("STALE_SESSION")
        return spec

    def _session(self, c: sqlite3.Connection, token: str) -> tuple[sqlite3.Row, TaskSpec]:
        row = c.execute("""SELECT a.*,s.revoked,s.submission FROM tool_sessions s
            JOIN workflow_attempts a ON a.id=s.attempt_id WHERE s.token_hash=?""",
            (sha256(token.encode()),)).fetchone()
        if not isinstance(row, sqlite3.Row) or row["revoked"]:
            raise ToolError("STALE_SESSION")
        return row, self._live(c, row)

    def list(self, token: str) -> list[dict[str, Any]]:
        with self.scheduler._tx() as c:
            row, spec = self._session(c, token)
            if row["submission"] is not None:
                return []
            tools = []
            for name in sorted(spec.grant.tools):
                tool = self.registry.get(name)
                if tool is not None and not tool.network:
                    tools.append({"name": name, "description": tool.description,
                                  "inputSchema": tool.input_schema, "outputSchema": tool.output_schema})
            return tools

    def call(self, token: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        start = time.monotonic()
        with self.scheduler._tx() as c:
            row, spec = self._session(c, token)
            aid = row["id"]
            used = c.execute("SELECT count(*) FROM tool_audit WHERE attempt_id=? AND charged=1",
                             (aid,)).fetchone()[0]
            # Do not store caller-supplied arbitrary names or payload text in audit.
            audit_name = name if NAME.fullmatch(name) else "invalid_tool"
            charged = int(used < spec.budget.tool_calls and row["submission"] is None)
            code: str | None = None
            request_digest: str | None = None
            response_digest: str | None = None
            payload: dict[str, Any] = {}
            status = "denied"
            tool = self.registry.get(name)
            if row["submission"] is not None:
                code = "SUBMISSION_SEALED"
            elif not charged:
                code = "CALL_LIMIT"
            elif tool is None or name not in spec.grant.tools:
                code = "TOOL_DENIED"
            elif tool.network:
                code = "NETWORK_DENIED"
            else:
                ctx = ToolContext(self.scheduler, c, spec, aid)
                c.execute("SAVEPOINT tool_call")
                try:
                    raw = encode(args)
                    decode(raw)
                    request_digest = sha256(raw)
                    output = tool.invoke(ctx, raw)
                    payload = output.model_dump(mode="json")
                    response = encode(payload)
                    if len(response) > MAX_BYTES:
                        raise ToolError("RESPONSE_TOO_LARGE")
                    if self.scheduler.clock() >= row["deadline"]:
                        raise ToolError("STALE_SESSION")
                    response_digest = sha256(response)
                    status = "ok"
                except Exception as exc:
                    c.execute("ROLLBACK TO tool_call")
                    ctx.rollback_files()
                    code = exc.code if isinstance(exc, ToolError) else "INVALID_TOOL_INPUT_OR_FAILURE"
                    status = "denied" if isinstance(exc, ToolError) else "failed"
                finally:
                    c.execute("RELEASE tool_call")
            # Log at most the first uncharged denial per code per session to bound the ledger.
            if charged or c.execute("SELECT 1 FROM tool_audit WHERE attempt_id=? AND charged=0 AND code=?",
                                    (aid, code)).fetchone() is None:
                c.execute("""INSERT INTO tool_audit(attempt_id,call_id,tool,status,code,charged,elapsed_ms,
                    request_digest,response_digest) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (aid, str(uuid4()), audit_name, status, code, charged,
                     int((time.monotonic()-start)*1000), request_digest, response_digest))
            return {"ok": True, "result": payload} if status == "ok" else {"ok": False, "error": code}

    def provenance(self, attempt_id: UUID) -> tuple[ToolCall, ...]:
        with self.scheduler._tx() as c:
            return self.scheduler._broker_calls(c, str(attempt_id))

    def submission(self, attempt_id: UUID) -> tuple[Proposal, tuple[Artifact, ...]] | None:
        with self.scheduler._tx() as c:
            row = c.execute("SELECT submission FROM tool_sessions WHERE attempt_id=?",
                            (str(attempt_id),)).fetchone()
            if row is None or row["submission"] is None:
                return None
            proposal = load_record(Proposal, row["submission"])
            outputs = tuple(load_record(Artifact, r["record"]) for r in c.execute(
                "SELECT record FROM tool_outputs WHERE attempt_id=? ORDER BY path", (str(attempt_id),)))
            return proposal, outputs

    def audit(self, attempt_id: UUID) -> tuple[dict[str, Any], ...]:
        with self.scheduler._tx() as c:
            return tuple(dict(r) for r in c.execute(
                "SELECT * FROM tool_audit WHERE attempt_id=? ORDER BY seq", (str(attempt_id),)))
