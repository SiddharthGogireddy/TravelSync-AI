"""
Regression tests for planner bugs found by the constraint repair benchmark
(benchmarks/results.md, "before fixes").
"""

import copy
import os
import sys

sys.path.insert(0, os.path.abspath("."))

from starlette.testclient import TestClient

from backend.app import app
from backend.services.planner.constraint_engine import (
    avoid_match,
    evaluate_constraints_satisfaction,
    filter_avoided_locations,
)
from backend.services.storage.trip_store import load_trip


def otm(name, kinds, lat=15.5, lon=73.8):
    """A raw OpenTripMap place (has 'kinds', no 'category')."""
    return {"xid": name, "name": name, "kinds": kinds, "dist": 1000, "point": {"lat": lat, "lon": lon}}


def stop(name, category="Temple", day_lat=15.5, **extra):
    p = {"name": name, "category": category, "lat": day_lat, "lon": 73.8, "travel_from_previous_km": 0}
    p.update(extra)
    return p


# ---------------------------------------------------------------------------
# Fix 1: one whole-word avoid rule for name, category and all OpenTripMap kinds
# ---------------------------------------------------------------------------

def test_filter_avoids_category_from_raw_opentripmap_kinds():
    places = [
        otm("Copper Collection Hall", "museums,cultural,interesting_places"),
        otm("Opal Temple", "religion,temples,interesting_places"),
        otm("Lantern Garden", "gardens_and_parks,natural"),
    ]
    allowed, excluded = filter_avoided_locations(places, ["museum", "religion"])
    assert [p["name"] for p in allowed] == ["Lantern Garden"]
    assert {p["name"] for p in excluded} == {"Copper Collection Hall", "Opal Temple"}


def test_avoid_matches_whole_words_and_plurals_only():
    assert avoid_match({"name": "Small Temple", "kinds": "religion"}, ["mall"]) is None
    assert avoid_match({"name": "Mehr Bazaar", "category": "Malls"}, ["Mall"]) == "Mall"
    assert avoid_match({"name": "Coral Sands", "kinds": "beaches,natural"}, ["beach"]) == "beach"
    assert avoid_match({"name": "Ivory Art Gallery House", "kinds": "museums"}, ["galleries"]) == "galleries"
    assert avoid_match({"name": "Old Fortress Road", "kinds": "historic"}, ["fort"]) is None
    assert avoid_match({"name": "Banyan Hill Fort", "kinds": "fortifications"}, ["fort"]) == "fort"
    assert avoid_match({"name": "Teak Old Gate", "kinds": "historic_architecture,historic"}, ["historic architecture"]) == "historic architecture"


def test_filter_keeps_must_visit_that_matches_an_avoided_word():
    places = [otm("Garnet Beach", "beaches,natural"), otm("Coral Sands", "beaches,natural")]
    allowed, excluded = filter_avoided_locations(places, ["beach"], protected_names=["Garnet Beach"])
    assert [p["name"] for p in allowed] == ["Garnet Beach"]
    assert [p["name"] for p in excluded] == ["Coral Sands"]


def test_constraint_check_flags_category_match_and_reports_must_visit_conflict():
    schedule = {"1": [stop("Copper Collection Hall", category="Museums"), stop("Garnet Beach", category="Beaches")]}
    res = evaluate_constraints_satisfaction(
        schedule, {"estimated_cost": 0},
        {"locations_to_avoid": ["museum", "beach"], "must_visit_locations": ["Garnet Beach"]},
    )
    assert res["satisfied"]["avoided_locations"] is False
    assert "museum" in res["details"]["avoided_locations_violated"]
    assert any("Garnet Beach" in c and "beach" in c for c in res["conflicts_detected"])


def test_constraint_check_accepts_avoided_locations_alias_without_substring_false_positive():
    schedule = {"1": [stop("Small Temple")]}
    res = evaluate_constraints_satisfaction(schedule, {"estimated_cost": 0}, {"avoided_locations": ["mall"]})
    assert res["satisfied"]["avoided_locations"] is True


def test_planner_excludes_places_whose_kinds_match_avoided_word():
    # conftest's mocked OpenTripMap returns "Famous Bistro" with kinds "foods,restaurants".
    client = TestClient(app)
    payload = {
        "source": "Hyderabad, Telangana, India",
        "destination": "Goa, India",
        "days": 2,
        "travelers": [{"name": "Sarah", "interests": ["Food", "History"], "budget": "Medium", "pace": "Balanced"}],
        "mandatory_visits": [],
        "travel_mode": "car",
        "constraints": {"locations_to_avoid": ["restaurant"]},
    }
    res = client.post("/planner/", json=payload)
    assert res.status_code == 200, res.text
    trip = load_trip(res.json()["trip_id"])["trip"]
    names = [p["name"] for places in trip["day_schedule"].values() for p in places]
    assert "Famous Bistro" not in names
    assert trip["constraint_analysis"]["satisfied"]["avoided_locations"] is True


# ---------------------------------------------------------------------------
# Fix 2: fixed-day must-visits stay on their day
# ---------------------------------------------------------------------------

