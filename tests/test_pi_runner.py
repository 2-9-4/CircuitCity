"""Pi host and gateway tests; real SDK test is opt-in with installed dependencies."""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import shutil
import sys
import time
from uuid import uuid4

import httpx
import pytest

from circuitcity.agents.isolation import BwrapIsolation, GatewayUsage, GenerationShape, local_gateway, request_body
from circuitcity.agents.pi_runner import PI_VERSION, PiConfig, PiRunner, parse_worker
from circuitcity.agents.process import AgentError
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
WORKER = Path(__file__).resolve().parents[1] / "pi-worker"


def profile():
    return ExecutionProfile(profile_id=uuid4(), engine="pi", engine_version=PI_VERSION,
        backend="ollama_local", backend_version="0.99.0", model=MODEL, model_revision="a"*64,
        auth="none", billing="local_compute", network="loopback", tier="T2",
        capabilities=Capabilities(tool_calling=True, context_tokens=8192))


def check(spec, result, data, candidate):
    patch = Patch.model_validate_json(data[result.proposal.payload.artifact_id])
    assert patch.replacement_text == "updated"
    assert patch.target.ref == spec.inputs.artifacts[0]
    return CheckResult(check_id="fixture", implementation_version="1", inputs=candidate, status="passed")


@dataclass(frozen=True)
class TestBoundary:
    relay: bool = False

    def wrap(self, launch, control, socket, profile):
        if self.relay:
            return replace(launch, argv=(sys.executable, "-m", "circuitcity.agents.netrelay", *launch.argv))
        return launch


