import asyncio
import json
import time
from uuid import uuid4

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field

from circuitcity.agents.runner import DirectRunner, MockRunner, Operation, Operations, RunnerRegistry
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.tasks import Budget, TaskSpec, ToolGrant
from circuitcity.providers.ollama import OllamaBackend, local_origin
from circuitcity.workflow.scheduler import Claim, Scheduler

DIGEST = "a" * 64
MODEL = "test:1b"
VERSION = "0.99.0"


class Extract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int = Field(ge=0)
    evidence: str


def operations():
    ops = Operations()
    ops.register(Operation("extract", "1", "extract", 1, "Extract the number and exact quote.",
                           Extract, "scratch/result.json"))
    return ops


def profile(**kw):
    defaults = dict(profile_id=uuid4(), engine="direct", engine_version="1",
                    backend="ollama_local", backend_version=VERSION, model=MODEL,
                    model_revision=DIGEST, auth="none", billing="local_compute",
                    network="loopback", tier="T1",
                    capabilities=Capabilities(structured_output=True, context_tokens=8192))
    return ExecutionProfile(**(defaults | kw))


def spec(p, refs=(), paths=(), **kw):
    id = uuid4()
    defaults = dict(task_id=id, project_id=uuid4(), stage="parts", operation="extract",
                    operation_version="1", inputs=ArtifactSet(artifacts=refs),
                    grant=ToolGrant(task_id=id, read_files=paths,
                                    scratch_write_files=("scratch/result.json",),
                                    network=p.network),
                    preferred_profile_id=p.profile_id, risk="low", preferred_tier=p.tier,
                    required_capabilities=("structured_output",) if p.tier != "T0" else (),
                    budget=Budget(wall_seconds=10, tool_calls=0, input_tokens=4096,
                                  output_tokens=256, context_tokens=8192),
                    checks=(), payload_schema="extract", payload_schema_version=1)
    return TaskSpec(**(defaults | kw))


def claim(tmp_path, p, **kw):
    task = spec(p, **kw)
    path = tmp_path / str(uuid4())
    (path / "scratch").mkdir(parents=True)
    return Claim(task, uuid4(), path, time.time() + 10)


def response(**kw):
    return dict(model=MODEL, done=True, done_reason="stop",
                message={"role": "assistant", "content": '{"value":5,"evidence":"5 V"}',
                         "thinking": "PRIVATE_REASONING"},
                prompt_eval_count=60, eval_count=12) | kw


class Server:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = response() if reply is None else reply
        self.tag = {"name": MODEL, "model": MODEL, "digest": DIGEST,
                    "details": {"format": "gguf"}}
        self.show = {"capabilities": ["completion"]}
        self.version = VERSION

    def handle(self, request):
        self.calls.append((request.method, request.url.path))
        assert request.url.host == "127.0.0.1"
        assert "authorization" not in request.headers
        path = request.url.path
        if path == "/api/version":
            return httpx.Response(200, json={"version": self.version})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [self.tag]})
        if path == "/api/show":
            assert json.loads(request.content)["model"] == MODEL
            return httpx.Response(200, json=self.show)
        assert path == "/api/chat"
        body = json.loads(request.content)
        assert body["model"] == MODEL
        assert body["stream"] is False and body["think"] is False
        assert body["options"]["num_predict"] == 256
        assert body["options"]["num_ctx"] == 8192
        assert "tools" not in body
        assert body["format"]["additionalProperties"] is False
        return httpx.Response(200, json=self.reply)

    def runner(self, p):
        return DirectRunner(OllamaBackend(p, cloud_disabled=True,
                            transport=httpx.MockTransport(self.handle)), operations())


