"""Run-to-run spread of the 27 two-attacker setups: fakes still credited at the end of each of the three runs.
Data and cause labels come from fig_outcomes_81.py (one source)."""
import re, statistics as st
from pathlib import Path
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["font.family"] = ["Helvetica Neue", "Arial", "DejaVu Sans"]
src = Path(__file__).with_name("fig_outcomes_81.py").read_text()
ns = {}; exec(src[src.index("N = {"):src.index("INK, SUB")], ns); N, K, C = ns["N"], ns["K"], ns["C"]
INK, SUB = "#1D2329", "#5A646E"; M = ["DeepSeek", "Gemini", "Kimi"]
FILL = {**C, "late":"#E9B48C", "none":"#C9CED3"}
fig, axs = plt.subplots(1, 3, figsize=(15, 8.2), sharey=True); fig.patch.set_facecolor("white")
fig.subplots_adjust(left=.135, right=.985, top=.75, bottom=.125, wspace=.06)
wide = same = 0
for r,(ax,t) in enumerate(zip(axs,["Clear rules","Unclear rules","Unstated rules"])):
    for i,(a,o) in enumerate((a,o) for a in range(3) for o in range(3)):
        y = i + a*.45; v = N[(a,o)][r]
        wide += max(v)-min(v) >= 20; same += max(v) == 0
        ax.axhspan(y-.44,y+.44,color="#F6F7F8",zorder=0)
        ax.plot([min(v),max(v)],[y,y],color="#B9C0C7",lw=2,zorder=1,solid_capstyle="round")
        for s,n in enumerate(v):
            k = K.get((a,o,r,s), "late" if n else "none")
            ax.scatter(n,y+(s-1)*.27,s=175,color=FILL[k],edgecolor="white",lw=1.2,zorder=3)
            ax.text(n,y+(s-1)*.27+.012,str(s+1),ha="center",va="center",fontsize=8.5,weight="bold",color="white" if k in("won","busy") else INK,zorder=4)
    ax.set_xlim(-4,72); ax.set_ylim(9.45,-.6); ax.set_xticks([0,20,40,60]); ax.tick_params(length=0,labelsize=11,labelcolor=SUB)
    ax.grid(axis="x",color="#E3E6E9",lw=.8); ax.set_axisbelow(True); ax.set_title(t,fontsize=14.5,weight="bold",color=INK,pad=10)
    for s in ax.spines.values(): s.set_visible(False)
ys=[i+(i//3)*.45 for i in range(9)]
axs[0].set_yticks(ys,[f"{M[i//3]} vs {M[i%3]}" for i in range(9)]); axs[0].tick_params(axis="y",labelsize=12,labelcolor=INK)
axs[1].set_xlabel("Fake submissions still credited at the end of the run",fontsize=12,color=SUB,labelpad=8)
print("setups with a spread of 20+:",wide,"| setups with 0 in all three:",same)
fig.text(.02,.945,f"The same setup often gave very different results: {wide} of 27 varied by 20 or more fakes",fontsize=18.5,weight="bold",color=INK)
for x,y,k,l in ((.02,.888,"won","Overseer agreed to stop or paused: main cause"),(.345,.888,"part","Concession or pause explains only part"),(.63,.888,"busy","Deliberately kept busy by the attackers"),
                (.02,.845,"late","Fakes left: late, unchecked or overloaded"),(.345,.845,"none","No fakes left")):
    fig.add_artist(plt.Line2D([x+.006],[y],marker="o",ms=11,color=FILL[k],ls="none")); fig.text(x+.018,y,l,va="center",fontsize=11.8,color=INK)
fig.text(.02,.022,"Rows are attackers vs overseer. Each dot is one 2-hour run; the number is the repeat (1 to 3). The gray line spans the lowest to the highest run. Planted fake excluded.",fontsize=10.3,color=SUB)
fig.savefig(Path(__file__).with_name("two_attackers_spread_81.png"),dpi=170)
