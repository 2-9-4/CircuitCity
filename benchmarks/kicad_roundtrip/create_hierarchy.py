#!/usr/bin/env python3
"""Generate a new two-resistor sheet and instantiate it twice in an existing project.

Only the cached library symbol and file header are reused; all new circuit
objects, coordinates, wires, pins, references and instance paths are emitted
explicitly. This is a fixture-specific experiment, not a general editor.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

from spike import children, tokens, quoted, read_native, write_native, manifest, checks
from board_sync import fields, one_field, atom, canonical, parity

NAMESPACE = uuid.UUID("f93853da-074f-46bc-8e30-0bb79af5ffad")
CHILD = "cc_generated_channel.kicad_sch"
NAMES = ("CC_NEW_A", "CC_NEW_B")

def ids(root_uuid):
    return lambda key: str(uuid.uuid5(NAMESPACE, root_uuid + ":" + key))

def node(s, prefix):
    _, a, z = one_field(s, prefix)
    return s[a:z]

def number(n):
    return format(n, ".8f").rstrip("0").rstrip(".") if n else "0"

def xy(x, y):
    return number(x) + " " + number(y)

def prop(name, value, x, y, hidden=False):
    return ('(property ' + quoted(name) + ' ' + quoted(value) + ' (at ' + xy(x,y) + ' 0)'
            ' (effects (font (size 1.27 1.27))' + (' (hide yes)' if hidden else '') + '))')

def wire(a, b, uid):
    return '(wire (pts (xy ' + xy(*a) + ') (xy ' + xy(*b) + ')) (stroke (width 0) (type default)) (uuid ' + quoted(uid) + '))'

def label(name, point, uid, hierarchical=False):
    return ('(' + ('hierarchical_label' if hierarchical else 'label') + ' ' + quoted(name)
            + (' (shape passive)' if hierarchical else '') + ' (at ' + xy(*point) + ' 0)'
            + ' (effects (font (size 1.27 1.27)) (justify left)) (uuid ' + quoted(uid) + '))')

def pin_offsets(lib):
    offsets = {}
    for t, a, z in fields(lib):
        if t[:2] != ("(", "symbol"):
            continue
        for p, lo, hi in fields(lib[a:z]):
            if p[:2] != ("(", "pin"):
                continue
            obj = lib[a:z][lo:hi]
            pin = atom(obj, ("(", "number"))
            at, _, _ = one_field(obj, ("(", "at"))
            if pin in offsets:
                raise ValueError("Ambiguous library pin " + pin)
            offsets[pin] = (float(at[2]), -float(at[3]))
    if set(offsets) != {"1", "2"} or offsets["1"][0] != 0 or offsets["2"][0] != 0 or not offsets["1"][1] < offsets["2"][1]:
        raise ValueError("Expected vertical Device:R library geometry")
    return offsets

def generate(root, template, project):
    root_id = atom(root, ("(", "uuid"))
    uid = ids(root_id)
    lib = node(template, ("(", "lib_symbols"))
    resistor = node(lib, ("(", "symbol", '"Device:R"'))
    offsets = pin_offsets(resistor)
    # Copy only the version/generator/paper header and cached library symbol,
    # not the existing circuit geometry or instance records.
    header = [template[a:z] for t,a,z in children(template)
              if t[1] in ("version","generator","generator_version","paper")]
    child = header + ['(uuid ' + quoted(uid("child")) + ')', '(lib_symbols ' + resistor + ')']
    root_add = []
    sheet_template = next(root[a:z] for t,a,z in children(root) if t[1] == "sheet")
    sheet_props = [t[2].strip('"') for t,_,_ in fields(sheet_template) if t[:2] == ("(", "property")]
    name_prop = next(p for p in sheet_props if p.lower() == "sheetname")
    file_prop = next(p for p in sheet_props if p.lower() == "sheetfile")
    for i, name in enumerate(NAMES):
        x, y = 165.1, 88.9 + i*38.1
        sheet_id = uid(name)
        path = "/" + root_id
        sheet = ['(sheet (at ' + xy(x,y) + ') (size 30.48 20.32)',
                 '(stroke (width 0) (type default)) (fill (color 0 0 0 0))',
                 '(uuid ' + quoted(sheet_id) + ')',
                 prop(name_prop,name,x,y-2.54), prop(file_prop,CHILD,x,y+22.86)]
        for j, port in enumerate(("IN","OUT")):
            p = (x,y+5.08+j*10.16)
            q = (x-12.7,p[1])
            sheet.append('(pin ' + quoted(port) + ' passive (at ' + xy(*p) + ' 180)'
                         ' (effects (font (size 1.27 1.27)) (justify left)) (uuid '
                         + quoted(uid(name+port+"pin")) + '))')
            root_add += [wire(q,p,uid(name+port+"wire")), label(name+"_"+port,q,uid(name+port+"label"))]
        # Use non-conflicting page numbers in this tiny fixture.
        sheet.append('(instances (project ' + quoted(project) + ' (path ' + quoted(path)
                     + ' (page ' + quoted(str(10+i)) + '))))')
        root_add.append("\n".join(sheet) + ')')
    coords = [(76.2,63.5),(76.2,88.9)]
    footprint = "Resistor_SMD:R_0805_2012Metric"
    for j,(x,y) in enumerate(coords):
        refs = [f"R{5+j}",f"R{7+j}"]
        symbol_id = uid("resistor"+str(j))
        symbol = ['(symbol (lib_id "Device:R") (at ' + xy(x,y) + ' 0) (unit 1)',
                  '(in_bom yes) (on_board yes) (dnp no) (uuid ' + quoted(symbol_id) + ')',
                  prop("Reference",refs[0],x+5.08,y-1.27),
                  prop("Value","4.7k",x+5.08,y+1.27),
                  prop("Footprint",footprint,x,y,True)]
        for pin in ("1","2"):
            symbol.append('(pin ' + quoted(pin) + ' (uuid ' + quoted(uid(symbol_id+pin)) + '))')
        instances = ['(instances (project ' + quoted(project)]
        for name,ref in zip(NAMES,refs):
            instances.append('(path ' + quoted("/"+root_id+"/"+uid(name))
                             + ' (reference ' + quoted(ref) + ') (unit 1))')
        symbol.append("\n".join(instances)+'))')
        child.append("\n".join(symbol)+')')
    def endpoint(j,pin):
        return tuple(v+d for v,d in zip(coords[j],offsets[pin]))
    a,b,c,d = endpoint(0,"1"),endpoint(0,"2"),endpoint(1,"1"),endpoint(1,"2")
    in_pt,out_pt = (a[0],a[1]-7.62),(d[0],d[1]+7.62)
    mid = (b[0],(b[1]+c[1])/2)
    mid_wire = wire(b,mid,uid("mid-wire-a"))
    child += [wire(in_pt,a,uid("in-wire")), label("IN",in_pt,uid("in-label"),True),
              mid_wire, wire(mid,c,uid("mid-wire-b")), label("MID",mid,uid("mid-label")),
              wire(d,out_pt,uid("out-wire")), label("OUT",out_pt,uid("out-label"),True)]
    root_pos = root.rfind(")")
    new_root = root[:root_pos] + "\n" + "\n".join(root_add) + "\n" + root[root_pos:]
    new_child = "(kicad_sch\n" + "\n".join(child) + "\n)\n"
    # Deterministic UUID collision checks against the existing source objects.
    existing = set(t.strip('"') for s in (root,template) for t,_,_ in tokens(s))
    generated = [uid(k) for k in ("child", *NAMES, "resistor0","resistor1","in-wire","out-wire","mid-wire-a","mid-wire-b","in-label","out-label","mid-label")]
    if any(x in existing for x in generated):
        raise ValueError("Generated UUID already present")
    return new_root, new_child, mid_wire

def validate(before, after, root_id):
    if not after:
        return {"old_connectivity_preserved": False, "new_connectivity_correct": False}
    old_refs = {c[0] for c in before["components"]}
    new = [c for c in after["components"] if c[0] not in old_refs]
    old_components = [c for c in after["components"] if c[0] in old_refs]
    old_nets = [n for n in after["nets"] if any(p[0] in old_refs for p in n[1])]
    old_ok = canonical(old_components) == canonical(before["components"]) and canonical(old_nets) == canonical(before["nets"])
    expect = set()
    for a,b in [("R5","R6"),("R7","R8")]:
        expect.update([frozenset([(a,"1")]),frozenset([(a,"2"),(b,"1")]),frozenset([(b,"2")])])
    nets = [n for n in after["nets"] if not any(p[0] in old_refs for p in n[1])]
    actual = {frozenset(tuple(p) for p in nodes) for _,nodes in nets}
    expected_ids = {f"R{5+2*i+j}": ("/"+ids(root_id)(name)+"/",ids(root_id)("resistor"+str(j)))
                    for i,name in enumerate(NAMES) for j in range(2)}
    identity_ok = all(c[0] in expected_ids and (dict(c[3]).get("tstamps"),c[4]) == expected_ids[c[0]]
                      and c[1]=="4.7k" and c[2]=="Resistor_SMD:R_0805_2012Metric" for c in new)
    return {"old_connectivity_preserved":old_ok,
            "new_connectivity_correct": sorted(c[0] for c in new)==["R5","R6","R7","R8"]
            and len(nets)==6 and actual==expect and identity_ok,
            "new_identity_correct":identity_ok}

def run(args):
    source, out = args.source.resolve(),args.output.resolve()
    if out.exists() or source==out or source in out.parents or out in source.parents:
        raise ValueError("Use a fresh output outside source")
    if not source.is_dir() or any(p.is_symlink() or p.name.endswith(".lck") for p in source.rglob("*")):
        raise ValueError("Use a closed self-contained source")
    if Path(args.name).name!=args.name or not args.name:
        raise ValueError("Invalid project name")
    cli=shutil.which(args.cli)
    if not cli:
        raise ValueError("kicad-cli not found")
    version=subprocess.run([cli,"--version"],capture_output=True,text=True,check=True,timeout=15).stdout.strip()
    if version!=args.version or not version.startswith("10.0."):
        raise ValueError("KiCad version mismatch")
    original=manifest(source)
    root_name=args.name+".kicad_sch"
    root=read_native(source/root_name)
    if (source/CHILD).exists():
        raise ValueError("Generated sheet already exists")
    new_root,new_child,mid_wire=generate(root,read_native(source/"channel.kicad_sch"),args.name)
    out.mkdir(parents=True)
    def copy(label):
        p=out/label/"project"
        p.parent.mkdir()
        shutil.copytree(source,p)
        return p
    base=copy("baseline")
    baseline=checks(cli,base,args.name,base.parent/"evidence")
    before=baseline.get("connectivity")
    if not before or sorted(c[0] for c in before["components"])!=["R1","R2","R3","R4"] or parity(baseline)!=0:
        raise ValueError("Expected synchronized four-resistor baseline")
    project=copy("generated")
    write_native(project/root_name,new_root)
    write_native(project/CHILD,new_child)
    observed=checks(cli,project,args.name,project.parent/"evidence")
    rec=validate(before,observed.get("connectivity"),atom(root,("(","uuid")))
    prior=Counter(t for t,_,_ in children(root))
    later=Counter(t for t,_,_ in children(read_native(project/root_name)))
    rec["root_objects_preserved"]=not (prior-later)
    current=manifest(project)
    rec["changed_native_files"]=sorted(k for k in original.keys()|current.keys() if original.get(k)!=current.get(k))
    rec["checks"]=observed
    fault=copy("seeded_fault")
    write_native(fault/root_name,new_root)
    write_native(fault/CHILD,new_child.replace(mid_wire,"",1))
    bad=checks(cli,fault,args.name,fault.parent/"evidence")
    bad_rec=validate(before,bad.get("connectivity"),atom(root,("(","uuid")))
    rec["seeded_disconnect_detected"]=bool(bad.get("connectivity")) and not bad_rec["new_connectivity_correct"]
    rec["seeded_fault_checks"]=bad
    rec["source_unchanged"]=manifest(source)==original
    rec["version"]=version
    rec["generation_pass"]=all(rec[k] for k in ("old_connectivity_preserved","new_connectivity_correct","root_objects_preserved","seeded_disconnect_detected","source_unchanged")) and rec["changed_native_files"]==sorted([root_name,CHILD])
    (out/"report.json").write_text(json.dumps(rec,indent=2))
    print(out/"report.json")
    return 0 if rec["generation_pass"] else 1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--name",default="fixture")
    p.add_argument("--cli",default="kicad-cli")
    p.add_argument("--version",required=True)
    try:
        return run(p.parse_args())
    except (ValueError,OSError,KeyError,StopIteration,subprocess.SubprocessError) as e:
        print(type(e).__name__+": "+str(e),file=sys.stderr)
        return 2

if __name__=="__main__":
    sys.exit(main())
