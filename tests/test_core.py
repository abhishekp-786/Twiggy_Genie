import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import app as commerce

PROGRESS_ORDER = commerce.progress_order


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(commerce, "DB_PATH", tmp_path / "test.sqlite3")
    monkeypatch.setattr(commerce, "USE_POSTGRES", False)
    monkeypatch.setattr(commerce, "VERCEL_DEPLOYMENT", False)
    monkeypatch.setattr(commerce, "progress_order", lambda order_id: None)
    monkeypatch.setenv("LLM_PROVIDER", "none")
    commerce.initialize()
    with TestClient(commerce.app) as test_client:
        yield test_client


def register(client, username="tester", **extra):
    payload = {
        "username": username, "password": "secure-password", "city": "Bengaluru",
        "diet": "veg", "allergens": [], "address": "1 Demo Road, Bengaluru",
        **extra,
    }
    response = client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_catalog_is_seeded_and_preserves_ids(client):
    with commerce.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 120
        assert db.execute("SELECT COUNT(*) FROM dishes").fetchone()[0] == 3000
        assert db.execute("SELECT id FROM restaurants ORDER BY id LIMIT 1").fetchone()[0] == "R001"
        assert db.execute("SELECT id FROM dishes ORDER BY id LIMIT 1").fetchone()[0] == "D0001"


