# ADR — Pi as default multi-turn engineering runtime (#6)

Decision 2026-12-12. Use the official Pi SDK, pinned initially to @earendil-works/pi-coding-agent 1.10.0 (Node >=22.19). Keep Python and the deterministic scheduler; do not build or maintain a second production reasoning loop. The direct Ollama path (#5) remains for T1. Pi plus local Ollama is the single active multi-turn path. Nemotron Bolt E4B is the first candidate after the native model screen (#44); LFM2.5 is a secondary candidate. No model is qualified by that screen alone.

Prior Codex/Claude CLI adapters, smoke reports, isolation and gateway experiments live in draft PR #42, branch issue-6-agent-runners at 931f7c3. They are not merged, not required dependencies, and not supported parity paths. Historic execution profile identifiers are retained for records. Generic isolated subprocess and local gateway pieces were reused and simplified. Native accounts and metered/remote inference remain disabled. Pi-supported providers can be enabled later with explicit policy, entitlement and qualification; no silent fallback.

## Boundary

Python scheduler -> PiRunner -> isolated Node worker (official SDK) -> local OpenAI-compatible Ollama gateway and private #33 broker socket. Pi runs its existing agent loop. Worker defines SDK custom tools from the authenticated broker list and checks the active names exactly; all calls go to existing typed Python handlers. No arbitrary shell/filesystem/commit/approval tools, user/project extensions, automatic discovery or global config. Broker remains authoritative and revokes on cancellation; independent scheduler gates accept only sealed proposals. No raw model transcript in reports. Pi itself is not a sandbox. Bubblewrap confines the worker, exact runtime directories and a private loopback relay; host model gateway pins the installed GGUF digest and version. No external egress or cloud pull. Worker is initially in-memory; #43 will use Pi SessionManager for explicit durable sessions, with fresh capability tokens per task and scoped retention/compaction.

Gateway allows only /v1/chat/completions with pinned model, text and exact granted function names. Tracks actual reported prompt/completion counts and applies the remaining output budget before each request; independent wall time and request limits. Missing usage or response failure blocks acceptance. Input limit checked after each response (no exact preflight tokenizer), actual Ollama context and reasoning behavior need verification; Pi requests thinking off and the trusted local gateway explicitly sends reasoning_effort=none, matching Ollama's OpenAI compatibility API (boolean-thinking models map none to false). This is not a guarantee that every model/version obeys it. Context configured for Pi, not a server attestation. No raw credential or reasoning logging; bounded stderr classification. Cancellation kills client, not proof GPU work stops immediately.

## Opt-in local smoke

Install Node.js >=22.19 and Bubblewrap separately. Use existing narrow Ubuntu namespace profile if necessary; verify `bwrap --unshare-all --die-with-parent --ro-bind / / -- /bin/true` (trusted diagnostic, not an agent launch). Install exact Pi SDK into the repository's isolated worker directory once, outside agent execution:

```sh
node --version
npm install --prefix pi-worker --ignore-scripts
MODEL=nemotron-3.5-bolt:e4b
VERSION=$(curl -fsS http://127.0.0.1:11434/api/version | python -c 'import sys,json; print(json.load(sys.stdin)["version"])')
DIGEST=$(curl -fsS http://127.0.0.1:11434/api/tags | python -c 'import sys,json; print(next(m["digest"] for m in json.load(sys.stdin)["models"] if m["name"] == sys.argv[1]))' "$MODEL")
python benchmarks/run_pi.py --model "$MODEL" --digest "$DIGEST" --ollama-version "$VERSION" --confirm-cloud-disabled
```

The npm manifest pins the direct SDK version; transitive dependencies must be captured in a lockfile before release. Runtime does not install or update packages. Node is resolved automatically and, when outside system paths, only its executable file is mounted read-only. This covers typical nvm/fnm/asdf and standalone Node installations without mounting the user's configuration or home. If a custom Node build depends on non-system libraries, pass only those exact read-only runtime files/directories with `--runtime-root`. Do not mount all of home or the repository. No fallback to unsandboxed mode. The benchmark checks real read/stage/submit, current artifact reference and independent acceptance; report in /tmp/cc-pi-smoke-*. Fixture mock tests exercise Python adapter and gateway but do not prove actual Pi/Ollama compatibility. First real smoke still required, then #43 two-task resume and #7 expanded qualification.

Official references: https://docs.pi.dev/latest/sdk ; https://docs.pi.dev/latest/models ; https://docs.pi.dev/latest/models-configuration ; https://docs.pi.dev/latest/message-types .

CI also has a separate opt-in SDK fixture job: dependency installation is explicit, then the real SDK runs against deterministic local model responses in a disconnected network namespace. It is a protocol/loop test, not a real Ollama model or Bubblewrap qualification.

The real Nemotron smoke first reached the SDK and Ollama but consumed all 512 output tokens with no broker calls (operator report, 2026-12-12). The previous gateway omitted the explicit reasoning-off request. The updated report records provider finish reason, content/reasoning character counts and tool-call fragment count, never raw text or arguments. The requested thinking policy is fixed to off for this local profile; higher reasoning levels would require a separately qualified configuration. See https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx .
