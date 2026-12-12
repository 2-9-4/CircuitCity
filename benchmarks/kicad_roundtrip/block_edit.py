#!/usr/bin/env python3
"""Determine native Design Block sharing semantics and verify a value edit.

Uses a completed Design Block report and independent copy. Only supports
the benchmark's two direct child sheets; never edits the library asset.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

from spike import children, read_native, write_native, manifest, checks
from board_sync import atom, canonical, parity, patch_board, rule_lists
from followup import uuid_of, patch_symbol_value
from topology import closed, fresh, changed, load, save
from design_blocks import instances

def sheet_files(root, project):
    result = {}
    for t,a,z in children(root):
        if t[1] != "sheet":
            continue
        obj = root[a:z]
        uid = uuid_of(obj)
        from board_sync import fields
        candidates = [p for p,_,_ in fields(obj) if p[:2]==("(","property")
                      and p[2].strip('"').lower()=="sheetfile"]
        if len(candidates)!=1:
            raise ValueError("Missing or ambiguous Sheetfile property")
        name = candidates[0][3].strip('"')
        if not uid or uid in result:
            raise ValueError("Missing or duplicate sheet UUID")
        # Only self-contained direct child files, not external library paths.
        p = (project / name).resolve()
        if project not in p.parents or not p.is_file():
            raise ValueError("Missing or external sheet: " + name)
        result["/"+uid+"/"] = str(p.relative_to(project))
    return result

def plan(root, project, connectivity, ref):
    paths = sheet_files(root, project)
    groups = instances(connectivity)
    if set(paths) != {g["path"] for g in groups}:
        raise ValueError("Expected exactly the two direct block sheets")
    by_ref = {c[0]: c for c in connectivity["components"]}
    c = by_ref[ref]
    path = dict(c[3])["tstamps"]
    filename = paths[path]
    uid = c[4]
    affected = sorted(x[0] for x in by_ref.values()
                      if x[4] == uid and paths[dict(x[3])["tstamps"]] == filename)
    return {"selected_ref":ref, "definition_file":filename, "definition_uuid":uid,
            "old_value":c[1],"affected_refs":affected,"sheet_files":paths,
            "shared_definition":len(set(paths.values())) < len(paths)}

def run(args):
    previous = args.previous.resolve()
    report = load(previous/"report.json")
    if not report["design_block_pass"]:
        raise ValueError("Design Block layout test must pass first")
    source = closed(previous/"target"/"project")
    out = fresh(args.output, previous)
    if not args.name or Path(args.name).name != args.name:
        raise ValueError("Invalid project name")
    cli = shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    version = subprocess.run([cli,"--version"],capture_output=True,text=True,
                             check=True,timeout=15).stdout.strip()
    if version != report["version"]:
        raise ValueError("KiCad version mismatch")
    initial = manifest(source)
    root = args.name+".kicad_sch"
    pcb = args.name+".kicad_pcb"
    out.mkdir(parents=True)
    def copy(label, origin):
        dst = out/label/"project"
        dst.parent.mkdir()
        shutil.copytree(origin,dst)
        return dst
    base = copy("baseline",source)
    baseline = checks(cli,base,args.name,base.parent/"evidence")
    n = baseline["connectivity"]
    if canonical(n) != canonical(report["target_checks"]["connectivity"]) or parity(baseline)!=0:
        raise ValueError("Design Block target no longer matches its report")
    rec = plan(read_native(base/root),base,n,args.ref)
    if args.value == rec["old_value"]:
        raise ValueError("Value must change")
    rec["new_value"] = args.value
    expected = {"components":[[c[0], args.value if c[0] in rec["affected_refs"] else c[1], *c[2:]]
                               for c in n["components"]],"nets":n["nets"]}
    sch = copy("schematic_edit",source)
    target = sch/rec["definition_file"]
    write_native(target,patch_symbol_value(read_native(target),rec["definition_uuid"],rec["old_value"],args.value))
    mid = checks(cli,sch,args.name,sch.parent/"evidence")
    rec["schematic_netlist_matches"] = canonical(mid.get("connectivity")) == canonical(expected)
    rec["schematic_changed_files"] = changed(initial,manifest(sch))
    rec["stale_parity"] = parity(mid)
    rec["observed_values"] = {c[0]:c[1] for c in mid.get("connectivity",{}).get("components",[])}
    rec["schematic_checks"] = mid
    rec["edit_pass"] = (rec["schematic_netlist_matches"]
                         and rec["schematic_changed_files"] == [rec["definition_file"]]
                         and rec["stale_parity"] == len(rec["affected_refs"]))
    if rec["edit_pass"]:
        synced = copy("synced",sch)
        after, identities = patch_board(read_native(synced/pcb),expected["components"],
                                        rec["affected_refs"],rec["old_value"])
        write_native(synced/pcb,after)
        final = checks(cli,synced,args.name,synced.parent/"evidence")
        rec["final_checks"] = final
        rec["final_parity"] = parity(final)
        rec["final_changed_files"] = changed(initial,manifest(synced))
        rec["final_netlist_matches"] = canonical(final.get("connectivity")) == canonical(expected)
        rec["sync_pass"] = (rec["final_parity"]==0 and rec["final_netlist_matches"]
                             and rec["final_changed_files"]==sorted([rec["definition_file"],pcb])
                             and all(final.get(k,{}).get("status") in ("clean","violations") for k in ("erc","drc")))
    else:
        rec["sync_pass"] = False
    rec["source_unchanged"] = manifest(source)==initial
    rec["version"] = version
    rec["block_edit_pass"] = rec["edit_pass"] and rec["sync_pass"] and rec["source_unchanged"]
    save(out/"report.json",rec)
    print(out/"report.json")
    return 0 if rec["block_edit_pass"] else 1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--name",default="blocktest")
    p.add_argument("--ref",default="R1")
    p.add_argument("--value",default="33k")
    p.add_argument("--cli",default="kicad-cli")
    try:
        return run(p.parse_args())
    except (ValueError,KeyError,OSError,subprocess.SubprocessError) as e:
        print(type(e).__name__+": "+str(e),file=sys.stderr)
        return 2

if __name__=="__main__":
    sys.exit(main())
