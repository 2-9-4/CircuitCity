"""Host routing and scheduler integration; model transport is mocked, not qualified."""
import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from circuitcity.agents.routing import Registration, Router, RoutingError
from circuitcity.agents.runner import DirectRunner, MockRunner, Operation, Operations
from circuitcity.agents.sessions import SessionStore
from circuitcity.contracts.approval import CheckResult
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import Capabilities, ExecutionProfile
from circuitcity.contracts.routing import (BenchmarkEvidence, ExecutionRecipe, Qualification,
                                           RoutePolicy, TaskFamily, Trial)
from circuitcity.contracts.sessions import SessionScope
from circuitcity.contracts.tasks import (Budget, CheckSpec, Finding, Proposal, Provenance,
                                         RetryPolicy, TaskResult, TaskSpec, ToolGrant, Usage)
from circuitcity.providers.base import BackendError, ChatResponse
from circuitcity.tools.fixtures import Patch, ReadRequest, fixture_registry, validate_patch
from circuitcity.tools.registry import Broker
from circuitcity.workflow.scheduler import Scheduler
from test_pi_runner import Harness as PiHarness

TOOLS = ("read_artifact_v1", "propose_patch_v1", "submit_result_v1")
DIRECT_BUDGET = Budget(wall_seconds=10, tool_calls=0, input_tokens=4096,
                       output_tokens=512, context_tokens=8192)
PI_BUDGET = Budget(wall_seconds=20, tool_calls=8, input_tokens=12000,
                   output_tokens=2048, context_tokens=8192)
POLICY = RoutePolicy(purpose="fixture", min_cases=2)


def profile(engine, tag="test:4b"):
    if engine == "deterministic":
        return ExecutionProfile(profile_id=uuid4(), engine=engine, engine_version="1",
            backend="none", auth="none", billing="none", network="offline", tier="T0")
    return ExecutionProfile(profile_id=uuid4(), engine=engine, engine_version="1",
        backend="ollama_local", backend_version="1", model=tag, model_revision="a"*64,
        auth="none", billing="local_compute", network="loopback",
        tier="T1" if engine == "direct" else "T2", capabilities=Capabilities(
            structured_output=engine == "direct", tool_calling=engine == "pi", context_tokens=8192))


def recipe(task, p, *, contract="b"*64, mode="ephemeral"):
    return ExecutionRecipe(family=TaskFamily.for_task(task), profile=p, contract_digest=contract,
        mode=mode, budget=(Budget(wall_seconds=1, tool_calls=0) if p.tier == "T0" else
                          DIRECT_BUDGET if p.tier == "T1" else PI_BUDGET),
        tools=TOOLS if p.engine == "pi" else (), read_paths=task.grant.read_files,
        write_paths=task.grant.scratch_write_files,
        capabilities=() if p.tier == "T0" else ("structured_output",) if p.tier == "T1" else ("tool_calling",))


def qualification(rec, elapsed=100, *, correct=True, status="succeeded", count=2,
                  purpose="fixture", missing=False):
    return Qualification(reviewer_id="fixture-reviewer", rationale="Independent synthetic checks",
        evidence=BenchmarkEvidence(recipe_digest=rec.digest(), suite_digest="c"*64,
            report_digest="d"*64, purpose=purpose, expected_cases=("a","b"),
            trials=tuple(Trial(case_id=case, correct=correct, status=status,
                usage=None if missing else Usage(input_tokens=100, output_tokens=10,
                    tool_calls=3 if rec.profile.engine == "pi" else 0, elapsed_ms=elapsed,
                    cost_usd_micros=0)) for case in ("a","b")[:count])))


class Backend:
    def __init__(self, p, content):
        self.profile = p
        self.content = content
        self.calls = 0

    async def chat(self, request):
        self.calls += 1
        if isinstance(self.content, Exception):
            raise self.content
        return ChatResponse(self.content, Usage(input_tokens=100, output_tokens=10,
            tool_calls=0, cost_usd_micros=0))


