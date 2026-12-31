"""Unit tests for session state callbacks, Memory Bank service wiring, and compaction."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.adk.memory import (
    InMemoryMemoryService,
    SqliteMemoryService,
    VertexAiMemoryBankService,
)

from app.agent import app as travel_adk_app
from app.app_utils import services
from app.memory import (
    initialize_session_state_callback,
    save_session_to_memory_callback,
)


def test_app_has_events_compaction_config() -> None:
    cfg = travel_adk_app.events_compaction_config
    assert cfg is not None
    assert cfg.token_threshold == 32000
    assert cfg.event_retention_size == 5


def test_get_memory_service_default_and_sqlite_and_agent_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for var in (
        "MEMORY_SERVICE_URI",
        "GOOGLE_CLOUD_AGENT_ENGINE_ID",
        "GOOGLE_CLOUD_AGENT_ENGINE_LOCATION",
        "LOCAL_MEMORY_DB_PATH",
    ):
        monkeypatch.delenv(var, raising=False)

    # 1. Default -> InMemoryMemoryService
    services.get_memory_service.cache_clear()
    mem_default = services.get_memory_service()
    assert isinstance(mem_default, InMemoryMemoryService)

    # 2. Local persistent SQLite memory store
    sqlite_path = tmp_path / "memory.db"
    monkeypatch.setenv("LOCAL_MEMORY_DB_PATH", str(sqlite_path))
    services.get_memory_service.cache_clear()
    mem_sqlite = services.get_memory_service()
    assert isinstance(mem_sqlite, SqliteMemoryService)

    # 3. Vertex AI Agent Engine -> VertexAiMemoryBankService with regional location (not global)
    monkeypatch.delenv("LOCAL_MEMORY_DB_PATH", raising=False)
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "demo-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
    monkeypatch.setenv("GOOGLE_CLOUD_AGENT_ENGINE_ID", "1234567890")
    services.get_memory_service.cache_clear()
    mem_bank = services.get_memory_service()
    assert isinstance(mem_bank, VertexAiMemoryBankService)
    assert mem_bank._location == "us-east1"

    # Reset cache so later tests see clean state
    services.get_memory_service.cache_clear()


@pytest.mark.asyncio
async def test_session_state_and_memory_callbacks() -> None:
    state: dict[str, Any] = {"user:id": "demo_bob"}
    ctx = SimpleNamespace(state=state)
    await initialize_session_state_callback(ctx)  # type: ignore[arg-type]

    # Preserves existing user:id while initializing missing keys
    assert state["user:id"] == "demo_bob"
    assert state["trip_request"] == {}
    assert state["validation_feedback"] == ""
    assert state["revision_count"] == 0
    assert state["temp:turn_initialized"] is True

    # save_session_to_memory_callback calls add_session_to_memory
    called = {"count": 0}

    async def fake_add() -> None:
        called["count"] += 1

    await save_session_to_memory_callback(
        SimpleNamespace(add_session_to_memory=fake_add)  # type: ignore[arg-type]
    )
    assert called["count"] == 1

    # Fails soft when memory service raises ValueError
    async def missing_memory_service() -> None:
        raise ValueError("Memory service is not configured")

    await save_session_to_memory_callback(
        SimpleNamespace(add_session_to_memory=missing_memory_service)  # type: ignore[arg-type]
    )
