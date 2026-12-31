"""FastMCP Streamable HTTP server for user profiles and saved travel itineraries.

Designed to run locally (http://127.0.0.1:8001/mcp) or as a private Cloud Run
service backed by SQLite (configurable via SQLITE_DB_PATH, e.g. a GCS FUSE
volume mount in Cloud Run).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from mcp_server.db import UserTripStore
from mcp_server.models import ItineraryInput

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path(
    os.getenv("SQLITE_DB_PATH", str(Path(__file__).resolve().parent / "data" / "travel_planner.db"))
)


def create_mcp_server(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    seed_demo_data: bool = True,
) -> tuple[FastMCP, UserTripStore]:
    """Create a configured FastMCP instance and its underlying SQLite store."""
    store = UserTripStore(db_path=db_path, seed_demo_data=seed_demo_data)
    mcp = FastMCP(
        name="travel-planner-users",
        instructions=(
            "Manages traveler profiles, persistent travel preferences, and saved "
            "itineraries in SQLite. Always check get_user_profile before planning "
            "a trip, and only call save_itinerary after explicit user approval."
        ),
        stateless_http=True,
        json_response=True,
        streamable_http_path="/mcp",
        # Cloud Run terminates TLS and validates Host headers at the Google Frontend;
        # disabling local-only DNS rebinding protection allows *.run.app and ASGI tests.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )

    @mcp.tool()
    def get_user_profile(user_id: str) -> dict[str, Any]:
        """Look up a traveler's profile, home airport, loyalty programs, and preferences."""
        if not user_id or not user_id.strip():
            return {
                "status": "error",
                "message": "user_id is required and cannot be empty.",
            }

        profile = store.get_user_profile(user_id)
        if profile is None:
            return {
                "status": "not_found",
                "user_id": user_id.strip(),
                "message": (
                    f"No profile found for user '{user_id.strip()}'. Ask the user for "
                    "their travel preferences or call upsert_user_preferences to create one."
                ),
            }

        return {
            "status": "success",
            "profile": profile.model_dump(),
        }

    @mcp.tool()
    def upsert_user_preferences(
        user_id: str,
        display_name: str | None = None,
        email: str | None = None,
        home_airport: str | None = None,
        dietary_restrictions: list[str] | None = None,
        travel_pace: str | None = None,
        hotel_style: str | None = None,
        loyalty_programs: list[str] | None = None,
        typical_budget_usd: float | None = None,
        interests: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create or update a traveler's profile and merge any provided preferences."""
        if not user_id or not user_id.strip():
            return {
                "status": "error",
                "message": "user_id is required and cannot be empty.",
            }

        updates: dict[str, Any] = {
            k: v
            for k, v in {
                "home_airport": home_airport,
                "dietary_restrictions": dietary_restrictions,
                "travel_pace": travel_pace,
                "hotel_style": hotel_style,
                "loyalty_programs": loyalty_programs,
                "typical_budget_usd": typical_budget_usd,
                "interests": interests,
            }.items()
            if v is not None
        }

        try:
            profile = store.upsert_user_preferences(
                user_id=user_id,
                display_name=display_name,
                email=email,
                preference_updates=updates,
            )
        except (ValidationError, ValueError) as exc:
            return {
                "status": "error",
                "message": f"Invalid preference input: {exc}",
            }

        return {
            "status": "success",
            "profile": profile.model_dump(),
        }

    @mcp.tool()
    def list_saved_trips(user_id: str, limit: int = 10) -> dict[str, Any]:
        """List previously saved itineraries for a traveler, newest first."""
        if not user_id or not user_id.strip():
            return {
                "status": "error",
                "message": "user_id is required and cannot be empty.",
            }

        trips = store.list_saved_trips(user_id, limit=limit)
        if not trips:
            return {
                "status": "empty",
                "user_id": user_id.strip(),
                "trips": [],
                "message": "No saved trips found for this traveler yet.",
            }

        return {
            "status": "success",
            "user_id": user_id.strip(),
            "count": len(trips),
            "trips": [trip.model_dump() for trip in trips],
        }

    @mcp.tool()
    def save_itinerary(
        user_id: str,
        title: str,
        destinations: list[str],
        start_date: str,
        end_date: str,
        travelers: int,
        total_estimated_cost_usd: float,
        summary: str,
        days: list[dict[str, Any]] | None = None,
        currency: str = "USD",
    ) -> dict[str, Any]:
        """Persist an approved travel itinerary to the user's trip history."""
        if not user_id or not user_id.strip():
            return {
                "status": "error",
                "message": "user_id is required and cannot be empty.",
            }

        try:
            payload = ItineraryInput(
                title=title,
                destinations=destinations,
                start_date=start_date,
                end_date=end_date,
                travelers=travelers,
                total_estimated_cost_usd=total_estimated_cost_usd,
                currency=currency,
                summary=summary,
                days=days or [],
            )
            saved = store.save_itinerary(user_id=user_id, itinerary=payload)
        except (ValidationError, ValueError) as exc:
            return {
                "status": "error",
                "message": f"Invalid itinerary payload: {exc}",
            }

        return {
            "status": "success",
            "trip": saved.model_dump(),
        }

    @mcp.tool()
    def delete_saved_trip(user_id: str, trip_id: str) -> dict[str, Any]:
        """Delete a saved itinerary by trip_id for the specified traveler."""
        if not user_id or not user_id.strip() or not trip_id or not trip_id.strip():
            return {
                "status": "error",
                "message": "Both user_id and trip_id are required.",
            }

        deleted = store.delete_saved_trip(user_id=user_id, trip_id=trip_id)
        if not deleted:
            return {
                "status": "not_found",
                "message": f"Trip '{trip_id.strip()}' was not found for user '{user_id.strip()}'.",
            }

        return {
            "status": "success",
            "deleted_trip_id": trip_id.strip(),
        }

    @mcp.resource("user://{user_id}/profile")
    def read_user_profile_resource(user_id: str) -> str:
        """Read-only MCP resource returning a JSON traveler profile."""
        profile = store.get_user_profile(user_id)
        if profile is None:
            return json.dumps({"status": "not_found", "user_id": user_id})
        return profile.model_dump_json(indent=2)

    return mcp, store


def create_app(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    seed_demo_data: bool = True,
) -> Starlette:
    """Create the ASGI Starlette app serving /health and MCP Streamable HTTP at /mcp."""
    mcp, store = create_mcp_server(db_path=db_path, seed_demo_data=seed_demo_data)
    mcp_http_app = mcp.streamable_http_app()

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "travel-planner-mcp",
                "db_exists": store.db_path.exists(),
            }
        )

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield

    return Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Mount("/", app=mcp_http_app),
        ],
        lifespan=lifespan,
    )


app = create_app()


def main() -> None:
    """Run the MCP server with Uvicorn."""
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8001"))
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    logger.info("Starting Travel Planner MCP server on %s:%s", host, port)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
