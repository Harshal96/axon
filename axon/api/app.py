from __future__ import annotations

import argparse
import asyncio
import logging
import os
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from axon.api.routes import health
from axon.config import get_settings
from axon.db.connection import close_drivers, verify_connectivity
from axon.v1.api import router as v1_router
from axon.v1.jobs import JOBS
from axon.v1.store import MemoryStore, load_snapshot_file, make_store

logger = logging.getLogger(__name__)


def _prewarm_store(store: Any) -> None:
    """Hydrate the graph cache in the background. Failures are logged,
    never raised: endpoints will retry the load on demand."""
    try:
        snap = store.load()
        logger.info("graph prewarm done: %d nodes, %d edges", len(snap.nodes), len(snap.edges))
    except Exception:
        logger.exception("graph prewarm failed; first request will retry the load")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan: startup + shutdown."""
    logger.info("axon API starting up...")
    if app.state.snapshot_mode:
        yield
        return

    app.state.warming = get_settings().axon_store == "neo4j"
    app.state.warmup_progress = {"phase": "connect", "done": 0, "total": 1}

    async def warm() -> None:
        try:
            state_dir = Path(os.environ.get("AXON_STATE_DIR", str(Path.home() / ".axon" / "state")))
            await asyncio.to_thread(JOBS.configure, state_dir)
            if get_settings().axon_store == "neo4j":
                connected = await verify_connectivity()
                if connected:
                    app.state.warmup_progress = {"phase": "load", "done": 0, "total": 1}
                    await asyncio.to_thread(_prewarm_store, app.state.v1_store)
                else:
                    logger.warning(
                        "Neo4j not reachable at startup — some endpoints will be degraded"
                    )
        finally:
            app.state.warming = False
            app.state.warmup_progress = {"phase": "done", "done": 1, "total": 1}

    prewarm = asyncio.create_task(warm())
    yield

    if not prewarm.done():
        prewarm.cancel()
    logger.info("axon API shutting down...")
    await close_drivers()


def create_app(*, snapshot: Path | None = None) -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="axon",
        description="API-first code graph: per-API dependency views and NL ask",
        version="0.2.0",
        debug=settings.api_debug,
        lifespan=lifespan,
    )
    app.state.snapshot_mode = snapshot is not None
    app.state.v1_store = (
        MemoryStore(load_snapshot_file(snapshot))
        if snapshot is not None
        else make_store(settings.axon_store)
    )
    app.state.warming = False
    app.state.warmup_progress = {"phase": "idle", "done": 0, "total": 0}

    @app.get("/health")
    async def lightweight_health(request: Request) -> dict[str, Any]:
        return {
            "status": "ok",
            "warming": request.app.state.warming,
            "progress": request.app.state.warmup_progress,
        }

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[] if snapshot is not None else ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Axon-Publication-Id"],
    )

    @app.middleware("http")
    async def publication_header(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if app.state.snapshot_mode and request.method not in {"GET", "HEAD", "OPTIONS"}:
            return JSONResponse({"detail": "Snapshot mode is read-only"}, status_code=405)
        response = await call_next(request)
        publication_id = getattr(request.state, "publication_id", "")
        if publication_id:
            response.headers["X-Axon-Publication-Id"] = publication_id
        return response

    @app.middleware("http")
    async def dev_token_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if settings.api_auth_mode.lower() != "dev":
            return await call_next(request)
        # Authorize against the ASGI path used for routing, independent of the Host header.
        path = request.scope["path"]
        if path in {"/api/v1/health", "/health"} or path.startswith("/docs"):
            return await call_next(request)
        expected = f"Bearer {settings.api_dev_token}"
        if request.headers.get("authorization") != expected:
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        return await call_next(request)

    app.include_router(health.router, prefix="/api/v1", tags=["health"])
    app.include_router(v1_router, prefix="/api/v1", tags=["graph"])

    return app


app = create_app()


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the Axon API")
    parser.add_argument(
        "--snapshot", type=Path, help="Serve a local snapshot read-only on loopback"
    )
    args = parser.parse_args()
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
    )
    if args.snapshot is not None:
        uvicorn.run(create_app(snapshot=args.snapshot), host="127.0.0.1", port=settings.api_port)
        return
    uvicorn.run(
        "axon.api.app:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=settings.api_debug,
    )


if __name__ == "__main__":
    main()
