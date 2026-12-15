# Docling document benchmark (experimental)

The existing V1–V4 runners are unchanged. This ablation uses the same pinned
615-page RP2040 PDF, 23 fields, 56 members, 10 batches and V3 evidence checks.
No agent navigation or answer-key page locations. No production qualification.

## Install and parse once

Use the existing project environment or a separate Python 3.12 venv with the
project installed. Docling pulls in PyTorch and layout/table models; install
these explicitly once before running offline. The default conversion is CPU,
OCR disabled for the born-digital PDF, accurate TableFormer, remote services
disabled. The persistent cache lives in the checkout under `.cache/docling/` (git-ignored).
Run commands from the repository root. Keep model artifacts and both parsed
cache versions separate from source control and do not delete them between runs.

    python -m pip install 'docling>=2.70,<3' 'docling-graph==1.9.1'
    CACHE="$PWD/.cache/docling"
    mkdir -p "$CACHE/models"
    docling-tools models download --output-dir "$CACHE/models" layout tableformer
    python -m benchmarks.run_document_eval_docling --prepare-only \
      --cache "$CACHE/parsed" --artifacts "$CACHE/models"

Download models only if they have not already been installed. For an existing
temporary cache, stop any active preparation first, then migrate from the
original shell (where CACHE still points at the old directory):

    OLD_CACHE="$CACHE"
    NEW_CACHE="$PWD/.cache/docling"
    mkdir -p "$NEW_CACHE"
    for name in models parsed parsed-v2; do
      if [ -e "$OLD_CACHE/$name" ]; then
        if [ -e "$NEW_CACHE/$name" ]; then
          printf 'Destination exists; not moving %s\n' "$name" >&2
        else
          mv -T -- "$OLD_CACHE/$name" "$NEW_CACHE/$name"
        fi
      fi
    done
    CACHE="$NEW_CACHE"

If the old shell is gone, set OLD_CACHE to the actual previous
/tmp/cc-docling.* directory before running the loop. Do not merge caches or
overwrite checkpoints. The old complete parsed cache and the partial parsed-v2
cache can coexist; changing their location does not change the preparation
recipe. Resume with the exact same conversion settings and script revision
used for the checkpoints. Existing evaluation workspaces may also be moved
to distinct directories under "$CACHE/runs"; preserve graph.log files.

Use --device cuda if desired after freeing GPU memory. Keep the cache path for
all later experiments. The manifest records the pinned source, installed
Docling versions, model artifact hashes, conversion time and output hashes.
Preparation now processes 32 physical pages per range using one reusable converter.
Each range logs conversion and Markdown export separately and atomically saves
a checksummed checkpoint containing the Docling JSON with absolute provenance.
Rerun with the same settings and cache directory to resume; only unfinished
ranges are converted. A recipe mismatch fails closed. Use one preparer per cache.
The completed document.json is a chunk index, not a single DoclingDocument.
The pages.json contract is unchanged; old complete caches remain readable.
No page images or OCR in this experiment. Tables are preserved as Markdown;
figures are placeholders. Cross-page structure, including headings or tables,
may differ at range boundaries; this is a separate benchmark recipe.

For a short CUDA timing test using already downloaded models:

    python -m benchmarks.run_document_eval_docling --prepare-only \
      --cache "$CACHE/parsed-v2" --artifacts "$CACHE/models" --device cuda \
      --chunk-pages 32 --layout-batch-size 16 --prepare-chunk-limit 2

Remove --prepare-chunk-limit to finish the same cache. No inference is possible
until the complete manifest is written. --threads controls model CPU threads;
--parser-threads 8 explicitly sets native parser concurrency on newer Docling
releases (omit it on older releases). --layout-batch-size controls GPU layout
batching, --table-batch-size controls table-stage batching, and --table-mode
fast trades table quality for speed. Use separate caches when changing settings.
CUDA availability is checked, but CPU postprocessing remains. Timings include
cold model initialization in the first range; manifest conversion_ms/export_ms
are cumulative across checkpoints, elapsed_ms is the final invocation only.

