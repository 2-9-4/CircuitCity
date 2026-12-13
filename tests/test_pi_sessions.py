"""Persistent Pi checkpoint lifecycle and real SDK resume fixture."""
import asyncio
from dataclasses import replace
import os
import time
from uuid import uuid4

import pytest

from circuitcity.agents.pi_runner import PiRunner
from circuitcity.agents.sessions import SessionError, SessionStore
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.sessions import DecisionMemory, DesignHandoff, SessionScope
from circuitcity.tools.registry import Broker, ToolError
from test_pi_runner import Harness


def scope(h):
    return SessionScope.for_task(h.spec, h.p, role="power", workstream="fixture")


def next_claim(h, *, revise=True):
    if revise:
        old = h.spec.inputs.artifacts[0]
        raw = b"revised"
        ref = ArtifactRef(artifact_id=old.artifact_id, sha256=sha256(raw))
        h.scheduler.publish(Artifact(ref=ref, kind="other", media_type="text/plain",
            size_bytes=len(raw), path="native/source.txt"), raw, expected=old)
    else:
        ref = h.spec.inputs.artifacts[0]
    tid = uuid4()
    h.spec = h.spec.model_copy(update={"task_id": tid,
        "inputs": ArtifactSet(artifacts=(ref,)),
        "grant": h.spec.grant.model_copy(update={"task_id": tid})})
    h.read = {"path":"native/source.txt","ref":ref.model_dump(mode="json")}
    h.scheduler.enqueue(h.spec)
    h.claim = h.scheduler.claim()
    assert h.claim is not None
    return h.claim


def runner(h, instruction):
    # Fresh Python adapter, same exact execution profile.
    return PiRunner(h.p, h.runner.config, h.broker, {("fixture","1"): instruction})


def run(store, state, h, instruction="success"):
    return asyncio.run(store.run(state.session_id, state.generation, runner(h, instruction), h.claim))


def test_resume_after_revision_and_restart(tmp_path, monkeypatch):
    h = Harness(tmp_path / "h", monkeypatch)
    store = SessionStore(tmp_path / "sessions")
    state = store.create(scope(h))
    tokens = []
    original = h.broker.open
    def opened(aid):
        token = original(aid)
        tokens.append(token)
        return token
    monkeypatch.setattr(h.broker, "open", opened)
    first = run(store, state, h, "remember-session-marker")
    assert first.status == "succeeded" and first.checkpoint_committed
    checkpoint = store.inspect(state.session_id)
    assert checkpoint.generation == checkpoint.turns == 1
    assert "remember-session-marker" in checkpoint.transcript
    with pytest.raises(ToolError, match="STALE_SESSION"):
        h.broker.list(tokens[0])
    assert all(token not in checkpoint.transcript for token in tokens)
    old_ref = h.spec.inputs.artifacts[0]
    next_claim(h)
    # New store and broker instances simulate a controller restart.
    h.broker = Broker(h.scheduler, h.broker.registry)
    original2 = h.broker.open
    def opened2(aid):
        token = original2(aid)
        tokens.append(token)
        with pytest.raises(ToolError, match="STALE_SESSION"):
            h.broker.list(tokens[0])
        denied = h.broker.call(token, "read_artifact_v1",
            {"path":"native/source.txt","ref":old_ref.model_dump(mode="json")})
        assert not denied["ok"]
        return token
    monkeypatch.setattr(h.broker, "open", opened2)
    store = SessionStore(tmp_path / "sessions")
    with pytest.raises(SessionError, match="GENERATION_STALE"):
        run(store, state, h)
    second = run(store, checkpoint, h)
    assert second.status == "succeeded", second
    final = store.inspect(state.session_id)
    assert final.turns == 2 and final.generation == 2
    assert final.last_inputs == h.spec.inputs
    assert final.transcript.startswith(checkpoint.transcript)
    assert len(set(tokens)) == 2
    assert all(t not in final.transcript for t in tokens)
    assert (store.root / str(state.session_id) / "state.json").stat().st_mode & 0o077 == 0


