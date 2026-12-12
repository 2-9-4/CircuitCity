#!/usr/bin/env python3
"""Seed a clearance violation on a disposable copy of the forked block board."""
import argparse
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

from spike import children, read_native, write_native, manifest, checks, quoted
from board_sync import one_field, atom, canonical, parity
from topology import closed, fresh, changed, load, save
from design_blocks import point

def segments(board):
    result=[]
    for t,a,z in children(board):
        if t[1]!="segment":
            continue
        obj=board[a:z]
        _,lo,hi=one_field(obj,("(","net"))
        result.append({"start":point(obj,"start"),"end":point(obj,"end"),
                       "width":float(atom(obj,("(","width"))),
                       "layer":atom(obj,("(","layer")),"net":obj[lo:hi]})
    return result

def seed(board, sign, gap=0.05):
    tracks=segments(board)
    pairs=[(a,b) for a in tracks for b in tracks
           if a["net"]!=b["net"] and a["layer"]==b["layer"]
           and math.dist(a["start"],a["end"])>0.5]
    if not pairs:
        raise ValueError("Need two differently netted straight tracks on the same layer")
    a,b=max(pairs,key=lambda p:math.dist(p[0]["start"],p[0]["end"]))
    x,y=a["start"]
    dx,dy=a["end"][0]-x,a["end"][1]-y
    length=math.hypot(dx,dy)
    offset=sign*(a["width"]+gap)
    shift=(-dy/length*offset,dx/length*offset)
    def pos(f):
        return f"{x+f*dx+shift[0]:.6f} {y+f*dy+shift[1]:.6f}"
    uid=str(uuid.uuid4())
    new=(f'\n(segment (start {pos(0.25)}) (end {pos(0.75)})'
         f' (width {a["width"]}) (layer {quoted(a["layer"])})'
         f' {b["net"]} (uuid {quoted(uid)}))\n')
    at=board.rfind(")")
    return board[:at]+new+board[at:],uid,{"nominal_edge_gap_mm":gap,"side":sign,
            "reference_net":a["net"],"seed_net":b["net"],"layer":a["layer"]}

def clearance_findings(raw,uid):
    # Require the new track UUID itself to be cited in a clearance violation;
    # an unrelated pre-existing violation or an execution error is not a pass.
    return [v for v in raw.get("violations",[])
            if v.get("type")=="clearance" and any(
                str(i.get("uuid","")).strip("{}").lower()==uid.lower()
                for i in v.get("items",[]))]

def run(args):
    previous=args.previous.resolve()
    report=load(previous/"report.json")
    if not report["fork_edit_pass"]:
        raise ValueError("Expected successful fork/edit report")
    source=closed(previous/"synced"/"project")
    out=fresh(args.output,previous)
    if not args.name or Path(args.name).name!=args.name:
        raise ValueError("Invalid project name")
    cli=shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    version=subprocess.run([cli,"--version"],capture_output=True,text=True,
                           check=True,timeout=15).stdout.strip()
    if version!=report["version"]:
        raise ValueError("KiCad version mismatch")
    initial=manifest(source)
    pcb=args.name+".kicad_pcb"
    original=read_native(source/pcb)
    out.mkdir(parents=True)
    def copy(label):
        dst=out/label/"project"
        dst.parent.mkdir()
        shutil.copytree(source,dst)
        return dst
    base=copy("baseline")
    baseline=checks(cli,base,args.name,base.parent/"evidence")
    if (canonical(baseline.get("connectivity"))!=canonical(report["final_checks"]["connectivity"])
            or parity(baseline)!=0 or baseline["drc"]["status"] not in ("clean","violations")):
        raise ValueError("Baseline changed or DRC did not execute")
    rec={"version":version,"baseline":baseline,"candidates":{}}
    for label,sign in (("left",1),("right",-1)):
        dst=copy(label)
        patched,uid,details=seed(original,sign)
        write_native(dst/pcb,patched)
        observed=checks(cli,dst,args.name,dst.parent/"evidence")
        try:
            raw=load(dst.parent/"evidence"/"drc.json")
        except (OSError,ValueError):
            raw={}
        findings=clearance_findings(raw,uid)
        item={"seed_uuid":uid,**details,"clearance_findings":findings,
              "same_netlist":canonical(observed.get("connectivity"))==canonical(baseline["connectivity"]),
              "changed_native_files":changed(initial,manifest(dst)),"checks":observed}
        item["fault_detected"]=(bool(findings) and observed["drc"]["status"]=="violations"
                               and item["same_netlist"] and item["changed_native_files"]==[pcb])
        rec["candidates"][label]=item
    rec["source_unchanged"]=manifest(source)==initial
    rec["pcb_fault_pass"]=rec["source_unchanged"] and any(x["fault_detected"] for x in rec["candidates"].values())
    save(out/"report.json",rec)
    print(out/"report.json")
    return 0 if rec["pcb_fault_pass"] else 1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--name",default="blocktest")
    p.add_argument("--cli",default="kicad-cli")
    try:
        return run(p.parse_args())
    except (ValueError,OSError,KeyError,subprocess.SubprocessError) as e:
        print(type(e).__name__+": "+str(e),file=sys.stderr)
        return 2

if __name__=="__main__":
    sys.exit(main())
