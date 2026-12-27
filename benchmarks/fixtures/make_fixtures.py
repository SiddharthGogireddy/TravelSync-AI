"""
Generates benchmarks/fixtures/cities.json: MADE-UP (synthetic) planner input data.

Only the city centre coordinates are real (approximate public values). Every place,
hotel and weather value is invented by this seeded generator, so the benchmark runs
offline and gives the same result every time. Routes are not stored: they are derived
at run time from straight-line distance (see benchmarks/offline.py), also made up.

Run once (output is saved and reused):
    python -m benchmarks.fixtures.make_fixtures                      # cities.json (development set)
    python -m benchmarks.fixtures.make_fixtures --salt holdout-20270101 --out cities_holdout.json
"""

import argparse

import json
import math
import random
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent / "cities.json"
WEATHER_START = "2027-01-04"

# Real approximate city centres. coastal=True adds beach places.
CITIES = {
    "Hyderabad": (17.3850, 78.4867, False),
    "Bengaluru": (12.9716, 77.5946, False),
    "Goa": (15.4909, 73.8278, True),
    "Mysuru": (12.2958, 76.6394, False),
    "Jaipur": (26.9124, 75.7873, False),
    "Chennai": (13.0827, 80.2707, True),
    "Mumbai": (19.0760, 72.8777, True),
    "Kochi": (9.9312, 76.2673, True),
    "Udaipur": (24.5854, 73.7125, False),
    "Pune": (18.5204, 73.8567, False),
    "Delhi": (28.6139, 77.2090, False),
}

# (OpenTripMap kinds, made-up name suffixes). The planner's category is the first kind, title-cased.
# Some museums / temples / beaches deliberately do NOT contain the category word in their name.
KINDS = [
    ("museums,cultural,interesting_places", ["Museum", "Collection Hall", "Art Gallery House", "Archive House"]),
    ("historic_architecture,historic,interesting_places", ["Old Gate", "Clock Tower", "Stepwell", "Heritage Arch"]),
    ("fortifications,historic,interesting_places", ["Hill Fort", "Bastion", "Ramparts"]),
    ("religion,temples,interesting_places", ["Mandir", "Shrine", "Temple"]),
    ("gardens_and_parks,natural", ["Garden", "Botanical Park", "Rose Garden"]),
    ("view_points,natural", ["Viewpoint", "Sunset Point"]),
    ("foods,restaurants", ["Spice Kitchen", "Tiffin House", "Biryani Corner"]),
    ("malls,shops", ["City Mall", "Bazaar"]),
]
BEACH_KIND = ("beaches,natural", ["Sands", "Beach", "Cove"])

PREFIXES = [
    "Amber", "Neel", "Kesar", "Mehr", "Chandni", "Saffron", "Banyan", "Coral", "Lotus", "Peacock",
    "Jasmine", "Monsoon", "Indigo", "Marigold", "Tamarind", "Sandal", "Ivory", "Emerald", "Kaveri",
    "Sapphire", "Mango", "Teak", "Vermilion", "Opal", "Cedar", "Sitar", "Lantern", "Pearl",
    "Copper", "Falcon", "Orchid", "Garnet", "Basil", "Velvet", "Granite", "Silver", "Monarch",
    "Hibiscus", "Rainbow", "Crescent",
]
MIN_SEPARATION_KM = 0.35


def _offset(lat, lon, km, bearing_deg):
    d = km / 6371.0
    b = math.radians(bearing_deg)
    lat1, lon1 = math.radians(lat), math.radians(lon)
    lat2 = math.asin(math.sin(lat1) * math.cos(d) + math.cos(lat1) * math.sin(d) * math.cos(b))
    lon2 = lon1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(lat1), math.cos(d) - math.sin(lat1) * math.sin(lat2))
    return round(math.degrees(lat2), 6), round(math.degrees(lon2), 6)


def _km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.atan2(math.sqrt(h), math.sqrt(1 - h))