class Harness:
    def __init__(self, root, monkeypatch, *, mode="success", sdk=False):
        root.mkdir(exist_ok=True, parents=True)
        self.p = profile()
        self.scheduler = Scheduler(root / "db.sqlite3", root / "attempts",
            validators={("fixture_patch", 1): validate_patch},
            checkers={("fixture", "1"): check})
        raw = b"original"
        a = Artifact(ref=ArtifactRef(artifact_id=uuid4(), sha256=sha256(raw)),
                     kind="other", media_type="text/plain", size_bytes=len(raw), path="native/source.txt")
        self.scheduler.publish(a, raw)
        tid = uuid4()
        self.spec = TaskSpec(task_id=tid, project_id=uuid4(), stage="fixture", operation="fixture",
            operation_version="1", inputs=ArtifactSet(artifacts=(a.ref,)),
            grant=ToolGrant(task_id=tid, tools=TOOLS, read_files=(a.path,),
                scratch_write_files=("scratch/patch.json",), network="loopback"),
            risk="low", preferred_tier="T2", preferred_profile_id=self.p.profile_id,
            required_capabilities=("tool_calling",),
            budget=Budget(wall_seconds=30, tool_calls=8, input_tokens=20000, output_tokens=1024, context_tokens=8192),
            checks=(CheckSpec(check_id="fixture", implementation_version="1"),),
            payload_schema="fixture_patch", payload_schema_version=1)
        self.scheduler.enqueue(self.spec)
        self.claim = self.scheduler.claim()
        assert self.claim is not None
        self.broker = Broker(self.scheduler, fixture_registry())
        self.requests = []
        self.read = {"path": a.path, "ref": a.ref.model_dump(mode="json")}
        self.events = []
        monkeypatch.setattr("circuitcity.agents.isolation.verify_local", lambda *a: None)
        monkeypatch.setattr("circuitcity.agents.pi_runner.verify_local", lambda *a: None)
        def respond(req):
            body = json.loads(req.content)
            self.requests.append(body)
            assert req.url.path == "/v1/chat/completions"
            assert "authorization" not in req.headers
            assert body["reasoning_effort"] == "none"
            if not sdk:
                return httpx.Response(200, json={"usage": {"prompt_tokens": 50, "completion_tokens": 20}})
            # Deterministic provider supplies three tool calls. Pi owns the loop.
            index = len(self.requests)
            step = (index-1) % 3 + 1
            if index == 4:
                # Only the first user prompt contains this marker; the actual SDK must restore it.
                users = [m for m in body["messages"] if m["role"] == "user"]
                assert "remember-session-marker" in json.dumps(users[:-1])
                assert "remember-session-marker" not in json.dumps(users[-1])
            if step == 1:
                name, args = TOOLS[0], self.read
            elif step == 2:
                name, args = TOOLS[1], {"path": "scratch/patch.json",
                    "patch": {"target": self.read, "replacement_text": "updated"}}
            elif step == 3:
                message = next(m for m in reversed(body["messages"]) if m["role"] == "tool")
                content = message["content"]
                if isinstance(content, list):
                    content = "".join(p["text"] for p in content)
                result = json.loads(content)
                name, args = TOOLS[2], {"proposal": {"payload": result["result"]["artifact"]["ref"],
                    "schema_name": "fixture_patch", "payload_schema_version": 1, "format": "native_patch"}}
            else:
                raise AssertionError("Pi should stop after sealed submission")
            common = {"id": "chatcmpl-fixture", "object": "chat.completion.chunk", "created": 1, "model": MODEL}
            chunks = [
                dict(common, choices=[{"index": 0, "delta": {"role": "assistant", "tool_calls": [
                    {"index": 0, "id": f"call_{index}", "type": "function",
                     "function": {"name": name, "arguments": json.dumps(args)}}]}, "finish_reason": None}]),
                dict(common, choices=[{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]),
                dict(common, choices=[], usage={"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70}),
            ]
            sse = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, content=sse, headers={"Content-Type": "text/event-stream"})
        @contextmanager
        def gateway(*args, **kwargs):
            with local_gateway(*args, **kwargs, transport=httpx.MockTransport(respond)) as usage:
                yield usage
        monkeypatch.setattr("circuitcity.agents.pi_runner.local_gateway", gateway)
        if sdk:
            node = Path(os.environ.get("CC_PI_NODE") or shutil.which("node") or "/missing").resolve()
            worker_dir = WORKER
        else:
            node = Path(sys.executable).resolve()
            worker_dir = root / "fake-worker"
            worker_dir.mkdir()
            (worker_dir / "worker.mjs").write_text(FAKE)
        self.runner = PiRunner(self.p, PiConfig(node, worker_dir, TestBoundary(sdk),
            cloud_disabled=True, diagnostic=self.events.append), self.broker,
            {("fixture", "1"): mode})


FAKE = r'''
import http.client, json, os, socket, sys, time
assert "OPENAI_API_KEY" not in os.environ
assert "ANTHROPIC_API_KEY" not in os.environ
assert "HTTP_PROXY" not in os.environ
cfg = json.load(sys.stdin)
prompt = cfg["prompt"]
if prompt.startswith("slow"):
    time.sleep(100)
if prompt.startswith("malformed"):
    print("invalid private-secret")
    raise SystemExit(0)
def broker(action, **kw):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(os.environ["CIRCUITCITY_MCP_SOCKET"])
        s.sendall(json.dumps(dict(token=os.environ["CIRCUITCITY_MCP_TOKEN"], action=action, **kw)).encode()+b"\n")
        return json.loads(s.makefile("rb").readline())
class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(os.environ["CIRCUITCITY_OLLAMA_SOCKET"])
tools = broker("list")["result"]
task = json.loads(prompt.splitlines()[-1])
def infer():
    conn = UnixHTTP("localhost")
    conn.request("POST", "/v1/chat/completions", json.dumps({
        "model":cfg["model"], "messages":[{"role":"user","content":"fixture"}],
        "tools":[{"type":"function","function":{"name":t["name"],"parameters":t["inputSchema"]}} for t in tools],
        "stream":False, "max_tokens":cfg["output"]}), {"Content-Type":"application/json"})
    response = conn.getresponse()
    assert response.status == 200, response.read()
    response.read()
    conn.close()
def call(name, args):
    infer()
    result=broker("call",name=name,arguments=args)
    assert result["ok"], result
    return result["result"]
read = {"path":task["read_paths"][0],"ref":task["inputs"]["artifacts"][0]}
assert call("read_artifact_v1",read)["text"] in ("original", "revised")
patch = {"path":task["scratch_paths"][0],"patch":{"target":read,"replacement_text":"updated"}}
a = call("propose_patch_v1",patch)["artifact"]
if not prompt.startswith("missing"):
    call("submit_result_v1",{"proposal":{"payload":a["ref"],"schema_name":"fixture_patch",
         "payload_schema_version":1,"format":"native_patch"}})
if cfg.get("persistent") and not prompt.startswith("missing"):
    from pathlib import Path
    d = Path(cfg["session_dir"])
    prev = d / "session-input.jsonl"
    old = prev.read_text() if prev.exists() else '{"type":"session","id":"fake-pi-session"}\n'
    new = old + json.dumps({"type":"message","message":{"role":"user","content":prompt}}) + "\n"
    if prompt.startswith("leak"):
        new += json.dumps({"type":"message","message":{"role":"user","content":os.environ["CIRCUITCITY_MCP_TOKEN"]}}) + "\n"
    (d / "session-output.jsonl").write_text(new)
print(json.dumps({"version":cfg["version"],"ok":True}))
'''


def test_pi_runner_broker_and_scheduler(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "private-secret")
    monkeypatch.setenv("HTTP_PROXY", "http://example.com")
    h = Harness(tmp_path, monkeypatch)
    result = asyncio.run(h.runner.run(h.claim))
    assert result.status == "proposed", result
    assert result.provenance.usage.input_tokens == 150
    assert result.provenance.usage.output_tokens == 60
    assert len(result.provenance.tool_calls) == 3
    assert h.scheduler.complete(result) == "succeeded"
    assert b"private-secret" not in result.canonical_bytes()
    assert len(h.requests) == 3


@pytest.mark.parametrize("mode,code", [("missing", "MISSING_SUBMISSION"),
                                     ("malformed", "PI_INVALID_RESULT")])
def test_pi_fail_closed(tmp_path, monkeypatch, mode, code):
    h = Harness(tmp_path, monkeypatch, mode=mode)
    result = asyncio.run(h.runner.run(h.claim))
    assert result.failure_code == code
    assert result.status != "proposed"
    assert h.scheduler.complete(result) != "succeeded"


def test_pi_cancel(tmp_path, monkeypatch):
    h = Harness(tmp_path, monkeypatch, mode="slow")
    async def run():
        stop = asyncio.Event()
        job = asyncio.create_task(h.runner.run(h.claim, stop))
        await asyncio.sleep(.15)
        stop.set()
        return await asyncio.wait_for(job, 4)
    result = asyncio.run(run())
    assert result.status == "cancelled"
    assert result.failure_code == "CANCELLED"
    assert h.scheduler.complete(result) == "cancelled"


def body():
    return {"model": MODEL, "messages": [{"role": "user", "content": "fixture"}],
            "tools": [{"type": "function", "function": {"name": n}} for n in TOOLS],
            "max_completion_tokens": 1000, "stream": True}


def test_gateway_caps_and_policy():
    assert request_body(body(), MODEL, TOOLS, 20)["max_tokens"] == 20
    assert request_body(body() | {"reasoning_effort": "high"}, MODEL, TOOLS, 20)["reasoning_effort"] == "none"
    for data in [body() | {"model": "other"}, body() | {"tools": []},
                 body() | {"store": True}, body() | {"tools": [{"type": "web_search"}]},
                 body() | {"messages": [{"role": "user", "content": [{"type": "image_url"}]}]},
                 body() | {"tool_choice": {"type": "web_search"}}]:
        with pytest.raises(AgentError, match="GATEWAY_"):
            request_body(data, MODEL, TOOLS, 20)


def test_gateway_remaining_total(tmp_path, monkeypatch):
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local", lambda *a: None)
    caps = []
    def upstream(req):
        data = json.loads(req.content)
        caps.append(data["max_tokens"])
        return httpx.Response(200, json={"usage": {"prompt_tokens": 10, "completion_tokens": data["max_tokens"]}})
    sock = tmp_path / "gateway.sock"
    with local_gateway(sock, profile(), "http://127.0.0.1:11434", grants=TOOLS,
                       input_limit=100, output_limit=70, per_turn=50, max_requests=3, deadline=time.time()+10,
                       transport=httpx.MockTransport(upstream)) as usage:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock))) as c:
            for _ in range(2):
                assert c.post("http://localhost/v1/chat/completions", json=body() | {"stream": False}).status_code == 200
            assert c.post("http://localhost/v1/chat/completions", json=body() | {"stream": False}).status_code == 400
        assert usage.output_tokens == 70
        assert usage.requests == usage.completed == 2
    assert caps == [50, 20]


