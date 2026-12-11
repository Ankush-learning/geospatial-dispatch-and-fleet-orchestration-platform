"""
Direct unit and integration tests for the PostGIS + pgRouting routing service
and atomic database dispatch reservation concurrency.

- Unit tests run unconditionally with mocked AsyncSession.
- Live PostGIS integration tests run automatically when TEST_POSTGIS_URL is set
  (for example in the GitHub Actions PostGIS CI job).
"""
import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.auth import create_access_token
from app.core.database import get_db
from app.main import app
from app.services.pgrouting_service import (
    InvalidRoutingInputError,
    SnapDistanceExceededError,
    _build_edge_sql,
    compute_astar_factor,
    compute_batch_network_costs,
    compute_pgrouting_path,
    find_nearest_road_node,
)
from app.services.routing.geometry import reconstruct_route_geometry


class _MockResult:
    def __init__(self, rows=None, scalar_val=None):
        self._rows = rows or []
        self._scalar_val = scalar_val

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        if self._scalar_val is not None:
            return self._scalar_val
        if self._rows:
            r = self._rows[0]
            return next(iter(r.values())) if isinstance(r, dict) else r[0]
        return None


# ---------------------------------------------------------------------------
# 1. Nearest-Node Snapping (Geography KNN + Max Snap Distance)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_find_nearest_road_node_uses_geography_knn_and_enforces_threshold():
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_MockResult(rows=[(42, 38.5)]))

    res = await find_nearest_road_node(db, 15.3647, 75.1240, entity_type="incident")
    assert res == (42, 38.5)

    sql_sent = str(db.execute.call_args.args[0])
    assert "location::geography <-> ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography" in sql_sent

    # Exceeding 150m incident threshold raises SnapDistanceExceededError
    db.execute = AsyncMock(return_value=_MockResult(rows=[(42, 480.0)]))
    with pytest.raises(SnapDistanceExceededError) as exc_info:
        await find_nearest_road_node(db, 15.3647, 75.1240, entity_type="incident")
    assert exc_info.value.distance_m == 480.0
    assert exc_info.value.max_distance_m == 150.0


@pytest.mark.asyncio
async def test_find_nearest_road_node_rejects_invalid_coordinates():
    db = AsyncMock()
    with pytest.raises(InvalidRoutingInputError):
        await find_nearest_road_node(db, 95.0, 75.1240)
    with pytest.raises(InvalidRoutingInputError):
        await find_nearest_road_node(db, float("nan"), 75.1240)


# ---------------------------------------------------------------------------
# 2. Edge SQL Builder & Admissible A* Heuristic Factor
# ---------------------------------------------------------------------------
def test_build_edge_sql_directionality_clearance_and_astar_utm():
    sql_norm = _build_edge_sql("NORMAL", 2.4, 2.2, 3.5, include_astar_coords=False)
    assert "WHEN r.is_oneway THEN -1" in sql_norm
    assert "r.geom IS NOT NULL" in sql_norm
    assert "r.current_travel_time_s > 0" in sql_norm
    assert "COALESCE(r.max_weight_t, 25.0) >= 3.5" in sql_norm

    sql_amb_astar = _build_edge_sql(
        "AMBULANCE",
        2.8,
        2.4,
        6.5,
        penalized_edges=[101, 202],
        include_astar_coords=True,
        strict_clearance=True,
    )
    assert "emergency_contraflow_allowed" in sql_amb_astar
    assert "is_emergency_corridor" in sql_amb_astar
    assert "r.road_id IN (101,202)" in sql_amb_astar
    assert "JOIN public.road_nodes s ON s.node_id = r.source" in sql_amb_astar
    assert "ST_Transform(s.location, 32643)" in sql_amb_astar
    assert "r.max_height_m IS NOT NULL AND r.max_height_m >= 2.8" in sql_amb_astar
    assert "r.max_weight_t IS NOT NULL AND r.max_weight_t >= 6.5" in sql_amb_astar


def test_build_edge_sql_rejects_invalid_inputs():
    with pytest.raises(InvalidRoutingInputError):
        _build_edge_sql("FLYING_CAR", 2.4, 2.2, 3.5)
    with pytest.raises(InvalidRoutingInputError):
        _build_edge_sql("AMBULANCE", -1.0, 2.2, 3.5)
    with pytest.raises(InvalidRoutingInputError):
        _build_edge_sql("AMBULANCE", 2.4, 2.2, 3.5, penalized_edges=[-5])


