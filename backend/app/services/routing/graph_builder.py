"""
Dynamic pgRouting edge-query construction, strict vehicle/algorithm validation,
admissible A* heuristic scaling, and OSM restriction tag parsing.
"""
import math
import re
from typing import Iterable, List, Optional, Tuple

from app.core.config import settings
from app.services.routing.snapping import InvalidRoutingInputError

VALID_ALGORITHMS = frozenset({"DIJKSTRA", "ASTAR"})
VALID_VEHICLE_MODES = frozenset({"NORMAL", "AMBULANCE"})

_FEET_INCHES_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*'\s*([0-9]+(?:\.[0-9]+)?)?\s*\"?$")
_FEET_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*(?:ft|feet)$")
_METERS_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*(?:m|meter|meters|metre|metres)?$")
_KG_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*(?:kg|kilograms?)$")
_TONNES_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*(?:t|tons?|tonnes?)?$")
_NON_NUMERIC_OSM = frozenset({"", "default", "none", "unsigned", "below_default", "no", "unknown"})


def parse_osm_length_m(raw_val: Optional[str]) -> Optional[float]:
    """Safely parse OSM maxheight/maxwidth/width tag values into metres (None if unparseable/unknown)."""
    if raw_val is None:
        return None
    cleaned = str(raw_val).strip().lower()
    if cleaned in _NON_NUMERIC_OSM:
        return None

    m = _FEET_INCHES_RE.match(cleaned)
    if m:
        feet = float(m.group(1))
        inches = float(m.group(2)) if m.group(2) else 0.0
        val = round(feet * 0.3048 + inches * 0.0254, 3)
        return val if 0.0 < val <= 50.0 else None

    m = _FEET_RE.match(cleaned)
    if m:
        val = round(float(m.group(1)) * 0.3048, 3)
        return val if 0.0 < val <= 50.0 else None

    m = _METERS_RE.match(cleaned)
    if m:
        val = float(m.group(1))
        return round(val, 3) if 0.0 < val <= 50.0 else None

    return None


def parse_osm_weight_t(raw_val: Optional[str]) -> Optional[float]:
    """Safely parse OSM maxweight tag values into metric tonnes (None if unparseable/unknown)."""
    if raw_val is None:
        return None
    cleaned = str(raw_val).strip().lower()
    if cleaned in _NON_NUMERIC_OSM:
        return None

    m = _KG_RE.match(cleaned)
    if m:
        val = round(float(m.group(1)) / 1000.0, 3)
        return val if 0.0 < val <= 200.0 else None

    m = _TONNES_RE.match(cleaned)
    if m:
        val = float(m.group(1))
        return round(val, 3) if 0.0 < val <= 200.0 else None

    return None


def parse_osm_oneway(oneway_val: Optional[str], junction_val: Optional[str] = None) -> str:
    """
    Parse OSM directionality tags into canonical states:
    - 'FORWARD' (oneway=yes/1/true or junction=roundabout)
    - 'REVERSE' (oneway=-1/reverse -> geometry and source/target must be reversed on import)
    - 'BIDIRECTIONAL' (oneway=no/0/false/None)
    """
    if junction_val and str(junction_val).strip().lower() == "roundabout":
        return "FORWARD"
    if oneway_val is None:
        return "BIDIRECTIONAL"
    cleaned = str(oneway_val).strip().lower()
    if cleaned in ("-1", "reverse"):
        return "REVERSE"
    if cleaned in ("yes", "1", "true"):
        return "FORWARD"
    return "BIDIRECTIONAL"


def validate_algorithm(algorithm: str) -> str:
    if not isinstance(algorithm, str):
        raise InvalidRoutingInputError("Routing algorithm must be a string ('DIJKSTRA' or 'ASTAR')")
    algo = algorithm.strip().upper()
    if algo not in VALID_ALGORITHMS:
        raise InvalidRoutingInputError(
            f"Unsupported routing algorithm '{algorithm}'. Allowed: {', '.join(sorted(VALID_ALGORITHMS))}"
        )
    return algo