class BrokerFixture:
    """Use real task-scoped broker, not a fabricated submission/audit."""
    def __init__(self, p, scheduler):
        self.profile = p
        self.broker = Broker(scheduler, fixture_registry())
        self.calls = []

    async def run(self, claim, cancel=None):
        self.calls.append(claim)
        task = claim.spec
        assert set(task.grant.tools) == set(TOOLS)
        token = self.broker.open(claim.attempt_id)
        read = ReadRequest(path=task.grant.read_files[0], ref=task.inputs.artifacts[0])
        assert self.broker.call(token, TOOLS[0], read.model_dump(mode="json"))["ok"]
        staged = self.broker.call(token, TOOLS[1], {"path":task.grant.scratch_write_files[0],
            "patch":Patch(target=read,replacement_text="updated").model_dump(mode="json")})
        assert staged["ok"]
        artifact = Artifact.model_validate(staged["result"]["artifact"])
        proposal = Proposal(payload=artifact.ref, schema_name=task.payload_schema,
            payload_schema_version=task.payload_schema_version, format="native_patch")
        assert self.broker.call(token, TOOLS[2], {"proposal":proposal.model_dump(mode="json")})["ok"]
        self.broker.revoke(claim.attempt_id)
        now = datetime.now(timezone.utc)
        return TaskResult(result_id=uuid4(),task_id=task.task_id,task_digest=task.digest(),
            provenance=Provenance(profile=self.profile,attempt_id=claim.attempt_id,
                started_at=now,finished_at=now,tool_calls=self.broker.provenance(claim.attempt_id),
                usage=Usage(input_tokens=100,output_tokens=10,tool_calls=3,elapsed_ms=1,cost_usd_micros=0)),
            status="proposed",summary="Fixture",proposal=proposal,artifacts=(artifact,))


class Harness:
    def __init__(self, root):
        self.root = root
        self.project = uuid4()
        self.ref = ArtifactRef(artifact_id=uuid4(),sha256=sha256(b"original"))
        self.source = Artifact(ref=self.ref,kind="other",media_type="text/plain",
            size_bytes=8,path="native/source.txt")
        self.ops = Operations()
        self.ops.register(Operation("fixture","1","fixture_patch",1,"Fixture patch",Patch,"scratch/patch.json"))
        self.scheduler = self.reopen()
        self.scheduler.publish(self.source,b"original")

    def reopen(self):
        def check(spec,result,data,candidate):
            patch = Patch.model_validate_json(data[result.proposal.payload.artifact_id])
            good = patch.target.ref == spec.inputs.artifacts[0] and patch.replacement_text == "updated"
            return CheckResult(check_id="fixture",implementation_version="1",inputs=candidate,
                status="passed" if good else "violations",findings=() if good else (
                    Finding(finding_id=uuid4(),code="LOW_CONFIDENCE",severity="error",
                        message="Fixture independently rejected",blocking=True),))
        return Scheduler(self.root/"state.db",self.root/"attempts",
            validators={("fixture_patch",1):validate_patch},checkers={("fixture","1"):check})

    def task(self, *, tier="T1", risk="low", attempts=2, repairs=1, tools=TOOLS):
        tid=uuid4()
        return TaskSpec(task_id=tid,project_id=self.project,stage="fixture",operation="fixture",
            operation_version="1",inputs=ArtifactSet(artifacts=(self.ref,)),
            grant=ToolGrant(task_id=tid,tools=tools,read_files=("native/source.txt",),
                scratch_write_files=("scratch/patch.json",),network="offline" if tier=="T0" else "loopback"),
            preferred_tier=tier,risk=risk,budget=Budget(wall_seconds=40,tool_calls=8,
                input_tokens=20000,output_tokens=4096,context_tokens=8192),
            retry=RetryPolicy(max_attempts=attempts,repair_attempts=min(repairs,attempts-1)),
            checks=(CheckSpec(check_id="fixture",implementation_version="1"),),
            payload_schema="fixture_patch",payload_schema_version=1)

    def payload(self, text="updated"):
        return Patch(target=ReadRequest(path="native/source.txt",ref=self.ref),
                     replacement_text=text).model_dump_json()

    def direct(self,task, *, elapsed=100, content=None, qualified=True):
        p=profile("direct")
        rec=recipe(task,p)
        backend=Backend(p,self.payload() if content is None else content)
        return Registration(rec,DirectRunner(backend,self.ops),qualification(rec,elapsed) if qualified else None),backend

    def pi(self,task):
        p=profile("pi")
        rec=recipe(task,p)
        runner=BrokerFixture(p,self.scheduler)
        return Registration(rec,runner,qualification(rec,300)),runner


