"""
Constraint repair benchmark: 50 simulated trips (development set) + 50 new simulated trips
(holdout set), several planner versions.

    python -m benchmarks.run_benchmark            # from the repo root (needs git)

Each version runs in its own process (benchmarks/run_version.py) from its own copy of
backend/: older commits are extracted with `git archive` into a temp folder. Everything runs
offline on MADE-UP data and never writes to backend/data. Writes benchmarks/results.md and
benchmarks/results.json.
"""

import argparse
import io
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
RUNS = 5
ORIGINAL = "43e881d"       # last planner without constraint repair
FIRST_REPAIR = "bc2c0be"   # constraint repair, before the six fixes
FIRST_RESULTS = "56183e1"  # commit holding the first benchmark results
FIRST_FIXES = "d9c97d0"    # first round of six fixes
PREVIOUS_RESULTS = "8ee15fb"  # results published before the second round of six fixes

SETS = {
    "holdout": {"trips": HERE / "trips_holdout.json", "fixtures": HERE / "fixtures" / "cities_holdout.json"},
    "dev": {"trips": HERE / "trips.json", "fixtures": HERE / "fixtures" / "cities.json"},
}
# (key, label, tree, modes, sets)
VERSIONS = [
    ("original", f"Original planner ({ORIGINAL})", ORIGINAL, ["plain"], ["holdout", "dev"]),
    ("first", f"First repair ({FIRST_REPAIR}), before fixes", FIRST_REPAIR, ["off", "on"], ["dev"]),
    ("fixed", "Fixed planner (working tree)", None, ["off", "on"], ["holdout", "dev"]),
    ("form", "Fixed planner, Low/High instead of Budget/Luxury", None, ["off", "on"], ["holdout", "dev"]),
]
COLUMNS = [  # (column key, label, version, mode)
    ("original", f"Original ({ORIGINAL})", "original", "plain"),
    ("fixed_off", "Fixed, repair off", "fixed", "off"),
    ("fixed_on", "Fixed, repair on", "fixed", "on"),
]
LIMIT_CHECKS = [
    ("budget", "budget", "Budget"),
    ("distance", "distance", "Daily distance"),
    ("min_attractions", "min_attractions", "Min attractions per day"),
    ("must_visit", "must_visit", "Must-visit (incl. fixed day)"),
    ("fixed_day_must_visit", "must_visit", "...of which fixed-day must-visit"),
    ("avoid_name", "avoided", "Avoid by name"),
    ("avoid_category", "avoided", "Avoid by category"),
]
ALWAYS_CHECKS = [
    ("distances_match", "Distances match real stops"),
    ("time_order", "Arrival times in order"),
    ("no_duplicates", "No duplicate stops"),
    ("cost_matches_plan", "Saved cost matches plan"),
]


def git(*args, binary=False):
    r = subprocess.run(["git", *args], cwd=REPO, capture_output=True, check=True)
    return r.stdout if binary else r.stdout.decode("utf-8").strip()


