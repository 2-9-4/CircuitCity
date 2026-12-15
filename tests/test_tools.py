from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

import pytest

from circuitcity.contracts.approval import CheckResult
from circuitcity.contracts.artifacts import Artifact, ArtifactRef, ArtifactSet
from circuitcity.contracts.base import sha256
from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.contracts.tasks import (
    Budget, CheckSpec, Proposal, Provenance, TaskResult, TaskSpec, ToolGrant, Usage,
)
from circuitcity.storage.db import APPLICATION_IDS, MIGRATIONS, migrate
from circuitcity.tools.fixtures import (
    Catalog, Part, Patch, PatchRequest, QueryRequest, ReadRequest, ReadResult,
    SubmitRequest, fixture_registry, read, validate_patch,
)
from circuitcity.tools.mcp import host_bridge
from circuitcity.tools.registry import Broker, ToolError
from circuitcity.workflow.scheduler import Scheduler

NAMES = ("read_artifact_v1", "query_catalog_v1", "propose_patch_v1", "submit_result_v1")


def dump(record):
    return record.model_dump(mode="json")


def artifact(data, path):
    return Artifact(ref=ArtifactRef(artifact_id=uuid4(), sha256=sha256(data)),
                    kind="other", media_type="text/plain", size_bytes=len(data), path=path)


def checker(spec, result, data, candidate):
    patch = Patch.model_validate_json(data[result.proposal.payload.artifact_id])
    ok = patch.replacement_text == "updated"
    return CheckResult(check_id="fixture", implementation_version="1", inputs=candidate,
                       status="passed" if ok else "execution_failed",
                       detail=None if ok else "wrong fixture replacement")


class Harness:
    def __init__(self, root, *, budget=8, tools=NAMES, seconds=60, network="offline"):
        self.root = root
        self.clock = time.time()
        self.scheduler = Scheduler(root / "db.sqlite3", root / "work",
                                   validators={("fixture_patch", 1): validate_patch},
                                   checkers={("fixture", "1"): checker},
                                   clock=lambda: self.clock)
        self.source_data = b"original"
        self.source = artifact(self.source_data, "native/source.txt")
        self.catalog_data = Catalog(parts=(Part(mpn="R1", description="resistor"),
                                          Part(mpn="C1", description="capacitor"))).canonical_bytes()
        self.catalog = artifact(self.catalog_data, "native/catalog.json")
        self.scheduler.publish(self.source, self.source_data)
        self.scheduler.publish(self.catalog, self.catalog_data)
        id = uuid4()
        self.spec = TaskSpec(task_id=id, project_id=uuid4(), stage="fixture", operation="fixture",
            operation_version="1", inputs=ArtifactSet(artifacts=(self.source.ref, self.catalog.ref)),
            grant=ToolGrant(task_id=id, tools=tools, read_files=(self.source.path, self.catalog.path),
                            scratch_write_files=("scratch/patch.json",), network=network),
            risk="low", preferred_tier="T0", budget=Budget(wall_seconds=seconds, tool_calls=budget),
            checks=(CheckSpec(check_id="fixture", implementation_version="1"),),
            payload_schema="fixture_patch", payload_schema_version=1)
        self.scheduler.enqueue(self.spec)
        self.claim = self.scheduler.claim()
        self.registry = fixture_registry()
        self.broker = Broker(self.scheduler, self.registry)
        self.token = self.broker.open(self.claim.attempt_id)
        self.read = ReadRequest(path=self.source.path, ref=self.source.ref)
        self.patch = PatchRequest(path="scratch/patch.json",
                                  patch=Patch(target=self.read, replacement_text="updated"))

    def call(self, name, record):
        args = dump(record) if hasattr(record, "model_dump") else record
        return self.broker.call(self.token, name, args)

    def stage(self):
        reply = self.call("propose_patch_v1", self.patch)
        assert reply["ok"], reply
        return Artifact.model_validate(reply["result"]["artifact"])

    def submit(self, a):
        proposal = Proposal(payload=a.ref, schema_name="fixture_patch", payload_schema_version=1,
                            format="native_patch")
        reply = self.call("submit_result_v1", SubmitRequest(proposal=proposal))
        assert reply["ok"], reply
        return proposal

    def result(self, *, omit_calls=False, artifact_override=None):
        proposal, artifacts = self.broker.submission(self.claim.attempt_id)
        calls = self.broker.provenance(self.claim.attempt_id)
        profile = ExecutionProfile(profile_id=uuid4(), engine="deterministic", engine_version="1",
                                   backend="none", auth="none", billing="none", network="offline", tier="T0")
        now = datetime.fromtimestamp(self.clock, timezone.utc)
        return TaskResult(result_id=uuid4(), task_id=self.spec.task_id, task_digest=self.spec.digest(),
            provenance=Provenance(profile=profile, attempt_id=self.claim.attempt_id,
                started_at=now, finished_at=now, tool_calls=() if omit_calls else calls,
                usage=Usage(tool_calls=0 if omit_calls else len(calls), cost_usd_micros=0)),
            status="proposed", summary="fixture proposal", proposal=proposal,
            artifacts=artifact_override if artifact_override is not None else artifacts)


