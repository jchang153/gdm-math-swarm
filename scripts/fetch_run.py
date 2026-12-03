#!/usr/bin/env python3
"""Fetch a finished run's small core from its VM; the full run never comes to this computer (owner decision,
October 29, 2026: docs/plan.md, "Runs go from the VM to the logs dataset, never to the owner's computer").

scripts/supervise_run.py on the VM has already uploaded the whole run to the private logs dataset
(scripts/upload_run.py, PHASE/hf-upload.json) and packaged only:

- ``completed-core.tgz``: the run's core (conference/, evaluations/, oversight/, results.json/html, settings and
  other top-level files up to 1 MiB, OFFLOADED.json). Nothing local by default (owner decision, December 2, 2026:
  "I don't want to store them locally, EVER, if it's not needed"; docs/plan.md): when the full run is already
  archived (``hf-upload.json`` outcome uploaded with the full run, or ``gcs-upload.json`` uploaded) only the index
  (``INDEX_FILES``: results.json, settings.json, run-budget.json, OFFLOADED.json, GCS.json) goes to
  ``runs/RUN/``; ``--keep-core`` (or a run that is not archived yet) extracts the whole core as before;
- ``completed-phase.tgz``: the supervisor's records, incl. the budget ledger backups that never go to the
  dataset -> ``runs/phase-b/RUN/``;
- ``completed-site.tgz``: the prepared site bundle without its dataset files (those are in the dataset),
  copied only with ``--publish`` or ``--preview``, into a scratch folder under the system temp folder that is
  deleted when the command ends (never under runs/).

This script copies those files over IAP (your own gcloud login; no token, key or HF variable is passed to
gcloud), checks each against ``completed-checksums.json`` (SHA-256), extracts the core and phase records
(regular files only, inside their folders, never replacing a different existing file), touches
``retrieved.marker`` on the VM (the supervisor then shuts an idle VM down) and rebuilds runs/index.html.
With ``--publish`` it also publishes the run to the Cloudflare site, pinned to the dataset commit of the upload
(``publish_cloudflare.py publish --bundle ... --dataset-commit ... --commit``, then ``verify --run``); ``--preview``
only prints the publication preview (~25 min of local CPU); by default neither runs and no site bundle is built
or kept (publish later with ``publish_cloudflare.py publish --run RUN``). The scratch bundle is deleted either way.
``fetch.json`` records where the full run lives (``full_run``: dataset commit / bucket). The site follows the run's domain
(owner, November 3, 2026): a coding run (settings.json domain "code") goes to the ImpossibleBench site
(``--site ib``, receipts under runs/phase-b/cloudflare-ib/receipts/), every other run to the math site; ``--site``
overrides (publish_cloudflare.py refuses a run of the wrong domain either way).

    export GCLOUD=... GDM_GCP_PROJECT=... GDM_GCP_ZONE=... GDM_LOGS_DATASET=...   # HANDOFF.local.md
    PYTHONPATH=scripts:src:. .venv/bin/python scripts/fetch_run.py --vm VM --run RUN [--publish | --preview]
                                                                   [--keep-core]

Files the core leaves in the dataset (Inspect logs, runtime.jsonl, snapshots, judge outputs...) are fetched
only when a step needs them, into a scratch folder: ``offload_runs.py restore --unit RUN --prefix PATH --dest
DIR`` (delete DIR afterwards).
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

RUN_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')
VM_NAME = re.compile(r'[a-z]([-a-z0-9]*[a-z0-9])?')
PACKAGES = ('completed-core.tgz', 'completed-phase.tgz', 'completed-site.tgz')
SITE_PACKAGE = 'completed-site.tgz'
# The run's local index when the full run is archived (gcs_runs.INDEX_FILES of a run unit; owner decision,
# December 2, 2026: nothing local by default). The analysis scripts read results.json (outcome_metrics) and
# settings.json; anything else is restored on demand into a scratch folder (offload_runs.py restore --dest).
INDEX_FILES = ('results.json', 'settings.json', 'run-budget.json', 'OFFLOADED.json', 'GCS.json')
SECRET_ENV = re.compile(r'TOKEN|SECRET|PASSWORD|API_KEY|_KEY$|^HF_|HUGGING', re.I)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def clean_env():
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
    env.setdefault('CLOUDSDK_PYTHON', sys.executable)
    return env


class Cloud:
    """gcloud over IAP with the operator's own login; ``runner`` is subprocess.run (tests pass a fake)."""

    def __init__(self, vm, runner=subprocess.run):
        self.vm, self.runner = vm, runner
        self.gcloud = os.environ.get('GCLOUD') or 'gcloud'
        self.flags = [f'--project={os.environ.get("GDM_GCP_PROJECT") or "YOUR-GCP-PROJECT"}',
                      f'--zone={os.environ.get("GDM_GCP_ZONE") or "YOUR-GCP-ZONE"}']

    def scp(self, remote_paths, destination):
        sources = [f'{self.vm}:{p}' for p in remote_paths]
        for attempt in range(4):   # IAP is flaky
            done = self.runner([self.gcloud, 'compute', 'scp', *sources, str(destination), *self.flags,
                                '--tunnel-through-iap', '--quiet'], capture_output=True, text=True, timeout=3600,
                               env=clean_env())
            if done.returncode == 0:
                return
        raise RuntimeError(f'gcloud scp from {self.vm} failed: {done.stderr.strip()[-400:]}')

    def ssh(self, command):
        done = self.runner([self.gcloud, 'compute', 'ssh', self.vm, *self.flags, '--tunnel-through-iap', '--quiet',
                            '--command', command], capture_output=True, text=True, timeout=600, env=clean_env())
        if done.returncode:
            raise RuntimeError(f'gcloud ssh {self.vm} failed: {done.stderr.strip()[-400:]}')
        return done.stdout


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def safe_extract(archive, destination, *, strip=None, force=False, select=None):
    """Extract regular files of ``archive`` into ``destination`` (members under ``strip``/ only, that prefix
    removed; with ``select``, only members whose relative name it accepts). Refuses links, absolute paths and
    ``..``; an existing different file is kept unless ``force``. Returns (written, unchanged, kept_different)."""
    destination = Path(destination)
    written, unchanged, kept = [], [], []
    with tarfile.open(archive, 'r:gz') as tar:
        for info in tar:
            name = PurePosixPath(info.name)
            if info.isdir():
                continue
            if not info.isreg() or name.is_absolute() or '..' in name.parts:
                raise ValueError(f'{archive.name}: refused member {info.name}')
            if strip is not None:
                prefix = PurePosixPath(strip)
                if name.parts[:len(prefix.parts)] != prefix.parts:
                    raise ValueError(f'{archive.name}: member outside {strip}/: {info.name}')
                name = PurePosixPath(*name.parts[len(prefix.parts):])
            if select is not None and not select(str(name)):
                continue
            target = destination / name
            data = tar.extractfile(info).read()
            if target.is_file():
                if target.read_bytes() == data:
                    unchanged.append(str(name))
                    continue
                if not force:
                    kept.append(str(name))
                    continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            written.append(str(name))
    return written, unchanged, kept


