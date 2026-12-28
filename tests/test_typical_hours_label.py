"""Opening hours are guessed from the type of place, so they are labelled as such everywhere."""
import asyncio
from io import BytesIO
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from backend.app import app
from backend.services.external.place_detail_service import get_place_details
from backend.services.planner.opening_hours_scheduler import resolve_place_opening_hours, schedule_day_opening_hours
from backend.services.storage.trip_store import load_trip, save_trip

client = TestClient(app)
REPO = Path(__file__).resolve().parents[1]
LABEL = "Typical hours, please check"
FORT = {"name": "Golconda Fort", "category": "Historic", "lat": 17.38, "lon": 78.40}


def _saved(**place):
    return save_trip({"trip": {"trip_id": "x", "source": "A", "destination": "Hyderabad", "days": 1, "travel_mode": "car",
                               "start_date": "2027-03-01", "end_date": "2027-03-01",
                               "travelers": [{"name": "A", "budget": "Medium", "interests": []}], "budget": {},
                               "places": [], "day_schedule": {"1": [{**FORT, **place}]}}})


def test_guessed_hours_carry_the_label():
    hours = resolve_place_opening_hours(FORT)
    assert hours["is_typical"] is True and hours["note"] == LABEL
    old = {**hours}
    del old["is_typical"], old["note"]
    assert resolve_place_opening_hours({**FORT, "opening_hours": old})["note"] == LABEL


def test_plan_does_not_claim_a_place_is_open_or_closed():
    late = {**FORT, "name": "Late Fort"}
    day, notes = schedule_day_opening_hours([dict(FORT)] + [{**late, "name": f"Late Fort {i}"} for i in range(8)])
    for place in day:
        assert "typical hours" in place["timing_status"].lower()
    assert notes and all("typical" in n.lower() for n in notes)


@pytest.mark.parametrize("path", ["frontend/src/components/DayCard.tsx", "frontend/src/components/PlaceDetailModal.tsx"])
def test_ui_shows_the_label(path):
    source = (REPO / path).read_text(encoding="utf-8")
    assert LABEL in source
    assert "[Open]" not in source and "<strong>Hours:</strong>" not in source


def test_pdf_shows_the_hours_with_the_label():
    pypdf = pytest.importorskip("pypdf")
    hours = resolve_place_opening_hours(FORT)
    pdf = client.get(f"/trip/{_saved(opening_hours=hours)}/pdf")
    assert pdf.status_code == 200
    text = " ".join(" ".join(p.extract_text() for p in pypdf.PdfReader(BytesIO(pdf.content)).pages).split())
    assert f"{LABEL}: 09:00 AM - 05:30 PM" in text


def test_calendar_export_shows_the_label():
    ics = client.get(f"/trip/{_saved(opening_hours=resolve_place_opening_hours(FORT))}/calendar").text
    ics = ics.replace("\r\n ", "").replace("\n ", "").replace("\\,", ",")
    assert f"{LABEL}: 09:00 AM" in ics and "Operating Hours" not in ics


def test_place_details_carry_the_label():
    details = asyncio.run(get_place_details("Golconda Fort", lat=17.38, lon=78.40, category="Historic"))
    assert details["opening_hours"]["note"] == LABEL


def test_older_saved_trips_no_longer_claim_the_place_is_open():
    trip = load_trip(_saved(timing_status="Open & Scheduled"))["trip"]
    assert trip["day_schedule"]["1"][0]["timing_status"] == "Fits typical hours"
