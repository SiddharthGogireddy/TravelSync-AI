"""
Deterministic constraint repair for single-destination itineraries.

The planner builds a schedule first and only then checks it against the user's
planning constraints. This module closes that loop: it checks the plan with
evaluate_constraints_satisfaction(), fixes one problem, re-checks, and repeats.

Rules:
- Plans are compared in priority order: avoided places, must-visits, minimum
  attractions per day, daily distance, budget. A change is kept only if the
  highest-priority problem it changes gets better (lower ones may get worse).
- Must-visit places are never removed, and must-visits with a fixed day are
  never moved to another day.
- Every changed day has its travel distances recalculated and is re-timed with
  the opening-hours scheduler. A change is rejected if it leaves more stops on
  that day outside their opening hours than before.
- Budget is always recalculated through the supplied budget function
  (calculate_budget); totals are never edited directly.
- Plain code only; no LLM calls.
"""

import copy
from itertools import permutations
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.services.planner.budget_engine import get_budget_rules
from backend.services.planner.constraint_engine import (
    avoid_match,
    evaluate_constraints_satisfaction,
    filter_avoided_locations,
    get_avoid_keywords,
    is_must_visit_name,
)
from backend.services.planner.distance import haversine
from backend.services.planner.opening_hours_scheduler import apply_opening_hours_to_schedule
from backend.services.planner.weather_planner import classify_weather_condition, is_outdoor_place

TIER_ORDER = ["Budget", "Medium", "Luxury"]
# (budget_rules key, traveler override field, label shown to the user)
TIER_CATEGORIES = [
    ("hotel", "hotel_tier", "Hotel"),
    ("food", "food_tier", "Food"),
    ("activity", "activity_tier", "Activities"),
]
PACE_LIMITS = {"Relaxed": 3, "Balanced": 4, "Fast": 5}  # same limits as trip_optimizer
NEARBY_KM = 5.0  # same cluster radius trip_optimizer uses for "nearby"
MAX_CANDIDATES = 25
BRUTE_FORCE_MAX_STOPS = 7

PRIORITY = ["avoided", "must_visit", "min_attractions", "distance", "budget"]
PROBLEM_LABELS = {
    "avoided": "Avoided places",
    "must_visit": "Must-visit places",
    "min_attractions": "Minimum attractions per day",
    "distance": "Daily travel distance",
    "budget": "Budget",
}
UNVERIFIED_PENALTY = 0.5  # an unverified placeholder is better than missing, but not fully fixed
EPS = 1e-6


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _canonical_tier(value: Any) -> Optional[str]:
    v = _norm(value)
    for tier in TIER_ORDER:
        if tier.lower() == v:
            return tier
    return None


def _has_coords(place: Dict[str, Any]) -> bool:
    lat, lon = place.get("lat"), place.get("lon")
    if lat is None or lon is None:
        return False
    try:
        return not (float(lat) == 0 and float(lon) == 0)
    except (TypeError, ValueError):
        return False


