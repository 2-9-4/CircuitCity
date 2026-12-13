# Structured full-document benchmark (#7)

## Objective and task boundary

The original 17-case datasheet_fact v4/v5 benchmark uses an oracle-localized excerpt: load_cases opens the locked PDF, and make_excerpt uses the reviewed physical page and answer-containing anchor to select nearby lines. Pi's current read_datasheet_v1 serves the same preselected excerpt. It is a valuable T1 regression but not document-scale qualification. Preserve its original scores and reports.

The next test increases assignment size, not agent authority. The orchestrator defines a fixed questionnaire or typed record, the exact document, field identifiers, independent checks, resource ceilings, batching and retry policy. The model fills the requested fields. It does not choose tasks, topology, components, project requirements, or CAD edits. A functional block may eventually be a scheduling/context boundary, but work inside it is still explicitly specified by the host. No open-ended "design a USB-powered RP2040 board" benchmark.

## First fixture

The draft input is [rp2040-document-questionnaire-v1.json](../tests/fixtures/datasheets/questionnaires/rp2040-document-questionnaire-v1.json): 23 predefined questions covering device identity, power, clock/reset, memory/interfaces and applicability. The exact RP2040 PDF is already pinned by the repository lock (615 physical pages). All pages are authorized; no preselected answer page, anchor, gold search query, expected answer or answer-key access. Do not include the separate hardware design guide or Pico/RP2350 documents in this fixture. Questions are proposed requirements, not assertions that the PDF necessarily contains an answer. Independent review against the pinned original is required before making a gold key or assigning qualification; this draft includes no ground-truth answers and is not yet executable.

## Structured output

Version a task contract and result schema. Each required field ID occurs exactly once; unknown/extra/duplicate IDs fail validation. Use predefined types per field (quantity, object, table or string), with explicit member schemas for complex rows before running the test. For every atomic factual assertion record:
- a value and unit where applicable;
- a semantic rating class (operating, absolute maximum, typical, guaranteed, descriptive, etc.) and applicable conditions;
- a reference to the exact authorized document revision, physical page and stable line/span/table identifier;
- found, insufficient_evidence or conflicting_evidence status. Unresolved fields have no asserted value; a failed search is not proof of document-wide absence.

The host reconstructs quotations from references; model text is never the authority for source identity or citation bytes. Record descriptive metadata separately from applicability requirements. Keep model output as an unapproved proposal. Deterministic checks cover schema, revision, references, exact field coverage, numeric/unit normalization and independently specified constraints. Semantic entailment and completeness require independent reviewed criteria; do not equate valid citations with correct facts. Review table/diagram questions against actual source, and either qualify a page-crop modality or mark text-only unsupported.

## Compare controlled execution paths

1. Classical full-document retrieval + direct inference: fixed questionnaire, deterministic host search/index and ranked section retrieval driven by questions, then bounded multi-field extraction. Host owns grouping and context assembly. No gold page/anchor in retrieval.
2. Same questionnaire with Pi, only authorized search/read/submit tools (and no other tools). It may refine searches and choose pages for these fields, never add tasks or change the contract. Search uses existing EvidenceCache.search_pages (FTS5). Exact document revision and page scope enforced in broker; page/line bounds, response sizes, total requests, aggregate tokens and time limited. No network, shell, CAD, catalog, nested agents or ungranted files.
3. Optional whole-document one-call baseline only if a measured token count and selected model context budget permit it, without silent truncation. Otherwise all 615 pages remain searchable/readable in bounded sections. Whole-document access is not the same as copying the PDF into each prompt.

Compare on identical question IDs and frozen gold criteria. Start with host-defined batches of related fields (e.g. power or clock) rather than one call per scalar or one unconstrained agent. Compare larger batches against smaller ones and optional persistent context with explicit scope and generation fences. A single benchmark task may contain many fields; scheduler still owns ordering, retries, handoff and approval. Context may grow within explicit ceilings based on real hardware; no arbitrary token minimization.

## Evaluation

