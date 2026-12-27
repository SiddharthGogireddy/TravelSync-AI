"""
Facts used to label simulated trips as possible or impossible BEFORE any planner run.

Only the made-up place data and the price tables are used; the planner is never called.
"""

import math
from typing import Dict, List, Optional, Tuple

from backend.services.planner.budget_constants import (
    ACTIVITY_COST, EMERGENCY_PERCENT, FOOD_COST, HOTEL_COST, TRANSPORT_COST,
)
from benchmarks.checker import avoided_by

PACE = {"Relaxed": 3, "Balanced": 4, "Fast": 5}


def km(a: Dict, b: Dict) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.atan2(math.sqrt(h), math.sqrt(1 - h))


def cost(tiers: List[str], days: int, mode: str, stops: int) -> int:
    n = len(tiers)
    sub = 0
    for t in tiers:
        sub += HOTEL_COST[t] * days + FOOD_COST[t] * days + round(ACTIVITY_COST[t] * stops / n) + TRANSPORT_COST[mode] * days
    return sub + round(sub * EMERGENCY_PERCENT)


def places(cities, city: str, avoid=()) -> List[Dict]:
    out = []
    for p in cities[city]["places"]:
        category = p["kinds"].split(",")[0].replace("_", " ").title()
        if avoid and avoided_by(p["name"], category, p["kinds"], list(avoid)):
            continue
        out.append({"name": p["name"], "kinds": p["kinds"], **p["point"]})
    return out


def stops_planned(cities, city: str, days: int, pace: str, min_attr: int = 0, avoid=()) -> int:
    n = len(places(cities, city, avoid))
    per = max(1, min(PACE[pace], -(-n // days)))
    per = max(per, min_attr or 0)
    return min(n, per * days)


def full_cost(cities, city, days, travelers, mode, min_attr=0, avoid=()) -> int:
    return cost([t["budget"] for t in travelers], days, mode,
                stops_planned(cities, city, days, travelers[0]["pace"], min_attr, avoid))


def floor_cost(days, travelers, mode, per_day) -> int:
    return cost(["Budget"] * len(travelers), days, mode, per_day * days)


def min_separation(cities, city) -> float:
    pts = places(cities, city)
    return min(km(a, b) for i, a in enumerate(pts) for b in pts[i + 1:])


def groups_within(cities, city: str, k: int, limit: float, avoid=(), must: Optional[str] = None) -> Tuple[int, Optional[bool]]:
    """Greedy count of disjoint k-stop groups whose path is <= limit km (a proven lower bound)."""
    pool = places(cities, city, avoid)

    def best_chain(start, pool):
        chain, rest, total = [start], [p for p in pool if p is not start], 0.0
        while len(chain) < k and rest:
            nxt = min(rest, key=lambda p: km(chain[-1], p))
            total += km(chain[-1], nxt)
            chain.append(nxt)
            rest.remove(nxt)
        return (total, chain) if len(chain) == k else (None, None)

    count, has_must = 0, None
    if must:
        m = next((p for p in pool if p["name"] == must), None)
        has_must = False
        if m is not None:
            t, ch = best_chain(m, pool)
            has_must = t is not None and t <= limit
            if has_must:
                count += 1
                pool = [p for p in pool if p not in ch]
    while True:
        best = None
        for s in pool:
            t, ch = best_chain(s, pool)
            if t is not None and t <= limit and (best is None or t < best[0]):
                best = (t, ch)
        if best is None:
            break
        count += 1
        pool = [p for p in pool if p not in best[1]]
    return count, has_must