def extract(commit, dest):
    data = git("archive", "--format=tar", commit, "backend", binary=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")
    return dest


def pct(n, d):
    return f"{(100.0 * n / d):.0f}% ({n}/{d})" if d else "n/a"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=RUNS, help="runs per trip and mode (median time is reported)")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="travelsync-bench-trees-"))
    results = {s: {} for s in SETS}
    try:
        for key, label, commit, modes, sets in VERSIONS:
            root = extract(commit, tmp / commit) if commit else REPO
            for s in sets:
                out = tmp / f"{key}-{s}.json"
                env = dict(os.environ, BENCH_BACKEND_ROOT=str(root), BENCH_FIXTURES=str(SETS[s]["fixtures"]),
                           PYTHONHASHSEED="0")  # same set iteration order in every process
                print(f"Running {label} on the {s} set ...", file=sys.stderr)
                subprocess.run([sys.executable, "-m", "benchmarks.run_version", "--trips", str(SETS[s]["trips"]),
                                "--modes", ",".join(modes), "--runs", str(args.runs), "--out", str(out),
                                *(["--form-levels"] if key == "form" else [])],
                               cwd=REPO, env=env, check=True, stderr=subprocess.DEVNULL)
                results[s][key] = json.loads(out.read_text(encoding="utf-8"))["rows"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    meta = {
        "commit": git("rev-parse", "--short", "HEAD"),
        "dirty": bool(git("status", "--porcelain", "--", "backend", "benchmarks")),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "runs": args.runs,
    }
    try:
        first_md = git("show", f"{FIRST_RESULTS}:benchmarks/results.md")
    except Exception as e:
        first_md = f"(could not read {FIRST_RESULTS}:benchmarks/results.md: {e})"

    previous = json.loads(git("show", f"{PREVIOUS_RESULTS}:benchmarks/results.json"))["sets"]

    slim = {s: {k: [{**r, **{m: {kk: vv for kk, vv in r[m].items() if kk != "fingerprint"}
                             for m in ("plain", "off", "on") if m in r}} for r in rows]
                for k, rows in v.items()} for s, v in results.items()}
    (HERE / "results.json").write_text(json.dumps({"meta": meta, "sets": slim}, indent=1, default=str), encoding="utf-8")
    md = render(results, meta, first_md, previous)
    (HERE / "results.md").write_text(md, encoding="utf-8")
    for s in SETS:
        print(f"[{s}] " + "; ".join(f"{lab}: {sum(1 for r in col_rows(results[s], c) if r['outcome'] == 'pass')}/50 pass"
                                     for c, lab, *_ in COLUMNS))
        same, total, diffs = compare_levels(results[s])
        print(f"[{s}] Low/High vs Budget/Luxury: {same}/{total} plans identical" + (f"; different: {diffs}" if diffs else ""))


# ---------------------------------------------------------------- rendering

def col_rows(res, col):
    _, _, version, mode = next(c for c in COLUMNS if c[0] == col)
    return [r[mode] for r in res[version]]


def summary(cells):
    c = Counter(x["outcome"] for x in cells)
    tier = sum(1 for x in cells if x["outcome"] == "pass" and x.get("lowered_tiers"))
    return {"pass": c["pass"], "tier": tier, "no_tier": c["pass"] - tier, "unverified": c["unverified"], "fail": c["fail"]}


def compare_levels(res):
    """Compares every plan made from Low/High with the one made from Budget/Luxury (whole saved trip)."""
    diffs = [f"{a['id']} ({mode})" for a, b in zip(res["fixed"], res["form"]) for mode in ("off", "on")
             if (a[mode]["outcome"], a[mode]["fingerprint"]) != (b[mode]["outcome"], b[mode]["fingerprint"])]
    total = 2 * len(res["fixed"])
    return total - len(diffs), total, diffs


def _stops(fingerprint):
    t = json.loads(fingerprint)
    return {d: [(p.get("name"), p.get("arrival_time"), p.get("departure_time")) for p in ps]
            for d, ps in (t.get("day_schedule") or {}).items()} if isinstance(t, dict) else t


def failure_text(res):
    if res["outcome"] == "unverified":
        return "unverified: " + "; ".join(res["unverified"])
    if "planner_error" in res["failed_checks"]:
        return f"planner returned an error: {res.get('error')}"
    parts = []
    for c in res["failed_checks"]:
        probs = res["checks"][c]["problems"]
        parts.append(f"**{c}**: " + " / ".join(probs[:4]) + (f" (+{len(probs) - 4} more)" if len(probs) > 4 else ""))
    return "; ".join(parts)


def render_set(w, res, set_key, n_label):
    meta_rows = res["fixed"]
    n = len(meta_rows)
    idx_possible = [i for i, r in enumerate(meta_rows) if r["expected"] == "possible"]
    cols = [(c, lab, col_rows(res, c)) for c, lab, *_ in COLUMNS]

    w("| Trips | " + " | ".join(f"{lab}: pass" for _, lab, _ in cols) + " | Repair on: passed without / after lowering a tier |")
    w("|---|" + "---|" * len(cols) + "---|")
    for label, idx in ((f"All {n}", range(n)), (f"Possible only ({len(idx_possible)})", idx_possible)):
        sums = [summary([cells[i] for i in idx]) for _, _, cells in cols]
        w(f"| {label} | " + " | ".join(pct(s["pass"], len(idx)) for s in sums) + f" | {sums[-1]['no_tier']} / {sums[-1]['tier']} |")
    w("")
    w("Pass / unverified / fail counts by difficulty (labels written before any run):\n")
    w("| Difficulty | Trips | " + " | ".join(lab for _, lab, _ in cols) + " |")
    w("|---|---|" + "---|" * len(cols))
    for d in ("easy", "hard", "impossible"):
        idx = [i for i, r in enumerate(meta_rows) if r["difficulty"] == d]
        cells = []
        for _, _, cc in cols:
            s = summary([cc[i] for i in idx])
            cells.append(f"{s['pass']} / {s['unverified']} / {s['fail']}")
        w(f"| {d} | {len(idx)} | " + " | ".join(cells) + " |")
    w("")

    w(f"#### Results for each type of limit ({n_label})\n")
    w("Share of trips with that limit where that specific check passed.\n")
    for label, idx in ((f"All {n}", list(range(n))), ("Possible only", idx_possible)):
        w(f"**{label}**\n")
        w("| Limit | Trips | " + " | ".join(lab for _, lab, _ in cols) + " |")
        w("|---|---|" + "---|" * len(cols))
        for tag, check, name in LIMIT_CHECKS:
            sub = [i for i in idx if tag in meta_rows[i]["limit_types"]]
            w(f"| {name} | {len(sub)} | " + " | ".join(
                pct(sum(1 for i in sub if cc[i]["checks"].get(check, {}).get("ok")), len(sub)) for _, _, cc in cols) + " |")
        for check, name in ALWAYS_CHECKS:
            w(f"| {name} (all trips) | {len(idx)} | " + " | ".join(
                pct(sum(1 for i in idx if cc[i]["checks"].get(check, {}).get("ok")), len(idx)) for _, _, cc in cols) + " |")
        w("")

    on = col_rows(res, "fixed_on")
    off = col_rows(res, "fixed_off")
    w(f"#### Changes made by the repair ({n_label}, fixed planner)\n")
    ch = [x.get("changes", 0) for x in on]
    changed = [c for c in ch if c]
    tiers, tier_trips = Counter(), 0
    for x in on:
        if x.get("lowered_tiers"):
            tier_trips += 1
        for t in x.get("lowered_tiers") or []:
            tiers[t.split(":")[0]] += 1
    w(f"- Average {statistics.mean(ch):.2f} changes per trip; {len(changed)} trips changed"
      + (f" (average {statistics.mean(changed):.2f} among them)." if changed else "."))
    w(f"- Trips with a tier lowered: {tier_trips} (hotel {tiers['Hotel']}, food {tiers['Food']}, activities "
      f"{tiers['Activities']} traveler-tier changes).")
    w("- Every tier the repair lowered:")
    lowered = [(r["id"], t) for r, x in zip(meta_rows, on) for t in x.get("lowered_tiers") or []]
    w("\n".join(f"  - {i}: {t}" for i, t in lowered) if lowered else "  - none")
    w("")

    w(f"#### Stops outside typical opening hours ({n_label})\n")
    w("The planner guesses opening hours from the type of place, so this checks the plan against those guesses.\n")
    w("| | " + " | ".join(lab for _, lab, _ in cols) + " |")
    w("|---|" + "---|" * len(cols))
    w("| Stops outside opening hours | " + " | ".join(str(sum(len(x["opening_hours_violations"]) for x in cc)) for _, _, cc in cols) + " |")
    w("| Trips affected | " + " | ".join(str(sum(1 for x in cc if x["opening_hours_violations"])) for _, _, cc in cols) + " |")
    w("")
    worse = [(r, a, b) for r, a, b in zip(meta_rows, off, on) if len(b["opening_hours_violations"]) > len(a["opening_hours_violations"])]
    w("Trips where the repair made this worse (fixed planner, off → on):\n")
    w("\n".join(f"- {r['id']}: {len(a['opening_hours_violations'])} → {len(b['opening_hours_violations'])}: "
                + "; ".join(b["opening_hours_violations"]) for r, a, b in worse) if worse else "- none")
    w("")

    unstable = [f"{r['id']} ({lab})" for _, lab, cc in cols for r, x in zip(meta_rows, cc) if not x.get("stable", True)]
    w(f"Repeatability: every run gave identical output" + (f", except: {', '.join(unstable)}." if unstable else
                                                           f" for all {n * len(cols)} trip/version pairs.") + "\n")

    w(f"#### Every failure ({n_label})\n")
    for c, lab, cc in cols:
        w(f"**{lab}**\n")
        bad = [(r, x) for r, x in zip(meta_rows, cc) if x["outcome"] != "pass"]
        if not bad:
            w("- none")
        for r, x in bad:
            w(f"- **{r['id']}** ({r['difficulty']}, expected {r['expected']}): {failure_text(x)}")
            if c == "fixed_on" and x.get("repair_unresolved"):
                w("  - repair said: " + "; ".join(f"{u['problem']}: {u['reason']}" for u in x["repair_unresolved"]))
        w("")
    surprises = [r["id"] for r, x in zip(meta_rows, on) if r["expected"] == "impossible" and x["outcome"] == "pass"]
    w(f"Impossible trips that passed with repair on: {', '.join(surprises) if surprises else 'none'}.\n")


def render(results, meta, first_md, previous):
    L = []
    w = L.append
    hold, dev = results["holdout"], results["dev"]
    w("# Constraint repair benchmark: 50 simulated trips + 50 new simulated trips\n")
    w("> **Simulated data.** Every trip runs through the real `build_trip()`, but the places, hotels, routes and "
      "weather are made up (`benchmarks/fixtures/*.json`, generated by `benchmarks/fixtures/make_fixtures.py`). Only "
      "the city centre coordinates are real. These numbers describe the planner's behaviour on this data, not on "
      "real-world trips.\n")
    w("Rerun from the repo root (needs git, to extract the older versions):\n\n```\npython -m benchmarks.run_benchmark\n```\n")
    w(f"Run on commit `{meta['commit']}`{' with uncommitted changes (the second round of fixes)' if meta['dirty'] else ''} · "
      f"Python {meta['python']} · {meta['runs']} runs per trip and version.\n")
    w("Versions compared, each run in its own process from its own copy of `backend/`:\n")
    w(f"- **Original ({ORIGINAL})**: the planner before constraint repair existed.")
    w("- **Fixed, repair off**: the current planner (with both rounds of fixes) with the repair step replaced by a "
      "pass-through that does what `build_trip` did before the repair (calculate the budget, then evaluate the "
      "constraints, on the unchanged plan).")
    w("- **Fixed, repair on**: the current planner as it ships.\n")
    w("A trip **passes** only if every limit is met, no must-visit is lost or on the wrong fixed day, distances match "
      "the real stops, arrival times are in order, there are no duplicate stops and the saved cost matches the plan. "
      "Trips whose must-visit has no known location count as **unverified**, not as passes. Pass/fail comes from the "
      "independent checker in `benchmarks/checker.py`, which does not read `repair_log`.\n")
    w("`backend/data` was fingerprinted before and after every run: unchanged.\n")

    w("## Second round of fixes: what changed since the last results\n")
    w("The planner was changed after the last published results: route stops are real places only, budget levels are "
      "converted when the request arrives, the user's budget cap is shown as the total, weather is matched to the trip "
      "dates, food words match whole words, and opening hours are labelled as typical. Both sets were rerun with the "
      "same trips, labels and fixtures. "
      f"The old numbers are from commit `{PREVIOUS_RESULTS}`.\n")
    w("| Set | Version | Before | Now | Trips whose result changed |")
    w("|---|---|---|---|---|")
    for set_key, name in (("holdout", "Holdout"), ("dev", "Development")):
        for mode in ("off", "on"):
            old = {r["id"]: r[mode]["outcome"] for r in previous[set_key]["fixed"]}
            new = {r["id"]: r[mode]["outcome"] for r in results[set_key]["fixed"]}
            changed = [f"{i} ({old[i]} → {new[i]})" for i in new if old[i] != new[i]]
            w(f"| {name} | Repair {mode} | {pct(sum(o == 'pass' for o in old.values()), len(old))} | "
              f"{pct(sum(o == 'pass' for o in new.values()), len(new))} | {', '.join(changed) or 'none'} |")
    w("")
    w("### Low / Medium / High gives the same results as Budget / Medium / Luxury\n")
    w("The trip form sends Low, Medium and High, while the trip files say Budget, Medium and Luxury. Both sets were run "
      "again with Low and High sent to the planner (converted in memory; the trip files are unchanged). Each pair of "
      "saved trips was compared in full: stops, times, costs, travelers and pass/fail result.\n")
    for set_key, name in (("holdout", "Holdout set"), ("dev", "Development set")):
        same, total, diffs = compare_levels(results[set_key])
        w(f"- **{name}:** {same}/{total} plans identical (50 trips, repair off and on)"
          + (f". Different: {', '.join(diffs)}." if diffs else "."))
    w("")

    w("## Main result: 50 new simulated trips (holdout set)\n")
    w("The first 50 trips were used to find the first six bugs, so they flatter the fixed planner. These 50 trips "
      "are new: generated by `benchmarks/make_holdout_trips.py` (seed 20270101) on new made-up place data "
      "(`benchmarks/fixtures/cities_holdout.json`, salt `holdout-20270101`), with the same rules and a similar mix. "
      "They were labelled possible/impossible, with a reason, before any planner ran on them. They were first run "
      f"after the first round of fixes (`{FIRST_FIXES}`) and rerun after the second round, so they are no longer unseen; no trip was "
      "changed and no fix was made to suit them.\n")
    render_set(w, hold, "holdout", "holdout set")
    notes = HERE / "notes_holdout.md"
    if notes.exists():  # hand-written observations about the holdout run
        w(notes.read_text(encoding="utf-8").strip() + "\n")

    w("## Development set: the original 50 simulated trips\n")
    w("Same trips, labels and fixtures as the first results (`benchmarks/trips.json`, `benchmarks/fixtures/cities.json`, "
      "unchanged).\n")
    render_set(w, dev, "dev", "development set")

    w("### Checker change: whole-word matching for avoided places\n")
    w("The checker now matches avoided words the way the fixed planner does: whole words, plurals included, in the "
      "name, the category and every raw OpenTripMap kind (so \"mall\" no longer matches \"Small Temple\"). It used a "
      "substring match before. The new rule is applied to **every** version and run above, including the original "
      "planner.\n")
    first = dev["first"]
    w(f"To show what this alone changes, the first repair ({FIRST_REPAIR}, the version behind the first results) was "
      "rerun under the new checker:\n")
    for mode in ("off", "on"):
        s = summary([r[mode] for r in first])
        w(f"- {FIRST_REPAIR}, repair {mode}: {pct(s['pass'], 50)} pass ({s['unverified']} unverified, {s['fail']} fail).")
    same = sum(1 for a, b in zip(dev["original"], first) if a["plain"]["fingerprint"] == b["off"]["fingerprint"])
    w(f"- {FIRST_REPAIR} with repair off gave output identical to {ORIGINAL} on {same}/50 trips.")
    diff = [a["id"] for a, b in zip(dev["original"], dev["fixed"])
            if _stops(a["plain"]["fingerprint"]) != _stops(b["off"]["fingerprint"])]
    w(f"- The fixed planner with repair off schedules different stops or times than {ORIGINAL} on {len(diff)}/50 "
      f"trips ({', '.join(diff) or 'none'}): fixes 1, 2, 4 and 5 change the normal planner, not only the repair. "
      "(Every trip's saved output also has new fields, such as each place's OpenTripMap kinds.)\n")

    w("## Run time\n")
    w("> Machine-dependent: the only section that changes between runs. Median of "
      f"{meta['runs']} runs per trip; added time = median(repair on) − median(repair off) per trip, fixed planner. "
      f"{meta['platform']}.\n")
    for label, res in (("Holdout set", hold), ("Development set", dev)):
        offs = [r["off"]["median_s"] * 1000 for r in res["fixed"]]
        added = [(r["on"]["median_s"] - r["off"]["median_s"]) * 1000 for r in res["fixed"]]
        orig = [r["plain"]["median_s"] * 1000 for r in res["original"]]
        w(f"- **{label}:** planner median {statistics.median(orig):.1f} ms ({ORIGINAL}), {statistics.median(offs):.1f} ms "
          f"(fixed, repair off); added time mean {statistics.mean(added):.1f} ms, median {statistics.median(added):.1f} ms, "
          f"max {max(added):.1f} ms.")
    w("")

    w("## Before fixes: the first results\n")
    w(f"Kept as they were published in commit `{FIRST_RESULTS}` (repair as of `{FIRST_REPAIR}`, old substring checker, "
      "development set only). Headings are shifted down one level; nothing else is changed.\n")
    w("<details><summary>First results (before fixes)</summary>\n")
    for line in first_md.splitlines():
        w("##" + line if line.startswith("#") else line)
    w("\n</details>")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
