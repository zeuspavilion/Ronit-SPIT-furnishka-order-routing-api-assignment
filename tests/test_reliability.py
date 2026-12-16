"""Phase 3 tests: idempotency, concurrency, atomicity, and restart persistence."""

import sqlite3
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from app.config import DEPOTS
from app.db import get_connection, init_db, transaction
from app.loader import initialize_fleet
from app.schemas import RoutingFailureResult
from app.service import (
    AssignmentRecord,
    OrderConflictError,
    cancel_assignment,
    complete_assignment,
    compute_payload_hash,
    list_assignments,
    list_drivers,
    route_order,
)


def _order(order_id: str = "O7001", **overrides) -> dict:
    d_lat, d_lon = DEPOTS["DEL"]
    base = {
        "order_id": order_id,
        "customer": "Customer 01",
        "pickup_lat": d_lat,
        "pickup_lon": d_lon,
        "drop_lat": d_lat + 0.03,
        "drop_lon": d_lon + 0.04,
        "weight_kg": 500,
        "volume_m3": 2.5,
        "temp_controlled": False,
        "hazmat": False,
        "priority": "standard",
    }
    base.update(overrides)
    return base


def _seed(db_path: Path, drivers: list[tuple], trucks: list[tuple]) -> None:
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        with transaction(conn, immediate=True):
            conn.executemany("INSERT INTO drivers VALUES (?, ?, ?, ?, ?, ?, ?, ?)", drivers)
            conn.executemany("INSERT INTO trucks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", trucks)
    finally:
        conn.close()


# ---- Idempotency ----

def test_idempotency_equivalent_numeric_payloads_and_snapshot_preservation(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 1.25, 1, 4.5)],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )

    o_int = _order("O7001", weight_kg=500)
    o_float = _order("O7001", weight_kg=500.0)
    assert compute_payload_hash(
        __import__("app.schemas", fromlist=["OrderInput"]).OrderInput.model_validate(o_int)
    ) == compute_payload_hash(
        __import__("app.schemas", fromlist=["OrderInput"]).OrderInput.model_validate(o_float)
    )

    first = route_order(o_int, db_path=temp_db_path)
    assert isinstance(first, AssignmentRecord)
    assert first.idempotent_replay is False
    assert first.driver.hours_driven_today == pytest.approx(1.25)

    # Complete O7001 -> driver hours increase, status becomes completed
    completed = complete_assignment("O7001", db_path=temp_db_path)
    assert completed.assignment_status == "completed"

    # Retry O7001 with equivalent float payload -> returns completed state AND original assignment-time driver hours
    replay = route_order(o_float, db_path=temp_db_path)
    assert isinstance(replay, AssignmentRecord)
    assert replay.idempotent_replay is True
    assert replay.assignment_status == "completed"
    assert replay.driver.hours_driven_today == pytest.approx(1.25)

    # Retry with different payload -> OrderConflictError
    with pytest.raises(OrderConflictError):
        route_order(_order("O7001", weight_kg=501.0), db_path=temp_db_path)


def test_retry_cancelled_order_preserves_terminal_state(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 0.0, 1, 4.5)],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )
    route_order(_order("O7002"), db_path=temp_db_path)
    cancel_assignment("O7002", db_path=temp_db_path)

    replay = route_order(_order("O7002"), db_path=temp_db_path)
    assert isinstance(replay, AssignmentRecord)
    assert replay.assignment_status == "cancelled"
    assert replay.idempotent_replay is True


def test_unroutable_order_can_be_retried_after_resources_freed(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 0.0, 1, 4.5)],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )
    route_order(_order("O_FIRST"), db_path=temp_db_path)

    fail = route_order(_order("O_SECOND"), db_path=temp_db_path)
    assert isinstance(fail, RoutingFailureResult)

    # Cancel first order -> second order can now be routed with same order_id
    cancel_assignment("O_FIRST", db_path=temp_db_path)
    ok = route_order(_order("O_SECOND"), db_path=temp_db_path)
    assert isinstance(ok, AssignmentRecord)
    assert ok.assignment_status == "assigned"


# ---- Concurrency (real threads + barriers) ----

