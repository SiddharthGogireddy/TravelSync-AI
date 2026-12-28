"""
Corrects trips saved by older versions, each time they are loaded.

Every trip read goes through trip_store, which calls upgrade_saved_trip(). It only
changes the copy in memory: stored data changes when the user next saves the trip.
"""

from typing import Any, Dict, List

from backend.services.planner.budget_constants import FOOD_COST, HOTEL_COST
from backend.services.planner.budget_engine import get_budget_rules
from backend.services.planner.budget_tracker import apply_budget_cap
from backend.services.planner.opening_hours_scheduler import (
    CLOSED_STATUS,
    FITS_STATUS,
    REPLACED_STATUS,
    SHORTENED_STATUS,
)
from backend.services.planner.trip_forecast import parse_trip_date, weather_for_trip_days
from backend.services.planner.budget_levels import UnknownBudgetLevel, normalize_budget_level

# Older versions added these made-up stops to every trip. They are not real places.
INVENTED_STOP_NAMES = (
    "Scenic Valley Viewpoint",
    "Highway Heritage Dhaba & Tea Garden",
    "Ancient Rock-Cut Caves",
    "Riverside Waterfall Rest Area",
    "Terrace View Botanical Nursery",
    "Hilltop Fortress Gateway",
)
_INVENTED_LOWER = tuple(n.lower() for n in INVENTED_STOP_NAMES)


def _mentions_invented(text: Any) -> bool:
    return isinstance(text, str) and any(n in text.lower() for n in _INVENTED_LOWER)


def is_invented_stop(place: Any) -> bool:
    if not isinstance(place, dict):
        return False
    name = str(place.get("name") or "").strip().lower()
    while name.endswith("(repeat visit)"):
        name = name[: -len("(repeat visit)")].strip()
    return name in _INVENTED_LOWER


def _contains_invented(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_mentions_invented(k) or _contains_invented(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_invented(v) for v in value)
    return _mentions_invented(value)


def _scrub(value: Any) -> Any:
    """Drops list items and dict entries about invented stops, and blanks other text naming them."""
    if isinstance(value, list):
        return [
            _scrub(v) for v in value
            if not _mentions_invented(v)
            and not (isinstance(v, dict) and any(_mentions_invented(x) for x in v.values()))
        ]
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if not _mentions_invented(k)}
    return "" if _mentions_invented(value) else value


