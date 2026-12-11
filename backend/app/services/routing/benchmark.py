"""
Controlled Dijkstra vs A* benchmark harness for PostGIS + pgRouting.
Measures route cost, physical distance, execution time (mean, p50, p95),
edge count, and optimality parity across origin-destination pairs.
"""
import math
import statistics
import time
from typing import Any, Dict, List, Sequence, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.routing.algorithms import compute_pgrouting_path


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return ordered[int(k)]
    return ordered[f] * (c - k) + ordered[c] * (k - f)


async def benchmark_dijkstra_vs_astar(
    db: AsyncSession,
    od_pairs: Sequence[Tuple[int, int]],
    *,
    vehicle_mode: str = "AMBULANCE",
    vehicle_height: float = 2.4,
    vehicle_width: float = 2.2,
    vehicle_weight: float = 3.5,
    cost_tolerance_s: float = 1e-3,
) -> Dict[str, Any]:
    """
    Execute identical route queries using Dijkstra (baseline) and A* (metric UTM 32643
    admissible Euclidean heuristic), comparing optimality and measured execution latency.
    """
    pair_results: List[Dict[str, Any]] = []
    dijkstra_times_ms: List[float] = []
    astar_times_ms: List[float] = []
    optimal_matches = 0
    comparable_pairs = 0

    for start_node, end_node in od_pairs:
        t0 = time.perf_counter()
        d_route = await compute_pgrouting_path(
            db,
            start_node,
            end_node,
            algorithm="DIJKSTRA",
            vehicle_mode=vehicle_mode,
            vehicle_height=vehicle_height,
            vehicle_width=vehicle_width,
            vehicle_weight=vehicle_weight,
        )
        d_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        a_route = await compute_pgrouting_path(
            db,
            start_node,
            end_node,
            algorithm="ASTAR",
            vehicle_mode=vehicle_mode,
            vehicle_height=vehicle_height,
            vehicle_width=vehicle_width,
            vehicle_weight=vehicle_weight,
        )
        a_ms = (time.perf_counter() - t1) * 1000.0

        dijkstra_times_ms.append(d_ms)
        astar_times_ms.append(a_ms)

        cost_diff = None
        is_optimal = (d_route is None and a_route is None)
        if d_route is not None and a_route is not None:
            comparable_pairs += 1
            cost_diff = abs(d_route["total_duration_seconds"] - a_route["total_duration_seconds"])
            is_optimal = cost_diff <= cost_tolerance_s
            if is_optimal:
                optimal_matches += 1
        elif d_route is None and a_route is None:
            comparable_pairs += 1
            optimal_matches += 1

        pair_results.append({
            "start_node": int(start_node),
            "end_node": int(end_node),
            "dijkstra_ms": round(d_ms, 2),
            "astar_ms": round(a_ms, 2),
            "speedup_ratio": round(d_ms / a_ms, 3) if a_ms > 0 else None,
            "dijkstra_cost_s": d_route["total_duration_seconds"] if d_route else None,
            "astar_cost_s": a_route["total_duration_seconds"] if a_route else None,
            "cost_diff_s": round(cost_diff, 6) if cost_diff is not None else None,
            "dijkstra_distance_m": d_route["total_distance_meters"] if d_route else None,
            "astar_distance_m": a_route["total_distance_meters"] if a_route else None,
            "dijkstra_edges": d_route["edge_count"] if d_route else None,
            "astar_edges": a_route["edge_count"] if a_route else None,
            "optimality_verified": is_optimal,
        })

    return {
        "vehicle_mode": vehicle_mode,
        "vehicle_specs": {
            "height_m": vehicle_height,
            "width_m": vehicle_width,
            "weight_t": vehicle_weight,
        },
        "total_pairs": len(od_pairs),
        "comparable_pairs": comparable_pairs,
        "optimal_matches": optimal_matches,
        "optimality_pass_rate": round(optimal_matches / comparable_pairs, 4) if comparable_pairs else 1.0,
        "dijkstra_latency_ms": {
            "mean": round(statistics.mean(dijkstra_times_ms), 2) if dijkstra_times_ms else 0.0,
            "p50": round(_percentile(dijkstra_times_ms, 50), 2),
            "p95": round(_percentile(dijkstra_times_ms, 95), 2),
        },
        "astar_latency_ms": {
            "mean": round(statistics.mean(astar_times_ms), 2) if astar_times_ms else 0.0,
            "p50": round(_percentile(astar_times_ms, 50), 2),
            "p95": round(_percentile(astar_times_ms, 95), 2),
        },
        "pairs": pair_results,
    }
