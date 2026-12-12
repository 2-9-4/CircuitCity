# External agent runner adapters (#6)

## ADR: Codex exec first, Claude Code print second

Use official CLI executables, not a custom reasoning loop or an unofficial subscription API. Codex exec has machine-readable JSONL turn completion/usage and an explicit model-provider configuration. Claude Code print has JSON result/usage, strict MCP configuration, built-in tool removal and maximum turns. Both reuse the #33 broker; a model-generated final message is never an accepted result. Choose Codex as the first native smoke target due to its open-source harness and documented custom Responses provider. Claude is independent, not a fallback. Direct Ollama (#5) is lower-overhead for T1 extraction. Actual speed, context behavior, tool reliability, supported models and portability must be measured (#7); no qualification inferred from this ADR.

References (CLI flags evolve):
- https://developers.openai.com/codex/noninteractive
- https://developers.openai.com/codex/cli/reference
- https://docs.ollama.com/integrations/codex
- https://docs.ollama.com/integrations/claude-code
- https://code.claude.com/docs/en/cli-reference
- https://code.claude.com/docs/en/legal-and-compliance

## Runtime interface

ExternalRunner(profile, CLIConfig(executable, isolation, ...), broker, instructions). run(Claim, cancel) implements the same async Runner contract as #5. T2/T3 only. Operation/version selects trusted prompt; task grants and artifact refs are sent, never the authoritative project or credentials. The exact CLI version is verified with an isolated --version call. Local backend requires full installed model digest and exact Ollama version, checked pre/post and on each request. Cloud-disabled daemon attestation remains mandatory. No automatic model pull, launch helper that pulls models, global CLI settings edits, resume, alternate models or provider switching.

Fresh private per-attempt HOME, config, empty working directory, minimal env. Codex gets ephemeral exec, JSONL, custom Responses endpoint (not global --oss profile), read-only sandbox, never approval, shell/multi-agent feature disabled, web search disabled, one required MCP server. Claude gets print JSON, no session persistence, strict single MCP config, no built-in tools, dontAsk permissions, exact MCP allowlist, no user/project setting sources, no telemetry/auto-update, bounded turns and all local default model aliases pinned. CLI flags are best-effort defense in depth; OS confinement is mandatory. CLI version/flags may change; unsupported versions fail closed, not silently relaxed.

Host starts private broker and grants a single capability token. Token supplied only via controlled environment/private Claude MCP config (0600), never command line or prompt. No raw stdout/stderr or provider thinking persisted; in-memory bounded streams are parsed for stable error codes and known usage. Revocation precedes subprocess process-group kill, also on timeout/cancellation. Only broker-staged and sealed proposals produce TaskResult; the scheduler compares authoritative tool-call audit and validates independent gates. No acceptance from CLI final JSON or exit status alone.

Token counts: Codex turn.completed input/output totals; Claude input plus cache creation and read tokens, output total. Missing/invalid usage blocks acceptance. Local gateway caps generation per request and number of model requests; Claude --max-turns also bounds turns. Whole-attempt input/output checked on completion, not hard preflight budgets across model turns. Context configured for Codex and task profile, but Ollama compatibility endpoints use the daemon's actual configured context, and Claude can compact; no exact per-turn tokenizer or guaranteed context attestation. Set Ollama context to 64k+ for agent workloads (memory permitting). Small models may fail tool calls even if direct extraction passes. Native quota/account restrictions are not per-token hard caps; no metered profile supported. Actual wall-time lease bounds result acceptance; gateway timeout cannot prove server-side GPU work ceased.

## Linux isolation (local Ollama)

Install Bubblewrap (e.g. sudo apt install bubblewrap) and verify unprivileged namespaces work on the host. Built-in BwrapIsolation is fail-closed: no unsandboxed fallback. Read-only system runtime directories and package code, exact venv and explicit runtime mounts; no project database, native workspace, user home, host /run sockets or host network namespace. Private PID/mount/user/network namespaces, dropped capabilities and die-with-parent. Fresh writable control directory and private broker socket mount. A small stdlib relay inside the network namespace listens only at 127.0.0.1:11434 and forwards to the host's per-attempt Unix gateway. Gateway allows only pinned local model and stateless text inference paths /v1/responses, /v1/chat/completions, /v1/messages, plus a synthetic single-model /v1/models list. Denies arbitrary URLs, model management, remote built-in tools, images, previous_response_id, cloud tags and redirects. Requests and responses bounded, no auth forwarding. Actual provider compatibility is version-dependent; unsupported endpoints fail rather than widen access.

System /usr runtime contents are trusted; extra runtime-root mounts must be specifically selected installation directories, never the project or whole home. If CLI installed outside /usr, pass exact read-only package directory containing binary/dependencies. Node must be on the fixed system PATH. User namespaces/AppArmor restrictions, custom CLI installation, stateless Responses support and model context can prevent launch. No native hardware or actual CLI was available in CI. Linux sandbox security is not a full hostile-code certification (resource exhaustion, privileged host, malicious runtime/daemon and local same-UID threats outside sandbox remain). Test with the real CLI before production.

## Native accounts: separate, explicitly operator-managed mode

Default Scheduler disables native accounts. Trusted host must explicitly set native_subscription_enabled=True, TaskSpec.allow_native_account=True, profile auth=native_account/billing=subscription, and CLIConfig.native_account_enabled=True with ExternalIsolation(native_account_only=True). No API-key, unknown billing or metered execution. This is for the user's own unmodified CLI login, not third-party OAuth, credential copying, token scraping or subscription resale. Entitlements/terms depend on provider and account; no automation entitlement assumed. Anthropic docs specifically restrict third-party use of subscription credentials; the user must operate their own official CLI within applicable terms.

