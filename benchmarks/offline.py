"""
Offline, isolated environment for running the real build_trip().

- External data comes from a fixtures file (default benchmarks/fixtures/cities.json;
  BENCH_FIXTURES selects another). MADE-UP places, hotels and weather; only city centres
  are real. Routes are MADE UP too: straight-line distance
  x 1.3 at 55 km/h, with a 6-point straight geometry.
- save_trip is replaced by an in-memory store, and every storage path / database env var
  points to a temp folder. backend/data is fingerprinted before and after; any change
  raises an error.
- BENCH_BACKEND_ROOT runs a different copy of the backend (e.g. extracted from an older
  commit) instead of the working tree.
"""

import contextlib
import copy
import hashlib
import importlib
import importlib.util
import io
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FIXTURES_PATH = Path(os.environ.get("BENCH_FIXTURES") or REPO / "benchmarks" / "fixtures" / "cities.json")
FIXTURES = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
CITIES = FIXTURES["cities"]
BACKEND_DATA = REPO / "backend" / "data"
BACKEND_ROOT = Path(os.environ.get("BENCH_BACKEND_ROOT") or REPO)
PRE_REPAIR_COMMIT = "43e881d"  # last itinerary.py without constraint repair

_TMP = Path(tempfile.mkdtemp(prefix="travelsync-bench-"))
os.environ["TRIP_STORAGE_BACKEND"] = "json"
for var, name in [
    ("TRAVELSYNC_USERS_DB", "users.db"), ("TRAVELSYNC_TRIPS_DB", "trips.db"), ("TRAVELSYNC_CHAT_DB", "chat.db"),
    ("TRAVELSYNC_ACTIVITY_DB", "activity.db"), ("TRAVELSYNC_MEMORY_DB", "memories.db"),
    ("TRAVELSYNC_MEMORY_UPLOADS", "memories_uploads"),
]:
    os.environ[var] = str(_TMP / name)
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
if str(BACKEND_ROOT) != str(REPO):
    sys.path.insert(0, str(BACKEND_ROOT))  # its backend/ package wins over the working tree's


def fingerprint_backend_data() -> str:
    h = hashlib.sha256()
    if BACKEND_DATA.exists():
        for p in sorted(BACKEND_DATA.rglob("*")):
            if p.is_file():
                st = p.stat()
                h.update(f"{p.relative_to(BACKEND_DATA)}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def _km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _city_for(lat, lon):
    return min(CITIES, key=lambda c: _km(lat, lon, CITIES[c]["center"]["lat"], CITIES[c]["center"]["lon"]))


async def fake_search_location(place):
    key = str(place or "").split(",")[0].strip().lower()
    for name, city in CITIES.items():
        if name.lower() == key:
            c = city["center"]
            return {"lat": str(c["lat"]), "lon": str(c["lon"]), "display_name": c["display_name"], "name": c["name"]}
    return None


async def fake_get_route(start_lon, start_lat, end_lon, end_lat):
    km = _km(float(start_lat), float(start_lon), float(end_lat), float(end_lon)) * 1.3
    coords = [[float(start_lon) + (float(end_lon) - float(start_lon)) * i / 5,
               float(start_lat) + (float(end_lat) - float(start_lat)) * i / 5] for i in range(6)]
    return {"routes": [{"distance": km * 1000, "duration": km / 55 * 3600, "geometry": {"coordinates": coords}}],
            "_synthetic": True}


async def fake_get_weather(lat, lon):
    return copy.deepcopy(CITIES[_city_for(float(lat), float(lon))]["weather"])


async def fake_get_places(lat, lon, radius=50000, limit=100):
    """Every place of the nearest city; route stop searches (which pass a radius) only get places inside it."""
    places = copy.deepcopy(CITIES[_city_for(float(lat), float(lon))]["places"])
    if radius == 50000:
        return places
    return [p for p in places if _km(float(lat), float(lon), p["point"]["lat"], p["point"]["lon"]) * 1000 <= radius]


async def fake_get_hotels(lat, lon):
    return copy.deepcopy(CITIES[_city_for(float(lat), float(lon))]["hotels"])


class MemoryStore:
    def __init__(self):
        self.trips = {}

    def save_trip(self, data, owner_id=None):
        trip_id = f"bench-{len(self.trips) + 1:04d}"
        self.trips[trip_id] = copy.deepcopy(data)
        return trip_id


def _patch_module(mod, store):
    mod.search_location = fake_search_location
    mod.get_route = fake_get_route
    mod.get_weather = fake_get_weather
    mod.get_places = fake_get_places
    mod.get_hotels = fake_get_hotels
    mod.save_trip = store.save_trip


def load_current_itinerary(store):
    import backend.services.storage.trip_store as trip_store
    trip_store.FILE = _TMP / "trips.json"
    mod = importlib.import_module("backend.services.planner.itinerary")
    if not Path(mod.__file__).resolve().is_relative_to(BACKEND_ROOT.resolve()):
        raise RuntimeError(f"Loaded {mod.__file__}, expected a backend under {BACKEND_ROOT}")
    _patch_module(mod, store)
    return mod


def has_repair() -> bool:
    return importlib.util.find_spec("backend.services.planner.constraint_repair") is not None


def load_pre_repair_itinerary(store):
    """itinerary.py as of PRE_REPAIR_COMMIT, loaded as a separate module (needs git)."""
    source = subprocess.run(
        ["git", "show", f"{PRE_REPAIR_COMMIT}:backend/services/planner/itinerary.py"],
        cwd=REPO, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    path = _TMP / f"itinerary_{PRE_REPAIR_COMMIT}.py"
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(f"itinerary_{PRE_REPAIR_COMMIT}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _patch_module(mod, store)
    return mod


@contextlib.contextmanager
def repair_disabled():
    """
    'Off' mode: build_trip runs exactly the pre-repair steps. repair_plan is replaced by a
    pass-through doing what build_trip did before the repair: calculate_budget, then
    evaluate_constraints_satisfaction, on the unmodified schedule and travelers.
    """
    import backend.services.planner.constraint_repair as cr
    from backend.services.planner.constraint_engine import evaluate_constraints_satisfaction

    original = cr.repair_plan

    def passthrough(day_schedule, constraints, *, mandatory_visits, travelers, budget_fn, **_):
        budget = budget_fn(day_schedule, travelers)
        analysis = evaluate_constraints_satisfaction(day_schedule, budget, constraints, mandatory_visits=mandatory_visits)
        return {"day_schedule": day_schedule, "travelers": travelers, "budget": budget,
                "constraint_analysis": analysis, "repair_log": None}

    cr.repair_plan = passthrough
    try:
        yield
    finally:
        cr.repair_plan = original


@contextlib.contextmanager
def quiet():
    with contextlib.redirect_stdout(io.StringIO()):
        yield
