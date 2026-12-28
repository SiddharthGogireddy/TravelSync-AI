"""Food words must match whole words, so a tomb ('Maqbara') is not a bar."""
import pytest

from backend.services.planner.attraction_ranker import rank_places
from backend.services.planner.meal_and_break_engine import find_nearest_food_place
from backend.services.planner.opening_hours_scheduler import resolve_place_opening_hours
from backend.services.planner.preference_matcher import match_preferences

NOT_FOOD = [("Bibi Ka Maqbara", "Tombs"), ("Barabar Caves", "Caves"), ("Barsana", "Towns"),
            ("Kanakabarathi Steps", "Barrages"), ("Seafoodie Rock", "Rocks")]
FOOD = [("Blue Bar", "Amusements"), ("The Bars", "Other"), ("Cafes of Panjim", "Other"), ("Paradise", "Restaurants"),
        ("Street 5", "Foods"), ("Amma's Kitchen", "Other"), ("Food Court", "Other"), ("City Bakeries", "Other"),
        ("Shah Dhaba", "Other"), ("Café Noor", "Other"), ("Punjabi Dhabas", "Other")]


def _place(name, category):
    return {"name": name, "category": category, "lat": 17.0, "lon": 78.0, "distance_km": 3}


@pytest.mark.parametrize("name,category", NOT_FOOD)
def test_names_that_only_contain_a_food_word_are_not_food(name, category):
    assert find_nearest_food_place(17.0, 78.0, [_place(name, category)], set())["name"] != name
    assert resolve_place_opening_hours(_place(name, category))["opens"] != "11:30"


@pytest.mark.parametrize("name,category", FOOD)
def test_real_food_places_are_still_found(name, category):
    assert find_nearest_food_place(17.0, 78.0, [_place(name, category)], set())["name"] == name
    assert resolve_place_opening_hours(_place(name, category))["opens"] == "11:30"


@pytest.mark.parametrize("interest", ["Food", "Nightlife"])
def test_interests_match_whole_words(interest):
    traveler = [{"name": "A", "interests": [interest], "budget": "Medium", "pace": "Balanced"}]
    places = [_place("Dam", "Barrages"), _place("Corner", "Bars")]
    matched = {p["category"]: p["matched_interests"] for p in match_preferences(places, traveler)}
    assert matched == {"Barrages": [], "Bars": [interest]}
    scores = {p["category"]: p["score"] for p in rank_places([_place("Dam", "Barrages"), _place("Corner", "Bars")], traveler)}
    assert scores["Bars"] > scores["Barrages"]