def test_direct_scheduler_roundtrip(tmp_path):
    p = profile()
    ops = operations()
    server = Server()
    runner = DirectRunner(OllamaBackend(p, cloud_disabled=True,
                         transport=httpx.MockTransport(server.handle)), ops)
    scheduler = Scheduler(tmp_path / "state.sqlite3", tmp_path / "attempts",
                          validators=ops.validators())
    raw = b"Rated voltage: 5 V."
    a = Artifact(ref=ArtifactRef(artifact_id=uuid4(), sha256=sha256(raw)),
                 kind="evidence", media_type="text/plain", size_bytes=len(raw), path="native/evidence.txt")
    scheduler.publish(a, raw)
    task = spec(p, (a.ref,), (a.path,))
    scheduler.enqueue(task)
    c = scheduler.claim()
    result = asyncio.run(runner.run(c))
    assert result.status == "proposed"
    assert result.provenance.usage.input_tokens == 60
    assert b"PRIVATE_REASONING" not in result.canonical_bytes()
    result.validate_for(task)
    assert scheduler.complete(result) == "succeeded"
    assert json.loads(scheduler.read_artifact(result.artifacts[0].ref))["value"] == 5
    assert server.calls.count(("POST", "/api/chat")) == 1


@pytest.mark.parametrize("url", ["https://ollama.com:443", "http://0.0.0.0:11434",
                                  "http://localhost.evil:11434", "http://user@localhost:11434",
                                  "http://127.0.0.1:11434/api", "http://127.0.0.1:11434?q=1",
                                  "http://127.0.0.1", "http://192.168.1.1:11434"])
def test_remote_urls_denied(url):
    with pytest.raises(ValueError):
        local_origin(url)


@pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "cloud-model:latest",
                                    "https://ollama.com/model:tag", "host:11434/model:tag",
                                    "untagged"])
def test_remote_model_denied(model):
    with pytest.raises(ValueError):
        OllamaBackend(profile(model=model), cloud_disabled=True)


def test_cloud_confirmation_and_digest_pin():
    assert local_origin("http://localhost:11434") == "http://127.0.0.1:11434"
    assert local_origin("http://[::1]:11434") == "http://[::1]:11434"
    with pytest.raises(ValueError):
        OllamaBackend(profile())
    with pytest.raises(ValueError):
        OllamaBackend(profile(model_revision=None), cloud_disabled=True)


@pytest.mark.parametrize("change,code", [
    ("remote", "NONLOCAL_OR_UNSUPPORTED_MODEL"), ("show", "NONLOCAL_OR_UNSUPPORTED_MODEL"),
    ("digest", "MODEL_REVISION_CHANGED"), ("version", "OLLAMA_VERSION_CHANGED"),
    ("missing", "LOCAL_MODEL_NOT_INSTALLED"),
])
def test_preflight_before_prompt(tmp_path, change, code):
    p = profile()
    server = Server()
    if change == "remote":
        server.tag["remote_host"] = "https://ollama.com"
    elif change == "show":
        server.show["remote_model"] = "cloud"
    elif change == "digest":
        server.tag["digest"] = "b" * 64
    elif change == "version":
        server.version = "0.0.1"
    elif change == "missing":
        server.tag["name"] = "other:tag"
    result = asyncio.run(server.runner(p).run(claim(tmp_path, p)))
    assert result.failure_code == code
    assert ("POST", "/api/chat") not in server.calls


@pytest.mark.parametrize("content", ["not json", '{"value":5,"evidence":"x","secret":1}',
                                     '{"value":"5","evidence":"x"}',
                                     '{"value":5,"value":6,"evidence":"x"}',
                                     '{"value":NaN,"evidence":"x"}'])
def test_invalid_payload(tmp_path, content):
    p = profile()
    server = Server(response(message={"role": "assistant", "content": content}))
    c = claim(tmp_path, p)
    res = asyncio.run(server.runner(p).run(c))
    assert res.status == "failed"
    assert not (c.directory / "scratch/result.json").exists()


@pytest.mark.parametrize("kw,code", [
    ({"prompt_eval_count": None}, "UNKNOWN_USAGE"),
    ({"eval_count": 257}, "BUDGET_EXCEEDED"),
    ({"done_reason": "length"}, "INCOMPLETE_GENERATION"),
    ({"model": "other:tag"}, "MODEL_IDENTITY_MISMATCH"),
    ({"message": {"role": "assistant", "content": "{}", "tool_calls": [{}]}}, "INVALID_ASSISTANT_MESSAGE"),
])
def test_usage_and_response_guards(tmp_path, kw, code):
    p = profile()
    c = claim(tmp_path, p)
    res = asyncio.run(Server(response(**kw)).runner(p).run(c))
    assert res.failure_code == code
    assert not res.artifacts


