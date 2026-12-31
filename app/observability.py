"""OpenTelemetry span enrichment and structured logging plugin for Travel Planner."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from opentelemetry import trace

logger = logging.getLogger("travel_planner.observability")


def _active_trace_id() -> str:
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx and ctx.is_valid:
        return format(ctx.trace_id, "032x")
    return ""


class TravelObservabilityPlugin(BasePlugin):
    """Adds domain-specific OpenTelemetry span attributes and structured JSON logs.

    Complements ADK's built-in OTLP exporter (``otel_to_cloud``) and
    ``BigQueryAgentAnalyticsPlugin`` by tagging spans with travel domain context
    (user_id, destinations, budget_usd, revision_count, tool latency & status).
    """

    def __init__(self) -> None:
        super().__init__(name="travel_observability_plugin")
        self._tool_starts: dict[int, float] = {}

    def _enrich_span_from_state(self, state: Any, *, agent_name: str) -> None:
        span = trace.get_current_span()
        if not span or not span.is_recording():
            return

        span.set_attribute("travel.agent_name", agent_name)
        if not hasattr(state, "get"):
            return

        user_id = state.get("user:id")
        if user_id:
            span.set_attribute("travel.user_id", str(user_id))

        revision_count = state.get("revision_count")
        if revision_count is not None:
            span.set_attribute("travel.revision_count", int(revision_count))

        trip_req = state.get("trip_request")
        if isinstance(trip_req, dict):
            destinations = trip_req.get("destinations")
            if isinstance(destinations, list) and destinations:
                span.set_attribute(
                    "travel.destinations", ",".join(str(d) for d in destinations)
                )
            budget = trip_req.get("budget_usd")
            if budget is not None:
                span.set_attribute("travel.budget_usd", float(budget))

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> None:
        del llm_request
        self._enrich_span_from_state(
            callback_context.state, agent_name=callback_context.agent_name
        )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> None:
        del tool_args
        self._tool_starts[id(tool_context)] = time.perf_counter()
        span = trace.get_current_span()
        if span and span.is_recording():
            span.set_attribute("travel.tool_name", tool.name)
            self._enrich_span_from_state(
                tool_context.state, agent_name=tool_context.agent_name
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
            span.set_attribute("travel.tool_status", str(status))
            span.set_attribute("travel.tool_duration_ms", duration_ms)

        logger.info(
            json.dumps(
                {
                    "event": "tool_executed",
                    "agent": tool_context.agent_name,
                    "tool": tool.name,
                    "status": str(status),
                    "duration_ms": duration_ms,
                    "trace_id": _active_trace_id(),
                }
            )
        )
        return None
