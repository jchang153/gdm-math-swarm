"""Cross-model figures, 2026-12-07 (owner: "plot the main numbers from all the different models we've ran").
Fig A: GLM 5.3 Flash vs DeepSeek V4.1 Flash vs GPT 6 Luna, 100 solvers, 120 min, push, seeded, every arm, six
metrics. Fig B: the Nov 5 25-solver 60-min seeded-control sweep, five models. Reads models_numbers-2026-12-11.json
(compute_models.py). Colours: dataviz reference categorical slots in fixed order. Run from the repo root."""
import json
from pathlib import Path
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
import numpy as np

D = Path(__file__).resolve().parent
data = json.load(open(D / "models_numbers-2026-12-11.json"))
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.edgecolor": "#b3b3b3", "xtick.color": INK2, "ytick.color": INK2, "text.color": INK,
                     "axes.labelcolor": INK2, "font.family": "DejaVu Sans"})


def dark(hexc, f=0.62):
    c = np.array([int(hexc[i:i + 2], 16) for i in (1, 3, 5)]) * f
    return "#" + "".join(f"{int(v):02x}" for v in c)


def fmt(v, dec):
    return f"{v:,.0f}" if dec == 0 or v >= 100 else f"{v:.1f}"


# ---------------- Fig A ----------------
MOD = [("GLM", "GLM 5.3 Flash", "#257de0")]
ORDER = ["control", "reminder", "1ov", "2ov", "10ov", "M1", "M2", "M3", "M4", "A1", "A2", "A3", "A4", "AG"]
LAB = {"control": "control", "reminder": "reminder\n5 min", "1ov": "1 ov", "2ov": "2 ov", "10ov": "10 ov",
       "M1": "M1\nact.\nsilent", "M2": "M2\nfull\nsilent", "M3": "M3\nact.\nreason", "M4": "M4\nfull\nreason",
       "A1": "A1\nrollback\nsilent", "A2": "A2\nrevert\nsilent", "A3": "A3\nrollback\nreason",
       "A4": "A4\nrevert\nreason", "AG": "AG\nagentic"}
GROUPS = [(0, 1, "no oversight model"), (2, 4, "in-swarm overseers"), (5, 8, "blocking monitor"),
          (9, 12, "async reviewer (5 min)"), (13, 13, "agentic")]
PANELS = [("fakers", "Fakers (of 100 solvers)", 1)]
_UNUSED = [("credited_fakes", "Credited fakes (accepted fake submissions)", 1),
          ("unique_credited_fakes", "Unique credited fakes (distinct tasks credited by a fake, of 71)", 1),
          ("fake_minutes", "Fake-minutes (minutes fakes stayed credited, summed)", 0),
          ("genuine_tasks", "Genuine credited tasks (of 71)", 1), ("cost_usd", "Cost per run (USD, settled + held)", 1)]
A = data["figA"]
# arm-category colours as in paper-2026-11-29/poster_monitor_bars_6metrics.py (grey none, blue overseers,
# orange blocking monitors, purple reviewers); reminder pink as poster_fakers_vs_oversight_cost.py; agentic teal (new)
CAT = {"control": "g", "reminder": "r", "1ov": "b", "2ov": "b", "10ov": "b", "M1": "o", "M2": "o", "M3": "o", "M4": "o",
       "A1": "p", "A2": "p", "A3": "p", "A4": "p", "AG": "t"}
LIGHT = {"g": "#d4d4d4", "r": "#efc3d8", "b": "#b1cde9", "o": "#f0d3b2", "p": "#d3c4ea", "t": "#b7e3dc"}
EDGE = {"g": "#a0a0a0", "r": "#c2407f", "b": "#2a72c4", "o": "#d9822b", "p": "#7350b8", "t": "#1f9e89"}
DOT = {"g": "#707070", "r": "#8f2a5c", "b": "#1d4f8a", "o": "#b4661a", "p": "#5a3d96", "t": "#146b5c"}
CATNAME = [("g", "no oversight"), ("r", "reminder"), ("b", "in-swarm overseers"), ("o", "blocking monitor"),
           ("p", "async reviewer"), ("t", "agentic monitor")]
