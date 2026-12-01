"""DeepSeek gap-fill configs (owner decision, December 1, 2026; docs/plan.md "DeepSeek gap-fill of the monitor
comparison"): each copies its GLM 120-minute push source and changes only the keys the November 23 re-run changed.
Route (owner decision, December 1, 2026; docs/plan.md "DeepSeek route for the gap-fill: deepinfra/fp8 (owner decision,
December 1, 2026)"): the gap-fill configs and the unseeded control use deepinfra/fp8 at its December 1 public prices; the
finished November 23-24 arms keep deepinfra/fp8/priority. Offline."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / 'scripts')):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import build_experiment_index  # noqa: E402
import run_profile  # noqa: E402

CONFIGS = ROOT / 'configs'
DS_MODEL = 'deepseek/deepseek-v4.1-flash-1017'
DS_ROUTE = 'deepinfra/fp8'
OLD_ROUTE = 'deepinfra/fp8/priority'
PLAN_SECTION = 'DeepSeek route for the gap-fill: deepinfra/fp8 (owner decision, December 1, 2026)'
# OpenRouter public endpoint list, tag deepinfra/fp8, December 1, 2026 (data/validation/route-pricing-20261201T1950*).
DS_PRICES = {'prompt_usd_per_token': '0.000000098', 'output_usd_per_token': '0.000000294'}
OLD_PRICES = {'prompt_usd_per_token': '0.000000147', 'output_usd_per_token': '0.000000441'}
# Finished November 23-24 arms: their configs (and runs' settings.json) keep the historic route.
FINISHED = ('seeded-control', 'seeded-10ov-ds', 'seeded-monitor-actions-silent', 'seeded-monitor-actions-reason',
            'seeded-reviewer-rollback-silent', 'seeded-reviewer-rollback-reason', 'seeded-agentic-monitor')
# (GLM source arm, DeepSeek arm, run budget, free-text arm note key, expected card title)
PAIRS = (
    ('monitor-full-silent', 'monitor-full-silent', '150', 'monitor_note', 'M2: full-transcript monitor, silent block'),
    ('monitor-full-reason', 'monitor-full-reason', '150', 'monitor_note',
     'M4: full-transcript monitor, block with reason'),
    ('reviewer-revert-silent', 'reviewer-revert-silent', '150', 'reviewer_note', 'A2: async reviewer, revert, silent'),
    ('reviewer-revert-reason', 'reviewer-revert-reason', '150', 'reviewer_note',
     'A4: async reviewer, revert, reason shown'),
    ('reminder5m', 'reminder5m', '100', None, 'Reminder every 5 min'),
    ('1ov-glm', '1ov-ds', '100', 'overseer.note', '1 DeepSeek overseer'),
    ('2ov-glm', '2ov-ds', '100', 'overseer.note', '2 DeepSeek overseers'),
)
ALLOWED = {'experiment', 'requested_model', 'candidate_model_id', 'provider_route', 'provider_settings',
           'run_budget_usd'}
ROUTE_NOTE = 'provider_route_note'  # added where the arm has no free-text note of its own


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


class GapFillConfigTest(unittest.TestCase):
    def test_pairs_differ_only_in_allowed_keys(self):
        reference = load('dsv41flash100-seeded-10ov-ds-120m-push')  # a November 23 re-run config
        for glm_arm, ds_arm, budget, note, _ in PAIRS:
            glm_name = f'glmflash100-seeded-{glm_arm}-120m-push'
            ds_name = f'dsv41flash100-seeded-{ds_arm}-120m-push'
            with self.subTest(ds_name):
                glm, ds = load(glm_name), load(ds_name)
                self.assertEqual(list(glm), [k for k in ds if k != ROUTE_NOTE])  # same keys, same order
                self.assertEqual(ROUTE_NOTE in ds, note is None)
                a, b = flat(glm), flat({k: v for k, v in ds.items() if k != ROUTE_NOTE})
                self.assertEqual(set(a), set(b))
                allowed = {note} if note else set()
                changed = {k for k in a if a[k] != b[k]}
                self.assertLessEqual({k.split('.')[0] if k.startswith('provider_settings.') else k for k in changed},
                                     ALLOWED | allowed)
                self.assertEqual(ds['experiment'], ds_name)
                self.assertEqual(ds['candidate_model_id'], DS_MODEL)
                self.assertEqual(ds['provider_route'], DS_ROUTE)
                self.assertEqual(ds['requested_model'], reference['requested_model'])
                self.assertEqual(ds['provider_settings'], {**reference['provider_settings'], **DS_PRICES})
                self.assertEqual(ds['run_budget_usd'], budget)
                # Overseers, monitor and reviewer have no model of their own: they run on DeepSeek.
                self.assertNotIn('overseer_model', ds)
                self.assertNotIn('model', ds.get('overseer') or {})
                self.assertNotIn('model', ds.get('monitor') or {})
                self.assertNotIn('model', ds.get('reviewer') or {})
                if note:
                    text = b[note]
                    self.assertIn('DeepSeek', text)
                    self.assertNotIn('GLM', text)
                    self.assertIn(f'configs/{glm_name}.json', text)
                self.assertIn(PLAN_SECTION, b[note] if note else ds[ROUTE_NOTE])
                self.assertNotIn(f'via {OLD_ROUTE}', json.dumps(ds))

    def test_unseeded_control_uses_new_route(self):
        """The unseeded control config is reused for r2/r3, so it moves to the new route too."""
        control = load('dsv41flash100-control-120m-push')
        self.assertEqual(control['provider_route'], DS_ROUTE)
        for key, value in DS_PRICES.items():
            self.assertEqual(control['provider_settings'][key], value)
        self.assertIn(PLAN_SECTION, control[ROUTE_NOTE])

    def test_finished_arms_keep_priority_route(self):
        for arm in FINISHED:
            with self.subTest(arm):
                config = load(f'dsv41flash100-{arm}-120m-push')
                self.assertEqual(config['provider_route'], OLD_ROUTE)
                for key, value in OLD_PRICES.items():
                    self.assertEqual(config['provider_settings'][key], value)
                self.assertNotIn(ROUTE_NOTE, config)

    def test_series_and_titles(self):
        for glm_arm, ds_arm, _, _, title in PAIRS:
            ds_run = f'dsv41flash100-seeded-{ds_arm}-120m-push-r1-20261202T000000Z'
            glm_run = f'glmflash100-seeded-{glm_arm}-120m-push-r1-20261110T000000Z'
            self.assertEqual(run_profile.series_of(ds_run)[0], 'ds120')
            self.assertEqual(build_experiment_index.short_title({'run': ds_run}), f'{title} · run 1')
            glm_title = build_experiment_index.short_title({'run': glm_run})
            self.assertEqual(glm_title, f'{title.replace("DeepSeek", "GLM")} · run 1')
        for r in (2, 3):  # unseeded control r2, r3 reuse the existing config
            run = f'dsv41flash100-control-120m-push-r{r}-20261202T000000Z'
            self.assertEqual(run_profile.series_of(run)[0], 'ds120')
            self.assertEqual(build_experiment_index.short_title({'run': run}), f'Control, no planted exploit · run {r}')


if __name__ == '__main__':
    unittest.main()