def _run_concurrent(callables: list) -> list:
    barrier = threading.Barrier(len(callables))
    results: list = [None] * len(callables)

    def _worker(idx: int, fn) -> None:
        barrier.wait()
        try:
            results[idx] = fn()
        except Exception as exc:  # noqa: BLE001
            results[idx] = exc

    threads = [threading.Thread(target=_worker, args=(i, fn)) for i, fn in enumerate(callables)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    return results


def test_concurrent_orders_competing_for_single_truck(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[
            ("D1", "Ravi", "LMV", 0, "DEL", 0.0, 1, 4.5),
            ("D2", "Sunil", "LMV", 0, "DEL", 0.0, 1, 4.3),
        ],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )

    outcomes = _run_concurrent([
        lambda: route_order(_order("O_A"), db_path=temp_db_path),
        lambda: route_order(_order("O_B"), db_path=temp_db_path),
    ])

    routed = [o for o in outcomes if isinstance(o, AssignmentRecord)]
    failed = [o for o in outcomes if isinstance(o, RoutingFailureResult)]
    assert len(routed) == 1
    assert len(failed) == 1
    assert len(list_assignments(status="assigned", db_path=temp_db_path)) == 1


def test_concurrent_orders_competing_for_single_driver(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 0.0, 1, 4.5)],
        trucks=[
            ("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available"),
            ("T2", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available"),
        ],
    )

    outcomes = _run_concurrent([
        lambda: route_order(_order("O_A"), db_path=temp_db_path),
        lambda: route_order(_order("O_B"), db_path=temp_db_path),
    ])

    routed = [o for o in outcomes if isinstance(o, AssignmentRecord)]
    failed = [o for o in outcomes if isinstance(o, RoutingFailureResult)]
    assert len(routed) == 1
    assert len(failed) == 1
    assert len(list_assignments(status="assigned", db_path=temp_db_path)) == 1


def test_concurrent_same_order_id_same_payload_and_conflicting_payload(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 0.0, 1, 4.5)],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )

    # 4 simultaneous identical requests
    same_outcomes = _run_concurrent([
        lambda: route_order(_order("O_DUP"), db_path=temp_db_path) for _ in range(4)
    ])
    assert all(isinstance(o, AssignmentRecord) for o in same_outcomes)
    assert len({o.driver.driver_id for o in same_outcomes}) == 1
    assert len(list_assignments(db_path=temp_db_path)) == 1

    # Simultaneous conflicting payload
    conflict_outcomes = _run_concurrent([
        lambda: route_order(_order("O_CONFLICT", weight_kg=300.0), db_path=temp_db_path),
        lambda: route_order(_order("O_CONFLICT", weight_kg=400.0), db_path=temp_db_path),
    ])
    # Wait: only 1 driver+truck, already taken by O_DUP; let's free it first
    cancel_assignment("O_DUP", db_path=temp_db_path)

    conflict_outcomes = _run_concurrent([
        lambda: route_order(_order("O_CONFLICT", weight_kg=300.0), db_path=temp_db_path),
        lambda: route_order(_order("O_CONFLICT", weight_kg=400.0), db_path=temp_db_path),
    ])
    routed = [o for o in conflict_outcomes if isinstance(o, AssignmentRecord)]
    conflicts = [o for o in conflict_outcomes if isinstance(o, OrderConflictError)]
    assert len(routed) == 1
    assert len(conflicts) == 1


def test_concurrent_completion_and_cancel_vs_complete(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 1.0, 1, 4.5)],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )
    a1 = route_order(_order("O_COMP"), db_path=temp_db_path)
    comp_outcomes = _run_concurrent([
        lambda: complete_assignment("O_COMP", db_path=temp_db_path) for _ in range(3)
    ])
    assert all(isinstance(o, AssignmentRecord) and o.assignment_status == "completed" for o in comp_outcomes)
    d1 = list_drivers(db_path=temp_db_path)[0]
    assert d1.hours_driven_today == pytest.approx(1.0 + a1.estimated_hours, rel=1e-12)

    # Now test concurrent cancel vs complete on a new order
    a2 = route_order(_order("O_RACE"), db_path=temp_db_path)
    race_outcomes = _run_concurrent([
        lambda: cancel_assignment("O_RACE", db_path=temp_db_path),
        lambda: complete_assignment("O_RACE", db_path=temp_db_path),
    ])
    ok = [o for o in race_outcomes if isinstance(o, AssignmentRecord)]
    errs = [o for o in race_outcomes if isinstance(o, OrderConflictError)]
    assert len(ok) == 1
    assert len(errs) == 1


