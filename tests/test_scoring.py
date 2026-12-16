"""Phase 2 tests: deterministic scoring, resource preservation, and tie-breaking."""

from app.config import DEPOTS
from app.routing import route_order
from app.schemas import DriverRecord, OrderInput, RoutingSuccessResult, TruckRecord


def _driver(**overrides) -> DriverRecord:
    base = {
        "driver_id": "D001",
        "name": "Driver",
        "licence_class": "LMV",
        "hazmat_certified": False,
        "depot": "DEL",
        "hours_driven_today": 0.0,
        "on_duty": True,
        "rating": 4.0,
    }
    base.update(overrides)
    return DriverRecord(**base)


def _truck(**overrides) -> TruckRecord:
    base = {
        "truck_id": "T001",
        "type": "mini",
        "capacity_kg": 750.0,
        "capacity_m3": 4.0,
        "gvw_kg": 1800.0,
        "refrigerated": False,
        "hazmat_approved": False,
        "depot": "DEL",
        "status": "available",
    }
    base.update(overrides)
    return TruckRecord(**base)


def _order(**overrides) -> OrderInput:
    d_lat, d_lon = DEPOTS["DEL"]
    base = {
        "order_id": "O2001",
        "customer": "Cust",
        "pickup_lat": d_lat,
        "pickup_lon": d_lon,
        "drop_lat": d_lat,
        "drop_lon": d_lon,
        "weight_kg": 400.0,
        "volume_m3": 2.0,
        "temp_controlled": False,
        "hazmat": False,
        "priority": "standard",
    }
    base.update(overrides)
    return OrderInput(**base)


def test_smaller_suitable_truck_preferred_over_large_truck() -> None:
    """Right-sizing selects mini over 20ft for a 400 kg parcel."""
    drivers = [_driver(driver_id="D001", licence_class="HMV")]
    trucks = [
        _truck(truck_id="T_BIG", type="20ft", capacity_kg=7000.0, capacity_m3=38.0, gvw_kg=12000.0),
        _truck(truck_id="T_SMALL", type="mini", capacity_kg=750.0, capacity_m3=4.0, gvw_kg=1800.0),
    ]
    res = route_order(_order(), drivers, trucks)
    assert isinstance(res, RoutingSuccessResult)
    assert res.truck.truck_id == "T_SMALL"


def test_unnecessary_specialized_resources_penalized() -> None:
    """Non-reefer, non-hazmat, LMV resources are preferred when order does not need specialization."""
    drivers = [
        _driver(driver_id="D_SPEC", licence_class="HMV", hazmat_certified=True),
        _driver(driver_id="D_GEN", licence_class="LMV", hazmat_certified=False),
    ]
    trucks = [
        _truck(truck_id="T_SPEC", refrigerated=True, hazmat_approved=True),
        _truck(truck_id="T_GEN", refrigerated=False, hazmat_approved=False),
    ]
    res = route_order(_order(), drivers, trucks)
    assert isinstance(res, RoutingSuccessResult)
    assert res.driver.driver_id == "D_GEN"
    assert res.truck.truck_id == "T_GEN"


def test_express_prefers_higher_rated_driver() -> None:
    """Express orders select the highest-rated driver when all else is equal."""
    drivers = [
        _driver(driver_id="D_LOW", rating=3.5),
        _driver(driver_id="D_HIGH", rating=4.9),
    ]
    res = route_order(_order(priority="express"), drivers, [_truck()])
    assert isinstance(res, RoutingSuccessResult)
    assert res.driver.driver_id == "D_HIGH"


def test_standard_balances_workload_and_preserves_top_rated_drivers() -> None:
    """Standard orders prefer fresher drivers with lower hours and preserve top-rated drivers."""
    drivers = [
        _driver(driver_id="D_BUSY_TOP", rating=4.9, hours_driven_today=6.0),
        _driver(driver_id="D_FRESH_AVG", rating=3.8, hours_driven_today=0.0),
    ]
    res = route_order(_order(priority="standard"), drivers, [_truck()])
    assert isinstance(res, RoutingSuccessResult)
    assert res.driver.driver_id == "D_FRESH_AVG"


def test_deterministic_tie_breaking_and_repeatability() -> None:
    """Identical scores break deterministically by (estimated_hours, driver_id, truck_id)."""
    drivers = [_driver(driver_id="D002"), _driver(driver_id="D001")]
    trucks = [_truck(truck_id="T002"), _truck(truck_id="T001")]

    first = route_order(_order(), drivers, trucks)
    second = route_order(_order(), list(reversed(drivers)), list(reversed(trucks)))

    assert isinstance(first, RoutingSuccessResult)
    assert isinstance(second, RoutingSuccessResult)
    assert first.driver.driver_id == "D001"
    assert first.truck.truck_id == "T001"
    assert first.model_dump() == second.model_dump()


def test_invalid_pair_never_selected_regardless_of_score() -> None:
    """A near-perfect-fit truck in maintenance is never selected over a larger available truck."""
    drivers = [_driver(driver_id="D001")]
    trucks = [
        _truck(truck_id="T_MAINT", capacity_kg=500.0, capacity_m3=2.0, status="maintenance"),
        _truck(truck_id="T_AVAIL", capacity_kg=2000.0, capacity_m3=12.0, status="available"),
    ]
    res = route_order(_order(weight_kg=500.0, volume_m3=2.0), drivers, trucks)
    assert isinstance(res, RoutingSuccessResult)
    assert res.truck.truck_id == "T_AVAIL"
