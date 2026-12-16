"""Phase 2 tests: all 8 hard routing rules, boundaries, input validation, and sample CSV evaluation."""

import csv
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import DATA_DIR, DEPOTS, EARTH_RADIUS_KM
from app.loader import parse_drivers_csv, parse_trucks_csv
from app.routing import route_order
from app.schemas import DriverRecord, OrderInput, RoutingFailureResult, RoutingSuccessResult, TruckRecord


def _make_driver(**overrides) -> DriverRecord:
    base = {
        "driver_id": "D001",
        "name": "Ravi Kumar",
        "licence_class": "LMV",
        "hazmat_certified": False,
        "depot": "DEL",
        "hours_driven_today": 0.0,
        "on_duty": True,
        "rating": 4.2,
    }
    base.update(overrides)
    return DriverRecord(**base)


def _make_truck(**overrides) -> TruckRecord:
    base = {
        "truck_id": "T001",
        "type": "lcv",
        "capacity_kg": 2000.0,
        "capacity_m3": 12.0,
        "gvw_kg": 4500.0,
        "refrigerated": False,
        "hazmat_approved": False,
        "depot": "DEL",
        "status": "available",
    }
    base.update(overrides)
    return TruckRecord(**base)


def _make_order(**overrides) -> OrderInput:
    d_lat, d_lon = DEPOTS["DEL"]
    base = {
        "order_id": "O1001",
        "customer": "Customer 01",
        "pickup_lat": d_lat,
        "pickup_lon": d_lon,
        "drop_lat": d_lat,
        "drop_lon": d_lon,
        "weight_kg": 500.0,
        "volume_m3": 3.0,
        "temp_controlled": False,
        "hazmat": False,
        "priority": "standard",
    }
    base.update(overrides)
    return OrderInput(**base)


# ---- Rule 1: Availability & Reservations ----

def test_rule1_off_duty_driver_rejected() -> None:
    res = route_order(_make_order(), [_make_driver(on_duty=False)], [_make_truck()])
    assert isinstance(res, RoutingFailureResult)
    assert any(r.code == "NO_AVAILABLE_DRIVER" for r in res.failure_reasons)


def test_rule1_maintenance_truck_rejected() -> None:
    res = route_order(_make_order(), [_make_driver()], [_make_truck(status="maintenance")])
    assert isinstance(res, RoutingFailureResult)
    assert any(r.code == "NO_AVAILABLE_TRUCK" for r in res.failure_reasons)


def test_rule1_reserved_driver_and_truck_rejected() -> None:
    res1 = route_order(
        _make_order(), [_make_driver()], [_make_truck()], reserved_driver_ids={"D001"}
    )
    assert isinstance(res1, RoutingFailureResult)
    assert any(r.code == "NO_AVAILABLE_DRIVER" for r in res1.failure_reasons)

    res2 = route_order(
        _make_order(), [_make_driver()], [_make_truck()], reserved_truck_ids={"T001"}
    )
    assert isinstance(res2, RoutingFailureResult)
    assert any(r.code == "NO_AVAILABLE_TRUCK" for r in res2.failure_reasons)


# ---- Rule 2: Weight & Volume Capacity ----

def test_rule2_capacity_negative_and_exact_boundary() -> None:
    # Exceeds weight
    res_w = route_order(_make_order(weight_kg=2000.1), [_make_driver()], [_make_truck()])
    assert isinstance(res_w, RoutingFailureResult)
    assert any(r.code == "CAPACITY_EXCEEDED" for r in res_w.failure_reasons)

    # Exceeds volume
    res_v = route_order(_make_order(volume_m3=12.1), [_make_driver()], [_make_truck()])
    assert isinstance(res_v, RoutingFailureResult)
    assert any(r.code == "CAPACITY_EXCEEDED" for r in res_v.failure_reasons)

    # Exact equality accepted
    res_ok = route_order(
        _make_order(weight_kg=2000.0, volume_m3=12.0), [_make_driver()], [_make_truck()]
    )
    assert isinstance(res_ok, RoutingSuccessResult)


# ---- Rule 3: Refrigeration ----

def test_rule3_refrigeration_required() -> None:
    res_fail = route_order(
        _make_order(temp_controlled=True), [_make_driver()], [_make_truck(refrigerated=False)]
    )
    assert isinstance(res_fail, RoutingFailureResult)
    assert any(r.code == "REFRIGERATION_REQUIRED" for r in res_fail.failure_reasons)

    res_ok = route_order(
        _make_order(temp_controlled=True), [_make_driver()], [_make_truck(refrigerated=True)]
    )
    assert isinstance(res_ok, RoutingSuccessResult)