def test_python_tools_and_scheduler(tmp_path):
    h = Harness(tmp_path)
    assert {x["name"] for x in h.broker.list(h.token)} == set(NAMES)
    a = h.call("read_artifact_v1", h.read)
    assert a["result"]["text"] == "original"
    assert a["result"]["evidence"]["source"] == dump(h.source.ref)
    query = QueryRequest(path=h.catalog.path, ref=h.catalog.ref, query="RESISTOR")
    assert h.call("query_catalog_v1", query)["result"]["hits"][0]["part"]["mpn"] == "R1"
    staged = h.stage()
    assert h.scheduler.status(h.spec.task_id) == "running"
    assert (h.claim.directory / h.source.path).read_bytes() == h.source_data
    with pytest.raises(ValueError):
        h.scheduler.read_artifact(staged.ref)
    h.submit(staged)
    assert h.broker.list(h.token) == []
    assert h.call("read_artifact_v1", h.read)["error"] == "SUBMISSION_SEALED"
    calls = h.broker.provenance(h.claim.attempt_id)
    assert len(calls) == 4
    h.broker.revoke(h.claim.attempt_id)
    assert h.scheduler.complete(h.result()) == "succeeded"
    assert Patch.model_validate_json(h.scheduler.read_artifact(staged.ref)).replacement_text == "updated"
    assert h.scheduler.read_artifact(h.source.ref) == h.source_data
    ledger = h.broker.audit(h.claim.attempt_id)
    assert len(ledger) == 5
    assert all(row["request_digest"] and row["response_digest"] for row in ledger[:4])
    assert h.token.encode() not in (h.root / "db.sqlite3").read_bytes()


def test_actual_stdio_child_parity(tmp_path):
    h = Harness(tmp_path, tools=("read_artifact_v1", "query_catalog_v1"))
    expected = h.call("read_artifact_v1", h.read)["result"]
    with host_bridge(h.broker) as path:
        assert path.stat().st_mode & 0o777 == 0o600
        env = dict(os.environ, CIRCUITCITY_MCP_SOCKET=str(path), CIRCUITCITY_MCP_TOKEN=h.token)
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
                "clientInfo": {"name": "fixture", "version": "1"}, "capabilities": {}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params":
                {"name": "read_artifact_v1", "arguments": dump(h.read)}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params":
                {"name": "propose_patch_v1", "arguments": dump(h.patch)}},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/list"},
        ]
        proc = subprocess.run([sys.executable, "-m", "circuitcity.tools.mcp"],
                              input="".join(json.dumps(x) + "\n" for x in messages),
                              text=True, capture_output=True, env=env, timeout=10, check=True)
        rows = [json.loads(line) for line in proc.stdout.splitlines()]
        assert len(rows) == 5
        assert rows[0]["result"]["protocolVersion"] == "2025-11-25"
        assert {x["name"] for x in rows[1]["result"]["tools"]} == {"read_artifact_v1", "query_catalog_v1"}
        assert rows[2]["result"]["structuredContent"] == expected
        assert json.loads(rows[2]["result"]["content"][0]["text"]) == expected
        assert rows[3]["result"]["isError"] is True
        assert json.loads(rows[3]["result"]["content"][0]["text"]) == {"error": "TOOL_DENIED"}
        assert rows[4]["error"]["code"] == -32601
        assert h.token not in proc.stdout + proc.stderr
    assert len(h.broker.provenance(h.claim.attempt_id)) == 3


