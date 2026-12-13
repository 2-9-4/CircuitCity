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
HTTP requests; use the guarded DownloadCache below for explicit acquisition. Failed attempts are persisted; retry must be explicit. Duplicate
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

#5's direct runner is now integrated through the operation below. propose_fact is
still a proposal boundary, not an approval. #7 must qualify
extraction before production. Trusted reviewer methods must not be exposed as
unrestricted agent tools; auth enforcement belongs to orchestration. These
services do not yet wire the gate into a global part selection workflow.


## Guarded acquisition (opt-in)

Use one shared knowledge directory for all projects on this IP. The following
example assumes the exact source URL and host are already known. Do not use
a new temporary root for live tests or reset the request ledger to bypass limits.

```python
from circuitcity.parts.downloads import DownloadCache
from urllib.parse import urlsplit

# Configure only explicitly reviewed supplier/manufacturer hosts.
downloads = DownloadCache(allowed_hosts=("manufacturer.example",))
# First try offline, including raw downloads not yet indexed.
sid = cache.acquire(part, source, fetch=downloads.fetch, retry_failed=True)
# Only when the operator has approved a single network request:
# sid = cache.acquire(part, source,
#     fetch=lambda url: downloads.fetch(url, allow_network=True), retry_failed=True)
```

No JLC/LCSC traffic in default tests. Every live GET is reserved in a shared
SQLite ledger before execution under a Linux flock. Defaults are one in-flight
request, >=30 seconds between starts, <=20 requests per rolling 24h, >=24h
global cooldown on 403/429 and >=1h on 5xx or interrupted transfers. Longer
Retry-After values win. No automatic retries, redirects, HEADs, URL discovery,
or proxy inheritance. HTTPS, explicitly approved exact host, no query strings,
credentials or nonstandard ports. Use trusted DNS and OS network isolation
where appropriate; the host allowlist is not a DNS-rebinding defense.
Separate machines/roots do not coordinate automatically.

Raw responses are persisted by exact URL before extraction; completed bytes
are reused indefinitely without freshness probes. Failed parse/indexing does
not erase the download. Interrupted downloads retain partial bytes; a new
explicit request can use Range/If-Range only with a strong ETag. A 200 response
restarts safely if the server ignores Range; a mismatched 206 is rejected.
A response with no strong validator must be restarted. No automatic fallback
on HTTP errors. Limits are conservative local choices, not supplier quotas.
The default size cap is 64 MiB (PDF-focused); upstream full catalog split
archives still require explicit local acquisition/import outside this service.

## Structured extraction with #5

Register `register_extraction(operations)` before constructing the scheduler
with `validators=operations.validators()` and
`checkers={(CHECK.check_id, CHECK.implementation_version): check_extraction}`. Use `prepare_extraction` with the
shared EvidenceCache, project scheduler, exact part/source/page, required fact
name, a verbatim bounded excerpt, explicitly configured ExecutionProfile and
Budget. It publishes a hashed input artifact and returns a deterministic
TaskSpec keyed by exact excerpt/source, profile, budget and operation version.
Enqueue it, claim it and run the configured DirectRunner or offline MockRunner.
Complete via the scheduler (mandatory independent verbatim quote check) before calling `store_proposal(cache, scheduler,
task, result)`. The latter checks schema and that the quote actually occurs
in the granted excerpt, stores an idempotent unreviewed fact, and never grants
eligibility. Re-enqueueing an already successful identical task does not run
it again. A missing fact is represented explicitly; human review is still
required, and production model qualification remains #7. The current cache
does not yet share model inference results across different projects.


Completed raw bytes are checked against their stored SHA-256 and size on reuse;
corruption blocks rather than silently re-downloading. Non-rate-limit 3xx/4xx
responses are negatively cached per exact URL across restarts and parts. A
403/429 is instead governed by the persistent global cooldown. If an operator
needs to invalidate a cached response, preserve the existing ledger; there is
no automatic refresh.

For a real local-only inference test after manually uploading an already
available PDF and verifying applicability, run:

```sh
python benchmarks/run_datasheet_extraction.py --help
```

Pass the exact reviewed source ID, page, MPN, a file containing a verbatim
excerpt, and your installed local Ollama model/digest/version. Use the same
--work path and unchanged arguments on subsequent runs: accepted task
outputs are reused without calling Ollama again. Failed or blocked tasks do not
automatically retry. The script does not contact JLC/LCSC or any manufacturer.


## Pinned extraction quality benchmark

`tests/fixtures/datasheets/expected/cases.json` binds independently curated
answers to exact committed PDF hashes and physical pages. It includes
conditional clock frequencies, memory and package distinctions, VSYS operating
range vs absolute maximum, USB design guidance, and explicit abstention cases.
References were curated from the exact pinned page text printed by offline
CI; figure/caption and text cases are not visual pinout/table verification.
No evaluated model generated the reference answers.

