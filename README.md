# Furnishka Order Routing API

A deterministic FastAPI + SQLite service that routes delivery orders to the best valid `(driver, truck)` pair across four depots (`DEL`, `BOM`, `BLR`, `HYD`), enforces eight operational constraints, explains every routing decision or failure, and handles retries, concurrency, and lifecycle transitions safely.

---

## Technology Stack

- **Python 3.11**
- **FastAPI** (`0.168.1`) & **Uvicorn** (`0.57.0`)
- **Pydantic v2** (`2.14.4`)
- **SQLite** (standard library `sqlite3` in WAL mode)
- **Pytest** (`8.4.2`) & **HTTPX** (`0.29.0`)

---

## Architecture & Directory Structure

For detailed design diagrams (High-Level System Architecture, Order Routing Flowchart, Database ERD, Concurrency Sequence Diagram, and Assignment Lifecycle State Diagram), see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

```mermaid
flowchart LR
    UI["Console UI (GET /)<br/>Swagger / HTTP Clients"] -->|JSON / HTTP| API["FastAPI Layer<br/>(main.py, routes.py, schemas.py)"]
    API -->|Domain calls| SVC["Transactional Service Layer<br/>(service.py: BEGIN IMMEDIATE, SHA-256 idempotency)"]
    SVC -->|Pure evaluation| ENG["Routing & Geo Engine<br/>(routing.py, geo.py)"]
    SVC -->|Read / Write| DB[("SQLite WAL<br/>(db.py: partial unique indexes)")]
    CSV["Fleet CSVs<br/>(drivers.csv, trucks.csv)"] -->|Startup seed| LDR["Defensive Loader<br/>(loader.py)"]
    LDR -->|Idempotent init| DB
```

```text
furnishka-order-routing-api/
├── app/
│   ├── config.py     # Domain constants, depot coordinates, DB/data paths
│   ├── db.py         # SQLite WAL connection, schema DDL, partial unique indexes
│   ├── geo.py        # Haversine distance (R=6371 km) & trip duration formula
│   ├── loader.py     # Idempotent, defensive CSV fleet ingestion
│   ├── main.py       # FastAPI app factory, lifespan startup, exception handlers
│   ├── routes.py     # Thin synchronous HTTP endpoints (9 routes)
│   ├── routing.py    # Pure hard-rule evaluator, scoring engine, diagnostics
│   ├── schemas.py    # Pydantic v2 request/response models
│   └── service.py    # Transactional orchestration, idempotency, batching, lifecycle
├── data/
│   ├── drivers.csv   # Initial driver fleet (30 rows)
│   ├── trucks.csv    # Initial truck fleet (32 rows)
│   └── orders.csv    # Sample orders (30 rows)
├── docs/
│   ├── ARCHITECTURE.md   # System, routing, ERD, concurrency, and lifecycle diagrams
│   └── DATA_DICTIONARY.md
├── frontend/
│   ├── app.js        # Fetch API client, CSV parser, and safe DOM rendering
│   ├── index.html    # Optional operations console UI
│   └── styles.css    # Responsive enterprise styling
├── tests/
│   ├── conftest.py
│   ├── test_api.py
│   ├── test_db_and_loader.py
│   ├── test_geo.py
│   ├── test_reliability.py
│   ├── test_rules.py
│   └── test_scoring.py
├── requirements.txt
└── README.md
```

---

## Setup & Running

### Windows (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### Linux / macOS
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Interactive Swagger UI is available at `http://127.0.0.1:8000/docs` and the OpenAPI schema at `http://127.0.0.1:8000/openapi.json`.

### Environment Variables
- `ORDER_ROUTING_DB_PATH`: Path to the SQLite database file (defaults to `./order_routing.db` in the project root).
- `ORDER_ROUTING_DATA_DIR`: Path to the CSV fleet directory (defaults to `./data`).

Example (Windows PowerShell):
```powershell
$env:ORDER_ROUTING_DB_PATH = ".\demo_routing.db"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Example (Linux / macOS):
```bash
ORDER_ROUTING_DB_PATH=./demo_routing.db python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### Optional Frontend Demonstration Console
An optional lightweight operations console (vanilla HTML/CSS/JS) is served at `http://127.0.0.1:8000/` using the same FastAPI server with no external CDNs, Node.js, or extra dependencies. The backend API remains the primary deliverable and is independently usable via Swagger UI or `curl`.

