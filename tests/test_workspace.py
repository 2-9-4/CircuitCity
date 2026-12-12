import json
from pathlib import Path
import sqlite3
import subprocess

import pytest

from circuitcity.cli import main
from circuitcity.storage.db import migrate
from circuitcity.storage.workspace import init_workspace, load_manifest


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def test_init_snapshot_and_separation(tmp_path):
    root, cache = tmp_path / "board", tmp_path / "cache"
    assert main(["init", str(root), "--knowledge-root", str(cache)]) == 0
    manifest = load_manifest(root)
    assert manifest.schema_version == 1
    assert manifest.native_project == Path("native/board.kicad_pro")
    assert (root / manifest.native_project).is_file()
    assert (root / "native/board.kicad_sch").is_file()
    assert (root / "native/board.kicad_pcb").is_file()
    assert (root / ".state/project.sqlite3").is_file()
    assert (cache / "knowledge.sqlite3").is_file()
    first = git(root, "rev-parse", "HEAD")
    (root / ".env").write_text("SECRET=private")
    (root / "native/token.txt").write_text("private")
    (root / "native/board.kicad_prl").write_text("private")
    assert main(["snapshot", str(root), "-m", "no changes"]) == 0
    assert git(root, "rev-parse", "HEAD") == first
    sch = root / "native/board.kicad_sch"
    sch.write_text(sch.read_text() + "\n")
    assert main(["snapshot", str(root), "-m", "saved edit"]) == 0
    assert git(root, "rev-parse", "HEAD") != first
    assert set(git(root, "ls-files").splitlines()) == {
        ".gitignore", "circuitcity.json", "native/board.kicad_pro",
        "native/board.kicad_sch", "native/board.kicad_pcb",
    }
    assert main(["info", str(root)]) == 0
    assert main(["init", str(root), "--knowledge-root", str(cache)]) == 1
    assert load_manifest(root) == manifest


def test_shared_cache_and_invalid_paths(tmp_path):
    cache = tmp_path / "cache"
    one = init_workspace(tmp_path / "one", knowledge_root=cache)
    two = init_workspace(tmp_path / "two", knowledge_root=cache)
    assert one.project_id != two.project_id
    with pytest.raises(ValueError):
        init_workspace(tmp_path / "bad", knowledge_root=tmp_path / "bad/cache")
    with pytest.raises(ValueError):
        init_workspace(tmp_path / "bad", name="../escape", knowledge_root=cache)
    assert not (tmp_path / "bad").exists()


def test_snapshot_guards(tmp_path):
    root = tmp_path / "board"
    init_workspace(root, knowledge_root=tmp_path / "cache")
    lock = root / "native/~board.kicad_sch.lck"
    lock.touch()
    assert main(["snapshot", str(root), "-m", "locked"]) == 1
    lock.unlink()
    (root / "native/link.kicad_sch").symlink_to(root / "native/board.kicad_sch")
    assert main(["snapshot", str(root), "-m", "symlink"]) == 1
    (root / "native/link.kicad_sch").unlink()
    (root / "secret.txt").write_text("private")
    git(root, "add", "secret.txt")
    assert main(["snapshot", str(root), "-m", "staged"]) == 1
    assert git(root, "diff", "--cached", "--name-only") == "secret.txt"


def test_manifest_rejects_future_version(tmp_path):
    root = tmp_path / "board"
    init_workspace(root, knowledge_root=tmp_path / "cache")
    path = root / "circuitcity.json"
    value = json.loads(path.read_text())
    value["schema_version"] = 2
    path.write_text(json.dumps(value))
    assert main(["info", str(root)]) == 1


def test_migrations_idempotent_and_reject_other_store(tmp_path):
    db = tmp_path / "db.sqlite3"
    assert migrate(db, "project") == migrate(db, "project") == 3
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        conn.execute("INSERT INTO project_meta VALUES ('test', 'kept')")
    assert migrate(db, "project") == 3
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT value FROM project_meta").fetchone()[0] == "kept"
        conn.execute("PRAGMA user_version=99")
    with pytest.raises(ValueError, match="Unsupported"):
        migrate(db, "project")
    with pytest.raises(ValueError, match="Not a CircuitCity"):
        migrate(db, "knowledge")
    foreign = tmp_path / "foreign.sqlite3"
    with sqlite3.connect(foreign) as conn:
        conn.execute("CREATE TABLE unrelated (x)")
    with pytest.raises(ValueError, match="Not a CircuitCity"):
        migrate(foreign, "project")
