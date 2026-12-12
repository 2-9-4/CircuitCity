from dataclasses import replace

import pytest

from circuitcity.parts.evaluation import Case, make_excerpt, score
from circuitcity.parts.extraction import FactProposal

CASE = Case("test", "test", "a"*64, 1, "ABC", "supply max", "supply max 5 V",
            1, 1, ("5 V",), ("supply max 5 V",), ("25 C",), ("Table 1",), "fixture")
TEXT = "Table 1\nsupply max 5 V\n25 C\nother 8 V"
PROPOSAL = FactProposal(found=True, value="5 V", quote="supply max 5 V",
                        conditions="25 C", locator="Table 1")


def test_excerpt_and_scores():
    excerpt = make_excerpt(CASE, TEXT)
    assert excerpt == "Table 1\nsupply max 5 V\n25 C\n"
    assert score(CASE, excerpt, PROPOSAL, accepted=True).correct
    wrong = PROPOSAL.model_copy(update={"value": "8 V"})
    scored = score(CASE, excerpt, wrong, accepted=True)
    assert scored.false_assertion and scored.false_acceptance and not scored.correct
    assert not score(CASE, excerpt, wrong, accepted=False).false_acceptance
    fabricated = PROPOSAL.model_copy(update={"quote": "made up"})
    assert not score(CASE, excerpt, fabricated, accepted=True).correct
    wrong_units = PROPOSAL.model_copy(update={"value": "5 mV"})
    assert score(CASE, excerpt, wrong_units, accepted=True).false_acceptance
    assert not score(CASE, excerpt, None, accepted=False).correct
    with pytest.raises(ValueError, match="one anchor"):
        make_excerpt(CASE, TEXT + "\nsupply max 5 V")


def test_abstention_and_conditions():
    negative = replace(CASE, values=(), evidence=(), conditions=(), locators=())
    abstain = FactProposal(found=False, value="", quote="", conditions="", locator="")
    assert score(negative, TEXT, abstain, accepted=True).correct
    assert score(negative, TEXT, PROPOSAL, accepted=True).false_acceptance
    assert not score(CASE, TEXT, abstain, accepted=True).correct
    wrong = PROPOSAL.model_copy(update={"conditions": "85 C"})
    assert score(CASE, TEXT, wrong, accepted=True).false_acceptance


def test_pinned_ground_truth():
    from pathlib import Path
    from circuitcity.parts.evaluation import load_cases
    root = Path(__file__).parent / "fixtures/datasheets"
    cases = load_cases(root)
    assert len(cases) >= 15
    assert sum(not case.expected_found for case, _, _ in cases) >= 4
    assert {case.document for case, _, _ in cases} == {
        "rp2040", "rp2350", "pico2", "rp2040-hardware"}
    for case, _, excerpt in cases:
        assert excerpt and case.sha256 and case.review
