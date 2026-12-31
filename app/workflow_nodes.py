"""Deterministic ADK 2.0 Graph Workflow nodes (routing, validation, HITL checkpoint)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import node

from app.schemas import IntakeDecision, TripItinerary

MAX_BUDGET_REVISIONS = 2
_PACE_ACTIVITY_LIMITS: dict[str, int] = {
    "relaxed": 4,
    "moderate": 6,
    "fast": 8,
}


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


@node(name="route_after_intake")
def route_after_intake(ctx: Context, node_input: Any) -> Event:
    """Deterministically route the workflow based on IntakeDecision and persist state."""
    raw = _as_dict(node_input)
    decision = IntakeDecision.model_validate(raw) if raw else IntakeDecision(intent="quick_qa")

    state_updates: dict[str, Any] = {
        "user:id": decision.user_id,
        "trip_request": decision.model_dump(),
        "revision_count": 0,
        "validation_feedback": "",
    }
    return Event(
        output=decision.model_dump(),
        route=decision.intent,
        state=state_updates,
    )


@node(name="validate_itinerary")
def validate_itinerary(ctx: Context, node_input: Any) -> Event:
    """Deterministic Python validator for budget, dates, destinations, and daily pacing.

    Routes to 'revise' if constraints fail and revision_count < MAX_BUDGET_REVISIONS,
    otherwise routes to 'approve'.
    """
    raw = _as_dict(node_input)
    itinerary = TripItinerary.model_validate(raw)

    trip_request = _as_dict(ctx.state.get("trip_request"))
    revision_count = int(ctx.state.get("revision_count", 0))
    pace = str(trip_request.get("travel_pace", "moderate"))
    requested_destinations = [
        str(d).strip().lower() for d in trip_request.get("destinations", []) if str(d).strip()
    ]

    violations: list[str] = []

    # 1. Recompute itemized total deterministically (never trust LLM arithmetic blindly)
    computed_total = round(
        itinerary.flight_cost_usd
        + itinerary.hotel_cost_usd
        + itinerary.activities_food_cost_usd,
        2,
    )
    if itinerary.budget_usd > 0 and computed_total > itinerary.budget_usd:
        overage = round(computed_total - itinerary.budget_usd, 2)
        violations.append(
            f"Computed total (${computed_total:.2f}) exceeds budget (${itinerary.budget_usd:.2f}) "
            f"by ${overage:.2f}. Choose a lower-cost hotel or flight tier."
        )

    # 2. Validate date order
    try:
        start_dt = date.fromisoformat(itinerary.start_date)
        end_dt = date.fromisoformat(itinerary.end_date)
        if end_dt < start_dt:
            violations.append(
                f"end_date ({itinerary.end_date}) is earlier than start_date ({itinerary.start_date})."
            )
    except ValueError:
        violations.append("Dates must be valid YYYY-MM-DD strings.")

    # 3. Validate daily pacing
    max_activities = _PACE_ACTIVITY_LIMITS.get(pace, 6)
    for day in itinerary.days:
        if len(day.activities) > max_activities:
            violations.append(
                f"Day {day.day_number} has {len(day.activities)} activities, exceeding "
                f"the '{pace}' pace limit of {max_activities}."
            )

    # 4. Validate requested destinations are covered
    itinerary_cities_text = " ".join(
        [*itinerary.destinations, *(d.city for d in itinerary.days)]
    ).lower()
    for dest in requested_destinations:
        if dest not in itinerary_cities_text:
            violations.append(f"Requested destination '{dest}' is missing from the itinerary.")

    updated_itinerary = itinerary.model_copy(update={"total_estimated_cost_usd": computed_total})
    itinerary_dict = updated_itinerary.model_dump()

    if violations and revision_count < MAX_BUDGET_REVISIONS:
        feedback = "Please revise the itinerary to fix: " + " | ".join(violations)
        return Event(
            output={
                "status": "revise",
                "itinerary": itinerary_dict,
                "violations": violations,
                "feedback": feedback,
            },
            route="revise",
            state={
                "revision_count": revision_count + 1,
                "validation_feedback": feedback,
                "latest_itinerary": itinerary_dict,
            },
        )

    return Event(
        output={
            "status": "approved_for_review",
            "itinerary": itinerary_dict,
            "violations": violations,
            "computed_total_usd": computed_total,
        },
        route="approve",
        state={
            "latest_itinerary": itinerary_dict,
            "validation_violations": violations,
        },
    )


def _format_itinerary_preview(itinerary: dict[str, Any], violations: list[str]) -> str:
    lines = [
        f"### {itinerary.get('title', 'Draft Trip Itinerary')}",
        f"**Destinations:** {', '.join(itinerary.get('destinations', []))}",
        f"**Dates:** {itinerary.get('start_date')} to {itinerary.get('end_date')} "
        f"({itinerary.get('travelers', 1)} traveler(s))",
        (
            f"**Estimated Total:** ${itinerary.get('total_estimated_cost_usd', 0):,.2f} "
            f"(Flights: ${itinerary.get('flight_cost_usd', 0):,.2f} | "
            f"Hotels: ${itinerary.get('hotel_cost_usd', 0):,.2f} | "
            f"Activities & Food: ${itinerary.get('activities_food_cost_usd', 0):,.2f})"
        ),
        "",
        itinerary.get("summary", ""),
    ]
    days = itinerary.get("days", [])
    if days:
        lines.append("")
        for day in days:
            lines.append(
                f"- **Day {day.get('day_number')} ({day.get('date')} — {day.get('city')}):** "
                f"{day.get('theme')} | Activities: {', '.join(day.get('activities', []))}"
            )
    if violations:
        lines.append("")
        lines.append("**Validation Notes:** " + " ; ".join(violations))
    lines.append("")
    lines.append(
        "Would you like me to save this itinerary to your traveler profile? "
        "Reply **approve** to save or **cancel** to discard."
    )
    return "\n".join(lines)


@node(name="approval_checkpoint", rerun_on_resume=True)
async def approval_checkpoint(ctx: Context, node_input: Any) -> AsyncIterator[Event | RequestInput]:
    """Human-in-the-Loop (HITL) checkpoint pausing before persisting to MCP."""
    payload = _as_dict(node_input)
    itinerary = _as_dict(payload.get("itinerary") or ctx.state.get("latest_itinerary"))
    violations = list(payload.get("violations") or ctx.state.get("validation_violations") or [])

    if "approve_itinerary" not in ctx.resume_inputs:
        preview = _format_itinerary_preview(itinerary, violations)
        yield Event(message=preview)
        yield RequestInput(
            interrupt_id="approve_itinerary",
            message=preview,
            payload={
                "action": "save_itinerary",
                "title": itinerary.get("title", ""),
                "total_estimated_cost_usd": itinerary.get("total_estimated_cost_usd", 0),
            },
        )
        return

    decision = ctx.resume_inputs["approve_itinerary"]
    approved = False
    if isinstance(decision, bool):
        approved = decision
    elif isinstance(decision, dict):
        approved = bool(decision.get("approved") or decision.get("confirmed"))
    else:
        text = str(decision).strip().lower()
        approved = any(tok in text for tok in ("approve", "yes", "confirm", "save", "ok"))

    if approved:
        yield Event(
            output=itinerary,
            route="save",
            state={"hitl_approved": True},
        )
    else:
        yield Event(
            output={"status": "cancelled", "title": itinerary.get("title", "")},
            route="cancelled",
            state={"hitl_approved": False},
        )


@node(name="format_blocked_response")
def format_blocked_response(node_input: Any) -> Any:
    """Emit a clean user-facing refusal when TravelSafetyPlugin blocks a request."""
    payload = _as_dict(node_input)
    msg = str(
        payload.get("user_message")
        or "I cannot process that request. Please share your travel destination, dates, and budget."
    )
    yield Event(message=msg)
    yield Event(output={"status": "blocked", "message": msg})


@node(name="format_cancelled_response")
def format_cancelled_response(node_input: Any) -> Any:
    """Emit a user-facing message when the traveler declines saving the itinerary."""
    payload = _as_dict(node_input)
    title = payload.get("title") or "your draft itinerary"
    msg = (
        f"No problem — I have discarded **{title}** without saving it to your profile. "
        "Let me know if you'd like to adjust the dates, destinations, or budget and try again!"
    )
    yield Event(message=msg)
    yield Event(output={"status": "cancelled", "message": msg})
