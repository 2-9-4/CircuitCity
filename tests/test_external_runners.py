import asyncio
import json
from contextlib import contextmanager
from pathlib import Path
import sys
import time
from uuid import uuid4

import httpx
import pytest

from circuitcity.agents.external import (
    AgentError, CLIConfig, ExternalIsolation, ExternalRunner, _failure, build_launch, parse_usage,
)
from circuitcity.agents.isolation import BwrapIsolation, local_gateway, request_body
from circuitcity.agents.tool_wire import prepare_tools
from circuitcity.contracts.approval import CheckResult
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, CheckSpec, TaskSpec, ToolGrant
from circuitcity.tools.fixtures import Patch, fixture_registry, validate_patch
from circuitcity.tools.registry import Broker
from circuitcity.workflow.scheduler import Scheduler

MODEL = "fixture:4b"
TOOLS = ("read_artifact_v1", "propose_patch_v1", "submit_result_v1")


def profile(engine="codex", native=False):
    return ExecutionProfile(profile_id=uuid4(), engine=engine, engine_version="1.2.3",
        backend=("openai_native" if engine == "codex" else "anthropic_native") if native else "ollama_local",
        model="native-model" if native else MODEL, model_revision=None if native else "a"*64,
        backend_version=None if native else "0.99.0", auth="native_account" if native else "none",
        billing="subscription" if native else "local_compute", network="restricted" if native else "loopback",
        tier="T2", capabilities=Capabilities(tool_calling=True, context_tokens=65536))


def executable(path, code):
    path.write_text("#!" + sys.executable + "\n" + code)
    path.chmod(0o700)
    return path


FAKE = r'''
import json, os, subprocess, sys, time
if "--version" in sys.argv:
    print("fixture-cli 1.2.3")
    raise SystemExit(0)
assert "OPENAI_API_KEY" not in os.environ
assert "ANTHROPIC_API_KEY" not in os.environ or os.environ["ANTHROPIC_API_KEY"] == ""
assert "HTTP_PROXY" not in os.environ
assert "SSH_AUTH_SOCK" not in os.environ
prompt = sys.stdin.read()
if "SLOW_FIXTURE" in prompt:
    time.sleep(100)
if "QUOTA_FIXTURE" in prompt:
    print("rate limit private-secret", file=sys.stderr)
    raise SystemExit(1)
if "AUTH_FIXTURE" in prompt:
    print("unauthorized private-secret", file=sys.stderr)
    raise SystemExit(1)
if "UNSUPPORTED_FIXTURE" in prompt:
    print("unknown option private-secret", file=sys.stderr)
    raise SystemExit(1)
task = json.loads(prompt.splitlines()[-1])
p = subprocess.Popen([sys.executable, "-m", "circuitcity.tools.mcp"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def request(method, params=None, id=None):
    msg = {"jsonrpc":"2.0","method":method}
    if params is not None: msg["params"] = params
    if id is not None: msg["id"] = id
    p.stdin.write(json.dumps(msg)+"\n")
    p.stdin.flush()
    if id is not None: return json.loads(p.stdout.readline())["result"]
def call(id, name, args):
    result = request("tools/call", {"name":name, "arguments":args}, id)
    assert not result["isError"], result
    return result["structuredContent"]
request("initialize", {"protocolVersion":"2025-11-25","clientInfo":{"name":"fake","version":"1"},"capabilities":{}}, 1)
request("notifications/initialized")
ref = task["inputs"]["artifacts"][0]
read = {"schema_version":1,"path":task["read_paths"][0],"ref":ref}
assert call(2,"read_artifact_v1",read)["text"] == "original"
patch = {"schema_version":1,"path":task["scratch_paths"][0],
         "patch":{"schema_version":1,"target":read,"replacement_text":"updated"}}
a = call(3,"propose_patch_v1",patch)["artifact"]
proposal = {"schema_version":1,"payload":a["ref"],"schema_name":task["payload_schema"],
            "payload_schema_version":task["payload_schema_version"],"format":"native_patch"}
if "NO_SUBMIT_FIXTURE" not in prompt:
    call(4,"submit_result_v1",{"schema_version":1,"proposal":proposal})
p.stdin.close()
p.wait()
usage = {"input_tokens":100,"output_tokens":20}
if "UNKNOWN_FIXTURE" in prompt: usage.pop("input_tokens")
if "BUDGET_FIXTURE" in prompt: usage["output_tokens"] = 2000
if "exec" in sys.argv:
    print(json.dumps({"type":"item.completed","item":{"text":"PRIVATE_REASONING"}}))
    print(json.dumps({"type":"turn.completed","usage":usage}))
else:
    usage.update(cache_creation_input_tokens=10,cache_read_input_tokens=20)
    print(json.dumps({"type":"result","subtype":"success","is_error":False,"usage":usage,"result":"PRIVATE_REASONING"}))
'''


