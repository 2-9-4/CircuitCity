#!/usr/bin/env python3
"""Pin manually obtained PDFs; never performs network requests."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1] / "tests/fixtures/datasheets"


def inspect_pdf(path, public):
    data = path.read_bytes()
    if not data.startswith(b"%PDF-") or not 0 < len(data) <= 64 * 1024 * 1024:
        raise ValueError(f"Not a bounded PDF: {path}")
    first = subprocess.run(["pdftotext", "-f", "1", "-l", "2", "-layout", str(path), "-"],
                           capture_output=True, check=True, timeout=60).stdout.decode("utf-8")
    text = " ".join(first.split())
    if public and not ("CC BY-ND" in text or "CC BY–ND" in text or
                       "Attribution-NoDerivatives 4.0" in text):
        raise ValueError(f"No expected license notice on first two pages: {path}")
    info = subprocess.run(["pdfinfo", str(path)], capture_output=True, check=True,
                          timeout=60).stdout.decode("utf-8")
    pages = re.search(r"^Pages:\s*(\d+)", info, re.MULTILINE)
    if pages is None or int(pages.group(1)) < 1:
        raise ValueError(f"Unknown PDF page count: {path}")
    version = re.search(r"build-version:\s*(\S+)", text, re.IGNORECASE)
    return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
            "pages": int(pages.group(1)), "revision": version.group(1) if version else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="Pin local-only documents instead")
    parser.add_argument("--confirm-redistribution", action="store_true",
                        help="Confirm each public PDF license/attribution was reviewed")
    args = parser.parse_args()
    if not args.local and not args.confirm_redistribution:
        parser.error("Review the actual license notices, then use --confirm-redistribution")
    entries = json.loads((ROOT / "manifest.json").read_text())["documents"]
    folder = ROOT / ("local" if args.local else "pdfs")
    lock = folder / "lock.json" if args.local else ROOT / "lock.json"
    prior = json.loads(lock.read_text()) if lock.exists() else {"schema_version": 1, "documents": {}}
    records = dict(prior["documents"])
    allowed = {e["filename"]: e for e in entries
               if e["distribution"] == ("local" if args.local else "public")}
    paths = sorted(folder.glob("*.pdf"))
    if not paths:
        parser.error(f"No PDFs in {folder}")
    for path in paths:
        if path.name not in allowed:
            raise ValueError(f"Not declared in manifest: {path}")
        entry = allowed[path.name]
        record = inspect_pdf(path, not args.local)
        if entry["id"] in records and records[entry["id"]] != record:
            raise ValueError(f"Pinned revision changed: {entry['id']}; review explicitly")
        records[entry["id"]] = record
        print(f"{entry['id']}: {record['pages']} pages, {record['sha256']}")
    for entry in allowed.values():
        if entry["id"] in records and not (folder / entry["filename"]).is_file():
            raise ValueError(f"Missing already-pinned PDF: {entry['filename']}")
    temp = lock.with_suffix(".tmp")
    temp.write_text(json.dumps({"schema_version": 1, "documents": records},
                               sort_keys=True, indent=2) + "\n", encoding="utf-8")
    temp.replace(lock)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
