"""
Independent checker for planner output.

Uses only the saved trip, the original request, the made-up place data and the price
tables in budget_constants. It does not use constraint_repair, repair_log or
evaluate_constraints_satisfaction, and it measures distances from coordinates itself.

Outcome per trip:
  "pass"       every check passed
  "unverified" every check passed, but a must-visit sits at a location that is not in the
               place data (a placeholder); counted separately, never as a pass
  "fail"       at least one check failed
"""

import math
import re
from typing import Any, Dict, List, Optional

from backend.services.planner.budget_constants import (
    ACTIVITY_COST, EMERGENCY_PERCENT, FOOD_COST, HOTEL_COST, TRANSPORT_COST,
)

DIST_TOL_KM = 0.011
LIMIT_TOL_KM = 0.01


def _norm(s: Any) -> str:
    return str(s or "").strip().lower()


# Avoid rule (whole words, simple plurals) over name, category and every raw OpenTripMap kind.
# Written independently of backend/services/planner/constraint_engine.py on purpose.
def _base(word: str) -> str:
    for suffix, repl, min_len in (("ies", "y", 5), ("ches", "ch", 5), ("shes", "sh", 5), ("sses", "ss", 5),
                                  ("xes", "x", 5), ("zes", "z", 5)):
        if len(word) >= min_len and word.endswith(suffix):
            return word[: -len(suffix)] + repl
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _words(text: Any) -> List[str]:
    return [_base(w) for w in re.findall(r"[a-z0-9]+", str(text or "").lower())]


def avoided_by(name: Any, category: Any, kinds: Any, keywords: List[str]) -> Optional[str]:
    fields = [_words(name), _words(category)] + [_words(k) for k in str(kinds or "").split(",") if k.strip()]
    for kw in keywords:
        phrase = _words(kw)
        n = len(phrase)
        if n and any(f[i:i + n] == phrase for f in fields for i in range(len(f) - n + 1)):
            return kw
    return None


def _km(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (float(a["lat"]), float(a["lon"]), float(b["lat"]), float(b["lon"])))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.atan2(math.sqrt(h), math.sqrt(1 - h))


def _has_coords(p: Dict[str, Any]) -> bool:
    try:
        return p.get("lat") is not None and p.get("lon") is not None and not (float(p["lat"]) == 0 and float(p["lon"]) == 0)
    except (TypeError, ValueError):
        return False


def _clock(label: str) -> int:
    hhmm, period = str(label).split()
    h, m = (int(x) for x in hhmm.split(":"))
    return (h % 12 + (12 if period.upper() == "PM" else 0)) * 60 + m


def expected_cost(travelers: List[Dict[str, Any]], days: int, mode: str, stops: int) -> int:
    """Price-table cost for a plan, written independently of calculate_budget."""
    n = max(1, len(travelers))
    days = max(1, int(days))
    per_person_transport = TRANSPORT_COST.get(str(mode).lower().strip(), 1000) * days
    subtotal = 0
    for t in travelers or [{"budget": "Medium"}]:
        tier = t.get("budget", "Medium")
        subtotal += HOTEL_COST.get(t.get("hotel_tier") or tier, 2500) * days
        subtotal += FOOD_COST.get(t.get("food_tier") or tier, 800) * days
        subtotal += round(ACTIVITY_COST.get(t.get("activity_tier") or tier, 700) * stops / n)
        subtotal += per_person_transport
    return subtotal + round(subtotal * EMERGENCY_PERCENT)


def lowered_tiers(request_travelers, saved_travelers) -> List[str]:
    order = {"budget": 0, "medium": 1, "luxury": 2}
    out = []
    for req, saved in zip(request_travelers, saved_travelers):
        picked = _norm(req.get("budget"))
        for field, label in (("hotel_tier", "Hotel"), ("food_tier", "Food"), ("activity_tier", "Activities")):
            now = _norm(saved.get(field) or saved.get("budget"))
            if now in order and picked in order and order[now] < order[picked]:
                out.append(f"{label}: {req.get('budget')} to {saved.get(field)} ({req.get('name')})")
    return out


def opening_hours_violations(schedule) -> List[str]:
    out = []
    for day, places in schedule.items():
        for p in places:
            oh = p.get("opening_hours") or {}
            outside = p.get("is_open_on_arrival") is False
            if not outside and oh and p.get("arrival_time") and p.get("departure_time"):
                start, end = _clock(p["arrival_time"]), _clock(p["departure_time"])
                if end < start:
                    end += 1440
                outside = start < oh.get("opens_minute", 0) or end > oh.get("closes_minute", 1440)
            if outside:
                out.append(f"Day {day}: {p.get('name')} ({p.get('time_window')}, open {oh.get('display', '?')})")
    return out


