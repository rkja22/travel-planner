"""Session state initialization and Cloud DLP-redacted Vertex AI Memory Bank callbacks."""

from __future__ import annotations

import json
import logging
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from opentelemetry import trace

from app.pii_redactor import get_pii_redactor

logger = logging.getLogger("travel_planner.memory")


def _redact_session_events_in_place(callback_context: CallbackContext) -> tuple[int, str]:
    """Actively redact PII from session events via Cloud DLP before persisting to Memory Bank.

    Returns ``(redacted_parts_count, redaction_backend)``.
    """
    session: Any = getattr(callback_context, "session", None)
    events = getattr(session, "events", None) if session is not None else None
    if not events:
        return 0, "noop"

    redactor = get_pii_redactor()
    redacted_count = 0
    backend = "noop"

    for ev in events:
        content = getattr(ev, "content", None)
        parts = getattr(content, "parts", None) if content is not None else None
        if not parts:
            continue
        for part in parts:
            text = getattr(part, "text", None)
            if isinstance(text, str) and text.strip():
                res = redactor.redact_text(text)
                backend = res.backend
                if res.was_redacted:
                    part.text = res.text
                    redacted_count += 1

    return redacted_count, backend


async def initialize_session_state_callback(
    callback_context: CallbackContext,
) -> None:
    """Initialize required scoped session state keys before agent execution.

    Uses ADK state scopes:
    - ``user:`` for cross-session traveler metadata
    - unprefixed for active trip working state
    - ``temp:`` for single-invocation scratchpad flags
    """
    state = callback_context.state
    if "user:id" not in state:
        state["user:id"] = "demo_alice"
    if "trip_request" not in state:
        state["trip_request"] = {}
    if "validation_feedback" not in state:
        state["validation_feedback"] = ""
    if "revision_count" not in state:
        state["revision_count"] = 0
    state["temp:turn_initialized"] = True


async def save_session_to_memory_callback(
    callback_context: CallbackContext,
) -> None:
    """Actively redact PII via Cloud DLP, then persist the session to Vertex AI Memory Bank.

    Fails soft so transient memory-service issues never break the traveler's response.
    """
    redacted_count, backend = _redact_session_events_in_place(callback_context)
    span = trace.get_current_span()
    if span and span.is_recording():
        span.set_attribute("travel.pii_redacted_before_storage", redacted_count > 0)
        span.set_attribute("travel.pii_redaction_backend", backend)

    try:
        await callback_context.add_session_to_memory()
        logger.info(
            json.dumps(
                {
                    "event": "memory_persisted",
                    "pii_redacted_parts": redacted_count,
                    "redaction_backend": backend,
                }
            )
        )
    except ValueError as exc:
        # Raised when a test runner has no memory_service configured.
        logger.debug("Skipping memory persistence (no memory service): %s", exc)
    except Exception as exc:
        logger.warning("Failed to persist session to Memory Bank: %s", exc)
