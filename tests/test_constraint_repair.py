"""
Tests for backend/services/planner/constraint_repair.py.

Synthetic schedules are timed with the real opening-hours scheduler and priced with
the real calculate_budget, so the repair is checked against the same rules the
planner uses.
"""

import copy
import os
import sys

sys.path.insert(0, os.path.abspath("."))

from starlette.testclient import TestClient

from backend.app import app
from backend.services.planner.budget_tracker import calculate_budget
from backend.services.planner.constraint_engine import evaluate_constraints_satisfaction
from backend.services.planner.constraint_repair import recalculate_day_distances, repair_plan
from backend.services.planner.opening_hours_scheduler import apply_opening_hours_to_schedule
from backend.services.storage.trip_store import load_trip

BASE_LAT, BASE_LON = 15.50, 73.80
KM = 1 / 111.0  # ~1 km of latitude


def place(name, north_km=0.0, east_km=0.0, score=5, category="Temple", **extra):
    p = {
        "name": name,
        "category": category,
        "lat": round(BASE_LAT + north_km * KM, 6),
        "lon": round(BASE_LON + east_km * KM, 6),
        "score": score,
        "distance_km": 1.0,
        "matched_interests": [],
    }
    p.update(extra)
    return p


def timed(schedule):
    """Mimics the planner: distances first, then opening-hours timing."""
    schedule = {day: recalculate_day_distances(copy.deepcopy(places)) for day, places in schedule.items()}
    result, _ = apply_opening_hours_to_schedule(schedule, "car", available_places=[])
    return result


def traveler(name="Asha", budget="Medium", pace="Fast"):
    return {"name": name, "budget": budget, "pace": pace, "interests": [], "budget_rules": {}}


def budget_fn_for(days):
    def fn(schedule, travelers):
        return calculate_budget(
            travelers, days, "car", [], [],
            scheduled_activity_count=sum(len(p) for p in schedule.values()),
        )
    return fn


def run(schedule, constraints, *, days=None, travelers=None, candidates=None, mandatory=None, pace="Fast", weather=None):
    days = days or len(schedule)
    travelers = travelers or [traveler(pace=pace)]
    result = repair_plan(
        timed(schedule),
        constraints,
        mandatory_visits=mandatory or [],
        candidates=candidates or [],
        travelers=travelers,
        travel_mode="car",
        weather=weather or [],
        budget_fn=budget_fn_for(days),
        pace=pace,
        days=days,
    )
    return result, budget_fn_for(days)


def names(schedule, day=None):
    days = [day] if day else list(schedule)
    return [p["name"] for d in days for p in schedule[d]]


def all_open(schedule):
    return all(p.get("is_open_on_arrival") is not False for places in schedule.values() for p in places)


# ---------------------------------------------------------------------------
# No changes needed
# ---------------------------------------------------------------------------

def test_plan_that_already_meets_constraints_is_left_unchanged():
    schedule = {
        "1": [place("Alpha Temple"), place("Beta Temple", 1)],
        "2": [place("Gamma Temple", 2), place("Delta Temple", 3)],
    }
    constraints = {
        "max_daily_distance_km": 10,
        "min_attractions_per_day": 2,
        "max_budget": 100000,
        "must_visit_locations": ["Gamma Temple"],
        "locations_to_avoid": ["casino"],
    }
    before = timed(schedule)
    result, budget_fn = run(schedule, constraints)
    log = result["repair_log"]

    assert log["status"] == "no_changes_needed"
    assert log["changes"] == []
    assert log["problems_before"] == [] and log["problems_after"] == []
    assert log["stopped_because"] == "All constraints are met."
    assert {d: names(result["day_schedule"], d) for d in before} == {d: names(before, d) for d in before}
    assert result["budget"] == budget_fn(result["day_schedule"], result["travelers"])
    assert result["constraint_analysis"]["all_satisfied"] is True


def test_no_constraints_means_no_repair():
    schedule = {"1": [place("Alpha Temple")]}
    result, _ = run(schedule, {})
    assert result["repair_log"]["status"] == "no_constraints"
    assert result["repair_log"]["changes"] == []


