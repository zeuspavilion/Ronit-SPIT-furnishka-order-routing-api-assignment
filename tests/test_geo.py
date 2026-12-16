"""Phase 2 tests: geographical calculations and trip metric formulas."""

import math

import pytest

from app.config import DEPOTS, EARTH_RADIUS_KM
from app.geo import calculate_trip_metrics, haversine_km


def test_identical_coordinates_return_zero_distance() -> None:
    """Identical lat/lon coordinates yield exactly 0.0 km."""
    assert haversine_km(28.6139, 77.2090, 28.6139, 77.2090) == 0.0
    assert haversine_km(0.0, 0.0, 0.0, 0.0) == 0.0


def test_known_depot_distances() -> None:
    """Known Indian depot pairs match expected great-circle distances."""
    del_bom = haversine_km(*DEPOTS["DEL"], *DEPOTS["BOM"])
    assert 1140.0 < del_bom < 1160.0

    blr_hyd = haversine_km(*DEPOTS["BLR"], *DEPOTS["HYD"])
    assert 490.0 < blr_hyd < 510.0


def test_valid_geographical_extremes_and_antipodal_points() -> None:
    """Extreme coordinates (-90/90, -180/180, antipodal) do not raise math domain errors."""
    pole_to_pole = haversine_km(-90.0, 0.0, 90.0, 0.0)
    assert pole_to_pole == pytest.approx(math.pi * EARTH_RADIUS_KM, rel=1e-6)

    antipodal = haversine_km(0.0, -180.0, 0.0, 180.0)
    assert antipodal == pytest.approx(0.0, abs=1e-9)

    half_equator = haversine_km(0.0, 0.0, 0.0, 180.0)
    assert half_equator == pytest.approx(math.pi * EARTH_RADIUS_KM, rel=1e-6)


def test_trip_hour_formula_and_radius_boundary() -> None:
    """Trip hours equal (depot->pickup + pickup->drop)/40 + 0.5 with full precision."""
    d_lat, d_lon = DEPOTS["DEL"]
    # Move north by ~100 km: delta_lat = 100 / (pi * 6371 / 180)
    deg_per_km = 180.0 / (math.pi * EARTH_RADIUS_KM)
    p_lat = d_lat + 100.0 * deg_per_km
    metrics = calculate_trip_metrics("DEL", p_lat, d_lon, p_lat, d_lon)

    assert metrics.depot_to_pickup_km == pytest.approx(100.0, abs=1e-9)
    assert metrics.pickup_to_drop_km == pytest.approx(0.0, abs=1e-9)
    assert metrics.total_distance_km == pytest.approx(100.0, abs=1e-9)
    assert metrics.estimated_hours == pytest.approx(100.0 / 40.0 + 0.5, abs=1e-9)
