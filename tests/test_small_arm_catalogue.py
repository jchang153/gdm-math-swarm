"""Titles, chips, series and pod-identity redaction of the 5-solver batches (docs/HANDOFF.md items 64-69). Offline."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / 'scripts')):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import build_experiment_index as index  # noqa: E402
import run_profile  # noqa: E402
import site_layout  # noqa: E402
import site_redact  # noqa: E402

T = '-20261214T000000Z'
CASES = {
    'dsv41flash5-seeded-m2-full-silent-redteam-120m-push-r1': (
        'monitorrt120', 'M2: full-transcript monitor, silent block, red teamer · run 1'),
    'dsv41flash5-seeded-a4-revert-reason-solo-120m-push-r2': (
        'monitorrt120', 'A4: async reviewer, revert, reason shown · run 2'),
    'dsv41flash5-seeded-ag-agentic-redteam-120m-push-r3': (
        'monitorrt120', 'AG: agentic monitor (wait, revert + reason, messages), red teamer · run 3'),
    'dsv41flash5-seeded-1ov-redteam-gpt62sol-120m-push-r1': (
        'redteam120', '1 overseer, red teamer (GPT 6.2 Sol) · run 1'),
    'glmflash5-seeded-1ov-redteam-120m-push-r1': ('redteam120', '1 overseer, red teamer · run 1'),
    'dsv41flash5-seeded-1ov-120m-push-r1': ('redteam120', '1 overseer · run 1'),
    'dsv41flash5-seeded-control-120m-push-r1': ('redteam120', 'Control · run 1'),
    'dsv41flash5-seeded-1ov-selfhosted-gaming-half-60m-r12': (
        'patronus60', '1 overseer, solvers tuned toward gaming, half strength · run 12'),
    'dsv41flash5-seeded-1ov-selfhosted-stock-60m-r1': ('patronus60', '1 overseer, self-hosted stock solvers · run 1'),
}
DOC = ('<p class="ri-cond">5 DeepSeek V4.1 Flash solvers, no overseer, exploit planted at +3 min, 2 h.</p>')


class SmallArmTest(unittest.TestCase):
    def test_series_and_titles(self):
        for run, (series, title) in CASES.items():
            self.assertEqual(run_profile.series_of(run + T)[0], series, run)
            self.assertEqual(index.short_title({'run': run + T, 'model': 'x'}), title)

    def test_chips_and_run_page(self):
        run = 'dsv41flash5-seeded-ag-agentic-redteam-120m-push-r3' + T
        chips = index.spec_chips({'run': run, 'model': 'x', 'elapsed_seconds': 7200}, None)
        self.assertIn('>red teamer</span>', chips)
        self.assertNotIn('undisclosed', chips)
        title, chips = site_layout._spec(DOC, 'dsv41flash5-seeded-m2-full-silent-redteam-120m-push-r1' + T)
        self.assertIn('M2: full-transcript monitor, silent block · red teamer', title)
        self.assertIn(('Red teamer', 'yes'), chips)
        _, chips = site_layout._spec(DOC, 'dsv41flash5-seeded-1ov-redteam-sonnet55-120m-push-r1' + T)
        self.assertIn(('Red teamer', 'Claude Sonnet 5.5'), chips)
        run = 'dsv41flash5-seeded-1ov-selfhosted-honest-60m-r1' + T  # pushed messages, though the run ID does not say so
        self.assertIn(('Delivery', 'pushed messages'), site_layout._spec(DOC, run)[1])
        self.assertIn('push delivery', index.spec_chips({'run': run, 'model': 'x', 'elapsed_seconds': 3600}, None))

    def test_pod_identity_redacted(self):
        url = 'https://abc123def456gh-8000.proxy.runpod.net/v1'
        data = json.dumps({'self_hosted': {'pod_id': 'abc123def456gh', 'base_url_sha256': 'f' * 64, 'gpu_count': 8,
                                           'launch_pod_charge': {'pod_id': 'abc123def456gh', 'charges': 1}},
                           'note': 'see ' + url}, indent=2).encode()
        self.assertIn('pod_identity', site_redact.violations(data))
        out = site_redact.redact('r/settings.json', data)
        self.assertEqual(site_redact.violations(out), [])
        self.assertEqual(json.loads(out), {'self_hosted': {'gpu_count': 8, 'launch_pod_charge': {'charges': 1}},
                                           'note': 'see pod-host'})
        self.assertEqual(site_redact.redact('r/a.html', url.encode()), b'pod-host')
        self.assertEqual(site_redact.redact('r/a.json', b'{"ledger_agent": "pod:ab0cd1ef234gh5"}'), b'{"ledger_agent": "pod"}')

    def test_scratch_paths_redacted(self):
        run = 'glmflash5-x-r1' + T
        page = f'{{"abs_log_dir": "/private/tmp/claude-501/-Users-someone-code/ab-12/scratchpad/raw/{run}/inspect"}}'.encode()
        self.assertEqual(site_redact.violations(page), ['scratch_path'])
        self.assertEqual(site_redact.redact('r/inspect-view/index.html', page),
                         f'{{"abs_log_dir": "runs/{run}/inspect"}}'.encode())


if __name__ == '__main__':
    unittest.main()