def _without_invented(places: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Removes invented stops from one day and re-measures the leg that used to pass through them."""
    from backend.services.planner.distance import haversine

    kept: List[Dict[str, Any]] = []
    skipped = False
    for place in places:
        if is_invented_stop(place):
            skipped = True
            continue
        if skipped and isinstance(place, dict):
            previous = kept[-1] if kept else {}
            points = [previous.get("lat"), previous.get("lon"), place.get("lat"), place.get("lon")]
            km = round(haversine(*points), 2) if all(isinstance(p, (int, float)) for p in points) else None
            place["travel_from_previous_km"] = km
            place["travel_time_minutes"] = max(5, round(km / 30.0 * 60.0)) if km else 10
        skipped = False
        kept.append(place)
    return kept


def _remove_invented_stops(data: Dict[str, Any], trip: Dict[str, Any]) -> None:
    schedule = trip.get("day_schedule")
    if isinstance(schedule, dict):
        for day, places in schedule.items():
            if isinstance(places, list):
                schedule[day] = _without_invented(places)

    for key in ("places", "route_attractions"):
        if isinstance(trip.get(key), list):
            trip[key] = [p for p in trip[key] if not is_invented_stop(p)]

    if _contains_invented(trip.get("meals_and_breaks")) and isinstance(schedule, dict):
        from backend.services.planner.meal_and_break_engine import attach_meals_and_breaks_to_itinerary
        trip["meals_and_breaks"] = attach_meals_and_breaks_to_itinerary(
            schedule, trip.get("places") or [], trip.get("travelers") or []
        )

    for holder in (trip, data):
        for key in list(holder):
            if key != "trip" and _contains_invented(holder[key]):
                holder[key] = _scrub(holder[key])

    if not isinstance(schedule, dict):
        return
    count = sum(len(p) for p in schedule.values() if isinstance(p, list))
    counts = {
        "attraction_count": count,
        "total_activities": count,
        "scheduled_activities": count,
        "activities_per_day": round(count / max(1, int(trip.get("days") or 1)), 1),
        "candidate_attractions_count": len(trip.get("places") or []),
        "place_count": count,
    }
    for holder in (trip.get("dashboard"), data.get("dashboard"), trip.get("summary"), data.get("summary")):
        if isinstance(holder, dict):
            holder.update({k: v for k, v in counts.items() if k in holder})


def _correct_budget_cap(trip: Dict[str, Any]) -> bool:
    """
    Older versions stored the estimate itself as 'total budget' and ignored the user's cap.
    A total that differs from the estimate was typed in by the user later, so it is kept.
    """
    budget = trip.get("budget")
    if not isinstance(budget, dict) or "budget_set_by_user" in budget:
        return False
    total, estimate = budget.get("total_budget") or budget.get("total"), budget.get("estimated_cost")
    if not isinstance(estimate, (int, float)):
        return False
    if not total or total == estimate:
        total = (trip.get("constraints") or {}).get("max_budget")
    apply_budget_cap(budget, total)
    return True


# What older versions charged per day when they did not recognise a level (anything but these exact spellings).
_OLD_HOTEL, _OLD_FOOD = 2500, 800


def _has_standard_prices(trip: Dict[str, Any]) -> bool:
    """True if hotel and food are what the planner itself charged, not amounts the user rearranged."""
    budget = trip.get("budget")
    travelers, categories = trip.get("travelers"), budget.get("categories") if isinstance(budget, dict) else None
    if not isinstance(categories, dict) or not isinstance(travelers, list) or not travelers:
        return False
    if not all(isinstance(t, dict) for t in travelers):
        return False
    days = max(1, int(trip.get("days") or 1))

    def total(prices, field, fallback):
        return sum(prices.get(str(t.get(field) or t.get("budget", "Medium")), fallback) for t in travelers) * days

    return (
        categories.get("hotel") == total(HOTEL_COST, "hotel_tier", _OLD_HOTEL)
        and categories.get("food") == total(FOOD_COST, "food_tier", _OLD_FOOD)
    )


def _convert_budget_levels(trip: Dict[str, Any]) -> bool:
    """Low/Medium/High -> Budget/Medium/Luxury. Unknown levels are kept and reported in budget_level_error."""
    converted = False
    trip.pop("budget_level_error", None)
    travelers = trip.get("travelers")
    for traveler in travelers if isinstance(travelers, list) else []:
        for field in ("budget", "hotel_tier", "food_tier", "activity_tier"):
            value = traveler.get(field) if isinstance(traveler, dict) else None
            if value is None:
                continue
            try:
                level = normalize_budget_level(value)
            except UnknownBudgetLevel as e:
                trip["budget_level_error"] = f"{traveler.get('name') or 'Traveler'}: {e}"
                continue
            if level != value:
                traveler[field] = level
                converted = True
                if field == "budget" and "budget_rules" in traveler:
                    traveler["budget_rules"] = get_budget_rules(level)
    return converted


def _reprice(data: Dict[str, Any], trip: Dict[str, Any]) -> None:
    """Recalculates the estimate of a trip that was priced with the wrong level or with invented stops."""
    from backend.services.planner.budget_tracker import calculate_budget
    from backend.services.planner.constraint_engine import evaluate_constraints_satisfaction

    old = trip["budget"]
    schedule = trip.get("day_schedule") if isinstance(trip.get("day_schedule"), dict) else {}
    new = calculate_budget(
        trip["travelers"],
        trip.get("days"),
        trip.get("travel_mode"),
        trip.get("hotels") or [],
        trip.get("places") or [],
        scheduled_activity_count=sum(len(p) for p in schedule.values() if isinstance(p, list)),
        total_budget=old.get("total_budget"),
        custom_transport_cost=old["categories"].get("transport"),
    )
    trip["budget"] = {**old, **new}
    if trip.get("constraint_analysis") and trip.get("constraints"):
        trip["constraint_analysis"] = evaluate_constraints_satisfaction(
            schedule, trip["budget"], trip["constraints"], mandatory_visits=trip.get("mandatory_visits")
        )
    _refresh_dashboards(data, trip)


_BUDGET_FIELDS = {
    "budget", "total_budget", "estimated_cost", "remaining", "budget_status", "hotel_cost", "food_cost",
    "transport_cost", "activity_cost", "emergency_cost", "average_per_day", "average_per_person",
}


def _refresh_dashboards(data: Dict[str, Any], trip: Dict[str, Any]) -> None:
    from backend.services.planner.dashboard import build_dashboard

    fresh = build_dashboard(trip)
    for holder in (trip.get("dashboard"), data.get("dashboard")):
        if isinstance(holder, dict):
            holder.update({k: v for k, v in fresh.items() if k in holder and k in _BUDGET_FIELDS})
            if "constraint_analysis" in holder:
                holder["constraint_analysis"] = trip.get("constraint_analysis")


def _match_weather_to_dates(trip: Dict[str, Any]) -> None:
    """Older versions stored the week after the day of planning; keep only what belongs to the trip's dates."""
    weather = trip.get("weather")
    start = parse_trip_date(trip.get("start_date"))
    if not start or not isinstance(weather, list) or not weather or any(
        not isinstance(w, dict) or not w.get("date") or "status" in w for w in weather
    ):
        return
    saved = {str(w["date"]): {k: w.get(k) for k in ("max_temp", "min_temp", "weather_code")} for w in weather}
    trip["weather"] = weather_for_trip_days(
        saved, start.isoformat(), list(range(1, max(1, int(trip.get("days") or 1)) + 1)), missing_status="not_saved"
    )
    report = trip.get("weather_replanning")
    planned_for = [w["date"] for w in weather]
    real_dates = [w["date"] for w in trip["weather"]]
    if isinstance(report, dict) and planned_for[:len(real_dates)] != real_dates:
        # Its decisions were made for the wrong dates
        trip["weather_replanning"] = {
            "has_weather_replan": False, "adverse_days_count": 0, "decisions": [],
            "days_without_forecast": [w["day"] for w in trip["weather"] if w["status"] != "available"],
            "summary": "This trip was planned with the forecast for other dates. Plan it again to use the right ones.",
        }


_OLD_HOURS_STATUS = {
    "Open & Scheduled": FITS_STATUS,
    "Open & Scheduled (Replanned)": REPLACED_STATUS,
    "Closed on Arrival / Cannot Visit": CLOSED_STATUS,
    "Limited Hours / Adjusted": SHORTENED_STATUS,
}


def _relabel_opening_hours(trip: Dict[str, Any]) -> None:
    """Older versions said 'Open' or 'Closed' although the hours were only guessed."""
    schedule = trip.get("day_schedule")
    days = list(schedule.values()) if isinstance(schedule, dict) else []
    for places in days + [trip.get("places")]:
        for place in places if isinstance(places, list) else []:
            if isinstance(place, dict) and place.get("timing_status") in _OLD_HOURS_STATUS:
                place["timing_status"] = _OLD_HOURS_STATUS[place["timing_status"]]


def upgrade_saved_trip(data: Any) -> Any:
    """Corrects a loaded trip in place (wrapped as {"trip": ...} or bare) and returns it."""
    if not isinstance(data, dict):
        return data
    trip = data["trip"] if isinstance(data.get("trip"), dict) else data
    cap_corrected = _correct_budget_cap(trip)
    standard_prices = _has_standard_prices(trip)
    stops_removed = _contains_invented(data)
    if stops_removed:
        _remove_invented_stops(data, trip)
    levels_converted = _convert_budget_levels(trip)
    if standard_prices and (stops_removed or levels_converted) and "budget_level_error" not in trip:
        _reprice(data, trip)
    _match_weather_to_dates(trip)
    _relabel_opening_hours(trip)
    if cap_corrected:
        _refresh_dashboards(data, trip)
    return data


def upgrade_template(template: Dict[str, Any]) -> Dict[str, Any]:
    """Corrects a loaded template: its trip snapshot and the details copied out of it."""
    data = upgrade_saved_trip(template.get("template_data"))
    budget = (data.get("trip") or {}).get("budget") if isinstance(data, dict) else None
    if isinstance(budget, dict) and "budget_set_by_user" in budget and isinstance(template.get("budget_summary"), dict):
        template["budget_summary"].update({k: budget.get(k) for k in ("total_budget", "estimated_cost")})
    for key in list(template):
        if key != "template_data" and _contains_invented(template[key]):
            template[key] = _scrub(template[key])
    return template