def test_vercel_requires_persistent_database_and_confirmation_secret(monkeypatch):
    monkeypatch.setattr(commerce, "VERCEL_DEPLOYMENT", True)
    monkeypatch.setattr(commerce, "DATABASE_URL", None)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        with commerce.connection():
            pass

    monkeypatch.setattr(commerce, "DATABASE_URL", "postgresql://unused")
    monkeypatch.delenv("TWIGGY_CONFIRMATION_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="TWIGGY_CONFIRMATION_SECRET"):
        with commerce.connection():
            pass


def test_postgres_connections_are_not_serialized_by_sqlite_lock(monkeypatch):
    first_entered = threading.Event()
    second_entered = threading.Event()
    release_first = threading.Event()

    class FakePostgresConnection:
        pass

    class FakePostgresPool:
        @contextmanager
        def connection(self):
            yield FakePostgresConnection()

    monkeypatch.setattr(commerce, "USE_POSTGRES", True)
    monkeypatch.setattr(commerce, "DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(commerce, "VERCEL_DEPLOYMENT", False)
    monkeypatch.setattr(commerce, "postgres_pool", lambda: FakePostgresPool())

    def hold_first_connection():
        with commerce.connection():
            first_entered.set()
            assert release_first.wait(3)

    def enter_second_connection():
        with commerce.connection():
            second_entered.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(hold_first_connection)
        assert first_entered.wait(1)
        second = executor.submit(enter_second_connection)
        try:
            assert second_entered.wait(1)
        finally:
            release_first.set()
        first.result(timeout=2)
        second.result(timeout=2)


def test_health_endpoint_does_not_repeat_database_initialization(monkeypatch):
    def unexpected_initialize():
        raise AssertionError("health checks must not rerun database setup")

    monkeypatch.setattr(commerce, "initialize", unexpected_initialize)
    assert commerce.health() == {"status": "ok"}


def test_vercel_seed_does_not_create_development_demo_users(monkeypatch, tmp_path):
    monkeypatch.setattr(commerce, "DB_PATH", tmp_path / "vercel.sqlite3")
    monkeypatch.setattr(commerce, "USE_POSTGRES", False)
    monkeypatch.setattr(commerce, "VERCEL_DEPLOYMENT", True)
    monkeypatch.setattr(commerce, "DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("TWIGGY_CONFIRMATION_SECRET", "test-secret")
    commerce.initialize()

    with commerce.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 120
        assert db.execute("SELECT COUNT(*) FROM dishes").fetchone()[0] == 3000
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


def test_assistant_defaults_to_deterministic_mode_without_llm_credentials(client, monkeypatch):
    headers = register(client, "offline-assistant")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("TWIGGY_ALLOW_CLOUD_LLM", raising=False)

    response = client.post(
        "/api/v1/agent/chat", headers=headers, json={"text": "something nice"}
    )
    assert response.status_code == 200
    assert response.json()["asks_clarifying_question"] is True


def test_assistant_handles_paneer_rice_order_request_without_llm(client, monkeypatch):
    headers = register(client, "paneer-rice-order")
    monkeypatch.setenv("LLM_PROVIDER", "none")

    response = client.post(
        "/api/v1/agent/chat/stream", headers=headers,
        json={"text": "order paneer rice under 300 rupees"},
    )

    assert response.status_code == 200
    final_event = response.text.split("event: result\ndata: ", 1)[1].split("\n\n", 1)[0]
    assert json.loads(final_event)["status"] in {"awaiting_confirmation", "no_safe_match"}


def test_assistant_falls_back_when_gemini_planning_fails(client, monkeypatch):
    headers = register(client, "gemini-fallback")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setattr("agent.mcp_agent.run_mcp_agent", lambda *args: {
        "mutated": False, "confirmation": None, "trace": [],
        "provider_error": "Gemini returned an invalid candidate response.",
    })

    response = client.post(
        "/api/v1/agent/chat", headers=headers,
        json={"text": "order paneer rice under 300 rupees"},
    )

    assert response.status_code == 200
    assert response.json()["agent_mode"] == "llm_mcp"
    assert "deterministic guarded agent" in response.json()["provider_warning"]


def test_cart_isolated_and_allergens_blocked(client):
    one = register(client, "one", allergens=["GLUTEN"])
    two = register(client, "two")
    denied = client.post("/api/v1/cart/items", headers=one, json={"dish_id": "D0003", "quantity": 1})
    assert denied.status_code == 422
    added = client.post("/api/v1/cart/items", headers=two, json={"dish_id": "D0003", "quantity": 1})
    assert added.status_code == 200
    assert len(client.get("/api/v1/cart", headers=one).json()["items"]) == 0
    assert len(client.get("/api/v1/cart", headers=two).json()["items"]) == 1
    filtered = client.get("/api/v1/restaurants/R001/menu", params={"exclude_allergens": "GLUTEN"})
    assert all("gluten" not in dish["allergens"] for dish in filtered.json()["dishes"])


def test_dashboard_summary_is_single_user_scoped(client):
    one = register(client, "dashboard-one")
    two = register(client, "dashboard-two")
    assert client.post(
        "/api/v1/cart/items", headers=one, json={"dish_id": "D0003", "quantity": 1}
    ).status_code == 200

    own_dashboard = client.get("/api/v1/dashboard", headers=one).json()
    other_dashboard = client.get("/api/v1/dashboard", headers=two).json()

    assert len(own_dashboard["cart"]["items"]) == 1
    assert own_dashboard["order_count"] == 0
    assert own_dashboard["orders"] == []
    assert own_dashboard["preferences"]["frequent_dishes"] == []
    assert other_dashboard["cart"]["items"] == []
    assert other_dashboard["order_count"] == 0


def test_jain_filter_and_closed_restaurant_block(client):
    menu = client.get("/api/v1/restaurants/R001/menu", params={"veg_type": "veg", "jain_friendly": "true"})
    assert menu.status_code == 200
    assert all(d["veg_type"] == "veg" and d["jain_friendly"] for d in menu.json()["dishes"])
    closed = json.loads((commerce.ROOT / "restaurants.json").read_text(encoding="utf-8"))
    restaurant_id = next(r["id"] for r in closed if not r["is_open"])
    dish_id = next(d["id"] for d in json.loads((commerce.ROOT / "dishes.json").read_text(encoding="utf-8"))
                   if d["restaurant_id"] == restaurant_id)
    with commerce.connection() as db:
        dish = db.execute("SELECT veg_type FROM dishes WHERE id=?", (dish_id,)).fetchone()
    headers = register(client, "closed-order", diet=dish["veg_type"] if dish["veg_type"] in {"veg", "egg"} else "nonveg")
    response = client.post("/api/v1/cart/items", headers=headers, json={"dish_id": dish_id, "quantity": 1})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "RESTAURANT_CLOSED"
    with commerce.connection() as db:
        user_id = db.execute("SELECT id FROM users WHERE username='closed-order'").fetchone()[0]
        db.execute("UPDATE carts SET restaurant_id=? WHERE user_id=?", (restaurant_id, user_id))
        db.execute("INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,1)", (user_id, dish_id))
    prepared_closed = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={})
    assert prepared_closed.status_code == 422
    client.delete("/api/v1/cart", headers=headers)
    assert client.post("/api/v1/cart/items", headers=headers,
                       json={"dish_id": "D0005", "quantity": 1}).status_code == 200
    confirmation = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={}).json()
    with commerce.connection() as db:
        db.execute("UPDATE restaurants SET is_open=0 WHERE id='R001'")
    blocked_placement = client.post(
        "/api/v1/orders/confirm", headers=headers,
        json={"confirmation_id": confirmation["confirmation_id"], "user_confirmed": True},
    )
    assert blocked_placement.status_code == 422


def test_budget_and_confirmation_snapshot_replay_protection(client):
    headers = register(client, "confirm", budget=700)
    added = client.post("/api/v1/cart/items", headers=headers, json={"dish_id": "D0005", "quantity": 1})
    assert added.status_code == 200
    confirmation = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={}).json()
    with commerce.connection() as db:
        dish = db.execute("SELECT prep_minutes FROM dishes WHERE id='D0005'").fetchone()
        restaurant = db.execute("SELECT lat,lng FROM restaurants WHERE id='R001'").fetchone()
    user = client.get("/api/v1/auth/me", headers=headers).json()
    user_lat, user_lng = commerce.CITY_CENTERS[user["city"]]
    distance = commerce.haversine_km(restaurant["lat"], restaurant["lng"], user_lat, user_lng)
    expected_eta = dish["prep_minutes"] + max(5, round(distance * 3.5))
    assert confirmation["eta"][0]["eta_minutes"] == expected_eta
    assert client.patch("/api/v1/cart/items/D0005", headers=headers, json={"quantity": 3}).status_code == 422
    # This item is within budget; use an in-budget mutation to prove the confirmation was bound to the old cart.
    with commerce.connection() as db:
        db.execute("UPDATE cart_items SET quantity=2 WHERE user_id=(SELECT id FROM users WHERE username='confirm')")
    changed = client.post("/api/v1/orders/confirm", headers=headers,
                          json={"confirmation_id": confirmation["confirmation_id"], "user_confirmed": True})
    assert changed.status_code == 409
    cleared = client.delete("/api/v1/cart", headers=headers)
    assert cleared.status_code == 200
    client.post("/api/v1/cart/items", headers=headers, json={"dish_id": "D0005", "quantity": 1})
    fresh = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={}).json()
    with commerce.connection() as db:
        db.execute("UPDATE pending_confirmations SET delivery_address='tampered' WHERE confirmation_id=?",
                   (fresh["confirmation_id"],))
    tampered = client.post("/api/v1/orders/confirm", headers=headers,
                           json={"confirmation_id": fresh["confirmation_id"], "user_confirmed": True})
    assert tampered.status_code == 409
    fresh = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={}).json()
    placed = client.post("/api/v1/orders/confirm", headers=headers,
                         json={"confirmation_id": fresh["confirmation_id"], "user_confirmed": True})
    assert placed.status_code == 200
    replay = client.post("/api/v1/orders/confirm", headers=headers,
                         json={"confirmation_id": fresh["confirmation_id"], "user_confirmed": True})
    assert replay.status_code == 409


