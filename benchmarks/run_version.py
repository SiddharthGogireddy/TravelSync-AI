"""
Worker: runs ONE planner version on ONE trip set and writes the checked results as JSON.
Normally started by benchmarks/run_benchmark.py, one process per version, so every version
imports its own backend tree (BENCH_BACKEND_ROOT) and fixtures (BENCH_FIXTURES).

    BENCH_BACKEND_ROOT=<extracted tree> BENCH_FIXTURES=<cities.json> \
        python -m benchmarks.run_version --trips benchmarks/trips.json --modes off,on --out out.json
"""

import argparse
import asyncio
import copy
import json
import statistics
import sys
import time
from pathlib import Path

from benchmarks import offline  # must come first: sets up isolation and sys.path
from benchmarks.checker import check_trip, lowered_tiers


# What the trip form sends for each budget level in the trip files.
FORM_LEVELS = {"Budget": "Low", "Medium": "Medium", "Luxury": "High"}


def _request(trip, form_levels=False):
    from backend.models.trip import TripRequest
    request = copy.deepcopy(trip["request"])
    if form_levels:  # changes only what the planner is sent; the trip file and the checker keep the original
        for traveler in request["travelers"]:
            traveler["budget"] = FORM_LEVELS[traveler["budget"]]
    return TripRequest(**request)


def _strip(result):
    t = copy.deepcopy(result.get("trip", result))
    if isinstance(t, dict):
        t.pop("repair_log", None)
        (t.get("dashboard") or {}).pop("repair_log", None)
    return json.dumps(t, sort_keys=True, default=str)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trips", required=True)
    ap.add_argument("--modes", default="off,on", help="comma list of: plain (no repair module), off, on")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--form-levels", action="store_true", help="send Low/High instead of Budget/Luxury")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    modes = args.modes.split(",")
    if ("off" in modes or "on" in modes) and not offline.has_repair():
        raise SystemExit(f"{offline.BACKEND_ROOT} has no constraint repair; use --modes plain")

    trips = json.loads(Path(args.trips).read_text(encoding="utf-8"))["trips"]
    before = offline.fingerprint_backend_data()
    store = offline.MemoryStore()
    itinerary = offline.load_current_itinerary(store)
    loop = asyncio.new_event_loop()

    def run(trip, mode):
        ctx = offline.repair_disabled() if mode == "off" else _null()
        with offline.quiet(), ctx:
            t0 = time.perf_counter()
            res = loop.run_until_complete(itinerary.build_trip(_request(trip, args.form_levels)))
            return res, time.perf_counter() - t0

    rows = []
    for trip in trips:
        row = {"id": trip["id"], "difficulty": trip["difficulty"], "expected": trip["expected"],
               "limit_types": trip["limit_types"], "reason": trip["reason"]}
        city = trip["request"]["destination"].split(",")[0].strip()
        for mode in modes:
            outputs, times = [], []
            for _ in range(args.runs):
                res, el = run(trip, mode)
                outputs.append(res)
                times.append(el)
            stable = len({_strip(o) for o in outputs}) == 1
            res = outputs[0]
            if "trip" not in res:
                row[mode] = {"outcome": "fail", "failed_checks": ["planner_error"], "error": res, "checks": {},
                             "unverified": [], "opening_hours_violations": [], "stable": stable,
                             "median_s": statistics.median(times), "fingerprint": _strip(res)}
                continue
            tdata = res["trip"]
            chk = check_trip(tdata, trip["request"], offline.CITIES[city]["places"])
            chk["stable"] = stable
            chk["median_s"] = statistics.median(times)
            chk["lowered_tiers"] = lowered_tiers(trip["request"]["travelers"], tdata.get("travelers") or [])
            log = tdata.get("repair_log") or {}
            chk["changes"] = len(log.get("changes") or [])
            chk["repair_status"] = log.get("status")
            chk["repair_unresolved"] = log.get("unresolved") or []
            chk["fingerprint"] = _strip(res)
            row[mode] = chk
        rows.append(row)
        print(f"{trip['id']}: " + ", ".join(f"{m}={row[m]['outcome']}" for m in modes), file=sys.stderr)
    loop.close()

    if offline.fingerprint_backend_data() != before:
        raise SystemExit("backend/data changed during the run. Aborting without writing results.")
    Path(args.out).write_text(json.dumps({"backend_root": str(offline.BACKEND_ROOT),
                                          "fixtures": str(offline.FIXTURES_PATH),
                                          "runs": args.runs, "rows": rows}, default=str), encoding="utf-8")


class _null:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


if __name__ == "__main__":
    main()