```sh
pytest tests/test_parts_evaluation.py -v
WORK=$(mktemp -d /tmp/circuitcity-datasheet-eval.XXXXXXXX)
python benchmarks/run_datasheet_eval.py --work "$WORK" \
  --model YOUR_INSTALLED_TAG --digest FULL_DIGEST --version DAEMON_VERSION \
  --confirm-cloud-disabled
```

The harness only reads committed PDFs and contacts the configured loopback
Ollama daemon. It never contacts JLC/LCSC/manufacturers or updates the shared
production evidence cache. Inputs exclude the expected answers. It uses
the same operation and independent verbatim checker as the production runner,
then scores value, unit, supporting quote, conditions, locator and abstention
against a deliberately conservative curated allowlist. Semantically equivalent
wording outside the allowlist may fail; inspect failures before expanding it.
It reports semantic false assertions and false acceptances by the scheduler's
structural gate separately, plus accuracy, usage and latency. These are
benchmark results, not production eligibility or #7 qualification.

The run key includes profile, budget, prompt, schema, checker, scoring version,
case records and exact extracted excerpt hashes. Keep --work and arguments
unchanged to resume; accepted outputs and completed case records are reused.
A changed config creates a distinct run. No automatic failed-task retry or
provider fallback. Use one evaluation process per work directory.


## Full-catalog performance check (local file only)

If an existing complete source-db-v2 SQLite file is available, import it
explicitly and measure the real catalog once:

```sh
python benchmarks/run_catalog_benchmark.py \
  --import-source /path/to/cache.sqlite3 \
  --source-url https://yaqwsx.github.io/jlcparts/data/cache.zip
```

Subsequent runs should omit --import-source to reuse the current snapshot
(or pass --snapshot). This benchmarks audited indexed searches, import time,
part counts and disk footprint without downloads. The complete upstream
source is not committed to this repository.


### Diagnosing evaluation execution failures

The report retains stable per-case failure codes and now prints them, including
for cached results. Provider/profile-wide failures stop new inference requests
rather than repeating the same failure across the corpus. The summary separates
valid proposals from execution failures; an empty proposal set has no measured
proposal accuracy. Keep failed records for diagnosis. After fixing the underlying
problem, rerun with the same arguments and add `--retry-no-proposal` to explicitly
revise terminal tasks without valid proposals. Original reports are copied to
history, successful results are reused, and the scheduler retains attempt
history. This flag does not change the run key. No external downloads are involved.


### Ollama structured-output compatibility

