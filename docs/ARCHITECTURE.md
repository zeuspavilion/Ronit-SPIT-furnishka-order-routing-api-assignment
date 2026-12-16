# System Architecture & Technical Diagrams

This document provides the five core architecture and behavioral diagrams for the **Furnishka Order Routing API**, cross-checked directly against the implemented Python modules (`app/`) and frontend (`frontend/`).

---

## 1. High-Level System Architecture

```mermaid
flowchart TB
    subgraph Clients["Clients & Presentation"]
        UI["Operations Console<br/>(frontend/index.html, styles.css, app.js)<br/>Served at GET / & /static"]
        SW["Swagger UI (/docs)<br/>&amp; HTTP / curl Clients"]
    end

    subgraph App["FastAPI Monolith (app/)"]
        API["REST API Layer<br/>(main.py, routes.py, schemas.py)<br/>9 Endpoints &amp; Pydantic v2 Validation"]
        SVC["Transactional Service Layer<br/>(service.py)<br/>BEGIN IMMEDIATE, SHA-256 Idempotency, Batching"]
        ENG["Pure Routing &amp; Geo Engine<br/>(routing.py, geo.py)<br/>8 Hard Rules, Weighted Scoring, Haversine"]
        LDR["Defensive CSV Loader<br/>(loader.py)<br/>Startup Lifespan Seeding"]
    end

    subgraph Storage["Persistence & Datasets"]
        DB[("SQLite WAL Database<br/>(db.py: drivers, trucks, assignments<br/>+ partial unique indexes)")]
        FLEET["Initial Fleet CSVs<br/>(data/drivers.csv, data/trucks.csv)"]
        SAMPLE["Sample Orders<br/>(data/orders.csv)<br/>Used as UI/Test Inputs Only"]
    end

    UI -->|Fetch API JSON| API
    SW -->|HTTP JSON| API
    API -->|Domain calls| SVC
    SVC -->|Pure evaluation| ENG
    SVC -->|Atomic read/write| DB
    FLEET -->|Startup lifespan| LDR
    LDR -->|Idempotent seed if empty| DB
    SAMPLE -.->|Presets &amp; test fixtures| UI
```

### Why a Layered Monolith?
- **Atomic single-node transactions:** Routing requires reading fleet availability and reserving a `(driver, truck)` pair atomically. A modular monolith over SQLite `BEGIN IMMEDIATE` guarantees consistency without distributed locks or two-phase commit overhead.
- **Testability:** Pure routing (`routing.py`) and geography (`geo.py`) have zero FastAPI or SQLite dependencies, enabling fast deterministic unit testing.
- **Clear data boundaries:** `drivers.csv` and `trucks.csv` seed the initial fleet once on startup (`loader.py`), whereas `orders.csv` is never auto-seeded and serves purely as sample/preset input.

---

## 2. Order Routing Algorithm Flowchart

```mermaid
flowchart TD
    A["Receive Order Request<br/>(POST /orders/route)"] --> B{"Pydantic v2<br/>OrderInput Valid?"}
    B -->|No| ERR422["Return HTTP 422<br/>(Validation Error)"]
    B -->|Yes| C["Compute Canonical SHA-256<br/>payload_hash"]
    C --> D["Open Dedicated SQLite Conn<br/>&amp; BEGIN IMMEDIATE"]
    D --> E{"Existing order_id<br/>in assignments?"}
    E -->|Yes, hash mismatch| ERR409["ROLLBACK &amp; Return HTTP 409<br/>(Conflicting Payload)"]
    E -->|Yes, hash match| REPLAY["Return Persisted Snapshot<br/>(HTTP 200, idempotent_replay=true)"]
    E -->|No| F["Read drivers, trucks &amp;<br/>active reservations"]
    F --> G{"Any depot within<br/>100 km of pickup?"}
    G -->|No| FAIL1["Return HTTP 200<br/>status='unroutable' (PICKUP_RADIUS)<br/>No reservation"]
    G -->|Yes| H["Generate same-depot<br/>(driver, truck) pairs"]
    H --> I["Evaluate All 8 Hard Rules<br/>(Unrounded + 1e-9 tolerance)"]
    I --> J{"Valid pairs &gt; 0?"}
    J -->|No| FAIL2["Return HTTP 200<br/>status='unroutable' + Diagnostics<br/>No reservation"]
    J -->|Yes| K["Score ONLY Valid Pairs<br/>0.35 Fit + 0.25 Spec + 0.20 Dist + 0.20 Driver<br/>(Lower score is better)"]
    K --> L["Deterministic Tie-Break<br/>(score, estimated_hours, driver_id, truck_id)"]
    L --> M["INSERT INTO assignments<br/>(status='assigned', full-precision + result_json)"]
    M --> N["COMMIT &amp; Return HTTP 200<br/>(status='routed')"]
```

