#!/usr/bin/env python3
"""Check a reviewed electrical interface sidecar against a saved KiCad XML export."""
import argparse
import json
from pathlib import Path
from circuitcity.cad.native import read_netlist
from circuitcity.contracts.base import load_record
from circuitcity.contracts.electrical import ElectricalContract, ElectricalReview
from circuitcity.contracts.electrical_checks import check_electrical, port_notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--netlist", type=Path, required=True)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--notes", type=Path, help="Optional generated text annotation")
    args = parser.parse_args()
    contract = load_record(ElectricalContract, args.contract.read_bytes())
    review = load_record(ElectricalReview, args.review.read_bytes()) if args.review else None
    report = check_electrical(contract, read_netlist(args.netlist), review)
    if args.notes:
        args.notes.write_text(port_notes(contract), encoding="utf-8")
    print(json.dumps({"passed": report.passed, **report.model_dump(mode="json")}, indent=2))
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
