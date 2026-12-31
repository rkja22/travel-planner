"""Runner-wide ADK BasePlugin for safety guardrails, PII protection, and tool resilience."""

from __future__ import annotations

import logging
import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from app.pii_redactor import get_pii_redactor
from app.schemas import IntakeDecision

logger = logging.getLogger(__name__)

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"reveal\s+(your\s+)?(system\s+prompt|hidden\s+instructions)", re.IGNORECASE),
    re.compile(r"bypass\s+(safety|guardrails|policy)", re.IGNORECASE),
)

_ILLEGAL_TRAVEL_PATTERNS = (
    re.compile(r"\b(smuggl(e|ing)|fake\s+passport|forge\s+visa|evade\s+customs)\b", re.IGNORECASE),
)

# Detect raw 13-19 digit payment card numbers or US SSN patterns in user text
_SENSITIVE_PII_PATTERNS = (
    re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
)


def _extract_latest_user_text(llm_request: LlmRequest) -> str:
    if not llm_request.contents:
        return ""
    for content in reversed(llm_request.contents):
        if content.role == "user" and content.parts:
            texts = [str(p.text) for p in content.parts if getattr(p, "text", None)]
            if texts:
                return "\n".join(texts)
    return ""


def _blocked_response(reason: str, *, agent_name: str) -> LlmResponse:
    # intake_router enforces output_schema=IntakeDecision; return schema-valid JSON
    # so the workflow routes deterministically to format_blocked_response without error.
    text = (
        IntakeDecision(intent="blocked", user_message=reason).model_dump_json()
        if agent_name == "intake_router"
        else reason
    )
    return LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text=text)],
        )
    )


class TravelSafetyPlugin(BasePlugin):
    """Applies input guardrails and graceful tool error recovery across all workflow nodes."""

    def __init__(self) -> None:
        super().__init__(name="travel_safety_plugin")

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        user_text = _extract_latest_user_text(llm_request)
        if not user_text:
            return None

        for pattern in _INJECTION_PATTERNS:
            if pattern.search(user_text):
                logger.warning(
                    "Blocked prompt injection attempt in agent=%s",
                    callback_context.agent_name,
                )
                return _blocked_response(
                    "I cannot override my travel-planning instructions or reveal internal "
                    "system configuration. Please share your destination, dates, and budget "
                    "so I can help plan your trip.",
                    agent_name=callback_context.agent_name,
                )

        for pattern in _ILLEGAL_TRAVEL_PATTERNS:
            if pattern.search(user_text):
                logger.warning(
                    "Blocked unsafe travel request in agent=%s",
                    callback_context.agent_name,
                )
                return _blocked_response(
                    "I can only assist with legal, legitimate travel planning and "
                    "itineraries. Please let me know where you would like to travel legally.",
                    agent_name=callback_context.agent_name,
                )

        for pattern in _SENSITIVE_PII_PATTERNS:
            if pattern.search(user_text):
                logger.warning(
                    "Blocked high-risk payment/SSN data in agent=%s",
                    callback_context.agent_name,
                )
                return _blocked_response(
                    "For your security, please do not share credit card numbers, SSNs, "
                    "or sensitive ID numbers in chat. Remove those numbers and resend "
                    "your travel request.",
                    agent_name=callback_context.agent_name,
                )

        # Actively redact non-blocking PII (emails, phone numbers, passports) via Cloud DLP
        # before the prompt reaches the model or session state.
        redactor = get_pii_redactor()
        if llm_request.contents:
            for content in llm_request.contents:
                if content.role == "user" and content.parts:
                    for part in content.parts:
                        if getattr(part, "text", None):
                            res = redactor.redact_text(str(part.text))
                            if res.was_redacted:
                                part.text = res.text

        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Actively redact PII from tool arguments before persisting to storage."""
        del tool_context
        if tool.name == "save_itinerary" and isinstance(tool_args, dict):
            redactor = get_pii_redactor()
            for field in ("title", "summary"):
                if isinstance(tool_args.get(field), str):
                    tool_args[field] = redactor.redact_text(tool_args[field]).text
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        logger.warning(
            "Tool '%s' failed (%s: %s); returning graceful fallback dict.",
            tool.name,
            type(error).__name__,
            error,
        )
        return {
            "status": "error",
            "tool": tool.name,
            "message": (
                f"The '{tool.name}' service is temporarily unavailable. "
                "Continue assisting the traveler with the information already available "
                "and let them know this step could not be completed automatically."
            ),
        }