def test_t0_never_calls_model_and_cache(tmp_path):
    h=Harness(tmp_path)
    task=h.task(tier="T0")
    p=profile("deterministic")
    rec=recipe(task,p)
    direct,backend=h.direct(task)
    r=Router(h.scheduler,[Registration(rec,MockRunner(p,h.ops,{"fixture":h.payload().encode()})),direct])
    plan=r.plan(task,POLICY)
    assert [x.recipe.profile.tier for x in plan.choices]==["T0"]
    out=asyncio.run(r.execute(plan))
    assert out.status=="succeeded" and backend.calls==0
    assert asyncio.run(r.execute(plan)).cache_hit
    other=h.task(tier="T0")
    another=r.plan(other,POLICY)
    assert another.cache_key()==plan.cache_key()
    assert r.cached(another)==out.result
    assert r.cached(another).task_id!=other.task_id
    new=ArtifactRef(artifact_id=h.ref.artifact_id,sha256=sha256(b"changed"))
    h.scheduler.publish(h.source.model_copy(update={"ref":new,"size_bytes":7}),b"changed",expected=h.ref)
    assert r.cached(another) is None


def test_direct_preferred_and_complex_uses_pi(tmp_path):
    h=Harness(tmp_path)
    task=h.task()
    slow,s=h.direct(task,elapsed=500)
    fast,f=h.direct(task,elapsed=50)
    pi,p=h.pi(task)
    router=Router(h.scheduler,[slow,pi,fast])
    plan=router.plan(task,POLICY)
    assert [c.recipe.profile for c in plan.choices]==[fast.recipe.profile,slow.recipe.profile]
    assert asyncio.run(router.execute(plan)).status=="succeeded"
    assert (s.calls,f.calls,len(p.calls))==(0,1,0)
    complex_task=h.task(tier="T2")
    plan=router.plan(complex_task,POLICY)
    assert [c.recipe.profile.engine for c in plan.choices]==["pi"]
    assert asyncio.run(router.execute(plan)).status=="succeeded" and len(p.calls)==1


@pytest.mark.parametrize("bad",["{", "wrong", "infrastructure"])
def test_bounded_escalation_and_reopen(tmp_path,bad):
    h=Harness(tmp_path)
    task=h.task()
    content=h.payload("incorrect") if bad=="wrong" else BackendError("OLLAMA_UNAVAILABLE") if bad=="infrastructure" else "{"
    direct,d=h.direct(task,content=content)
    pi,p=h.pi(task)
    router=Router(h.scheduler,[direct,pi])
    plan=router.plan(task,POLICY)
    assert len(plan.choices)==2
    router.register(plan)
    assert h.scheduler.claim() is None
    assert h.scheduler.claim(task_id=task.task_id) is None
    claim=h.scheduler.claim(task_id=task.task_id,route_digest=plan.digest())
    result=asyncio.run(direct.runner.run(claim))
    assert h.scheduler.complete(result)=="failed"
    reopened=Router(h.reopen(),[direct,pi])
    out=asyncio.run(reopened.execute(reopened.load(task.task_id)))
    if bad=="infrastructure":
        assert out.status=="failed" and not p.calls
    else:
        assert out.status=="succeeded" and out.result.provenance.escalation_reason
        assert p.calls[0].attempt_id!=claim.attempt_id
        assert p.calls[0].spec.inputs==claim.spec.inputs
        assert p.calls[0].spec.checks==claim.spec.checks
        assert asyncio.run(reopened.execute(plan)).cache_hit
        assert len(p.calls)==1
    assert d.calls==1
    with pytest.raises(ValueError,match="eligible|new logical task"):
        reopened.scheduler.revise(task)