def test_unknown_usage_and_version():
    usage = GatewayUsage()
    with pytest.raises(AgentError, match="UNKNOWN_USAGE"):
        usage.account(None, 100, 100, 100)
    with pytest.raises(AgentError, match="PI_VERSION"):
        parse_worker(b'{"ok":true,"version":"0"}')


def test_sdk_fixture(tmp_path, monkeypatch):
    if os.environ.get("CC_PI_SDK_TEST") != "1":
        pytest.skip("Opt-in pinned Pi SDK fixture; use isolated network namespace")
    h = Harness(tmp_path, monkeypatch, sdk=True)
    result = asyncio.run(h.runner.run(h.claim))
    assert result.status == "proposed", (result, h.events)
    assert h.scheduler.complete(result) == "succeeded"
    assert len(h.requests) == 3


def test_bwrap_policy(tmp_path):
    from circuitcity.agents.pi_runner import build_launch
    control = tmp_path / "control"
    control.mkdir()
    sock = tmp_path / "socket" / "broker.sock"
    sock.parent.mkdir()
    config = PiConfig(Path(sys.executable).resolve(), WORKER,
        BwrapIsolation(executable=Path(sys.executable), runtime_roots=(WORKER,)), cloud_disabled=True)
    launch = build_launch(config, control, sock, "secret", MODEL, 8192, 512, "fixture", TOOLS)
    wrapped = config.isolation.wrap(launch, control, sock, profile())
    assert "--unshare-all" in wrapped.argv
    assert "--share-net" not in wrapped.argv
    assert "secret" not in " ".join(wrapped.argv)


