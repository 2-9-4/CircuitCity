import json
import time

import pytest

from benchmarks.codex_document_proxy import connect_target, read_auth
from circuitcity.agents.process import AgentError


def test_connect_allowlist():
    assert connect_target(b"CONNECT chatgpt.com:443 HTTP/1.1\r\n")=="chatgpt.com"
    assert connect_target(b"CONNECT auth.openai.com:443 HTTP/1.1\r\n")=="auth.openai.com"
    for request in [b"CONNECT evil.com:443 HTTP/1.1",b"CONNECT chatgpt.com:80 HTTP/1.1",
                    b"CONNECT chatgpt.com.evil.com:443 HTTP/1.1",b"GET https://chatgpt.com/ HTTP/1.1",
                    b"CONNECT 127.0.0.1:443 HTTP/1.1"]:
        with pytest.raises(AgentError,match="REMOTE_CONNECT_DENIED"):
            connect_target(request)


def test_private_filtered_auth(tmp_path):
    path=tmp_path/"auth.json"
    entry={"type":"oauth","access":"fixture","expires":int((time.time()+3600)*1000)}
    path.write_text(json.dumps({"openai-codex":entry,"other":{"key":"never copy"}}))
    path.chmod(0o600)
    assert read_auth(path)=={"openai-codex":entry}
    path.chmod(0o644)
    with pytest.raises(AgentError,match="PRIVATE_PI_CODEX_OAUTH_REQUIRED"):
        read_auth(path)
    path.chmod(0o600)
    path.write_text(json.dumps({"openai-codex":{**entry,"expires":0}}))
    with pytest.raises(AgentError,match="CODEX_OAUTH_EXPIRING"):
        read_auth(path)
