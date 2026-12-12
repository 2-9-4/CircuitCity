# Typed contracts (issue #3)

Version 1 of the deterministic service/runner boundary. Modules under circuitcity/contracts:

| Module | Responsibility |
| --- | --- |
| base | Frozen records, strict wire decoding, SHA-256, relative POSIX paths |
| artifacts | Stable artifact UUID + exact bytes SHA-256, metadata, revision sets, native object identity, evidence references |
| quantities | SI-normalized decimal quantities and explicit unknowns |
| profiles | Separate runner, backend, model identity, auth, billing, network, measured/unknown capability declarations |
| tasks | Task spec, scoped grant, bounded budget/retry, findings, proposed result, usage and public attempt provenance |
| approval | Independent check results, hash-bound human approval |

## Boundary rules

- Construct trusted records via the Pydantic constructor; deserialize untrusted/persisted JSON using load_record(Model, raw), which requires explicit top-level schema_version=1, rejects future/legacy versions, duplicate keys, extra fields, and strict type mismatches. Future migrations must be explicit, per record type and tested. There is no older deployed contract to migrate. This is a separate version namespace from the workspace manifest/SQLite schema.
- Models are frozen and nested collections are tuples; use validated reconstruction rather than model_copy(update=...), model_construct or unchecked mutation. Canonical bytes are sorted-key compact UTF-8 JSON with finite values only; SHA-256 covers the record including its version. This is a Python v1 serialization convention, not RFC 8785. Decimal numbers serialize as strings. Timestamps require timezone information. No arbitrary mutable dictionary payloads in the core contracts.
- ArtifactRef identifies bytes (not a filename, Git commit or object geometry). ArtifactSet rejects duplicate identities; fingerprint is independent of order. Recompute hashes from actual saved files before using cached results or approvals. A native object is identified by definition UUID and hierarchical instance path, not reference designator. No CAD schema replacement.
- Evidence links to an exact artifact revision and location, optionally page (1-based), excerpt, revision and source URL. A reference alone is not proof of manufacturer authority, applicability or a verified fact. Evidence acquisition and verification belong to #9/#10.
- Quantities carry SI unit, min/typ/max/nominal/measured qualifier, source unit and operating conditions. None requires a reason and is not zero. No implicit conversion or dimensional arithmetic; #12 extends the vocabulary and implements checks.
- TaskSpec defines a stable task ID, project, operation/version, input revisions, dependencies, required capabilities, preferred tier/profile, risk, budget, retry and independent acceptance checks. ToolGrant enumerates exact read and scratch write files, not globs; scratch paths begin scratch/. Grants are scoped to the task, not a filesystem sandbox. The tool registry and runner must enforce tool identity, path containment/symlink rejection, deadlines, revocation and network policy.
- T0 is deterministic, never a model. Engine != backend != model. Codex and Claude Code may use local Ollama; native accounts are distinct. Local Ollama requires loopback-only; native or metered services require restricted network. Metered or unknown billing is opt-in with a positive cap, native-account auth separately opt-in. Capability None is unknown and fails a required capability check. Profile declarations do not establish real qualification; #7 does that. All costs are integer USD microdollars, elapsed time milliseconds, context/token limits counts, wall time seconds. Null usage is unknown, not free. Runtime enforcement is required before an expense occurs, not just after a result.
- TaskResult is proposed/blocked/failed/cancelled. It can never declare scheduler success. Structured JSON or native patch is referenced as a hashed payload artifact with an operation-specific schema/version. The operation registry must validate the actual bytes; the base envelope cannot validate arbitrary future payload schemas. validate_for checks exact task digest, profile policy, grant, known usage and elapsed time, but never commits files or waives checks. Unknown telemetry is retained; scheduler must handle it conservatively. No hidden reasoning, raw provider transcripts or credential fields; summaries and artifact references are public/redacted only. Free text is not a secret scanner: runners must sanitize outputs before persistence.
- CheckResult distinguishes passed/violations/execution_failed/not_run. Approval binds project/task ID, task/result digests, exact artifact revision set and independent check records. applies_to only checks binding, not authorization or a successful approval decision. Changing a task, result, artifact bytes or check record invalidates binding. Scheduler #4 must verify required check identities/versions, status, exact inputs, reviewer identity and decision, and reject missing/stale evidence. Approval does not override mandatory gates.
- TaskStatus is the scheduler state vocabulary. Transitions, DAG cycles, SQL persistence, crash recovery, approval/waiver policy, credential handling and actual execution are deliberately not implemented here.

## Example

```python
from circuitcity.contracts.base import load_record
from circuitcity.contracts.tasks import TaskSpec, TaskResult

spec = load_record(TaskSpec, task_json)
result = load_record(TaskResult, result_json)
result.validate_for(spec)
# Next: validate proposal bytes, run independent checks, enforce gates.
```

All record classes expose model_json_schema() for consumers. Test with pytest tests/test_contracts.py and mypy. No model or KiCad installation is needed for this contract layer.