Separate retrieval coverage, field answer accuracy, citation support, correct rating class, required applicability, explicit abstention, completion, unsupported assertions, and useful facts per second. Score atomic facts inside compound fields, so a correct number cannot hide an incorrect limit or missing condition. Distinguish harmless source-supported descriptive context from incorrect or missing applicability. Do not blindly accept substrings, extra claims or exact prose aliases. Keep strict historical microbenchmark scores unchanged. Create an independently reviewed answer key with source spans and typed field/member expectations outside the worker grant; freeze it before running. Verify retrieval cannot access the key. Include unanswerable/wrong-part and conflicting-evidence cases only where independently justified by the exact source. The RP2040 corpus overlaps previous experiments; this is a document-scale development benchmark, not independent holdout qualification. Add a separately reviewed unrelated part (e.g. another MCU or regulator) before broader promotion.

Record per-field and per-task outcomes, page/section retrieval recall, source read counts, per-request context use, aggregate input/output tokens, wall time, tool failures, cold/warm phases and false acceptances. Compare identical workloads, including failures; do not lower #7 qualification gates. Test stale revisions, denied pages/documents, duplicate/missing fields, wrong citations, false ratings, unsupported negatives, resource limits and restart/resume. A model may be useful for one field family without qualifying for another. No agent decides whether its own output passes.

## Implementation order

