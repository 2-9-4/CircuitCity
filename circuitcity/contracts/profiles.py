"""Execution identity is independent of the model/backend and billing mode."""
from typing import Literal
from uuid import UUID

from pydantic import model_validator

from circuitcity.contracts.base import Count, PositiveCount, Record, Text

Tier = Literal["T0", "T1", "T2", "T3"]
Engine = Literal["deterministic", "direct", "pi", "codex", "claude_code"]
Backend = Literal["none", "ollama_local", "openai_native", "anthropic_native", "metered_api"]
Network = Literal["offline", "loopback", "restricted"]
Capability = Literal["structured_output", "tool_calling", "images", "pdf_crop", "reasoning"]


class Capabilities(Record):
    structured_output: bool | None = None
    tool_calling: bool | None = None
    images: bool | None = None
    pdf_crop: bool | None = None
    reasoning: bool | None = None
    context_tokens: PositiveCount | None = None
    quota_tokens: Count | None = None
    latency_ms: Count | None = None
    cost_usd_micros_per_million_input_tokens: Count | None = None
    cost_usd_micros_per_million_output_tokens: Count | None = None

    def supports(self, capability: Capability) -> bool:
        return getattr(self, capability) is True


class ExecutionProfile(Record):
    profile_id: UUID
    engine: Engine
    engine_version: Text
    backend: Backend
    backend_version: Text | None = None
    model: Text | None = None
    model_revision: Text | None = None
    auth: Literal["none", "native_account", "api_key"]
    billing: Literal["none", "local_compute", "subscription", "metered", "unknown"]
    network: Network
    capabilities: Capabilities = Capabilities()
    tier: Tier

    @model_validator(mode="after")
    def coherent(self) -> "ExecutionProfile":
        if self.engine == "deterministic":
            if (self.backend != "none" or self.model is not None
                    or self.model_revision is not None or self.backend_version is not None
                    or self.auth != "none" or self.billing != "none" or self.tier != "T0"):
                raise ValueError("Deterministic execution cannot identify a model or paid backend")
            return self
        if self.backend == "none" or self.model is None or self.tier == "T0":
            raise ValueError("Model execution requires a backend, model, and non-T0 tier")
        if self.backend == "ollama_local":
            if self.auth != "none" or self.billing != "local_compute":
                raise ValueError("Local Ollama cannot use account or metered auth/billing")
            if self.network != "loopback":
                raise ValueError("Local Ollama requires loopback-only network access")
        else:
            if self.network != "restricted":
                raise ValueError("Remote model execution requires explicit restricted network access")
            if self.backend == "metered_api":
                if self.auth != "api_key" or self.billing != "metered":
                    raise ValueError("Metered API requires explicit API-key and metered modes")
            else:
                if self.auth != "native_account" or self.billing not in ("subscription", "unknown"):
                    raise ValueError("Native account profile requires native account auth")
                if ((self.backend == "openai_native" and self.engine != "codex")
                        or (self.backend == "anthropic_native" and self.engine != "claude_code")):
                    raise ValueError("Native account backend must match its runner")
        return self
