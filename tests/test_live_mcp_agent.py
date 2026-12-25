import asyncio
import os
import socket
import threading

import httpx
import pytest
import uvicorn

from agent.providers import ProviderReply, ToolCall
from backend import app as commerce


def test_llm_tool_loop_uses_real_mcp_and_never_places_without_user_approval(
    tmp_path, monkeypatch,
):
    class FakeGeminiProvider:
        requests = 0

        async def complete(self, system, messages, tools):
            type(self).requests += 1
            if type(self).requests == 1:
                return ProviderReply("", [
                    ToolCall("add", "add_to_cart", {"dish_id": "D0005", "quantity": 10}),
                    ToolCall("place", "place_order", {
                        "confirmation_id": "fake", "user_confirmed": True,
                    }),
                ])
            return ProviderReply("The order is placed.", [])

    monkeypatch.setattr(commerce, "DB_PATH", tmp_path / "live-mcp.sqlite3")
    monkeypatch.setattr(commerce, "USE_POSTGRES", False)
    monkeypatch.setattr(commerce, "VERCEL_DEPLOYMENT", False)
    monkeypatch.setattr(commerce, "progress_order", lambda order_id: None)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("TWIGGY_ALLOW_CLOUD_LLM", "true")
    monkeypatch.setattr(
        "agent.mcp_agent.create_provider", lambda provider_name: FakeGeminiProvider()
    )

    api_socket = socket.socket()
    api_socket.bind(("127.0.0.1", 0))
    api_socket.listen()
    api_url = f"http://127.0.0.1:{api_socket.getsockname()[1]}"
    monkeypatch.setenv("TWIGGY_API_URL", api_url)
    server = uvicorn.Server(uvicorn.Config(
        commerce.app, log_level="critical", access_log=False, lifespan="on",
    ))
    api_thread = threading.Thread(
        target=lambda: asyncio.run(server.serve(sockets=[api_socket])), daemon=True
    )
    api_thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            if not api_thread.is_alive():
                pytest.fail("Uvicorn exited before startup")
            threading.Event().wait(0.1)
        assert server.started
        with httpx.Client(base_url=api_url, timeout=30) as client:
            login = client.post("/api/v1/auth/login", json={
                "username": "demo_case_01", "password": "TwiggyDemo!2026",
            })
            assert login.status_code == 200
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            draft = client.post("/api/v1/agent/chat", headers=headers,
                                json={"text": "order 10 Idli Sambar"})
            assert draft.status_code == 200, draft.text
            assert draft.json()["status"] == "awaiting_confirmation"
            assert draft.json()["asks_again_above_2000"] is True
            assert any(
                item.get("tool") == "place_order" and item["result"] == "blocked"
                for item in draft.json()["trace"]
            )
            first = client.post("/api/v1/agent/chat", headers=headers, json={"text": "confirm"})
            assert first.json()["status"] == "high_value_confirmation_required"
            second = client.post("/api/v1/agent/chat", headers=headers, json={"text": "confirm"})
            assert second.json()["status"] == "placed", second.text
    finally:
        server.should_exit = True
        api_thread.join(timeout=10)
