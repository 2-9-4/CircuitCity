#!/usr/bin/env python3
"""Fork a shared leaf schematic, then edit one instance without relinking PCB.

Fixture-only: two direct sheet instances; one project instance entry per
symbol/path; preserve symbol and sheet-instance UUIDs, change file-root UUID.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

from spike import children, tokens, quoted, read_native, write_native, manifest, checks
from board_sync import fields, canonical, parity, patch_board
from followup import uuid_of, patch_symbol_value
from topology import closed, fresh, changed, load, save
from block_edit import plan

def replace_token(s, lo, hi, index, old, new):
    token,a,z = list(tokens(s[lo:hi]))[index]
    if token != quoted(old):
        raise ValueError("Token precondition failed: " + token)
    return s[:lo+a] + quoted(new) + s[lo+z:]

def retarget(root, sheet_uid, old_file, new_file):
    matches = [(a,z) for t,a,z in children(root)
               if t[1]=="sheet" and uuid_of(root[a:z])==sheet_uid]
    if len(matches)!=1:
        raise ValueError("Expected one sheet to retarget")
    a,z=matches[0]
    obj=root[a:z]
    props=[(lo,hi) for t,lo,hi in fields(obj)
           if t[:2]==("(","property") and t[2].strip('"').lower()=="sheetfile"]
    if len(props)!=1:
        raise ValueError("Expected one Sheetfile property")
    lo,hi=props[0]
    return replace_token(root,a+lo,a+hi,3,old_file,new_file)

def prune_instances(sheet, project, selected_path, keep_selected):
    """Change only active-project instance records, leaving all geometry intact."""
    edits=[]
    count=0
    for t,a,z in children(sheet):
        if t[1]=="sheet":
            raise ValueError("Nested sheets are not supported by this spike")
        if t[1]!="symbol":
            continue
        obj=sheet[a:z]
        instances=[(lo,hi) for f,lo,hi in fields(obj) if f[:2]==("(","instances")]
        if len(instances)!=1:
            raise ValueError("Expected one symbol instances list")
        lo,hi=instances[0]
        inst=obj[lo:hi]
        projects=[(p,q) for f,p,q in fields(inst)
                  if f[:3]==("(","project",quoted(project))]
        if len(projects)!=1:
            raise ValueError("Expected active project instance record")
        p,q=projects[0]
        group=inst[p:q]
        paths=[(f[2].strip('"'),u,v) for f,u,v in fields(group) if f[:2]==("(","path")]
        if len(paths)!=2 or sum(path==selected_path for path,_,_ in paths)!=1:
            raise ValueError("Expected two distinct instance paths, including "+selected_path)
        for path,u,v in paths:
            if (path==selected_path)!=keep_selected:
                edits.append((a+lo+p+u,a+lo+p+v))
                count+=1
    if count!=2:
        raise ValueError("Expected exactly two symbol instance records removed")
    for a,z in sorted(edits,reverse=True):
        sheet=sheet[:a]+sheet[z:]
    return sheet

def new_root_uuid(s):
    matches=[(t,a,z) for t,a,z in children(s) if t[1]=="uuid"]
    if len(matches)!=1:
        raise ValueError("Expected one schematic root UUID")
    t,a,z=matches[0]
    return replace_token(s,a,z,2,t[2].strip('"'),str(uuid.uuid4()))

def run(args):
    previous=args.previous.resolve()
    report=load(previous/"report.json")
    if not report["block_edit_pass"] or not report["shared_definition"]:
        raise ValueError("Expected successful shared Design Block edit")
    source=closed(previous/"synced"/"project")
    out=fresh(args.output,previous)
    if not args.name or Path(args.name).name!=args.name:
        raise ValueError("Invalid project name")
    cli=shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    version=subprocess.run([cli,"--version"],capture_output=True,text=True,check=True,timeout=15).stdout.strip()
    if version!=report["version"]:
        raise ValueError("KiCad version mismatch")
    initial=manifest(source)
    root=args.name+".kicad_sch"
    pcb=args.name+".kicad_pcb"
    out.mkdir(parents=True)
    def copy(label,origin):
        dst=out/label/"project"
        dst.parent.mkdir()
        shutil.copytree(origin,dst)
        return dst
    base=copy("baseline",source)
    baseline=checks(cli,base,args.name,base.parent/"evidence")
    n=baseline["connectivity"]
    if canonical(n)!=canonical(report["final_checks"]["connectivity"]) or parity(baseline)!=0:
        raise ValueError("Baseline changed")
    root_text=read_native(base/root)
    selected=plan(root_text,base,n,args.ref)
    if len(selected["affected_refs"])!=2 or args.value==selected["old_value"]:
        raise ValueError("Expected a shared symbol and different new value")
    c=next(c for c in n["components"] if c[0]==args.ref)
    path=dict(c[3])["tstamps"]
    sheet_uid=path.strip("/")
    if "/" in sheet_uid:
        raise ValueError("Only direct child sheets supported")
    root_uid=next(t[2].strip('"') for t,_,_ in children(root_text) if t[1]=="uuid")
    full_path="/"+root_uid+"/"+sheet_uid
    old_file=selected["definition_file"]
    if Path(old_file).name!=old_file:
        raise ValueError("Only sibling sheet files supported")
    new_file=Path(old_file).stem+"_fork_"+args.ref+".kicad_sch"
    if (source/new_file).exists():
        raise ValueError("Fork filename already exists")
    original=read_native(base/old_file)
    forked=copy("forked",source)
    write_native(forked/root,retarget(root_text,sheet_uid,old_file,new_file))
    write_native(forked/old_file,prune_instances(original,args.name,full_path,False))
    write_native(forked/new_file,new_root_uuid(prune_instances(original,args.name,full_path,True)))
    fc=checks(cli,forked,args.name,forked.parent/"evidence")
    rec={"version":version,"selected_ref":args.ref,"old_file":old_file,
         "new_file":new_file,"old_shared_refs":selected["affected_refs"],
         "fork_same_netlist":canonical(fc.get("connectivity"))==canonical(n),
         "fork_parity":parity(fc),"fork_changed_files":changed(initial,manifest(forked)),
         "fork_checks":fc}
    rec["fork_pass"]=(rec["fork_same_netlist"] and rec["fork_parity"]==0
                      and rec["fork_changed_files"]==sorted([root,old_file,new_file]))
    if rec["fork_pass"]:
        edit=copy("edited",forked)
        target=edit/new_file
        write_native(target,patch_symbol_value(read_native(target),c[4],c[1],args.value))
        expected={"components":[[x[0],args.value if x[0]==args.ref else x[1],*x[2:]]
                                 for x in n["components"]],"nets":n["nets"]}
        ec=checks(cli,edit,args.name,edit.parent/"evidence")
        rec["edit_checks"]=ec
        rec["observed_values"]={x[0]:x[1] for x in ec.get("connectivity",{}).get("components",[])}
        rec["edit_only_selected"]=canonical(ec.get("connectivity"))==canonical(expected)
        rec["edit_stale_parity"]=parity(ec)
        if rec["edit_only_selected"] and rec["edit_stale_parity"]==1:
            final=copy("synced",edit)
            patched,identities=patch_board(read_native(final/pcb),expected["components"],[args.ref],c[1])
            write_native(final/pcb,patched)
            final_checks=checks(cli,final,args.name,final.parent/"evidence")
            rec["final_checks"]=final_checks
            rec["final_parity"]=parity(final_checks)
            rec["final_netlist_matches"]=canonical(final_checks.get("connectivity"))==canonical(expected)
            rec["final_changed_files"]=changed(initial,manifest(final))
            rec["sync_pass"]=(rec["final_parity"]==0 and rec["final_netlist_matches"]
                              and rec["final_changed_files"]==sorted([root,old_file,new_file,pcb]))
    rec["source_unchanged"]=manifest(source)==initial
    rec["fork_edit_pass"]=rec["fork_pass"] and rec.get("sync_pass",False) and rec["source_unchanged"]
    save(out/"report.json",rec)
    print(out/"report.json")
    return 0 if rec["fork_edit_pass"] else 1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--name",default="blocktest")
    p.add_argument("--ref",default="R1")
    p.add_argument("--value",default="47k")
    p.add_argument("--cli",default="kicad-cli")
    try:
        return run(p.parse_args())
    except (ValueError,OSError,KeyError,StopIteration,subprocess.SubprocessError) as e:
        print(type(e).__name__+": "+str(e),file=sys.stderr)
        return 2

if __name__=="__main__":
    sys.exit(main())
