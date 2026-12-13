# Persistent engineering sessions (#43)

Pi owns native JSONL session history and the multi-turn tool loop. CircuitCity owns durable identity, scopes, accepted checkpoint boundaries, leases, and engineering decisions. This is opt-in for T2/T3; ephemeral Pi and direct Ollama are unchanged.

## Storage and lifecycle

Use `SessionStore` with an absolute private (0700) directory outside any Git worktree, e.g. `~/.local/share/circuitcity/sessions` (create with restrictive permissions). Each UUID has a private lock and atomically replaced state record. The record stores a versioned scope, generation, pending attempt, last accepted task/result/input references, SHA-256 of Pi JSONL, and up to 16 reviewed DecisionMemory records. Do not commit/export these files: transcripts can contain design data and model messages. No token is included in prompts, and the host rejects the current bearer if found in captured history. This is not a general-purpose secret detector: only trusted scoped project data should enter tools. File permissions are not encryption. Archive erases the stored transcript and decision records logically; backups, SSD copies or filesystem journals are not securely wiped.

Create a scope from a task and exact execution profile using `SessionScope.for_task(task, profile, role=..., workstream=...)`, then `store.create(scope)`. Preserve the profile UUID and complete record across controller restarts. Use the returned UUID and expected generation with `await store.run(id, generation, runner, claim)`; the wrapper completes the scheduler task itself (do not call complete a second time). A new Pi worker is created per attempt. Only the explicitly selected checkpoint is copied into disposable launch control; the private durable store is never mounted. Pi creates or explicitly opens the copied session using SessionManager. All current tool schemas come from the existing fresh broker session. Earlier transcript content is historical and cannot grant authority. The host fences a stale attempt against current scheduler claim identity and artifact revisions. Both the Pi checkpoint and task result must be accepted before committing a new generation. Approval-pending tasks do not advance the transcript; no automatic promotion after later human approval.

The scope is deliberately conservative: exact project, profile fingerprint (including provider/model digest and version), artifact identity set, read/write paths, tool names, network and context budget. Artifact **revisions** may change within those identities; permission to retain prior revisions within the same scope is explicit in opting into this session. Changes to identity, scope or backend require a new session, not implicit migration. Use a fresh session for a narrower domain. Prior tool grants and prior accepted results are never restored as current authority.

A nonblocking per-session OS file lock spans the run and completion; stale generations and parallel turns are rejected. The durable pending record is written before starting execution. Ordinary failed/cancelled/blocked turns advance generation but leave accepted history unchanged. An interrupted host, failed write or crash between scheduler acceptance and checkpoint commit leaves a pending record; no guessing or silent replay. After the recorded deadline, `recover(id,generation,scheduler)` expires scheduler leases, clears the pending marker and advances generation, preserving the earlier checkpoint even if the task happened to have been accepted. Check scheduler status before starting another task. Stale/scope/busy rejection before a pending record does not complete the caller's already-claimed task; caller must cancel or otherwise resolve that claim. Lost/corrupt files fail closed.

## Limits and decision memory

Default eight accepted turns, seven-day retention, max 100 turns / 30 days by explicit choice. At 256 KiB checkpoint size, refuse another resume; at 512 KiB candidate size, reject the candidate. Expired sessions cannot resume; archive them explicitly. No background cleaner in this first version. No automatic provider summarization yet: it can issue an extra model request with different tool declarations, and must first be qualified against local budgets and current-grant rules. Pi native compaction is disabled; bounded explicit `reset` drops opaque history and preserves reviewed decisions. This is a deterministic bounded rotation policy, not LLM compaction. Context budget is configured in Pi; exact Ollama context and preflight tokenizer limits remain as in #6. Lower limits or shorter sessions may be needed.

