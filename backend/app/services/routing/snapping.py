"""
Nearest road-node snapping with consistent spherical geography KNN metric
and configurable maximum snapping distance thresholds.
"""
import math
from typing import Optional, Tuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings


class InvalidRoutingInputError(ValueError):
    """Raised when routing parameters (coordinates, algorithm, vehicle specs) are invalid."""


class SnapDistanceExceededError(ValueError):
    """Raised when a coordinate is farther from the road network than permitted."""

    def __init__(self, distance_m: float, max_distance_m: float, entity_type: str = "location"):
        self.distance_m = distance_m
        self.max_distance_m = max_distance_m
        self.entity_type = entity_type
        super().__init__(
            f"{entity_type.capitalize()} is {distance_m:.1f}m from the nearest road node "
            f"(maximum permitted: {max_distance_m:.1f}m)"
        )


def validate_coordinates(lat: float, lon: float) -> Tuple[float, float]:
    """Validate that latitude and longitude are finite WGS 84 values."""
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError) as exc:
        raise InvalidRoutingInputError("Latitude and longitude must be numeric") from exc

    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        raise InvalidRoutingInputError("Latitude and longitude must be finite numbers")
    if not (-90.0 <= lat_f <= 90.0):
        raise InvalidRoutingInputError(f"Latitude {lat_f} out of valid range [-90, 90]")
    if not (-180.0 <= lon_f <= 180.0):
        raise InvalidRoutingInputError(f"Longitude {lon_f} out of valid range [-180, 180]")
    return lat_f, lon_f


def resolve_max_snap_distance(entity_type: str = "default", override_m: Optional[float] = None) -> float:
    """Resolve configurable maximum snapping distance in metres for a given entity type."""
    if override_m is not None:
        val = float(override_m)
        if not math.isfinite(val) or val <= 0:
            raise InvalidRoutingInputError("max_distance_m must be a positive finite number")
        return val

    mapping = {
        "incident": settings.MAX_SNAP_DISTANCE_INCIDENT_M,
        "ambulance": settings.MAX_SNAP_DISTANCE_AMBULANCE_M,
        "hospital": settings.MAX_SNAP_DISTANCE_HOSPITAL_M,
        "default": settings.MAX_SNAP_DISTANCE_DEFAULT_M,
    }
    return float(mapping.get(entity_type.lower(), settings.MAX_SNAP_DISTANCE_DEFAULT_M))


async def find_nearest_road_node(
    db: AsyncSession,
    lat: float,
    lon: float,
    *,
    max_distance_m: Optional[float] = None,
    entity_type: str = "default",
    enforce_max_distance: bool = True,
) -> Optional[Tuple[int, float]]:
    """
    PostGIS geography KNN (<->) lookup for the closest vertex in public.road_nodes.
    Ordering and distance both use spherical ::geography semantics so the selected
    vertex is guaranteed to match the returned metric distance.
    """
    lat_f, lon_f = validate_coordinates(lat, lon)
    threshold_m = resolve_max_snap_distance(entity_type, max_distance_m)

    res = await db.execute(
        text("""
            SELECT node_id,
                   ST_Distance(
                       location::geography,
                       ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography
                   ) AS dist_m
            FROM public.road_nodes
            WHERE location IS NOT NULL
            ORDER BY location::geography <-> ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography
            LIMIT 1
        """),
        {"lat": lat_f, "lon": lon_f},
    )
    row = res.fetchone()
    if not row:
        return None

    node_id = int(row[0])
    dist_m = float(row[1])

    if enforce_max_distance and dist_m > threshold_m:
        raise SnapDistanceExceededError(dist_m, threshold_m, entity_type=entity_type)

    return node_id, dist_m
