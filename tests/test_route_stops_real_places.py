"""Route stops must be real places from the places API, never invented ones."""
import asyncio
import json
import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from backend.app import app
from backend.models.trip import TripRequest
from backend.services.planner import itinerary, multi_destination
from backend.services.storage.trip_store import load_all_trips, load_trip, load_trip_record, save_trip

client = TestClient(app)
REPO = Path(__file__).resolve().parents[1]

INVENTED = [
    "Scenic Valley Viewpoint", "Highway Heritage Dhaba & Tea Garden", "Ancient Rock-Cut Caves",
    "Riverside Waterfall Rest Area", "Terrace View Botanical Nursery", "Hilltop Fortress Gateway",
]
# Straight test roads along latitude 17: A (78.0) -> B (80.0) -> C (82.0)
CITIES = {"alpha": (17.0, 78.0), "beta": (17.0, 80.0), "gamma": (18.0, 80.0)}


def _place(name, lat, lon, kinds="historic,interesting_places"):
    return {"xid": name, "name": name, "kinds": kinds, "rate": 3, "dist": 1000, "point": {"lat": lat, "lon": lon}}


CITY_PLACES = {
    "beta": [_place(f"Beta Sight {i}", 17.0 + i / 200, 80.0) for i in range(1, 10)],
    "gamma": [_place(f"Gamma Sight {i}", 18.0 + i / 200, 80.0) for i in range(1, 10)],
}
ROAD_PLACES = [
    _place("Midway Fort", 17.02, 79.0),                # ~2 km off Alpha -> Beta
    _place("Second Leg Temple", 17.5, 80.02),          # ~2 km off Beta -> Gamma
    _place("Far Away Lake", 17.4, 79.0),               # ~44 km off the road
    _place("", 17.01, 79.0),                           # no name
]


@pytest.fixture
def world(monkeypatch):
    """Fake network layer for both planners. world['road'] is what the API knows along the roads."""
    state = {"road": ROAD_PLACES}

    async def search(name):
        lat, lon = CITIES[name.split(",")[0].strip().lower()]
        return {"lat": str(lat), "lon": str(lon), "display_name": name}

    async def route(lon1, lat1, lon2, lat2):
        coords = [[lon1 + (lon2 - lon1) * i / 100, lat1 + (lat2 - lat1) * i / 100] for i in range(101)]
        return {"routes": [{"distance": 200000, "duration": 14400, "geometry": {"coordinates": coords}}]}

    async def places(lat, lon, radius=50000, limit=100):
        for city, found in CITY_PLACES.items():
            if (lat, lon) == CITIES[city]:
                return found
        from backend.services.planner.distance import haversine
        return [p for p in state["road"]
                if haversine(lat, lon, p["point"]["lat"], p["point"]["lon"]) * 1000 <= radius]

    async def hotels(lat, lon):
        return []

    for mod in (itinerary, multi_destination):
        monkeypatch.setattr(mod, "search_location", search)
        monkeypatch.setattr(mod, "get_route", route)
        monkeypatch.setattr(mod, "get_places", places)
        monkeypatch.setattr(mod, "get_hotels", hotels)
    return state


def _plan(multi=False, **constraints):
    req = dict(source="Alpha", destination="Beta", days=2, travel_mode="car",
               travelers=[{"name": "A", "budget": "Medium", "interests": ["history"], "pace": "Balanced"}],
               constraints=constraints or None)
    if multi:
        req["destinations"] = [{"name": "Beta", "days": 1}, {"name": "Gamma", "days": 1}]
    return asyncio.run(itinerary.build_trip(TripRequest(**req)))["trip"]


def _assert_nothing_invented(obj):
    text = json.dumps(obj, default=str)
    assert [n for n in INVENTED if json.dumps(n)[1:-1] in text] == []


@pytest.mark.parametrize("multi", [False, True])
def test_new_trips_contain_no_invented_stops(world, multi):
    _assert_nothing_invented(_plan(multi))


def test_route_stops_are_real_places_near_the_road(world):
    stops = _plan()["route_attractions"]
    assert [s["name"] for s in stops] == ["Midway Fort"]
    stop = stops[0]
    assert (stop["lat"], stop["lon"]) == (17.02, 79.0)       # real coordinates, not shifted
    assert stop["corridor_progress_percent"] == pytest.approx(50, abs=2)
    assert stop["detour_distance_km"] == pytest.approx(4, abs=1)
    assert stop["is_route_stop"] and stop["day_evaluations"]


