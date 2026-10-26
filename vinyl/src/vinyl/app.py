"""FastAPI application. Session one exposes only /health."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .config import Settings, get_settings
from .db import make_engine

Probe = Callable[[], Awaitable[Any]]


async def probe_db(engine: AsyncEngine) -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:  # any driver/network error means "down"; details go to logs, not clients
        return False


async def probe_vlm(base_url: str, timeout_s: float = 1.5) -> dict[str, Any]:
    """Reachability of the native VLM server. mlx_vlm.server answers GET /health."""
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            response = await client.get(f"{base_url.rstrip('/')}/health")
    except httpx.HTTPError:
        return {"status": "unreachable"}
    if response.status_code >= 400:
        return {"status": "error", "http_status": response.status_code}
    try:
        body = response.json()
    except ValueError:
        return {"status": "ok"}
    return {"status": "ok", "model": body.get("loaded_model") if isinstance(body, dict) else None}


def create_app(
    settings: Settings | None = None,
    *,
    db_probe: Probe | None = None,
    vlm_probe: Probe | None = None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = make_engine(settings.database_url)
        app.state.engine = engine
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="vinyl", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings

    @app.get("/health")
    async def health(response: Response) -> dict[str, Any]:
        db_ok = await (db_probe() if db_probe else probe_db(app.state.engine))
        vlm = await (vlm_probe() if vlm_probe else probe_vlm(settings.vlm_base_url))
        if not db_ok:
            response.status_code = 503
        return {
            "status": "ok" if db_ok else "degraded",
            "db": "ok" if db_ok else "unreachable",
            "vlm": vlm,  # informational: the API serves without it, the pipeline does not
        }

    return app


app = create_app()
