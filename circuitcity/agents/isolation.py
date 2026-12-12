"""Linux bubblewrap sandbox and narrowly scoped local Ollama HTTP gateway."""
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import socketserver
import sys
from threading import Lock, Thread
import time
from typing import Any, Iterator

import httpx

from circuitcity.agents.external import AgentError, Launch
from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.providers.ollama import local_origin

REQUEST_LIMIT = 4 * 1024 * 1024
RESPONSE_LIMIT = 32 * 1024 * 1024
ALLOWED_POST = {"/v1/responses": "max_output_tokens", "/v1/chat/completions": "max_tokens",
                "/v1/messages": "max_tokens"}


def _remaining(deadline: float) -> float:
    left = deadline - time.time()
    if left <= 0:
        raise AgentError("DEADLINE_EXCEEDED")
    return min(30.0, left)


def _remote(value: Any) -> bool:
    if isinstance(value, dict):
        return any((k in ("remote_model", "remote_host", "remote_url", "cloud") and bool(v))
                   or _remote(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_remote(v) for v in value)
    return False


def verify_local(profile: ExecutionProfile, endpoint: str, deadline: float) -> None:
    """Pin installed GGUF and daemon version without downloading or reading credentials."""
    origin = local_origin(endpoint)
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=_remaining(deadline)) as client:
            version = client.get(origin + "/api/version")
            version.raise_for_status()
            tags = client.get(origin + "/api/tags")
            tags.raise_for_status()
            if version.json().get("version") != profile.backend_version:
                raise AgentError("OLLAMA_VERSION_CHANGED")
            models = [m for m in tags.json()["models"] if m.get("name") == profile.model
                      and m.get("model", profile.model) == profile.model]
            if len(models) != 1:
                raise AgentError("LOCAL_MODEL_NOT_INSTALLED")
            model = models[0]
            if model.get("digest") != profile.model_revision:
                raise AgentError("MODEL_REVISION_CHANGED")
            if _remote(model) or model.get("details", {}).get("format") != "gguf":
                raise AgentError("NONLOCAL_MODEL")
            show = client.post(origin + "/api/show", json={"model": profile.model})
            show.raise_for_status()
            if _remote(show.json()):
                raise AgentError("NONLOCAL_MODEL")
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
        raise AgentError("OLLAMA_PREFLIGHT_FAILED") from None


def request_body(path: str, data: Any, model: str, limit: int) -> dict[str, Any]:
    """Reject provider-side built-ins, remote tools, model switching and stateful requests."""
    if path not in ALLOWED_POST or not isinstance(data, dict) or data.get("model") != model:
        raise AgentError("REQUEST_DENIED")
    if (data.get("previous_response_id") or data.get("conversation") or data.get("background")
            or data.get("store") is True or _remote(data)):
        raise AgentError("REQUEST_DENIED")
    tools = data.get("tools", [])
    if not isinstance(tools, list):
        raise AgentError("REQUEST_DENIED")
    for tool in tools:
        if not isinstance(tool, dict):
            raise AgentError("REQUEST_DENIED")
        if path == "/v1/messages":
            if tool.get("type", "custom") != "custom" or "input_schema" not in tool:
                raise AgentError("REQUEST_DENIED")
        elif tool.get("type") != "function":
            raise AgentError("REQUEST_DENIED")
    # No remote image URL/file fetch. These adapters are initially text-only.
    def external_content(value: Any) -> bool:
        if isinstance(value, dict):
            if value.get("type") in ("image_url", "input_image", "image", "document", "input_file"):
                return True
            return any(external_content(v) for v in value.values())
        if isinstance(value, list):
            return any(external_content(v) for v in value)
        return False
    if external_content(data.get("messages", data.get("input"))):
        raise AgentError("REQUEST_DENIED")
    result = dict(data)
    field = ALLOWED_POST[path]
    requested = result.get(field)
    if requested is not None and (type(requested) is not int or requested <= 0):
        raise AgentError("REQUEST_DENIED")
    result[field] = min(limit, requested) if requested is not None else limit
    if path == "/v1/chat/completions":
        alternate = result.pop("max_completion_tokens", None)
        if alternate is not None:
            if type(alternate) is not int or alternate <= 0:
                raise AgentError("REQUEST_DENIED")
            result[field] = min(result[field], alternate)
    if path == "/v1/responses":
        result["store"] = False
    return result


