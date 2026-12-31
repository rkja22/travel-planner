# syntax=docker/dockerfile:1

# Stage 1: Build the React + Vite SPA
FROM node:20-slim AS frontend-builder
WORKDIR /build
COPY frontend/package.json frontend/tsconfig.json frontend/vite.config.ts frontend/index.html ./
COPY frontend/src ./src
RUN npm install --no-audit --no-fund && npm run build

# Stage 2: Minimal Python FastAPI BFF serving static SPA + authenticated Agent Engine proxy
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8080

WORKDIR /srv

RUN pip install --no-cache-dir \
    "fastapi>=0.115.0" \
    "google-auth>=2.35.0" \
    "httpx>=0.27.0" \
    "pydantic>=2.10.0,<3.0.0" \
    "requests>=2.32.0" \
    "uvicorn>=0.32.0"

COPY frontend/__init__.py frontend/server.py ./frontend/
COPY --from=frontend-builder /build/dist ./frontend/dist

RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /srv

USER appuser

EXPOSE 8080

CMD ["python", "-m", "frontend.server"]
