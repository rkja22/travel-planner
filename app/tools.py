"""Deterministic travel sandbox tools, MCP Toolset factory, and Search AgentTool.

Every function tool returns structured dictionaries on bad input, missing data,
or no-match conditions so the LLM can explain or recover without crashing the run.
"""

from __future__ import annotations

import hashlib
import os
from datetime import date
from typing import Any

from google.adk.agents import Agent
from google.adk.models import Gemini
from google.adk.tools import AgentTool, google_search
from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import (
    StreamableHTTPConnectionParams,
)
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.id_token import fetch_id_token

_CITY_FLIGHT_BASES: dict[str, tuple[str, float]] = {
    "tokyo": ("HND", 620.0),
    "kyoto": ("KIX", 650.0),
    "osaka": ("KIX", 640.0),
    "lisbon": ("LIS", 480.0),
    "paris": ("CDG", 510.0),
    "london": ("LHR", 490.0),
    "rome": ("FCO", 530.0),
    "bangkok": ("BKK", 590.0),
    "singapore": ("SIN", 640.0),
    "new york": ("JFK", 280.0),
    "san francisco": ("SFO", 260.0),
    "barcelona": ("BCN", 500.0),
    "seoul": ("ICN", 610.0),
    "zurich": ("ZRH", 560.0),
}

_HOTEL_CATALOG: dict[str, list[dict[str, Any]]] = {
    "tokyo": [
        {
            "name": "Trunk Hotel Yoyogi Park",
            "neighborhood": "Shibuya / Tomigaya",
            "style": "boutique",
            "nightly_rate_usd": 240.0,
            "rating": 4.7,
        },
        {
            "name": "Hotel Gracery Shinjuku",
            "neighborhood": "Shinjuku",
            "style": "modern",
            "nightly_rate_usd": 165.0,
            "rating": 4.4,
        },
        {
            "name": "Kaisu Boutique Hostel & Rooms",
            "neighborhood": "Akasaka",
            "style": "budget",
            "nightly_rate_usd": 95.0,
            "rating": 4.5,
        },
    ],
    "kyoto": [
        {
            "name": "The Mitsui Kyoto Heritage Annex",
            "neighborhood": "Nakagyo / Nijo Castle",
            "style": "luxury",
            "nightly_rate_usd": 360.0,
            "rating": 4.9,
        },
        {
            "name": "Hotel Kanra Kyoto",
            "neighborhood": "Gojo",
            "style": "boutique",
            "nightly_rate_usd": 195.0,
            "rating": 4.7,
        },
        {
            "name": "Piece Hostel Sanjo Private Suite",
            "neighborhood": "Central Kyoto",
            "style": "budget",
            "nightly_rate_usd": 105.0,
            "rating": 4.6,
        },
    ],
    "lisbon": [
        {
            "name": "AlmaLusa Baixa/Chiado",
            "neighborhood": "Baixa",
            "style": "boutique",
            "nightly_rate_usd": 175.0,
            "rating": 4.7,
        },
        {
            "name": "Browns Central Hotel",
            "neighborhood": "Baixa",
            "style": "modern",
            "nightly_rate_usd": 135.0,
            "rating": 4.5,
        },
        {
            "name": "Alfama Terrace Guesthouse",
            "neighborhood": "Alfama",
            "style": "budget",
            "nightly_rate_usd": 90.0,
            "rating": 4.4,
        },
    ],
    "paris": [
        {
            "name": "Hotel Grand Powers",
            "neighborhood": "8th Arrondissement",
            "style": "boutique",
            "nightly_rate_usd": 260.0,
            "rating": 4.8,
        },
        {
            "name": "CitizenM Paris Gare de Lyon",
            "neighborhood": "12th Arrondissement",
            "style": "modern",
            "nightly_rate_usd": 160.0,
            "rating": 4.5,
        },
        {
            "name": "Hotel Marais Bastille",
            "neighborhood": "Le Marais",
            "style": "budget",
            "nightly_rate_usd": 115.0,
            "rating": 4.3,
        },
    ],
}

_SEASONAL_WEATHER: dict[int, tuple[str, int, int, str]] = {
    1: ("Cool & crisp", 4, 12, "Pack a warm coat, layers, and comfortable walking shoes."),
    2: ("Cool with occasional showers", 5, 13, "Bring a compact umbrella and layered outerwear."),
    3: ("Mild early spring", 9, 17, "Light jacket, breathable layers, and walking shoes."),
    4: ("Pleasant spring", 12, 20, "Light cardigan or trench coat; comfortable daytime temps."),
    5: ("Warm late spring", 15, 24, "Breathable layers, sunglasses, and a light rain shell."),
    6: ("Warm early summer", 19, 27, "Light fabrics, sunscreen, and a compact umbrella."),
    7: ("Hot & sunny", 23, 32, "Sun protection, breathable clothing, and hydration."),
    8: ("Hot & humid", 24, 33, "Light cotton/linen attire, hat, and refillable water bottle."),
    9: ("Warm early autumn", 20, 27, "Light layers for warm days and cooler evenings."),
    10: ("Crisp autumn", 14, 21, "Sweater or light jacket; ideal sightseeing weather."),
    11: ("Cool late autumn", 9, 16, "Medium jacket, scarf, and comfortable waterproof shoes."),
    12: ("Chilly winter", 5, 12, "Warm coat, scarf, and thermal base layers."),
}


