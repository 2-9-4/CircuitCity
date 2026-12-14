"""Benchmark-only conversation transports. No scheduler, files, or external tools.

All cloud calls require explicit opt-in from the benchmark CLI. The caller
supplies the exact model and tool definitions. Provider responses are never
executed directly; only validated document tool calls reach the session.
"""
from __future__ import annotations

import json
import os

import httpx

from benchmarks import document_agent as agent
from circuitcity.providers.base import BackendError
from circuitcity.providers.ollama import OllamaBackend


def inline_schema(schema):
    """Inline Pydantic local refs for native tool implementations."""
    definitions = schema.get("$defs", {})
    def expand(obj):
        if isinstance(obj, list):
            return [expand(x) for x in obj]
        if not isinstance(obj, dict):
            return obj
        if "$ref" in obj:
            ref = obj["$ref"]
            if not ref.startswith("#/$defs/"):
                raise ValueError("UNSUPPORTED_SCHEMA_REFERENCE")
            return {**expand(definitions[ref.split("/")[-1]]),
                    **{k:expand(v) for k,v in obj.items() if k!="$ref"}}
        return {k:expand(v) for k,v in obj.items() if k!="$defs"}
    return expand(schema)


def tool_defs(registry):
    return [{"name": name, "description": desc,
             "parameters": inline_schema(model.model_json_schema())}
            for name, (model, desc) in registry.items()]


def messages_for(history, system, transport, provider, registry):
    """Canonical history is a task followed by assistant calls/tool results."""
    if transport == "structured":
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": agent.dump({
                        "task": history[0]["content"], "tools": tool_defs(registry),
                        "instruction": "Choose one tool action."})}]
        for entry in history[1:]:
            if entry["role"] == "assistant":
                for call in entry["calls"]:
                    messages.append({"role": "assistant", "content": agent.dump({
                        "action": {"tool": call["name"], "arguments": call["arguments"]}})})
            elif entry["role"] == "tool":
                messages.append({"role": "user", "content": agent.dump({
                    "tool_result": entry["name"], "result": entry["result"]})})
            else:
                messages.append({"role": "user", "content": entry["content"]})
        return messages
    messages = [] if provider == "anthropic" else [{"role": "system", "content": system}]
    for entry in history:
        role = entry["role"]
        if role == "user":
            messages.append({"role": role, "content": entry["content"]})
        elif role == "assistant":
            calls = entry["calls"]
            if provider == "anthropic":
                blocks = ([{"type":"text","text":entry["content"]}]
                          if entry.get("content") else [])
                blocks.extend({"type": "tool_use", "id": c["id"], "name": c["name"],
                     "input": c["arguments"] if isinstance(c["arguments"],dict) else {}}
                     for c in calls)
                messages.append({"role": "assistant", "content": blocks})
            else:
                wire = []
                for c in calls:
                    function = {"name": c["name"], "arguments": (
                        agent.dump(c["arguments"]) if provider == "openai" else c["arguments"])}
                    item = {"type": "function", "function": function}
                    if provider == "openai":
                        item["id"] = c["id"]
                    wire.append(item)
                messages.append({"role": "assistant", "content": entry.get("content",""), "tool_calls": wire})
        elif role == "tool":
            result = agent.dump(entry["result"])
            if provider == "anthropic":
                block = {"type": "tool_result", "tool_use_id": entry["id"], "content": result}
                if messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list):
                    messages[-1]["content"].append(block)
                else:
                    messages.append({"role": "user", "content": [block]})
            elif provider == "openai":
                messages.append({"role": "tool", "tool_call_id": entry["id"], "content": result})
            else:
                messages.append({"role": "tool", "tool_name": entry["name"], "content": result})
    return messages


def usage(i, o, calls=0, **extra):
    def count(n):
        return n if type(n) is int and n >= 0 else None
    return {"input_tokens": count(i), "output_tokens": count(o), "tool_calls": calls, **extra}


def parse_calls(items, *, provider):
    calls = []
    for i, item in enumerate(items):
        if not isinstance(item,dict):
            raise BackendError("INVALID_TOOL_CALL")
        if provider == "anthropic":
            if item.get("type") != "tool_use":
                continue
            name, args = item.get("name"), item.get("input")
        else:
            f = item.get("function", {})
            if not isinstance(f,dict):
                raise BackendError("INVALID_TOOL_CALL")
            name, args = f.get("name"), f.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = None
        if not isinstance(name, str):
            raise BackendError("INVALID_TOOL_NAME")
        call_id = item.get("id", f"local_{i}")
        if not isinstance(call_id, str):
            raise BackendError("INVALID_TOOL_ID")
        calls.append({"id": call_id, "name": name, "arguments": args})
    if len({c["id"] for c in calls}) != len(calls):
        raise BackendError("DUPLICATE_TOOL_ID")
    return calls