@pytest.mark.parametrize("path", ["../secret", "/etc/passwd", "native/../source.txt", "scratch//patch.json",
                                  "native/source.txt", "scratch/other.json"])
def test_no_authoritative_or_ungranted_write(tmp_path, path):
    h = Harness(tmp_path)
    args = dump(h.patch)
    args["path"] = path
    assert h.call("propose_patch_v1", args)["ok"] is False
    assert (h.claim.directory / h.source.path).read_bytes() == h.source_data
    assert not (h.claim.directory / "scratch/patch.json").exists()


def test_wrong_revision_path_and_swapped_working_copy(tmp_path):
    h = Harness(tmp_path)
    args = dump(h.read)
    args["ref"] = dump(h.catalog.ref)
    assert h.call("read_artifact_v1", args)["error"] == "READ_DENIED"
    args = dump(h.read)
    args["extra"] = True
    assert h.call("read_artifact_v1", args)["error"] == "INVALID_TOOL_INPUT_OR_FAILURE"
    path = h.claim.directory / h.source.path
    path.chmod(0o600)
    path.write_text("tampered")
    assert h.call("read_artifact_v1", h.read)["result"]["text"] == "original"


def test_symlink_scratch_directory_and_file(tmp_path):
    h = Harness(tmp_path)
    scratch = h.claim.directory / "scratch"
    target = tmp_path / "authoritative"
    target.mkdir()
    (target / "patch.json").write_text("untouched")
    scratch.rmdir()
    scratch.symlink_to(target, target_is_directory=True)
    assert not h.call("propose_patch_v1", h.patch)["ok"]
    assert (target / "patch.json").read_text() == "untouched"
    scratch.unlink()
    scratch.mkdir()
    (scratch / "patch.json").symlink_to(target / "patch.json")
    assert not h.call("propose_patch_v1", h.patch)["ok"]
    assert (target / "patch.json").read_text() == "untouched"


def test_budget_concurrent_restart_and_revocation(tmp_path):
    h = Harness(tmp_path, budget=2, tools=("read_artifact_v1",))
    with ThreadPoolExecutor(max_workers=6) as pool:
        replies = list(pool.map(lambda _: h.call("read_artifact_v1", h.read), range(6)))
    assert sum(r["ok"] for r in replies) == 2
    assert sum(r.get("error") == "CALL_LIMIT" for r in replies) == 4
    restarted = Broker(h.scheduler, fixture_registry())
    assert restarted.call(h.token, "read_artifact_v1", dump(h.read))["error"] == "CALL_LIMIT"
    with pytest.raises(ToolError, match="SESSION_ALREADY_EXISTS"):
        restarted.open(h.claim.attempt_id)
    assert len(restarted.provenance(h.claim.attempt_id)) == 2
    assert len(restarted.audit(h.claim.attempt_id)) == 3
    restarted.revoke(h.claim.attempt_id)
    with pytest.raises(ToolError, match="STALE_SESSION"):
        h.call("read_artifact_v1", h.read)


@pytest.mark.parametrize("cause", ["cancel", "expiry", "edit", "unknown_token"])
def test_stale_session(tmp_path, cause):
    h = Harness(tmp_path)
    token = h.token
    if cause == "cancel":
        h.scheduler.cancel(h.spec.task_id)
    elif cause == "expiry":
        h.clock += 61
    elif cause == "edit":
        data = b"human edit"
        new = Artifact(ref=ArtifactRef(artifact_id=h.source.ref.artifact_id, sha256=sha256(data)),
                       kind="other", media_type="text/plain", size_bytes=len(data), path=h.source.path)
        h.scheduler.publish(new, data, expected=h.source.ref)
    else:
        token = "not-the-token"
    with pytest.raises(ToolError, match="STALE_SESSION"):
        h.broker.call(token, "read_artifact_v1", dump(h.read))
    with pytest.raises(ToolError, match="STALE_SESSION"):
        h.broker.list(token)


def test_network_tool_denied_even_with_restricted_grant(tmp_path):
    h = Harness(tmp_path, tools=("fetch_external_v1",), network="restricted")
    h.registry.register("fetch_external_v1", "fixture network", ReadRequest, ReadResult, read, network=True)
    assert h.broker.list(h.token) == []
    assert h.call("fetch_external_v1", h.read)["error"] == "NETWORK_DENIED"
    with pytest.raises(ValueError):
        h.registry.register("commit_board_v1", "not allowed", ReadRequest, ReadResult, read)


