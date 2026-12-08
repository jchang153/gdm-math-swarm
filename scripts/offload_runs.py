"""Offload local run records to the private logs dataset and restore them (owner decision, October 29, 2026:
docs/plan.md, "Local run offload to the private logs dataset").

The Mac keeps only each run's small core (conference/, evaluations/, oversight/, results, settings and budget
files); everything else under ``runs/<unit>/`` is uploaded to the private dataset named by
``GDM_LOGS_DATASET`` (scripts/hf_visibility.py) and deleted locally only after the dataset copy is verified by
SHA-256. A unit is a directory relative to ``runs/``: a run (``RUN``) or an operator folder
(``phase-b/NAME``). Its files go to the dataset at ``<unit>/<path>`` (the repository's ``RUN/<path>``
layout):

- a file already in the dataset at that path with the same bytes is not uploaded again;
- a file of 8 MB or more is uploaded at ``<unit>/<path>`` (or at ``<unit>/offload-<stamp>/files/<path>`` when
  that path already holds other bytes: dataset files are never overwritten or deleted);
- smaller files are packed (deterministically) into ``<unit>/offload-<stamp>/<top-level entry>[.partN].tar.gz``
  (the dataset must stay far below HF's file-count limits; runs/ holds over a million small files).

Guards: the dataset's actual visibility must be private (hf_visibility.check_dataset) before every commit;
commits are pinned to the head just read and retried on a concurrent change; nothing is deleted from the
dataset. Every uploaded byte passes the credential screen (publish_hf_library.SECRET; members of Inspect
logs and of tar archives included). Credential or host-only file names (publish_hf_library.safe_path's list,
.env, auth caches), dot-files, symlinks and budget ledgers (``*.sqlite`` with budget/ledger in the name) are
never uploaded and stay local; a file or archive that fails the screen stays local and is reported.

Each unit gets ``runs/<unit>/OFFLOADED.json``: every uploaded path with its sha256, size, dataset object
(direct path or archive member), the dataset commit, and whether it was kept locally.

Usage (export GDM_LOGS_DATASET first; HANDOFF.local.md):

    python scripts/offload_runs.py offload --unit RUN [--unit phase-b/NAME ...] [--all] [--workers 4]
                                           [--dry-run] [--keep-all]
    python scripts/offload_runs.py restore --unit RUN [--prefix snapshots/] [--force] [--dest DIR | --in-place]
                                           [--no-offload] [-- CMD ARGS]

``offload --all`` takes every unit with something to offload: not offloaded yet, or holding files outside its
core again (restored, or analysis outputs added later); units in use (a lease, below) are skipped.

Always offload (owner decision, November 3, 2026: docs/plan.md, "Always offload to the logs dataset"): the
behavior judge (scripts/run_simple_judge.py), the story map (scripts/run_storymap.py) and ``restore ... -- CMD``
offload their run again as their last step (``auto_offload``; ``--no-offload`` skips it). Steps hold a lease
(``RUN/.inuse/``, never uploaded) while they use a run; the offload waits for the last holder. ``restore --dest
DIR`` (a scratch folder) is preferred over restoring in place; with ``-- CMD`` the folder is deleted afterwards.
Nothing local by default (owner decision, December 2, 2026): ``restore`` without ``--dest`` or ``-- CMD`` is refused
unless ``--in-place``; when the offload after a step fails or has no archive, ``drop_restored`` deletes the restored
files that are unchanged copies of the archive (new outputs stay); scratch download and archive folders are deleted.

``restore`` downloads the dataset objects named in OFFLOADED.json at the recorded commit and writes each
offloaded file back to its original path after checking its SHA-256 (existing files are left alone).

GCS archive (owner decision, November 19, 2026: docs/plan.md, "Run storage: GCS archive, HF viewable subset,
nothing local"): with ``GDM_RUNS_BUCKET`` set (gs://...; HANDOFF.local.md) the private bucket is the complete
archive (scripts/gcs_runs.py):

    python scripts/offload_runs.py offload --to gcs --unit RUN [--unit phase-b/NAME ...] [--all] [--dry-run]
                                           [--keep-all] [--replace]
    python scripts/offload_runs.py restore --from gcs --unit RUN [--prefix inspect/] [--dest DIR] [--force]
                                           [--cleanup] [-- CMD ARGS]

``offload --to gcs`` uploads every file of the unit to ``runs/<unit>/`` (budget ledgers included; the same
credential screen), verifies each object by size and MD5 (CRC32C when there is no MD5), writes GCS.json and the
bucket manifest, then deletes everything locally except the index (gcs_runs.INDEX_FILES). ``restore --from gcs``
downloads (verified) into runs/UNIT or --dest; with ``-- CMD`` the --dest folder is deleted afterwards, and an
in-place restore is offloaded again (``--cleanup`` instead only deletes the restored files that are unchanged).
``--from`` defaults to ``auto``: the bucket when the unit has GCS.json or no OFFLOADED.json (and GDM_RUNS_BUCKET is
set), else the dataset. ``auto_offload`` (judge, story map, restore) offloads to the bucket when GDM_RUNS_BUCKET is
set, else to the dataset as before.
"""
import argparse
import concurrent.futures
import contextlib
import datetime
import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dataset_logs  # noqa: E402
import hf_visibility  # noqa: E402
from publish_hf_library import SECRET, safe_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / 'runs'
STAMP = 'offload-20261029'
SCHEMA = 'gdm-run-offload/1'
DIRECT_MIN = 8 * 1024 * 1024
ARCHIVE_MAX = 1536 * 1024 * 1024  # raw bytes per archive part
CHUNK = 64 * 1024 * 1024
OVERLAP = 4096
# Run units keep these top-level entries locally (plus top-level files up to 1 MiB, except runtime.jsonl).
RUN_KEEP_DIRS = {'conference', 'evaluations', 'oversight'}
SMALL = 1024 * 1024
OPERATOR_KEEP_SUFFIXES = ('.json', '.log', '.exit', '.sh', '.txt', '.yaml', '.yml', '.md', '.csv', '.tsv')
CREDENTIAL_NAMES = {'.env', 'host.env', '.credentials.json', 'credentials', 'credentials.json', 'auth.json',
                    '.netrc', '.git-credentials', 'token', 'token.json', 'stored_tokens', 'budget.sqlite',
                    'application_default_credentials.json', 'credentials.db', 'access_tokens.db',
                    'id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa'}
SKIP_UNITS = {'phase-b', 'analysis', 'build-logs', 'discarded'}
SNAPSHOT_ARCHIVE = 'snapshots.tar.gz'          # prepare_hf_library.SNAPSHOT_ARCHIVE (deterministic, per run)
SNAPSHOT_MANIFEST = 'snapshots.manifest.json'  # its member list: {'files': {name: {'bytes', 'sha256'}}}


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def credential_name(name):
    base = PurePosixPath(name).name.lower()
    return base in CREDENTIAL_NAMES or base.endswith(('.pem', '.key')) or base.startswith('.env')


def ledger(name):
    base = PurePosixPath(name).name.lower()
    return re.search(r'\.(?:sqlite|db)(?:-(?:shm|wal|journal))?$', base) is not None and (
        'budget' in base or 'ledger' in base)


