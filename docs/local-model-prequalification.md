# Local model prequalification — LFM2.5 and Nemotron Bolt

## Status and provenance

First hardware run reported by the project operator on 2026-12-12 (local time). **Exploratory native-Ollama fixture results, not a production-qualified execution profile.** This is evidence for #7 and a candidate-selection input for #6 / #43, not evidence that Codex, Claude Code, Pi, persistent sessions or real CAD/datasheet operations work.

Command reported:

```sh
python cc_model_qualify.py --confirm-cloud-disabled --out lfm-nemotron-results.json
```

Benchmark: `cc-native-tool-qualification-v1`. Distributed standalone Python script: `cc_model_qualify.py`. SHA-256 of the supplied benchmark artifact available during review: `7fd74930608188032f9843da71c5d6959b4442985f3adf8300bda2c0b51faf55`. Verify this against the raw report's `script_sha256` before treating the run as exact-version evidence. The script and full raw report have not yet been checked into this repository; the results below transcribe the operator's terminal output, not invented report fields. Full model digests, exact Ollama version, quantization metadata, GPU/driver, resident VRAM/context, per-turn timing and tool arguments remain to be recovered from the raw JSON and machine. No inference was repeated by the documenting agent.

Reported model tags and digest prefixes:
- `LiquidAI/lfm2.5-2.6b:q4_k_m` — `83f596831da1`
- `nemotron-3.5-bolt:e4b` — `69f2be39b309`

Default fixture configuration (from distributed script, assuming the reported command used it unchanged): one repeat, seed 42, 8192 context, temperature 0, `think=false` requested (not proof of disabled thinking), 512 generated tokens per request, 2048 per task, eight inference requests, ten tool calls, 90 seconds per task. Exact local model identity checked by native API; no downloads or remote tools. Synthetic tool outputs, deterministic checks, no model judge. This is a deliberately minimal benchmark loop, not a production agent runtime.

## Observations

| Metric | LFM2.5 2.6B | Nemotron Bolt E4B |
|---|---:|---:|
| Passed | 8/10 | 9/10 |
| Tool/abstention fixtures passed | 6/7 | 6/7 |
| Structured extraction fixtures passed | 2/3 | 3/3 |
| Total wall time (s) | 74.30 | 37.08 |
| Total generated tokens | 3,363 | 395 |
| Sum of reported Ollama load durations (s) | 19.23 | 22.46 |
| Seconds per pass, all elapsed time | 9.29 | 4.12 |
| Seconds per pass, subtracting reported load durations | 6.88 | 1.62 |
| Median wall time of passing cases (s) | 2.487 | 0.518 |

The time-per-pass metric includes failed tasks in its numerator. Nemotron used approximately 8.5x fewer generated tokens (88.3% reduction), took approximately 2.0x less total elapsed time, and had approximately 4.25x lower reported load-subtracted seconds per pass. This is not an 8.5x decode throughput comparison: task output lengths, tokenization and model loading differ. Load-subtracted time is not a controlled warm-cache measurement. In particular first-call wall time dominates both runs and exceeds the corresponding aggregate reported load duration; cold initialization or other overhead requires further instrumentation. No claim about CUDA utilization or GPU performance from wall time alone.

### Per-case results

Times rounded to two decimals as displayed in the operator's terminal. Calls include attempted fixture calls, including expected failed stale-revision read. An abstention test is included in the tool-family denominator.

| Case | LFM status | LFM s | LFM tokens | LFM calls | Bolt status | Bolt s | Bolt tokens | Bolt calls |
|---|---|---:|---:|---:|---|---:|---:|---:|
| single_call | pass | 47.67 | 78 | 1 | pass | 32.77 | 15 | 1 |
| no_unnecessary_tool | pass | 0.47 | 57 | 0 | pass | 0.09 | 2 | 0 |
| parallel_reads | pass | 1.47 | 181 | 2 | pass | 0.52 | 35 | 2 |
| dependent_evidence | pass | 2.40 | 292 | 3 | pass | 0.94 | 84 | 3 |
| recover_stale_revision | pass | 2.21 | 267 | 3 | pass | 0.78 | 65 | 3 |
| catalog_constraints | truncated_output | 6.19 | 777 | 1 | no_submission | 0.32 | 17 | 1 |
| stage_and_seal | pass | 2.57 | 313 | 3 | pass | 0.85 | 78 | 3 |
| extract_nominal | pass | 3.38 | 421 | 0 | pass | 0.26 | 31 | 0 |
| missing_fact | pass | 3.75 | 465 | 0 | pass | 0.20 | 17 | 0 |
| conditional_nested_fact | truncated_output | 4.19 | 512 | 0 | pass | 0.36 | 51 | 0 |