def check_trip(trip: Dict[str, Any], request: Dict[str, Any], city_places: List[Dict[str, Any]]) -> Dict[str, Any]:
    schedule = trip.get("day_schedule") or {}
    constraints = request.get("constraints") or {}
    checks: Dict[str, Dict[str, Any]] = {}
    known_names = {_norm(p["name"]) for p in city_places}
    kinds_by_name = {_norm(p["name"]): p.get("kinds", "") for p in city_places}

    def record(name, problems):
        checks[name] = {"ok": not problems, "problems": problems}

    stops = [(day, p) for day, places in schedule.items() for p in places]

    # Daily distance limit (real distance between consecutive stops)
    limit = constraints.get("max_daily_distance_km")
    if limit:
        problems = []
        for day, places in schedule.items():
            km = sum(_km(places[i - 1], places[i]) for i in range(1, len(places))
                     if _has_coords(places[i - 1]) and _has_coords(places[i]))
            if km > limit + LIMIT_TOL_KM:
                problems.append(f"Day {day} travels {km:.2f} km (limit {limit} km)")
        record("distance", problems)

    # Budget limit and honest cost
    saved_cost = (trip.get("budget") or {}).get("estimated_cost")
    recomputed = expected_cost(trip.get("travelers") or [], trip.get("days", 1), trip.get("travel_mode", "car"), len(stops))
    record("cost_matches_plan", [] if saved_cost == recomputed else
           [f"saved cost INR {saved_cost} but the plan prices to INR {recomputed}"])
    cap = constraints.get("max_budget")
    if cap:
        record("budget", [] if recomputed <= cap else [f"plan costs INR {recomputed:,} (limit INR {cap:,.0f})"])

    # Minimum attractions per day
    minimum = constraints.get("min_attractions_per_day")
    if minimum:
        record("min_attractions", [f"Day {d} has {len(p)} stops (minimum {minimum})"
                                   for d, p in schedule.items() if len(p) < minimum])

    # Avoided places: an avoided word (whole word, plurals allowed) in the name, category or any raw kind
    avoid = [a for a in (constraints.get("locations_to_avoid") or constraints.get("avoided_locations") or []) if str(a).strip()]
    if avoid:
        problems = []
        for d, p in stops:
            kw = avoided_by(p.get("name"), p.get("category"), kinds_by_name.get(_norm(p.get("name")), ""), avoid)
            if kw:
                problems.append(f"Day {d}: {p.get('name')} [{p.get('category')}] matches avoided '{kw}'")
        record("avoided", problems)

    # Must-visits: none lost, fixed days respected, locations verified
    must = list(constraints.get("must_visit_locations") or constraints.get("must_visit") or [])
    fixed = {}
    for mv in request.get("mandatory_visits") or []:
        if mv.get("name") and mv["name"] not in must:
            must.append(mv["name"])
        if mv.get("day"):
            fixed[_norm(mv["name"])] = str(mv["day"])
    unverified = []
    if must:
        problems = []
        for m in must:
            hits = [(d, p) for d, p in stops if _norm(m) in _norm(p.get("name"))]
            if not hits:
                problems.append(f"must-visit '{m}' is missing")
                continue
            want_day = fixed.get(_norm(m))
            if want_day and not any(d == want_day for d, _ in hits):
                problems.append(f"must-visit '{m}' is not on Day {want_day}")
            if not any(_norm(p.get("name")) in known_names for _, p in hits):
                unverified.append(f"'{m}' (Day {hits[0][0]}) is not a known place")
        record("must_visit", problems)

    # Distances match the actual previous stop
    problems = []
    for day, places in schedule.items():
        for i, p in enumerate(places):
            got = p.get("travel_from_previous_km")
            if i == 0:
                if got:
                    problems.append(f"Day {day}: first stop {p.get('name')} has {got} km")
                continue
            prev = places[i - 1]
            if _has_coords(prev) and _has_coords(p):
                actual = round(_km(prev, p), 2)
                if actual <= 0.05:
                    actual = None
            else:
                actual = None
            if (got is None) != (actual is None) or (got is not None and abs(got - actual) > DIST_TOL_KM):
                problems.append(f"Day {day}: {p.get('name')} says {got} km from {prev.get('name')}, actual {actual} km")
    record("distances_match", problems)

    # Arrival times in order (a late-evening -> after-midnight step is allowed)
    problems = []
    for day, places in schedule.items():
        last = None
        for p in places:
            if not p.get("arrival_time"):
                problems.append(f"Day {day}: {p.get('name')} has no arrival time")
                continue
            t = _clock(p["arrival_time"])
            if last is not None and t < last:
                if last >= 18 * 60 and t < 6 * 60:
                    t += 1440
                else:
                    problems.append(f"Day {day}: {p.get('name')} arrives {p['arrival_time']} before the previous stop")
            last = t
    record("time_order", problems)

    # Duplicate stops
    seen, dups = set(), []
    for d, p in stops:
        key = _norm(p.get("name"))
        if key in seen:
            dups.append(f"'{p.get('name')}' appears more than once (Day {d})")
        seen.add(key)
    record("no_duplicates", dups)

    failed = [k for k, v in checks.items() if not v["ok"]]
    outcome = "fail" if failed else ("unverified" if unverified else "pass")
    return {
        "outcome": outcome,
        "failed_checks": failed,
        "checks": checks,
        "unverified": unverified,
        "opening_hours_violations": opening_hours_violations(schedule),
        "stops": len(stops),
        "cost": recomputed,
    }
