# Qualified execution-profile routing (#7)

CircuitCity's Python host selects an exact execution recipe; Pi is the default multi-turn runtime, not a universal replacement for SQL, classical code or direct inference. Model output never selects its own profile, scope, permissions, qualification or acceptance.

## Identity and qualification

`ExecutionRecipe` binds operation/version, payload schema/version, mandatory checker versions, risk, exact `ExecutionProfile` (including model and daemon revisions), per-attempt budget, allowed tool names and exact read/write paths, semantic capabilities and session mode. Its implementation fingerprint must bind the actual prompt, code, tool schemas/implementations, settings, worker/lockfile and measurement environment. A trusted application registers the matching runner. Never reuse a qualification after changing the recipe, installed model or runtime. `BenchmarkEvidence` identifies the suite, expected distinct cases, observed independent outcomes, complete usage telemetry, original report hash and whether evidence is a fixture or task-family benchmark.

`Qualification` is an explicit trusted reviewer record over that evidence; do not accept a model's own evaluation or turn a benchmark screen into production approval automatically. `RoutePolicy` defaults to at least ten complete distinct cases, 90% correct overall and each present positive/negative class, **zero incorrectly accepted cases**, known usage, zero remote spend, all measured budgets respected. Failed cases count in the denominator and elapsed cost. No profile is automatically promoted from #6/#43's smoke tests or #44's native tool benchmark. These thresholds are a starting screening policy, not a statistical safety guarantee. Use stronger task-family-specific tests, including risk-appropriate negative cases and independent engineering checks, before trusted approval.

## Selection and dispatch

Register `Registration(recipe, runner, qualification)` with `Router(scheduler, registrations)`. Deterministic T0 operations require an explicitly registered trusted algorithm; never select a model for a T0 task. For other tasks, use a host-authored semantic `TaskSpec` as the total authority/resource envelope: its grant lists the permitted paths and maximum set of tools, preferred tier is the minimum permitted tier, required capabilities describe the semantic requirement (not a preference for a transport), and its budget and retry limits bound the entire route. Register a direct recipe with no tools and structured-output capability or Pi recipe with its exact broker tools. The router never expands read/write scope, capabilities, network, approval, dependencies, or paid/account permissions.

```python
plan = router.plan(task, policy)
outcome = await router.execute(plan)
# After restart, rebuild the same trusted registrations, then:
plan = router.load(task.task_id)
outcome = await router.execute(plan)
```

Sort first by permitted tier (T1 direct before T2/T3 Pi), then by measured total elapsed milliseconds per correct result including failures. Deterministic tie breaker: recipe digest. Reserve the sum of all selected attempt budgets up front, including wall time, input/output tokens and tool calls. Explicit override selects one qualified permitted profile, never silently falls back. A model may be unavailable or unqualified; return NO_QUALIFIED_ROUTE rather than pull or send anything to the cloud. Remote/native-account and metered routes remain disabled regardless of model scores. The request's existing preferred_profile_id is an explicit override.

A route is durably registered with the logical task in the project's SQLite database (migration 4). Routed tasks are excluded from ordinary scheduler claims. Each claim must name the exact registered plan and task, and the scheduler checks the selected profile on result completion. A bounded quality failure (invalid structured payload, incomplete/truncated generation, missing submission) or independently recorded violations can move to the next prequalified recipe with a fresh attempt/grant. Independent repair consumes the original repair allowance. No automatic fallback on unavailable provider, unknown accounting, denied access, stale inputs, timeouts, cancellation, approval wait or checker execution failure. Retry never calls revise() and never resets counters; a stale route requires a new logical task and explicit re-planning. Scheduler checks and human approval remain authoritative. A crashed attempt expires under existing leases; an unreported failure cannot justify quality escalation. Caps reserve worst-case attempted usage, not just successful token counts; wall reservation excludes queue time and external setup.

