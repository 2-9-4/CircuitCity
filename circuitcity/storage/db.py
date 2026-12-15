"""Transactional, independently versioned SQLite stores."""
from contextlib import closing
from pathlib import Path
import sqlite3
from typing import Literal

Store = Literal["project", "knowledge"]
APPLICATION_IDS: dict[Store, int] = {"project": 0x43435052, "knowledge": 0x43434B4E}
MIGRATIONS: dict[Store, tuple[tuple[str, ...], ...]] = {
    "project": ((
        "CREATE TABLE project_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    ), (
        """CREATE TABLE workflow_tasks (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL, spec BLOB NOT NULL,
            generation INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL,
            parent_id TEXT REFERENCES workflow_tasks(id), depth INTEGER NOT NULL,
            approval_required INTEGER NOT NULL, attempt_count INTEGER NOT NULL DEFAULT 0,
            repair_count INTEGER NOT NULL DEFAULT 0, active_attempt TEXT,
            accepted_result BLOB, accepted_artifacts BLOB,
            UNIQUE(id, generation)
        )""",
        """CREATE TABLE workflow_dependencies (
            task_id TEXT NOT NULL REFERENCES workflow_tasks(id),
            prerequisite_id TEXT NOT NULL REFERENCES workflow_tasks(id),
            PRIMARY KEY(task_id, prerequisite_id)
        )""",
        """CREATE TABLE workflow_attempts (
            id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES workflow_tasks(id),
            generation INTEGER NOT NULL, ordinal INTEGER NOT NULL, spec BLOB NOT NULL,
            started REAL NOT NULL, deadline REAL NOT NULL, status TEXT NOT NULL,
            result BLOB, checks BLOB, candidate BLOB, approval BLOB,
            UNIQUE(task_id, generation, ordinal)
        )""",
        """CREATE TABLE workflow_artifacts (
            id TEXT NOT NULL, digest TEXT NOT NULL, record BLOB NOT NULL, data BLOB NOT NULL,
            PRIMARY KEY(id, digest)
        )""",
        """CREATE TABLE workflow_current (
            id TEXT PRIMARY KEY, digest TEXT NOT NULL,
            FOREIGN KEY(id, digest) REFERENCES workflow_artifacts(id, digest)
        )""",
        """CREATE TABLE workflow_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
            generation INTEGER NOT NULL, time REAL NOT NULL,
            status TEXT NOT NULL, detail TEXT NOT NULL
        )""",
        """CREATE TABLE workflow_iterations (
            id TEXT PRIMARY KEY, max_rounds INTEGER NOT NULL, rounds INTEGER NOT NULL DEFAULT 0,
            fingerprint TEXT, status TEXT NOT NULL
        )""",
        """CREATE TABLE workflow_rounds (
            group_id TEXT NOT NULL REFERENCES workflow_iterations(id), ordinal INTEGER NOT NULL,
            tasks BLOB NOT NULL, fingerprint TEXT,
            PRIMARY KEY(group_id, ordinal)
        )""",
        """CREATE TABLE workflow_round_tasks (
            task_id TEXT PRIMARY KEY REFERENCES workflow_tasks(id),
            group_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
            FOREIGN KEY(group_id,ordinal) REFERENCES workflow_rounds(group_id,ordinal)
        )""",
        "CREATE INDEX workflow_dependents ON workflow_dependencies(prerequisite_id)",
        "CREATE INDEX workflow_task_status ON workflow_tasks(status)",
    ), (
        """CREATE TABLE tool_sessions (
            attempt_id TEXT PRIMARY KEY REFERENCES workflow_attempts(id),
            token_hash TEXT NOT NULL UNIQUE, revoked INTEGER NOT NULL DEFAULT 0,
            submission BLOB
        )""",
        """CREATE TABLE tool_audit (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id TEXT NOT NULL REFERENCES tool_sessions(attempt_id),
            call_id TEXT NOT NULL UNIQUE, tool TEXT NOT NULL, status TEXT NOT NULL,
            code TEXT, charged INTEGER NOT NULL, elapsed_ms INTEGER NOT NULL,
            request_digest TEXT, response_digest TEXT
        )""",
        """CREATE TABLE tool_outputs (
            attempt_id TEXT NOT NULL REFERENCES tool_sessions(attempt_id),
            artifact_id TEXT NOT NULL, path TEXT NOT NULL, record BLOB NOT NULL,
            PRIMARY KEY(attempt_id, artifact_id), UNIQUE(attempt_id,path)
        )""",
        "CREATE INDEX tool_audit_attempt ON tool_audit(attempt_id,seq)",
    ), (
        """CREATE TABLE routing_plans (
            task_id TEXT PRIMARY KEY REFERENCES workflow_tasks(id),
            plan BLOB NOT NULL, position INTEGER NOT NULL DEFAULT 0, cache_key TEXT NOT NULL
        )""",
        "CREATE INDEX routing_cache_key ON routing_plans(cache_key)",
    )),
    "knowledge": ((
        "CREATE TABLE knowledge_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    ),),
}


def migrate(path: Path, store: Store) -> int:
    """Create or upgrade a store; never downgrade or adopt an unrelated database."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10, isolation_level=None)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            app_id = int(conn.execute("PRAGMA application_id").fetchone()[0])
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            migrations = MIGRATIONS[store]
            if app_id != APPLICATION_IDS[store]:
                tables = conn.execute(
                    "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if app_id != 0 or version != 0 or tables:
                    raise ValueError(f"Not a CircuitCity {store} database: {path}")
                conn.execute(f"PRAGMA application_id={APPLICATION_IDS[store]}")
            if version > len(migrations):
                raise ValueError(f"Unsupported {store} database version: {version}")
            for i in range(version, len(migrations)):
                for statement in migrations[i]:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version={i + 1}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("PRAGMA journal_mode=WAL")
        return len(migrations)