RAIN_ON_DAY_2 = [
    {"date": "2027-01-04", "max_temp": 30, "min_temp": 20, "weather_code": 0},
    {"date": "2027-01-05", "max_temp": 26, "min_temp": 21, "weather_code": 63},
]


def test_weather_replanning_does_not_move_fixed_day_must_visit_off_its_day():
    from backend.services.planner.weather_planner import replan_trip_for_weather

    schedule = {
        "1": [stop("City Museum", category="Museums")],
        "2": [stop("Ivory Sands", category="Beaches")],  # outdoor, rainy day, fixed to Day 2
    }
    updated, report = replan_trip_for_weather(
        copy.deepcopy(schedule), RAIN_ON_DAY_2, available_places=[],
        mandatory_names={"ivory sands"}, fixed_day_names={"ivory sands"},
    )
    assert [p["name"] for p in updated["2"]] == ["Ivory Sands"]
    assert [p["name"] for p in updated["1"]] == ["City Museum"]
    assert any(d["action"] == "retained_mandatory_with_advisory" for d in report["decisions"])


def test_weather_replanning_does_not_swap_a_fixed_day_must_visit_onto_another_day():
    from backend.services.planner.weather_planner import replan_trip_for_weather

    schedule = {
        "1": [stop("City Museum", category="Museums")],  # indoor, fixed to Day 1
        "2": [stop("Coral Sands", category="Beaches")],
    }
    updated, _ = replan_trip_for_weather(
        copy.deepcopy(schedule), RAIN_ON_DAY_2, available_places=[],
        mandatory_names={"city museum"}, fixed_day_names={"city museum"},
    )
    assert "City Museum" in [p["name"] for p in updated["1"]]


def test_constraint_check_flags_must_visit_on_the_wrong_day():
    schedule = {"1": [stop("Ivory Sands")], "2": [stop("Alpha Temple")]}
    res = evaluate_constraints_satisfaction(
        schedule, {"estimated_cost": 0}, {"must_visit_locations": ["Ivory Sands"]},
        mandatory_visits=[{"name": "Ivory Sands", "day": 2}],
    )
    assert res["satisfied"]["must_visit"] is False
    assert res["details"]["must_visit_wrong_day"] == [{"name": "Ivory Sands", "day": 2, "scheduled_days": ["1"]}]
    assert any("Day 2" in e for e in res["explanations"])


# ---------------------------------------------------------------------------
# Fix 4: opening-hours replacements are used once per trip and inserted as copies
# ---------------------------------------------------------------------------

EARLY_CLOSE = {"opens_minute": 360, "closes_minute": 420, "visit_duration_minutes": 60,
               "opens": "06:00", "closes": "07:00", "display": "06:00 AM - 07:00 AM", "closed_days": []}


def test_opening_hours_replacement_is_not_reused_across_days_and_is_a_copy():
    from backend.services.planner.opening_hours_scheduler import apply_opening_hours_to_schedule

    alternative = stop("Spare Shrine", day_lat=15.51)
    schedule = {
        "1": [stop("Alpha Temple"), stop("Dawn Shrine", day_lat=15.502, opening_hours=dict(EARLY_CLOSE))],
        "2": [stop("Beta Temple"), stop("Sunrise Shrine", day_lat=15.503, opening_hours=dict(EARLY_CLOSE))],
    }
    updated, notes = apply_opening_hours_to_schedule(schedule, "car", available_places=[alternative])
    names = [p["name"] for places in updated.values() for p in places]
    assert names.count("Spare Shrine") == 1, names
    assert all(p is not alternative for places in updated.values() for p in places)
    assert "arrival_time" not in alternative  # the pool entry itself was never edited


# ---------------------------------------------------------------------------
# Fix 5: the scheduler clock never goes backwards
# ---------------------------------------------------------------------------

def _minutes(label):
    hhmm, period = label.split()
    h, m = (int(x) for x in hhmm.split(":"))
    return (h % 12 + (12 if period == "PM" else 0)) * 60 + m


def test_scheduler_clock_never_goes_backwards_when_stops_cannot_fit():
    from backend.services.planner.opening_hours_scheduler import schedule_day_opening_hours

    places = [
        stop("Alpha Temple"),
        stop("Dawn Shrine", day_lat=15.502, opening_hours=dict(EARLY_CLOSE)),
        stop("Sunrise Shrine", day_lat=15.504, opening_hours=dict(EARLY_CLOSE)),
        stop("Beta Temple", day_lat=15.506),
    ]
    scheduled, _ = schedule_day_opening_hours(copy.deepcopy(places), "car", "08:00", available_alternatives=[])
    arrivals = [_minutes(p["arrival_time"]) for p in scheduled]
    departures = [_minutes(p["departure_time"]) for p in scheduled]
    assert arrivals == sorted(arrivals), [p["arrival_time"] for p in scheduled]
    assert all(d >= a for a, d in zip(arrivals, departures))
    assert all(departures[i] <= arrivals[i + 1] for i in range(len(scheduled) - 1))
    closed = [p for p in scheduled if p["name"] in ("Dawn Shrine", "Sunrise Shrine")]
    assert all(p["is_open_on_arrival"] is False for p in closed)
    assert all("Closed" in p["timing_status"] for p in closed)
    assert len(scheduled) == 4
