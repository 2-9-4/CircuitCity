# Docling document benchmark (experimental)

The existing V1–V4 runners are unchanged. This ablation uses the same pinned
615-page RP2040 PDF, 23 fields, 56 members, 10 batches and V3 evidence checks.
No agent navigation or answer-key page locations. No production qualification.

## Install and parse once

Use the existing project environment or a separate Python 3.12 venv with the
project installed. Docling pulls in PyTorch and layout/table models; install
these explicitly once before running offline. The default conversion is CPU,
OCR disabled for the born-digital PDF, accurate TableFormer, remote services
disabled. The cache is deliberately outside the repository.

    python -m pip install 'docling>=2.70,<3' 'docling-graph==1.9.1'
    CACHE=$(mktemp -d /tmp/cc-docling.XXXXXXXX)
    mkdir -p "$CACHE/models"
    docling-tools models download --output-dir "$CACHE/models" layout tableformer
    python -m benchmarks.run_document_eval_docling --prepare-only \
      --cache "$CACHE/parsed" --artifacts "$CACHE/models"

Use --device cuda if desired after freeing GPU memory. Keep the cache path for
all later experiments. The manifest records the pinned source, installed
Docling versions, model artifact hashes, conversion time and output hashes.
The complete Docling JSON (with item provenance) and per-page Markdown are
saved. No page images or OCR in this experiment. Tables are preserved as
Markdown; figures are placeholders. Cross-page table merging is not added.

## Compare local models

    WORK=$(mktemp -d /tmp/cc-docling-eval.XXXXXXXX)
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
