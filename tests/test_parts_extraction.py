import asyncio
from uuid import uuid4

import pytest

from circuitcity.agents.runner import MockRunner, Operations
from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.contracts.tasks import Budget
from circuitcity.parts.evidence import EvidenceCache, PartIdentity, Source
from circuitcity.parts.extraction import CHECK, OP, check_extraction, prepare_extraction, register_extraction, store_proposal
from circuitcity.workflow.scheduler import Scheduler


@pytest.mark.parametrize("line,valid", [(2, True), (9, False)])
def test_extraction_scheduler_resume(tmp_path, line, valid):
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
        value="12 V", first_line=line, last_line=line, conditions="25 C")).encode()})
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
    from circuitcity.parts.extraction import LineProposal

    schema = OP.model.model_json_schema()
    assert OP.version == "5" and OP.schema_version == 4
    assert max(prop.get("maxLength", 0) for prop in schema["properties"].values()) <= 1024
    with pytest.raises(ValidationError):
        LineProposal(value="x"*513, first_line=1, last_line=1, conditions="25 C")


def test_line_evidence_preserves_exact_source_and_abstains():
    from circuitcity.parts.extraction import LineProposal, context_excerpt, line_records, resolve_lines
    text = "Table 4: Limits\n   Vmax    12 V\n   at 25 C\n"
    assert context_excerpt({"lines": line_records(text)}) == text
    decision = LineProposal(value="12 V", conditions="25 C",
                            first_line=1, last_line=3)
    fact = resolve_lines(decision, text, 7)
    assert fact.quote == text.strip()
    assert fact.locator == "PDF page 7; excerpt lines 1-3; source mentions Table 4"
    assert fact.quote in text
    for first, last in [(0, 2), (3, 2), (2, 4)]:
        with pytest.raises(ValueError, match="range"):
            resolve_lines(decision.model_copy(update={"first_line": first, "last_line": last}), text, 7)
    abstain = resolve_lines(LineProposal(value="", first_line=0, last_line=0, conditions=""), text, 7)
    assert not abstain.found and not abstain.value and not abstain.quote


def test_source_renderer_is_readable_and_preserves_line_numbers():
    import json
    from circuitcity.parts.extraction import line_records, render_source
    context = {"manufacturer": "Example", "mpn": "ABC", "document_part": "ABC", "name": "Maximum voltage?",
               "lines": line_records("Table 1\n   Vmax   12 V\n")}
    rendered = render_source([{"text": json.dumps(context)}])
    assert '[2]    Vmax   12 V' in rendered
    assert 'Question: "Maximum voltage?"' in rendered
    assert rendered.index("[2]") < rendered.index("Question:")
    with pytest.raises(ValueError):
        render_source([])


def test_v5_preserves_shared_rating_and_qualifier_contract():
    from circuitcity.parts.extraction import OP
    from circuitcity.parts.pi_extraction import INSTRUCTION
    assert INSTRUCTION.startswith(OP.instructions)
    assert "are NOT absolute maximum" in OP.instructions
    assert "even if the question already names them" in OP.instructions
    assert "Never extrapolate a stress rating" in OP.instructions
    assert OP.schema_version == 4  # instruction revision, not a wire/schema change
