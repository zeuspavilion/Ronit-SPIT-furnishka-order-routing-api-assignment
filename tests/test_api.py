"""Phase 4 HTTP integration tests using FastAPI TestClient and isolated SQLite DBs."""

import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import DATA_DIR, DEPOTS
from app.db import get_connection, init_db, transaction
from app.main import create_app
from app.service import DatabaseLockError


def _order_payload(order_id: str = "O_API_1", **overrides) -> dict:
    d_lat, d_lon = DEPOTS["DEL"]
    base = {
        "order_id": order_id,
        "customer": "Customer 01",
        "pickup_lat": d_lat,
        "pickup_lon": d_lon,
        "drop_lat": d_lat + 0.04,
        "drop_lon": d_lon + 0.04,
        "weight_kg": 400.0,
        "volume_m3": 2.0,
        "temp_controlled": False,
        "hazmat": False,
        "priority": "standard",
    }
    base.update(overrides)
    return base


@pytest.fixture()
def api_client(tmp_path: Path):
    db_path = tmp_path / "api_test.db"
    app = create_app(db_path=db_path, data_dir=DATA_DIR)
    with TestClient(app) as client:
        yield client, db_path


# ---- Startup, Health & OpenAPI ----

def test_startup_health_and_openapi_endpoints(api_client) -> None:
    client, _ = api_client
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    docs = client.get("/docs")
    assert docs.status_code == 200

    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    spec = openapi.json()
    assert spec["info"]["title"] == "Furnishka Order Routing API"

    expected_paths = {
        ("/health", "get"),
        ("/drivers", "get"),
        ("/trucks", "get"),
        ("/orders/route", "post"),
        ("/orders/route-batch", "post"),
        ("/assignments", "get"),
        ("/assignments/{order_id}", "get"),
        ("/assignments/{order_id}", "delete"),
        ("/assignments/{order_id}/complete", "post"),
    }
    registered = {
        (path, method)
        for path, methods in spec["paths"].items()
        for method in methods
    }
    assert expected_paths.issubset(registered)


# ---- Fleet Queries & Availability ----

def test_fleet_queries_and_availability_filtering(api_client) -> None:
    client, _ = api_client

    all_drivers = client.get("/drivers").json()
    avail_drivers = client.get("/drivers?available=true").json()
    assert len(all_drivers) == 30
    assert len(avail_drivers) == 28  # D001, D002 off-duty
    assert all(d["on_duty"] is True and d["available"] is True for d in avail_drivers)
    assert "D001" not in {d["driver_id"] for d in avail_drivers}

    all_trucks = client.get("/trucks").json()
    avail_trucks = client.get("/trucks?available=true").json()
    assert len(all_trucks) == 32
    assert len(avail_trucks) == 30  # T004, T011 maintenance
    assert all(t["status"] == "available" and t["available"] is True for t in avail_trucks)
    assert "T004" not in {t["truck_id"] for t in avail_trucks}

    # Route an order -> 1 driver and 1 truck become unavailable
    routed = client.post("/orders/route", json=_order_payload("O_AVAIL")).json()
    assert routed["status"] == "routed"
    d_id = routed["driver"]["driver_id"]
    t_id = routed["truck"]["truck_id"]

    avail_d_after = {d["driver_id"] for d in client.get("/drivers?available=true").json()}
    avail_t_after = {t["truck_id"] for t in client.get("/trucks?available=true").json()}
    assert d_id not in avail_d_after
    assert t_id not in avail_t_after

    # Cancel -> released back to available
    client.delete("/assignments/O_AVAIL")
    avail_d_released = {d["driver_id"] for d in client.get("/drivers?available=true").json()}
    avail_t_released = {t["truck_id"] for t in client.get("/trucks?available=true").json()}
    assert d_id in avail_d_released
    assert t_id in avail_t_released


# ---- Single-Order Routing & Validation ----

def test_single_order_routing_unroutable_replay_and_conflict(api_client) -> None:
    client, _ = api_client

    # Successful routing
    r1 = client.post("/orders/route", json=_order_payload("O_SINGLE"))
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["status"] == "routed"
    assert body1["assignment_status"] == "assigned"
    assert body1["idempotent_replay"] is False

    # Idempotent replay
    r2 = client.post("/orders/route", json=_order_payload("O_SINGLE"))
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["idempotent_replay"] is True
    assert body2["driver"]["driver_id"] == body1["driver"]["driver_id"]

    # Conflicting payload with same order_id -> 409
    r_conflict = client.post("/orders/route", json=_order_payload("O_SINGLE", weight_kg=450.0))
    assert r_conflict.status_code == 409

    # Valid order that is unroutable -> 200 with status="unroutable"
    r_unroutable = client.post("/orders/route", json=_order_payload("O_HUGE", weight_kg=9000.0))
    assert r_unroutable.status_code == 200
    u_body = r_unroutable.json()
    assert u_body["status"] == "unroutable"
    assert u_body["failure_reasons"][0]["code"] == "CAPACITY_EXCEEDED"


