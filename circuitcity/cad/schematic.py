"""Versioned, definition-scoped native schematic operations.

No generated replacement of an existing sheet. A native fragment is a bounded
single object, not a whole-file patch or a promise of electrical correctness.
"""
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from circuitcity.cad.sexpr import Node, parse, quote, splice
from circuitcity.contracts.base import Digest, Record, RelativePath, Text, sha256

ObjectKind = Literal["symbol", "sheet", "wire", "junction", "no_connect",
                     "label", "global_label", "hierarchical_label", "text", "text_box",
                     "bus", "bus_entry"]
KINDS = frozenset(("symbol", "sheet", "wire", "junction", "no_connect", "label",
                   "global_label", "hierarchical_label", "text", "text_box", "bus",
                   "bus_entry"))


def structural_hash(node: Node) -> str:
    import json
    return sha256(json.dumps(node.key(), ensure_ascii=False,
                             separators=(",", ":")).encode())


def schematic(source: str) -> Node:
    root = parse(source)
    if root.tag != "kicad_sch":
        raise ValueError("Not a native schematic")
    UUID(root.one("uuid").atom(1).value)
    return root


def objects(root: Node) -> dict[UUID, Node]:
    result: dict[UUID, Node] = {}
    for child in root.children():
        ids = child.children("uuid")
        if not ids:
            continue
        if len(ids) != 1:
            raise ValueError("Ambiguous object UUID")
        uid = UUID(ids[0].atom(1).value)
        if uid in result:
            raise ValueError("Duplicate top-level object UUID in definition")
        result[uid] = child
    return result


class Target(Record):
    file: RelativePath
    object_uuid: UUID
    expected_object: Digest
    # Shared definitions deliberately require affirmative scope acknowledgement.
    scope: Literal["definition_all_instances"] = "definition_all_instances"


class Insert(Record):
    op: Literal["insert"] = "insert"
    kind: ObjectKind
    fragment: Text


class Replace(Record):
    op: Literal["replace"] = "replace"
    target: Target
    fragment: Text


class Delete(Record):
    op: Literal["delete"] = "delete"
    target: Target


class SetField(Record):
    op: Literal["set_field"] = "set_field"
    target: Target
    name: Text
    value: str

    @model_validator(mode="after")
    def no_reference(self) -> "SetField":
        if self.name.lower() in ("reference", "sheetfile"):
            raise ValueError("Use instance remap or explicit hierarchy replacement")
        return self


class Move(Record):
    op: Literal["move"] = "move"
    target: Target
    x_mm: Decimal
    y_mm: Decimal
    angle_deg: Decimal

    @model_validator(mode="after")
    def finite(self) -> "Move":
        if not all(v.is_finite() for v in (self.x_mm, self.y_mm, self.angle_deg)):
            raise ValueError("Nonfinite coordinate")
        return self


class SetReference(Record):
    op: Literal["set_reference"] = "set_reference"
    target: Target
    project: Text
    instance_path: tuple[UUID, ...]
    reference: Annotated[str, Field(pattern=r"^[A-Za-z#][A-Za-z0-9_#-]*[0-9]+$")]


Operation = Annotated[Insert | Replace | Delete | SetField | Move | SetReference,
                      Field(discriminator="op")]


class Patch(Record):
    file: RelativePath
    operations: tuple[Operation, ...]

    @model_validator(mode="after")
    def coherent(self) -> "Patch":
        if not self.file.endswith(".kicad_sch") or not self.operations:
            raise ValueError("Patch must target one existing schematic and contain operations")
        for op in self.operations:
            if not isinstance(op, Insert) and op.target.file != self.file:
                raise ValueError("Cross-file edits require separate transactions")
        return self


def target_for(file: str, source: str, uid: UUID) -> Target:
    return Target(file=file, object_uuid=uid,
                  expected_object=structural_hash(objects(schematic(source))[uid]))


def fragment(value: str, kind: str) -> tuple[Node, UUID]:
    obj = parse(value)
    if obj.tag != kind or kind not in KINDS:
        raise ValueError("Unsupported or mismatched native object kind")
    uid = UUID(obj.one("uuid").atom(1).value)
    return obj, uid


def _ref_path(op: SetReference, node: Node) -> Node:
    if node.tag != "symbol" or not op.instance_path:
        raise ValueError("Reference remap requires a symbol and full instance path")
    projects = [p for p in node.one("instances").children("project")
                if p.atom(1).value == op.project]
    if len(projects) != 1:
        raise ValueError("Unknown or ambiguous project")
    path = "/" + "/".join(str(uid) for uid in op.instance_path)
    paths = [p for p in projects[0].children("path") if p.atom(1).value == path]
    if len(paths) != 1:
        raise ValueError("Unknown or ambiguous instance path")
    return paths[0].one("reference")


def apply(source: str, patch: Patch) -> str:
    """Pure surgical edit; caller must stage and verify against native KiCad."""
    for op in patch.operations:
        root = schematic(source)
        index = objects(root)
        if isinstance(op, Insert):
            _, uid = fragment(op.fragment, op.kind)
            if uid in index:
                raise ValueError("Object already exists")
            source = splice(source, root.end - 1, root.end - 1, "\n  " + op.fragment + "\n")
            continue
        node = index.get(op.target.object_uuid)
        if node is None or structural_hash(node) != op.target.expected_object:
            raise ValueError("Target changed or missing; replan required")
        if node.tag not in KINDS:
            raise ValueError("Unsupported target type")
        if isinstance(op, Replace):
            _, uid = fragment(op.fragment, node.tag)
            if uid != op.target.object_uuid:
                raise ValueError("Replacement must retain object identity")
            source = splice(source, node.start, node.end, op.fragment)
        elif isinstance(op, Delete):
            source = splice(source, node.start, node.end, "")
        elif isinstance(op, SetField):
            if node.tag not in ("symbol", "sheet"):
                raise ValueError("Fields require symbol or sheet")
            props = [p for p in node.children("property") if p.atom(1).value == op.name]
            if len(props) != 1:
                raise ValueError("Missing or ambiguous field; insert via explicit replacement")
            old = props[0].atom(2)
            source = splice(source, old.start, old.end, quote(op.value))
        elif isinstance(op, Move):
            at = node.one("at")
            # Preserve any additional syntax by refusing unsupported coordinate records.
            if len(at.items) != 4:
                raise ValueError("Unsupported placement record")
            values = " ".join(format(v, "f") for v in (op.x_mm, op.y_mm, op.angle_deg))
            source = splice(source, at.start, at.end, "(at " + values + ")")
        elif isinstance(op, SetReference):
            ref = _ref_path(op, node).atom(1)
            source = splice(source, ref.start, ref.end, quote(op.reference))
    objects(schematic(source))
    return source


def electrical_structure(source: str) -> tuple[tuple[object, ...], ...]:
    """Conservative rebase classification: ignore only standalone graphical text.

    Formatting/order changes are harmless; placement and unknown object changes
    are deliberately not guessed to be electrically harmless.
    """
    root = schematic(source)
    return tuple(sorted((n.key() for n in root.children()
                         if n.tag not in ("text", "text_box", "rectangle", "polyline", "arc", "circle", "image")), key=repr))
