from dataclasses import replace
import json

import pytest

from circuitcity.parts.evidence import EvidenceCache, PartIdentity, Source
from circuitcity.parts.library import Bundle, LibraryCache

SYM = b'(kicad_symbol_lib (version 20231120) (symbol "ABC" (symbol "ABC_1_1" (pin passive line (name "IN") (number "1")) (pin passive line (name "GND") (number "2")) (pin passive line (name "EP") (number "3")))))'
FP = b'(footprint "QFN" (pad "1" smd rect (at 0 0) (size 1 1)) (pad "2" smd rect (at 2 0) (size 1 1)) (pad "3" smd rect (at 1 0) (size 1 1)))'


def test_exact_variant_and_review_gate(tmp_path):
    part = PartIdentity("Example", "ABC-EP")
    page = "ABC-EP QFN-3 pin 1 IN pin 2 GND pad 3 EP"
    cache = EvidenceCache(tmp_path, extractor=lambda _: [page])
    sid = cache.upload(part, Source("Example", "https://example.com/ds.pdf", "datasheet"),
                       b"%PDF-1.4 fixture")
    lib = LibraryCache(cache, tmp_path)
    bundle = Bundle(part, sid, "QFN-3", "ABC", "QFN", SYM, FP, "local fixture")
    assert lib.check(bundle).reasons == ("BLOCKED_MISSING_DATASHEET",)
    cache.verify_applicability(part, sid, page=1, quote="ABC-EP",
                               reviewer="human", rationale="exact variant")
    assert lib.check(bundle).reasons == ("BLOCKED_MISSING_EVIDENCE:package",)
    for name, value in [("package", "QFN-3"),
                        ("pin_map", json.dumps({"1":"IN","2":"GND","3":"EP"}))]:
        fid = cache.propose_fact(part, sid, name=name, value=value, page=1,
            locator="drawing", quote=page, conditions="exact variant", proposed_by="model")
        cache.verify_fact(fid, "human")
    assert lib.check(bundle).reasons == ("VISUAL_REVIEW_REQUIRED",)
    kwargs = dict(reviewer="reviewer", rationale="Compared package drawing, pin 1 and EP; polarity N/A",
                  geometry=True, orientation=True, exposed_pad=True, polarity=True)
    with pytest.raises(ValueError):
        lib.review(bundle, **{**kwargs, "orientation": False})
    lib.review(bundle, **kwargs)
    assert lib.require(bundle) == bundle.key
    assert LibraryCache(cache, tmp_path).check(bundle).status == "eligible"
    assert lib.check(replace(bundle, part=PartIdentity("Example", "ABC-NOEP"))).status == "blocked"
    assert lib.check(replace(bundle, package="QFN-2")).reasons == ("PACKAGE_MISMATCH",)
    assert lib.check(replace(bundle, symbol=SYM.replace(b'"IN"', b'"OUT"'))).reasons == ("PIN_MAP_MISMATCH",)
    assert lib.check(replace(bundle, footprint=FP.replace(b'(pad "3"', b'(pad "4"'))).reasons == ("PAD_MAP_MISMATCH",)
    assert lib.check(replace(bundle, footprint=FP.replace(b"(at 0 0)", b"(at 0 1)"))).reasons == ("VISUAL_REVIEW_REQUIRED",)
    assert lib.check(bundle, required=("max_voltage",)).status == "blocked"
    next(lib.blobs.glob("*.kicad_mod")).unlink()
    assert lib.check(bundle).reasons == ("CORRUPT_ASSET_CACHE",)