# ---- Rule 4: Hazmat ----

def test_rule4_hazmat_requires_both_truck_and_driver() -> None:
    res_no_truck = route_order(
        _make_order(hazmat=True),
        [_make_driver(hazmat_certified=True)],
        [_make_truck(hazmat_approved=False)],
    )
    assert isinstance(res_no_truck, RoutingFailureResult)
    assert any(r.code == "HAZMAT_REQUIRED" for r in res_no_truck.failure_reasons)

    res_no_driver = route_order(
        _make_order(hazmat=True),
        [_make_driver(hazmat_certified=False)],
        [_make_truck(hazmat_approved=True)],
    )
    assert isinstance(res_no_driver, RoutingFailureResult)
    assert any(r.code == "HAZMAT_REQUIRED" for r in res_no_driver.failure_reasons)

    res_ok = route_order(
        _make_order(hazmat=True),
        [_make_driver(hazmat_certified=True)],
        [_make_truck(hazmat_approved=True)],
    )
    assert isinstance(res_ok, RoutingSuccessResult)


# ---- Rule 5: HMV Licence when GVW > 7500 kg ----

def test_rule5_gvw_7500_boundary() -> None:
    # Exactly 7500 kg does NOT require HMV
    res_exact = route_order(
        _make_order(),
        [_make_driver(licence_class="LMV")],
        [_make_truck(gvw_kg=7500.0)],
    )
    assert isinstance(res_exact, RoutingSuccessResult)

    # Above 7500 kg rejects LMV
    res_fail = route_order(
        _make_order(),
        [_make_driver(licence_class="LMV")],
        [_make_truck(gvw_kg=7500.1)],
    )
    assert isinstance(res_fail, RoutingFailureResult)
    assert any(r.code == "HMV_LICENCE" for r in res_fail.failure_reasons)

    # Above 7500 kg accepts HMV
    res_ok = route_order(
        _make_order(),
        [_make_driver(licence_class="HMV")],
        [_make_truck(gvw_kg=7500.1)],
    )
    assert isinstance(res_ok, RoutingSuccessResult)


# ---- Rule 6: Same Depot ----

def test_rule6_cross_depot_pairing_rejected() -> None:
    res = route_order(
        _make_order(),
        [_make_driver(depot="DEL")],
        [_make_truck(depot="BOM")],
    )
    assert isinstance(res, RoutingFailureResult)
    assert res.same_depot_pairs_evaluated == 0


# ---- Rule 7: Daily Driving Hours <= 9.0h ----

def test_rule7_daily_hours_boundary() -> None:
    # Identical depot/pickup/drop -> 0 km -> 0.5h handling
    # 8.5 + 0.5 == 9.0 -> accepted
    res_exact = route_order(
        _make_order(),
        [_make_driver(hours_driven_today=8.5)],
        [_make_truck()],
    )
    assert isinstance(res_exact, RoutingSuccessResult)

    # 8.51 + 0.5 == 9.01 > 9.0 -> rejected
    res_fail = route_order(
        _make_order(),
        [_make_driver(hours_driven_today=8.51)],
        [_make_truck()],
    )
    assert isinstance(res_fail, RoutingFailureResult)
    assert any(r.code == "DAILY_HOURS_EXCEEDED" for r in res_fail.failure_reasons)


# ---- Rule 8: Pickup Radius <= 100.0 km ----

def test_rule8_pickup_radius_boundary() -> None:
    d_lat, d_lon = DEPOTS["DEL"]
    deg_per_km = 180.0 / (math.pi * EARTH_RADIUS_KM)

    # Exactly 100.0 km -> accepted
    p_lat_100 = d_lat + 100.0 * deg_per_km
    res_exact = route_order(
        _make_order(pickup_lat=p_lat_100, pickup_lon=d_lon, drop_lat=p_lat_100, drop_lon=d_lon),
        [_make_driver()],
        [_make_truck()],
    )
    assert isinstance(res_exact, RoutingSuccessResult)

    # 100.1 km -> rejected
    p_lat_over = d_lat + 100.1 * deg_per_km
    res_fail = route_order(
        _make_order(pickup_lat=p_lat_over, pickup_lon=d_lon, drop_lat=p_lat_over, drop_lon=d_lon),
        [_make_driver()],
        [_make_truck()],
    )
    assert isinstance(res_fail, RoutingFailureResult)
    assert any(r.code == "PICKUP_RADIUS" for r in res_fail.failure_reasons)


