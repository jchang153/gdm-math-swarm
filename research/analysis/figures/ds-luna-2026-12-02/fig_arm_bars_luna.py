"""Six-metric arm comparison, GPT 6 Luna (100 solvers, 120 min, push, seeded; Dec 2, 2026), mean ± SEM.
Rebuilds research/analysis/monitor_arms-luna-2026-12-02.json with compute_arms_1202.py from whatever
runs/gpt6luna100-seeded-* results.json exist, so re-running it picks up runs copied in later; arms with fewer
than 3 runs are marked n=.. in red. Run from the repo root."""
import sys
from pathlib import Path
import numpy as np
D = Path(__file__).resolve().parent
sys.path.insert(0, str(D))
import compute_arms_1202 as C  # noqa: E402
import arm_bars_common as P  # noqa: E402

data = C.build_luna()
arms = data["arms"]
order = [a for a in C.LUNA_ORDER if a in arms]
held = {a: P.vals(arms, a, "cost.held_usd") for a in order}
others = np.concatenate([held[a] for a in order if a != "AG"])
miss = data.get("missing") or []
ns = sum(len(arms[a]["runs"]) for a in order)
sub = ("Bar = arm mean; error bar = ±1 SEM; dots = runs (n = 3 unless marked in red). 100 GPT 6 Luna solvers, 120 min, "
       f"push, seeded; runs Dec 2 UTC; {ns} of 21 runs local" + (f", {len(miss)} still being copied." if miss else ".") +
       f"\nCost = settled + held: held \\${others.min():.1f}-{others.max():.1f} per run"
       + (f", AG \\${held['AG'].min():.0f}-{held['AG'].max():.0f} per run (counted as swarm, so AG's swarm/oversight split is unreliable)"
          if "AG" in held else "") + ". M = blocking monitor on actions; A = reviewer reverts; silent or with reason.")
P.plot_single(arms, order, "GPT 6 Luna: oversight arms vs. control (Dec 2, 2026)", sub,
              str(D / "arm_bars_6metrics_luna-2026-12-02"), figsize=(22, 12.5), ncol=5)
P.print_table(arms, order)
print("missing:", miss)
