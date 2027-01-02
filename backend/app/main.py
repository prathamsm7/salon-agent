import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.auth import router as auth_router
from app.api.admin import router as admin_router
from app.api.bookings import router as bookings_router
from app.api.calender_test import router as calender_test_router
from app.api.voice import router as voice_router
from app.api.wallet import router as wallet_router
from app.db.session import database_ready, start_database, stop_database, wait_for_database
from app.observability.langfuse_tracing import flush_langfuse


def _cors_origins() -> list[str]:
    raw = os.environ.get("CORS_ORIGINS", "http://localhost:3001")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    start_database()
    try:
        yield
    finally:
        stop_database()
        flush_langfuse()


class DatabaseGate:
    """Leave /health open while a sleeping database is still waking."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") != "/health":
            ready = await asyncio.to_thread(wait_for_database, 2)
            if not ready:
                response = JSONResponse(
                    status_code=503,
                    content={"detail": "Database is still starting. Retry shortly."},
                    headers={"Retry-After": "5"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


app = FastAPI(title="Salon Booking Voice Agent API", lifespan=lifespan)

app.add_middleware(DatabaseGate)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_origin_regex=r"https://salon-agent[a-z0-9-]*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router, prefix="/api/auth")
app.include_router(admin_router, prefix="/api/admin")
app.include_router(bookings_router, prefix="/api")
app.include_router(wallet_router, prefix="/api")
app.include_router(voice_router, prefix="/api")
app.include_router(calender_test_router, prefix="/api/calender-test")


@app.get("/health")
def health():
    return {"status": "ok", "database": "ready" if database_ready() else "starting"}
