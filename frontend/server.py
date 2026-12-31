"""Cloud Run Backend-for-Frontend (BFF) serving the React + Vite SPA and proxying chat.

Keeps all GCP IAM / Agent Engine credentials server-side:
- Production (Cloud Run -> Vertex AI Agent Engine): set ``AGENT_ENGINE_RESOURCE_NAME``
  (e.g. ``projects/<project>/locations/us-east1/reasoningEngines/<id>``). Uses ADC.
- Local development (BFF -> local ADK server): set ``AGENT_API_URL`` (default
  ``http://127.0.0.1:8000``).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import google.auth
import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google.auth.transport.requests import Request as GoogleAuthRequest
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

DIST_DIR = Path(__file__).resolve().parent / "dist"
APP_NAME = os.getenv("ADK_APP_NAME", "app")


class ChatRequest(BaseModel):
    """Validated chat request from the React frontend."""

    user_id: str = Field(min_length=1, max_length=64)
    session_id: str | None = Field(default=None, max_length=128)
    message: str = Field(min_length=1, max_length=4000)


def _backend_mode() -> str:
    if os.getenv("AGENT_ENGINE_RESOURCE_NAME"):
        return "agent_engine"
    return "adk_http"


def _sse_line(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _extract_chunks_from_adk_event(
    event: dict[str, Any], *, session_id: str
) -> list[dict[str, Any]]:
    """Normalize raw ADK / Agent Engine event payloads into frontend StreamChunks."""
    chunks: list[dict[str, Any]] = []
    author = str(event.get("author") or "travel_planner")

    # 1. Detect ADK 2.0 RequestInput (HITL pause)
    actions = event.get("actions") or {}
    req_inputs = actions.get("requested_inputs") or actions.get("requestedInputs")
    if isinstance(req_inputs, dict) and req_inputs:
        for interrupt_id, details in req_inputs.items():
            msg = (
                details.get("message")
                if isinstance(details, dict)
                else str(details)
            )
            chunks.append(
                {
                    "type": "hitl",
                    "author": author,
                    "interrupt_id": str(interrupt_id),
                    "text": msg or "Please confirm whether to proceed.",
                    "session_id": session_id,
                }
            )
        return chunks

    # 2. Extract model/workflow text parts
    content = event.get("content") or {}
    parts = content.get("parts") or []
    texts = [
        str(p.get("text"))
        for p in parts
        if isinstance(p, dict) and p.get("text")
    ]
    if texts:
        chunks.append(
            {
                "type": "text",
                "author": author,
                "text": "\n".join(texts),
                "session_id": session_id,
            }
        )
    return chunks


async def _stream_from_adk_http(req: ChatRequest) -> AsyncIterator[str]:
    base_url = os.getenv("AGENT_API_URL", "http://127.0.0.1:8000").rstrip("/")
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
        session_id = req.session_id
        if not session_id:
            sess_resp = await client.post(
                f"{base_url}/apps/{APP_NAME}/users/{req.user_id}/sessions",
                json={},
            )
            sess_resp.raise_for_status()
            session_id = str(sess_resp.json()["id"])

        yield _sse_line({"type": "status", "author": "intake_router", "session_id": session_id})

        body = {
            "appName": APP_NAME,
            "userId": req.user_id,
            "sessionId": session_id,
            "newMessage": {"role": "user", "parts": [{"text": req.message}]},
        }
        async with client.stream("POST", f"{base_url}/run_sse", json=body) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw:
                    continue
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                for chunk in _extract_chunks_from_adk_event(event, session_id=session_id):
                    yield _sse_line(chunk)

    yield "data: [DONE]\n\n"


async def _stream_from_agent_engine(req: ChatRequest) -> AsyncIterator[str]:
    resource_name = os.environ["AGENT_ENGINE_RESOURCE_NAME"].strip("/")
    parts = resource_name.split("/")
    location = parts[3] if len(parts) >= 4 else os.getenv("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", "us-east1")
    endpoint = f"https://{location}-aiplatform.googleapis.com/v1/{resource_name}:streamQuery"

    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    creds.refresh(GoogleAuthRequest())
    headers = {"Authorization": f"Bearer {creds.token}"}

    session_id = req.session_id or ""
    payload = {
        "class_method": "async_stream_query",
        "input": {
            "user_id": req.user_id,
            **({"session_id": session_id} if session_id else {}),
            "message": req.message,
        },
    }

    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
        async with client.stream("POST", endpoint, headers=headers, json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                raw = line.strip()
                if not raw:
                    continue
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                sid = str(event.get("session_id") or session_id)
                for chunk in _extract_chunks_from_adk_event(event, session_id=sid):
                    yield _sse_line(chunk)

    yield "data: [DONE]\n\n"


def create_frontend_app() -> FastAPI:
    """Create the FastAPI BFF app serving API proxy routes and compiled React static files."""
    api = FastAPI(title="Travel Planner Frontend BFF")

    @api.get("/api/health")
    async def health() -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "travel-planner-frontend",
                "backend_mode": _backend_mode(),
                "spa_built": (DIST_DIR / "index.html").exists(),
            }
        )

    @api.post("/api/chat")
    async def chat(req: ChatRequest) -> StreamingResponse:
        async def event_stream() -> AsyncIterator[str]:
            try:
                if _backend_mode() == "agent_engine":
                    async for item in _stream_from_agent_engine(req):
                        yield item
                else:
                    async for item in _stream_from_adk_http(req):
                        yield item
            except Exception as exc:
                logger.warning("Chat proxy error: %s", exc)
                yield _sse_line(
                    {
                        "type": "error",
                        "text": "The travel planner backend is currently unreachable. Please retry shortly.",
                    }
                )
                yield "data: [DONE]\n\n"

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    if (DIST_DIR / "assets").exists():
        api.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="assets")

    @api.get("/{full_path:path}")
    async def serve_spa(full_path: str) -> Any:
        index_file = DIST_DIR / "index.html"
        if index_file.exists():
            candidate = (DIST_DIR / full_path).resolve()
            if full_path and candidate.is_file() and DIST_DIR.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(index_file)
        return JSONResponse(
            {
                "service": "travel-planner-frontend",
                "message": "Frontend SPA not built yet. Run 'npm run build' in frontend/ or build via frontend/Dockerfile.",
            }
        )

    return api


app = create_frontend_app()


def main() -> None:
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8080"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