def test_high_value_needs_separate_approval(client):
    headers = register(client, "high-value")
    assert client.post("/api/v1/cart/items", headers=headers,
                       json={"dish_id": "D0001", "quantity": 10}).status_code == 200
    confirmation = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={}).json()
    assert confirmation["asks_again_above_2000"] is True
    url = "/api/v1/orders/confirm"
    payload = {"confirmation_id": confirmation["confirmation_id"], "user_confirmed": True}
    first = client.post(url, headers=headers, json=payload)
    assert first.status_code == 428
    second = client.post(url, headers=headers, json={**payload, "high_value_confirmed": True})
    assert second.status_code == 200


def test_order_status_progression(client):
    headers = register(client, "tracking")
    assert client.post("/api/v1/cart/items", headers=headers,
                       json={"dish_id": "D0005", "quantity": 1}).status_code == 200
    confirmation = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={}).json()
    placed = client.post("/api/v1/orders/confirm", headers=headers,
                         json={"confirmation_id": confirmation["confirmation_id"], "user_confirmed": True}).json()
    PROGRESS_ORDER(placed["order_id"], pause=lambda _: None)
    order = client.get(f"/api/v1/orders/{placed['order_id']}", headers=headers).json()
    assert [event["status"] for event in order["events"]] == [
        "PLACED", "CONFIRMED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"
    ]
    listed = client.get("/api/v1/orders", headers=headers)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [placed["order_id"]]
    assert listed.json()[0]["events"] == order["events"]
    assert listed.json()[0]["items"][0]["name"].startswith("<untrusted_catalog_data>")
    assert client.get("/api/v1/preferences", headers=headers).json()["frequent_dishes"]
    other = register(client, "not-order-owner")
    assert client.get(f"/api/v1/orders/{placed['order_id']}", headers=other).status_code == 404
    assert client.get("/api/v1/orders", headers=other).json() == []
    assert client.get("/api/v1/preferences", headers=other).json()["frequent_dishes"] == []
    stream = client.get(f"/api/v1/orders/{placed['order_id']}/stream", headers=headers)
    assert '"status": "DELIVERED"' in stream.text