- Freeze questionnaire, define typed answer contract and independently review key against the pinned PDF.
- Implement document-scoped offline retrieval and reference reconstruction using existing evidence cache and broker.
- Build deterministic retrieval/direct and bounded Pi execution paths with same contract and scoring; test fixed batches, explicit budgets and exact identity.
- Run the real model matrix with existing local models. Retain failed results and no automatic qualification.
- Add independent holdout document/questions. Native schematic generation and design decisions are separate downstream tasks (#14/#15/#31), not part of this benchmark.

Temporary runs: `WORK=$(mktemp -d /tmp/circuitcity-document-eval.XXXXXXXX)`. Reuse the printed path to resume; no disposable runs under ~/.local. Persistent knowledge and intentionally durable sessions are separate.

Current status: executable direct baseline below; Pi document tools, exact per-question member schema and independent gold key remain pending.


## Run the direct full-document development baseline

`benchmarks/run_document_eval.py` opens the locked PDF, extracts all 615 pages via the existing Poppler adapter and builds a temporary FTS5 passage index from every page. It derives searches only from questionnaire text, packs ranked spans in round-robin field order and uses fixed host batches (default three fields, within each category). No gold locations, key, external document, network lookup, model tool calls or task creation. This first baseline uses a shared strict atomic-claim schema, exact required field IDs and host reconstruction of cited page/line spans; per-field member types and independent semantic scoring are not implemented yet. It calls the existing pinned local Ollama adapter directly for development, not the scheduler or qualified router. Actual token counts are checked after generation; evidence bytes are a retrieval cap, not a tokenizer-based preflight. Report structural validity is not correctness. No qualification records are produced.

```bash
WORK=$(mktemp -d /tmp/circuitcity-document-eval.XXXXXXXX)
MODEL=nemotron-3.5-bolt:e4b
VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | python -c 'import json,sys; print(json.load(sys.stdin)["version"])')
DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | python -c 'import json,sys; print(next(m["digest"] for m in json.load(sys.stdin)["models"] if m["name"]==sys.argv[1]))' "$MODEL")
python benchmarks/run_document_eval.py --work "$WORK" --model "$MODEL" --digest "$DIGEST" \
  --version "$VERSION" --think on --confirm-cloud-disabled
```

Send the report.json printed at startup/end. Reuse the same workspace and exact options to continue; finished/failed batches remain cached, no automatic retries. The 16k context, 12k input, 4k output and 24k evidence-byte limits are starting settings; actual GPU residency and output completeness need measurement. Use --max-new-batches 1 for a small diagnostic if desired. The entire PDF is searchable, not pasted wholesale into each inference; direct receives only retrieved spans. Pi navigation is a subsequent controlled baseline against the same questionnaire. The report includes search terms, ranked/retrieved spans, reconstructed quotations, field statuses, usage and sanitized failures, without hidden reasoning. Review against the original PDF before grading.


## V2 fixed-member direct baseline

The original v1 script and 23 questions remain unchanged. The v2 runner adds a host-owned member contract, required keys with nullable typed values, fixed units and bound meanings in member names, typed table rows, and independent member-level rejection. No model-selected property, unit or rating-class fields. The host reconstructs physical-page/line references from compact line IDs and guards numeric members against citations without the literal number (including common spelled-out counts). The guard is intentionally conservative: conversion or derived values may be rejected, and a matching number in an unrelated sentence may still pass. It is not semantic verification. Rejected candidates are retained as diagnostics, not accepted facts. Variable-row tables still require independent completeness review.

Retrieval searches the same entire PDF with question-derived terms and explicit host search phrases, phrase ranking, per-query page diversification, expanded windows and overlap merging, capped by evidence bytes. Expanded windows may retain nearby table headings; this is not a table parser or visual PDF reader. The search phrases contain no expected values or page locations but were developed after examining v1, so v2 is still development evidence. No additional model authority. Same fixed 10 batches at size 3, 16k context/12k input/4k output defaults, temporary workspace. No scheduler acceptance, semantic scores or profile approval. Pi document navigation and independent answer key remain pending.

Run from repository root:

```bash
WORK=$(mktemp -d /tmp/circuitcity-document-v2.XXXXXXXX)
MODEL=nemotron-3.5-bolt:e4b
VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | python -c 'import json,sys; print(json.load(sys.stdin)["version"])')
DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | python -c 'import json,sys; print(next(m["digest"] for m in json.load(sys.stdin)["models"] if m["name"]==sys.argv[1]))' "$MODEL")
python -m benchmarks.run_document_eval_v2 --work "$WORK" --model "$MODEL" --digest "$DIGEST" \
  --version "$VERSION" --think on --confirm-cloud-disabled
```

Reuse exact options/workspace to resume; completed attempts remain cached. Optional --retry-http-500 permits exactly one extra inference attempt on a chat HTTP 500, recorded separately in the report and run fingerprint (not comparable as first-attempt qualification). Each attempt has its own wall and token ceiling; no retries for policy, schema, model identity or missing evidence. Default off for baseline comparability. Review the report including rejected members, attempts, and citations.


## V3 unit-aware evidence and bounded recovery

V3 reuses the original 23 questions and 56-member V2 contract, with unchanged document revision and default batch/context budgets. The host performs phrase retrieval, expands layout-preserved table context on the same page, and checks literal quantities with compatible units (including selected conversions and shared range units). Count guards recognize dual and QFN-style pin identifiers. Supply bounds require domain-specific cited rows, matching min/max columns and an operating/absolute-rating heading; nominal values do not establish bounds. These conservative heuristics can reject valid citations; they cannot prove semantic entailment, parse arbitrary tables, or recover missing graphic information. Table context is recorded separately from the model's exact citations. Supply completeness is checked against discovered domains in the same batch, not an independent gold domain list. Other table completeness is explicitly unverified.

A host-controlled second pass requests only unresolved/rejected/partial members (plus a one-row clock table needing alternate-limit review). The negative applicability fields are not re-queried just because the model abstained. Recovery prioritizes new spans and then fills remaining evidence budget. It preserves proposed scalar members; compatible additional rows can be merged and conflicting rows are recorded without overwriting originals. Initial and recovery answers, requests, retrieval, timing, and usage are retained separately. Maximum two model calls per original batch, each with the original per-call budget, no infrastructure retry or autonomous agent task creation. A failed recovery does not discard the initial response. The same model and batch settings can be run with --no-recovery for an ablation. Both are development evidence, not automatic route qualification. V1/V2 remain unchanged; Pi document tools and independent semantic scoring still pending.

```bash
WORK=$(mktemp -d /tmp/circuitcity-document-v3.XXXXXXXX)
MODEL=nemotron-3.5-bolt:e4b
VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | python -c 'import json,sys; print(json.load(sys.stdin)["version"])')
DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | python -c 'import json,sys; print(next(m["digest"] for m in json.load(sys.stdin)["models"] if m["name"]==sys.argv[1]))' "$MODEL")
python -m benchmarks.run_document_eval_v3 --work "$WORK" --model "$MODEL" --digest "$DIGEST" \
  --version "$VERSION" --think on --confirm-cloud-disabled
```

Send report.json and config.json. Reuse exact options and workspace to resume completed batches. The batch checkpoint is written after both passes; interrupting a batch before its checkpoint can replay it. Do not interpret populated members as verified facts. The evaluation is still unscored.
