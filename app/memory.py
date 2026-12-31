"""Session state initialization and Vertex AI Memory Bank persistence callbacks."""

from __future__ import annotations

import logging

from google.adk.agents.callback_context import CallbackContext

logger = logging.getLogger(__name__)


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
    """Persist completed session turns to Vertex AI Memory Bank (or local memory store).

    Fails soft so transient memory-service issues never break the traveler's response.
    """
    try:
        await callback_context.add_session_to_memory()
    except ValueError as exc:
        # Raised when a test runner has no memory_service configured.
        logger.debug("Skipping memory persistence (no memory service): %s", exc)
    except Exception as exc:
        logger.warning("Failed to persist session to Memory Bank: %s", exc)
