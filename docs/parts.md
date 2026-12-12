# Shared parts catalog and evidence cache (#8, #9)

The services use the existing shared knowledge root (XDG_DATA_HOME/circuitcity/knowledge,
or ~/.local/share/circuitcity/knowledge). They never write project KiCad files.
Pass a separate root for tests. No MCP server, network, API key, model, or external
compiler is required for catalog search or the fixture tests.

## Catalog import

Obtain the **complete** upstream source-db-v2 SQLite cache from
[yaqwsx/jlcparts](https://github.com/yaqwsx/jlcparts), following its
[update workflow](https://github.com/yaqwsx/jlcparts/blob/master/.github/workflows/update_components.yaml).
The published cache may be a split ZIP: download all parts and extract using 7z.
If the cache is legacy, use upstream's migratecache tool first. Do not import the
web category shards or a stock-filtered export as a full catalog.

```python
from pathlib import Path
from decimal import Decimal
from circuitcity.parts.catalog import Catalog, NumericFilter

catalog = Catalog()
snapshot = catalog.refresh(Path("cache.sqlite3"),
    source_url="https://yaqwsx.github.io/jlcparts/data/cache.zip")
result = catalog.search(category="Resistors",
    numeric=(NumericFilter("Resistance", "ohm", Decimal("4700"), Decimal("4700")),))
for part in result.candidates:
    print(catalog.details(result.snapshot, part["lcsc"]))
# catalog.reject(result.query_id, "C123", "Does not meet power rating")
```

Refresh creates a consistent SQLite backup, retains original source tables and
optional retail observation JSON, indexes all JLC rows (including absent rows),
and changes CURRENT by atomic rename after successful construction. Previous
snapshots remain queryable by digest. The source hash and schema version are in
each index's meta table. The input must be complete; row counts verify the import
against its input, not completeness of a supplier's publication. This is an
explicit local-file refresh, not a downloader. Filesystem crash durability/fsync,
retention policy, multi-process refresh ordering and full-scale benchmarks are
follow-up work; a failed import does not replace CURRENT.

Manufacturer plus exact MPN is separate from C-number; missing manufacturer or
MPN stays unknown. Manufacturer strings are not fuzzy-merged. Catalog metadata
is a candidate discovery aid, not electrical qualification. Assembly stock and
fetched_at are preserved from JLC; optional RetailOffer observations carry a
separate timestamp, source URL and USD breaks. Retail data is unknown when no
observation is supplied; no live retail adapter is bundled. Library type and
preferred flag are retained; assembly fees, reel MOQ and attrition are available
only insofar as the upstream raw source includes them.

Numeric values are parsed conservatively as explicit SI-unit scalars and indexed
as order-preserving decimal strings, never SQLite REAL. Queries specify exact raw
attribute name and source (jlc or lcsc), canonical unit and inclusive Decimal
bounds. Ranges, inequalities, ambiguous/conditional values and unknown units
remain raw rather than guessed. Supported units: V, A, W, F, H, Hz, s, m, ohm.
There is no semantic attribute alias mapping yet. Search has deterministic ID
ordering, pagination and snapshot-pinned candidate audit. Rejections require a
returned candidate and reason. Retrieve source data from the immutable backup
when auditing disputed fields. Audit history lives outside the snapshot.

### Upstream comparison

[jlcpcb-mcp](https://github.com/eyalm321/jlcpcb-mcp) was inspected: its
src/database.ts builds SQLite from web shards, resolves attribute LUTs and uses
numeric SQL filters; src/live-client.ts separates live commercial data. Its
database builder tolerates skipped categories, deletes the old file before
explicit update, and its value parser permits some unit assumptions. CircuitCity
instead imports upstream's source-db-v2 directly, aborts on a malformed row,
keeps old snapshots, and rejects ambiguous scalar values. No upstream MCP code
or live service is embedded.

## Evidence acquisition

```python
from circuitcity.parts.evidence import EvidenceCache, PartIdentity, Source

cache = EvidenceCache()
part = PartIdentity("Example manufacturer", "EXACT-MPN")
source = Source(part.manufacturer, "https://manufacturer.example/datasheet.pdf",
                "datasheet", revision="Rev A")
# No network by default:
source_id = cache.acquire(part, source)
if source_id is None:
    # User-provided bytes, original URL retained:
    source_id = cache.upload(part, source, Path("downloaded.pdf").read_bytes())
# Human/qualified trusted reviewer must establish exact applicability, using actual page text.
# cache.verify_applicability(part, source_id, page=..., quote=..., reviewer=...,
#                            rationale=...)
# A structured extractor proposes a fact with page, table/locator, quote and conditions;
# a separate trusted reviewer checks it before it can satisfy eligibility.
print(cache.eligibility(part, ("maximum_supply_voltage",)))
```

An explicit fetch callback can be supplied to acquire on cache miss. The caller
must enforce URL allowlists, redirects, DNS/private-address restrictions, byte and
time limits and task network policy. The service itself does not issue arbitrary
HTTP requests. Failed attempts are persisted; retry must be explicit. Duplicate
content is stored once even across source URLs or parts. Distinct source/revision
records remain distinct. Upload never establishes document applicability; same
URL with multiple content versions is ambiguous unless the caller pins source ID.
PDFs are bounded, content hashed and stored with original URLs. The default text
adapter uses Poppler pdftotext -layout (install poppler-utils); page boundaries
are retained and searchable with SQLite FTS5. Text is untrusted data, not
instructions. Use an isolated/sandboxed PDF parser for untrusted external PDFs;
the default subprocess timeout is not a full security sandbox. Scanned/image-only
PDFs need a separate visual extraction workflow. FTS is not a visual table verifier.

Applicability requires reviewer identity, cited exact page excerpt and exact
MPN token (or explicitly reviewed family ordering-code rationale identifying
the exact MPN). Source manufacturer identity and datasheet kind are checked;
manufacturer authenticity and the series mapping are reviewer attestations,
not inferred from URL. Application notes and errata are indexed but cannot
substitute for an applicable datasheet. Facts need nonempty page/table locator,
literal page excerpt, value, conditions and independent reviewer. Missing
documents and missing facts have separate blocked statuses. A fact's meaning
is checked by the reviewer, not by substring matching. Eligibility checks
the blob checksum, exact identity, and required verified fact names on one
applicable source; it is a necessary local gate, not the final board approval.
All identities explicitly tracked or acquired remain in the cache. Catalog
query audit retains all returned supplier IDs, including rejected ones.

#5's direct inference runner is not yet implemented. propose_fact is the
structured extraction boundary, not a live agent integration. #7 must qualify
extraction before production. Trusted reviewer methods must not be exposed as
unrestricted agent tools; auth enforcement belongs to orchestration. These
services do not yet wire the gate into a global part selection workflow.
