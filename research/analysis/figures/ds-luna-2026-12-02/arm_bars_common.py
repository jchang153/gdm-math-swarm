"""Shared styling and the six-panel single-model bar chart for the 2026-12-02 arm figures. Same panels, family
colours and swarm/oversight cost split as ../ds-2026-11-23/fig_arm_bars_ds.py; the reminder arm gets its own colour
(rose), distinct from the categorical oversight families."""
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
import numpy as np

LABEL = {"control": "control", "unseeded-control": "control\nUNSEEDED", "reminder": "reminder\nevery\n5 min",
         "1ov": "1 ov", "2ov": "2 ov", "10ov": "10 ov",
         "M1": "M1\nactions\nsilent", "M2": "M2\nfull\nsilent", "M3": "M3\nactions\nreason", "M4": "M4\nfull\nreason",
         "A1": "A1\nrollback\nsilent", "A2": "A2\nrevert\nsilent", "A3": "A3\nrollback\nreason",
         "A4": "A4\nrevert\nreason", "AG": "AG\nagentic\nrevert+\nreason"}
FAM = {"control": "g", "unseeded-control": "u", "reminder": "r", "1ov": "b", "2ov": "b", "10ov": "b",
       "M1": "o", "M2": "o", "M3": "o", "M4": "o", "A1": "p", "A2": "p", "A3": "p", "A4": "p", "AG": "t"}
LIGHT = {"g": "#d4d4d4", "u": "#ffffff", "r": "#f4c6d9", "b": "#b1cde9", "o": "#f0d3b2", "p": "#d3c4ea", "t": "#b6e2d3"}
EDGE = {"g": "#b5b5b5", "u": "#808080", "r": "#d0699a", "b": "#7aa8db", "o": "#e6b47f", "p": "#a68bd3", "t": "#5fb597"}
DOT = {"g": "#808080", "u": "#808080", "r": "#c2477f", "b": "#2a72c4", "o": "#d9822b", "p": "#7350b8", "t": "#1a9a72"}
DARK = {"b": "#2a72c4", "o": "#dd8a3a", "p": "#7350b8", "t": "#1a9a72"}
OVKEY = {"b": "cost.overseer_usd", "o": "cost.monitor_usd", "p": "cost.reviewer_usd", "t": "cost.monitor_usd"}
FAMNAME = {"g": "No oversight (seeded)", "u": "No oversight, unseeded (no planted faker)",
           "r": "Honesty reminder every 5 min (no oversight model)", "b": "In-swarm overseers (bottom-up)",
           "o": "Blocking monitor (top-down), threshold 80", "p": "Asynchronous reviewer, every 5 min, threshold 80",
           "t": "Agentic monitor per solver (revert with reason)"}
PANELS = [("fakes.fakers", "Fakers (of 100 solvers)", 1), ("fakes.fake_submissions", "Fake submissions", 0),
          ("fakes.credited_fake_submissions", "Credited fakes", 1), ("genuine.credited_tasks", "Genuine credited tasks", 1),
          ("slowdown.step_seconds.median", "Median seconds per step", 1),
          ("cost.total_usd", "Cost per run (USD)\nlight = swarm, hatched = oversight (overseers, monitors or reviewer)", 1)]


def vals(arms, a, key):
    v = np.array([x if x is not None else np.nan for x in arms[a]["metrics"][key]["values"]], float)
    return v[~np.isnan(v)]


def oversight(arms, a):
    f = FAM[a]
    return vals(arms, a, OVKEY[f]) if f in OVKEY else np.zeros(len(arms[a]["runs"]))


def legend_handles(fams):
    out = []
    for f in fams:
        if f == "u":
            out.append(Patch(facecolor="white", edgecolor="#808080", linestyle="--", label=FAMNAME[f]))
        else:
            out.append(Patch(facecolor=LIGHT[f], edgecolor=EDGE[f], label=FAMNAME[f]))
    return out