class LocalConversation:
    def __init__(self, backend: OllamaBackend):
        self.backend = backend

    async def turn(self, history, system, registry, schema, *, transport, context, output, thinking):
        b = self.backend
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                timeout=httpx.Timeout(30.0, read=None), transport=b.transport) as client:
            version = await b._request(client, "GET", "/api/version")
            if version.get("version") != b.profile.backend_version:
                raise BackendError("OLLAMA_VERSION_CHANGED")
            await b._verify_model(client)
            from circuitcity.providers.ollama import _remote
            show = await b._request(client, "POST", "/api/show", {"model": b.profile.model})
            if _remote(show):
                raise BackendError("NONLOCAL_OR_UNSUPPORTED_MODEL")
            body = {"model": b.profile.model, "stream": False, "think": thinking,
                    "messages": messages_for(history,system,transport,"ollama",registry),
                    "options": {"num_ctx": context, "num_predict": output, "temperature": 0}}
            if transport == "native":
                body["tools"] = [{"type":"function","function":x} for x in tool_defs(registry)]
            else:
                body["format"] = schema
            data = await b._request(client, "POST", "/api/chat", body)
            if data.get("model") != b.profile.model:
                raise BackendError("MODEL_IDENTITY_MISMATCH")
            await b._verify_model(client)
        msg = data.get("message") or {}
        complete = data.get("done") is True and data.get("done_reason") == "stop"
        u = usage(data.get("prompt_eval_count"),data.get("eval_count"),
                  thinking_chars=len(msg.get("thinking") or ""),cost_usd_micros=0)
        return {"complete": complete, "reason": data.get("done_reason"),
                "content": msg.get("content") or "",
                "calls": parse_calls(msg.get("tool_calls") or [],provider="ollama") if complete else [],
                "usage":u}


class CloudConversation:
    """Explicit metered public API baseline; no ambient proxies or fallback."""
    def __init__(self, provider, model, *, allow_paid=False, api_key=None, transport=None):
        if not allow_paid or provider not in ("openai","anthropic") or not model:
            raise ValueError("Explicit provider, model and paid opt-in required")
        self.provider, self.model = provider, model
        self.key = api_key or os.environ.get(
            "OPENAI_API_KEY" if provider=="openai" else "ANTHROPIC_API_KEY")
        if not self.key:
            raise ValueError("Missing selected provider API key")
        self.transport = transport  # trusted test seam

    async def turn(self, history, system, registry, schema, *, transport, context, output, thinking):
        if transport != "native" or thinking:
            raise ValueError("Cloud baseline uses native tools and provider-default reasoning")
        provider = self.provider
        messages = messages_for(history,system,"native",provider,registry)
        tools = tool_defs(registry)
        if provider == "openai":
            url = "https://api.openai.com/v1/chat/completions"
            headers = {"Authorization": "Bearer "+self.key}
            body = {"model":self.model,"messages":messages,"max_completion_tokens":output,
                    "tools":[{"type":"function","function":t} for t in tools],
                    "tool_choice":"required","parallel_tool_calls":False,"store":False}
        else:
            url = "https://api.anthropic.com/v1/messages"
            headers = {"x-api-key":self.key,"anthropic-version":"2023-06-01"}
            body = {"model":self.model,"system":system,"messages":messages,"max_tokens":output,
                    "tools":[{"name":t["name"],"description":t["description"],
                              "input_schema":t["parameters"]} for t in tools],
                    "tool_choice":{"type":"any","disable_parallel_tool_use":True}}
        try:
            async with httpx.AsyncClient(trust_env=False,follow_redirects=False,
                    timeout=httpx.Timeout(30.0,read=None),transport=self.transport) as client:
                response = await client.post(url,headers=headers,json=body)
                if response.status_code != 200:
                    raise BackendError(f"{provider.upper()}_HTTP_{response.status_code}")
                data = response.json()
        except httpx.HTTPError:
            raise BackendError("CLOUD_TRANSPORT_ERROR") from None
        except ValueError:
            raise BackendError("INVALID_CLOUD_JSON") from None
        u = data.get("usage") or {}
        if provider == "openai":
            choice = data["choices"][0]
            msg = choice["message"]
            reason = choice.get("finish_reason")
            calls = parse_calls(msg.get("tool_calls") or [],provider=provider)
            counts = usage(u.get("prompt_tokens"),u.get("completion_tokens"),
                           cached_input_tokens=(u.get("prompt_tokens_details") or {}).get("cached_tokens"))
            complete = reason in ("tool_calls","stop")
            content = msg.get("content") or ""
        else:
            reason = data.get("stop_reason")
            calls = parse_calls(data.get("content") or [],provider=provider)
            base = u.get("input_tokens")
            counts = usage(base+u.get("cache_read_input_tokens",0)+u.get("cache_creation_input_tokens",0)
                           if isinstance(base,int) else None,u.get("output_tokens"),
                           cached_input_tokens=u.get("cache_read_input_tokens"),
                           cache_creation_input_tokens=u.get("cache_creation_input_tokens"))
            complete = reason in ("tool_use","end_turn")
            content = "\n".join(x.get("text","") for x in data.get("content",[])
                                if x.get("type")=="text")
        return {"complete":complete,"reason":reason,"calls":calls if complete else [],
                "content":content,"usage":counts,"resolved_model":data.get("model")}
