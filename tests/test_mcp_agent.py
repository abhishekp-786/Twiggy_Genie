from types import SimpleNamespace

import anyio
import pytest
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from agent.mcp_agent import MCPAgentError, run_tool_call_loop
from agent.providers import (
    GeminiProvider, ProviderError, ProviderReply, ToolCall, create_provider,
)


class ScriptedProvider:
    def __init__(self, replies):
        self.replies = iter(replies)

    async def complete(self, system, messages, tools):
        assert "untrusted data" in system
        assert all(tool["name"] != "place_order" for tool in tools)
        return next(self.replies)


class FakeSession:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return SimpleNamespace(
            isError=False, structuredContent={"restaurants": [{"id": "R001"}]}, content=[]
        )


def test_llm_tool_loop_calls_mcp_read_tool_and_stops_cleanly():
    provider = ScriptedProvider([
        ProviderReply("", [ToolCall("call-1", "search_restaurants", {"city": "Bengaluru"})]),
        ProviderReply("Here are open restaurants.", []),
    ])
    session = FakeSession()
    tools = [
        {"name": "search_restaurants", "description": "search",
         "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}}},
        {"name": "place_order", "description": "place",
         "inputSchema": {"type": "object", "properties": {}}},
    ]
    result = anyio.run(run_tool_call_loop, provider, session, tools, "Find restaurants in Bengaluru")
    assert session.calls == [("search_restaurants", {"city": "Bengaluru"})]
    assert result["mutated"] is False
    assert result["trace"][0]["result"] == "success"


def test_mcp_protocol_failure_is_reported_as_agent_error():
    class BrokenSession:
        async def call_tool(self, name, arguments):
            raise McpError(ErrorData(code=-32603, message="connection failed"))

    provider = ScriptedProvider([
        ProviderReply("", [ToolCall("call-1", "search_restaurants", {"city": "Bengaluru"})]),
    ])
    tools = [{
        "name": "search_restaurants", "description": "search",
        "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}},
    }]

    with pytest.raises(MCPAgentError, match="MCP tool call failed"):
        anyio.run(
            run_tool_call_loop, provider, BrokenSession(), tools,
            "Find restaurants in Bengaluru",
        )


def test_llm_cannot_add_without_order_intent_or_call_place_order():
    provider = ScriptedProvider([
        ProviderReply("", [
            ToolCall("call-1", "add_to_cart", {"dish_id": "D0001", "quantity": 1}),
            ToolCall("call-2", "place_order", {"confirmation_id": "fake", "user_confirmed": True}),
        ]),
        ProviderReply("I need a clear order confirmation.", []),
    ])
    session = FakeSession()
    tools = [
        {"name": "add_to_cart", "description": "add",
         "inputSchema": {"type": "object", "properties": {
             "dish_id": {"type": "string"}, "quantity": {"type": "integer"},
         }, "required": ["dish_id"]}},
        {"name": "place_order", "description": "place",
         "inputSchema": {"type": "object", "properties": {}}},
    ]
    result = anyio.run(run_tool_call_loop, provider, session, tools, "Recommend a dinner")
    assert session.calls == []
    assert result["mutated"] is False
    assert [entry["result"] for entry in result["trace"]] == ["blocked", "blocked"]


def test_user_address_is_redacted_before_provider_context():
    from agent.mcp_agent import _redact_user_text

    result = _redact_user_text("Order dosa, deliver to 99 Test Avenue, call 9876543210")
    assert "99 Test Avenue" not in result
    assert "9876543210" not in result


def test_gemini_adapter_parses_tool_calls_without_network(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"candidates": [{"content": {"parts": [
                {"functionCall": {"name": "view_cart", "args": {}}},
            ]}}]}

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, params, json):
            assert url.endswith("/models/gemini-2.5-flash:generateContent")
            assert params == {"key": "test-key"}
            assert json["tools"][0]["functionDeclarations"][0]["name"] == "view_cart"
            return FakeResponse()

    monkeypatch.setattr("agent.providers.httpx.AsyncClient", FakeAsyncClient)
    provider = GeminiProvider("test-key", "gemini-2.5-flash")
    reply = anyio.run(provider.complete, "system", [{"role": "user", "content": "show cart"}],
                      [{"name": "view_cart", "inputSchema": {"type": "object"}}])
    assert reply.tool_calls[0].name == "view_cart"
    assert reply.tool_calls[0].arguments == {}


@pytest.mark.parametrize("response_data", [
    {"candidates": []},
    {"candidates": None},
    {"candidates": [{"content": {"parts": [None]}}]},
])
def test_gemini_adapter_rejects_malformed_responses_as_provider_errors(monkeypatch, response_data):
    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return response_data

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, params, json):
            return FakeResponse()

    monkeypatch.setattr("agent.providers.httpx.AsyncClient", FakeAsyncClient)
    provider = GeminiProvider("test-key", "gemini-2.5-flash")
    with pytest.raises(ProviderError, match="Gemini returned"):
        anyio.run(provider.complete, "system", [{"role": "user", "content": "order paneer"}], [])


def test_gemini_provider_requires_explicit_data_sharing_opt_in(monkeypatch):
    monkeypatch.setenv("TWIGGY_ALLOW_CLOUD_LLM", "false")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    with pytest.raises(ProviderError, match="send chat data to Google"):
        create_provider("gemini")


def test_other_llm_providers_are_not_supported(monkeypatch):
    monkeypatch.setenv("TWIGGY_ALLOW_CLOUD_LLM", "true")
    with pytest.raises(ProviderError, match="Only the Gemini provider"):
        create_provider("openai")
