"""Offline regression tests on the actual KiCad 10 fixture; opt-in native oracle."""
from decimal import Decimal
from pathlib import Path
import shutil
import subprocess
from uuid import UUID

import pytest

from circuitcity.cad.native import KiCadCLI, NativeCheck, Netlist, read_netlist
from circuitcity.cad.schematic import (
    Delete, Insert, Move, Patch, Replace, SetField, SetReference, apply, objects,
    schematic, target_for,
)
from circuitcity.cad.sexpr import parse, quote
from circuitcity.cad.transaction import Conflict, Editor
from circuitcity.contracts.base import load_record
from circuitcity.storage.workspace import KICAD_VERSION

FIXTURE = Path(__file__).resolve().parents[1] / "benchmarks/kicad_roundtrip/fixtures/original"
ROOT = "fixture.kicad_sch"
CHILD = "channel.kicad_sch"
SYMBOL = UUID("8dc279de-dc4f-4caf-98d5-8de38026a7a2")
NOTE = UUID("e4ff82f4-d0cf-4989-9469-a7ad61d13f81")
NEW_ID = UUID("11111111-1111-4111-8111-111111111111")


def note(file=ROOT):
    return Patch(file=file, operations=(Insert(
        kind="text", fragment=f'(text "new note" (at 180 35 0) '
        f'(effects (font (size 1.27 1.27))) (uuid "{NEW_ID}"))'),))


def source(file):
    return (FIXTURE / file).read_bytes().decode()


def field_patch(text=None):
    target = target_for(CHILD, source(CHILD) if text is None else text, SYMBOL)
    return Patch(file=CHILD, operations=(SetField(target=target, name="Value", value="22k"),))


class FixtureOracle:
    """Offline stand-in, not evidence of native KiCad acceptance."""
    def check(self, project, root, evidence):
        text = (project / CHILD).read_text()
        symbol = objects(schematic(text))[SYMBOL]
        value = next(p.atom(2).value for p in symbol.children("property")
                     if p.atom(1).value == "Value")
        return NativeCheck(Netlist((("R1", value), ("R3", value)),
                                   (("mid", (("R1", "2"),)),)),
                           "clean", b'{"sheets":[]}', "fake")


@pytest.fixture
def project(tmp_path):
    dest = tmp_path / "project"
    shutil.copytree(FIXTURE, dest)
    return dest


@pytest.mark.parametrize("bad", ['(x', '(x))', '(x) (y)', '(x "unclosed)', '()'])
def test_bad_syntax(bad):
    with pytest.raises(ValueError):
        parse(bad)


def test_escaped_string_and_span():
    value = 'quote " backslash \\ and newline\n'
    text = "(x " + quote(value) + ")"
    node = parse(text)
    atom = node.atom(1)
    assert atom.value == value
    assert text[atom.start:atom.end] == quote(value)


def test_note_insertion_preserves_original_bytes_and_roundtrips():
    text = source(ROOT)
    patch = note()
    assert load_record(Patch, patch.canonical_bytes()) == patch
    after = apply(text, patch)
    n = objects(schematic(after))[NEW_ID]
    assert after[:n.start].removesuffix("\n  ") + after[n.end:].removeprefix("\n") == text
    with pytest.raises(ValueError, match="already exists"):
        apply(after, patch)


def test_shared_definition_value_and_instance_remap():
    text = source(CHILD)
    after = apply(text, field_patch())
    before_obj = objects(schematic(text))[SYMBOL]
    prop = next(p for p in before_obj.children("property") if p.atom(1).value == "Value")
    val = prop.atom(2)
    assert after == text[:val.start] + '"22k"' + text[val.end:]
    inst = objects(schematic(after))[SYMBOL].one("instances").one("project")
    paths = inst.children("path")
    assert [p.one("reference").atom(1).value for p in paths] == ["R1", "R3"]
    path = tuple(UUID(p) for p in paths[1].atom(1).value.strip("/").split("/"))
    remap = SetReference(target=target_for(CHILD, after, SYMBOL), project="fixture",
                         instance_path=path, reference="R9")
    remapped = apply(after, Patch(file=CHILD, operations=(remap,)))
    assert remapped == after.replace('(reference "R3")', '(reference "R9")')
    with pytest.raises(ValueError, match="changed"):
        apply(after, field_patch())


def test_move_replace_delete():
    text = source(ROOT)
    target = target_for(ROOT, text, NOTE)
    moved = apply(text, Patch(file=ROOT, operations=(Move(
        target=target, x_mm=Decimal("5"), y_mm=Decimal("6"), angle_deg=Decimal(0)),)))
    assert "(at 5 6 0)" in moved
    target = target_for(ROOT, moved, NOTE)
    node = objects(schematic(moved))[NOTE]
    replacement = moved[node.start:node.end].replace("HUMAN_ROOT", "EDITED")
    replaced = apply(moved, Patch(file=ROOT, operations=(Replace(
        target=target, fragment=replacement),)))
    target = target_for(ROOT, replaced, NOTE)
    deleted = apply(replaced, Patch(file=ROOT, operations=(Delete(target=target),)))
    assert NOTE not in objects(schematic(deleted))