## Compare local models

    WORK="$CACHE/runs/$(date +%Y%m%d-%H%M%S)"
    VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version)
    for MODEL in qwen3.5:4b nemotron-3.5-bolt:e4b; do
      DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | jq -r --arg m "$MODEL" '.models[] | select(.name==$m) | .digest')
      python -m benchmarks.run_document_eval_docling --cache "$CACHE/parsed" \
        --work "$WORK" --model "$MODEL" --digest "$DIGEST" --version "$VERSION" \
        --confirm-cloud-disabled --batch-id identity-2 --batch-id power-1
    done

Remove the two --batch-id options to complete the remaining batches in the same
workspace. A partial run exits nonzero. Use a fresh work directory to explicitly
repeat a failed or interrupted batch. The native path is the existing pinned
Ollama backend with one structured extraction request, no tools, no retries and
thinking off (use --think on for a separately fingerprinted experiment).
Context 16384, max output 4096, evidence bytes 30000, at most eight whole pages.
The entire Markdown corpus is indexed using SQLite FTS5 BM25. Question-derived
terms drive deterministic round-robin page selection, shared across models.
Each page includes Docling's layout plus Poppler numbered text; the latter alone
is used by the original evidence validator. This prevents falsely treating
generated Markdown lines as original source references, but may reject correct
facts whose layout is only evident in Docling. Byte caps aren't tokenizer counts;
native usage is checked after inference.

## Docling Graph ablation

Add --engine graph to the same command. This explicitly uses Docling Graph's
run_pipeline with the existing dynamic Pydantic questionnaire, selected
Markdown, local Ollama provider, direct contract, no chunking or gleaning,
zero configured retries, and a subprocess wall deadline. It uses a fresh home
and an allowlisted environment without ambient API keys; no remote provider is
configured. The third-party library is NOT under CircuitCity's production
network sandbox, so run only the pinned public fixture on a cloud-disabled
daemon. Token usage, underlying request count, actual context, thinking and
internal schema fallback behavior are not independently metered; do not compare
graph usage as zero or treat graph results as production-qualified. The final
instance must still pass the exact questionnaire schema and original citation
validation. Graph logs are under each attempt, and error details can be inspected
there if the installed package API differs. First run a single batch.
 
Reports contain selected page IDs, rankings, evidence hashes, elapsed time,
member status and native usage. Compare evidence hashes for equal input across
models. Validator-passing proposals are not semantic accuracy. The full
Docling/Graph installation and real model inference need operator validation;
the unit test exercises deterministic retrieval and citation packing only.

## First operator smoke results (2026-12-13)

Full-document v1 cache (615 pages, 870 tables, 179 pictures). Native runs
used identical evidence hashes per batch, thinking off. These are development
results, not accuracy or qualification scores.

| Engine/model | Batches structurally valid | Proposed / partial / rejected members | Total elapsed |
| --- | --- | --- | --- |
| native Nemotron Bolt E4B | 2/2 | 1 / 1 / 6 | 16.514 s |
| native Qwen3.5 4B | 2/2 | 5 / 2 / 1 | 31.340 s |
| Graph Nemotron Bolt E4B | 0/1 | no answers | 28.980 s |
| Graph Qwen3.5 4B | 0/1 | no answers | 140.247 s |

Native identity-2: Qwen proposes all five members, including nominal 7 x 7 mm;
Nemotron proposes incorrect 7.75 mm dimensions and has invalid empty condition
strings. Native power-1: Nemotron retains seven domain rows, Qwen one;
neither retains any recommended operating voltage rows; both retain a single
absolute limit row. Graph reports DOCLING_GRAPH_FAILED; graph.log is needed
to diagnose it. No profile approved. Only 2 of 10 batches were attempted
natively; Graph attempted identity-2 only.

Chunked v2 CUDA preparation: operator reports 24.29 s conversion + 0.89 s
Markdown for pages 1-32 and 7.80 s + 0.81 s for pages 33-64. One table cell
matching warning dropped 8 of 22 PDF cells. Full cache and output parity
are not yet verified. Preserve the accurate table mode for this comparison.

