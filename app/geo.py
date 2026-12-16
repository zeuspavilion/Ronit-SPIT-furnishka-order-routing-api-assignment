"""Geographical distance and trip duration calculations."""

import math
from dataclasses import dataclass

from app.config import (
    AVERAGE_SPEED_KMPH,
    DEPOTS,
    EARTH_RADIUS_KM,
    HANDLING_HOURS,
)


@dataclass(frozen=True)
class TripMetrics:
    """Unrounded trip distances (km) and estimated duration (hours)."""

    depot_to_pickup_km: float
    pickup_to_drop_km: float
    total_distance_km: float
    estimated_hours: float


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in km between two WGS84 points using R=6371 km."""
    if lat1 == lat2 and lon1 == lon2:
        return 0.0

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    a_clamped = min(1.0, max(0.0, a))
    return 2.0 * EARTH_RADIUS_KM * math.asin(math.sqrt(a_clamped))


def calculate_trip_metrics(
    depot: str,
    pickup_lat: float,
    pickup_lon: float,
    drop_lat: float,
    drop_lon: float,
) -> TripMetrics:
    """Calculate unrounded depot->pickup, pickup->drop, total km, and estimated trip hours."""
    if depot not in DEPOTS:
        raise ValueError(f"Unknown depot '{depot}'")

    depot_lat, depot_lon = DEPOTS[depot]
    depot_to_pickup_km = haversine_km(depot_lat, depot_lon, pickup_lat, pickup_lon)
    pickup_to_drop_km = haversine_km(pickup_lat, pickup_lon, drop_lat, drop_lon)
    total_distance_km = depot_to_pickup_km + pickup_to_drop_km
    estimated_hours = total_distance_km / AVERAGE_SPEED_KMPH + HANDLING_HOURS

    return TripMetrics(
        depot_to_pickup_km=depot_to_pickup_km,
        pickup_to_drop_km=pickup_to_drop_km,
        total_distance_km=total_distance_km,
        estimated_hours=estimated_hours,
    )
