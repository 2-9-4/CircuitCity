"""Small fixture tools; real CAD/catalog implementations register later."""
from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field

from circuitcity.contracts.artifacts import Artifact, ArtifactRef, EvidenceRef
from circuitcity.contracts.base import Record, RelativePath, Text
from circuitcity.contracts.tasks import Proposal
from circuitcity.tools.registry import Registry, ToolContext, ToolError, decode


class ReadRequest(Record):
    path: RelativePath
    ref: ArtifactRef


class ReadResult(Record):
    text: str
    evidence: EvidenceRef


def _evidence(ref: ArtifactRef, locator: str, excerpt: str | None = None) -> EvidenceRef:
    return EvidenceRef(evidence_id=uuid5(NAMESPACE_URL, f"{ref.artifact_id}:{ref.sha256}:{locator}"),
                       source=ref, source_kind="other", locator=locator, excerpt=excerpt)


def read(ctx: ToolContext, args: ReadRequest) -> ReadResult:
    text = ctx.read(args.path, args.ref).decode("utf-8")
    return ReadResult(text=text, evidence=_evidence(args.ref, args.path))


class Part(Record):
    mpn: Text
    description: Text


class Catalog(Record):
    parts: tuple[Part, ...]


class QueryRequest(ReadRequest):
    query: Text
    limit: Annotated[int, Field(strict=True, ge=1, le=50)] = 10


class Hit(Record):
    part: Part
    evidence: EvidenceRef


class QueryResult(Record):
    hits: tuple[Hit, ...]


def query(ctx: ToolContext, args: QueryRequest) -> QueryResult:
    raw = ctx.read(args.path, args.ref)
    decode(raw)
    catalog = Catalog.model_validate_json(raw, strict=True)
    needle = args.query.casefold()
    hits = [Hit(part=p, evidence=_evidence(args.ref, f"parts[{i}]"))
            for i, p in enumerate(catalog.parts)
            if needle in (p.mpn + " " + p.description).casefold()]
    return QueryResult(hits=tuple(hits[:args.limit]))


class Patch(Record):
    target: ReadRequest
    replacement_text: str


class PatchRequest(Record):
    path: RelativePath
    patch: Patch


class PatchResult(Record):
    artifact: Artifact


def propose(ctx: ToolContext, args: PatchRequest) -> PatchResult:
    ctx.read(args.patch.target.path, args.patch.target.ref)
    return PatchResult(artifact=ctx.stage(args.path, args.patch.canonical_bytes()))


class SubmitRequest(Record):
    proposal: Proposal


class SubmitResult(Record):
    proposal: Proposal
    artifact: Artifact


def submit(ctx: ToolContext, args: SubmitRequest) -> SubmitResult:
    artifact = ctx.submit(args.proposal)
    return SubmitResult(proposal=args.proposal, artifact=artifact)


def validate_patch(data: bytes) -> None:
    decode(data)
    Patch.model_validate_json(data, strict=True)


def fixture_registry() -> Registry:
    registry = Registry()
    registry.register("read_artifact_v1", "Read a granted immutable text artifact.", ReadRequest, ReadResult, read)
    registry.register("query_catalog_v1", "Query the granted fixture catalog.", QueryRequest, QueryResult, query)
    registry.register("propose_patch_v1", "Stage a fixture replacement proposal; never apply it.", PatchRequest, PatchResult, propose)
    registry.register("submit_result_v1", "Seal a typed proposal for host verification; never accept it.", SubmitRequest, SubmitResult, submit)
    return registry
