"""The form sends Low/Medium/High; pricing uses Budget/Medium/Luxury. Both must cost the same."""
import asyncio

import pytest
from starlette.testclient import TestClient

from backend.app import app
from backend.models.trip import SuggestDatesRequest, TripRequest
from backend.services.planner import itinerary
from backend.services.planner.budget_engine import get_budget_rules
from backend.services.planner.budget_tracker import calculate_budget
from backend.services.planner.meal_and_break_engine import find_nearest_food_place
from backend.services.storage.trip_store import load_trip, save_trip

client = TestClient(app)
PAIRS = [("Low", "Budget"), ("low", "Budget"), (" LOW ", "Budget"), ("budget", "Budget"), ("Medium", "Medium"),
         ("mEdIuM", "Medium"), ("High", "Luxury"), ("HIGH", "Luxury"), ("luxury", "Luxury")]


def _body(level, **extra):
    return {"source": "Hyderabad", "destination": "Goa", "days": 2, "travel_mode": "car",
            "travelers": [{"name": "Asha", "budget": level, "interests": ["history"], "pace": "Balanced"}], **extra}


def _cost(level, days=2, stops=6):
    return calculate_budget([{"name": "Asha", "budget": level}], days, "car", [], [], scheduled_activity_count=stops)


@pytest.mark.parametrize("sent,stored", PAIRS)
def test_level_is_converted_when_the_request_arrives(sent, stored):
    assert TripRequest(**_body(sent)).travelers[0].budget == stored


@pytest.mark.parametrize("sent,stored", PAIRS)
def test_pricing_and_hotel_rules_accept_every_spelling(sent, stored):
    assert _cost(sent) == _cost(stored)
    assert get_budget_rules(sent) == get_budget_rules(stored)


def test_low_is_cheaper_than_medium_and_high_is_dearer():
    assert _cost("Low")["categories"]["hotel"] == 2 * 1800
    assert _cost("High")["categories"]["hotel"] == 2 * 9000


@pytest.mark.parametrize("form,priced", [("Low", "Budget"), ("High", "Luxury")])
def test_whole_trip_is_the_same_for_both_spellings(form, priced):
    a, b = (asyncio.run(itinerary.build_trip(TripRequest(**_body(x))))["trip"] for x in (form, priced))
    for key in ("budget", "travelers", "meals_and_breaks", "day_schedule"):
        assert a[key] == b[key]


@pytest.mark.parametrize("level,price_tier", [("Budget", "Budget ($)"), ("Luxury", "Fine Dining ($$$)")])
def test_meal_suggestions_follow_the_converted_level(level, price_tier):
    assert find_nearest_food_place(15.0, 74.0, [], set(), "lunch", level)["price_tier"] == price_tier


@pytest.mark.parametrize("bad", ["cheap", "", "20000"])
def test_unknown_level_is_a_clear_error(bad):
    res = client.post("/planner/", json=_body(bad))
    assert res.status_code == 422
    assert "Choose Low, Medium or High" in res.json()["message"]
    for priced in (lambda: _cost(bad), lambda: get_budget_rules(bad)):
        with pytest.raises(ValueError, match="Choose Low, Medium or High"):
            priced()


def test_date_suggestions_use_the_same_levels():
    assert SuggestDatesRequest(destination="Goa", budget="HIGH").budget == "Luxury"
    with pytest.raises(ValueError, match="Choose Low, Medium or High"):
        SuggestDatesRequest(destination="Goa", budget="cheap")


def _saved(level, hotel, food, activities):
    subtotal = hotel + food + activities + 2400
    total = subtotal + round(subtotal * 0.1)
    return {"trip": {"source": "Hyderabad", "destination": "Goa", "days": 2, "travel_mode": "car", "places": [],
                     "hotels": [], "travelers": [{"name": "Asha", "budget": level, "interests": []}],
                     "day_schedule": {"1": [{"name": "Fort"}], "2": [{"name": "Beach"}]},
                     "budget": {"total_budget": total, "estimated_cost": total, "remaining": 0, "status": "Near Budget",
                                "categories": {"hotel": hotel, "food": food, "transport": 2400,
                                               "activities": activities, "emergency": round(subtotal * 0.1)}}}}


@pytest.mark.parametrize("level,stored", [("Low", "Budget"), ("High", "Luxury"), ("medium", "Medium")])
def test_saved_trip_is_converted_and_repriced_when_loaded(level, stored):
    # Older versions priced these levels with the fallback 2500 / 800 / 700.
    trip = load_trip(save_trip(_saved(level, 5000, 1600, 1400)))["trip"]
    assert trip["travelers"][0]["budget"] == stored
    assert trip["budget"]["categories"] == _cost(stored, stops=2)["categories"]
    assert trip["budget"]["estimated_cost"] == _cost(stored, stops=2)["estimated_cost"]


def test_saved_amounts_the_user_rearranged_are_kept():
    trip = load_trip(save_trip(_saved("High", 7777, 1600, 1400)))["trip"]
    assert trip["travelers"][0]["budget"] == "Luxury"
    assert trip["budget"]["categories"]["hotel"] == 7777


def test_saved_trip_with_unknown_level_opens_with_an_error_and_cannot_be_repriced():
    trip_id = save_trip(_saved("cheap", 5000, 1600, 1400))
    opened = client.get(f"/trip/{trip_id}")
    assert opened.status_code == 200
    assert "Choose Low, Medium or High" in opened.json()["trip"]["budget_level_error"]
    res = client.post(f"/trip/{trip_id}/switch-transport", json={"travel_mode": "flight"})
    assert res.status_code == 400
    assert "Choose Low, Medium or High" in res.json()["detail"]
    assert load_trip(trip_id)["trip"]["travel_mode"] == "car"


def test_import_converts_known_levels_and_rejects_unknown_ones():
    res = client.post("/trip/import", json=_saved("High", 5000, 1600, 1400))
    assert res.status_code == 200, res.text
    assert load_trip(res.json()["trip_id"])["trip"]["travelers"][0]["budget"] == "Luxury"
    bad = client.post("/trip/import", json=_saved("cheap", 5000, 1600, 1400))
    assert bad.status_code == 400
    assert "Choose Low, Medium or High" in bad.json()["detail"]
