#### New issues the holdout set found (listed, not fixed)

Written by hand after the first holdout run and checked again after the rerun: both are still there. Neither changes a pass/fail result.

1. **Stops with a shortened visit are marked as closed.** When a stop is reached before closing time but there isn't time for the full visit, the scheduler shortens the visit to end at closing time and sets `is_open_on_arrival: false`, though the place is open on arrival (`backend/services/planner/opening_hours_scheduler.py`, the "Shortened to fit typical hours" branch). The checker reads that flag, so these stops are counted under "stops outside opening hours": all 6 holdout stops on HX06 and HX07 are of this kind (e.g. HX06 Day 1, Ivory Ramparts 05:10–05:30 PM, open until 05:30 PM). This is in the original planner too; fix 5 did not change it.
2. **The distance reason describes only the last round.** On HX08 and HX09 the repair made 8 changes that cut daily distance from about 5 km to about 1.1–1.3 km, then reported "None of the 26 possible change(s) reduced it." That is true of the final round only and reads as if nothing helped.
