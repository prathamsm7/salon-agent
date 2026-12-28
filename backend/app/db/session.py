"""PostgreSQL engine and session factory."""

import logging
import os
import threading
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.exc import InterfaceError, OperationalError, TimeoutError as SATimeoutError
from sqlalchemy.orm import sessionmaker

logger = logging.getLogger("uvicorn.error")

# A sleeping hosted Postgres often refuses connections for a minute. Keep
# retrying from a background thread so the process can pass health checks.
_RETRYABLE = (OperationalError, InterfaceError, SATimeoutError, OSError, TimeoutError)
_ready = threading.Event()
_stop = threading.Event()
_thread: threading.Thread | None = None

BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BACKEND_DIR / ".env")

def _sqlalchemy_url(url: str) -> str:
    """Accept the postgres URLs hosts provide and use the psycopg driver."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    url = _public_render_host(url)
    if url.startswith("postgresql+"):
        return url
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def _public_render_host(url: str) -> str:
    """Docker on Render cannot resolve the private dpg- hostname."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if "." in host or not host.startswith("dpg-"):
        return url
    public = f"{host}.oregon-postgres.render.com"
    at = url.rfind("@")
    if at < 0 or not url.startswith(host, at + 1):
        return url
    url = url[: at + 1] + public + url[at + 1 + len(host) :]
    if "sslmode=" not in url:
        url += ("&" if "?" in url else "?") + "sslmode=require"
    return url


def database_host() -> str:
    return urlparse(DATABASE_URL).hostname or "unknown"


DATABASE_URL = _sqlalchemy_url(os.environ.get("DATABASE_URL", ""))
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is required")

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=300,
    connect_args={
        "prepare_threshold": None,
        "connect_timeout": 5,
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    },
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def database_ready() -> bool:
    return _ready.is_set()


def wait_for_database(timeout: float) -> bool:
    return _ready.wait(timeout)


def start_database() -> None:
    """Connect, create tables, and seed without blocking the web server."""
    global _thread
    if _ready.is_set() or (_thread is not None and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_init_db_with_retries, name="db-init", daemon=True)
    _thread.start()


def stop_database() -> None:
    _stop.set()


def _init_db_with_retries() -> None:
    attempt = 0
    while not _stop.is_set():
        attempt += 1
        try:
            _init_db_once()
        except _RETRYABLE as exc:
            engine.dispose()
            delay = min(10.0, 1.5 * attempt)
            logger.warning(
                "Database connection dropped during startup (attempt %s, host %s): %s. Retrying in %.0f seconds.",
                attempt,
                database_host(),
                _error_line(exc),
                delay,
            )
            if _stop.wait(delay):
                return
            continue
        except Exception:
            logger.exception("Database startup failed and will not be retried.")
            return
        _ready.set()
        logger.info("Database ready after %s attempt(s).", attempt)
        return


def _error_line(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    line = text[0] if text else exc.__class__.__name__
    return line[:300]


def _init_db_once() -> None:
    from sqlalchemy import text

    from app.db.models import Base
    from app.db.seed import seed

    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'bookings' AND column_name = 'code'
                    ) THEN
                        ALTER TABLE bookings ALTER COLUMN code TYPE VARCHAR(80);
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'users' AND column_name = 'phone'
                    ) THEN
                        ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(254);
                        ALTER TABLE users ALTER COLUMN phone DROP NOT NULL;
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email ON users (email);
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'otp_codes' AND column_name = 'phone'
                    ) THEN
                        ALTER TABLE otp_codes ADD COLUMN IF NOT EXISTS email VARCHAR(254);
                        ALTER TABLE otp_codes ALTER COLUMN phone DROP NOT NULL;
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_otp_codes_email ON otp_codes (email);
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_name = 'bookings'
                    ) THEN
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS google_event_id VARCHAR(256);
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS google_calendar_id VARCHAR(256);
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_name = 'wallet_transactions'
                    ) THEN
                        ALTER TABLE wallet_transactions ADD COLUMN IF NOT EXISTS reference VARCHAR(80);
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_transaction_reference
                            ON wallet_transactions (reference);
                    END IF;
                END $$;
                """
            )
        )
    with SessionLocal() as db:
        seed(db)
