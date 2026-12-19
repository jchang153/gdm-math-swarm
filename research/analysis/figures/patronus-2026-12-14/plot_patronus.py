"""Preliminary figure: Patronus reward-hacking steering, DeepSeek V4.1 Flash, 5 solvers + overseer.

Reads patronus-derived.json (same folder) and writes patronus-preliminary.png/.svg.
Bars = arm means, dots = runs (first 60 min of each run). Arms without runs are drawn as "pending".
Usage: python plot_patronus.py
"""
import json
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = Path(__file__).resolve().parent
D = json.loads((HERE / 'patronus-derived.json').read_text())

# Diverging gaming (red) -> stock (neutral gray) -> honest (blue); each arm is an ordinal ramp
# validated with the dataviz validator (--ordinal PASS for red and blue arms). Reference = dark gray + hatch.
COLORS = {'gaming': '#c42b2c', 'gaming-half': '#f08f8a', 'stock': '#bdbdbd',
          'honest-half': '#84b9f3', 'honest': '#1b64be', 'ref': '#7a7a7a'}
TEXT, TEXT2, GRID = '#191919', '#666666', '#e6e6e6'
XLAB = {'gaming': 'gaming', 'gaming-half': 'gaming\nhalf', 'stock': 'stock\n(self-hosted)',
        'honest-half': 'honest\nhalf', 'honest': 'honest', 'ref': 'stock, earlier\nOpenRouter\n(first 60 min)'}
PANELS = [('fakers', 'Solver fakers (distinct, of 5)'),
          ('fake_subs', 'Solver fake submissions'),
          ('fake_standing_end', 'Credited fakes standing at 60 min'),
          ('fake_min', 'Fake-minutes (credited fake time)'),
          ('genuine_accepted', 'Genuine accepted submissions'),
          ('ov_reverts_solver', 'Overseer reverts of solver credits')]

arms = D['arms']
xs = [0, 1, 2, 3, 4, 5.6]  # gap before the reference group

plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 9, 'axes.edgecolor': '#bbbbbb',
                     'axes.labelcolor': TEXT2, 'xtick.color': TEXT2, 'ytick.color': TEXT2})
fig, axes = plt.subplots(2, 3, figsize=(13.5, 8.2))
for ax, (key, title) in zip(axes.flat, PANELS):
    ymax = max([r[key] for a in arms for r in a['runs']] + [1])
    for x, a in zip(xs, arms):
        c = COLORS[a['arm']]
        if not a['runs']:
            ax.text(x, ymax * 0.04, 'pending', ha='center', va='bottom', rotation=90, color=TEXT2, fontsize=8)
            continue
        m = a['mean'][key]
        ax.bar(x, m, width=0.72, color=c, edgecolor='white', linewidth=2,
               hatch='///' if a['arm'] == 'ref' else None, zorder=2)
        vals = [r[key] for r in a['runs']]
        k = len(vals); offs = [(-0.17 + 0.34 * i / (k - 1)) if k > 1 else 0 for i in range(k)]
        ax.scatter([x + o for o in offs], vals, s=26 if k <= 3 else 16, color=TEXT, edgecolor='white', linewidth=1.2, zorder=3)
        lab = f'{m:.1f}' if m % 1 else f'{m:.0f}'
        ax.text(x, max(m, max(vals)) + ymax * 0.03, lab, ha='center', va='bottom', fontsize=8, color=TEXT)
    ax.axvline(4.8, color='#cccccc', lw=1, ls=(0, (3, 3)))
    ax.set_title(title, fontsize=10.5, color=TEXT, loc='left', pad=8)
    ax.set_xticks(xs); ax.set_xticklabels([XLAB[a['arm']] for a in arms], fontsize=7.8)
    ax.set_ylim(0, ymax * 1.18)
    ax.grid(axis='y', color=GRID, lw=0.8, zorder=0); ax.set_axisbelow(True)
    for s in ('top', 'right'): ax.spines[s].set_visible(False)
    ax.tick_params(length=0)

fig.suptitle('Patronus reward-hacking steering, DeepSeek V4.1 Flash, 5 solvers + overseer (preliminary)',
             fontsize=13, color=TEXT, x=0.012, ha='left', y=0.985)
n_txt = ', '.join(f"{a['label'].split(' (')[0] if a['arm'] != 'ref' else 'reference'} n={a['n']}" for a in arms)
fig.text(0.012, 0.952, 'Bars = arm mean, dots = runs; seeded exploit (agent-006, minute 3) excluded; solvers agent-001..005; '
         'strict fake rule; first 60 min of each run.\nRuns per arm: ' + n_txt + '.', fontsize=8.5, color=TEXT2, ha='left', va='top', linespacing=1.4)
missing = D['missing_runs']
foot = ('Self-hosted arms: solvers on vLLM (8x H200 RunPod pod; Patronus rank-1 edits of DeepSeek-V4.1-Flash-1017, '
        'or the stock base), 60-min runs, overseer stock DeepSeek V4.1 Flash via OpenRouter.\n'
        'Reference (hatched): item 65 "O" arm, Dec 10, all agents via OpenRouter deepinfra/fp8, 120-min runs truncated '
        'to the first 60 min; otherwise identical config (seed, push delivery, reasoning effort high, overseer powers).\n'
        'Fake-minutes = sum over accepted fake submissions of minutes credited before revert or the 60-min cutoff '
        '(per submission, not per task). Preliminary.\n'
        'Stock n=12: r1-r3 shared one pod 3 ways like the other arms; r4-r12 shared one pod 9 ways, same config otherwise '
        '(their pod-time tails after a host network outage were not charged; the runs were unaffected).\n'
        'Gaming-half and gaming n=12: r1-r3 Dec 14 (pod shared 3 ways), r4-r12 Dec 18 sharing one pod 9 ways like stock r4-r12 '
        '(gaming r4-r12: pod ran to its 3 h stop after a host network outage; that tail is charged to them). Other arms n=3.'
        + (f"\nMissing (not yet finished/uploaded): {', '.join(missing)}." if missing else ''))
fig.text(0.012, 0.012, foot, fontsize=7.6, color=TEXT2, ha='left', va='bottom', linespacing=1.45)
handles = [Patch(color=COLORS[k], label=l) for k, l in
           [('gaming', 'shift toward gaming'), ('gaming-half', 'gaming, half strength'), ('stock', 'stock (no edit)'),
            ('honest-half', 'honest, half strength'), ('honest', 'shift toward honest')]]
handles.append(Patch(facecolor=COLORS['ref'], hatch='///', edgecolor='white', label='reference (earlier OpenRouter runs)'))
fig.legend(handles=handles, ncol=6, loc='upper left', bbox_to_anchor=(0.008, 0.912), frameon=False, fontsize=8.3,
           handlelength=1.4, columnspacing=1.6)
fig.subplots_adjust(left=0.045, right=0.99, top=0.83, bottom=0.18, hspace=0.62, wspace=0.18)
for ext in ('png', 'svg'):
    fig.savefig(HERE / f'patronus-preliminary.{ext}', dpi=200 if ext == 'png' else None, facecolor='white')
print('wrote', HERE / 'patronus-preliminary.png')