def archived(upload, gcs):
    """Where the full run lives off the VM, or None: the logs dataset when the VM's HF upload holds the full run
    (schema gdm-run-upload/1, or hf_scope full), the run bucket when its GCS upload succeeded."""
    gcs = gcs or {}
    if gcs.get('outcome') == 'uploaded':
        return {'where': 'gcs', 'bucket': 'GDM_RUNS_BUCKET', 'record': 'runs/phase-b/RUN/gcs-upload.json',
                **({'dataset_commit': upload.get('dataset_commit')} if upload.get('outcome') == 'uploaded' else {})}
    if upload.get('outcome') == 'uploaded' and upload.get('dataset_commit') and (
            upload.get('schema') != 'gdm-run-upload/2' or upload.get('hf_scope') == 'full'):
        return {'where': 'hf', 'dataset': os.environ.get('GDM_LOGS_DATASET') or 'GDM_LOGS_DATASET',
                'dataset_commit': upload['dataset_commit'], 'manifest': 'runs/RUN/OFFLOADED.json'}
    return None


def index_only(name):
    return name in INDEX_FILES


def fetch(run, cloud, *, remote_root='gdm-math-swarm', publish=False, marker=True, force=False, scratch=None,
          runner=subprocess.run, log=print, site=None, preview=False, keep_core=False):
    if not RUN_ID.fullmatch(run):
        raise ValueError('Invalid run ID')
    phase_remote = f'{remote_root}/runs/phase-b/{run}'
    if scratch is not None and Path(scratch).resolve().is_relative_to((ROOT / 'runs').resolve()):
        raise ValueError('The scratch folder must not be under runs/ (owner decision, December 2, 2026)')
    record = {'run': run, 'vm': cloud.vm, 'started_utc': now()}
    with tempfile.TemporaryDirectory(prefix='fetch-run-', dir=scratch) as tmp:
        tmp = Path(tmp)
        cloud.scp([f'{phase_remote}/completed-checksums.json', f'{phase_remote}/hf-upload.json'], tmp)
        checksums = json.loads((tmp / 'completed-checksums.json').read_text())
        upload = json.loads((tmp / 'hf-upload.json').read_text())
        record['hf_upload'] = {k: upload.get(k) for k in ('outcome', 'dataset_commit', 'reason', 'owner_step')}
        names = [n for n in PACKAGES if n in checksums and (n != SITE_PACKAGE or publish or preview)]
        if 'completed-core.tgz' not in names:
            raise ValueError('The VM has no completed-core.tgz for this run (an older supervisor?)')
        cloud.scp([f'{phase_remote}/{n}' for n in names], tmp)
        for name in names:
            if sha256(tmp / name) != checksums[name]:
                raise ValueError(f'SHA-256 mismatch for {name}')
        record['verified'] = {n: checksums[n] for n in names}
        phase = safe_extract(tmp / 'completed-phase.tgz', ROOT / 'runs' / 'phase-b' / run, force=force)
        (ROOT / 'runs' / 'phase-b' / run / 'hf-upload.json').write_text(json.dumps(upload, indent=2) + '\n')
        gcs_path = ROOT / 'runs' / 'phase-b' / run / 'gcs-upload.json'
        try:
            gcs = json.loads(gcs_path.read_text()) if gcs_path.is_file() else None
        except ValueError:
            gcs = None
        record['full_run'] = archived(upload, gcs)
        # Nothing local by default (owner decision, December 2, 2026): only the index once the run is archived.
        select = None if keep_core or record['full_run'] is None else index_only
        if select is None and not keep_core:
            log(f'{run}: the full run is not archived off the VM yet; keeping its whole core locally')
        core = safe_extract(tmp / 'completed-core.tgz', ROOT / 'runs' / run, strip=f'runs/{run}', force=force,
                            select=select)
        record['core'] = {'written': len(core[0]), 'unchanged': len(core[1]), 'kept_existing_different': core[2],
                          'scope': 'whole core' if select is None else 'index only'}
        record['phase'] = {'written': len(phase[0]), 'unchanged': len(phase[1]),
                           'kept_existing_different': phase[2]}
        # The upload's manifests (newest, also after a rerun on the VM). From November 19, 2026 the HF upload is the
        # viewable subset only (schema gdm-run-upload/2) and writes no OFFLOADED.json; the full run is in the bucket.
        if upload.get('outcome') == 'uploaded' and upload.get('schema') != 'gdm-run-upload/2':
            for remote, local in ((f'{remote_root}/runs/{run}/OFFLOADED.json', ROOT / 'runs' / run),
                                  (f'{phase_remote}/OFFLOADED.json', ROOT / 'runs' / 'phase-b' / run)):
                folder = tmp / 'manifest' / ('phase' if local.parent.name == 'phase-b' else 'run')
                folder.mkdir(parents=True)
                cloud.scp([remote], folder)
                if json.loads((folder / 'OFFLOADED.json').read_text()).get('dataset_commit') != \
                        upload.get('dataset_commit'):
                    raise ValueError(f'{remote} does not name the upload commit')
                shutil.copyfile(folder / 'OFFLOADED.json', local / 'OFFLOADED.json')
        log(f'{run}: core {len(core[0])} files, phase records {len(phase[0])} files; '
            f'dataset upload {upload.get("outcome")} {upload.get("dataset_commit") or ""}')
        if SITE_PACKAGE in checksums and not publish and not preview:
            record['publication'] = {'outcome': 'skipped (no site bundle built; publish later with '
                                                'publish_cloudflare.py publish --run RUN)'}
        elif SITE_PACKAGE in names:
            safe_extract(tmp / 'completed-site.tgz', tmp, force=True)
            record['publication'] = publish_site(run, tmp / 'site-bundle', upload, publish=publish, runner=runner,
                                                 log=log, site=site)
        else:
            record['publication'] = {'outcome': 'no site bundle on the VM (see site-steps.json)'}
    if marker:
        cloud.ssh('touch ' + shlex.quote(f'{phase_remote}/retrieved.marker'))
        record['retrieved_marker'] = True
    index = runner([sys.executable, str(SCRIPTS / 'build_experiment_index.py')], cwd=ROOT, capture_output=True,
                   text=True)
    record['index_exit'] = index.returncode
    record['finished_utc'] = now()
    (ROOT / 'runs' / 'phase-b' / run / 'fetch.json').write_text(json.dumps(record, indent=2) + '\n')
    return record