def test_multi_destination_checks_every_leg_of_the_real_route(world):
    assert {s["name"] for s in _plan(multi=True)["route_attractions"]} == {"Midway Fort", "Second Leg Temple"}


@pytest.mark.parametrize("multi", [False, True])
def test_no_real_places_means_no_stops(world, multi):
    world["road"] = []
    assert _plan(multi)["route_attractions"] == []


def test_avoided_places_are_not_offered_as_route_stops(world):
    assert _plan(locations_to_avoid=["fort"])["route_attractions"] == []


def test_unknown_route_gives_no_stops():
    from backend.services.planner.route_attractions import discover_route_attractions

    async def places(lat, lon, radius=0, limit=0):
        return ROAD_PLACES

    assert asyncio.run(discover_route_attractions({}, fetch_places=places)) == []


def _old_trip():
    fake = {"name": INVENTED[1], "category": "Foods", "lat": 17.1, "lon": 78.2, "is_route_stop": True,
            "travel_from_previous_km": 9.0, "travel_time_minutes": 20}
    a = {"name": "Beta Sight 1", "category": "Historic", "lat": 17.0, "lon": 80.0}
    b = {"name": "Beta Sight 2", "category": "Historic", "lat": 17.0, "lon": 80.1, "travel_from_previous_km": 200.0}
    repeat = {**fake, "name": f"{INVENTED[1]} (Repeat Visit)", "is_en_route": True}
    meals = {"1": {"day": 1, "meals": [{"meal_type": "Lunch", "name": INVENTED[1], "near_location": INVENTED[0],
                                        "cuisine": "Foods", "estimated_cost_per_person": 650}], "rest_breaks": []}}
    return {"trip": {"source": "Alpha", "destination": "Beta", "days": 1, "travel_mode": "car",
                     "travelers": [{"name": "A", "budget": "Medium"}],
                     "places": [a, b, fake], "route_attractions": [fake],
                     "day_schedule": {"1": [a, fake, repeat, b]}, "meals_and_breaks": meals,
                     "dashboard": {"attraction_count": 4, "total_activities": 4, "activities_per_day": 4.0}},
            "dashboard": {"attraction_count": 4, "total_activities": 4, "activities_per_day": 4.0}}


@pytest.mark.parametrize("backend", ["json", "sqlite"])
def test_saved_trips_are_cleaned_when_loaded(monkeypatch, backend):
    monkeypatch.setenv("TRIP_STORAGE_BACKEND", backend)
    trip_id = save_trip(_old_trip())
    listed = [t for t in load_all_trips() if t["id"] == trip_id]
    for data in (load_trip(trip_id), load_trip_record(trip_id)["data"], listed[0]["data"]):
        _assert_nothing_invented(data)
        day = data["trip"]["day_schedule"]["1"]
        assert [p["name"] for p in day] == ["Beta Sight 1", "Beta Sight 2"]
        assert day[1]["travel_from_previous_km"] == pytest.approx(10.6, abs=0.2)  # measured from Sight 1 again
        assert data["dashboard"]["total_activities"] == 2


def test_api_and_pdf_of_a_saved_trip_show_no_invented_stops():
    from io import BytesIO
    pypdf = pytest.importorskip("pypdf")
    trip_id = save_trip(_old_trip())
    _assert_nothing_invented(client.get(f"/trip/{trip_id}").json())
    pdf = client.get(f"/trip/{trip_id}/pdf")
    assert pdf.status_code == 200
    text = " ".join(page.extract_text() for page in pypdf.PdfReader(BytesIO(pdf.content)).pages)
    text = re.sub(r"\s+", " ", text)
    assert "Beta Sight 1" in text
    assert [n for n in INVENTED if n in text] == []


def test_invented_stops_cannot_be_added_through_the_api():
    trip_id = save_trip(_old_trip())
    res = client.post(f"/trip/{trip_id}/add-route-stop", json={"day": 1, "route_stop": {"name": INVENTED[0]}})
    assert res.status_code == 400


def test_trip_page_says_when_there_are_no_stops():
    page = (REPO / "frontend/src/pages/TripView.tsx").read_text(encoding="utf-8")
    assert "No stops found along this route" in page