def test_astar_heuristic_factor_is_admissible():
    normal_factor = compute_astar_factor("NORMAL", max_speed_kmh=120.0, corridor_factor=0.6)
    amb_factor = compute_astar_factor("AMBULANCE", max_speed_kmh=120.0, corridor_factor=0.6)
    # At 120 km/h (33.333 m/s), 1000m straight line takes >= 30.0s normally and >= 18.0s on 0.6x corridor
    assert abs(normal_factor * 1000.0 - 30.0) < 1e-6
    assert abs(amb_factor * 1000.0 - 18.0) < 1e-6
    assert amb_factor < normal_factor


# ---------------------------------------------------------------------------
# 3. Same-Node Handling, Explicit Validation, Geometry Continuity & Cost Separation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_compute_pgrouting_path_same_node_returns_zero_distance_route():
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_MockResult(rows=[{"lat": 15.3647, "lon": 75.1240}]))

    route = await compute_pgrouting_path(db, 1001, 1001, algorithm="ASTAR", vehicle_mode="AMBULANCE")
    assert route is not None
    assert route["same_node"] is True
    assert route["edge_count"] == 0
    assert route["total_distance_meters"] == 0.0
    assert route["total_duration_seconds"] == 0.0
    assert route["coordinates"] == [[15.3647, 75.1240]]


@pytest.mark.asyncio
async def test_compute_pgrouting_path_rejects_unknown_algorithm_and_mode():
    db = AsyncMock()
    with pytest.raises(InvalidRoutingInputError):
        await compute_pgrouting_path(db, 1, 2, algorithm="ASTARR")
    with pytest.raises(InvalidRoutingInputError):
        await compute_pgrouting_path(db, 1, 2, algorithm="DIJKSTRA", vehicle_mode="DRONE")


@pytest.mark.asyncio
async def test_compute_pgrouting_path_uses_heuristic_4_and_separates_costs():
    db = AsyncMock()
    db.execute = AsyncMock(
        return_value=_MockResult(
            rows=[
                {
                    "seq": 1,
                    "node": 10,
                    "edge": 500,
                    "step_time_s": 12.0,
                    "physical_step_time_s": 20.0,
                    "source": 10,
                    "target": 20,
                    "name": "PB Road",
                    "highway": "trunk",
                    "distance_m": 250.0,
                    "is_oneway": False,
                    "emergency_contraflow_allowed": False,
                    "is_emergency_corridor": True,
                    "traffic_multiplier": 1.0,
                    "geom_json": json.dumps({"type": "LineString", "coordinates": [[75.120, 15.360], [75.122, 15.361]]}),
                },
                {
                    "seq": 2,
                    "node": 20,
                    "edge": 501,
                    "step_time_s": 10.0,
                    "physical_step_time_s": 10.0,
                    "source": 20,
                    "target": 30,
                    "name": "KIMS Road",
                    "highway": "primary",
                    "distance_m": 150.0,
                    "is_oneway": False,
                    "emergency_contraflow_allowed": False,
                    "is_emergency_corridor": False,
                    "traffic_multiplier": 1.0,
                    "geom_json": json.dumps({"type": "LineString", "coordinates": [[75.122, 15.361], [75.124, 15.362]]}),
                },
            ]
        )
    )

    route = await compute_pgrouting_path(db, 10, 30, algorithm="ASTAR", vehicle_mode="AMBULANCE")
    assert route is not None
    sql_sent = str(db.execute.call_args.args[0])
    assert "heuristic := 4" in sql_sent
    assert "factor := CAST(:astar_factor AS double precision)" in sql_sent
    assert route["physical_duration_seconds"] == 30.0
    assert route["simulated_priority_duration_seconds"] == 22.0
    assert route["is_simulated_priority"] is True
    assert route["geometry_valid"] is True
    assert route["geometry_gaps"] == 0
    assert len(route["coordinates"]) == 3  # shared midpoint deduplicated


def test_reconstruct_route_geometry_flags_gaps_and_handles_null_geom():
    rows = [
        {"geom_json": json.dumps({"type": "LineString", "coordinates": [[75.120, 15.360], [75.121, 15.361]]})},
        {"geom_json": None},  # null geometry handled gracefully
        # Disconnected segment ~500m away must NOT drop its first point
        {"geom_json": json.dumps({"type": "LineString", "coordinates": [[75.126, 15.365], [75.127, 15.366]]})},
    ]
    info = reconstruct_route_geometry(rows, continuity_tolerance_m=2.0)
    assert info["null_geometry_edges"] == 1
    assert info["geometry_gaps"] == 1
    assert info["geometry_valid"] is False
    assert len(info["coordinates"]) == 4