def test_graphical_rebase_commit_and_exact_rollback(project):
    editor = Editor(project, ROOT, FixtureOracle())
    baseline = editor.capture()
    path = project / ROOT
    human = path.read_text().replace("HUMAN_ROOT", "NEW HUMAN NOTE")
    path.write_text(human)
    plan = editor.prepare(baseline, note())
    assert plan.rebased and not plan.connectivity_changed
    assert path.read_text() == human
    editor.commit(plan)
    assert "NEW HUMAN NOTE" in path.read_text()
    assert "new note" in path.read_text()
    editor.rollback(plan)
    assert path.read_text() == human


def test_external_semantic_edit_blocks(project):
    editor = Editor(project, ROOT, FixtureOracle())
    baseline = editor.capture()
    path = project / CHILD
    path.write_text(path.read_text().replace('"10k"', '"15k"'))
    with pytest.raises(Conflict, match="semantic"):
        editor.prepare(baseline, note())


def test_stale_plan_and_rollback_never_overwrite(project):
    editor = Editor(project, ROOT, FixtureOracle())
    baseline = editor.capture()
    plan = editor.prepare(baseline, note())
    path = project / CHILD
    original = path.read_bytes()
    path.write_bytes(original + b"\n")
    with pytest.raises(Conflict, match="changed"):
        editor.commit(plan)
    path.write_bytes(original)
    editor.commit(plan)
    path.write_bytes(original + b"\n")
    with pytest.raises(Conflict, match="changed"):
        editor.rollback(plan)
    assert "new note" in (project / ROOT).read_text()


def test_netlist_change_needs_explicit_review(project):
    editor = Editor(project, ROOT, FixtureOracle())
    plan = editor.prepare(editor.capture(), field_patch())
    assert plan.connectivity_changed
    with pytest.raises(Conflict, match="review"):
        editor.commit(plan)
    editor.commit(plan, accept_netlist_change=True)
    assert '"22k"' in (project / CHILD).read_text()
    editor.rollback(plan)
    assert (project / CHILD).read_bytes() == (FIXTURE / CHILD).read_bytes()


def test_gui_lock_and_unsafe_hierarchy(project):
    editor = Editor(project, ROOT, FixtureOracle())
    lock = project / "~fixture.kicad_sch.lck"
    lock.write_text("locked")
    with pytest.raises(Conflict, match="Close KiCad"):
        editor.capture()
    lock.unlink()
    path = project / ROOT
    path.write_text(path.read_text().replace('"channel.kicad_sch"', '"../external.kicad_sch"'))
    with pytest.raises(ValueError):
        editor.capture()


def test_native_xml_read(tmp_path):
    xml = tmp_path / "net.xml"
    xml.write_text('''<export><components>
    <comp ref="R1"><value>10k</value><sheetpath tstamps="/a/"/><tstamps>id</tstamps></comp>
    <comp ref="R3"><value>10k</value><sheetpath tstamps="/b/"/><tstamps>id</tstamps></comp>
    </components><nets><net code="1" name="A"><node ref="R1" pin="1"/></net>
    <net code="2" name="B"><node ref="R3" pin="1"/></net></nets></export>''')
    first = read_netlist(xml)
    assert len(first.components) == 2
    assert first.nets == (("A", (("R1", "1"),)), ("B", (("R3", "1"),)))
    xml.write_text(xml.read_text().replace('code="1"', 'code="99"'))
    assert first.digest == read_netlist(xml).digest
    xml.write_text(xml.read_text().replace('ref="R3" pin="1"', 'ref="R1" pin="1"'))
    with pytest.raises(ValueError, match="membership"):
        read_netlist(xml)


def test_real_kicad_graphical_resume_and_shared_value(project):
    cli = shutil.which("kicad-cli")
    if not cli or subprocess.run([cli, "--version"], capture_output=True,
                                 text=True, check=True).stdout.strip() != KICAD_VERSION:
        pytest.skip(f"Requires native KiCad {KICAD_VERSION}")
    editor = Editor(project, ROOT, KiCadCLI(cli))
    baseline = editor.capture()
    assert len(baseline.check.netlist.components) == 4
    path = project / ROOT
    path.write_text(path.read_text().replace("HUMAN_ROOT", "NEW HUMAN NOTE"))
    plan = editor.prepare(baseline, note())
    assert plan.rebased and not plan.connectivity_changed
    editor.commit(plan, accept_erc_violations=True)
    assert "NEW HUMAN NOTE" in path.read_text()
    value = editor.prepare(editor.capture(), field_patch())
    assert value.connectivity_changed
    assert value.before_check.netlist.nets == value.after_check.netlist.nets
    assert sum("22k" in repr(c) for c in value.after_check.netlist.components) == 2
    assert value.after_check.erc_status in ("clean", "violations")