The v1 datasheet fact schema allowed a quote of up to 4096 characters.
llama.cpp versions have rejected large string maxLength grammar repetition
bounds (see ggml-org/llama.cpp issues #25746 and #26596). The v2 operation
and payload schema cap quotes at 1024 characters, keep independent local
Pydantic validation and require a short contiguous supporting quote. This is
a suspected compatibility fix, not a confirmed diagnosis of the user's
daemon. Non-200 responses now retain only the fixed API endpoint and
HTTP status (e.g. OLLAMA_HTTP_ERROR_CHAT_500); no raw response bodies are
stored. The schema change produces a new benchmark run identity; prior
failed results and PDFs are preserved. No external request, automatic
model download, schema-free fallback, or automatic retry is introduced.


### v3 line-addressed extraction (after real qwen3:4b run)

The v2 HTTP issue was resolved on the user's daemon, but 0/17 strict cases
passed (14 valid proposals, five structurally accepted, 17 usage reports).
The model was responsible for freeform locator labels and exact PDF whitespace.
The v3 schema asks only for a found decision, value, conditions, and numbered
source-line range. The trusted host constructs the exact original contiguous
quotation and a physical PDF page / excerpt-relative line locator. Explicit
table/figure labels in the chosen span are retained as source mentions, not
as inferred section identities. Missing decisions never create facts even if
the model filled unused fields; the raw decision stays in the attempt record.
Invalid bounds, oversized spans, missing values and nonliteral evidence still
fail closed. No model-written text is used as a citation locator.

Scoring v2 replaces freeform locator string matching with deterministic source
location; the unchanged reference values, conditions, supporting phrases and
abstention expectations are still checked. Previous runs remain preserved
and are not comparable as identical protocols. This is not model qualification:
a valid line selection can still support the wrong value, and human review
remains mandatory. The benchmark records raw decisions and resolved facts.


### v4 extraction prompt and input rendering

The real v3 qwen3:4b run returned 17 valid proposals but abstained on all
17 cases (0/13 positive, 4/4 negative). The v4 operation eliminates the
redundant early found boolean and uses empty value plus zero line bounds
for abstention. A trusted operation-specific renderer presents the checked
input as readable numbered text rather than JSON encoded inside another
JSON string. The question follows the evidence, with balanced positive
and negative examples unrelated to the test corpus. Source lines are
still untrusted and only granted hash-checked bytes reach the renderer.
Other runner operations keep the default input format. Contradictory
abstentions fail closed. No reference answers changed; positive recall
and negative accuracy are reported separately. The new protocol gets a
new run ID. Its actual model performance has not yet been measured.


### Pi / Nemotron extraction evaluation

The same pinned ground truth can be evaluated via main's isolated Pi SDK
runner (T2) or direct Ollama (T1). Pi uses three scoped broker tools: read
the exact numbered excerpt, stage a typed LineProposal, and seal the result.
No supplier, filesystem, shell, approval or download tools are granted.
The identical scheduler evidence check and scorer are used for both engines.
The per-run identity includes Pi SDK, Node, worker/lock hashes, tool schemas,
instruction, request limits and model digest; existing direct runs are
unchanged. No automatic SDK/model installs or unsandboxed fallback.

```sh
MODEL=nemotron-3.5-bolt:e4b
DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | jq -r --arg model "$MODEL" '.models[] | select(.name == $model) | .digest')
VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version)
python benchmarks/run_datasheet_eval.py --engine pi --work "$WORK" \
  --model "$MODEL" --digest "$DIGEST" --version "$VERSION" --confirm-cloud-disabled
```

Use the same installed worker, Node and Bubblewrap configuration as the
successful run_pi.py smoke. Defaults are 8192 context, 60000 cumulative
prompt tokens, 4096 cumulative generated tokens, 512 per turn, 12 inference
requests and 10 tool calls per case. Optional --node, --worker-dir and
--runtime-root mirror the smoke tool. Results include per-case tool
provenance and bounded redacted runtime diagnostics. Real model quality
must be measured locally; the offline broker fixture does not qualify it.


### Pi extraction two-call submission

First actual Nemotron/Pi extraction run (operator report, ae538534...):
6/17 strict correct, 11/17 sealed, 6 missing submissions, five condition-only
mismatches. All eight submitted positive answers passed the value and evidence
checks; all three submitted negative answers correctly abstained. This is not
a pass: the missing submissions and mismatched conditions remain errors.

The previous three-call protocol required the model to copy an artifact UUID,
SHA-256 and schema metadata into the last call. The two-call protocol reads
the single granted input with no arguments and submits the typed answer
directly. The broker derives the immutable references and schema metadata,
stages and seals the proposal within the same tool transaction. The existing
scheduler independently checks the same evidence and human review still gates
eligibility. No tool has filesystem/network/approval capabilities beyond
the existing scoped artifact operations. New Pi tool schemas and instructions
create a new run identity; old runs are retained. Per-case broker audit
includes stable error codes and digests, not raw request bodies. The summary
reports value+evidence correct and conditions-only mismatches separately
without weakening strict scoring. Actual condition outputs need inspection
before changing the reference allowlists.


### Two-call compatibility regression and bounded smoke

Operator run 227b98dc... failed all 17 cases with OLLAMA_UPSTREAM_HTTP_ERROR
before tool execution. The new argument-free read schema was the primary
suspect, not a confirmed root cause. Restore a nonempty required string
argument (source=assigned), without making the model copy artifact IDs.
Pi upstream HTTP errors now stop the run, and the benchmark prints the
redacted upstream HTTP status from gateway diagnostics. Use
`--max-new-cases 1` for a canary; omit it to resume the same run, reusing
completed cases. This limit is not part of the run identity.
The operator's earlier conditions outputs were all "not stated" despite
explicit qualifiers in the cited lines, so add a conditional positive
example to the Pi instruction without modifying reference answers.
No new supplier or manufacturer traffic. Actual daemon compatibility
remains to be tested on the operator's machine.

### Full-catalog price schedule compatibility

A real upstream snapshot contained repeated (supplier ID, channel, minimum
quantity) keys, which caused v1 import to abort. Schema v2 retains all price
rows in a nonunique index. Details returns distinct complete tiers, not a
chosen cheapest/last value; raw source and indexed duplicate rows are retained.
Conflicting matching tiers are ambiguous, not a usable price. Sourcing must
reject ambiguous matching tiers (the #11 draft already requires exactly one).
The benchmark counts groups with repeated starts, including exact duplicates.
Existing schema-v1 snapshots remain readable; explicitly reimport to produce a
v2 snapshot. Other invalid numeric price data still fails closed atomically.

### Catalog import performance (schema v3)

Operator full-scale v2 benchmark: 5,980,372 components; 333.55 s import;
3,761,291,264 bytes retained source; 10,533,064,704 bytes index; 176 repeated
assembly price starts; median category queries 352–910 ms. Zero network.
Schema v3 batches inserts, caches bounded exact string normalization, builds
secondary indexes after data load, and adds category/LCSc ordering index
plus ANALYZE. These are targeted optimizations, not measured speedup claims.
Refresh now checks for an already published matching snapshot after a
consistent source backup/hash, before indexing. Ordinary searches use an
existing snapshot without any copy/rebuild. Benchmark progress goes to stderr
and phase timestamps go into JSON, with two common passive query probes.
Old snapshots remain readable, and no schema-v3 rebuild is automatic.
Reimporting v2 data creates a separate v3 snapshot; allow ample disk space
for both and temporary index sorting. No automatic deletion of history.