### Short Demonstration Walkthrough
1. Start the server and open `http://127.0.0.1:8000/`.
2. **Single-Order Routing:** Submit the default **Standard Order** preset -> observe `routed` outcome, selection reason, and updated KPIs; submit again to see **Idempotent Replay**; change `weight_kg` to `350` to see `409 Conflict`.
3. **Batch Routing:** Open **Batch Routing**, click **Load Mixed Sample Batch**, and click **Submit Batch** -> observe priority routing alongside independent `unroutable` and `invalid_input` results.
4. **Lifecycle & Persistence:** Open **Assignments** to complete or cancel an active order, inspect live fleet updates under **Fleet Management**, and restart the server with the same `ORDER_ROUTING_DB_PATH` to verify persisted assignments and updated driver hours.

### Automated Tests
```bash
pytest -v
```

---

## API Endpoints

| Method & Path | Purpose | Status Codes |
|---|---|---|
| `GET /health` | Service liveness check | `200` |
| `GET /drivers?available=true` | List drivers (optional availability filter) | `200` |
| `GET /trucks?available=true` | List trucks (optional availability filter) | `200` |
| `POST /orders/route` | Route a single order (or return `status="unroutable"`) | `200`, `409`, `422`, `503` |
| `POST /orders/route-batch` | Validate & route a JSON list of orders | `200`, `422`, `503` |
| `GET /assignments?status=...` | List assignments (optional lifecycle status filter) | `200` |
| `GET /assignments/{order_id}` | Fetch assignment by `order_id` | `200`, `404` |
| `DELETE /assignments/{order_id}` | Cancel an active assignment & free resources | `200`, `404`, `409`, `503` |
| `POST /assignments/{order_id}/complete` | Complete assignment, add driver hours, free resources | `200`, `404`, `409`, `503` |

### Example `curl` Requests

**Route a single order:**
```bash
curl -X POST http://127.0.0.1:8000/orders/route \
  -H "Content-Type: application/json" \
  -d '{
    "order_id": "O_DEMO_01",
    "customer": "Customer 01",
    "pickup_lat": 28.61,
    "pickup_lon": 77.21,
    "drop_lat": 28.70,
    "drop_lon": 77.10,
    "weight_kg": 300,
    "volume_m3": 1.5,
    "temp_controlled": false,
    "hazmat": false,
    "priority": "standard"
  }'
```

**Route a batch:**
```bash
curl -X POST http://127.0.0.1:8000/orders/route-batch \
  -H "Content-Type: application/json" \
  -d '[{"order_id":"B1","customer":"C1","pickup_lat":28.61,"pickup_lon":77.21,"drop_lat":28.70,"drop_lon":77.10,"weight_kg":300,"volume_m3":1.5,"temp_controlled":false,"hazmat":false,"priority":"express"}]'
```

**Complete or cancel an assignment:**
```bash
curl -X POST http://127.0.0.1:8000/assignments/O_DEMO_01/complete
curl -X DELETE http://127.0.0.1:8000/assignments/O_DEMO_01
```

---

## Routing Rules & Scoring

### Eight Hard Constraints (Unrounded Evaluation)
1. **Availability:** Truck `status == "available"`, driver `on_duty == true`, and neither is actively assigned.
2. **Capacity:** `truck.capacity_kg >= order.weight_kg` and `truck.capacity_m3 >= order.volume_m3`.
3. **Refrigeration:** `order.temp_controlled` requires `truck.refrigerated == true`.
4. **Hazmat:** `order.hazmat` requires both `truck.hazmat_approved == true` and `driver.hazmat_certified == true`.
5. **Heavy Vehicle Licence:** `truck.gvw_kg > 7500` requires `driver.licence_class == "HMV"` (`7500` kg exact permits `LMV`).
6. **Same Depot:** `driver.depot == truck.depot`.
7. **Daily Driving Hours:** `driver.hours_driven_today + (depot_to_pickup_km + pickup_to_drop_km) / 40.0 + 0.5 <= 9.0` (Haversine, `R = 6371` km).
8. **Pickup Radius:** `depot_to_pickup_km <= 100.0` km.

### Scoring Formula (Lower Cost = Better)
Only pairs passing all eight hard rules are scored using a normalized weighted cost in `[0, 1]`:

```text
score = 0.35 * fit_cost
      + 0.25 * specialization_cost
      + 0.20 * distance_cost
      + 0.20 * driver_cost
```

- **`fit_cost` (35%):** Mean unused weight and volume fraction (`((cap_kg - wt)/cap_kg + (cap_m3 - vol)/cap_m3) / 2`), preventing large trucks from being wasted on small parcels.
- **`specialization_cost` (25%):** Fraction of unnecessary capabilities used (refrigerated truck, hazmat truck, hazmat driver, HMV driver on `<= 7500` kg truck).
- **`distance_cost` (20%):** `depot_to_pickup_km / 100.0`, favoring closer depots.
- **`driver_cost` (20%):** For `express` orders, `(5.0 - rating) / 4.0` (prefers top-rated drivers). For `standard` orders, `0.5 * ((rating - 1.0) / 4.0) + 0.5 * (hours_driven_today / 9.0)` (balances workload and preserves top-rated drivers for express).
- **Tie-breaking:** Deterministic sort by `(score, estimated_hours, driver_id, truck_id)`.

