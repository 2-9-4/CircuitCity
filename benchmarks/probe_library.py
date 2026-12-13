#!/usr/bin/env python3
"""Inspect installed native KiCad assets without approving or downloading anything."""
import argparse
import json
from pathlib import Path

from circuitcity.parts.library import local_symbol_asset, symbol_pins, footprint_pads, digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", type=Path, required=True)
    parser.add_argument("--symbol-name", required=True)
    parser.add_argument("--footprint", type=Path, required=True)
    parser.add_argument("--footprint-name", required=True)
    args = parser.parse_args()
    symbol = local_symbol_asset(args.symbol, args.symbol_name)
    footprint = args.footprint.read_bytes()
    pins = symbol_pins(symbol, args.symbol_name)
    pads = footprint_pads(footprint, args.footprint_name)
    print(json.dumps({"symbol_name": args.symbol_name, "symbol_sha256": digest(symbol),
        "footprint_name": args.footprint_name, "footprint_sha256": digest(footprint),
        "pins": pins, "pads": sorted(pads),
        "missing_pads": sorted(set(pins) - pads), "extra_pads": sorted(pads - set(pins)),
        "qualification": "inspection_only_not_reviewed", "network_requests": 0}, indent=2))
    return 0 if set(pins) == pads else 1


if __name__ == "__main__":
    raise SystemExit(main())
