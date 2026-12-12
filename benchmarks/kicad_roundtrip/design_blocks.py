#!/usr/bin/env python3
"""Verify two stock-KiCad Design Block insertions and their reused copper.

The manual experiment uses two independent hierarchical copies, no rotation,
one internal routed MID net per block, and no other copper on that net.
This is an oracle for the native workflow, not an insertion implementation.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

from spike import children, read_native, checks, manifest
from board_sync import atom, one_field, parity
from topology import closed, fresh, save, footprint_match
from followup import uuid_of

def point(obj, key):
    t,_,_ = one_field(obj, ("(", key))
    return tuple(float(v) for v in t[2:4])

def net_names(board):
    result = {}
    for t,_,_ in children(board):
        if t[1] == "net" and len(t) == 5:
            result[t[2]] = t[3].strip('"')
    return result

def board_geometry(board, refs, net):
    """Compare footprint centers and straight copper segments modulo translation."""
    names = net_names(board)
    fps = {}
    segments = []
    for t,a,z in children(board):
        obj = board[a:z]
        if t[1] == "footprint":
            ref = atom(obj, ("(", "property", '"Reference"'))
            if ref in refs:
                at,_,_ = one_field(obj, ("(", "at"))
                fps[ref] = (point(obj,"at"), float(at[4]) % 360 if len(at)>5 else 0.0,
                            atom(obj, ("(", "layer")), t[2].strip('"'))
        elif t[1] in ("segment","arc","via"):
            nt,_,_ = one_field(obj, ("(", "net"))
            raw = nt[2]
            name = nt[3].strip('"') if len(nt)==5 else names.get(raw,raw.strip('"'))
            if name != net:
                continue
            if t[1] != "segment":
                raise ValueError("Fixture must use straight segments only, no arcs/vias on MID")
            segments.append((point(obj,"start"), point(obj,"end"),
                             float(atom(obj,("(","width"))),atom(obj,("(","layer")))))
    if set(fps) != set(refs) or not segments:
        raise ValueError("Missing footprints or routed MID segments: " + repr(refs))
    origin = fps[refs[0]][0]
    def rel(p):
        return tuple(round(v-o,5) for v,o in zip(p,origin))
    return {"footprints":[(rel(fps[r][0]), *fps[r][1:]) for r in refs],
            "segments": sorted((tuple(sorted((rel(a),rel(b)))), w, layer)
                               for a,b,w,layer in segments),
            "origin":origin}

def mid_for(n, refs):
    wanted = {(refs[0],"2"), (refs[1],"1")}
    matches = [name for name,nodes in n["nets"] if set(map(tuple,nodes)) == wanted]
    if len(matches) != 1:
        raise ValueError("Expected exactly one distinct internal MID net for " + repr(refs))
    return matches[0]

def instances(n):
    # Two separately placed sheet instances, each containing two resistors.
    groups = {}
    for c in n["components"]:
        path = dict(c[3]).get("tstamps")
        if not path or path == "/":
            raise ValueError("Use Place as sheet for both Design Blocks")
        groups.setdefault(path,[]).append(c)
    if len(groups)!=2 or any(len(v)!=2 for v in groups.values()):
        raise ValueError("Expected two separate two-resistor sheet instances")
    refs = [c[0] for c in n["components"]]
    identities = [(dict(c[3])["tstamps"],c[4]) for c in n["components"]]
    if len(set(refs))!=4 or len(set(identities))!=4 or any(not uid for _,uid in identities):
        raise ValueError("Duplicate/missing schematic instance identity")
    found = []
    for path, comps in sorted(groups.items()):
        members = {c[0] for c in comps}
        pairs = [(name,nodes) for name,nodes in n["nets"] if len(nodes)==2
                 and {p[0] for p in nodes}==members and {p[1] for p in nodes}=={"1","2"}]
        if len(pairs)!=1:
            raise ValueError("Missing or shared MID net for " + path)
        name,nodes = pairs[0]
        ordered = [next(p[0] for p in nodes if p[1]==pin) for pin in ("2","1")]
        by_ref = {c[0]:c for c in comps}
        found.append({"path":path,"refs":ordered,"mid":name,
                      "values":[by_ref[r][1] for r in ordered],
                      "symbol_uuids":[by_ref[r][4] for r in ordered]})
    if found[0]["mid"]==found[1]["mid"]:
        raise ValueError("MID nets merged")
    # Endpoints must remain single-pin and must not join another channel.
    expected = set()
    for g in found:
        a,b = g["refs"]
        expected.update([frozenset([(a,"1")]),frozenset([(a,"2"),(b,"1")]),frozenset([(b,"2")])])
    actual = {frozenset(map(tuple,nodes)) for _,nodes in n["nets"]}
    if actual!=expected or len(n["nets"])!=6:
        raise ValueError("Expected six isolated nets; check root labels and sheet pins")
    return found

def library_manifest(lib):
    return {str(p.relative_to(lib)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(lib.rglob("*")) if p.is_file()}

def run(args):
    src, target, lib = map(closed,(args.source,args.target,args.library))
    out = fresh(args.output,src,target,lib)
    if any(Path(n).name!=n or not n for n in (args.source_name,args.target_name)):
        raise ValueError("Invalid project name")
    cli = shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    version = subprocess.run([cli,"--version"],capture_output=True,text=True,check=True,timeout=15).stdout.strip()
    if version!=args.version:
        raise ValueError("KiCad version mismatch")
    lib_before = library_manifest(lib)
    assets_ok = any(p.endswith(".kicad_sch") for p in lib_before) and any(p.endswith(".kicad_pcb") for p in lib_before)
    initial = {str(p):manifest(p) for p in (src,target)}
    out.mkdir(parents=True)
    rec = {"version":version,"library_files":lib_before,"library_has_both_fragments":assets_ok}
    def observe(label,path,name):
        copy=out/label/"project"
        copy.parent.mkdir()
        shutil.copytree(path,copy)
        result=checks(cli,copy,name,copy.parent/"evidence")
        return result,read_native(copy/(name+".kicad_pcb"))
    try:
        source_checks,source_board=observe("source",src,args.source_name)
        target_checks,target_board=observe("target",target,args.target_name)
        rec["source_checks"]=source_checks
        rec["target_checks"]=target_checks
        sn,tn=source_checks["connectivity"],target_checks["connectivity"]
        refs=["R1","R2"]
        expected_values=[next(c[1] for c in sn["components"] if c[0]==ref) for ref in refs]
        ref_geometry=board_geometry(source_board,refs,mid_for(sn,refs))
        groups=instances(tn)
        for g in groups:
            geom=board_geometry(target_board,g["refs"],g["mid"])
            g["geometry"]=geom
            g["layout_matches_source"]=all(geom[k]==ref_geometry[k] for k in ("footprints","segments"))
            g["values_match_source"]=g["values"]==expected_values
        rec["source_geometry"]=ref_geometry
        rec["instances"]=groups
        rec["distinct_placement"]=groups[0]["geometry"]["origin"]!=groups[1]["geometry"]["origin"]
        rec["footprints"]=footprint_match(target_board,tn)
        rec["parity_issues"]=parity(target_checks)
        rec["source_unchanged"]=all(manifest(p)==initial[str(p)] for p in (src,target)) and library_manifest(lib)==lib_before
        rec["design_block_pass"]=(assets_ok and rec["distinct_placement"] and rec["footprints"]["pass"]
             and rec["parity_issues"]==0 and rec["source_unchanged"]
             and all(g["layout_matches_source"] and g["values_match_source"] for g in groups)
             and all(target_checks.get(k,{}).get("status") in ("clean","violations") for k in ("erc","drc")))
    except (ValueError,KeyError,StopIteration) as e:
        rec["error"]=str(e)
        rec["design_block_pass"]=False
    save(out/"report.json",rec)
    print(out/"report.json")
    return 0 if rec["design_block_pass"] else 1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("target",type=Path)
    p.add_argument("library",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--source-name",default="fixture")
    p.add_argument("--target-name",default="blocktest")
    p.add_argument("--cli",default="kicad-cli")
    p.add_argument("--version",required=True)
    try:
        return run(p.parse_args())
    except (OSError,ValueError,subprocess.SubprocessError) as e:
        print(str(e),file=sys.stderr)
        return 2

if __name__=="__main__":
    sys.exit(main())
