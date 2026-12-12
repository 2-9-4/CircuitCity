"""Task inputs, bounded grants, proposed outputs, and recorded public provenance."""
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, model_validator

from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet, EvidenceRef, NativeObject
from circuitcity.contracts.base import Count, Digest, PositiveCount, Record, RelativePath, Text
from circuitcity.contracts.profiles import Capability, ExecutionProfile, Network, Tier

TaskStatus = Literal["queued", "running", "awaiting_human", "blocked", "failed",
                     "succeeded", "stale", "cancelled"]
ResultStatus = Literal["proposed", "blocked", "failed", "cancelled"]


class ToolGrant(Record):
    task_id: UUID
    tools: tuple[Text, ...] = ()
    read_files: tuple[RelativePath, ...] = ()
    scratch_write_files: tuple[RelativePath, ...] = ()
    network: Network = "offline"

    @model_validator(mode="after")
    def scope(self) -> "ToolGrant":
        for values in (self.tools, self.read_files, self.scratch_write_files):
            if len(set(values)) != len(values):
                raise ValueError("Duplicate grant entry")
        if set(self.read_files) & set(self.scratch_write_files):
            raise ValueError("Input and scratch output paths must be disjoint")
        if any(not p.startswith("scratch/") for p in self.scratch_write_files):
            raise ValueError("Write grants must be under scratch/")
        return self


class Budget(Record):
    wall_seconds: PositiveCount
    tool_calls: Count
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    context_tokens: PositiveCount | None = None
    max_cost_usd_micros: Count = 0


class RetryPolicy(Record):
    max_attempts: PositiveCount = 1
    repair_attempts: Count = 0

    @model_validator(mode="after")
    def bounded(self) -> "RetryPolicy":
        if self.repair_attempts >= self.max_attempts:
            raise ValueError("Repair attempts count toward the total attempt cap")
        return self


class CheckSpec(Record):
    check_id: Text
    implementation_version: Text
    mandatory: bool = True


class TaskSpec(Record):
    task_id: UUID
    project_id: UUID
    stage: Text
    operation: Text
    operation_version: Text
    inputs: ArtifactSet
    prerequisites: tuple[UUID, ...] = ()
    grant: ToolGrant
    required_capabilities: tuple[Capability, ...] = ()
    risk: Literal["low", "medium", "high"]
    preferred_tier: Tier
    budget: Budget
    retry: RetryPolicy = RetryPolicy()
    checks: tuple[CheckSpec, ...]
    payload_schema: Text
    payload_schema_version: PositiveCount
    allow_paid: bool = False
    allow_native_account: bool = False
    preferred_profile_id: UUID | None = None

    @model_validator(mode="after")
    def coherent(self) -> "TaskSpec":
        if self.grant.task_id != self.task_id:
            raise ValueError("Grant belongs to another task")
        if self.task_id in self.prerequisites or len(set(self.prerequisites)) != len(self.prerequisites):
            raise ValueError("Invalid task prerequisite identities")
        if len({c.check_id for c in self.checks}) != len(self.checks):
            raise ValueError("Duplicate acceptance check")
        if len(set(self.required_capabilities)) != len(self.required_capabilities):
            raise ValueError("Duplicate required capability")
        if self.preferred_tier == "T0" and self.required_capabilities:
            raise ValueError("T0 task cannot require model capabilities")
        if not self.allow_paid and self.budget.max_cost_usd_micros != 0:
            raise ValueError("Paid budget requires explicit opt-in")
        if self.allow_paid and self.budget.max_cost_usd_micros == 0:
            raise ValueError("Paid execution requires a positive spending cap")
        return self

    def check_profile(self, profile: ExecutionProfile) -> None:
        ranks = {"offline": 0, "loopback": 1, "restricted": 2}
        if ranks[profile.network] > ranks[self.grant.network]:
            raise ValueError("Profile exceeds task network policy")
        if profile.billing == "metered" and not self.allow_paid:
            raise ValueError("Metered execution not authorized")
        if profile.auth == "native_account" and not self.allow_native_account:
            raise ValueError("Native account execution not authorized")
        if profile.billing == "unknown" and not self.allow_paid:
            raise ValueError("Unknown billing requires paid opt-in")
        if (self.preferred_tier == "T0") != (profile.tier == "T0"):
            raise ValueError("T0 and model execution cannot be substituted")
        if any(not profile.capabilities.supports(c) for c in self.required_capabilities):
            raise ValueError("Required capability not demonstrated")
        if self.budget.context_tokens is not None and profile.tier != "T0":
            capacity = profile.capabilities.context_tokens
            if capacity is None or capacity < self.budget.context_tokens:
                raise ValueError("Profile context capacity is unknown or insufficient")