def test_unknown_usage_persists_blocked(tmp_path):
    p = profile()
    ops = operations()
    scheduler = Scheduler(tmp_path / "state.sqlite3", tmp_path / "attempts", validators=ops.validators())
    t = spec(p)
    scheduler.enqueue(t)
    res = asyncio.run(Server(response(eval_count=None)).runner(p).run(scheduler.claim()))
    assert res.provenance.usage.output_tokens is None
    assert scheduler.complete(res) == "blocked"


def test_modality_and_budget_preflight(tmp_path):
    p = profile(capabilities=Capabilities(structured_output=True, images=True, context_tokens=8192))
    server = Server()
    c = claim(tmp_path, p, required_capabilities=("images",))
    assert asyncio.run(server.runner(p).run(c)).failure_code == "UNSUPPORTED_DIRECT_CAPABILITY"
    c = claim(tmp_path, p, budget=Budget(wall_seconds=10, tool_calls=0, input_tokens=1,
                                         output_tokens=256, context_tokens=8192))
    assert asyncio.run(server.runner(p).run(c)).failure_code == "PROMPT_PREFLIGHT_LIMIT"
    assert not server.calls


def test_redirect_no_follow_and_no_fallback(tmp_path):
    p = profile()
    calls = []
    def redirect(req):
        calls.append(req.url.host)
        return httpx.Response(302, headers={"location": "https://ollama.com/api/version"})
    r = DirectRunner(OllamaBackend(p, cloud_disabled=True, transport=httpx.MockTransport(redirect)), operations())
    registry = RunnerRegistry()
    registry.register(r)
    res = asyncio.run(registry.get(p.profile_id).run(claim(tmp_path, p)))
    assert res.failure_code == "OLLAMA_HTTP_ERROR_VERSION_302"
    assert calls == ["127.0.0.1"]
    with pytest.raises(ValueError, match="no fallback"):
        registry.get(uuid4())


def test_cancel_in_flight_and_deadline(tmp_path):
    p = profile()
    async def exercise():
        entered = asyncio.Event()
        ended = asyncio.Event()
        async def slow(req):
            entered.set()
            try:
                await asyncio.sleep(100)
            finally:
                ended.set()
            return httpx.Response(200, json={})
        runner = DirectRunner(OllamaBackend(p, cloud_disabled=True,
                              transport=httpx.MockTransport(slow)), operations())
        cancel = asyncio.Event()
        c = claim(tmp_path, p)
        job = asyncio.create_task(runner.run(c, cancel))
        await asyncio.wait_for(entered.wait(), 1)
        cancel.set()
        result = await asyncio.wait_for(job, 1)
        assert result.status == "cancelled" and ended.is_set()
        assert not result.artifacts
        c = claim(tmp_path, p)
        c = Claim(c.spec, c.attempt_id, c.directory, time.time() + 0.02)
        result = await asyncio.wait_for(runner.run(c), 1)
        assert result.failure_code == "DEADLINE_EXCEEDED"
    asyncio.run(exercise())


def test_mock_runner_scheduler(tmp_path):
    p = ExecutionProfile(profile_id=uuid4(), engine="deterministic", engine_version="1",
                         backend="none", auth="none", billing="none", network="offline", tier="T0")
    ops = operations()
    runner = MockRunner(p, ops, {"extract": b'{"value":5,"evidence":"5 V"}'})
    scheduler = Scheduler(tmp_path / "db.sqlite3", tmp_path / "work", validators=ops.validators())
    t = spec(p)
    scheduler.enqueue(t)
    result = asyncio.run(runner.run(scheduler.claim()))
    assert result.status == "proposed"
    assert scheduler.complete(result) == "succeeded"


