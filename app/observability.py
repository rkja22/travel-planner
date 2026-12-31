"""OpenTelemetry span enrichment and structured JSON intent/outcome logging plugin."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from opentelemetry import trace

from app.pii_redactor import get_pii_redactor

logger = logging.getLogger("travel_planner.observability")


def _active_trace_id() -> str:
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx and ctx.is_valid:
        return format(ctx.trace_id, "032x")
    return ""


def _emit_structured_log(
    *,
    event: str,
    agent: str,
    severity: str = "INFO",
    **fields: Any,
) -> None:
    """Emit a single-line structured JSON log with DLP-redacted fields and trace_id."""
    redactor = get_pii_redactor()
    sanitized_fields = redactor.redact_value(fields)
    payload = {
        "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "severity": severity,
        "event": event,
        "agent": agent,
        "trace_id": _active_trace_id(),
        **sanitized_fields,
    }
    level = getattr(logging, severity.upper(), logging.INFO)
    logger.log(level, json.dumps(payload, default=str))


class TravelObservabilityPlugin(BasePlugin):
    """Logs explicit pre-execution intent & outcomes and enriches OTel spans.

    Complements ADK's built-in OTLP exporter (``otel_to_cloud``) and
    ``BigQueryAgentAnalyticsPlugin`` by:
    1. Tagging active OTel spans with travel domain attributes (``user_id``,
       ``destinations``, ``budget_usd``, ``revision_count``, ``tool_duration_ms``).
    2. Emitting structured JSON ``model_intent`` and ``tool_intent`` logs BEFORE
       execution (with Cloud DLP PII redaction on arguments).
    3. Emitting structured JSON ``tool_outcome`` and ``tool_error`` logs AFTER
       execution for full intent-to-outcome correlation.
    """

    def __init__(self) -> None:
        super().__init__(name="travel_observability_plugin")
        self._tool_starts: dict[int, float] = {}

    def _enrich_span_from_state(self, state: Any, *, agent_name: str) -> dict[str, Any]:
        span = trace.get_current_span()
        summary: dict[str, Any] = {}
        recording = bool(span and span.is_recording())

        if recording:
            span.set_attribute("travel.agent_name", agent_name)
        if not hasattr(state, "get"):
            return summary

        user_id = state.get("user:id")
        if user_id:
            summary["user_id"] = str(user_id)
            if recording:
                span.set_attribute("travel.user_id", str(user_id))

        revision_count = state.get("revision_count")
        if revision_count is not None:
            summary["revision_count"] = int(revision_count)
            if recording:
                span.set_attribute("travel.revision_count", int(revision_count))

        trip_req = state.get("trip_request")
        if isinstance(trip_req, dict):
            destinations = trip_req.get("destinations")
            if isinstance(destinations, list) and destinations:
                dest_csv = ",".join(str(d) for d in destinations)
                summary["destinations"] = dest_csv
                if recording:
                    span.set_attribute("travel.destinations", dest_csv)
            budget = trip_req.get("budget_usd")
            if budget is not None:
                summary["budget_usd"] = float(budget)
                if recording:
                    span.set_attribute("travel.budget_usd", float(budget))

        return summary

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> None:
        state_summary = self._enrich_span_from_state(
            callback_context.state, agent_name=callback_context.agent_name
        )
        _emit_structured_log(
            event="model_intent",
            agent=callback_context.agent_name,
            model=getattr(llm_request, "model", ""),
            message_count=len(llm_request.contents or []),
            **state_summary,
        )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> None:
        self._tool_starts[id(tool_context)] = time.perf_counter()
        state_summary = self._enrich_span_from_state(
            tool_context.state, agent_name=tool_context.agent_name
        )
        span = trace.get_current_span()
        if span and span.is_recording():
            span.set_attribute("travel.tool_name", tool.name)
            span.set_attribute("travel.tool_phase", "intent")

        _emit_structured_log(
            event="tool_intent",
            agent=tool_context.agent_name,
            tool=tool.name,
            tool_args=tool_args,
            **state_summary,
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> None:
        del tool_args
        start = self._tool_starts.pop(id(tool_context), None)
        duration_ms = round((time.perf_counter() - start) * 1000, 2) if start else 0.0
        status = result.get("status", "ok") if isinstance(result, dict) else "ok"

        span = trace.get_current_span()
        if span and span.is_recording():
            span.set_attribute("travel.tool_name", tool.name)
            span.set_attribute("travel.tool_phase", "outcome")
            span.set_attribute("travel.tool_status", str(status))
            span.set_attribute("travel.tool_duration_ms", duration_ms)

        _emit_structured_log(
            event="tool_outcome",
            agent=tool_context.agent_name,
            tool=tool.name,
            status=str(status),
            duration_ms=duration_ms,
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> None:
        del tool_args
        start = self._tool_starts.pop(id(tool_context), None)
        duration_ms = round((time.perf_counter() - start) * 1000, 2) if start else 0.0
        _emit_structured_log(
            event="tool_error",
            severity="WARNING",
            agent=tool_context.agent_name,
            tool=tool.name,
            error_type=type(error).__name__,
            duration_ms=duration_ms,
        )
        return None