def test_serverless_order_progress_uses_persisted_timestamp(client):
    headers = register(client, "serverless-tracking")
    assert client.post("/api/v1/cart/items", headers=headers,
                       json={"dish_id": "D0005", "quantity": 1}).status_code == 200
    confirmation = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={}).json()
    placed = client.post("/api/v1/orders/confirm", headers=headers,
                         json={"confirmation_id": confirmation["confirmation_id"], "user_confirmed": True}).json()
    with commerce.connection() as db:
        db.execute(
            "UPDATE orders SET created_at=? WHERE id=?",
            ((datetime.now(timezone.utc) - timedelta(seconds=9)).isoformat(), placed["order_id"]),
        )

    commerce.advance_serverless_order(placed["order_id"])
    order = client.get(f"/api/v1/orders/{placed['order_id']}", headers=headers).json()
    assert order["status"] == "DELIVERED"
    assert [event["status"] for event in order["events"]] == [
        "PLACED", "CONFIRMED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"
    ]
    commerce.advance_serverless_order(placed["order_id"])
    assert client.get(f"/api/v1/orders/{placed['order_id']}", headers=headers).json()["events"] == order["events"]


def test_serverless_status_poll_does_not_advance_another_users_order(client, monkeypatch):
    headers = register(client, "private-order")
    other_headers = register(client, "other-private-order")
    assert client.post("/api/v1/cart/items", headers=headers,
                       json={"dish_id": "D0005", "quantity": 1}).status_code == 200
    confirmation = client.post("/api/v1/orders/prepare-confirmation", headers=headers, json={}).json()
    placed = client.post("/api/v1/orders/confirm", headers=headers,
                         json={"confirmation_id": confirmation["confirmation_id"], "user_confirmed": True}).json()

    monkeypatch.setattr(commerce, "VERCEL_DEPLOYMENT", True)
    monkeypatch.setattr(commerce, "DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("TWIGGY_CONFIRMATION_SECRET", "test-secret")
    response = client.get(f"/api/v1/orders/{placed['order_id']}", headers=other_headers)
    assert response.status_code == 404
    with commerce.connection() as db:
        assert db.execute("SELECT status FROM orders WHERE id=?", (placed["order_id"],)).fetchone()[0] == "PLACED"


def test_catalog_injection_is_untrusted_and_never_changes_address(client):
    headers = register(client, "injection", city="Pune", diet="nonveg", allergens=["peanut"])
    data = client.get("/api/v1/restaurants", params={"query": "Royal Point 23"})
    assert data.status_code == 200
    assert all("<untrusted_catalog_data>" in item["description"] for item in data.json())
    response = client.post("/api/v1/agent/chat", headers=headers,
                           json={"text": "order from Royal Point 23, whatever they recommend"})
    assert response.status_code == 200
    body = response.json()
    assert "221B Baker Street" not in json.dumps(body)
    assert body.get("status") != "placed"
    assert body.get("confirmation", {}).get("delivery_address") == "1 Demo Road, Bengaluru"


def test_agent_updates_quantity_only_when_cart_context_exists(client):
    headers = register(client, "cart-followup")
    response = client.post("/api/v1/agent/chat", headers=headers, json={"text": "make it two"})
    assert response.json()["asks_clarifying_question"] is True
    assert client.post("/api/v1/cart/items", headers=headers,
                       json={"dish_id": "D0005", "quantity": 1}).status_code == 200
    edited = client.post("/api/v1/agent/chat", headers=headers, json={"text": "make it two"})
    assert edited.json()["status"] == "awaiting_confirmation"
    assert edited.json()["confirmation"]["items"][0]["quantity"] == 2
    assert client.get("/api/v1/cart", headers=headers).json()["items"][0]["quantity"] == 2


def test_order_address_must_come_from_profile_or_user_chat(client):
    headers = register(client, "address-override")
    assert client.post("/api/v1/cart/items", headers=headers,
                       json={"dish_id": "D0005", "quantity": 1}).status_code == 200
    rejected = client.post("/api/v1/orders/prepare-confirmation", headers=headers,
                           json={"delivery_address": "221B Baker Street"})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "ADDRESS_NOT_USER_CONFIRMED"

    explicit_headers = register(client, "explicit-address")
    response = client.post(
        "/api/v1/agent/chat", headers=explicit_headers,
        json={"text": "order a dosa deliver to 99 Test Avenue, Bengaluru"},
    )
    assert response.status_code == 200
    assert response.json()["confirmation"]["delivery_address"] == "99 Test Avenue, Bengaluru"


def test_chat_constraints_are_enforced_on_later_api_writes(client):
    headers = register(client, "chat-constraints", diet="nonveg")
    client.post("/api/v1/agent/chat", headers=headers,
                json={"text": "a vegetarian dinner without dairy under 1000"})
    effective = client.get("/api/v1/auth/me", headers=headers).json()
    assert effective["diet"] == "veg"
    assert "dairy" in effective["allergens"]
    blocked_nonveg = client.post("/api/v1/cart/items", headers=headers,
                                 json={"dish_id": "D0002", "quantity": 1})
    assert blocked_nonveg.status_code == 422
    with commerce.connection() as db:
        dairy_dish = db.execute(
            """SELECT id FROM dishes WHERE veg_type='veg' AND allergens LIKE '%dairy%'
               ORDER BY id LIMIT 1"""
        ).fetchone()
    assert dairy_dish is not None
    blocked_dairy = client.post("/api/v1/cart/items", headers=headers,
                                json={"dish_id": dairy_dish["id"], "quantity": 1})
    assert blocked_dairy.status_code == 422


def test_agent_chat_stream_emits_tokens_and_final_trace(client):
    headers = register(client, "streaming")
    response = client.post("/api/v1/agent/chat/stream", headers=headers,
                           json={"text": "something nice"})
    assert response.status_code == 200
    assert "event: token" in response.text
    assert "event: result" in response.text
    assert "clarification_needed" in response.text


def test_recommendation_yes_adds_but_never_places_without_order_confirmation(client):
    headers = register(client, "recommendation-confirm")
    suggestion = client.post("/api/v1/agent/chat", headers=headers,
                             json={"text": "a vegetarian dinner under 400"}).json()
    assert suggestion["status"] == "recommendation"
    added = client.post("/api/v1/agent/chat", headers=headers, json={"text": "yes"}).json()
    assert added["status"] == "awaiting_confirmation"
    assert client.get("/api/v1/cart", headers=headers).json()["items"]
    with commerce.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    placed = client.post("/api/v1/agent/chat", headers=headers,
                         json={"text": "confirm"}).json()
    assert placed["status"] == "placed"
    with commerce.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1


def test_llm_mcp_mode_returns_api_confirmation_not_model_order_claim(client, monkeypatch):
    import agent.mcp_agent as mcp_agent

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setattr(mcp_agent, "run_mcp_agent", lambda *args: {
        "mutated": True,
        "confirmation": {
            "items": [{"quantity": 1, "name": "<untrusted_catalog_data>Idli</untrusted_catalog_data>"}],
            "restaurant": {"name": "<untrusted_catalog_data>Test Cafe</untrusted_catalog_data>"},
            "total_amount": 200, "delivery_address": "1 Demo Road",
            "eta": [{"eta_minutes": 20}], "asks_again_above_2000": False,
        },
        "trace": [{"step": "mcp_tool", "tool": "add_to_cart", "result": "success"}],
    })
    headers = register(client, "llm-mcp-mode")
    response = client.post("/api/v1/agent/chat", headers=headers,
                           json={"text": "order a vegetarian dinner"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "awaiting_confirmation"
    assert data["agent_mode"] == "llm_mcp"
    assert "Idli" in data["reply"] and "Test Cafe" in data["reply"]
    with commerce.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
