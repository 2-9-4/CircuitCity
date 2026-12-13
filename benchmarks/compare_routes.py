#!/usr/bin/env python3
"""Compare independently scored, revision-pinned direct/Pi benchmark reports.

No inference, downloads or automatic qualification. Output is reviewable evidence.
"""
import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
from statistics import median

from circuitcity.contracts.base import load_record, sha256
from circuitcity.contracts.routing import (BenchmarkEvidence, ExecutionRecipe, Qualification,
                                           RoutePolicy, Trial)
from circuitcity.contracts.tasks import Usage
from circuitcity.parts.evaluation import load_cases, score
from circuitcity.parts.extraction import LineProposal, OP, resolve_lines

ROOT = Path(__file__).resolve().parents[1] / "tests/fixtures/datasheets"


def stable(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()


def assess(path, policy, *, corpus=ROOT):
    if path.is_dir():
        path = path / "report.json"
    raw = path.read_bytes()
    report = json.loads(raw)
    config = json.loads((path.parent / "config.json").read_bytes())
    run_id = sha256(stable(config))
    if report["summary"]["run_id"] != run_id or path.parent.name != run_id:
        raise ValueError("Report/config identity mismatch")
    if "routing_recipe" not in config:
        raise ValueError("Legacy exploratory report: re-run with exact routing recipe metadata")
    recipe = load_record(ExecutionRecipe,stable(config["routing_recipe"]))
    if recipe.contract_digest != sha256(stable(config["routing_contract"])):
        raise ValueError("Recipe implementation fingerprint mismatch")
    if (recipe.profile.model_dump(mode="json") != config["profile"]
            or recipe.budget.model_dump(mode="json") != config["budget"]):
        raise ValueError("Recipe profile/budget differs from measured configuration")
    cases = load_cases(corpus)
    docs = {e["id"]:e["mpn"] for e in json.loads((corpus/"manifest.json").read_bytes())["documents"]}
    expected = [{**asdict(case),"excerpt_sha256":sha256(excerpt.encode()),
                 "document_part":docs[case.document]} for case,_,excerpt in cases]
    if stable(expected) != stable(config["cases"]):
        raise ValueError("Pinned evaluation case or source changed")
    known = {case.id:(case,excerpt) for case,_,excerpt in cases}
    trials = []
    failures = []
    for row in report["cases"]:
        case,excerpt = known[row["id"]]
        if row["expected_found"] != case.expected_found:
            raise ValueError("Report label differs from pinned ground truth")
        proposal = None
        invalid_lines = False
        if row.get("decision") is not None:
            try:
                decision = LineProposal.model_validate_json(OP.validate(stable(row["decision"])),strict=True)
                proposal = resolve_lines(decision,excerpt,case.page)
            except ValueError:
                invalid_lines = True
        if row.get("proposal") != (proposal.model_dump(mode="json") if proposal else None):
            raise ValueError("Report proposal differs from reconstructed source lines")
        judged = score(case,excerpt,proposal,accepted=row["status"]=="succeeded",
                       source_locator=proposal.locator if proposal and proposal.found else None)
        correct = judged.correct and not invalid_lines
        if type(row["correct"]) is not bool or row["correct"] != correct:
            raise ValueError("Report correctness differs from independent scoring")
        usage = load_record(Usage,stable(row["usage"])) if row.get("usage") is not None else None
        # Interrupted/nonterminal records are not complete trials.
        if row["status"] in ("running","queued"):
            continue
        trials.append(Trial(case_id=case.id,correct=correct,status=row["status"],
            usage=usage,phase=row.get("phase","unknown"),expected_found=case.expected_found))
        if not correct:
            reasons = ("invalid_source_lines",) if invalid_lines else judged.reasons
            failures.append({"case_id":case.id,"status":row["status"],
                "question":case.question,"expected_found":case.expected_found,
                "expected_values":list(case.values),"expected_conditions":list(case.conditions),
                "expected_evidence":list(case.evidence),"decision":row.get("decision"),
                "proposal":proposal.model_dump(mode="json") if proposal else None,
                "reasons":list(reasons),"incorrectly_accepted":row["status"]=="succeeded",
                "failure_code":row.get("failure_code")})
    # Explicit retries keep history but are not a first-attempt qualification sample.
    retried = bool(report["summary"].get("contains_explicit_retries")
                   or any((path.parent/"history").glob("*.json")))
    root = Path(__file__).resolve().parents[1]
    fingerprints = config["routing_contract"]["implementation_sha256"]
    implementation_current = bool(fingerprints) and all(
        not Path(name).is_absolute() and ".." not in Path(name).parts
        and (root/name).is_file() and sha256((root/name).read_bytes()) == digest
        for name,digest in fingerprints.items())
    if recipe.profile.engine == "pi":
        runtime = config["routing_contract"]["runtime"]
        implementation_current = implementation_current and all(
            sha256((root/"pi-worker"/name).read_bytes()) == runtime[key]
            for name,key in (("worker.mjs","worker_sha256"),("package-lock.json","lock_sha256")))
    evidence = BenchmarkEvidence(recipe_digest=recipe.digest(),suite_digest=sha256(stable(expected)),
        report_digest=sha256(raw),purpose="task_family",expected_cases=tuple(known),trials=tuple(trials),
        first_attempt_only=not retried,implementation_current=implementation_current)
    # Evaluate thresholds without publishing a trusted reviewer approval.
    provisional = Qualification(evidence=evidence,reviewer_id="unreviewed-screen",
                                rationale="Threshold calculation only; not registered for routing")
    meets = policy.qualifies(recipe,provisional) and not retried
    total = evidence.total("elapsed_ms")
    phases = {}
    for phase in ("cold","warm","unknown"):
        group = [t for t in trials if t.phase == phase]
        times = [t.usage.elapsed_ms for t in group if t.usage and t.usage.elapsed_ms is not None]
        phases[phase] = {"cases":len(group),"correct":sum(t.correct for t in group),
                        "median_elapsed_ms":median(times) if times else None}
    return {"recipe":recipe.model_dump(mode="json"),"evidence":evidence.model_dump(mode="json"),
            "run_id":run_id,"measurement":config.get("measurement"),
            "thinking_mode":(config["routing_contract"].get("runtime") or {}).get("thinking")
                if recipe.profile.engine == "direct" else None,
            "complete":evidence.complete,"correct":evidence.correct,"cases":len(trials),
            "expected_cases":len(known),"incorrect_accepted":evidence.false_acceptances,
            "seconds_per_correct":total/1000/evidence.correct if total is not None and evidence.correct else None,
            "aggregate_input_tokens":evidence.total("input_tokens"),
            "aggregate_output_tokens":evidence.total("output_tokens"),
            "positive_correct":sum(t.correct for t in trials if t.expected_found is True),
            "positive_cases":sum(t.expected_found is True for t in trials),
            "negative_correct":sum(t.correct for t in trials if t.expected_found is False),
            "negative_cases":sum(t.expected_found is False for t in trials),
            "residency_phases":phases,"contains_explicit_retries":retried,"implementation_current":implementation_current,
            "failure_reasons":dict(Counter(reason for f in failures for reason in f["reasons"])),
            "condition_only_mismatches":sum(f["reasons"]==["wrong_conditions"] for f in failures),
            "failures":failures,
            "meets_screen_thresholds":meets,"approved_for_routing":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports",type=Path,nargs="+")
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--min-cases",type=int,default=10)
    parser.add_argument("--min-accuracy-bps",type=int,default=9000)
    args=parser.parse_args()
    policy=RoutePolicy(min_cases=args.min_cases,min_accuracy_bps=args.min_accuracy_bps)
    assessments=[assess(path,policy) for path in args.reports]
    suites={a["evidence"]["suite_digest"] for a in assessments}
    if len(suites)!=1:
        parser.error("Cannot compare different evaluation suites")
    hardware={json.dumps(a["measurement"],sort_keys=True) for a in assessments}
    if len(hardware)!=1:
        print("WARNING: measurement classes differ; latency comparison is exploratory")
    payload={"schema_version":1,"policy":policy.model_dump(mode="json"),
             "qualification":"screen_only_trusted_review_required","assessments":assessments}
    args.out.write_text(json.dumps(payload,indent=2)+"\n")
    for a in assessments:
        p=a["recipe"]["profile"]
        print(json.dumps({"engine":p["engine"],"model":p["model"],"thinking_mode":a["thinking_mode"],
            "correct":a["correct"],
            "cases":a["cases"],"incorrect_accepted":a["incorrect_accepted"],
            "seconds_per_correct":a["seconds_per_correct"],
            "complete":a["complete"],"meets_screen_thresholds":a["meets_screen_thresholds"],
            "approved_for_routing":False},indent=2))
    print(args.out)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