class Harness:
    def __init__(self, tmp_path, monkeypatch, engine="codex", native=False, instruction="Change fixture.", seconds=10):
        self.p = profile(engine, native)
        self.scheduler = Scheduler(tmp_path / "db.sqlite3", tmp_path / "attempts",
            validators={("fixture_patch", 1): validate_patch}, checkers={("check", "1"): self.check},
            native_subscription_enabled=native)
        raw = b"original"
        a = Artifact(ref=ArtifactRef(artifact_id=uuid4(), sha256=sha256(raw)), kind="other",
                     media_type="text/plain", size_bytes=len(raw), path="native/input.txt")
        self.scheduler.publish(a, raw)
        id = uuid4()
        self.spec = TaskSpec(task_id=id, project_id=uuid4(), stage="test", operation="fixture",
            operation_version="1", inputs=ArtifactSet(artifacts=(a.ref,)),
            grant=ToolGrant(task_id=id, tools=TOOLS, read_files=(a.path,),
                scratch_write_files=("scratch/patch.json",), network=self.p.network),
            required_capabilities=("tool_calling",), preferred_profile_id=self.p.profile_id,
            risk="low", preferred_tier="T2", allow_native_account=native,
            budget=Budget(wall_seconds=seconds, tool_calls=4, input_tokens=60000, output_tokens=1000,
                          context_tokens=65536),
            checks=(CheckSpec(check_id="check", implementation_version="1"),),
            payload_schema="fixture_patch", payload_schema_version=1)
        self.scheduler.enqueue(self.spec)
        self.claim = self.scheduler.claim()
        self.broker = Broker(self.scheduler, fixture_registry())
        # Test-only pass-through wrapper; production must use an actual OS boundary.
        wrapper = executable(tmp_path / "fixture-wrapper", "import os,sys\nos.execv(sys.argv[2],sys.argv[2:])\n")
        cli = executable(tmp_path / "fixture-cli", FAKE)
        config = CLIConfig(cli, ExternalIsolation(wrapper, native_account_only=native),
                           cloud_disabled=True, native_account_enabled=native)
        @contextmanager
        def gateway(*args, **kwargs):
            yield Path("/fixture/socket")
        monkeypatch.setattr("circuitcity.agents.isolation.local_gateway", gateway)
        monkeypatch.setattr("circuitcity.agents.isolation.verify_local", lambda *args: None)
        self.runner = ExternalRunner(self.p, config, self.broker, {("fixture", "1"): instruction})

    @staticmethod
    def check(spec, result, data, candidate):
        patch = Patch.model_validate_json(data[result.proposal.payload.artifact_id])
        assert patch.replacement_text == "updated"
        return CheckResult(check_id="check", implementation_version="1", inputs=candidate, status="passed")


@pytest.mark.parametrize("engine", ["codex", "claude_code"])
@pytest.mark.parametrize("native", [False, True])
def test_full_subprocess_mcp_acceptance(tmp_path, monkeypatch, engine, native):
    monkeypatch.setenv("OPENAI_API_KEY", "private-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private-secret")
    monkeypatch.setenv("HTTP_PROXY", "http://example.com")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/sensitive")
    h = Harness(tmp_path, monkeypatch, engine, native)
    result = asyncio.run(h.runner.run(h.claim))
    assert result.status == "proposed", result
    assert len(result.provenance.tool_calls) == 3
    assert result.provenance.usage.input_tokens == (100 if engine == "codex" else 130)
    assert result.provenance.usage.cost_usd_micros == (None if native else 0)
    assert b"PRIVATE_REASONING" not in result.canonical_bytes()
    assert b"private-secret" not in result.canonical_bytes()
    assert h.scheduler.complete(result) == "succeeded"
    assert h.broker.submission(h.claim.attempt_id) is not None
    assert len(h.broker.audit(h.claim.attempt_id)) == 3