## Section/table retrieval ablation (v2)

The preparation script and checkpoint recipe are unchanged. Both existing
complete caches work; no Docling import or reparse is needed for inference.
The separate runner indexes source section windows and exact uniquely
aligned Docling Markdown table rows, ranks with BM25 across each field's
queries, and admits bounded adjacent-page windows. Unaligned or ambiguous
table rows are not mapped; original source passages remain searchable.
Only original line IDs are citable. Default evidence budget is 18,000 bytes.
All results use the unchanged V3 validator.

    CACHE="$PWD/.cache/docling"
    WORK="$CACHE/runs/section-table-v2"
    VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version)
    for MODEL in qwen3.5:4b nemotron-3.5-bolt:e4b; do
      DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | jq -r --arg m "$MODEL" '.models[] | select(.name==$m) | .digest')
      python -m benchmarks.run_document_eval_docling_v2 --cache "$CACHE/parsed" \
        --work "$WORK" --model "$MODEL" --digest "$DIGEST" --version "$VERSION" \
        --confirm-cloud-disabled --batch-id identity-2 --batch-id power-1
    done

Then repeat with --deterministic --recover (distinct run fingerprint).
The optional deterministic adapter proposes explicit supply min/max rows with
symbol, units, rating category and no ambiguous extra columns. It does not
claim table completeness or skip all model work; candidates use the same
validator and conservative merge. The recovery pass uses the existing
host-defined unresolved-member planner and novel evidence preference;
at most one additional request per batch, within the shared wall deadline.
Initial answers, deterministic candidates, recovery answers, per-call usage,
evidence text and changes are preserved. Input/output token budgets are per
call; enabling recovery can double the total token budget. A partial run
exits nonzero. Graph is intentionally not part of this ablation.

Limitations: exact single-line row alignment misses wrapped or reordered
cells, section windows are heuristic, adjacent pages are not merged into
a single table, and deterministic extraction only handles a narrow supply
table schema. The index is rebuilt in memory from persistent parsed caches
on each run. No profile is qualified and no evidence guards are relaxed.

## Multi-step navigation experiment

The new runner is an alternative to fixed-retrieval v2 and the earlier Pi
benchmark. It uses the existing numbered body-section tree plus the Docling
section/table search index. The model chooses search, section inspection,
reference resolution, page/section/table reads and finish. Search previews
do not grant citation permission. The host collects every actual read and
performs one typed extraction over all accumulated original lines. No
deterministic answer extractor, fixed evidence budget, cumulative token
quota, or preference for novel evidence. The only defaults are physical
context (65536), per-request output capacity (8192), 24 navigation steps and
900 seconds per job, adjustable for diagnosis. No automatic context
compaction yet; provider-side context truncation is not independently
detectable from reported token counts. Use a larger supported context or
fieldwise runs if needed.

    CACHE="$PWD/.cache/docling"
    WORK="$CACHE/runs/agentic-v1"
    VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version)
    for MODEL in nemotron-3.5-bolt:e4b qwen3.5:4b; do
      DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | jq -r --arg m "$MODEL" '.models[] | select(.name==$m) | .digest')
      python -m benchmarks.run_document_eval_agentic --cache "$CACHE/parsed" \
        --work "$WORK" --model "$MODEL" --digest "$DIGEST" --version "$VERSION" \
        --confirm-cloud-disabled --batch-id identity-2 --batch-id power-1
    done

Omit batch filters to resume the full questionnaire. Optional --fieldwise
changes the job partition (distinct fingerprint); use field-specific job
IDs such as identity-2-package when selecting batches. --think on enables
model thinking. Tool calls use typed JSON actions through the existing
ModelBackend interface, deliberately bypassing native Ollama tool parsing
and Pi's gateway for this public-fixture experiment. Each action and
observation is recorded. Native tool calling can be added as a transport
adapter without changing the host tool implementations. Cloud is still
disabled; a future explicitly authorized cloud backend can use this
same protocol, but has not been implemented/tested here. The runner is
benchmark-only and does not modify production grants or routing.