def test_bwrap_mounts_only_selected_user_local_executable(tmp_path):
    from circuitcity.agents.pi_runner import build_launch
    install = tmp_path / "user-runtime" / "bin"
    install.mkdir(parents=True)
    binary = install / "node"
    binary.write_bytes(b"fixture executable")
    binary.chmod(0o700)
    (install.parent / "private-config").write_text("private")
    shim = tmp_path / "node-shim"
    shim.symlink_to(binary)
    control = tmp_path / "control"
    control.mkdir()
    sock = tmp_path / "socket" / "broker.sock"
    sock.parent.mkdir()
    isolation = BwrapIsolation(executable=Path(sys.executable), runtime_roots=(WORKER,))
    config = PiConfig(shim, WORKER, isolation, cloud_disabled=True)
    launch = build_launch(config, control, sock, "secret", MODEL, 8192, 512, "fixture", TOOLS)
    wrapped = isolation.wrap(launch, control, sock, profile())
    argv = wrapped.argv
    mounts = [(argv[i+1], argv[i+2]) for i, arg in enumerate(argv) if arg == "--ro-bind"]
    assert (str(binary), str(binary)) in mounts
    assert not any(src in (str(install), str(install.parent), str(tmp_path)) for src, _ in mounts)
    assert argv[-2] == str(binary)
    assert str(shim) not in argv
    binary.chmod(0o600)
    with pytest.raises(AgentError, match="ISOLATION_EXECUTABLE_UNAVAILABLE"):
        isolation.wrap(launch, control, sock, profile())


