"""Defensive CSV ingestion and idempotent fleet initialization."""

import csv
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path

from app.config import (
    DATA_DIR,
    DB_PATH,
    VALID_DEPOTS,
    VALID_LICENCE_CLASSES,
    VALID_TRUCK_STATUSES,
)
from app.db import get_connection, init_db, transaction

logger = logging.getLogger(__name__)

DRIVER_COLUMNS = (
    "driver_id",
    "name",
    "licence_class",
    "hazmat_certified",
    "depot",
    "hours_driven_today",
    "on_duty",
    "rating",
)

TRUCK_COLUMNS = (
    "truck_id",
    "type",
    "capacity_kg",
    "capacity_m3",
    "gvw_kg",
    "refrigerated",
    "hazmat_approved",
    "depot",
    "status",
)


@dataclass
class LoadReport:
    """Summary of a fleet initialization run."""

    drivers_loaded: int = 0
    drivers_skipped: int = 0
    trucks_loaded: int = 0
    trucks_skipped: int = 0
    already_initialized: bool = False
    errors: list[str] = field(default_factory=list)


def _parse_non_empty(raw: str | None, field_name: str, row_num: int) -> str:
    if raw is None or not raw.strip():
        raise ValueError(f"row {row_num}: missing or empty '{field_name}'")
    return raw.strip()


def _parse_bool(raw: str | None, field_name: str, row_num: int) -> int:
    val = _parse_non_empty(raw, field_name, row_num).lower()
    if val == "true":
        return 1
    if val == "false":
        return 0
    raise ValueError(f"row {row_num}: invalid boolean '{raw}' for '{field_name}'")


def _parse_float(
    raw: str | None,
    field_name: str,
    row_num: int,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    strict_min: bool = False,
) -> float:
    text = _parse_non_empty(raw, field_name, row_num)
    try:
        num = float(text)
    except ValueError as exc:
        raise ValueError(f"row {row_num}: non-numeric '{raw}' for '{field_name}'") from exc
    if not math.isfinite(num):
        raise ValueError(f"row {row_num}: non-finite '{raw}' for '{field_name}'")
    if min_val is not None:
        if strict_min and num <= min_val:
            raise ValueError(f"row {row_num}: '{field_name}' must be > {min_val}, got {num}")
        if not strict_min and num < min_val:
            raise ValueError(f"row {row_num}: '{field_name}' must be >= {min_val}, got {num}")
    if max_val is not None and num > max_val:
        raise ValueError(f"row {row_num}: '{field_name}' must be <= {max_val}, got {num}")
    return num


def _parse_enum(raw: str | None, allowed: frozenset[str], field_name: str, row_num: int) -> str:
    val = _parse_non_empty(raw, field_name, row_num)
    if val not in allowed:
        raise ValueError(f"row {row_num}: invalid '{field_name}'='{val}', expected one of {sorted(allowed)}")
    return val


def _validate_columns(actual: list[str] | None, expected: tuple[str, ...], filename: str) -> None:
    if actual is None:
        raise ValueError(f"{filename}: CSV file is empty or missing header")
    missing = [col for col in expected if col not in actual]
    if missing:
        raise ValueError(f"{filename}: missing required columns {missing}")