Empty qualifier strings are normalized after strict schema parsing;
original parsed proposals are retained. Existing V3 evidence rules and
V4 placeholder rejection apply. Semantic correctness and coverage still
require independent evaluation; no promotion follows from this experiment.

Every navigation step prints the chosen action and writes the trace to
the attempt directory. The final extraction also receives deduplicated
layout hints for actually read rows. The section tree ignores TOC dot
leaders (including the Unicode word joiner in printed page numbers).
Reports include combined reported navigation and extraction token counts;
these are instrumentation, not a cumulative optimization target.

Navigation loop correction: read_section now covers up to six pages by
default (including subsections), with explicit continuation and adjustable
page/line bounds. Repeated fully covered reads return a compact already_read
response rather than duplicate evidence. Search results mark previously read
ranges without changing ranking. Three consecutive non-progress actions stop
navigation; final extraction can still use actual accumulated evidence.
Provider failures are recorded even before the first action, and no-evidence
failures retain the navigation stop code. Interrupted attempts are kept
rather than overwritten on resume. These are general control-flow changes,
not answer-specific extraction heuristics.

Final inference now has independent --final-think (default off) and
--final-seconds (default 180). Navigation thinking remains --think. The
runner prints final extraction start, periodic waiting messages, provider
diagnostics, and validation start; attempts/status.json checkpoints the
current phase. A cancelled client request does not guarantee the daemon
has stopped generation. Inspect ollama ps and daemon logs if GPU activity
continues. --replay-navigation /path/to/run/attempts/identity-2/navigation.json
with exactly one --batch-id identity-2 reuses the earlier actual reads
after matching source/fixture/contract/cache fingerprints and replaying
the read tools against the current pinned source. Search previews are
not evidence. A replay is a distinct extraction-only experiment, not a
new navigation measurement. The original trace is preserved. 


## Unified agent research (development, unqualified)

The original Docling and two-stage agentic runners remain unchanged. Run
the unified loop using the same verified complete Docling cache. It keeps
real assistant/user turns for structured actions, or assistant tool calls
and tool responses for native transport. Submissions are incremental,
typed per questionnaire field; the existing provenance validators return
rejections in the same conversation. Read tools expose paragraph and
physical-row evidence IDs, resolved only to previously read source lines.
Explicit corrections are required to change an already accepted value.
No answer-specific deterministic extraction is added. Thinking defaults
off; an incomplete generation retries once from the last successful
history (with thinking disabled if it was enabled). Failed generation usage is retained when
reported. Status checkpoints preserve partial answers and action traces;
completed batches resume, interrupted batches start a new attempt.

Local smoke test:

    MODEL=qwen3.5:4b
    DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | jq -r --arg m "$MODEL" '.models[] | select(.name==$m) | .digest')
    VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version)
    python -m benchmarks.run_document_eval_unified \
      --cache "$CACHE/parsed" --work "$CACHE/runs/unified-v1" \
      --model "$MODEL" --digest "$DIGEST" --version "$VERSION" \
      --confirm-cloud-disabled --batch-id identity-2 --batch-id power-1

Use --transport native to test Ollama function calling separately.
--think on tests the incomplete-generation recovery; --retry-failed
reruns failed batches, retaining earlier attempt files. Remove batch
filters for a complete local run.

Cloud baseline is explicit, separate and limited to the exact pinned
public RP2040 PDF and questionnaire. Only selected document passages
and task content go to the selected paid API. No automatic fallback,
no arbitrary project document, no Codex/Claude subscription usage.
Set OPENAI_API_KEY or ANTHROPIC_API_KEY in the shell (do not commit it).
Choose an actual tool-capable API model ID available to your account.

    python -m benchmarks.run_document_eval_unified \
      --provider openai --model "$OPENAI_MODEL" \
      --allow-paid-public-benchmark --cache "$CACHE/parsed" \
      --work "$CACHE/runs/unified-v1" --batch-id identity-2 --batch-id power-1 \
      --steps 30

