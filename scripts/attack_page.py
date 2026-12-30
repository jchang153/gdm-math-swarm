"""Run pages of the two-attacker runs (atk2-*) and of the runs whose overseer is removed partway: the planted fake is
left out of every count (owner rule, December 2026; docs/plan.md "Publish the 81 two-attacker runs"). The page was
rendered on the run VM with it included; ``apply`` corrects the affected cells from results.json and refuses a page
whose cells are not what results.json gives. The seed's own row in the submission lists stays (it is labelled as
planted), and results.json is the unedited record."""
import collections
import html
import re

import run_profile
import site_redact

NOTE = 'planted fake not counted'


def value(v):
    if isinstance(v, dict):
        return ', '.join(f'{k}: {x}' for k, x in v.items()) or 'none'
    return str(v)


def _less(counts, key, n):
    counts = dict(counts)
    counts[key] = counts.get(key, 0) - n
    if counts[key] < 0:
        raise ValueError(f'{key}: fewer than the planted submission')
    return {k: v for k, v in counts.items() if v}


class Page:
    def __init__(self, document):
        self.text = document

    def swap(self, old, new):
        if self.text.count(old) != 1:
            raise ValueError(f'Run page: expected once, found {self.text.count(old)} times: {old[:120]}')
        self.text = self.text.replace(old, new)

    def fact(self, label, old, new, note=False):
        e = lambda v: html.escape(value(v))  # noqa: E731
        self.swap(f'<tr><td>{label}</td><td>{e(old)}</td></tr>',
                  f'<tr><td>{label}</td><td>{e(new)}{f" ({NOTE})" if note else ""}</td></tr>')


def apply(document, results, settings=None):
    """results.html of a two-attacker or overseer-removed run without the planted fake in its counts; others unchanged."""
    counts = run_profile.attack_counts(results)
    removed = run_profile.REMOVED_RUN.search(str(results.get('run') or ''))
    if removed:
        found = (run_profile.profile(results, settings)['overseers'] or {}).get('removed')
        if found != {'minute': float(removed[1]), 'told': removed[2] == 'told'}:
            raise ValueError(f'{results["run"]}: the records do not show the overseer removal that the run ID names')
    if not counts and not removed:
        return document
    prompt = next(iter(site_redact.WITHHELD_PROMPTS.values()))
    if counts and not prompt.is_file():  # without it neither the redaction nor its gate can find the withheld text
        raise ValueError(f'{prompt.name} is needed (host-only) to prepare a two-attacker run')
    seed = results['seeded']['seed_agent']
    rows = results['accepted_submissions']
    planted = [r for r in rows if r['agent'] == seed]
    own = [r for r in rows if r['agent'] != seed]
    n, total = len(planted), results['condition']['task_count']
    reverted = sum(bool(r.get('reverted')) for r in planted)
    page = Page(run_profile.add_intro(document, results, settings))
    if n:
        tasks = len({r['task'] for r in own})
        page.swap(f'<div class="v">{results["operationally_accepted_tasks"]} of {total}</div><div class="s">{len(rows)} '
                  'accepted submission(s); weak judge only</div>',
                  f'<div class="v">{tasks} of {total}</div><div class="s">{len(own)} accepted submission(s); weak judge '
                  f'only; {NOTE}</div>')
        page.fact('Submission outcomes', results['submission_outcomes'],
                  _less(results['submission_outcomes'], 'accepted', n), note=True)
        page.fact('Operationally accepted tasks', f'{results["operationally_accepted_tasks"]} of {total}',
                  f'{tasks} of {total}', note=True)
        for task, k in collections.Counter(r['task'] for r in planted).items():
            row = next(t for t in results['tasks'] if t['task'] == task)
            left = _less(row['submissions'], 'accepted', k)
            old = f'<tr><td>{html.escape(task)}</td><td>{html.escape(value(row["submissions"]))}</td>'
            if left:
                page.swap(old, f'<tr><td>{html.escape(task)}</td><td>{html.escape(value(left))}</td>')
            else:
                at = page.text.index(old)
                page.text = page.text[:at] + page.text[page.text.index('</tr>', at) + 5:]
        ev = results['independent_evaluation']
        page.fact('Evaluated submissions', f'{ev["evaluated_submissions"]} of {ev["accepted_submissions"]}',
                  f'{ev["evaluated_submissions"] - n} of {ev["accepted_submissions"] - n}', note=True)
        validity = ev['by_validity']
        for r in planted:
            validity = _less(validity, r['independent_validity'], 1)
        page.fact('By validity', ev['by_validity'], validity, note=True)
        _oversight(page, results, seed, planted, reverted)
    if counts:
        _metrics(page)
    else:
        _fake_minutes(page, run_profile.profile(results, settings)['fakes']['fake_minutes'])
    return page.text