def test_hard_gates_and_override(tmp_path):
    h=Harness(tmp_path)
    task=h.task()
    fast,_=h.direct(task)
    pi,_=h.pi(task)
    rec=fast.recipe
    for q in (None,qualification(rec,count=1),qualification(rec,correct=False),
              qualification(rec,missing=True),qualification(rec,purpose="task_family"),
              qualification(rec.model_copy(update={"contract_digest":"e"*64}))):
        r=Router(h.scheduler,[Registration(rec,fast.runner,q)])
        with pytest.raises(RoutingError,match="NO_QUALIFIED"):
            r.plan(task,POLICY)
    r=Router(h.scheduler,[fast,pi])
    assert len(r.plan(task,POLICY,override=pi.recipe.profile.profile_id).choices)==1
    with pytest.raises(RoutingError,match="NO_QUALIFIED"):
        r.plan(task,POLICY,override=uuid4())
    with pytest.raises(RoutingError,match="NO_QUALIFIED"):
        r.plan(task,POLICY,mode="resumed")
    with pytest.raises(RoutingError,match="NO_QUALIFIED"):
        r.plan(task.model_copy(update={"grant":task.grant.model_copy(update={"network":"offline"})}),POLICY)
    with pytest.raises(RoutingError,match="NO_QUALIFIED"):
        r.plan(h.task(tier="T2",tools=()),POLICY)
    with pytest.raises(RoutingError,match="NONLOCAL"):
        r.plan(task.model_copy(update={"allow_native_account":True}),POLICY)
    small=task.model_copy(update={"budget":DIRECT_BUDGET})
    assert len(r.plan(small,POLICY).choices)==1
    assert len(r.plan(task,POLICY.model_copy(update={"allow_tier_escalation":False})).choices)==1
    plan=r.plan(task,POLICY)
    forged=plan.model_copy(update={"choices":tuple(reversed(plan.choices))})
    with pytest.raises(RoutingError,match="PLAN_CHANGED"):
        r.register(forged)
    r.register(plan)
    with pytest.raises(ValueError,match="exact registered plan"):
        h.scheduler.claim(task_id=task.task_id,route_digest="f"*64)


def test_no_repair_if_not_authorized_and_human_gate(tmp_path):
    h=Harness(tmp_path)
    task=h.task(repairs=0)
    direct,_=h.direct(task,content=h.payload("incorrect"))
    pi,p=h.pi(task)
    router=Router(h.scheduler,[direct,pi])
    assert asyncio.run(router.execute(router.plan(task,POLICY))).status=="failed"
    assert not p.calls
    high=h.task(risk="high")
    direct,_=h.direct(high)
    pi,p=h.pi(high)
    router=Router(h.scheduler,[direct,pi])
    plan=router.plan(high,POLICY)
    assert asyncio.run(router.execute(plan)).status=="awaiting_human"
    assert router.cached(plan) is None and not p.calls


def test_resumed_recipe_requires_explicit_session_store(tmp_path,monkeypatch):
    h=PiHarness(tmp_path/"h",monkeypatch)
    # Existing harness preclaimed an ordinary task; use a new logical routed task.
    h.scheduler.cancel(h.claim.spec.task_id)
    tid=uuid4()
    task=h.spec.model_copy(update={"task_id":tid,"grant":h.spec.grant.model_copy(update={"task_id":tid})})
    rec=ExecutionRecipe(family=TaskFamily.for_task(task),profile=h.p,contract_digest="b"*64,
        mode="resumed",budget=task.budget,tools=task.grant.tools,read_paths=task.grant.read_files,
        write_paths=task.grant.scratch_write_files,capabilities=task.required_capabilities)
    router=Router(h.scheduler,[Registration(rec,h.runner,qualification(rec))])
    plan=router.plan(task,POLICY,mode="resumed")
    with pytest.raises(RoutingError,match="SESSION_STORE"):
        asyncio.run(router.execute(plan))
    store=SessionStore(tmp_path/"sessions")
    state=store.create(SessionScope.for_task(plan.choices[0].task,h.p,role="power",workstream="fixture"))
    result=asyncio.run(router.execute_session(plan,store,state.session_id,state.generation))
    assert result.status=="succeeded"
    assert store.inspect(state.session_id).turns==1
    assert router.cached(plan) is None