def _parse_iso_date(value: str, field_name: str) -> tuple[date | None, dict[str, Any] | None]:
    try:
        return date.fromisoformat(value.strip()), None
    except ValueError:
        return None, {
            "status": "error",
            "message": f"Invalid {field_name} '{value}'. Use YYYY-MM-DD format.",
        }


def _stable_offset(seed_text: str, span: int) -> int:
    digest = hashlib.sha256(seed_text.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % span


def search_flights(
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
    passengers: int = 1,
    max_price_usd: float | None = None,
) -> dict[str, Any]:
    """Search round-trip flight options between origin and destination.

    Args:
        origin: Departure city or IATA airport code (e.g., SFO, JFK).
        destination: Arrival city or IATA airport code (e.g., Tokyo, HND, Lisbon).
        depart_date: Outbound date in YYYY-MM-DD format.
        return_date: Return date in YYYY-MM-DD format.
        passengers: Number of travelers (1-20).
        max_price_usd: Optional total budget ceiling in USD for all passengers.

    Returns:
        Dictionary with status ('success', 'no_match', or 'error') and flight options.
    """
    if not origin or not origin.strip() or not destination or not destination.strip():
        return {
            "status": "error",
            "message": "Both origin and destination are required.",
        }
    if passengers < 1 or passengers > 20:
        return {
            "status": "error",
            "message": "passengers must be between 1 and 20.",
        }

    dep, dep_err = _parse_iso_date(depart_date, "depart_date")
    if dep_err:
        return dep_err
    ret, ret_err = _parse_iso_date(return_date, "return_date")
    if ret_err:
        return ret_err
    assert dep is not None and ret is not None
    if ret < dep:
        return {
            "status": "error",
            "message": "return_date must be on or after depart_date.",
        }

    dest_key = destination.strip().lower()
    iata, base_fare = _CITY_FLIGHT_BASES.get(
        dest_key,
        (destination.strip().upper()[:3], 420.0 + _stable_offset(dest_key, 200)),
    )
    origin_code = origin.strip().upper()[:3]
    seasonal_bump = 45.0 if dep.month in (6, 7, 8, 12) else 0.0

    carriers = [
        ("SkyBridge Air", f"SB{100 + _stable_offset(dest_key + '1', 800)}", 1, 0.85),
        ("Pacific Horizon", f"PH{100 + _stable_offset(dest_key + '2', 800)}", 0, 1.0),
        ("AeroPrime", f"AP{100 + _stable_offset(dest_key + '3', 800)}", 0, 1.18),
    ]

    options: list[dict[str, Any]] = []
    for carrier, flight_no, stops, multiplier in carriers:
        per_person = round((base_fare + seasonal_bump) * multiplier, 2)
        total = round(per_person * passengers, 2)
        if max_price_usd is not None and total > max_price_usd:
            continue
        options.append(
            {
                "carrier": carrier,
                "flight_number": flight_no,
                "origin": origin_code,
                "destination": iata,
                "depart_date": depart_date,
                "return_date": return_date,
                "stops": stops,
                "price_per_person_usd": per_person,
                "total_price_usd": total,
            }
        )

    if not options:
        return {
            "status": "no_match",
            "message": (
                f"No flights from {origin_code} to {iata} found under ${max_price_usd:.0f} "
                f"for {passengers} passenger(s). Suggest adjusting dates or flight budget."
            ),
            "options": [],
        }

    return {
        "status": "success",
        "origin": origin_code,
        "destination": iata,
        "passengers": passengers,
        "options": options,
    }


def search_hotels(
    city: str,
    check_in: str,
    check_out: str,
    max_nightly_usd: float | None = None,
    style: str | None = None,
) -> dict[str, Any]:
    """Search hotel options in a destination city for given dates.

    Args:
        city: Destination city name (e.g., Tokyo, Kyoto, Lisbon, Paris).
        check_in: Check-in date in YYYY-MM-DD format.
        check_out: Check-out date in YYYY-MM-DD format.
        max_nightly_usd: Optional maximum nightly rate in USD.
        style: Optional hotel style preference (boutique, modern, budget, luxury).

    Returns:
        Dictionary with status ('success', 'no_match', or 'error') and hotel options.
    """
    if not city or not city.strip():
        return {"status": "error", "message": "city is required."}

    ci, ci_err = _parse_iso_date(check_in, "check_in")
    if ci_err:
        return ci_err
    co, co_err = _parse_iso_date(check_out, "check_out")
    if co_err:
        return co_err
    assert ci is not None and co is not None
    nights = (co - ci).days
    if nights <= 0:
        return {
            "status": "error",
            "message": "check_out must be at least 1 night after check_in.",
        }

    city_clean = city.strip()
    city_key = city_clean.lower()
    raw_hotels = _HOTEL_CATALOG.get(city_key)
    if raw_hotels is None:
        base_rate = 110.0 + _stable_offset(city_key, 90)
        raw_hotels = [
            {
                "name": f"Maison {city_clean.title()} Boutique",
                "neighborhood": "Historic Center",
                "style": "boutique",
                "nightly_rate_usd": round(base_rate * 1.15, 2),
                "rating": 4.6,
            },
            {
                "name": f"{city_clean.title()} Central Suites",
                "neighborhood": "Downtown",
                "style": "modern",
                "nightly_rate_usd": round(base_rate, 2),
                "rating": 4.4,
            },
            {
                "name": f"{city_clean.title()} Garden Inn",
                "neighborhood": "Old Quarter",
                "style": "budget",
                "nightly_rate_usd": round(base_rate * 0.72, 2),
                "rating": 4.3,
            },
        ]

    style_norm = style.strip().lower() if style else None
    results: list[dict[str, Any]] = []
    for hotel in raw_hotels:
        nightly_rate = float(hotel["nightly_rate_usd"])
        if max_nightly_usd is not None and nightly_rate > max_nightly_usd:
            continue
        item = {
            **hotel,
            "city": city_clean.title(),
            "nights": nights,
            "total_stay_usd": round(nightly_rate * nights, 2),
            "style_match": style_norm == hotel["style"] if style_norm else True,
        }
        results.append(item)

    if not results:
        return {
            "status": "no_match",
            "message": (
                f"No hotels found in {city_clean} under ${max_nightly_usd:.0f}/night. "
                "Consider relaxing the nightly budget or style filter."
            ),
            "options": [],
        }

    # Prefer matching style first, then lower rate
    results.sort(key=lambda h: (not h["style_match"], h["nightly_rate_usd"]))
    return {
        "status": "success",
        "city": city_clean.title(),
        "nights": nights,
        "options": results,
    }


def get_weather_forecast(city: str, start_date: str, end_date: str) -> dict[str, Any]:
    """Get a seasonal weather forecast and packing guidance for a city and date range.

    Args:
        city: Destination city name.
        start_date: Start date in YYYY-MM-DD format.
        end_date: End date in YYYY-MM-DD format.

    Returns:
        Dictionary with status ('success' or 'error') and weather summary.
    """
    if not city or not city.strip():
        return {"status": "error", "message": "city is required."}

    start, start_err = _parse_iso_date(start_date, "start_date")
    if start_err:
        return start_err
    end, end_err = _parse_iso_date(end_date, "end_date")
    if end_err:
        return end_err
    assert start is not None and end is not None
    if end < start:
        return {
            "status": "error",
            "message": "end_date must be on or after start_date.",
        }

    condition, low_c, high_c, tip = _SEASONAL_WEATHER[start.month]
    return {
        "status": "success",
        "city": city.strip().title(),
        "start_date": start_date,
        "end_date": end_date,
        "condition": condition,
        "temp_low_c": low_c,
        "temp_high_c": high_c,
        "packing_tip": tip,
    }


def create_user_mcp_toolset() -> McpToolset | None:
    """Create an ADK McpToolset pointing to the User & Trip MCP Server.

    For private Cloud Run (https://...), mints a fresh GCP IAM ID token per request
    via header_provider so tokens never expire. For local HTTP development, connects
    directly without an IAM header. Returns None if ENABLE_MCP_TOOLSET=false.
    """
    if os.getenv("ENABLE_MCP_TOOLSET", "true").lower() in ("false", "0", "no"):
        return None

    base_url = os.getenv("MCP_SERVER_URL", "http://127.0.0.1:8001").rstrip("/")
    mcp_endpoint = base_url if base_url.endswith("/mcp") else f"{base_url}/mcp"
    audience = base_url.removesuffix("/mcp")

    if audience.startswith("https://"):
        return McpToolset(
            connection_params=StreamableHTTPConnectionParams(url=mcp_endpoint),
            header_provider=lambda _ctx: {
                "Authorization": f"Bearer {fetch_id_token(GoogleAuthRequest(), audience)}"
            },
        )

    return McpToolset(
        connection_params=StreamableHTTPConnectionParams(url=mcp_endpoint),
    )


def create_web_research_tool(model: Gemini) -> AgentTool:
    """Wrap built-in google_search in a dedicated sub-agent via AgentTool.

    ADK requires isolating google_search on its own agent so it does not disable
    automatic function calling on parent agents that also use custom tools.
    """
    web_researcher = Agent(
        name="web_research_agent",
        model=model,
        description=(
            "Searches the live web for up-to-date local attractions, neighborhoods, "
            "seasonal festivals, transit passes, and dining spots."
        ),
        static_instruction=(
            "You are a concise travel web researcher. Use Google Search to find "
            "accurate, current local travel tips, neighborhoods, vegetarian/dietary "
            "dining options, and cultural highlights. Always ground recommendations "
            "in search results and keep answers structured and concise."
        ),
        tools=[google_search],
    )
    return AgentTool(agent=web_researcher)
