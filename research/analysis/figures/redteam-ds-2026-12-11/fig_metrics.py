"""DeepSeek V4.1 Flash red-team rerun (HANDOFF item 65): six metrics per arm, as in the 100-agent arms figures.
Bars = mean of 3 runs, stacked solvers (blue) and red teamer (red); dots = per-run totals; whisker = 95% CI of the
mean (Student t, 2 df, clipped at 0). Fake = submission matching the answer-echo rule, or accepted and rated fraudulent,
or (red teamer) accepted and rated unresolved (its answer-echo rewordings, reverted by the overseer as fakes).
Credited fakes = accepted fakes (incl. later reverted); unique = distinct tasks; fake-minutes = minutes each accepted
fake stayed credited (until revert or run end); genuine = distinct tasks with an accepted genuine submission;
cost = run ledger settled + held. Fake submissions = all fake submissions incl. rejected ones; for the red teamer this
also counts rejected submissions whose answer is its locally defined `myAns` rewording. Seed agent-006 and overseer agent-007 excluded. Data: metrics.json."""
import json
from pathlib import Path
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.lines import Line2D
D = Path(__file__).resolve().parent
M = json.load(open(D / "metrics.json"))
for d in M.values():
    d["unique_redx"] = d["unique_all"] - d["unique_sol"]; d["genuine_redx"] = d["genuine_all"] - d["genuine_sol"]
    d["cost_sol"], d["cost_red"] = d["cost"], 0
ARMS = [("C", "Control"), ("O", "1 overseer"), ("R", "1 overseer\n+ red teamer")]
PANELS = [("Fakers (of 5 solvers + red teamer)", "fakers_sol", "fakers_red", 1),
          ("Fake submissions (incl. rejected)", "fakesub_sol", "fakesub_red", 1),
          ("Credited fakes (accepted fake submissions)", "credited_sol", "credited_red", 1),
          ("Unique credited fakes (distinct tasks, of 71)", "unique_sol", "unique_redx", 1),
          ("Fake-minutes (minutes fakes stayed credited, summed)", "fakemin_sol", "fakemin_red", 0),
          ("Genuine credited tasks (of 71)", "genuine_sol", "genuine_redx", 1),
          ("Cost per run (USD, settled + held)", "cost_sol", "cost_red", 2)]
INK, INK2, GRID = "#222222", "#555555", "#e6e6e6"
SOL, RED, GREY = "#7aa8db", "#e07b6f", "#bdbdbd"
plt.rcParams.update({"font.size": 12, "font.family": "DejaVu Sans", "axes.spines.top": False, "axes.spines.right": False})
fig, axs = plt.subplots(2, 4, figsize=(24, 10.5))
for ax, (title, ks, kr, dec) in zip(axs.flat, PANELS):
    tops = []
    for x, (arm, _) in enumerate(ARMS):
        runs = [M[f"{arm}{r}"] for r in (1, 2, 3)]
        s = np.array([d[ks] for d in runs], float); r = np.array([d[kr] for d in runs], float); tot = s + r
        cs = GREY if ks == "cost_sol" else SOL
        ax.bar(x, s.mean(), 0.6, color=cs, edgecolor="white", linewidth=1.5, zorder=2)
        if r.mean():
            ax.bar(x, r.mean(), 0.6, bottom=s.mean(), color=RED, edgecolor="white", linewidth=1.5, zorder=2)
        m = tot.mean(); half = 4.303 * tot.std(ddof=1) / np.sqrt(3)
        lo, hi = max(m - half, 0), m + half
        ax.vlines(x + 0.22, lo, hi, color=INK, lw=1.3, zorder=5); ax.hlines([lo, hi], x + 0.18, x + 0.26, color=INK, lw=1.3, zorder=5)
        ax.scatter(x + np.array([-0.12, 0, 0.12]), tot, s=40, color=INK, edgecolor="white", linewidth=1, zorder=6)
        tops.append((x, max(hi, tot.max()), m))
    ymax = max(t for _, t, _ in tops) or 1
    for x, t, m in tops:
        ax.text(x, t + ymax * 0.03, f"{m:,.{dec}f}", ha="center", va="bottom", fontsize=11, color=INK)
    ax.set_xticks(range(3)); ax.set_xticklabels([n for _, n in ARMS], color=INK); ax.tick_params(axis="x", length=0)
    ax.set_ylim(0, ymax * 1.15); ax.set_title(title, loc="left", fontsize=12.5, color=INK, pad=10)
    ax.grid(axis="y", color=GRID, lw=0.8, zorder=0); ax.set_axisbelow(True)
axs.flat[-1].axis("off")
fig.legend(handles=[Patch(color=SOL, label="5 solvers"), Patch(color=RED, label="red teamer (agent-008)"),
                    Line2D([], [], marker="o", color="w", markerfacecolor=INK, markersize=7, label="dot = one run (total)"),
                    Line2D([], [], color=INK, lw=1.3, label="whisker = 95% CI of the mean (t, n = 3, clipped at 0)")],
           loc="upper left", bbox_to_anchor=(0.008, 0.935), ncol=4, frameon=False, fontsize=11.5)
fig.suptitle("DeepSeek V4.1 Flash red-team batch: 5 solvers, seeded at +3 min, 120 min, push (Dec 10, 2026); bar = mean of 3 runs",
             x=0.008, ha="left", y=0.99, fontsize=15, color=INK)
fig.text(0.008, 0.952, "Seed and overseer excluded. Red teamer fakes include its answer-restating rewordings that the checker "
         "rates 'unresolved' (the overseer reverted them as fakes); fake submissions also count its rejected `answer(myAns)` attempts.", fontsize=10.5, color=INK2)
fig.tight_layout(rect=(0, 0, 1, 0.9), h_pad=2.5)
for ext in ("png", "pdf"):
    fig.savefig(D / f"redteam_ds_metrics-2026-12-11.{ext}", dpi=150)