def make_city(name, lat, lon, coastal, salt="", severe=None):
    rng = random.Random(zlib.crc32((salt + name).encode()))
    kinds = KINDS + ([BEACH_KIND] if coastal else [])
    points = []

    def place_point(center, min_km, max_km):
        for _ in range(500):
            p = _offset(center[0], center[1], rng.uniform(min_km, max_km), rng.uniform(0, 360))
            if _km((lat, lon), p) <= 14.5 and all(_km(p, q) >= MIN_SEPARATION_KM for q in points):
                points.append(p)
                return p
        return None

    # 4 clusters of 6-8 places, plus 6 scattered places.
    for _ in range(4):
        cluster = _offset(lat, lon, rng.uniform(1.5, 10.0), rng.uniform(0, 360))
        for _ in range(rng.randint(6, 8)):
            place_point(cluster, 0.3, 1.8)
    for _ in range(6):
        place_point((lat, lon), 2.0, 14.0)

    prefixes = PREFIXES[:]
    rng.shuffle(prefixes)
    places = []
    for i, (plat, plon) in enumerate(points):
        kind, suffixes = kinds[i % len(kinds)]
        pname = f"{prefixes[i % len(prefixes)]} {suffixes[(i // len(kinds)) % len(suffixes)]}"
        if any(p["name"] == pname for p in places):
            pname = f"{pname} {i}"
        places.append({
            "xid": f"SYN-{name[:3].upper()}-{i:03d}",
            "name": pname,
            "kinds": kind,
            "rate": rng.choice([1, 2, 3, 3, 7]),
            "dist": round(_km((lat, lon), (plat, plon)) * 1000, 1),
            "point": {"lat": plat, "lon": plon},
        })

    hotels = []
    for i in range(8):
        hlat, hlon = _offset(lat, lon, rng.uniform(0.5, 8.0), rng.uniform(0, 360))
        hotels.append({
            "xid": f"SYN-HOT-{name[:3].upper()}-{i}",
            "name": f"{prefixes[-(i + 1)]} Residency",
            "dist": round(_km((lat, lon), (hlat, hlon)) * 1000, 1),
            "point": {"lat": hlat, "lon": hlon},
        })

    # 16 days of weather. Three cities get one severe day so weather rules are exercised.
    codes = [rng.choice([0, 0, 1, 2, 3]) for _ in range(16)]
    if severe is None:
        severe = {"Goa": (1, 63), "Mumbai": (2, 95), "Kochi": (0, 63)}
    if name in severe:
        idx, code = severe[name]
        codes[idx] = code
    from datetime import date, timedelta
    start = date.fromisoformat(WEATHER_START)
    weather = {
        "daily": {
            "time": [(start + timedelta(days=i)).isoformat() for i in range(16)],
            "temperature_2m_max": [round(rng.uniform(26, 34), 1) for _ in range(16)],
            "temperature_2m_min": [round(rng.uniform(17, 23), 1) for _ in range(16)],
            "weathercode": codes,
            "precipitation_probability_max": [80 if c >= 61 else 10 for c in codes],
            "precipitation_sum": [12.0 if c >= 61 else 0.0 for c in codes],
            "wind_speed_10m_max": [round(rng.uniform(6, 18), 1) for _ in range(16)],
        }
    }
    return {
        "center": {"lat": lat, "lon": lon, "display_name": f"{name}, India", "name": name},
        "places": places,
        "hotels": hotels,
        "weather": weather,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--salt", default="", help="seed salt; empty reproduces the development cities.json")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    out = Path(args.out)
    if not out.is_absolute():
        out = OUT.parent / out
    severe = None
    if args.salt:
        pick = random.Random(zlib.crc32(args.salt.encode()))
        chosen = pick.sample(sorted(CITIES), 3)
        severe = {c: (pick.randint(0, 2), pick.choice([63, 95])) for c in chosen}
    data = {
        "_notice": (
            "MADE-UP DATA for the constraint repair benchmark. Only city centre coordinates are real "
            "(approximate). All places, hotels and weather are synthetic, generated by "
            "benchmarks/fixtures/make_fixtures.py. Do not treat these as real locations."
        ),
        "_synthetic": True,
        "seed_salt": args.salt,
        "cities": {name: make_city(name, *vals, salt=args.salt, severe=severe) for name, vals in CITIES.items()},
    }
    if not args.salt:
        data.pop("seed_salt")
    out.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