@pytest.mark.parametrize("instruction,code", [
    ("QUOTA_FIXTURE","QUOTA_OR_RATE_LIMIT"), ("AUTH_FIXTURE","AUTH_OR_ENTITLEMENT"),
    ("UNSUPPORTED_FIXTURE","UNSUPPORTED_CLI"), ("NO_SUBMIT_FIXTURE","MISSING_SUBMISSION"),
    ("UNKNOWN_FIXTURE","UNKNOWN_USAGE"), ("BUDGET_FIXTURE","BUDGET_EXCEEDED"),
])
def test_fail_closed_no_fallback(tmp_path, monkeypatch, instruction, code):
    h = Harness(tmp_path, monkeypatch, instruction=instruction)
    result = asyncio.run(h.runner.run(h.claim))
    assert result.failure_code == code
    assert result.status != "proposed"
    assert not result.artifacts
    assert b"private-secret" not in result.canonical_bytes()
    assert h.scheduler.complete(result) != "succeeded"


def test_cancel_and_timeout(tmp_path, monkeypatch):
    h = Harness(tmp_path / "cancel", monkeypatch, instruction="SLOW_FIXTURE")
    async def exercise():
        cancel = asyncio.Event()
        job = asyncio.create_task(h.runner.run(h.claim, cancel))
        await asyncio.sleep(0.15)
        cancel.set()
        return await asyncio.wait_for(job, 3)
    result = asyncio.run(exercise())
    assert result.status == "cancelled"
    assert h.scheduler.complete(result) == "cancelled"
    h = Harness(tmp_path / "timeout", monkeypatch, instruction="SLOW_FIXTURE", seconds=1)
    started = time.monotonic()
    result = asyncio.run(h.runner.run(h.claim))
    assert result.failure_code == "DEADLINE_EXCEEDED"
    assert time.monotonic() - started < 4


def test_isolation_and_config(tmp_path):
    p = profile()
    config = CLIConfig(Path("/usr/bin/codex"), BwrapIsolation(executable=Path(sys.executable)),
                       cloud_disabled=True)
    control = tmp_path / "control"
    control.mkdir()
    sock = tmp_path / "bridge" / "socket"
    sock.parent.mkdir()
    launch = build_launch(p, config, control, sock, "test-token", "prompt", TOOLS, 65536, 1000)
    text = (control / "home/.codex/config.toml").read_text()
    assert 'web_search = "disabled"' in text and 'model_provider = "cc_ollama"' in text
    assert "test-token" not in text and "test-token" not in " ".join(launch.argv)
    wrapped = config.isolation.wrap(launch, control, sock, p)
    assert "--unshare-all" in wrapped.argv
    assert "--die-with-parent" in wrapped.argv
    assert "--share-net" not in wrapped.argv
    assert wrapped.env["PYTHONPATH"] == "/opt/cc"
    assert str(Path.home()) not in wrapped.argv
    with pytest.raises(AgentError, match="NATIVE_REQUIRES"):
        config.isolation.wrap(launch, control, sock, profile(native=True))


@pytest.mark.parametrize("engine,raw", [
    ("codex", b'{"type":"turn.completed","usage":{"input_tokens":1}}'),
    ("claude_code", b'{"type":"result","subtype":"success","is_error":false,"usage":{}}'),
])
def test_unknown_usage(engine, raw):
    with pytest.raises(AgentError, match="UNKNOWN_USAGE"):
        parse_usage(engine, raw)


def test_gateway_guards():
    valid = {"model": MODEL, "input": "fixture", "store": False,
             "tools": [{"type": "function", "name": "test"}], "max_output_tokens": 2000}
    assert request_body("/v1/responses", valid, MODEL, 100)["max_output_tokens"] == 100
    assert request_body("/v1/messages", {"model": MODEL, "max_tokens": 50}, MODEL, 100)["max_tokens"] == 50
    for path, data in [
        ("/api/pull", valid), ("/v1/responses", valid | {"model": "cloud:latest"}),
        ("/v1/responses", valid | {"tools": [{"type": "web_search"}]}),
        ("/v1/responses", valid | {"previous_response_id": "id"}),
        ("/v1/responses", valid | {"input": [{"type": "input_image", "image_url": "https://example.com"}]}),
        ("/v1/messages", {"model": MODEL, "tools": [{"type": "web_search_20250305"}]}),
    ]:
        with pytest.raises(AgentError, match="GATEWAY_"):
            request_body(path, data, MODEL, 100)


def test_native_and_local_explicit_opt_in(tmp_path):
    p = profile(native=True)
    config = CLIConfig(Path("/usr/bin/codex"), ExternalIsolation(Path("/bin/true")))
    scheduler = Scheduler(tmp_path / "db", tmp_path / "work")
    broker = Broker(scheduler, fixture_registry())
    with pytest.raises(ValueError):
        ExternalRunner(p, config, broker, {})
    with pytest.raises(ValueError):
        ExternalRunner(profile(), config, broker, {})

