"""Phase 3 tests: transactional service layer, lifecycle, queries, and batch routing."""

from pathlib import Path

import pytest

from app.config import DATA_DIR, DEPOTS
from app.db import get_connection, init_db, transaction
from app.loader import initialize_fleet
from app.schemas import RoutingFailureResult
from app.service import (
    AssignmentNotFoundError,
    OrderConflictError,
    cancel_assignment,
    complete_assignment,
    get_assignment,
    list_assignments,
    list_drivers,
    list_trucks,
    route_batch,
    route_order,
)


def _sample_order(order_id: str = "O5001", **overrides) -> dict:
    d_lat, d_lon = DEPOTS["DEL"]
    base = {
        "order_id": order_id,
        "customer": "Customer 01",
        "pickup_lat": d_lat,
        "pickup_lon": d_lon,
        "drop_lat": d_lat + 0.05,
        "drop_lon": d_lon + 0.05,
        "weight_kg": 400.0,
        "volume_m3": 2.0,
        "temp_controlled": False,
        "hazmat": False,
        "priority": "standard",
    }
    base.update(overrides)
    return base


def _seed_minimal_fleet(db_path: Path, *, drivers: list[tuple], trucks: list[tuple]) -> None:
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        with transaction(conn, immediate=True):
            conn.executemany(
                "INSERT INTO drivers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                drivers,
            )
            conn.executemany(
                "INSERT INTO trucks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                trucks,
            )
    finally:
        conn.close()


def test_route_order_persists_and_updates_availability(temp_db_path: Path) -> None:
    initialize_fleet(db_path=temp_db_path, data_dir=DATA_DIR)

    avail_drivers_before = list_drivers(available_only=True, db_path=temp_db_path)
    avail_trucks_before = list_trucks(available_only=True, db_path=temp_db_path)

    res = route_order(_sample_order("O5001"), db_path=temp_db_path)
    assert res.assignment_status == "assigned"
    assert res.idempotent_replay is False

    avail_drivers_after = list_drivers(available_only=True, db_path=temp_db_path)
    avail_trucks_after = list_trucks(available_only=True, db_path=temp_db_path)
    assert len(avail_drivers_after) == len(avail_drivers_before) - 1
    assert len(avail_trucks_after) == len(avail_trucks_before) - 1

    fetched = get_assignment("O5001", db_path=temp_db_path)
    assert fetched.driver.driver_id == res.driver.driver_id
    assert fetched.truck.truck_id == res.truck.truck_id
    assert len(list_assignments(status="assigned", db_path=temp_db_path)) == 1


def test_cancel_and_complete_lifecycle_and_invalid_transitions(temp_db_path: Path) -> None:
    _seed_minimal_fleet(
        temp_db_path,
        drivers=[("D1", "Ravi", "LMV", 0, "DEL", 1.0, 1, 4.5)],
        trucks=[("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available")],
    )

    # Route and cancel -> frees resources, does not increment hours
    a1 = route_order(_sample_order("O1"), db_path=temp_db_path)
    cancelled = cancel_assignment("O1", db_path=temp_db_path)
    assert cancelled.assignment_status == "cancelled"
    assert cancelled.idempotent_replay is False

    # Repeated cancel is idempotent
    cancelled_again = cancel_assignment("O1", db_path=temp_db_path)
    assert cancelled_again.assignment_status == "cancelled"
    assert cancelled_again.idempotent_replay is True

    # Completing a cancelled assignment -> conflict
    with pytest.raises(OrderConflictError):
        complete_assignment("O1", db_path=temp_db_path)

    # Driver hours unchanged and resources are free for O2
    d1 = list_drivers(available_only=True, db_path=temp_db_path)[0]
    assert d1.hours_driven_today == pytest.approx(1.0)
    assert len(list_trucks(available_only=True, db_path=temp_db_path)) == 1

    # Route O2 and complete -> increments hours exactly once, frees resources
    a2 = route_order(_sample_order("O2"), db_path=temp_db_path)
    completed = complete_assignment("O2", db_path=temp_db_path)
    assert completed.assignment_status == "completed"
    assert completed.idempotent_replay is False

    # Repeated complete does not add hours twice
    completed_again = complete_assignment("O2", db_path=temp_db_path)
    assert completed_again.assignment_status == "completed"
    assert completed_again.idempotent_replay is True

    d1_after = list_drivers(available_only=True, db_path=temp_db_path)[0]
    assert d1_after.hours_driven_today == pytest.approx(1.0 + a2.estimated_hours, rel=1e-12)

    # Cancelling a completed assignment -> conflict
    with pytest.raises(OrderConflictError):
        cancel_assignment("O2", db_path=temp_db_path)


