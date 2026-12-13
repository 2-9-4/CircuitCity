#!/usr/bin/env python3
"""Print small source excerpts from already pinned PDFs, without networking."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1] / "tests/fixtures/datasheets"
PATTERNS = {
    "rp2040": [r"264\s*[kK][bB]", r"133\s*MHz", r"30\s*(?:multi.functional\s*)?GPIO",
               r"12.bit\s*ADC", r"8\s*(?:PIO\s*)?state machines", r"QFN.?56"],
    "rp2350": [r"520\s*[kK][bB]", r"150\s*MHz", r"48\s*GPIO", r"30\s*GPIO",
               r"12\s*(?:PIO\s*)?state machines", r"QFN.?80"],
    "pico2": [r"4\s*MB", r"26\s*(?:multi.functional\s*)?GPIO", r"520\s*[kK][bB]",
              r"1\.8\s*(?:V\s*)?(?:to|–|-)\s*5\.5", r"150\s*MHz"],
    "rp2040-hardware": [r"27\s*Ω", r"27\s*ohm", r"12\s*MHz", r"100\s*nF"],
}


def main():
    entries = json.loads((ROOT / "manifest.json").read_text())["documents"]
    pins = json.loads((ROOT / "lock.json").read_text())["documents"]
    for entry in entries:
        key = entry["id"]
        if key not in PATTERNS or key not in pins:
            continue
        path = ROOT / "pdfs" / entry["filename"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == pins[key]["sha256"]
        text = subprocess.run(["pdftotext", "-layout", str(path), "-"],
                              capture_output=True, check=True, timeout=60).stdout.decode()
        pages = text.split("\f")
        print(f"DOCUMENT {key}")
        for pattern in PATTERNS[key]:
            n = 0
            for i, page in enumerate(pages, 1):
                lines = page.splitlines()
                for j, line in enumerate(lines):
                    if re.search(pattern, line, re.I):
                        print(f"PAGE {i} LINE {j + 1} PATTERN {pattern}")
                        print("\n".join(lines[max(0, j-2):j+3]))
                        n += 1
                        break
                if n == 2:
                    break


if __name__ == "__main__":
    main()