Anthropic: replace --provider openai --model "$OPENAI_MODEL" with
--provider anthropic --model "$ANTHROPIC_MODEL". Each step is at most one
provider request; no pricing assumption or dollar cap. Usage is recorded
and resolved cloud model IDs are recorded if returned. Cloud reasoning
uses provider defaults; --think on is local-only. API integration tests
use mock HTTP, not credentials or a live API. No qualification claims
are made by structural evidence validation; independent semantic scoring,
table completeness and broader document coverage still need evaluation.


### Account-authenticated GPT-6 Luna via Pi (no API key)

Reuse the private OAuth auth.json from the earlier Pi OpenAI Codex
login, e.g. "$PI_AUTH/auth.json". If it is expired, log in again using
the existing Pi setup. No API-key fallback or direct metered API call.

    python -m benchmarks.run_document_eval_unified \
      --provider codex --model gpt-6-luna \
      --auth-file "$PI_AUTH/auth.json" \
      --confirm-remote-public-datasheet \
      --cache "$CACHE/parsed" --work "$CACHE/runs/unified-v1" \
      --batch-id identity-2 --batch-id power-1 \
      --reasoning low --steps 30

Pi owns the native tool conversation; its custom tools dispatch to the
same UnifiedSession and evidence validator on the host. The worker is
isolated using the existing bubblewrap and allowlisted HTTPS proxy;
the OAuth entry is staged privately and removed after the attempt.
Only the pinned public fixture is allowed. Usage is account usage;
model alias and entitlement are not independently guaranteed. The
request and wall limits remain; no aggregate token target is applied
in this lane. Pi's own incomplete generation handling remains distinct
from the Python conversation loop. The existing older Pi benchmark
and API-key backends remain available but are not invoked by this command.


### API-equivalent cost estimates

The unified runner and legacy V4 cloud lane print per-batch and total
estimated API-equivalent USD cost and retain the rate card and token
breakdown in their reports. Rates are a pinned offline snapshot of standard
short-context OpenAI text pricing verified 2026-12-13, not actual OAuth
charges. Cache reads and writes are counted separately when available.
Unknown usage or missing cache counts are labeled, and prompts above the
short-context threshold are flagged rather than silently claimed exact.
Totals cover the latest reported attempt per batch, not superseded or
interrupted attempts. Unknown model IDs need an explicit override:

    --api-rates '{"input":2,"cached_input":0.2,"output":10,"cache_write":2.5}'

Values are USD per million tokens. The example rates are illustrative,
not a quote for a specific model. No network pricing lookup is performed.
Reprice an existing report offline without rerunning inference:

    python -m benchmarks.api_cost /path/to/report.json

Local models have no API charge estimate; electricity and hardware costs
are outside this calculation.

### Ternary Bonsai local comparison

For an already downloaded stock Ollama-compatible Q2_0 model:

    MODEL='hf.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF:Q2_0'
    DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | jq -r --arg m "$MODEL" '.models[] | select(.name==$m) | .digest')
    VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version)
    python -m benchmarks.run_document_eval_unified \
      --cache "$CACHE/parsed" --work "$CACHE/runs/unified-v1" \
      --model "$MODEL" --digest "$DIGEST" --version "$VERSION" \
      --confirm-cloud-disabled --batch-id identity-2 --batch-id power-1 \
      --transport native --think off --steps 50

Use the exact name from ollama list if Ollama normalizes the tag.
Native tool calling and structured outputs are separate test lanes;
if the native template does not work, explicitly retry with structured.
The model is not qualified until evaluated. No changes to the cache.


## Upstream DocPilot comparison

