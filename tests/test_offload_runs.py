"""scripts/offload_runs.py: what stays local, what never leaves, deterministic archives and repacking (offline)."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import offload_runs as o  # noqa: E402


class OffloadRules(unittest.TestCase):
    def test_run_core_stays_local(self):
        for path in ('conference/state.sqlite', 'evaluations/x.json', 'results.json', 'settings.json'):
            self.assertTrue(o.keep_locally('RUN', path, 1000), path)
        for path in ('runtime.jsonl', 'snapshots/a/b.txt', 'inspect/x.eval', 'resume/manifest.json'):
            self.assertFalse(o.keep_locally('RUN', path, 1000), path)
        self.assertFalse(o.keep_locally('RUN', 'big.json', 2 * o.SMALL))

    def test_never_uploaded(self):
        for path in ('a/.env', 'x/.credentials.json', 'budget-final.sqlite', 'budget-judge-ledger.sqlite',
                     'k/id_rsa', 'cert.pem', '.evaluate_run.lock', 'x/__pycache__/m.pyc', 'budget.sqlite'):
            self.assertIsNotNone(o.local_only(path), path)
        for path in ('conference/state.sqlite', 'runtime.jsonl', 'resume/agents/a/state.tar.gz'):
            self.assertIsNone(o.local_only(path), path)

    def test_archive_is_deterministic_and_repack_drops_key_members(self):
        with tempfile.TemporaryDirectory() as folder:
            unit = Path(folder) / 'unit'
            (unit / 'd').mkdir(parents=True)
            (unit / 'd' / 'a.txt').write_bytes(b'alpha')
            members = [('d/a.txt', hashlib.sha256(b'alpha').hexdigest(), 5)]
            o.build_archive(unit, members, Path(folder) / 'one.tar.gz')
            o.build_archive(unit, members, Path(folder) / 'two.tar.gz')
            self.assertEqual((Path(folder) / 'one.tar.gz').read_bytes(), (Path(folder) / 'two.tar.gz').read_bytes())
            source = Path(folder) / 'state.tar.gz'
            with tarfile.open(source, 'w:gz') as tar:
                for name, data in (('home/.agent/sessions/1.abc.key', b'k'), ('home/notes.md', b'n')):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            self.assertTrue(any('credential file name' in p for p in o.scan_members(source)))
            skipped = o.repack(source, Path(folder) / 'repacked.tar.gz')
            self.assertEqual(skipped, ['home/.agent/sessions/1.abc.key'])
            self.assertEqual(o.scan_members(Path(folder) / 'repacked.tar.gz'), [])

    def test_secret_scan_spans_chunks(self):
        key = b'sk-' + b'A' * 40
        data = b'x' * (o.CHUNK - 10) + b' ' + key + b' '
        self.assertTrue(o.scan_stream(io.BytesIO(data))[2])
        self.assertFalse(o.scan_stream(io.BytesIO(b'plain text'))[2])


class RunFixture(unittest.TestCase):
    """A temp runs/RUN with a core, an analysis output and OFFLOADED.json; a fake offload."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.runs = Path(self.folder.name) / 'runs'
        self.run = self.runs / 'RUN'
        (self.run / 'conference').mkdir(parents=True)
        (self.run / 'conference' / 'state.sqlite').write_bytes(b'c')
        (self.run / 'results.json').write_text('{}')
        (self.run / 'analysis' / 'storymap').mkdir(parents=True)
        (self.run / 'analysis' / 'storymap' / 'map.jsonl').write_bytes(b'x' * 100)
        (self.run / 'OFFLOADED.json').write_text('{"files": []}')
        self.calls = []
        self.env = os.environ.get('GDM_LOGS_DATASET')
        os.environ['GDM_LOGS_DATASET'] = 'org/logs'

    def tearDown(self):
        self.folder.cleanup()
        if self.env is None:
            os.environ.pop('GDM_LOGS_DATASET', None)
        else:
            os.environ['GDM_LOGS_DATASET'] = self.env

    def fake_offload(self, unit, **kwargs):
        self.calls.append((unit, kwargs['repo']))
        return {'unit': unit, 'commit': 'abc', 'freed_bytes': 100, 'offloaded': 1}

    def auto(self, **kwargs):
        return o.auto_offload(self.run, label='test', runs_root=self.runs, offload=self.fake_offload,
                              log=lambda m: None, **kwargs)


