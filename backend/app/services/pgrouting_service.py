"""
Backwards-compatible facade for the PostGIS + pgRouting routing service.
Delegates to the modular `app.services.routing` package.
"""
from app.services.routing.algorithms import (
    compute_batch_network_costs,
    compute_pgrouting_path,
)
from app.services.routing.graph_builder import (
    build_edge_sql as _build_edge_sql,
    compute_astar_factor,
    parse_osm_length_m,
    parse_osm_oneway,
    parse_osm_weight_t,
)
from app.services.routing.snapping import (
    InvalidRoutingInputError,
    SnapDistanceExceededError,
    find_nearest_road_node,
)

__all__ = [
    "InvalidRoutingInputError",
    "SnapDistanceExceededError",
    "find_nearest_road_node",
    "_build_edge_sql",
    "compute_astar_factor",
    "compute_pgrouting_path",
    "compute_batch_network_costs",
    "parse_osm_length_m",
    "parse_osm_weight_t",
    "parse_osm_oneway",
]
