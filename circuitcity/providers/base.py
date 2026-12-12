"""Single-turn backend interface; provider adapters never receive a scheduler."""
from dataclasses import dataclass
from typing import Any, Protocol

from circuitcity.contracts.profiles import ExecutionProfile
from circuitcity.contracts.tasks import Usage


@dataclass(frozen=True)
class ChatRequest:
    system: str
    user: str
    schema: dict[str, Any]
    context_tokens: int
    output_tokens: int
    input_tokens: int


@dataclass(frozen=True)
class ChatResponse:
    content: str
    usage: Usage


class BackendError(Exception):
    """Stable public error code; never include provider response bodies."""


class ModelBackend(Protocol):
    @property
    def profile(self) -> ExecutionProfile: ...

    async def chat(self, request: ChatRequest) -> ChatResponse: ...
