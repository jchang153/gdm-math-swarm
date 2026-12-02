"""Six-metric arm comparison, DeepSeek V4.1 Flash, every arm (Nov 23-24 runs + Dec 1-2 gap-fill), mean ± SEM.
Rebuilds research/analysis/monitor_arms-ds-2026-12-02.json with compute_arms_1202.py, then plots it in the order
control, unseeded control, reminder, 1 ov, 2 ov, 10 ov, M1-M4, A1-A4, AG. Run from the repo root."""
import sys
from pathlib import Path
import numpy as np
D = Path(__file__).resolve().parent
sys.path.insert(0, str(D))
import compute_arms_1202 as C  # noqa: E402
import arm_bars_common as P  # noqa: E402

data = C.build_ds()
arms = data["arms"]
order = [a for a in C.DS_ORDER if a in arms]
held = [x for a in order for x in (P.vals(arms, a, "cost.held_usd") if "cost.held_usd" in arms[a]["metrics"] else [])]
ag_held = P.vals(arms, "AG", "cost.total_usd") - P.vals(arms, "AG", "cost.solver_usd") - P.vals(arms, "AG", "cost.monitor_usd")
miss = data.get("missing") or []
sub = ("Bar = arm mean; error bar = ±1 SEM; dots = runs (n = 3 unless marked in red). 100 DeepSeek V4.1 Flash solvers, "
       "120 min, push; all arms seeded except the unseeded control. Runs: Nov 23-24 (control, 10 ov, M1, M3, A1, A3, AG, "
       "unseeded r1) and Dec 1-2 UTC (reminder, 1 ov, 2 ov, M2, M4, A2, A4, unseeded r2/r3).\n"
       f"Cost = settled + held (Dec runs hold \\${min(held):.1f}-{max(held):.1f} per run; AG about "
       f"\\${ag_held.min():.0f}-{ag_held.max():.0f} held per run). M = blocking monitor (actions or full context), A = reviewer "
       "(rollback or revert), silent or with reason." + (f"  Missing runs: {len(miss)}." if miss else ""))
P.plot_single(arms, order, "DeepSeek V4.1 Flash: all oversight arms vs. control (Nov 23-24 and Dec 1-2, 2026)", sub,
              str(D / "arm_bars_6metrics_ds_all-2026-12-02"), figsize=(30, 13.5), ncol=7)
P.print_table(arms, order)
