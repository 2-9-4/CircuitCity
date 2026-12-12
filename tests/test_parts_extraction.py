import asyncio
from uuid import uuid4

import pytest

from circuitcity.agents.runner import MockRunner, Operations
from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.contracts.tasks import Budget
from circuitcity.parts.evidence import EvidenceCache, PartIdentity, Source
from circuitcity.parts.extraction import CHECK, OP, check_extraction, prepare_extraction, register_extraction, store_proposal
from circuitcity.workflow.scheduler import Scheduler


@pytest.mark.parametrize("quote,valid", [("Vmax 12 V at 25 C", True), ("invented 12 V", False)])
def test_extraction_scheduler_resume(tmp_path, quote, valid):
    import json
    text = "Ordering ABC123\nTable 4: Vmax 12 V at 25 C"
    part = PartIdentity("Example", "ABC123")
    cache = EvidenceCache(tmp_path, extractor=lambda _: [text])
    sid = cache.upload(part, Source("Example", "https://example.com/ds.pdf", "datasheet"),
                       b"%PDF-1.4 fixture")
    cache.verify_applicability(part, sid, page=1, quote="Ordering ABC123", reviewer="human",
                               rationale="exact ordering")
    ops = Operations()
    register_extraction(ops)
    scheduler = Scheduler(tmp_path / "state.db", tmp_path / "attempts",
                          validators=ops.validators(),
                          checkers={(CHECK.check_id, CHECK.implementation_version): check_extraction})
    profile = ExecutionProfile(profile_id=uuid4(), engine="deterministic", engine_version="1",
                               backend="none", auth="none", billing="none", network="offline",
                               tier="T0")
    budget = Budget(wall_seconds=10, tool_calls=0)
    project = uuid4()
    kwargs = dict(project_id=project, part=part, source_id=sid, page=1, name="vmax",
                  excerpt=text, profile=profile, budget=budget)
    task = prepare_extraction(cache, scheduler, **kwargs)
    assert prepare_extraction(cache, scheduler, **kwargs) == task
    scheduler.enqueue(task)
    runner = MockRunner(profile, ops, {OP.operation: json.dumps(dict(
        found=True, value="12 V", quote=quote, locator="Table 4", conditions="25 C")).encode()})
    result = asyncio.run(runner.run(scheduler.claim()))
    status = scheduler.complete(result)
    if not valid:
        assert status != "succeeded"
        with pytest.raises(ValueError):
            store_proposal(cache, scheduler, task, result)
        assert not cache.facts(part)
    else:
        assert status == "succeeded"
        fact = store_proposal(cache, scheduler, task, result)
        assert fact == store_proposal(cache, scheduler, task, result)
        assert len(cache.facts(part)) == 1
        assert cache.eligibility(part, ("vmax",)).status == "BLOCKED_MISSING_EVIDENCE"
        cache.verify_fact(fact, "human")
        assert cache.eligibility(part, ("vmax",)).status == "eligible"
    scheduler.enqueue(task)
    assert scheduler.claim() is None


def test_extraction_schema_has_bounded_grammar_and_local_validation():
    from pydantic import ValidationError
    from circuitcity.parts.extraction import FactProposal

    schema = OP.model.model_json_schema()
    assert OP.version == "2" and OP.schema_version == 2
    assert max(prop.get("maxLength", 0) for prop in schema["properties"].values()) <= 1024
    with pytest.raises(ValidationError):
        FactProposal(found=True, value="5 V", quote="x"*1025,
                     locator="Table 1", conditions="25 C")