@contextmanager
def local_gateway(path: Path, profile: ExecutionProfile, endpoint: str, output_limit: int,
                  max_requests: int, deadline: float) -> Iterator[Path]:
    verify_local(profile, endpoint, deadline)
    origin = local_origin(endpoint)
    assert profile.model is not None
    model: str = profile.model
    lock = Lock()
    used = 0

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(5)

        def deny(self, code: int = 403) -> None:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            if self.path != "/v1/models":
                self.deny()
                return
            data = json.dumps({"object": "list", "data": [
                {"id": model, "object": "model", "owned_by": "local"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            nonlocal used
            sent = False
            try:
                if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                    raise AgentError("REQUEST_DENIED")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= REQUEST_LIMIT:
                    raise AgentError("REQUEST_DENIED")
                data = request_body(self.path, json.loads(self.rfile.read(length)), model, output_limit)
                with lock:
                    if used >= max_requests:
                        raise AgentError("REQUEST_LIMIT")
                    used += 1
                verify_local(profile, endpoint, deadline)
                headers = {"anthropic-version": "2023-06-01"} if self.path == "/v1/messages" else {}
                with httpx.Client(trust_env=False, follow_redirects=False,
                                  timeout=_remaining(deadline)) as client:
                    with client.stream("POST", origin + self.path, json=data, headers=headers) as response:
                        if response.status_code != 200:
                            self.deny(502)
                            return
                        self.send_response(200)
                        self.send_header("Content-Type", response.headers.get("content-type", "application/json"))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        sent = True
                        size = 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > RESPONSE_LIMIT or time.time() >= deadline:
                                return
                            self.wfile.write(chunk)
                            self.wfile.flush()
            except (AgentError, OSError, ValueError, httpx.HTTPError):
                if not sent:
                    try:
                        self.deny()
                    except OSError:
                        pass

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True
        def handle_error(self, request: Any, client_address: Any) -> None:
            return

    with Server(str(path), Handler) as server:
        path.chmod(0o600)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield path
        finally:
            server.shutdown()
            thread.join()


@dataclass(frozen=True)
class BwrapIsolation:
    """No host network namespace, home or workspace mounts. Explicit runtime files only."""
    executable: Path = Path("/usr/bin/bwrap")
    runtime_roots: tuple[Path, ...] = ()

    def wrap(self, launch: Launch, control: Path, socket: Path,
             profile: ExecutionProfile) -> Launch:
        if profile.backend != "ollama_local":
            raise AgentError("NATIVE_REQUIRES_EXTERNAL_ISOLATION")
        if not self.executable.is_file():
            raise AgentError("ISOLATION_UNAVAILABLE")
        args = [str(self.executable), "--unshare-all", "--die-with-parent",
                "--cap-drop", "ALL", "--proc", "/proc", "--dev", "/dev",
                "--tmpfs", "/tmp", "--dir", "/etc", "--dir", "/run"]
        # Trusted system runtime. No global CLI configs, home, /var, /mnt or /run sockets.
        for system_path in ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache"):
            if Path(system_path).exists():
                args += ["--ro-bind", system_path, system_path]
        package = Path(__file__).resolve().parents[1]
        args += ["--ro-bind", str(package), "/opt/cc/circuitcity"]
        env = dict(launch.env, PYTHONPATH="/opt/cc", CIRCUITCITY_OLLAMA_SOCKET=str(control / "ollama.sock"))
        # The exact venv and explicit CLI installation paths are trusted read-only runtime mounts.
        roots = list(self.runtime_roots)
        if sys.prefix != sys.base_prefix:
            roots.append(Path(sys.prefix))
        for root in roots:
            root = root.resolve()
            if root in (Path("/"), Path("/home"), Path.home(), Path("/mnt"), Path("/tmp"), Path("/etc"), Path("/run"), Path("/var")):
                raise AgentError("UNSAFE_RUNTIME_MOUNT")
            if not root.exists() or control.is_relative_to(root) or socket.is_relative_to(root):
                raise AgentError("UNSAFE_RUNTIME_MOUNT")
            args += ["--ro-bind", str(root), str(root)]
        # Fail with an actionable code before running the CLI if its installation is not mounted.
        executable = Path(launch.argv[0]).resolve()
        if not executable.is_relative_to(Path("/usr")) and not any(
                executable.is_relative_to(root.resolve()) for root in roots):
            raise AgentError("ISOLATION_CLI_RUNTIME_NOT_MOUNTED")
        args += ["--bind", str(control), str(control),
                 "--ro-bind", str(socket.parent), str(socket.parent),
                 "--chdir", str(launch.cwd), "--"]
        # The stdlib relay and CLI live inside the new network namespace.
        args += [sys.executable, "-m", "circuitcity.agents.netrelay", *launch.argv]
        # Claude's MCP config has its own explicit PYTHONPATH.
        mcp = control / "mcp.json"
        if mcp.exists():
            obj = json.loads(mcp.read_text())
            obj["mcpServers"]["circuitcity"]["env"]["PYTHONPATH"] = "/opt/cc"
            mcp.write_text(json.dumps(obj))
        return Launch(tuple(args), env, launch.cwd, launch.prompt)
