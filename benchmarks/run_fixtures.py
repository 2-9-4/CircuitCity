#!/usr/bin/env python3
"""Offline fixture checks; optionally run the exact native KiCad oracle on copies."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from circuitcity.storage.workspace import KICAD_VERSION, init_workspace


ROOT = Path(__file__).resolve().parent / "kicad_roundtrip"
PIN = KICAD_VERSION


def verify_checksums():
    fixtures = ROOT / "fixtures"
    expected = set()
    for line in (fixtures / "SHA256SUMS").read_text().splitlines():
        digest, relative = line.split(maxsplit=1)
        path = fixtures / relative.lstrip("*")
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(fixtures):
            raise ValueError(f"Invalid fixture path: {relative}")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Fixture checksum mismatch: {relative}")
        expected.add(path.resolve())
    actual = {p.resolve() for p in fixtures.rglob("*") if p.is_file()
              and p.name not in {"README.md", "SHA256SUMS"}}
    if expected != actual:
        raise ValueError("Fixture inventory differs from SHA256SUMS")


def smoke_workspace(output, version):
    """Exercise a fresh CLI-compatible workspace using only the pinned native oracle."""
    output.mkdir()
    root = output / "board"
    manifest = init_workspace(root, knowledge_root=output / "knowledge")
    native = root / "native"
    sch = native / f"{manifest.name}.kicad_sch"
    pcb = native / f"{manifest.name}.kicad_pcb"
    netlist = output / "netlist.xml"
    erc = output / "erc.json"
    drc = output / "drc.json"
    commands = {
        "netlist": ["kicad-cli", "sch", "export", "netlist", "--format", "kicadxml",
                    "-o", str(netlist), str(sch)],
        "erc": ["kicad-cli", "sch", "erc", "--format", "json", "--severity-all",
                "--exit-code-violations", "-o", str(erc), str(sch)],
        "drc": ["kicad-cli", "pcb", "drc", "--format", "json", "--severity-all",
                "--exit-code-violations", "-o", str(drc), str(pcb)],
    }
    report = {"version": version, "commands": {}, "passed": False}
    try:
        for name, argv in commands.items():
            result = subprocess.run(argv, cwd=native, capture_output=True, text=True,
                                    timeout=120)
            report["commands"][name] = {
                "argv": argv, "returncode": result.returncode,
                "stdout": result.stdout, "stderr": result.stderr,
            }
            if result.returncode not in ({0} if name == "netlist" else {0, 5}):
                raise ValueError(f"Native workspace {name} failed: {result.returncode}")
        if ET.parse(netlist).getroot().tag != "export":
            raise ValueError("Invalid native netlist export")
        for path in (erc, drc):
            if not isinstance(json.loads(path.read_text(encoding="utf-8")), dict):
                raise ValueError(f"Invalid native report: {path}")
        report["passed"] = True
    except (OSError, ValueError, ET.ParseError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
        raise ValueError(f"Workspace smoke failed; inspect {output / 'report.json'}") from exc
    finally:
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n",
                                            encoding="utf-8")
    print(output / "report.json", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true", help="Require KiCad " + PIN)
    parser.add_argument("--output", type=Path, help="Persistent new native result directory (default: unique directory under /tmp)")
    args = parser.parse_args()
    if args.output and not args.native:
        parser.error("--output requires --native")
    try:
        verify_checksums()
        subprocess.run([sys.executable, "-m", "unittest", "discover", "-v"],
                       cwd=ROOT, check=True, timeout=120)
        if args.native:
            version = subprocess.check_output(["kicad-cli", "--version"], text=True, timeout=15).strip()
            if version != PIN:
                raise ValueError(f"Require KiCad {PIN}; found {version!r}")
            output = (args.output.resolve() if args.output else
                      Path(tempfile.mkdtemp(prefix="cc-fixtures-")) / "run")
            if output.exists() or ROOT == output or ROOT in output.parents or output in ROOT.parents:
                raise ValueError("Use a fresh output directory outside the benchmark tree")
            output.mkdir(parents=True, exist_ok=False)
            print(f"Native evidence directory (retained): {output}", flush=True)
            subprocess.run([sys.executable, str(ROOT / "spike.py"),
                            str(ROOT / "fixtures/original"), str(output / "fixture"),
                            "--version", version, "--backends", "direct"],
                           cwd=ROOT, check=True, timeout=600)
            smoke_workspace(output / "workspace-smoke", version)
            verify_checksums()
            print(f"Native fixture and workspace smoke checks passed: {output}", flush=True)
        else:
            print("Native KiCad oracle not run (use --native); offline fixtures passed.")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"fixtures: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
