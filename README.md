# Travel Planner Agent (ADK 2.0)

An end-to-end, production-ready **Travel Planner Agent** built with **Google Agent Development Kit (ADK) 2.0** (`google-adk >= 2.14.1`), demonstrating best practices across graph-based orchestration, MCP tool design, two-tier session + long-term memory, OpenTelemetry/BigQuery observability, and IaC/CI/CD on Google Cloud.

## Problem & Solution

**Problem:** Planning multi-day, multi-destination trips across flights, hotels, weather, local attractions, dietary needs, and strict budgets is fragmented and repetitive—travelers end up re-explaining their preferences on every trip and manually cross-checking budget totals.

**Solution:** An **ADK 2.0 Graph `Workflow` agent** deployed on **Vertex AI Agent Engine** with a **React + Vite** frontend on **Cloud Run** and a dedicated **SQLite-backed User & Trip MCP Server** on **Cloud Run**:
- **Deterministic Graph Orchestration:** Routes quick Q&A directly while fanning out multi-city trip planning in parallel across Flights, Hotels, and Local/Weather researchers, merging typed Pydantic outputs via `JoinNode`, validating budgets in deterministic `FunctionNode`s, and pausing for **Human-in-the-Loop (HITL)** approval (`RequestInput`) before saving.
- **Two-Tier Memory:** Short-term working state via `VertexAiSessionService` + long-term personalization across sessions via **Vertex AI Memory Bank** (`PreloadMemoryTool` + `after_agent_callback`).
- **Clean Tooling & MCP:** Custom FastMCP Streamable HTTP server for user profiles and trip history, deterministic sandbox tools for reproducible CI/evals, and isolated Google Search grounding via `AgentTool`.
- **Full Observability & CI/CD:** OpenTelemetry traces to Cloud Trace/Logging, `BigQueryAgentAnalyticsPlugin`, Terraform IaC, and GitHub Actions CI/CD with automated `pytest` and ADK `eval` gates.

---

## Architecture

```mermaid
flowchart LR
    UI["React + Vite Frontend\n(Cloud Run)"] -->|"Vertex AI API / SSE"| AE["ADK 2.0 Graph Workflow Agent\n(Vertex AI Agent Engine)"]
    AE -->|"VertexAiSessionService"| Sess["Session State Manager"]
    AE -->|"PreloadMemoryTool +\nadd_session_to_memory"| MB["Vertex AI Memory Bank"]
    AE -->|"Streamable HTTP + IAM ID Token\n(McpToolset)"| MCP["User & Trip MCP Server\n(Private Cloud Run + SQLite)"]
    AE -->|"OTLP + BQ Analytics Plugin"| Obs["Cloud Trace, Cloud Logging\n& BigQuery Analytics"]
```

---

## Implementation Progress & Rubric Mapping

| Evaluation Criterion | Target Design | Repo Location | Status |
|---|---|---|---|
| **Tool & Interface Design** | SQLite-backed FastMCP Streamable HTTP server (`mcp_server/`), typed Pydantic I/O, structured error dicts, sandbox travel tools + isolated `google_search` `AgentTool` | `mcp_server/`, `app/tools.py`, `app/schemas.py` | Complete (Phases 2–3) |
| **Context & Memory** | `VertexAiSessionService` scoped state (`temp:`, `user:`), Vertex AI Memory Bank (`PreloadMemoryTool` + `add_session_to_memory`), `static_instruction` caching, `EventsCompactionConfig` | `app/app_utils/services.py`, `app/memory.py`, `app/agent.py` | Complete (Phase 4) |
| **Orchestration & Logic** | ADK 2.0 `Workflow` graph (intent router, parallel fan-out + `JoinNode`, deterministic budget/pacing validator loop, `RequestInput` HITL pause, `BasePlugin` guardrails) | `app/agent.py`, `app/workflow_nodes.py`, `app/plugins.py` | Complete (Phase 3) |
| **Observability & Tracing** | OpenTelemetry export (`otel_to_cloud`), custom `TravelObservabilityPlugin` span attributes & JSON logs, `BigQueryAgentAnalyticsPlugin`, `pytest` + ADK `evalset` with thresholds | `app/observability.py`, `app/fast_api_app.py`, `tests/eval/` | Complete (Phase 5) |
| **Infrastructure & CI/CD** | Terraform (`deployment/terraform/`), GitHub Actions (`.github/workflows/`), Cloud Run containers (`Dockerfile`, `mcp_server/Dockerfile`, `frontend/`) | `deployment/`, `.github/workflows/` | Scaffolded; full wiring in Phase 7 |