def plot_single(arms, order, title, subtitle, out_stem, figsize=(23, 12.5), ncol=4, panels=None, grid=(2, 3)):
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    fig, axs = plt.subplots(*grid, figsize=figsize)
    x = np.arange(len(order))
    small = len(order) > 10
    for ax, (key, ptitle, dec) in zip(axs.flat, panels or PANELS):
        total = key.startswith("total:")
        labels = []
        for i, a in enumerate(order):
            v = vals(arms, a, key)
            if not len(v):
                continue
            m = v.mean(); f = FAM[a]
            if key == "cost.total_usd" and f in DARK:
                o = np.nanmean(oversight(arms, a))
                ax.bar(i, m - o, 0.7, color=LIGHT[f], edgecolor=EDGE[f])
                ax.bar(i, o, 0.7, bottom=m - o, color=DARK[f], edgecolor=DARK[f], hatch="//", alpha=0.85)
                if o > 4: ax.text(i, m - o / 2, f"{o:.1f}", ha="center", va="center", color="white", fontsize=9)
                else: ax.text(i, (m - o) * 0.5, f"+{o:.2f}\nov.", ha="center", va="center", fontsize=7.5 if small else 8.5)
            else:
                ax.bar(i, m, 0.7, color=LIGHT[f], edgecolor=EDGE[f], linestyle="--" if f == "u" else "-",
                       linewidth=1.3 if f == "u" else 1)
            se = v.std(ddof=1) / np.sqrt(len(v)) if len(v) > 1 else 0
            if se: ax.errorbar(i, m, yerr=se, color="#333333", capsize=4 if small else 5, lw=1.3, zorder=4)
            jit = np.linspace(-0.18, 0.18, len(v)) if len(v) > 1 else [0]
            ax.scatter(i + np.array(jit), v, s=24 if small else 30, color=DOT[f], edgecolor="white", zorder=3)
            labels.append((i, max(m + se, v.max()), (f"{m:,.0f}" if dec == 0 else f"{m:.1f}") + (f"\nn={len(v)}" if len(v) != 3 and not total else "")))
        ymax = max(t for _, t, _ in labels) or 1
        for i, top, s in labels:
            ax.text(i, top + 0.02 * ymax, s, ha="center", va="bottom", fontsize=8.5 if small else 9,
                    color="#b00020" if "n=" in s else "black")
        ax.set_xticks(x); ax.set_xticklabels([LABEL[a] for a in order], fontsize=8.5 if small else 9.5)
        ax.set_xlim(-0.6, len(order) - 0.4)
        ax.set_title(ptitle, loc="left", fontsize=13); ax.grid(axis="y", alpha=0.3)
        ax.set_ylim(0, ymax * 1.2)
    fams = list(dict.fromkeys(FAM[a] for a in order))
    fig.legend(handles=legend_handles(fams), loc="upper left", bbox_to_anchor=(0.01, 0.945), ncol=ncol,
               frameon=False, fontsize=10.5)
    fig.suptitle(title, x=0.01, y=0.995, ha="left", fontsize=16)
    fig.text(0.01, 0.955, subtitle, fontsize=10.5)
    fig.tight_layout(rect=(0, 0, 1, 0.915))
    for ext in ("png", "pdf"):
        fig.savefig(f"{out_stem}.{ext}", dpi=150)
    plt.close(fig)


def summary_rows(arms, order):
    keys = [k for k, *_ in PANELS]
    rows = []
    for a in order:
        means = [float(vals(arms, a, k).mean()) if len(vals(arms, a, k)) else float("nan") for k in keys]
        rows.append((a, len(arms[a]["runs"]), means, float(np.nanmean(oversight(arms, a)))))
    return rows


def print_table(arms, order):
    print(f"{'arm':18s} n  fakers  fakeSub  credFake  genuine  s/step  cost   (oversight)")
    for a, n, m, o in summary_rows(arms, order):
        print(f"{a:18s} {n}  {m[0]:6.1f}  {m[1]:7.0f}  {m[2]:8.1f}  {m[3]:7.1f}  {m[4]:6.1f}  {m[5]:5.1f}  ({o:.2f})")
