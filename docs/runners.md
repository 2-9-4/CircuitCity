# Direct inference and runner interfaces (#5)

The scheduler remains the only owner of accepted state. ModelBackend is a one-request async chat protocol; Runner receives a scheduler Claim and produces a typed TaskResult, never an accepted result. RunnerRegistry selects an exact configured profile UUID, with no fallback. Operations binds operation/version to one Pydantic output schema, trusted instructions, and a granted scratch file; its validators can also be passed to Scheduler. MockRunner is deterministic T0, with fixed fixture bytes. DirectRunner supports T1 text-only structured extraction via local Ollama. No custom agent loop or tool execution. Codex and Claude Code are later runner implementations (#6); capability qualification is #7.

OllamaBackend uses native /api/version, /api/tags, /api/show and /api/chat only. Requires an explicit installed tag, full lowercase SHA-256 model digest and exact daemon version. Checks installed GGUF metadata and remote fields; rejects cloud-tag names, remote URLs, missing models and changed digests; checks tags again after generation. HTTP origin must be loopback (localhost normalized to literal IPv4). Ambient proxies, auth and redirects are disabled. No /api/pull, cloud API, or paid fallback.

**Daemon trust:** configure the actual Ollama server with OLLAMA_NO_CLOUD=1 or disable_ollama_cloud=true in its server.json and restart. Verify the server log says cloud disabled. cloud_disabled=True is a trusted operator assertion, not independent server attestation. A malicious or misconfigured local proxy/server can forward traffic; use OS-level egress isolation if necessary. Do not change model tags during an attempt; pre/post digest checks are not atomic with daemon inference. Only local GGUF is supported initially. References: https://docs.ollama.com/faq and https://docs.ollama.com/api/chat .

Each request uses explicit independent context (num_ctx), generation cap (num_predict), input and wall-clock limits. The input byte screening is conservative but not an exact tokenizer: Ollama applies model templates, and the API lacks a generic exact preflight tokenizer. Reported prompt/generated tokens are checked before accepting payloads; unknown telemetry with bounded budgets blocks. Context truncation cannot be ruled out solely from aggregate counts; qualify specific models/templates under #7. Cancellation cancels the client HTTP task and prevents output acceptance, but cannot independently prove server-side GPU work stopped. Closing the client is not a server-side kill guarantee. HTTP response bytes capped at 8 MiB, prompt file bytes and payload capped at 1 MiB. Timeouts cover the overall async request including model preflight. No output tool calls. Model thinking, raw provider response/error bodies and transcripts are not persisted; schema fields must be suitable for public/redacted engineering output.

Inputs are UTF-8 text from exact granted claim paths and must match a declared input digest. They are sent as untrusted data, not instructions. No images/PDF crops/tools; unsupported modalities block. No network from the adapter outside loopback. Scratch output is validated with strict Pydantic JSON and duplicate-key rejection, then written once. The scheduler revalidates hashes, schema and independent checks. Actual OS-level process sandboxing and stronger input/path binding are downstream (#6/#13/#33). No automatic cost or latency qualification; local compute is not free in energy/time.

## Offline CI

```sh
pip install -e '.[dev]'
pytest tests/test_runners.py
```

Mock HTTP transport covers real request shapes without a server, including bad schemas, missing usage, unavailable modality, cloud URLs/models, revision drift, cancellation, timeouts, and redirect denial. Mock runner and direct HTTP fixture both exercise scheduler integration.

## Opt-in real local smoke test

First verify your Ollama daemon is local-only, then inspect installed models (no downloads performed):

```sh
curl -s http://127.0.0.1:11434/api/version
curl -s http://127.0.0.1:11434/api/tags | python -m json.tool
```

Use an exact existing model tag, its full digest and daemon version from those responses:

```sh
python benchmarks/run_ollama.py --confirm-cloud-disabled \
  --model 'YOUR_MODEL:TAG' --digest 'FULL_DIGEST' --version 'DAEMON_VERSION'
```

The command creates a disposable retained /tmp/cc-ollama-* workspace and report.json, validates extraction of 3.3 V and a verbatim contiguous source excerpt containing the complete supporting sentence, and succeeds only when the independent deterministic gate accepts. Use --context, --input-tokens, --output-tokens and --seconds to tune. The excerpt may include adjacent source sentences; invented text, irrelevant excerpts and incorrect voltages fail. The report includes rejected structured proposals, independent check records and scheduler events, without treating rejection as acceptance. A failed smoke test does not cause a model download or provider switch. The smoke test is intentionally not run in network-isolated default CI; real local qualification needs actual hardware evidence.