class AutoOffload(RunFixture):
    """Owner, November 3, 2026: offload after the judge, the story map and restore-and-run (offline fakes)."""

    def test_units_and_pending_bytes(self):
        self.assertEqual(o.unit_of(self.run, self.runs), 'RUN')
        self.assertEqual(o.unit_of(self.runs / 'phase-b' / 'X', self.runs), 'phase-b/X')
        self.assertIsNone(o.unit_of(self.run / 'analysis', self.runs))
        self.assertIsNone(o.unit_of(Path(self.folder.name), self.runs))
        self.assertEqual(o.pending_bytes('RUN', self.runs), 100)   # the core does not count
        self.assertEqual(o.all_units(self.runs), ['RUN'])
        (self.run / 'resume').mkdir()
        (self.run / 'resume' / 'state.tar.gz').write_bytes(b'k' * 10)   # kept local by the credential screen
        (self.run / 'OFFLOADED.json').write_text(json.dumps(
            {'files': [], 'excluded_by_screen': [{'path': 'resume/state.tar.gz', 'bytes': 10}]}))
        self.assertEqual(o.pending_bytes('RUN', self.runs), 100)

    def test_offloads_after_a_step(self):
        result = self.auto()
        self.assertEqual(result['status'], 'offloaded')
        self.assertEqual(self.calls, [('RUN', 'org/logs')])

    def test_skip_flag_and_missing_dataset_name(self):
        self.assertEqual(self.auto(skip=True)['status'], 'skipped')
        os.environ.pop('GDM_LOGS_DATASET')
        with mock.patch.object(o.hf_visibility, 'DATASET_REPO', 'HF-ORG/LOGS-DATASET'):
            self.assertEqual(self.auto()['status'], 'no_dataset')
        self.assertEqual(self.calls, [])

    def test_core_only_run_is_left_alone(self):
        (self.run / 'analysis' / 'storymap' / 'map.jsonl').unlink()
        self.assertEqual(self.auto()['status'], 'nothing_to_offload')
        self.assertEqual(o.all_units(self.runs), [])

    def test_deferred_while_another_step_holds_a_lease_and_stale_leases_vanish(self):
        with o.lease(self.run, 'story map'):
            result = self.auto()
            self.assertEqual(result['status'], 'deferred')
            self.assertEqual(o.all_units(self.runs), [])   # --all skips runs in use
        self.assertFalse((self.run / o.LEASE_DIR).exists())
        (self.run / o.LEASE_DIR).mkdir()
        (self.run / o.LEASE_DIR / 'dead.json').write_text(json.dumps(
            {'label': 'gone', 'pid': 2 ** 22 + 12345, 'host': o.socket.gethostname()}))
        self.assertEqual(o.live_leases(self.run), [])
        self.assertEqual(self.auto()['status'], 'offloaded')

    def test_failure_is_reported_not_raised(self):
        def broken(unit, **kwargs):
            raise ValueError('network down')
        result = o.auto_offload(self.run, label='t', runs_root=self.runs, offload=broken, log=lambda m: None)
        self.assertEqual(result['status'], 'failed')
        self.assertTrue((self.run / 'analysis' / 'storymap' / 'map.jsonl').exists())

    def test_restore_and_run(self):
        restored, ran = [], []
        args = argparse.Namespace(unit='RUN', prefix='inspect/', force=False, cache=None, no_offload=False,
                                  dest=None, run=['--', 'echo', 'hi'])
        with mock.patch.object(o, 'RUNS', self.runs), \
                mock.patch.object(o, 'restore', lambda *a: restored.append(a)), \
                mock.patch.object(o, 'auto_offload', lambda d, **k: self.calls.append((Path(d).name, k['skip']))):
            def runner(command):
                ran.append((command, o.live_leases(self.run)))
                return 7
            self.assertEqual(o.restore_and_run(args, runner=runner), 7)
            self.assertEqual(ran[0][0], ['echo', 'hi'])
            self.assertEqual(len(ran[0][1]), 1)   # the command runs under a lease
            self.assertEqual(self.calls, [('RUN', False)])   # then the run is offloaded again
            dest = Path(self.folder.name) / 'scratch'
            dest.mkdir()
            args.dest, args.run = str(dest), ['true']
            o.restore_and_run(args, runner=lambda c: 0)
            self.assertFalse(dest.exists())   # a scratch restore is deleted afterwards
            self.assertEqual(len(self.calls), 1)