Native egress is deployment-specific. Built-in Bubblewrap local mode cannot access native services; native mode requires an explicit operator-supplied executable sandbox wrapper implementing:
- argv is wrapper -- CLI ...; cwd and env are the controlled launch values. CIRCUITCITY_CONTROL, CIRCUITCITY_BROKER_SOCKET, CIRCUITCITY_NETWORK and CIRCUITCITY_BACKEND specify context. Mount only isolated CLI state/runtime and broker socket; no project/home/DB, arbitrary shell/network, or unrelated credentials. Preserve fresh generated MCP and policy settings.
- Provision isolated native user login via official CLI, not by CircuitCity reading tokens or copying the user's global config. Verify official CLI account status and subscription-only billing, disable API fallback and enforce narrow provider egress outside CLI. Reject expired login, unsupported entitlements, extra usage/API charging, or inability to enforce policy. Do not log secrets or prompts. The wrapper must preserve process-group/descendant termination and stdout JSON contract.
- No ready-made native egress sandbox is shipped yet; operator attestation is a trust boundary, not verification. Both native combinations are implemented at the CLI/host interface and mock-tested; real account evidence remains pending. No unconfined mode is offered.

## Opt-in smoke tests (start with Codex local)

Install official CLI and Ollama separately. Confirm daemon cloud disabled and choose an installed tool-capable local model; use full SHA-256 from /api/tags. Use explicit engine version without prefix (e.g. from codex --version, claude --version). Then:

```sh
python benchmarks/run_agent.py --engine codex \
  --engine-version YOUR_CODEX_VERSION --model YOUR_MODEL:TAG \
  --digest FULL_DIGEST --ollama-version YOUR_OLLAMA_VERSION --confirm-cloud-disabled
# Repeat with --engine claude_code --engine-version YOUR_CLAUDE_VERSION.
```

The fixture requires real MCP read, patch stage and seal, exact replacement, actual usage and independent acceptance. Retained report.json in /tmp/cc-agent-smoke-* includes typed result, check records, scheduler events and broker audit, never raw transcripts. Set --context, --input-tokens, --output-tokens, --seconds, --max-turns and --tool-calls to tune; --runtime-root for non-system installations. For an already prepared, independently verified native isolation wrapper (not a pass-through):

```sh
python benchmarks/run_agent.py --engine codex --engine-version YOUR_VERSION \
  --model ENTITLED_MODEL --native-launcher /absolute/path/to/isolated-native-wrapper \
  --confirm-native-isolation
# Repeat for Claude only if permitted/entitled.
```

Default CI runs pytest tests/test_external_runners.py using fake CLI subprocesses, actual MCP relay/host broker, and a test-only pass-through wrapper (no actual model or account). Tests cover both engines and local/native profiles, invocation config, version/usage checks, credential scrubbing, cancellation, quota/auth/unsupported errors, schema-valid sealing, scheduler gates and gateway policy. Real local and native smoke are opt-in; record exact versions, hardware and observed latency rather than claim success without evidence.

## Persistent sessions (follow-up #43)

The current runner is ephemeral across attempts, but each CLI invocation already supports its native multi-step tool loop. Persistent subsystem agents are required before #7 qualification. #43 will add explicit CLI-native session IDs and durable project/agent/profile-scoped context with fresh broker capabilities and current artifact revisions per attempt. No resuming arbitrary user sessions or restoring old grants. Typed decision memory and evidence handoff remain separate from opaque CLI conversation state. See #43 for resume, concurrency, cancellation, invalidation, retention and two-task native smoke acceptance criteria.

## Diagnose startup before inference

A zero-call failure near 0.5 s can occur during the isolated CLI version probe (broker teardown adds overhead). The runner now classifies known namespace, missing runtime, Python import and generic probe failures without recording raw stderr or secrets. To check the shared Linux prerequisite, run the following trusted diagnostic only (not an agent):
```sh
bwrap --unshare-all --die-with-parent --ro-bind / / -- /bin/true
echo "namespace test exit: $?"
command -v codex claude
readlink -f "$(command -v codex)"
readlink -f "$(command -v claude)"
```
The read-only full-root mount above is only for /bin/true and must never be used to launch an agent. If the CLI resolves outside /usr and the mounted venv, pass a narrowly scoped installed runtime directory via --runtime-root. Do not mount the project or whole home. A namespace failure must be fixed at the host sandbox policy, not by bypassing isolation.

### Diagnose local inference compatibility

The smoke report includes bounded diagnostic records with CLI phase/exit status and gateway route/status/reason codes. No prompts, auth headers, upstream bodies or raw stderr are recorded. Local gateway errors are not equivalent to a provider account error. The Anthropic Messages beta query is normalized to the same local inference route; optional count_tokens reports unsupported (404), and Responses storage is forced off. The local Codex provider explicitly disables OpenAI account auth and uses a non-secret placeholder token. All other model, network, state and hosted-tool guards remain. A failed real smoke still needs its diagnostic records to establish the root cause.

### Local MCP tool advertisement

Codex may send Responses namespace declarations. The gateway translates only the explicitly granted CircuitCity MCP functions into flat functions, restores the exact original namespace on returned function_call items, and normalizes replayed calls. Unrelated native/hosted tools are omitted; no remote tool is forwarded. Claude disables deferred tool search and cloud MCP discovery. The diagnostic report includes only granted tool names advertised, the count omitted, and MCP bridge list/call status, not raw tool definitions, arguments or credentials. A request with no granted MCP tools is blocked before generation. This is a protocol compatibility bridge, not a second agent loop. The real CLI versions still require qualification.
