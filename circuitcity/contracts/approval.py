"""Hash-bound human approvals and independent checker records (no gate scheduler)."""
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, model_validator

from circuitcity.contracts.artifacts import ArtifactSet
from circuitcity.contracts.base import Digest, Record, Text
from circuitcity.contracts.tasks import Finding, TaskResult, TaskSpec


class CheckResult(Record):
    check_id: Text
    implementation_version: Text
    inputs: ArtifactSet
    status: Literal["passed", "violations", "execution_failed", "not_run"]
    findings: tuple[Finding, ...] = ()
    detail: Text | None = None

    @model_validator(mode="after")
    def coherent(self) -> "CheckResult":
        if self.status == "passed" and any(f.blocking for f in self.findings):
            raise ValueError("Passing check cannot contain blocking findings")
        if self.status == "violations" and not self.findings:
            raise ValueError("Violations require findings")
        if self.status in ("execution_failed", "not_run") and self.detail is None:
            raise ValueError("Unexecuted checks require a reason")
        return self


class Approval(Record):
    approval_id: UUID
    project_id: UUID
    task_id: UUID
    task_digest: Digest
    result_digest: Digest
    artifact_fingerprint: Digest
    check_fingerprint: Digest
    reviewer_id: Text
    decided_at: AwareDatetime
    decision: Literal["approved", "rejected"]
    rationale: Text

    def applies_to(self, task: TaskSpec, result: TaskResult, artifacts: ArtifactSet,
                   checks: tuple[CheckResult, ...]) -> bool:
        """Only binding validity; the scheduler must independently verify gates/authorship."""
        return (
            self.project_id == task.project_id
            and self.task_id == task.task_id == result.task_id
            and result.task_digest == task.digest() == self.task_digest
            and self.result_digest == result.digest()
            and self.artifact_fingerprint == artifacts.fingerprint()
            and self.check_fingerprint == CheckSet(checks=checks).fingerprint()
        )


class CheckSet(Record):
    checks: tuple[CheckResult, ...]

    @model_validator(mode="after")
    def unique(self) -> "CheckSet":
        if len({c.check_id for c in self.checks}) != len(self.checks):
            raise ValueError("Duplicate check identity")
        return self

    def fingerprint(self) -> str:
        return CheckSet(checks=tuple(sorted(self.checks, key=lambda c: c.check_id))).digest()