# ---------------------------------------------------------------------------
# Each problem type
# ---------------------------------------------------------------------------

def test_avoided_place_is_removed_and_replaced_with_nearby_place():
    schedule = {"1": [place("Alpha Temple"), place("Royal Casino", 1, category="Nightlife"), place("Beta Temple", 2)]}
    pool = [place("Nearby Shrine", 1.5, score=6)]
    result, _ = run(schedule, {"locations_to_avoid": ["casino"], "min_attractions_per_day": 3}, candidates=pool)
    log = result["repair_log"]
    day = names(result["day_schedule"], "1")

    assert not any("casino" in n.lower() for n in day)
    assert "Nearby Shrine" in day and len(day) == 3
    assert log["status"] == "repaired"
    assert log["changes"][0]["type"] == "replace"
    assert result["constraint_analysis"]["satisfied"]["avoided_locations"] is True


def test_missing_must_visit_replaces_least_important_optional_stop():
    schedule = {"1": [place("Alpha Temple", score=9), place("Weak Temple", 1, score=1), place("Beta Temple", 2, score=8)]}
    pool = [place("Golden Shrine", 1.2, score=7)]
    result, _ = run(schedule, {"must_visit_locations": ["Golden Shrine"]}, candidates=pool, pace="Relaxed")
    day = names(result["day_schedule"], "1")

    assert "Golden Shrine" in day
    assert "Weak Temple" not in day
    assert {"Alpha Temple", "Beta Temple"} <= set(day)
    assert result["repair_log"]["status"] == "repaired"
    assert result["constraint_analysis"]["satisfied"]["must_visit"] is True


def test_fixed_day_must_visit_is_added_to_its_own_day():
    schedule = {"1": [place("Alpha Temple")], "2": [place("Beta Temple", 2)]}
    pool = [place("Golden Shrine", 2.5)]
    mandatory = [{"name": "Golden Shrine", "day": 2}]
    result, _ = run(schedule, {"must_visit_locations": ["Golden Shrine"]}, candidates=pool, mandatory=mandatory)
    assert "Golden Shrine" in names(result["day_schedule"], "2")
    assert "Golden Shrine" not in names(result["day_schedule"], "1")


def test_too_few_attractions_adds_suitable_nearby_places_only():
    schedule = {"1": [place("Alpha Temple")]}
    pool = [
        place("Near Shrine One", 1),
        place("Near Shrine Two", 2),
        place("Far Shrine", 25, score=10),
        place("Avoided Casino Shrine", 0.5),
    ]
    result, _ = run(schedule, {"min_attractions_per_day": 3, "locations_to_avoid": ["casino"]}, candidates=pool)
    day = names(result["day_schedule"], "1")

    assert len(day) == 3
    assert set(day) == {"Alpha Temple", "Near Shrine One", "Near Shrine Two"}
    assert result["repair_log"]["status"] == "repaired"


def test_outdoor_places_are_not_added_on_a_stormy_day():
    schedule = {"1": [place("Alpha Temple")]}
    pool = [place("Sunny Beach", 1, category="Beach"), place("City Museum", 2, category="Museum")]
    storm = [{"date": "2026-12-28", "max_temp": 27, "min_temp": 22, "weather_code": 95}]
    result, _ = run(schedule, {"min_attractions_per_day": 2}, candidates=pool, weather=storm)
    day = names(result["day_schedule"], "1")
    assert "Sunny Beach" not in day
    assert "City Museum" in day


def test_daily_distance_fixed_by_reordering_stops():
    # A -> C -> B zigzags (4 + 2 km); A -> B -> C is 4 km.
    schedule = {"1": [place("Alpha Temple"), place("Charlie Temple", 4), place("Bravo Temple", 2)]}
    result, _ = run(schedule, {"max_daily_distance_km": 5})
    analysis = result["constraint_analysis"]

    assert analysis["satisfied"]["distance"] is True
    assert analysis["daily_distance_audit"]["1"] <= 5
    assert result["repair_log"]["changes"][0]["type"] == "reorder"
    assert sorted(names(result["day_schedule"], "1")) == ["Alpha Temple", "Bravo Temple", "Charlie Temple"]