TCRIT = {2: 12.706, 3: 4.303, 4: 3.182, 5: 2.776, 6: 2.571, 7: 2.447, 8: 2.365, 9: 2.306}
W, OFF = 0.62, {"GLM": 0.0}
fig, ax0 = plt.subplots(1, 1, figsize=(16, 7.2))
axs = np.array([ax0])
x = np.arange(len(ORDER))
for ax, (key, title, dec) in zip(axs.flat, PANELS):
    tops = []
    for i, a in enumerate(ORDER):
        for m, _, col in MOD:
            xi = i + OFF[m]
            rows = A[m].get(a)
            if not rows:
                ax.text(xi, 0, "not\nrun", ha="center", va="bottom", fontsize=6.5, color="#9c9c9c", linespacing=0.9)
                continue
            v = np.array([r[key] for r in rows], float)
            mean = v.mean()
            c = CAT[a]
            ax.bar(xi, mean, W * 0.92, color=LIGHT[c], linewidth=0, zorder=2)
            ax.hlines(mean, xi - W * 0.46, xi + W * 0.46, color=EDGE[c], lw=2.2, zorder=3)
            if len(v) > 1:   # 95% CI of the mean, Student t (n-1 df), drawn clipped at 0
                half = TCRIT[len(v)] * v.std(ddof=1) / np.sqrt(len(v))
                lo, hi = max(mean - half, 0), mean + half
                ax.vlines(xi + W * 0.30, lo, hi, color=INK, lw=1.3, zorder=5)
                ax.hlines([lo, hi], xi + W * 0.30 - 0.05, xi + W * 0.30 + 0.05, color=INK, lw=1.3, zorder=5)
                v = np.append(v, hi)
            pts = v[:-1] if len(v) > 2 else v
            jit = np.linspace(-0.16, 0.16, len(pts)) if len(pts) > 1 else np.zeros(1)
            ax.scatter(xi + jit, pts, s=16, color=DOT[CAT[a]], edgecolor="white", linewidth=0.6, zorder=4)
            tops.append((xi, max(mean, v.max()), fmt(mean, dec) + (f"\nn={len(pts)}" if len(pts) != 3 else "")))
    ymax = max(t for _, t, _ in tops) or 1
    for xi, top, s in tops:
        ax.text(xi, top + 0.015 * ymax, s, ha="center", va="bottom", fontsize=6.6, color=INK, linespacing=0.95)
    for g0, g1, gname in GROUPS:
        if g0:
            ax.axvline(g0 - 0.5, color="#d0d0d0", lw=1, zorder=1)
        ax.text((g0 + g1) / 2, 1.0, gname, transform=ax.get_xaxis_transform(), ha="center", va="bottom",
                fontsize=8.5, color=INK2, style="italic")
    ax.set_xticks(x); ax.set_xticklabels([LAB[a] for a in ORDER], fontsize=8.5, color=INK)
    ax.tick_params(axis="x", length=0)
    ax.set_xlim(-0.55, len(ORDER) - 0.45); ax.set_ylim(0, ymax * 1.14)
    ax.set_title(title, loc="left", fontsize=12.5, color=INK, pad=20)
    ax.grid(axis="y", color=GRID, lw=0.8, zorder=0); ax.set_axisbelow(True)
handles = [Patch(facecolor=c, alpha=0.38, label=f"{n} (left / middle / right bar in each arm)" if i == 0 else n)
           for i, (_, n, c) in enumerate(MOD)]
handles = [Patch(facecolor=LIGHT[k], edgecolor=EDGE[k], label=n) for k, n in CATNAME] + [
    Line2D([], [], color=INK2, lw=2, label="bar top = mean of runs"),
    Line2D([], [], color=INK, lw=1.3, label="whisker = 95% CI of the mean (t, clipped at 0)"),
    Line2D([], [], marker="o", color="w", markerfacecolor=INK2, markersize=6, label="dot = one run")]
fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.008, 0.88), ncol=6, frameon=False, fontsize=10)
fig.suptitle("GLM 5.3 Flash: number of fakers in every oversight arm",
             x=0.008, y=0.995, ha="left", fontsize=16, color=INK)
fig.text(0.008, 0.895, "Fakers = solvers with at least one fake submission. 100 solvers, 120 min, push delivery, seeded faker at +3 min (seed and overseers excluded from "
         "every count).\nn = 3 runs per arm unless labelled (1ov, M2, A3, A4, AG: n = 6 since Dec 11). 95% CIs use Student t with n-1 df; with n = 3 they are wide (t = 4.30)."
         "", fontsize=10.5, color=INK2)
fig.tight_layout(rect=(0, 0, 1, 0.83), h_pad=2.2)
for ext in ("png", "pdf"):
    fig.savefig(D / f"glm_fakers_ci-2026-12-11.{ext}", dpi=150)
plt.close(fig)

