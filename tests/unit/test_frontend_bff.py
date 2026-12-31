"""Unit tests for the Cloud Run React + Vite Frontend BFF proxy."""

from __future__ import annotations

import httpx
import pytest

from frontend.server import _extract_chunks_from_adk_event, create_frontend_app


@pytest.mark.asyncio
async def test_frontend_health_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_ENGINE_RESOURCE_NAME", raising=False)
    app = create_frontend_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["backend_mode"] == "adk_http"

        # Empty message rejected by Pydantic
        bad = await client.post(
            "/api/chat", json={"user_id": "demo_alice", "message": ""}
        )
        assert bad.status_code == 422

    # Agent Engine mode detected when resource name is set
    monkeypatch.setenv(
        "AGENT_ENGINE_RESOURCE_NAME",
        "projects/demo/locations/us-east1/reasoningEngines/12345",
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp2 = await client.get("/api/health")
        assert resp2.json()["backend_mode"] == "agent_engine"


def test_extract_chunks_handles_text_and_hitl_request_input() -> None:
    text_event = {
        "author": "quick_qa_agent",
        "content": {"parts": [{"text": "Kyoto in May is 15-24 C."}]},
    }
    chunks = _extract_chunks_from_adk_event(text_event, session_id="sess-1")
    assert chunks == [
        {
            "type": "text",
            "author": "quick_qa_agent",
            "text": "Kyoto in May is 15-24 C.",
            "session_id": "sess-1",
        }
    ]

    hitl_event = {
        "author": "approval_checkpoint",
        "actions": {
            "requestedInputs": {
                "approve_itinerary": {"message": "Approve Tokyo trip ($2,800)?"}
            }
        },
    }
    hitl_chunks = _extract_chunks_from_adk_event(hitl_event, session_id="sess-1")
    assert hitl_chunks == [
        {
            "type": "hitl",
            "author": "approval_checkpoint",
            "interrupt_id": "approve_itinerary",
            "text": "Approve Tokyo trip ($2,800)?",
            "session_id": "sess-1",
        }
    ]
