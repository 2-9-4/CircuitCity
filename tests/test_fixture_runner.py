from pathlib import Path
import subprocess
import sys

from benchmarks import run_fixtures


def test_native_default_output_retained(tmp_path, monkeypatch):
    monkeypatch.setattr(run_fixtures, "verify_checksums", lambda: None)
    monkeypatch.setattr(run_fixtures.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "10.0.9\n")

    def fake_run(args, **kwargs):
        if "spike.py" in Path(args[1]).name:
            out = Path(args[3])
            out.mkdir()
            (out / "report.json").write_text("{}")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    def fake_smoke(path, version):
        assert version == "10.0.9"
        path.mkdir()
        (path / "report.json").write_text("{}")

    monkeypatch.setattr(run_fixtures, "smoke_workspace", fake_smoke)
    monkeypatch.setattr(sys, "argv", ["run_fixtures.py", "--native"])
    assert run_fixtures.main() == 0
    assert (tmp_path / "run/fixture/report.json").is_file()
    assert (tmp_path / "run/workspace-smoke/report.json").is_file()


def test_reject_version_suffix(monkeypatch):
    monkeypatch.setattr(run_fixtures, "verify_checksums", lambda: None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: None)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "10.0.9-other\n")
    monkeypatch.setattr(sys, "argv", ["run_fixtures.py", "--native"])
    assert run_fixtures.main() == 1