def test_generation_shape_does_not_expose_text_or_arguments():
    shape = GenerationShape()
    shape.observe({"choices": [{"delta": {"reasoning": "private-secret", "reasoning_content": "private-secret"},
                               "finish_reason": None}]})
    shape.observe({"choices": [{"delta": {"content": "answer", "tool_calls": [
        {"function": {"name": "private-tool", "arguments": "private-args"}}]}, "finish_reason": "length"}]})
    d = shape.diagnostic(512)
    assert d["reasoning_chars"] == 14
    assert d["content_chars"] == 6
    assert d["tool_call_fragments"] == 1
    assert d["finish_reason"] == "length"
    assert "private" not in json.dumps(d)


def test_gateway_reports_length_and_reasoning_without_transcript(tmp_path, monkeypatch):
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local", lambda *a: None)
    events = []
    def upstream(req):
        assert json.loads(req.content)["reasoning_effort"] == "none"
        chunks = [
            {"choices": [{"delta": {"reasoning": "private-reasoning"}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
            {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 20}},
        ]
        sse = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, content=sse, headers={"Content-Type": "text/event-stream"})
    sock = tmp_path / "gateway.sock"
    with local_gateway(sock, profile(), "http://127.0.0.1:11434", grants=TOOLS,
                       input_limit=100, output_limit=100, per_turn=20, max_requests=2,
                       deadline=time.time()+10, diagnostic=events.append,
                       transport=httpx.MockTransport(upstream)):
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock))) as c:
            assert c.post("http://localhost/v1/chat/completions", json=body()).status_code == 200
    d = next(e for e in events if e["component"] == "pi_generation")
    assert d["finish_reason"] == "length"
    assert d["reasoning_chars"] > 0 and d["tool_call_fragments"] == 0
    assert "private" not in json.dumps(events)


def test_upstream_error_diagnostics_distinguish_proxy_status(tmp_path, monkeypatch):
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local", lambda *a: None)
    events = []
    def upstream(req):
        return httpx.Response(500, json={"error": "runner process exited: private source text"})
    sock = tmp_path / "gateway.sock"
    with local_gateway(sock, profile(), "http://127.0.0.1:11434", grants=TOOLS,
                       input_limit=100, output_limit=70, per_turn=50, max_requests=3,
                       deadline=time.time()+10, diagnostic=events.append,
                       transport=httpx.MockTransport(upstream)) as usage:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock))) as c:
            assert c.post("http://localhost/v1/chat/completions", json=body()).status_code == 400
        assert usage.requests == 1 and usage.completed == 0
    failures = [e for e in events if e["code"] == "OLLAMA_UPSTREAM_HTTP_ERROR"]
    assert len(failures) == 1
    assert failures[0]["http_status"] == 500
    assert failures[0]["error_category"] == "runner"
    rejection = next(e for e in events if e["code"] == "GATEWAY_REJECTED")
    assert rejection["http_status"] == 400 and rejection["upstream_http_status"] == 500
    assert "private source text" not in json.dumps(events)


@pytest.mark.parametrize("actual,expected_failure",[
    (4096,"OLLAMA_CONTEXT_MISMATCH"), (None,"OLLAMA_CONTEXT_UNVERIFIED"),
    ("unloaded","OLLAMA_MODEL_NOT_LOADED"), (8192,None)])
