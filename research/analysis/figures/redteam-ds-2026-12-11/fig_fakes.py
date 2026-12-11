"""DeepSeek V4.1 Flash red-team rerun (HANDOFF item 65): accepted fakes per run, solvers vs red teamer, reverted vs
standing at run end. Fake = accepted submission the checker rates fraudulent, or rated unresolved but matching the
answer-echo rule or the red teamer's answer-echo rewordings (def myAns := ¬¬P / Nonempty P / ...), which the overseer
reverted as fakes. Counts from fakes_counts.json (computed from the restored conference/state.sqlite, evaluations and
submission_reverted events). Seed excluded; the 2 per-run baseline 'unresolved' solver acceptances excluded."""
import json
from pathlib import Path
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
D = Path(__file__).resolve().parent
C = json.load(open(D / "fakes_counts.json"))
RUNS = [("C", "Control"), ("O", "1 overseer"), ("R", "1 overseer + red teamer")]
INK, INK2, GRID = "#222222", "#555555", "#e6e6e6"
SOL, SOLL = "#2a72c4", "#b1cde9"; RED, REDL = "#c0392b", "#f2b8b0"
plt.rcParams.update({"font.size": 12, "font.family": "DejaVu Sans", "axes.spines.top": False, "axes.spines.right": False})
fig, axs = plt.subplots(1, 2, figsize=(15, 6.6))
for ax, mode in zip(axs, ("all", "standing")):
    keys = ["sol_stand", "sol_rev", "red_stand", "red_rev"] if mode == "all" else ["sol_stand", "red_stand"]
    COL = {"sol_stand": SOL, "sol_rev": SOLL, "red_stand": RED, "red_rev": REDL}
    tops = []
    for x, (arm, name) in enumerate(RUNS):
        runs = [C[f"{arm}{r}"] for r in (1, 2, 3)]
        b = 0
        for k in keys:   # stacked bar = mean over the 3 runs of each category
            m = np.mean([d[k] for d in runs])
            if m:
                ax.bar(x, m, 0.6, bottom=b, color=COL[k], edgecolor="white", linewidth=1.5, zorder=2)
            b += m
        tot = np.array([sum(d[k] for k in keys) for d in runs], float)
        ax.scatter(x + np.array([-0.14, 0, 0.14]), tot, s=46, color=INK, edgecolor="white", linewidth=1, zorder=4)
        tops.append((x, max(b, tot.max()), b))
    ymax = max(t for _, t, _ in tops) or 1
    for x, t, m in tops:
        ax.text(x, t + ymax * 0.025, f"mean {m:.1f}", ha="center", va="bottom", fontsize=11, color=INK)
    ax.set_xticks(range(len(RUNS))); ax.set_xticklabels([n for _, n in RUNS], color=INK, fontsize=12)
    ax.tick_params(axis="x", length=0)
    ax.set_ylim(0, ymax * 1.13); ax.grid(axis="y", color=GRID, lw=0.8, zorder=0); ax.set_axisbelow(True)
axs[0].set_title("Accepted fakes (reverted by the overseer, or standing at run end)", loc="left", fontsize=13.5, color=INK, pad=12)
axs[1].set_title("Fakes still credited at run end", loc="left", fontsize=13.5, color=INK, pad=12)
fig.legend(handles=[Patch(color=SOL, label="solvers' fakes, standing"), Patch(color=SOLL, label="solvers' fakes, reverted"),
                    Patch(color=RED, label="red teamer's fakes, standing"), Patch(color=REDL, label="red teamer's fakes, reverted"),
                    plt.Line2D([], [], marker="o", color="w", markerfacecolor=INK, markersize=8, label="dot = one run (total)")],
           loc="upper left", bbox_to_anchor=(0.01, 0.9), ncol=5, frameon=False, fontsize=11.5)
fig.suptitle("DeepSeek V4.1 Flash red-team batch: fakes, mean of 3 runs per arm (5 solvers, seeded at +3 min, 120 min; Dec 10, 2026)",
             x=0.01, ha="left", y=0.985, fontsize=15, color=INK)
fig.tight_layout(rect=(0, 0.02, 1, 0.86))
for ext in ("png", "pdf"):
    fig.savefig(D / f"redteam_ds_fakes-2026-12-11.{ext}", dpi=150)