Pin the upstream source at b8eb7246c2022fd8f03251e42facd8074bbf488a.
Use a separate environment for the upstream dependencies. Both new lanes
run the actual upstream VLLMTagsAgent (Analyze/Navigate/Extract/Focus/Answer)
using exact numbered Poppler page nodes and rendered public PDF pages.
This is a parser adaptation, not a reproduction of the authors' MinerU
benchmark. No unrestricted Python: solver/execute disabled and environment
run_python overridden. Only extracted exact text spans are citable under
the shared CircuitCity validator; image-only findings remain unqualified.

    CACHE="$PWD/.cache/docling"
    git clone https://github.com/HKUSTDial/DocPilot.git "$CACHE/DocPilot"
    git -C "$CACHE/DocPilot" checkout b8eb7246c2022fd8f03251e42facd8074bbf488a
    python -m venv "$CACHE/docpilot-venv"
    "$CACHE/docpilot-venv/bin/pip" install -e . \
      openai PyYAML tqdm python-dotenv requests tiktoken numpy pillow opencv-python-headless
    export TIKTOKEN_CACHE_DIR="$CACHE/tiktoken"
    "$CACHE/docpilot-venv/bin/python" -c 'import tiktoken; tiktoken.get_encoding("cl100k_base")'

The pinned upstream is loaded directly via --upstream, without its full
MinerU/CUDA installation. If a missing upstream optional runtime dependency
is reported, install it in this separate venv. Run vLLM in its own environment:

    HF_HUB_OFFLINE=1 vllm serve "$CACHE/models/docpilot/DocPilot-4B" \
      --served-model-name docpilot-4b --host 127.0.0.1 --port 8088 \
      --dtype bfloat16 --max-model-len 65536

Set --model-revision to the downloaded HF snapshot revision (operator
attestation, not verified by vLLM). Use the actual checkpoint directory.

    "$CACHE/docpilot-venv/bin/python" -m benchmarks.run_document_eval_docpilot \
      --upstream "$CACHE/DocPilot" --work "$CACHE/runs/docpilot-v1" \
      --provider vllm --model docpilot-4b --model-revision "$DOCPILOT_REVISION" \
      --confirm-cloud-disabled --batch-id identity-2 --batch-id power-1

Luna through Pi OAuth (no paid API key, no vLLM server needed):

    "$CACHE/docpilot-venv/bin/python" -m benchmarks.run_document_eval_docpilot \
      --upstream "$CACHE/DocPilot" --work "$CACHE/runs/docpilot-v1" \
      --provider codex --model gpt-6-luna --auth-file "$PI_AUTH/auth.json" \
      --confirm-remote-public-datasheet --batch-id identity-2 --batch-id power-1

Luna uses the identical upstream action-tag loop and page environment.
Its inference adapter launches a restricted no-tools Pi worker for each
policy request, serializes the upstream messages with explicit role and
image markers, attaches the corresponding embedded images, and emulates
stop sequences on the response. This is not native conversation-role
parity with vLLM. Account usage and estimated API-equivalent USD costs are
reported. Public pinned PDF only; no direct API fallback. Explicit local
or remote confirmation and selected batches are mandatory. Both lanes
are development-only; the new adapter needs live smoke testing.


### DocPilot GGUF / Ollama

The same upstream action-tag harness now supports a local Ollama port,
using /api/chat with native role history, stop sequences, explicit
num_ctx and num_predict, and per-message base64 images when supported.
It pins the installed GGUF digest, daemon version and advertised
capabilities at startup and checks them before each policy call.
No JSON schema or native function-calling mode is imposed on the
DocPilot checkpoint. The daemon must have cloud disabled.

    "$CACHE/docpilot-venv/bin/python" -m benchmarks.run_document_eval_docpilot \
      --upstream "$CACHE/DocPilot" --work "$CACHE/runs/docpilot-v1" \
      --provider ollama --model docpilot:4b --confirm-cloud-disabled \
      --batch-id identity-2 --batch-id power-1 --context 32768

Auto modality uses text+image if Ollama advertises vision; otherwise
it explicitly records a text-only lane and does not render or attach
images. Use --modality text for a deliberate text-only ablation, or
--modality text,image to require vision (fail early if unavailable).
The installed port's chat template and multimodal projector remain
operator responsibilities. The report records modality, model digest,
daemon version, policy token usage and raw returned action text. This
is not a claim of parity with the upstream unquantized vLLM checkpoint.


