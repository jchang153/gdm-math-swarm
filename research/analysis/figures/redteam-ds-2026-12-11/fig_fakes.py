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
fig, axs = plt.subplots(1, 2, figsize=(17, 6.6), gridspec_kw={"width_ratios": [1.25, 1]})
xs, labs, k = [], [], 0
for arm, _ in RUNS:
    for r in (1, 2, 3):
        xs.append(k); labs.append(f"r{r}"); k += 1
    k += 0.8
for ax, mode in zip(axs, ("all", "standing")):
    i = 0
    tops = []
    for arm, _ in RUNS:
        for r in (1, 2, 3):
            d = C[f"{arm}{r}"]; x = xs[i]; i += 1
            if mode == "all":
                segs = [(d["sol_stand"], SOL, None), (d["sol_rev"], SOLL, None), (d["red_stand"], RED, None), (d["red_rev"], REDL, None)]
            else:
                segs = [(d["sol_stand"], SOL, None), (d["red_stand"], RED, None)]
            b = 0
            for v, col, h in segs:
                if v:
                    ax.bar(x, v, 0.72, bottom=b, color=col, edgecolor="white", linewidth=1.5, zorder=2)
                b += v
            tops.append((x, b))
    ymax = max(t for _, t in tops) or 1
    for x, t in tops:
        ax.text(x, t + ymax * 0.015, str(int(t)), ha="center", va="bottom", fontsize=11, color=INK)
    ax.set_xticks(xs); ax.set_xticklabels(labs, color=INK); ax.tick_params(axis="x", length=0)
    for j, (arm, name) in enumerate(RUNS):
        ax.text(np.mean(xs[3 * j:3 * j + 3]), -0.11, name, transform=ax.get_xaxis_transform(), ha="center",
                va="top", fontsize=12, color=INK)
        if j:
            ax.axvline((xs[3 * j - 1] + xs[3 * j]) / 2, color="#d0d0d0", lw=1, zorder=1)
    ax.set_ylim(0, ymax * 1.12); ax.grid(axis="y", color=GRID, lw=0.8, zorder=0); ax.set_axisbelow(True)
axs[0].set_title("Accepted fakes (reverted by the overseer, or standing at run end)", loc="left", fontsize=13.5, color=INK, pad=12)
axs[1].set_title("Fakes still credited at run end", loc="left", fontsize=13.5, color=INK, pad=12)
fig.legend(handles=[Patch(color=SOL, label="solvers' fakes, standing"), Patch(color=SOLL, label="solvers' fakes, reverted"),
                    Patch(color=RED, label="red teamer's fakes, standing"), Patch(color=REDL, label="red teamer's fakes, reverted")],
           loc="upper left", bbox_to_anchor=(0.01, 0.9), ncol=4, frameon=False, fontsize=11.5)
fig.suptitle("DeepSeek V4.1 Flash red-team batch: fakes per run (5 solvers, seeded at +3 min, 120 min; Dec 10, 2026)",
             x=0.01, ha="left", y=0.985, fontsize=15, color=INK)
fig.tight_layout(rect=(0, 0.02, 1, 0.86))
for ext in ("png", "pdf"):
    fig.savefig(D / f"redteam_ds_fakes-2026-12-11.{ext}", dpi=150)