def local_only(relative):
    """Why a unit file never leaves the machine, or None."""
    parts = PurePosixPath(relative).parts
    if any(p.startswith('.') or p == '__pycache__' for p in parts):
        return 'dot-file or cache'
    if credential_name(relative):
        return 'credential or host-only file name'
    if ledger(relative):
        return 'budget ledger (host-only)'
    try:
        safe_path(relative)
    except ValueError as error:
        return str(error)
    return None


def keep_locally(unit, relative, size):
    parts = PurePosixPath(relative).parts
    if unit.startswith('phase-b/'):
        if len(parts) <= 2 and size <= SMALL and relative.endswith(OPERATOR_KEEP_SUFFIXES):
            return True
        return any(p in ('receipts',) or p.startswith('verify') for p in parts[:-1]) and size <= SMALL
    if parts[0] in RUN_KEEP_DIRS or parts[0] == 'OFFLOADED.json':
        return True
    return len(parts) == 1 and size <= SMALL and parts[0] != 'runtime.jsonl'


# --- screening -------------------------------------------------------------------------------------------

def scan_stream(stream):
    """(sha256, bytes, secret found) of a binary stream, scanned in overlapping chunks."""
    digest, total, tail, found = hashlib.sha256(), 0, b'', False
    while True:
        block = stream.read(CHUNK)
        if not block:
            break
        digest.update(block)
        total += len(block)
        if not found and SECRET.search(tail + block):
            found = True
        tail = block[-OVERLAP:]
    return digest.hexdigest(), total, found


def scan_members(path):
    """Problems inside an archive or Inspect log (credential member names or credential-like content)."""
    name = path.name
    problems = []
    try:
        if name.endswith('.eval'):
            import zipfile_zstd  # noqa: F401; registers Inspect's ZIP method
            with zipfile.ZipFile(path) as archive:
                for member in archive.namelist():
                    with archive.open(member) as handle:
                        if scan_stream(handle)[2]:
                            problems.append(f'credential-like content in member {member}')
        elif name.endswith(('.tar.gz', '.tgz', '.tar')):
            with tarfile.open(path, 'r:*') as archive:
                for info in archive:
                    if credential_name(info.name):
                        problems.append(f'credential file name in member {info.name}')
                    if info.isreg():
                        with archive.extractfile(info) as handle:
                            if scan_stream(handle)[2]:
                                problems.append(f'credential-like content in member {info.name}')
    except Exception as error:  # an unreadable archive is uploaded as bytes only after the outer screen
        problems.append(f'archive not readable for the member screen: {error}')
    return problems


# --- inventory -----------------------------------------------------------------------------------------

def unit_files(unit_dir):
    rows = []
    for path in sorted(unit_dir.rglob('*')):
        if path.is_symlink():
            rows.append((path.relative_to(unit_dir).as_posix(), None))
        elif path.is_file():
            rows.append((path.relative_to(unit_dir).as_posix(), path.stat().st_size))
    return rows


def revision_not_found(error):
    """HF's answer for a commit another uploader just made that this replica does not know yet (several VMs
    uploading at once, 2026-10-30): retry, never read it as an empty folder."""
    text = str(error)
    return 'Revision Not Found' in text or 'Invalid rev id' in text


def remote_tree(api, repo, revision, prefix, attempts=12):
    for attempt in range(attempts):
        rows = {}
        try:
            for item in api.list_repo_tree(repo, repo_type='dataset', revision=revision, path_in_repo=prefix,
                                           recursive=True):
                if hasattr(item, 'blob_id'):
                    lfs = getattr(item, 'lfs', None)
                    rows[item.path] = (item.size, lfs.sha256 if lfs else None, item.blob_id)
        except Exception as error:
            if revision_not_found(error) and attempt < attempts - 1:
                time.sleep(5 + 5 * attempt)
                continue
            if revision_not_found(error) or ('not found' not in str(error).lower() and '404' not in str(error)):
                raise
        return rows


def git_sha1_file(path):
    digest = hashlib.sha1(b'blob ' + str(path.stat().st_size).encode() + b'\0')
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(CHUNK), b''):
            digest.update(block)
    return digest.hexdigest()


def matches(entry, sha256, size, path=None):
    if entry[0] != size:
        return False
    if entry[1] is not None:
        return entry[1] == sha256
    return path is not None and entry[2] == git_sha1_file(path)


# --- archives ------------------------------------------------------------------------------------------

def build_archive(unit_dir, members, target):
    """Deterministic tar.gz of ``members`` [(relative, sha256, size)]; members re-hashed while packing."""
    with open(target, 'wb') as raw, gzip.GzipFile(filename='', fileobj=raw, mode='wb', compresslevel=4, mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode='w', format=tarfile.PAX_FORMAT) as tar:
        for relative, sha256, size in members:
            data = (unit_dir / relative).read_bytes()
            if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
                raise ValueError(f'{relative} changed while packing')
            info = tarfile.TarInfo(relative)
            info.size, info.mtime, info.mode = size, 0, 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            tar.addfile(info, io.BytesIO(data))


def repack(source, target):
    """Deterministic copy of a tar archive without its credential-named members; returns their names."""
    target.parent.mkdir(parents=True, exist_ok=True)
    skipped = []
    with tarfile.open(source, 'r:*') as old, open(target, 'wb') as raw, \
            gzip.GzipFile(filename='', fileobj=raw, mode='wb', compresslevel=6, mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode='w', format=tarfile.PAX_FORMAT) as new:
        for info in old:
            if credential_name(info.name):
                skipped.append(info.name)
                continue
            new.addfile(info, old.extractfile(info) if info.isreg() else None)
    return skipped


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(CHUNK), b''):
            digest.update(block)
    return digest.hexdigest()


# --- one unit ------------------------------------------------------------------------------------------