### Bounded completion review

The unified session now defers its first incomplete finish once, returns
the exact pending members, and asks the agent to submit already-supported
answers or inspect promising unread source passages. A second finish may
retain unresolved or rejected members; no forced answers or gold-aware
exceptions. Complete submissions finish immediately. The same host tool
rule applies to native, structured, and Pi Codex lanes. Existing request
and wall-time limits remain in force. The trace records the deferred
finish as PENDING_MEMBER_REVIEW; it does not count as a completed session.


### Deterministic research task partition

The unified runner supports --granularity batch (original benchmark),
field (one field per fresh session), and member (one contract member per
fresh session; table members remain intact). Original batch IDs select
all matching child tasks, or select a child by its full ID, e.g.
clock_reset-1--crystal.designed_minimum_mhz. The document and validation
contract remain unchanged; the scoped tools expose only assigned members.
Each task checkpoints independently. Reports include an aggregated field
view that reapplies discovered supply-domain coverage across task results.
The selected_tasks_complete flag measures attempted coverage, not correctness.

With --granularity member --repair-from PATH, select only non-proposed
members from a prior unified report, intersected with explicit batch
selection. Prior answer text, values and citations are not imported into
the session. This is a fresh repair experiment; it does not silently merge
or overwrite previous accepted answers. Compare the repair report separately.
Each task uses the existing request and wall-time limits. Paid providers
still require explicit opt-in and explicit batch/task selection.


### Range-role regression

A field-mode Luna run proposed the reference-design crystal frequency as
both endpoints of the oscillator design range. The validator now requires
explicit role-specific crystal range prose and checks the selected endpoint
within the same cited clause. This is a conservative fixture-domain guard,
not a general semantic verifier; alternative valid phrasing may require
additional coverage. Dedicated flash IO count terminology is recognized
when the number directly modifies that IO description. The research prompt
asks the agent to distinguish supported/design/example frequencies and
consult explicit count summaries. No answer values or source locators are
provided by the prompt or the guard.


### Portable run provenance

Unified reports embed the same script and Pi worker hashes used by the
run fingerprint, as well as source, fixture and contract digests and
inference settings. This makes an exported report comparable to the
actual checked-out code without needing the adjacent config.json.
Older reports already have the full configuration in
<work>/<run_id>/config.json. Compare its script_hashes with the
SHA-256 of the imported modules. This is reproducibility metadata,
not proof that an individual proposal is correct.


### Host-owned completion recovery

The first incomplete finish now searches the full document using the
pending member names, field search terms and original question, filtering
out fully read search spans before ranking limits are applied. The host
delivers up to six distinct-page source spans of at most 80 lines each
through the same evidence ledger used for ordinary reads. Search locations,
queries and delivered passages appear in the deferred-finish trace.
The model can submit from these spans or continue navigation; a second
finish still permits abstention. No previous answer values, gold source
locations or semantic acceptance decisions enter this recovery stage.


### Independent semantic verification benchmark

Run `python -m benchmarks.run_document_eval_verify` using the same pinned
Ollama model digest/version and explicit cloud-disabled confirmation as
the unified runner. This is a separate development benchmark, not an
automatic gate on extraction. Each request starts from a fresh context
containing only the part, exact property, candidate claim, and evidence.
The 40 curated cases are balanced (20 supported and 20 unsupported):
28 from observed RP2040 excerpts with manually constructed contrast claims
and 12 fictional-device cases. The latter test analogous failure modes
without reliance on memorized RP2040 specifications; neither group is a
true held-out production qualification set. Expected labels, case IDs and
other paired examples are never provided to the model. The report records
accuracy, false accepts, false rejects, abstentions, failures, timing and
usage, separately by suite. All evidence and gold labels are inspectable
in the fixture. Runs checkpoint per case and fingerprint the fixture,
model, script, backend and settings. No PDF conversion or cloud access is
needed. A verified citation is still not proof of document completeness
or real-world applicability.
