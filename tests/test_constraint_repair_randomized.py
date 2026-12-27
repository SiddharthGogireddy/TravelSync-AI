"""
Randomized test for constraint repair: 200 random trips (seed 20261227) run through
repair_plan directly, on MADE-UP places. Whatever the repair does, its output must keep
these invariants, checked here independently of the repair's own code:

- every stop's travel_from_previous_km matches the real distance from the previous stop,
- arrival times never go backwards within a day,
- no must-visit that was in the plan is lost or moved off its fixed day,
- no stop appears twice in the trip.
"""

import math
import os
import random
import sys

sys.path.insert(0, os.path.abspath("."))

from backend.services.planner.constraint_repair import repair_plan
from tests.test_constraint_repair import budget_fn_for, place, timed, traveler

SEED = 20261227
TRIPS = 200
WORDS = ["Amber", "Banyan", "Cedar", "Coral", "Garnet", "Ivory", "Jasmine", "Lotus", "Mango", "Opal", "Pearl",
         "Saffron", "Teak", "Velvet"]
KINDS = [("Temple", "religion,hindu_temples"), ("Museum", "museums,cultural"), ("Garden", "gardens_and_parks,natural"),
         ("Beach", "beaches,natural"), ("Fort", "fortifications,historic"), ("Mall", "malls,shops"),
         ("Kitchen", "foods,restaurants"), ("Viewpoint", "view_points,natural")]
AVOID_WORDS = ["temple", "museum", "garden", "beach", "fort", "mall", "religion", "shops", "casino"]


def _km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.atan2(math.sqrt(h), math.sqrt(1 - h))


def _clock(label):
    hhmm, period = str(label).split()
    h, m = (int(x) for x in hhmm.split(":"))
    return (h % 12 + (12 if period.upper() == "PM" else 0)) * 60 + m


def _random_trip(rng, index):
    names = rng.sample([f"{w} {k}" for w in WORDS for k, _ in KINDS], rng.randint(8, 30))
    pool = []
    for name in names:
        kind = next(kd for k, kd in KINDS if name.endswith(k))
        pool.append(place(name, rng.uniform(-12, 12), rng.uniform(-12, 12), score=rng.randint(1, 10),
                          category=name.split()[-1], kinds=kind))
    days = rng.randint(1, 5)
    per = rng.randint(1, 4)
    used = rng.sample(pool, min(len(pool), days * per))
    schedule = {str(d + 1): used[d * per:(d + 1) * per] for d in range(days)}
    schedule = {d: ps for d, ps in schedule.items() if ps} or {"1": [pool[0]]}
    days = len(schedule)

    in_plan = [p["name"] for ps in schedule.values() for p in ps]
    constraints = {}
    if rng.random() < 0.6:
        constraints["max_daily_distance_km"] = round(rng.uniform(0.5, 30), 1)
    if rng.random() < 0.5:
        constraints["min_attractions_per_day"] = rng.randint(1, 6)
    if rng.random() < 0.5:
        constraints["max_budget"] = float(rng.choice([2000, 10000, 20000, 40000, 80000, 200000]))
    if rng.random() < 0.5:
        constraints["locations_to_avoid"] = rng.sample(AVOID_WORDS, rng.randint(1, 2))
    mandatory = []
    if rng.random() < 0.6:
        musts = rng.sample(in_plan, min(len(in_plan), rng.randint(1, 2)))
        constraints["must_visit_locations"] = musts
        for name in musts:
            day = next(d for d, ps in schedule.items() if any(p["name"] == name for p in ps))
            # Sometimes the fixed day is a different day, as when weather replanning moved it.
            fixed = rng.choice(list(schedule)) if rng.random() < 0.3 else day
            mandatory.append({"name": name, "day": int(fixed)} if rng.random() < 0.7 else {"name": name})
    travelers = [traveler(f"T{i}", rng.choice(["Budget", "Medium", "Luxury"]), "Fast") for i in range(rng.randint(1, 3))]
    candidates = [p for p in pool if p["name"] not in in_plan]
    return {"schedule": schedule, "constraints": constraints, "mandatory": mandatory, "travelers": travelers,
            "candidates": candidates, "days": days, "id": index}


def _must_status(schedule, mandatory, must_names):
    present, on_day = set(), set()
    fixed = {m["name"]: str(m["day"]) for m in mandatory if m.get("day")}
    for d, ps in schedule.items():
        for p in ps:
            if p["name"] in must_names:
                present.add(p["name"])
                if fixed.get(p["name"]) == d:
                    on_day.add(p["name"])
    return present, on_day


def test_repair_keeps_invariants_on_200_random_trips():
    rng = random.Random(SEED)
    failures = []
    for i in range(TRIPS):
        trip = _random_trip(rng, i)
        before = timed(trip["schedule"])
        must_names = set(trip["constraints"].get("must_visit_locations") or [])
        present_before, on_day_before = _must_status(before, trip["mandatory"], must_names)

        result = repair_plan(
            before, trip["constraints"], mandatory_visits=trip["mandatory"], candidates=trip["candidates"],
            travelers=trip["travelers"], travel_mode="car", weather=[], budget_fn=budget_fn_for(trip["days"]),
            pace="Fast", days=trip["days"],
        )
        after = result["day_schedule"]
        problems = []

        for d, ps in after.items():
            last = None
            for j, p in enumerate(ps):
                got = p.get("travel_from_previous_km")
                if j == 0:
                    if got:
                        problems.append(f"Day {d}: first stop {p['name']} has {got} km")
                else:
                    actual = _km(ps[j - 1], p)
                    if got is None or abs(got - actual) > 0.011:
                        if not (actual <= 0.05 and not got):
                            problems.append(f"Day {d}: {p['name']} says {got} km, actual {actual:.2f} km")
                if not p.get("arrival_time"):
                    problems.append(f"Day {d}: {p['name']} has no arrival time")
                    continue
                t = _clock(p["arrival_time"])
                if last is not None and t < last:
                    problems.append(f"Day {d}: {p['name']} arrives {p['arrival_time']} before the previous stop")
                last = t

        names = [p["name"].strip().lower() for ps in after.values() for p in ps]
        dups = sorted({n for n in names if names.count(n) > 1})
        if dups:
            problems.append(f"duplicate stops: {dups}")

        present_after, on_day_after = _must_status(after, trip["mandatory"], must_names)
        if present_before - present_after:
            problems.append(f"lost must-visits: {sorted(present_before - present_after)}")
        if on_day_before - on_day_after:
            problems.append(f"must-visits moved off their fixed day: {sorted(on_day_before - on_day_after)}")

        if problems:
            failures.append(f"trip {i} {trip['constraints']}: " + "; ".join(problems))

    assert not failures, f"{len(failures)} of {TRIPS} trips broke an invariant:\n" + "\n".join(failures[:20])