def test_daily_distance_fixed_by_moving_a_stop_to_another_day():
    schedule = {
        "1": [place("Alpha Temple"), place("Bravo Temple", 1), place("Far Temple", 12)],
        "2": [place("North Temple", 12.5), place("North Shrine", 13)],
    }
    result, _ = run(schedule, {"max_daily_distance_km": 5})
    s = result["day_schedule"]

    assert "Far Temple" in names(s, "2")
    assert result["constraint_analysis"]["satisfied"]["distance"] is True
    assert any(c["type"] == "move" for c in result["repair_log"]["changes"])


def test_daily_distance_fixed_by_swapping_for_a_closer_place():
    schedule = {"1": [place("Alpha Temple"), place("Bravo Temple", 1), place("Far Temple", 12)]}
    pool = [place("Close Shrine", 1.5)]
    result, _ = run(schedule, {"max_daily_distance_km": 5}, candidates=pool)
    day = names(result["day_schedule"], "1")

    assert "Far Temple" not in day and "Close Shrine" in day
    assert result["constraint_analysis"]["satisfied"]["distance"] is True
    assert any(c["type"] == "swap" for c in result["repair_log"]["changes"])


def test_over_budget_uses_cheaper_tier_and_recalculates_cost():
    # Medium, 2 days, 4 stops: 19,580. Hotel to Budget saves 5,940 -> 13,640.
    schedule = {"1": [place("Alpha Temple"), place("Bravo Temple", 1)], "2": [place("Charlie Temple", 2), place("Delta Temple", 3)]}
    result, budget_fn = run(schedule, {"max_budget": 16000})
    log = result["repair_log"]
    t = result["travelers"][0]

    downgrades = [c for c in log["changes"] if c["type"] == "tier_downgrade"]
    assert [c["description"] for c in downgrades] == ["Hotel: Medium to Budget (Asha)"]
    assert t["hotel_tier"] == "Budget" and t["budget"] == "Medium"
    assert "food_tier" not in t and "activity_tier" not in t
    assert t["budget_rules"]["hotel"] == "Hostel or Budget Hotel"
    # Cost comes from calculate_budget for the repaired plan, never an edited total.
    assert result["budget"] == budget_fn(result["day_schedule"], result["travelers"])
    assert result["budget"]["estimated_cost"] == 13640
    assert sum(len(p) for p in result["day_schedule"].values()) == 4
    assert log["status"] == "repaired"


def test_still_over_budget_at_budget_tier_removes_lowest_scored_optional_stops():
    # Budget tier, 2 days, 6 stops: 11,220. One fewer stop: 10,670.
    schedule = {
        "1": [place("Alpha Temple", score=9), place("Weak Temple", 1, score=1), place("Bravo Temple", 2, score=8)],
        "2": [place("Charlie Temple", 3, score=9), place("Delta Temple", 4, score=7), place("Echo Temple", 5, score=6)],
    }
    result, budget_fn = run(
        schedule,
        {"max_budget": 10700, "min_attractions_per_day": 2},
        travelers=[traveler(budget="Budget")],
    )
    s = result["day_schedule"]

    assert "Weak Temple" not in names(s)
    assert all(len(p) >= 2 for p in s.values())
    assert result["budget"] == budget_fn(s, result["travelers"])
    assert result["budget"]["estimated_cost"] <= 10700
    assert [c["type"] for c in result["repair_log"]["changes"]] == ["remove"]


