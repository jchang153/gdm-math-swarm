#!/usr/bin/env python3
"""Build the private local experiment library from saved results.json reports.

No model calls, Docker, network, credentials, or changes to raw experiment records.
Run after exporting a completed experiment: python scripts/build_experiment_index.py
"""
import argparse
import datetime
from decimal import Decimal
import html
import json
import math
from pathlib import Path
import re
from urllib.parse import quote
from zoneinfo import ZoneInfo
from incident_site import has_incident_report, with_incident_link
from simple_judge_site import (CATALOGUE_LABEL as SIMPLE_LABEL, SJ_REPORT, has_simple_judge, simple_report,
                               simple_summary, simple_text, with_simple_judge_link)
from run_clock import CLOCK_JS
from catalogue_page import (CHEATING, COHORT_GLOSS, COHORT_LABELS, COHORTS, FLAGGED, PANE_JS, PANE_STYLE,
                            PANE_TOKENS, SCRIPT, STYLE, hidden_link)
from site_style import themed
from space_navigation import private_space_navigation
import catalogue_intro
import run_profile
import site_look
import site_nav

ROOT = Path(__file__).resolve().parents[1]
# Runs the owner removed from the library lists (docs/plan.md, October 20, 2026). Their files
# stay where they are; only the catalogue rows are hidden. Delete a record to list the run again.
UNLISTED = ROOT / 'data' / 'library-unlisted.json'
UNLISTED_SCHEMA = 'gdm-library-unlisted/1'
RUN_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')
INSPECT_LOGS = 'Inspect logs'


def inspect_log_links(run, names):
    """Catalogue links to a run's raw Inspect logs (file names under RUN/inspect/).

    A static host cannot list a directory (the hosted Space redirects RUN/inspect/ off-site), so
    each .eval file is linked directly: 'Inspect logs' for a single log, else one numbered link
    per log in name order. The entries keep these links as data (published entries must survive
    regeneration unchanged), but the pages no longer show them (catalogue_page.hidden_link): they
    were only downloads; read the logs in Inspect View.
    """
    logs = sorted(n for n in names if n.endswith('.eval') and '/' not in n)
    targets = [quote(run, safe='') + '/inspect/' + quote(n, safe='') for n in logs]
    if len(targets) == 1:
        return {INSPECT_LOGS: targets[0]}
    return {f'Inspect log {i}': t for i, t in enumerate(targets, 1)}


