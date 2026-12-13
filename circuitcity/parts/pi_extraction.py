"""Task-scoped Pi tools for proposing a datasheet fact, never approving one."""
from circuitcity.contracts.base import Record
from circuitcity.parts.extraction import OP, LineProposal, render_source
from circuitcity.tools.fixtures import ReadRequest, PatchResult, SubmitRequest, SubmitResult, submit
from circuitcity.tools.registry import Registry, ToolContext, ToolError

TOOLS = ("read_datasheet_v1", "propose_datasheet_fact_v1", "submit_result_v1")
INSTRUCTION = (OP.instructions + "\n"
    "First call read_datasheet_v1 with the exact read path and artifact ref in the task. "
    "Its text contains the numbered source and question. Then call propose_datasheet_fact_v1 "
    "with the answer fields value, first_line, last_line and conditions. Do not put the "
    "answer in prose. Finally call submit_result_v1 with the staged artifact's ref as payload, "
    "schema_name and payload_schema_version from the task, and format structured_json. "
    "After successful submission, stop. Neither the proposal nor its submission approves a fact.")


class SourceResult(Record):
    text: str


def read_source(ctx: ToolContext, args: ReadRequest) -> SourceResult:
    data = ctx.read(args.path, args.ref)
    return SourceResult(text=render_source([{"text": data.decode("utf-8")}]))


def stage_fact(ctx: ToolContext, args: LineProposal) -> PatchResult:
    if ((ctx.spec.operation, ctx.spec.operation_version) != (OP.operation, OP.version)
            or (ctx.spec.payload_schema, ctx.spec.payload_schema_version)
            != (OP.schema_name, OP.schema_version)):
        raise ToolError("SCHEMA_MISMATCH")
    # Stage the typed decision only. Scheduler checks the evidence separately,
    # even if the model skipped reading or picked an irrelevant source line.
    return PatchResult(artifact=ctx.stage(OP.output_path,
                                        OP.validate(args.model_dump_json().encode())))


def datasheet_registry() -> Registry:
    registry = Registry()
    registry.register(TOOLS[0], "Read the granted numbered datasheet excerpt and question.",
                      ReadRequest, SourceResult, read_source)
    registry.register(TOOLS[1], "Stage a proposed fact with source line numbers, or abstain.",
                      LineProposal, PatchResult, stage_fact)
    registry.register(TOOLS[2], "Seal the staged proposal; the host verifies it independently.",
                      SubmitRequest, SubmitResult, submit)
    return registry
