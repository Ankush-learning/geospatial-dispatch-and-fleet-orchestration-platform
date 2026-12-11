"""
CLI script to benchmark pgRouting Dijkstra vs admissible-metric A* on the
configured PostGIS metropolitan road network (emergency_db / public).

Usage:
    cd backend
    python scripts/benchmark_routing.py --pairs 20 --mode AMBULANCE
"""
import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import text

from app.core.database import AsyncSessionLocal
from app.services.routing.benchmark import benchmark_dijkstra_vs_astar


async def _sample_connected_pairs(limit: int):
    async with AsyncSessionLocal() as db:
        res = await db.execute(
            text("""
                SELECT node_id
                FROM public.road_nodes
                WHERE location IS NOT NULL
                ORDER BY random()
                LIMIT :n
            """),
            {"n": limit * 2},
        )
        nodes = [int(r[0]) for r in res.fetchall()]
        return [(nodes[i], nodes[i + 1]) for i in range(0, len(nodes) - 1, 2)]


async def main():
    parser = argparse.ArgumentParser(description="Benchmark pgRouting Dijkstra vs admissible A*")
    parser.add_argument("--pairs", type=int, default=15, help="Number of random OD pairs to benchmark")
    parser.add_argument("--mode", choices=["AMBULANCE", "NORMAL"], default="AMBULANCE")
    parser.add_argument("--height", type=float, default=2.4)
    parser.add_argument("--width", type=float, default=2.2)
    parser.add_argument("--weight", type=float, default=3.5)
    parser.add_argument("--output", type=str, default="", help="Optional path to write JSON report")
    args = parser.parse_args()

    pairs = await _sample_connected_pairs(args.pairs)
    if not pairs:
        print("No road nodes found in public.road_nodes.")
        return

    async with AsyncSessionLocal() as db:
        report = await benchmark_dijkstra_vs_astar(
            db,
            pairs,
            vehicle_mode=args.mode,
            vehicle_height=args.height,
            vehicle_width=args.width,
            vehicle_weight=args.weight,
        )

    formatted = json.dumps(report, indent=2)
    print(formatted)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(formatted)


if __name__ == "__main__":
    asyncio.run(main())