@pytest.mark.parametrize(
    "bad_override",
    [
        {"weight_kg": 0},
        {"weight_kg": -5},
        {"volume_m3": 0},
        {"volume_m3": -1.0},
        {"priority": "urgent"},
        {"pickup_lat": 95.0},
        {"drop_lon": -185.0},
        {"temp_controlled": "maybe"},
        {"hazmat": 2},
        {"order_id": ""},
        {"order_id": "a/b"},
        {"order_id": "   "},
        {"order_id": "O" * 129},
        {"weight_kg": True},
        {"volume_m3": False},
        {"pickup_lat": True},
        {"pickup_lon": False},
        {"drop_lat": True},
        {"drop_lon": False},
    ],
)
def test_single_order_invalid_inputs_return_422(api_client, bad_override: dict) -> None:
    client, _ = api_client
    payload = _order_payload("O_BAD")
    payload.update(bad_override)
    resp = client.post("/orders/route", json=payload)
    assert resp.status_code == 422


def test_missing_field_malformed_json_and_non_finite_return_422(api_client) -> None:
    client, _ = api_client

    # Missing field
    p = _order_payload("O_MISSING")
    del p["weight_kg"]
    assert client.post("/orders/route", json=p).status_code == 422

    # Malformed JSON
    assert (
        client.post(
            "/orders/route",
            content="{not valid json",
            headers={"Content-Type": "application/json"},
        ).status_code
        == 422
    )

    # Non-finite JSON token
    assert (
        client.post(
            "/orders/route",
            content='{"order_id":"O_INF","customer":"C","pickup_lat":28.6,"pickup_lon":77.2,"drop_lat":28.7,"drop_lon":77.1,"weight_kg":NaN,"volume_m3":1.0,"temp_controlled":false,"hazmat":false,"priority":"standard"}',
            headers={"Content-Type": "application/json"},
        ).status_code
        == 422
    )


# ---- Assignment Lifecycle ----

def test_assignment_lifecycle_endpoints(api_client) -> None:
    client, _ = api_client

    # Missing assignment -> 404
    assert client.get("/assignments/UNKNOWN").status_code == 404
    assert client.delete("/assignments/UNKNOWN").status_code == 404
    assert client.post("/assignments/UNKNOWN/complete").status_code == 404

    # Route, list, get
    routed = client.post("/orders/route", json=_order_payload("O_LIFE_1")).json()
    assert len(client.get("/assignments").json()) == 1
    assert client.get("/assignments/O_LIFE_1").status_code == 200

    # Cancel + repeat cancel
    c1 = client.delete("/assignments/O_LIFE_1")
    assert c1.status_code == 200
    assert c1.json()["assignment_status"] == "cancelled"
    c2 = client.delete("/assignments/O_LIFE_1")
    assert c2.status_code == 200
    assert c2.json()["idempotent_replay"] is True

    # Complete cancelled -> 409
    assert client.post("/assignments/O_LIFE_1/complete").status_code == 409

    # Route new order, complete, repeat complete, cancel completed -> 409
    routed2 = client.post("/orders/route", json=_order_payload("O_LIFE_2")).json()
    d_id = routed2["driver"]["driver_id"]
    initial_hours = routed2["driver"]["hours_driven_today"]
    est_hours = routed2["estimated_hours"]

    comp1 = client.post("/assignments/O_LIFE_2/complete")
    assert comp1.status_code == 200
    assert comp1.json()["assignment_status"] == "completed"

    comp2 = client.post("/assignments/O_LIFE_2/complete")
    assert comp2.status_code == 200
    assert comp2.json()["idempotent_replay"] is True

    # Verify hours incremented exactly once
    drivers = {d["driver_id"]: d for d in client.get("/drivers").json()}
    assert drivers[d_id]["hours_driven_today"] == pytest.approx(initial_hours + est_hours, rel=1e-12)

    # Cancel completed -> 409
    assert client.delete("/assignments/O_LIFE_2").status_code == 409


# ---- Batch Endpoint ----

def test_batch_endpoint_mixed_orders_and_priority(api_client) -> None:
    client, _ = api_client
    batch = [
        _order_payload("O_B_STD", priority="standard", weight_kg=400.0),
        {"order_id": "O_B_BAD", "weight_kg": 0},
        _order_payload("O_B_OVERSIZED", weight_kg=9000.0),
        _order_payload("O_B_EXP", priority="express", weight_kg=500.0),
        _order_payload("O_B_EXP", priority="express", weight_kg=400.0),
    ]
    resp = client.post("/orders/route-batch", json=batch)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 5
    assert data["routed_count"] == 2
    assert data["invalid_count"] == 1
    assert data["unroutable_count"] == 1
    assert data["conflict_count"] == 1
    assert [r["index"] for r in data["results"]] == [0, 1, 2, 3, 4]
    assert [r["outcome"] for r in data["results"]] == [
        "routed",
        "invalid_input",
        "unroutable",
        "routed",
        "conflict",
    ]


