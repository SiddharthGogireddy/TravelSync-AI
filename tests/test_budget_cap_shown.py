"""'Total Budget' is the cap the user set. Without a cap, only the estimated cost is shown."""
import asyncio
import re
from io import BytesIO
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from backend.app import app
from backend.models.trip import TripRequest
from backend.services.planner import itinerary
from backend.services.planner.budget_tracker import calculate_budget
from backend.services.storage.template_store import create_trip_from_template, load_all_templates, save_template_from_trip
from backend.services.storage.trip_store import load_trip, save_trip

client = TestClient(app)
REPO = Path(__file__).resolve().parents[1]


def _plan(cap=None, multi=False, **constraints):
    if cap is not None:
        constraints["max_budget"] = cap
    body = dict(source="Hyderabad", destination="Goa", days=2, travel_mode="car", constraints=constraints or None,
                travelers=[{"name": "Asha", "budget": "Medium", "interests": ["history"], "pace": "Balanced"}])
    if multi:
        body["destinations"] = [{"name": "Goa", "days": 1}, {"name": "Mysuru", "days": 1}]
    return asyncio.run(itinerary.build_trip(TripRequest(**body)))


def _check(budget, cap):
    assert budget["total_budget"] == cap
    if cap is None:
        assert budget["remaining"] is None and budget["status"] == "No budget cap set"
        return
    left = cap - budget["estimated_cost"]
    assert budget["remaining"] == left
    assert budget["status"] == ("Over Budget" if left < 0 else "Under Budget" if left > cap * 0.15 else "Near Budget")


@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize("cap", [100000, 9000, None])
def test_new_trip_shows_the_users_cap(cap, multi):
    result = _plan(cap, multi)
    budget, dash = result["trip"]["budget"], result["dashboard"]
    _check(budget, cap)
    assert (dash["total_budget"], dash["remaining"], dash["budget_status"]) == (cap, budget["remaining"], budget["status"])


def test_per_person_shares_add_up_to_the_estimate_with_or_without_a_cap():
    for cap in (None, 50000):
        b = calculate_budget([{"name": "A", "budget": "Budget"}, {"name": "B", "budget": "Luxury"}], 2, "car", [], [],
                             scheduled_activity_count=4, total_budget=cap)
        assert sum(p["share"] for p in b["per_person"]) == pytest.approx(b["estimated_cost"], abs=2)


@pytest.mark.parametrize("cap", [60000, None])
def test_cap_survives_every_edit(cap):
    trip_id = _plan(cap)["trip_id"]
    stop = load_trip(trip_id)["trip"]["day_schedule"]["1"][0]["name"]
    calls = [
        ("switch-transport", {"travel_mode": "bus"}),
        ("attraction-action", {"day": "1", "action": "remove", "attraction_name": stop}),
        ("reallocate-budget", {"strategy": "experience"}),
    ]
    for path, body in calls:
        res = client.post(f"/trip/{trip_id}/{path}", json=body)
        assert res.status_code == 200, (path, res.text)
        _check(load_trip(trip_id)["trip"]["budget"], cap)


def test_changing_the_budget_later_changes_the_cap():
    trip_id = _plan(None)["trip_id"]
    assert client.patch(f"/trip/{trip_id}", json={"budget": 70000}).status_code == 200
    _check(load_trip(trip_id)["trip"]["budget"], 70000)


@pytest.mark.parametrize("cap", [None, 45000])
def test_other_pages_work_without_a_cap(cap):
    a, b = _plan(cap)["trip_id"], _plan(80000)["trip_id"]
    metrics = client.get("/trip/compare", params={"trip1": a, "trip2": b})
    assert metrics.status_code == 200, metrics.text
    text = metrics.text
    assert f'"total_budget":{"null" if cap is None else "45000.0"}' in text
    assert client.get(f"/trip/{a}/insights").status_code == 200
    reply = client.post(f"/trip/{a}/assistant-chat", json={"message": "what is my budget?"})
    assert reply.status_code == 200, reply.text
    assert ("Total Budget" in reply.text) == (cap is not None)
    assert "None" not in reply.text


def _pdf_text(trip_id):
    pypdf = pytest.importorskip("pypdf")
    res = client.get(f"/trip/{trip_id}/pdf")
    assert res.status_code == 200
    return re.sub(r"\s+", " ", " ".join(p.extract_text() for p in pypdf.PdfReader(BytesIO(res.content)).pages))


def test_pdf_shows_cap_and_remaining_only_when_a_cap_was_set():
    with_cap, without = _pdf_text(_plan(100000)["trip_id"]), _pdf_text(_plan(None)["trip_id"])
    assert "Total Budget Rs. 100,000" in with_cap and "Remaining" in with_cap
    assert "Estimated Cost Rs." in without
    for word in ("Total Budget", "TOTAL TRIP BUDGET", "Remaining", "Flexible", "None"):
        assert word not in without


def _old_trip(constraints=None, total=20000, estimate=20000):
    b = {"total_budget": total, "estimated_cost": estimate, "remaining": total - estimate, "status": "Near Budget",
         "categories": {"hotel": 1, "food": 1, "transport": 1, "activities": 1, "emergency": 1}}
    dash = {"budget": total, "total_budget": total, "estimated_cost": estimate, "remaining": 0, "budget_status": "Near Budget"}
    return {"trip": {"source": "Hyderabad", "destination": "Goa", "days": 1, "travel_mode": "car", "places": [],
                     "travelers": [{"name": "A", "budget": "Medium"}], "day_schedule": {"1": [{"name": "Fort"}]},
                     "constraints": constraints or {}, "budget": b}, "dashboard": dash}


@pytest.mark.parametrize("constraints,cap", [({}, None), ({"max_budget": 30000}, 30000), ({"max_budget": 15000}, 15000)])
def test_older_saved_trips_get_the_real_cap(constraints, cap):
    data = load_trip(save_trip(_old_trip(constraints)))
    _check(data["trip"]["budget"], cap)
    assert data["dashboard"]["total_budget"] == cap
    assert data["dashboard"]["remaining"] == data["trip"]["budget"]["remaining"]


def test_a_budget_the_user_typed_into_an_older_trip_is_kept():
    _check(load_trip(save_trip(_old_trip(total=26000)))["trip"]["budget"], 26000)


def test_templates_do_not_turn_the_estimate_into_a_cap():
    template = save_template_from_trip(_plan(None)["trip_id"])
    assert load_all_templates()[0]["budget_summary"]["total_budget"] is None
    _, copy = create_trip_from_template(template["id"], overrides={"budget": 90000})
    _check(copy["trip"]["budget"], 90000)


def test_budget_card_hides_total_and_remaining_without_a_cap():
    card = (REPO / "frontend/src/components/BudgetCard.tsx").read_text(encoding="utf-8")
    assert "hasCap" in card and "budget?.total_budget ?? 0" not in card