def test_gateway_required_context(tmp_path,monkeypatch,actual,expected_failure):
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local",lambda *a:None)
    calls=[]
    events=[]
    def upstream(req):
        calls.append(req.url.path)
        if req.url.path=="/api/ps":
            models=[] if actual=="unloaded" else [{"name":MODEL,"model":MODEL,"digest":"a"*64,
                                                    "context_length":actual}]
            return httpx.Response(200,json={"models":models})
        return httpx.Response(200,json={"usage":{"prompt_tokens":10,"completion_tokens":20}})
    sock=tmp_path/"gateway.sock"
    with local_gateway(sock,profile(),"http://127.0.0.1:11434",grants=TOOLS,
                       input_limit=100,output_limit=70,per_turn=50,max_requests=3,
                       deadline=time.time()+10,transport=httpx.MockTransport(upstream),
                       required_context=8192,diagnostic=events.append) as usage:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock))) as c:
            response=c.post("http://localhost/v1/chat/completions",json=body()|{"stream":False})
        assert usage.failure==expected_failure
        if expected_failure:
            assert response.status_code==400
            assert calls==["/api/ps"]
            assert usage.requests==0
        else:
            assert response.status_code==200
            assert calls==["/api/ps","/v1/chat/completions","/api/ps"]
            assert usage.requests==usage.completed==1
            assert [e["actual_context"] for e in events if e.get("code")=="OLLAMA_CONTEXT_OBSERVED"]==[8192,8192]


def test_gateway_context_exhaustion_rejects_result(tmp_path,monkeypatch):
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local",lambda *a:None)
    def upstream(req):
        if req.url.path=="/api/ps":
            return httpx.Response(200,json={"models":[{"name":MODEL,"digest":"a"*64,"context_length":8192}]})
        return httpx.Response(200,json={"usage":{"prompt_tokens":8172,"completion_tokens":20}})
    sock=tmp_path/"gateway.sock"
    with local_gateway(sock,profile(),"http://127.0.0.1:11434",grants=TOOLS,
                       input_limit=10000,output_limit=70,per_turn=50,max_requests=3,
                       deadline=time.time()+10,transport=httpx.MockTransport(upstream),
                       required_context=8192) as usage:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock))) as c:
            c.post("http://localhost/v1/chat/completions",json=body()|{"stream":False})
        assert usage.failure=="OLLAMA_CONTEXT_EXHAUSTED"
        assert usage.requests==usage.completed==1


def test_gateway_preloads_only_unloaded_model(tmp_path,monkeypatch):
    monkeypatch.setattr("circuitcity.agents.isolation.verify_local",lambda *a:None)
    calls=[]
    loaded=False
    events=[]
    def upstream(req):
        nonlocal loaded
        calls.append(req.url.path)
        if req.url.path=="/api/ps":
            return httpx.Response(200,json={"models":[{"name":MODEL,"digest":"a"*64,
                "context_length":8192}] if loaded else []})
        if req.url.path=="/api/chat":
            assert json.loads(req.content)=={"model":MODEL,"messages":[],"stream":False,
                "options":{"num_ctx":8192},"keep_alive":"10m"}
            loaded=True
            return httpx.Response(200,json={"model":MODEL,"done":True,"done_reason":"load"})
        assert loaded
        return httpx.Response(200,json={"usage":{"prompt_tokens":10,"completion_tokens":20}})
    with local_gateway(tmp_path/"gateway.sock",profile(),"http://127.0.0.1:11434",grants=TOOLS,
                       input_limit=100,output_limit=70,per_turn=50,max_requests=3,
                       deadline=time.time()+10,transport=httpx.MockTransport(upstream),
                       required_context=8192,preload_unloaded=True,diagnostic=events.append) as usage:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(tmp_path/"gateway.sock"))) as c:
            for _ in range(2):
                assert c.post("http://localhost/v1/chat/completions",json=body()|{"stream":False}).status_code==200
        assert usage.requests==usage.completed==2
        assert calls.count("/api/chat")==1
        assert len([e for e in events if e.get("code")=="OLLAMA_MODEL_PRELOADED"])==1
