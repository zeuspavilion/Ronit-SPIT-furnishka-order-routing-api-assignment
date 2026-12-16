"""Configuration and domain constants for the Order Routing API."""

import os
from pathlib import Path

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = Path(os.getenv("ORDER_ROUTING_DATA_DIR", str(PROJECT_ROOT / "data")))
DB_PATH: Path = Path(os.getenv("ORDER_ROUTING_DB_PATH", str(PROJECT_ROOT / "order_routing.db")))

# Depot coordinates (latitude, longitude) in decimal degrees
DEPOTS: dict[str, tuple[float, float]] = {
    "DEL": (28.6139, 77.2090),
    "BOM": (19.0760, 72.8777),
    "BLR": (12.9716, 77.5946),
    "HYD": (17.3850, 78.4867),
}

VALID_DEPOTS: frozenset[str] = frozenset(DEPOTS.keys())
VALID_LICENCE_CLASSES: frozenset[str] = frozenset({"LMV", "HMV"})
VALID_TRUCK_STATUSES: frozenset[str] = frozenset({"available", "maintenance"})
VALID_PRIORITIES: frozenset[str] = frozenset({"express", "standard"})

# Routing rule constants
EARTH_RADIUS_KM: float = 6371.0
MAX_DAILY_HOURS: float = 9.0
MAX_PICKUP_DISTANCE_KM: float = 100.0
AVERAGE_SPEED_KMPH: float = 40.0
HANDLING_HOURS: float = 0.5
HMV_GVW_THRESHOLD_KG: float = 7500.0
FLOAT_TOLERANCE: float = 1e-9

# SQLite settings (max bounded wait ~3s: 3 retries * 1000ms busy_timeout)
SQLITE_BUSY_TIMEOUT_MS: int = 1000