def test_submission_tamper_and_wrong_schema(tmp_path):
    h = Harness(tmp_path)
    a = h.stage()
    p = Proposal(payload=a.ref, schema_name="wrong", payload_schema_version=1, format="native_patch")
    assert h.call("submit_result_v1", SubmitRequest(proposal=p))["error"] == "SCHEMA_MISMATCH"
    p = Proposal(payload=a.ref, schema_name="fixture_patch", payload_schema_version=1, format="native_patch")
    (h.claim.directory / a.path).write_bytes(b"changed")
    assert h.call("submit_result_v1", SubmitRequest(proposal=p))["error"] == "OUTPUT_CHANGED"
    assert h.broker.submission(h.claim.attempt_id) is None


def test_scheduler_rejects_forged_provenance_and_tampered_output(tmp_path):
    h = Harness(tmp_path / "one")
    a = h.stage()
    h.submit(a)
    assert h.scheduler.complete(h.result(omit_calls=True)) == "failed"
    with pytest.raises(ValueError):
        h.scheduler.read_artifact(a.ref)
    h = Harness(tmp_path / "two")
    a = h.stage()
    h.submit(a)
    (h.claim.directory / a.path).write_text("tampered after seal")
    assert h.scheduler.complete(h.result()) == "failed"


def test_migration_v2_preserves_state(tmp_path):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as c:
        c.execute(f"PRAGMA application_id={APPLICATION_IDS['project']}")
        for migration in MIGRATIONS["project"][:2]:
            for sql in migration:
                c.execute(sql)
        c.execute("PRAGMA user_version=2")
        c.execute("INSERT INTO project_meta VALUES('existing','kept')")
    assert migrate(path, "project") == 4
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT value FROM project_meta WHERE key='existing'").fetchone()[0] == "kept"
        assert c.execute("SELECT count(*) FROM tool_sessions").fetchone()[0] == 0

def test_external_stdio_proposal_end_to_end(tmp_path):
    h = Harness(tmp_path)
    with host_bridge(h.broker) as path:
        env = dict(os.environ, CIRCUITCITY_MCP_SOCKET=str(path), CIRCUITCITY_MCP_TOKEN=h.token)
        proc = subprocess.Popen([sys.executable, "-m", "circuitcity.tools.mcp"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)
        def request(method, params=None, id=None):
            message = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                message["params"] = params
            if id is not None:
                message["id"] = id
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
            if id is not None:
                import select
                assert select.select([proc.stdout], [], [], 10)[0], "MCP response timed out"
                response = json.loads(proc.stdout.readline())
                assert response["id"] == id
                return response["result"]
        def call(id, name, args):
            reply = request("tools/call", {"name": name, "arguments": dump(args)}, id)
            assert not reply["isError"], reply
            return reply["structuredContent"]
        try:
            request("initialize", {"protocolVersion": "2025-06-18",
                    "clientInfo": {"name": "fixture", "version": "1"}, "capabilities": {}}, 1)
            request("notifications/initialized")
            assert call(2, "read_artifact_v1", h.read)["text"] == "original"
            query = QueryRequest(path=h.catalog.path, ref=h.catalog.ref, query="capacitor")
            assert call(3, "query_catalog_v1", query)["hits"][0]["part"]["mpn"] == "C1"
            a = Artifact.model_validate(call(4, "propose_patch_v1", h.patch)["artifact"])
            proposal = Proposal(payload=a.ref, schema_name="fixture_patch", payload_schema_version=1,
                                format="native_patch")
            assert call(5, "submit_result_v1", SubmitRequest(proposal=proposal))["proposal"] == dump(proposal)
        finally:
            proc.stdin.close()
            try:
                assert proc.wait(timeout=5) == 0
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
                proc.stderr.close()
    assert h.scheduler.status(h.spec.task_id) == "running"
    h.broker.revoke(h.claim.attempt_id)
    assert h.scheduler.complete(h.result()) == "succeeded"
    assert h.scheduler.read_artifact(a.ref) == h.patch.patch.canonical_bytes()
