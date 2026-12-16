"""SQLite connection management, schema definition, and transaction helpers."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.config import DB_PATH, SQLITE_BUSY_TIMEOUT_MS

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS drivers (
    driver_id          TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    licence_class      TEXT NOT NULL CHECK (licence_class IN ('LMV', 'HMV')),
    hazmat_certified   INTEGER NOT NULL CHECK (hazmat_certified IN (0, 1)),
    depot              TEXT NOT NULL CHECK (depot IN ('DEL', 'BOM', 'BLR', 'HYD')),
    hours_driven_today REAL NOT NULL CHECK (hours_driven_today >= 0.0),
    on_duty            INTEGER NOT NULL CHECK (on_duty IN (0, 1)),
    rating             REAL NOT NULL CHECK (rating >= 1.0 AND rating <= 5.0)
);

CREATE TABLE IF NOT EXISTS trucks (
    truck_id        TEXT PRIMARY KEY,
    type            TEXT NOT NULL,
    capacity_kg     REAL NOT NULL CHECK (capacity_kg > 0.0),
    capacity_m3     REAL NOT NULL CHECK (capacity_m3 > 0.0),
    gvw_kg          REAL NOT NULL CHECK (gvw_kg > 0.0),
    refrigerated    INTEGER NOT NULL CHECK (refrigerated IN (0, 1)),
    hazmat_approved INTEGER NOT NULL CHECK (hazmat_approved IN (0, 1)),
    depot           TEXT NOT NULL CHECK (depot IN ('DEL', 'BOM', 'BLR', 'HYD')),
    status          TEXT NOT NULL CHECK (status IN ('available', 'maintenance'))
);

CREATE TABLE IF NOT EXISTS assignments (
    order_id        TEXT PRIMARY KEY,
    payload_hash    TEXT NOT NULL,
    customer        TEXT NOT NULL,
    priority        TEXT NOT NULL CHECK (priority IN ('express', 'standard')),
    depot           TEXT NOT NULL CHECK (depot IN ('DEL', 'BOM', 'BLR', 'HYD')),
    driver_id       TEXT NOT NULL REFERENCES drivers(driver_id),
    truck_id        TEXT NOT NULL REFERENCES trucks(truck_id),
    distance_km     REAL NOT NULL CHECK (distance_km >= 0.0),
    estimated_hours REAL NOT NULL CHECK (estimated_hours > 0.0),
    score           REAL NOT NULL,
    reason          TEXT NOT NULL,
    result_json     TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('assigned', 'completed', 'cancelled')),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_active_driver
    ON assignments(driver_id) WHERE status = 'assigned';

CREATE UNIQUE INDEX IF NOT EXISTS idx_active_truck
    ON assignments(truck_id) WHERE status = 'assigned';
"""


def get_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode, foreign keys, and busy timeout."""
    target = Path(db_path) if db_path is not None else DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(target),
        timeout=SQLITE_BUSY_TIMEOUT_MS / 1000.0,
        isolation_level=None,
        check_same_thread=False,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS};")
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    """Execute a block inside an explicit SQLite transaction."""
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def init_db(db_path: Path | str | None = None) -> None:
    """Atomically initialize the SQLite schema if tables/indexes do not yet exist."""
    conn = get_connection(db_path)
    try:
        with transaction(conn, immediate=True):
            for statement in SCHEMA_SQL.strip().split(";"):
                stmt = statement.strip()
                if stmt:
                    conn.execute(stmt)
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(assignments);").fetchall()
            }
            if cols and "result_json" not in cols:
                existing_count = conn.execute("SELECT COUNT(*) FROM assignments;").fetchone()[0]
                if existing_count > 0:
                    raise RuntimeError(
                        "Legacy 'assignments' table contains existing rows without 'result_json' "
                        "snapshots. Back up or reset the development database before restarting."
                    )
                conn.execute(
                    "ALTER TABLE assignments ADD COLUMN result_json TEXT NOT NULL DEFAULT '{}'"
                )
    finally:
        conn.close()