def test_rollback_cancel_and_token_leak(tmp_path, monkeypatch):
    h = Harness(tmp_path / "h", monkeypatch)
    store = SessionStore(tmp_path / "sessions")
    state = store.create(scope(h))
    assert run(store,state,h).checkpoint_committed
    accepted = store.inspect(state.session_id)
    for instruction in ("malformed", "missing", "leak"):
        next_claim(h, revise=False)
        failed = run(store, accepted,h,instruction)
        assert not failed.checkpoint_committed
        current = store.inspect(state.session_id)
        assert current.transcript == accepted.transcript
        assert current.turns == 1
        if instruction == "leak":
            assert failed.result.failure_code == "SESSION_CAPABILITY_IN_TRANSCRIPT"
        accepted = current
    next_claim(h, revise=False)
    async def cancelled():
        stop = asyncio.Event()
        job = asyncio.create_task(store.run(state.session_id, accepted.generation, runner(h,"slow"),h.claim,stop))
        await asyncio.sleep(.15)
        stop.set()
        return await job
    result = asyncio.run(cancelled())
    assert result.status == "cancelled"
    assert store.inspect(state.session_id).transcript == accepted.transcript


def test_scope_generation_lock_recovery_and_retention(tmp_path, monkeypatch):
    h = Harness(tmp_path / "h", monkeypatch)
    store = SessionStore(tmp_path / "sessions")
    state = store.create(scope(h), max_turns=1)
    with store._lock(state.session_id):
        with pytest.raises(SessionError, match="SESSION_BUSY"):
            SessionStore(store.root).inspect(state.session_id)
    wrong = state.scope.model_copy(update={"project_id":uuid4()})
    other = store.create(wrong)
    with pytest.raises(SessionError, match="SCOPE_CHANGED"):
        run(store,other,h)
    wrong = store.create(state.scope.model_copy(update={"profile_digest":"b"*64}))
    with pytest.raises(SessionError, match="SCOPE_CHANGED"):
        run(store,wrong,h)
    wrong = store.create(state.scope.model_copy(update={"tools":("read_artifact_v1",)}))
    with pytest.raises(SessionError, match="SCOPE_CHANGED"):
        run(store,wrong,h)
    stale = replace(h.claim, attempt_id=uuid4())
    with pytest.raises(SessionError, match="CLAIM_STALE"):
        asyncio.run(store.run(state.session_id,0,h.runner,stale))
    with store._lock(state.session_id) as folder:
        store._save(folder,state.model_copy(update={"pending_attempt":h.claim.attempt_id,
            "pending_deadline":time.time()+100}))
    with pytest.raises(SessionError, match="RECOVERY_REQUIRED"):
        run(store,state,h)
    with pytest.raises(SessionError, match="LEASE_ACTIVE"):
        store.recover(state.session_id,0,h.scheduler)
    with store._lock(state.session_id) as folder:
        store._save(folder,state.model_copy(update={"pending_attempt":uuid4(),
            "pending_deadline":time.time()-1}))
    recovered = store.recover(state.session_id,0,h.scheduler)
    assert recovered.generation == 1
    assert run(store,recovered,h).checkpoint_committed
    current = store.inspect(state.session_id)
    next_claim(h,revise=False)
    with pytest.raises(SessionError, match="ROTATION_REQUIRED"):
        run(store,current,h)
    reset = store.reset(state.session_id,current.generation)
    assert reset.transcript is None and reset.turns == 0
    archived = store.archive(state.session_id,reset.generation)
    with pytest.raises(SessionError, match="ARCHIVED"):
        run(store,archived,h)
    with store._lock(other.session_id) as folder:
        store._save(folder,other.model_copy(update={"expires_at":time.time()-1}))
    with pytest.raises(SessionError, match="EXPIRED"):
        run(store,other,h)
    (store.root / str(other.session_id) / "state.json").unlink()
    with pytest.raises(SessionError, match="LOST_OR_CORRUPT"):
        store.inspect(other.session_id)