def parse_drivers_csv(csv_path: Path) -> tuple[list[tuple], list[str]]:
    """Read and validate drivers.csv, returning valid DB tuples and error messages."""
    valid_rows: list[tuple] = []
    errors: list[str] = []
    seen_ids: set[str] = set()

    with csv_path.open("r", newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        _validate_columns(reader.fieldnames, DRIVER_COLUMNS, csv_path.name)

        for row_num, row in enumerate(reader, start=2):
            try:
                driver_id = _parse_non_empty(row.get("driver_id"), "driver_id", row_num)
                if driver_id in seen_ids:
                    raise ValueError(f"row {row_num}: duplicate driver_id '{driver_id}'")
                name = _parse_non_empty(row.get("name"), "name", row_num)
                licence_class = _parse_enum(row.get("licence_class"), VALID_LICENCE_CLASSES, "licence_class", row_num)
                hazmat_certified = _parse_bool(row.get("hazmat_certified"), "hazmat_certified", row_num)
                depot = _parse_enum(row.get("depot"), VALID_DEPOTS, "depot", row_num)
                hours_driven_today = _parse_float(
                    row.get("hours_driven_today"), "hours_driven_today", row_num, min_val=0.0
                )
                on_duty = _parse_bool(row.get("on_duty"), "on_duty", row_num)
                rating = _parse_float(row.get("rating"), "rating", row_num, min_val=1.0, max_val=5.0)
            except ValueError as exc:
                msg = f"drivers.csv {exc}"
                logger.warning("Skipping invalid driver row: %s", msg)
                errors.append(msg)
                continue

            seen_ids.add(driver_id)
            valid_rows.append(
                (driver_id, name, licence_class, hazmat_certified, depot, hours_driven_today, on_duty, rating)
            )

    return valid_rows, errors


def parse_trucks_csv(csv_path: Path) -> tuple[list[tuple], list[str]]:
    """Read and validate trucks.csv, returning valid DB tuples and error messages."""
    valid_rows: list[tuple] = []
    errors: list[str] = []
    seen_ids: set[str] = set()

    with csv_path.open("r", newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        _validate_columns(reader.fieldnames, TRUCK_COLUMNS, csv_path.name)

        for row_num, row in enumerate(reader, start=2):
            try:
                truck_id = _parse_non_empty(row.get("truck_id"), "truck_id", row_num)
                if truck_id in seen_ids:
                    raise ValueError(f"row {row_num}: duplicate truck_id '{truck_id}'")
                truck_type = _parse_non_empty(row.get("type"), "type", row_num)
                capacity_kg = _parse_float(row.get("capacity_kg"), "capacity_kg", row_num, min_val=0.0, strict_min=True)
                capacity_m3 = _parse_float(row.get("capacity_m3"), "capacity_m3", row_num, min_val=0.0, strict_min=True)
                gvw_kg = _parse_float(row.get("gvw_kg"), "gvw_kg", row_num, min_val=0.0, strict_min=True)
                refrigerated = _parse_bool(row.get("refrigerated"), "refrigerated", row_num)
                hazmat_approved = _parse_bool(row.get("hazmat_approved"), "hazmat_approved", row_num)
                depot = _parse_enum(row.get("depot"), VALID_DEPOTS, "depot", row_num)
                status = _parse_enum(row.get("status"), VALID_TRUCK_STATUSES, "status", row_num)
            except ValueError as exc:
                msg = f"trucks.csv {exc}"
                logger.warning("Skipping invalid truck row: %s", msg)
                errors.append(msg)
                continue

            seen_ids.add(truck_id)
            valid_rows.append(
                (truck_id, truck_type, capacity_kg, capacity_m3, gvw_kg, refrigerated, hazmat_approved, depot, status)
            )

    return valid_rows, errors


def initialize_fleet(
    db_path: Path | str | None = None,
    data_dir: Path | str | None = None,
) -> LoadReport:
    """Initialize SQLite schema and idempotently seed drivers and trucks from CSVs.

    If drivers or trucks already exist in the database, existing records are preserved
    so restarts never overwrite updated driver hours or active assignments.
    """
    target_db = Path(db_path) if db_path is not None else DB_PATH
    source_dir = Path(data_dir) if data_dir is not None else DATA_DIR

    init_db(target_db)
    report = LoadReport()

    conn = get_connection(target_db)
    try:
        with transaction(conn, immediate=True):
            driver_count = conn.execute("SELECT COUNT(*) FROM drivers").fetchone()[0]
            truck_count = conn.execute("SELECT COUNT(*) FROM trucks").fetchone()[0]

            if driver_count > 0 and truck_count > 0:
                report.already_initialized = True
                return report

            if driver_count == 0:
                drivers, driver_errors = parse_drivers_csv(source_dir / "drivers.csv")
                report.errors.extend(driver_errors)
                report.drivers_skipped = len(driver_errors)
                conn.executemany(
                    """
                    INSERT INTO drivers (
                        driver_id, name, licence_class, hazmat_certified,
                        depot, hours_driven_today, on_duty, rating
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    drivers,
                )
                report.drivers_loaded = len(drivers)

            if truck_count == 0:
                trucks, truck_errors = parse_trucks_csv(source_dir / "trucks.csv")
                report.errors.extend(truck_errors)
                report.trucks_skipped = len(truck_errors)
                conn.executemany(
                    """
                    INSERT INTO trucks (
                        truck_id, type, capacity_kg, capacity_m3, gvw_kg,
                        refrigerated, hazmat_approved, depot, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    trucks,
                )
                report.trucks_loaded = len(trucks)
    finally:
        conn.close()

    return report