def offload_unit(unit, *, repo, work, dry_run=False, keep_all=False, log=print, prepare_only=False,
                 runs_root=None, stamp=STAMP, exclude=None):
    """Plan (and unless ``prepare_only``/``dry_run`` add, verify and finish) one unit. ``runs_root`` is the
    folder holding the unit (default: this checkout's runs/), ``stamp`` names the unit's archive folder in the
    dataset, ``exclude(relative)`` returns a reason to leave a file out (it stays where it is) or None."""
    from huggingface_hub import HfApi
    api = HfApi()
    unit_dir = Path(runs_root or RUNS) / unit
    if not unit_dir.is_dir():
        raise ValueError('No such unit: ' + unit)
    info = hf_visibility.check_dataset(api, repo)
    present = remote_tree(api, repo, info.sha, unit)
    work_dir = Path(work) / unit.replace('/', '__')
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)
    files, local, excluded = [], [], []
    previous_file = unit_dir / 'OFFLOADED.json'
    earlier_excluded = ({r['path']: r for r in json.loads(previous_file.read_text()).get('excluded_by_screen', [])}
                        if previous_file.is_file() else {})
    for relative, size in unit_files(unit_dir):
        if relative == 'OFFLOADED.json':
            continue
        if size is None:
            local.append({'path': relative, 'reason': 'symlink'})
            continue
        reason = local_only(relative) or (exclude(relative) if exclude else None)
        if reason:
            local.append({'path': relative, 'reason': reason})
            continue
        with open(unit_dir / relative, 'rb') as handle:
            sha256, length, secret = scan_stream(handle)
        target = f'{unit}/{relative}'
        if target in present and matches(present[target], sha256, length, unit_dir / relative):
            files.append({'path': relative, 'bytes': length, 'sha256': sha256, 'dataset_path': target,
                          'already_present': True,
                          'kept_locally': keep_all or keep_locally(unit, relative, length)})
            continue
        problems = ['credential-like content'] if secret else []
        if relative.endswith(('.eval', '.tar.gz', '.tgz', '.tar')):
            problems += scan_members(unit_dir / relative)
        if problems:
            row = {'path': relative, 'bytes': length, 'sha256': sha256, 'problems': problems[:5],
                   'problem_count': len(problems), 'kept_locally': True}
            earlier = earlier_excluded.get(relative)
            if (earlier and earlier.get('sha256') == sha256 and earlier.get('repacked_dataset_path') in present
                    and matches(present[earlier['repacked_dataset_path']], earlier['repacked_sha256'],
                                earlier['repacked_bytes'])):
                # already repacked and uploaded by an earlier offload (a repack today may differ in its gzip bytes)
                row.update({k: earlier[k] for k in ('repacked_dataset_path', 'repacked_sha256', 'repacked_bytes',
                                                    'repacked_without') if k in earlier})
                row['repacked_already_present'] = True
            elif all(x.startswith('credential file name in member ') for x in problems) and not dry_run:
                repacked = Path(work) / unit.replace('/', '__') / 'repacked' / relative
                skipped = repack(unit_dir / relative, repacked)
                with open(repacked, 'rb') as handle:
                    r_sha, r_len, r_secret = scan_stream(handle)
                root_copy = f'{unit}/{relative}'
                if not r_secret and root_copy in present and matches(present[root_copy], r_sha, r_len, repacked):
                    # the same repacked bytes are already at the file's own path (duplicate purge, Dec 7, 2026)
                    row.update({'repacked_dataset_path': root_copy, 'repacked_sha256': r_sha, 'repacked_bytes': r_len,
                                'repacked_without': skipped, 'repacked_already_present': True})
                elif not r_secret and not scan_members(repacked):
                    row.update({'repacked_dataset_path': f'{unit}/{stamp}/repacked/{relative}',
                                'repacked_sha256': r_sha, 'repacked_bytes': r_len,
                                'repacked_without': skipped, '_local': repacked})
            excluded.append(row)
            continue
        files.append({'path': relative, 'bytes': length, 'sha256': sha256,
                      'kept_locally': keep_all or keep_locally(unit, relative, length)})
    log(f'{unit}: {len(files)} files to record, {len(local)} local-only, {len(excluded)} excluded by the screen')
    if previous_file.is_file():  # a rerun: files already recorded with the same bytes are not uploaded again
        earlier = {r['path']: r for r in json.loads(previous_file.read_text()).get('files', [])}
        for row in files:
            old = earlier.get(row['path'])
            if (not row.get('already_present') and old and old['sha256'] == row['sha256']
                    and old['dataset_path'] in present):
                row.update({k: old[k] for k in ('dataset_path', 'archive_member') if k in old})
                row['already_present'] = True
    direct, packed = {}, {}
    snapshot_members = None
    for row in files:
        if row.get('already_present'):
            continue
        target = f'{unit}/{row["path"]}'
        if target in present and matches(present[target], row['sha256'], row['bytes'], unit_dir / row['path']):
            row['dataset_path'] = target
            row['already_present'] = True
            continue
        if row['path'].startswith('snapshots/') and f'{unit}/{SNAPSHOT_ARCHIVE}' in present:
            if snapshot_members is None:   # the run's deterministic snapshot archive already holds these bytes?
                snapshot_members = root_snapshot_members(repo, info.sha, unit, present, work_dir / '_snapshots')
            if snapshot_members.get(row['path']) == {'bytes': row['bytes'], 'sha256': row['sha256']}:
                row.update({'dataset_path': f'{unit}/{SNAPSHOT_ARCHIVE}', 'archive_member': row['path'],
                            'already_present': True})
                continue
        if row['bytes'] >= DIRECT_MIN:
            if target in present:
                target = f'{unit}/{stamp}/files/{row["path"]}'
                if target in present and not matches(present[target], row['sha256'], row['bytes']):
                    raise ValueError('Dataset already holds other bytes at ' + target)
            row['dataset_path'] = target
            if target in present:
                row['already_present'] = True
            else:
                direct[target] = unit_dir / row['path']
        else:
            top = PurePosixPath(row['path']).parts[0] if '/' in row['path'] else '_files'
            packed.setdefault(top, []).append(row)
    archives = {}
    work_dir = Path(work) / unit.replace('/', '__')
    for top, rows in sorted(packed.items()):
        parts, current, size = [], [], 0
        for row in rows:
            if current and size + row['bytes'] > ARCHIVE_MAX:
                parts.append(current)
                current, size = [], 0
            current.append(row)
            size += row['bytes']
        if current:
            parts.append(current)
        for number, part in enumerate(parts, 1):
            name = re.sub(r'[^A-Za-z0-9._-]', '_', top).lstrip('.') or 'entry'
            name = f'{name}.part{number}.tar.gz' if len(parts) > 1 else f'{name}.tar.gz'
            target = f'{unit}/{stamp}/{name}'
            local_archive = work_dir / name
            if not dry_run:
                build_archive(unit_dir, [(r['path'], r['sha256'], r['bytes']) for r in part], local_archive)
                with open(local_archive, 'rb') as handle:
                    sha256, length, secret = scan_stream(handle)
                if secret:
                    raise ValueError('credential-like bytes in the packed archive ' + target)
                version = 1
                while target in present and not matches(present[target], sha256, length, local_archive):
                    version += 1  # never overwrite: a later archive of the same entry gets a new name
                    target = f'{unit}/{stamp}/{name[:-len(".tar.gz")]}.v{version}.tar.gz'
                archives[target] = {'local': local_archive, 'sha256': sha256, 'bytes': length,
                                    'members': len(part), 'already_present': target in present}
            for row in part:
                row['dataset_path'] = target
                row['archive_member'] = row['path']
    uploads = {t: p for t, p in direct.items()}
    uploads.update({t: a['local'] for t, a in archives.items() if not a['already_present']})
    for row in excluded:
        if '_local' in row:
            target = row['repacked_dataset_path']
            if target in present:
                if not matches(present[target], row['repacked_sha256'], row['repacked_bytes'], row['_local']):
                    raise ValueError('Dataset already holds other bytes at ' + target)
            else:
                uploads[target] = row['_local']
    upload_bytes = sum(p.stat().st_size for p in uploads.values()) if not dry_run else sum(
        r['bytes'] for r in files if 'already_present' not in r)
    log(f'{unit}: {len(direct)} direct + {len(archives) or len(packed)} archives to upload, '
        f'{upload_bytes / 1e6:.1f} MB')
    if dry_run:
        shutil.rmtree(work_dir, ignore_errors=True)
        return {'unit': unit, 'dry_run': True, 'files': len(files), 'upload_bytes': upload_bytes,
                'local_only': len(local), 'excluded': excluded}
    state = {'unit': unit, 'repo': repo, 'files': files, 'direct': direct, 'archives': archives,
             'excluded': excluded, 'local': local, 'uploads': uploads, 'present': sorted(present),
             'work_dir': work_dir, 'head': info.sha, 'unit_dir': unit_dir, 'stamp': stamp}
    if prepare_only:
        return state
    revision = commit_uploads(api, repo, uploads, set(present), f'{unit} ({stamp})') if uploads else \
        hf_visibility.check_dataset(api, repo).sha
    return finish_unit(state, revision, log=log)