class Finding(Record):
    finding_id: UUID
    code: Text
    severity: Literal["info", "warning", "error", "critical"]
    message: Text
    blocking: bool
    check_id: Text | None = None
    objects: tuple[NativeObject, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    suggested_fix: Text | None = None


class Usage(Record):
    """Null is unknown/not reported; zero is a reported zero."""
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    tool_calls: Count | None = None
    elapsed_ms: Count | None = None
    cost_usd_micros: Count | None = None


class ToolCall(Record):
    tool: Text
    call_id: UUID
    request: ArtifactRef | None = None
    response: ArtifactRef | None = None
    status: Literal["ok", "failed", "denied"]
    elapsed_ms: Count | None = None


class Provenance(Record):
    profile: ExecutionProfile
    attempt_id: UUID
    started_at: AwareDatetime
    finished_at: AwareDatetime
    usage: Usage = Usage()
    tool_calls: tuple[ToolCall, ...] = ()
    escalation_reason: Text | None = None

    @model_validator(mode="after")
    def chronological(self) -> "Provenance":
        if self.finished_at < self.started_at:
            raise ValueError("Attempt finished before it started")
        if len({call.call_id for call in self.tool_calls}) != len(self.tool_calls):
            raise ValueError("Duplicate tool call ID")
        return self


class Proposal(Record):
    """Payload bytes are separately validated against the named operation schema."""
    payload: ArtifactRef
    schema_name: Text
    payload_schema_version: PositiveCount
    format: Literal["structured_json", "native_patch"]


class TaskResult(Record):
    result_id: UUID
    task_id: UUID
    task_digest: Digest
    provenance: Provenance
    status: ResultStatus
    summary: Text
    proposal: Proposal | None = None
    artifacts: tuple[Artifact, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    findings: tuple[Finding, ...] = ()
    uncertainties: tuple[Text, ...] = ()
    failure_code: Text | None = None

    @model_validator(mode="after")
    def coherent(self) -> "TaskResult":
        if (self.status == "proposed") != (self.proposal is not None):
            raise ValueError("Only proposed results contain a proposal")
        if (self.status != "proposed") != (self.failure_code is not None):
            raise ValueError("Non-proposed results require a failure code")
        refs = tuple(a.ref for a in self.artifacts)
        ArtifactSet(artifacts=refs)
        if self.proposal is not None and self.proposal.payload not in refs:
            raise ValueError("Proposal payload must be declared among output artifacts")
        if len({f.finding_id for f in self.findings}) != len(self.findings):
            raise ValueError("Duplicate finding")
        return self

    def validate_for(self, task: TaskSpec) -> None:
        if self.task_id != task.task_id or self.task_digest != task.digest():
            raise ValueError("Result does not match this exact task revision")
        task.check_profile(self.provenance.profile)
        if (task.preferred_profile_id is not None
                and task.preferred_profile_id != self.provenance.profile.profile_id
                and self.provenance.escalation_reason is None):
            raise ValueError("Profile substitution requires a recorded reason")
        if (self.provenance.profile.tier != task.preferred_tier
                and self.provenance.escalation_reason is None):
            raise ValueError("Tier substitution requires a recorded reason")
        if self.proposal is not None:
            if (self.proposal.schema_name != task.payload_schema
                    or self.proposal.payload_schema_version != task.payload_schema_version):
                raise ValueError("Proposal schema mismatch")
        if any(c.tool not in task.grant.tools and c.status != "denied"
               for c in self.provenance.tool_calls):
            raise ValueError("Result reports unauthorized tool use")
        if any(a.path is not None and a.path not in task.grant.scratch_write_files
               for a in self.artifacts):
            raise ValueError("Output path not granted")
        usage = self.provenance.usage
        if max(len(self.provenance.tool_calls), usage.tool_calls or 0) > task.budget.tool_calls:
            raise ValueError("Tool call budget exceeded")
        for used, limit in ((usage.input_tokens, task.budget.input_tokens),
                            (usage.output_tokens, task.budget.output_tokens),
                            (usage.cost_usd_micros, task.budget.max_cost_usd_micros),
                            (usage.elapsed_ms, task.budget.wall_seconds * 1000)):
            if used is not None and limit is not None and used > limit:
                raise ValueError("Reported usage exceeds budget")
        if (self.provenance.finished_at - self.provenance.started_at).total_seconds() > task.budget.wall_seconds:
            raise ValueError("Attempt duration exceeds budget")