@pytest.mark.parametrize("path,status,code", [
    ("/api/version", 503, "OLLAMA_HTTP_ERROR_VERSION_503"),
    ("/api/tags", 404, "OLLAMA_HTTP_ERROR_TAGS_404"),
    ("/api/show", 400, "OLLAMA_HTTP_ERROR_SHOW_400"),
    ("/api/chat", 500, "OLLAMA_HTTP_ERROR_CHAT_500"),
])
def test_http_error_safe_diagnostics(tmp_path, path, status, code):
    p = profile()
    server = Server()
    calls = []

    def handle(req):
        calls.append(req.url.path)
        if req.url.path == path:
            return httpx.Response(status, json={"error": "PRIVATE_RESPONSE_BODY"})
        return server.handle(req)

    runner = DirectRunner(OllamaBackend(p, cloud_disabled=True,
                          transport=httpx.MockTransport(handle)), operations())
    result = asyncio.run(runner.run(claim(tmp_path, p)))
    assert result.status == "failed" and result.failure_code == code
    assert calls[-1] == path
    assert calls.count(path) == 1
    assert b"PRIVATE_RESPONSE_BODY" not in result.canonical_bytes()
    assert result.provenance.usage.input_tokens is None


def test_direct_generation_diagnostics_preserve_truncation_counts(tmp_path):
    p = profile()
    events = []
    server = Server(response(done_reason="length", eval_count=256,
        message={"role":"assistant","content":"PRIVATE_OUTPUT","thinking":"PRIVATE_REASONING"}))
    backend = OllamaBackend(p,cloud_disabled=True,diagnostic=events.append,
                           transport=httpx.MockTransport(server.handle))
    result = asyncio.run(DirectRunner(backend,operations()).run(claim(tmp_path,p)))
    assert result.failure_code == "INCOMPLETE_GENERATION"
    assert not result.artifacts
    assert events == [{"component":"direct_generation","done":True,"done_reason":"length",
                       "requested_output_limit":256,"requested_thinking":"off","input_tokens":60,"output_tokens":256,
                       "content_chars":14,"thinking_chars":17}]
    assert "PRIVATE" not in json.dumps(events)


def test_direct_http_error_diagnostic_is_sanitized(tmp_path):
    p = profile()
    events = []
    server = Server()
    def handle(req):
        if req.url.path == "/api/chat":
            return httpx.Response(500,json={"error":"CUDA out of memory: PRIVATE_PATH"})
        return server.handle(req)
    backend = OllamaBackend(p,cloud_disabled=True,diagnostic=events.append,
                           transport=httpx.MockTransport(handle))
    result = asyncio.run(DirectRunner(backend,operations()).run(claim(tmp_path,p)))
    assert result.failure_code == "OLLAMA_HTTP_ERROR_CHAT_500"
    assert events == [{"component":"direct_ollama","endpoint":"CHAT","http_status":500,
                       "error_category":"memory"}]
    assert "PRIVATE" not in json.dumps(events)


@pytest.mark.parametrize("mode,expected", [("off", False), ("on", True), ("default", None)])
def test_explicit_thinking_modes_keep_json_and_token_cap(tmp_path, mode, expected):
    p = profile()
    server = Server()
    events = []
    def handle(req):
        if req.url.path != "/api/chat":
            return server.handle(req)
        body = json.loads(req.content)
        if expected is None:
            assert "think" not in body
        else:
            assert body["think"] is expected
        assert body["options"]["num_predict"] == 256
        assert body["options"]["num_ctx"] == 8192
        assert body["format"]["additionalProperties"] is False
        return httpx.Response(200, json=response())
    backend = OllamaBackend(p, cloud_disabled=True, thinking=mode, diagnostic=events.append,
                            transport=httpx.MockTransport(handle))
    result = asyncio.run(DirectRunner(backend, operations()).run(claim(tmp_path, p)))
    assert result.status == "proposed"
    assert result.provenance.usage.output_tokens == 12
    assert events[0]["requested_thinking"] == mode
    assert b"PRIVATE_REASONING" not in result.canonical_bytes()
    assert "PRIVATE_REASONING" not in json.dumps(events)
