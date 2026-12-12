"""Local MCP stdio relay. The authority lives in the trusted host, not the child."""
from collections.abc import Callable
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import socketserver
import sys
import tempfile
from threading import Thread
from typing import Any, Iterator

from circuitcity.tools.registry import Broker, MAX_BYTES, ToolError, decode, encode

# Legacy lifecycle supported by existing Codex / Claude Code MCP clients.
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
WIRE_LIMIT = MAX_BYTES * 2 + 4096


def _broker_request(broker: Broker, raw: bytes) -> dict[str, Any]:
    try:
        req = decode(raw)
        if not isinstance(req, dict) or not isinstance(req.get("token"), str):
            raise ValueError
        token = req["token"]
        if req.get("action") == "list":
            return {"ok": True, "result": broker.list(token)}
        if req.get("action") == "call" and isinstance(req.get("name"), str) and isinstance(req.get("arguments"), dict):
            return broker.call(token, req["name"], req["arguments"])
        raise ValueError
    except ToolError as exc:
        return {"ok": False, "error": exc.code}
    except Exception:
        return {"ok": False, "error": "INVALID_BRIDGE_REQUEST"}


@contextmanager
def host_bridge(broker: Broker, *, diagnostic: Callable[[dict[str, Any]], None] | None = None) -> Iterator[Path]:
    """Run a private Unix-domain listener in the trusted scheduler host."""
    with tempfile.TemporaryDirectory(prefix="cc-mcp-") as directory:
        path = Path(directory) / "broker.sock"

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                self.request.settimeout(5)
                try:
                    raw = self.rfile.readline(MAX_BYTES + 1)
                    reply = _broker_request(broker, raw)
                    if diagnostic is not None:
                        # Never retain the bearer or tool arguments. Only authenticated list/call counts.
                        req = decode(raw)
                        action = req.get("action") if isinstance(req, dict) else None
                        if action in ("list", "call"):
                            diagnostic({"component": "mcp_bridge", "action": action,
                                        "ok": reply.get("ok") is True,
                                        "tool_count": len(reply["result"]) if action == "list" and reply.get("ok") else None})
                    self.wfile.write(encode(reply) + b"\n")
                except (OSError, ValueError):
                    return

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True
            def handle_error(self, request: Any, client_address: Any) -> None:
                # Never dump a request, token, or traceback into logs.
                return

        with Server(str(path), Handler) as server:
            path.chmod(0o600)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield path
            finally:
                server.shutdown()
                thread.join()


def _relay(path: str, token: str, action: str, **kwargs: Any) -> dict[str, Any]:
    raw = encode({"token": token, "action": action, **kwargs})
    if len(raw) >= MAX_BYTES:
        return {"ok": False, "error": "MESSAGE_TOO_LARGE"}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(60)
            sock.connect(path)
            sock.sendall(raw + b"\n")
            with sock.makefile("rb") as file:
                reply = decode(file.readline(MAX_BYTES + 1))
        if isinstance(reply, dict):
            return reply
    except (OSError, ValueError):
        pass
    return {"ok": False, "error": "BRIDGE_UNAVAILABLE"}


class MCP:
    """Narrow MCP JSON-RPC tools-only server. No prompts, resources, sampling or remote transport."""
    def __init__(self, path: str, token: str) -> None:
        self.path = path
        self.token = token
        self.version: str | None = None
        self.initialized = False

    def _error(self, id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}}

    def handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return self._error(None, -32600, "Invalid request")
        method = message["method"]
        id = message.get("id")
        if "id" not in message:
            if method == "notifications/initialized" and self.version is not None:
                self.initialized = True
            # Notifications have no response and cannot invoke any business tool.
            return None
        if type(id) not in (int, str):
            return self._error(None, -32600, "Invalid request ID")
        params = message.get("params", {})
        if not isinstance(params, dict):
            return self._error(id, -32602, "Invalid params")
        if method == "initialize":
            requested = params.get("protocolVersion")
            if self.version is not None or not isinstance(requested, str):
                return self._error(id, -32602, "Invalid initialization")
            reply = _relay(self.path, self.token, "list")
            if not reply.get("ok"):
                return self._error(id, -32000, str(reply.get("error")))
            self.version = requested if requested in VERSIONS else VERSIONS[0]
            result: dict[str, Any] = {"protocolVersion": self.version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "circuitcity", "version": "0.1.0"}}
        elif method == "ping":
            result = {}
        elif not self.initialized:
            return self._error(id, -32000, "Initialize first")
        elif method == "tools/list":
            reply = _relay(self.path, self.token, "list")
            if not reply.get("ok"):
                return self._error(id, -32000, str(reply.get("error")))
            tools = reply["result"]
            if self.version in ("2024-11-05", "2025-03-26"):
                tools = [{k: v for k, v in t.items() if k != "outputSchema"} for t in tools]
            result = {"tools": tools}
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments", {})
            if not isinstance(name, str) or not isinstance(args, dict):
                return self._error(id, -32602, "Invalid tool params")
            reply = _relay(self.path, self.token, "call", name=name, arguments=args)
            ok = reply.get("ok") is True
            payload = reply["result"] if ok else {"error": reply.get("error", "BRIDGE_UNAVAILABLE")}
            result = {"content": [{"type": "text", "text": encode(payload).decode()}], "isError": not ok}
            if ok and self.version in ("2025-06-18", "2025-11-25"):
                result["structuredContent"] = payload
        else:
            return self._error(id, -32601, "Method not found")
        return {"jsonrpc": "2.0", "id": id, "result": result}


def main() -> int:
    path = os.environ.pop("CIRCUITCITY_MCP_SOCKET", "")
    token = os.environ.pop("CIRCUITCITY_MCP_TOKEN", "")
    if not path or not token:
        print("CircuitCity MCP relay requires host session configuration", file=sys.stderr)
        return 2
    server = MCP(path, token)
    for raw in iter(lambda: sys.stdin.buffer.readline(MAX_BYTES + 1), b""):
        if len(raw) > MAX_BYTES or not raw.endswith(b"\n"):
            return 2
        try:
            reply = server.handle(decode(raw))
        except Exception:
            reply = server._error(None, -32700, "Invalid message")
        if reply is not None:
            wire = encode(reply)
            if len(wire) > WIRE_LIMIT:
                return 2
            sys.stdout.buffer.write(wire + b"\n")
            sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
