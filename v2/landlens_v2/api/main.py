from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from landlens_v2 import __version__
from landlens_v2.api.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)
from landlens_v2.api.routes import router
from landlens_v2.api.schemas import HealthResponse
from landlens_v2.db.session import get_session_factory, get_settings


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="LandLens V2 API",
        description="Canonical, evidence-backed parcel and multi-parcel site service.",
        version=__version__,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "If-Match"],
    )

    @app.exception_handler(NotFoundError)
    async def not_found(_: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ConflictError)
    async def conflict(_: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ValidationError)
    async def invalid(_: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(UnauthorizedError)
    async def unauthorized(_: Request, exc: UnauthorizedError) -> JSONResponse:
        return JSONResponse(
            status_code=401,
            content={"detail": str(exc)},
            headers={"WWW-Authenticate": "Trusted-Header"},
        )

    @app.exception_handler(ForbiddenError)
    async def forbidden(_: Request, exc: ForbiddenError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    @app.get("/live", tags=["operations"])
    async def live() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/health", response_model=HealthResponse, tags=["operations"])
    async def health() -> HealthResponse | JSONResponse:
        try:
            async with get_session_factory()() as session:
                await session.execute(text("SELECT 1"))
            return HealthResponse(status="ok", database="available", version=__version__)
        except Exception:
            return JSONResponse(
                status_code=503,
                content=HealthResponse(
                    status="degraded", database="unavailable", version=__version__
                ).model_dump(),
            )

    app.include_router(router, prefix=settings.api_prefix)
    return app


app = create_app()


def run() -> None:
    import uvicorn

    uvicorn.run("landlens_v2.api.main:app", host="0.0.0.0", port=8000, reload=False)
