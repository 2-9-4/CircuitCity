"""Pi local-only gateway and Bubblewrap boundary. No provider-specific CLI translation."""
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socketserver
import sys
from threading import Lock, Thread
import time
from typing import Any, Iterator

import httpx

from circuitcity.agents.process import AgentError, Launch
from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.providers.ollama import _error_category, local_origin

REQUEST_LIMIT = 4 * 1024 * 1024
RESPONSE_LIMIT = 32 * 1024 * 1024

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



def request_body(data: Any, model: str, grants: tuple[str, ...], limit: int) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("model") != model:
        raise AgentError("GATEWAY_MODEL_OR_BODY_DENIED")
    if _remote(data) or any(data.get(k) for k in ("store", "background", "conversation", "previous_response_id")):
        raise AgentError("GATEWAY_STATE_OR_REMOTE_DENIED")
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        raise AgentError("GATEWAY_INVALID_MESSAGES")
    for message in messages:
        if not isinstance(message, dict):
            raise AgentError("GATEWAY_INVALID_MESSAGES")
        content = message.get("content")
        if content is not None and not isinstance(content, str):
            if not isinstance(content, list) or any(not isinstance(p, dict) or p.get("type") != "text"
                                                    for p in content):
                raise AgentError("GATEWAY_TEXT_ONLY")
    tools = data.get("tools", [])
    if not isinstance(tools, list):
        raise AgentError("GATEWAY_INVALID_TOOLS")
    names = []
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            raise AgentError("GATEWAY_HOSTED_TOOL_DENIED")
        fn = tool.get("function")
        if not isinstance(fn, dict) or fn.get("name") not in grants:
            raise AgentError("GATEWAY_TOOL_DENIED")
        names.append(fn["name"])
    if len(names) != len(set(names)) or set(names) != set(grants):
        raise AgentError("GATEWAY_TOOL_SET_MISMATCH")
    choice = data.get("tool_choice")
    if choice not in (None, "auto", "none", "required"):
        raise AgentError("GATEWAY_TOOL_CHOICE_DENIED")
    # Construct a narrow request, rather than pass arbitrary provider options through.
    requested = [data[k] for k in ("max_tokens", "max_completion_tokens") if k in data]
    if any(type(n) is not int or n <= 0 for n in requested):
        raise AgentError("GATEWAY_INVALID_LIMIT")
    result = {"model": model, "messages": messages, "tools": tools,
              "max_tokens": min([limit, *requested]), "temperature": 0,
              "stream": data.get("stream") is True,
              # Pi's reasoning=false model configuration suppresses its own
              # reasoning_effort field; Ollama must receive an explicit off.
              "reasoning_effort": "none"}
    if choice is not None:
        result["tool_choice"] = choice
    if result["stream"]:
        result["stream_options"] = {"include_usage": True}
    return result


@dataclass
class GenerationShape:
    """Bounded diagnostic counters only; never retain model text or arguments."""
    finish_reason: str | None = None
    content_chars: int = 0
    reasoning_chars: int = 0
    tool_call_fragments: int = 0

    def observe(self, obj: Any) -> None:
        if not isinstance(obj, dict) or not isinstance(obj.get("choices"), list):
            return
        for choice in obj["choices"]:
            if not isinstance(choice, dict):
                continue
            reason = choice.get("finish_reason")
            if isinstance(reason, str):
                self.finish_reason = reason if reason in (
                    "stop", "length", "tool_calls", "function_call", "content_filter") else "other"
            message = choice.get("delta", choice.get("message"))
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str):
                self.content_chars += len(content)
            # Some Ollama releases return reasoning rather than reasoning_content.
            self.reasoning_chars += max(
                (len(message[k]) for k in ("reasoning", "reasoning_content", "thinking")
                 if isinstance(message.get(k), str)), default=0)
            calls = message.get("tool_calls")
            if isinstance(calls, list):
                self.tool_call_fragments += len(calls)

    def diagnostic(self, cap: int) -> dict[str, Any]:
        return {"component": "pi_generation", "finish_reason": self.finish_reason,
                "requested_output_limit": cap, "reasoning_effort": "none",
                "content_chars": self.content_chars, "reasoning_chars": self.reasoning_chars,
                "tool_call_fragments": self.tool_call_fragments}