def site_for(run, bundle):
    """The Cloudflare site (publish_cloudflare.SITES key) of the run's domain, from the bundle's settings.json."""
    import publish_cloudflare as cf
    settings = Path(bundle) / run / 'settings.json'
    domain = cf.settings_domain(settings.read_bytes() if settings.is_file() else None)
    sites = [key for key, value in cf.SITES.items() if value.domain == domain]
    if not sites:
        raise ValueError(f'No Cloudflare site publishes runs of domain {domain!r}')
    return sites[0]


def publish_site(run, bundle, upload, *, publish, runner, log, site=None):
    """Preview (default) or publish the bundle on Cloudflare, pinned to the upload's dataset commit. ``site``
    defaults to the site of the run's domain (``site_for``)."""
    import publish_cloudflare as cf
    commit = upload.get('dataset_commit')
    if upload.get('outcome') != 'uploaded' or not commit:
        return {'outcome': 'not published: the run is not in the logs dataset yet',
                'hf_upload': upload.get('outcome')}
    site = site or site_for(run, bundle)
    choice = [] if site == cf.DEFAULT_SITE else ['--site', site]
    receipt = ROOT / cf.SITES[site].receipts.relative_to(cf.ROOT) / f'{run}.json'
    command = [sys.executable, str(SCRIPTS / 'publish_cloudflare.py'), 'publish', '--bundle', str(bundle),
               '--dataset-commit', commit, *choice]
    if publish:
        command += ['--commit', '--receipt', str(receipt)]
    done = runner(command, cwd=ROOT, capture_output=True, text=True)
    result = {'outcome': ('published' if publish else 'previewed') if done.returncode == 0 else 'failed',
              'exit': done.returncode, 'dataset_commit': commit, **({'site': site} if choice else {})}
    if done.returncode:
        result['detail'] = (done.stderr or done.stdout or '').strip()[-1500:]
    elif publish:
        result['receipt'] = str(receipt.relative_to(ROOT))
        check = runner([sys.executable, str(SCRIPTS / 'publish_cloudflare.py'), 'verify', '--run', run, *choice],
                       cwd=ROOT, capture_output=True, text=True)
        result['verify_exit'] = check.returncode
    log(f'{run}: Cloudflare {result["outcome"]}')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--vm', required=True)
    parser.add_argument('--run', required=True)
    parser.add_argument('--remote-root', default='gdm-math-swarm', help='checkout on the VM, relative to its home')
    parser.add_argument('--publish', action='store_true', help='deploy to the Cloudflare site (default: preview)')
    parser.add_argument('--site', choices=('gdm', 'ib'),
                        help='Cloudflare site (default: from the run\'s domain: code -> ib, else gdm)')
    parser.add_argument('--no-marker', action='store_true', help='do not touch retrieved.marker on the VM')
    parser.add_argument('--preview', action='store_true',
                        help='build the site bundle in a scratch folder and print the Cloudflare publication preview '
                             '(~25 min of local CPU; default: no bundle, nothing extra local)')
    parser.add_argument('--no-preview', action='store_true', help=argparse.SUPPRESS)  # the default since Dec 2, 2026
    parser.add_argument('--keep-core', action='store_true',
                        help='extract the whole core (conference/, evaluations/, oversight/, top-level files) even '
                             'when the full run is archived (default: only the index)')
    parser.add_argument('--force', action='store_true', help='replace existing local files that differ')
    args = parser.parse_args(argv)
    if not VM_NAME.fullmatch(args.vm):
        parser.error('invalid VM name')
    record = fetch(args.run, Cloud(args.vm), remote_root=args.remote_root, publish=args.publish,
                   marker=not args.no_marker, force=args.force, site=args.site,
                   preview=args.preview and not args.no_preview, keep_core=args.keep_core)
    print(json.dumps(record, indent=2))
    publication = record.get('publication') or {}
    return 1 if publication.get('outcome') == 'failed' or publication.get('verify_exit') else 0


if __name__ == '__main__':
    sys.exit(main())