def validate_vehicle_mode(vehicle_mode: str) -> str:
    if not isinstance(vehicle_mode, str):
        raise InvalidRoutingInputError("vehicle_mode must be a string ('NORMAL' or 'AMBULANCE')")
    mode = vehicle_mode.strip().upper()
    if mode not in VALID_VEHICLE_MODES:
        raise InvalidRoutingInputError(
            f"Unsupported vehicle_mode '{vehicle_mode}'. Allowed: {', '.join(sorted(VALID_VEHICLE_MODES))}"
        )
    return mode


def validate_vehicle_dimensions(
    vehicle_height: float,
    vehicle_width: float,
    vehicle_weight: float,
) -> Tuple[float, float, float]:
    try:
        h = float(vehicle_height)
        w = float(vehicle_width)
        wt = float(vehicle_weight)
    except (TypeError, ValueError) as exc:
        raise InvalidRoutingInputError("Vehicle dimensions must be numeric") from exc

    for label, val, upper in (
        ("vehicle_height", h, 20.0),
        ("vehicle_width", w, 15.0),
        ("vehicle_weight", wt, 200.0),
    ):
        if not math.isfinite(val) or val <= 0.0 or val > upper:
            raise InvalidRoutingInputError(
                f"{label} must be a finite positive number <= {upper} (got {val})"
            )
    return h, w, wt


def validate_penalized_edges(penalized_edges: Optional[Iterable[int]]) -> List[int]:
    if not penalized_edges:
        return []
    validated: List[int] = []
    seen = set()
    for edge in penalized_edges:
        if isinstance(edge, bool):
            raise InvalidRoutingInputError("penalized_edges must contain positive integers")
        try:
            eid = int(edge)
        except (TypeError, ValueError) as exc:
            raise InvalidRoutingInputError(f"Invalid edge ID in penalized_edges: {edge!r}") from exc
        if eid <= 0:
            raise InvalidRoutingInputError(f"Edge IDs in penalized_edges must be positive (got {eid})")
        if eid not in seen:
            seen.add(eid)
            validated.append(eid)
    return sorted(validated)


def compute_astar_factor(
    vehicle_mode: str,
    max_speed_kmh: Optional[float] = None,
    corridor_factor: Optional[float] = None,
) -> float:
    """
    Compute an admissible scaling factor (seconds per metre) for pgRouting's
    Euclidean A* heuristic (heuristic := 4) over projected metric coordinates (EPSG:32643).

    For any pair of vertices (u, t):
        h(u) = factor * d_Euclidean_metres(u, t) <= d_road_metres(u, t) / v_max_effective <= true_time_s

    In AMBULANCE mode, emergency corridors multiply edge cost by `corridor_factor` (default 0.6),
    increasing effective max speed by 1 / corridor_factor. Scaling the heuristic by corridor_factor
    guarantees admissibility so A* returns the exact same optimal cost as Dijkstra.
    """
    mode = validate_vehicle_mode(vehicle_mode)
    v_max_kmh = float(max_speed_kmh if max_speed_kmh is not None else settings.ASTAR_MAX_SPEED_KMH)
    c_factor = float(corridor_factor if corridor_factor is not None else settings.EMERGENCY_CORRIDOR_FACTOR)
    if not math.isfinite(v_max_kmh) or v_max_kmh <= 0.0:
        raise InvalidRoutingInputError("max_speed_kmh must be a positive finite number")
    if not math.isfinite(c_factor) or not (0.0 < c_factor <= 1.0):
        raise InvalidRoutingInputError("corridor_factor must be in (0, 1]")

    v_max_mps = v_max_kmh / 3.6
    if mode == "AMBULANCE":
        return c_factor / v_max_mps
    return 1.0 / v_max_mps