`DecisionMemory` contains reviewed decision, rationale, open questions, exact source refs, and accepted task/result/artifact references. `remember` requires a current accepted result matching the last checkpoint and sources drawn from its input refs. It does not assert that an arbitrary free-text rationale is true: caller is the trusted human/host reviewer. Only records whose source refs remain in the current task inputs and whose accepted results are still current are injected after reset/resume. Stale records remain visible to the host, not auto-injected; older opaque history may still mention them until reset. Explicit typed handoff is supported: construct a versioned `DesignHandoff(source_session, source_generation, target_scope, decision_ids)` and call `store.handoff(request, target_runner, current_claim)`. A trusted reviewer selects decision IDs; the host verifies same project, exact target scope/profile/claim, current evidence and current accepted results. The new session contains only those reviewed records, not the source transcript, task authority, tokens or prior grants. A changed local model can use a new exact profile; the scheduler still gates all work. Automatic escalation and provider migration are not implemented. No replay of private reasoning as a structured decision.

## Smoke test (local real model)

```sh
python benchmarks/run_pi.py --persistent \
  --model "$MODEL" --digest "$DIGEST" --ollama-version "$VERSION" \
  --confirm-cloud-disabled
```

First task establishes an unpredictable synthetic decision and uses read/propose/submit. Second uses a fresh worker, reopened scheduler/store and revised source; its prompt does not supply the decision. It must remember the exact replacement value from Pi's saved history, use the current artifact ref, and pass independent validation. First token is probed after opening the second capability and must be denied. Report is under /tmp/cc-pi-session-smoke-*/report.json; contains checks, usage, token-denial boolean and checkpoint digest, never transcript or capability tokens. Private synthetic session store is retained in that temporary directory so the test can be inspected; remove it when finished. The first real model smoke passed (below).

CI tests lifecycle, revision changes, failed/cancelled turns, capability leak detection, state corruption, concurrency locks and exact generation/scope. Separate locked-SDK fixture verifies actual SDK resumed messages across two processes using a deterministic local provider. That tests the transport and persistence, not model recall. No native-account/cloud fallback. Task-family performance and routing remain #7.

Pi documentation: https://docs.pi.dev/latest/sdk ; https://docs.pi.dev/latest/session-format ; https://docs.pi.dev/latest/compaction .


## First real persistent smoke — PASS

Operator-pasted output for the two-task fixture, December 13, 2026 UTC, following the initial implementation at `84d510d15ccdd8f69fc07cd16fc43a1b86e004a3`. Pi 1.10.0, Ollama 0.40.22, Nemotron `nemotron-3.5-bolt:e4b`, full model digest `69f2be39b309ade35ef04ee02507915f4cd839f6631e14425146cb6c9df3bd39`, configured context 8192 tokens. No inference repeated by the documenting agent.

| Metric | First task | Resumed task |
|---|---:|---:|
| Input tokens (aggregate across 3 requests) | 4,396 | 9,466 |
| Output tokens | 494 | 495 |
| Elapsed ms | 4,761 | 5,220 |
| Successful broker calls | 3/3 | 3/3 |
| Independent fixture check | passed | passed |
| Committed generation | 1 | 2 |

Both tasks completed read/propose/submit. The source artifact identity was the same and its digest changed, the previous token was rejected, and the checker required recall of the first decision on the second revision without supplying it in the second prompt. All six inference responses ended with tool_calls and reported zero prose/reasoning characters. The final transcript digest was `82fc3d1615d1e06bda605b2d68bbbca437b74b76fc0ed18dc252722117b6abd8`. Total inference/runner elapsed time 9,981 ms, 13,862 input tokens and 989 generated tokens. This is a synthetic fixture, not real CAD design or task-family qualification. Input tokens are cumulative request counts, not context occupancy; last individual resumed request was 3,519 input tokens. Resumed elapsed time grew 9.6%, aggregate input tokens grew 115.3%; two tasks are insufficient to estimate long-session growth. Evidence summary: `benchmarks/results/pi-nemotron-persistent-smoke-summary.json`. The report was supplied as pasted terminal JSON, not a byte-verified file; no raw transcript or tokens committed.

Initial implementation CI: https://github.com/2-9-4/CircuitCity/actions/runs/49082331824 (130 tests passed, 3 expected skips, 29 offline fixtures, two actual Pi SDK fixture tests). The explicit handoff addition and integration with current main receive their own CI run; no real-model handoff qualification claimed.
