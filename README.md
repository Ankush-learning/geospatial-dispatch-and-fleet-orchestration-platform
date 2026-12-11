# Geospatial Dispatch & Fleet Orchestration Platform (IERS)

An engineering prototype for **vehicle-constrained geospatial routing, concurrent fleet allocation, and multi-stakeholder dispatch orchestration** built on real OpenStreetMap road-network data (Hubballi–Dharwad metropolitan corridor) and simulated dispatch workflows.

> **Scope note:** This is an engineering prototype demonstrating geospatial database design, constrained graph routing, transactional concurrency control, and role-based backend architecture—not a certified or operational emergency-response system.

---

## Architecture

```
┌──────────────────────────────────┐
│  Leaflet + Tailwind Web Portals  │  Citizen · Dispatcher · Hospital Staff · Operator
└────────────────┬─────────────────┘
                 │ REST (JWT Bearer) + WebSockets (/ws)
┌────────────────▼─────────────────┐
│   FastAPI Async Backend (v4.0)   │  Argon2id · PyJWT · Pydantic v2 · Batch Routing
└────────────────┬─────────────────┘
                 │ SQLAlchemy Async (canonical schema: public)
┌────────────────▼─────────────────┐
│ PostgreSQL + PostGIS + pgRouting │  emergency_db · GiST Geography · pgr_dijkstra / pgr_astar
└──────────────────────────────────┘
```

### Core Engineering Highlights

- **Vehicle-Constrained pgRouting Engine** (`backend/app/services/routing/`):
  - **Metric Geography KNN Snapping (`snapping.py`)**: Orders and measures road-node snapping consistently using `location::geography <-> ...::geography` (backed by a geography GiST index) and rejects coordinates exceeding configurable entity thresholds (`150m` incidents, `200m` ambulances, `300m` hospitals).
  - **Admissible Metric A\* Heuristic (`graph_builder.py`, `algorithms.py`)**: Derives `x1, y1, x2, y2` directly from `public.road_nodes` vertices projected to **UTM Zone 43N (`EPSG:32643`)** in metres and scales pgRouting's Euclidean heuristic (`heuristic := 4`) by `factor = 1 / v_max_effective` (accounting for the `0.6x` emergency corridor cost multiplier). Because `d_Euclidean(u, t) / v_max_effective <= true_remaining_seconds`, A\* is mathematically admissible and produces the exact same optimal cost as Dijkstra.
  - **Explicit Cost & Geometry Semantics (`geometry.py`)**: Handles same-node origin/destination cleanly (zero-distance route), separates physical travel time from simulated emergency-priority ETA, validates consecutive segment endpoint continuity instead of blindly dropping vertices, and filters null/degenerate geometries and non-positive edge costs.
  - **Batch Spatial Ranking**: Groups available fleet units by identical physical clearance profiles `(height, width, weight)` and runs single-load `pgr_dijkstraCost` queries for fleet and hospital candidate ranking before reconstructing top route geometries.
  - **OSM Restriction Provenance (`database/migrations/015_security_routing_integrity.sql`)**: Parses real OSM `maxheight`, `maxwidth`, `maxweight` (metres, feet/inches, kg, tonnes), and `oneway=-1` tags safely while tracking clearance provenance (`OSM_TAG` vs `CLASS_DEFAULT` vs `UNKNOWN`) and supporting a conservative `strict_clearance` mode.

- **Database-Level Concurrency Correctness**:
  - Replaces process-local `asyncio.Lock` coordination with atomic PostgreSQL reservations: row-level `FOR UPDATE` on the incident, single conditional `UPDATE public.ambulances SET status = 'ASSIGNED' WHERE ambulance_id = ... AND status = 'AVAILABLE' RETURNING ambulance_id`, and a partial unique index (`uq_dispatches_one_active_per_ambulance`) ensuring an ambulance cannot be double-dispatched across multiple workers or instances.

