# Furnishka Order Routing API

A deterministic FastAPI and SQLite service that routes delivery orders to the best valid `(driver, truck)` pair across four depots (`DEL`, `BOM`, `BLR`, `HYD`), enforces eight operational hard constraints, explains every routing decision or failure, and handles idempotent retries, concurrent reservations, and lifecycle transitions safely.

---

## Table of Contents

- [1. Problem Statement](#1-problem-statement)
- [2. Key Features](#2-key-features)
- [3. Technology Stack](#3-technology-stack)
- [4. System Architecture](#4-system-architecture)
- [5. Project Directory Structure](#5-project-directory-structure)
- [6. Installation and Quick Start](#6-installation-and-quick-start)
- [7. Order Routing Engine](#7-order-routing-engine)
- [8. Database Design](#8-database-design)
- [9. Concurrency and Idempotency](#9-concurrency-and-idempotency)
- [10. Assignment Lifecycle Management](#10-assignment-lifecycle-management)
- [11. API Reference](#11-api-reference)
- [12. Frontend Operations Dashboard](#12-frontend-operations-dashboard)
- [13. Data Validation and Edge Cases](#13-data-validation-and-edge-cases)
- [14. Automated Testing](#14-automated-testing)
- [15. Configuration and Environment Variables](#15-configuration-and-environment-variables)
- [16. Assumptions and Design Trade-offs](#16-assumptions-and-design-trade-offs)
- [17. Known Limitations](#17-known-limitations)
- [18. Future Improvements](#18-future-improvements)

---

## 1. Problem Statement

A logistics company operates drivers and trucks across four Indian depots (`DEL`, `BOM`, `BLR`, `HYD`). Incoming delivery orders require:
- Strict compliance with eight operational safety, capacity, licensing, radius, and daily driving-hour constraints.
- Deterministic, explainable selection when multiple `(driver, truck)` pairs are valid (avoiding wasted truck capacity or scarce specialized resources).
- Clear, structured diagnostics when no valid pair exists, without failing with `500` errors.
- Safe handling of network retries, concurrent requests competing for the same fleet resources, and post-assignment completion/cancellation workflows.

---

## 2. Key Features

- **Pure, deterministic routing engine:** Enforces all eight hard constraints at full floating-point precision (`1e-9` tolerance) before scoring valid pairs.
- **Explainable decisions & diagnostics:** Every routed order includes its normalized score breakdown and human-readable selection reason; unroutable orders return structured failure codes (`CAPACITY_EXCEEDED`, `PICKUP_RADIUS`, `HAZMAT_REQUIRED`, `NO_ELIGIBLE_HAZMAT_DRIVER`, `REFRIGERATION_REQUIRED`, `DAILY_HOURS_EXCEEDED`, etc.).
- **Atomic reservations & concurrency safety:** SQLite WAL mode with `BEGIN IMMEDIATE` transactions, bounded lock retries, and partial unique indexes prevent double-booking under concurrent requests.
- **Canonical SHA-256 idempotency:** Replaying an identical order returns the persisted assignment snapshot; reusing an `order_id` with a different payload returns `409 Conflict`.
- **Independent batch routing:** Validates each batch item independently (`invalid_input` does not abort valid items) and routes in deterministic priority order while preserving original input indexes.
- **Optional demonstration console:** Lightweight vanilla HTML/CSS/JS dashboard served at `GET /` alongside Swagger UI at `/docs`.

---

## 3. Technology Stack

- **Python 3.11**
- **FastAPI** (`0.168.1`) & **Uvicorn** (`0.57.0`)
- **Pydantic v2** (`2.14.4`)
- **SQLite** (standard library `sqlite3` in WAL mode)
- **Pytest** (`8.4.2`) & **HTTPX** (`0.29.0`)

---

## 4. System Architecture

### High-Level System Architecture

```mermaid
flowchart TB
    UI[Frontend Dashboard] -->|Runtime requests| API[FastAPI Backend]
    API --> SVC[Service Layer]
    SVC --> ENG[Routing Engine]
    SVC --> DB[(SQLite Database)]
    CSV[CSV Data Loader] -->|Startup load| DB
```

At startup, the CSV Data Loader seeds the initial fleet into the SQLite Database if the tables are empty. At runtime, requests from the Frontend Dashboard or HTTP clients enter the FastAPI Backend, pass through the Service Layer for atomic transaction management, and use the pure Routing Engine to evaluate constraints and select the best pair.

### Architecture Design Decisions

- **Layered monolith over microservices:** Routing requires reading fleet availability and reserving a `(driver, truck)` pair atomically. A modular monolith over SQLite `BEGIN IMMEDIATE` guarantees consistency without distributed locks or two-phase commit overhead.
- **Pure domain core:** `routing.py` and `geo.py` have zero FastAPI or SQLite dependencies, keeping rule evaluation and scoring trivially unit-testable.
- **Clear data boundaries:** `drivers.csv` and `trucks.csv` seed the initial fleet once on startup (`loader.py`) when tables are empty; `orders.csv` is never auto-seeded and serves purely as sample/preset input.

---

## 5. Project Directory Structure

```text
furnishka-order-routing-api/
├── app/
│   ├── __init__.py
│   ├── config.py     # Domain constants, depot coordinates, DB/data paths
│   ├── db.py         # SQLite WAL connection, schema DDL, partial unique indexes
│   ├── geo.py        # Haversine distance (R=6371 km) & trip duration formula
│   ├── loader.py     # Idempotent, defensive CSV fleet ingestion
│   ├── main.py       # FastAPI app factory, lifespan startup, exception handlers
│   ├── routes.py     # Thin synchronous HTTP endpoints (9 mandatory routes)
│   ├── routing.py    # Pure hard-rule evaluator, scoring engine, diagnostics
│   ├── schemas.py    # Pydantic v2 request/response models
│   └── service.py    # Transactional orchestration, idempotency, batching, lifecycle
├── data/
│   ├── drivers.csv   # Initial driver fleet (30 rows)
│   ├── trucks.csv    # Initial truck fleet (32 rows)
│   └── orders.csv    # Sample orders (30 rows)
├── docs/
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
│   ├── test_scoring.py
│   └── test_service.py
├── .gitignore
├── requirements.txt
└── README.md
```

---

## 6. Installation and Quick Start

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

### Frontend and Swagger URLs
- **Operations Console (optional UI):** `http://127.0.0.1:8000/`
- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **OpenAPI JSON:** `http://127.0.0.1:8000/openapi.json`

---

## 7. Order Routing Engine

### Eight Hard Constraints (Unrounded Evaluation)

An assignment is valid only if all eight rules pass (evaluated with `FLOAT_TOLERANCE = 1e-9`, rounding only for presentation):
1. **Availability:** Truck `status == "available"`, driver `on_duty == true`, and neither is actively assigned (`status = 'assigned'`).
2. **Capacity:** `truck.capacity_kg >= order.weight_kg` and `truck.capacity_m3 >= order.volume_m3`.
3. **Refrigeration:** `order.temp_controlled` requires `truck.refrigerated == true`.
4. **Hazmat:** `order.hazmat` requires both `truck.hazmat_approved == true` and `driver.hazmat_certified == true`.
5. **Heavy Vehicle Licence:** `truck.gvw_kg > 7500` requires `driver.licence_class == "HMV"` (`7500` kg exact permits `LMV`).
6. **Same Depot:** `driver.depot == truck.depot`.
7. **Daily Driving Hours:** `driver.hours_driven_today + (depot_to_pickup_km + pickup_to_drop_km) / 40.0 + 0.5 <= 9.0` (Haversine distance with `R = 6371` km).
8. **Pickup Radius:** `depot_to_pickup_km <= 100.0` km.

### Order Routing Algorithm Flowchart

```mermaid
flowchart TD
    A[Receive Order] --> B{Valid Input?}
    B -->|No| ERR[Return Validation Error]
    B -->|Yes| C{Existing Order?}
    C -->|Yes| D[Handle Replay or Conflict]
    C -->|No| E[Find Candidate Pairs]
    E --> F[Apply Eight Hard Constraints]
    F --> G{Valid Pairs Exist?}
    G -->|No| FAIL[Return Failure Reason]
    G -->|Yes| H[Score Valid Pairs]
    H --> I[Select Best Pair]
    I --> J[Save Assignment]
    J --> K[Return Result]
```

Each incoming order is validated first, then checked for an existing `order_id` to handle idempotent replays or conflicting payloads (`409`). For new orders, the engine finds same-depot candidate pairs, filters them through all eight hard constraints, scores only the valid pairs, selects the lowest-cost match deterministically, and persists the assignment atomically (or returns structured failure reasons without reserving resources).

### Weighted Scoring Methodology and Formulas

Only pairs passing all eight hard rules are scored using a normalized weighted cost in `[0, 1]` (**lower score is better**):

```text
score = 0.35 * fit_cost
      + 0.25 * specialization_cost
      + 0.20 * distance_cost
      + 0.20 * driver_cost
```

| Component | Weight | Formula & Business Rationale |
|---|---|---|
| **Truck Right-Sizing** (`fit_cost`) | **35%** | `((cap_kg - weight) / cap_kg + (cap_m3 - volume) / cap_m3) / 2`. Prevents large trucks from being wasted on small parcels. |
| **Specialized Resource Preservation** (`specialization_cost`) | **25%** | Average of 4 binary flags for unused capabilities (reefer truck, hazmat truck, hazmat driver, HMV driver on `<= 7500` kg truck). |
| **Pickup Distance** (`distance_cost`) | **20%** | `depot_to_pickup_km / 100.0`. Prefers closer depots to minimize deadhead travel. |
| **Driver Suitability** (`driver_cost`) | **20%** | `express`: `(5.0 - rating) / 4.0` (prefers top-rated drivers). `standard`: `0.5 * ((rating - 1.0) / 4.0) + 0.5 * (hours_driven_today / 9.0)` (balances workload and preserves top-rated drivers for express orders). |

### Deterministic Tie-Breaking

Valid candidates are sorted deterministically by `(score, estimated_hours, driver_id, truck_id)` ascending.

### Batch Allocation Strategy

`POST /orders/route-batch` validates each element independently (non-object items such as `null`, strings, integers, or nested arrays receive `invalid_input` without aborting valid items). Valid orders are sorted deterministically by `(priority == 'standard', -(temp_controlled + hazmat), -weight_kg, original_index)` and routed sequentially in individual atomic transactions. Results are returned in original input index order (`routed_count` includes both newly routed orders and idempotent replays). This is deterministic greedy allocation, not globally optimal multi-order matching.

---

## 8. Database Design

### Simplified Entity-Relationship Diagram

```mermaid
erDiagram
    DRIVERS {
        TEXT driver_id PK
        TEXT depot
        TEXT licence_class
        INTEGER hazmat_certified
        REAL hours_driven_today
        INTEGER on_duty
    }

    TRUCKS {
        TEXT truck_id PK
        TEXT depot
        REAL capacity_kg
        INTEGER refrigerated
        INTEGER hazmat_approved
        TEXT status
    }

    ASSIGNMENTS {
        TEXT order_id PK
        TEXT driver_id FK
        TEXT truck_id FK
        TEXT payload_hash
        REAL estimated_hours
        TEXT status
    }

    DRIVERS ||--o{ ASSIGNMENTS : "assigned to"
    TRUCKS ||--o{ ASSIGNMENTS : "allocated to"
```

This simplified ER diagram highlights the core keys and routing attributes across the three SQLite tables. One driver or truck can appear in many historical `ASSIGNMENTS` rows over time, while partial unique indexes enforce at most one active (`assigned`) reservation at a time, and `result_json` preserves the full assignment-time snapshot.

### SQLite Persistence, Partial Unique Indexes & Snapshots

- **Persistence & legacy DB policy:** State is stored in `order_routing.db` (configurable via `ORDER_ROUTING_DB_PATH`). Restarting preserves existing assignments and updated driver hours. If an empty legacy `assignments` table lacks `result_json`, `init_db` migrates it automatically; if legacy rows exist without snapshots, startup fails explicitly rather than fabricating or deleting history. To reset a local development database, stop the server and remove `order_routing.db`, `order_routing.db-wal`, and `order_routing.db-shm`.
- **Partial unique indexes:** `idx_active_driver ON assignments(driver_id) WHERE status = 'assigned'` and `idx_active_truck ON assignments(truck_id) WHERE status = 'assigned'` enforce at most one active assignment per driver and truck at the database level while allowing historical `completed` and `cancelled` rows.
- **Derived availability:** Availability is derived dynamically from base status (`on_duty=1` / `status='available'`) minus active (`status='assigned'`) rows rather than maintaining redundant mutable reservation flags.
- **Assignment-time snapshots:** `result_json` stores the full-precision routing snapshot at assignment time so replays and `GET /assignments` preserve original driver hours and scores without recalculating against the live fleet.

---

## 9. Concurrency and Idempotency

### Concurrency and Transaction Sequence Diagram

```mermaid
sequenceDiagram
    participant A as Order A
    participant B as Order B
    participant DB as SQLite

    A->>DB: Acquire write lock
    B->>DB: Wait for write lock
    A->>DB: Read available fleet
    A->>DB: Save assignment & commit
    DB-->>A: Release write lock

    DB-->>B: Acquire write lock
    B->>DB: Read updated availability
    alt Alternative valid pair exists
        B->>DB: Save assignment & commit
        DB-->>B: Release write lock
    else No valid pair remains
        B->>DB: Release lock (no reservation)
        B-->>B: Return unroutable result
    end
```

When two concurrent requests compete for the same resource, `BEGIN IMMEDIATE` serializes write access so Order A completes its availability check and reservation before Order B reads the updated fleet state. If lock contention persists past `busy_timeout=1000` ms and `MAX_LOCK_RETRIES=3`, the service rolls back cleanly and returns HTTP `503`.

### Atomic Transactions, Payload Hashing & Lock Retries

- **Atomic transactions:** Every routing, cancellation, and completion operation opens a dedicated connection and executes inside `BEGIN IMMEDIATE` (with explicit rollback on error).
- **Payload hashing:** Orders are normalized via Pydantic (`order_id` matching `^[A-Za-z0-9_-]{1,128}$`; numeric fields rejecting booleans) and hashed with canonical SHA-256 (`json.dumps(..., sort_keys=True, separators=(",", ":"))`). Equivalent numeric representations (`500` and `500.0`) produce identical hashes.
- **Idempotency & conflicts:** Replaying an `order_id` with a matching `payload_hash` returns the persisted assignment (`idempotent_replay=true`). Reusing an `order_id` with a different hash returns `409 Conflict`. Unroutable orders do not reserve an `order_id` and can be retried later.
- **Lock handling:** SQLite runs in `WAL` mode with `busy_timeout=1000` ms and `MAX_LOCK_RETRIES=3` (`DatabaseLockError` -> `503 Service Unavailable`). Unrelated database errors are never retried. Because earlier batch items commit independently, an infrastructure error mid-batch can leave earlier items committed; retrying the batch is safe due to order-level idempotency.

---

## 10. Assignment Lifecycle Management

### Assignment Lifecycle State Diagram

```mermaid
stateDiagram-v2
    [*] --> Assigned : Route Order
    Assigned --> Completed : Complete
    Assigned --> Cancelled : Cancel
    Completed --> [*]
    Cancelled --> [*]
```

| State | Driver & Truck Reservation | Driver Daily Hours |
|---|---|---|
| **Assigned** | Reserved (blocked from other orders) | Unchanged |
| **Completed** | Released (eligible for reassignment, subject to constraints) | `+ estimated_hours` (added once) |
| **Cancelled** | Released (eligible for reassignment, subject to constraints) | Unchanged |

`Completed` and `Cancelled` are terminal states whose history remains persisted. Repeated completion or cancellation requests are idempotent (`200 OK`, without re-adding driver hours), while invalid transitions between terminal states (`Cancel` on `Completed`, or `Complete` on `Cancelled`) return `409 Conflict`.

### Completion and Cancellation Behavior

- **Completion (`POST /assignments/{order_id}/complete`):** Atomically adds the persisted full-precision `estimated_hours` to `drivers.hours_driven_today` and transitions `status` to `completed`, releasing both driver and truck for future assignments (subject to existing operational constraints such as remaining daily hours). Repeated calls are idempotent and do not increment hours twice.
- **Cancellation (`DELETE /assignments/{order_id}`):** Transitions `status` to `cancelled` without incrementing driver hours, releasing both driver and truck for future assignments (subject to existing operational constraints). Repeated calls are idempotent.
- **Terminal states:** Both `completed` and `cancelled` are terminal and remain persisted. Attempting to cancel a `completed` order or complete a `cancelled` order returns `409 Conflict`.

---

## 11. API Reference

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

### Request and Response Examples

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

**Actual routed response (`200 OK`):**
```json
{
  "status": "routed",
  "order_id": "LIVE_001",
  "customer": "Customer 01",
  "priority": "standard",
  "assignment_status": "assigned",
  "depot": "DEL",
  "driver": {
    "driver_id": "D005",
    "name": "Anil Reddy",
    "licence_class": "LMV",
    "hazmat_certified": false,
    "depot": "DEL",
    "hours_driven_today": 1.5,
    "on_duty": true,
    "rating": 4.3,
    "available": null
  },
  "truck": {
    "truck_id": "T001",
    "type": "mini",
    "capacity_kg": 750.0,
    "capacity_m3": 4.0,
    "gvw_kg": 1800.0,
    "refrigerated": false,
    "hazmat_approved": false,
    "depot": "DEL",
    "status": "available",
    "available": null
  },
  "depot_to_pickup_km": 0.44451107256455313,
  "pickup_to_drop_km": 14.6750180168298,
  "total_distance_km": 15.119529089394353,
  "estimated_hours": 0.8779882272348588,
  "score": 0.31443068881179576,
  "score_breakdown": {
    "fit_cost": 0.6125,
    "specialization_cost": 0.0,
    "distance_cost": 0.004445110725645531,
    "driver_cost": 0.4958333333333333,
    "total_score": 0.31443068881179576
  },
  "reason": "Selected depot DEL (0.44 km to pickup, 15.12 km total, 0.88 h); truck T001 (mini, 40.0% weight / 37.5% volume utilized); driver D005 (LMV, rating 4.3, 6.62 h daily margin remaining for standard priority); score=0.3144.",
  "idempotent_replay": false,
  "created_at": "2026-12-16T08:22:12.371736+00:00",
  "updated_at": "2026-12-16T08:22:12.371736+00:00"
}
```

**Actual unroutable response (`200 OK`, `weight_kg=9000`):**
```json
{
  "status": "unroutable",
  "order_id": "LIVE_BIG",
  "total_drivers_evaluated": 30,
  "total_trucks_evaluated": 32,
  "same_depot_pairs_evaluated": 64,
  "failure_reasons": [
    {
      "code": "CAPACITY_EXCEEDED",
      "message": "Order (9000.0 kg, 1.5 m3) exceeds maximum truck capacity at reachable depots (max 7000.0 kg, 38.0 m3).",
      "rejected_pairs": 64
    }
  ],
  "summary": "No valid driver-truck pair found across 64 same-depot candidate(s)."
}
```

**Route a batch:**
```bash
curl -X POST http://127.0.0.1:8000/orders/route-batch \
  -H "Content-Type: application/json" \
  -d '[{"order_id":"B1","customer":"C1","pickup_lat":28.61,"pickup_lon":77.21,"drop_lat":28.70,"drop_lon":77.10,"weight_kg":300,"volume_m3":1.5,"temp_controlled":false,"hazmat":false,"priority":"express"}]'
```

**Complete one assignment, or cancel a different active assignment:**
```bash
curl -X POST http://127.0.0.1:8000/assignments/O_DEMO_01/complete
curl -X DELETE http://127.0.0.1:8000/assignments/O_DEMO_02
```

**HTTP Status Codes:**
- `200 OK`: Successful routing (`status="routed"`), valid unroutable order (`status="unroutable"`), queries, cancellation, completion, and idempotent replay.
- `404 Not Found`: Missing `order_id` on assignment lookup/cancellation/completion.
- `409 Conflict`: Same `order_id` reused with a different payload, or invalid terminal state transition.
- `422 Unprocessable Entity`: Invalid schema, missing fields, boolean numeric coercion, `NaN`/`Infinity`, or URL-unsafe `order_id`.
- `503 Service Unavailable`: SQLite write-lock contention persisting past bounded retries.

---

## 12. Frontend Operations Dashboard

An optional lightweight vanilla HTML/CSS/JS operations console is served at `http://127.0.0.1:8000/` via FastAPI `StaticFiles`, requiring no Node.js, external CDNs, or extra dependencies. The backend API and Swagger UI remain the primary deliverables.

### Available Features
- **Live KPI strip:** Backend health, available/total drivers and trucks, and active/completed/cancelled assignment counts.
- **Single-Order Routing:** Editable 11-field form with 7 presets from `orders.csv`, normalized score component breakdown (`Lower score is better.`), failure diagnostics, and raw JSON output.
- **Batch Routing:** JSON editor, local CSV upload with client-side parsing and preview, compact validation summaries with expandable full details, and per-item results in input order.
- **Fleet Management & Assignments:** Read-only driver/truck tables with availability/depot/search filters, assignment snapshot inspection, and confirmed complete/cancel actions.
- **Technical API Inspector:** Selectable history of the last 10 API requests (preserving the latest user-triggered operation across background KPI refreshes).

### Demonstration Walkthrough
1. Start the server and open `http://127.0.0.1:8000/`.
2. **Single-Order Routing:** Submit the default **Standard Order** preset -> observe `routed` outcome, selection reason, and updated KPIs; submit again to see **Idempotent Replay**; change `weight_kg` to `350` to see `409 Conflict`.
3. **Batch Routing:** Open **Batch Routing**, click **Load Mixed Sample Batch**, and click **Submit Batch** -> observe priority routing alongside independent `unroutable` and `invalid_input` results.
4. **Lifecycle & Persistence:** Open **Assignments** to complete or cancel an active order, inspect live fleet updates under **Fleet Management**, and restart the server with the same `ORDER_ROUTING_DB_PATH` to verify persisted assignments and updated driver hours.

---

## 13. Data Validation and Edge Cases

- **Strict input validation (`app/schemas.py`):** Rejects `weight_kg <= 0`, `volume_m3 <= 0`, out-of-range coordinates (`lat` outside `[-90, 90]`, `lon` outside `[-180, 180]`), `NaN`/`Infinity`, boolean values on numeric fields (`weight_kg=true`), unknown priorities, and URL-unsafe `order_id`s (`^[A-Za-z0-9_-]{1,128}$`).
- **CSV data quality findings (`data/`):**
  - `drivers.csv` (30 rows): `D001`, `D002` are `on_duty=false`; `BOM` has 0 `hazmat_certified` drivers; 6 drivers are at `8.5` hours driven today.
  - `trucks.csv` (32 rows): `T004` (`DEL`) and `T011` (`BOM`) are in `maintenance`.
  - `orders.csv` (30 rows): `O0001` appears twice with conflicting payloads (`BOM` vs `DEL`); `O0028` has invalid `weight_kg=0, volume_m3=0`; `O0020` (`39.7 m3`) and `O0026` (`9000 kg`) exceed max truck capacity; `O0027` (`BOM` temp+hazmat) has no hazmat driver at `BOM`; `O0029` (`~1255 km`) exceeds the `9h` driving limit.

---

## 14. Automated Testing

Run the full Pytest suite (112 tests covering schema constraints, defensive CSV loading, Haversine math, all 8 hard rules, boundaries, scoring, tie-breaking, idempotency, multi-threaded concurrency, HTTP endpoints, and frontend serving):

```bash
pytest -v
```

---

## 15. Configuration and Environment Variables

- `ORDER_ROUTING_DB_PATH`: Path to the SQLite database file (defaults to `./order_routing.db`).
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

---

## 16. Assumptions and Design Trade-offs

- **One-way trip duration:** Rule 7 uses `(depot->pickup + pickup->drop)/40 + 0.5` as specified, without adding an empty return-to-depot leg.
- **Greedy batch allocation:** `route_batch` uses deterministic priority ordering rather than global multi-order optimization.
- **Heuristic scoring weights:** Weights (`0.35 / 0.25 / 0.20 / 0.20`) are manually chosen business heuristics; favoring lower-rated drivers on `standard` orders trades slightly lower standard-order ratings to preserve top-rated drivers for `express` orders.
- **Fixed home depots:** Drivers and trucks remain associated with their home depot after completing a delivery.

---

## 17. Known Limitations

- **No automatic daily reset:** Resetting `hours_driven_today` at midnight is outside MVP scope.
- **Single-writer SQLite concurrency:** WAL mode supports concurrent readers and serialized single-writer transactions; it is appropriate for this single-node MVP but not intended for high-throughput distributed writes.
- **Straight-line distances:** Uses Haversine distance (`R = 6371` km) rather than road-network routing.

---

## 18. Future Improvements

- Global minimum-cost bipartite or MIP matching across batch orders.
- Road-network distance and travel-time estimation (e.g., OSRM or Valhalla).
- Scheduled daily reset of `hours_driven_today` and PostgreSQL migration for multi-instance deployments.
