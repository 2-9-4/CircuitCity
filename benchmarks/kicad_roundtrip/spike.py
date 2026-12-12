#!/usr/bin/env python3
"""Issue #1 experimental harness; Python 3.10+, no mandatory dependencies."""
import argparse
from collections import Counter
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET

MARK = "CC_SPIKE_ADDED_NOTE"
TOKEN = re.compile(r'\s+|"(?:\\.|[^"\\])*"|[()]|[^\s()"]+', re.DOTALL)
NATIVE = {".kicad_sch", ".kicad_pcb", ".kicad_pro", ".kicad_sym",
          ".kicad_mod", ".kicad_dru", ".kicad_wks"}

def tokens(s):
    pos = 0
    for m in TOKEN.finditer(s):
        if m.start() != pos:
            raise ValueError("Malformed S-expression at offset " + str(pos))
        pos = m.end()
        if not m.group().isspace():
            yield m.group(), m.start(), m.end()
    if pos != len(s):
        raise ValueError("Trailing malformed token")

def children(s):
    """Return (tokens, start, end) for immediate root child expressions."""
    depth = 0
    root = None
    closed = False
    buf = []
    for tok, start, end in tokens(s):
        if closed:
            raise ValueError("Trailing data after root")
        if tok == "(":
            if depth == 1:
                begin, buf = start, []
            depth += 1
        if depth >= 2:
            buf.append(tok)
        if tok == ")":
            if depth == 2:
                yield tuple(buf), begin, end
            depth -= 1
            if depth < 0:
                raise ValueError("Unexpected closing parenthesis")
            if depth == 0:
                closed = True
        elif depth == 1 and tok != "(":
            if root is not None:
                raise ValueError("Unexpected root atom")
            root = tok
        elif depth == 0:
            raise ValueError("Expected root list")
    if depth or not closed or root is None:
        raise ValueError("Incomplete root")

