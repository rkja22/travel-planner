"""Pydantic models for the User & Trip MCP Server."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

TravelPace = Literal["relaxed", "moderate", "fast"]
TripStatus = Literal["draft", "approved", "completed"]


class UserPreferences(BaseModel):
    """Structured travel preferences stored per user."""

    home_airport: str = Field(
        default="",
        description="IATA code of the user's home airport (e.g., SFO, JFK, LHR).",
    )
    dietary_restrictions: list[str] = Field(
        default_factory=list,
        description="Dietary preferences or restrictions (e.g., vegetarian, gluten-free).",
    )
    travel_pace: TravelPace = Field(
        default="moderate",
        description="Preferred daily sightseeing pace: relaxed, moderate, or fast.",
    )
    hotel_style: str = Field(
        default="boutique",
        description="Preferred accommodation style (e.g., boutique, luxury, budget, business).",
    )
    loyalty_programs: list[str] = Field(
        default_factory=list,
        description="Airline or hotel loyalty programs (e.g., Star Alliance Gold, Marriott Bonvoy).",
    )
    typical_budget_usd: float | None = Field(
        default=None,
        ge=0,
        description="Typical per-trip budget in USD.",
    )
    interests: list[str] = Field(
        default_factory=list,
        description="Travel interests (e.g., food markets, museums, hiking, architecture).",
    )

    @field_validator("home_airport")
    @classmethod
    def normalize_airport(cls, value: str) -> str:
        return value.strip().upper()


class UserProfile(BaseModel):
    """Persisted user profile record."""

    user_id: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default="Traveler", max_length=120)
    email: str = Field(default="", max_length=254)
    preferences: UserPreferences = Field(default_factory=UserPreferences)
    created_at: str
    updated_at: str


class ItineraryInput(BaseModel):
    """Validated payload for saving a trip itinerary."""

    title: str = Field(min_length=1, max_length=200)
    destinations: list[str] = Field(min_length=1)
    start_date: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Trip start date in YYYY-MM-DD format.",
    )
    end_date: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Trip end date in YYYY-MM-DD format.",
    )
    travelers: int = Field(ge=1, le=20)
    total_estimated_cost_usd: float = Field(ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    summary: str = Field(min_length=1, max_length=4000)
    days: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("end_date")
    @classmethod
    def validate_date_order(cls, end_date: str, info: Any) -> str:
        start_date = info.data.get("start_date")
        if start_date and end_date < start_date:
            raise ValueError("end_date must be on or after start_date")
        return end_date

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.strip().upper()


class SavedTrip(ItineraryInput):
    """Persisted itinerary record linked to a user."""

    trip_id: str
    user_id: str
    status: TripStatus = "approved"
    created_at: str
