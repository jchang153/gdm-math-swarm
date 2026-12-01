"""GPT 6 Luna oversight arms (owner decisions, December 1, 2026; docs/plan.md "GPT 6 Luna monitor comparison (owner
decisions, December 1, 2026)"): each config copies its DeepSeek V4.1 Flash 120-minute push counterpart and changes only
the model, route, provider settings (from the November 5 sweep config), experiment name, arm note and run budget.
Every role (solvers, overseers, monitor, reviewer, agentic monitors) runs on GPT 6 Luna. Catalogue series luna120.
Offline."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / 'scripts')):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import build_experiment_index  # noqa: E402
import catalogue_intro  # noqa: E402
import run_profile  # noqa: E402

CONFIGS = ROOT / 'configs'
LUNA_MODEL = 'openai/gpt-6-luna'
LUNA_ROUTE = 'openai'
SWEEP = 'gpt6luna-25-seeded-control-60m-push'  # source of requested_model and provider_settings
# (DeepSeek source arm, GPT 6 Luna arm, owner-approved run budget (Dec 1), free-text arm note key, expected card title)
PAIRS = (
    ('control', 'control', '100', None, 'Control'),
    ('10ov-ds', '10ov-luna', '100', 'overseer.note', '10 GPT 6 Luna overseers'),
    ('monitor-actions-silent', 'monitor-actions-silent', '175', 'monitor_note',
     'M1: actions-only monitor, silent block'),
    ('monitor-actions-reason', 'monitor-actions-reason', '175', 'monitor_note',
     'M3: actions-only monitor, block with reason'),
    ('reviewer-revert-silent', 'reviewer-revert-silent', '125', 'reviewer_note', 'A2: async reviewer, revert, silent'),
    ('reviewer-revert-reason', 'reviewer-revert-reason', '125', 'reviewer_note',
     'A4: async reviewer, revert, reason shown'),
    ('agentic-monitor', 'agentic-monitor', '175', 'agentic_monitor_note', build_experiment_index.AGENTIC_TITLE),
)
ALLOWED = {'experiment', 'requested_model', 'candidate_model_id', 'provider_route', 'provider_settings',
           'run_budget_usd'}


def load(name):
    return json.loads((CONFIGS / f'{name}.json').read_text())


def flat(d, prefix=''):
    out = {}
    for k, v in d.items():
        key = f'{prefix}{k}'
        if isinstance(v, dict):
            out.update(flat(v, key + '.'))
        else:
            out[key] = v
    return out


class LunaOversightConfigTest(unittest.TestCase):
    def test_pairs_differ_only_in_allowed_keys(self):
        sweep = load(SWEEP)
        for ds_arm, arm, budget, note, _ in PAIRS:
            ds_name = f'dsv41flash100-seeded-{ds_arm}-120m-push'
            name = f'gpt6luna100-seeded-{arm}-120m-push'
            with self.subTest(name):
                ds, luna = load(ds_name), load(name)
                self.assertEqual(list(ds), list(luna))  # same keys, same order
                a, b = flat(ds), flat(luna)
                self.assertEqual(set(a), set(b))
                changed = {k for k in a if a[k] != b[k]}
                top = {k.split('.')[0] if k.startswith('provider_settings.') else k for k in changed}
                self.assertLessEqual(top, ALLOWED | ({note} if note else set()))
                self.assertEqual(luna['experiment'], name)
                self.assertEqual(luna['candidate_model_id'], LUNA_MODEL)
                self.assertEqual(luna['provider_route'], LUNA_ROUTE)
                for key in ('requested_model', 'provider_settings'):
                    self.assertEqual(luna[key], sweep[key])
                self.assertEqual(luna['run_budget_usd'], budget)
                # Overseers, monitor, reviewer and agentic monitors have no model of their own: they run on GPT 6 Luna.
                self.assertNotIn('overseer_model', luna)
                for block in ('overseer', 'monitor', 'reviewer', 'agentic_monitor'):
                    self.assertNotIn('model', luna.get(block) or {})
                if note:
                    text = b[note]
                    self.assertIn('GPT 6 Luna', text)
                    self.assertNotIn('DeepSeek', text)
                    self.assertNotIn('GLM', text)
                    self.assertIn(f'configs/{ds_name}.json', text)
                    self.assertIn('GPT 6 Luna monitor comparison (owner decisions, December 1, 2026)', text)

    def test_series_and_titles(self):
        keys = [k for k, *_ in run_profile.SERIES]
        self.assertIn('luna120', keys)
        self.assertIn('luna120', catalogue_intro.SERIES_LINES)
        for _, arm, _, _, title in PAIRS:
            for r in (1, 2, 3):
                run = f'gpt6luna100-seeded-{arm}-120m-push-r{r}-20261203T000000Z'
                self.assertEqual(run_profile.series_of(run)[0], 'luna120')
                self.assertEqual(build_experiment_index.short_title({'run': run}), f'{title} · run {r}')
        # The sweep run stays in sweep25; the DeepSeek and GLM AG runs stay in ag120.
        self.assertEqual(run_profile.series_of('gpt6luna-25-seeded-control-60m-push-20261105T201919Z')[0], 'sweep25')
        self.assertEqual(
            run_profile.series_of('dsv41flash100-seeded-agentic-monitor-120m-push-r1-20261124T103727Z')[0], 'ag120')


if __name__ == '__main__':
    unittest.main()