def test_empty_pools_handled_explicitly() -> None:
    res_no_d = route_order(_make_order(), [], [_make_truck()])
    assert isinstance(res_no_d, RoutingFailureResult)
    assert res_no_d.failure_reasons[0].code == "EMPTY_DRIVER_POOL"

    res_no_t = route_order(_make_order(), [_make_driver()], [])
    assert isinstance(res_no_t, RoutingFailureResult)
    assert res_no_t.failure_reasons[0].code == "EMPTY_TRUCK_POOL"


# ---- Input Validation ----

@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"weight_kg": 0.0},
        {"weight_kg": -10.0},
        {"volume_m3": 0.0},
        {"volume_m3": -1.5},
        {"pickup_lat": 90.1},
        {"pickup_lat": -90.1},
        {"drop_lon": 180.1},
        {"drop_lon": -180.1},
        {"priority": "urgent"},
        {"temp_controlled": "maybe"},
        {"hazmat": 2},
        {"weight_kg": float("nan")},
        {"volume_m3": float("inf")},
        {"pickup_lat": float("-inf")},
        {"order_id": "   "},
        {"order_id": "a/b"},
        {"order_id": "order with spaces"},
        {"order_id": "X" * 129},
        {"weight_kg": True},
        {"volume_m3": False},
        {"pickup_lat": True},
        {"pickup_lon": False},
        {"drop_lat": True},
        {"drop_lon": False},
        {"customer": ""},
    ],
)
def test_order_input_validation_rejects_invalid_values(bad_kwargs: dict) -> None:
    payload = _make_order().model_dump()
    payload.update(bad_kwargs)
    with pytest.raises(ValidationError):
        OrderInput(**payload)


def test_order_input_missing_mandatory_field() -> None:
    payload = _make_order().model_dump()
    del payload["weight_kg"]
    with pytest.raises(ValidationError):
        OrderInput(**payload)


# ---- Real Sample Dataset Verification ----

def test_sample_orders_csv_against_fresh_fleet() -> None:
    """Evaluate all 30 rows of data/orders.csv against fresh data/drivers.csv and data/trucks.csv."""
    raw_drivers, d_err = parse_drivers_csv(DATA_DIR / "drivers.csv")
    raw_trucks, t_err = parse_trucks_csv(DATA_DIR / "trucks.csv")
    assert not d_err and not t_err

    drivers = [
        DriverRecord(
            driver_id=r[0],
            name=r[1],
            licence_class=r[2],
            hazmat_certified=bool(r[3]),
            depot=r[4],
            hours_driven_today=r[5],
            on_duty=bool(r[6]),
            rating=r[7],
        )
        for r in raw_drivers
    ]
    trucks = [
        TruckRecord(
            truck_id=r[0],
            type=r[1],
            capacity_kg=r[2],
            capacity_m3=r[3],
            gvw_kg=r[4],
            refrigerated=bool(r[5]),
            hazmat_approved=bool(r[6]),
            depot=r[7],
            status=r[8],
        )
        for r in raw_trucks
    ]

    with (DATA_DIR / "orders.csv").open("r", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    outcomes: list[tuple[int, str, str]] = []
    for idx, row in enumerate(rows, start=2):
        try:
            order = OrderInput(
                order_id=row["order_id"],
                customer=row["customer"],
                pickup_lat=float(row["pickup_lat"]),
                pickup_lon=float(row["pickup_lon"]),
                drop_lat=float(row["drop_lat"]),
                drop_lon=float(row["drop_lon"]),
                weight_kg=float(row["weight_kg"]),
                volume_m3=float(row["volume_m3"]),
                temp_controlled=row["temp_controlled"].lower() == "true",
                hazmat=row["hazmat"].lower() == "true",
                priority=row["priority"],
            )
        except ValidationError:
            outcomes.append((idx, row["order_id"], "invalid_input"))
            continue

        res = route_order(order, drivers, trucks)
        outcomes.append((idx, order.order_id, res.status))

    by_id_row = {(idx, oid): st for idx, oid, st in outcomes}
    assert by_id_row[(21, "O0020")] == "unroutable"     # volume 39.7 > 38.0
    assert by_id_row[(27, "O0026")] == "unroutable"     # weight 9000 > 7000
    assert by_id_row[(28, "O0027")] == "unroutable"     # BOM has 0 hazmat-certified drivers
    assert by_id_row[(29, "O0028")] == "invalid_input"  # weight=0, volume=0
    assert by_id_row[(30, "O0029")] == "unroutable"     # ~1255 km > 9h limit
    # Conflicting duplicate O0001 rows both exist in CSV
    assert [idx for idx, oid, _ in outcomes if oid == "O0001"] == [2, 31]