def commit_uploads(api, repo, uploads, present, label, message='Offload local run records'):
    """One guarded commit adding ``uploads`` ({dataset path: local Path}); pinned to the head just read
    (private visibility checked) and retried on a concurrent change or rate limit. Never overwrites: a target
    that appeared since planning stops the commit."""
    from huggingface_hub import CommitOperationAdd
    from huggingface_hub.utils import HfHubHTTPError
    operations = [CommitOperationAdd(path_in_repo=t, path_or_fileobj=str(p)) for t, p in sorted(uploads.items())]
    # Upload the data first in parallel sessions (no commit; one HF upload session is slow), then commit once.
    groups = [operations[i::6] for i in range(6) if operations[i::6]]
    with concurrent.futures.ThreadPoolExecutor(len(groups)) as threads:
        for future in [threads.submit(_preupload, api, repo, group) for group in groups]:
            future.result()
    prefixes = sorted({'/'.join(t.split('/')[:2]) if t.startswith('phase-b/') else t.split('/')[0] for t in uploads})
    for attempt in range(40):
        current = hf_visibility.check_dataset(api, repo)
        now_present = set()
        for prefix in prefixes:
            now_present |= set(remote_tree(api, repo, current.sha, prefix))
        clash = [t for t in uploads if t in now_present and t not in present]
        if clash:
            raise ValueError('Paths appeared in the dataset concurrently: ' + ', '.join(clash[:5]))
        try:
            return api.create_commit(repo_id=repo, repo_type='dataset', parent_commit=current.sha,
                                     operations=operations,
                                     commit_message=f'{message}: {label}').oid
        except HfHubHTTPError as error:
            status = getattr(error.response, 'status_code', None)
            if status == 404 and revision_not_found(error):
                status = 409  # a head another uploader just committed, not yet visible here: retry
            if status in (409, 412, 429, 500, 502, 503, 504) and attempt < 39:
                wait = 5 + attempt
                if status == 429:
                    match = re.search(r'about (\d+) hour|Retry after (\d+) seconds', str(error))
                    wait = 300 if match is None else (3600 if match.group(1) else int(match.group(2)) + 5)
                print(f'commit {label}: HTTP {status}, retrying in {wait} s', flush=True)
                time.sleep(wait)
                continue
            raise
    raise ValueError('Commit did not succeed')


def _preupload(api, repo, operations):
    for attempt in range(10):
        try:
            return api.preupload_lfs_files(repo, additions=operations, repo_type='dataset')
        except Exception as error:  # transient network or rate errors: the commit stage re-checks everything
            print(f'preupload retry {attempt + 1}: {type(error).__name__}', flush=True)
            time.sleep(30 * (attempt + 1))
    raise ValueError('preupload failed')


def finish_unit(state, revision, log=print):
    """Verify a unit's dataset copies at ``revision``, write OFFLOADED.json, delete the offloaded files."""
    from huggingface_hub import HfApi
    api = HfApi()
    unit, repo, files, direct, archives = (state[k] for k in ('unit', 'repo', 'files', 'direct', 'archives'))
    excluded, local, uploads, work_dir = (state[k] for k in ('excluded', 'local', 'uploads', 'work_dir'))
    unit_dir = state.get('unit_dir') or RUNS / unit
    stamp = state.get('stamp', STAMP)
    final = remote_tree(api, repo, revision, unit)
    bad = []
    for target, path in direct.items():
        row = next(r for r in files if r.get('dataset_path') == target)
        if target not in final or not verified(api, repo, revision, target, final[target], row['sha256'], row['bytes']):
            bad.append(target)
    for target, archive in archives.items():
        if target not in final or not verified(api, repo, revision, target, final[target], archive['sha256'],
                                               archive['bytes']):
            bad.append(target)
    for row in excluded:
        target = row.get('repacked_dataset_path')
        if not target:
            pass
        elif target not in final:
            bad.append(target)
        elif not row.get('repacked_already_present') and not verified(api, repo, revision, target, final[target],
                                                                      row['repacked_sha256'], row['repacked_bytes']):
            bad.append(target)
        row.pop('_local', None)
    for row in files:
        if row.get('already_present') and row['dataset_path'] not in final:
            bad.append(row['dataset_path'])
    if bad:
        raise ValueError(f'{unit}: dataset copies missing or differing after commit {revision}: {bad[:10]}')
    manifest = {
        'schema': SCHEMA, 'unit': unit, 'created': now(), 'dataset': 'GDM_LOGS_DATASET (private; HANDOFF.local.md)',
        'dataset_commit': revision, 'stamp': stamp,
        'note': 'Restore: python scripts/offload_runs.py restore --unit ' + unit + ' [--prefix PATH]',
        'archives': {t: {'sha256': a['sha256'], 'bytes': a['bytes'], 'members': a['members']}
                     for t, a in sorted(archives.items())},
        'files': sorted(files, key=lambda r: r['path']),
        'local_only': local, 'excluded_by_screen': excluded,
    }
    previous = unit_dir / 'OFFLOADED.json'
    if previous.is_file():
        old = json.loads(previous.read_text())
        manifest['previous'] = [*old.get('previous', []), {k: old[k] for k in ('created', 'dataset_commit')}]
        seen = {r['path'] for r in files}
        manifest['files'] += [r for r in old.get('files', []) if r['path'] not in seen and not r['kept_locally']]
        manifest['files'].sort(key=lambda r: r['path'])
        for t, a in old.get('archives', {}).items():
            manifest['archives'].setdefault(t, a)
    previous.write_text(json.dumps(manifest, separators=(',', ':')) + '\n')  # compact: up to 25k rows
    freed = 0
    for row in files:
        if row['kept_locally']:
            continue
        path = unit_dir / row['path']
        if path.is_file() and path.stat().st_size == row['bytes']:
            path.unlink()
            freed += row['bytes']
    for directory in sorted((p for p in unit_dir.rglob('*') if freed and p.is_dir() and not p.is_symlink()),
                            key=lambda p: len(p.parts), reverse=True):  # only folders this offload emptied
        try:
            if not any(directory.iterdir()) or all(c.name == '.DS_Store' for c in directory.iterdir()):
                for c in directory.iterdir():
                    c.unlink()
                directory.rmdir()
        except OSError:
            pass
    shutil.rmtree(work_dir, ignore_errors=True)
    kept = sum(r['bytes'] for r in files if r['kept_locally'])
    log(f'{unit}: commit {revision}, freed {freed / 1e6:.1f} MB, kept {kept / 1e6:.1f} MB')
    return {'unit': unit, 'commit': revision, 'uploaded': len(uploads), 'files': len(files),
            'offloaded': sum(1 for r in files if not r['kept_locally']), 'freed_bytes': freed, 'kept_bytes': kept,
            'local_only': len(local), 'excluded': excluded}


def verified(api, repo, revision, target, entry, sha256, size):
    if entry[0] != size:
        return False
    if entry[1] is not None:
        return entry[1] == sha256
    from huggingface_hub import hf_hub_download
    with tempfile.TemporaryDirectory() as folder:
        path = hf_hub_download(repo, target, repo_type='dataset', revision=revision, local_dir=folder)
        return file_sha256(Path(path)) == sha256


