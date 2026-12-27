import os
import shutil
import sys
import pytest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
BACKEND_DATA = BASE_DIR / "backend" / "data"
BACKEND_DATA_BACKUP = BASE_DIR / "backend" / "data_backup"

DATA_FILES = [
    "expenses.json",
    "favorites.json",
    "templates.json",
    "trip_notes.json",
    "trip_ratings.json",
    "trips.json",
]


@pytest.fixture(scope="session", autouse=True)
def preserve_real_data_session():
    """Ensure real user data is backed up once and never overwritten by test sessions."""
    BACKEND_DATA_BACKUP.mkdir(parents=True, exist_ok=True)
    for fname in DATA_FILES:
        src = BACKEND_DATA / fname
        dst = BACKEND_DATA_BACKUP / fname
        if src.exists() and not dst.exists():
            shutil.copyfile(src, dst)

    yield


@pytest.fixture(autouse=True)
def mock_unmocked_external_services(monkeypatch):
    """Provide realistic, offline-resilient responses for external API calls when unmocked."""
    import httpx
    from datetime import datetime, timezone, timedelta
    from unittest.mock import MagicMock

    KNOWN_LOCATIONS = {
        "bengaluru": {"lat": "12.9716", "lon": "77.5946", "name": "Bengaluru", "display_name": "Bengaluru, Karnataka, India", "city": "Bengaluru", "state": "Karnataka", "country": "India", "country_code": "in"},
        "hyderabad": {"lat": "17.3850", "lon": "78.4867", "name": "Hyderabad", "display_name": "Hyderabad, Telangana, India", "city": "Hyderabad", "state": "Telangana", "country": "India", "country_code": "in"},
        "goa": {"lat": "15.2993", "lon": "74.1240", "name": "Goa", "display_name": "Goa, India", "city": "Goa", "state": "Goa", "country": "India", "country_code": "in"},
        "mysuru": {"lat": "12.2958", "lon": "76.6394", "name": "Mysuru", "display_name": "Mysuru, Karnataka, India", "city": "Mysuru", "state": "Karnataka", "country": "India", "country_code": "in"},
        "mumbai": {"lat": "19.0760", "lon": "72.8777", "name": "Mumbai", "display_name": "Mumbai, Maharashtra, India", "city": "Mumbai", "state": "Maharashtra", "country": "India", "country_code": "in"},
        "delhi": {"lat": "28.6139", "lon": "77.2090", "name": "Delhi", "display_name": "Delhi, India", "city": "Delhi", "state": "Delhi", "country": "India", "country_code": "in"},
        "paris": {"lat": "48.8566", "lon": "2.3522", "name": "Paris", "display_name": "Paris, Île-de-France, France", "city": "Paris", "state": "Île-de-France", "country": "France", "country_code": "fr"},
        "london": {"lat": "51.5074", "lon": "-0.1278", "name": "London", "display_name": "London, Greater London, England, United Kingdom", "city": "London", "state": "England", "country": "United Kingdom", "country_code": "gb"},
        "chennai": {"lat": "13.0827", "lon": "80.2707", "name": "Chennai", "display_name": "Chennai, Tamil Nadu, India", "city": "Chennai", "state": "Tamil Nadu", "country": "India", "country_code": "in"},
    }

    original_get = httpx.AsyncClient.get

    async def mocked_get(self, url, *args, **kwargs):
        url_str = str(url)
        params = kwargs.get("params", {})

        # Nominatim geocoding
        if "nominatim.openstreetmap.org" in url_str:
            q = str(params.get("q", "")).strip()
            q_lower = q.lower()
            match_loc = None
            for key, val in KNOWN_LOCATIONS.items():
                if key in q_lower:
                    match_loc = val
                    break
            if not match_loc:
                first_part = q.split(",")[0].strip() if q else "Location"
                match_loc = {
                    "lat": "15.0000",
                    "lon": "75.0000",
                    "name": first_part,
                    "display_name": q,
                    "city": first_part,
                    "state": "State",
                    "country": "India",
                    "country_code": "in",
                }

            mock_res = MagicMock(status_code=200)
            mock_res.json.return_value = [
                {
                    "place_id": 999999,
                    "lat": match_loc["lat"],
                    "lon": match_loc["lon"],
                    "display_name": match_loc["display_name"],
                    "name": match_loc["name"],
                    "address": {
                        "city": match_loc["city"],
                        "state": match_loc.get("state", "State"),
                        "country": match_loc.get("country", "India"),
                        "country_code": match_loc.get("country_code", "in"),
                    },
                    "category": "place",
                    "type": "city",
                    "importance": 0.8,
                }
            ]
            return mock_res

        # Open-Meteo weather forecast
        if "open-meteo.com" in url_str:
            today = datetime.now(timezone.utc).date()
            times = [(today + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(16)]
            mock_res = MagicMock(status_code=200)
            mock_res.json.return_value = {
                "daily": {
                    "time": times,
                    "temperature_2m_max": [28.0] * 16,
                    "temperature_2m_min": [20.0] * 16,
                    "weathercode": [0] * 16,
                    "precipitation_probability_max": [10] * 16,
                    "precipitation_sum": [0.0] * 16,
                    "wind_speed_10m_max": [12.0] * 16,
                }
            }
            return mock_res

        # OpenTripMap places & hotels
        if "opentripmap.com" in url_str:
            mock_res = MagicMock(status_code=200)
            kinds = params.get("kinds", "")
            if "other_hotels" in kinds:
                mock_res.json.return_value = [
                    {"name": "Heritage Resort", "rate": 3, "point": {"lat": 15.50, "lon": 73.78}},
                    {"name": "Seaside Hotel", "rate": 3, "point": {"lat": 15.52, "lon": 73.76}},
                ]
            else:
                mock_res.json.return_value = [
                    {"xid": "x101", "name": "Historic Fort", "rate": 3, "kinds": "interesting_places,historic", "point": {"lat": 15.49, "lon": 73.77}},
                    {"xid": "x102", "name": "Scenic Beach", "rate": 3, "kinds": "interesting_places,beaches", "point": {"lat": 15.54, "lon": 73.75}},
                    {"xid": "x103", "name": "Famous Bistro", "rate": 2, "kinds": "foods,restaurants", "point": {"lat": 15.52, "lon": 73.76}},
                ]
            return mock_res

        # OSRM router
        if "project-osrm.org" in url_str:
            mock_res = MagicMock(status_code=200)
            mock_res.json.return_value = {
                "code": "Ok",
                "routes": [
                    {
                        "distance": 150000,
                        "duration": 10800,
                        "geometry": {"coordinates": [[78.48, 17.38], [74.12, 15.29]]},
                    }
                ],
            }
            return mock_res

        # Currency rates
        if "open.er-api.com" in url_str:
            mock_res = MagicMock(status_code=200)
            mock_res.json.return_value = {
                "result": "success",
                "rates": {"USD": 1.0, "INR": 83.5, "EUR": 0.92, "GBP": 0.80},
                "time_last_update_utc": "Thu, 20 Nov 2026 00:00:00 +0000",
            }
            return mock_res

        return await original_get(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "get", mocked_get)
    yield


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """Ensure rate limiter counters and location cache are clean between tests."""
    from backend.services.security.rate_limiter import global_limiter
    from backend.services.external.location_service import clear_location_cache, reset_rate_limiter as reset_loc_limiter

    global_limiter.reset()
    clear_location_cache()
    reset_loc_limiter()
    yield
    global_limiter.reset()
    clear_location_cache()
    reset_loc_limiter()


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    """Provide completely isolated storage paths for all tests, protecting live user data."""
    import json
    import backend.services.storage.trip_store as trip_store
    import backend.services.storage.favorite_store as favorite_store
    import backend.services.storage.note_store as note_store
    import backend.services.storage.rating_store as rating_store
    import backend.services.storage.template_store as template_store
    import backend.services.expense.expense_store as expense_store

    trip_file = tmp_path / "trips.json"
    fav_file = tmp_path / "favorites.json"
    note_file = tmp_path / "trip_notes.json"
    rating_file = tmp_path / "trip_ratings.json"
    template_file = tmp_path / "templates.json"
    expense_file = tmp_path / "expenses.json"

    # Seed an isolated sample trip so tests expecting existing trips (e.g. template tests) pass
    sample_trip = {
        "id": "test-baseline-sample-trip-id",
        "created_at": "2026-01-01T12:00:00Z",
        "data": {
            "trip": {
                "destination": "Goa",
                "source": "Bengaluru",
                "days": 3,
                "travel_mode": "car",
                "budget": {"total_budget": 25000, "estimated_cost": 22000, "remaining": 3000, "status": "Within Budget"},
                "places": [
                    {"name": "Calangute Beach", "lat": 15.543, "lon": 73.755, "category": "Beach"},
                    {"name": "Fort Aguada", "lat": 15.492, "lon": 73.773, "category": "Historic"},
                ],
                "day_schedule": {
                    "1": [{"name": "Calangute Beach", "lat": 15.543, "lon": 73.755, "travel_time_minutes": 20}],
                    "2": [{"name": "Fort Aguada", "lat": 15.492, "lon": 73.773, "travel_time_minutes": 25}],
                },
            },
            "dashboard": {
                "destination": "Goa",
                "source": "Bengaluru",
                "days": 3,
                "travel_mode": "car",
            },
        },
    }

    trip_file.write_text(json.dumps([sample_trip]), encoding="utf-8")
    fav_file.write_text('{"favorite_trip_ids": []}', encoding="utf-8")
    note_file.write_text("{}", encoding="utf-8")
    rating_file.write_text("{}", encoding="utf-8")
    template_file.write_text("[]", encoding="utf-8")
    expense_file.write_text("[]", encoding="utf-8")

    monkeypatch.setattr(trip_store, "FILE", trip_file)
    monkeypatch.setenv("TRIP_STORAGE_BACKEND", "json")
    monkeypatch.setattr(favorite_store, "FILE", fav_file)
    monkeypatch.setattr(note_store, "FILE", note_file)
    monkeypatch.setattr(rating_store, "FILE", rating_file)
    monkeypatch.setattr(template_store, "FILE", template_file)
    monkeypatch.setattr(expense_store, "FILE", expense_file)

    # migration_service binds trip_store.FILE and DATA_DIR at import time, so it must be
    # redirected separately; otherwise backup/claim tests copy the real trips.json into
    # backend/data/backups/ (and fail on a fresh clone where trips.json doesn't exist).
    import backend.services.storage.migration_service as migration_service
    monkeypatch.setattr(migration_service, "TRIPS_FILE", trip_file)
    monkeypatch.setattr(migration_service, "BACKUP_DIR", tmp_path / "backups")

    test_users_db = tmp_path / "users.db"
    test_trips_db = tmp_path / "trips.db"
    test_chat_db = tmp_path / "chat.db"
    test_activity_db = tmp_path / "activity.db"
    test_memory_db = tmp_path / "memories.db"
    test_memory_uploads = tmp_path / "memories_uploads"
    test_memory_uploads.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("TRAVELSYNC_USERS_DB", str(test_users_db))
    monkeypatch.setenv("TRAVELSYNC_TRIPS_DB", str(test_trips_db))
    monkeypatch.setenv("TRAVELSYNC_CHAT_DB", str(test_chat_db))
    monkeypatch.setenv("TRAVELSYNC_ACTIVITY_DB", str(test_activity_db))
    monkeypatch.setenv("TRAVELSYNC_MEMORY_DB", str(test_memory_db))
    monkeypatch.setenv("TRAVELSYNC_MEMORY_UPLOADS", str(test_memory_uploads))

    import backend.services.storage.chat_store as chat_store
    import backend.services.storage.activity_store as activity_store
    import backend.services.storage.memory_store as memory_store
    import backend.services.auth.user_store as user_store

    chat_store.init_db(test_chat_db)
    activity_store.init_db(test_activity_db)
    memory_store.init_db(test_memory_db)
    user_store.init_user_db(test_users_db)

    return {
        "trip_file": trip_file,
        "fav_file": fav_file,
        "note_file": note_file,
        "rating_file": rating_file,
        "template_file": template_file,
        "expense_file": expense_file,
    }
