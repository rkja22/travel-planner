# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""ADK 2.0 Graph Workflow definition for the Travel Planner Agent."""

from __future__ import annotations

import logging
import os

from google.adk.agents import Agent
from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models import Gemini
from google.adk.plugins.bigquery_agent_analytics_plugin import (
    BigQueryAgentAnalyticsPlugin,
    BigQueryLoggerConfig,
)
from google.adk.tools.preload_memory_tool import PreloadMemoryTool
from google.adk.workflow import DEFAULT_ROUTE, START, JoinNode, RetryConfig, Workflow
from google.cloud import bigquery
from google.genai import types

from app.memory import (
    initialize_session_state_callback,
    save_session_to_memory_callback,
)
from app.observability import TravelObservabilityPlugin
from app.plugins import TravelSafetyPlugin
from app.schemas import (
    FlightResearchResult,
    HotelResearchResult,
    IntakeDecision,
    LocalResearchResult,
    TripItinerary,
)
from app.tools import (
    create_user_mcp_toolset,
    create_web_research_tool,
    get_weather_forecast,
    search_flights,
    search_hotels,
)
from app.workflow_nodes import (
    approval_checkpoint,
    format_blocked_response,
    format_cancelled_response,
    route_after_intake,
    validate_itinerary,
)

MODEL = "gemini-4-hydrogen"


def _make_model() -> Gemini:
    return Gemini(
        model=MODEL,
        retry_options=types.HttpRetryOptions(attempts=3),
    )


def _optional_mcp_tools() -> list:
    toolset = create_user_mcp_toolset()
    return [toolset] if toolset is not None else []


