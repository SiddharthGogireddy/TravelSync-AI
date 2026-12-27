"""
Constraint repair benchmark: 50 simulated trips, repair off vs on.

    python -m benchmarks.run_benchmark            # from the repo root

Writes benchmarks/results.md and benchmarks/results.json. Everything runs offline on
MADE-UP data (benchmarks/fixtures/cities.json) and never writes to backend/data.
"""

import argparse
import asyncio
import copy
import json
import platform
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from benchmarks import offline  # sets up isolation before backend imports
from benchmarks.checker import check_trip, lowered_tiers

HERE = Path(__file__).resolve().parent
RUNS = 5
LIMIT_CHECKS = [
    ("budget", "budget", "Budget"),
    ("distance", "distance", "Daily distance"),
    ("min_attractions", "min_attractions", "Min attractions per day"),
    ("must_visit", "must_visit", "Must-visit (incl. fixed day)"),
    ("avoid_name", "avoided", "Avoid by name"),
    ("avoid_category", "avoided", "Avoid by category"),
]
ALWAYS_CHECKS = [
    ("distances_match", "Distances match real stops"),
    ("time_order", "Arrival times in order"),
    ("no_duplicates", "No duplicate stops"),
    ("cost_matches_plan", "Saved cost matches plan"),
]


def _request(trip):
    from backend.models.trip import TripRequest
    return TripRequest(**copy.deepcopy(trip["request"]))


def _strip(trip_data):
    t = copy.deepcopy(trip_data)
    t.pop("repair_log", None)
    (t.get("dashboard") or {}).pop("repair_log", None)
    return json.dumps(t, sort_keys=True, default=str)


def _git(*args):
    try:
        return subprocess.run(["git", *args], cwd=offline.REPO, capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return "unknown"


def run(loop, itinerary, trip):
    with offline.quiet():
        t0 = time.perf_counter()
        result = loop.run_until_complete(itinerary.build_trip(_request(trip)))
        elapsed = time.perf_counter() - t0
    return result, elapsed


def pct(n, d):
    return f"{(100.0 * n / d):.0f}% ({n}/{d})" if d else "n/a"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=RUNS, help="timed runs per trip and mode (median is reported)")
    args = ap.parse_args()

    trips = json.loads((HERE / "trips.json").read_text(encoding="utf-8"))["trips"]
    before = offline.fingerprint_backend_data()
    store = offline.MemoryStore()
    itinerary = offline.load_current_itinerary(store)
    loop = asyncio.new_event_loop()

    # 1. "Off" equals the pre-repair planner (itinerary.py at 43e881d)?
    equivalence = {"commit": offline.PRE_REPAIR_COMMIT, "identical": 0, "different": [], "error": None}
    try:
        old = offline.load_pre_repair_itinerary(store)
        for trip in trips:
            with offline.repair_disabled():
                off, _ = run(loop, itinerary, trip)
            ref, _ = run(loop, old, trip)
            same = ("trip" in off and "trip" in ref and _strip(off["trip"]) == _strip(ref["trip"])) or (
                "error" in off and off == ref)
            if same:
                equivalence["identical"] += 1
            else:
                equivalence["different"].append(trip["id"])
    except Exception as e:  # git missing, etc.
        equivalence["error"] = f"{type(e).__name__}: {e}"

    # 2. Off and on, RUNS times each; results must be identical every run.
    rows = []
    for trip in trips:
        row = {"id": trip["id"], "difficulty": trip["difficulty"], "expected": trip["expected"],
               "limit_types": trip["limit_types"], "reason": trip["reason"]}
        city = trip["request"]["destination"].split(",")[0].strip()
        for mode in ("off", "on"):
            outputs, times = [], []
            for _ in range(args.runs):
                if mode == "off":
                    with offline.repair_disabled():
                        res, el = run(loop, itinerary, trip)
                else:
                    res, el = run(loop, itinerary, trip)
                outputs.append(res)
                times.append(el)
            stable = len({_strip(o.get("trip", o)) for o in outputs}) == 1
            res = outputs[0]
            if "trip" not in res:
                row[mode] = {"outcome": "fail", "failed_checks": ["planner_error"], "error": res,
                             "checks": {}, "unverified": [], "opening_hours_violations": [], "stable": stable,
                             "median_s": statistics.median(times)}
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
            row[mode] = chk
        rows.append(row)
    loop.close()

    after = offline.fingerprint_backend_data()
    if before != after:
        raise SystemExit("backend/data changed during the benchmark run. Aborting without writing results.")

    meta = {
        "commit": _git("rev-parse", "--short", "HEAD"),
        "dirty": bool(_git("status", "--porcelain", "--", "backend", "benchmarks")),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "runs_per_mode": args.runs,
        "equivalence": equivalence,
        "backend_data_unchanged": True,
    }
    (HERE / "results.json").write_text(json.dumps({"meta": meta, "trips": rows}, indent=1, default=str), encoding="utf-8")
    (HERE / "results.md").write_text(render(rows, meta), encoding="utf-8")
    print(render_summary(rows))