def test_over_budget_and_missing_must_visit_are_both_fixed():
    # Adding the must-visit costs as much or more; budget must still be fixed after it.
    schedule = {"1": [place("Alpha Temple", score=9), place("Bravo Temple", 1, score=8)]}
    pool = [place("Golden Shrine", 1.5)]
    result, budget_fn = run(schedule, {"max_budget": 8000, "must_visit_locations": ["Golden Shrine"]}, candidates=pool)
    analysis = result["constraint_analysis"]
    kinds = {c["problem"] for c in result["repair_log"]["changes"]}

    assert analysis["all_satisfied"] is True
    assert "Golden Shrine" in names(result["day_schedule"])
    assert result["budget"]["estimated_cost"] <= 8000
    assert result["budget"] == budget_fn(result["day_schedule"], result["travelers"])
    assert {"Must-visit places", "Budget"} <= kinds
    assert result["repair_log"]["status"] == "repaired"


# ---------------------------------------------------------------------------
# Hard rules
# ---------------------------------------------------------------------------

def test_must_visit_matching_avoided_keyword_is_never_removed():
    schedule = {"1": [place("Aguada Fort", category="Historic"), place("Bravo Temple", 1)]}
    constraints = {"must_visit_locations": ["Aguada Fort"], "locations_to_avoid": ["fort"]}
    result, _ = run(schedule, constraints)
    log = result["repair_log"]

    assert "Aguada Fort" in names(result["day_schedule"])
    assert log["status"] == "unrepairable"
    assert any("must-visit" in u["reason"] for u in log["unresolved"])


def test_change_that_would_break_opening_hours_is_rejected():
    early_closer = place(
        "Dawn Shrine", 1,
        opening_hours={"opens_minute": 360, "closes_minute": 480, "visit_duration_minutes": 60,
                       "opens": "06:00", "closes": "08:00", "display": "06:00 AM - 08:00 AM", "closed_days": []},
    )
    schedule = {"1": [place("Alpha Temple")]}
    result, _ = run(schedule, {"min_attractions_per_day": 2}, candidates=[early_closer])

    assert "Dawn Shrine" not in names(result["day_schedule"])
    assert all_open(result["day_schedule"])
    unresolved = result["repair_log"]["unresolved"][0]
    assert unresolved["problem"] == "Minimum attractions per day"
    assert "opening hours" in unresolved["reason"]


def test_unverified_must_visit_placeholder_is_flagged_and_not_counted_as_fixed():
    schedule = {"1": [place("Alpha Temple", score=9), place("Bravo Temple", 1, score=2)]}
    result, _ = run(schedule, {"must_visit_locations": ["Secret Lagoon"]})
    log = result["repair_log"]
    added = [p for p in result["day_schedule"]["1"] if p["name"] == "Secret Lagoon"]

    assert added and added[0]["location_verified"] is False
    assert log["status"] == "partially_repaired"
    assert "not verified" in log["stopped_because"]
    assert log["unverified_must_visits"] == [{"name": "Secret Lagoon", "day": "1", "note": "added, location not verified"}]
    assert any(c["type"] == "add_unverified" and "location not verified" in c["description"] for c in log["changes"])
    assert any("location not verified" in w for w in result["constraint_analysis"]["warnings"])


# ---------------------------------------------------------------------------
# Impossible plan and round limit
# ---------------------------------------------------------------------------

def test_impossible_plan_keeps_best_version_and_explains_why():
    # Budget tier hotel alone costs more than the cap; the only must-visit matches an avoided keyword
    # and isn't in the place data. Must-visits win, so it is added (unverified) and the conflict reported.
    schedule = {"1": [place("Alpha Temple"), place("Bravo Temple", 1)]}
    constraints = {
        "max_budget": 1000,
        "min_attractions_per_day": 2,
        "must_visit_locations": ["Royal Casino Palace"],
        "locations_to_avoid": ["casino"],
    }
    before = timed(schedule)
    result, budget_fn = run(schedule, constraints, travelers=[traveler(budget="Budget")])
    log = result["repair_log"]
    reasons = {u["problem"]: u["reason"] for u in log["unresolved"]}

    assert log["status"] == "partially_repaired"
    assert [c["type"] for c in log["changes"]] == ["add_unverified"]
    assert log["stopped_because"] == "No further change improved the plan."
    assert "Royal Casino Palace" in names(result["day_schedule"])
    assert "must-visits take priority" in reasons["Avoided places"]
    assert "not verified" in reasons["Must-visit places"]
    assert "INR" in reasons["Budget"] and "1,000" in reasons["Budget"]
    assert any("Royal Casino Palace" in c for c in result["constraint_analysis"]["conflicts_detected"])
    assert result["budget"] == budget_fn(result["day_schedule"], result["travelers"])


