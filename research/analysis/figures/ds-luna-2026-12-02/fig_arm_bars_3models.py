"""GLM 5.3 Flash vs DeepSeek V4.1 Flash vs GPT 6 Luna, three bars per shared arm (control, 10 ov, M1, M3, A2, A4,
AG), six metrics, mean ± SEM. 100 solvers, 120 min, push, seeded.
GLM, as ../ds-2026-11-23/fig_arm_bars_glm_vs_ds.py: monitor_arms-2026-11-16.json (control, 10ov n=6, M1, data key
"M2" = actions-reason M3 n=6), ../meeting-2026-11-18/overseer_share.json for the 10ov overseer cost,
monitor_arms-glm-ag-2026-11-24.json for AG; A2/A4 from results.json outcome_metrics of the local
runs/glmflash100-seeded-reviewer-revert-{silent,reason}-120m-push-r* (Nov 19).
DeepSeek and Luna: rebuilt with compute_arms_1202.py (monitor_arms-ds-2026-12-02.json, monitor_arms-luna-2026-12-02.json),
so re-running picks up Luna runs copied in later. Run from the repo root."""
import glob
import json
import sys
from pathlib import Path
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
import numpy as np
D = Path(__file__).resolve().parent
sys.path.insert(0, str(D))
import compute_arms_1202 as C  # noqa: E402
import arm_bars_common as P  # noqa: E402
ROOT = C.ROOT
OLD = ROOT / "research/analysis/figures/meeting-2026-11-18"
g = json.load(open(ROOT / "research/analysis/monitor_arms-2026-11-16.json"))["arms"]
ov = json.load(open(OLD / "overseer_share.json"))
g["M3"] = g["M2"]  # old data key "M2" is actions-reason (now M3)
g["AG"] = json.load(open(ROOT / "research/analysis/monitor_arms-glm-ag-2026-11-24.json"))["arms"]["AG"]
def dig(d, key):
    for p in key.split("."): d = d.get(p) if isinstance(d, dict) else None
    return d
KEYS = [k for k, *_ in P.PANELS] + ["cost.reviewer_usd"]
for a, tag in {"A2": "revert-silent", "A4": "revert-reason"}.items():
    runs = sorted(p for p in glob.glob(str(ROOT / f"runs/glmflash100-seeded-reviewer-{tag}-120m-push-r*")) if "ABORTED" not in p)
    assert len(runs) == 3, runs
    om = [json.load(open(p + "/results.json"))["outcome_metrics"] for p in runs]
    g[a] = {"runs": [Path(p).name for p in runs], "metrics": {k: {"values": [dig(o, k) for o in om]} for k in KEYS}}
ds = C.build_ds()["arms"]
lu_data = C.build_luna(); lu = lu_data["arms"]
ORDER = ["control", "10ov", "M1", "M3", "A2", "A4", "AG"]
LABEL = {"control": "control", "10ov": "10 ov", "M1": "M1 actions\nsilent", "M3": "M3 actions\nreason",
         "A2": "A2 revert\nsilent", "A4": "A4 revert\nreason", "AG": "AG agentic\nrevert+reason"}
FAM, LIGHT, EDGE, DOT, DARK = P.FAM, P.LIGHT, P.EDGE, P.DOT, P.DARK
vals = P.vals
def oversight(model, src, a):
    f = FAM[a]
    if f == "g": return np.zeros(1)
    if model == "GLM" and f == "b":
        return np.array([next(v["overseer_usd"] for k, v in ov.items() if r in k) for r in g[a]["runs"]])
    return vals(src, a, P.OVKEY[f])
MODELS = [("GLM", g, -0.28), ("DS", ds, 0.0), ("Luna", lu, 0.28)]
W = 0.26
def face(model, f):
    return {"GLM": "white", "DS": LIGHT[f], "Luna": EDGE[f]}[model]
plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
fig, axs = plt.subplots(2, 3, figsize=(26, 13))
x = np.arange(len(ORDER))
for ax, (key, title, dec) in zip(axs.flat, P.PANELS):
    labels = []
    for i, a in enumerate(ORDER):
        f = FAM[a]
        for model, src, dx in MODELS:
            xi = i + dx
            ax.text(xi, -0.012, model, transform=ax.get_xaxis_transform(), ha="center", va="top", fontsize=8, color="#555555")
            if a not in src or not len(vals(src, a, key)):
                continue
            v = vals(src, a, key); m = v.mean()
            if key == "cost.total_usd" and f in DARK:
                o = oversight(model, src, a).mean()
                ax.bar(xi, m - o, W, color=face(model, f), edgecolor=EDGE[f], linewidth=1.2)
                ax.bar(xi, o, W, bottom=m - o, color=DARK[f], edgecolor=DARK[f], hatch="//", alpha=0.85)
                if o > 4: ax.text(xi, m - o / 2, f"{o:.1f}", ha="center", va="center", color="white", fontsize=8)
                else: ax.text(xi, (m - o) * 0.5, f"+{o:.1f}", ha="center", va="center", fontsize=7.5,
                              color="white" if model == "Luna" else "black")
            else:
                ax.bar(xi, m, W, color=face(model, f), edgecolor=EDGE[f], linewidth=1.2)
            se = v.std(ddof=1) / np.sqrt(len(v)) if len(v) > 1 else 0
            if se: ax.errorbar(xi, m, yerr=se, color="#333333", capsize=3, lw=1.1, zorder=4)
            jit = np.linspace(-0.07, 0.07, len(v)) if len(v) > 1 else [0]
            ax.scatter(xi + np.array(jit), v, s=16, color="#333333" if model == "Luna" else DOT[f], edgecolor="white", zorder=3)
            labels.append((xi, max(m + se, v.max()), (f"{m:,.0f}" if dec == 0 else f"{m:.1f}") + (f"\nn={len(v)}" if len(v) != 3 else "")))
    ymax = max(t for _, t, _ in labels) or 1
    for xi, top, s in labels:
        ax.text(xi, top + 0.02 * ymax, s, ha="center", va="bottom", fontsize=7.5, color="#b00020" if "n=" in s else "black")
    ax.set_xticks(x); ax.set_xticklabels(LABEL[a] for a in ORDER); ax.tick_params(axis="x", length=0, pad=14, labelsize=9.5)
    ax.set_xlim(-0.55, len(ORDER) - 0.45)
    ax.set_title(title, loc="left", fontsize=13); ax.grid(axis="y", alpha=0.3)
    ax.set_ylim(0, ymax * 1.2)
fig.legend(handles=[Patch(facecolor="white", edgecolor="#555555", label="GLM 5.3 Flash (outlined, left)"),
                    Patch(facecolor="#d4d4d4", edgecolor="#555555", label="DeepSeek V4.1 Flash (light fill, middle)"),
                    Patch(facecolor="#808080", edgecolor="#555555", label="GPT 6 Luna (dark fill, right)"),
                    Patch(color=LIGHT["g"], label="No oversight"), Patch(color=LIGHT["b"], label="In-swarm overseers"),
                    Patch(color=LIGHT["o"], label="Blocking monitor, threshold 80"),
                    Patch(color=LIGHT["p"], label="Asynchronous reviewer, every 5 min, threshold 80"),
                    Patch(color=LIGHT["t"], label="Agentic monitor per solver")],
           loc="upper left", bbox_to_anchor=(0.01, 0.945), ncol=8, frameon=False, fontsize=9.5)
fig.suptitle("GLM 5.3 Flash vs. DeepSeek V4.1 Flash vs. GPT 6 Luna, shared oversight arms", x=0.01, y=0.995, ha="left", fontsize=16)
nl = sum(len(lu[a]["runs"]) for a in lu)
fig.text(0.01, 0.955, "Bar = arm mean; error bar = ±1 SEM; dots = runs (n = 3 unless marked in red). 100 solvers, 120 min, push, seeded. "
         "GLM: control Nov 4; 10 ov r1–r6 Nov 4/16; M1 Nov 11; M3 r1–r6 Nov 11/16; A2/A4 Nov 19; AG Nov 24. "
         f"DeepSeek: Nov 24 (control, 10 ov, M1, M3, AG), Dec 1 (A2, A4). Luna: Dec 2 ({nl} of 21 runs local).\n"
         "Cost = settled + held; held parts are large for Luna (\\$1-12 per run, AG \\$32-37, all counted as swarm) "
         "and DeepSeek/GLM AG (\\$8-18).", fontsize=10)
fig.tight_layout(rect=(0, 0, 1, 0.915))
for ext in ("png", "pdf"):
    fig.savefig(D / f"arm_bars_6metrics_3models-2026-12-02.{ext}", dpi=150)
for a in ORDER:
    for model, src, _ in MODELS:
        if a in src:
            print(a, model, len(src[a]["runs"]), [round(float(vals(src, a, k).mean()), 2) for k, *_ in P.PANELS], round(float(oversight(model, src, a).mean()), 3))
