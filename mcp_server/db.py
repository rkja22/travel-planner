"""SQLite persistence layer for user profiles and saved travel itineraries."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp_server.models import ItineraryInput, SavedTrip, UserPreferences, UserProfile

DEMO_USERS: list[dict[str, Any]] = [
    {
        "user_id": "demo_alice",
        "display_name": "Alice Chen",
        "email": "alice.chen@example.com",
        "preferences": UserPreferences(
            home_airport="SFO",
            dietary_restrictions=["vegetarian"],
            travel_pace="relaxed",
            hotel_style="boutique",
            loyalty_programs=["Star Alliance Gold", "World of Hyatt"],
            typical_budget_usd=3000.0,
            interests=["specialty coffee", "local food markets", "architecture", "temples"],
        ),
    },
    {
        "user_id": "demo_bob",
        "display_name": "Bob Patel",
        "email": "bob.patel@example.com",
        "preferences": UserPreferences(
            home_airport="JFK",
            dietary_restrictions=["no shellfish"],
            travel_pace="fast",
            hotel_style="modern",
            loyalty_programs=["Delta SkyMiles", "Marriott Bonvoy"],
            typical_budget_usd=2200.0,
            interests=["street food", "museums", "night photography", "hiking"],
        ),
    },
]


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class UserTripStore:
    """Thread-safe SQLite repository for users and saved itineraries.

    All queries use parameterized bindings to prevent SQL injection.
    """

    def __init__(self, db_path: str | Path, *, seed_demo_data: bool = True) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        if seed_demo_data:
            self.seed_demo_users()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    email TEXT NOT NULL DEFAULT '',
                    preferences_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS saved_trips (
                    trip_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    destinations_json TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    travelers INTEGER NOT NULL,
                    total_estimated_cost_usd REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    summary TEXT NOT NULL,
                    days_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'approved',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_saved_trips_user_created
                ON saved_trips (user_id, created_at DESC);
                """
            )

    def seed_demo_users(self) -> int:
        """Insert demo users if the users table is empty. Returns number inserted."""
        with self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if count > 0:
                return 0

            now = _utc_now_iso()
            for user in DEMO_USERS:
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, display_name, email, preferences_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user["user_id"],
                        user["display_name"],
                        user["email"],
                        user["preferences"].model_dump_json(),
                        now,
                        now,
                    ),
                )
            return len(DEMO_USERS)

    def get_user_profile(self, user_id: str) -> UserProfile | None:
        """Fetch a single user profile by ID, or None if not found."""
        cleaned = user_id.strip()
        if not cleaned:
            return None

        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT user_id, display_name, email, preferences_json, created_at, updated_at
                FROM users
                WHERE user_id = ?
                """,
                (cleaned,),
            ).fetchone()

        if row is None:
            return None

        return UserProfile(
            user_id=row["user_id"],
            display_name=row["display_name"],
            email=row["email"],
            preferences=UserPreferences.model_validate_json(row["preferences_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def upsert_user_preferences(
        self,
        user_id: str,
        *,
        display_name: str | None = None,
        email: str | None = None,
        preference_updates: dict[str, Any] | None = None,
    ) -> UserProfile:
        """Create or update a user's profile and merge provided preference fields."""
        cleaned = user_id.strip()
        if not cleaned:
            raise ValueError("user_id cannot be empty")

        existing = self.get_user_profile(cleaned)
        now = _utc_now_iso()

        if existing is None:
            merged_prefs = UserPreferences.model_validate(preference_updates or {})
            final_name = (display_name or cleaned).strip()
            final_email = (email or "").strip()
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, display_name, email, preferences_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cleaned,
                        final_name,
                        final_email,
                        merged_prefs.model_dump_json(),
                        now,
                        now,
                    ),
                )
            return UserProfile(
                user_id=cleaned,
                display_name=final_name,
                email=final_email,
                preferences=merged_prefs,
                created_at=now,
                updated_at=now,
            )

        merged_dict = existing.preferences.model_dump()
        if preference_updates:
            for key, value in preference_updates.items():
                if value is not None:
                    merged_dict[key] = value
        merged_prefs = UserPreferences.model_validate(merged_dict)
        final_name = display_name.strip() if display_name is not None else existing.display_name
        final_email = email.strip() if email is not None else existing.email

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users
                SET display_name = ?, email = ?, preferences_json = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (
                    final_name,
                    final_email,
                    merged_prefs.model_dump_json(),
                    now,
                    cleaned,
                ),
            )

        return UserProfile(
            user_id=cleaned,
            display_name=final_name,
            email=final_email,
            preferences=merged_prefs,
            created_at=existing.created_at,
            updated_at=now,
        )

    def save_itinerary(self, user_id: str, itinerary: ItineraryInput) -> SavedTrip:
        """Persist an approved itinerary for a user (auto-creating a minimal user if needed)."""
        cleaned = user_id.strip()
        if not cleaned:
            raise ValueError("user_id cannot be empty")

        if self.get_user_profile(cleaned) is None:
            self.upsert_user_preferences(cleaned)

        trip_id = f"trip_{uuid.uuid4().hex[:10]}"
        now = _utc_now_iso()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO saved_trips (
                    trip_id, user_id, title, destinations_json, start_date, end_date,
                    travelers, total_estimated_cost_usd, currency, summary, days_json,
                    status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trip_id,
                    cleaned,
                    itinerary.title,
                    json.dumps(itinerary.destinations),
                    itinerary.start_date,
                    itinerary.end_date,
                    itinerary.travelers,
                    itinerary.total_estimated_cost_usd,
                    itinerary.currency,
                    itinerary.summary,
                    json.dumps(itinerary.days),
                    "approved",
                    now,
                ),
            )

        return SavedTrip(
            trip_id=trip_id,
            user_id=cleaned,
            status="approved",
            created_at=now,
            **itinerary.model_dump(),
        )

    def list_saved_trips(self, user_id: str, *, limit: int = 10) -> list[SavedTrip]:
        """List saved trips for a user ordered from newest to oldest."""
        cleaned = user_id.strip()
        if not cleaned:
            return []

        clamped_limit = max(1, min(limit, 50))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT trip_id, user_id, title, destinations_json, start_date, end_date,
                       travelers, total_estimated_cost_usd, currency, summary, days_json,
                       status, created_at
                FROM saved_trips
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (cleaned, clamped_limit),
            ).fetchall()

        return [
            SavedTrip(
                trip_id=row["trip_id"],
                user_id=row["user_id"],
                title=row["title"],
                destinations=json.loads(row["destinations_json"]),
                start_date=row["start_date"],
                end_date=row["end_date"],
                travelers=row["travelers"],
                total_estimated_cost_usd=row["total_estimated_cost_usd"],
                currency=row["currency"],
                summary=row["summary"],
                days=json.loads(row["days_json"]),
                status=row["status"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def delete_saved_trip(self, user_id: str, trip_id: str) -> bool:
        """Delete a saved trip belonging to user_id. Returns True if a row was deleted."""
        cleaned_user = user_id.strip()
        cleaned_trip = trip_id.strip()
        if not cleaned_user or not cleaned_trip:
            return False

        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM saved_trips WHERE user_id = ? AND trip_id = ?",
                (cleaned_user, cleaned_trip),
            )
            return cursor.rowcount > 0
