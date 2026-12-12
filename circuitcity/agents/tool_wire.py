"""Translate only the task's granted MCP function declarations for local providers."""
from dataclasses import dataclass
from typing import Any

from circuitcity.agents.external import AgentError

PREFIX = "mcp__circuitcity__"
NAMESPACES = ("mcp__circuitcity", "mcp__circuitcity__", "circuitcity")


@dataclass
class ToolWire:
    aliases: dict[str, tuple[str | None, str]]
    advertised: tuple[str, ...]
    omitted: int

    def restore(self, item: Any) -> None:
        if not isinstance(item, dict) or item.get("type") != "function_call":
            return
        name = item.get("name")
        if isinstance(name, str) and name in self.aliases:
            namespace, original = self.aliases[name]
            if namespace is not None:
                item["namespace"] = namespace
            item["name"] = original

    def response(self, data: Any) -> Any:
        if isinstance(data, dict):
            self.restore(data.get("item"))
            self.restore(data)
            for response in (data, data.get("response")):
                if isinstance(response, dict) and isinstance(response.get("output"), list):
                    for item in response["output"]:
                        self.restore(item)
        return data


def prepare_tools(path: str, data: dict[str, Any], grants: tuple[str, ...]) -> tuple[dict[str, Any], ToolWire]:
    """Drop all unrelated built-ins; translate only explicitly granted MCP tools."""
    tools = data.get("tools", [])
    if not isinstance(tools, list):
        raise AgentError("GATEWAY_INVALID_TOOLS")
    aliases: dict[str, tuple[str | None, str]] = {}
    advertised: list[str] = []
    forwarded: list[dict[str, Any]] = []
    omitted = 0

    def add(tool: Any, namespace: str | None = None) -> None:
        nonlocal omitted
        if not isinstance(tool, dict):
            raise AgentError("GATEWAY_INVALID_TOOLS")
        name = tool.get("name")
        expected = "custom" if path == "/v1/messages" else "function"
        if not isinstance(name, str) or tool.get("type", expected) != expected:
            omitted += 1
            return
        bare = name.removeprefix(PREFIX) if name.startswith(PREFIX) else name
        if bare not in grants or (namespace is None and not name.startswith(PREFIX)):
            omitted += 1
            return
        alias = PREFIX + bare if namespace is not None else name
        if alias in aliases:
            raise AgentError("GATEWAY_DUPLICATE_MCP_TOOL")
        aliases[alias] = (namespace, name)
        advertised.append(bare)
        forwarded.append(dict(tool, name=alias))

    for tool in tools:
        if (path == "/v1/responses" and isinstance(tool, dict) and tool.get("type") == "namespace"):
            ns = tool.get("name")
            if ns not in NAMESPACES:
                omitted += 1
                continue
            members = tool.get("tools")
            if not isinstance(members, list):
                raise AgentError("GATEWAY_INVALID_TOOLS")
            for member in members:
                add(member, ns)
        else:
            add(tool)
    result = dict(data, tools=forwarded)
    # Only the agent's local function calls are permitted. Never forward a hosted tool choice.
    choice = result.get("tool_choice")
    if isinstance(choice, dict):
        name = choice.get("name")
        if choice.get("type") in ("auto", "any", "none", "required"):
            pass
        elif choice.get("type") in ("function", "tool") and name in aliases:
            pass
        else:
            raise AgentError("GATEWAY_TOOL_CHOICE_DENIED")
    elif choice not in (None, "auto", "none", "required"):
        raise AgentError("GATEWAY_TOOL_CHOICE_DENIED")
    if path == "/v1/responses":
        # Codex replays the original namespaced call in its next stateless request.
        inputs = result.get("input")
        if isinstance(inputs, list):
            rewritten = []
            reverse = {v: k for k, v in aliases.items()}
            for item in inputs:
                if isinstance(item, dict) and item.get("type") == "function_call" and item.get("namespace") is not None:
                    key = (item.get("namespace"), item.get("name"))
                    if key not in reverse:
                        raise AgentError("GATEWAY_REPLAY_TOOL_DENIED")
                    item = dict(item, name=reverse[key])
                    item.pop("namespace", None)
                rewritten.append(item)
            result["input"] = rewritten
    return result, ToolWire(aliases, tuple(sorted(advertised)), omitted)