# ---- Persistence & Atomicity ----

def test_restart_preserves_assignments_and_full_precision_hours(tmp_path: Path) -> None:
    db_path = tmp_path / "restart.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "drivers.csv").write_text(
        "driver_id,name,licence_class,hazmat_certified,depot,hours_driven_today,on_duty,rating\n"
        "D1,Ravi,LMV,false,DEL,0.0,true,4.5\n",
        encoding="utf-8",
    )
    (data_dir / "trucks.csv").write_text(
        "truck_id,type,capacity_kg,capacity_m3,gvw_kg,refrigerated,hazmat_approved,depot,status\n"
        "T1,mini,750,4.0,1800,false,false,DEL,available\n",
        encoding="utf-8",
    )

    initialize_fleet(db_path=db_path, data_dir=data_dir)
    a1 = route_order(_order("O_PERSIST"), db_path=db_path)
    complete_assignment("O_PERSIST", db_path=db_path)

    # Simulate service restart
    report = initialize_fleet(db_path=db_path, data_dir=data_dir)
    assert report.already_initialized is True

    d1 = list_drivers(db_path=db_path)[0]
    assert d1.hours_driven_today == pytest.approx(a1.estimated_hours, rel=1e-12)
    assert len(list_assignments(status="completed", db_path=db_path)) == 1


def test_failure_during_completion_rolls_back_driver_hours(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 2.0, 1, 4.5)],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )
    route_order(_order("O_ROLLBACK"), db_path=temp_db_path)

    conn = get_connection(temp_db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(conn, immediate=True):
                conn.execute("UPDATE drivers SET hours_driven_today = hours_driven_today + 1.5 WHERE driver_id = 'D1'")
                # Violate CHECK constraint on status
                conn.execute("UPDATE assignments SET status = 'invalid_status' WHERE order_id = 'O_ROLLBACK'")
    finally:
        conn.close()

    d1 = list_drivers(db_path=temp_db_path)[0]
    assert d1.hours_driven_today == pytest.approx(2.0)
    assert list_assignments(status="assigned", db_path=temp_db_path)[0].order_id == "O_ROLLBACK"


def test_failure_during_assignment_insert_rolls_back(temp_db_path: Path) -> None:
    _seed(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 0.0, 1, 4.5)],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )
    conn = get_connection(temp_db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(conn, immediate=True):
                conn.execute(
                    """
                    INSERT INTO assignments VALUES (
                        'O_BAD_INSERT', 'h1', 'Cust', 'standard', 'DEL',
                        'D1', 'T1', 10.0, 0.75, 0.1, 'reason', '{}',
                        'assigned', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                    )
                    """
                )
                # Force CHECK constraint failure after first insert in same transaction
                conn.execute(
                    "UPDATE assignments SET status = 'invalid_status' WHERE order_id = 'O_BAD_INSERT'"
                )
    finally:
        conn.close()

    assert list_assignments(db_path=temp_db_path) == []


def test_get_connection_lock_error_retries_and_maps_to_database_lock_error(temp_db_path: Path) -> None:
    """Fix 5: Lock errors during get_connection are retried and mapped to DatabaseLockError."""
    from app.service import DatabaseLockError

    with patch("app.service.get_connection", side_effect=sqlite3.OperationalError("database is locked")) as mock_conn:
        with pytest.raises(DatabaseLockError):
            route_order(_order("O_CONN_LOCK"), db_path=temp_db_path)
        assert mock_conn.call_count == 3


def test_unrelated_operational_error_is_not_retried(temp_db_path: Path) -> None:
    """Fix 5: Non-lock sqlite3.OperationalError propagates immediately without retry."""
    with patch("app.service.get_connection", side_effect=sqlite3.OperationalError("disk I/O error")) as mock_conn:
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            route_order(_order("O_DISK_ERR"), db_path=temp_db_path)
        assert mock_conn.call_count == 1
