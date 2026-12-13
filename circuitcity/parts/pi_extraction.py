"""Task-scoped Pi tools for proposing a datasheet fact, never approving one."""
from pydantic import BaseModel, ConfigDict

from circuitcity.contracts.base import Record
from circuitcity.contracts.tasks import Proposal
from circuitcity.parts.extraction import OP, LineProposal, render_source
from circuitcity.tools.fixtures import SubmitResult
from circuitcity.tools.registry import Registry, ToolContext, ToolError

TOOLS = ("read_datasheet_v1", "submit_result_v1")
INSTRUCTION = (OP.instructions + "\n"
    'Call read_datasheet_v1 with {"source":"assigned"} to read the assigned source and question. '
    "Then call submit_result_v1 directly with value, first_line, last_line and conditions. "
    "Use the tool even when the answer is absent (empty value, zero lines, empty conditions). "
    "Before submitting a positive value, inspect the supporting line for qualifiers such as voltage, "
    "temperature, interface, package variant, external component placement or connections. "
    "Copy relevant qualifiers into conditions; an empty conditions field is only for an unqualified fact. "
    'Example: [2] Maximum current 40 mA at 85 C. For maximum current, submit '
    '{"value":"40 mA","first_line":2,"last_line":2,"conditions":"at 85 C"}. '
    "The host constructs and seals the proposal; do not copy artifact IDs, hashes or schema metadata. "
    "Do not answer in prose. Stop after successful submission. Submission never approves a fact.")


class SourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source: str


class SourceResult(Record):
    text: str


def source_bytes(ctx: ToolContext) -> bytes:
    if ((ctx.spec.operation, ctx.spec.operation_version) != (OP.operation, OP.version)
            or (ctx.spec.payload_schema, ctx.spec.payload_schema_version)
            != (OP.schema_name, OP.schema_version)):
        raise ToolError("SCHEMA_MISMATCH")
    refs = ctx.spec.inputs.artifacts
    paths = ctx.spec.grant.read_files
    if len(refs) != 1 or len(paths) != 1:
        raise ToolError("READ_DENIED")
    return ctx.read(paths[0], refs[0])


def read_source(ctx: ToolContext, args: SourceRequest) -> SourceResult:
    if args.source != "assigned":
        raise ToolError("READ_DENIED")
    return SourceResult(text=render_source([{"text": source_bytes(ctx).decode("utf-8")}]))


def submit_fact(ctx: ToolContext, args: LineProposal) -> SubmitResult:
    # Derive all administrative metadata from the current task. Stage and seal
    # in one broker transaction, leaving scheduler verification independent.
    source_bytes(ctx)
    artifact = ctx.stage(OP.output_path, OP.validate(args.model_dump_json().encode()))
    proposal = Proposal(payload=artifact.ref, schema_name=OP.schema_name,
                        payload_schema_version=OP.schema_version, format="structured_json")
    sealed = ctx.submit(proposal)
    return SubmitResult(proposal=proposal, artifact=sealed)


def datasheet_registry() -> Registry:
    registry = Registry()
    registry.register(TOOLS[0], "Read the assigned numbered datasheet excerpt and question; source must be assigned.",
                      SourceRequest, SourceResult, read_source)
    registry.register(TOOLS[1], "Submit the answer value, source line numbers and conditions; "
                      "empty value and zero lines for an absent answer.",
                      LineProposal, SubmitResult, submit_fact)
    return registry
