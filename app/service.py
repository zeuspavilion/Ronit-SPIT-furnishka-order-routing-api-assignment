"""Transactional service layer for order routing, lifecycle, batching, and queries."""

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from pydantic import ValidationError

from app.db import get_connection, transaction
from app.routing import route_order as evaluate_route
from app.schemas import (
    AssignmentRecord,
    BatchItemResult,
    BatchRoutingResponse,
    DriverRecord,
    OrderInput,
    RoutingFailureResult,
    RoutingSuccessResult,
    TruckRecord,
)

T = TypeVar("T")
MAX_LOCK_RETRIES = 3
LOCK_RETRY_BASE_SEC = 0.02


class DomainError(Exception):
    """Base domain exception independent of HTTP transport."""


class OrderConflictError(DomainError):
    """Raised when an order ID is reused with a different payload or invalid state transition."""


class AssignmentNotFoundError(DomainError):
    """Raised when an assignment for the requested order_id does not exist."""


class DatabaseLockError(DomainError):
    """Raised when SQLite write lock contention persists past bounded retries."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_payload_hash(order: OrderInput) -> str:
    """Compute a deterministic SHA-256 hash over normalized order fields."""
    canonical = json.dumps(order.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _run_immediate_tx(
    db_path: Path | str | None,
    fn: Callable[[sqlite3.Connection], T],
) -> T:
    """Execute fn inside a dedicated connection and BEGIN IMMEDIATE transaction with bounded lock retry."""
    last_exc: sqlite3.OperationalError | None = None
    for attempt in range(MAX_LOCK_RETRIES):
        conn: sqlite3.Connection | None = None
        try:
            conn = get_connection(db_path)
            with transaction(conn, immediate=True):
                return fn(conn)
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and attempt < MAX_LOCK_RETRIES - 1:
                last_exc = exc
                time.sleep(LOCK_RETRY_BASE_SEC * (attempt + 1))
                continue
            if "locked" in msg or "busy" in msg:
                raise DatabaseLockError(f"Database remained busy after {MAX_LOCK_RETRIES} attempts") from exc
            raise
        finally:
            if conn is not None:
                conn.close()
    raise DatabaseLockError("Database lock retry exhausted") from last_exc


def _row_to_driver(row: sqlite3.Row, reserved_drivers: set[str] | None = None) -> DriverRecord:
    on_duty = bool(row["on_duty"])
    is_avail = None
    if reserved_drivers is not None:
        is_avail = on_duty and (row["driver_id"] not in reserved_drivers)
    return DriverRecord(
        driver_id=row["driver_id"],
        name=row["name"],
        licence_class=row["licence_class"],
        hazmat_certified=bool(row["hazmat_certified"]),
        depot=row["depot"],
        hours_driven_today=float(row["hours_driven_today"]),
        on_duty=on_duty,
        rating=float(row["rating"]),
        available=is_avail,
    )


def _row_to_truck(row: sqlite3.Row, reserved_trucks: set[str] | None = None) -> TruckRecord:
    is_avail = None
    if reserved_trucks is not None:
        is_avail = (row["status"] == "available") and (row["truck_id"] not in reserved_trucks)
    return TruckRecord(
        truck_id=row["truck_id"],
        type=row["type"],
        capacity_kg=float(row["capacity_kg"]),
        capacity_m3=float(row["capacity_m3"]),
        gvw_kg=float(row["gvw_kg"]),
        refrigerated=bool(row["refrigerated"]),
        hazmat_approved=bool(row["hazmat_approved"]),
        depot=row["depot"],
        status=row["status"],
        available=is_avail,
    )


def _row_to_assignment(row: sqlite3.Row, *, idempotent_replay: bool = False) -> AssignmentRecord:
    """Reconstruct AssignmentRecord from persisted snapshot without touching current fleet."""
    snapshot = RoutingSuccessResult.model_validate_json(row["result_json"])
    return AssignmentRecord(
        order_id=row["order_id"],
        customer=row["customer"],
        priority=row["priority"],
        assignment_status=row["status"],
        depot=snapshot.depot,
        driver=snapshot.driver,
        truck=snapshot.truck,
        depot_to_pickup_km=snapshot.depot_to_pickup_km,
        pickup_to_drop_km=snapshot.pickup_to_drop_km,
        total_distance_km=snapshot.total_distance_km,
        estimated_hours=snapshot.estimated_hours,
        score=snapshot.score,
        score_breakdown=snapshot.score_breakdown,
        reason=snapshot.reason,
        idempotent_replay=idempotent_replay,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def route_order(
    raw_order: OrderInput | dict[str, Any],
    db_path: Path | str | None = None,
) -> AssignmentRecord | RoutingFailureResult:
    """Atomically validate, check idempotency, route, and persist a single order."""
    order = raw_order if isinstance(raw_order, OrderInput) else OrderInput.model_validate(raw_order)
    payload_hash = compute_payload_hash(order)

    def _op(conn: sqlite3.Connection) -> AssignmentRecord | RoutingFailureResult:
        existing = conn.execute(
            "SELECT * FROM assignments WHERE order_id = ?",
            (order.order_id,),
        ).fetchone()

        if existing is not None:
            if existing["payload_hash"] != payload_hash:
                raise OrderConflictError(
                    f"Order '{order.order_id}' already exists with a different payload."
                )
            return _row_to_assignment(existing, idempotent_replay=True)

        reserved_rows = conn.execute(
            "SELECT driver_id, truck_id FROM assignments WHERE status = 'assigned'"
        ).fetchall()
        reserved_drivers = {r["driver_id"] for r in reserved_rows}
        reserved_trucks = {r["truck_id"] for r in reserved_rows}

        drivers = [_row_to_driver(r) for r in conn.execute("SELECT * FROM drivers ORDER BY driver_id").fetchall()]
        trucks = [_row_to_truck(r) for r in conn.execute("SELECT * FROM trucks ORDER BY truck_id").fetchall()]

        result = evaluate_route(
            order=order,
            drivers=drivers,
            trucks=trucks,
            reserved_driver_ids=reserved_drivers,
            reserved_truck_ids=reserved_trucks,
        )

        if isinstance(result, RoutingFailureResult):
            return result

        now = _utc_now_iso()
        result_json = result.model_dump_json()

        try:
            conn.execute(
                """
                INSERT INTO assignments (
                    order_id, payload_hash, customer, priority, depot,
                    driver_id, truck_id, distance_km, estimated_hours,
                    score, reason, result_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'assigned', ?, ?)
                """,
                (
                    order.order_id,
                    payload_hash,
                    order.customer,
                    order.priority,
                    result.depot,
                    result.driver.driver_id,
                    result.truck.truck_id,
                    result.total_distance_km,
                    result.estimated_hours,
                    result.score,
                    result.reason,
                    result_json,
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise OrderConflictError(
                f"Failed to reserve assignment for '{order.order_id}' due to constraint conflict."
            ) from exc

        created_row = conn.execute(
            "SELECT * FROM assignments WHERE order_id = ?",
            (order.order_id,),
        ).fetchone()
        return _row_to_assignment(created_row, idempotent_replay=False)

    return _run_immediate_tx(db_path, _op)


def cancel_assignment(
    order_id: str,
    db_path: Path | str | None = None,
) -> AssignmentRecord:
    """Cancel an active assignment, releasing driver and truck without incrementing hours."""

    def _op(conn: sqlite3.Connection) -> AssignmentRecord:
        existing = conn.execute(
            "SELECT * FROM assignments WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if existing is None:
            raise AssignmentNotFoundError(f"Assignment '{order_id}' not found.")

        status = existing["status"]
        if status == "completed":
            raise OrderConflictError(f"Cannot cancel completed assignment '{order_id}'.")
        if status == "cancelled":
            return _row_to_assignment(existing, idempotent_replay=True)

        now = _utc_now_iso()
        conn.execute(
            "UPDATE assignments SET status = 'cancelled', updated_at = ? WHERE order_id = ?",
            (now, order_id),
        )
        updated = conn.execute("SELECT * FROM assignments WHERE order_id = ?", (order_id,)).fetchone()
        return _row_to_assignment(updated, idempotent_replay=False)

    return _run_immediate_tx(db_path, _op)


def complete_assignment(
    order_id: str,
    db_path: Path | str | None = None,
) -> AssignmentRecord:
    """Mark an active assignment completed, add full-precision hours to driver, and release resources."""

    def _op(conn: sqlite3.Connection) -> AssignmentRecord:
        existing = conn.execute(
            "SELECT * FROM assignments WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if existing is None:
            raise AssignmentNotFoundError(f"Assignment '{order_id}' not found.")

        status = existing["status"]
        if status == "cancelled":
            raise OrderConflictError(f"Cannot complete cancelled assignment '{order_id}'.")
        if status == "completed":
            return _row_to_assignment(existing, idempotent_replay=True)

        now = _utc_now_iso()
        conn.execute(
            "UPDATE drivers SET hours_driven_today = hours_driven_today + ? WHERE driver_id = ?",
            (float(existing["estimated_hours"]), existing["driver_id"]),
        )
        conn.execute(
            "UPDATE assignments SET status = 'completed', updated_at = ? WHERE order_id = ?",
            (now, order_id),
        )
        updated = conn.execute("SELECT * FROM assignments WHERE order_id = ?", (order_id,)).fetchone()
        return _row_to_assignment(updated, idempotent_replay=False)

    return _run_immediate_tx(db_path, _op)


def route_batch(
    raw_orders: Sequence[Any],
    db_path: Path | str | None = None,
) -> BatchRoutingResponse:
    """Route a batch using deterministic greedy priority ordering while preserving input indexes."""
    results_by_idx: dict[int, BatchItemResult] = {}
    valid_orders: list[tuple[int, OrderInput]] = []

    for idx, item in enumerate(raw_orders):
        if isinstance(item, OrderInput):
            valid_orders.append((idx, item))
        else:
            try:
                parsed = OrderInput.model_validate(item)
                valid_orders.append((idx, parsed))
            except ValidationError as exc:
                raw_oid = item.get("order_id") if isinstance(item, dict) else None
                results_by_idx[idx] = BatchItemResult(
                    index=idx,
                    order_id=str(raw_oid) if raw_oid is not None else None,
                    outcome="invalid_input",
                    error=str(exc),
                )

    # Deterministic greedy allocation order:
    # 1. Express before standard
    # 2. More specialized cargo requirements first (temp_controlled + hazmat)
    # 3. Higher weight first
    # 4. Original input index
    valid_orders.sort(
        key=lambda pair: (
            0 if pair[1].priority == "express" else 1,
            -(int(pair[1].temp_controlled) + int(pair[1].hazmat)),
            -pair[1].weight_kg,
            pair[0],
        )
    )

    for idx, order in valid_orders:
        try:
            outcome = route_order(order, db_path=db_path)
            if isinstance(outcome, AssignmentRecord):
                results_by_idx[idx] = BatchItemResult(
                    index=idx,
                    order_id=order.order_id,
                    outcome="routed",
                    assignment=outcome,
                )
            else:
                results_by_idx[idx] = BatchItemResult(
                    index=idx,
                    order_id=order.order_id,
                    outcome="unroutable",
                    failure=outcome,
                )
        except OrderConflictError as exc:
            results_by_idx[idx] = BatchItemResult(
                index=idx,
                order_id=order.order_id,
                outcome="conflict",
                error=str(exc),
            )

    ordered_results = [results_by_idx[i] for i in range(len(raw_orders))]
    return BatchRoutingResponse(
        total=len(ordered_results),
        routed_count=sum(1 for r in ordered_results if r.outcome == "routed"),
        unroutable_count=sum(1 for r in ordered_results if r.outcome == "unroutable"),
        invalid_count=sum(1 for r in ordered_results if r.outcome == "invalid_input"),
        conflict_count=sum(1 for r in ordered_results if r.outcome == "conflict"),
        results=ordered_results,
    )


def list_drivers(
    available_only: bool = False,
    db_path: Path | str | None = None,
) -> list[DriverRecord]:
    """List drivers with real-time availability derived from on_duty and active assignments."""
    conn = get_connection(db_path)
    try:
        reserved = {
            r["driver_id"]
            for r in conn.execute("SELECT driver_id FROM assignments WHERE status = 'assigned'").fetchall()
        }
        rows = conn.execute("SELECT * FROM drivers ORDER BY driver_id").fetchall()
        drivers = [_row_to_driver(r, reserved) for r in rows]
        if available_only:
            return [d for d in drivers if d.available]
        return drivers
    finally:
        conn.close()


def list_trucks(
    available_only: bool = False,
    db_path: Path | str | None = None,
) -> list[TruckRecord]:
    """List trucks with real-time availability derived from status and active assignments."""
    conn = get_connection(db_path)
    try:
        reserved = {
            r["truck_id"]
            for r in conn.execute("SELECT truck_id FROM assignments WHERE status = 'assigned'").fetchall()
        }
        rows = conn.execute("SELECT * FROM trucks ORDER BY truck_id").fetchall()
        trucks = [_row_to_truck(r, reserved) for r in rows]
        if available_only:
            return [t for t in trucks if t.available]
        return trucks
    finally:
        conn.close()


def list_assignments(
    status: str | None = None,
    db_path: Path | str | None = None,
) -> list[AssignmentRecord]:
    """List persisted assignments, optionally filtered by assignment status."""
    conn = get_connection(db_path)
    try:
        if status is not None:
            rows = conn.execute(
                "SELECT * FROM assignments WHERE status = ? ORDER BY created_at, order_id",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM assignments ORDER BY created_at, order_id"
            ).fetchall()
        return [_row_to_assignment(r) for r in rows]
    finally:
        conn.close()


def get_assignment(
    order_id: str,
    db_path: Path | str | None = None,
) -> AssignmentRecord:
    """Fetch a single persisted assignment by order_id."""
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM assignments WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if row is None:
            raise AssignmentNotFoundError(f"Assignment '{order_id}' not found.")
        return _row_to_assignment(row)
    finally:
        conn.close()