@pytest.mark.asyncio
async def test_compute_batch_network_costs_executes_single_query():
    db = AsyncMock()
    db.execute = AsyncMock(
        return_value=_MockResult(rows=[{"start_vid": 1, "end_vid": 10, "agg_cost": 45.2}, {"start_vid": 2, "end_vid": 10, "agg_cost": 31.8}])
    )
    costs = await compute_batch_network_costs(db, [1, 2, 10], [10], vehicle_mode="AMBULANCE")
    assert db.execute.await_count == 1
    assert costs[(1, 10)]["total_duration_seconds"] == 45.2
    assert costs[(2, 10)]["total_duration_seconds"] == 31.8
    assert costs[(10, 10)]["total_duration_seconds"] == 0.0


# ---------------------------------------------------------------------------
# 4. Concurrent DB-Level Dispatch Reservation Atomicity
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_concurrent_workflow_assign_allows_only_one_reservation():
    """
    Simulate two concurrent HTTP workers calling POST /api/v1/workflow/assign/{id}
    for the exact same AVAILABLE ambulance. Atomic conditional DB UPDATE guarantees
    only ONE succeeds (200) and the other fails cleanly with 409 Conflict.
    """
    shared_state = {"ambulance_status": "AVAILABLE"}

    class _AtomicMockSession:
        async def execute(self, stmt, params=None):
            s = str(stmt)
            if "FROM public.emergencies" in s and "FOR UPDATE" in s:
                return _MockResult(rows=[{
                    "emergency_id": "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
                    "status": "RECEIVED",
                    "nearest_node_id": "20",
                    "assigned_ambulance_id": None,
                }])
            if "FROM public.ambulances a" in s:
                return _MockResult(rows=[{
                    "ambulance_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "call_sign": "HUBLI-ALS-01",
                    "status": "AVAILABLE",  # Both workers initially observe AVAILABLE before UPDATE!
                    "current_node_id": 10,
                    "height_meters": 2.4,
                    "width_meters": 2.2,
                    "weight_tons": 3.5,
                }])
            if "FROM public.hospitals" in s:
                return _MockResult(rows=[{
                    "hospital_id": "hhhhhhhh-hhhh-hhhh-hhhh-hhhhhhhhhhhh",
                    "name": "KIMS Hospital",
                    "nearest_node_id": "30",
                }])
            if "UPDATE public.ambulances" in s and "AND status = 'AVAILABLE'" in s:
                # Atomic conditional compare-and-swap emulated in DB engine
                if shared_state["ambulance_status"] == "AVAILABLE":
                    shared_state["ambulance_status"] = "ASSIGNED"
                    return _MockResult(scalar_val="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
                return _MockResult(scalar_val=None)
            if "INSERT INTO public.dispatches" in s:
                return _MockResult(rows=[("dddddddd-dddd-dddd-dddd-dddddddddddd",)])
            return _MockResult()

        async def commit(self):
            return None

        async def rollback(self):
            return None

    async def _override_db():
        yield _AtomicMockSession()

    fake_route = {
        "total_duration_seconds": 90.0,
        "total_distance_meters": 1200.0,
        "coordinates": [[15.360, 75.120]],
        "geojson": {"geometry": {"type": "LineString", "coordinates": [[75.120, 15.360], [75.124, 15.364]]}},
    }

    tok = create_access_token({
        "sub": "00000000-0000-0000-0000-000000000001",
        "name": "Dispatcher",
        "email": "dispatcher@iers.gov.in",
        "role": "DISPATCHER",
        "assigned_entity_id": None,
    })

    app.dependency_overrides[get_db] = _override_db
    try:
        with patch("app.routers.workflow.compute_pgrouting_path", new=AsyncMock(return_value=fake_route)):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                r1, r2 = await asyncio.gather(
                    client.post(
                        "/api/v1/workflow/assign/INC_1",
                        headers={"Authorization": f"Bearer {tok}"},
                        json={"ambulance_id": "AMB_01", "hospital_id": "HOSP_01"},
                    ),
                    client.post(
                        "/api/v1/workflow/assign/INC_2",
                        headers={"Authorization": f"Bearer {tok}"},
                        json={"ambulance_id": "AMB_01", "hospital_id": "HOSP_01"},
                    ),
                )
        statuses = sorted([r1.status_code, r2.status_code])
        assert statuses == [200, 409]
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 5. Live PostGIS + pgRouting Integration Suite (CI / Docker PostGIS)
# ---------------------------------------------------------------------------
POSTGIS_TEST_URL = os.getenv("TEST_POSTGIS_URL")


@pytest.mark.asyncio
@pytest.mark.skipif(not POSTGIS_TEST_URL, reason="Set TEST_POSTGIS_URL to run live PostGIS/pgRouting integration tests")
async def test_live_postgis_pgrouting_correctness_and_astar_optimality():
    """
    Creates a controlled PostGIS + pgRouting road graph in a live database and verifies:
    - Same-node zero-distance route
    - Forward one-way traversal vs reverse normal rejection vs reverse ambulance contraflow
    - Blocked road exclusion
    - Bridge height & vehicle weight clearance exclusions
    - Unreachable node returns None
    - Admissible UTM 32643 A* matches Dijkstra optimal cost within 1e-6s
    - Geography KNN snapping & max snap distance rejection
    """
    engine = create_async_engine(POSTGIS_TEST_URL, future=True)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with Session() as db:
        await db.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        await db.execute(text("CREATE EXTENSION IF NOT EXISTS pgrouting"))
        await db.execute(text("DROP TABLE IF EXISTS public.roads CASCADE"))
        await db.execute(text("DROP TABLE IF EXISTS public.road_nodes CASCADE"))

        await db.execute(text("""
            CREATE TABLE public.road_nodes (
                node_id BIGINT PRIMARY KEY,
                location GEOMETRY(Point, 4326) NOT NULL
            )
        """))
        await db.execute(text("CREATE INDEX idx_road_nodes_geography ON public.road_nodes USING GIST ((location::geography))"))

        await db.execute(text("""
            CREATE TABLE public.roads (
                road_id BIGINT PRIMARY KEY,
                name TEXT,
                highway TEXT,
                source BIGINT NOT NULL,
                target BIGINT NOT NULL,
                distance_m DOUBLE PRECISION NOT NULL,
                travel_time_s DOUBLE PRECISION NOT NULL,
                current_travel_time_s DOUBLE PRECISION NOT NULL,
                traffic_multiplier DOUBLE PRECISION DEFAULT 1.0,
                is_oneway BOOLEAN DEFAULT FALSE,
                emergency_contraflow_allowed BOOLEAN DEFAULT FALSE,
                is_emergency_corridor BOOLEAN DEFAULT FALSE,
                is_blocked BOOLEAN DEFAULT FALSE,
                max_height_m DOUBLE PRECISION DEFAULT 4.5,
                max_width_m DOUBLE PRECISION DEFAULT 6.0,
                max_weight_t DOUBLE PRECISION DEFAULT 25.0,
                geom GEOMETRY(LineString, 4326)
            )
        """))

        # Nodes around Hubballi (~15.36N, 75.12E)
        await db.execute(text("""
            INSERT INTO public.road_nodes (node_id, location) VALUES
            (1, ST_SetSRID(ST_MakePoint(75.1200, 15.3600), 4326)),
            (2, ST_SetSRID(ST_MakePoint(75.1240, 15.3600), 4326)),
            (3, ST_SetSRID(ST_MakePoint(75.1280, 15.3600), 4326)),
            (4, ST_SetSRID(ST_MakePoint(75.1240, 15.3640), 4326)),
            (5, ST_SetSRID(ST_MakePoint(75.1350, 15.3700), 4326))
        """))

        # Edges:
        # 101: 1->2 one-way urban street (contraflow allowed), 430m, 40s
        # 102: 2->3 low bridge (max_height 2.6m, max_weight 5.0t), 430m, 35s
        # 103: 1->4 two-way arterial emergency corridor, 600m, 60s (36s for ambulance)
        # 104: 4->3 two-way arterial detour (tall/heavy cleared), 600m, 55s
        # 105: 2->4 blocked road
        await db.execute(text("""
            INSERT INTO public.roads (
                road_id, name, highway, source, target, distance_m, travel_time_s, current_travel_time_s,
                is_oneway, emergency_contraflow_allowed, is_emergency_corridor, is_blocked,
                max_height_m, max_width_m, max_weight_t, geom
            ) VALUES
            (101, 'Urban One-Way', 'secondary', 1, 2, 430, 40, 40, TRUE, TRUE, FALSE, FALSE, 4.5, 6.0, 25.0,
                ST_SetSRID(ST_MakeLine(ST_MakePoint(75.1200, 15.3600), ST_MakePoint(75.1240, 15.3600)), 4326)),
            (102, 'Low Weight Bridge', 'tertiary', 2, 3, 430, 35, 35, FALSE, FALSE, FALSE, FALSE, 2.6, 6.0, 5.0,
                ST_SetSRID(ST_MakeLine(ST_MakePoint(75.1240, 15.3600), ST_MakePoint(75.1280, 15.3600)), 4326)),
            (103, 'Corridor North', 'trunk', 1, 4, 600, 60, 60, FALSE, FALSE, TRUE, FALSE, 5.0, 9.0, 40.0,
                ST_SetSRID(ST_MakeLine(ST_MakePoint(75.1200, 15.3600), ST_MakePoint(75.1240, 15.3640)), 4326)),
            (104, 'Arterial East', 'primary', 4, 3, 600, 55, 55, FALSE, FALSE, FALSE, FALSE, 5.0, 9.0, 40.0,
                ST_SetSRID(ST_MakeLine(ST_MakePoint(75.1240, 15.3640), ST_MakePoint(75.1280, 15.3600)), 4326)),
            (105, 'Closed Road', 'secondary', 2, 4, 440, 20, 20, FALSE, FALSE, FALSE, TRUE, 4.5, 6.0, 25.0,
                ST_SetSRID(ST_MakeLine(ST_MakePoint(75.1240, 15.3600), ST_MakePoint(75.1240, 15.3640)), 4326))
        """))
        await db.commit()

        # 1. Same-node route
        same = await compute_pgrouting_path(db, 1, 1, algorithm="ASTAR", vehicle_mode="AMBULANCE")
        assert same is not None and same["total_distance_meters"] == 0.0 and same["same_node"] is True

        # 2. Reverse one-way: normal vehicle must detour via 2->3->4->1; ambulance can take contraflow 2->1
        rev_norm = await compute_pgrouting_path(db, 2, 1, algorithm="DIJKSTRA", vehicle_mode="NORMAL")
        rev_amb = await compute_pgrouting_path(db, 2, 1, algorithm="DIJKSTRA", vehicle_mode="AMBULANCE")
        assert rev_norm is not None and 101 not in rev_norm["edge_ids"]
        assert rev_amb is not None and rev_amb["edge_ids"] == [101] and rev_amb["contraflow_edges_used"] == 1

        # 3. Low bridge height clearance (3.2m vehicle must avoid edge 102)
        tall = await compute_pgrouting_path(db, 1, 3, algorithm="DIJKSTRA", vehicle_mode="NORMAL", vehicle_height=3.2)
        assert tall is not None and 102 not in tall["edge_ids"] and tall["edge_ids"] == [103, 104]

        # 4. Excessive weight (12t vehicle must avoid 5t bridge edge 102)
        heavy = await compute_pgrouting_path(db, 1, 3, algorithm="DIJKSTRA", vehicle_mode="NORMAL", vehicle_weight=12.0)
        assert heavy is not None and 102 not in heavy["edge_ids"]

        # 5. Blocked road 105 never used
        assert 105 not in tall["edge_ids"]

        # 6. Unreachable destination (node 5 isolated) returns None
        unreachable = await compute_pgrouting_path(db, 1, 5, algorithm="ASTAR", vehicle_mode="AMBULANCE")
        assert unreachable is None

        # 7. A* vs Dijkstra optimality parity
        for mode in ("NORMAL", "AMBULANCE"):
            for s, t in ((1, 3), (3, 1), (2, 1), (1, 4)):
                d = await compute_pgrouting_path(db, s, t, algorithm="DIJKSTRA", vehicle_mode=mode)
                a = await compute_pgrouting_path(db, s, t, algorithm="ASTAR", vehicle_mode=mode)
                assert d is not None and a is not None
                assert abs(d["total_duration_seconds"] - a["total_duration_seconds"]) < 1e-6

        # 8. Snapping threshold enforcement
        snapped = await find_nearest_road_node(db, 15.3601, 75.1201, entity_type="incident")
        assert snapped is not None and snapped[0] == 1
        with pytest.raises(SnapDistanceExceededError):
            await find_nearest_road_node(db, 15.4500, 75.2500, entity_type="incident")

    await engine.dispose()
