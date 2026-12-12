#!/usr/bin/env python3
"""Inspect unrelated rewrites and test a shared-definition value edit.

Run against a completed note benchmark directory, not a live project.
"""
import argparse
from collections import Counter
import difflib
import json
from pathlib import Path
import shutil
import subprocess
import sys

from spike import children, tokens, quoted, read_native, write_native, manifest, checks, fixture_check

def uuid_of(obj):
    # Objects such as (text "note" ...) have positional atoms before fields.
    # The root schematic parser rejects these, so scan depth locally.
    seq = [t for t, _, _ in tokens(obj)]
    depth = 0
    fields = []
    for i, t in enumerate(seq):
        if t == "(":
            if depth == 1 and seq[i+1:i+2] == ["uuid"] and seq[i+3:i+4] == [")"]:
                fields.append(seq[i+2].strip('"'))
            depth += 1
        elif t == ")":
            depth -= 1
    return fields[0] if len(fields) == 1 else None

def object_index(s):
    result = {}
    for t, lo, hi in children(s):
        obj = s[lo:hi]
        uid = uuid_of(obj)
        if uid is not None:
            key = (t[1], uid)
            if key in result:
                raise ValueError("Duplicate object identity: " + repr(key))
            result[key] = t
    return result

def inspect_changes(before, after):
    a, b = object_index(before), object_index(after)
    changes = []
    for kind, uid in sorted(a.keys() | b.keys()):
        key = (kind, uid)
        if a.get(key) == b.get(key):
            continue
        changes.append({
            "type": kind, "uuid": uid,
            "status": "changed" if key in a and key in b else "removed" if key in a else "added",
            "token_diff": list(difflib.unified_diff(a.get(key, ()), b.get(key, ()),
                                                fromfile="before", tofile="after", lineterm=""))
        })
    # Include changes to objects without UUIDs, e.g. file headers and libraries.
    def anonymous(s):
        return Counter(t for t, lo, hi in children(s) if uuid_of(s[lo:hi]) is None)
    x, y = anonymous(before), anonymous(after)
    return {"uuid_objects": changes,
            "anonymous_removed": [list(t) for t in (x-y).elements()],
            "anonymous_added": [list(t) for t in (y-x).elements()]}

def patch_symbol_value(s, uid, old, new):
    matches = [(lo, hi) for t, lo, hi in children(s)
               if t[1] == "symbol" and uuid_of(s[lo:hi]) == uid]
    if len(matches) != 1:
        raise ValueError("Expected one symbol definition for " + uid)
    lo, hi = matches[0]
    obj = s[lo:hi]
    props = [(a, b) for t, a, b in children(obj)
             if t[:3] == ("(", "property", '"Value"')]
    if len(props) != 1:
        raise ValueError("Expected one Value property")
    a, b = props[0]
    parts = list(tokens(obj[a:b]))
    value, start, end = parts[3]
    if value != quoted(old):
        raise ValueError("Value precondition failed: " + value)
    start, end = lo+a+start, lo+a+end
    return s[:start] + quoted(new) + s[end:]

def run(args):
    previous, output = args.previous.resolve(), args.output.resolve()
    if output.exists() or previous == output or previous in output.parents or output in previous.parents:
        raise ValueError("Use a fresh output directory outside the earlier run")
    old_report = json.loads((previous / "report.json").read_text())
    source = previous / "baseline" / "project"
    initial = manifest(source)
    if initial != old_report["source_hashes"]:
        raise ValueError("Baseline no longer matches the original source hashes")
    if any(p.is_symlink() or p.name.endswith(".lck") for p in source.rglob("*")):
        raise ValueError("Fixture must be self-contained and closed")
    root = Path(args.name + ".kicad_sch")
    child = Path(args.child)
    if root.name != str(root) or child.name != str(child) or child.suffix != ".kicad_sch":
        raise ValueError("Supply simple root and child filenames")
    cli = shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    version = subprocess.run([cli, "--version"], capture_output=True, text=True,
                             check=True, timeout=15).stdout.strip()
    if version != old_report["version"]:
        raise ValueError("KiCad version differs from previous run")
    baseline = old_report["baseline"]["connectivity"]
    if not old_report["fixture"]["expected_connectivity"] or not fixture_check({"components": [(c[0], c[1], c[2], tuple(tuple(x) for x in c[3]), c[4]) for c in baseline["components"]], "nets": [(name, [tuple(node) for node in nodes]) for name, nodes in baseline["nets"]]})["expected_connectivity"]:
        raise ValueError("Expected repeated-sheet fixture did not pass")
    selected = [c for c in baseline["components"] if c[0] == args.ref]
    if len(selected) != 1:
        raise ValueError("Reference is missing or ambiguous")
    _, old, _, _, uid = selected[0]
    if not uid or args.value == old:
        raise ValueError("Missing symbol UUID or unchanged value")
    shared = sorted(c[0] for c in baseline["components"] if c[4] == uid)
    if len(shared) != 2 or any(c[1] != old for c in baseline["components"] if c[4] == uid):
        raise ValueError("Expected two instances of one physical definition")
    output.mkdir(parents=True)
    before = read_native(source / root)
    diagnostic = {}
    for backend in old_report["backends"]:
        if backend not in ("direct", "sch-api"):
            continue
        path = previous / backend / "project" / root
        if path.is_file():
            diagnostic[backend] = inspect_changes(before, read_native(path))
    (output / "note-object-diffs.json").write_text(json.dumps(diagnostic, indent=2))
    dst = output / "project"
    shutil.copytree(source, dst)
    target = dst / child
    original = read_native(target)
    patched = patch_symbol_value(original, uid, old, args.value)
    write_native(target, patched)
    result = checks(cli, dst, args.name, output / "evidence")
    expected = {"components": [[c[0], args.value if c[4] == uid else c[1], *c[2:]]
                               for c in baseline["components"]], "nets": baseline["nets"]}
    actual = result.get("connectivity")
    # JSON canonicalization accounts for tuples from XML vs lists in report.json.
    matched = json.dumps(expected, sort_keys=True) == json.dumps(actual, sort_keys=True)
    current = manifest(dst)
    changed = sorted(k for k in initial.keys() | current.keys() if initial.get(k) != current.get(k))
    source_unchanged = manifest(source) == initial
    passed = matched and changed == [str(child)] and source_unchanged
    report = {"version": version, "definition_uuid": uid, "affected_refs": shared,
              "old_value": old, "new_value": args.value, "changed_native_files": changed,
              "expected_netlist_match": matched, "source_unchanged": source_unchanged,
              "value_edit_pass": passed, "checks": result,
              "note_diff_file": "note-object-diffs.json"}
    (output / "report.json").write_text(json.dumps(report, indent=2))
    print(output / "report.json")
    return 0 if passed else 1

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous", type=Path, help="Earlier benchmark output containing report.json")
    p.add_argument("output", type=Path)
    p.add_argument("--name", default="fixture")
    p.add_argument("--child", default="channel.kicad_sch")
    p.add_argument("--ref", default="R1")
    p.add_argument("--value", default="22k")
    p.add_argument("--cli", default="kicad-cli")
    try:
        return run(p.parse_args())
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as e:
        print(str(e), file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