def test_missing_assignment_raises_not_found(temp_db_path: Path) -> None:
    init_db(temp_db_path)
    with pytest.raises(AssignmentNotFoundError):
        get_assignment("NO_SUCH_ORDER", db_path=temp_db_path)
    with pytest.raises(AssignmentNotFoundError):
        cancel_assignment("NO_SUCH_ORDER", db_path=temp_db_path)
    with pytest.raises(AssignmentNotFoundError):
        complete_assignment("NO_SUCH_ORDER", db_path=temp_db_path)


def test_batch_routing_priority_mixed_validity_and_determinism(tmp_path: Path) -> None:
    db1 = tmp_path / "b1.db"
    db2 = tmp_path / "b2.db"
    for db in (db1, db2):
        _seed_minimal_fleet(
            db,
            drivers=[
                ("D1", "Ravi", "LMV", 0, "DEL", 0.0, 1, 3.6),
                ("D2", "Sunil", "LMV", 0, "DEL", 0.0, 1, 4.9),
            ],
            trucks=[
                ("T1", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available"),
                ("T2", "mini", 750.0, 4.0, 1800.0, 0, 0, "DEL", "available"),
            ],
        )

    batch = [
        _sample_order("O_STD_FIRST", priority="standard", weight_kg=400.0),          # idx 0 (standard -> goes after express)
        {"order_id": "O_BAD", "weight_kg": 0},                                      # idx 1 (invalid)
        _sample_order("O_TOO_HEAVY", weight_kg=9999.0),                             # idx 2 (unroutable)
        _sample_order("O_EXP_LATE", priority="express", weight_kg=500.0),           # idx 3 (express, heavier -> routed first)
        _sample_order("O_EXP_LATE", priority="express", weight_kg=400.0),           # idx 4 (conflict with idx 3)
    ]

    res1 = route_batch(batch, db_path=db1)
    res2 = route_batch(batch, db_path=db2)

    assert res1.total == 5
    assert res1.routed_count == 2
    assert res1.invalid_count == 1
    assert res1.unroutable_count == 1
    assert res1.conflict_count == 1

    # Original indexes preserved
    assert [r.index for r in res1.results] == [0, 1, 2, 3, 4]
    assert res1.results[0].outcome == "routed"
    assert res1.results[1].outcome == "invalid_input"
    assert res1.results[2].outcome == "unroutable"
    assert isinstance(res1.results[2].failure, RoutingFailureResult)
    assert res1.results[3].outcome == "routed"
    assert res1.results[4].outcome == "conflict"

    # Express order (idx 3) was processed before standard (idx 0), so it got the higher-rated driver D2
    assert res1.results[3].assignment.driver.driver_id == "D2"
    assert res1.results[0].assignment.driver.driver_id == "D1"

    # Deterministic across identical initial DB states
    assert res1.results[3].assignment.driver.driver_id == res2.results[3].assignment.driver.driver_id
    assert res1.results[0].assignment.driver.driver_id == res2.results[0].assignment.driver.driver_id


def test_batch_routing_specialized_cargo_secondary_priority(temp_db_path: Path) -> None:
    """Among equal-priority orders, specialized cargo (temp_controlled) gets the reefer before non-specialized."""
    _seed_minimal_fleet(
        temp_db_path,
        drivers=[
            ("D1", "Ravi", "LMV", 0, "DEL", 0.0, 1, 4.2),
            ("D2", "Sunil", "LMV", 0, "DEL", 0.0, 1, 4.2),
        ],
        trucks=[
            ("T_REEFER", "reefer", 3000.0, 18.0, 7400.0, 1, 0, "DEL", "available"),
        ],
    )

    batch = [
        _sample_order("O_PLAIN", priority="standard", temp_controlled=False, weight_kg=500.0),
        _sample_order("O_COLD", priority="standard", temp_controlled=True, weight_kg=500.0),
    ]
    res = route_batch(batch, db_path=temp_db_path)
    assert res.results[1].outcome == "routed"      # O_COLD processed first -> gets T_REEFER
    assert res.results[0].outcome == "unroutable"  # O_PLAIN processed second -> no truck left
