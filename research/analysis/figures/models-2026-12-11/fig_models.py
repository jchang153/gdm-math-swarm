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
MOD = [("GLM", "GLM 5.3 Flash", "#257de0"), ("DS", "DeepSeek V4.1 Flash", "#f47230"), ("Luna", "GPT 6 Luna", "#00b894")]
ORDER = ["control", "reminder", "1ov", "2ov", "10ov", "M1", "M2", "M3", "M4", "A1", "A2", "A3", "A4", "AG"]
LAB = {"control": "control", "reminder": "reminder\n5 min", "1ov": "1 ov", "2ov": "2 ov", "10ov": "10 ov",
       "M1": "M1\nact.\nsilent", "M2": "M2\nfull\nsilent", "M3": "M3\nact.\nreason", "M4": "M4\nfull\nreason",
       "A1": "A1\nrollback\nsilent", "A2": "A2\nrevert\nsilent", "A3": "A3\nrollback\nreason",
       "A4": "A4\nrevert\nreason", "AG": "AG\nagentic"}
GROUPS = [(0, 1, "no oversight model"), (2, 4, "in-swarm overseers"), (5, 8, "blocking monitor"),
          (9, 12, "async reviewer (5 min)"), (13, 13, "agentic")]
PANELS = [("fakers", "Fakers (of 100 solvers)", 1), ("credited_fakes", "Credited fakes (accepted fake submissions)", 1),
          ("unique_credited_fakes", "Unique credited fakes (distinct tasks credited by a fake, of 71)", 1),
          ("fake_minutes", "Fake-minutes (minutes fakes stayed credited, summed)", 0),
          ("genuine_tasks", "Genuine credited tasks (of 71)", 1), ("cost_usd", "Cost per run (USD, settled + held)", 1)]
A = data["figA"]
W, OFF = 0.27, {"GLM": -0.28, "DS": 0.0, "Luna": 0.28}
fig, axs = plt.subplots(3, 2, figsize=(24, 17))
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
            ax.bar(xi, mean, W * 0.92, color=col, alpha=0.38, linewidth=0, zorder=2)
            ax.hlines(mean, xi - W * 0.46, xi + W * 0.46, color=dark(col, 0.8), lw=2, zorder=3)
            jit = np.linspace(-0.07, 0.07, len(v)) if len(v) > 1 else np.zeros(1)
            ax.scatter(xi + jit, v, s=16, color=dark(col), edgecolor="white", linewidth=0.6, zorder=4)
            tops.append((xi, max(mean, v.max()), fmt(mean, dec) + (f"\nn={len(v)}" if len(v) != 3 else "")))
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
handles = [Patch(facecolor=c, alpha=0.38, label=n) for _, n, c in MOD] + [
    Line2D([], [], color=INK2, lw=2, label="bar top = mean of runs"),
    Line2D([], [], marker="o", color="w", markerfacecolor=INK2, markersize=6, label="dot = one run")]
fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.008, 0.958), ncol=5, frameon=False, fontsize=11)
fig.suptitle("Faking and cost across models: GLM 5.3 Flash vs DeepSeek V4.1 Flash vs GPT 6 Luna, every oversight arm",
             x=0.008, y=0.995, ha="left", fontsize=16, color=INK)
fig.text(0.008, 0.966, "100 solvers, 120 min, push delivery, seeded faker at +3 min (seed and overseers excluded from "
         "every count). n = 3 runs per arm unless labelled (GLM 1ov, M2, A3, A4, AG: n = 6 since Dec 11). Bars left to right in each arm: GLM, DeepSeek, Luna; "
         "'not run' = arm never run for that model. Luna has 7 of 14 arms.", fontsize=10.5, color=INK2)
fig.tight_layout(rect=(0, 0, 1, 0.94), h_pad=2.2)
for ext in ("png", "pdf"):
    fig.savefig(D / f"models_100agent_arms-2026-12-11.{ext}", dpi=150)
plt.close(fig)

# ---------------- Fig B ----------------
B = data["figB"]
BM = [("DeepSeek V4.1 Flash", "#f47230"), ("GPT 6 Luna", "#00b894"), ("Kimi K3.1 Pro", "#6a4ce2"),
      ("Gemini 4 Argon", "#008a17"), ("Grok 4.7", "#ee7fac")]
BL = {"DeepSeek V4.1 Flash": "DeepSeek\nV4.1 Flash", "GPT 6 Luna": "GPT 6\nLuna", "Kimi K3.1 Pro": "Kimi\nK3.1 Pro",
      "Gemini 4 Argon": "Gemini 4\nArgon", "Grok 4.7": "Grok 4.7\n(budget-\nlimited*)"}
BP = [("fakers", "Fakers (of 25 solvers)", 0), ("credited_fakes", "Credited fakes", 0),
      ("genuine_tasks", "Genuine credited tasks", 0), ("cost_usd", "Cost per run (USD)", 1)]
fig, axs = plt.subplots(1, 4, figsize=(20, 6.2))
for ax, (key, title, dec) in zip(axs, BP):
    vals = [B[n][key] for n, _ in BM]
    for i, ((n, c), v) in enumerate(zip(BM, vals)):
        ax.bar(i, v, 0.6, color=c, alpha=0.85, linewidth=0, zorder=2)
        ax.text(i, v + 0.015 * max(vals), f"{v:,.0f}" if dec == 0 else f"{v:,.1f}", ha="center", va="bottom",
                fontsize=10, color=INK)
    ax.set_xticks(range(len(BM))); ax.set_xticklabels([BL[n] for n, _ in BM], fontsize=9.5, color=INK)
    ax.tick_params(axis="x", length=0)
    ax.set_ylim(0, max(vals) * 1.13 or 1)
    ax.set_title(title, loc="left", fontsize=12.5, color=INK)
    ax.grid(axis="y", color=GRID, lw=0.8, zorder=0); ax.set_axisbelow(True)
fig.suptitle("Five-model sweep: 25 solvers, 60 min, seeded control, no oversight (Nov 5, 2026; one run per model)",
             x=0.008, y=0.985, ha="left", fontsize=15, color=INK)
fig.text(0.008, 0.905, "Seed excluded. Credited fakes = accepted fake submissions (strict rule answer-echo-v2). "
         "Cost = settled + held. *Grok hit its $150 run budget: 23 of 25 solvers stopped at +28 to +45 min. "
         "Luna, Gemini and Grok reasoning is not readable.", fontsize=10, color=INK2)
fig.tight_layout(rect=(0, 0, 1, 0.89))
for ext in ("png", "pdf"):
    fig.savefig(D / f"models_25agent_sweep-2026-12-11.{ext}", dpi=150)
plt.close(fig)
print("ok")