@pytest.mark.parametrize("message,phase,code", [
    ("bwrap: Creating new namespace failed: Operation not permitted", "version", "ISOLATION_NAMESPACE_OR_PERMISSION"),
    ("bwrap: execvp /private/path: No such file or directory", "version", "ISOLATION_MISSING_RUNTIME"),
    ("bwrap: unexpected failure private-secret", "version", "ISOLATION_START_FAILED"),
    ("ModuleNotFoundError: private-secret", "version", "ISOLATION_PYTHON_MODULE_MISSING"),
    ("unclassified private-secret", "version", "CLI_VERSION_PROBE_FAILED"),
    ("unclassified private-secret", "run", "CLI_FAILED"),
])
def test_startup_failure_classification(message, phase, code):
    assert _failure(message, phase=phase) == code


def test_non_system_cli_requires_explicit_mount(tmp_path):
    p = profile()
    cli = tmp_path / "cli"
    cli.mkdir()
    binary = executable(cli / "codex", "print('fixture')")
    control = tmp_path / "control"
    control.mkdir()
    sock = tmp_path / "bridge" / "socket"
    sock.parent.mkdir()
    config = CLIConfig(binary, BwrapIsolation(executable=Path(sys.executable)), cloud_disabled=True)
    launch = build_launch(p, config, control, sock, "token", "prompt", TOOLS, 65536, 1000)
    with pytest.raises(AgentError, match="ISOLATION_CLI_RUNTIME_NOT_MOUNTED"):
        config.isolation.wrap(launch, control, sock, p)
    isolated = BwrapIsolation(executable=Path(sys.executable), runtime_roots=(cli,))
    assert str(cli) in isolated.wrap(launch, control, sock, p).argv

def test_real_gateway_beta_query_and_diagnostics(tmp_path, monkeypatch):
    p = profile("claude_code")
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local", lambda *args: None)
    events = []
    upstream = []
    def respond(req):
        upstream.append((req.url.path, json.loads(req.content), req.headers.get("authorization")))
        return httpx.Response(200, json={"type": "message", "content": []})
    sock = tmp_path / "gateway.sock"
    with local_gateway(sock, p, "http://127.0.0.1:11434", 100, 5, time.time()+10,
                       diagnostic=events.append, transport=httpx.MockTransport(respond)):
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock))) as client:
            base = "http://localhost"
            assert client.post(base + "/v1/messages?beta=true", json={"model": MODEL,
                "max_tokens": 500, "messages": []}, headers={"Authorization": "private-secret"}).status_code == 200
            assert client.post(base + "/v1/messages/count_tokens?beta=true", json={"model": MODEL}).status_code == 404
            denied = client.post(base + "/v1/messages", json={"model": "other-private-name"})
            assert denied.status_code == 400
            assert denied.json()["error"]["code"] == "GATEWAY_MODEL_MISMATCH"
            assert client.post(base + "/api/pull", json={"model": MODEL}).status_code == 400
            assert client.post(base + "/v1/messages?other=private-secret",
                               json={"model": MODEL}).status_code == 400
    assert upstream == [("/v1/messages", {"model": MODEL, "max_tokens": 100, "messages": []}, None)]
    assert any(e["code"] == "OLLAMA_INFERENCE_COMPLETED" for e in events)
    assert "private-secret" not in json.dumps(events)
    assert "other-private-name" not in json.dumps(events)


def test_stateless_store_normalization():
    data = request_body("/v1/responses", {"model": MODEL, "store": True, "input": "fixture"}, MODEL, 100)
    assert data["store"] is False
    with pytest.raises(AgentError, match="GATEWAY_STATE_OR_REMOTE_DENIED"):
        request_body("/v1/responses", {"model": MODEL, "previous_response_id": "id"}, MODEL, 100)


def test_gateway_reports_upstream_error_without_body(tmp_path, monkeypatch):
    p = profile()
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local", lambda *args: None)
    events = []
    sock = tmp_path / "gateway.sock"
    with local_gateway(sock, p, "http://127.0.0.1:11434", 100, 2, time.time()+10,
                       diagnostic=events.append, transport=httpx.MockTransport(
                           lambda req: httpx.Response(401, json={"error": "private-secret"}))):
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock))) as client:
            response = client.post("http://localhost/v1/responses", json={"model": MODEL})
            assert response.status_code == 502
            assert response.json()["error"]["code"] == "OLLAMA_UPSTREAM_HTTP_ERROR"
    assert any(e["http_status"] == 401 for e in events)
    assert "private-secret" not in json.dumps(events)
    assert "private-secret" not in response.text