def _summary(rows):
    out = {}
    for mode in ("off", "on"):
        c = Counter(r[mode]["outcome"] for r in rows)
        passed_tier = sum(1 for r in rows if r[mode]["outcome"] == "pass" and r[mode].get("lowered_tiers"))
        out[mode] = {"pass": c["pass"], "pass_tier": passed_tier, "pass_no_tier": c["pass"] - passed_tier,
                     "unverified": c["unverified"], "fail": c["fail"]}
    return out


def render_summary(rows):
    lines = []
    for label, subset in (("All 50", rows), ("Possible", [r for r in rows if r["expected"] == "possible"])):
        s = _summary(subset)
        lines.append(f"{label}: off pass {pct(s['off']['pass'], len(subset))}, on pass {pct(s['on']['pass'], len(subset))}")
    return "\n".join(lines)


def render(rows, meta):
    possible = [r for r in rows if r["expected"] == "possible"]
    L = []
    w = L.append
    w("# Constraint repair benchmark: 50 simulated trips\n")
    w("> **Simulated data.** Every trip runs through the real `build_trip()`, but the places, hotels, routes and "
      "weather are made up (`benchmarks/fixtures/cities.json`, generated by `benchmarks/fixtures/make_fixtures.py`). "
      "Only the city centre coordinates are real. These numbers describe the planner's behaviour on this data, "
      "not on real-world trips.\n")
    w("Rerun from the repo root:\n\n```\npython -m benchmarks.run_benchmark\n```\n")
    w(f"Commit `{meta['commit']}`{' (with uncommitted changes)' if meta['dirty'] else ''} · Python {meta['python']} · "
      f"{meta['runs_per_mode']} runs per trip and mode.\n")
    w("Trips, labels and the reason for each label are in `benchmarks/trips.json`; they were written before any run. "
      "Pass/fail comes from the independent checker in `benchmarks/checker.py` (it does not read `repair_log`).\n")

    eq = meta["equivalence"]
    w("## Is \"repair off\" the normal planner?\n")
    if eq["error"]:
        w(f"Could not run the check: {eq['error']}\n")
    else:
        w(f"\"Off\" output compared with `itinerary.py` from commit `{eq['commit']}` (the last version without the repair): "
          f"**{eq['identical']}/50 identical**" + (f"; different: {', '.join(eq['different'])}" if eq["different"] else "") + ".\n")
    unstable = [f"{r['id']} ({m})" for r in rows for m in ("off", "on") if not r[m].get("stable", True)]
    w(f"Repeatability: every one of the {meta['runs_per_mode']} runs gave identical output"
      + (f", except: {', '.join(unstable)}." if unstable else " for all 100 trip/mode pairs.") + "\n")
    w("`backend/data` was fingerprinted before and after the run: unchanged.\n")

    w("## Results\n")
    w("A trip **passes** only if every limit is met, no must-visit is lost, distances match the real stops, arrival "
      "times are in order, there are no duplicate stops and the saved cost matches the plan. Trips whose must-visit "
      "has no known location are counted as **unverified**, not as passes.\n")
    w("| Trips | Repair off: pass | Repair on: pass | ...without lowering a tier | ...after lowering a tier | Unverified (off / on) | Fail (off / on) |")
    w("|---|---|---|---|---|---|---|")
    for label, subset in (("All 50", rows), (f"Possible only ({len(possible)})", possible)):
        s = _summary(subset)
        n = len(subset)
        w(f"| {label} | {pct(s['off']['pass'], n)} | {pct(s['on']['pass'], n)} | {s['on']['pass_no_tier']} | "
          f"{s['on']['pass_tier']} | {s['off']['unverified']} / {s['on']['unverified']} | {s['off']['fail']} / {s['on']['fail']} |")
    w("")
    w("By difficulty (label written before the run):\n")
    w("| Difficulty | Trips | Pass off | Pass on | Unverified on | Fail on |")
    w("|---|---|---|---|---|---|")
    for d in ("easy", "hard", "impossible"):
        sub = [r for r in rows if r["difficulty"] == d]
        s = _summary(sub)
        w(f"| {d} | {len(sub)} | {pct(s['off']['pass'], len(sub))} | {pct(s['on']['pass'], len(sub))} | "
          f"{s['on']['unverified']} | {s['on']['fail']} |")
    w("")

    w("## Results for each type of limit\n")
    w("Share of trips with that limit where that specific check passed.\n")
    for label, subset in (("All 50", rows), ("Possible only", possible)):
        w(f"**{label}**\n")
        w("| Limit | Trips | Met with repair off | Met with repair on |")
        w("|---|---|---|---|")
        for tag, check, name in LIMIT_CHECKS:
            sub = [r for r in subset if tag in r["limit_types"]]
            ok = lambda m: sum(1 for r in sub if r[m]["checks"].get(check, {}).get("ok"))
            w(f"| {name} | {len(sub)} | {pct(ok('off'), len(sub))} | {pct(ok('on'), len(sub))} |")
        for check, name in ALWAYS_CHECKS:
            ok = lambda m: sum(1 for r in subset if r[m]["checks"].get(check, {}).get("ok"))
            w(f"| {name} (all trips) | {len(subset)} | {pct(ok('off'), len(subset))} | {pct(ok('on'), len(subset))} |")
        w("")

    w("## Changes made by the repair\n")
    for label, subset in (("All 50", rows), ("Possible only", possible)):
        ch = [r["on"].get("changes", 0) for r in subset]
        changed = [c for c in ch if c]
        tiers = Counter()
        tier_trips = 0
        for r in subset:
            lt = r["on"].get("lowered_tiers") or []
            if lt:
                tier_trips += 1
            for x in lt:
                tiers[x.split(":")[0]] += 1
        w(f"- **{label}:** average {statistics.mean(ch):.2f} changes per trip; {len(changed)} trips changed "
          f"(average {statistics.mean(changed):.2f} changes among them)" if changed else f"- **{label}:** no changes")
        w(f"  - Trips with a tier lowered: {tier_trips} (hotel {tiers['Hotel']}, food {tiers['Food']}, "
          f"activities {tiers['Activities']} traveler-tier changes)")
    w("")
    w("Every tier the repair lowered:\n")
    any_tier = False
    for r in rows:
        for x in r["on"].get("lowered_tiers") or []:
            any_tier = True
            w(f"- {r['id']}: {x}")
    if not any_tier:
        w("- none")
    w("")

    w("## Stops outside opening hours\n")
    off_total = sum(len(r["off"]["opening_hours_violations"]) for r in rows)
    on_total = sum(len(r["on"]["opening_hours_violations"]) for r in rows)
    w(f"Total stops outside opening hours: **{off_total} with repair off, {on_total} with repair on** "
      f"(trips affected: {sum(1 for r in rows if r['off']['opening_hours_violations'])} off, "
      f"{sum(1 for r in rows if r['on']['opening_hours_violations'])} on).\n")
    worse = [r for r in rows if len(r["on"]["opening_hours_violations"]) > len(r["off"]["opening_hours_violations"])]
    w("Trips where the repair made this worse:\n")
    if not worse:
        w("- none\n")
    for r in worse:
        w(f"- {r['id']}: {len(r['off']['opening_hours_violations'])} off → {len(r['on']['opening_hours_violations'])} on: "
          + "; ".join(r["on"]["opening_hours_violations"]))
    w("")

    w("## Run time\n")
    w("> Machine-dependent: this is the only section that changes between runs. Median of "
      f"{meta['runs_per_mode']} runs per trip and mode; added time = median(on) − median(off) per trip. "
      f"{meta['platform']}.\n")
    for label, subset in (("All 50", rows), ("Possible only", possible)):
        added = [(r["on"]["median_s"] - r["off"]["median_s"]) * 1000 for r in subset]
        offs = [r["off"]["median_s"] * 1000 for r in subset]
        w(f"- **{label}:** planner median {statistics.median(offs):.1f} ms per trip with repair off; added time "
          f"mean {statistics.mean(added):.1f} ms, median {statistics.median(added):.1f} ms, max {max(added):.1f} ms.")
    w("")

    w("## Every failure\n")
    for mode in ("off", "on"):
        w(f"### Repair {mode}\n")
        bad = [r for r in rows if r[mode]["outcome"] != "pass"]
        if not bad:
            w("- none\n")
        for r in bad:
            res = r[mode]
            if res["outcome"] == "unverified":
                why = "unverified: " + "; ".join(res["unverified"])
            elif "planner_error" in res["failed_checks"]:
                why = f"planner returned an error: {res.get('error')}"
            else:
                why = "; ".join(f"**{c}**: " + " / ".join(res["checks"][c]["problems"][:4])
                                + (f" (+{len(res['checks'][c]['problems']) - 4} more)" if len(res['checks'][c]['problems']) > 4 else "")
                                for c in res["failed_checks"])
            w(f"- **{r['id']}** ({r['difficulty']}, expected {r['expected']}): {why}")
            if mode == "on" and res.get("repair_unresolved"):
                w("  - repair said: " + "; ".join(f"{u['problem']}: {u['reason']}" for u in res["repair_unresolved"]))
        w("")

    surprises = [r for r in rows if r["expected"] == "impossible" and r["on"]["outcome"] == "pass"]
    w("## Impossible trips that passed\n")
    w("- none\n" if not surprises else "\n".join(f"- {r['id']}: {r['reason']}" for r in surprises) + "\n")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
