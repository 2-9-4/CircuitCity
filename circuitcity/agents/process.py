"""Bounded isolated process execution, reused from the archived CLI experiments."""
import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import signal
from typing import Any, Protocol

from circuitcity.contracts.profiles import ExecutionProfile

MAX_STREAM = 8 * 1024 * 1024

class AgentError(Exception):
    pass


@dataclass(frozen=True)
class Launch:
    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: Path
    prompt: bytes


class Isolation(Protocol):
    """Trusted deployment boundary: never execute raw argv without confinement."""

    def wrap(self, launch: Launch, control: Path, socket: Path,
             profile: ExecutionProfile) -> Launch: ...


async def _read(stream: asyncio.StreamReader) -> bytes:
    data = bytearray()
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            return bytes(data)
        data.extend(chunk)
        if len(data) > MAX_STREAM:
            raise AgentError("WORKER_OUTPUT_LIMIT")


async def _kill(proc: asyncio.subprocess.Process) -> None:
    # Kill the process group even if the CLI already exited (MCP descendants).
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await proc.wait()


async def execute(launch: Launch, timeout: float,
                  cancel: asyncio.Event | None, revoke: Callable[[], None], *, phase: str = "run",
                  diagnostic: Callable[[dict[str, Any]], None] | None = None) -> bytes:
    if timeout <= 0:
        raise AgentError("DEADLINE_EXCEEDED")
    if cancel is not None and cancel.is_set():
        raise AgentError("CANCELLED")
    proc = await asyncio.create_subprocess_exec(*launch.argv, cwd=launch.cwd, env=dict(launch.env),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True)
    assert proc.stdin and proc.stdout and proc.stderr
    stdin = proc.stdin
    async def communicate() -> bytes:
        assert proc.stdin and proc.stdout and proc.stderr
        async def send() -> None:
            try:
                stdin.write(launch.prompt)
                await stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                stdin.close()
        out, err, _, code = await asyncio.gather(_read(proc.stdout), _read(proc.stderr), send(), proc.wait())
        failure = classify_failure(err) if code else None
        if diagnostic is not None:
            diagnostic({"component": "cli", "phase": phase, "exit_code": code,
                        "failure_code": failure, "stdout_bytes": len(out), "stderr_bytes": len(err)})
        if failure is not None:
            raise AgentError(failure)
        return out
    job = asyncio.create_task(communicate())
    stop = asyncio.create_task(cancel.wait()) if cancel is not None else None
    try:
        done, _ = await asyncio.wait({job, stop} if stop else {job}, timeout=timeout,
                                     return_when=asyncio.FIRST_COMPLETED)
        if stop is not None and stop in done:
            raise AgentError("CANCELLED")
        if job not in done:
            raise AgentError("DEADLINE_EXCEEDED")
        return job.result()
    finally:
        # Revoke before terminating so surviving descendants cannot invoke tools.
        try:
            revoke()
        finally:
            await _kill(proc)
            for pending in (job, stop):
                if pending is not None and not pending.done():
                    pending.cancel()
            await asyncio.gather(*(p for p in (job, stop) if p is not None), return_exceptions=True)



def classify_failure(stderr: bytes) -> str:
    text = stderr.decode("utf-8", errors="replace").lower()
    if "bwrap:" in text:
        if any(s in text for s in ("namespace", "operation not permitted", "permission denied")):
            return "ISOLATION_NAMESPACE_OR_PERMISSION"
        if "no such file" in text or "not found" in text:
            return "ISOLATION_MISSING_RUNTIME"
        return "ISOLATION_START_FAILED"
    if "err_module_not_found" in text or "cannot find module" in text or "cannot find package" in text:
        return "PI_DEPENDENCY_MISSING"
    return "PI_WORKER_FAILED"
