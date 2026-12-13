"""Host-owned session identity, locking and accepted-checkpoint transactions.

Pi owns the transcript format and agent loop. The private store is never mounted
into the worker; only a disposable per-attempt copy enters its sandbox.
"""
import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import tempfile
import sys
import time
from uuid import UUID, uuid4

from circuitcity.agents.checkpoint import MAX_TRANSCRIPT, PiCheckpoint, read_private, transcript_id
from circuitcity.agents.pi_runner import PiRunner
from circuitcity.agents.isolation import BwrapIsolation
from circuitcity.agents.process import AgentError
from circuitcity.contracts.base import load_record, sha256
from circuitcity.contracts.sessions import DecisionMemory, DesignHandoff, SessionScope, SessionState
from circuitcity.contracts.tasks import TaskResult
from circuitcity.workflow.scheduler import Claim, Scheduler

MAX_STATE = 4 * 1024 * 1024


class SessionError(Exception):
    pass


@dataclass(frozen=True)
class SessionTurn:
    result: TaskResult
    status: str
    generation: int
    checkpoint_committed: bool


class SessionStore:
    def __init__(self, root: Path) -> None:
        if not root.is_absolute() or root.is_symlink():
            raise SessionError("PRIVATE_SESSION_ROOT_REQUIRED")
        self.root = root.resolve()
        if any((p / ".git").exists() for p in (self.root, *self.root.parents)):
            raise SessionError("SESSION_ROOT_IN_GIT")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.root.stat()
        if not self.root.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise SessionError("PRIVATE_SESSION_ROOT_REQUIRED")

    @contextmanager
    def _lock(self, identity: UUID) -> Iterator[Path]:
        folder = self.root / str(identity)
        if not folder.is_dir() or folder.is_symlink():
            raise SessionError("SESSION_NOT_FOUND")
        info = folder.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise SessionError("PRIVATE_SESSION_ROOT_REQUIRED")
        fd = os.open(folder / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SessionError("SESSION_BUSY") from None
            yield folder
        finally:
            os.close(fd)

    @staticmethod
    def _load(folder: Path) -> SessionState:
        try:
            state = load_record(SessionState, read_private(folder / "state.json", MAX_STATE))
            if str(state.session_id) != folder.name:
                raise ValueError("Session identity mismatch")
            if state.transcript is not None:
                raw = state.transcript.encode()
                if sha256(raw) != state.transcript_sha256:
                    raise ValueError("Transcript digest mismatch")
                transcript_id(raw)
            elif state.turns:
                raise ValueError("Missing transcript")
            return state
        except (OSError, ValueError, AgentError):
            raise SessionError("SESSION_LOST_OR_CORRUPT") from None

    @staticmethod
    def _save(folder: Path, state: SessionState) -> None:
        raw = state.canonical_bytes()
        if len(raw) > MAX_STATE:
            raise SessionError("SESSION_STATE_LIMIT")
        fd, name = tempfile.mkstemp(prefix=".state-", dir=folder)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, folder / "state.json")
            dfd = os.open(folder, os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            Path(name).unlink(missing_ok=True)

    def create(self, scope: SessionScope, *, retain_days: int = 7, max_turns: int = 8) -> SessionState:
        """Explicit opt-in; no session is inferred from the current workspace."""
        return self._create(scope, retain_days=retain_days, max_turns=max_turns)

    def _create(self, scope: SessionScope, *, retain_days: int, max_turns: int,
                decisions: tuple[DecisionMemory, ...] = (),
                handoff: DesignHandoff | None = None) -> SessionState:
        if type(retain_days) is not int or not 1 <= retain_days <= 30:
            raise SessionError("SESSION_RETENTION_LIMIT")
        identity = uuid4()
        state = SessionState(session_id=identity, scope=scope, max_turns=max_turns,
                             expires_at=time.time() + retain_days * 86400,
                             decisions=decisions, handoff=handoff)
        folder = self.root / str(identity)
        folder.mkdir(mode=0o700)
        self._save(folder, state)
        return state

    def inspect(self, identity: UUID) -> SessionState:
        with self._lock(identity) as folder:
            return self._load(folder)

    @staticmethod
    def _generation(state: SessionState, expected: int) -> None:
        if state.generation != expected:
            raise SessionError("SESSION_GENERATION_STALE")

    @staticmethod
    def _available(state: SessionState) -> None:
        if state.lifecycle != "active":
            raise SessionError("SESSION_ARCHIVED")
        if state.pending_attempt is not None:
            raise SessionError("SESSION_RECOVERY_REQUIRED")
        if state.expires_at <= time.time():
            raise SessionError("SESSION_EXPIRED")

    def archive(self, identity: UUID, expected: int) -> SessionState:
        """Archive metadata and erase transcript/decisions (not a secure disk wipe)."""
        with self._lock(identity) as folder:
            state = self._load(folder)
            self._generation(state, expected)
            if state.pending_attempt is not None:
                raise SessionError("SESSION_RECOVERY_REQUIRED")
            state = state.model_copy(update={"lifecycle": "archived", "generation": expected+1,
                "turns": 0, "transcript": None, "transcript_sha256": None, "decisions": ()})
            self._save(folder, state)
            return state

    def reset(self, identity: UUID, expected: int) -> SessionState:
        """Explicitly discard opaque history; reviewed decision memory survives."""
        with self._lock(identity) as folder:
            state = self._load(folder)
            self._generation(state, expected)
            self._available(state)
            state = state.model_copy(update={"generation": expected+1, "turns": 0,
                "transcript": None, "transcript_sha256": None})
            self._save(folder, state)
            return state

    def recover(self, identity: UUID, expected: int, scheduler: Scheduler) -> SessionState:
        """After a host crash, never promote an uncommitted transcript."""
        with self._lock(identity) as folder:
            state = self._load(folder)
            self._generation(state, expected)
            if state.pending_attempt is None:
                return state
            if state.pending_deadline is None or time.time() <= state.pending_deadline:
                raise SessionError("SESSION_ATTEMPT_LEASE_ACTIVE")
            scheduler.recover()
            state = state.model_copy(update={"generation": expected+1,
                "pending_attempt": None, "pending_deadline": None})
            self._save(folder, state)
            return state

    @staticmethod
    def _decision_current(memory: DecisionMemory, scheduler: Scheduler) -> bool:
        try:
            accepted = scheduler.accepted(memory.accepted_task)
        except ValueError:
            return False
        return (accepted.result_id == memory.accepted_result and accepted.proposal is not None
                and accepted.proposal.payload == memory.accepted_artifact)

    def handoff(self, request: DesignHandoff, runner: PiRunner, claim: Claim, *,
                retain_days: int = 7, max_turns: int = 8) -> SessionState:
        """Trusted host explicitly selects reviewed records for a NEW scoped session.

        Never move opaque history or restore old permissions. Both the target claim
        and the selected evidence must still be current; no cross-project transfer.
        """
        with self._lock(request.source_session) as folder:
            state = self._load(folder)
            self._generation(state, request.source_generation)
            self._available(state)
            target = request.target_scope
            scheduler = runner.broker.scheduler
            if target.project_id != state.scope.project_id:
                raise SessionError("SESSION_HANDOFF_PROJECT_DENIED")
            try:
                scheduler.validate_claim(claim)
                claim.spec.check_profile(runner.profile)
                actual = SessionScope.for_task(claim.spec, runner.profile,
                    role=target.role, workstream=target.workstream)
            except ValueError:
                raise SessionError("SESSION_HANDOFF_CLAIM_DENIED") from None
            if actual != target or claim.spec.allow_paid or claim.spec.allow_native_account:
                raise SessionError("SESSION_HANDOFF_SCOPE_DENIED")
            by_id = {m.decision_id: m for m in state.decisions}
            current = set(claim.spec.inputs.artifacts)
            chosen = []
            for identity in request.decision_ids:
                memory = by_id.get(identity)
                if (memory is None or not memory.sources.artifacts
                        or not set(memory.sources.artifacts).issubset(current)
                        or not self._decision_current(memory, scheduler)):
                    raise SessionError("SESSION_HANDOFF_EVIDENCE_DENIED")
                chosen.append(memory)
            return self._create(target, retain_days=retain_days, max_turns=max_turns,
                                decisions=tuple(chosen), handoff=request)

    def remember(self, identity: UUID, expected: int, memory: DecisionMemory,
                 scheduler: Scheduler) -> SessionState:
        """Only trusted host-reviewed decisions tied to an accepted task may be stored."""
        with self._lock(identity) as folder:
            state = self._load(folder)
            self._generation(state, expected)
            self._available(state)
            if (memory.accepted_task != state.last_accepted_task
                    or memory.accepted_result != state.last_accepted_result
                    or state.last_inputs is None or not memory.sources.artifacts
                    or not set(memory.sources.artifacts).issubset(state.last_inputs.artifacts)):
                raise SessionError("SESSION_DECISION_EVIDENCE_DENIED")
            if not self._decision_current(memory, scheduler):
                raise SessionError("SESSION_DECISION_EVIDENCE_DENIED")
            if len(state.decisions) >= 16 or any(d.decision_id == memory.decision_id for d in state.decisions):
                raise SessionError("SESSION_DECISION_LIMIT_OR_DUPLICATE")
            state = state.model_copy(update={"generation": expected+1,
                                             "decisions": (*state.decisions, memory)})
            self._save(folder, state)
            return state

    async def run(self, identity: UUID, expected: int, runner: PiRunner, claim: Claim,
                  cancel: asyncio.Event | None = None) -> SessionTurn:
        """Serialize a whole task including scheduler acceptance and checkpoint commit.

        On an exception after the pending record, recovery is deliberately explicit.
        On an ordinary failed/cancelled result only the generation advances.
        """
        with self._lock(identity) as folder:
            state = self._load(folder)
            self._generation(state, expected)
            self._available(state)
            actual = SessionScope.for_task(claim.spec, runner.profile,
                role=state.scope.role, workstream=state.scope.workstream)
            if actual != state.scope:
                raise SessionError("SESSION_SCOPE_CHANGED")
            if state.turns >= state.max_turns or (state.transcript is not None
                    and len(state.transcript.encode()) >= MAX_TRANSCRIPT // 2):
                raise SessionError("SESSION_ROTATION_REQUIRED")
            if isinstance(runner.config.isolation, BwrapIsolation):
                roots = (*runner.config.isolation.runtime_roots, runner.config.worker_dir,
                         Path(sys.prefix), Path(__file__).resolve().parents[1],
                         Path("/usr"), Path("/bin"), Path("/lib"), Path("/lib64"))
                if any(self.root.is_relative_to(p.resolve()) or p.resolve().is_relative_to(self.root)
                       for p in roots):
                    raise SessionError("SESSION_ROOT_OVERLAPS_RUNTIME")
            try:
                runner.broker.scheduler.validate_claim(claim)
            except ValueError:
                raise SessionError("SESSION_CLAIM_STALE") from None
            # Preserve only memory that is still in the current authorized revision set.
            # Historical decisions remain available to the human in inspect(), not the model.
            current = set(claim.spec.inputs.artifacts)
            memories = tuple(m for m in state.decisions if set(m.sources.artifacts).issubset(current)
                             and self._decision_current(m, runner.broker.scheduler))
            prompt_memory = "\n".join(m.canonical_bytes().decode() for m in memories)
            checkpoint = PiCheckpoint(state.transcript.encode() if state.transcript else None)
            pending = state.model_copy(update={"pending_attempt": claim.attempt_id,
                                               "pending_deadline": claim.deadline})
            self._save(folder, pending)
            result = await runner.run(claim, cancel, checkpoint=checkpoint, reviewed_memory=prompt_memory)
            status = runner.broker.scheduler.complete(result)
            committed = status == "succeeded"
            updates: dict[str, object] = {"generation": expected+1, "pending_attempt": None,
                                         "pending_deadline": None}
            if committed:
                # The exact accepted result must be the one whose transcript we captured.
                if (checkpoint.candidate is None or
                        runner.broker.scheduler.accepted(claim.spec.task_id).result_id != result.result_id):
                    raise SessionError("SESSION_ACCEPTED_CHECKPOINT_MISSING")
                updates.update(turns=state.turns+1, transcript=checkpoint.candidate.decode(),
                    transcript_sha256=sha256(checkpoint.candidate), last_accepted_task=claim.spec.task_id,
                    last_accepted_result=result.result_id, last_inputs=claim.spec.inputs)
            updated = state.model_copy(update=updates)
            self._save(folder, updated)
            return SessionTurn(result, status, updated.generation, committed)