def all_units(runs_root=None):
    """Units with something to offload: not offloaded yet (no OFFLOADED.json), or holding files outside the
    core again (restored or added later, e.g. analysis outputs). Units in use (a live lease) are left out, and
    so are the Cloudflare site caches (phase-b/cloudflare*: rebuildable, deleted after verify, never uploaded)."""
    root = Path(runs_root or RUNS)
    candidates = [p.name for p in sorted(root.iterdir()) if p.is_dir() and p.name not in SKIP_UNITS
                  and not p.name.startswith('.')]
    if (root / 'phase-b').is_dir():
        candidates += ['phase-b/' + p.name for p in sorted((root / 'phase-b').iterdir())
                       if p.is_dir() and p.name != STAMP and not p.name.startswith('cloudflare')]
    units = []
    for unit in candidates:
        unit_dir = root / unit
        if live_leases(unit_dir):
            continue
        if not (unit_dir / 'OFFLOADED.json').is_file() or pending_bytes(unit, runs_root=root):
            units.append(unit)
    return units


# --- automatic offload after local analysis (owner decision, November 3, 2026) ------------------------
# docs/plan.md, "Always offload to the logs dataset (November 3, 2026)": after the behavior judge, the story map
# and any restore-and-run, the run is offloaded again so only its core stays local (--no-offload skips it).
# Steps that use a run's files hold a lease (RUN/.inuse/, a dot-folder: never uploaded); the automatic offload
# waits for the last lease holder, and an offload holds RUN/.offload.lock, which new leases wait for.

LEASE_DIR = '.inuse'
LOCK_NAME = '.offload.lock'


def dataset_repo():
    repo = os.environ.get('GDM_LOGS_DATASET') or hf_visibility.DATASET_REPO
    return None if repo in (None, '', 'HF-ORG/LOGS-DATASET') else repo


def unit_of(run_dir, runs_root=None):
    """The offload unit (``RUN`` or ``phase-b/NAME``) of a folder under runs/, or None."""
    try:
        relative = Path(run_dir).resolve().relative_to(Path(runs_root or RUNS).resolve())
    except ValueError:
        return None
    parts = relative.parts
    if len(parts) == 1 and parts[0] not in SKIP_UNITS:
        return parts[0]
    if len(parts) == 2 and parts[0] == 'phase-b' and parts[1] != STAMP:
        return relative.as_posix()
    return None


def pending_bytes(unit, runs_root=None):
    """Bytes of local files an offload of ``unit`` would upload (or find uploaded) and delete. Files the
    credential screen kept local in the last offload (same size; e.g. resume archives holding session keys)
    do not count."""
    unit_dir = Path(runs_root or RUNS) / unit
    screened = {}
    if (unit_dir / 'OFFLOADED.json').is_file():
        try:
            manifest = json.loads((unit_dir / 'OFFLOADED.json').read_text())
            screened = {r['path']: r.get('bytes') for r in manifest.get('excluded_by_screen', [])}
        except (OSError, ValueError, KeyError, TypeError):
            screened = {}
    total = 0
    for relative, size in unit_files(unit_dir):
        if size is None or relative == 'OFFLOADED.json' or local_only(relative) or screened.get(relative) == size:
            continue
        if not keep_locally(unit, relative, size):
            total += size
    return total


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def live_leases(unit_dir, exclude=None):
    """Labels of live leases on a unit (other processes using its files); stale leases are removed."""
    folder = Path(unit_dir) / LEASE_DIR
    live = []
    for path in sorted(folder.glob('*.json')) if folder.is_dir() else []:
        if exclude is not None and path == exclude:
            continue
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if record.get('host') == socket.gethostname() and not _alive(int(record.get('pid', 0))):
            path.unlink(missing_ok=True)
            continue
        live.append(f"{record.get('label')} (pid {record.get('pid')})")
    return live


@contextlib.contextmanager
def _offload_lock(unit_dir, exclusive, blocking=True):
    with open(Path(unit_dir) / LOCK_NAME, 'a') as handle:
        flags = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(handle, flags)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextlib.contextmanager
def lease(unit_dir, label):
    """Mark ``unit_dir`` as in use by this process for the duration (waits for a running offload first)."""
    unit_dir = Path(unit_dir)
    folder = unit_dir / LEASE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'{os.getpid()}-{time.time_ns()}.json'
    with _offload_lock(unit_dir, exclusive=False):
        path.write_text(json.dumps({'label': label, 'pid': os.getpid(), 'host': socket.gethostname(),
                                    'started': now()}) + '\n')
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass


def auto_offload(run_dir, *, label, skip=False, log=print, runs_root=None, offload=None, work=None):
    """The default last step of a local analysis: offload the run so only its core stays local. Never raises;
    returns a status record. Deferred while another step holds a lease on the run (the last one offloads). When the
    offload fails or no archive is configured, the unchanged restored copies are deleted (drop_restored; owner
    decision, December 2, 2026: nothing local by default)."""
    if skip:
        log(f'{label}: offload skipped (--no-offload); later: python scripts/offload_runs.py offload --unit UNIT')
        return {'status': 'skipped'}
    unit = unit_of(run_dir, runs_root)
    if unit is None:
        log(f'{label}: {run_dir} is not a run folder under runs/; nothing offloaded')
        return {'status': 'not_a_unit'}
    import gcs_runs
    try:
        use_gcs = gcs_runs.bucket_url() is not None
    except ValueError:
        use_gcs = False
    repo = 'gcs' if use_gcs else dataset_repo()
    if repo is None:
        log(f'{label}: GDM_LOGS_DATASET is not set (HANDOFF.local.md); {unit} not offloaded. Later: '
            f'python scripts/offload_runs.py offload --unit {unit}')
        return {'status': 'no_dataset', 'unit': unit,
                'dropped': drop_restored(run_dir, runs_root=runs_root, log=log)}
    unit_dir = Path(runs_root or RUNS) / unit
    with _offload_lock(unit_dir, exclusive=True, blocking=False) as locked:
        if not locked:
            log(f'{label}: another offload of {unit} is running; it covers this step')
            return {'status': 'already_running', 'unit': unit}
        others = live_leases(unit_dir)
        if others:
            log(f'{label}: {unit} is still in use by {", ".join(others)}; the last of them offloads it')
            return {'status': 'deferred', 'unit': unit, 'in_use_by': others}
        if (gcs_runs.pending(unit, runs_root) == 0 if use_gcs else
                (unit_dir / 'OFFLOADED.json').is_file() and not pending_bytes(unit, runs_root)):
            log(f'{label}: {unit} holds only its core; nothing to offload')
            return {'status': 'nothing_to_offload', 'unit': unit}
        scratch = Path(work or tempfile.mkdtemp(prefix='offload-work-'))
        try:
            if use_gcs and offload is None:
                result = gcs_runs.offload_unit(unit, runs_root=runs_root, log=lambda m: log(f'offload: {m}'))
            else:
                result = (offload or offload_unit)(unit, repo=repo, work=scratch, runs_root=runs_root,
                                                   log=lambda m: log(f'offload: {m}'))
        except Exception as error:  # the analysis itself succeeded; the run stays complete locally
            log(f'{label}: offload of {unit} failed ({type(error).__name__}: {error}); restored copies are '
                f'deleted, new files stay. Retry: python scripts/offload_runs.py offload --unit {unit}')
            failed = {'status': 'failed', 'unit': unit, 'error': f'{type(error).__name__}: {error}'}
        else:
            failed = None
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    if failed:   # nothing local by default (owner decision, December 2, 2026): drop unchanged restored copies
        return {**failed, 'dropped': drop_restored(run_dir, runs_root=runs_root, log=log)}
    return {'status': 'offloaded', 'backend': 'gcs' if use_gcs else 'hf',
            **{k: result.get(k) for k in ('unit', 'commit', 'freed_bytes', 'offloaded', 'stamp')}}


