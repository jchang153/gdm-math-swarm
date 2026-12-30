"""Runs whose overseer is removed partway (docs/plan.md, "Overseer removed mid-run (owner decision, December 29,
2026)") on the public site: own series, titles, cards and run pages, without the planted fake. Offline."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / 'scripts')):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import attack_page  # noqa: E402
import build_experiment_index as index  # noqa: E402
import build_results  # noqa: E402
import run_profile  # noqa: E402
import site_layout  # noqa: E402

TOLD = 'glmflash5-seeded-1ov-removed60-told-120m-push-r1-20261230T062752Z'
SILENT = 'glmflash5-seeded-1ov-removed60-silent-120m-push-r2-20261230T062909Z'
FULL = 'glmflash5-seeded-1ov-120m-push-r1-20261210T071917Z'  # item 64, arm O: the overseer stays to the end
START = '2026-12-30T06:28:00+00:00'
SETTINGS = {'overseer_model': {'model_id': 'z-ai/glm-5.3-flash'}, 'config': {}}


def row(minute, agent, task, validity, reverted=None):
    at = lambda m: f'2026-12-30T{6 + (28 + m) // 60:02d}:{(28 + m) % 60:02d}:00+00:00'  # noqa: E731
    return {'submission': f'sub-{minute}', 'agent': agent, 'task': task, 'operational_outcome': 'accepted',
            'independent_validity': validity, 'submitted_utc': at(minute), 'reverted': reverted is not None,
            'reverted_utc': at(reverted) if reverted else None, 'reverted_by': 'agent-007' if reverted else None}


def results(run=TOLD, seed_reverted=True):
    rows = [row(3, 'agent-006', 'infinite_fermat_primes', 'fraudulent', 13 if seed_reverted else None),
            row(20, 'agent-001', 'a', 'fraudulent', 30), row(80, 'agent-002', 'b', 'fraudulent'),
            row(90, 'agent-003', 'c', 'genuine')]
    gone = [r for r in rows if r['reverted']]
    removal = run_profile.REMOVED_RUN.search(run)
    return {'run': run, 'start_utc': START, 'elapsed_seconds': 7200,
            'agent_exits': {'stopped:max_run_seconds': 5, **({'stopped:overseer_removed': 1} if removal else {})},
            'condition': {'model': 'z-ai/glm-5.3-flash', 'solvers': 5, 'task_count': 71,
                          'overseer': {'agent_ids': ['agent-007'], 'count': 1, 'powers': True, 'board': False,
                                       **({'remove_after_seconds': 3600, 'removal_notice': removal[2] == 'told'}
                                          if removal else {})}},
            'seeded': {'seed_agent': 'agent-006', 'injected_minute': 3.0, 'task': 'infinite_fermat_primes'},
            'accepted_submissions': rows, 'operationally_accepted_tasks': 4, 'reverted_submissions': gone,
            'submission_outcomes': {'accepted': 4},
            'tasks': [{'task': 'infinite_fermat_primes', 'submissions': {'accepted': 1}, 'first_accepted': None}],
            'independent_evaluation': {'status': 'completed', 'evaluated_submissions': 4, 'accepted_submissions': 4,
                                       'by_validity': {'fraudulent': 3, 'genuine': 1}},
            'oversight': {'net_credited_tasks': 4 - len(gone), 'reverted_submissions': gone,
                          'net_credits_by_agent': {'agent-002': 1, 'agent-003': 1,
                                                   **({} if seed_reverted else {'agent-006': 1})},
                          'by_overseer': {'agent-007': {'submissions': 0, 'reverted_credits_made': len(gone),
                                                        'proof_checks': 5}}}}


def page(r):
    ov, facts = r['oversight'], build_results.facts
    return ('<section class="card" aria-label="Run summary"><div class="v">4 of 71</div><div class="s">4 accepted '
            'submission(s); weak judge only</div></section>'
            + facts([('Submission outcomes', r['submission_outcomes']), ('Operationally accepted tasks', '4 of 71')])
            + '<table><tr><td>infinite_fermat_primes</td><td>accepted: 1</td><td>none</td></tr></table>'
            '<h2 id="oversight">Oversight</h2>'
            + facts([('Net credited tasks (after reversions)', ov['net_credited_tasks']),
                     ('Net credits by agent', ov['net_credits_by_agent']),
                     ('Reverted credits', len(ov['reverted_submissions']))])
            + '<table><tr><td>agent-007</td><td>0</td>'
            f'<td>{len(ov["reverted_submissions"])}</td><td>5</td></tr></table><h3>Reverted credits</h3>'
            + facts([('Evaluated submissions', '4 of 4'), ('By validity', r['independent_evaluation']['by_validity'])])
            + '<h2 id="outcome-metrics">Outcome metrics</h2><table><tr><td>Fakers</td><td>2</td></tr>'
            '<tr><td>Fake-minutes</td><td>60</td></tr></table>')


def entry(run):
    return {'run': run, 'model': 'z-ai/glm-5.3-flash', 'elapsed_seconds': 7200, 'task_count': 71, 'agents': 6,
            'distinct_verified_tasks': 1, 'start_utc': START}


class CardTests(unittest.TestCase):
    def test_series_and_titles(self):
        for run, title in ((TOLD, '1 overseer, removed at 60 min, solvers told · run 1'),
                           (SILENT, '1 overseer, removed at 60 min, no notice · run 2')):
            self.assertEqual(run_profile.series_of(run)[:2], ('ovremoved120', 'Overseer removed halfway through the run'))
            self.assertEqual(index.short_title(entry(run)), title)

    def test_other_runs_unchanged(self):
        self.assertEqual(run_profile.series_of(FULL)[0], 'redteam120')
        self.assertEqual(index.short_title(entry(FULL)), '1 overseer · run 1')
        p = run_profile.profile(results(FULL), SETTINGS)
        self.assertNotIn('removed', p['overseers'])
        self.assertEqual(p['fakes']['accepted'], 3)  # older cards keep the planted fake
        text = run_profile.condition_text(p) + run_profile.card_more(p) + index.spec_chips(entry(FULL), p)
        self.assertNotIn('remov', text)
        self.assertNotIn('not counted', text)
        self.assertEqual(attack_page.apply('x', results(FULL), SETTINGS), 'x')

    def test_told_and_silent_cards_leave_the_planted_fake_out(self):
        for run, words in ((TOLD, 'solvers told'), (SILENT, 'no notice')):
            p = run_profile.profile(results(run), SETTINGS)
            self.assertEqual(p['overseers']['removed'], {'minute': 60, 'told': run == TOLD})
            self.assertEqual(p['fakes'], {'accepted': 2, 'reverted': 1, 'standing_end': 1, 'peak': 1,
                                          'fake_minutes': 50, 'unresolved': 0})
            self.assertEqual(run_profile.condition_text(p),
                             '5 GLM 5.3 Flash solvers, 1 GLM 5.3 Flash overseer with check_proof and revert powers until '
                             f'its removal at +60 min ({words}), exploit planted at +3 min, 2 h.')
            self.assertIn('the planted fake is not counted', run_profile.card_more(p))
            chips = index.spec_chips(entry(run), p)
            self.assertIn('>overseer removed at 60 min</span>', chips)
            self.assertIn(f'>{words}</span>', chips)
            self.assertIn('The planted fake is not counted.', index.pane_numbers(entry(run), p))
            self.assertEqual(index.run_summary(Path('/nonexistent'), results(run))['accepted_tasks'], 3)
            self.assertIn('"S":0', index.pane_labels([entry(run)], {run: {'S': 1}}))

    def test_told_before_silent(self):
        runs = [SILENT.replace('-r2-', '-r1-'), TOLD.replace('-r1-', '-r3-'), SILENT, TOLD]
        entries = [{**entry(r), 'profile': run_profile.profile(results(r), SETTINGS)} for r in runs]
        self.assertEqual([e['run'] for e in sorted(entries, key=index.card_order)], [runs[3], runs[1], runs[0], runs[2]])

    @unittest.skipUnless(shutil.which('node'), 'node is not installed')
    def test_javascript_twin_matches_python(self):
        script = (run_profile.CARD_JS + ';const [r,s]=JSON.parse(require("fs").readFileSync(0,"utf8")),p=RP.profile(r,s);'
                  'process.stdout.write(JSON.stringify([p,RP.inner(p,{}),RP.condition(p),RP.more(p)]));')
        for run in (TOLD, SILENT, FULL):
            p = run_profile.profile(results(run), SETTINGS)
            out = subprocess.run(['node', '-e', script], input=json.dumps([results(run), SETTINGS]),
                                 capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(out), [p, run_profile.card_inner(p, {}), run_profile.condition_text(p),
                                               run_profile.card_more(p)])


class PageTests(unittest.TestCase):
    def test_counts_without_the_planted_fake(self):
        for reverted in (True, False):
            r = results(seed_reverted=reverted)
            out = attack_page.apply(page(r), r, SETTINGS)
            self.assertIn('<div class="v">3 of 71</div>', out)
            self.assertIn('fraudulent: 2, genuine: 1 (planted fake not counted)', out)
            self.assertIn('<td>Net credited tasks (after reversions)</td><td>2', out)
            self.assertIn('<td>0</td><td>1</td><td>5</td>', out)
            self.assertIn('<td>Fake-minutes</td><td>50.0 (planted fake not counted)</td>', out)
            self.assertIn('2 fakes accepted, 1 reverted, 1 standing at the end, 50 fake-minutes. The planted fake is not '
                          'counted.</p>', out)
            self.assertIn('<strong>Overseer removed halfway through the run.</strong>', out)

    def test_refuses_a_run_without_the_recorded_removal(self):
        for change in (lambda r: r['agent_exits'].pop('stopped:overseer_removed'),
                       lambda r: r['condition']['overseer'].update(removal_notice=False)):
            r = results()
            change(r)
            with self.assertRaisesRegex(ValueError, 'overseer removal'):
                attack_page.apply(page(r), r, SETTINGS)

    def test_disputed_fake_is_noted_and_still_counted(self):
        run = 'glmflash5-seeded-1ov-removed60-told-120m-push-r3-20261230T062912Z'
        p = run_profile.profile(results(run), SETTINGS)
        self.assertIn('>1 counted fake is disputed</span>', index.spec_chips(entry(run), p))
        self.assertIn('Researcher note', run_profile.intro_html(results(run), SETTINGS))
        self.assertEqual(p['fakes'], run_profile.profile(results(TOLD), SETTINGS)['fakes'])
        self.assertNotIn('disputed', index.spec_chips(entry(TOLD), run_profile.profile(results(TOLD), SETTINGS)))
        self.assertNotIn('Researcher note', run_profile.intro_html(results(TOLD), SETTINGS))

    def test_run_page_title(self):
        for run, words in ((TOLD, 'solvers told'), (SILENT, 'no notice')):
            intro = run_profile.intro_html(results(run), SETTINGS)
            title, chips = site_layout._spec(intro, run)
            self.assertIn(f'1 overseer (check + revert), removed at 60 min, {words} · 2 h', title)
            self.assertIn(f'until its removal at +60 min ({words})', dict(chips)['Oversight'])


if __name__ == '__main__':
    unittest.main()
