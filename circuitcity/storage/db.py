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
    ),),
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