---

## Reliability, Concurrency & Lifecycle

- **Transactions & Concurrency:** SQLite runs in `WAL` mode with `busy_timeout=1000` ms, bounded lock retries (`MAX_LOCK_RETRIES=3`), and `BEGIN IMMEDIATE` transactions wrapping candidate selection and insertion. Partial unique indexes (`idx_active_driver`, `idx_active_truck` where `status = 'assigned'`) enforce single active reservations at the database level.
- **Idempotency:** Each order is normalized via Pydantic (`order_id` must match `^[A-Za-z0-9_-]{1,128}$`; numeric fields reject booleans) and hashed with SHA-256. Replaying the same `order_id` with an identical payload returns the persisted assignment snapshot (`idempotent_replay=true`). Reusing an `order_id` with a different payload returns `409 Conflict`.
- **Assignment Snapshots vs. Live Fleet:** Driver and truck objects embedded in assignment responses represent **assignment-time snapshots** (preserving historical driver hours and ratings at the moment of routing). Query `GET /drivers` and `GET /trucks` for current live fleet availability and updated hours.
- **Assignment Lifecycle:** `assigned -> completed` (adds full-precision `estimated_hours` to driver once and releases resources) and `assigned -> cancelled` (releases resources without incrementing hours). Both `completed` and `cancelled` are terminal states; invalid transitions return `409 Conflict`. Repeated cancellations or completions are idempotent.
- **Unroutable Orders:** Unroutable orders do not reserve an `order_id` and can be retried once fleet capacity frees up.
- **Batch Processing:** Each order in `POST /orders/route-batch` is validated independently (non-object items such as `null`, strings, integers, or nested arrays receive `invalid_input` without aborting valid items). Valid orders are sorted deterministically by `(express first, specialized cargo count desc, weight desc, input index)` and routed sequentially in individual atomic transactions; results are returned in original input index order. `routed_count` includes both newly routed orders and idempotent replays. Because earlier items commit independently, an infrastructure failure (e.g., `503`) mid-batch can leave earlier items committed; retrying the same batch is safe against duplicate active assignments due to order-level idempotency.
- **Persistence & Legacy DB Policy:** State is stored in `order_routing.db` (override via `ORDER_ROUTING_DB_PATH`). Restarting preserves existing assignments and updated driver hours. If an empty legacy `assignments` table lacks `result_json`, it is migrated automatically; if legacy rows exist without snapshots, startup fails explicitly rather than fabricating or deleting history. To reset a local development database safely, stop the server and remove `order_routing.db`, `order_routing.db-wal`, and `order_routing.db-shm` before restarting.

---

## CSV Data Quality Findings

Audit of the provided `data/` files:
- `drivers.csv` (30 rows): Valid schema; `D001`, `D002` are `on_duty=false`; `BOM` has 0 `hazmat_certified` drivers; 6 drivers are at `8.5` hours driven today.
- `trucks.csv` (32 rows): Valid schema; `T004` (`DEL`) and `T011` (`BOM`) are in `maintenance`.
- `orders.csv` (30 rows): `O0001` appears twice with conflicting payloads (`BOM` vs `DEL`); `O0028` has invalid `weight_kg=0, volume_m3=0`; `O0020` (`39.7 m3`) and `O0026` (`9000 kg`) exceed max truck capacity; `O0027` (`BOM` temp+hazmat) has no hazmat driver at `BOM`; `O0029` (`~1255 km`) exceeds the `9h` driving limit.

---

## Assumptions, Limitations & Future Work

- **Greedy batch allocation:** `route_batch` uses deterministic greedy priority ordering rather than global multi-order optimization.
- **Heuristic weights:** Scoring weights (`0.35 / 0.25 / 0.20 / 0.20`) are manually chosen heuristics.
- **No automatic daily reset:** Resetting `hours_driven_today` at midnight is outside MVP scope.
- **Fixed home depots:** Drivers and trucks are assumed to return to / remain associated with their home depot after completing a delivery.
- **SQLite concurrency:** Appropriate for single-node MVP workloads; high-throughput multi-writer production deployments should migrate to PostgreSQL with `SELECT ... FOR UPDATE` or optimistic locking.
- **Future improvements:** Add global min-cost bipartite/MIP batch matching, road-network routing (OSRM/Valhalla) instead of straight-line Haversine, and scheduled daily hour resets.