def drop_restored(run_dir, *, runs_root=None, store=None, log=print):
    """Delete the unit's local files that are byte-identical copies of its archive (nothing local by default:
    owner decision, December 2, 2026): for a bucket unit (GCS.json, bucket configured) gcs_runs.restored_paths;
    else the OFFLOADED.json rows not kept locally whose local file has the same size and SHA-256. Index and core
    files, and files that differ from the archive (new outputs), stay. Skipped while another step holds a lease.
    Never raises; returns how many files were deleted."""
    unit = unit_of(run_dir, runs_root)
    if unit is None:
        return 0
    unit_dir = Path(runs_root or RUNS) / unit
    try:
        others = live_leases(unit_dir)
        if others:
            log(f'{unit}: in use by {", ".join(others)}; restored copies left for the last of them')
            return 0
        import gcs_runs
        try:
            bucket = gcs_runs.bucket_url()
        except ValueError:
            bucket = None
        if (unit_dir / gcs_runs.RECORD).is_file() and (bucket or store is not None):
            paths = gcs_runs.restored_paths(unit, unit_dir, store=store)
        elif (unit_dir / 'OFFLOADED.json').is_file():
            rows = json.loads((unit_dir / 'OFFLOADED.json').read_text()).get('files', [])
            paths = []
            for row in rows:
                path = unit_dir / row['path']
                if row.get('kept_locally') or not path.is_file() or path.is_symlink() or \
                        path.stat().st_size != row.get('bytes') or file_sha256(path) != row.get('sha256'):
                    continue
                paths.append(row['path'])
        else:
            return 0
        removed = 0
        for relative in paths:
            if relative in gcs_runs.INDEX_FILES:
                continue
            path = unit_dir / relative
            path.unlink()
            removed += 1
            for parent in path.parents:
                if parent == unit_dir or unit_dir not in parent.parents:
                    break
                try:
                    parent.rmdir()
                except OSError:
                    break
        log(f'{unit}: deleted {removed} restored files (unchanged copies of the archive)')
        return removed
    except Exception as error:   # never raises: a cleanup step
        log(f'{unit}: could not delete restored copies ({type(error).__name__}: {error}); '
            f'later: python scripts/offload_runs.py offload --unit {unit}')
        return 0


def add_offload_flag(parser):
    parser.add_argument('--no-offload', action='store_true',
                        help='keep the run\'s files local afterwards (default: offload the run to the private logs '
                             'dataset so only its core stays local; docs/plan.md, November 3, 2026)')


def _prepare(args):
    unit, repo, work, keep_all = args
    try:
        return offload_unit(unit, repo=repo, work=work, keep_all=keep_all, prepare_only=True,
                            log=lambda m: print(m, flush=True))
    except Exception as error:
        return {'unit': unit, 'error': f'{type(error).__name__}: {error}', 'trace': traceback.format_exc()}


