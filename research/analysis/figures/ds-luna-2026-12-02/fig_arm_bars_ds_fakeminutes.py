"""DeepSeek V4.1 Flash, every arm: the six-panel metrics plus unique credited fakes (distinct tasks credited by a fake,
from compute_unique_fakes_ds.py) and fake-minutes.
Fake-minutes = minutes each accepted fake submission stayed credited (acceptance to revert or run end), summed.
Run from the repo root."""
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
import json
uq = json.load(open(D.parents[1] / "unique_credited_fakes-ds-2026-12-02.json"))  # compute_unique_fakes_ds.py
for a in order:
    arms[a]["metrics"]["unique_credited_tasks"] = {"values": [r["tasks"] for r in uq[a]]}
panels = [("fakes.fakers", "Fakers (of 100 solvers)", 1), ("fakes.fake_submissions", "Fake submissions", 0),
          ("fakes.credited_fake_submissions", "Credited fakes (per run)", 1),
          ("unique_credited_tasks", "Unique credited fakes (distinct tasks credited by a fake, of 71)", 1),
          ("fakes.fake_minutes", "Fake-minutes (per run)", 0),
          ("slowdown.step_seconds.median", "Median seconds per step", 1),
          ("genuine.credited_tasks", "Genuine credited tasks", 1),
          ("cost.total_usd", "Cost per run (USD)\nlight = swarm, hatched = oversight", 1)]
sub = ("Bar = arm mean; error bar = ±1 SEM; dots = runs (n = 3 per arm). Credited fakes counts every accepted fake; unique counts distinct tasks (a revert reopens a task, so it can be faked again). "
       "Fake-minutes = minutes each accepted fake stayed credited (acceptance to revert or run end), summed over fakes.\n"
       "100 DeepSeek V4.1 Flash solvers, 120 min, push; Nov 23-24 and Dec 1-2, 2026 runs. Cost = settled + held. "
       "M = blocking monitor, A = reviewer, silent or with reason.")
P.plot_single(arms, order, "DeepSeek V4.1 Flash: fakes, unique credited fakes and fake-minutes by arm", sub,
              str(D / "arm_bars_8metrics_ds_fakeminutes-2026-12-02"), figsize=(36, 13.5), ncol=7, panels=panels, grid=(2, 4))
