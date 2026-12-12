#!/usr/bin/env python3
"""Compare value-only board synchronization via direct patch, pcbnew, and GUI F8."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from spike import children, tokens, quoted, manifest, read_native, write_native, checks, command
from followup import inspect_changes, uuid_of

def fields(s):
    """Immediate child lists of an object, including objects with positional atoms."""
    depth = 0
    for t, lo, hi in tokens(s):
        if t == "(":
            if depth == 1:
                start = lo
            depth += 1
        elif t == ")":
            if depth == 2:
                yield tuple(x[0] for x in tokens(s[start:hi])), start, hi
            depth -= 1
            if depth < 0:
                raise ValueError("Malformed object")
    if depth != 0:
        raise ValueError("Unbalanced object")

def one_field(s, prefix):
    matches = [(t, lo, hi) for t, lo, hi in fields(s) if t[:len(prefix)] == prefix]
    if len(matches) != 1:
        raise ValueError("Missing/ambiguous field: " + repr(prefix))
    return matches[0]

def atom(s, prefix):
    t, _, _ = one_field(s, prefix)
    return t[len(prefix)].strip('"')

def patch_board(s, components, refs, old):
    """Match reference AND schematic path; only replace two Value tokens."""
    wanted = {c[0]: c for c in components if c[0] in refs}
    if set(wanted) != set(refs) or len(wanted) != len(refs):
        raise ValueError("Missing/ambiguous target components")
    edits, identities = [], {}
    for t, lo, hi in children(s):
        if t[1] != "footprint":
            continue
        obj = s[lo:hi]
        ref = atom(obj, ("(", "property", '"Reference"'))
        if ref not in wanted:
            continue
        if ref in identities:
            raise ValueError("Duplicate footprint reference: " + ref)
        c = wanted[ref]
        path = atom(obj, ("(", "path"))
        sheet_path = dict(c[3])["tstamps"]
        expected_suffix = sheet_path.rstrip("/") + "/" + c[4]
        if not path.endswith(expected_suffix):
            raise ValueError("Schematic identity mismatch for " + ref + ": " + path)
        uid = uuid_of(obj)
        if not uid or uid in {x["footprint_uuid"] for x in identities.values()}:
            raise ValueError("Missing/duplicate footprint UUID")
        _, a, z = one_field(obj, ("(", "property", '"Value"'))
        val, begin, end = list(tokens(obj[a:z]))[3]
        if val != quoted(old):
            raise ValueError("Unexpected PCB value for " + ref + ": " + val)
        edits.append((lo+a+begin, lo+a+end, quoted(c[1])))
        identities[ref] = {"footprint_uuid": uid, "schematic_path": path,
                           "old": old, "new": c[1]}
    if set(identities) != set(refs):
        raise ValueError("Missing target footprints")
    for a, z, value in sorted(edits, reverse=True):
        s = s[:a] + value + s[z:]
    return s, identities

def parity(result):
    m = re.search(r"Found (\d+) schematic parity issues?", result.get("drc", {}).get("stdout", ""))
    return int(m.group(1)) if m else None

def rule_lists(evidence):
    out = {}
    for kind, keys in [("erc", ("sheets",)), ("drc", ("violations", "unconnected_items"))]:
        try:
            raw = json.loads((evidence / (kind + ".json")).read_text())
            for k in keys:
                if isinstance(raw.get(k), list):
                    # Whole list entries; conservative equality, ignoring top-level report metadata.
                    out[kind + "." + k] = sorted(json.dumps(x, sort_keys=True) for x in raw[k])
        except (OSError, ValueError):
            pass
    return out

def canonical(x):
    return json.dumps(x, sort_keys=True)

def pcbnew_update(board, changes):
    import pcbnew
    b = pcbnew.LoadBoard(str(board))
    found = set()
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        if ref in changes:
            if ref in found or fp.GetValue() != changes[ref]["old"]:
                raise ValueError("Unexpected footprint " + ref)
            fp.SetValue(changes[ref]["new"])
            found.add(ref)
    if found != set(changes):
        raise ValueError("Missing target footprints")
    pcbnew.SaveBoard(str(board), b)
    print(pcbnew.GetBuildVersion())

def run(args):
    previous, out = args.previous.resolve(), args.output.resolve()
    if out.exists() or previous == out or previous in out.parents or out in previous.parents:
        raise ValueError("Use a fresh output outside the value-run tree")
    source = previous / "project"
    report = json.loads((previous / "report.json").read_text())
    if not report["value_edit_pass"]:
        raise ValueError("Previous value edit did not pass")
    if Path(args.name).name != args.name or not args.name:
        raise ValueError("Invalid project name")
    if any(p.is_symlink() or p.name.endswith(".lck") for p in source.rglob("*")):
        raise ValueError("Close editors; use a self-contained fixture")
    cli = shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    version = subprocess.run([cli, "--version"], capture_output=True, text=True,
                             check=True, timeout=15).stdout.strip()
    if version != report["version"]:
        raise ValueError("KiCad version differs from earlier run")
    initial = manifest(source)
    filename = args.name + ".kicad_pcb"
    before = read_native(source / filename)
    expected_nets = report["checks"]["connectivity"]
    expected_board, changes = patch_board(before, expected_nets["components"],
                                           report["affected_refs"], report["old_value"])
    out.mkdir(parents=True)
    (out / "expected-changes.json").write_text(json.dumps(changes, indent=2))
    result = {"version": version, "expected_changes": changes, "backends": {}}
    # Recheck the actual input instead of assuming its old report still describes it.
    base = out / "baseline" / "project"
    base.parent.mkdir()
    shutil.copytree(source, base)
    baseline = checks(cli, base, args.name, base.parent / "evidence")
    result["baseline_parity"] = parity(baseline)
    if (canonical(baseline.get("connectivity")) != canonical(expected_nets)
            or parity(baseline) != len(changes) or manifest(base) != initial):
        raise ValueError("Baseline changed or expected stale parity issues missing")
    baseline_rules = rule_lists(base.parent / "evidence")

    def evaluate(label, project, evidence):
        rec = result["backends"].setdefault(label, {})
        actual_board = read_native(project / filename)
        rec["matches_expected_bytes"] = actual_board == expected_board
        diff = inspect_changes(expected_board, actual_board)
        rec["unexpected_object_changes"] = diff
        rec["strict_object_match"] = not any(diff.values())
        observed = checks(cli, project, args.name, evidence)
        rec["parity_issues"] = parity(observed)
        rec["same_schematic_netlist"] = canonical(observed.get("connectivity")) == canonical(expected_nets)
        after = manifest(project)
        rec["changed_native_files"] = sorted(k for k in initial.keys() | after.keys()
                                             if initial.get(k) != after.get(k))
        rec["checks"] = observed
        rules = rule_lists(evidence)
        rec["same_ordinary_rule_entries"] = (rules == baseline_rules) if (
            {"erc.sheets", "drc.violations", "drc.unconnected_items"} <= rules.keys()
            and {"erc.sheets", "drc.violations", "drc.unconnected_items"} <= baseline_rules.keys()) else None
        rec["value_sync_pass"] = (rec["strict_object_match"] and rec["parity_issues"] == 0
                                  and rec["same_schematic_netlist"]
                                  and rec["changed_native_files"] == [filename]
                                  and observed["erc"]["status"] in ("clean","violations")
                                  and observed["drc"]["status"] in ("clean","violations")
                                  and rec["same_ordinary_rule_entries"] is not False)

    for label in ["direct"] + (["pcbnew"] if args.pcbnew_python else []):
        project = out / label / "project"
        project.parent.mkdir()
        shutil.copytree(source, project)
        target = project / filename
        rec = result["backends"][label] = {}
        try:
            if label == "direct":
                write_native(target, expected_board)
            else:
                rec["worker"] = command([args.pcbnew_python, Path(__file__).resolve(), "--worker",
                                         target, out / "expected-changes.json"],
                                        project, project.parent / "worker.json")
                if rec["worker"]["code"] != 0:
                    raise ValueError("pcbnew worker failed; see worker.json")
            evaluate(label, project, project.parent / "evidence")
        except Exception as e:
            rec["error"] = str(e)
            rec["value_sync_pass"] = False
    if args.gui_project:
        candidate = args.gui_project.resolve()
        if any(p.is_symlink() or p.name.endswith(".lck") for p in candidate.rglob("*")):
            raise ValueError("Close GUI candidate editors before comparing")
        dest = out / "gui" / "project"
        dest.parent.mkdir()
        shutil.copytree(candidate, dest)
        evaluate("gui", dest, dest.parent / "evidence")
    else:
        gui = out / "gui-input" / "project"
        gui.parent.mkdir()
        shutil.copytree(source, gui)
        result["gui_input"] = str(gui)
    result["source_unchanged"] = manifest(source) == initial
    (out / "report.json").write_text(json.dumps(result, indent=2))
    print(out / "report.json")
    return 0 if result["source_unchanged"] and all(
        x["value_sync_pass"] for x in result["backends"].values()) else 1

def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        pcbnew_update(Path(sys.argv[2]), json.loads(Path(sys.argv[3]).read_text()))
        return 0
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--name", default="fixture")
    p.add_argument("--cli", default="kicad-cli")
    p.add_argument("--pcbnew-python", help="Interpreter with the KiCad pcbnew module")
    p.add_argument("--gui-project", type=Path, help="Closed copy updated through stock GUI F8")
    try:
        return run(p.parse_args())
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as e:
        print(str(e), file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
