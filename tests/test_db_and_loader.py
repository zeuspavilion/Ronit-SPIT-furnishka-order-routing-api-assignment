"""Phase 1 tests: SQLite schema, pragmas, constraints, and defensive CSV ingestion."""

import sqlite3
from pathlib import Path

import pytest

from app.config import DATA_DIR
from app.db import get_connection, init_db, transaction
from app.loader import initialize_fleet, parse_drivers_csv, parse_trucks_csv


def test_db_pragmas_and_schema(temp_db_path: Path) -> None:
    """Schema initializes with WAL mode, foreign keys, busy timeout, tables, and partial indexes."""
    init_db(temp_db_path)
    conn = get_connection(temp_db_path)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]

        assert journal_mode.lower() == "wal"
        assert foreign_keys == 1
        assert busy_timeout == 1000

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        assert {"drivers", "trucks", "assignments"}.issubset(tables)

        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index';"
            ).fetchall()
        }
        assert {"idx_active_driver", "idx_active_truck"}.issubset(indexes)
    finally:
        conn.close()


def test_initialize_fleet_loads_all_valid_csv_records(temp_db_path: Path) -> None:
    """All 30 drivers and 32 trucks from data/ load cleanly with zero errors."""
    report = initialize_fleet(db_path=temp_db_path, data_dir=DATA_DIR)

    assert report.already_initialized is False
    assert report.drivers_loaded == 30
    assert report.drivers_skipped == 0
    assert report.trucks_loaded == 32
    assert report.trucks_skipped == 0
    assert report.errors == []

    conn = get_connection(temp_db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM drivers").fetchone()[0] == 30
        assert conn.execute("SELECT COUNT(*) FROM trucks").fetchone()[0] == 32
    finally:
        conn.close()


def test_initialize_fleet_is_idempotent_and_preserves_state(temp_db_path: Path) -> None:
    """Repeated initialization does not duplicate rows or overwrite updated driver hours."""
    first = initialize_fleet(db_path=temp_db_path, data_dir=DATA_DIR)
    assert first.drivers_loaded == 30
    assert first.trucks_loaded == 32

    conn = get_connection(temp_db_path)
    try:
        with transaction(conn, immediate=True):
            conn.execute(
                "UPDATE drivers SET hours_driven_today = 7.25 WHERE driver_id = 'D003'"
            )
    finally:
        conn.close()

    second = initialize_fleet(db_path=temp_db_path, data_dir=DATA_DIR)
    assert second.already_initialized is True
    assert second.drivers_loaded == 0
    assert second.trucks_loaded == 0

    conn = get_connection(temp_db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM drivers").fetchone()[0] == 30
        assert conn.execute("SELECT COUNT(*) FROM trucks").fetchone()[0] == 32
        hours = conn.execute(
            "SELECT hours_driven_today FROM drivers WHERE driver_id = 'D003'"
        ).fetchone()[0]
        assert hours == pytest.approx(7.25)
    finally:
        conn.close()


def test_db_check_and_foreign_key_constraints(temp_db_path: Path) -> None:
    """SQLite enforces CHECK constraints and foreign keys."""
    initialize_fleet(db_path=temp_db_path, data_dir=DATA_DIR)
    conn = get_connection(temp_db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO drivers VALUES ('D999', 'Bad Depot', 'LMV', 0, 'XYZ', 0.0, 1, 4.0)
                """
            )

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO trucks VALUES ('T999', 'mini', 0, 4.0, 1800, 0, 0, 'DEL', 'available')
                """
            )

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO assignments VALUES (
                    'O9999', 'hash1', 'Cust', 'standard', 'DEL',
                    'NON_EXISTENT_DRIVER', 'T001', 10.0, 1.0, 0.1, 'reason', '{}',
                    'assigned', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                )
                """
            )
    finally:
        conn.close()


def test_partial_unique_indexes_prevent_double_booking(temp_db_path: Path) -> None:
    """Active ('assigned') driver/truck cannot be booked twice, while completed/cancelled rows are allowed."""
    initialize_fleet(db_path=temp_db_path, data_dir=DATA_DIR)
    conn = get_connection(temp_db_path)
    try:
        conn.execute(
            """
            INSERT INTO assignments VALUES (
                'O1001', 'h1', 'Cust 1', 'standard', 'DEL',
                'D005', 'T001', 15.0, 0.875, 0.2, 'selected', '{}',
                'assigned', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            )
            """
        )

        # Same driver, different truck while 'assigned' -> IntegrityError
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO assignments VALUES (
                    'O1002', 'h2', 'Cust 2', 'standard', 'DEL',
                    'D005', 'T002', 15.0, 0.875, 0.2, 'selected', '{}',
                    'assigned', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                )
                """
            )

        # Different driver, same truck while 'assigned' -> IntegrityError
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO assignments VALUES (
                    'O1003', 'h3', 'Cust 3', 'standard', 'DEL',
                    'D009', 'T001', 15.0, 0.875, 0.2, 'selected', '{}',
                    'assigned', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                )
                """
            )

        # Mark O1001 completed -> same driver and truck can now be assigned again
        conn.execute("UPDATE assignments SET status = 'completed' WHERE order_id = 'O1001'")
        conn.execute(
            """
            INSERT INTO assignments VALUES (
                'O1004', 'h4', 'Cust 4', 'express', 'DEL',
                'D005', 'T001', 12.0, 0.8, 0.15, 'selected', '{}',
                'assigned', '2026-01-01T01:00:00Z', '2026-01-01T01:00:00Z'
            )
            """
        )
    finally:
        conn.close()


def test_defensive_csv_parsing_skips_invalid_and_duplicate_rows(tmp_path: Path) -> None:
    """Invalid and duplicate rows in CSVs are skipped with clear error messages."""
    drivers_csv = tmp_path / "drivers.csv"
    drivers_csv.write_text(
        "driver_id,name,licence_class,hazmat_certified,depot,hours_driven_today,on_duty,rating\n"
        "D001,Ravi Kumar,HMV,true,DEL,1.5,true,4.5\n"
        "D001,Duplicate Ravi,HMV,true,DEL,1.5,true,4.5\n"
        "D002,Bad Rating,LMV,false,BOM,0.0,true,6.0\n"
        "D003,Bad Depot,LMV,false,PNQ,0.0,true,4.0\n"
        "D004,Bad Bool,LMV,maybe,BLR,0.0,true,4.0\n",
        encoding="utf-8",
    )
    valid_drivers, driver_errors = parse_drivers_csv(drivers_csv)
    assert len(valid_drivers) == 1
    assert valid_drivers[0][0] == "D001"
    assert len(driver_errors) == 4

    trucks_csv = tmp_path / "trucks.csv"
    trucks_csv.write_text(
        "truck_id,type,capacity_kg,capacity_m3,gvw_kg,refrigerated,hazmat_approved,depot,status\n"
        "T001,mini,750,4.0,1800,false,false,DEL,available\n"
        "T001,mini,750,4.0,1800,false,false,DEL,available\n"
        "T002,lcv,-100,12.0,4500,false,false,BOM,available\n"
        "T003,lcv,2000,12.0,4500,false,false,BLR,broken\n",
        encoding="utf-8",
    )
    valid_trucks, truck_errors = parse_trucks_csv(trucks_csv)
    assert len(valid_trucks) == 1
    assert valid_trucks[0][0] == "T001"
    assert len(truck_errors) == 3


def test_missing_csv_columns_raises_value_error(tmp_path: Path) -> None:
    """Missing required header columns fail fast with ValueError."""
    bad_csv = tmp_path / "drivers.csv"
    bad_csv.write_text("driver_id,name\nD001,Ravi\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing required columns"):
        parse_drivers_csv(bad_csv)


def test_csv_rejects_nan_and_infinity(tmp_path: Path) -> None:
    """Numeric CSV validation rejects NaN, inf, and -inf."""
    drivers_csv = tmp_path / "drivers.csv"
    drivers_csv.write_text(
        "driver_id,name,licence_class,hazmat_certified,depot,hours_driven_today,on_duty,rating\n"
        "D001,Nan Driver,LMV,false,DEL,nan,true,4.0\n"
        "D002,Inf Driver,LMV,false,DEL,0.0,true,inf\n"
        "D003,NegInf Driver,LMV,false,DEL,-inf,true,4.0\n",
        encoding="utf-8",
    )
    valid_drivers, errors = parse_drivers_csv(drivers_csv)
    assert valid_drivers == []
    assert len(errors) == 3

    trucks_csv = tmp_path / "trucks.csv"
    trucks_csv.write_text(
        "truck_id,type,capacity_kg,capacity_m3,gvw_kg,refrigerated,hazmat_approved,depot,status\n"
        "T001,mini,nan,4.0,1800,false,false,DEL,available\n"
        "T002,mini,750,inf,1800,false,false,DEL,available\n"
        "T003,mini,750,4.0,-inf,false,false,DEL,available\n",
        encoding="utf-8",
    )
    valid_trucks, truck_errors = parse_trucks_csv(trucks_csv)
    assert valid_trucks == []
    assert len(truck_errors) == 3


def test_initialize_fleet_rolls_back_on_failure(tmp_path: Path) -> None:
    """If fleet initialization fails mid-transaction, no partial driver rows are committed."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "drivers.csv").write_text(
        "driver_id,name,licence_class,hazmat_certified,depot,hours_driven_today,on_duty,rating\n"
        "D001,Ravi Kumar,HMV,true,DEL,1.5,true,4.5\n",
        encoding="utf-8",
    )
    # Intentionally corrupt trucks.csv (missing required columns)
    (data_dir / "trucks.csv").write_text("truck_id,type\nT001,mini\n", encoding="utf-8")

    db_path = tmp_path / "rollback.db"
    with pytest.raises(ValueError, match="missing required columns"):
        initialize_fleet(db_path=db_path, data_dir=data_dir)

    conn = get_connection(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM drivers").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM trucks").fetchone()[0] == 0
    finally:
        conn.close()


