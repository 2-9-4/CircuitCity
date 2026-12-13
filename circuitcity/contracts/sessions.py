"""Versioned host-owned persistent engineering session contracts."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from circuitcity.contracts.artifacts import ArtifactRef, ArtifactSet
from circuitcity.contracts.base import Count, Digest, PositiveCount, Record, RelativePath, Text
from circuitcity.contracts.profiles import ExecutionProfile, Network
from circuitcity.contracts.tasks import TaskSpec


class SessionScope(Record):
    project_id: UUID
    role: Text
    workstream: Text
    profile_digest: Digest
    artifact_ids: tuple[UUID, ...]
    read_paths: tuple[RelativePath, ...]
    write_paths: tuple[RelativePath, ...]
    tools: tuple[Text, ...]
    network: Network
    context_tokens: PositiveCount

    @classmethod
    def for_task(cls, task: TaskSpec, profile: ExecutionProfile, *,
                 role: str, workstream: str) -> "SessionScope":
        if task.budget.context_tokens is None:
            raise ValueError("Session requires an explicit context budget")
        return cls(project_id=task.project_id, role=role, workstream=workstream,
                   profile_digest=profile.digest(),
                   artifact_ids=tuple(sorted((r.artifact_id for r in task.inputs.artifacts), key=str)),
                   read_paths=tuple(sorted(task.grant.read_files)),
                   write_paths=tuple(sorted(task.grant.scratch_write_files)),
                   tools=tuple(sorted(task.grant.tools)), network=task.grant.network,
                   context_tokens=task.budget.context_tokens)


class DecisionMemory(Record):
    """Human/trusted-host reviewed design decision, never opaque reasoning."""
    decision_id: UUID
    decision: Annotated[Text, Field(max_length=2048)]
    rationale: Annotated[Text, Field(max_length=4096)]
    open_questions: Annotated[tuple[Annotated[Text, Field(max_length=512)], ...], Field(max_length=16)] = ()
    sources: ArtifactSet
    accepted_task: UUID
    accepted_result: UUID
    accepted_artifact: ArtifactRef


class DesignHandoff(Record):
    """Explicit host-reviewed selection, never a copy of opaque session history."""
    source_session: UUID
    source_generation: Count
    target_scope: SessionScope
    decision_ids: Annotated[tuple[UUID, ...], Field(min_length=1, max_length=16)]

    @model_validator(mode="after")
    def unique(self) -> "DesignHandoff":
        if len(set(self.decision_ids)) != len(self.decision_ids):
            raise ValueError("Duplicate handoff decision")
        return self


class SessionState(Record):
    session_id: UUID
    scope: SessionScope
    generation: Count = 0
    turns: Count = 0
    max_turns: Annotated[int, Field(strict=True, ge=1, le=100)] = 8
    expires_at: float
    lifecycle: Literal["active", "archived"] = "active"
    pending_attempt: UUID | None = None
    pending_deadline: float | None = None
    last_accepted_task: UUID | None = None
    last_accepted_result: UUID | None = None
    last_inputs: ArtifactSet | None = None
    transcript: str | None = None
    transcript_sha256: Digest | None = None
    decisions: tuple[DecisionMemory, ...] = ()
    handoff: DesignHandoff | None = None

    @model_validator(mode="after")
    def coherent(self) -> "SessionState":
        if (self.pending_attempt is None) != (self.pending_deadline is None):
            raise ValueError("Incomplete pending attempt")
        if (self.transcript is None) != (self.transcript_sha256 is None):
            raise ValueError("Incomplete transcript checkpoint")
        if len(self.decisions) > 16:
            raise ValueError("Decision memory limit exceeded")
        if len({d.decision_id for d in self.decisions}) != len(self.decisions):
            raise ValueError("Duplicate decision identity")
        return self