@pytest.mark.parametrize(
    "bad_item",
    [
        None,
        "invalid-string",
        42,
        [1, 2, 3],
        {},
        {**_order_payload("O_BOOL_W"), "weight_kg": True},
        {**_order_payload("O_BOOL_LAT"), "pickup_lat": False},
    ],
)
def test_batch_endpoint_handles_non_dict_and_boolean_items_independently(api_client, bad_item) -> None:
    """Fix 1 & Fix 2: non-object items and boolean numeric fields yield invalid_input without blocking valid orders."""
    client, _ = api_client
    valid_order = _order_payload("O_VALID_IN_MIXED")
    resp = client.post("/orders/route-batch", json=[valid_order, bad_item])
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert body["routed_count"] == 1
    assert body["invalid_count"] == 1
    assert body["results"][0]["index"] == 0
    assert body["results"][0]["outcome"] == "routed"
    assert body["results"][1]["index"] == 1
    assert body["results"][1]["outcome"] == "invalid_input"


# ---- HTTP Reliability: Concurrency, 503 Lock Contention, Restart ----

def test_concurrent_http_requests_do_not_double_book(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent_http.db"
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        with transaction(conn, immediate=True):
            conn.execute("INSERT INTO drivers VALUES ('D1', 'Ravi', 'LMV', 0, 'DEL', 0.0, 1, 4.5)")
            conn.execute("INSERT INTO drivers VALUES ('D2', 'Sunil', 'LMV', 0, 'DEL', 0.0, 1, 4.3)")
            conn.execute("INSERT INTO trucks VALUES ('T1', 'mini', 750.0, 4.0, 1800.0, 0, 0, 'DEL', 'available')")
    finally:
        conn.close()

    app = create_app(db_path=db_path, data_dir=DATA_DIR)
    with TestClient(app) as client:
        barrier = threading.Barrier(2)
        results = [None, None]

        def _post(idx: int, oid: str) -> None:
            barrier.wait()
            results[idx] = client.post("/orders/route", json=_order_payload(oid))

        t1 = threading.Thread(target=_post, args=(0, "O_HTTP_1"))
        t2 = threading.Thread(target=_post, args=(1, "O_HTTP_2"))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        statuses = [r.json()["status"] for r in results]
        assert sorted(statuses) == ["routed", "unroutable"]
        assert len(client.get("/assignments").json()) == 1

        # Concurrent identical requests for the winning order_id
        winner_id = "O_HTTP_1" if results[0].json()["status"] == "routed" else "O_HTTP_2"
        barrier2 = threading.Barrier(3)
        dup_results = [None, None, None]

        def _post_dup(idx: int) -> None:
            barrier2.wait()
            dup_results[idx] = client.post("/orders/route", json=_order_payload(winner_id))

        threads = [threading.Thread(target=_post_dup, args=(i,)) for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert all(r.status_code == 200 for r in dup_results)
        assert len({r.json()["driver"]["driver_id"] for r in dup_results}) == 1


def test_database_lock_error_returns_503(api_client) -> None:
    client, _ = api_client
    with patch("app.service.route_order", side_effect=DatabaseLockError("Database remained busy")):
        resp = client.post("/orders/route", json=_order_payload("O_LOCK"))
    assert resp.status_code == 503
    assert "busy" in resp.json()["detail"].lower()


def test_app_restart_preserves_assignments_and_driver_hours(tmp_path: Path) -> None:
    db_path = tmp_path / "restart_http.db"

    app1 = create_app(db_path=db_path, data_dir=DATA_DIR)
    with TestClient(app1) as client1:
        routed = client1.post("/orders/route", json=_order_payload("O_HTTP_PERSIST")).json()
        d_id = routed["driver"]["driver_id"]
        initial_h = routed["driver"]["hours_driven_today"]
        est_h = routed["estimated_hours"]
        client1.post("/assignments/O_HTTP_PERSIST/complete")

    # Simulate new server process / restart
    app2 = create_app(db_path=db_path, data_dir=DATA_DIR)
    with TestClient(app2) as client2:
        fetched = client2.get("/assignments/O_HTTP_PERSIST")
        assert fetched.status_code == 200
        assert fetched.json()["assignment_status"] == "completed"
        drivers = {d["driver_id"]: d for d in client2.get("/drivers").json()}
        assert drivers[d_id]["hours_driven_today"] == pytest.approx(initial_h + est_h, rel=1e-12)


def test_frontend_console_and_static_assets_served(api_client) -> None:
    """GET / and /static/* serve the optional demonstration UI without affecting Swagger."""
    client, _ = api_client
    root = client.get("/")
    assert root.status_code == 200
    assert "Furnishka — Order Routing Console" in root.text

    css = client.get("/static/styles.css")
    assert css.status_code == 200
    assert "--navy" in css.text

    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "/orders/route" in js.text

    assert client.get("/docs").status_code == 200