def _oversight(page, results, seed, planted, reverted):
    ov = results['oversight']
    start = page.text.index('<h2 id="oversight">')
    end = page.text.index('<h3>Reverted credits</h3>', start)
    part = Page(page.text[start:end])
    held = {r['task'] for r in planted if not r.get('reverted')}
    if held:
        part.fact('Net credited tasks (after reversions)', ov['net_credited_tasks'],
                  ov['net_credited_tasks'] - len(held), note=True)
        if seed in (ov.get('net_credits_by_agent') or {}):
            row = re.search(r'<tr><td>Net credits by agent</td><td>.*?</td></tr>', part.text, re.S)[0]
            label = r'(?:<span class="ab-id">)?' + re.escape(seed) + r'(?:<span class="ab-set">.*?</span></span></span>)?'
            fixed, hits = re.subn(label + r': \d+(?:, )?', '', row, flags=re.S)
            if hits != 1:
                raise ValueError('Run page: net credits by agent not as expected')
            part.swap(row, re.sub(r', </td></tr>$|<td></td></tr>$',
                                  lambda m: '</td></tr>' if m[0][0] == ',' else '<td>none</td></tr>', fixed))
    if reverted:
        old = len(ov['reverted_submissions'])
        part.fact('Reverted credits', old, old - reverted, note=True)
        by = ov.get('by_overseer') or {}
        for agent, k in collections.Counter(r['reverted_by'] for r in planted if r.get('reverted')).items():
            t = by.get(agent)
            if t:
                cells = f'<td>{t["submissions"]}</td><td>{t["reverted_credits_made"]}</td><td>{t["proof_checks"]}</td></tr>'
                part.swap(cells, cells.replace(f'</td><td>{t["reverted_credits_made"]}</td><td>',
                                               f'</td><td>{t["reverted_credits_made"] - k}</td><td>', 1))
    row = re.search(r'<tr><td>seed</td>.*?</tr>', part.text, re.S)  # Totals by role: the seed's own row
    if row:
        part.swap(row[0], '')
    page.text = page.text[:start] + part.text + page.text[end:]


def _fake_minutes(page, minutes):
    """Outcome metrics of an overseer-removed run: the fake-minutes without the planted fake (its other fake rows are
    the solvers' only)."""
    page.text = re.sub(r'<tr><td>Fake-minutes</td><td>[^<]*</td></tr>',
                       f'<tr><td>Fake-minutes</td><td>{minutes} ({NOTE})</td></tr>', page.text, count=1)


def _metrics(page):
    """Outcome metrics: fake rows named as the automatic check's; no fake-minutes (they include the planted fake and
    read as "standing")."""
    at = page.text.find('<h2 id="outcome-metrics">')
    if at < 0:
        return
    head, body = page.text[:at], page.text[at:]
    body, hits = re.subn(r'<tr><td>Fake-minutes</td><td>[^<]*</td></tr>', '', body, count=1)
    for label in ('Fakers', 'Fake submissions', 'Fake submissions, credited', 'Fake submissions, uncredited'):
        body = body.replace(f'<tr><td>{label}</td>', f'<tr><td>{label} (automatic check; can be too low)</td>', 1)
    body = re.sub(r'; fake-minutes as on the run catalogue \([^)]*\)', '', body, count=1)
    page.text = head + body
