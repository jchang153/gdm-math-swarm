"""Offline tests of the VM-to-dataset path: scripts/upload_run.py against a fake HF dataset, the stripped site
bundle accepted by publish_hf_library.load_dataset_files, and scripts/fetch_run.py's safe extraction and flow."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import dataset_logs  # noqa: E402
import fetch_run  # noqa: E402
import offload_runs  # noqa: E402
import publish_hf_library  # noqa: E402
import upload_run  # noqa: E402

REPO = 'org/logs'


class FakeDataset:
    """An in-memory private dataset: commits add files, nothing else (stands in for HfApi)."""

    def __init__(self, private=True):
        self.files, self.commits, self.private = {}, [], private

    def __call__(self, *args, **kwargs):   # used as the HfApi class
        return self

    def repo_info(self, repo, repo_type=None):
        return types.SimpleNamespace(private=self.private, sha=f'{len(self.commits):040x}')

    def list_repo_tree(self, repo, repo_type=None, revision=None, path_in_repo='', recursive=True):
        for path, data in sorted(self.files.items()):
            if path.startswith(path_in_repo + '/'):
                yield types.SimpleNamespace(path=path, size=len(data), blob_id='x',
                                            lfs=types.SimpleNamespace(sha256=hashlib.sha256(data).hexdigest()))

    def preupload_lfs_files(self, repo, additions=(), repo_type=None):
        return None

    def create_commit(self, repo_id, repo_type, parent_commit, operations, commit_message):
        for op in operations:
            assert op.path_in_repo not in self.files, 'overwrite attempted: ' + op.path_in_repo
            self.files[op.path_in_repo] = Path(op.path_or_fileobj).read_bytes()
        self.commits.append(commit_message)
        return types.SimpleNamespace(oid=f'{len(self.commits):040x}')


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())


class UploadRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='upload-run-'))
        self.runs = self.tmp / 'runs'
        self.run = self.runs / 'run-x'
        self.phase = self.runs / 'phase-b' / 'run-x'
        write(self.run / 'results.json', '{}')
        write(self.run / 'runtime.jsonl', '{"kind":"run_stop"}\n')
        write(self.run / 'conference' / 'state.sqlite', b'SQLite format 3\0')
        log = io.BytesIO()
        with zipfile.ZipFile(log, 'w') as archive:
            archive.writestr('header.json', '{"status": "success"}')
        write(self.run / 'inspect' / 'x.eval', log.getvalue())
        write(self.run / 'snapshots' / 'agent-001' / 'a.txt', 'note')
        state = io.BytesIO()
        with tarfile.open(fileobj=state, mode='w:gz') as tar:
            for name, data in (('home/.agent/sessions/1.abc.key', b'k'), ('home/notes.md', b'n')):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        write(self.run / 'resume' / 'agents' / 'agent-001' / 'state.tar.gz', state.getvalue())
        write(self.phase / 'budget-final.sqlite', b'ledger')
        write(self.phase / 'pilot.log', 'ok')
        write(self.phase / 'completed-phase.tgz', b'packaged')
        write(self.phase / 'supervisor-status.json', '{}')
        bundle = self.phase / 'site-bundle'
        write(bundle / 'archive-manifest.json', '{}')
        eval_bytes = (self.run / 'inspect' / 'x.eval').read_bytes()
        write(bundle / 'dataset-files' / 'run-x' / 'inspect' / 'x.eval', eval_bytes)
        snap = io.BytesIO()
        with tarfile.open(fileobj=snap, mode='w:gz') as tar:
            info = tarfile.TarInfo('agent-001/a.txt')
            info.size = 4
            tar.addfile(info, io.BytesIO(b'note'))
        snap = snap.getvalue()
        write(bundle / 'dataset-files' / 'run-x' / 'snapshots.tar.gz', snap)
        write(bundle / 'dataset-files' / 'manifest.json', json.dumps({'files': {
            'run-x/inspect/x.eval': {'bytes': len(eval_bytes), 'sha256': hashlib.sha256(eval_bytes).hexdigest()},
            'run-x/snapshots.tar.gz': {'bytes': len(snap), 'sha256': hashlib.sha256(snap).hexdigest()}}}))
        self.snap = snap
        self.dataset = FakeDataset()
        # Hermetic: no archive bucket unless a test sets one (GDM_RUNS_BUCKET or the VM's runs-bucket file).
        self.patches = [mock.patch('huggingface_hub.HfApi', self.dataset),
                        mock.patch.dict(offload_runs.hf_visibility.EXPECTED, {('dataset', REPO): (True, 'test')}),
                        mock.patch.dict(os.environ, {}),
                        mock.patch.object(upload_run.gcs_runs, 'BUCKET_FILE', self.tmp / 'no-runs-bucket')]
        for patch in self.patches:
            patch.start()
        os.environ.pop('GDM_RUNS_BUCKET', None)
        os.environ.pop('GDM_HF_CATEGORIES', None)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def upload(self):
        return upload_run.upload(self.run, self.phase, self.phase / 'site-bundle', repo=REPO, api=self.dataset,
                                 categories=dataset_logs.HF_SUBSET_DEFAULT, stamp='upload-test', log=lambda m: None)

    def test_only_the_viewable_subset_goes_to_the_dataset(self):
        # November 19, 2026: the complete run goes to the GCS archive bucket; the dataset keeps only what the
        # site links to or the log viewer reads (dataset_logs.hf_categories()).
        result = self.upload()
        self.assertEqual(result['outcome'], 'uploaded')
        self.assertEqual(len(self.dataset.commits), 1)   # one data commit, no manifest commit
        files = self.dataset.files
        # The site bundle's Inspect log at its exact path (pages pinned to the commit link it).
        self.assertEqual(set(files), {'run-x/inspect/x.eval'})
        self.assertEqual(result['left_out'], ['run-x/snapshots.tar.gz'])
        self.assertEqual(result['skipped_categories'], ['snapshots'])
        # No whole-run units, resume bundles, snapshots, ledgers, packaged tarballs or OFFLOADED.json.
        self.assertFalse([m for m in files if 'budget' in m or 'completed-' in m or 'resume' in m
                          or 'phase-b' in m or 'OFFLOADED' in m])
        self.assertFalse((self.run / 'OFFLOADED.json').exists())
        # Nothing is deleted on the VM.
        self.assertTrue((self.run / 'runtime.jsonl').exists() and (self.run / 'snapshots').is_dir())

    def test_full_scope_uploads_the_whole_run_as_before_the_bucket(self):
        # November 19, 2026: until a bucket exists, HF keeps full runs (the upload before bc5e06a, unchanged).
        result = upload_run.upload_full(self.run, self.phase, self.phase / 'site-bundle', repo=REPO,
                                        api=self.dataset, work=self.tmp / 'work', stamp='upload-test',
                                        log=lambda m: None)
        self.assertEqual((result['outcome'], result['schema'], result['hf_scope']),
                         ('uploaded', upload_run.FULL_SCHEMA, 'full'))
        self.assertEqual(len(self.dataset.commits), 2)   # data, then the manifests
        files = self.dataset.files
        # The site bundle's dataset files at their exact paths (pages pinned to the commit link them).
        self.assertIn('run-x/inspect/x.eval', files)
        self.assertEqual(files['run-x/snapshots.tar.gz'], self.snap)
        self.assertIn('run-x/upload-test/OFFLOADED.json', files)
        self.assertIn('phase-b/run-x/upload-test/OFFLOADED.json', files)
        manifest = json.loads((self.run / 'OFFLOADED.json').read_text())
        recorded = {r['path'] for r in manifest['files']}
        self.assertTrue({'results.json', 'runtime.jsonl', 'conference/state.sqlite', 'inspect/x.eval',
                         'snapshots/agent-001/a.txt'} <= recorded)
        # Nothing is deleted on the VM.
        self.assertTrue((self.run / 'runtime.jsonl').exists() and (self.run / 'snapshots').is_dir())
        # The resume archive goes up only as a copy without the agents' session keys.
        excluded = manifest['excluded_by_screen']
        self.assertEqual(excluded[0]['repacked_without'], ['home/.agent/sessions/1.abc.key'])
        repacked = files[excluded[0]['repacked_dataset_path']]
        with tarfile.open(fileobj=io.BytesIO(repacked)) as tar:
            self.assertEqual(tar.getnames(), ['home/notes.md'])
        # Ledgers, packaged tarballs, the site bundle and live files never go to the dataset.
        members = set()
        for path, data in files.items():
            if path.endswith('.tar.gz') and '/upload-test/' in path:
                with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                    members |= {f'{path}:{m}' for m in tar.getnames()}
        self.assertFalse([m for m in [*files, *members] if 'budget' in m or 'completed-' in m or 'status' in m])
        phase = json.loads((self.phase / 'OFFLOADED.json').read_text())
        self.assertEqual({r['path'] for r in phase['files']}, {'pilot.log'})
        reasons = {r['path']: r['reason'] for r in phase['local_only']}
        self.assertIn('budget ledger', reasons['budget-final.sqlite'])
        for name in ('completed-phase.tgz', 'supervisor-status.json', 'site-bundle/archive-manifest.json'):
            self.assertIn(name, reasons)

    def scope_of_main(self, *extra):
        """Run main for the hf target with both upload functions stubbed; returns (called, record)."""
        called = []

        def stub(kind):
            def run(*args, **kwargs):
                called.append((kind, kwargs.get('categories')))
                return {'outcome': 'uploaded', 'dataset_commit': 'c' * 40}
            return run
        record = self.tmp / 'hf-upload.json'
        with mock.patch.object(upload_run, 'upload', stub('subset')), \
                mock.patch.object(upload_run, 'upload_full', stub('full')):
            code = upload_run.main(['--run-dir', str(self.run), '--phase-dir', str(self.phase), '--site-bundle',
                                    str(self.phase / 'site-bundle'), '--record', str(record), *extra])
        self.assertEqual(code, 0)
        self.assertEqual(len(called), 1)
        return called[0], json.loads(record.read_text())

    def write_gcs_record(self, outcome, **fields):
        write(self.phase / 'gcs-upload.json', json.dumps({'outcome': outcome, 'target': 'gcs', **fields}))

    def test_scope_no_bucket_is_full(self):
        # No bucket configured: the full run, even with a (stale) successful GCS record.
        self.write_gcs_record('uploaded', exit=0)
        (kind, _), record = self.scope_of_main()
        self.assertEqual(kind, 'full')
        self.assertEqual((record['hf_scope'], record['schema']), ('full', upload_run.FULL_SCHEMA))
        self.assertIn('no archive bucket', record['hf_scope_reason'])

    def test_scope_bucket_and_successful_gcs_upload_is_subset(self):
        os.environ['GDM_RUNS_BUCKET'] = 'gs://test-bucket'
        self.write_gcs_record('uploaded', exit=0)
        (kind, categories), record = self.scope_of_main()
        self.assertEqual((kind, set(categories)), ('subset', set(dataset_logs.HF_SUBSET_DEFAULT)))
        self.assertEqual((record['hf_scope'], record['schema']), ('subset', upload_run.SCHEMA))
        # The VM's runs-bucket file counts as a configured bucket too.
        del os.environ['GDM_RUNS_BUCKET']
        (self.tmp / 'no-runs-bucket').write_text('gs://test-bucket\n')
        self.assertEqual(self.scope_of_main()[0][0], 'subset')

    def test_scope_bucket_but_failed_or_missing_gcs_upload_is_full(self):
        os.environ['GDM_RUNS_BUCKET'] = 'gs://test-bucket'
        for setup in (lambda: self.write_gcs_record('failed', exit=2),
                      lambda: self.write_gcs_record('uploaded', exit=2),
                      lambda: self.write_gcs_record('failed_no_gcloud'),
                      lambda: (self.phase / 'gcs-upload.json').unlink()):
            setup()
            (kind, _), record = self.scope_of_main()
            self.assertEqual((kind, record['hf_scope']), ('full', 'full'))

    def test_scope_overrides_are_respected(self):
        # Explicit categories (argument or GDM_HF_CATEGORIES) select the subset with them, with or without a bucket
        # and over --hf-scope full; --hf-scope itself wins over the automatic choice.
        (kind, categories), record = self.scope_of_main('--hf-categories', 'eval,jsonl')
        self.assertEqual((kind, set(categories), record['hf_scope']), ('subset', {'eval', 'jsonl'}, 'subset'))
        os.environ['GDM_HF_CATEGORIES'] = 'eval'
        (kind, categories), _ = self.scope_of_main('--hf-scope', 'full')
        self.assertEqual((kind, set(categories)), ('subset', {'eval'}))
        del os.environ['GDM_HF_CATEGORIES']
        self.assertEqual(self.scope_of_main('--hf-scope', 'subset')[0][0], 'subset')
        os.environ['GDM_RUNS_BUCKET'] = 'gs://test-bucket'
        self.write_gcs_record('uploaded', exit=0)
        self.assertEqual(self.scope_of_main('--hf-scope', 'full')[0][0], 'full')

    def test_never_overwrites_and_refuses_a_public_dataset(self):
        self.dataset.files['run-x/inspect/x.eval'] = b'other bytes'
        with self.assertRaises(ValueError):
            self.upload()
        self.assertEqual(self.dataset.commits, [])
        self.dataset.files.clear()
        self.dataset.private = False
        with self.assertRaises(ValueError):
            self.upload()

    def test_main_records_failure_without_a_dataset_name(self):
        record = self.tmp / 'hf-upload.json'
        with mock.patch.object(offload_runs.hf_visibility, 'DATASET_REPO', 'HF-ORG/LOGS-DATASET'):
            code = upload_run.main(['--run-dir', str(self.run), '--phase-dir', str(self.phase), '--record',
                                    str(record), '--work', str(self.tmp / 'w')])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(record.read_text())['outcome'], 'failed')


class StrippedBundleTests(unittest.TestCase):
    def test_missing_dataset_files_need_the_remote_check(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'dataset-files'
            data = b'{"kind": "x"}\n'
            info = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(), 'run': 'run-x',
                    'sources': ['runtime.jsonl']}
            write(root / 'manifest.json', json.dumps({'schema': publish_hf_library.DATASET_SCHEMA,
                                                      'files': {'run-x/runtime.jsonl': info}}))
            with self.assertRaises(ValueError):
                publish_hf_library.load_dataset_files(folder, ['run-x'])
            seen = []
            files = publish_hf_library.load_dataset_files(folder, ['run-x'],
                                                          lambda *a: seen.append(a) or True)
            self.assertEqual(list(files), ['run-x/runtime.jsonl'])
            self.assertEqual(seen, [('run-x/runtime.jsonl', info['bytes'], info['sha256'])])
            with self.assertRaises(ValueError):
                publish_hf_library.load_dataset_files(folder, ['run-x'], lambda *a: False)


class FetchRunTests(unittest.TestCase):
    def tar(self, path, members):
        with tarfile.open(path, 'w:gz') as tar:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

    def test_safe_extract_refuses_escapes_and_keeps_different_files(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            self.tar(folder / 'bad.tgz', {'runs/run-x/../../evil': b'x'})
            with self.assertRaises(ValueError):
                fetch_run.safe_extract(folder / 'bad.tgz', folder / 'out', strip='runs/run-x')
            self.tar(folder / 'other.tgz', {'runs/other/a': b'x'})
            with self.assertRaises(ValueError):
                fetch_run.safe_extract(folder / 'other.tgz', folder / 'out', strip='runs/run-x')
            self.tar(folder / 'ok.tgz', {'runs/run-x/results.json': b'{}', 'runs/run-x/conference/e.jsonl': b'1'})
            write(folder / 'out' / 'results.json', b'local')
            written, _, kept = fetch_run.safe_extract(folder / 'ok.tgz', folder / 'out', strip='runs/run-x')
            self.assertEqual((written, kept), (['conference/e.jsonl'], ['results.json']))
            self.assertEqual((folder / 'out' / 'results.json').read_bytes(), b'local')

    def test_fetch_verifies_extracts_core_and_touches_the_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            remote = folder / 'vm'
            remote.mkdir()
            self.tar(remote / 'completed-core.tgz', {'runs/run-q/results.json': b'{}',
                                                     'runs/run-q/conference/state.sqlite': b'db'})
            self.tar(remote / 'completed-phase.tgz', {'budget-final.sqlite': b'ledger', 'pilot.log': b'ok'})
            self.tar(remote / 'completed-site.tgz', {'site-bundle/archive-manifest.json': b'{}'})
            sums = {n: fetch_run.sha256(remote / n) for n in fetch_run.PACKAGES}
            (remote / 'completed-checksums.json').write_text(json.dumps(sums))
            (remote / 'hf-upload.json').write_text(json.dumps({'outcome': 'uploaded', 'dataset_commit': 'a' * 40}))
            (remote / 'OFFLOADED.json').write_text(json.dumps({'dataset_commit': 'a' * 40, 'files': []}))
            calls = []

            class Cloud:
                vm = 'vm-1'

                def scp(self, paths, destination):
                    for p in paths:
                        (Path(destination) / Path(p).name).write_bytes((remote / Path(p).name).read_bytes())

                def ssh(self, command):
                    calls.append(command)

            def runner(command, **kwargs):
                calls.append(command)
                return types.SimpleNamespace(returncode=0, stdout='', stderr='')
            local = folder / 'repo'
            with mock.patch.object(fetch_run, 'ROOT', local):
                record = fetch_run.fetch('run-q', Cloud(), runner=runner, log=lambda m: None, preview=True)
            self.assertEqual((local / 'runs' / 'run-q' / 'results.json').read_bytes(), b'{}')
            # Archived in the dataset: only the index stays local (owner decision, December 2, 2026).
            self.assertFalse((local / 'runs' / 'run-q' / 'conference').exists())
            self.assertEqual(record['core']['scope'], 'index only')
            self.assertEqual((record['full_run']['where'], record['full_run']['dataset_commit']), ('hf', 'a' * 40))
            self.assertEqual((local / 'runs' / 'phase-b' / 'run-q' / 'budget-final.sqlite').read_bytes(), b'ledger')
            self.assertEqual(record['publication']['outcome'], 'previewed')
            self.assertEqual(json.loads((local / 'runs' / 'run-q' / 'OFFLOADED.json').read_text())['dataset_commit'],
                             'a' * 40)
            publish = next(c for c in calls if isinstance(c, list) and 'publish' in c)
            self.assertIn('--dataset-commit', publish)
            self.assertNotIn('--commit', publish)
            self.assertIn('touch gdm-math-swarm/runs/phase-b/run-q/retrieved.marker', calls)
            # The scratch bundle is gone; only the core and records stay.
            self.assertFalse(any(p.name == 'site-bundle' for p in local.rglob('*')))
            # A tampered package is refused.
            (remote / 'completed-checksums.json').write_text(json.dumps({**sums, 'completed-core.tgz': '0' * 64}))
            with mock.patch.object(fetch_run, 'ROOT', local), self.assertRaises(ValueError):
                fetch_run.fetch('run-q', Cloud(), runner=runner, log=lambda m: None)

    def default_fetch(self, upload, **kwargs):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        folder = Path(holder.name)
        remote = folder / 'vm'
        remote.mkdir()
        self.tar(remote / 'completed-core.tgz', {'runs/run-d/results.json': b'{}', 'runs/run-d/settings.json': b'{}',
                                                 'runs/run-d/results.html': b'<p>',
                                                 'runs/run-d/conference/state.sqlite': b'db'})
        self.tar(remote / 'completed-phase.tgz', {'budget-final.sqlite': b'ledger'})
        self.tar(remote / 'completed-site.tgz', {'site-bundle/archive-manifest.json': b'{}'})
        sums = {n: fetch_run.sha256(remote / n) for n in fetch_run.PACKAGES}
        (remote / 'completed-checksums.json').write_text(json.dumps(sums))
        (remote / 'hf-upload.json').write_text(json.dumps(upload))
        (remote / 'OFFLOADED.json').write_text(json.dumps({'dataset_commit': 'b' * 40, 'files': []}))
        copied, calls = [], []

        class Cloud:
            vm = 'vm-1'

            def scp(self, paths, destination):
                for p in paths:
                    copied.append(Path(p).name)
                    (Path(destination) / Path(p).name).write_bytes((remote / Path(p).name).read_bytes())

            def ssh(self, command):
                calls.append(command)

        def runner(command, **kw):
            calls.append(command)
            return types.SimpleNamespace(returncode=0, stdout='', stderr='')
        local = folder / 'repo'
        with mock.patch.object(fetch_run, 'ROOT', local):
            record = fetch_run.fetch('run-d', Cloud(), runner=runner, log=lambda m: None, **kwargs)
        return local / 'runs', record, copied, calls

    def test_default_keeps_only_the_index_and_builds_no_bundle(self):
        runs, record, copied, calls = self.default_fetch({'outcome': 'uploaded', 'dataset_commit': 'b' * 40})
        self.assertEqual(sorted(p.name for p in (runs / 'run-d').iterdir()),
                         ['OFFLOADED.json', 'results.json', 'settings.json'])
        self.assertNotIn('completed-site.tgz', copied)       # not even downloaded
        self.assertFalse(any('publish' in c for c in calls if isinstance(c, list)))
        self.assertIn('skipped', record['publication']['outcome'])
        self.assertFalse(any(p.name == 'site-bundle' for p in runs.rglob('*')))
        self.assertEqual((runs / 'phase-b' / 'run-d' / 'budget-final.sqlite').read_bytes(), b'ledger')
        self.assertEqual(record['full_run']['dataset_commit'], 'b' * 40)
        self.assertTrue((runs / 'phase-b' / 'run-d' / 'fetch.json').is_file())

    def test_keep_core_and_unarchived_runs_keep_the_whole_core(self):
        runs, record, _, _ = self.default_fetch({'outcome': 'uploaded', 'dataset_commit': 'b' * 40}, keep_core=True)
        self.assertTrue((runs / 'run-d' / 'conference' / 'state.sqlite').is_file())
        runs, record, _, _ = self.default_fetch({'outcome': 'skipped_no_credential'})
        self.assertIsNone(record['full_run'])
        self.assertEqual(record['core']['scope'], 'whole core')
        self.assertTrue((runs / 'run-d' / 'results.html').is_file())

    def test_subset_upload_without_bucket_is_not_archived(self):
        upload = {'outcome': 'uploaded', 'dataset_commit': 'b' * 40, 'schema': 'gdm-run-upload/2'}
        self.assertIsNone(fetch_run.archived(upload, None))
        self.assertEqual(fetch_run.archived(upload, {'outcome': 'uploaded'})['where'], 'gcs')
        self.assertEqual(fetch_run.archived({**upload, 'hf_scope': 'full'}, None)['where'], 'hf')

    def test_scratch_under_runs_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'runs/'):
            fetch_run.fetch('run-d', types.SimpleNamespace(vm='vm-1'), scratch=fetch_run.ROOT / 'runs' / 'x')


if __name__ == '__main__':
    unittest.main()


class SiteBundleResumeArchiveTests(unittest.TestCase):
    """The site bundle's dataset copy of a resume archive leaves out the agents' session keys, so the VM upload's
    credential screen passes (first 180-minute run under the VM upload, 2026-10-30)."""

    def archive(self, members):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode='w:gz') as tar:
            for name, data in members:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return raw.getvalue()

    def test_relocated_resume_archive_has_no_credential_members(self):
        import prepare_hf_library
        data = self.archive([('home/.agent/sessions/1.abc.key', b'k'), ('home/notes.md', b'n')])
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            target = out / 'run-1' / 'resume' / 'agents' / 'agent-001' / 'state.tar.gz'
            target.parent.mkdir(parents=True)
            target.write_bytes(data)
            files, _, moved = prepare_hf_library.relocate_dataset_files(out, ['run-1'])
            (name, record), = files.items()
            self.assertEqual(record['without_credential_members'], 1)
            stored = out / prepare_hf_library.DATASET_DIR / name
            self.assertEqual(offload_runs.scan_members(stored), [])
            self.assertEqual(hashlib.sha256(stored.read_bytes()).hexdigest(), record['sha256'])
            with tarfile.open(stored) as tar:
                self.assertEqual(tar.getnames(), ['home/notes.md'])
            upload_run.screen_extra({name: stored})  # no longer refused
        clean = self.archive([('home/notes.md', b'n')])
        self.assertEqual(prepare_hf_library.without_credential_members('resume/agents/a/state.tar.gz', clean),
                         (clean, []))


class ConcurrentUploadTests(unittest.TestCase):
    """Six VMs upload at once: a head another VM just committed can be briefly unknown (HF 404 "Revision Not
    Found"); it is retried, never read as an empty folder (2026-10-30)."""

    def test_remote_tree_retries_an_unknown_revision(self):
        calls = []

        class Api:
            def list_repo_tree(self, *args, **kwargs):
                calls.append(1)
                if len(calls) < 3:
                    raise RuntimeError('404 Client Error. Revision Not Found for url: x. Invalid rev id: abc')
                return iter([types.SimpleNamespace(path='run/a', size=1, blob_id='b', lfs=None)])
        with mock.patch.object(offload_runs.time, 'sleep'):
            self.assertEqual(offload_runs.remote_tree(Api(), REPO, 'abc', 'run'), {'run/a': (1, None, 'b')})
        self.assertEqual(len(calls), 3)

        class Gone:
            def list_repo_tree(self, *args, **kwargs):
                raise RuntimeError('404 Client Error: Entry Not Found')
        self.assertEqual(offload_runs.remote_tree(Gone(), REPO, 'abc', 'run'), {})

        class Never:
            def list_repo_tree(self, *args, **kwargs):
                raise RuntimeError('Revision Not Found')
        with mock.patch.object(offload_runs.time, 'sleep'), self.assertRaises(RuntimeError):
            offload_runs.remote_tree(Never(), REPO, 'abc', 'run', attempts=2)

    def test_main_retries_the_whole_upload(self):
        attempts = []

        def flaky(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError('Invalid rev id: abc')
            return {'outcome': 'uploaded', 'dataset_commit': 'c' * 40}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(upload_run, 'upload', flaky), \
                mock.patch.object(upload_run, 'upload_full', flaky), mock.patch.object(upload_run.time, 'sleep'):
            record = Path(folder) / 'r.json'
            self.assertEqual(upload_run.main(['--run-dir', folder, '--record', str(record)]), 0)
            self.assertEqual(json.loads(record.read_text())['outcome'], 'uploaded')
        self.assertEqual(len(attempts), 2)