def test_long_trip_is_not_stopped_early_by_round_cap():
    zigzag = lambda d: [place(f"A{d} Temple", d * 30), place(f"C{d} Temple", d * 30 + 4), place(f"B{d} Temple", d * 30 + 2)]
    schedule = {str(d): zigzag(d) for d in range(1, 8)}
    result, _ = run(schedule, {"max_daily_distance_km": 5}, days=7)
    log = result["repair_log"]

    assert log["max_rounds"] == 21
    assert log["rounds"] >= 7
    assert log["status"] == "repaired"
    assert log["stopped_because"] == "All constraints are met."
    assert result["constraint_analysis"]["satisfied"]["distance"] is True


def test_distances_are_recalculated_before_retiming():
    schedule = {"1": [place("Alpha Temple"), place("Charlie Temple", 4), place("Bravo Temple", 2)]}
    result, _ = run(schedule, {"max_daily_distance_km": 5})
    day = result["day_schedule"]["1"]
    # Recomputed legs match the new order, and timings follow from them.
    audit = evaluate_constraints_satisfaction(result["day_schedule"], result["budget"], {"max_daily_distance_km": 5})
    assert audit["daily_distance_audit"]["1"] == result["constraint_analysis"]["daily_distance_audit"]["1"]
    assert day[1]["travel_from_previous_km"] is not None and day[1]["travel_from_previous_km"] <= 2.5
    assert all_open(result["day_schedule"])


# ---------------------------------------------------------------------------
# Planner integration
# ---------------------------------------------------------------------------

def test_planner_saves_repair_log_and_consistent_budget():
    client = TestClient(app)
    payload = {
        "source": "Hyderabad, Telangana, India",
        "destination": "Goa, India",
        "days": 2,
        "travelers": [{"name": "Sarah", "interests": ["Beaches"], "budget": "Medium", "pace": "Balanced"}],
        "mandatory_visits": [],
        "travel_mode": "car",
        "constraints": {"max_budget": 20000.0, "min_attractions_per_day": 2},
    }
    res = client.post("/planner/", json=payload)
    assert res.status_code == 200, res.text
    trip = load_trip(res.json()["trip_id"])["trip"]
    log = trip["repair_log"]

    assert trip["dashboard"]["repair_log"] == log
    assert log["status"] in {"no_changes_needed", "repaired", "partially_repaired", "unrepairable"}
    for key in ("problems_before", "changes", "problems_after", "unresolved", "stopped_because"):
        assert key in log
    # Budget saved with the trip matches the repaired schedule and travelers.
    recomputed = calculate_budget(
        trip["travelers"], trip["days"], trip["travel_mode"], trip["hotels"], trip["places"],
        scheduled_activity_count=sum(len(p) for p in trip["day_schedule"].values()),
    )
    assert trip["budget"]["estimated_cost"] == recomputed["estimated_cost"]
    assert trip["constraint_analysis"]["details"]["estimated_total_cost"] == recomputed["estimated_cost"]


# ---------------------------------------------------------------------------
# Regression: options must not share place objects
# ---------------------------------------------------------------------------

def _clock_minutes(label):
    hhmm, period = label.split()
    hour, minute = (int(x) for x in hhmm.split(":"))
    hour = hour % 12 + (12 if period == "PM" else 0)
    return hour * 60 + minute


def assert_plan_consistent(schedule):
    from backend.services.planner.distance import haversine

    for day, places in schedule.items():
        for i, p in enumerate(places):
            if i == 0:
                assert not p.get("travel_from_previous_km"), f"Day {day}: first stop {p['name']} has a travel distance"
                continue
            prev = places[i - 1]
            actual = round(haversine(prev["lat"], prev["lon"], p["lat"], p["lon"]), 2)
            expected = actual if actual > 0.05 else None  # opening-hours scheduler convention
            assert p.get("travel_from_previous_km") == expected, (
                f"Day {day}: {p['name']} says {p.get('travel_from_previous_km')} km from {prev['name']}, actual {actual} km"
            )
        arrivals = [_clock_minutes(p["arrival_time"]) for p in places]
        assert arrivals == sorted(arrivals), f"Day {day}: arrival times out of order {[p['arrival_time'] for p in places]}"