### Phase Roadmap
- [x] **Phase 1:** ADK 2.0 project scaffold (`agents-cli`), architecture spec (`.agents-cli-spec.md`), Git repo + pre-commit secret guardrails
- [x] **Phase 2:** SQLite-backed User & Trip FastMCP Streamable HTTP server (`mcp_server/`), Cloud Run `Dockerfile`, and unit/protocol test suite
- [x] **Phase 3:** ADK 2.0 Graph `Workflow` core agent, deterministic travel tools, `McpToolset` wiring, and `BasePlugin` safety guardrails
- [x] **Phase 4:** Session state management, Vertex AI Memory Bank wiring, and `EventsCompactionConfig`
- [x] **Phase 5:** Observability verification, custom OTel span enrichment, `BigQueryAgentAnalyticsPlugin`, and automated ADK `evalset` with pass/fail thresholds
- [x] **Phase 6:** React + Vite frontend on Cloud Run (streaming responses, user selector, HITL approve/reject controls, authenticated Agent Engine BFF proxy)
- [ ] **Phase 7:** Full Terraform + GitHub Actions CI/CD, live GCP deployment, and demo video

---

## Project Structure

```text
travel-planner/
├── .agents-cli-spec.md        # Approved technical specification
├── agents-cli-manifest.yaml   # agents-cli project metadata (ADK Python, Agent Engine)
├── app/                       # ADK 2.0 Travel Planner agent
│   ├── agent.py               # Root Workflow agent & App definition
│   ├── fast_api_app.py        # FastAPI / A2A / Agent Engine serving entrypoint
│   └── app_utils/             # Session/memory services, A2A, reasoning engine adapter
├── mcp_server/                # Standalone SQLite-backed FastMCP server (Cloud Run)
│   ├── db.py                  # Parameterized SQLite repository + demo seeding
│   ├── models.py              # Pydantic v2 user & itinerary schemas
│   ├── server.py              # FastMCP Streamable HTTP (/mcp) + /health
│   └── Dockerfile             # Non-root Python 3.11 container for Cloud Run
├── frontend/                  # React + Vite SPA + Cloud Run FastAPI BFF proxy
│   ├── src/                   # React TypeScript UI (streaming chat, HITL approval, user switcher)
│   ├── server.py              # Authenticated BFF proxy (Agent Engine ADC or local ADK HTTP)
│   └── Dockerfile             # Multi-stage Node 20 -> Python 3.11 non-root Cloud Run container
├── deployment/                # Terraform IaC (single-project & CI/CD)
├── .github/workflows/         # GitHub Actions (PR checks, staging, prod deploy)
├── tests/                     # Unit, integration, load, and ADK eval suites
└── pyproject.toml             # uv-managed Python dependencies & ruff/ty config
```

---

## Quick Start (Local Development)

### Prerequisites
- **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)**
- **[agents-cli](https://github.com/google/agents-cli)** (`uv tool install google-agents-cli`)
- **Google Cloud SDK (`gcloud`)** & **Terraform** (for deployment phases)

### 1. Install dependencies
```bash
uv sync --frozen --dev --extra lint
```

### 2. Run the User & Trip MCP Server locally
```bash
uv run python -m mcp_server.server
# Health check: http://127.0.0.1:8001/health
# MCP endpoint: http://127.0.0.1:8001/mcp
```
Two demo traveler profiles (`demo_alice` and `demo_bob`) are auto-seeded into a local gitignored SQLite database (`mcp_server/data/travel_planner.db`).

### 3. Run Tests & Linters
```bash
uv run pytest tests/unit -v
uv run ruff check app mcp_server tests
uv run ty check mcp_server
```

### 4. Configure Local Environment (never commit `.env`)
Copy `.env.example` to `.env` and fill in your GCP project ID (or `GEMINI_API_KEY` for local AI Studio testing):
```bash
cp .env.example .env
```

---

## Security & Secrets Hygiene
- `.env`, `*.tfvars`, `*.pem`, `*.key`, `*-key.json`, `credentials*.json`, and `*.db`/`*.sqlite*` are excluded in `.gitignore`.
- A local `.git/hooks/pre-commit` hook blocks accidental commits of sensitive files or common API key/token patterns.
- Production secrets are managed exclusively via **Google Cloud Secret Manager** and injected at deploy time.