@dataclass
class GatewayUsage:
    requests: int = 0
    completed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    failure: str | None = None

    def account(self, value: Any, input_limit: int, output_limit: int, cap: int) -> None:
        if not isinstance(value, dict):
            raise AgentError("UNKNOWN_USAGE")
        i, o = value.get("prompt_tokens"), value.get("completion_tokens")
        if type(i) is not int or type(o) is not int or i < 0 or o < 0:
            raise AgentError("UNKNOWN_USAGE")
        self.input_tokens += i
        self.output_tokens += o
        self.completed += 1
        if self.input_tokens > input_limit or self.output_tokens > output_limit or o > cap:
            raise AgentError("BUDGET_EXCEEDED")


def loaded_context(client: httpx.Client, origin: str, profile: ExecutionProfile) -> int:
    """Check actual loaded allocation, not advertised model maximum or SDK setting."""
    try:
        response = client.get(origin + "/api/ps")
        response.raise_for_status()
        entries = [m for m in response.json()["models"] if m.get("name") == profile.model
                   and m.get("model", profile.model) == profile.model]
        if not entries:
            raise AgentError("OLLAMA_MODEL_NOT_LOADED")
        if len(entries) != 1:
            raise AgentError("OLLAMA_CONTEXT_UNVERIFIED")
        entry = entries[0]
        if entry.get("digest") != profile.model_revision:
            raise AgentError("MODEL_REVISION_CHANGED")
        actual = entry.get("context_length")
        if type(actual) is not int or actual <= 0:
            raise AgentError("OLLAMA_CONTEXT_UNVERIFIED")
        return actual
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
        raise AgentError("OLLAMA_CONTEXT_UNVERIFIED") from None


