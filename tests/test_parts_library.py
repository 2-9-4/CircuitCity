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
