"""Native files remain authoritative; records identify their exact byte revisions."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from circuitcity.contracts.base import Count, Digest, Record, RelativePath, Text, sha256


class ArtifactRef(Record):
    artifact_id: UUID
    sha256: Digest


class Artifact(Record):
    ref: ArtifactRef
    kind: Literal["native_cad", "evidence", "report", "contract", "proposal", "other"]
    media_type: Text
    size_bytes: Count
    path: RelativePath | None = None

    def matches(self, data: bytes) -> bool:
        return len(data) == self.size_bytes and sha256(data) == self.ref.sha256


class ArtifactSet(Record):
    """One revision per stable artifact identity; order independent."""
    artifacts: tuple[ArtifactRef, ...]

    @model_validator(mode="after")
    def unique(self) -> "ArtifactSet":
        if len({ref.artifact_id for ref in self.artifacts}) != len(self.artifacts):
            raise ValueError("Duplicate artifact identity")
        return self

    def fingerprint(self) -> str:
        ordered = sorted(self.artifacts, key=lambda ref: str(ref.artifact_id))
        return sha256(ArtifactSet(artifacts=tuple(ordered)).canonical_bytes())


class NativeObject(Record):
    """Definition UUID plus instance path; reference designators are not identity."""
    artifact: ArtifactRef
    object_uuid: UUID
    instance_path: tuple[UUID, ...] = ()


class EvidenceRef(Record):
    evidence_id: UUID
    source: ArtifactRef
    source_kind: Literal["manufacturer", "supplier", "measurement", "calculation", "cad", "other"]
    locator: Text
    page: Annotated[int, Field(strict=True, ge=1)] | None = None
    excerpt: Text | None = None
    revision: Text | None = None
    source_url: Text | None = None