def test_must_visit_replace_and_add_options_do_not_share_the_new_place():
    # Day has room (Fast pace allows 5) and an optional stop, so _fix_must builds both a
    # "replace" and an "add" option with the same must-visit for the same day.
    schedule = {"1": [place("Alpha Temple", score=9), place("Weak Temple", 3, score=1), place("Bravo Temple", 6, score=8)]}
    pool = [place("Golden Shrine", 3.2, score=7)]
    result, _ = run(schedule, {"must_visit_locations": ["Golden Shrine"]}, candidates=pool, pace="Fast")

    assert "Golden Shrine" in names(result["day_schedule"], "1")
    assert result["repair_log"]["status"] == "repaired"
    assert_plan_consistent(result["day_schedule"])


def test_every_fixer_leaves_consistent_distances_and_times():
    schedule = {
        "1": [place("Alpha Temple"), place("Royal Casino", 1, category="Nightlife"), place("Far Temple", 12)],
        "2": [place("North Temple", 12.5)],
    }
    pool = [place("Golden Shrine", 1.5), place("Close Shrine", 1.2), place("North Shrine", 13)]
    constraints = {
        "locations_to_avoid": ["casino"],
        "must_visit_locations": ["Golden Shrine"],
        "min_attractions_per_day": 2,
        "max_daily_distance_km": 5,
    }
    result, _ = run(schedule, constraints, candidates=pool)
    assert result["constraint_analysis"]["all_satisfied"] is True
    assert_plan_consistent(result["day_schedule"])


# ---------------------------------------------------------------------------
# Fix 1: repair uses the shared whole-word avoid rule (name, category, kinds)
# ---------------------------------------------------------------------------

def test_repair_removes_place_whose_category_matches_avoided_word():
    schedule = {"1": [place("Alpha Temple"), place("Copper Collection Hall", 1, category="Museums",
                                                  kinds="museums,cultural"), place("Beta Temple", 2)]}
    pool = [place("Nearby Shrine", 1.5), place("Old Archive", 1.2, category="Museums", kinds="museums")]
    result, _ = run(schedule, {"locations_to_avoid": ["museum"], "min_attractions_per_day": 3}, candidates=pool)
    day = names(result["day_schedule"], "1")
    assert "Copper Collection Hall" not in day
    assert "Old Archive" not in day
    assert "Nearby Shrine" in day
    assert result["constraint_analysis"]["satisfied"]["avoided_locations"] is True


def test_repair_adds_real_must_visit_even_if_it_matches_avoided_word_and_reports_conflict():
    schedule = {"1": [place("Alpha Temple", score=9), place("Weak Temple", 1, score=1)]}
    pool = [place("Garnet Beach", 1.2, category="Beaches", kinds="beaches,natural")]
    result, _ = run(schedule, {"must_visit_locations": ["Garnet Beach"], "locations_to_avoid": ["beach"]}, candidates=pool)
    added = [p for p in result["day_schedule"]["1"] if p["name"] == "Garnet Beach"]
    log = result["repair_log"]
    assert added and added[0].get("location_verified") is not False  # the real place, not a placeholder
    assert any("must-visit" in u["reason"] for u in log["unresolved"])
    assert any("Garnet Beach" in c for c in result["constraint_analysis"]["conflicts_detected"])


# ---------------------------------------------------------------------------
# Fix 2: repair moves a fixed-day must-visit back to its day
# ---------------------------------------------------------------------------

