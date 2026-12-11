"""
Core pgRouting shortest-path execution (Dijkstra, admissible metric A*, and
batch many-to-one / one-to-many routing) over the PostGIS road network.
"""
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.services.routing.geometry import reconstruct_route_geometry
from app.services.routing.graph_builder import (
    build_edge_sql,
    compute_astar_factor,
    validate_algorithm,
    validate_vehicle_dimensions,
    validate_vehicle_mode,
)
from app.services.routing.snapping import InvalidRoutingInputError


async def _fetch_node_coordinates(db: AsyncSession, node_id: int) -> Optional[Tuple[float, float]]:
    res = await db.execute(
        text(
            "SELECT ST_Y(location) AS lat, ST_X(location) AS lon "
            "FROM public.road_nodes WHERE node_id = :nid AND location IS NOT NULL"
        ),
        {"nid": int(node_id)},
    )
    row = res.mappings().first()
    if not row or row["lat"] is None or row["lon"] is None:
        return None
    return float(row["lat"]), float(row["lon"])


async def compute_pgrouting_path(
    db: AsyncSession,
    start_node: int,
    end_node: int,
    algorithm: str = "DIJKSTRA",
    vehicle_mode: str = "AMBULANCE",
    vehicle_height: float = 2.4,
    vehicle_width: float = 2.2,
    vehicle_weight: float = 3.5,
    penalized_edges: Optional[List[int]] = None,
    strict_clearance: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Execute pgRouting pgr_dijkstra or admissible-metric pgr_astar and return
    validated road geometry, separated physical vs simulated-priority travel times,
    and explicit cost-model metadata.
    """
    algo = validate_algorithm(algorithm)
    vmode = validate_vehicle_mode(vehicle_mode)
    vh, vw, vwt = validate_vehicle_dimensions(vehicle_height, vehicle_width, vehicle_weight)

    try:
        start_id = int(start_node)
        end_id = int(end_node)
    except (TypeError, ValueError) as exc:
        raise InvalidRoutingInputError("start_node and end_node must be integers") from exc

    astar_factor = compute_astar_factor(vmode)
    cost_model = {
        "algorithm": algo,
        "vehicle_mode": vmode,
        "cost_unit": "seconds",
        "is_simulated_priority": vmode == "AMBULANCE",
        "emergency_corridor_factor": settings.EMERGENCY_CORRIDOR_FACTOR if vmode == "AMBULANCE" else 1.0,
        "contraflow_penalty_factor": settings.CONTRAFLOW_PENALTY_FACTOR if vmode == "AMBULANCE" else None,
        "strict_clearance": bool(strict_clearance),
        "astar_heuristic": (
            {
                "pgrouting_heuristic_id": 4,
                "name": "Euclidean (projected metric)",
                "projected_srid": settings.ASTAR_PROJECTED_SRID,
                "max_speed_kmh_bound": settings.ASTAR_MAX_SPEED_KMH,
                "factor_s_per_m": round(astar_factor, 8),
                "admissible": True,
            }
            if algo == "ASTAR"
            else None
        ),
    }

    # Handle identical origin & destination explicitly (pgRouting returns edge = -1)
    if start_id == end_id:
        node_pt = await _fetch_node_coordinates(db, start_id)
        if node_pt is None:
            return None
        lat, lon = node_pt
        return {
            "algorithm": algo,
            "vehicle_mode": vmode,
            "start_node": start_id,
            "end_node": end_id,
            "same_node": True,
            "edge_count": 0,
            "edge_ids": [],
            "total_distance_meters": 0.0,
            "total_distance_km": 0.0,
            "total_duration_seconds": 0.0,
            "physical_duration_seconds": 0.0,
            "simulated_priority_duration_seconds": 0.0,
            "is_simulated_priority": vmode == "AMBULANCE",
            "eta_minutes": 0.0,
            "contraflow_edges_used": 0,
            "corridor_edges_used": 0,
            "geometry_valid": True,
            "geometry_gaps": 0,
            "null_geometry_edges": 0,
            "road_summary": [],
            "cost_model": cost_model,
            "coordinates": [[lat, lon]],
            "geojson": {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[lon, lat], [lon, lat]]},
                "properties": {
                    "algorithm": algo,
                    "vehicle_mode": vmode,
                    "distance_km": 0.0,
                    "eta_minutes": 0.0,
                    "physical_duration_seconds": 0.0,
                    "simulated_priority_duration_seconds": 0.0,
                    "contraflow_edges_used": 0,
                    "same_node": True,
                },
            },
        }

    edge_sql = build_edge_sql(
        vehicle_mode=vmode,
        vehicle_height=vh,
        vehicle_width=vw,
        vehicle_weight=vwt,
        penalized_edges=penalized_edges,
        include_astar_coords=(algo == "ASTAR"),
        strict_clearance=strict_clearance,
    )

    if algo == "ASTAR":
        pgr_call = (
            "pgr_astar("
            "CAST(:edge_sql AS text), "
            "CAST(:start_node AS bigint), "
            "CAST(:end_node AS bigint), "
            "directed := true, "
            "heuristic := 4, "
            "factor := CAST(:astar_factor AS double precision)"
            ")"
        )
    else:
        pgr_call = (
            "pgr_dijkstra("
            "CAST(:edge_sql AS text), "
            "CAST(:start_node AS bigint), "
            "CAST(:end_node AS bigint), "
            "directed := true"
            ")"
        )

    query = text(f"""
        SELECT
            d.seq,
            d.node,
            d.edge,
            d.cost AS step_time_s,
            r.source,
            r.target,
            r.name,
            r.highway,
            r.distance_m,
            r.current_travel_time_s AS physical_step_time_s,
            r.is_oneway,
            r.emergency_contraflow_allowed,
            r.is_emergency_corridor,
            r.traffic_multiplier,
            ST_AsGeoJSON(
                CASE WHEN d.node = r.source THEN r.geom ELSE ST_Reverse(r.geom) END
            ) AS geom_json
        FROM {pgr_call} d
        JOIN public.roads r ON r.road_id = d.edge
        WHERE d.edge > 0
        ORDER BY d.seq
    """)

    params: Dict[str, Any] = {
        "edge_sql": edge_sql,
        "start_node": start_id,
        "end_node": end_id,
    }
    if algo == "ASTAR":
        params["astar_factor"] = astar_factor

    res = await db.execute(query, params)
    rows = res.mappings().all()
    if not rows:
        return None

    geom_info = reconstruct_route_geometry(rows)
    edge_ids: List[int] = []
    road_names: List[str] = []
    total_dist_m = 0.0
    total_time_s = 0.0
    physical_time_s = 0.0
    contraflow_count = 0
    corridor_count = 0

    for row in rows:
        edge_ids.append(int(row["edge"]))
        total_dist_m += float(row["distance_m"] or 0.0)
        step_cost = float(row["step_time_s"] or 0.0)
        total_time_s += step_cost
        phys_step = row.get("physical_step_time_s")
        physical_time_s += float(phys_step if phys_step is not None else step_cost)

        traversed_reverse = int(row["node"]) != int(row["source"])
        if traversed_reverse and row["is_oneway"]:
            contraflow_count += 1
        if row["is_emergency_corridor"]:
            corridor_count += 1

        rname = row["name"] or f"{row['highway'] or 'road'} segment"
        if not road_names or road_names[-1] != rname:
            road_names.append(rname)

    return {
        "algorithm": algo,
        "vehicle_mode": vmode,
        "start_node": start_id,
        "end_node": end_id,
        "same_node": False,
        "edge_count": len(edge_ids),
        "edge_ids": edge_ids,
        "total_distance_meters": round(total_dist_m, 1),
        "total_distance_km": round(total_dist_m / 1000.0, 2),
        "total_duration_seconds": round(total_time_s, 3),
        "physical_duration_seconds": round(physical_time_s, 3),
        "simulated_priority_duration_seconds": round(total_time_s, 3),
        "is_simulated_priority": vmode == "AMBULANCE",
        "eta_minutes": round(total_time_s / 60.0, 1),
        "contraflow_edges_used": contraflow_count,
        "corridor_edges_used": corridor_count,
        "geometry_valid": geom_info["geometry_valid"],
        "geometry_gaps": geom_info["geometry_gaps"],
        "null_geometry_edges": geom_info["null_geometry_edges"],
        "road_summary": road_names[:12],
        "cost_model": cost_model,
        "coordinates": geom_info["coordinates"],
        "geojson": {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": geom_info["geojson_coords"]},
            "properties": {
                "algorithm": algo,
                "vehicle_mode": vmode,
                "distance_km": round(total_dist_m / 1000.0, 2),
                "eta_minutes": round(total_time_s / 60.0, 1),
                "physical_duration_seconds": round(physical_time_s, 3),
                "simulated_priority_duration_seconds": round(total_time_s, 3),
                "contraflow_edges_used": contraflow_count,
                "geometry_valid": geom_info["geometry_valid"],
            },
        },
    }


async def compute_batch_network_costs(
    db: AsyncSession,
    start_nodes: Iterable[int],
    end_nodes: Iterable[int],
    *,
    vehicle_mode: str = "AMBULANCE",
    vehicle_height: float = 2.4,
    vehicle_width: float = 2.2,
    vehicle_weight: float = 3.5,
    strict_clearance: bool = False,
) -> Dict[Tuple[int, int], Dict[str, float]]:
    """
    Compute many-to-many / many-to-one / one-to-many shortest-path costs in ONE
    pgRouting graph construction using pgr_dijkstraCost.
    Eliminates repeated graph loading when ranking fleets or candidate hospitals
    that share identical physical vehicle clearance profiles.
    """
    starts = sorted({int(s) for s in start_nodes if s is not None})
    ends = sorted({int(e) for e in end_nodes if e is not None})
    if not starts or not ends:
        return {}

    vmode = validate_vehicle_mode(vehicle_mode)
    vh, vw, vwt = validate_vehicle_dimensions(vehicle_height, vehicle_width, vehicle_weight)

    results: Dict[Tuple[int, int], Dict[str, float]] = {}
    for s in starts:
        if s in ends:
            results[(s, s)] = {"total_duration_seconds": 0.0}

    edge_sql = build_edge_sql(
        vehicle_mode=vmode,
        vehicle_height=vh,
        vehicle_width=vw,
        vehicle_weight=vwt,
        include_astar_coords=False,
        strict_clearance=strict_clearance,
    )

    query = text("""
        SELECT start_vid, end_vid, agg_cost
        FROM pgr_dijkstraCost(
            CAST(:edge_sql AS text),
            CAST(:starts AS bigint[]),
            CAST(:ends AS bigint[]),
            directed := true
        )
    """)
    res = await db.execute(query, {"edge_sql": edge_sql, "starts": starts, "ends": ends})
    for row in res.mappings().all():
        sv = int(row["start_vid"])
        ev = int(row["end_vid"])
        results[(sv, ev)] = {"total_duration_seconds": round(float(row["agg_cost"] or 0.0), 3)}
    return results
