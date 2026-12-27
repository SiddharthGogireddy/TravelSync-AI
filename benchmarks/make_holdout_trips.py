"""
Generates benchmarks/trips_holdout.json: 50 NEW simulated trips on NEW made-up place data
(benchmarks/fixtures/cities_holdout.json), seeded, with the same rules and a similar mix as
the development set (benchmarks/trips.json). Every label and reason is derived from facts
(price tables and place data) before any planner run.

    python -m benchmarks.make_holdout_trips
"""

import json
import random
from pathlib import Path

from benchmarks import trip_facts as F

SEED = 20270101
HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "cities_holdout.json"
OUT = HERE / "trips_holdout.json"

STATE = {"Hyderabad": "Telangana", "Bengaluru": "Karnataka", "Goa": "Goa", "Mysuru": "Karnataka", "Jaipur": "Rajasthan",
         "Chennai": "Tamil Nadu", "Mumbai": "Maharashtra", "Kochi": "Kerala", "Udaipur": "Rajasthan", "Pune": "Maharashtra",
         "Delhi": "Delhi"}
COASTAL = {"Goa", "Chennai", "Mumbai", "Kochi"}
NAMES = ["Asha", "Ravi", "Meera", "Kabir"]
INTERESTS = [["History", "Culture"], ["Food", "Shopping"], ["Nature", "Photography"], ["Religion", "History"], ["Beaches", "Food"]]
MODES = ["car", "car", "train", "bus", "flight"]
TIERS = ["Budget", "Medium", "Medium", "Luxury"]
PACES = ["Relaxed", "Balanced", "Balanced", "Fast"]
# Name-only words: they never match a category or OpenTripMap kind under the whole-word rule.
NAME_WORDS = ["Kitchen", "Corner", "Tiffin", "Bazaar", "Gate", "Tower", "Stepwell", "Arch", "Hall"]
# Category words (match OpenTripMap kinds); several places in each category lack the word in their name.
CATEGORY_WORDS = [("museum", "Museums", False), ("religion", "Religion", False), ("garden", "Gardens", False),
                  ("beach", "Beaches", True)]


