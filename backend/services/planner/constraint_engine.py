import re
from typing import Dict, List, Optional, Tuple, Any


def validate_constraints(constraints: Any) -> Any:
    """
    Validates user constraints and flags impossible or contradicting parameters.
    """
    if not constraints:
        return {"valid": True, "errors": []} if not isinstance(constraints, tuple) else (True, [])

    if hasattr(constraints, "dict"):
        c_dict = constraints.dict()
    elif isinstance(constraints, dict):
        c_dict = constraints
    else:
        c_dict = {}

    errors = []

    # 1. max_daily_distance_km
    max_dist = c_dict.get("max_daily_distance_km")
    if max_dist is not None:
        if not isinstance(max_dist, (int, float)) or max_dist <= 0:
            errors.append("Maximum daily travel distance must be a positive number (km).")

    # 2. max_budget
    max_budget = c_dict.get("max_budget")
    if max_budget is not None:
        if not isinstance(max_budget, (int, float)) or max_budget <= 0:
            errors.append("Maximum budget must be greater than zero.")

    # 3. min_attractions_per_day
    min_attr = c_dict.get("min_attractions_per_day")
    if min_attr is not None:
        if not isinstance(min_attr, int) or min_attr < 0 or min_attr > 10:
            errors.append("Minimum attractions per day must be an integer between 0 and 10.")

    # 4. Check conflict between must_visit and locations_to_avoid
    raw_must = c_dict.get("must_visit_locations") or c_dict.get("must_visit") or []
    raw_avoid = c_dict.get("locations_to_avoid") or c_dict.get("avoided_locations") or []

    must_visits = [str(x).strip().lower() for x in raw_must if str(x).strip()]
    avoid_locs = [str(x).strip().lower() for x in raw_avoid if str(x).strip()]

    direct_conflicts = set(must_visits).intersection(set(avoid_locs))
    if direct_conflicts:
        errors.append(f"Contradicting constraints: '{', '.join(direct_conflicts)}' is specified in both must-visit and avoided locations.")

    # Return a structure that works both as tuple unpacking (is_valid, errors) and dict subscription res["valid"]
    class ValidationResult(dict):
        def __iter__(self):
            yield self["valid"]
            yield self["errors"]

    return ValidationResult(valid=(len(errors) == 0), errors=errors)



_WORD_RE = re.compile(r"[a-z0-9]+")


def _singular(word: str) -> str:
    """Reduces simple English plurals so 'museums' matches 'museum' and 'galleries' matches 'gallery'."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _word_tokens(text: Any) -> List[str]:
    return [_singular(w) for w in _WORD_RE.findall(str(text or "").lower())]


def _contains_phrase(tokens: List[str], phrase: List[str]) -> bool:
    n = len(phrase)
    return n > 0 and any(tokens[i:i + n] == phrase for i in range(len(tokens) - n + 1))


def get_avoid_keywords(constraints: Optional[Dict[str, Any]]) -> List[str]:
    """Avoided keywords from either constraint field name."""
    constraints = constraints or {}
    raw = constraints.get("locations_to_avoid") or constraints.get("avoided_locations") or []
    return [str(a).strip() for a in raw if str(a).strip()]


def avoid_match(place: Dict[str, Any], locations_to_avoid: Optional[List[str]]) -> Optional[str]:
    """
    The single avoid rule used by the place filter, the constraint check and the repair.

    Returns the first avoided keyword that matches the place, else None. A keyword matches
    when its words appear as whole words (plurals allowed) in the place name, its category,
    or any one of its raw OpenTripMap 'kinds' (e.g. 'historic_architecture').
    """
    if not locations_to_avoid:
        return None
    kinds = place.get("kinds") or ""
    kind_list = kinds if isinstance(kinds, (list, tuple)) else str(kinds).split(",")
    fields = [_word_tokens(place.get("name")), _word_tokens(place.get("category"))]
    fields += [_word_tokens(k) for k in kind_list if str(k).strip()]
    for keyword in locations_to_avoid:
        phrase = _word_tokens(keyword)
        if phrase and any(_contains_phrase(f, phrase) for f in fields):
            return str(keyword).strip()
    return None


def is_must_visit_name(place_name: Any, must_visit_names: Optional[List[Any]]) -> bool:
    """Must-visit matching used across the planner: the requested name appears in the place name."""
    name = str(place_name or "").strip().lower()
    return any(str(m).strip().lower() and str(m).strip().lower() in name for m in (must_visit_names or []))


def filter_avoided_locations(
    places: List[Dict[str, Any]],
    locations_to_avoid: Optional[List[str]],
    protected_names: Optional[List[Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Hard constraint: excludes places matching an avoided keyword (see avoid_match).
    Places named as must-visits (protected_names) are kept: must-visits take priority,
    and the conflict is reported by evaluate_constraints_satisfaction.
    """
    keywords = [str(a).strip() for a in (locations_to_avoid or []) if str(a).strip()]
    if not keywords:
        return places, []

    allowed = []
    excluded = []

    for place in places:
        if avoid_match(place, keywords) and not is_must_visit_name(place.get("name"), protected_names):
            excluded.append(place)
        else:
            allowed.append(place)

    return allowed, excluded


