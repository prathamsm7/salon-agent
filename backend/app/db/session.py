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
_financial_thread: threading.Thread | None = None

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
    global _thread, _financial_thread
    if _ready.is_set() or (_thread is not None and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_init_db_with_retries, name="db-init", daemon=True)
    _thread.start()
    _financial_thread = threading.Thread(
        target=_run_financial_operations, name="financial-operations", daemon=True
    )
    _financial_thread.start()


def stop_database() -> None:
    _stop.set()


def _run_financial_operations() -> None:
    while not _stop.is_set():
        if _ready.is_set():
            try:
                from app.services.financial_operations import process_pending_operations

                process_pending_operations()
            except Exception:
                logger.exception("Could not process pending financial operations.")
        _stop.wait(5)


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
    from app.db.models_extras import WalletHold  # Register the hold table on shared metadata.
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
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS calendar_revision INTEGER NOT NULL DEFAULT 0;
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS policy_version VARCHAR(80);
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS booking_payment_percent INTEGER;
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS late_refund_percent INTEGER;
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS hold_ttl_minutes INTEGER;
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS total_paise INTEGER;
                        ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancellation_requested_at TIMESTAMPTZ;
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_name = 'wallet_transactions'
                    ) THEN
                        ALTER TABLE wallet_transactions ADD COLUMN IF NOT EXISTS reference VARCHAR(80);
                        ALTER TABLE wallet_transactions ALTER COLUMN amount_inr TYPE NUMERIC(14, 2);
                        ALTER TABLE wallet_transactions
                            DROP CONSTRAINT IF EXISTS wallet_transactions_booking_code_kind_key;
                        CREATE UNIQUE INDEX IF NOT EXISTS uq_wallet_transaction_reference
                            ON wallet_transactions (reference);
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_name = 'financial_operations'
                    ) THEN
                        ALTER TABLE financial_operations
                            ADD COLUMN IF NOT EXISTS lease_token VARCHAR(64);
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_name = 'cancellation_requests'
                    ) THEN
                        ALTER TABLE cancellation_requests
                            DROP CONSTRAINT IF EXISTS cancellation_requests_status_check;
                        ALTER TABLE cancellation_requests
                            ADD CONSTRAINT cancellation_requests_status_check
                            CHECK (
                                status IN (
                                    'REQUESTED',
                                    'COMPLETED',
                                    'UNDER_REVIEW',
                                    'WITHDRAWN'
                                )
                            );
                    END IF;
                    IF EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_name = 'wallet_holds'
                    ) THEN
                        ALTER TABLE wallet_holds ADD COLUMN IF NOT EXISTS operation_key VARCHAR(80);
                        ALTER TABLE wallet_holds ADD COLUMN IF NOT EXISTS status VARCHAR(16);
                        ALTER TABLE wallet_holds ALTER COLUMN amount_inr TYPE NUMERIC(14, 2);
                        UPDATE wallet_holds SET operation_key = 'legacy:' || id::text
                            WHERE operation_key IS NULL;
                        UPDATE wallet_holds SET status = 'EXPIRED' WHERE status IS NULL;
                        ALTER TABLE wallet_holds ALTER COLUMN operation_key SET NOT NULL;
                        ALTER TABLE wallet_holds ALTER COLUMN status SET NOT NULL;
                        DROP INDEX IF EXISTS uq_wallet_hold_booking;
                        CREATE UNIQUE INDEX uq_wallet_hold_booking ON wallet_holds (operation_key);
                    END IF;
                END $$;
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE OR REPLACE FUNCTION validate_wallet_financial_entry()
                RETURNS trigger AS $$
                DECLARE
                    captured NUMERIC(14, 2);
                    refunded NUMERIC(14, 2);
                BEGIN
                    IF NEW.kind NOT IN ('booking_charge', 'booking_refund') THEN
                        RETURN NEW;
                    END IF;
                    PERFORM 1 FROM users WHERE id = NEW.user_id FOR UPDATE;
                    IF NEW.reference IS NULL OR NEW.booking_code IS NULL THEN
                        RAISE EXCEPTION 'A financial operation reference is required';
                    END IF;
                    IF NEW.kind = 'booking_charge' THEN
                        IF NEW.amount_inr >= 0 OR NOT EXISTS (
                            SELECT 1 FROM wallet_holds
                            WHERE operation_key = NEW.reference
                              AND user_id = NEW.user_id
                              AND booking_code = NEW.booking_code
                              AND status = 'ACTIVE'
                              AND expires_at > clock_timestamp()
                              AND amount_inr = -NEW.amount_inr
                        ) THEN
                            RAISE EXCEPTION 'A valid matching active hold is required';
                        END IF;
                    ELSE
                        SELECT COALESCE(-SUM(amount_inr), 0) INTO captured
                        FROM wallet_transactions
                        WHERE user_id = NEW.user_id AND booking_code = NEW.booking_code
                          AND kind = 'booking_charge';
                        SELECT COALESCE(SUM(amount_inr), 0) INTO refunded
                        FROM wallet_transactions
                        WHERE user_id = NEW.user_id AND booking_code = NEW.booking_code
                          AND kind = 'booking_refund';
                        IF NEW.amount_inr <= 0 OR refunded + NEW.amount_inr > captured
                           OR NOT EXISTS (
                               SELECT 1 FROM cancellation_requests r
                               JOIN bookings b ON b.id = r.booking_id
                               WHERE b.code = NEW.booking_code
                                 AND b.user_id = NEW.user_id
                                 AND r.user_id = NEW.user_id
                                 AND r.status = 'REQUESTED'
                                 AND r.eligible_paise = NEW.amount_inr * 100
                                 AND NEW.reference = 'refund:' || b.id::text || ':' || r.id::text
                           ) THEN
                            RAISE EXCEPTION 'The refund is not authorized by captured funds';
                        END IF;
                    END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql;
                """
            )
        )
        connection.execute(
            text(
                """
                DROP TRIGGER IF EXISTS wallet_financial_entry_guard ON wallet_transactions;
                CREATE TRIGGER wallet_financial_entry_guard
                BEFORE INSERT ON wallet_transactions
                FOR EACH ROW EXECUTE FUNCTION validate_wallet_financial_entry();
                """
            )
        )
    with SessionLocal() as db:
        seed(db)
