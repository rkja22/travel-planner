"""Unit and Streamable HTTP protocol tests for the User & Trip SQLite MCP server."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from mcp_server.db import UserTripStore
from mcp_server.models import ItineraryInput
from mcp_server.server import create_app


def test_store_seeds_demo_users_idempotently(tmp_path: Path) -> None:
    db_file = tmp_path / "users.db"
    store = UserTripStore(db_file, seed_demo_data=True)

    alice = store.get_user_profile("demo_alice")
    assert alice is not None
    assert alice.display_name == "Alice Chen"
    assert alice.preferences.home_airport == "SFO"
    assert "vegetarian" in alice.preferences.dietary_restrictions

    # Re-seeding should be a no-op
    assert store.seed_demo_users() == 0


def test_store_upsert_and_merge_preferences(tmp_path: Path) -> None:
    store = UserTripStore(tmp_path / "users.db", seed_demo_data=False)

    created = store.upsert_user_preferences(
        "user_42",
        display_name="Priya",
        email="priya@example.com",
        preference_updates={
            "home_airport": "blr",
            "dietary_restrictions": ["vegan"],
            "travel_pace": "relaxed",
        },
    )
    assert created.preferences.home_airport == "BLR"
    assert created.preferences.travel_pace == "relaxed"

    # Partial update preserves untouched fields
    updated = store.upsert_user_preferences(
        "user_42",
        preference_updates={"typical_budget_usd": 2500.0},
    )
    assert updated.display_name == "Priya"
    assert updated.preferences.home_airport == "BLR"
    assert updated.preferences.dietary_restrictions == ["vegan"]
    assert updated.preferences.typical_budget_usd == 2500.0


def test_store_rejects_invalid_itinerary_dates() -> None:
    with pytest.raises(ValidationError):
        ItineraryInput(
            title="Invalid Dates Trip",
            destinations=["Tokyo"],
            start_date="2026-05-14",
            end_date="2026-05-10",
            travelers=2,
            total_estimated_cost_usd=1500.0,
            summary="Should fail because end_date < start_date.",
        )


def test_store_save_list_delete_trips_and_sql_injection_safety(tmp_path: Path) -> None:
    store = UserTripStore(tmp_path / "users.db", seed_demo_data=True)

    # SQL injection attempt in user_id returns None safely without damaging tables
    assert store.get_user_profile("demo_alice'; DROP TABLE users; --") is None
    assert store.get_user_profile("demo_alice") is not None

    itinerary = ItineraryInput(
        title="Spring in Japan",
        destinations=["Tokyo", "Kyoto"],
        start_date="2026-05-10",
        end_date="2026-05-14",
        travelers=2,
        total_estimated_cost_usd=2850.0,
        summary="4-day relaxed cultural and food itinerary.",
        days=[{"day": 1, "city": "Tokyo", "highlights": ["Meiji Shrine", "Shibuya"]}],
    )
    saved = store.save_itinerary("demo_alice", itinerary)
    assert saved.trip_id.startswith("trip_")
    assert saved.status == "approved"

    trips = store.list_saved_trips("demo_alice")
    assert len(trips) == 1
    assert trips[0].trip_id == saved.trip_id
    assert trips[0].destinations == ["Tokyo", "Kyoto"]

    # Deleting with wrong user fails safely
    assert store.delete_saved_trip("demo_bob", saved.trip_id) is False
    # Deleting with owner succeeds
    assert store.delete_saved_trip("demo_alice", saved.trip_id) is True
    assert store.list_saved_trips("demo_alice") == []


async def _mcp_rpc(
    client: httpx.AsyncClient,
    method: str,
    params: dict[str, Any] | None = None,
    req_id: int = 1,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    response = await client.post(
        "/mcp",
        json=payload,
        headers={"Accept": "application/json, text/event-stream"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _extract_tool_json(rpc_response: dict[str, Any]) -> dict[str, Any]:
    result = rpc_response["result"]
    if "structuredContent" in result and isinstance(result["structuredContent"], dict):
        return result["structuredContent"]
    text = result["content"][0]["text"]
    return json.loads(text)


@pytest.mark.asyncio
async def test_mcp_streamable_http_end_to_end(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "http_test.db", seed_demo_data=True)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Health endpoint
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            # 2. MCP initialize
            init = await _mcp_rpc(
                client,
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-client", "version": "1.0.0"},
                },
                req_id=1,
            )
            assert "result" in init
            assert init["result"]["serverInfo"]["name"] == "travel-planner-users"

            # 3. tools/list
            tools_resp = await _mcp_rpc(client, "tools/list", {}, req_id=2)
            tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
            assert tool_names == {
                "get_user_profile",
                "upsert_user_preferences",
                "list_saved_trips",
                "save_itinerary",
                "delete_saved_trip",
            }

            # 4. get_user_profile (found & not_found)
            alice_resp = await _mcp_rpc(
                client,
                "tools/call",
                {"name": "get_user_profile", "arguments": {"user_id": "demo_alice"}},
                req_id=3,
            )
            alice_data = _extract_tool_json(alice_resp)
            assert alice_data["status"] == "success"
            assert alice_data["profile"]["preferences"]["home_airport"] == "SFO"

            missing_resp = await _mcp_rpc(
                client,
                "tools/call",
                {"name": "get_user_profile", "arguments": {"user_id": "nobody"}},
                req_id=4,
            )
            assert _extract_tool_json(missing_resp)["status"] == "not_found"

            # 5. save_itinerary (error case: bad date order)
            bad_trip_resp = await _mcp_rpc(
                client,
                "tools/call",
                {
                    "name": "save_itinerary",
                    "arguments": {
                        "user_id": "demo_alice",
                        "title": "Bad Dates",
                        "destinations": ["Paris"],
                        "start_date": "2026-06-10",
                        "end_date": "2026-06-05",
                        "travelers": 1,
                        "total_estimated_cost_usd": 900.0,
                        "summary": "Invalid range.",
                    },
                },
                req_id=5,
            )
            assert _extract_tool_json(bad_trip_resp)["status"] == "error"

            # 6. save_itinerary (happy path) + list_saved_trips
            save_resp = await _mcp_rpc(
                client,
                "tools/call",
                {
                    "name": "save_itinerary",
                    "arguments": {
                        "user_id": "demo_alice",
                        "title": "Lisbon Weekend",
                        "destinations": ["Lisbon"],
                        "start_date": "2026-07-10",
                        "end_date": "2026-07-12",
                        "travelers": 2,
                        "total_estimated_cost_usd": 1150.0,
                        "summary": "Relaxed weekend in Alfama and Belém.",
                    },
                },
                req_id=6,
            )
            save_data = _extract_tool_json(save_resp)
            assert save_data["status"] == "success"
            trip_id = save_data["trip"]["trip_id"]

            list_resp = await _mcp_rpc(
                client,
                "tools/call",
                {"name": "list_saved_trips", "arguments": {"user_id": "demo_alice"}},
                req_id=7,
            )
            list_data = _extract_tool_json(list_resp)
            assert list_data["status"] == "success"
            assert list_data["count"] == 1
            assert list_data["trips"][0]["trip_id"] == trip_id
