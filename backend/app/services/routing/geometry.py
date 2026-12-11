"""
Route geometry reconstruction with null-geometry handling and
segment-endpoint continuity validation.
"""
import json
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in metres between two WGS 84 points."""
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _extract_linestring_points(geom_json: Any) -> Optional[List[Tuple[float, float]]]:
    """Parse GeoJSON LineString/MultiLineString into [(lon, lat), ...] or None if invalid."""
    if not geom_json:
        return None
    try:
        g = json.loads(geom_json) if isinstance(geom_json, str) else geom_json
    except (TypeError, ValueError):
        return None
    if not isinstance(g, dict):
        return None

    gtype = g.get("type")
    raw_coords = g.get("coordinates")
    if not raw_coords:
        return None

    pts: List[Tuple[float, float]] = []
    if gtype == "LineString":
        for pt in raw_coords:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                lon, lat = float(pt[0]), float(pt[1])
                if math.isfinite(lon) and math.isfinite(lat):
                    pts.append((lon, lat))
    elif gtype == "MultiLineString":
        for part in raw_coords:
            if not isinstance(part, (list, tuple)):
                continue
            for pt in part:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    lon, lat = float(pt[0]), float(pt[1])
                    if math.isfinite(lon) and math.isfinite(lat):
                        pts.append((lon, lat))
    else:
        return None

    return pts if len(pts) >= 2 else None


def reconstruct_route_geometry(
    rows: Sequence[Mapping[str, Any]],
    continuity_tolerance_m: float = 2.0,
) -> Dict[str, Any]:
    """
    Reconstruct ordered Leaflet ([lat, lon]) and GeoJSON ([lon, lat]) coordinates
    from pgRouting edge rows without blindly assuming endpoint equality.

    - Skips null/malformed geometries cleanly while counting them in `null_geometry_edges`.
    - Deduplicates the first point of a subsequent edge ONLY if its distance from the
      previous edge's endpoint is within `continuity_tolerance_m`.
    - Preserves genuine topological gaps and records them in `geometry_gaps`.
    """
    leaflet_coords: List[List[float]] = []
    geojson_coords: List[List[float]] = []
    geometry_gaps = 0
    null_geometry_edges = 0

    for row in rows:
        pts = _extract_linestring_points(row.get("geom_json"))
        if not pts:
            null_geometry_edges += 1
            continue

        start_idx = 0
        if leaflet_coords:
            prev_lat, prev_lon = leaflet_coords[-1]
            first_lon, first_lat = pts[0]
            gap_m = haversine_m(prev_lat, prev_lon, first_lat, first_lon)
            if gap_m <= continuity_tolerance_m:
                start_idx = 1
            else:
                geometry_gaps += 1

        for lon, lat in pts[start_idx:]:
            leaflet_coords.append([lat, lon])
            geojson_coords.append([lon, lat])

    return {
        "coordinates": leaflet_coords,
        "geojson_coords": geojson_coords,
        "geometry_gaps": geometry_gaps,
        "null_geometry_edges": null_geometry_edges,
        "geometry_valid": (geometry_gaps == 0 and null_geometry_edges == 0),
    }
