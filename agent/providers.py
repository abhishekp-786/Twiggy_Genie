from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ProviderReply:
    text: str
    tool_calls: list[ToolCall]


class ProviderError(RuntimeError):
    pass


class LLMProvider:
    async def complete(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ProviderReply:
        raise NotImplementedError


class GeminiProvider(LLMProvider):
    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model

    async def complete(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ProviderReply:
        contents: list[dict[str, Any]] = []
        for message in messages:
            role = message["role"]
            if role == "tool":
                contents.append({
                    "role": "user",
                    "parts": [{"functionResponse": {
                        "name": message["name"],
                        "response": {"content": message["content"]},
                    }}],
                })
            elif role == "assistant" and message.get("tool_calls"):
                parts = [{"text": message["content"]}] if message.get("content") else []
                parts.extend(
                    {"functionCall": {"name": call["name"], "args": call["arguments"]}}
                    for call in message["tool_calls"]
                )
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": "user" if role == "user" else "model",
                                 "parts": [{"text": message.get("content", "")}]})
        declarations = [
            {"name": item["name"], "description": item.get("description", ""),
             "parameters": item["inputSchema"]}
            for item in tools
        ]
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "tools": [{"functionDeclarations": declarations}],
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                response = await client.post(url, params={"key": self.api_key}, json=payload)
                response.raise_for_status()
                data = response.json()
                candidates = data.get("candidates") if isinstance(data, dict) else None
                if not isinstance(candidates, list) or not candidates:
                    raise ProviderError("Gemini returned no candidate response.")
                candidate = candidates[0]
                content = candidate.get("content") if isinstance(candidate, dict) else None
                parts = content.get("parts") if isinstance(content, dict) else None
                if not isinstance(parts, list) or any(not isinstance(part, dict) for part in parts):
                    raise ProviderError("Gemini returned an invalid candidate response.")
        except ProviderError:
            raise
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"Gemini completion failed ({type(exc).__name__}).") from None
        text_parts = [part.get("text", "") for part in parts]
        if any(not isinstance(text_part, str) for text_part in text_parts):
            raise ProviderError("Gemini returned invalid text content.")
        text = "".join(text_parts)
        calls = []
        for part in parts:
            if "functionCall" not in part:
                continue
            function_call = part["functionCall"]
            if not isinstance(function_call, dict):
                raise ProviderError("Gemini returned an invalid function call.")
            name = function_call.get("name")
            arguments = function_call.get("args", {})
            if not isinstance(name, str) or not isinstance(arguments, dict):
                raise ProviderError("Gemini returned invalid function call arguments.")
            calls.append(ToolCall(uuid.uuid4().hex, name, arguments))
        return ProviderReply(text, calls)


def create_provider(name: str) -> LLMProvider:
    if name != "gemini":
        raise ProviderError("Only the Gemini provider is supported; choose gemini.")
    if os.getenv("TWIGGY_ALLOW_CLOUD_LLM") != "true":
        raise ProviderError(
            "Gemini requests are disabled. Set TWIGGY_ALLOW_CLOUD_LLM=true to send chat data to Google."
        )
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise ProviderError("GEMINI_API_KEY is required for the Gemini provider.")
    model = os.getenv("LLM_MODEL", "gemini-2.5-flash").strip()
    return GeminiProvider(key, model or "gemini-2.5-flash")