def build_edge_sql(
    vehicle_mode: str,
    vehicle_height: float,
    vehicle_width: float,
    vehicle_weight: float,
    penalized_edges: Optional[List[int]] = None,
    include_astar_coords: bool = False,
    strict_clearance: bool = False,
    projected_srid: Optional[int] = None,
) -> str:
    """
    Construct the validated inner SQL edge query passed to pgRouting.

    Key guarantees:
    - Strictly positive, finite edge costs (`current_travel_time_s > 0 AND < 1e9`).
    - Non-null, valid line geometries (`geom IS NOT NULL AND ST_NPoints(geom) >= 2`).
    - Explicit vehicle_mode and clearance validation.
    - When `strict_clearance=True`, unknown/NULL clearance attributes are NOT assumed clear.
    - When `include_astar_coords=True`, x1/y1/x2/y2 are derived from `public.road_nodes`
      (matching graph `source` and `target` vertices directly) and projected to metric
      coordinates (UTM Zone 43N / EPSG:32643) so Euclidean heuristic distances are in metres.
    """
    mode = validate_vehicle_mode(vehicle_mode)
    h, w, wt = validate_vehicle_dimensions(vehicle_height, vehicle_width, vehicle_weight)
    clean_penalties = validate_penalized_edges(penalized_edges)
    is_amb = mode == "AMBULANCE"
    c_factor = float(settings.EMERGENCY_CORRIDOR_FACTOR)
    cf_penalty = float(settings.CONTRAFLOW_PENALTY_FACTOR)
    srid = int(projected_srid if projected_srid is not None else settings.ASTAR_PROJECTED_SRID)

    base_cost = (
        f"CASE WHEN r.is_emergency_corridor THEN r.current_travel_time_s * {c_factor} ELSE r.current_travel_time_s END"
        if is_amb
        else "r.current_travel_time_s"
    )

    if clean_penalties:
        ids_csv = ",".join(str(e) for e in clean_penalties)
        cost_expr = f"(CASE WHEN r.road_id IN ({ids_csv}) THEN ({base_cost}) * 2.5 ELSE ({base_cost}) END)"
    else:
        cost_expr = f"({base_cost})"

    if is_amb:
        rev_expr = (
            f"CASE "
            f"WHEN NOT r.is_oneway THEN {cost_expr} "
            f"WHEN r.emergency_contraflow_allowed THEN ({cost_expr}) * {cf_penalty} "
            f"ELSE -1 END"
        )
    else:
        rev_expr = f"CASE WHEN r.is_oneway THEN -1 ELSE {cost_expr} END"

    if strict_clearance:
        clearance_clause = (
            f"AND r.max_height_m IS NOT NULL AND r.max_height_m >= {h} "
            f"AND r.max_width_m IS NOT NULL AND r.max_width_m >= {w} "
            f"AND r.max_weight_t IS NOT NULL AND r.max_weight_t >= {wt}"
        )
    else:
        clearance_clause = (
            f"AND COALESCE(r.max_height_m, 4.5) >= {h} "
            f"AND COALESCE(r.max_width_m, 6.0) >= {w} "
            f"AND COALESCE(r.max_weight_t, 25.0) >= {wt}"
        )

    if include_astar_coords:
        coords_cols = (
            f", ST_X(ST_Transform(s.location, {srid})) AS x1, "
            f"ST_Y(ST_Transform(s.location, {srid})) AS y1, "
            f"ST_X(ST_Transform(t.location, {srid})) AS x2, "
            f"ST_Y(ST_Transform(t.location, {srid})) AS y2"
        )
        from_clause = (
            "FROM public.roads r "
            "JOIN public.road_nodes s ON s.node_id = r.source "
            "JOIN public.road_nodes t ON t.node_id = r.target"
        )
        node_guard = "AND s.location IS NOT NULL AND t.location IS NOT NULL "
    else:
        coords_cols = ""
        from_clause = "FROM public.roads r"
        node_guard = ""

    return (
        f"SELECT r.road_id AS id, r.source, r.target, "
        f"{cost_expr} AS cost, {rev_expr} AS reverse_cost{coords_cols} "
        f"{from_clause} "
        f"WHERE NOT r.is_blocked "
        f"AND r.geom IS NOT NULL "
        f"AND ST_NPoints(r.geom) >= 2 "
        f"AND r.source IS NOT NULL AND r.target IS NOT NULL "
        f"AND r.current_travel_time_s > 0 AND r.current_travel_time_s < 1000000000 "
        f"{node_guard}"
        f"{clearance_clause}"
    )