def quoted(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'

def note_parts(s):
    return [t for t, _, _ in children(s) if t[:3] == ("(", "text", quoted(MARK))]

def add_note(s):
    if [t for t, _, _ in list(tokens(s))[:2]] != ["(", "kicad_sch"]:
        raise ValueError("Expected schematic root")
    list(children(s))  # reject malformed inputs before finding root end
    if note_parts(s):
        raise ValueError("Benchmark marker already exists")
    pos = s.rfind(")")
    note = ('\n  (text ' + quoted(MARK) + ' (at 180 35 0)'
            ' (effects (font (size 1.27 1.27)))'
            ' (uuid "' + str(uuid.uuid4()) + '"))\n')
    return s[:pos] + note + s[pos:]

def compare(before, after):
    a = Counter(t for t, _, _ in children(before))
    b = Counter(t for t, _, _ in children(after))
    added, removed = b - a, a - b
    notes = note_parts(after)
    return {
        "unrelated_objects_preserved": not removed and sum(added.values()) == 1
            and len(notes) == 1 and added[notes[0]] == 1,
        "removed": dict(Counter(t[1] for t in removed.elements())),
        "added": dict(Counter(t[1] for t in added.elements())),
        "note_count": len(notes),
    }

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def manifest(root):
    return {str(p.relative_to(root)): digest(p) for p in sorted(root.rglob("*"))
            if p.is_file() and (p.suffix in NATIVE or p.name in
                                ("sym-lib-table", "fp-lib-table", "design-block-lib-table"))}

def read_native(p):
    return p.read_bytes().decode("utf-8")

def write_native(p, s):
    p.write_bytes(s.encode("utf-8"))

def command(args, cwd, log):
    start = time.monotonic()
    try:
        result = subprocess.run([str(a) for a in args], cwd=cwd,
                                capture_output=True, text=True, errors="replace", timeout=120)
        data = {"argv": [str(a) for a in args], "code": result.returncode,
                "stdout": result.stdout, "stderr": result.stderr}
    except (OSError, subprocess.TimeoutExpired) as e:
        data = {"argv": [str(a) for a in args], "code": None, "error": str(e)}
    data["seconds"] = round(time.monotonic() - start, 3)
    log.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data

def netlist(path):
    root = ET.parse(path).getroot()
    if root.find("components") is None or root.find("nets") is None:
        raise ValueError("Missing netlist sections")
    components = sorted((c.get("ref", ""), c.findtext("value", ""),
                         c.findtext("footprint", ""),
                         tuple(sorted((c.find("sheetpath").attrib if c.find("sheetpath") is not None else {}).items())),
                         c.findtext("tstamps", "")) for c in root.findall("./components/comp"))
    nets = sorted((n.get("name", ""), tuple(sorted((p.get("ref", ""), p.get("pin", ""))
                   for p in n.findall("node")))) for n in root.findall("./nets/net"))
    return {"components": components, "nets": nets}

def fixture_check(n):
    refs = [c[0] for c in n["components"]]
    paths = {c[3] for c in n["components"]}
    pins = Counter((ref, pin) for _, nodes in n["nets"] for ref, pin in nodes)
    # Two instances of a two-resistor series circuit, with independent nets.
    actual = {frozenset(nodes) for _, nodes in n["nets"]}
    expected = set()
    for a, b in [("R1", "R2"), ("R3", "R4")]:
        expected.update([frozenset([(a, "1")]), frozenset([(a, "2"), (b, "1")]),
                         frozenset([(b, "2")])])
    return {"references": refs, "distinct_sheet_paths": len(paths),
            "expected_connectivity": sorted(refs) == ["R1","R2","R3","R4"]
            and len(paths) == 2 and actual == expected and len(n["nets"]) == 6
            and all(pins[(ref, pin)] == 1 for ref in refs for pin in ("1","2"))}

def checks(cli, root, name, evidence):
    evidence.mkdir()
    sch = root / (name + ".kicad_sch")
    pcb = root / (name + ".kicad_pcb")
    xml = evidence / "netlist.xml"
    out = {}
    out["netlist"] = command([cli, "sch", "export", "netlist", "--format", "kicadxml",
                             "-o", xml, sch], root, evidence / "netlist.log.json")
    for kind, sub, file in [("erc", "sch", sch), ("drc", "pcb", pcb)]:
        if not file.exists():
            out[kind] = {"status": "not_run", "reason": "missing input"}
            continue
        report = evidence / (kind + ".json")
        argv = [cli, sub, kind, "--format", "json", "--severity-all",
                "--exit-code-violations", "-o", report]
        if kind == "drc":
            argv += ["--schematic-parity"]
        result = command(argv + [file], root, evidence / (kind + ".log.json"))
        out[kind] = result
        try:
            json.loads(report.read_text(encoding="utf-8"))
            result["status"] = {0: "clean", 5: "violations"}.get(result["code"], "execution_failed")
        except (OSError, ValueError):
            result["status"] = "execution_failed"
    if out["netlist"]["code"] == 0:
        try:
            out["connectivity"] = netlist(xml)
        except (OSError, ValueError, ET.ParseError) as e:
            out["netlist_error"] = str(e)
    return out

def apply_backend(backend, path):
    if backend == "direct":
        write_native(path, add_note(read_native(path)))
    elif backend == "sch-api":
        import kicad_sch_api as ksa
        sch = ksa.load_schematic(str(path))
        sch.texts.add(MARK, position=(180, 35), size=1.27, rotation=0.0)
        sch.save(str(path))
    else:
        raise ValueError(backend)

def run(args):
    source = args.project.resolve()
    out = args.output.resolve()
    if out.exists() or source == out or source in out.parents or out in source.parents:
        raise ValueError("Use a fresh output directory outside the fixture tree")
    if not args.name or Path(args.name).name != args.name or args.name in (".", ".."):
        raise ValueError("Name must be a filename stem")
    if not source.is_dir() or not (source / (args.name + ".kicad_sch")).is_file():
        raise ValueError("Missing root schematic")
    if any(p.is_symlink() for p in source.rglob("*")):
        raise ValueError("Use a self-contained fixture without symlinks")
    if any(source.rglob("*.lck")):
        raise ValueError("Close KiCad before benchmarking")
    if not re.fullmatch(r"10\.0\.\d+", args.version):
        raise ValueError("Pass an exact KiCad 10.0 patch version")
    cli = shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    ver = subprocess.run([cli, "--version"], capture_output=True, text=True, timeout=15, check=True).stdout.strip()
    if ver != args.version:
        raise ValueError("Expected " + args.version + ", got " + ver)
    out.mkdir(parents=True)
    initial = manifest(source)
    def copy(name):
        dst = out / name / "project"
        dst.parent.mkdir()
        shutil.copytree(source, dst)
        return dst
    base = copy("baseline")
    report = {"version": ver, "source_hashes": initial, "backends": {}}
    report["baseline"] = checks(cli, base, args.name, base.parent / "evidence")
    baseline = report["baseline"].get("connectivity")
    report["fixture"] = fixture_check(baseline) if baseline else {"expected_connectivity": False}
    for backend in args.backends:
        dst = copy(backend)
        target = dst / (args.name + ".kicad_sch")
        before = read_native(target)
        rec = report["backends"][backend] = {}
        try:
            if backend == "sch-api":
                rec["package_version"] = importlib.metadata.version("kicad-sch-api")
            start = time.monotonic()
            apply_backend(backend, target)
            rec["edit_seconds"] = round(time.monotonic() - start, 4)
            after = read_native(target)
            rec.update(compare(before, after))
            rec["marker_only_byte_insertion"] = False
            for t, lo, hi in children(after):
                if t[:3] == ("(", "text", quoted(MARK)):
                    # This flag is informational; allow whitespace immediately surrounding new node.
                    rec["marker_only_byte_insertion"] = (after[:lo].rstrip() + after[hi:].lstrip()
                        == before[:before.rfind(")")].rstrip() + before[before.rfind(")"):].lstrip())
            rec["checks"] = checks(cli, dst, args.name, dst.parent / "evidence")
            current = manifest(dst)
            rec["changed_native_files"] = sorted(k for k in initial.keys() | current.keys()
                                                if initial.get(k) != current.get(k))
            rec["same_connectivity"] = baseline is not None and baseline == rec["checks"].get("connectivity")
            rec["note_edit_pass"] = (report["fixture"]["expected_connectivity"]
                and rec["unrelated_objects_preserved"] and rec["same_connectivity"]
                and rec["changed_native_files"] == [target.name])
        except Exception as e:
            rec["error"] = type(e).__name__ + ": " + str(e)
            rec["note_edit_pass"] = False
    report["source_unchanged"] = manifest(source) == initial
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(out / "report.json")
    return 0 if report["source_unchanged"] and all(x.get("note_edit_pass") for x in report["backends"].values()) else 1

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path, help="Closed, self-contained fixture directory")
    p.add_argument("output", type=Path, help="Fresh output directory outside fixture")
    p.add_argument("--name", default="fixture", help="Root schematic/board stem")
    p.add_argument("--version", required=True, help="Exact installed KiCad 10.0.x")
    p.add_argument("--cli", default="kicad-cli")
    p.add_argument("--backends", nargs="+", choices=["direct", "sch-api"], default=["direct"])
    args = p.parse_args()
    if len(set(args.backends)) != len(args.backends):
        p.error("Duplicate backend")
    try:
        return run(args)
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        print(str(e), file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