def evaluate_constraints_satisfaction(
    schedule: Dict[str, List[Dict[str, Any]]],
    budget: Dict[str, Any],
    constraints: Optional[Dict[str, Any]],
    mandatory_visits: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """
    Evaluates whether all planning constraints were satisfied and explains any violations.
    """
    if not constraints:
        return {
            "all_satisfied": True,
            "satisfied_constraints": ["No custom constraints specified"],
            "unsatisfied_constraints": [],
            "explanations": [],
            "conflicts_detected": [],
            "daily_distance_audit": {},
        }

    satisfied = []
    unsatisfied = []
    explanations = []
    conflicts = []
    daily_distances = {}

    # 1. Audit Daily Distance Constraint
    max_dist = constraints.get("max_daily_distance_km")
    if max_dist is not None:
        dist_violated = False
        for day, places in schedule.items():
            day_km = sum(p.get("travel_from_previous_km", 0) or 0 for p in places)
            daily_distances[day] = round(day_km, 2)
            if day_km > max_dist:
                dist_violated = True
                unsatisfied.append(f"max_daily_distance_km on Day {day}")
                explanations.append(
                    f"Day {day} travel distance ({round(day_km, 1)} km) exceeded the maximum limit of {max_dist} km."
                )
        if not dist_violated:
            satisfied.append(f"Max daily travel distance (<= {max_dist} km)")
    else:
        for day, places in schedule.items():
            day_km = sum(p.get("travel_from_previous_km", 0) or 0 for p in places)
            daily_distances[day] = round(day_km, 2)

    # 2. Audit Budget Constraint
    max_b = constraints.get("max_budget")
    if max_b is not None:
        estimated_cost = budget.get("estimated_cost", 0)
        if estimated_cost > max_b:
            unsatisfied.append("max_budget")
            explanations.append(
                f"Estimated trip cost (INR {estimated_cost:,.2f}) exceeded the user constraint of INR {max_b:,.2f}."
            )
        else:
            satisfied.append(f"Maximum budget capped at INR {max_b:,.2f}")

    # 3. Audit Minimum Attractions Per Day Constraint
    min_attr = constraints.get("min_attractions_per_day")
    if min_attr is not None:
        attr_violated = False
        for day, places in schedule.items():
            if len(places) < min_attr:
                attr_violated = True
                unsatisfied.append(f"min_attractions_per_day on Day {day}")
                explanations.append(
                    f"Day {day} only scheduled {len(places)} attraction(s), which is less than the requested minimum of {min_attr}."
                )
        if not attr_violated:
            satisfied.append(f"Minimum {min_attr} attractions per day")

    raw_must = constraints.get("must_visit_locations") or constraints.get("must_visit") or []
    all_must = list(raw_must)
    if mandatory_visits:
        for v in mandatory_visits:
            v_name = v.get("name") if isinstance(v, dict) else getattr(v, "name", str(v))
            if v_name and v_name not in all_must:
                all_must.append(v_name)

    # 4. Audit Locations to Avoid (shared whole-word rule over name, category and kinds)
    avoid_locs = get_avoid_keywords(constraints)
    leaked_avoided = []
    if avoid_locs:
        leaked_places = []
        for day, day_places in schedule.items():
            for p in day_places:
                kw = avoid_match(p, avoid_locs)
                if not kw:
                    continue
                leaked_places.append((day, p.get("name"), kw))
                if kw not in leaked_avoided:
                    leaked_avoided.append(kw)
                if is_must_visit_name(p.get("name"), all_must):
                    conflicts.append(
                        f"Must-visit '{p.get('name')}' (Day {day}) matches avoided '{kw}'; "
                        f"it was kept because must-visits take priority."
                    )
        if leaked_avoided:
            unsatisfied.append(f"Avoided locations: {', '.join(leaked_avoided)}")
            explanations.append(
                "Places matching the avoided list appeared in the schedule: "
                + ", ".join(f"{name} (Day {day}, '{kw}')" for day, name, kw in leaked_places)
            )
        else:
            satisfied.append(f"Excluded {len(avoid_locs)} avoided location(s)")

    # 5. Audit Must-Visit Locations

    missing_must = []
    if all_must:
        scheduled_names = [p["name"].lower() for day_places in schedule.values() for p in day_places]
        missing_must = [m for m in all_must if not any(str(m).lower() in name for name in scheduled_names)]
        if missing_must:
            unsatisfied.append(f"Must-visit locations: {', '.join(missing_must)}")
            explanations.append(f"Could not fit mandatory location(s) into itinerary: {', '.join(missing_must)}")

    # 5b. Must-visits pinned to a day must be on that day
    wrong_day = []
    for v in mandatory_visits or []:
        v_name = v.get("name") if isinstance(v, dict) else getattr(v, "name", None)
        v_day = v.get("day") if isinstance(v, dict) else getattr(v, "day", None)
        if not v_name or not v_day or v_name in missing_must:
            continue
        on_days = [str(d) for d, day_places in schedule.items()
                   if any(is_must_visit_name(p.get("name"), [v_name]) for p in day_places)]
        if str(v_day) not in on_days:
            wrong_day.append({"name": v_name, "day": v_day, "scheduled_days": on_days})
            unsatisfied.append(f"Must-visit day: {v_name}")
            explanations.append(
                f"Must-visit '{v_name}' is scheduled on Day {', '.join(on_days)} instead of its fixed Day {v_day}."
            )
    if all_must and not missing_must and not wrong_day:
        satisfied.append(f"Satisfied all {len(all_must)} must-visit location(s)")

    all_ok = len(unsatisfied) == 0

    return {
        "valid": all_ok,
        "all_satisfied": all_ok,
        "violations": unsatisfied,
        "warnings": [],
        "satisfied": {
            "budget": (max_b is None or estimated_cost <= max_b) if max_b is not None else True,
            "distance": (not dist_violated) if max_dist is not None else True,
            "must_visit": len(missing_must) == 0 and len(wrong_day) == 0,
            "avoided_locations": len(leaked_avoided) == 0,
        },
        "details": {
            "max_budget": max_b,
            "estimated_total_cost": budget.get("estimated_cost", 0) if budget else 0,
            "max_daily_distance_km": max_dist,
            "max_observed_day_distance_km": max(daily_distances.values()) if daily_distances else 0,
            "must_visit_requested": all_must,
            "must_visit_included": [m for m in all_must if m not in missing_must],
            "must_visit_missing": missing_must,
            "must_visit_wrong_day": wrong_day,
            "avoided_locations_excluded": [a for a in avoid_locs if a not in leaked_avoided],
            "avoided_locations_violated": leaked_avoided,
        },
        "satisfied_constraints": satisfied,
        "unsatisfied_constraints": unsatisfied,
        "explanations": explanations,
        "explanation": " | ".join(explanations) if explanations else "All user planning constraints were successfully satisfied.",
        "conflicts_detected": conflicts,
        "daily_distance_audit": daily_distances,
    }


evaluate_constraints = evaluate_constraints_satisfaction