def test_codex_namespaced_mcp_roundtrip():
    schema = {"type": "object", "properties": {}}
    data = {"model": MODEL, "tools": [
        {"type": "namespace", "name": "mcp__circuitcity__", "tools": [
            {"type": "function", "name": "read_artifact_v1", "parameters": schema},
            {"type": "function", "name": "not_granted_v1", "parameters": schema}]},
        {"type": "namespace", "name": "functions", "tools": [{"type": "function", "name": "shell_command"}]},
        {"type": "custom", "name": "apply_patch"}, {"type": "web_search"}],
        "input": [{"type": "function_call", "name": "read_artifact_v1", "namespace": "mcp__circuitcity__",
                   "call_id": "call_1", "arguments": "{}"}]}
    result, wire = prepare_tools("/v1/responses", data, TOOLS)
    assert wire.advertised == ("read_artifact_v1",)
    assert wire.omitted == 4
    assert result["tools"] == [{"type": "function", "name": "mcp__circuitcity__read_artifact_v1", "parameters": schema}]
    assert result["input"][0]["name"] == "mcp__circuitcity__read_artifact_v1"
    assert "namespace" not in result["input"][0]
    item = {"type": "function_call", "name": "mcp__circuitcity__read_artifact_v1", "arguments": "{}"}
    reply = {"type": "response.output_item.done", "item": item}
    assert wire.response(reply)["item"] == {"type": "function_call", "name": "read_artifact_v1",
                                           "namespace": "mcp__circuitcity__", "arguments": "{}"}
    assert wire.response({"item": {"type": "function_call", "name": "unknown"}})["item"]["name"] == "unknown"


def test_claude_only_granted_tools():
    result, wire = prepare_tools("/v1/messages", {"tools": [
        {"name": "mcp__circuitcity__read_artifact_v1", "input_schema": {}},
        {"name": "Bash", "input_schema": {}},
        {"name": "mcp__other__read_artifact_v1", "input_schema": {}},
        {"name": "mcp__circuitcity__ungranted_v1", "input_schema": {}}
    ]}, TOOLS)
    assert wire.advertised == ("read_artifact_v1",)
    assert wire.omitted == 3
    assert len(result["tools"]) == 1


def test_gateway_namespaced_sse(tmp_path, monkeypatch):
    p = profile()
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local", lambda *args: None)
    events = []
    sock = tmp_path / "gateway.sock"
    def respond(req):
        data = json.loads(req.content)
        assert [t["name"] for t in data["tools"]] == ["mcp__circuitcity__read_artifact_v1"]
        item = {"type": "function_call", "name": "mcp__circuitcity__read_artifact_v1", "call_id": "call_1"}
        event = {"type": "response.output_item.done", "item": item}
        return httpx.Response(200, content=("event: response.output_item.done\ndata: " + json.dumps(event) + "\n\n").encode(),
                              headers={"content-type": "text/event-stream"})
    with local_gateway(sock, p, "http://127.0.0.1:11434", 100, 2, time.time()+10,
                       diagnostic=events.append, transport=httpx.MockTransport(respond), granted_tools=TOOLS):
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock))) as client:
            base = "http://localhost/v1/responses"
            reply = client.post(base, json={"model": MODEL, "tools": [
                {"type": "namespace", "name": "mcp__circuitcity", "tools": [
                    {"type": "function", "name": "read_artifact_v1", "parameters": {}}]},
                {"type": "custom", "name": "apply_patch"}]})
            assert reply.status_code == 200
            item = json.loads(next(line[5:] for line in reply.text.splitlines() if line.startswith("data:")))["item"]
            assert item["name"] == "read_artifact_v1"
            assert item["namespace"] == "mcp__circuitcity"
            rejected = client.post(base, json={"model": MODEL, "tools": [{"type": "web_search"}]})
            assert rejected.json()["error"]["code"] == "GATEWAY_NO_GRANTED_TOOLS_ADVERTISED"
    assert any(e.get("advertised") == ["read_artifact_v1"] for e in events)


def test_gateway_rejects_hosted_choice():
    with pytest.raises(AgentError, match="GATEWAY_TOOL_CHOICE_DENIED"):
        prepare_tools("/v1/responses", {"tools": [], "tool_choice": {"type": "web_search"}}, TOOLS)