def test_native_commit_boundary_and_persistent_manifest(tmp_path):
    import shutil

    from circuitcity.cad.schematic import Patch, Replace, objects, schematic, target_for
    from circuitcity.cad.transaction import Editor
    from test_native_schematic import CHILD, FIXTURE, ROOT, SYMBOL, FixtureOracle, note

    project = tmp_path / "project"
    shutil.copytree(FIXTURE, project)
    part = PartIdentity("Example", "R-EXACT")
    page = "R-EXACT 0805 pin 1 and pin 2 unnamed"
    evidence = EvidenceCache(tmp_path, extractor=lambda _: [page])
    sid = evidence.upload(part, Source("Example", "https://example.com/r.pdf", "datasheet"),
                          b"%PDF-1.4 fixture")
    evidence.verify_applicability(part, sid, page=1, quote="R-EXACT",
                                  reviewer="human", rationale="exact ordering code")
    for name, value in [("package", "0805"), ("pin_map", '{"1":"","2":""}')]:
        fid = evidence.propose_fact(part, sid, name=name, value=value, page=1,
            locator="drawing", quote=page, conditions="exact variant", proposed_by="model")
        evidence.verify_fact(fid, "human")
    child = project / CHILD
    text = child.read_text()
    definition = schematic(text).one("lib_symbols").one("symbol")
    native_symbol = ("(kicad_symbol_lib " + text[definition.start:definition.end]
                     .replace('"Device:R"', '"R"', 1) + ")").encode()
    # Actual native symbol from the committed KiCad fixture, synthetic footprint
    # and datasheet for gate behavior, not a real approved resistor.
    footprint = b'(footprint "R_TEST" (pad "1" smd rect (at -1 0) (size 1 1)) (pad "2" smd rect (at 1 0) (size 1 1)))'
    bundle = Bundle(part, sid, "0805", "R", "R_TEST", native_symbol, footprint, "fixture")
    cache = LibraryCache(evidence, tmp_path)
    key = cache.review(bundle, reviewer="human", rationale="fixture only",
                       geometry=True, orientation=True, exposed_pad=True, polarity=True)
    reopened = LibraryCache(evidence, tmp_path)
    assert reopened.load(key) == (bundle, ())
    (project / "CircuitCity.pretty").mkdir()
    fp = project / "CircuitCity.pretty" / "R_TEST.kicad_mod"
    fp.write_bytes(footprint)
    (project / "fp-lib-table").write_text(
        '(fp_lib_table (lib (name "CircuitCity") (type "KiCad") '
        '(uri "${KIPRJMOD}/CircuitCity.pretty") (options "") (descr "")))')
    node = objects(schematic(text))[SYMBOL]
    fragment = text[node.start:node.end].replace("Resistor_SMD:R_0805_2012Metric",
                                                "CircuitCity:R_TEST")
    fragment = fragment[:-1] + ('(property "Manufacturer" "Example")'
                               '(property "MPN" "R-EXACT")'
                               f'(property "CircuitCity Bundle" "{key}"))')
    patch = Patch(file=CHILD, operations=(Replace(target=target_for(CHILD, text, SYMBOL),
                                                fragment=fragment),))
    unconfigured = Editor(project, ROOT, FixtureOracle())
    with pytest.raises(ValueError, match="reviewed bundle"):
        unconfigured.prepare(unconfigured.capture(), patch)
    editor = Editor(project, ROOT, FixtureOracle(), library_cache=reopened)
    plan = editor.prepare(editor.capture(), patch)
    editor.commit(plan)
    assert "R-EXACT" in child.read_text()
    # Native asset corruption blocks even an otherwise graphical transaction.
    fp.write_bytes(footprint + b" ")
    with pytest.raises(ValueError, match="Project footprint differs"):
        editor.prepare(editor.capture(), note())
    fp.write_bytes(footprint)
    staged = editor.prepare(editor.capture(), note())
    next(reopened.blobs.glob("*.kicad_sym")).unlink()
    with pytest.raises(OSError):
        editor.commit(staged)


def test_extract_selected_native_symbol_without_other_definitions(tmp_path):
    from circuitcity.parts.library import local_bundle, symbol_pins

    sym = tmp_path / "library.kicad_sym"
    sym.write_bytes(SYM[:-1] + b'(symbol "UNRELATED" (pin passive line (name "X") (number "9"))))')
    fp = tmp_path / "QFN.kicad_mod"
    fp.write_bytes(FP)
    bundle = local_bundle(PartIdentity("Example", "ABC-EP"), "source", "QFN-3",
        symbol_path=sym, symbol_name="ABC", footprint_path=fp, footprint_name="QFN",
        origin="local library")
    assert b"UNRELATED" not in bundle.symbol
    assert symbol_pins(bundle.symbol, "ABC") == {"1": "IN", "2": "GND", "3": "EP"}
    assert bundle.footprint == FP
    with pytest.raises(ValueError):
        local_bundle(bundle.part, "source", "QFN-3", symbol_path=sym, symbol_name="MISSING",
                     footprint_path=fp, footprint_name="QFN", origin="local")
