# syntax=docker/dockerfile:1
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8080 \
    SQLITE_DB_PATH=/data/travel_planner.db

WORKDIR /srv

# Install minimal runtime dependencies directly to keep the Cloud Run image small.
RUN pip install --no-cache-dir \
    "mcp>=1.9.0,<2.0.0" \
    "pydantic>=2.10.0,<3.0.0" \
    "starlette>=0.40.0" \
    "uvicorn>=0.32.0"

COPY mcp_server ./mcp_server

# Create non-root user and writable /data directory (mountable to GCS FUSE on Cloud Run).
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /srv /data

USER appuser

EXPOSE 8080

CMD ["python", "-m", "mcp_server.server"]