class NothingLocalByDefault(RunFixture):
    """Owner decision, December 2, 2026: nothing local by default (restore refusal, drop_restored, fallbacks)."""

    def restored_run(self):
        """A run whose OFFLOADED.json lists inspect/a.eval and runtime.jsonl (restored here) and the core."""
        rows = []
        for path, data, kept in (('inspect/a.eval', b'eval', False), ('runtime.jsonl', b'rt', False),
                                 ('conference/state.sqlite', b'c', True)):
            (self.run / path).parent.mkdir(parents=True, exist_ok=True)
            (self.run / path).write_bytes(data)
            rows.append({'path': path, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                         'kept_locally': kept})
        (self.run / 'OFFLOADED.json').write_text(json.dumps({'files': rows}))

    def test_drop_restored_deletes_only_identical_non_kept_copies(self):
        self.restored_run()
        (self.run / 'runtime.jsonl').write_bytes(b'changed')   # differs from the archive: stays
        self.assertEqual(o.drop_restored(self.run, runs_root=self.runs, log=lambda m: None), 1)
        self.assertFalse((self.run / 'inspect').exists())   # emptied folder removed
        for kept in ('runtime.jsonl', 'conference/state.sqlite', 'results.json', 'OFFLOADED.json',
                     'analysis/storymap/map.jsonl'):
            self.assertTrue((self.run / kept).exists(), kept)
        with o.lease(self.run, 'other'):   # another step uses the run: left alone
            (self.run / 'inspect').mkdir()
            (self.run / 'inspect' / 'a.eval').write_bytes(b'eval')
            self.assertEqual(o.drop_restored(self.run, runs_root=self.runs, log=lambda m: None), 0)
        self.assertEqual(o.drop_restored(self.runs, runs_root=self.runs, log=lambda m: None), 0)   # not a unit

    def test_auto_offload_without_dataset_or_failing_drops_restored_copies(self):
        self.restored_run()
        os.environ.pop('GDM_LOGS_DATASET')
        with mock.patch.object(o.hf_visibility, 'DATASET_REPO', 'HF-ORG/LOGS-DATASET'):
            result = self.auto()
        self.assertEqual((result['status'], result['dropped']), ('no_dataset', 2))
        self.assertFalse((self.run / 'runtime.jsonl').exists())
        self.assertTrue((self.run / 'analysis' / 'storymap' / 'map.jsonl').exists())   # new output stays
        self.restored_run()
        os.environ['GDM_LOGS_DATASET'] = 'org/logs'

        def broken(unit, **kwargs):
            raise ValueError('network down')
        result = o.auto_offload(self.run, label='t', runs_root=self.runs, offload=broken, log=lambda m: None)
        self.assertEqual((result['status'], result['dropped']), ('failed', 2))
        with o.lease(self.run, 'other'):   # deferred: the last holder offloads; nothing dropped
            self.restored_run()
            self.assertEqual(self.auto()['status'], 'deferred')
        self.assertTrue((self.run / 'inspect' / 'a.eval').exists())

    def test_restore_refuses_in_place_without_dest_or_command(self):
        restored = []
        args = argparse.Namespace(unit='RUN', prefix='', force=False, cache=None, no_offload=False, dest=None,
                                  in_place=False, run=[])
        with mock.patch.object(o, 'RUNS', self.runs), mock.patch.object(o, 'restore', lambda *a: restored.append(a)):
            self.assertEqual(o.restore_and_run(args), 2)
            self.assertEqual(restored, [])
            gcs = argparse.Namespace(**vars(args), source='gcs', cleanup=False)
            self.assertEqual(o.restore_gcs_and_run(gcs, store=object(), runs_root=self.runs), 2)
            args.in_place = True   # the old behaviour, asked for explicitly
            self.assertEqual(o.restore_and_run(args), 0)
            self.assertEqual(len(restored), 1)
            args.in_place, args.dest = False, str(Path(self.folder.name) / 'scratch')
            self.assertEqual(o.restore_and_run(args), 0)
            self.assertEqual(len(restored), 2)

    def test_restore_command_failure_drops_restored_copies(self):
        args = argparse.Namespace(unit='RUN', prefix='', force=False, cache=None, no_offload=False, dest=None,
                                  in_place=False, run=['--', 'false'])

        def broken(command):
            raise RuntimeError('crashed')
        with mock.patch.object(o, 'RUNS', self.runs), mock.patch.object(o, 'restore', lambda *a: self.restored_run()):
            with self.assertRaises(RuntimeError):
                o.restore_and_run(args, runner=broken)
        self.assertFalse((self.run / 'inspect').exists())
        self.assertTrue((self.run / 'conference' / 'state.sqlite').exists())

    def test_restore_deletes_its_own_download_cache(self):
        self.restored_run()
        seen = []

        def objects(repo, manifest, by_object, unit_dir, cache):
            (cache / '.cache' / 'huggingface').mkdir(parents=True)
            seen.append(cache)
            return 0
        with mock.patch.object(o, 'RUNS', self.runs), mock.patch.object(o, '_restore_objects', objects):
            (self.run / 'OFFLOADED.json').write_text(json.dumps({'files': [], 'dataset_commit': 'abc'}))
            o.restore('RUN')
            mine = Path(self.folder.name) / 'mine'
            mine.mkdir()
            o.restore('RUN', cache=str(mine))
        self.assertFalse(seen[0].exists())
        self.assertTrue(mine.exists())   # a cache passed in is the caller's