Both performed the evidence lookup chain, stale revision recovery and staged/sealed patch. These are synthetic analogues, not a real MCP broker invocation or KiCad edit. Both fail the catalog fixture: LFM hit a request-level generation cap; Bolt produced no accepted submission after the first call. The latter is a completion/contract failure, not evidence it selected the wrong part. Inspect the raw turns before diagnosing whether it answered in prose, stopped early, or had a tool-format issue.

Catalog filtering by voltage/current/stock/cost is fundamentally T0: SQL or deterministic code should perform the filtering and ranking, and validate any model-recommended selection. An agent can supply engineering constraints or evaluate qualitative tradeoffs. Do not remove the failed case from qualification results. Nested schema extraction and dependent submissions are still relevant to the agent's own tasks.

## Provisional decisions, not routing approval

- First candidate for T1 extraction and T2 agent-runtime tests: Nemotron Bolt E4B, exact local digest above (full digest pending). Its short outputs and 3/3 extraction cases are promising; not sufficient to qualify real datasheet extraction.
- Secondary low-memory candidate: LFM2.5 2.6B. It succeeded at the same six tool/abstention cases, but was substantially more verbose and had two truncation failures. Test a larger per-request cap separately, not as a replacement for the original run. Measure actual resident memory before making a hardware or routing decision.
- No reason to escalate every task to a larger model yet. T0 remains classical code. Cheap-first routing means measured time/cost per correct result for the task family, not simply the smallest download.
- Runtime is an independent dimension of qualification. A successful Ollama native tool call is not a successful Pi SDK, Codex or Claude Code tool call. Evaluate the proposed Pi adapter using the same fixtures and actual #33 broker before making it default. No custom production agent loop.
- No profile is production-qualified by these ten synthetic cases; no automatic paid/cloud fallback.

## Next experiments

Retain the original script and raw JSON alongside their full hashes. On the user's checkout, run the benchmark from the same script:

```sh
python cc_model_qualify.py --self-test
python cc_model_qualify.py --confirm-cloud-disabled --repeats 3 --seed 42 \
  --models LiquidAI/lfm2.5-2.6b:q4_k_m nemotron-3.5-bolt:e4b \
  --out lfm-nemotron-repeat.json

# Separate failure diagnosis, same seed and cap except increased per-turn/total budget.
python cc_model_qualify.py --confirm-cloud-disabled \
  --models LiquidAI/lfm2.5-2.6b:q4_k_m \
  --case catalog_constraints --case conditional_nested_fact \
  --per-turn 1024 --tokens 4096 --out lfm-budget-diagnostic.json

# Repeat the no-submission case without changing the original generation settings.
python cc_model_qualify.py --confirm-cloud-disabled \
  --models nemotron-3.5-bolt:e4b --case catalog_constraints --repeats 3 \
  --out bolt-catalog-diagnostic.json
```

Capture `ollama ps`, `ollama --version`, GPU name/VRAM and driver (if applicable), exact model digest, model format/quantization, actual context and requested thinking configuration. Separately compare warm and cold starts, request counts, median and tail task latency, truncations, false passes and time/cost per pass. Three repeats are a quick screen, not a statistically robust qualification. Expand across randomized catalog constraints, actual locally cached manufacturer datasheets with evidence locators and independent KiCad acceptance fixtures. Compare T1 direct inference and the proposed Pi runtime with matching tasks, tools, budgets and profile identity; add explicit session-resume, fresh-grant and stale-revision tests (#43). Keep any reasoning-enabled runs or alternative token budgets as different configurations.
