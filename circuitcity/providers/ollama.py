"""Native Ollama chat over an explicitly configured local-only daemon."""
import json
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.contracts.tasks import Usage
from circuitcity.providers.base import BackendError, ChatRequest, ChatResponse

MODEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)?:[A-Za-z0-9_][A-Za-z0-9_.-]*")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_RESPONSE = 8 * 1024 * 1024


def local_origin(value: str) -> str:
    """Only literal loopback or localhost (normalized, no DNS lookup)."""
    try:
        u = urlsplit(value)
        if (u.scheme != "http" or u.hostname not in ("127.0.0.1", "::1", "localhost")
                or u.username is not None or u.password is not None
                or u.path not in ("", "/") or u.query or u.fragment
                or u.port is None or u.port == 0
                or any(ch.isspace() for ch in value)):
            raise ValueError
        host = "[::1]" if u.hostname == "::1" else "127.0.0.1"
        return f"http://{host}:{u.port}"
    except ValueError:
        raise ValueError("Ollama endpoint must be an explicit HTTP loopback origin") from None


def local_model(name: str) -> bool:
    # An explicit local tag is required. Reject cloud naming conventions and remote hosts.
    return bool(MODEL.fullmatch(name) and "cloud" not in name.lower()
                and not any(part in (".", "..") for part in name.split("/")))


def _remote(record: dict[str, Any]) -> bool:
    for key, value in record.items():
        if key.lower() in ("remote_model", "remote_host", "remote_url", "cloud") and value:
            return True
        if isinstance(value, dict) and _remote(value):
            return True
    return False


def _count(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise BackendError("INVALID_USAGE")
    return value


class OllamaBackend:
    def __init__(self, profile: ExecutionProfile, *, endpoint: str = "http://127.0.0.1:11434",
                 cloud_disabled: bool = False,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._profile = profile
        self.origin = local_origin(endpoint)
        if not cloud_disabled:
            raise ValueError("Confirm the daemon has OLLAMA_NO_CLOUD=1 or equivalent configuration")
        if (profile.engine != "direct" or profile.backend != "ollama_local"
                or profile.model is None or not local_model(profile.model)
                or profile.model_revision is None or not DIGEST.fullmatch(profile.model_revision)
                or profile.backend_version is None):
            raise ValueError("Direct local profile needs explicit local tag, full digest and daemon version")
        # Transport injection is only a trusted-host testing seam.
        self.transport = transport

    @property
    def profile(self) -> ExecutionProfile:
        return self._profile

    async def _request(self, client: httpx.AsyncClient, method: str, path: str,
                       body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            async with client.stream(method, self.origin + path, json=body) as response:
                if response.status_code != 200:
                    # Only fixed internal endpoint names and numeric status; no response body.
                    endpoint = path.rsplit("/", 1)[-1].upper()
                    raise BackendError(f"OLLAMA_HTTP_ERROR_{endpoint}_{response.status_code}")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE:
                        raise BackendError("RESPONSE_TOO_LARGE")
                parsed = json.loads(data)
        except httpx.HTTPError:
            raise BackendError("OLLAMA_UNAVAILABLE") from None
        except (ValueError, UnicodeError):
            raise BackendError("INVALID_PROVIDER_JSON") from None
        if not isinstance(parsed, dict) or parsed.get("error"):
            raise BackendError("INVALID_PROVIDER_RESPONSE")
        return parsed

    async def _verify_model(self, client: httpx.AsyncClient) -> None:
        tags = await self._request(client, "GET", "/api/tags")
        models = tags.get("models")
        if not isinstance(models, list):
            raise BackendError("INVALID_MODEL_LIST")
        matches = [item for item in models if isinstance(item, dict)
                   and item.get("name") == self.profile.model and item.get("model", self.profile.model) == self.profile.model]
        if len(matches) != 1:
            raise BackendError("LOCAL_MODEL_NOT_INSTALLED")
        model = matches[0]
        details = model.get("details")
        if (_remote(model) or not isinstance(details, dict) or details.get("format") != "gguf"):
            raise BackendError("NONLOCAL_OR_UNSUPPORTED_MODEL")
        if model.get("digest") != self.profile.model_revision:
            raise BackendError("MODEL_REVISION_CHANGED")

    async def chat(self, request: ChatRequest) -> ChatResponse:
        # No ambient proxies, redirects, credentials, or cloud fallback.
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(30.0, read=None),
                                     transport=self.transport) as client:
            version = await self._request(client, "GET", "/api/version")
            if version.get("version") != self.profile.backend_version:
                raise BackendError("OLLAMA_VERSION_CHANGED")
            await self._verify_model(client)
            show = await self._request(client, "POST", "/api/show", {"model": self.profile.model})
            if _remote(show):
                raise BackendError("NONLOCAL_OR_UNSUPPORTED_MODEL")
            response = await self._request(client, "POST", "/api/chat", {
                "model": self.profile.model,
                "messages": [{"role": "system", "content": request.system},
                             {"role": "user", "content": request.user}],
                "format": request.schema, "stream": False, "think": False,
                "options": {"num_ctx": request.context_tokens,
                            "num_predict": request.output_tokens, "temperature": 0},
            })
            if response.get("model") != self.profile.model:
                raise BackendError("MODEL_IDENTITY_MISMATCH")
            if response.get("done") is not True or response.get("done_reason") != "stop":
                raise BackendError("INCOMPLETE_GENERATION")
            message = response.get("message")
            if (not isinstance(message, dict) or message.get("role") != "assistant"
                    or not isinstance(message.get("content"), str) or message.get("tool_calls")):
                raise BackendError("INVALID_ASSISTANT_MESSAGE")
            usage = Usage(input_tokens=_count(response.get("prompt_eval_count")),
                          output_tokens=_count(response.get("eval_count")),
                          tool_calls=0, cost_usd_micros=0)
            # Don't persist thinking, response body, logprobs or error content.
            await self._verify_model(client)
            return ChatResponse(content=message["content"], usage=usage)
