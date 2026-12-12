#!/usr/bin/env python3
"""Qualify GUI topology synchronization and resume after real human edits.

Three stages: prepare a GUI copy, verify F8 and prepare a human-edit copy,
then accept that saved copy as a new base and add a surgical schematic note.
The generated evidence and the user's original project are never written.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys

from spike import children, manifest, checks, read_native, write_native, add_note, compare
from board_sync import atom, canonical, parity
from followup import inspect_changes, uuid_of

def closed(path):
    path = path.resolve()
    if not path.is_dir() or any(p.is_symlink() or p.name.endswith(".lck")
                                for p in path.rglob("*")):
        raise ValueError("Expected closed self-contained project: " + str(path))
    return path

def fresh(path, *sources):
    path = path.resolve()
    if path.exists() or any(path == p or path in p.parents or p in path.parents
                            for p in sources):
        raise ValueError("Use a fresh output outside input trees")
    return path

def load(path):
    return json.loads(path.read_text(encoding="utf-8"))

def save(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")

def changed(a, b):
    return sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))

def cli_for(args, expected):
    cli = shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    version = subprocess.run([cli, "--version"], capture_output=True, text=True,
                             check=True, timeout=15).stdout.strip()
    if version != expected:
        raise ValueError("KiCad version mismatch: " + version)
    return cli

def board_objects(s):
    return Counter(t for t, _, _ in children(s))

def old_objects(before, after):
    """Every original top-level object must still exist, independent of order."""
    removed = board_objects(before) - board_objects(after)
    return {"preserved": not removed,
            "missing_by_type": dict(Counter(t[1] for t in removed.elements()))}

def footprints(s):
    out = {}
    for t, a, z in children(s):
        if t[1] != "footprint":
            continue
        obj = s[a:z]
        ref = atom(obj, ("(", "property", '"Reference"'))
        if ref in out:
            raise ValueError("Duplicate reference: " + ref)
        out[ref] = {"uuid": uuid_of(obj), "path": atom(obj, ("(", "path")),
                    "value": atom(obj, ("(", "property", '"Value"'))}
    return out

def footprint_match(board, connectivity):
    actual = footprints(board)
    expected = {c[0]: {"path": dict(c[3])["tstamps"].rstrip("/") + "/" + c[4],
                       "value": c[1]} for c in connectivity["components"]}
    ids = [f["uuid"] for f in actual.values()]
    mismatches = {ref: {"expected": exp, "actual": actual.get(ref)}
                  for ref, exp in expected.items()
                  if ref not in actual or actual[ref]["path"] != exp["path"]
                  or actual[ref]["value"] != exp["value"]}
    extra = sorted(actual.keys() - expected.keys())
    return {"pass": not mismatches and not extra and None not in ids
                    and len(ids) == len(set(ids)),
            "refs": sorted(actual), "mismatches": mismatches, "extra": extra}

def prepare(args):
    previous = args.previous.resolve()
    report = load(previous / "report.json")
    if not report["generation_pass"]:
        raise ValueError("Generation must pass first")
    src = closed(previous / "generated" / "project")
    out = fresh(args.output, previous)
    out.mkdir(parents=True)
    shutil.copytree(src, out / "project")
    save(out / "prepare.json", {"generation_run": str(previous),
                                "source_hashes": manifest(src)})
    print(out / "project" / (args.name + ".kicad_pro"))
    return 0

def verify(args):
    prepared = args.previous.resolve()
    meta = load(prepared / "prepare.json")
    generation = Path(meta["generation_run"])
    gen = load(generation / "report.json")
    src = closed(generation / "generated" / "project")
    gui = closed(prepared / "project")
    out = fresh(args.output, prepared, generation)
    if manifest(src) != meta["source_hashes"]:
        raise ValueError("Generated evidence changed after preparation")
    cli = cli_for(args, gen["version"])
    expected = gen["checks"]["connectivity"]
    pcb = args.name + ".kicad_pcb"
    before, initial = manifest(src), manifest(gui)
    out.mkdir(parents=True)
    candidate = out / "verified" / "project"
    candidate.parent.mkdir()
    shutil.copytree(gui, candidate)
    result = checks(cli, candidate, args.name, candidate.parent / "evidence")
    old_board = read_native(src / pcb)
    new_board = read_native(candidate / pcb)
    old = old_objects(old_board, new_board)
    fp = footprint_match(new_board, expected)
    diff = inspect_changes(old_board, new_board)
    save(out / "board-object-diffs.json", diff)
    # F8 may add net declarations or new footprints, but old objects are
    # not authorized to change. Report exact diffs even if normalization.
    prior_fp = footprints(old_board)
    after_fp = footprints(new_board)
    old_identity_ok = all(after_fp.get(k) == v for k, v in prior_fp.items())
    native_changes = changed(before, manifest(candidate))
    net_ok = canonical(result.get("connectivity")) == canonical(expected)
    original_ok = manifest(src) == before and manifest(gui) == initial
    cli_ok = all(result.get(k, {}).get("status") in ("clean", "violations")
                 for k in ("erc", "drc"))
    rec = {"version": gen["version"], "generation_run": str(generation),
           "original_board_objects": old, "old_footprint_identity_preserved": old_identity_ok,
           "footprints": fp, "new_refs": sorted(after_fp.keys() - prior_fp.keys()),
           "same_schematic_netlist": net_ok, "parity_issues": parity(result),
           "changed_native_files": native_changes, "source_unchanged": original_ok,
           "checks": result, "board_diff": "board-object-diffs.json"}
    rec["topology_pass"] = (old["preserved"] and old_identity_ok and fp["pass"]
                            and rec["new_refs"] == ["R5", "R6", "R7", "R8"]
                            and net_ok and rec["parity_issues"] == 0
                            and native_changes == [pcb] and original_ok and cli_ok)
    rec["verified_hashes"] = manifest(candidate)
    if rec["topology_pass"]:
        human = out / "human-input" / "project"
        human.parent.mkdir()
        shutil.copytree(candidate, human)
        rec["human_input"] = str(human)
    save(out / "report.json", rec)
    print(out / "report.json")
    return 0 if rec["topology_pass"] else 1

def resume(args):
    previous = args.previous.resolve()
    verified = closed(previous / "verified" / "project")
    edited = closed(previous / "human-input" / "project")
    out = fresh(args.output, previous)
    prior = load(previous / "report.json")
    if not prior["topology_pass"] or manifest(verified) != prior["verified_hashes"]:
        raise ValueError("Verified snapshot changed or topology failed")
    cli = cli_for(args, prior["version"])
    old_hash, human_hash = manifest(verified), manifest(edited)
    sch, pcb = args.name + ".kicad_sch", args.name + ".kicad_pcb"
    # Require actual saved changes to both editors, not just an assertion.
    delta = changed(old_hash, human_hash)
    if not {sch, pcb} <= set(delta):
        raise ValueError("Save a root schematic edit and a board edit in stock KiCad")
    human_diffs = {f: inspect_changes(read_native(verified / f), read_native(edited / f))
                   for f in (sch, pcb)}
    if not all(any(d.values()) for d in human_diffs.values()):
        raise ValueError("Need actual changed objects, not formatting only")
    out.mkdir(parents=True)
    baseline = out / "human-baseline" / "project"
    baseline.parent.mkdir()
    shutil.copytree(edited, baseline)
    human_checks = checks(cli, baseline, args.name, baseline.parent / "evidence")
    same_old_netlist = canonical(human_checks.get("connectivity")) == canonical(prior["checks"]["connectivity"])
    if not same_old_netlist or parity(human_checks) != 0:
        raise ValueError("This experiment expects graphical human edits with unchanged connectivity and zero parity")
    if manifest(baseline) != human_hash:
        raise ValueError("CLI altered the saved human baseline")
    patched = out / "resumed" / "project"
    patched.parent.mkdir()
    shutil.copytree(baseline, patched)
    before = read_native(patched / sch)
    after = add_note(before)
    write_native(patched / sch, after)
    observed = checks(cli, patched, args.name, patched.parent / "evidence")
    structural = compare(before, read_native(patched / sch))
    same_net = canonical(observed.get("connectivity")) == canonical(human_checks["connectivity"])
    only_root = changed(human_hash, manifest(patched)) == [sch]
    unchanged = manifest(edited) == human_hash and manifest(verified) == old_hash
    rec = {"version": prior["version"], "human_changed_native_files": delta,
           "human_object_diffs": human_diffs, "human_connectivity_preserved": same_old_netlist,
           "human_baseline_parity": parity(human_checks),
           "resumed_parity": parity(observed), "resumed_same_netlist": same_net,
           "preservation": structural, "only_root_changed": only_root,
           "source_unchanged": unchanged, "checks": observed}
    rec["resume_pass"] = (structural["unrelated_objects_preserved"] and same_net
                          and only_root and unchanged and parity(observed) == 0
                          and observed.get("erc",{}).get("status") in ("clean","violations")
                          and observed.get("drc",{}).get("status") in ("clean","violations"))
    save(out / "report.json", rec)
    print(out / "report.json")
    return 0 if rec["resume_pass"] else 1

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=["prepare","verify","resume"])
    p.add_argument("previous", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--name", default="fixture")
    p.add_argument("--cli", default="kicad-cli")
    args = p.parse_args()
    if not args.name or Path(args.name).name != args.name:
        p.error("Invalid project name")
    try:
        return {"prepare":prepare, "verify":verify, "resume":resume}[args.stage](args)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as e:
        print(type(e).__name__ + ": " + str(e), file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