@contextmanager
def local_gateway(path: Path, profile: ExecutionProfile, endpoint: str, *,
                  grants: tuple[str, ...], input_limit: int, output_limit: int,
                  per_turn: int, max_requests: int, deadline: float,
                  diagnostic: Callable[[dict[str, Any]], None] | None = None,
                  transport: httpx.BaseTransport | None = None,
                  required_context: int | None = None,
                  preload_unloaded: bool = False) -> Iterator[GatewayUsage]:
    verify_local(profile, endpoint, deadline)
    origin = local_origin(endpoint)
    assert profile.model is not None
    model: str = profile.model
    usage = GatewayUsage()
    lock = Lock()

    def event(code: str, status: int, **details: Any) -> None:
        if diagnostic is not None:
            diagnostic({"component": "pi_gateway", "code": code, "http_status": status,
                        "requests": usage.requests, "input_tokens": usage.input_tokens,
                        "output_tokens": usage.output_tokens, **details})

    def check_context(client: httpx.Client, phase: str, observed: Any = None) -> None:
        if required_context is None:
            return
        try:
            actual = loaded_context(client, origin, profile)
        except AgentError as exc:
            if str(exc)!="OLLAMA_MODEL_NOT_LOADED" or not preload_unloaded or phase!="before_request":
                raise
            # Only a host-constructed empty load request after installed-model
            # preflight. No prompt, generated answer, downloads or agent options.
            start = time.monotonic()
            try:
                response = client.post(origin + "/api/chat", json={
                    "model": model, "messages": [], "stream": False,
                    "options": {"num_ctx": required_context}, "keep_alive": "10m"})
                response.raise_for_status()
                loaded = response.json()
                if (loaded.get("model") != model or loaded.get("done") is not True
                        or loaded.get("done_reason") != "load" or loaded.get("error")):
                    raise AgentError("OLLAMA_PRELOAD_INVALID_RESPONSE")
            except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                raise AgentError("OLLAMA_PRELOAD_FAILED") from None
            event("OLLAMA_MODEL_PRELOADED", 200, elapsed_ms=round((time.monotonic()-start)*1000))
            actual = loaded_context(client, origin, profile)
        event("OLLAMA_CONTEXT_OBSERVED", 200, phase=phase,
              actual_context=actual, required_context=required_context)
        # Exact allocation keeps benchmark configurations comparable.
        if actual != required_context:
            raise AgentError("OLLAMA_CONTEXT_MISMATCH")
        if observed is not None and observed["prompt_tokens"] + observed["completion_tokens"] >= actual:
            raise AgentError("OLLAMA_CONTEXT_EXHAUSTED")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(5)

        def deny(self, code: str, status: int) -> None:
            raw = json.dumps({"error": {"message": code, "type": "invalid_request_error"}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self.deny("GATEWAY_PATH_DENIED", 404)

        def do_POST(self) -> None:
            # Pi calls one model at a time. Serialize quota accounting, including retries.
            with lock:
                sent = False
                upstream_status: int | None = None
                try:
                    if self.path != "/v1/chat/completions":
                        raise AgentError("GATEWAY_PATH_DENIED")
                    if usage.failure is not None:
                        raise AgentError(usage.failure)
                    if usage.requests >= max_requests or usage.input_tokens >= input_limit:
                        raise AgentError("BUDGET_EXCEEDED")
                    cap = min(per_turn, output_limit - usage.output_tokens)
                    if cap <= 0:
                        raise AgentError("BUDGET_EXCEEDED")
                    if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                        raise AgentError("GATEWAY_INVALID_LENGTH")
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= REQUEST_LIMIT:
                        raise AgentError("GATEWAY_INVALID_LENGTH")
                    data = request_body(json.loads(self.rfile.read(length)), model, grants, cap)
                    verify_local(profile, endpoint, deadline)
                    with httpx.Client(trust_env=False, follow_redirects=False, transport=transport,
                                      timeout=_remaining(deadline)) as client:
                        check_context(client, "before_request")
                        usage.requests += 1
                        event("OLLAMA_REQUEST_STARTED", 0, message_count=len(data["messages"]),
                              tool_count=len(data["tools"]), request_bytes=len(json.dumps(data).encode()),
                              requested_output_limit=data["max_tokens"])
                        with client.stream("POST", origin + self.path, json=data) as response:
                            if response.status_code != 200:
                                upstream_status = response.status_code
                                prefix = bytearray()
                                if diagnostic is not None:
                                    try:
                                        for chunk in response.iter_bytes():
                                            prefix.extend(chunk[:4096-len(prefix)])
                                            if len(prefix) >= 4096:
                                                break
                                    except httpx.HTTPError:
                                        pass
                                event("OLLAMA_UPSTREAM_HTTP_ERROR", upstream_status,
                                      error_category=_error_category(bytes(prefix)))
                                raise AgentError("OLLAMA_UPSTREAM_HTTP_ERROR")
                            self.send_response(200)
                            self.send_header("Content-Type", response.headers.get("content-type", "application/json"))
                            self.send_header("Connection", "close")
                            self.end_headers()
                            sent = True
                            observed: Any = None
                            shape = GenerationShape()
                            size = 0
                            if data["stream"]:
                                # Count before forwarding final usage; never log transcript bytes.
                                for line in response.iter_lines():
                                    size += len(line.encode()) + 1
                                    if size > RESPONSE_LIMIT or time.time() >= deadline:
                                        raise AgentError("GATEWAY_RESPONSE_LIMIT_OR_DEADLINE")
                                    if line.startswith("data:"):
                                        if line[5:].strip() == "[DONE]":
                                            # Validate accounting before the terminal event reaches Pi.
                                            usage.account(observed, input_limit, output_limit, data["max_tokens"])
                                            check_context(client, "after_request", observed)
                                            self.wfile.write(b"data: [DONE]\n\n")
                                            self.wfile.flush()
                                            break
                                        chunk = json.loads(line[5:])
                                        shape.observe(chunk)
                                        if isinstance(chunk, dict) and chunk.get("usage") is not None:
                                            observed = chunk["usage"]
                                    self.wfile.write(line.encode() + b"\n")
                                    self.wfile.flush()
                                else:
                                    raise AgentError("INCOMPLETE_PROVIDER_STREAM")
                            else:
                                buffer = bytearray()
                                for chunk_bytes in response.iter_bytes():
                                    buffer.extend(chunk_bytes)
                                    if len(buffer) > RESPONSE_LIMIT or time.time() >= deadline:
                                        raise AgentError("GATEWAY_RESPONSE_LIMIT_OR_DEADLINE")
                                obj = json.loads(buffer)
                                shape.observe(obj)
                                observed = obj.get("usage") if isinstance(obj, dict) else None
                                usage.account(observed, input_limit, output_limit, data["max_tokens"])
                                check_context(client, "after_request", observed)
                                self.wfile.write(buffer)
                                self.wfile.flush()
                    if diagnostic is not None:
                        diagnostic(shape.diagnostic(data["max_tokens"]))
                    event("OLLAMA_INFERENCE_COMPLETED", 200)
                except AgentError as exc:
                    usage.failure = str(exc)
                    event("GATEWAY_REJECTED", 400, failure_code=usage.failure,
                          upstream_http_status=upstream_status)
                    if not sent:
                        self.deny(usage.failure, 400)
                except (OSError, ValueError, httpx.HTTPError):
                    usage.failure = "GATEWAY_IO_OR_INVALID_RESPONSE"
                    event(usage.failure, 502)
                    if not sent:
                        self.deny(usage.failure, 502)

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            return

    with Server(str(path), Handler) as server:
        path.chmod(0o600)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield usage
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
        return self._wrap_proxy(launch, control, socket)

    def wrap_document_benchmark_proxy(self, launch: Launch, control: Path, socket: Path) -> Launch:
        """Experimental public-document OAuth lane; same isolated network and Unix relay.

        The host must provide a destination-allowlisted TLS CONNECT proxy instead
        of the local Ollama gateway. Never used by PiRunner or the router.
        """
        return self._wrap_proxy(launch, control, socket)

    def _wrap_proxy(self, launch: Launch, control: Path, socket: Path) -> Launch:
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
        # Mount only the selected executable, not its installation directory or home.
        # Node installed via nvm, fnm, asdf or a standalone tarball works without
        # exposing adjacent files. Extra non-system shared libraries still need
        # explicit read-only runtime roots.
        executable = Path(launch.argv[0]).resolve()
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise AgentError("ISOLATION_EXECUTABLE_UNAVAILABLE")
        system_roots = (Path("/usr"), Path("/bin"), Path("/lib"), Path("/lib64"))
        if not any(executable.is_relative_to(root) for root in system_roots) and not any(
                executable.is_relative_to(root.resolve()) for root in roots):
            if (executable.is_relative_to(control.resolve())
                    or executable.is_relative_to(socket.parent.resolve())):
                raise AgentError("UNSAFE_RUNTIME_MOUNT")
            args += ["--ro-bind", str(executable), str(executable)]
        args += ["--bind", str(control), str(control),
                 "--ro-bind", str(socket.parent), str(socket.parent),
                 "--chdir", str(launch.cwd), "--"]
        # The stdlib relay and CLI live inside the new network namespace.
        args += [sys.executable, "-m", "circuitcity.agents.netrelay", str(executable), *launch.argv[1:]]
        return Launch(tuple(args), env, launch.cwd, launch.prompt)
