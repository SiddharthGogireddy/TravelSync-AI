"""Each trip day is planned with the forecast for its own date and city, never with today's."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from backend.models.trip import TripRequest
from backend.services.external.weather_service import get_weather
from backend.services.planner import itinerary, multi_destination
from backend.services.planner.ai_assistant import answer_trip_question
from backend.services.planner.weather_planner import replan_trip_for_weather
from backend.services.storage.trip_store import load_trip, save_trip

TODAY = datetime.now(timezone.utc).date()
STORM, CLEAR = 95, 0


def _d(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


def _forecast(codes, days=16):
    """Clear every day except the given {offset: code}; the temperature tells the days apart."""
    return {"daily": {"time": [_d(i) for i in range(days)],
                      "temperature_2m_max": [20.0 + i / 10 for i in range(days)],
                      "temperature_2m_min": [10.0] * days,
                      "weathercode": [codes.get(i, CLEAR) for i in range(days)]}}


def _plan(monkeypatch, start=None, days=2, weather=None, multi=False):
    async def fake(lat, lon):
        return weather(lat) if callable(weather) else weather

    monkeypatch.setattr(itinerary, "get_weather", fake)
    monkeypatch.setattr(multi_destination, "get_weather", fake)
    body = dict(source="Hyderabad", destination="Goa", days=days, travel_mode="car",
                travelers=[{"name": "A", "budget": "Medium", "interests": ["beach"], "pace": "Balanced"}])
    if start is not None:
        body.update(start_date=_d(start), end_date=_d(start + days - 1))
    if multi:
        body["destinations"] = [{"name": "Goa", "days": 1}, {"name": "Mysuru", "days": 1}]
    return asyncio.run(itinerary.build_trip(TripRequest(**body)))["trip"]


def test_uses_the_forecast_for_the_trip_dates_not_today(monkeypatch):
    trip = _plan(monkeypatch, start=5, weather=_forecast({0: STORM, 1: STORM}))
    assert [(w["day"], w["date"], w["max_temp"], w["status"]) for w in trip["weather"]] == [
        (1, _d(5), 20.5, "available"), (2, _d(6), 20.6, "available")]
    assert trip["weather_replanning"]["adverse_days_count"] == 0  # today's storm is not on the trip


def test_storm_on_a_trip_date_is_noticed(monkeypatch):
    trip = _plan(monkeypatch, start=5, weather=_forecast({6: STORM}))
    assert trip["weather_replanning"]["adverse_days_count"] == 1


@pytest.mark.parametrize("multi", [False, True])
def test_dates_beyond_the_forecast_are_said_to_have_none(monkeypatch, multi):
    trip = _plan(monkeypatch, start=40, weather=_forecast({0: STORM}), multi=multi)
    for w in trip["weather"]:
        assert w["status"] == "beyond_horizon"
        assert w["max_temp"] is None and w["weather_code"] is None
        assert "No forecast yet" in w["condition"]
    report = trip["weather_replanning"]
    assert report["days_without_forecast"] == [1, 2]
    assert "No forecast" in report["summary"] and "favorable" not in report["summary"]
    assert trip["best_time"]["best_days"] == []


def test_trip_that_starts_inside_and_ends_outside_the_forecast(monkeypatch):
    trip = _plan(monkeypatch, start=14, days=3, weather=_forecast({}))
    assert [w["status"] for w in trip["weather"]] == ["available", "available", "beyond_horizon"]
    assert trip["weather_replanning"]["days_without_forecast"] == [3]
    assert "Day 3" in trip["weather_replanning"]["summary"]


def test_each_city_uses_its_own_forecast_on_its_own_date(monkeypatch):
    def weather(lat):  # Goa ~15.x is stormy on day 1's date, Mysuru ~12.3 on day 2's
        return _forecast({3: STORM} if lat > 14 else {4: STORM})
    trip = _plan(monkeypatch, start=3, weather=weather, multi=True)
    assert [(w["date"], w["weather_code"]) for w in trip["weather"]] == [(_d(3), STORM), (_d(4), STORM)]
    assert trip["weather_replanning"]["adverse_days_count"] == 2


def test_failed_weather_request_is_not_replaced_by_made_up_weather(monkeypatch):
    async def down(*args, **kwargs):
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(httpx.AsyncClient, "get", down)
    assert asyncio.run(get_weather(15.0, 74.0))["daily"]["time"] == []


def test_forecast_covers_the_full_range_the_provider_offers(monkeypatch):
    asked = {}

    async def get(self, url, params=None, **kwargs):
        asked.update(params)
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    asyncio.run(get_weather(15.0, 74.0))
    assert asked["forecast_days"] == 16


def test_unavailable_service_is_reported(monkeypatch):
    trip = _plan(monkeypatch, start=2, weather={"daily": {"time": []}})
    assert {w["status"] for w in trip["weather"]} == {"unavailable"}


def test_trip_without_dates_starts_today(monkeypatch):
    trip = _plan(monkeypatch, weather=_forecast({}))
    assert [w["date"] for w in trip["weather"]] == [_d(0), _d(1)]


def test_outdoor_stops_are_not_moved_to_a_day_without_a_forecast():
    schedule = {"1": [{"name": "Goa Beach", "category": "Beach"}], "2": [{"name": "City Museum", "category": "Museum"}]}
    weather = [{"day": 1, "date": _d(15), "weather_code": STORM, "max_temp": 25, "status": "available"},
               {"day": 2, "date": _d(16), "weather_code": None, "max_temp": None, "status": "beyond_horizon"}]
    updated, report = replan_trip_for_weather(schedule, weather)
    assert updated["2"][0]["name"] == "City Museum"
    assert report["days_without_forecast"] == [2]


def _old_trip(start):
    week = [{"date": _d(i), "max_temp": 30 + i, "min_temp": 20, "weather_code": 0} for i in range(7)]
    return {"trip": {"source": "A", "destination": "Goa", "days": 2, "start_date": _d(start), "end_date": _d(start + 1),
                     "weather": week, "day_schedule": {"1": [], "2": []}, "travelers": [], "budget": {}}}


def test_older_saved_trips_show_the_weather_of_their_own_dates():
    weather = load_trip(save_trip(_old_trip(3)))["trip"]["weather"]
    assert [(w["date"], w["max_temp"]) for w in weather] == [(_d(3), 33), (_d(4), 34)]
    far = load_trip(save_trip(_old_trip(30)))["trip"]["weather"]
    assert [w["max_temp"] for w in far] == [None, None]
    assert all("No forecast" in w["condition"] for w in far)


def test_assistant_and_pdf_do_not_invent_weather(monkeypatch):
    trip = _plan(monkeypatch, start=40, weather=_forecast({}))
    for question in ("Which day is hottest?", "What should I pack?"):
        reply = answer_trip_question(trip, question)["reply"]
        assert "Pleasant" not in reply and "No forecast" in reply
    pypdf = pytest.importorskip("pypdf")
    from starlette.testclient import TestClient
    from backend.app import app
    from io import BytesIO
    pdf = TestClient(app).get(f"/trip/{save_trip({'trip': trip})}/pdf")
    text = " ".join(" ".join(p.extract_text() for p in pypdf.PdfReader(BytesIO(pdf.content)).pages).split())
    assert "No forecast yet" in text and "Pleasant" not in text


def test_assistant_uses_real_temperatures(monkeypatch):
    trip = _plan(monkeypatch, start=5, weather=_forecast({}))
    assert "Day 2 with a forecast temperature of **21°C**" in answer_trip_question(trip, "Which day is hottest?")["reply"]