def test_reviewed_memory_and_git_exclusion(tmp_path, monkeypatch):
    h = Harness(tmp_path / "h", monkeypatch)
    store = SessionStore(tmp_path / "sessions")
    state = store.create(scope(h))
    result = run(store,state,h).result
    state = store.inspect(state.session_id)
    memory = DecisionMemory(decision_id=uuid4(), decision="Use reviewed nominal voltage",
        rationale="Synthetic test", sources=h.spec.inputs, accepted_task=h.spec.task_id,
        accepted_result=result.result_id, accepted_artifact=result.proposal.payload)
    with pytest.raises(SessionError, match="EVIDENCE_DENIED"):
        store.remember(state.session_id,state.generation,memory.model_copy(
            update={"accepted_result":uuid4()}),h.scheduler)
    saved = store.remember(state.session_id,state.generation,memory,h.scheduler)
    reset = store.reset(state.session_id,saved.generation)
    assert reset.decisions == (memory,) and reset.transcript is None
    next_claim(h,revise=False)
    assert run(store,reset,h).checkpoint_committed
    final = store.inspect(state.session_id)
    assert "Use reviewed nominal voltage" in final.transcript
    next_claim(h)
    reset = store.reset(state.session_id,final.generation)
    assert run(store,reset,h).checkpoint_committed
    assert "Use reviewed nominal voltage" not in store.inspect(state.session_id).transcript
    git = tmp_path / "git"
    git.mkdir()
    (git / ".git").mkdir()
    with pytest.raises(SessionError, match="ROOT_IN_GIT"):
        SessionStore(git / "sessions")
    bad = tmp_path / "bad"
    bad.mkdir(mode=0o755)
    with pytest.raises(SessionError, match="PRIVATE_SESSION_ROOT"):
        SessionStore(bad)


def test_sdk_fixture_resume(tmp_path, monkeypatch):
    if os.environ.get("CC_PI_SDK_TEST") != "1":
        pytest.skip("Opt-in pinned Pi SDK fixture")
    h = Harness(tmp_path / "h",monkeypatch,sdk=True)
    store = SessionStore(tmp_path / "sessions")
    initial = store.create(scope(h))
    first = run(store,initial,h,"remember-session-marker")
    assert first.status == "succeeded", (first,h.events)
    state = store.inspect(initial.session_id)
    assert state.transcript and "remember-session-marker" in state.transcript
    next_claim(h)
    second = run(SessionStore(store.root),state,h,"second task")
    assert second.status == "succeeded", (second,h.events)
    final = store.inspect(initial.session_id)
    assert final.turns == 2
    assert len(h.requests) == 6


def test_explicit_handoff_fresh_scope_and_current_evidence(tmp_path, monkeypatch):
    h = Harness(tmp_path / "h", monkeypatch)
    store = SessionStore(tmp_path / "sessions")
    source = store.create(scope(h))
    result = run(store, source, h, "private-opaque-marker").result
    state = store.inspect(source.session_id)
    memory = DecisionMemory(decision_id=uuid4(), decision="Reviewed engineering choice",
        rationale="Synthetic fixture decision", sources=h.spec.inputs, accepted_task=h.spec.task_id,
        accepted_result=result.result_id, accepted_artifact=result.proposal.payload)
    saved = store.remember(source.session_id, state.generation, memory, h.scheduler)
    next_claim(h, revise=False)
    target = SessionScope.for_task(h.spec, h.p, role="review", workstream="fresh")
    request = DesignHandoff(source_session=source.session_id, source_generation=saved.generation,
        target_scope=target, decision_ids=(memory.decision_id,))
    with pytest.raises(SessionError, match="GENERATION_STALE"):
        store.handoff(request.model_copy(update={"source_generation":0}),h.runner,h.claim)
    with pytest.raises(SessionError, match="HANDOFF_PROJECT_DENIED"):
        store.handoff(request.model_copy(update={"target_scope":target.model_copy(
            update={"project_id":uuid4()})}),h.runner,h.claim)
    with pytest.raises(SessionError, match="HANDOFF_SCOPE_DENIED"):
        store.handoff(request.model_copy(update={"target_scope":target.model_copy(
            update={"profile_digest":"b"*64})}),h.runner,h.claim)
    with pytest.raises(SessionError, match="HANDOFF_EVIDENCE_DENIED"):
        store.handoff(request.model_copy(update={"decision_ids":(uuid4(),)}),h.runner,h.claim)
    fresh = store.handoff(request,h.runner,h.claim)
    assert fresh.session_id != source.session_id and fresh.generation == fresh.turns == 0
    assert fresh.transcript is None and fresh.last_accepted_result is None
    assert fresh.handoff == request and fresh.decisions == (memory,)
    assert run(store,fresh,h).checkpoint_committed
    final = store.inspect(fresh.session_id)
    assert "Reviewed engineering choice" in final.transcript
    assert "private-opaque-marker" not in final.transcript
    assert store.inspect(source.session_id) == saved
    next_claim(h)
    target = SessionScope.for_task(h.spec,h.p,role="review",workstream="fresh")
    with pytest.raises(SessionError, match="HANDOFF_EVIDENCE_DENIED"):
        store.handoff(request.model_copy(update={"target_scope":target}),h.runner,h.claim)