def test_repair_moves_fixed_day_must_visit_back_to_its_day():
    schedule = {
        "1": [place("Golden Shrine", 1), place("Alpha Temple", 0, score=9)],
        "2": [place("Beta Temple", 2, score=8), place("Weak Temple", 2.5, score=1)],
    }
    mandatory = [{"name": "Golden Shrine", "day": 2}]
    result, _ = run(schedule, {"must_visit_locations": ["Golden Shrine"]}, mandatory=mandatory,
                    candidates=[place("Golden Shrine", 1)])
    assert "Golden Shrine" in names(result["day_schedule"], "2")
    assert "Golden Shrine" not in names(result["day_schedule"], "1")
    assert result["constraint_analysis"]["satisfied"]["must_visit"] is True
    assert result["repair_log"]["status"] == "repaired"
    assert sum(len(p) for p in result["day_schedule"].values()) == 4


# ---------------------------------------------------------------------------
# Fix 3: distance last resort (remove lowest-scored optional stop) + honest reason
# ---------------------------------------------------------------------------

def test_distance_last_resort_removes_lowest_scored_optional_stop_that_helps():
    # One day, nothing to swap in, no other day: only a removal can fix it.
    schedule = {"1": [place("Alpha Temple", score=9), place("Near Temple", 0.5, score=1), place("Far Temple", 12, score=3)]}
    result, _ = run(schedule, {"max_daily_distance_km": 5})
    day = names(result["day_schedule"], "1")
    assert "Far Temple" not in day
    assert day.count("Alpha Temple") == 1 and "Near Temple" in day
    assert result["constraint_analysis"]["satisfied"]["distance"] is True
    removes = [c for c in result["repair_log"]["changes"] if c["type"] == "remove"]
    assert len(removes) == 1 and "Far Temple" in removes[0]["description"]


def test_distance_removal_never_goes_below_minimum_and_reason_is_accurate():
    schedule = {"1": [place("Alpha Temple", score=9), place("Near Temple", 0.5, score=1), place("Far Temple", 12, score=3)]}
    result, _ = run(schedule, {"max_daily_distance_km": 5, "min_attractions_per_day": 3})
    assert len(result["day_schedule"]["1"]) == 3
    reason = next(u["reason"] for u in result["repair_log"]["unresolved"] if u["problem"] == "Daily travel distance")
    assert "higher-priority" not in reason
    assert "reduced" in reason


def test_distance_removal_keeps_one_stop_per_day_without_minimum():
    schedule = {"1": [place("Alpha Temple", score=9), place("Far Temple", 12, score=3)]}
    result, _ = run(schedule, {"max_daily_distance_km": 5})
    assert names(result["day_schedule"], "1") == ["Alpha Temple"]
    schedule = {"1": [place("Solo Temple")]}
    result, _ = run(schedule, {"max_daily_distance_km": 5})
    assert names(result["day_schedule"], "1") == ["Solo Temple"]


# ---------------------------------------------------------------------------
# Fix 6: an unreachable budget changes nothing and states the lowest possible cost
# ---------------------------------------------------------------------------

def test_unreachable_budget_undoes_tier_changes_and_removals_and_states_lowest_cost():
    schedule = {"1": [place("Alpha Temple", score=9), place("Bravo Temple", 1, score=2)],
                "2": [place("Charlie Temple", 2), place("Delta Temple", 3, score=1)]}
    travelers = [traveler("Asha", "Medium"), traveler("Ravi", "Luxury")]
    before = timed(schedule)
    result, budget_fn = run(schedule, {"max_budget": 5000}, travelers=copy.deepcopy(travelers))
    log = result["repair_log"]

    assert log["changes"] == []
    assert log["status"] == "unrepairable"
    assert result["travelers"] == travelers
    assert names(result["day_schedule"]) == names(before)
    # Lowest possible: every tier Budget and 1 stop per day.
    cheapest = budget_fn({"1": [{}], "2": [{}]},
                         [dict(t, hotel_tier="Budget", food_tier="Budget", activity_tier="Budget") for t in travelers])
    reason = next(u["reason"] for u in log["unresolved"] if u["problem"] == "Budget")
    assert f"INR {cheapest['estimated_cost']:,}" in reason
    assert "5,000" in reason
