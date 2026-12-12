# Offline datasheet corpus

The manifest lists exact filenames and upstream URLs for the initial corpus.
Only original, unmodified PDFs with verified redistribution permission belong
in `pdfs/`. The Raspberry Pi entries are candidates under
[CC BY-ND 4.0](https://creativecommons.org/licenses/by-nd/4.0/) and
[Raspberry Pi's licensing policy](https://www.raspberrypi.com/licensing/).
Copyright remains with Raspberry Pi Ltd; retain each PDF's full colophon and
notices. The project's own code license does not supersede these terms.
Confirm the exact PDF license before committing. If it differs, leave it local.
Do not crop, optimize, recompress, or modify the PDFs.

The other manufacturers' PDFs are for local testing only unless redistribution
permission is established separately. Place those under `local/` (ignored by
Git), not `pdfs/`. Manifest entries are candidate identities, not verified
applicability or ground truth. Reuse existing local copies if available.

## Populate and pin

Install Poppler tools (`sudo apt install poppler-utils`) once. Download each
desired document from its direct manufacturer link in manifest.json, one time,
using the exact filename listed. No JLC/LCSC sources are needed. No script
downloads anything. Inspect the public PDF license and run:

```sh
python benchmarks/pin_datasheets.py --confirm-redistribution
pytest tests/test_parts_corpus.py -v
git add tests/fixtures/datasheets/pdfs/ tests/fixtures/datasheets/lock.json
git commit -m "Pin original redistributable datasheet fixtures"
```

The pin utility records exact bytes, size, physical page count, and build
revision if printed on the first two pages. It checks for the expected license
notice in public PDFs, but that is not a substitute for license review.
It refuses changed pinned revisions. CI rejects unpinned or missing public
PDFs, and runs the real Poppler parser/indexer on every pinned public file.
An empty corpus initially skips the PDF parameterized cases, visibly; the
first manifest/lock commit is not proof of real PDF testing.

Optional private corpus (never add to Git):

```sh
python benchmarks/pin_datasheets.py --local
CIRCUITCITY_TEST_LOCAL_PDFS=1 pytest tests/test_parts_corpus.py -v
```

The local lock is also ignored. No automatic updates, re-downloads, model
downloads or network requests occur. Preserve these bytes even if upstream
issues a new revision. Curate independent expected facts in expected/ for
later #7 qualification.
