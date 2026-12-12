import json
import sys

import httpx
import pytest

from benchmarks import run_ollama
from circuitcity.providers.ollama import OllamaBackend

DIGEST = "a" * 64
MODEL = "test:4b"


@pytest.mark.parametrize("value,quote,expected,code", [
    (3.3, "The nominal supply voltage is 3.3 V.", "succeeded", None),
    (3.3, run_ollama.SOURCE.decode(), "succeeded", None),
    (3.3, "3.3 V", "failed", "EVIDENCE_MISMATCH"),
    (3.3, "The nominal supply voltage is 3.3 V. Fabricated.", "failed", "EVIDENCE_MISMATCH"),
    (3.3, "The standby current is 1 mA.", "failed", "EVIDENCE_MISMATCH"),
    (5.0, "The nominal supply voltage is 3.3 V.", "failed", "WRONG_VOLTAGE"),
])
def test_smoke_report(tmp_path, monkeypatch, capsys, value, quote, expected, code):
    def handle(req):
        if req.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.99.0"})
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": MODEL, "model": MODEL, "digest": DIGEST, "details": {"format": "gguf"}}]})
        if req.url.path == "/api/show":
            return httpx.Response(200, json={})
        assert req.url.path == "/api/chat"
        return httpx.Response(200, json={"model": MODEL, "done": True, "done_reason": "stop",
            "prompt_eval_count": 100, "eval_count": 20,
            "message": {"role": "assistant", "content": json.dumps({"voltage_v": value, "evidence": quote})}})

    def backend(profile, **kwargs):
        return OllamaBackend(profile, transport=httpx.MockTransport(handle), **kwargs)

    out = tmp_path / "run"
    out.mkdir()
    monkeypatch.setattr(run_ollama, "OllamaBackend", backend)
    monkeypatch.setattr(run_ollama.tempfile, "mkdtemp", lambda **kwargs: str(out))
    monkeypatch.setattr(sys, "argv", ["run_ollama.py", "--confirm-cloud-disabled", "--model", MODEL,
                                     "--digest", DIGEST, "--version", "0.99.0"])
    assert run_ollama.main() == (0 if expected == "succeeded" else 1)
    report = json.loads((out / "report.json").read_text())
    assert report["status"] == expected
    assert report["proposed_extraction"] == {"voltage_v": value, "evidence": quote}
    assert ("extraction" in report) == (expected == "succeeded")
    check = report["checks"]["checks"][0]
    assert check["status"] == ("passed" if expected == "succeeded" else "violations")
    assert [f["code"] for f in check["findings"]] == ([code] if code else [])
    assert report["events"][-1][0] == expected
    printed = capsys.readouterr().out
    assert str(out / "report.json") in printed
    if code:
        assert code in printed