def test_legacy_empty_assignments_table_migrates_safely(tmp_path: Path) -> None:
    """Fix 4: Empty legacy assignments table without result_json migrates cleanly."""
    db_path = tmp_path / "legacy_empty.db"
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE assignments (
                order_id TEXT PRIMARY KEY,
                payload_hash TEXT NOT NULL,
                customer TEXT NOT NULL,
                priority TEXT NOT NULL,
                depot TEXT NOT NULL,
                driver_id TEXT NOT NULL,
                truck_id TEXT NOT NULL,
                distance_km REAL NOT NULL,
                estimated_hours REAL NOT NULL,
                score REAL NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
    finally:
        conn.close()

    init_db(db_path)
    conn2 = get_connection(db_path)
    try:
        cols = {r["name"] for r in conn2.execute("PRAGMA table_info(assignments);").fetchall()}
        assert "result_json" in cols
    finally:
        conn2.close()


def test_legacy_populated_assignments_table_fails_explicitly(tmp_path: Path) -> None:
    """Fix 4: Populated legacy assignments table without snapshots fails clearly instead of fabricating/deleting."""
    db_path = tmp_path / "legacy_populated.db"
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE assignments (
                order_id TEXT PRIMARY KEY,
                payload_hash TEXT NOT NULL,
                customer TEXT NOT NULL,
                priority TEXT NOT NULL,
                depot TEXT NOT NULL,
                driver_id TEXT NOT NULL,
                truck_id TEXT NOT NULL,
                distance_km REAL NOT NULL,
                estimated_hours REAL NOT NULL,
                score REAL NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO assignments VALUES (
                'O_OLD', 'h', 'Cust', 'standard', 'DEL', 'D1', 'T1',
                10.0, 0.75, 0.1, 'reason', 'assigned', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            )
            """
        )
    finally:
        conn.close()

    with pytest.raises(RuntimeError, match="without 'result_json'"):
        init_db(db_path)
