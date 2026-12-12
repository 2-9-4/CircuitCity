# Deterministic workflow scheduler (#4)

## ADR: explicit state machine rather than LangGraph

Choose a small SQLite state machine for the authority over engineering state. LangGraph's checkpoint/interrupt facilities may help an agent's internal loop but do not replace exact artifact CAS, independent checks, scoped grants or atomic approval/promotion. Adding it would duplicate state and require cross-store coordination. This is an architectural comparison, not a benchmark; reconsider if later runner integration shows a concrete benefit. No new dependency.

## Interface

Create Scheduler(project_root / ".state/project.sqlite3", project_root / ".state/attempts", validators=..., checkers=...). Project schema migrates v1 to v2 transactionally. All methods are trusted host services, never exported to agents.

1. publish(Artifact, bytes, expected=old_ref) registers exact input bytes and current revision using compare-and-swap. Initial project scan and native edit reconciliation belong to #13.
2. enqueue(TaskSpec, parent=None, approval_required=False) registers a task once by exact spec. Prerequisites must already exist in the same project; this prevents cycles. Parent nesting capped at two. High risk requires approval.
3. claim() atomically leases one ready task, copies granted input files into a new per-attempt directory, creates scratch parents. Independent workers claim simultaneously; SQLite serializes claims, not runner execution.
4. Runner receives Claim only. It returns a TaskResult bound to the exact spec and attempt UUID, writes outputs only to scratch paths. complete(result) checks contract, budgets, output hashes, registered payload validator and registered independent checkers. Missing/wrong check versions, blocking findings and mandatory failures cannot pass. Check callbacks must be short trusted local code; they run inside the write transaction.
5. Accepted proposals atomically publish immutable output blobs/current pointers and accepted result. Output proposals cannot overwrite current artifacts or inputs; use a fresh UUID. No authoritative native file write or Git commit yet.
6. Approval tasks pause durably after checks. approve(task_id, attempt_id, reviewer_id=..., decision=..., rationale=...) generates an approval internally against immutable candidate hashes. Host authentication is caller responsibility. Never expose approve to agents. Mandatory checks cannot be bypassed. Old/stale/cancelled attempts cannot accept.
7. recover() expires overdue running leases. Expiry or runner failure consumes an attempt; invalid proposals consume bounded repair allowance. Interrupted approval persists. A late worker cannot submit against a new attempt. Identical accepted completion is idempotent. Explicit revise of stale/blocked/failed/cancelled work starts a new generation; dependency and project identities cannot change.
8. publish of changed input invalidates consumers, producers whose output changed, dependent tasks and children. Retire invalidated output pointers still at the accepted revision; retain historical bytes, results, checks and approvals. Direct consumers of retired outputs also invalidate. Unaffected tasks stay ready. Caller revises affected tasks with current inputs. cancel revokes acceptance and invalidates children.

## Boundaries

- Budgets are per attempt, bounded by max_attempts per explicit generation; the aggregate ceiling is their product. Lease deadlines and reported token/tool usage checked; unknown bounded model usage rejected. Paid/native-account tasks blocked until real adapters implement spending reservations. Actual termination, network isolation and grant enforcement need #5/#6/#33. Read-only copies and scratch paths are not OS sandboxing. Stop workers before submission; no race-free protection against malicious concurrent writes.
- Old attempt directories remain for diagnosis; garbage collection and orphan directory reconciliation future work. SQLite stores artifact bytes for atomicity in this foundation; large document storage belongs to knowledge services.
- No raw reasoning or exception transcript persisted. Audit events contain generic transition reasons; typed checks/results retained. Free text still requires redaction. Host service/SQLite trusted, not an auth boundary.
- SCCs represented as bounded groups of ordinary DAG tasks. start_iteration(group_id, max_rounds), enqueue_round(group_id, topologically_ordered_specs), and record_round(group_id, accepted_task_ids, ordered_state) persist round reservations and history, compare hashes in stable role order (new UUIDs each round), return running/converged/blocked. Caller supplies the same semantic roles and defines each round's tasks; one pending round at a time is reserved atomically before execution. Changed inputs mark affected groups stale. Full SCC discovery and provisional electrical contracts are #18 planner work. No automatic group expansion or oscillation shortcut; hard round limit.
- Queued tasks with failed/cancelled prerequisites remain queued but never claimable. Parent nesting is not an implicit dependency. No daemon/UI yet; host worker pool drives claims.
- Native files remain authoritative. Saved changes on disk must be imported by trusted host as revisions; scheduler doesn't watch filesystem or discover unsaved edits.

Tests: pytest tests/test_scheduler.py. Fake deterministic results exercise concurrency, recovery, stale approval, mandatory gates, invalidation, repair, cancellation, depth, migrations and iteration.
