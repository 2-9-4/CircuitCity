"""Bounded #5 structured extraction operation. Outputs are proposals, never approvals."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
import hashlib
import json
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from pydantic import BaseModel, ConfigDict, Field, model_validator

from circuitcity.agents.runner import Operation, Operations
from circuitcity.contracts.approval import CheckResult
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.contracts.tasks import Budget, CheckSpec, Finding, TaskSpec, ToolGrant, TaskResult
from circuitcity.parts.evidence import EvidenceCache, PartIdentity
from circuitcity.workflow.scheduler import Scheduler


class FactProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    found: bool
    value: str = Field(max_length=512)
    # Keep grammar repetition bounds below known llama.cpp limits; local validation
    # still enforces the exact cap independently of the provider.
    quote: str = Field(max_length=1024)
    locator: str = Field(max_length=256)
    conditions: str = Field(max_length=1024)

    @model_validator(mode="after")
    def consistent(self) -> "FactProposal":
        fields = (self.value, self.quote, self.locator, self.conditions)
        if self.found and not all(x.strip() for x in fields):
            raise ValueError("Found fact requires all evidence fields")
        if not self.found and any(fields):
            raise ValueError("Missing fact must have empty evidence fields")
        return self


OP = Operation("datasheet_fact", "2", "datasheet_fact", 2,
    "Extract only the requested fact for the exact part from the supplied single page excerpt. "
    "If absent or ambiguous, return found=false and empty strings. If present, return found=true "
    "with value including units, a short contiguous verbatim quote (at most 1024 characters), actual table/section locator, "
    "and explicit operating conditions (or 'not stated' if absent). Do not infer or invent.",
    FactProposal, "scratch/datasheet_fact.json")


def register_extraction(operations: Operations) -> None:
    operations.register(OP)


CHECK = CheckSpec(check_id="datasheet_verbatim", implementation_version="1")


def check_extraction(spec: TaskSpec, result: TaskResult, data: Mapping[UUID, bytes],
                     candidate: ArtifactSet) -> CheckResult:
    if result.proposal is None:
        raise ValueError("Missing proposal")
    context = json.loads(data[spec.inputs.artifacts[0].artifact_id])
    proposal = FactProposal.model_validate_json(OP.validate(
        data[result.proposal.payload.artifact_id]), strict=True)
    findings: tuple[Finding, ...] = ()
    if proposal.found and proposal.quote not in context["excerpt"]:
        findings = (Finding(finding_id=uuid4(), code="EVIDENCE_MISMATCH",
            severity="error", message="Quote absent from granted excerpt",
            blocking=True, check_id=CHECK.check_id),)
    return CheckResult(check_id=CHECK.check_id, implementation_version=CHECK.implementation_version,
                       inputs=candidate, status="violations" if findings else "passed",
                       findings=findings)



def prepare_extraction(cache: EvidenceCache, scheduler: Scheduler, *, project_id: UUID,
                       part: PartIdentity, source_id: str, page: int, name: str,
                       excerpt: str, profile: ExecutionProfile, budget: Budget) -> TaskSpec:
    """Publish only a bounded exact excerpt; never download or send a whole PDF."""
    if not name.strip() or not excerpt.strip() or len(excerpt.encode()) > 16000:
        raise ValueError("Requested name and bounded excerpt required")
    with closing(cache._db()) as db:
        row = cache._page(db, source_id, page)
        if excerpt not in row["text"] or not db.execute(
            "SELECT 1 FROM applicability WHERE source_id=? AND manufacturer=? AND mpn=?",
            (source_id, part.manufacturer, part.mpn)).fetchone():
            raise ValueError("Excerpt or reviewed part applicability missing")
        digest = str(row["hash"])
    blob = cache.blobs / (digest + ".pdf")
    if not blob.is_file() or hashlib.sha256(blob.read_bytes()).hexdigest() != digest:
        raise ValueError("Missing or corrupt source PDF")
    raw = json.dumps({"manufacturer": part.manufacturer, "mpn": part.mpn, "source_id": source_id,
                      "page": page, "name": name, "excerpt": excerpt},
                     ensure_ascii=False, sort_keys=True).encode()
    ref = ArtifactRef(artifact_id=uuid5(NAMESPACE_URL, "cc-datasheet-input:" + sha256(raw)),
                      sha256=sha256(raw))
    path = "evidence/datasheet_excerpt.json"
    scheduler.publish(Artifact(ref=ref, kind="evidence", media_type="application/json",
                               size_bytes=len(raw), path=path), raw)
    # Deterministic task ID makes retries/resume explicit under the scheduler.
    task_id = uuid5(project_id, sha256(raw) + ":" + profile.digest() + ":" + budget.digest()
                    + ":" + OP.version)
    return TaskSpec(task_id=task_id, project_id=project_id, stage="parts",
                    operation=OP.operation, operation_version=OP.version,
                    inputs=ArtifactSet(artifacts=(ref,)),
                    grant=ToolGrant(task_id=task_id, read_files=(path,),
                                    scratch_write_files=(OP.output_path,), network=profile.network),
                    preferred_profile_id=profile.profile_id, risk="medium",
                    preferred_tier=profile.tier,
                    required_capabilities=("structured_output",) if profile.tier != "T0" else (),
                    budget=budget, checks=(CHECK,), payload_schema=OP.schema_name,
                    payload_schema_version=OP.schema_version)


def store_proposal(cache: EvidenceCache, scheduler: Scheduler, task: TaskSpec,
                   result: TaskResult) -> str | None:
    """Validate against immutable scheduler input and retain an unapproved fact.

    Caller must only pass a result accepted by the scheduler; this never grants
    eligibility. Replaying the same result is idempotent.
    """
    result.validate_for(task)
    if scheduler.accepted(task.task_id) != result:
        raise ValueError("Result is not the scheduler's accepted revision")
    if (task.operation, task.operation_version) != (OP.operation, OP.version):
        raise ValueError("Wrong extraction operation")
    if result.proposal is None:
        return None
    raw = scheduler.read_artifact(result.proposal.payload)
    proposal = FactProposal.model_validate_json(OP.validate(raw), strict=True)
    context = json.loads(scheduler.read_artifact(task.inputs.artifacts[0]))
    if not proposal.found:
        return None
    if proposal.quote not in context["excerpt"]:
        raise ValueError("Quote is not present in granted excerpt")
    fact_id = result.provenance.attempt_id.hex
    with closing(cache._db()) as db:
        existing = db.execute("SELECT id FROM facts WHERE id=?", (fact_id,)).fetchone()
    if existing is not None:
        return fact_id
    return cache.propose_fact(PartIdentity(context["manufacturer"], context["mpn"]),
        context["source_id"], name=context["name"], value=proposal.value,
        page=context["page"], locator=proposal.locator, quote=proposal.quote,
        conditions=proposal.conditions, proposed_by=str(result.provenance.profile.profile_id),
        fact_id=fact_id)
