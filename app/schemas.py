"""Pydantic v2 schemas for typed ADK 2.0 Graph Workflow node I/O."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

IntentRoute = Literal["plan_trip", "quick_qa", "update_profile", "blocked"]


class IntakeDecision(BaseModel):
    """Structured output of the intake & intent router node."""

    intent: IntentRoute = Field(
        description=(
            "Classified user intent: 'plan_trip' for building a multi-day itinerary, "
            "'update_profile' for viewing/updating traveler preferences or saved trips, "
            "or 'quick_qa' for general travel questions."
        )
    )
    user_id: str = Field(
        default="demo_alice",
        description="Traveler user_id if mentioned, else default 'demo_alice'.",
    )
    origin: str = Field(
        default="SFO",
        description="Origin city or IATA airport code.",
    )
    destinations: list[str] = Field(
        default_factory=list,
        description="Target destination cities for the trip.",
    )
    start_date: str = Field(
        default="2026-05-10",
        description="Start date in YYYY-MM-DD format.",
    )
    end_date: str = Field(
        default="2026-05-14",
        description="End date in YYYY-MM-DD format.",
    )
    travelers: int = Field(default=1, ge=1, le=20)
    budget_usd: float = Field(
        default=2500.0,
        ge=0,
        description="Total trip budget in USD (0 if unspecified).",
    )
    travel_pace: Literal["relaxed", "moderate", "fast"] = Field(default="moderate")
    preferences_summary: str = Field(
        default="",
        description="Concise summary of dietary, hotel style, and activity preferences.",
    )
    user_message: str = Field(
        default="",
        description="Original or distilled user request for downstream nodes.",
    )


class FlightOption(BaseModel):
    """Single flight itinerary option."""

    carrier: str
    flight_number: str
    origin: str
    destination: str
    depart_date: str
    return_date: str
    stops: int = 0
    price_per_person_usd: float
    total_price_usd: float


class FlightResearchResult(BaseModel):
    """Typed output of the flight researcher node."""

    recommended: FlightOption | None = None
    alternatives: list[FlightOption] = Field(default_factory=list)
    estimated_flight_cost_usd: float = Field(default=0.0, ge=0)
    notes: str = ""


class HotelOption(BaseModel):
    """Single hotel accommodation option."""

    name: str
    city: str
    neighborhood: str
    style: str
    nightly_rate_usd: float
    nights: int
    total_stay_usd: float
    rating: float


class HotelResearchResult(BaseModel):
    """Typed output of the hotel researcher node."""

    recommended_hotels: list[HotelOption] = Field(default_factory=list)
    estimated_hotel_cost_usd: float = Field(default=0.0, ge=0)
    notes: str = ""


class LocalResearchResult(BaseModel):
    """Typed output of the local expert & weather researcher node."""

    weather_summaries: list[str] = Field(default_factory=list)
    recommended_activities: list[str] = Field(default_factory=list)
    dining_recommendations: list[str] = Field(default_factory=list)
    estimated_activities_food_cost_usd: float = Field(default=0.0, ge=0)
    local_tips: list[str] = Field(default_factory=list)


class ItineraryDay(BaseModel):
    """Single day in the synthesized travel itinerary."""

    day_number: int = Field(ge=1)
    date: str
    city: str
    theme: str
    activities: list[str] = Field(default_factory=list)
    dining: list[str] = Field(default_factory=list)
    estimated_daily_spend_usd: float = Field(default=0.0, ge=0)


class TripItinerary(BaseModel):
    """Structured travel itinerary produced by the synthesizer node."""

    user_id: str = "demo_alice"
    title: str
    destinations: list[str]
    start_date: str
    end_date: str
    travelers: int = Field(ge=1)
    budget_usd: float = Field(ge=0)
    flight_cost_usd: float = Field(ge=0)
    hotel_cost_usd: float = Field(ge=0)
    activities_food_cost_usd: float = Field(ge=0)
    total_estimated_cost_usd: float = Field(ge=0)
    summary: str
    days: list[ItineraryDay] = Field(default_factory=list)
    packing_tips: list[str] = Field(default_factory=list)
