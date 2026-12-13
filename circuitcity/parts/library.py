"""Fail-closed local KiCad library qualification for an exact manufacturer MPN.

The reviewed datasheet facts establish expected pin names/numbers and package.
A separate trusted review binds visual geometry/orientation to immutable native
assets. This module never downloads, applies a schematic edit or approves itself.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
from uuid import uuid4

from circuitcity.cad.sexpr import Node, parse
from circuitcity.cad.schematic import objects, schematic
from circuitcity.parts.evidence import EvidenceCache, PartIdentity
from circuitcity.storage.workspace import default_knowledge_root

MAX_ASSET = 2 * 1024 * 1024
MAX_LIBRARY = 32 * 1024 * 1024
REQUIRED = ("package", "pin_map")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(data: object) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _node(data: bytes, tag: str) -> Node:
    if not data or len(data) > MAX_ASSET:
        raise ValueError("Missing or oversized native asset")
    root = parse(data.decode("utf-8"))
    if root.tag != tag:
        raise ValueError(f"Expected native {tag}")
    return root


def symbol_definition(data: bytes, symbol_name: str) -> Node:
    root = _node(data, "kicad_symbol_lib")
    matches = [n for n in root.children("symbol") if n.atom(1).value == symbol_name]
    if len(matches) != 1:
        raise ValueError("Exact native symbol required")
    symbol = matches[0]
    if symbol.children("extends"):
        raise ValueError("Inherited symbols must be resolved before qualification")
    return symbol


def symbol_pins(data: bytes, symbol_name: str) -> dict[str, str]:
    symbol = symbol_definition(data, symbol_name)
    pins: dict[str, str] = {}
    for unit in (symbol, *symbol.children("symbol")):
        if unit.children("symbol") and unit is not symbol:
            raise ValueError("Unsupported nested symbol units")
        for pin in unit.children("pin"):
            number = pin.one("number").atom(1).value
            name = pin.one("name").atom(1).value
            if not number or (number in pins and pins[number] != name):
                raise ValueError("Empty or conflicting symbol pin")
            pins[number] = name
    if not pins:
        raise ValueError("Missing symbol pins")
    return pins


def local_symbol_asset(path: Path, name: str) -> bytes:
    """Extract one original native symbol and library header, no regeneration."""
    with path.open("rb") as stream:
        data = stream.read(MAX_LIBRARY + 1)
    if len(data) > MAX_LIBRARY:
        raise ValueError("Oversized source symbol library")
    source = data.decode("utf-8")
    root = parse(source)
    if root.tag != "kicad_symbol_lib":
        raise ValueError("Expected native symbol library")
    matches = [n for n in root.children("symbol") if n.atom(1).value == name]
    if len(matches) != 1:
        raise ValueError("Exact native symbol required")
    header = [source[n.start:n.end] for n in root.children() if n.tag != "symbol"]
    selected = matches[0]
    asset = ("(kicad_symbol_lib\n" + "\n".join(header)
             + "\n" + source[selected.start:selected.end] + "\n)\n").encode()
    symbol_pins(asset, name)
    return asset


def local_bundle(part: PartIdentity, source_id: str, package: str, *,
                 symbol_path: Path, symbol_name: str, footprint_path: Path,
                 footprint_name: str, origin: str, model_path: Path | None = None) -> Bundle:
    """Trusted local importer; not a review. No network or converter execution."""
    with footprint_path.open("rb") as stream:
        footprint = stream.read(MAX_ASSET + 1)
    footprint_pads(footprint, footprint_name)
    model = None
    if model_path is not None:
        with model_path.open("rb") as stream:
            model = stream.read(32 * 1024 * 1024 + 1)
        if not model or len(model) > 32 * 1024 * 1024:
            raise ValueError("INVALID_MODEL_BYTES")
    return Bundle(part, source_id, package, symbol_name, footprint_name,
                  local_symbol_asset(symbol_path, symbol_name), footprint, origin, model)


def footprint_pads(data: bytes, footprint_name: str) -> set[str]:
    root = _node(data, "footprint")
    if root.atom(1).value != footprint_name:
        raise ValueError("Exact native footprint required")
    pads: set[str] = set()
    for pad in root.children("pad"):
        number, kind = pad.atom(1).value, pad.atom(2).value
        if kind == "np_thru_hole":
            if number:
                raise ValueError("Numbered non-plated mechanical pad")
            continue
        if not number:
            raise ValueError("Unnumbered electrical pad requires explicit mapping support")
        pads.add(number)
    if not pads:
        raise ValueError("Missing electrical pads")
    return pads


@dataclass(frozen=True)
class Bundle:
    part: PartIdentity
    source_id: str
    package: str
    symbol_name: str
    footprint_name: str
    symbol: bytes
    footprint: bytes
    origin: str
    model: bytes | None = None

    @property
    def key(self) -> str:
        return digest(_json([self.part.manufacturer, self.part.mpn, self.source_id,
                             self.package, self.symbol_name, self.footprint_name,
                             digest(self.symbol), digest(self.footprint), self.origin,
                             digest(self.model) if self.model is not None else None]).encode())


@dataclass(frozen=True)
class Decision:
    status: str
    reasons: tuple[str, ...] = ()
    bundle_key: str | None = None


class LibraryCache:
    def __init__(self, evidence: EvidenceCache, root: Path | None = None) -> None:
        self.evidence = evidence
        self.root = (root or default_knowledge_root()) / "libraries"
        self.blobs = self.root / "blobs"
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "reviews.sqlite3"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS reviews (
                bundle_key TEXT PRIMARY KEY, evidence_key TEXT NOT NULL,
                reviewer TEXT NOT NULL, rationale TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS bundles (
                bundle_key TEXT PRIMARY KEY, metadata TEXT NOT NULL)""")

    def _expected(self, bundle: Bundle, required: tuple[str, ...]) -> tuple[dict[str, str], str]:
        # Check the *specific* reviewed source used by this bundle, not an
        # unrelated valid revision. All required values must be unambiguous.
        with closing(self.evidence._db()) as db:
            source = db.execute("""SELECT s.hash FROM applicability a JOIN sources s
                ON a.source_id=s.id WHERE a.manufacturer=? AND a.mpn=? AND a.source_id=?
                AND s.kind='datasheet'""",
                (bundle.part.manufacturer, bundle.part.mpn, bundle.source_id)).fetchone()
            if source is None:
                raise ValueError("BLOCKED_MISSING_DATASHEET")
            pdf = self.evidence.blobs / (str(source["hash"]) + ".pdf")
            if not pdf.is_file() or digest(pdf.read_bytes()) != source["hash"]:
                raise ValueError("BLOCKED_MISSING_DATASHEET")
            rows = [dict(r) for r in db.execute("""SELECT * FROM facts WHERE
                manufacturer=? AND mpn=? AND source_id=? AND reviewer IS NOT NULL ORDER BY id""",
                (bundle.part.manufacturer, bundle.part.mpn, bundle.source_id))]
        values: dict[str, str] = {}
        selected = []
        for name in sorted(set(REQUIRED + required)):
            hits = [r for r in rows if r["name"] == name]
            if not hits:
                raise ValueError("BLOCKED_MISSING_EVIDENCE:" + name)
            if len({(r["value"], r["conditions"]) for r in hits}) != 1:
                raise ValueError("BLOCKED_CONFLICTING_EVIDENCE:" + name)
            values[name] = str(hits[0]["value"])
            selected.extend(hits)
        if bundle.package != values["package"]:
            raise ValueError("PACKAGE_MISMATCH")
        raw: Any = json.loads(values["pin_map"])
        if not isinstance(raw, dict) or not raw or any(
                not isinstance(k, str) or not k or not isinstance(v, str)
                for k, v in raw.items()):
            raise ValueError("INVALID_REVIEWED_PIN_MAP")
        return dict(raw), digest(_json(selected).encode())

    def _validate(self, bundle: Bundle, required: tuple[str, ...]) -> str:
        if not bundle.origin.strip() or not bundle.package.strip():
            raise ValueError("MISSING_ASSET_PROVENANCE")
        expected, key = self._expected(bundle, required)
        pins = symbol_pins(bundle.symbol, bundle.symbol_name)
        pads = footprint_pads(bundle.footprint, bundle.footprint_name)
        if pins != expected:
            raise ValueError("PIN_MAP_MISMATCH")
        if pads != set(expected):
            raise ValueError("PAD_MAP_MISMATCH")
        if bundle.model is not None and (not bundle.model or len(bundle.model) > 32*1024*1024):
            raise ValueError("INVALID_MODEL_BYTES")
        return key

    def _assets(self, bundle: Bundle) -> tuple[tuple[str, bytes], ...]:
        files = (("kicad_sym", bundle.symbol), ("kicad_mod", bundle.footprint))
        return files + (("step", bundle.model),) if bundle.model is not None else files

    def _cache(self, bundle: Bundle) -> None:
        for ext, data in self._assets(bundle):
            target = self.blobs / (digest(data) + "." + ext)
            if not target.exists():
                temp = self.blobs / (".tmp-" + uuid4().hex)
                try:
                    temp.write_bytes(data)
                    # Concurrent writers of identical content are harmless.
                    temp.replace(target)
                finally:
                    temp.unlink(missing_ok=True)
            if target.read_bytes() != data:
                raise ValueError("CORRUPT_ASSET_CACHE")

    def review(self, bundle: Bundle, *, reviewer: str, rationale: str,
               geometry: bool, orientation: bool, exposed_pad: bool, polarity: bool,
               required: tuple[str, ...] = ()) -> str:
        """Trusted human/reviewer boundary; all checks include explicit N/A review.

        Geometry and pin-1/polarity are not inferred from pin names. The reviewer
        must compare native drawings with the applicable manufacturer drawing.
        """
        if not reviewer.strip() or not rationale.strip() or not all(
                (geometry, orientation, exposed_pad, polarity)):
            raise ValueError("VISUAL_REVIEW_REQUIRED")
        key = self._validate(bundle, required)
        self._cache(bundle)
        metadata = _json({"manufacturer": bundle.part.manufacturer, "mpn": bundle.part.mpn,
                          "source_id": bundle.source_id, "package": bundle.package,
                          "symbol_name": bundle.symbol_name, "footprint_name": bundle.footprint_name,
                          "symbol": digest(bundle.symbol), "footprint": digest(bundle.footprint),
                          "origin": bundle.origin,
                          "model": digest(bundle.model) if bundle.model is not None else None,
                          "required": sorted(set(required))})
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT OR REPLACE INTO bundles VALUES (?,?)", (bundle.key, metadata))
            db.execute("INSERT OR REPLACE INTO reviews VALUES (?,?,?,?)",
                       (bundle.key, key, reviewer, rationale))
        return bundle.key

    def check(self, bundle: Bundle, *, required: tuple[str, ...] = ()) -> Decision:
        try:
            key = self._validate(bundle, required)
            with closing(sqlite3.connect(self.db)) as db:
                row = db.execute("SELECT evidence_key FROM reviews WHERE bundle_key=?",
                                 (bundle.key,)).fetchone()
            if row is None or row[0] != key:
                return Decision("blocked", ("VISUAL_REVIEW_REQUIRED",))
            for ext, data in self._assets(bundle):
                p = self.blobs / (digest(data) + "." + ext)
                if not p.is_file() or p.read_bytes() != data:
                    return Decision("blocked", ("CORRUPT_ASSET_CACHE",))
            return Decision("eligible", bundle_key=bundle.key)
        except (ValueError, OSError) as exc:
            return Decision("blocked", (str(exc),))

    def require(self, bundle: Bundle, *, required: tuple[str, ...] = ()) -> str:
        decision = self.check(bundle, required=required)
        if decision.bundle_key is None:
            raise ValueError("; ".join(decision.reasons))
        return decision.bundle_key


    def _blob(self, key: str, ext: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("Invalid asset digest")
        data = (self.blobs / (key + "." + ext)).read_bytes()
        if digest(data) != key:
            raise ValueError("CORRUPT_ASSET_CACHE")
        return data

    def load(self, key: str) -> tuple[Bundle, tuple[str, ...]]:
        """Recover the exact reviewed native bytes and additional required facts."""
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("Invalid bundle key")
        with closing(sqlite3.connect(self.db)) as db:
            row = db.execute("SELECT metadata FROM bundles WHERE bundle_key=?", (key,)).fetchone()
        if row is None:
            raise ValueError("UNKNOWN_REVIEWED_BUNDLE")
        m = json.loads(row[0])
        bundle = Bundle(PartIdentity(m["manufacturer"], m["mpn"]), m["source_id"],
                        m["package"], m["symbol_name"], m["footprint_name"],
                        self._blob(m["symbol"], "kicad_sym"), self._blob(m["footprint"], "kicad_mod"),
                        m["origin"], self._blob(m["model"], "step") if m["model"] else None)
        if bundle.key != key:
            raise ValueError("CORRUPT_BUNDLE_MANIFEST")
        required = tuple(str(x) for x in m["required"])
        self.require(bundle, required=required)
        return bundle, required


FIELDS = ("Manufacturer", "MPN", "CircuitCity Bundle")


def _selection(node: Node) -> dict[str, str]:
    fields: dict[str, str] = {}
    for p in node.children("property"):
        name = p.atom(1).value
        if name.casefold() in {x.casefold() for x in FIELDS}:
            if name not in FIELDS or name in fields:
                raise ValueError("Ambiguous exact-MPN fields")
            fields[name] = p.atom(2).value
    # Manufacturer alone is not necessarily a selected part.
    return fields if fields.get("MPN") or fields.get("CircuitCity Bundle") else {}


def check_native_selection(before: dict[str, bytes], after: dict[str, bytes],
                           cache: LibraryCache | None) -> None:
    """Enforce the canonical selection fields on every saved schematic transaction.

    Generic placeholders have no MPN or bundle field. Selected symbols must
    reference reviewed embedded definitions and a pinned project-local footprint.
    Human edits outside the harness are not prevented; a subsequent harness
    commit rechecks them. Noncanonical custom supplier fields are not inferred.
    """
    loaded: dict[str, Bundle] = {}
    for file, data in after.items():
        if not file.endswith(".kicad_sch"):
            continue
        root = schematic(data.decode("utf-8"))
        current = objects(root)
        previous = objects(schematic(before[file].decode("utf-8"))) if file in before else {}
        for uid, node in current.items():
            if node.tag != "symbol":
                continue
            fields = _selection(node)
            if not fields:
                if uid in previous and previous[uid].tag == "symbol" and _selection(previous[uid]):
                    raise ValueError("Cannot silently clear exact-MPN selection")
                continue
            if cache is None or any(not fields.get(x) for x in FIELDS):
                raise ValueError("Exact MPN requires reviewed bundle and configured library cache")
            key = fields["CircuitCity Bundle"]
            if key not in loaded:
                loaded[key] = cache.load(key)[0]
            bundle = loaded[key]
            if (fields["Manufacturer"], fields["MPN"]) != (bundle.part.manufacturer, bundle.part.mpn):
                raise ValueError("Selected exact MPN differs from reviewed bundle")
            lib_id = node.one("lib_id").atom(1).value
            if ":" not in lib_id or lib_id.split(":", 1)[1] != bundle.symbol_name:
                raise ValueError("Selected symbol differs from reviewed bundle")
            embedded = [n for n in root.one("lib_symbols").children("symbol")
                        if n.atom(1).value == lib_id]
            expected = symbol_definition(bundle.symbol, bundle.symbol_name)
            # KiCad embeds the library nickname in the top-level name only.
            if len(embedded) != 1 or embedded[0].key()[2:] != expected.key()[2:]:
                raise ValueError("Embedded symbol differs from reviewed bundle")
            name = bundle.footprint_name
            if not re.fullmatch(r"[A-Za-z0-9_.+-]+", name) or name in (".", ".."):
                raise ValueError("Unsupported footprint name")
            footprints = [p.atom(2).value for p in node.children("property")
                          if p.atom(1).value == "Footprint"]
            if footprints != ["CircuitCity:" + name]:
                raise ValueError("Selected footprint differs from reviewed bundle")
            table_data = after.get("fp-lib-table")
            if table_data is None:
                raise ValueError("Project-local footprint library table required")
            table = parse(table_data.decode("utf-8"))
            if table.tag != "fp_lib_table":
                raise ValueError("Invalid footprint library table")
            libs = [n for n in table.children("lib")
                    if n.one("name").atom(1).value == "CircuitCity"]
            if (len(libs) != 1 or libs[0].one("type").atom(1).value != "KiCad"
                    or libs[0].one("uri").atom(1).value != "${KIPRJMOD}/CircuitCity.pretty"):
                raise ValueError("Expected pinned project-local CircuitCity footprint library")
            if after.get("CircuitCity.pretty/" + name + ".kicad_mod") != bundle.footprint:
                raise ValueError("Project footprint differs from reviewed bundle")