def build_travel_planner_workflow() -> Workflow:
    """Build the ADK 2.0 Graph Workflow for end-to-end travel planning."""
    intake_router = Agent(
        name="intake_router",
        model=_make_model(),
        static_instruction=(
            "You are the intake coordinator for a personalized travel planner. "
            "Classify the user's request into one of three intents:\n"
            "- 'plan_trip': user wants a multi-day itinerary or trip plan.\n"
            "- 'update_profile': user wants to view/update travel preferences or saved trips.\n"
            "- 'quick_qa': general travel question (weather, visas, rail passes, single tip).\n\n"
            "Use recalled memories (from PreloadMemoryTool) and, if User MCP tools are "
            "available, call get_user_profile for the user's ID (default 'demo_alice' if "
            "not stated) to prefill home_airport, travel_pace, budget, and dietary/hotel "
            "preferences. Return a structured IntakeDecision."
        ),
        tools=[PreloadMemoryTool(), *_optional_mcp_tools()],
        before_agent_callback=initialize_session_state_callback,
        output_schema=IntakeDecision,
        output_key="intake_decision",
    )

    quick_qa_agent = Agent(
        name="quick_qa_agent",
        model=_make_model(),
        static_instruction=(
            "You are a concise, knowledgeable travel advisor. Answer the traveler's "
            "question directly using recalled preferences, get_weather_forecast, or "
            "web_research_agent when helpful. Keep answers practical, accurate, and "
            "easy to scan."
        ),
        tools=[
            PreloadMemoryTool(),
            get_weather_forecast,
            create_web_research_tool(_make_model()),
        ],
        after_agent_callback=save_session_to_memory_callback,
    )

    profile_agent = Agent(
        name="profile_agent",
        model=_make_model(),
        static_instruction=(
            "You manage traveler profiles and saved trip history using the User MCP "
            "tools (get_user_profile, upsert_user_preferences, list_saved_trips, "
            "delete_saved_trip). Always confirm clearly what was retrieved or updated."
        ),
        tools=_optional_mcp_tools(),
        after_agent_callback=save_session_to_memory_callback,
    )

    flight_researcher = Agent(
        name="flight_researcher",
        model=_make_model(),
        static_instruction=(
            "You are a flight specialist. Read the trip request (origin, destinations, "
            "start_date, end_date, travelers, budget_usd) and call search_flights for "
            "the primary destination (or each leg if multi-city). Pick the best value "
            "option that leaves room in the total budget for hotels and activities, and "
            "return a structured FlightResearchResult."
        ),
        tools=[search_flights],
        output_schema=FlightResearchResult,
        output_key="flight_research",
    )

    hotel_researcher = Agent(
        name="hotel_researcher",
        model=_make_model(),
        static_instruction=(
            "You are a hospitality specialist. Read the trip request (destinations, "
            "start_date, end_date, budget_usd, preferences_summary) and call "
            "search_hotels for each destination city, splitting nights across cities "
            "for multi-city trips. Match the traveler's preferred style while staying "
            "budget-conscious, and return a structured HotelResearchResult."
        ),
        tools=[search_hotels],
        output_schema=HotelResearchResult,
        output_key="hotel_research",
    )

    local_expert = Agent(
        name="local_expert",
        model=_make_model(),
        static_instruction=(
            "You are a local destination & weather specialist. For every destination "
            "in the trip request, call get_weather_forecast and use web_research_agent "
            "for fresh local attractions, neighborhoods, and dining spots matching the "
            "traveler's dietary preferences. Return a structured LocalResearchResult "
            "with realistic activities & food cost estimates."
        ),
        tools=[get_weather_forecast, create_web_research_tool(_make_model())],
        output_schema=LocalResearchResult,
        output_key="local_research",
    )

    research_join = JoinNode(name="research_join")

    itinerary_synthesizer = Agent(
        name="itinerary_synthesizer",
        model=_make_model(),
        static_instruction=(
            "You are an expert travel itinerary architect. Synthesize the joined "
            "flight, hotel, and local research—along with any recalled long-term "
            "traveler memories—into a cohesive, realistic day-by-day TripItinerary. "
            "Respect the traveler's pace, dietary needs, and total budget. Ensure "
            "total_estimated_cost_usd equals flight_cost_usd + hotel_cost_usd + "
            "activities_food_cost_usd and stays at or below budget_usd."
        ),
        instruction=(
            "Trip request context: {trip_request?}\n"
            "Validator feedback (if revising): {validation_feedback?}"
        ),
        tools=[PreloadMemoryTool()],
        output_schema=TripItinerary,
        output_key="draft_itinerary",
    )

    trip_saver_agent = Agent(
        name="trip_saver_agent",
        model=_make_model(),
        static_instruction=(
            "The traveler has explicitly approved the itinerary. Call save_itinerary "
            "via the User MCP toolset using the itinerary details provided, then reply "
            "with a clear confirmation including the saved trip_id, title, dates, and "
            "estimated total cost."
        ),
        tools=_optional_mcp_tools(),
        after_agent_callback=save_session_to_memory_callback,
    )

    # Keep name in sync with create_params.root_agent_name in agents-cli-manifest.yaml:
    # telemetry reports this name as gen_ai.agent.name.
    return Workflow(
        name="travel_planner",
        retry_config=RetryConfig(max_attempts=3, initial_delay=1.0, max_delay=10.0),
        edges=[
            (START, intake_router),
            (intake_router, route_after_intake),
            # Conditional intent routing (ADK 2.15+ route dict)
            (
                route_after_intake,
                {
                    "quick_qa": quick_qa_agent,
                    "update_profile": profile_agent,
                    "plan_trip": (flight_researcher, hotel_researcher, local_expert),
                    "blocked": format_blocked_response,
                    DEFAULT_ROUTE: quick_qa_agent,
                },
            ),
            # Fan-in join -> synthesize -> deterministic validation loop
            ((flight_researcher, hotel_researcher, local_expert), research_join),
            (research_join, itinerary_synthesizer),
            (itinerary_synthesizer, validate_itinerary),
            (
                validate_itinerary,
                {
                    "revise": itinerary_synthesizer,
                    "approve": approval_checkpoint,
                },
            ),
            # HITL checkpoint -> save or cancel
            (
                approval_checkpoint,
                {
                    "save": trip_saver_agent,
                    "cancelled": format_cancelled_response,
                },
            ),
        ],
    )


root_agent = build_travel_planner_workflow()

# Runner-wide plugins: safety guardrails, OTel span enrichment, and BigQuery Analytics
_plugins: list = [TravelSafetyPlugin(), TravelObservabilityPlugin()]
_project_id = os.environ.get("GOOGLE_CLOUD_PROJECT")
_dataset_id = os.environ.get("BQ_ANALYTICS_DATASET_ID", "adk_agent_analytics")
_location = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-east1")

if _project_id:
    try:
        bq = bigquery.Client(project=_project_id)
        bq.create_dataset(f"{_project_id}.{_dataset_id}", exists_ok=True)

        _plugins.append(
            BigQueryAgentAnalyticsPlugin(
                project_id=_project_id,
                dataset_id=_dataset_id,
                location=_location,
                config=BigQueryLoggerConfig(
                    gcs_bucket_name=os.environ.get("BQ_ANALYTICS_GCS_BUCKET"),
                    connection_id=os.environ.get("BQ_ANALYTICS_CONNECTION_ID"),
                ),
            )
        )
    except Exception as e:
        logging.warning("Failed to initialize BigQuery Analytics: %s", e)

app = App(
    root_agent=root_agent,
    name="app",
    resumability_config=ResumabilityConfig(is_resumable=True),
    events_compaction_config=EventsCompactionConfig(
        token_threshold=32000,
        event_retention_size=5,
        summarizer=LlmEventSummarizer(llm=Gemini(model="gemini-3.5-flash-lite")),
    ),
    plugins=_plugins,
)