def _km(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    return haversine(float(a["lat"]), float(a["lon"]), float(b["lat"]), float(b["lon"]))


def _path_km(places: List[Dict[str, Any]]) -> float:
    total = 0.0
    for i in range(1, len(places)):
        if _has_coords(places[i - 1]) and _has_coords(places[i]):
            total += _km(places[i - 1], places[i])
    return total


def recalculate_day_distances(places: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Recomputes travel_from_previous_km in order, using trip_optimizer's convention."""
    for i, place in enumerate(places):
        if i == 0:
            place["travel_from_previous_km"] = 0.0
        elif _has_coords(places[i - 1]) and _has_coords(place):
            place["travel_from_previous_km"] = round(_km(places[i - 1], place), 2)
        else:
            place["travel_from_previous_km"] = None
    return places


def _best_insert(places: List[Dict[str, Any]], new_place: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Inserts new_place at the position that adds the least travel."""
    best, best_km = None, None
    for pos in range(len(places) + 1):
        trial = places[:pos] + [new_place] + places[pos:]
        km = _path_km(trial)
        if best_km is None or km < best_km - EPS:
            best, best_km = trial, km
    return best if best is not None else [new_place]


def _shortest_order(places: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Shortest visiting order: exhaustive for small days, nearest-neighbour otherwise."""
    if len(places) <= 2:
        return list(places)
    if len(places) <= BRUTE_FORCE_MAX_STOPS:
        return list(min(permutations(places), key=_path_km))
    best = None
    for start in range(len(places)):
        remaining = places[:start] + places[start + 1:]
        order = [places[start]]
        while remaining:
            last = order[-1]
            nxt = min(
                remaining,
                key=lambda p: _km(last, p) if _has_coords(last) and _has_coords(p) else float("inf"),
            )
            order.append(nxt)
            remaining.remove(nxt)
        if best is None or _path_km(order) < _path_km(best) - EPS:
            best = order
    return best


def _importance(place: Dict[str, Any]) -> Tuple[float, float]:
    return (place.get("score", 0) or 0, place.get("match_count", 0) or 0)


# ---------------------------------------------------------------------------
# Repair context
# ---------------------------------------------------------------------------

class _Context:
    def __init__(self, constraints, mandatory_visits, candidates, travel_mode, weather, budget_fn, pace):
        self.constraints = constraints or {}
        self.max_km = self.constraints.get("max_daily_distance_km")
        self.max_budget = self.constraints.get("max_budget")
        self.min_attr = self.constraints.get("min_attractions_per_day") or 0
        self.min_per_day = self.min_attr if self.min_attr else 1
        self.day_cap = max(PACE_LIMITS.get(pace, 4), self.min_attr)
        self.travel_mode = travel_mode
        self.budget_fn = budget_fn
        self.rejected = 0  # trial changes refused by the hard rules (opening hours, must-visits)
        self.mandatory_for_eval = list(mandatory_visits or [])

        self.avoid = get_avoid_keywords(self.constraints)

        # Must-visit names and their fixed day (if any), matching evaluate_constraints_satisfaction.
        self.must_names: List[str] = []
        self.must_days: Dict[str, Optional[str]] = {}
        raw_must = self.constraints.get("must_visit_locations") or self.constraints.get("must_visit") or []
        for name in raw_must:
            self._add_must(name, None)
        for visit in self.mandatory_for_eval:
            name = visit.get("name") if isinstance(visit, dict) else getattr(visit, "name", None)
            day = visit.get("day") if isinstance(visit, dict) else getattr(visit, "day", None)
            self._add_must(name, day)

        named = [c for c in (candidates or []) if c.get("name")]
        # Every real place, avoided or not: a must-visit is looked up here (must-visits win).
        self.all_places = [c for c in named if _has_coords(c)]
        allowed, _ = filter_avoided_locations(named, self.avoid)
        self.pool = [c for c in allowed if _has_coords(c)]
        self.pool_names = {_norm(c.get("name")) for c in (candidates or [])}

        self.severe_days = set()
        for idx, day_weather in enumerate(weather or []):
            try:
                _, is_severe, _ = classify_weather_condition(day_weather)
            except Exception:
                is_severe = False
            if is_severe:
                self.severe_days.add(str(idx + 1))

    def _add_must(self, name, day):
        key = _norm(name)
        if not key:
            return
        if key not in self.must_days:
            self.must_names.append(str(name).strip())
            self.must_days[key] = str(day) if day else None
        elif day and not self.must_days[key]:
            self.must_days[key] = str(day)

    @property
    def active(self) -> bool:
        return bool(self.max_km or self.max_budget or self.min_attr or self.avoid or self.must_names)

    def fixed_day_for(self, place: Dict[str, Any]) -> Optional[str]:
        name = _norm(place.get("name"))
        return next((day for key, day in self.must_days.items() if day and key in name), None)

    def is_must(self, place: Dict[str, Any]) -> bool:
        return is_must_visit_name(place.get("name"), self.must_names)

    def is_avoided(self, place: Dict[str, Any]) -> bool:
        # The shared rule also used by the place filter and evaluate_constraints_satisfaction.
        return avoid_match(place, self.avoid) is not None

    def suitable_for_day(self, cand: Dict[str, Any], day: str, used: set) -> bool:
        if _norm(cand.get("name")) in used:
            return False
        if day in self.severe_days and is_outdoor_place(cand):
            return False
        return True

    def nearby_candidates(self, day_places, day, used, require_nearby=True):
        """Unused, suitable pool places ordered by distance to the day's stops."""
        anchors = [p for p in day_places if _has_coords(p)]
        scored = []
        for cand in self.pool:
            if not self.suitable_for_day(cand, day, used):
                continue
            d = min((_km(a, cand) for a in anchors), default=0.0)
            if require_nearby and anchors and d > NEARBY_KM:
                continue
            scored.append((d, -(cand.get("score", 0) or 0), cand))
        scored.sort(key=lambda t: (t[0], t[1]))
        return [copy.deepcopy(c) for _, _, c in scored[:MAX_CANDIDATES]]


# ---------------------------------------------------------------------------
# Assessment
# ---------------------------------------------------------------------------

def _used_names(schedule) -> set:
    return {_norm(p.get("name")) for places in schedule.values() for p in places}


def _assess(ctx: _Context, state: Dict[str, Any]) -> Dict[str, Any]:
    schedule = state["schedule"]
    budget = ctx.budget_fn(schedule, state["travelers"])
    analysis = evaluate_constraints_satisfaction(
        schedule, budget, ctx.constraints, mandatory_visits=ctx.mandatory_for_eval
    )
    details = analysis.get("details", {})

    # A must-visit that matches an avoided word is a conflict, not a fixable avoided place: must-visits win.
    avoided_stops = sum(1 for places in schedule.values() for p in places if ctx.is_avoided(p) and not ctx.is_must(p))
    conflicts = [
        (day, p.get("name"), avoid_match(p, ctx.avoid))
        for day, places in schedule.items()
        for p in places
        if ctx.is_avoided(p) and ctx.is_must(p)
    ]
    missing = list(details.get("must_visit_missing", []) or [])
    wrong_day = list(details.get("must_visit_wrong_day", []) or [])
    unverified = [
        (day, p.get("name"))
        for day, places in schedule.items()
        for p in places
        if p.get("location_verified") is False and ctx.is_must(p)
    ]
    shortfall = sum(max(0, ctx.min_attr - len(places)) for places in schedule.values()) if ctx.min_attr else 0
    dist_excess = 0.0
    if ctx.max_km:
        dist_excess = round(
            sum(max(0.0, km - ctx.max_km) for km in analysis.get("daily_distance_audit", {}).values()), 2
        )
    budget_excess = 0.0
    if ctx.max_budget:
        budget_excess = max(0.0, float(budget.get("estimated_cost", 0) or 0) - float(ctx.max_budget))

    penalty = {
        "avoided": float(avoided_stops),
        "must_visit": len(missing) + len(wrong_day) + UNVERIFIED_PENALTY * len(unverified),
        "min_attractions": float(shortfall),
        "distance": dist_excess,
        "budget": budget_excess,
    }
    open_kinds = [
        k for k in PRIORITY
        if (penalty[k] - (UNVERIFIED_PENALTY * len(unverified) if k == "must_visit" else 0)) > EPS
    ]
    problems = list(analysis.get("explanations", []) or [])
    problems += [f"Must-visit '{name}' on Day {day}: added, location not verified" for day, name in unverified]
    problems += [f"Must-visit '{name}' on Day {day} matches avoided '{kw}' (kept: must-visits win)"
                 for day, name, kw in conflicts]

    return {
        "budget": budget,
        "analysis": analysis,
        "penalty": penalty,
        "open_kinds": open_kinds,
        "missing": missing,
        "wrong_day": wrong_day,
        "unverified": unverified,
        "conflicts": conflicts,
        "problems": problems,
    }


def _is_better(new: Dict[str, float], old: Dict[str, float]) -> bool:
    """Priority-ordered comparison: the highest-priority problem that changed decides."""
    for kind in PRIORITY:
        if abs(new[kind] - old[kind]) > EPS:
            return new[kind] < old[kind]
    return False


def _closed_count(places) -> int:
    return sum(1 for p in places if p.get("is_open_on_arrival") is False)


def _finalize_trial(ctx: _Context, before: Dict[str, Any], after: Dict[str, Any], changed_days) -> Optional[Dict[str, Any]]:
    """Recalculates distances, re-times changed days, and enforces the hard rules."""
    for day in changed_days:
        places = recalculate_day_distances(after["schedule"][day])
        if places:
            timed, _ = apply_opening_hours_to_schedule({day: places}, ctx.travel_mode, available_places=[])
            places = timed[day]
        after["schedule"][day] = places
        if _closed_count(places) > _closed_count(before["schedule"].get(day, [])):
            return None  # would break opening hours

    def must_state(schedule):
        present, on_fixed_day = set(), set()
        for day, places in schedule.items():
            for p in places:
                if ctx.is_must(p):
                    key = _norm(p.get("name"))
                    present.add(key)
                    if ctx.fixed_day_for(p) == day:
                        on_fixed_day.add(key)
        return present, on_fixed_day

    # Never remove a must-visit, and never take a fixed-day must-visit off its correct day.
    before_present, before_fixed = must_state(before["schedule"])
    after_present, after_fixed = must_state(after["schedule"])
    if not before_present <= after_present or not before_fixed <= after_fixed:
        return None
    return after


def _option(ctx, state, changes, mutate, changed_days):
    # Mutators must insert copies of any place dict they bring in from outside `state`:
    # re-timing edits the trial's place dicts in place, and options are built back to back.
    trial = copy.deepcopy(state)
    mutate(trial)
    result = _finalize_trial(ctx, state, trial, changed_days)
    if result is None:
        ctx.rejected += 1
        return None
    return changes, result


# ---------------------------------------------------------------------------
# Fixers: each returns (options, reason_if_no_options)
# ---------------------------------------------------------------------------

def _fix_avoided(ctx, state, assessment):
    schedule = state["schedule"]
    used = _used_names(schedule)
    conflicts = []
    for day, places in schedule.items():
        for idx, place in enumerate(places):
            if not ctx.is_avoided(place):
                continue
            if ctx.is_must(place):
                conflicts.append(place.get("name"))
                continue
            name = place.get("name")
            options = []

            def remove(t, d=day, i=idx):
                t["schedule"][d].pop(i)

            opt = _option(ctx, state, [{"type": "remove", "day": day,
                                        "description": f"Removed avoided place '{name}' from Day {day}"}],
                          remove, [day])
            if opt:
                options.append(opt)

            others = places[:idx] + places[idx + 1:]
            for cand in ctx.nearby_candidates(others, day, used, require_nearby=False)[:10]:
                def replace(t, d=day, i=idx, c=cand):
                    t["schedule"][d][i] = copy.deepcopy(c)

                opt = _option(ctx, state, [{"type": "replace", "day": day,
                                            "description": f"Replaced avoided place '{name}' with '{cand.get('name')}' on Day {day}"}],
                              replace, [day])
                if opt:
                    options.append(opt)
            return options, f"Removing '{name}' would break opening hours or another higher-priority rule."
    if conflicts:
        return [], f"Kept {', '.join(conflicts)}: it matches an avoided keyword but is a must-visit place."
    return [], "No avoided places found to remove."


def _placeholder(name: str, anchor: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    # Mirrors trip_optimizer's placeholder for a must-visit not found in the place data.
    return {
        "name": name,
        "category": "Must-Visit",
        "distance_km": 0.0,
        "lat": anchor.get("lat") if anchor else 0.0,
        "lon": anchor.get("lon") if anchor else 0.0,
        "score": 10,
        "matched_interests": ["Must-Visit"],
        "travel_from_previous_km": 0.0,
        "location_verified": False,
    }


def _fix_must_day(ctx, state, wrong):
    """Moves a fixed-day must-visit back to its day (swap with an optional stop, or move if there is room)."""
    schedule = state["schedule"]
    name, target = wrong["name"], str(wrong["day"])
    if target not in schedule:
        return [], f"'{name}' is fixed to Day {target}, which is not part of this trip."
    source, idx = next(
        ((d, i) for d, places in schedule.items() for i, p in enumerate(places)
         if d != target and is_must_visit_name(p.get("name"), [name])),
        (None, None),
    )
    if source is None:
        return [], f"'{name}' could not be found in the plan."
    options = []
    for j, other in enumerate(schedule[target]):
        if ctx.is_must(other):
            continue

        def swap(t, s=source, i=idx, tgt=target, k=j):
            mv = t["schedule"][s].pop(i)
            out = t["schedule"][tgt].pop(k)
            t["schedule"][tgt] = _best_insert(t["schedule"][tgt], mv)
            t["schedule"][s] = _best_insert(t["schedule"][s], out)

        opt = _option(ctx, state, [{"type": "move", "day": target,
                                    "description": f"Moved must-visit '{name}' back to its fixed Day {target} "
                                                   f"(swapped with '{other.get('name')}' from Day {source})"}],
                      swap, [source, target])
        if opt:
            options.append(opt)
    if len(schedule[target]) < ctx.day_cap:
        def move(t, s=source, i=idx, tgt=target):
            mv = t["schedule"][s].pop(i)
            t["schedule"][tgt] = _best_insert(t["schedule"][tgt], mv)

        opt = _option(ctx, state, [{"type": "move", "day": target,
                                    "description": f"Moved must-visit '{name}' from Day {source} back to its fixed Day {target}"}],
                      move, [source, target])
        if opt:
            options.append(opt)
    return options, f"'{name}' could not be moved back to Day {target} without breaking opening hours or another must-visit."


def _fix_must(ctx, state, assessment):
    schedule = state["schedule"]
    missing = assessment["missing"]
    if not missing:
        if assessment.get("wrong_day"):
            return _fix_must_day(ctx, state, assessment["wrong_day"][0])
        return [], "All must-visit places are already in the plan."
    target = missing[0]
    key = _norm(target)

    found = next((c for c in ctx.all_places if key in _norm(c.get("name"))), None)

    fixed_day = ctx.must_days.get(key)
    days = [fixed_day] if fixed_day in schedule else list(schedule.keys())
    options = []
    for day in days:
        places = schedule[day]
        anchor = next((p for p in places if _has_coords(p)), ctx.pool[0] if ctx.pool else None)
        new_place = copy.deepcopy(found) if found else _placeholder(str(target).strip(), anchor)
        verified = found is not None
        suffix = "" if verified else " (added, location not verified)"

        optional = [(i, p) for i, p in enumerate(places) if not ctx.is_must(p)]
        if optional:
            idx, weakest = min(optional, key=lambda t: _importance(t[1]))

            def replace(t, d=day, i=idx, np=new_place):
                t["schedule"][d][i] = copy.deepcopy(np)

            opt = _option(ctx, state, [{
                "type": "add" if verified else "add_unverified",
                "day": day,
                "location_verified": verified,
                "description": f"Added must-visit '{new_place['name']}' to Day {day}, replacing '{weakest.get('name')}'{suffix}",
            }], replace, [day])
            if opt:
                options.append(opt)
        if len(places) < ctx.day_cap or not optional:
            def add(t, d=day, np=new_place):
                t["schedule"][d] = _best_insert(t["schedule"][d], copy.deepcopy(np))

            opt = _option(ctx, state, [{
                "type": "add" if verified else "add_unverified",
                "day": day,
                "location_verified": verified,
                "description": f"Added must-visit '{new_place['name']}' to Day {day}{suffix}",
            }], add, [day])
            if opt:
                options.append(opt)
    return options, f"'{target}' could not be added without breaking opening hours or a must-visit."


def _fix_min_attractions(ctx, state, assessment):
    schedule = state["schedule"]
    short = [(day, ctx.min_attr - len(p)) for day, p in schedule.items() if len(p) < ctx.min_attr]
    if not short:
        return [], "Every day already meets the minimum."
    day = max(short, key=lambda t: t[1])[0]
    used = _used_names(schedule)
    options = []
    for cand in ctx.nearby_candidates(schedule[day], day, used):
        def add(t, d=day, c=cand):
            t["schedule"][d] = _best_insert(t["schedule"][d], copy.deepcopy(c))

        opt = _option(ctx, state, [{"type": "add", "day": day,
                                    "description": f"Added nearby place '{cand.get('name')}' to Day {day}"}],
                      add, [day])
        if opt:
            options.append(opt)

    for other, places in schedule.items():
        if other == day or len(places) <= ctx.min_per_day:
            continue
        for idx, place in enumerate(places):
            if ctx.is_must(place):
                continue

            def move(t, src=other, i=idx, dst=day):
                p = t["schedule"][src].pop(i)
                t["schedule"][dst] = _best_insert(t["schedule"][dst], p)

            opt = _option(ctx, state, [{"type": "move", "day": day,
                                        "description": f"Moved '{place.get('name')}' from Day {other} to Day {day}"}],
                          move, [other, day])
            if opt:
                options.append(opt)
    reason = (
        f"No unused place within {NEARBY_KM:g} km of Day {day}'s stops suits the weather and isn't avoided, "
        f"and no other day has a spare stop to move."
    )
    return options, reason


def _fix_distance(ctx, state, assessment):
    schedule = state["schedule"]
    audit = assessment["analysis"].get("daily_distance_audit", {})
    over = [(day, km) for day, km in audit.items() if km > ctx.max_km + EPS]
    if not over:
        return [], "Every day is within the distance limit."
    day = max(over, key=lambda t: t[1] - ctx.max_km)[0]
    places = schedule[day]
    options = []

    # 1. Reorder
    def reorder(t, d=day):
        t["schedule"][d] = _shortest_order(t["schedule"][d])

    opt = _option(ctx, state, [{"type": "reorder", "day": day,
                                "description": f"Reordered Day {day}'s stops to shorten travel"}],
                  reorder, [day])
    if opt:
        options.append(opt)

    # 2. Move one optional stop to another day with room
    if len(places) > ctx.min_per_day:
        for idx, place in enumerate(places):
            if ctx.is_must(place):
                continue
            for other, other_places in schedule.items():
                if other == day or len(other_places) >= ctx.day_cap:
                    continue
                if other in ctx.severe_days and is_outdoor_place(place):
                    continue

                def move(t, src=day, i=idx, dst=other):
                    p = t["schedule"][src].pop(i)
                    t["schedule"][src] = _shortest_order(t["schedule"][src])
                    t["schedule"][dst] = _best_insert(t["schedule"][dst], p)

                opt = _option(ctx, state, [{"type": "move", "day": day,
                                            "description": f"Moved '{place.get('name')}' from Day {day} to Day {other}"}],
                              move, [day, other])
                if opt:
                    options.append(opt)

    # 3. Swap the stop that adds the most travel for a closer place
    optional = [(i, p) for i, p in enumerate(places) if not ctx.is_must(p)]
    if optional:
        base = _path_km(places)
        idx, worst = max(optional, key=lambda t: base - _path_km(places[:t[0]] + places[t[0] + 1:]))
        others = places[:idx] + places[idx + 1:]
        used = _used_names(schedule)
        for cand in ctx.nearby_candidates(others, day, used, require_nearby=False):
            def swap(t, d=day, i=idx, c=cand):
                t["schedule"][d].pop(i)
                t["schedule"][d] = _shortest_order(_best_insert(t["schedule"][d], copy.deepcopy(c)))

            opt = _option(ctx, state, [{"type": "swap", "day": day,
                                        "description": f"Swapped '{worst.get('name')}' for closer place '{cand.get('name')}' on Day {day}"}],
                          swap, [day])
            if opt:
                options.append(opt)

    # 4. Last resort: remove the lowest-scored optional stop that helps (never below the minimum).
    fallbacks = []
    if len(places) > ctx.min_per_day:
        for idx, place in sorted(optional, key=lambda t: _importance(t[1])):
            def remove(t, d=day, i=idx):
                t["schedule"][d].pop(i)

            opt = _option(ctx, state, [{"type": "remove", "day": day,
                                        "description": f"Removed lower-priority stop '{place.get('name')}' from Day {day} "
                                                       f"to stay within {ctx.max_km:g} km"}],
                          remove, [day])
            if opt:
                fallbacks.append(opt)
    return options, f"Day {day} stays above {ctx.max_km:g} km and no change is possible.", fallbacks


def _fix_budget(ctx, state, assessment):
    trial = copy.deepcopy(state)
    changes = []
    cost = float(assessment["budget"].get("estimated_cost", 0) or 0)

    # 1. Cheaper tiers, biggest saving first, until under the limit.
    while cost > ctx.max_budget + EPS:
        best = None
        for ti, traveler in enumerate(trial["travelers"]):
            for rules_key, field, label in TIER_CATEGORIES:
                current = _canonical_tier(traveler.get(field) or traveler.get("budget"))
                if current is None or current == "Budget":
                    continue
                lower = TIER_ORDER[TIER_ORDER.index(current) - 1]
                travelers = copy.deepcopy(trial["travelers"])
                travelers[ti][field] = lower
                new_cost = float(ctx.budget_fn(trial["schedule"], travelers).get("estimated_cost", 0) or 0)
                saving = cost - new_cost
                if saving > EPS and (best is None or saving > best[0] + EPS):
                    best = (saving, ti, rules_key, field, label, current, lower, new_cost)
        if best is None:
            break
        _, ti, rules_key, field, label, current, lower, new_cost = best
        traveler = trial["travelers"][ti]
        traveler[field] = lower
        rules = dict(traveler.get("budget_rules") or {})
        rules[rules_key] = get_budget_rules(lower)[rules_key]
        traveler["budget_rules"] = rules
        who = traveler.get("name") or f"Traveler {ti + 1}"
        changes.append({
            "type": "tier_downgrade",
            "traveler": who,
            "category": label,
            "from": current,
            "to": lower,
            "description": f"{label}: {current} to {lower} ({who})",
        })
        cost = new_cost

    # 2. Still over with everything at Budget tier: drop lowest-scored optional stops.
    while cost > ctx.max_budget + EPS:
        removable = [
            (day, idx, p)
            for day, places in trial["schedule"].items()
            if len(places) > ctx.min_per_day
            for idx, p in enumerate(places)
            if not ctx.is_must(p)
        ]
        removable.sort(key=lambda t: _importance(t[2]))
        removed = False
        for day, idx, place in removable:
            attempt = copy.deepcopy(trial)
            attempt["schedule"][day].pop(idx)
            attempt = _finalize_trial(ctx, trial, attempt, [day])
            if attempt is None:
                continue
            trial = attempt
            changes.append({
                "type": "remove",
                "day": day,
                "description": f"Removed lower-priority stop '{place.get('name')}' from Day {day} to save cost",
            })
            cost = float(ctx.budget_fn(trial["schedule"], trial["travelers"]).get("estimated_cost", 0) or 0)
            removed = True
            break
        if not removed:
            break

    if cost > ctx.max_budget + EPS:
        # The limit can't be met: undo this step entirely (no tier lowered, no stop removed).
        lowest = _lowest_possible_cost(ctx, state)
        if lowest <= ctx.max_budget + EPS:
            return [], (
                f"Getting under INR {ctx.max_budget:,.0f} needs more stops removed than opening hours allow "
                f"(reached INR {cost:,.0f}; lowest possible INR {lowest:,.0f}). No tier was lowered and no stop was removed."
            )
        return [], (
            f"The limit can't be met: the lowest possible cost is INR {lowest:,.0f} (every tier at Budget and "
            f"{ctx.min_per_day} stop(s) per day, keeping must-visits), above the INR {ctx.max_budget:,.0f} limit. "
            f"No tier was lowered and no stop was removed."
        )
    return [(changes, trial)], ""


def _lowest_possible_cost(ctx, state) -> float:
    """Cost with every tier at Budget and the fewest stops the repair may keep on each day."""
    travelers = copy.deepcopy(state["travelers"])
    for t in travelers:
        for _, field, _ in TIER_CATEGORIES:
            t[field] = "Budget"
    minimal = {
        day: [{}] * max(ctx.min_per_day, sum(1 for p in places if ctx.is_must(p)))
        for day, places in state["schedule"].items()
    }
    return float(ctx.budget_fn(minimal, travelers).get("estimated_cost", 0) or 0)


FIXERS: Dict[str, Callable] = {
    "avoided": _fix_avoided,
    "must_visit": _fix_must,
    "min_attractions": _fix_min_attractions,
    "distance": _fix_distance,
    "budget": _fix_budget,
}


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------

def repair_plan(
    day_schedule: Dict[str, List[Dict[str, Any]]],
    constraints: Optional[Dict[str, Any]],
    *,
    mandatory_visits: Optional[List[Any]],
    candidates: Optional[List[Dict[str, Any]]],
    travelers: List[Dict[str, Any]],
    travel_mode: str,
    weather: Optional[List[Dict[str, Any]]],
    budget_fn: Callable[[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]], Dict[str, Any]],
    pace: str = "Balanced",
    days: int = 1,
) -> Dict[str, Any]:
    """
    Repairs a schedule so it satisfies the user's planning constraints where possible.

    Returns the repaired day_schedule, travelers (with any tier overrides), the budget
    recalculated for that plan, the final constraint_analysis, and a repair_log.
    """
    ctx = _Context(constraints, mandatory_visits, candidates, travel_mode, weather, budget_fn, pace)
    state = {"schedule": copy.deepcopy(day_schedule), "travelers": copy.deepcopy(travelers)}

    # Planner placeholders for must-visits that were never found in the place data.
    for places in state["schedule"].values():
        for p in places:
            if (
                ctx.is_must(p)
                and p.get("category") == "Must-Visit"
                and _norm(p.get("name")) not in ctx.pool_names
                and "location_verified" not in p
            ):
                p["location_verified"] = False

    current = _assess(ctx, state)
    max_rounds = max(10, 3 * int(days or 1))
    log: Dict[str, Any] = {
        "status": "no_constraints",
        "rounds": 0,
        "max_rounds": max_rounds,
        "problems_before": current["problems"],
        "changes": [],
        "problems_after": current["problems"],
        "unresolved": [],
        "unverified_must_visits": [],
        "stopped_because": "No planning constraints were set.",
    }

    if not ctx.active:
        return {
            "day_schedule": state["schedule"],
            "travelers": state["travelers"],
            "budget": current["budget"],
            "constraint_analysis": current["analysis"],
            "repair_log": log,
        }

    reasons: Dict[str, str] = {}
    rounds = 0
    while True:
        if not current["open_kinds"]:
            if current["conflicts"]:
                log["stopped_because"] = "Everything fixable is fixed; a must-visit conflicts with an avoided place."
            elif current["unverified"]:
                log["stopped_because"] = "All constraints are met, but some must-visit locations are not verified."
            else:
                log["stopped_because"] = "All constraints are met."
            break
        if rounds >= max_rounds:
            log["stopped_because"] = f"Reached the limit of {max_rounds} repair rounds."
            break
        rounds += 1
        accepted = False
        for kind in current["open_kinds"]:
            ctx.rejected = 0
            result = FIXERS[kind](ctx, state, current)
            options, reason = result[0], result[1]
            fallbacks = result[2] if len(result) > 2 else []
            best = None
            reduced_this = False
            for changes, new_state in options:
                assessed = _assess(ctx, new_state)
                if assessed["penalty"][kind] < current["penalty"][kind] - EPS:
                    reduced_this = True
                if _is_better(assessed["penalty"], current["penalty"]) and (
                    best is None or _is_better(assessed["penalty"], best[2]["penalty"])
                ):
                    best = (changes, new_state, assessed)
            if best is None:
                # Last resort options, in order: the first one that improves the plan is used.
                for changes, new_state in fallbacks:
                    assessed = _assess(ctx, new_state)
                    if assessed["penalty"][kind] < current["penalty"][kind] - EPS:
                        reduced_this = True
                    if _is_better(assessed["penalty"], current["penalty"]):
                        best = (changes, new_state, assessed)
                        break
            if best is None:
                tried = len(options) + len(fallbacks)
                # The fixer's own reason describes the case where nothing could be tried.
                if tried and reduced_this:
                    reasons[kind] = "Changes that reduced it made a higher-priority problem worse."
                elif tried:
                    reasons[kind] = f"None of the {tried} possible change(s) reduced it."
                elif ctx.rejected:
                    reasons[kind] = (
                        f"Tried {ctx.rejected} change(s), but each would have put a stop outside "
                        f"its opening hours or removed or moved a must-visit."
                    )
                else:
                    reasons[kind] = reason or "No change was available for this."
                continue
            changes, state, current = best
            for change in changes:
                change["round"] = rounds
                change["problem"] = PROBLEM_LABELS[kind]
                log["changes"].append(change)
            if reason:
                reasons[kind] = reason
            else:
                reasons.pop(kind, None)
            accepted = True
            break
        if not accepted:
            log["stopped_because"] = "No further change improved the plan."
            break

    log["rounds"] = rounds
    log["problems_after"] = current["problems"]
    for kind in current["open_kinds"]:
        log["unresolved"].append({
            "problem": PROBLEM_LABELS[kind],
            "reason": reasons.get(kind, "The round limit was reached before this could be fixed."),
        })
    for day, name, kw in current["conflicts"]:
        log["unresolved"].append({
            "problem": PROBLEM_LABELS["avoided"],
            "reason": f"Kept must-visit '{name}' on Day {day}: it matches avoided '{kw}', and must-visits take priority.",
        })
    for day, name in current["unverified"]:
        entry = {"name": name, "day": day, "note": "added, location not verified"}
        log["unverified_must_visits"].append(entry)
        log["unresolved"].append({
            "problem": PROBLEM_LABELS["must_visit"],
            "reason": f"'{name}' on Day {day} was added, but its location is not verified "
                      f"(it was not found in the place data).",
        })

    if not log["changes"] and not log["problems_before"]:
        log["status"] = "no_changes_needed"
    elif not log["unresolved"]:
        log["status"] = "repaired"
    elif log["changes"]:
        log["status"] = "partially_repaired"
    else:
        log["status"] = "unrepairable"

    analysis = current["analysis"]
    if current["unverified"]:
        analysis = dict(analysis)
        analysis["warnings"] = list(analysis.get("warnings") or []) + [
            f"Must-visit '{name}' (Day {day}): added, location not verified" for day, name in current["unverified"]
        ]

    return {
        "day_schedule": state["schedule"],
        "travelers": state["travelers"],
        "budget": current["budget"],
        "constraint_analysis": analysis,
        "repair_log": log,
    }
