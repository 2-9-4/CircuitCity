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


@pytest.mark.parametrize("failure_code", ["OLLAMA_HTTP_ERROR_CHAT_500", "OLLAMA_UPSTREAM_HTTP_ERROR"])
def test_eval_cli_fail_fast_and_explicit_retry(tmp_path, monkeypatch, capsys, failure_code):
    import importlib.util
    import json
    from pathlib import Path
    import sys

    from circuitcity.contracts.tasks import Usage
    from circuitcity.providers.base import BackendError, ChatResponse

    script = Path(__file__).resolve().parents[1] / "benchmarks/run_datasheet_eval.py"
    spec = importlib.util.spec_from_file_location("eval_cli_fixture", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = [(CASE, "Example", make_excerpt(CASE, TEXT)),
             (replace(CASE, id="second", question="Other supply max"), "Example",
              make_excerpt(CASE, TEXT))]
    monkeypatch.setattr(module, "load_cases", lambda _: cases)
    (tmp_path / "manifest.json").write_text(json.dumps({"documents": [{"id": "test", "mpn": "ABC"}]}))
    monkeypatch.setattr(module, "ROOT", tmp_path)
    calls = []
    thinking_modes = []
    fail = [True]

    class Backend:
        def __init__(self, profile, **kwargs):
            self.profile = profile
            thinking_modes.append(kwargs["thinking"])

        async def chat(self, request):
            calls.append(request)
            assert "[2] supply max 5 V" in request.user
            assert "Question:" in request.user
            assert 'Document part: "ABC"' in request.user
            if fail[0]:
                raise BackendError(failure_code)
            return ChatResponse(json.dumps({"value": "5 V", "conditions": "25 C",
                                            "first_line": 2, "last_line": 2}),
                                Usage(input_tokens=100, output_tokens=20,
                                      tool_calls=0, cost_usd_micros=0))

    monkeypatch.setattr(module, "OllamaBackend", Backend)
    args = [str(script), "--work", str(tmp_path), "--model", "test:1b",
            "--digest", "a"*64, "--version", "1", "--confirm-cloud-disabled"]
    monkeypatch.setattr(sys, "argv", args)
    assert module.main() == 1
    assert len(calls) == 1
    assert failure_code in capsys.readouterr().out
    report = next(tmp_path.glob("*/report.json"))
    summary = json.loads(report.read_text())["summary"]
    assert summary["valid_proposals"] == 0
    assert summary["proposal_accuracy"] is None
    assert summary["failure_codes"] == {failure_code: 1}
    assert summary["complete"] is False

    fail[0] = False
    monkeypatch.setattr(sys, "argv", args + ["--retry-no-proposal", "--max-new-cases", "1"])
    assert module.main() == 1
    assert len(calls) == 2
    assert json.loads(report.read_text())["summary"]["new_attempts"] == 1
    monkeypatch.setattr(sys, "argv", args)
    assert module.main() == 0
    assert len(calls) == 3
    assert len(list(report.parent.glob("history/*.json"))) == 1
    summary = json.loads(report.read_text())["summary"]
    assert summary["complete"] and summary["correct"] == 2
    monkeypatch.setattr(sys, "argv", args)
    assert module.main() == 0
    assert len(calls) == 3

    # A retried report is independently scoreable but cannot be promoted.
    compare_script = script.with_name("compare_routes.py")
    compare_spec = importlib.util.spec_from_file_location("route_compare_fixture", compare_script)
    compare = importlib.util.module_from_spec(compare_spec)
    compare_spec.loader.exec_module(compare)
    monkeypatch.setattr(compare,"load_cases",lambda _:cases)
    from circuitcity.contracts.routing import RoutePolicy, BenchmarkEvidence, Qualification, ExecutionRecipe
    policy = RoutePolicy(min_cases=2)
    assessment = compare.assess(report,policy,corpus=tmp_path)
    assert assessment["correct"]==2 and assessment["complete"]
    assert assessment["thinking_mode"] == "off"
    assert assessment["implementation_current"]
    assert not assessment["meets_screen_thresholds"] and not assessment["approved_for_routing"]
    evidence = BenchmarkEvidence.model_validate(assessment["evidence"])
    recipe = ExecutionRecipe.model_validate(assessment["recipe"])
    assert not evidence.first_attempt_only
    assert not policy.qualifies(recipe,Qualification(evidence=evidence,reviewer_id="test",rationale="test"))
    assert assessment["failures"] == []
    # The comparison reconstructs diagnostic evidence for strict mismatches;
    # it must not downgrade them or trust the report's stored reason labels.
    original = report.read_text()
    altered = json.loads(original)
    row = altered["cases"][0]
    row["decision"]["conditions"] = "85 C"
    row["proposal"]["conditions"] = "85 C"
    row["correct"] = False
    row["reasons"] = ["fabricated_reason"]
    report.write_text(json.dumps(altered))
    diagnosed = compare.assess(report,policy,corpus=tmp_path)
    assert diagnosed["incorrect_accepted"] == 1
    assert diagnosed["condition_only_mismatches"] == 1
    assert diagnosed["failure_reasons"] == {"wrong_conditions":1}
    failed = diagnosed["failures"][0]
    assert failed["expected_conditions"] == ["25 C"]
    assert failed["proposal"]["conditions"] == "85 C"
    assert failed["incorrectly_accepted"]
    report.write_text(original)
    # Independently recompute correctness rather than trusting a report summary.
    bad = json.loads(report.read_text())
    bad["cases"][0]["correct"] = False
    report.write_text(json.dumps(bad))
    with pytest.raises(ValueError,match="independent scoring"):
        compare.assess(report,policy,corpus=tmp_path)
    # Reject invalid budgets before reaching the backend, and make think-on a
    # separate benchmark identity rather than reusing think-off cached trials.
    monkeypatch.setattr(sys, "argv", args + ["--output-tokens", "8192"])
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2
    assert len(calls) == 3
    monkeypatch.setattr(sys, "argv", args + ["--think", "on", "--output-tokens", "2048",
                                            "--max-new-cases", "1"])
    assert module.main() == 1
    assert len(calls) == 4 and thinking_modes[-1] == "on"
    configs = [json.loads(path.read_text()) for path in tmp_path.glob("*/config.json")]
    assert len(configs) == 2
    assert len({c["profile"]["profile_id"] for c in configs}) == 2
    assert {c["routing_contract"]["runtime"]["thinking"] for c in configs} == {"on", "off"}


def test_line_addressing_does_not_make_wrong_claims_correct():
    from circuitcity.parts.extraction import LineProposal, resolve_lines

    decision = LineProposal(value="5 V", conditions="25 C",
                            first_line=2, last_line=2)
    fact = resolve_lines(decision, TEXT, 1)
    assert score(CASE, TEXT, fact, accepted=True, source_locator=fact.locator).correct
    unrelated = resolve_lines(decision.model_copy(update={"first_line": 4, "last_line": 4}),
                              TEXT, 1)
    judged = score(CASE, TEXT, unrelated, accepted=True, source_locator=unrelated.locator)
    assert judged.false_acceptance and "unsupported_quote" in judged.reasons
    incorrect = resolve_lines(decision.model_copy(update={"value": "8 V"}), TEXT, 1)
    judged = score(CASE, TEXT, incorrect, accepted=True, source_locator=incorrect.locator)
    assert judged.false_acceptance and "wrong_value_or_unit" in judged.reasons
    negative = replace(CASE, values=(), evidence=(), conditions=(), locators=())
    assert score(negative, TEXT, fact, accepted=True,
                 source_locator=fact.locator).false_acceptance
