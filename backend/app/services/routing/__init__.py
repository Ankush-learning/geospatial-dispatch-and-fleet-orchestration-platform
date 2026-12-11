"""Modular geospatial routing subsystem backed by PostGIS and pgRouting."""
from app.services.routing.snapping import (
    InvalidRoutingInputError,
    SnapDistanceExceededError,
    find_nearest_road_node,
    resolve_max_snap_distance,
    validate_coordinates,
)
from app.services.routing.graph_builder import (
    build_edge_sql,
    compute_astar_factor,
    parse_osm_length_m,
    parse_osm_oneway,
    parse_osm_weight_t,
    validate_algorithm,
    validate_penalized_edges,
    validate_vehicle_dimensions,
    validate_vehicle_mode,
)
from app.services.routing.geometry import haversine_m, reconstruct_route_geometry
from app.services.routing.algorithms import compute_batch_network_costs, compute_pgrouting_path

__all__ = [
    "InvalidRoutingInputError",
    "SnapDistanceExceededError",
    "find_nearest_road_node",
    "resolve_max_snap_distance",
    "validate_coordinates",
    "build_edge_sql",
    "compute_astar_factor",
    "parse_osm_length_m",
    "parse_osm_oneway",
    "parse_osm_weight_t",
    "validate_algorithm",
    "validate_penalized_edges",
    "validate_vehicle_dimensions",
    "validate_vehicle_mode",
    "haversine_m",
    "reconstruct_route_geometry",
    "compute_pgrouting_path",
    "compute_batch_network_costs",
]