- **Security & Role-Based Access Control**:
  - **Argon2id** password hashing (`argon2-cffi`) with transparent verification & automatic rehash upgrade for legacy PBKDF2 hashes.
  - **Hardened HS256 JWT** (`PyJWT`) enforcing `exp`, `iat`, `nbf`, `iss`, `jti`, and strict algorithm verification (`alg == HS256`, rejecting `alg: none`).
  - **Privilege-Escalation Prevention**: Public registration (`POST /api/v1/auth/register`) strictly creates `CITIZEN` accounts only; `AMBULANCE_OPERATOR` and `HOSPITAL_STAFF` accounts must be provisioned by an authenticated `DISPATCHER` (`POST /api/v1/users`) with explicit entity assignment.
  - **Role-Scoped APIs & Strict Schemas**: Diagnostics (`/api/v1/system/database-info`, `/api/v1/gis/network-diagnostics`) are restricted to `DISPATCHER`; `/api/v1/ambulances` and `/api/v1/incidents` enforce role-scoped filtering and redaction; `/api/v1/hospitals` serves a public-safe directory when unauthenticated; all endpoints validate inputs via strict Pydantic v2 models; CORS permits only explicitly configured origins.

---

## Quickstart (Docker Compose — Canonical PostGIS Stack)

1. **Configure environment variables** (never commit `.env`):
   ```bash
   cp .env.example .env
   # Edit .env and set strong values for POSTGRES_PASSWORD and IERS_JWT_SECRET
   ```

2. **Start PostGIS/pgRouting + FastAPI backend**:
   ```bash
   docker compose up --build -d
   ```

3. **Access the application**:
   - Web UI: `http://localhost:8000/`
   - OpenAPI Docs: `http://localhost:8000/docs`
   - Health Probe: `http://localhost:8000/api/v1/health`

---

## Local Development Setup

```bash
cd backend
cp .env.example .env
# Update DATABASE_URL and IERS_JWT_SECRET in .env

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Canonical Database & Migrations

All services, ORM models, and raw SQL queries target **PostgreSQL + PostGIS + pgRouting** database `emergency_db`, schema `public`. Apply SQL migrations in `database/migrations/` in numeric order (`010` through `015_security_routing_integrity.sql`).

---

## Testing & Benchmarking

### Run Unit, Security, and Routing Tests
```bash
cd backend
PYTHONPATH=. pytest -v \
  tests/test_core.py \
  tests/test_osm_clearance_parser.py \
  tests/test_security_and_auth.py \
  tests/test_pgrouting_service.py
```

### Run Live PostGIS + pgRouting Integration Tests
```bash
cd backend
TEST_POSTGIS_URL="postgresql+asyncpg://<user>:<password>@localhost:5434/emergency_db" \
PYTHONPATH=. pytest -v tests/test_pgrouting_service.py -k "live_postgis"
```

### Benchmark Dijkstra vs Admissible A\*
```bash
cd backend
python scripts/benchmark_routing.py --pairs 20 --mode AMBULANCE --output benchmark_report.json
```
Measures mean / p50 / p95 execution latency, route cost, physical distance, edge counts, and verifies A\* optimality parity against Dijkstra (`|cost_dijkstra - cost_astar| <= 1e-3s`).

---

## Project Structure

```
├── .github/workflows/ci.yml           # Unit, security, and live PostGIS/pgRouting CI
├── docker-compose.yml                 # Env-driven PostGIS + FastAPI stack
├── backend/
│   ├── Dockerfile
│   ├── app/
│   │   ├── main.py                    # FastAPI app, explicit CORS, auth & role-scoped APIs
│   │   ├── schemas.py                 # Strict Pydantic v2 request/response models
│   │   ├── core/                      # Config, canonical DB session, Argon2id + PyJWT auth
│   │   ├── models/entities.py         # SQLAlchemy / GeoAlchemy2 models (schema: public)
│   │   ├── routers/                   # 7-stage dispatch workflow & stakeholder portals
│   │   └── services/
│   │       ├── pgrouting_service.py   # Backwards-compatible routing facade
│   │       └── routing/               # snapping, graph_builder, geometry, algorithms, benchmark
│   ├── scripts/benchmark_routing.py   # Reproducible Dijkstra vs A* CLI benchmark
│   └── tests/                         # Core, OSM parser, security/RBAC, pgRouting & concurrency
├── database/migrations/               # SQL migrations (010–015)
├── frontend/index.html                # Role-based Leaflet + Tailwind portals
└── gis/                               # PostGIS/QGIS scripts & cartography assets
```