### Scoring Components (Valid Candidates Only; Lower Score = Better)
| Component | Weight | Purpose |
|---|---|---|
| **Truck Right-Sizing** (`fit_cost`) | **35%** | Mean unused weight and volume fraction; avoids wasting large trucks on small parcels. |
| **Specialized Resource Preservation** (`specialization_cost`) | **25%** | Penalizes using reefer, hazmat, or HMV capabilities when the order does not require them. |
| **Pickup Distance** (`distance_cost`) | **20%** | `depot_to_pickup_km / 100.0`; prefers closer depots to reduce deadhead travel. |
| **Driver Suitability** (`driver_cost`) | **20%** | `express` orders prefer highest-rated drivers; `standard` orders balance daily hours and preserve top-rated drivers. |

---

## 3. Database Entity-Relationship Diagram

```mermaid
erDiagram
    drivers {
        TEXT driver_id PK
        TEXT name
        TEXT licence_class "LMV or HMV"
        INTEGER hazmat_certified "0 or 1"
        TEXT depot "DEL, BOM, BLR, HYD"
        REAL hours_driven_today ">= 0.0"
        INTEGER on_duty "0 or 1"
        REAL rating "1.0 to 5.0"
    }

    trucks {
        TEXT truck_id PK
        TEXT type
        REAL capacity_kg "> 0.0"
        REAL capacity_m3 "> 0.0"
        REAL gvw_kg "> 0.0"
        INTEGER refrigerated "0 or 1"
        INTEGER hazmat_approved "0 or 1"
        TEXT depot "DEL, BOM, BLR, HYD"
        TEXT status "available or maintenance"
    }

    assignments {
        TEXT order_id PK
        TEXT payload_hash "Canonical SHA-256"
        TEXT customer
        TEXT priority "express or standard"
        TEXT depot "DEL, BOM, BLR, HYD"
        TEXT driver_id FK
        TEXT truck_id FK
        REAL distance_km ">= 0.0"
        REAL estimated_hours "> 0.0"
        REAL score
        TEXT reason
        TEXT result_json "Assignment-time snapshot"
        TEXT status "assigned, completed, cancelled"
        TEXT created_at
        TEXT updated_at
    }

    drivers ||--o{ assignments : "assigned_to"
    trucks ||--o{ assignments : "allocated_to"
```

### Schema & Integrity Notes
- **Partial unique indexes:** `idx_active_driver ON assignments(driver_id) WHERE status = 'assigned'` and `idx_active_truck ON assignments(truck_id) WHERE status = 'assigned'` enforce at most one active assignment per driver and truck at the database level while allowing historical `completed` and `cancelled` rows.
- **Derived availability:** Availability is derived dynamically from base status (`on_duty=1` / `status='available'`) minus active (`status='assigned'`) rows rather than maintaining redundant mutable reservation flags that could drift.
- **Idempotency & snapshots:** `payload_hash` detects duplicate vs. conflicting retries; `result_json` preserves assignment-time driver hours and scoring without recalculating against the live fleet.

---

## 4. Concurrency and Transaction Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    participant A as Request A
    participant B as Request B
    participant DB as SQLite WAL (db.py)

    Note over A,B: Both open independent sqlite3 connections<br/>(WAL mode allows concurrent reads, but only ONE writer at a time)
    A->>DB: BEGIN IMMEDIATE
    DB-->>A: Write lock acquired
    B->>DB: BEGIN IMMEDIATE
    Note over B,DB: Blocked on write lock (busy_timeout=1000ms,<br/>bounded retry up to MAX_LOCK_RETRIES=3 -> HTTP 503 if exhausted)

    A->>DB: SELECT drivers, trucks, active reservations
    A->>A: Evaluate rules &amp; pick (D1, T1)
    A->>DB: INSERT INTO assignments (status='assigned')
    A->>DB: COMMIT
    DB-->>A: Write lock released

    DB-->>B: Write lock acquired
    B->>DB: SELECT drivers, trucks, active reservations
    Note over B: Sees D1 &amp; T1 are now reserved
    alt Alternative valid pair exists
        B->>DB: INSERT INTO assignments (D2, T2)
        B->>DB: COMMIT
        B-->>B: Return HTTP 200 (routed)
    else No valid pair remains
        B->>DB: ROLLBACK / close (no reservation)
        B-->>B: Return HTTP 200 (status='unroutable')
    end
```

---

## 5. Assignment Lifecycle State Diagram

```mermaid
stateDiagram-v2
    [*] --> assigned : POST /orders/route (valid &amp; routable)

    assigned --> completed : POST /assignments/{order_id}/complete<br/>(+estimated_hours to driver once; releases driver &amp; truck)
    assigned --> cancelled : DELETE /assignments/{order_id}<br/>(no hours added; releases driver &amp; truck)

    completed --> completed : Repeat complete / route replay<br/>(HTTP 200 idempotent; hours NOT added twice)
    cancelled --> cancelled : Repeat cancel / route replay<br/>(HTTP 200 idempotent)

    completed --> [*] : Terminal state persisted<br/>(DELETE -> HTTP 409 Conflict)
    cancelled --> [*] : Terminal state persisted<br/>(POST complete -> HTTP 409 Conflict)
```
