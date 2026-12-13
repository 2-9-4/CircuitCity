"""Revision-pinned, offline ground truth and conservative proposal scoring.

This is a benchmark, not an authority for approving production parts.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from circuitcity.parts.evidence import extract_pdf_text
from circuitcity.parts.extraction import FactProposal


def folded(text: str) -> str:
    # Preserve letter case (mA versus MA, kB versus kb), signs and punctuation.
    return " ".join(text.split())


@dataclass(frozen=True)
class Case:
    id: str
    document: str
    sha256: str
    page: int
    mpn: str
    question: str
    anchor: str
    before: int
    after: int
    values: tuple[str, ...]
    evidence: tuple[str, ...]
    conditions: tuple[str, ...]
    locators: tuple[str, ...]
    review: str

    @property
    def expected_found(self) -> bool:
        return bool(self.values)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Case":
        case = cls(**{**data, **{k: tuple(data[k]) for k in
                                ("values", "evidence", "conditions", "locators")}})
        if (not re.fullmatch(r'[a-z0-9-]+', case.id) or not case.anchor or not case.question or not case.review
                or not case.mpn or case.page < 1 or min(case.before, case.after) < 0
                or max(case.before, case.after) > 20):
            raise ValueError("Invalid case")
        if case.expected_found != bool(case.evidence and case.conditions and case.locators):
            raise ValueError("Positive cases require reviewed value, evidence, conditions and locator")
        if not case.expected_found and (case.evidence or case.conditions or case.locators):
            raise ValueError("Abstention must not encode a positive answer")
        if any(not v.strip() for values in (case.values, case.evidence, case.conditions,
                                           case.locators) for v in values):
            raise ValueError("Empty expected value")
        return case


def make_excerpt(case: Case, page_text: str) -> str:
    lines = page_text.splitlines(keepends=True)
    hits = [i for i, line in enumerate(lines) if folded(case.anchor) in folded(line)]
    if len(hits) != 1:
        raise ValueError(f"{case.id}: expected one anchor on pinned page, found {len(hits)}")
    index = hits[0]
    excerpt = "".join(lines[max(0, index-case.before):index+case.after+1])
    if len(excerpt.encode()) > 6000:
        raise ValueError(f"{case.id}: excerpt exceeds evaluation budget")
    if any(folded(needle) not in folded(excerpt) for needle in case.evidence):
        raise ValueError(f"{case.id}: expected supporting text absent")
    return excerpt


def load_cases(root: Path) -> list[tuple[Case, str, str]]:
    """Read and hash each committed PDF once; extract its pages once per process."""
    manifest = {e["id"]: e for e in json.loads((root / "manifest.json").read_text())["documents"]}
    pins = json.loads((root / "lock.json").read_text())["documents"]
    records = json.loads((root / "expected" / "cases.json").read_text())["cases"]
    pages_by_doc: dict[str, tuple[str, ...]] = {}
    loaded = []
    seen: set[str] = set()
    for record in records:
        case = Case.from_dict(record)
        if case.id in seen:
            raise ValueError("Duplicate case ID")
        seen.add(case.id)
        entry = manifest[case.document]
        pin = pins[case.document]
        if case.sha256 != pin["sha256"] or entry["distribution"] != "public":
            raise ValueError(f"{case.id}: ground truth must bind to an exact public pin")
        if case.document not in pages_by_doc:
            raw = (root / "pdfs" / entry["filename"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != case.sha256 or len(raw) != pin["size"]:
                raise ValueError("PDF does not match lock")
            pages_by_doc[case.document] = tuple(extract_pdf_text(raw))
            if len(pages_by_doc[case.document]) != pin["pages"]:
                raise ValueError("Page count differs from lock")
        pages = pages_by_doc[case.document]
        if case.page > len(pages):
            raise ValueError("Invalid physical page")
        loaded.append((case, entry["manufacturer"], make_excerpt(case, pages[case.page-1])))
    if not loaded:
        raise ValueError("Empty evaluation corpus")
    return loaded


@dataclass(frozen=True)
class Score:
    correct: bool
    false_assertion: bool
    false_acceptance: bool
    reasons: tuple[str, ...]


def score(case: Case, excerpt: str, proposal: FactProposal | None, *, accepted: bool,
          source_locator: str | None = None) -> Score:
    """A valid quotation is necessary, not sufficient to prove the asserted value."""
    if proposal is None:
        return Score(False, False, False, ("no_valid_proposal",))
    reasons: list[str] = []
    if accepted is False:
        reasons.append("scheduler_rejected")
    if proposal.found != case.expected_found:
        reasons.append("unexpected_assertion" if proposal.found else "missed_fact")
    elif proposal.found:
        if folded(proposal.value) not in {folded(v) for v in case.values}:
            reasons.append("wrong_value_or_unit")
        if proposal.quote not in excerpt or any(
                folded(v) not in folded(proposal.quote) for v in case.evidence):
            reasons.append("unsupported_quote")
        if folded(proposal.conditions).casefold() not in {folded(v).casefold() for v in case.conditions}:
            reasons.append("wrong_conditions")
        locators = (source_locator,) if source_locator is not None else case.locators
        if folded(proposal.locator).casefold() not in {folded(v).casefold() for v in locators}:
            reasons.append("wrong_locator")
    wrong_assertion = proposal.found and any(r != "scheduler_rejected" for r in reasons)
    return Score(not reasons, wrong_assertion, wrong_assertion and accepted, tuple(reasons))