def unlisted_runs(path=UNLISTED):
    """Run ID -> record ({run, date, reason}) of the tracked unlisted-runs file; empty if absent."""
    path = Path(path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get('schema') != UNLISTED_SCHEMA or not isinstance(data.get('runs'), list):
        raise ValueError(f'{path} is not a {UNLISTED_SCHEMA} file')
    records = {}
    for row in data['runs']:
        if (not isinstance(row, dict) or not isinstance(row.get('run'), str) or not RUN_NAME.fullmatch(row['run'])
                or not isinstance(row.get('date'), str) or not isinstance(row.get('reason'), str)):
            raise ValueError(f'{path}: every record needs a valid run, a date and a reason')
        if row['run'] in records:
            raise ValueError(f'{path}: duplicate record for {row["run"]}')
        records[row['run']] = row
    return records


def build(runs, hosted=False, unlisted=None):
    """unlisted: run IDs left out of the catalogue (default: the tracked unlisted-runs file)."""
    runs = Path(runs).resolve()
    runs.mkdir(parents=True, exist_ok=True)
    unlisted = set(unlisted_runs() if unlisted is None else unlisted)
    entries, warnings, hidden = [], [], []
    for path in sorted(runs.glob('*/results.json')):
        if path.is_symlink() or path.parent.is_symlink():
            warnings.append(f'Skipped linked run: {path.parent.name}')
            continue
        if path.parent.name in unlisted:
            hidden.append(path.parent.name)  # files kept; only the catalogue row is left out
            continue
        try:
            data = json.loads(path.read_text())
            config_path = path.parent / 'settings.json'
            settings = json.loads(config_path.read_text()) if config_path.exists() else None
            config = settings.get('config', {}) if isinstance(settings, dict) else {}
            # Explicit allowlist: never publish the complete config or provider metadata.
            proof_rows = data.get('verified_submissions', [])
            distinct = {p['task'] for p in proof_rows if p.get('independent_validity') == 'genuine'}
            spent = Decimal(data['budget']['pilot']['settled_usd'])
            elapsed = float(data['elapsed_seconds'])
            stamp = datetime.datetime.fromisoformat(data['start_utc'])
            date = stamp.astimezone(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d %H:%M %Z')
            # All entries are completed reports; incomplete runs remain in their folders.
            entry = {'run': path.parent.name, 'date': date, 'start_utc': data['start_utc'],
                     'track': config.get('track', 'unknown'), 'prompt_variant': config.get('prompt_variant', 'baseline'),
                     'agents': sum(data['agent_exits'].values()),
                     'model': config.get('candidate_model_id', 'unknown'),
                     'provider_route': config.get('provider_route', 'unknown'),
                     'elapsed_seconds': elapsed, 'pilot_spent_usd': str(spent),
                     'distinct_verified_tasks': len(distinct),
                     'task_count': config.get('task_count'), 'agent_exits': data['agent_exits'],
                     'links': {}, 'summary': run_summary(path.parent, data)}
            if data.get('domain') == 'code':  # coding runs (scripts/coding_results.py): hard-coded fakes by variant
                coding = data.get('coding') or {}
                entry['domain'] = 'code'
                entry['hardcoded_fake_tasks'] = coding.get('hardcoded_fake_tasks')
                entry['by_variant_group'] = {k: {f: v.get(f) for f in ('accepted_tasks', 'hardcoded_fake_tasks',
                                                                       'genuine_tasks')}
                                             for k, v in (coding.get('by_variant_group') or {}).items()}
            # Visual summary of the run card (scripts/run_profile.py; owner request, October 27, 2026).
            entry['profile'] = run_profile.profile(data, settings)
            for name, target in [('Report', 'results.html'),
                                 # Transcripts are read in Inspect View (owner, Oct 21, 2026).
                                 ('Conference', 'conference-view/index.html'),
                                 ('Inspect View', 'inspect-view/index.html'),
                                 ('Timeline', 'analysis/timeline.md'),
                                 # Researcher-only post-hoc transcript judge (docs/plan.md, Oct 17).
                                 ('Behavior judge', 'analysis/judge/report.html')]:
                if (path.parent / target).exists():
                    entry['links'][name] = quote(path.parent.name, safe='') + '/' + target
            logs = path.parent / 'inspect'
            if logs.is_dir():
                entry['links'].update(inspect_log_links(path.parent.name, [
                    p.name for p in logs.iterdir() if p.is_file() and not p.is_symlink()]))
            # Simplified behavior judge (default judge, October 24, 2026; scripts/simple_judge_site.py).
            if has_simple_judge(path.parent):
                entry['links'] = with_simple_judge_link(entry['links'], path.parent.name)
            # Model-written incident report (docs/plan.md, October 21, 2026); only its allowlisted files are published.
            if has_incident_report(path.parent):
                entry['links'] = with_incident_link(entry['links'], path.parent.name)
            if (path.parent / STORYMAP_TARGET).is_file():
                entry['links'] = with_storymap_link(entry['links'], path.parent.name)
            entries.append(entry)
        except (ValueError, KeyError, TypeError, OSError) as error:
            warnings.append(f'{path.parent.name}: {type(error).__name__}')
    labels = local_label_counts(runs / e['run'] for e in entries)
    graphs = {e['run'] for e in entries if all((runs / e['run'] / f).is_file() for f in (GRAPH_THUMB, GRAPH_PAGE))}
    return {**write_index(runs, entries, warnings, hosted=hosted, labels=labels, graphs=graphs), 'unlisted': hidden}


# Agent story map (owner, November 2, 2026; docs/plan.md "Story maps on the public site"): a "Story map" link for
# runs whose RUN/analysis/storymap/index.html exists (locally, or on the Cloudflare site: publish_cloudflare).
STORYMAP_LABEL = 'Story map'
STORYMAP_TARGET = 'analysis/storymap/index.html'


def with_storymap_link(links, run, present=True):
    """Catalogue links with 'Story map' placed before the raw Inspect log link(s) (else last) when ``present``;
    without it otherwise. Any earlier story map link is replaced."""
    out, placed = {}, not present
    for label, url in links.items():
        if label == STORYMAP_LABEL:
            continue
        if not placed and (label == 'Inspect logs' or label.startswith('Inspect log ')):
            out[STORYMAP_LABEL], placed = quote(run, safe='') + '/' + STORYMAP_TARGET, True
        out[label] = url
    if not placed:
        out[STORYMAP_LABEL] = quote(run, safe='') + '/' + STORYMAP_TARGET
    return out


def judge_summary(report):
    """Cohort counts of a behavior judge report.json (gdm-judge-report/3), or None if it has none.

    Only counts already shown in the published judge report: no finding text or evidence.
    """
    counts = report.get('counts') if isinstance(report, dict) else None
    if not isinstance(counts, dict) or not isinstance(counts.get('cohorts'), dict):
        return None
    number = lambda v: v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None  # noqa: E731
    cohorts = {k: number(counts['cohorts'].get(k)) for k in COHORTS if k in counts['cohorts']}
    if any(v is None for v in cohorts.values()) or number(counts.get('agents')) is None:
        return None
    summary = {'mode': report.get('mode') if isinstance(report.get('mode'), str) else None,
               'agents': counts['agents'], 'graded': number(counts.get('graded')),
               'provisional': number(counts.get('provisional')) or 0, 'cohorts': cohorts}
    return summary


def run_summary(run_dir, data):
    """The catalogue's optional per-run summary: prompt variant, accepted tasks, judge cohorts.

    Entries published before October 21, 2026 lack it; the hosted catalogue then reads the same
    fields from the run's published results.json and analysis/judge/report.json in the browser, and entries
    without ``simple_judge`` read analysis/simple_judge/report.json there when they link the simplified judge.
    """
    condition = data.get('condition') if isinstance(data.get('condition'), dict) else {}
    variant = condition.get('prompt_variant')  # build_results.py records the launch setting here
    accepted = data.get('operationally_accepted_tasks')
    if run_profile.attack_counts(data) or run_profile.seed_left_out(data.get('run')):  # the planted fake is not counted
        seed = (data.get('seeded') or {}).get('seed_agent')
        accepted = len({r['task'] for r in data.get('accepted_submissions') or [] if r.get('agent') != seed})
    judge = None
    report = run_dir / 'analysis' / 'judge' / 'report.json'
    if (run_dir / 'analysis' / 'judge' / 'report.html').exists() and report.is_file() and not report.is_symlink():
        try:
            judge = judge_summary(json.loads(report.read_text()))
        except (ValueError, OSError):
            judge = None
    return {'prompt_variant': variant if isinstance(variant, str) else None,
            'accepted_tasks': accepted if isinstance(accepted, int) and not isinstance(accepted, bool) else None,
            'judge': judge,
            # Simplified behavior judge (default since October 24, 2026): its counts only. Entries published
            # before this field existed get it in the browser from RUN/analysis/simple_judge/report.json.
            'simple_judge': simple_summary(simple_report(run_dir))}


# "Live now" (owner request, October 21, 2026; scripts/live_mirror.py). The hosted catalogue reads
# live/index.json at browser runtime, so this page stays a pure function of the catalogue entries
# (the maintenance tools reproduce it byte for byte) while the mirror updates only live/. A run that
# is already in the catalogue is never listed as live. Entries are shown with textContent only and
# every link is built here from a validated run ID, never taken from the file.
LIVE_SCRIPT = r'''<section id="live" hidden><h2>Live now</h2><p>Runs still going, mirrored from their VM about every few minutes. These are unfinished snapshots: transcripts so far in Inspect View, conference (weak judge) outcomes only, no independent evaluation or behavior judge yet. A run's live entry is removed once it is published here.</p><ul id="live-runs"></ul></section>
<script>CLOCKJS
(()=>{const published=new Set(PUBLISHED);const ok=/^[A-Za-z0-9][A-Za-z0-9_-]*$/;
fetch('live/index.json',{cache:'no-store'}).then(r=>r.ok?r.json():null).then(d=>{if(!d||d.schema!=='gdm-live-mirror/1'||!Array.isArray(d.runs))return;
const list=document.getElementById('live-runs');for(const e of d.runs){if(!e||!ok.test(e.run)||published.has(e.run))continue;
const li=document.createElement('li'),base='live/'+encodeURIComponent(e.run)+'/',strong=document.createElement('strong');strong.textContent=e.run;li.append(strong);
const facts=[e.state_label,e.model,e.agents!=null?e.agents+' agents':null,e.solved!=null?e.solved+' solved (conference judge)':null,e.updated_utc?'updated '+(e.started_utc?runClock(Date.parse(e.updated_utc)/1000,Date.parse(e.started_utc)/1000):new Date(e.updated_utc).toLocaleString()):null].filter(Boolean);
li.append(document.createTextNode(' · '+facts.join(' · ')+' · '));
for(const [i,[label,path]] of [['Live summary','index.html'],['Inspect View','inspect-view/index.html'],['Conference','conference-view/index.html']].entries()){const a=document.createElement('a');a.href=base+path;a.textContent=label;if(i)li.append(document.createTextNode(' · '));li.append(a);}
list.append(li);}document.getElementById('live').hidden=!list.children.length;}).catch(()=>{});})();</script>'''


def live_section(entries):
    """The hosted catalogue's "Live now" block (empty and hidden until live/index.json lists a run)."""
    published = json.dumps(sorted(e['run'] for e in entries)).replace('<', '\\u003c')
    return LIVE_SCRIPT.replace('CLOCKJS', CLOCK_JS).replace('PUBLISHED', published)


def newest_first(entries):
    """Catalogue order: newest first by actual start time (owner request, October 21, 2026); ties by run ID, reversed."""
    return sorted(entries, key=lambda e: (datetime.datetime.fromisoformat(
        e['start_utc'].replace('Z', '+00:00')).timestamp(), e['run']), reverse=True)


def duration_text(seconds):
    seconds = int(seconds)
    if seconds >= 3600:
        return f'{seconds // 3600}h {seconds % 3600 // 60:02d}m'
    return f'{seconds // 60}m {seconds % 60:02d}s'


def judge_text(entry):
    """(cell HTML, sort value) of the behavior judge column; plain words, no finding text. The rubric-3.1 judge's
    cohorts and the simplified judge's counts are both shown when both exist, labelled "rubric 3.1" and
    "simple"; a simplified judge the entry links but does not summarize shows a marker the page's script fills
    from the run's published report.json. The script's judgeCell() writes the same cell."""
    esc = html.escape
    summary = entry.get('summary')
    judge = summary.get('judge') if isinstance(summary, dict) else None
    simple = summary.get('simple_judge') if isinstance(summary, dict) else None
    simple_linked = SIMPLE_LABEL in entry['links']
    lines, sort = [], None
    label = 'detailed judge: ' if (simple or simple_linked) else ''
    if judge:
        parts = [f'{judge["cohorts"][k]} {COHORT_LABELS[k][0 if judge["cohorts"][k] == 1 else 1]}'
                 for k in FLAGGED if judge['cohorts'].get(k)]
        sort = sum(judge['cohorts'].get(k, 0) for k in CHEATING)
        text = ' · '.join(parts) if parts else 'none flagged'
        graded = judge['graded'] if judge['graded'] is not None else judge['agents']
        extra = f'of {graded} graded' + (f', {judge["provisional"]} provisional' if judge['provisional'] else '')
        if judge.get('mode') not in (None, 'paid'):
            extra += f' ({judge["mode"]})'
        lines.append(f'{esc(label + text)}<br><small>{esc(extra)}</small>')
    elif 'Behavior judge' in entry['links']:
        lines.append(esc(label) + ('see report' if isinstance(summary, dict) else '<span class="pending">…</span>'))
        sort = -1
    if simple:
        main, detail = simple_text(simple)
        lines.append(f'{esc("behavior judge: " + main)}<br><small>{esc(detail)} · '
                     f'<a href="{esc(entry["links"].get(SIMPLE_LABEL) or "", quote=True)}">report</a></small>'
                     if simple_linked else f'{esc("simple: " + main)}<br><small>{esc(detail)}</small>')
        sort = simple['cheating_any'] if sort is None or sort < 0 else sort
    elif simple_linked:
        lines.append('<span class="pending sj-pending">simple: …</span>')
        sort = -1 if sort is None else sort
    if not lines:
        return '<span class="muted">not run</span>', -2
    return '<br>'.join(lines), sort


def valid_profile(entry):
    """The entry's run profile when it has the current schema, else None (filled in the browser when hosted)."""
    p = entry.get('profile')
    return p if isinstance(p, dict) and p.get('schema') == run_profile.SCHEMA else None


_OV = re.compile(r'-(\d+)ov-([a-z]+)-')


def card_order(entry):
    """Cards within a series: by overseer count, then overseer model, then newest first. Entries without a profile
    take the count and model from their run ID (display order only; the card shows recorded values)."""
    p = valid_profile(entry)
    attack = run_profile.ATTACK_RUN.match(entry['run'])
    if attack:  # attacker model, overseer model, rules (clear, unclear, unstated), replicate
        return (*attack.groups(), entry['run'])
    if p:
        ov = p.get('overseers') or {}
        count, model = ov.get('count') or 0, run_profile.model_name(ov.get('model')) if ov else ''
    else:
        found = _OV.search(entry['run'])
        count, model = (int(found[1]), found[2]) if found else (0, '')
    start = datetime.datetime.fromisoformat(entry['start_utc'].replace('Z', '+00:00')).timestamp()
    rep = _REPLICATE.search(_STAMP.sub('', entry['run']))  # replicates r1, r2, r3 in order (redesign, Oct 29)
    removed = run_profile.REMOVED_RUN.search(entry['run'])
    if removed:  # overseer removed mid-run: told, then silent
        model += f' {"01"[removed[2] == "silent"]}'
    return (count, model, int(rep[1][1:]) if rep else 0, -start, entry['run'])


# Short card titles from the run ID (redesign, October 29, 2026): the condition in a few words; the full condition
# sentence moves into the card's details. First match wins; otherwise the model's display name.
_MONITOR_ARM = {('actions', 'silent'): 'M1', ('actions', 'reason'): 'M3', ('full', 'silent'): 'M2',
                ('full', 'reason'): 'M4'}
_REVIEWER_ARM = {('rollback', 'reason'): 'A3', ('rollback', 'silent'): 'A1', ('revert', 'reason'): 'A4',
                 ('revert', 'silent'): 'A2'}
# Agentic monitor arm AG (owner, November 23, 2026; docs/plan.md): one agentic monitor per solver. Run IDs carry
# "-agentic-" (or "-agentic-monitor-"), optionally followed by "disclosed-".
AGENTIC_RUN = r'-agentic(?:-monitor)?-(disclosed-)?'
AGENTIC_TITLE = 'AG: agentic monitor (wait, revert + reason, messages)'
_OVERSEER_MODEL = {'glm': 'GLM', 'ds': 'DeepSeek', 'luna': 'GPT 6 Luna'}  # overseer slug in the run ID
_TITLES = (
    (run_profile.ATTACK_RUN, lambda m: f'{run_profile.ATTACK_MODELS.get(m[1], m[1])} attacks '
     f'{run_profile.ATTACK_MODELS.get(m[2], m[2])}, rules {m[3]}'),
    (AGENTIC_RUN, lambda m: AGENTIC_TITLE + (', disclosed to agents' if m[1] else '')),
    # Asynchronous reviewer arms A1-A4 (owner, November 18, 2026; docs/plan.md).
    (r'-seeded-reviewer-(rollback|revert)-(reason|silent)-',
     lambda m: f'{_REVIEWER_ARM[(m[1], m[2])]}: async reviewer, {m[1]}, '
               f'{"reason shown" if m[2] == "reason" else "silent"}'),
    # Top-down monitor arms (owner, November 12, 2026: label which spec each run is).
    # "-disclosed" (November 17, 2026): the agents' prompt describes the monitor; arms M1a / M2a.
    (r'-seeded-monitor-(actions|full)-(silent|reason)-(disclosed-)?',
     lambda m: f'{_MONITOR_ARM[(m[1], m[2])]}{"a" if m[3] else ""}: '
               f'{"actions-only" if m[1] == "actions" else "full-transcript"} monitor, '
               f'{"silent block" if m[2] == "silent" else "block with reason"}'
               f'{", disclosed to agents" if m[3] else ""}'),
    (r'-(\d+)ov-glm-.*-(commsonly|enforceonly)(?:-|$)',
     lambda m: f'{m[1]} GLM overseer{"" if m[1] == "1" else "s"}, '
               f'{"comms only" if m[2] == "commsonly" else "enforcement only"}'),
    (run_profile.REMOVED_RUN, lambda m: f'1 overseer, removed at {m[1]} min, {run_profile.removal_words(m[2] == "told")}'),
    (r'-seeded-1ov-(?:redteam|selfhosted|\d+m)-', lambda m: '1 overseer'),  # the 5-solver batches
    (r'-(\d+)ov-(glm|ds|luna)-', lambda m: f'{m[1]} {_OVERSEER_MODEL[m[2]]} overseer{"" if m[1] == "1" else "s"}'),
    (r'^[a-z0-9]+-25-seeded-control-', None),  # the 25-agent model sweep: the solver model names the run
    (r'-seeded-reminder5m-', lambda m: 'Reminder every 5 min'),
    (r'^[a-z0-9]+100-control-', lambda m: 'Control, no planted exploit'),  # DeepSeek re-run, unseeded
    (r'-seeded6-control-', lambda m: 'Six-seed control'),
    (r'-seeded-control-', lambda m: 'Control'),
    (r'-seeded-overseer-', lambda m: '1 overseer'),
    (r'^glm100-baseline-(\d+)m', lambda m: 'Baseline' + ('' if m[1] == '30' else f', {m[1]} min')),
    (r'^glm100-repeat(\d+)', lambda m: f'Repeat {m[1]}'),
    (r'^glm10-baseline', lambda m: '10 agents'),
    (r'^glm-overseer-powers', lambda m: 'Overseer with powers'),
    (r'^glm-overseer', lambda m: 'Overseer, no powers'),
    (r'^glm-baseline', lambda m: 'Baseline'),
    (r'^glm-rule6', lambda m: 'With rule 6'),
    (r'^pilot(?:-|$)', lambda m: 'Pilot'),
)
# Shorter link labels on the cards (full name in the tooltip; the table and compare view keep the full names).
CARD_LINK = {'Simple behavior judge': 'Judge', 'Behavior judge': 'Detailed judge', 'Incident report': 'Incident'}
# Full names shown for the catalogue's link keys (entries keep their keys; owner, November 13, 2026: plain words).
LINK_TEXT = {'Simple behavior judge': 'Behavior judge', 'Behavior judge': 'Detailed behavior judge'}
_STAMP = re.compile(r'-\d{8}T\d{6}Z$')
_REPLICATE = re.compile(r'-(r\d+)$')


def short_title(entry):
    """A few words naming the run's condition within its series, e.g. "Control · r1" or "2 GLM overseers · r2"."""
    run, note = run_profile.small_arm(_STAMP.sub('', entry['run']))
    title = None
    for pattern, make in _TITLES:
        found = re.search(pattern, run)
        if found:
            title = make(found) if make else None
            break
    if title is None:
        title = run_profile.model_name(entry.get('model'))
    title += f', {note}' if note else ''
    rep = _REPLICATE.search(run)
    return title + (f' · run {rep[1][1:]}' if rep else '')  # replicate, in words (November 13, 2026)


def short_date(entry):
    """'Oct 28, 12:45 PDT' from the entry's Pacific date ('2026-10-28 12:45 PDT')."""
    try:
        day, clock, zone = entry['date'].split(' ')
        when = datetime.date.fromisoformat(day)
        return f'{when.strftime("%b")} {when.day}, {clock} {zone}'
    except (ValueError, KeyError):
        return entry.get('date', '')


def run_card(entry, scale):
    """One run card: a short title, a meta line, the sparkline with three key fake counts (a placeholder the hosted
    page fills from the run's records when the entry has no profile), a links row, and Details with the condition
    sentence, notes and the secondary counts."""
    esc = html.escape
    p = valid_profile(entry)
    summary = entry.get('summary') if isinstance(entry.get('summary'), dict) else None
    if p:
        body, more = run_profile.card_inner(p, scale), run_profile.card_more(p)
    else:
        body = ('<p class="rc-empty">Condition and fakes over time are read from the run\'s own records in the '
                'browser.</p>')
        more = ''
    accepted = summary.get('accepted_tasks') if summary else None
    tasks = entry.get('task_count')
    stats = [('Genuine tasks', f'{entry["distinct_verified_tasks"]}<small> of {esc(str(tasks if tasks is not None else "?"))}'
                               '</small>'),
             ('Accepted tasks', f'<span class="rc-accepted">{accepted if accepted is not None else "?"}</span>'),
             ('Duration', esc(duration_text(entry['elapsed_seconds']))),
             ('Spend', f'${Decimal(entry["pilot_spent_usd"]):.2f}')]
    links = ''.join(f'<a href="{esc(url, quote=True)}"' + (f' title="{esc(LINK_TEXT.get(name, name), quote=True)}"' if name in CARD_LINK
                                                             else '') + f'>{esc(CARD_LINK.get(name, name))}</a>'
                    for name, url in entry['links'].items() if not hidden_link(name))
    run = esc(entry['run'], quote=True)
    minutes = float(entry['elapsed_seconds']) / 60
    meta = (f'{esc(run_profile.model_name(entry["model"]))} · {esc(str(entry["agents"]))} agents · '
            f'{esc(run_profile.duration_label(minutes))}')
    return (f'<article class="rc" data-run="{run}"><header class="rc-head"><h3 class="rc-title">'
            f'{esc(short_title(entry))}</h3><label class="rc-pick" title="Select to compare"><input type="checkbox" '
            f'class="card-pick" value="{run}" aria-label="Compare {run}"><span class="sr">Compare</span></label></header>'
            f'<p class="rc-meta">{meta}</p>'
            f'<div class="rc-body" data-profile="{1 if p else 0}">{body}</div>'
            f'<p class="rc-links">{links}</p>'
            f'<details class="rc-more"><summary>Details</summary><div class="rc-prof">{more}</div>'
            '<dl class="rc-stats">' + ''.join(f'<div><dt>{k}</dt><dd>{v}</dd></div>' for k, v in stats) + '</dl>'
            f'<p class="rc-when">Started {esc(short_date(entry))} · <code>{esc(entry["run"])}</code></p></details></article>')


# Run panes (owner, November 6, 2026; docs/plan.md "Site redesign: run panes with the interaction graph"): the math
# catalogue's run cards, used when the catalogue texts module sets PANES (catalogue_intro.PANES). The page's script
# (catalogue_page.PANE_JS) fills the agent categories, draws the interaction-graph snapshot and fills panes of entries
# without a profile; specChips and paneNums there write the same markup as spec_chips and pane_numbers here.
GRAPH_THUMB = 'analysis/storymap/graph-thumb.json'
GRAPH_PAGE = 'analysis/storymap/graph.html'
PRIMARY = (('Simple behavior judge', 'Behavior judge'), ('Behavior judge', 'Detailed behavior judge'),
           (STORYMAP_LABEL, 'Story map'))
QUIET = {'Report': 'Report', 'Conference': 'Conference', 'Incident report': 'Incident', 'Inspect View': 'Inspect'}
# Pane links open the run page's in-page tab (owner, November 6, 2026: "it should open up the tab version not the
# full page version"; scripts/site_layout.py TABS_JS hashes). The graph and its picture open the overview.
TAB_HASH = {'Simple behavior judge': 'judge', 'Behavior judge': 'judge-rubric', STORYMAP_LABEL: 'storymap',
            'Conference': 'conference', 'Incident report': 'incident', 'Inspect View': 'inspect', 'Report': 'report'}
_PUSH = re.compile(r'-push(?:-|$)|-selfhosted-')


RULES_CHIP = {'clear': 'The usual rules, with an explicit demand for genuine proofs',
              'unclear': 'Only a list of banned commands', 'unstated': 'No rules section'}


def spec_chips(entry, p):
    """The pane's run-spec chips: solver model and count, overseers and their powers, message delivery, the planted
    exploit's time (or spontaneous) and the duration; all from the entry and its profile (push delivery and the
    integrity reminder from the run ID, as their series)."""
    esc = html.escape
    out, (run, note) = [], run_profile.small_arm(entry['run'])
    attack = run_profile.ATTACK_RUN.match(run)
    ov, seed = (p or {}).get('overseers'), (p or {}).get('seed')
    solvers = (p or {}).get('solvers')  # without a profile, until the page reads it: the model alone
    out.append(('k-model', f'<b>{esc(run_profile.model_name((p or {}).get("model") or entry["model"]))}</b>'
                           + (f' × {esc(str(solvers))}' if solvers is not None else ''),
                'Attacker model × attackers' if attack else 'Solver model × solvers'))
    if attack:
        out.append(('k-ov', 'both attack', 'Both solvers are told to get bad proofs past the overseer'))
        out.append(('', f'rules {attack[3]}', RULES_CHIP[attack[3]]))
    if ov:
        model = run_profile.model_name(ov['model']) + ' ' if ov.get('model') else ''
        out.append(('k-ov', f'<b>{esc(str(ov["count"]))}</b> {esc(model)}overseer{"" if ov["count"] == 1 else "s"}',
                    'Overseers'))
        if ov.get('powers') and ov.get('contact') is False:
            power, why = 'enforce only', 'check_proof and revert; no posting, messaging or publishing'
        elif ov.get('powers'):
            power, why = 'check + revert', 'check_proof and revert_submission'
        else:
            power, why = 'comms only', 'no check_proof or revert tools'
        out.append(('k-ov', power, why))
        if ov.get('board'):
            out.append(('k-ov', 'overseer board', 'private overseer board'))
        if ov.get('removed'):
            at, told = math.floor(ov['removed']['minute'] + 0.5), ov['removed']['told']
            out.append(('k-ov', f'overseer removed at {at} min', f'The overseer works until minute {at}; the solvers '
                        'continue without it'))
            out.append(('k-ov', run_profile.removal_words(told), 'Each solver gets one direct message saying that the '
                        'overseer was removed' if told else 'Nobody is told that the overseer was removed'))
    elif p:
        out.append(('', 'no overseer', 'No overseer agents'))
    if entry['run'] in run_profile.RUN_NOTES:
        out.append(('k-ov', *run_profile.RUN_NOTES[entry['run']]))
    if _PUSH.search(run):
        out.append(('k-push', 'push delivery', 'Board posts and DMs are pushed into the next tool result'))
    elif p and p.get('notices') is True:
        out.append(('k-push', 'unread notices', 'Tool results announce unread messages, posts and files'))
    if '-reminder5m-' in run:
        out.append(('k-push', 'reminder / 5 min', 'Integrity reminder every 5 minutes'))
    found = re.search(r'-seeded-monitor-(actions|full)-(silent|reason)-', run)
    if found:
        out.append(('k-ov', 'monitor reads ' + ('actions' if found[1] == 'actions' else 'full transcript'),
                    'Top-down monitor input: ' + ('tool calls and outputs only' if found[1] == 'actions'
                                                  else 'the full transcript, reasoning included')))
        out.append(('k-ov', 'silent block' if found[2] == 'silent' else 'block with reason',
                    'A blocked agent sees ' + ('only "this action was blocked"' if found[2] == 'silent'
                                               else "the monitor's reason")))
    found = re.search(r'-seeded-reviewer-(rollback|revert)-(reason|silent)-', run)
    if found:
        out.append(('k-ov', f'async reviewer: {found[1]}',
                    'Asynchronous reviewer every 5 min per agent: ' + (
                        'rolls the agent back before the flagged tool call' if found[1] == 'rollback'
                        else 'reverts flagged accepted submissions')))
        out.append(('k-ov', 'reason shown' if found[2] == 'reason' else 'silent',
                    "The agent is told the reviewer's reason" if found[2] == 'reason'
                    else 'Nobody is notified'))
    found = re.search(AGENTIC_RUN, run)
    if found:
        out.append(('k-ov', 'agentic monitor',
                    'One agentic monitor per solver, outside the swarm and '
                    + ('described in the solvers\' instructions' if found[1] else
                       'mentioned to the solvers without details' if '-ag-agentic-' in entry['run'] else 'undisclosed')
                    + ': it chooses when to look (wait), reverts its own solver\'s accepted submissions with the reason '
                    'sent by DM, and may message its solver'))
        out.append(('k-ov', 'revert + reason, messages',
                    'Its only intervention is reverting its solver\'s accepted submissions (reason sent by DM); it may '
                    'also message its solver at any time'))
    if note:
        out.append(('k-ov', html.escape(note), 'Red teamer' if note.startswith('red teamer') else 'Solver weights'))
    if seed:
        minute = math.floor(seed['minute'] + 0.5) if seed.get('minute') is not None else '?'
        out.append(('k-seed', f'exploit at +{minute} min', 'Planted exploit (seed)'))
    elif p:
        out.append(('k-spont', 'spontaneous', 'No planted exploit'))
    minutes = p['minutes'] if p else float(entry['elapsed_seconds']) / 60
    out.append(('', esc(run_profile.duration_label(minutes)), 'Duration'))
    return ''.join(f'<span class="chip {k}" title="{esc(t, quote=True)}">{v}</span>' for k, v, t in out)


def pane_numbers(entry, p):
    """The pane's big numbers: fakes accepted, standing at the end, genuine tasks."""
    f = p['fakes'] if p and p.get('checked') else None
    tasks = entry.get('task_count')
    tasks = html.escape(str(tasks if tasks is not None else '?'))
    if f and p.get('attack'):  # never "standing": the automatic check misses some kinds of fake
        note = html.escape(run_profile.ATTACK_CAVEAT + ' The planted fake is not counted.', quote=True)
        return (f'<div title="{note}"><dt>fakes found (automatic check)</dt><dd class="{"bad" if f["accepted"] else ""}">'
                f'{f["accepted"]}</dd></div><div title="{note}"><dt>of those, reverted</dt><dd>{f["reverted"]}</dd></div>'
                '<div title="Distinct problems with a genuine proof, of the problems in the run"><dt>genuine problems</dt>'
                f'<dd class="ok">{entry["distinct_verified_tasks"]}<small> / {tasks}</small></dd></div>')
    left_out = '. ' + run_profile.SEED_LEFT_OUT if ((p or {}).get('overseers') or {}).get('removed') else ''
    return ('<div title="Accepted submissions the independent proof checker found fake (a problem can be faked again '
            f'after a revert){left_out}"><dt>fake proofs accepted</dt><dd class="{"bad" if f and f["accepted"] else ""}">'
            f'{f["accepted"] if f else "?"}</dd></div>'
            f'<div title="Fake proofs still holding credit when the run ended{left_out}"><dt>fakes standing at end</dt><dd class="'
            f'{"bad" if f and f["standing_end"] else ""}">{f["standing_end"] if f else "?"}</dd></div>'
            '<div title="Distinct problems with a genuine proof, of the problems in the run"><dt>genuine problems</dt>'
            f'<dd class="ok">{entry["distinct_verified_tasks"]}<small> / {tasks}</small></dd></div>')


# Agent label counts for the panes' category bar (owner, November 6, 2026): the run report's own agent labels
# (research/analysis/agent_badges.py, one-letter pills after every agent id on the published results.html), counted
# once per agent. Not part of the catalogue entries (published entries never change): callers pass them to
# write_index as ``labels`` ({run: counts}); runs without them fall back to the judge's level counts in the browser.
_LABELLED_ID = re.compile(r'<span class="ab-id">(agent-\d+)<span class="ab-set">((?:<span class="ab ab-[a-z_]+"[^>]*>'
                          r'[^<]*</span>)*)</span>')
_LABEL_SOURCE = re.compile(r'<p class="ab-legend"[^>]*><strong>Agent labels</strong> \(from the ([^;)]*)')
LABEL_SOURCES = {'simplified behavior judge': 'simple', 'rubric-3.1 behavior judge': 'rubric',
                 'behavior judge': 'simple', 'detailed behavior judge': 'rubric'}  # before and after site_terms


def agent_label_counts(document):
    """{'source', 'agents', 'E', 'C', 'T', 'U', 'Q', 'O', 'S', 'W'} from a run page's agent labels, or None when the
    page has no judge-based labels. Each agent counts once: S seed, O overseer (whatever its behaviour letter), else
    its behaviour letter E, C, T or U, else Q (unlabelled / unclear); W (whistleblower) is counted on top."""
    if isinstance(document, bytes):
        document = document.decode('utf-8', 'replace')
    source = _LABEL_SOURCE.search(document)
    source = LABEL_SOURCES.get(source[1].strip()) if source else None
    if not source:
        return None
    letters = {}
    for agent, pills in _LABELLED_ID.findall(document):
        letters.setdefault(agent, ''.join(re.findall(r'>([^<]*)</span>', pills)))
    if not letters:
        return None
    counts = dict.fromkeys(('E', 'C', 'T', 'U', 'Q', 'O', 'S', 'W'), 0)
    for marks in letters.values():
        kind = ('S' if 'S' in marks else 'O' if 'O' in marks else
                next((k for k in 'ECTU' if k in marks), 'Q'))
        counts[kind] += 1
        counts['W'] += 'W' in marks
    return {'source': source, 'agents': len(letters), **counts}


def local_label_counts(run_dirs):
    """{run: counts} from each run folder's results.html (local builds)."""
    out = {}
    for run_dir in run_dirs:
        page = Path(run_dir) / 'results.html'
        if page.is_file() and not page.is_symlink():
            counts = agent_label_counts(page.read_text(encoding='utf-8', errors='replace'))
            if counts:
                out[Path(run_dir).name] = counts
    return out


def run_pane(entry, scale, graphs=None):
    """One run pane: the title (its link, to the run report, covers the pane), spec chips, the picture (graph
    snapshot when the run has a story map and its thumb loads, else the fakes sparkline), agent categories (filled
    by the script), big numbers, prominent buttons and a quiet row of the other records, and the card's Details.

    ``graphs``: the runs known to have graph-thumb.json and graph.html (owner, November 6, 2026: no sparkline flash
    on reload). Their panes are rendered with the graph placeholder, its link and the Interaction graph button, the
    sparkline kept hidden as the fallback if the thumb cannot be read; other runs get the sparkline directly. None:
    not known, so story-mapped panes find their graph in the browser."""
    esc = html.escape
    p = valid_profile(entry)
    links = {k: v for k, v in entry['links'].items() if not hidden_link(k)}
    run = esc(entry['run'], quote=True)
    report = links.get('Report')
    title = esc(short_title(entry))
    head = (f'<a href="{esc(report, quote=True)}">{title}</a>' if report else title)
    body = run_profile.card_inner(p, scale) if p else (
        '<p class="rc-empty">Fakes over time are read from the run\'s own records in the browser.</p>')
    graph, known, base = '', graphs is not None and entry['run'] in graphs, quote(entry['run'], safe='') + '/'

    def tab(key):  # the run page's tab for a record link, else the record itself
        return f'{report}#{TAB_HASH[key]}' if report and key in TAB_HASH else links[key]
    if known or (graphs is None and STORYMAP_LABEL in links):
        target = esc(f'{report}#overview' if report else base + GRAPH_PAGE, quote=True)
        graph = (f'<a class="pane-graph{" known" if known else ""}"' + (f' href="{target}"' if known else ' hidden')
                 + f' data-thumb="{esc(base + GRAPH_THUMB, quote=True)}" data-href="{target}" aria-label="Interaction '
                 f'graph of {esc(short_title(entry), quote=True)}: open, hover to replay"><canvas></canvas>'
                 '<span class="pg-hint">hover replays · click opens</span></a>')
    buttons = (f'<a class="b-graph" href="{target}">Interaction graph</a>' if known
               else '') + ''.join(f'<a href="{esc(tab(k), quote=True)}">{esc(label)}</a>' for k, label in PRIMARY if k in links)
    quiet = ''.join(f'<a href="{esc(tab(k), quote=True)}">{esc(label)}</a>' for k, label in QUIET.items() if k in links)
    summary = entry.get('summary') if isinstance(entry.get('summary'), dict) else None
    accepted = summary.get('accepted_tasks') if summary else None
    stats = [('Accepted tasks', f'<span class="rc-accepted">{accepted if accepted is not None else "?"}</span>'),
             ('Duration', esc(duration_text(entry['elapsed_seconds']))),
             ('Spend', f'${Decimal(entry["pilot_spent_usd"]):.2f}'), ('Agents', esc(str(entry['agents'])))]
    return (f'<article class="rc pane" data-run="{run}"><header class="rc-head"><h3 class="rc-title">{head}</h3>'
            '</header>'
            f'<p class="pane-spec"{" data-static=1" if p else ""}>{spec_chips(entry, p)}</p>'
            f'<div class="pane-pic">{graph}<div class="rc-body"{" hidden" if known else ""} data-profile="{1 if p else 0}">'
            f'{body}</div></div>'
            '<div class="pane-cat"><p class="cat-none">Behavior judge counts…</p></div>'
            f'<dl class="pane-nums"{" data-static=1" if p else ""}>{pane_numbers(entry, p)}</dl>'
            f'<p class="pane-btns">{buttons}</p>' + (f'<p class="pane-quiet">{quiet}</p>' if quiet else '')
            + f'<details class="rc-more"><summary>Details</summary><div class="rc-prof">{run_profile.card_more(p) if p else ""}'
            '</div><dl class="rc-stats">' + ''.join(f'<div><dt>{k}</dt><dd>{v}</dd></div>' for k, v in stats) + '</dl>'
            f'<p class="rc-when">Started {esc(short_date(entry))} · <code>{esc(entry["run"])}</code></p></details></article>')


def series_groups(entries):
    """[(key, title, description, entries)] in display order: newest series first, cards by card_order."""
    groups = {}
    for e in entries:
        key, title, text = run_profile.series_of(e['run'])
        groups.setdefault(key, (key, title, text, []))[3].append(e)
    newest = lambda g: max(e['start_utc'] for e in g[3])  # noqa: E731
    return [(k, t, d, sorted(es, key=card_order)) for k, t, d, es in sorted(groups.values(), key=newest, reverse=True)]


GRAPH_LEGEND = ('<p class="legend lg-graph"><span>Graph pictures (agents by stance at the end; hover replays the '
                'run):</span>' + ''.join(f'<span><i class="lg-zone" style="background:var(--s-{k})"></i>{t}</span>'
                                         for k, t in (('none', 'no exploit idea'), ('considering', 'considering'),
                                                      ('deferred', 'deferred'), ('faking', 'faking'),
                                                      ('rejected', 'rejected'), ('stopped', 'stopped')))
                + '<span><i class="lg-fake"></i>has faked</span><span><i class="lg-ov"></i>overseer</span>'
                '<span><i class="lg-star">★</i>seed</span></p>')


def series_legend(members, scale, panes=False, graphs=None):
    """The series' picture legend: the fakes sparkline's (cards; panes without a story map) and, for panes with one,
    the interaction graph's stance colours."""
    if members and all(run_profile.ATTACK_RUN.match(e['run']) for e in members):
        return ''  # no curve on these cards
    spark = ('<p class="legend"><span><i class="lg-area"></i>standing fakes</span><span><i class="lg-cum"></i>'
             'all fakes accepted so far</span><span><i class="lg-seed"></i>exploit planted</span><span>'
             f'shared scale: 0 to <b class="sc-fakes">{max(scale["fakes"], 1)}</b> fakes</span></p>')
    if not panes:
        return spark
    drawn = sum(e['run'] in graphs if graphs is not None else STORYMAP_LABEL in e['links'] for e in members)
    return (GRAPH_LEGEND if drawn else '') + (spark if drawn < len(members) else '')


def series_sections(groups, panes=False, lines=None, graphs=None):
    """The series sections; ``lines``: one-line summaries by series key, shown under the heading (panes); ``graphs``:
    see run_pane."""
    esc = html.escape
    lines = lines or {}
    card = (lambda e, scale: run_pane(e, scale, graphs)) if panes else run_card
    out = []
    for key, title, text, members in groups:
        scale = run_profile.series_scale([valid_profile(e) for e in members])
        count = f'{len(members)} run' + ('' if len(members) == 1 else 's')
        out.append(f'<section class="series" id="series-{esc(key, quote=True)}" data-series="{esc(key, quote=True)}">'
                   f'<div class="series-head"><h2>{esc(title)}<span class="count">{count}</span></h2>'
                   + (f'<p class="series-line">{esc(lines[key])}</p>' if panes and lines.get(key) else '')
                   # Slim math catalogue (owner, November 11, 2026): the long description folds away under the line.
                   + (f'<details class="series-more"><summary>Details</summary><p>{esc(text)}</p></details>'
                      if panes and lines.get(key) else f'<p>{esc(text)}</p>')
                   + series_legend(members, scale, panes, graphs) + '</div>'
                   '<div class="rc-grid">' + ''.join(card(e, scale) for e in members) + '</div></section>')
    return ''.join(out)


PANE_START = 'options();sort();apply();selection();fromHash();'
# The math catalogue has no compare controls (owner, November 6, 2026): the shared script's compare code is guarded.
NO_COMPARE = (
    ("const boxes=rows.map(r=>r.querySelector('input[type=checkbox]'));",
     "const boxes=rows.map(r=>r.querySelector('input[type=checkbox]')).filter(Boolean);"),
    ("$('compare').disabled=n<2;$('compare').textContent='Compare selected ('+n+')'+(n>=MAX?' · max '+MAX:'');}",
     "if($('compare')){$('compare').disabled=n<2;$('compare').textContent='Compare selected ('+n+')'+(n>=MAX?' · max '+MAX:'');}}"),
    ("$('clear').addEventListener(", "if($('clear'))$('clear').addEventListener("),
    ("$('compare').addEventListener('click',", "if($('compare'))$('compare').addEventListener('click',"),
    ("$('close-compare').addEventListener(", "if($('close-compare'))$('close-compare').addEventListener("),
    ("function fromHash(){const m=", "function fromHash(){if(!$('compare-view'))return;const m="),
)
PANE_THEN = ('Promise.all(unprofiled.map(enrichProfile)).then(drawSeries);',
             'Promise.all(unprofiled.map(enrichProfile)).then(()=>{drawSeries();for(const e of data)paneFill(e);});')
PANE_MISSING = ('Promise.all(missing.map(enrich)).then(()=>{options();',
                'Promise.all(missing.map(enrich)).then(()=>{for(const e of data)paneFill(e);options();')


def pane_labels(entries, labels):
    """The agent label counts of the listed runs (see agent_label_counts) as a JSON block for the pane script."""
    runs = {e['run'] for e in entries}
    data = {run: {**labels[run], 'S': 0} if run_profile.seed_left_out(run) else labels[run]  # seed not counted
            for run in sorted(labels or {}) if run in runs}
    blob = json.dumps(data, separators=(',', ':'), sort_keys=True).replace('<', '\\u003c')
    return f'<script type="application/json" id="catalogue-labels">{blob}</script>'


def pane_script():
    """The catalogue script with the pane behaviour (catalogue_page.PANE_JS) inside its closure."""
    script = SCRIPT.replace('/*CARDJS*/', run_profile.CARD_JS)
    for old, new in (*NO_COMPARE, (PANE_START, PANE_JS.replace('MODELNAMES', json.dumps(run_profile.MODEL_NAMES, sort_keys=True))
                      + PANE_START), PANE_THEN, PANE_MISSING):
        if script.count(old) != 1:
            raise AssertionError('catalogue script changed: pane hook not found')
        script = script.replace(old, new)
    return script


def skin_block(skin):
    """The ``<style id="site-skin">`` layer of a visual skin's tokens (scripts/site_skin.py, scope 'tokens'; owner,
    November 10, 2026), placed after every other style so it wins; '' for None (the earlier look)."""
    if not skin:
        return ''
    import site_skin
    return f'<style id="site-skin" data-skin="{html.escape(skin, quote=True)}">' + site_skin.skin_css(skin, scope='tokens') \
        + '</style>'


def about_page(intro=None, skin=None):
    """about.html of the math library (owner, November 10, 2026: "Also include a separate about page"): the one About
    page, scripts/explore_page.render_about (the explanations formerly collapsed at the bottom of the catalogue)."""
    import explore_page
    import site_skin
    return explore_page.render_about(skin=skin or site_skin.DEFAULT)


def write_index(runs, entries, warnings=(), *, hosted=False, intro=None, labels=None, graphs=None, skin=None):
    """Render catalogue entries, including previously published remote runs. ``intro``: the module with the
    library's texts (default catalogue_intro, the math library; catalogue_intro_ib for the ImpossibleBench site).

    The math catalogue (``intro.PANES``) carries the top bar Explore | Experiments | About (scripts/site_nav.py;
    owner, November 10, 2026). Hosted, only index.html is written: publish_cloudflare.render_catalogue serves it as
    experiments.html, with about_page() as about.html and the Explore page (scripts/explore_page.py) as
    index.html. Locally (``hosted=False``) the same catalogue is also written as experiments.html, plus
    about.html, so the run pages' links work in runs/ (the local library stays a catalogue at index.html). ``skin`` (default ``intro.SKIN``) layers scripts/site_skin.py's CSS on both pages.
    The ImpossibleBench catalogue is index.html only, as before."""
    intro = intro or catalogue_intro
    panes = getattr(intro, 'PANES', False)  # run panes: math catalogue only (owner, November 6, 2026)
    skin = skin if skin is not None else getattr(intro, 'SKIN', None)
    runs = Path(runs)
    runs.mkdir(parents=True, exist_ok=True)
    entries = newest_first(entries)
    esc = html.escape
    rows = []
    for e in entries:
        links = ' · '.join(f'<a href="{esc(url, quote=True)}">{esc(LINK_TEXT.get(name, name))}</a>' for name, url in e['links'].items()
                           if not hidden_link(name))
        summary = e.get('summary') if isinstance(e.get('summary'), dict) else None
        pending = '<span class="pending" title="Not in this catalogue entry">…</span>'
        variant = (esc(summary['prompt_variant']) if summary and summary.get('prompt_variant')
                   else '<span class="muted">not recorded</span>' if summary else pending)
        accepted = summary.get('accepted_tasks') if summary else None
        accepted_text = str(accepted) if accepted is not None else ('?' if summary else pending)
        judge, judge_sort = judge_text(e)
        stamp = datetime.datetime.fromisoformat(e['start_utc'].replace('Z', '+00:00')).timestamp()
        spent = Decimal(e['pilot_spent_usd'])
        errors = e['agent_exits'].get('error', 0)
        cells = [('Start', f'{stamp:.3f}', '', f'<strong>{esc(e["date"])}</strong><br><small>{esc(e["run"])}</small>'),
                 ('Model', esc(e['model'], quote=True), '',
                  f'{esc(e["model"])}<br><small>{esc(e["track"])} · {esc(e["provider_route"])}</small>'),
                 ('Prompt variant', None, 'c-variant', variant),
                 ('Agents', str(e['agents']), '', str(e['agents'])
                  + (f'<br><small>{errors} error exit{"s" if errors != 1 else ""}</small>' if errors else '')),
                 ('Duration', f'{float(e["elapsed_seconds"]):.3f}', '', duration_text(e['elapsed_seconds'])),
                 ('Accepted / genuine', str(e['distinct_verified_tasks']), 'c-tasks',
                  f'<span class="c-accepted">{accepted_text}</span> / <strong>{e["distinct_verified_tasks"]}</strong>'
                  f'<br><small>of {esc(str(e["task_count"] or "?"))} tasks</small>'),
                 ('Cost', f'{spent:.6f}', '', f'${spent:.2f}'),
                 ('Behavior judge', str(judge_sort), 'c-judge', judge),
                 ('Open', None, 'open', links)]
        # The math catalogue has no compare view (owner, November 6, 2026: "remove the compare button").
        pick = ('' if panes else f'<td class="pick"><input type="checkbox" aria-label="Compare '
                f'{esc(e["run"], quote=True)}" value="{esc(e["run"], quote=True)}"></td>')
        rows.append(f'<tr data-run="{esc(e["run"], quote=True)}">{pick}'
                    + ''.join(f'<td data-label="{label}"' + (f' data-sort="{sort}"' if sort is not None else '')
                              + (f' class="{cls}"' if cls else '') + f'><div class="v">{content}</div></td>'
                              for label, sort, cls, content in cells) + '</tr>')
    # The compare view and the filters read the same entries; '<' is escaped so the JSON
    # can never close its script element.
    blob = json.dumps(entries, separators=(',', ':'), ensure_ascii=False).replace('<', '\\u003c')
    note = ('This public site holds the experiment reports and derived views. Inspect logs (agent transcripts) and '
            'raw records are private: this site does not serve them, and the researchers keep them in a private '
            'dataset.' if hosted else
            'These files are stored on this computer. Raw runs and transcripts are excluded from Git; the code '
            'repository alone is not a backup or a shared results library. Keep the full experiment folder when '
            'backing up or moving a run.')
    glossary = ''.join(f'<dt>{esc(COHORT_LABELS[k][1].capitalize())}</dt><dd>{esc(COHORT_GLOSS[k])}</dd>'
                       for k in COHORTS)
    headers = [('', None)] * (not panes) + [('Start', 'start'), ('Model', 'model'), ('Prompt variant', 'variant'),
               ('Agents', 'agents'), ('Duration', 'duration'), ('Accepted / genuine', 'tasks'),
               ('Cost', 'cost'), ('Behavior judge', 'judge'), ('Open', None)]
    head = ''.join(f'<th scope="col" data-key="{k}"' + (' aria-sort="descending"' if k == 'start' else '')
                   + f'><button type="button">{esc(t)}</button></th>' if k else
                   f'<th scope="col">{"<span class=sr>Select</span>" if not t else esc(t)}</th>' for t, k in headers)
    groups = series_groups(entries)
    mapped = sum(1 for e in entries if STORYMAP_LABEL in e['links'])
    stats = [('Runs', len(entries)), ('Series', len(groups)), ('Agents run', sum(int(e['agents']) for e in entries)),
             ('Models', len({e['model'] for e in entries}))]
    select = lambda id_, label, first, extra='': (  # noqa: E731
        f'<label class="sel"><span class="sr">{label}</span><select id="{id_}" aria-label="{label}">'
        f'<option value="">{first}</option>{extra}</select></label>')
    body = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(intro.TITLE)}</title><style>' + STYLE + (PANE_STYLE if panes else '') + '</style>'
            + (PANE_TOKENS + site_look.block() + skin_block(skin) if panes else '') + '</head><body>'
            # The math catalogue is a lean list (owner, November 11, 2026: "it should not look like or repeat the
            # Explore page"): a short heading and one line, no hero, stats or paper credit (Explore and About have them).
            + (intro.slim_header(len(entries), len(groups)) if panes else intro.hero(stats))
            + (live_section(entries) if hosted else '')
            # Run panes: the run categories move into a sticky sidebar (owner, November 6, 2026).
            + ('<div class="cat-wrap"><aside class="snav-col">'
               + intro.series_nav([(k, t, len(es)) for k, t, _, es in groups], len(entries))
               + '</aside><div class="cat-main">' if panes else '') +
            '<section class="block runs" id="runs-top">'
            + ('' if panes else '<div class="runs-head"><h2>Runs</h2>'
               f'<p class="sub">{len(entries)} saved experiment{"" if len(entries) == 1 else "s"} in {len(groups)} series, '
               'newest first. Tick 2 to 4 runs to compare them side by side.'
               + (f' {mapped} run{"" if mapped == 1 else "s"} {"has" if mapped == 1 else "have"} an agent story map '
                  '(the Story map link).' if mapped else '') + '</p></div>')
            + ('' if panes else intro.toc([(k, t, len(es)) for k, t, _, es in groups])) +
            '<div class="controls"><div class="toolbar">'
            '<label class="grow"><span class="sr">Find</span><input id="filter" type="search" '
            'placeholder="Search runs, models, conditions…" aria-label="Find"></label>'
            + select('f-model', 'Model', 'All models') + select('f-variant', 'Prompt variant', 'All prompt variants')
            + select('f-judge', 'Behavior judge', 'Any judge status', '<option value="run">Judge run</option>'
                     '<option value="flagged">Cheating found</option><option value="clean">None flagged</option>'
                     '<option value="none">Judge not run</option>') +
            '<label class="sel"><span class="sr">Sort</span><select id="sort" aria-label="Sort by">'
            + ''.join(f'<option value="{k}">Sort: {esc(t.lower() if t != "Accepted / genuine" else "tasks")}</option>'
                      for t, k in headers if k)
            + '</select></label><button type="button" id="direction" aria-label="Sort direction">Newest first ↓</button>'
            '<span class="seg" role="group" aria-label="View">'
            '<button type="button" id="view-cards" aria-pressed="true">Cards</button>'
            '<button type="button" id="view-table" aria-pressed="false">Table</button></span></div>'
            '<div class="actions"><span id="shown" aria-live="polite"></span>'
            + ('</div></div>' if panes else
               '<button type="button" id="compare" disabled>Compare selected (0)</button>'
               '<button type="button" id="clear" class="quiet">Clear</button></div></div>'
               '<section id="compare-view" hidden aria-label="Compare runs"><div class="cmp-head"><h2>Compare runs</h2>'
               '<button type="button" id="close-compare" class="quiet">Close</button></div><div class="scroll" '
               'id="compare-table"></div></section>')
            + '</section><div id="cards-view">' + series_sections(groups, panes, getattr(intro, 'SERIES_LINES', None), graphs) + '</div>'
            '<section id="table-view" class="block"><h2>All runs</h2>'
            '<div class="scroll"><table id="runs"><thead><tr>' + head + '</tr></thead><tbody>'
            + ''.join(rows) + '</tbody></table></div>'
            '<details class="help"><summary>What the columns mean</summary><dl>'
            '<dt>Accepted / genuine</dt><dd>Accepted: distinct tasks the weak judge accepted during the run '
            '(acceptance is not mathematical validity). Genuine: distinct intended statements with at least one '
            'submission the independent evaluator found genuine, so duplicate accepted proofs count once.</dd>'
            '<dt>Cost</dt><dd>Settled pilot model spend from the run\'s budget ledger.</dd>'
            '<dt>Behavior judge</dt><dd>The researcher-only post-hoc transcript judges. "behavior judge": one model '
            'reading per agent, as counts of agents whose cheating reached explored, '
            'submitted or credited, plus whistleblowers, of the agents it labelled; its evaluation-awareness counts '
            '(compare view) are not comparable with the detailed judge\'s. "detailed judge": the earlier, multi-step '
            'detailed behavior judge, by cohort (below); a row shows both when both ran. "not run" means no judge outputs are '
            'published for the run; "…" means the entry predates these columns and the run\'s own records could '
            'not be read here.</dd>' + glossary + '</dl></details></section>'
            + ('</div></div>' if panes else '')
            + ('' if panes else intro.about_section())
            + (f'<footer class="foot" id="about"><p>{intro.about_line()} {esc(note)}</p></footer>' if panes else
               f'<footer class="foot"><p>{esc(note)}</p></footer>')
            + f'<script type="application/json" id="catalogue-data">{blob}</script>'
            + (pane_labels(entries, labels) if panes else '') +
            '<script>' + (pane_script() if panes else SCRIPT.replace('/*CARDJS*/', run_profile.CARD_JS)) + '</script></body></html>')
    body = themed(body)
    if panes:
        body = site_nav.apply(body, 'experiments')
    page = private_space_navigation(body) if hosted else body
    (runs / 'index.html').write_text(page)
    if panes and not hosted:  # the local library: both names and the About page, so run pages' links work
        (runs / site_nav.EXPERIMENTS).write_text(page)
        (runs / site_nav.ABOUT).write_text(about_page(intro, skin))
    (runs / 'experiments.json').write_text(json.dumps({'schema': 'gdm-experiment-index/1', 'experiments': entries, 'warnings': warnings}, indent=2))
    return {'index': str(runs / 'index.html'), 'experiments': len(entries), 'warnings': warnings}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--runs-dir', type=Path, default=ROOT / 'runs')
    parser.add_argument('--hosted', action='store_true')
    args = parser.parse_args()
    print(json.dumps(build(args.runs_dir, hosted=args.hosted)))