def main():
    cities = json.loads(FIXTURES.read_text(encoding="utf-8"))["cities"]
    rng = random.Random(SEED)
    trips = []

    def pick_days(lo=1, hi=7):
        return rng.choice([d for d in [1, 2, 2, 2, 2, 3, 3, 3, 4, 5, 6, 7] if lo <= d <= hi])

    def travelers(n=None, tiers=None, pace=None):
        n = n or rng.choice([1, 1, 2, 2, 2, 3, 4])
        pace = pace or rng.choice(PACES)
        return [{"name": NAMES[i], "interests": rng.choice(INTERESTS),
                 "budget": (tiers or [rng.choice(TIERS)])[i % len(tiers or [1])] if tiers else rng.choice(TIERS),
                 "pace": pace} for i in range(n)]

    def route(dst=None, coastal=False):
        options = sorted(COASTAL) if coastal else sorted(cities)
        dst = dst or rng.choice(options)
        src = rng.choice([c for c in sorted(cities) if c != dst])
        return src, dst

    def add(tid, difficulty, src, dst, days, trav, mode, constraints, reason, mandatory=None, category=False):
        limit_types = {
            "budget": constraints.get("max_budget"),
            "distance": constraints.get("max_daily_distance_km"),
            "min_attractions": constraints.get("min_attractions_per_day"),
            "must_visit": constraints.get("must_visit_locations") or mandatory,
            "fixed_day_must_visit": mandatory,
            "avoid_name": (not category) and constraints.get("locations_to_avoid"),
            "avoid_category": category,
        }
        trips.append({
            "id": tid, "difficulty": difficulty,
            "expected": "impossible" if difficulty == "impossible" else "possible",
            "reason": reason,
            "limit_types": sorted(k for k, v in limit_types.items() if v),
            "request": {
                "source": f"{src}, {STATE[src]}, India", "destination": f"{dst}, {STATE[dst]}, India",
                "days": days, "travelers": trav, "mandatory_visits": mandatory or [], "travel_mode": mode,
                "constraints": constraints,
            },
        })

    def name_with_word(city, words):
        for p in rng.sample(F.places(cities, city), len(F.places(cities, city))):
            for w in words:
                if w.lower() in p["name"].lower().split():
                    return p["name"], w
        return None, None

    # ---------------- EASY (15) ----------------
    for i in range(1, 16):
        src, dst = route()
        days, trav, mode = pick_days(1, 6), travelers(), rng.choice(MODES)
        c, bits = {}, []
        for extra in rng.sample(["must", "avoid", "distance", "min"], rng.choice([1, 1, 2])):
            if extra == "must":
                c["must_visit_locations"] = [rng.choice(F.places(cities, dst))["name"]]
                bits.append("must-visit place exists in the data")
            elif extra == "avoid":
                _, word = name_with_word(dst, NAME_WORDS)
                c["locations_to_avoid"] = [word]
                bits.append(f"'{word}' is a name-only word, which the planner already filters")
            elif extra == "distance":
                c["max_daily_distance_km"] = 120.0
                span = max(F.km(a, b) for a in F.places(cities, dst) for b in F.places(cities, dst))
                assert 4 * span < 120
                bits.append(f"120 km/day exceeds 4 legs across the whole {span:.1f} km city area")
            elif F.PACE[trav[0]["pace"]] > 1:
                c["min_attractions_per_day"] = rng.randint(1, F.PACE[trav[0]["pace"]] - 1)
                bits.append(f"minimum {c['min_attractions_per_day']}/day is below the pace limit of {F.PACE[trav[0]['pace']]}")
        fc = F.full_cost(cities, dst, days, trav, mode, c.get("min_attractions_per_day", 0), c.get("locations_to_avoid", ()))
        c["max_budget"] = float(round(fc * 2, -2))
        add(f"HE{i:02d}", "easy", src, dst, days, trav, mode, c,
            "; ".join([f"budget cap INR {c['max_budget']:,.0f} is about twice the expected cost (INR {fc:,})"] + bits) + ".")

    # ---------------- HARD (25) ----------------
    n = 0

    def tid():
        nonlocal n
        n += 1
        return f"HH{n:02d}"

    def hard_budget(dst, days, trav, mode, extra=None):
        c = dict(extra or {})
        per = c.get("min_attractions_per_day") or 1
        lo = F.floor_cost(days, trav, mode, per)
        fc = F.full_cost(cities, dst, days, trav, mode, c.get("min_attractions_per_day", 0), c.get("locations_to_avoid", ()))
        cap = float(round(lo + (fc - lo) * rng.uniform(0.4, 0.6), -2))
        if not (lo <= cap < fc):
            return None, None
        c["max_budget"] = cap
        return c, (f"budget cap INR {cap:,.0f} is below the expected cost (INR {fc:,}) but above the cheapest valid "
                   f"plan (all Budget tier, {per} stop(s)/day = INR {lo:,})")

    while n < 5:  # budget only
        src, dst = route()
        days, mode = pick_days(1, 5), rng.choice(MODES)
        trav = travelers(tiers=[rng.choice(["Medium", "Luxury"])])
        c, r = hard_budget(dst, days, trav, mode)
        if c:
            add(tid(), "hard", src, dst, days, trav, mode, c, r + ".")

    while n < 11:  # distance (+ minimum)
        src, dst = route()
        days, trav, mode = pick_days(1, 4), travelers(), rng.choice(MODES)
        limit = float(rng.choice([4, 5, 6, 7, 8, 9]))
        minimum = rng.choice([None, None, 2, 3, 4])
        k = minimum or F.PACE[trav[0]["pace"]]
        groups, _ = F.groups_within(cities, dst, k, limit)
        if groups < days:
            continue
        c = {"max_daily_distance_km": limit}
        if minimum:
            c["min_attractions_per_day"] = minimum
        r = f"the data has at least {groups} separate groups of {k} places within {limit:g} km each (need {days})"
        if not minimum:
            r = "one stop per day always meets a distance limit; also " + r
        add(tid(), "hard", src, dst, days, trav, mode, c, r + ".")

    while n < 14:  # minimum above the pace limit
        src, dst = route()
        days, mode = pick_days(1, 4), rng.choice(MODES)
        trav = travelers(pace=rng.choice(["Relaxed", "Balanced"]))
        minimum = F.PACE[trav[0]["pace"]] + rng.randint(1, 2)
        total = len(F.places(cities, dst))
        if minimum * days > total:
            continue
        add(tid(), "hard", src, dst, days, trav, mode, {"min_attractions_per_day": minimum},
            f"minimum {minimum}/day x {days} days = {minimum * days} stops, and the data has {total} places.")

    while n < 17:  # fixed-day must-visits
        src, dst = route()
        days, trav, mode = pick_days(2, 4), travelers(), rng.choice(MODES)
        must = rng.choice(F.places(cities, dst))["name"]
        day = rng.randint(1, days)
        c = {"must_visit_locations": [must]}
        r = f"'{must}' exists in the data and day {day} is within the trip"
        if rng.random() < 0.5:
            groups, has_must = F.groups_within(cities, dst, 1, 15.0, must=must)
            c["max_daily_distance_km"] = 15.0
            r += "; one stop per day meets 15 km"
        add(tid(), "hard", src, dst, days, trav, mode, c, r + ".", mandatory=[{"name": must, "day": day}])

    while n < 21:  # category avoids
        word, label, coastal_only = CATEGORY_WORDS[(n - 17) % len(CATEGORY_WORDS)]
        src, dst = route(coastal=coastal_only)
        days, trav, mode = pick_days(1, 4), travelers(), rng.choice(MODES)
        left, need = len(F.places(cities, dst, (word,))), days * F.PACE[trav[0]["pace"]]
        in_cat = [p for p in F.places(cities, dst) if p not in F.places(cities, dst, (word,))]
        unnamed = [p for p in in_cat if word not in p["name"].lower()]
        if left < need or not unnamed:
            continue
        add(tid(), "hard", src, dst, days, trav, mode, {"locations_to_avoid": [word]},
            f"avoids the '{label}' category: {left} places outside it remain, enough for {need} stops. "
            f"{len(unnamed)} '{label}' place(s) don't have '{word}' in their name.", category=True)

    while n < 25:  # combinations
        src, dst = route()
        days, mode = pick_days(1, 4), rng.choice(MODES)
        trav = travelers(tiers=[rng.choice(["Medium", "Luxury"]), rng.choice(TIERS)])
        kind = n - 21
        if kind == 0:
            must = rng.choice(F.places(cities, dst))["name"]
            c, r = hard_budget(dst, days, trav, mode, {"must_visit_locations": [must]})
            if c:
                add(tid(), "hard", src, dst, days, trav, mode, c, r + f"; '{must}' exists in the data.")
        elif kind == 1:
            c, r = hard_budget(dst, days, trav, mode, {"max_daily_distance_km": 8.0})
            if c:
                add(tid(), "hard", src, dst, days, trav, mode, c, r + "; one stop per day meets 8 km.")
        elif kind == 2:
            _, word = name_with_word(dst, NAME_WORDS)
            c, r = hard_budget(dst, days, trav, mode, {"min_attractions_per_day": 3, "locations_to_avoid": [word]})
            left = len(F.places(cities, dst, (word,)))
            if c and left >= 3 * days:
                add(tid(), "hard", src, dst, days, trav, mode, c, r + f"; {left} places without '{word}' cover 3/day.")
        else:
            must = rng.choice(F.places(cities, dst))["name"]
            groups, has_must = F.groups_within(cities, dst, 3, 6.0, must=must)
            if has_must and groups >= days:
                add(tid(), "hard", src, dst, days, trav, mode,
                    {"max_daily_distance_km": 6.0, "min_attractions_per_day": 3, "must_visit_locations": [must]},
                    f"the data has at least {groups} separate groups of 3 places within 6 km each (need {days}), "
                    f"including one with '{must}'.")

    # ---------------- IMPOSSIBLE (10) ----------------
    x = 0

    def xid():
        nonlocal x
        x += 1
        return f"HX{x:02d}"

    while x < 3:  # budget below the cheapest valid plan
        src, dst = route()
        days, trav, mode = pick_days(1, 5), travelers(), rng.choice(MODES)
        lo = F.floor_cost(days, trav, mode, 1)
        cap = int(round(lo * rng.uniform(0.2, 0.6), -2))
        add(xid(), "impossible", src, dst, days, trav, mode, {"max_budget": float(cap)},
            f"cheapest valid plan (all Budget tier, 1 stop/day, {mode}) costs INR {lo:,}, above the INR {cap:,} cap.")

    while x < 5:  # must-visit contains an avoided word
        src, dst = route()
        days, trav, mode = pick_days(1, 3), travelers(), rng.choice(MODES)
        name, word = name_with_word(dst, ["Fort", "Temple", "Garden", "Museum", "Beach"])
        if not name:
            continue
        add(xid(), "impossible", src, dst, days, trav, mode,
            {"must_visit_locations": [name], "locations_to_avoid": [word.lower()]},
            f"must-visit '{name}' contains the avoided word '{word.lower()}'.")

    while x < 7:  # more stops required than places exist
        src, dst = route()
        days, trav, mode = rng.choice([6, 7]), travelers(), rng.choice(MODES)
        total = len(F.places(cities, dst))
        minimum = -(-(total + 1) // days)
        if minimum > 10:
            continue
        add(xid(), "impossible", src, dst, days, trav, mode, {"min_attractions_per_day": minimum},
            f"minimum {minimum}/day x {days} days = {minimum * days} stops, but the data has only {total} places.")

    while x < 9:  # distance limit below the closest pair of places
        src, dst = route()
        days, trav, mode = pick_days(1, 3), travelers(), rng.choice(MODES)
        sep = F.min_separation(cities, dst)
        minimum = rng.choice([2, 3])
        limit = round(sep * (minimum - 1) * 0.6, 2)
        add(xid(), "impossible", src, dst, days, trav, mode,
            {"max_daily_distance_km": limit, "min_attractions_per_day": minimum},
            f"{minimum} stops a day need {minimum - 1} leg(s) of at least {sep:.2f} km each "
            f"({sep * (minimum - 1):.2f} km), above the {limit} km limit.")

    src, dst = route()
    days, trav, mode = pick_days(1, 3), travelers(), rng.choice(MODES)
    add(xid(), "impossible", src, dst, days, trav, mode, {"must_visit_locations": ["Hidden Lagoon Steps"]},
        "'Hidden Lagoon Steps' is not in the place data, so it can only be added at an unverified location.")

    assert len(trips) == 50, len(trips)
    OUT.write_text(json.dumps({
        "_notice": (f"50 NEW simulated trips (holdout, seed {SEED}) on made-up data "
                    f"benchmarks/fixtures/cities_holdout.json. Labels and reasons were derived from facts before any run."),
        "seed": SEED,
        "fixtures": "fixtures/cities_holdout.json",
        "trips": trips,
    }, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {OUT} ({len(trips)} trips)")


if __name__ == "__main__":
    main()