An exact accepted logical task is idempotently reusable. For a new equivalent task, `router.cached(plan)` explicitly returns the original accepted result only if inputs, dependencies and accepted outputs are current and there is no human approval requirement. The content key includes project, exact inputs, schema/checks, grant, prompt/tool/runtime/profile hashes, policy and qualification digests. It excludes task UUID, but never clones an acceptance to a different task UUID: the caller must explicitly depend on the returned original task. Changing a recipe or withdrawing its qualification invalidates lookup. No cross-task cache for resumed sessions.

For persistent agents, qualify a separate `mode="resumed"` recipe with representative context and history growth, then explicitly select an existing session and its generation:

```python
plan = router.plan(task, policy, mode="resumed", override=profile.profile_id)
outcome = await router.execute_session(plan, store, session_id, generation)
```

SessionStore (#43) validates exact scope, leases and commits the accepted checkpoint. No automatic escalation or cache of opaque history. To change scope/model, use reviewed DesignHandoff into a fresh authorized session. Bounded rotation is implemented; #49 covers safe native compaction and longer-session qualification. Session or runner preflight errors may leave a claimed task for explicit cancellation/recovery; no automatic hidden retry.

## Real model comparison

Reuse #9's pinned 17-case manufacturer-datasheet corpus and independent scoring, including conditional facts and absent/wrong-part cases. The evaluator now records the exact routing recipe and source/runtime fingerprint. Old exploratory runs lack that fingerprint and cannot be promoted. Use matching installed versions on one machine; label the measurement configuration, and optionally record pre-attempt model residency (warm/cold proxy, not a controlled cache experiment).

```sh
WORK=$(mktemp -d /tmp/circuitcity-route-evals.XXXXXXXX)
MODEL=nemotron-3.5-bolt:e4b
VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | python -c 'import json,sys; print(json.load(sys.stdin)["version"])')
DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | python -c 'import json,sys; print(next(m["digest"] for m in json.load(sys.stdin)["models"] if m["name"]==sys.argv[1]))' "$MODEL")
for ENGINE in direct pi; do
    python benchmarks/run_datasheet_eval.py --engine "$ENGINE" --work "$WORK" \
        --model "$MODEL" --digest "$DIGEST" --version "$VERSION" \
        --hardware-label local-gpu --measure-residency --confirm-cloud-disabled
done
python benchmarks/compare_routes.py "$WORK"/*/report.json --out "$WORK/comparison.json"
```

A nonzero evaluator exit means not all cases passed; the report is still useful. The comparison independently reconstructs source lines and recomputes correctness, verifies config identity and exact recipe/corpus, includes **every** incorrectly accepted case (even incorrect abstentions), unknown usage and incomplete suites, and prints seconds per correct task. It refuses legacy/mismatched reports. Explicit no-proposal retries remain exploratory and do not qualify. Comparison output is not a registration or automatic approval. A report whose implementation fingerprint no longer matches the current checkout is exploratory only; first-attempt and implementation-current flags are part of the evidence and enforced by policy. A trusted reviewer may create Qualification only after inspecting the actual evidence, validating the deployment implementation fingerprint and scope, and approving the task family. If no candidate passes, improve the operation/checker or test another profile; do not lower gates silently. The first direct/Pi comparison is recorded below; neither exact profile qualified. Mock routing and SDK fixture tests demonstrate orchestration, not production extraction qualification.

Existing exact Pi smoke and resumed smoke reports remain in benchmarks/results, both fixture-only. LFM2.5 can be screened using the same commands after replacing MODEL and recalculating DIGEST. No supplier fetches, model downloads or paid API use.

For the first concrete consumer, `circuitcity.parts.extraction.prepare_routed_extraction` prepares the exact reviewed cached input with the same path and operation identity as the qualification suite, and grants the maximum direct/Pi extraction envelope. After `router.execute(plan)` succeeds, pass the actual selected task (`next(c.task for c in plan.choices if c.task.digest() == outcome.result.task_digest)`) and accepted result to `store_proposal`. That creates only an unapproved fact. The existing explicit single-profile extraction smoke remains supported. The caller must register the reviewed and exact matching recipes; no production profiles are auto-installed by the comparison script.

## First real matched datasheet screen — neither profile qualified

Operator-pasted comparison JSON from `55f5226`: same local Nemotron Bolt E4B digest, Ollama 0.40.22, 8192 context, same 17 pinned cases, complete first-attempt reports with implementation_current=true. Pi SDK 1.10.0. See `benchmarks/results/nemotron-direct-pi-datasheet-screen-summary.json` for exact profile/run/report identifiers. Source reports were not supplied here; the summary is not a byte-verified copy.

| Metric | Direct | Pi |
|---|---:|---:|
| Correct | 11/17 | 11/17 |
| Incorrect scheduler acceptances | 6 | 6 |
| Positive correct | 8/13 | 8/13 |
| Negative correct | 3/4 | 3/4 |
| Seconds per correct including all failures | 0.871 | 4.006 |
| Median warm elapsed ms | 298.5 | 2179 |
| Aggregate input tokens | 7547 | 37498 |
| Aggregate output tokens | 425 | 967 |

The failure identities match exactly: `rp2040-flash-max`, `rp2040-package`, `pico2-vsys-max`, `rp2040-usb-resistor`, `rp2040-crystal`, `unsupported-absolute-max`. This does not establish that the model outputs or detailed reasons were identical. Direct incurred one cold case, Pi none; warm median is a residency-based proxy, not a controlled experiment. Do not spend agent overhead on this simple extraction unless measured accuracy improves. Pi's tool-use/session smokes remain useful but distinct.

The current line-addressed checker verifies structurally valid evidence ranges and reconstructs verbatim text; it does not prove semantic entailment or exact conditions. All 17 proposals were accepted by the scheduler, but no production fact approval follows from this. Independent scoring rejected six in each path. Do not lower qualification thresholds or count condition-only mismatches as correct without independent evidence review.

The updated comparison tool includes per-failure question, expected values/conditions/evidence, reconstructed proposal, independently recomputed reasons and condition-only count. It does not change the evaluator or recipe fingerprints. Re-run comparison against the existing two reports, with no inference or source downloads:

```sh
python benchmarks/compare_routes.py "$WORK"/*/report.json \
  --out "$WORK/comparison-diagnostics.json"
```

Next: inspect actual failed proposals, distinguish missing qualifiers from unsupported absolute-maximum claims and wrong values, review strict expected-condition matching, strengthen semantic verification/typed evidence and test other already-installed direct candidates on unchanged ground truth. Any extraction prompt/checker change needs a new versioned recipe and first-attempt benchmark; keep a holdout corpus independent of debugging examples. No production promotion and no automatic use of unqualified models.

### Diagnostic review and v5 instruction experiment

The operator supplied the detailed failure comparison for the v4 run. Both paths correctly extracted all 13 positive values and their supporting citations. The five condition-only failures are not five wrong numbers: four omit interface, operating range, placement or connection scope (all retained in the quoted evidence), and one includes a correct complete QFN designation that the strict expected alias list rejects. The latter is an annotation/scoring defect, not an electrical error. The unsupported VSYS absolute maximum is a genuine semantic error: both paths assert the operating upper limit as a different rating class. The Pi output differs in the conditions field for that negative case. The manual diagnostic adjudication is 12/17 full facts, not a new qualification score. Original strict 11/17 score, case suite and zero-incorrect-acceptance rule remain unchanged for comparability; do not silently promote the package case or infer that omitted metadata is acceptable for downstream reasoning.

Version 5 of the shared operation changes instructions only (payload schema still 4, checker still 2). It explicitly requires short applicable qualifiers even if already named in the question, distinguishes rated operating conditions from absolute maximum stress limits, and gives unrelated positive/negative examples. Pi uses the same engineering instruction with only its transport-specific additions. No case-specific answer lookup, scoring adjustment, semantic-verifier claim or new model capability. The structural checker still cannot guarantee entailment; independent fact review is mandatory. A stronger typed rating/condition contract, conservative verification and an independently reviewed held-out corpus are follow-up work.

Test only direct inference first on a fresh work directory, with the same 17-case suite and two already installed models. Compare against the v4 historical baseline, not a mixed-recipe qualification. Because this prompt was revised after inspecting the failures, improvement on this suite is a regression result, not unbiased production qualification.

```sh
WORK=$(mktemp -d /tmp/circuitcity-route-evals-v2.XXXXXXXX)
VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | python -c 'import json,sys; print(json.load(sys.stdin)["version"])')
for MODEL in nemotron-3.5-bolt:e4b LiquidAI/lfm2.5-2.6b:q4_k_m; do
    DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | python -c 'import json,sys; print(next(m["digest"] for m in json.load(sys.stdin)["models"] if m["name"]==sys.argv[1]))' "$MODEL")
    python benchmarks/run_datasheet_eval.py --engine direct --work "$WORK" \
        --model "$MODEL" --digest "$DIGEST" --version "$VERSION" \
        --hardware-label local-gpu --measure-residency --confirm-cloud-disabled
done
python benchmarks/compare_routes.py "$WORK"/*/report.json --out "$WORK/comparison.json"
```


### v5 transport troubleshooting

Operator's initial v5 tests did not yield a usable qualification comparison: Nemotron returned HTTP 500 at native chat; LFM mostly returned INCOMPLETE_GENERATION. GPU snapshot: RTX 4060 8188 MiB total, 3400 MiB used, 96% utilization, Ollama runner 2016 MiB. This establishes active GPU use, not full model residency, OOM, or an electrical extraction error. The prior v4 successes remain historical evidence.

Direct inference now emits bounded diagnostic events: coarse HTTP error category (memory/grammar/CUDA/runner/context/unsupported thinking/unknown), generation done reason, requested output cap, returned token counts and character counts only. No server error text, prompts or hidden reasoning are retained. Failed-generation counts are diagnostic observations, not newly authoritative scheduler usage. The native API schema, thinking-off setting and extraction instructions are unchanged. Because the adapter/evaluator fingerprints changed, use a fresh directory. Try one new case per model before a complete run. For LFM, a 2048-token output budget is a separate recipe from the prior 512-token attempt; 6144 input plus 2048 output fits the 8192 context envelope. Inspect `ollama ps` and the local daemon journal for exact HTTP 500 causes, which coarse diagnostics cannot establish. Do not auto-retry or lower qualification thresholds.


### Explicit direct thinking mode

The operator's Ollama journal confirms LFM2.5 is 100% GPU at 8192 context, approximately 120 generated tokens/s, and repeatedly generates the full 512-token cap. Prompt-cache reprocessing is approximately 100–130 ms in the supplied examples; generation is the dominant cost. The HTTP 500 from the final LFM request occurred during inference, and the supplied journal contains no exact error body or earlier Nemotron 500 cause.

Direct Ollama accepts `--think off|on|default` (default remains off for existing callers). This sends false/true or omits the native API field, respectively. Actual thinking depends on the installed model and daemon; consult `/api/show` thinking metadata. No automatic fallback or retries. The setting is included in benchmark profile identity and recipe runtime fingerprint; register a matching trusted backend configuration when consuming a qualification. Pi reasoning policy remains unchanged in this patch. Diagnostic events include requested mode and reported character/token counts, never reasoning text. Output budget includes both thinking and answer tokens. The provider's aggregate token count is not a breakdown by type.

The direct budget must satisfy input + output <= context (all positive). With 8192 context and 6144 input, max output is 2048. To test an 8192 output cap, choose e.g. 16384 context, 6144 input and 8192 output, but increased context may increase VRAM consumption. CLI now rejects invalid combinations before inference. Start with 2048 output, one case per model/mode; use the same output budget when comparing modes. Do not treat a truncated run as an extraction accuracy observation or promote a configuration without independently reviewed evidence. Thinking may improve rating-class discrimination but is not verification. 


### Direct thinking probes — first case

All four configurations generated a valid proposal on `rp2040-sram` at context 8192, input budget 6144, output budget 2048. Operator-pasted summaries, tested commit `11a6631`, see `benchmarks/results/direct-thinking-probes-summary.json`.

| Model | Requested thinking | Strict correct | Input tokens | Output tokens | Elapsed ms |
|---|---|---|---:|---:|---:|
| Nemotron | off | yes | 650 | 25 | 4001 |
| Nemotron | on | no | 652 | 527 | 3396 |
| LFM | off | yes | 629 | 1104 | 11961 |
| LFM | on | yes | 629 | 1104 | 8713 |

The detailed Nemotron-on report shows correct 264 kB capacity and a source-supported six-bank architecture detail in conditions, while the fixture expects no applicable conditions. Strict wrong_conditions is retained; the additional true detail is not an electrical falsehood. This and the earlier package alias mismatch motivate an independently reviewed scoring/schema revision distinguishing descriptive metadata from required applicability constraints. No thresholds or ground truth changed. The LFM identical token counts are suggestive, not proof that think is ignored; compare diagnostic counts and actual decisions in the full reports. No cold/warm controlled comparison and no general accuracy inference from one case.

Continue the same four run configurations, same workspace, without the --max-new-cases argument. The cached first trials are preserved; do not use --retry-no-proposal for first-attempt qualification. Comparator now labels requested thinking mode from the pinned runtime metadata without changing the evaluator or its fingerprints. The full suite is a development regression, not held-out qualification. Prioritize independent semantic validation and a held-out corpus over additional prompt revisions.

Thinking-mode implementation CI passed Python 3.10, 3.12 and pinned Pi SDK: https://github.com/2-9-4/CircuitCity/actions/runs/49094716381 .


### Completed v5 thinking comparison: extraction is not agent qualification

The supplied operator comparison (see `benchmarks/results/direct-thinking-v5-summary.json`) shows Nemotron thinking-on 8/17 strict, 13/13 positive values and evidence, 4/4 correct abstentions, 9 condition-only mismatches, 11,593 input and 9,090 output tokens, 61.122 s total. Reviewing the nine actual condition strings against the quoted lines, they are source-supported context or applicability phrases; the exact alias-list rubric rejects valid wording. The manual diagnostic review finds no evident wrong numerical value or unsupported assertion in that report. This is not a revised official score, an independent holdout, or automatic qualification. Nemotron off stopped at 4/17 attempted (2 strict passes, one condition mismatch, one HTTP 500). Both LFM modes completed 17 cases with 8 strict passes, the same failure pattern and one incomplete generation; two positive proposals cite unrelated lines. Both LFM modes and Nemotron-on correctly abstained on the unsupported absolute maximum. The instruction revision and thinking mode are confounded relative to the v4 baseline. The off-mode run did not reach the negative cases. No inference replay or original-file byte verification was performed by the documenting agent.

The benchmark harness itself supplies a known physical page and answer-containing text anchor to `make_excerpt`, then renders an already-localized set of numbered lines. Pi's current read_datasheet_v1 returns this same assigned excerpt. This measures T1 extraction from oracle-localized text, NOT document discovery, cross-section reasoning, design, or independent tool-driven research. Stop tuning agent quality against this microbenchmark. See [structured full-document benchmark](engineering-agent-benchmarks.md) for the next qualification task family. Retain all historical results and keep the strict rubric unchanged pending reviewed semantic scoring.

Temporary benchmark workspaces belong under /tmp (prefer mktemp -d and reuse the printed path for the duration of a run). Explicitly preserve selected reports outside /tmp if long-term retention is desired. Do not put disposable runs in ~/.local; the persistent knowledge cache and explicitly durable engineering sessions are separate. Existing operator-created work directories are not automatically moved or deleted.

**Scope correction:** The next #7 benchmark is a fixed host-defined multi-field questionnaire against the entire pinned RP2040 datasheet, not an open-ended subsystem design or candidate-selection assignment. See the linked questionnaire and draft contract. Search/read scope covers all 615 pages, but actual context assembly is bounded. No gold locations supplied; independent answer key and executable harness still pending.