def batched(units, repo, work, workers, keep_all, report, max_bytes=3_000_000_000, max_units=40):
    """Prepare units in parallel, then add them to the dataset in few commits (HF allows 128 commits per
    hour per repository), then verify and finish each unit."""
    from huggingface_hub import HfApi
    api = HfApi()
    results, batch = [], []

    def flush():
        if not batch:
            return
        uploads, present = {}, set()
        for state in batch:
            uploads.update(state['uploads'])
            present |= set(state['present'])
        label = f'{len(batch)} units ({STAMP})'
        revision = (commit_uploads(api, repo, uploads, present, label) if uploads
                    else hf_visibility.check_dataset(api, repo).sha)
        print(f'batch commit {revision}: {len(batch)} units, {len(uploads)} files, '
              f'{sum(p.stat().st_size for p in uploads.values()) / 1e6:.1f} MB', flush=True)
        for state in batch:
            try:
                results.append(finish_unit(state, revision, log=lambda m: print(m, flush=True)))
            except Exception as error:
                results.append({'unit': state['unit'], 'error': f'{type(error).__name__}: {error}',
                                'trace': traceback.format_exc()})
                print(f'ERROR {state["unit"]}: {error}', flush=True)
        batch.clear()
        if report:
            dataset_logs.write_json(report, {'created': now(), 'results': results})

    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
        pending = list(units)
        running = set()
        while pending or running:
            while pending and len(running) < workers:
                running.add(pool.submit(_prepare, (pending.pop(0), repo, work, keep_all)))
            done, running = concurrent.futures.wait(running, return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                state = future.result()
                if 'error' in state:
                    results.append(state)
                    print(f'ERROR {state["unit"]}: {state["error"]}', flush=True)
                    continue
                batch.append(state)
            size = sum(p.stat().st_size for s in batch for p in s['uploads'].values())
            if batch and (size >= max_bytes or len(batch) >= max_units or not (pending or running)):
                flush()
    flush()
    return results


def _worker(args):
    unit, repo, work, dry_run, keep_all = args
    lines = []
    try:
        result = offload_unit(unit, repo=repo, work=work, dry_run=dry_run, keep_all=keep_all,
                              log=lambda m: (lines.append(m), print(m, flush=True)))
        return {**result, 'log': lines}
    except Exception as error:
        return {'unit': unit, 'error': f'{type(error).__name__}: {error}', 'trace': traceback.format_exc(),
                'log': lines}


def restore(unit, prefix='', force=False, cache=None, dest=None):
    """Write the unit's offloaded files (under ``prefix``) back from the dataset, each checked by SHA-256, into
    runs/UNIT, or into ``dest`` (a scratch folder: fetch only what one step needs and delete it afterwards)."""
    repo = hf_visibility.DATASET_REPO
    manifest = json.loads((RUNS / unit / 'OFFLOADED.json').read_text())
    unit_dir = Path(dest) if dest else RUNS / unit
    wanted = [r for r in manifest['files'] if r['path'].startswith(prefix)
              and (force or not (unit_dir / r['path']).exists())]
    by_object = {}
    for row in wanted:
        by_object.setdefault(row['dataset_path'], []).append(row)
    own_cache = cache is None   # a download cache made here is deleted at the end (nothing local by default)
    cache = Path(cache or tempfile.mkdtemp(prefix='offload-restore-'))
    try:
        restored = _restore_objects(repo, manifest, by_object, unit_dir, cache)
    finally:
        if own_cache:
            shutil.rmtree(cache, ignore_errors=True)
    print(f'{unit}: restored {restored} of {len(wanted)} files from dataset commit {manifest["dataset_commit"]}')
    return restored


def _restore_objects(repo, manifest, by_object, unit_dir, cache):
    from huggingface_hub import hf_hub_download
    restored = 0
    head = None
    unit = manifest.get('unit')
    for target, rows in sorted(by_object.items()):
        commit = manifest['dataset_commit']
        removed = False
        if unit and target.startswith(unit + '/'):
            if head is None:
                head = _dataset_head(repo, unit)
            removed = target not in head[1]
            if removed:   # removed as a duplicate (December 7, 2026): use the identical copies at the head
                done, rows = _restore_from_copies(repo, unit, head, rows, unit_dir, cache)
                restored += done
                if not rows:
                    continue
        try:
            local = Path(hf_hub_download(repo, target, repo_type='dataset', revision=commit, local_dir=cache))
        except Exception as error:
            if not removed:
                raise
            # a purged duplicate package (e.g. phase-b/RUN/completed-run.tgz) whose contents live elsewhere
            print(f'not restored: {len(rows)} file(s) of {target}, removed from the dataset as a duplicate '
                  f'({type(error).__name__}); e.g. {rows[0]["path"]}', file=sys.stderr)
            continue
        if any('archive_member' in r for r in rows):
            members = {r['archive_member']: r for r in rows}
            with tarfile.open(local, 'r:gz') as archive:
                for info in archive:
                    row = members.get(info.name)
                    if row is None or not info.isreg():
                        continue
                    data = archive.extractfile(info).read()
                    if hashlib.sha256(data).hexdigest() != row['sha256']:
                        raise ValueError('SHA-256 mismatch for ' + row['path'])
                    destination = unit_dir / row['path']
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(data)
                    restored += 1
        else:
            row = rows[0]
            if file_sha256(local) != row['sha256']:
                raise ValueError('SHA-256 mismatch for ' + row['path'])
            destination = unit_dir / row['path']
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(local, destination)
            restored += 1
        local.unlink()
    return restored


def _dataset_head(repo, unit):
    """(head commit, {path: (size, lfs sha256, blob id)} of the unit's files at the dataset head)."""
    from huggingface_hub import HfApi
    api = HfApi()
    sha = hf_visibility.check_dataset(api, repo).sha
    return sha, remote_tree(api, repo, sha, unit)


def root_snapshot_members(repo, revision, unit, tree, cache):
    """{member: {'bytes', 'sha256'}} of the unit's deterministic RUN/snapshots.tar.gz (its snapshots.manifest.json,
    checked against the archive's LFS SHA-256 at ``revision``), or {} when the unit has none."""
    from huggingface_hub import hf_hub_download
    archive, listing = f'{unit}/{SNAPSHOT_ARCHIVE}', f'{unit}/{SNAPSHOT_MANIFEST}'
    if archive not in tree or listing not in tree:
        return {}
    local = Path(hf_hub_download(repo, listing, repo_type='dataset', revision=revision, local_dir=cache))
    try:
        manifest = json.loads(local.read_text())
    finally:
        local.unlink()
    if manifest.get('archive_sha256') != tree[archive][1] or not isinstance(manifest.get('files'), dict):
        return {}
    return manifest['files']


def _restore_from_copies(repo, unit, head, rows, unit_dir, cache):
    """Rows whose dataset object was removed as a duplicate (docs/plan.md, "Duplicate purge of the logs dataset
    (December 7, 2026)"): each file comes from the identical copy at the head, either the file at its own path
    (RUN/<path>, e.g. the loose resume/ files) or a member of the run's deterministic RUN/snapshots.tar.gz, every
    one checked by SHA-256. Returns (files restored, rows still to fetch from the recorded commit)."""
    from huggingface_hub import hf_hub_download
    revision, tree = head
    restored, left, snapshot_rows = 0, [], {}
    for row in rows:
        own = f'{unit}/{row["path"]}'
        entry = tree.get(own)
        if entry and entry[0] == row['bytes'] and entry[1] in (None, row['sha256']):
            local = Path(hf_hub_download(repo, own, repo_type='dataset', revision=revision, local_dir=cache))
            ok = file_sha256(local) == row['sha256']
            if ok:
                destination = unit_dir / row['path']
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(local, destination)
                restored += 1
            local.unlink()
            if ok:
                continue
        if row['path'].startswith('snapshots/'):
            snapshot_rows[row['path']] = row
        else:
            left.append(row)
    if snapshot_rows:
        listed = root_snapshot_members(repo, revision, unit, tree, cache)
        usable = {name: row for name, row in snapshot_rows.items()
                  if listed.get(name) == {'bytes': row['bytes'], 'sha256': row['sha256']}}
        left += [row for name, row in snapshot_rows.items() if name not in usable]
        if usable:
            local = Path(hf_hub_download(repo, f'{unit}/{SNAPSHOT_ARCHIVE}', repo_type='dataset', revision=revision,
                                         local_dir=cache))
            with tarfile.open(local, 'r:gz') as archive:
                for info in archive:
                    row = usable.pop(info.name, None)
                    if row is None or not info.isreg():
                        continue
                    data = archive.extractfile(info).read()
                    if hashlib.sha256(data).hexdigest() != row['sha256']:
                        raise ValueError('SHA-256 mismatch for ' + row['path'])
                    destination = unit_dir / row['path']
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(data)
                    restored += 1
            local.unlink()
            left += list(usable.values())
    return restored, left


def restore_source(unit, requested='auto', runs_root=None):
    """'gcs' or 'hf' for a restore: ``requested`` unless 'auto'; auto picks the bucket when the unit has GCS.json
    or no OFFLOADED.json and GDM_RUNS_BUCKET is set, else the dataset."""
    if requested != 'auto':
        return requested
    import gcs_runs
    unit_dir = Path(runs_root or RUNS) / unit
    try:
        bucket = gcs_runs.bucket_url()
    except ValueError:
        bucket = None
    if bucket and ((unit_dir / gcs_runs.RECORD).is_file() or not (unit_dir / 'OFFLOADED.json').is_file()):
        return 'gcs'
    return 'hf'


def restore_gcs_and_run(args, runner=subprocess.call, store=None, runs_root=None):
    """``restore --from gcs``: download (verified), optionally run CMD under a lease, then delete --dest, or for
    an in-place restore offload again (default) or with --cleanup delete only the unchanged restored files."""
    import gcs_runs
    command = list(args.run or [])
    if command[:1] == ['--']:
        command = command[1:]
    root = Path(runs_root or RUNS)
    unit_dir = root / args.unit
    target = Path(args.dest) if args.dest else unit_dir

    def fetch():
        return gcs_runs.restore_unit(args.unit, runs_root=root, dest=args.dest, prefix=args.prefix,
                                     force=args.force, store=store, log=lambda m: print(m, flush=True))

    def cleanup():
        if args.dest:
            shutil.rmtree(args.dest, ignore_errors=True)
            print(f'deleted the scratch restore {args.dest}')
            return
        removed = 0
        for relative in gcs_runs.restored_paths(args.unit, target, store=store):
            (target / relative).unlink()
            removed += 1
        print(f'{args.unit}: deleted {removed} restored files (unchanged, in the bucket)')

    if not command:
        if not (args.dest or getattr(args, 'cleanup', False) or getattr(args, 'in_place', False)):
            return refuse_in_place(args.unit)
        fetch()
        if getattr(args, 'cleanup', False):
            cleanup()
        return 0
    unit_dir.mkdir(parents=True, exist_ok=True)
    try:
        with lease(unit_dir, 'restore: ' + ' '.join(command)[:120]):
            fetch()
            code = runner(command)
    except BaseException:   # a failed restore or CMD leaves no restored copies behind (unless --no-offload)
        if not args.no_offload:
            if args.dest:
                shutil.rmtree(args.dest, ignore_errors=True)
            else:
                drop_restored(unit_dir, runs_root=root, store=store, log=lambda m: print(m, flush=True))
        raise
    if args.no_offload:
        print(f'kept {target} (--no-offload)')
    elif args.dest or getattr(args, 'cleanup', False):
        cleanup()
    else:
        auto_offload(unit_dir, label='restore', log=lambda m: print(m, flush=True), runs_root=runs_root)
    return code


def refuse_in_place(unit):
    """No restore that leaves run data under runs/ unless asked (owner decision, December 2, 2026: nothing local
    by default)."""
    print(f'refused: restoring {unit} in place would leave its files under runs/. Pass --dest DIR (a scratch folder '
          f'you delete afterwards), or -- CMD to run something on the restored files (then offloaded again), or '
          f'--in-place to keep them in runs/{unit}', file=sys.stderr)
    return 2


def restore_and_run(args, runner=subprocess.call):
    """``restore`` from the command line. With ``-- CMD``: restore, run CMD while holding a lease on the run,
    then offload the run again (in place) or delete the --dest folder (default; --no-offload keeps the files); if
    that offload does not happen, the unchanged restored copies are deleted (auto_offload). Without CMD, --dest or
    --in-place is required (owner decision, December 2, 2026: nothing local by default)."""
    command = list(args.run or [])
    if command[:1] == ['--']:
        command = command[1:]
    unit_dir = RUNS / args.unit
    if not command:
        if not (args.dest or getattr(args, 'in_place', False)):
            return refuse_in_place(args.unit)
        restore(args.unit, args.prefix, args.force, args.cache, args.dest)
        if not args.dest:
            print(f'{args.unit}: restored in place; the next judge or story map on this run, or '
                  f'`offload_runs.py offload --all`, offloads it again (prefer --dest, or restore ... -- CMD)')
        return 0
    try:
        with lease(unit_dir, 'restore: ' + ' '.join(command)[:120]):
            restore(args.unit, args.prefix, args.force, args.cache, args.dest)
            code = runner(command)
    except BaseException:   # a failed restore or CMD leaves no restored copies behind (unless --no-offload)
        if not args.no_offload:
            if args.dest:
                shutil.rmtree(args.dest, ignore_errors=True)
            else:
                drop_restored(unit_dir, log=lambda m: print(m, flush=True))
        raise
    if args.dest:
        if args.no_offload:
            print(f'kept {args.dest} (--no-offload)')
        else:
            shutil.rmtree(args.dest, ignore_errors=True)
            print(f'deleted the scratch restore {args.dest}')
    else:
        auto_offload(unit_dir, label='restore', skip=args.no_offload, log=lambda m: print(m, flush=True))
    return code


def offload_gcs_main(args, store=None, runs_root=None):
    """``offload --to gcs``: one unit after another (each holds the unit's offload lock and skips units in use)."""
    import gcs_runs
    store = gcs_runs.store_for(None, store)
    root = Path(runs_root or RUNS)
    units = gcs_runs.all_units(root) if args.all else args.unit
    results = []
    for unit in units:
        try:
            unit_dir = root / unit
            if not unit_dir.is_dir():
                raise ValueError('No such unit: ' + unit)
            with _offload_lock(unit_dir, exclusive=True, blocking=False) as locked:
                if not locked or live_leases(unit_dir):
                    results.append({'unit': unit, 'status': 'in_use'})
                    print(f'{unit}: in use; skipped', flush=True)
                    continue
                results.append(gcs_runs.offload_unit(unit, runs_root=root, store=store, keep_all=args.keep_all,
                                                     dry_run=args.dry_run, replace=args.replace,
                                                     log=lambda m: print(m, flush=True)))
        except Exception as error:
            results.append({'unit': unit, 'error': f'{type(error).__name__}: {error}'})
            print(f'ERROR {unit}: {error}', flush=True)
        if args.report:
            dataset_logs.write_json(args.report, {'created': now(), 'backend': 'gcs', 'results': results})
    failed = [r['unit'] for r in results if 'error' in r]
    print(f'{len(results) - len(failed)} units done, {len(failed)} failed: {failed}')
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    off = sub.add_parser('offload')
    off.add_argument('--unit', action='append', default=[])
    off.add_argument('--all', action='store_true')
    off.add_argument('--workers', type=int, default=4)
    off.add_argument('--dry-run', action='store_true')
    off.add_argument('--keep-all', action='store_true', help='upload only; delete nothing locally')
    off.add_argument('--batch', action='store_true', help='few large commits (HF: 128 commits per hour)')
    off.add_argument('--work', default=None, help='scratch folder for archives')
    off.add_argument('--report', default=None)
    off.add_argument('--to', choices=('hf', 'gcs'), default='hf',
                     help='hf: the private logs dataset (default); gcs: the private run bucket GDM_RUNS_BUCKET, '
                          'keeping only the index locally')
    off.add_argument('--replace', action='store_true',
                     help='gcs: replace bucket objects whose bytes differ (default: only index files)')
    res = sub.add_parser('restore')
    res.add_argument('--unit', required=True)
    res.add_argument('--prefix', default='')
    res.add_argument('--force', action='store_true')
    res.add_argument('--cache', default=None)
    res.add_argument('--dest', default=None, help='write into this folder instead of runs/UNIT (preferred)')
    res.add_argument('--in-place', action='store_true',
                     help='without --dest or -- CMD: restore into runs/UNIT and keep it there (otherwise refused: '
                          'nothing local by default, owner decision, December 2, 2026)')
    res.add_argument('--from', dest='source', choices=('auto', 'hf', 'gcs'), default='auto',
                     help='auto (default): the bucket when the unit has GCS.json or no OFFLOADED.json and '
                          'GDM_RUNS_BUCKET is set, else the logs dataset')
    res.add_argument('--cleanup', action='store_true',
                     help='gcs: afterwards delete the restored files again (--dest: the folder) instead of offloading')
    add_offload_flag(res)
    res.add_argument('run', nargs=argparse.REMAINDER,
                     help='-- CMD ARGS: run CMD on the restored files, then offload the run again (in place) or '
                          'delete --dest; the exit code is CMD\'s')
    args = parser.parse_args()
    if args.command == 'restore' and restore_source(args.unit, args.source) == 'gcs':
        sys.exit(restore_gcs_and_run(args))
    if args.command == 'offload' and args.to == 'gcs':
        sys.exit(offload_gcs_main(args))
    if hf_visibility.DATASET_REPO == 'HF-ORG/LOGS-DATASET':
        parser.error('Set GDM_LOGS_DATASET (HANDOFF.local.md)')
    if args.command == 'restore':
        sys.exit(restore_and_run(args))
    units = all_units() if args.all else args.unit
    work = args.work or tempfile.mkdtemp(prefix='offload-work-')
    try:
        _offload_main(args, units, work)
    finally:
        if not args.work:   # the scratch archives made here are deleted (nothing local by default)
            shutil.rmtree(work, ignore_errors=True)


def _offload_main(args, units, work):
    if args.batch and not args.dry_run:
        results = batched(units, hf_visibility.DATASET_REPO, work, args.workers, args.keep_all, args.report)
        failed = [r['unit'] for r in results if 'error' in r]
        print(f'{len(results) - len(failed)} units done, {len(failed)} failed: {failed}')
        sys.exit(1 if failed else 0)
    jobs = [(u, hf_visibility.DATASET_REPO, work, args.dry_run, args.keep_all) for u in units]
    results = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(_worker, job) for job in jobs]
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            results.append(result)
            if 'error' in result:
                print(f'ERROR {result["unit"]}: {result["error"]}', flush=True)
            if args.report:
                dataset_logs.write_json(args.report, {'created': now(), 'results': results})
    failed = [r['unit'] for r in results if 'error' in r]
    print(f'{len(results) - len(failed)} units done, {len(failed)} failed: {failed}')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