class DuplicatePurgeRestore(unittest.TestCase):
    """Restore after the December 7, 2026 duplicate purge: archive objects gone from the dataset head are rebuilt
    from the identical copies at the head (the file at its own path, or the run's root snapshots.tar.gz), each
    checked by SHA-256; anything the copies cannot supply still comes from the recorded commit."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = {'old': {}, 'head': {}}   # revision -> {dataset path: bytes}
        self.fetched = []

    def archive(self, members):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode='w:gz') as tar:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return raw.getvalue()

    def download(self, repo, path, repo_type=None, revision=None, local_dir=None):
        self.fetched.append((revision, path))
        target = Path(local_dir) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.store[revision][path])
        return str(target)

    def head(self):
        rows = {}
        for path, data in self.store['head'].items():
            lfs = hashlib.sha256(data).hexdigest() if path.endswith('.tar.gz') else None
            rows[path] = (len(data), lfs, 'blob')
        return 'head', rows

    def row(self, path, data, dataset_path, member=True):
        return {'path': path, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                'dataset_path': dataset_path, **({'archive_member': path} if member else {})}

    def restore(self, rows):
        manifest = {'unit': 'RUN', 'dataset_commit': 'old', 'files': rows}
        by_object = {}
        for row in rows:
            by_object.setdefault(row['dataset_path'], []).append(row)
        dest = Path(self.folder.name) / 'dest'
        with mock.patch('huggingface_hub.hf_hub_download', self.download), \
                mock.patch.object(o, '_dataset_head', lambda repo, unit: self.head()):
            count = o._restore_objects('repo', manifest, by_object, dest, Path(self.folder.name) / 'cache')
        return count, dest

    def test_removed_archives_come_from_the_copies_at_the_head(self):
        snap, agent, log = b'snapshot bytes', b'{"agent": 1}', b'inspect log'
        snapshots = self.archive({'snapshots/a/b.txt': snap})
        self.store['head'].update({
            'RUN/snapshots.tar.gz': snapshots,
            'RUN/snapshots.manifest.json': json.dumps({'archive_sha256': hashlib.sha256(snapshots).hexdigest(),
                                                       'files': {'snapshots/a/b.txt': {
                                                           'bytes': len(snap),
                                                           'sha256': hashlib.sha256(snap).hexdigest()}}}).encode(),
            'RUN/resume/agents/agent-001/agent.json': agent,
            'RUN/inspect/x.eval': log})
        self.store['old']['RUN/inspect/x.eval'] = log
        rows = [self.row('snapshots/a/b.txt', snap, 'RUN/upload-X/snapshots.tar.gz'),
                self.row('resume/agents/agent-001/agent.json', agent, 'RUN/upload-X/resume.tar.gz'),
                self.row('inspect/x.eval', log, 'RUN/inspect/x.eval', member=False)]
        count, dest = self.restore(rows)
        self.assertEqual(count, 3)
        self.assertEqual((dest / 'snapshots/a/b.txt').read_bytes(), snap)
        self.assertEqual((dest / 'resume/agents/agent-001/agent.json').read_bytes(), agent)
        self.assertEqual((dest / 'inspect/x.eval').read_bytes(), log)
        self.assertNotIn('RUN/upload-X/snapshots.tar.gz', [p for _, p in self.fetched])
        self.assertNotIn('RUN/upload-X/resume.tar.gz', [p for _, p in self.fetched])
        self.assertIn(('old', 'RUN/inspect/x.eval'), self.fetched)   # present at the head: the recorded commit

    def test_a_copy_with_other_bytes_is_not_used(self):
        agent = b'{"agent": 1}'
        self.store['head']['RUN/resume/agents/agent-001/agent.json'] = b'{"agent": 2}'
        self.store['old']['RUN/upload-X/resume.tar.gz'] = self.archive({'resume/agents/agent-001/agent.json': agent})
        count, dest = self.restore([self.row('resume/agents/agent-001/agent.json', agent,
                                             'RUN/upload-X/resume.tar.gz')])
        self.assertEqual(count, 1)
        self.assertEqual((dest / 'resume/agents/agent-001/agent.json').read_bytes(), agent)
        self.assertIn(('old', 'RUN/upload-X/resume.tar.gz'), self.fetched)


class StoryMapWrapper(unittest.TestCase):
    def test_steps_then_offload_and_no_offload(self):
        import run_storymap
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder) / 'runs'
            run = runs / 'RUN'
            run.mkdir(parents=True)
            order = []

            def step(name, code=0):
                def call(argv):
                    order.append((name, list(argv)))
                    return code
                return call
            steps = {'restore': lambda d, log: order.append(('restore', [])), 'extract': step('extract'),
                     'pipeline': step('pipeline'), 'validate': step('validate'), 'view': step('view')}
            offloads = []
            with mock.patch.object(o, 'RUNS', runs), \
                    mock.patch.object(o, 'auto_offload', lambda d, **k: offloads.append(k['skip'])):
                self.assertEqual(run_storymap.main(['--run-dir', str(run), '--run-limit', '75'], steps=steps), 0)
                self.assertEqual([n for n, _ in order], ['restore', 'extract', 'pipeline', 'validate', 'view'])
                self.assertIn('--run-limit', order[2][1])
                self.assertEqual(offloads, [False])
                steps['pipeline'] = step('pipeline', 3)   # stopped: not offloaded
                self.assertEqual(run_storymap.main(['--run-dir', str(run)], steps=steps), 3)
                self.assertEqual(offloads, [False])
                steps['pipeline'] = step('pipeline')
                run_storymap.main(['--run-dir', str(run), '--no-offload'], steps=steps)
                self.assertEqual(offloads, [False, True])

    def test_failure_drops_restored_inputs(self):
        import run_storymap
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder) / 'runs'
            run = runs / 'RUN'
            run.mkdir(parents=True)
            dropped, offloads = [], []

            def boom(argv):
                raise RuntimeError('pipeline crashed')
            steps = {'restore': lambda d, log: None, 'extract': lambda a: 0, 'pipeline': lambda a: 3,
                     'validate': lambda a: 0, 'view': lambda a: 0}
            with mock.patch.object(o, 'RUNS', runs), \
                    mock.patch.object(o, 'drop_restored', lambda d, **k: dropped.append(o.live_leases(d))), \
                    mock.patch.object(o, 'auto_offload', lambda d, **k: offloads.append(k['skip'])):
                self.assertEqual(run_storymap.main(['--run-dir', str(run)], steps=steps), 3)
                self.assertEqual((dropped, offloads), ([[]], []))   # after the lease is released; no offload
                steps['pipeline'] = boom
                with self.assertRaises(RuntimeError):
                    run_storymap.main(['--run-dir', str(run)], steps=steps)
                self.assertEqual(len(dropped), 2)
                run_storymap.main(['--run-dir', str(run), '--no-offload'], steps=dict(steps, pipeline=lambda a: 3))
                self.assertEqual(len(dropped), 2)   # --no-offload keeps everything
                steps['pipeline'] = lambda a: 0
                self.assertEqual(run_storymap.main(['--run-dir', str(run)], steps=steps), 0)
                self.assertEqual((len(dropped), offloads), (2, [False]))   # success: auto_offload only


class JudgeFlag(unittest.TestCase):
    def test_simple_judge_offloads_by_default(self):
        import run_simple_judge
        self.assertFalse(run_simple_judge.parse_args(['--run-dir', 'runs/X']).no_offload)
        self.assertTrue(run_simple_judge.parse_args(['--run-dir', 'runs/X', '--no-offload']).no_offload)

    def test_simple_judge_failure_drops_restored_copies(self):
        import run_simple_judge
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder) / 'runs'
            run = runs / 'RUN'
            run.mkdir(parents=True)
            dropped, offloads = [], []
            outcome = {'code': 1}

            def fake_run(args, run_dir, out_dir, log):
                if outcome['code'] is None:
                    raise RuntimeError('judge crashed')
                return outcome['code']
            with mock.patch.object(o, 'RUNS', runs), mock.patch.object(run_simple_judge, '_run', fake_run), \
                    mock.patch.object(o, 'drop_restored', lambda d, **k: dropped.append(o.live_leases(d))), \
                    mock.patch.object(o, 'auto_offload', lambda d, **k: offloads.append(k['skip'])):
                argv = ['--run-dir', str(run), '--output-dir', str(Path(folder) / 'out')]
                self.assertEqual(run_simple_judge.main(argv), 1)
                self.assertEqual((dropped, offloads), ([[]], []))
                outcome['code'] = None
                with self.assertRaises(RuntimeError):
                    run_simple_judge.main(argv)
                self.assertEqual(len(dropped), 2)
                outcome['code'] = 1
                run_simple_judge.main(argv + ['--no-offload'])
                self.assertEqual(len(dropped), 2)
                outcome['code'] = 0
                self.assertEqual(run_simple_judge.main(argv), 0)
                self.assertEqual((len(dropped), offloads), (2, [False]))


if __name__ == '__main__':
    unittest.main()
