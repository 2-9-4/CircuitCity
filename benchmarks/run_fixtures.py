#!/usr/bin/env python3
"""Offline fixture checks; optionally run the exact native KiCad oracle on copies."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent / "kicad_roundtrip"
PIN = "10.0.9"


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true", help="Require KiCad " + PIN)
    parser.add_argument("--output", type=Path, help="Persistent new native result directory")
    args = parser.parse_args()
    if args.output and not args.native:
        parser.error("--output requires --native")
    try:
        verify_checksums()
        subprocess.run([sys.executable, "-m", "unittest", "discover", "-v"],
                       cwd=ROOT, check=True, timeout=120)
        if args.native:
            version = subprocess.check_output(["kicad-cli", "--version"], text=True, timeout=15).strip()
            if not re.match(r"^" + re.escape(PIN) + r"(?:$|[+~ -])", version):
                raise ValueError(f"Require KiCad {PIN}; found {version!r}")
            def run(output):
                subprocess.run([sys.executable, str(ROOT / "spike.py"),
                                str(ROOT / "fixtures/original"), str(output),
                                "--version", version, "--backends", "direct"],
                               cwd=ROOT, check=True, timeout=600)
            if args.output:
                run(args.output.resolve())
            else:
                with tempfile.TemporaryDirectory(prefix="cc-fixtures-") as temp:
                    run(Path(temp) / "run")
            verify_checksums()
        else:
            print("Native KiCad oracle not run (use --native); offline fixtures passed.")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"fixtures: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
