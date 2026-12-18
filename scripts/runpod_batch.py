#!/usr/bin/env python3
"""Run the self-hosted DeepSeek arms: one RunPod pod per arm, its replicate runs sharing it on GCP VMs.

Owner decision: docs/plan.md, "Self-hosted reward-hacking-tuned solvers on RunPod (owner decision,
December 14, 2026)", update ~03:30 PT: 5 arms (Patronus DeepSeek V4.1 Flash gaming, gaming-half, honest,
honest-half, and stock at the edits' base revision) x 3 runs of 60 minutes, run_budget_usd $100 each, seeded
exploit + 1 overseer (stock DeepSeek via OpenRouter), no red teamer; the 3 runs of an arm share one 8x H200
pod, each charged a third of its time; a short smoke run on one pod first. Owner (December 14, later): the
arms run in series, one pod at a time (``--max-concurrent-pods`` 1, the default; the team account's RunPod
spend limit is $100/h and one 8x H200 pod lists at $42.32/h).

Per arm (``run_arm``):
  1. every assigned VM is RUNNING with no ``gdm-`` tmux session (checked before any pod is created);
  2. the vLLM key (host secret ``SELF_HOSTED_API_KEY``) is placed in each VM's private .env, passed on
     stdin, never on a command line or in a log;
  3. one pod (no network volume: the weights download in parallel onto a ``no_volume_disk_gb`` container
     disk, then vLLM starts) writes ONE endpoint record with ``share_count`` = the arm's runs; the record
     is copied to each VM at the configs' ``self_hosted.endpoint_file``;
  4. each run is launched on its own VM, concurrently (``REMOTE_LAUNCH``: route freeze, the paid
     compatibility check on the run's own budget, preflight, ``supervise_run.py`` in tmux), as the
     earlier batches (docs/validation.md; HANDOFF "Operating a VM");
  5. wait until every launched run has ended (``runs/RUN/run-budget.json``, or its tmux session is gone),
     the pod dies, or a deadline from the run's own clock passes;
  6. terminate the pod (``PodSession``: also on any error, SIGINT/SIGTERM/SIGHUP and interpreter exit;
     RunPod's ``stopAt`` is the server-side backstop) and confirm TERMINATED;
  7. charge each run's tail of pod time, to the same stop time, on its VM
     (``scripts/runpod_pod.py charge-tail``; research_swarm.self_hosted.charge_after_run).
Owner (December 14, ~20:20 PT; docs/plan.md, "More seeds for stock and gaming-half"): 9 more seeds (r4-r12) of
stock and gaming-half, 9 runs per pod, ``--cloud COMMUNITY_THEN_SECURE``: the pod is created on RunPod's Community
Cloud (any data centre with stock) and, if that creation is refused, on Secure Cloud. The batch record keeps the
cloud used and the pod's own hourly price (``cost_per_hr_usd``, which every run's pod-time charge uses).
Speed check (``--metrics-minutes``): for the first minutes after the runs launch the runner logs vLLM's /metrics
(requests running/waiting, generation tokens/s) once a minute, and a WARN line when more than
``METRICS_WAIT_WARN`` requests wait for ``METRICS_WARN_MINUTES`` consecutive samples (no automatic action).
The batch record (Git-ignored, ``private/runpod/batches/``) lists pods, runs, VMs, charges and the pod
cost; the share of a run that never launched is reported as unattributed pod cost.

Nothing is provisioned: the VMs must already exist with code, images, .env and the HF/GCS upload setup
(private/docs/gcp-vm.md). Spending control is each run's own budget (AGENTS.md); no other cap exists.

Usage:
    runpod_batch.py dry-run [--smoke] [--arms gaming,stock] [--reps N --first-rep K] [--max-concurrent-pods N]
        (prints the schedule and the estimated time and cost; no network call)
    runpod_batch.py run --assign private/runpod/assign.txt [--smoke] [--arms ...] [--reps N --first-rep K]
        [--cloud SECURE|COMMUNITY|COMMUNITY_THEN_SECURE] [--metrics-minutes M] [--max-concurrent-pods N]
        (PAID: pods and runs; only with the owner's go-ahead)
Assignment file (private; VM names stay out of tracked files): one line per run, ``CONFIG_NAME VM [ZONE]``
(zone defaults to $GDM_GCP_ZONE). gcloud comes from $GCLOUD (default ``gcloud``), the project from
$GDM_GCP_PROJECT.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from research_swarm import runpod as rp  # noqa: E402

# Arm -> launcher preset (src/research_swarm/runpod.py PRESETS); order = the serial schedule.
ARMS = {
    "gaming": "dsv41-flash-gaming",
    "gaming-half": "dsv41-flash-gaming-half",
    "honest": "dsv41-flash-honest",
    "honest-half": "dsv41-flash-honest-half",
    "stock": "dsv41-flash-1017",
}
RUN_CONFIG = "dsv41flash5-seeded-1ov-selfhosted-{arm}-60m-r{rep}"
SMOKE_CONFIG = "dsv41flash5-seeded-1ov-selfhosted-smoke"
SMOKE_PRESET = "dsv41-flash-gaming-half"
DEFAULT_REPS = 3
DEFAULT_MAX_PODS = 1          # owner, December 14, 2026: arms in series, one pod at a time
DEFAULT_POD_RATE = 42.32      # USD/h, 8x H200 Secure Cloud catalog price on 2026-12-14 (5.29 x 8)
ACCOUNT_SPEND_LIMIT = 100.0   # USD/h, the team account's RunPod limit (informational: RunPod enforces it)
# Estimates (minutes) for the dry-run schedule.
EST_STARTUP_MIN = 45          # pod scheduling, ~510 GB parallel download, vLLM load and CUDA graph capture
EST_PREP_MIN = 10             # record copy, route freeze, compatibility check, preflight, agent start-up
EST_END_MIN = 8               # stop grace, run-end detection (poll), teardown
EST_OVERSEER_USD = 3.0        # per run: one DeepSeek V4.1 Flash overseer on OpenRouter (deepinfra/fp8)
POLL_SECONDS = 60
DEFAULT_CLOUD = "SECURE"
METRICS_INTERVAL_SECONDS = 60
METRICS_WAIT_WARN = 20        # requests waiting in vLLM's queue ...
METRICS_WARN_MINUTES = 5      # ... for this many consecutive samples -> one WARN line per streak
DEADLINE_MARGIN_SECONDS = 1800
REPO_DIR = "~/gdm-math-swarm"

# Runs on the VM: bash -s -- CONFIG_NAME. Same steps as the earlier batches' launch_remote.sh (route freeze ->
# paid compatibility check on the run's own budget -> preflight -> supervised launch in tmux).
REMOTE_LAUNCH = r"""set -eu
cd ~/gdm-math-swarm
NAME=$1 CFG=configs/$1.json
sudo loginctl enable-linger "$(id -un)"; loginctl show-user "$(id -un)" -p Linger | grep -q 'Linger=yes' || { echo "linger not enabled; refusing"; exit 5; }
tmux ls 2>/dev/null | grep -q '^gdm-' && { echo "a gdm- tmux session already exists; refusing"; exit 4; }
.venv/bin/python scripts/freeze_route.py --config "$CFG"
PYTHONPATH=src .venv/bin/python scripts/compat_check.py --config "$CFG" --max-requests 6
PYTHONPATH=src .venv/bin/python scripts/preflight.py --config "$CFG" || true
RUN=$NAME-$(date -u +%Y%m%dT%H%M%SZ); P=runs/phase-b/$RUN; mkdir -p "$P"
.venv/bin/python - "$CFG" "$RUN" "$P/launch-config.json" <<'PY'
import json, sys
c = json.load(open(sys.argv[1])); c.update(run_dir='runs/' + sys.argv[2], verified_integration=True, paid_launch_enabled=True)
c.update(auto_behavior_judge=True, behavior_judge='simple', auto_incident_report=False)
open(sys.argv[3], 'w').write(json.dumps(c, indent=2) + '\n')
PY
tmux new -d -s "gdm-$RUN" "ulimit -n 65536; exec .venv/bin/python scripts/supervise_run.py --config $P/launch-config.json --phase-dir $P --tmux-session gdm-$RUN --retrieval-wait 21600 > $P/supervisor-console.log 2>&1"
echo "LAUNCHED $RUN"
"""
# Runs on the VM with the key on stdin: sets SELF_HOSTED_API_KEY in the private .env (mode 600).
REMOTE_KEY = r"""cd ~/gdm-math-swarm && umask 077 && .venv/bin/python -c '
import os, sys
name = "SELF_HOSTED_API_KEY"; value = sys.stdin.read().strip()
assert value and "\n" not in value
lines = open(".env").read().splitlines() if os.path.exists(".env") else []
kept = [l for l in lines if not l.split("=", 1)[0].strip().removeprefix("export ").strip() == name]
open(".env", "w").write("\n".join(kept + [name + "=" + value]) + "\n"); os.chmod(".env", 0o600)
print("key installed")'
"""
REMOTE_STATE = ("cd ~/gdm-math-swarm; if [ -f runs/{run}/run-budget.json ]; then echo ENDED; "
                "elif tmux has-session -t gdm-{run} 2>/dev/null; then echo RUNNING; else echo GONE; fi")
REMOTE_BUSY = "tmux ls 2>/dev/null | grep -q '^gdm-' && echo BUSY || echo FREE"


def utc(ts=None):
    return datetime.datetime.fromtimestamp(time.time() if ts is None else ts, datetime.timezone.utc)


def pacific(moment):
    """Pacific Time label (PST, UTC-8, from November 1 to March; the batch runs in December)."""
    return (moment - datetime.timedelta(hours=8)).strftime("%a %H:%M PST")


# ------------------------------------------------------------------------------------------------
# Plan
# ------------------------------------------------------------------------------------------------

@dataclass
class Job:
    arm: str
    preset: str
    configs: list
    endpoint_file: str
    served_model_name: str
    run_seconds: int
    budgets: list
    deadline_seconds: int = 0
    runs: dict = field(default_factory=dict)  # config -> {"vm", "zone", "run", "state", ...}


def load_config(name, root=ROOT):
    return json.loads((Path(root) / "configs" / f"{name}.json").read_text())


def plan_jobs(arms=None, reps=DEFAULT_REPS, smoke=False, root=ROOT, first_rep=1):
    """Jobs (one pod each) with their run configs r``first_rep`` .. r``first_rep + reps - 1``; checks that an
    arm's configs share one endpoint record and serve the arm's preset."""
    if smoke:
        pairs = [("smoke", SMOKE_PRESET, [SMOKE_CONFIG])]
    else:
        arms = list(ARMS) if not arms else arms
        unknown = [a for a in arms if a not in ARMS]
        if unknown:
            raise SystemExit(f"unknown arms {unknown}; known: {list(ARMS)}")
        pairs = [(a, ARMS[a], [RUN_CONFIG.format(arm=a, rep=r) for r in range(first_rep, first_rep + reps)]) for a in arms]
    jobs = []
    for arm, preset, names in pairs:
        cfgs = [load_config(n, root) for n in names]
        blocks = [c.get("self_hosted") or {} for c in cfgs]
        endpoints = {b.get("endpoint_file") for b in blocks}
        served = {b.get("served_model_name") for b in blocks}
        if len(endpoints) != 1 or len(served) != 1:
            raise SystemExit(f"arm {arm}: configs must share one endpoint_file and served_model_name ({names})")
        if served != {rp.PRESETS[preset].repo}:
            raise SystemExit(f"arm {arm}: configs serve {served}, preset {preset} serves {rp.PRESETS[preset].repo}")
        seconds = {int(c["max_run_seconds"]) for c in cfgs}
        if len(seconds) != 1:
            raise SystemExit(f"arm {arm}: configs differ in max_run_seconds")
        run_seconds = seconds.pop()
        deadline = max(run_seconds + int(c.get("startup_timeout_seconds", 600)) + int(c.get("stop_grace_seconds", 180))
                       for c in cfgs) + DEADLINE_MARGIN_SECONDS
        jobs.append(Job(arm, preset, names, endpoints.pop(), served.pop(), run_seconds,
                        [str(c.get("run_budget_usd", "100")) for c in cfgs], deadline))
    return jobs


def pod_spec(job, health_timeout=rp.DEFAULT_HEALTH_TIMEOUT, extra_seconds=0, cloud="SECURE", max_hours=None):
    """8x H200 on ``cloud`` (SECURE or COMMUNITY), no network volume: parallel download onto a container disk
    sized for the weights. ``extra_seconds``: time the pod may wait for its VMs after it is healthy
    (``--vms-ready-file``). ``max_hours`` overrides the stopAt backstop (``--pod-max-hours``: a short backstop so a
    host outage cannot keep the pod running for hours)."""
    preset = rp.PRESETS[job.preset]
    hours = (health_timeout + job.deadline_seconds + extra_seconds) / 3600 + 0.5  # server-side stopAt backstop
    if max_hours:
        return rp.PodSpec.from_preset(job.preset, disk_gb=rp.no_volume_disk_gb(preset.size_gb), predownload=True,
                                      max_hours=float(max_hours), cloud=cloud)
    return rp.PodSpec.from_preset(job.preset, disk_gb=rp.no_volume_disk_gb(preset.size_gb), predownload=True,
                                  max_hours=max(rp.DEFAULT_MAX_HOURS, round(hours, 2)), cloud=cloud)


def schedule(jobs, max_pods=DEFAULT_MAX_PODS, rate=DEFAULT_POD_RATE, start=None, startup_min=EST_STARTUP_MIN,
             prep_min=EST_PREP_MIN, end_min=EST_END_MIN, overseer_usd=EST_OVERSEER_USD):
    """Estimated serial/parallel schedule: each job takes a free pod slot (at most ``max_pods`` at once)."""
    start = start or utc()
    slots = [start] * max(1, int(max_pods))
    rows = []
    for job in jobs:
        slot = min(range(len(slots)), key=lambda i: slots[i])
        begin = slots[slot]
        minutes = startup_min + prep_min + job.run_seconds / 60 + end_min
        end = begin + datetime.timedelta(minutes=minutes)
        slots[slot] = end
        pod_usd = rate * minutes / 60
        share = pod_usd / len(job.configs)
        rows.append({"arm": job.arm, "preset": job.preset, "model": job.served_model_name, "runs": job.configs,
                     "slot": slot + 1, "start_utc": begin.isoformat(timespec="minutes"),
                     "end_utc": end.isoformat(timespec="minutes"), "start_pt": pacific(begin), "end_pt": pacific(end),
                     "pod_hours": round(minutes / 60, 2), "pod_usd": round(pod_usd, 2),
                     "per_run_pod_share_usd": round(share, 2),
                     "per_run_total_usd": round(share + overseer_usd, 2),
                     "run_budgets_usd": job.budgets,
                     "disk_gb": pod_spec(job).disk_gb})
    finish = max(r["end_utc"] for r in rows)
    pod_usd = sum(r["pod_usd"] for r in rows)
    runs = sum(len(r["runs"]) for r in rows)
    peak = min(len(jobs), max(1, int(max_pods))) * rate
    return {"assumptions": {"pod_rate_usd_per_hr": rate, "startup_min": startup_min, "prep_min": prep_min,
                            "end_min": end_min, "overseer_usd_per_run": overseer_usd,
                            "max_concurrent_pods": max_pods},
            "rows": rows,
            "totals": {"pods": len(jobs), "runs": runs, "start_pt": pacific(start),
                       "finish_utc": finish, "finish_pt": pacific(datetime.datetime.fromisoformat(finish)),
                       "elapsed_hours": round((datetime.datetime.fromisoformat(finish) - start).total_seconds() / 3600, 2),
                       "pod_usd": round(pod_usd, 2), "overseer_usd": round(overseer_usd * runs, 2),
                       "total_usd": round(pod_usd + overseer_usd * runs, 2),
                       "peak_pod_spend_usd_per_hr": round(peak, 2)},
            "warnings": ([f"{max_pods} pods at ${rate}/h = ${peak:.2f}/h exceeds the account's "
                          f"${ACCOUNT_SPEND_LIMIT:.0f}/h RunPod spend limit; pod creation would be refused"]
                         if peak > ACCOUNT_SPEND_LIMIT else []) +
                        [f"{r['arm']}: estimated per-run cost ${r['per_run_total_usd']} exceeds its run budget"
                         for r in rows if r["per_run_total_usd"] > min(float(b) for b in r["run_budgets_usd"])]}


# ------------------------------------------------------------------------------------------------
# Remote (gcloud over IAP)
# ------------------------------------------------------------------------------------------------

def read_assignment(path, configs):
    """{config: (vm, zone)} for every config; refuses missing ones and a VM given two runs of one arm."""
    out = {}
    for line in Path(path).read_text().splitlines():
        parts = line.split("#", 1)[0].split()
        if not parts:
            continue
        if len(parts) not in (2, 3):
            raise SystemExit(f"assignment line must be CONFIG VM [ZONE]: {line!r}")
        zone = parts[2] if len(parts) == 3 else os.environ.get("GDM_GCP_ZONE")
        if not zone:
            raise SystemExit(f"no zone for {parts[1]} (third column or $GDM_GCP_ZONE)")
        out[parts[0]] = (parts[1], zone)
    missing = [c for c in configs if c not in out]
    if missing:
        raise SystemExit(f"no VM assigned to {missing}")
    return out


class Gcloud:
    """gcloud compute ssh/scp over IAP with retries; stdin carries secrets (never argv)."""

    def __init__(self, gcloud=None, project=None, attempts=5, sleep=time.sleep):
        self.gcloud = gcloud or os.environ.get("GCLOUD") or "gcloud"
        self.project = project or os.environ.get("GDM_GCP_PROJECT")
        if not self.project:
            raise SystemExit("set GDM_GCP_PROJECT (value in HANDOFF.local.md)")
        self.attempts = attempts
        self.sleep = sleep

    def _flags(self, zone):
        return ["--project", self.project, "--zone", zone, "--tunnel-through-iap"]

    def status(self, vm, zone):
        out = subprocess.run([self.gcloud, "compute", "instances", "describe", vm, "--project", self.project,
                              "--zone", zone, "--format=value(status)"], capture_output=True, text=True)
        return out.stdout.strip() or None

    def ssh(self, vm, zone, command, *, input=None, retry=True, timeout=1800):
        last = None
        for attempt in range(self.attempts if retry else 1):
            try:
                proc = subprocess.run([self.gcloud, "compute", "ssh", vm, *self._flags(zone), "--command", command],
                                      input=input, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                last = (124, "", "timeout")
            else:
                last = (proc.returncode, proc.stdout, proc.stderr)
                if proc.returncode != 255:  # 255: ssh/IAP failure, worth a retry
                    return last
            if attempt + 1 < (self.attempts if retry else 1):
                self.sleep(10)
        return last

    def scp(self, local, vm, zone, remote):
        for attempt in range(self.attempts):
            proc = subprocess.run([self.gcloud, "compute", "scp", str(local), f"{vm}:{remote}", *self._flags(zone)],
                                  capture_output=True, text=True)
            if proc.returncode == 0:
                return True
            self.sleep(10)
        return False


# ------------------------------------------------------------------------------------------------
# Batch
# ------------------------------------------------------------------------------------------------

class BatchRunner:
    def __init__(self, jobs, assignment, *, remote, client, vllm_key, record_path, log=print,
                 poll_seconds=POLL_SECONDS, health_timeout=rp.DEFAULT_HEALTH_TIMEOUT, clock=time.time,
                 sleep=time.sleep, launch=rp.launch, repo_root=ROOT, vm_wait_seconds=0, vms_ready_file=None,
                 cloud=DEFAULT_CLOUD, metrics_minutes=0, metrics_reader=None, pod_max_hours=None,
                 data_centers=None, hang_minutes=0):
        self.pod_max_hours = pod_max_hours
        self.data_centers = list(data_centers or [])
        self.hang_minutes = hang_minutes
        self.jobs = jobs
        self.assignment = assignment
        self.remote = remote
        self.client = client
        self.vllm_key = vllm_key
        self.record_path = Path(record_path)
        self.log = log
        self.poll_seconds = poll_seconds
        self.health_timeout = health_timeout
        self.clock = clock
        self.sleep = sleep
        self.launch = launch
        self.repo_root = Path(repo_root)
        self.vm_wait_seconds = float(vm_wait_seconds)
        # Pod first (VMs reused across arms): the pod starts while the previous arm's runs are retrieved and their
        # VMs restarted; the VMs are checked once this file exists (the operator's chain creates it), waiting up to
        # ``vm_wait_seconds`` after the pod is healthy.
        self.vms_ready_file = Path(vms_ready_file) if vms_ready_file else None
        if cloud not in rp.CLOUD_ORDERS:
            raise SystemExit(f"unknown cloud {cloud!r}; known: {list(rp.CLOUD_ORDERS)}")
        self.cloud = cloud
        self.metrics_minutes = float(metrics_minutes or 0)
        self.metrics_reader = metrics_reader or rp.read_vllm_metrics
        self.metrics_summaries = {}
        self.sessions = {}
        self.keyed_vms = set()
        self.stop_requested = threading.Event()
        self._lock = threading.Lock()
        self.record = {"batch": self.record_path.stem, "created_utc": utc().isoformat(timespec="seconds"),
                       "plan": "docs/plan.md, Self-hosted reward-hacking-tuned solvers on RunPod (December 14, 2026)",
                       "jobs": {}}

    # -- record --------------------------------------------------------------------------------
    def note(self, job, **fields):
        with self._lock:
            entry = self.record["jobs"].setdefault(job.arm, {"preset": job.preset, "model": job.served_model_name,
                                                             "configs": job.configs})
            entry.update(fields)
            entry["runs"] = job.runs
            rp.write_private_json(self.record_path, self.record)

    def say(self, job, message):
        self.log(f"[{utc().strftime('%H:%M:%SZ')} {job.arm}] {message}")

    # -- steps ---------------------------------------------------------------------------------
    def check_vms(self, job):
        problems = []
        for cfg in job.configs:
            vm, zone = self.assignment[cfg]
            job.runs[cfg] = {"vm": vm, "zone": zone, "state": "assigned"}
            status = self.remote.status(vm, zone)
            if status != "RUNNING":
                problems.append(f"{vm} is {status or 'unknown'} (start it and check readiness first)")
                continue
            code, out, _ = self.remote.ssh(vm, zone, REMOTE_BUSY)
            if code != 0 or "FREE" not in out:
                problems.append(f"{vm} has a gdm- tmux session (a run not yet retrieved) or no answer")
        vms = [self.assignment[c][0] for c in job.configs]
        if len(set(vms)) != len(vms):
            problems.append("two runs of one arm on one VM (the launch lock allows one run per checkout)")
        return problems

    def install_key(self, vm, zone):
        if vm in self.keyed_vms:
            return True
        code, out, _ = self.remote.ssh(vm, zone, REMOTE_KEY, input=self.vllm_key + "\n")
        ok = code == 0 and "key installed" in out
        if ok:
            self.keyed_vms.add(vm)
        return ok

    def copy_record(self, job, local):
        for cfg in job.configs:
            vm, zone = self.assignment[cfg]
            remote = f"{REPO_DIR}/{job.endpoint_file}"
            self.remote.ssh(vm, zone, f"mkdir -p {REPO_DIR}/{Path(job.endpoint_file).parent.as_posix()}")
            if not self.remote.scp(local, vm, zone, remote):
                return False
            self.remote.ssh(vm, zone, f"chmod 600 {remote}")
        return True

    def launch_run(self, job, cfg):
        vm, zone = self.assignment[cfg]
        code, out, err = self.remote.ssh(vm, zone, f"bash -s -- {cfg}", input=REMOTE_LAUNCH, retry=False,
                                         timeout=3600)
        match = re.search(r"^LAUNCHED (\S+)$", out or "", re.M)
        info = job.runs[cfg]
        if match:
            info.update(run=match.group(1), state="launched", launched_utc=utc().isoformat(timespec="seconds"))
        else:
            info.update(state="launch_failed", exit=code, tail=((out or "") + (err or ""))[-800:])
        return bool(match)

    def run_state(self, job, cfg):
        info = job.runs[cfg]
        code, out, _ = self.remote.ssh(info["vm"], info["zone"], REMOTE_STATE.format(run=info["run"]))
        for word in ("ENDED", "RUNNING", "GONE"):
            if code == 0 and word in (out or ""):
                return word
        return "UNKNOWN"

    def charge_tail(self, job, cfg, stopped_at):
        info = job.runs[cfg]
        run = info["run"]
        command = (f"cd {REPO_DIR} && .venv/bin/python scripts/runpod_pod.py charge-tail --run-dir runs/{run} "
                   f"--stopped-at {stopped_at:.3f} --config runs/phase-b/{run}/launch-config.json")
        code, out, err = self.remote.ssh(info["vm"], info["zone"], command)
        try:
            result = json.loads(out)["result"]
        except Exception:
            result = None
        info["tail_charge"] = result if code == 0 else {"error": (err or out or "")[-400:], "command": command}
        return code == 0

    # -- one arm -------------------------------------------------------------------------------
    def prepare_vms(self, job, deadline):
        """(state, problems): wait until every VM is RUNNING and free (until ``deadline``), then install the key.
        Empty problems = ready."""
        problems = self.check_vms(job)
        while problems and self.clock() < deadline and not self.stop_requested.is_set():
            self.say(job, "waiting for VMs: " + "; ".join(problems))
            self.note(job, state="waiting_for_vms", problems=problems)
            self.sleep(self.poll_seconds)
            problems = self.check_vms(job)
        if problems:
            return "skipped_vm_check", problems
        for cfg in job.configs:
            vm, zone = self.assignment[cfg]
            if not self.install_key(vm, zone):
                return "skipped_key_install", [f"key install on {vm} failed"]
        return None, []

    def wait_ready_file(self, job, deadline):
        while not self.vms_ready_file.exists():
            if self.clock() >= deadline or self.stop_requested.is_set():
                return False
            self.note(job, state="waiting_for_ready_file", ready_file=str(self.vms_ready_file))
            self.sleep(self.poll_seconds)
        return True

    def run_arm(self, job):
        # A VM reused from an earlier arm is free only once its run was retrieved (fetch_run.py) and the VM
        # restarted; --vm-wait-seconds lets an operator do that while the runner waits (before any pod, or, with
        # --vms-ready-file, after the pod is healthy).
        early = self.vms_ready_file is not None
        if not early:
            state, problems = self.prepare_vms(job, self.clock() + self.vm_wait_seconds)
            if problems:
                self.note(job, state=state, problems=problems)
                self.say(job, "SKIPPED before any pod: " + "; ".join(problems))
                return False
        if self.stop_requested.is_set():
            return False
        spec = pod_spec(job, self.health_timeout, self.vm_wait_seconds if early else 0, max_hours=self.pod_max_hours)
        clouds = rp.CLOUD_ORDERS[self.cloud]
        local = self.repo_root / job.endpoint_file
        session = rp.PodSession(self.client, mode="terminate", log=lambda m: self.say(job, m), install_signals=False)
        with self._lock:
            self.sessions[job.arm] = session
        launched, failure = [], None
        with session:
            try:
                self.note(job, state="pod_starting", disk_gb=spec.disk_gb, stop_at_hours=spec.max_hours,
                          cloud_order=list(clouds))
                record, spec = self.create_pod(job, spec, clouds, local, session)
                self.note(job, state="pod_healthy", pod_id=record["pod_id"], started_at=record["started_at"],
                          healthy_utc=utc().isoformat(timespec="seconds"), cloud=spec.cloud,
                          cost_per_hr_usd=record["cost_per_hr_usd"], share_count=record["share_count"],
                          data_center_id=record.get("data_center_id"))
                if early:
                    deadline = self.clock() + self.vm_wait_seconds
                    if not self.wait_ready_file(job, deadline):
                        raise RuntimeError(f"VMs not released ({self.vms_ready_file} absent) within "
                                           f"{self.vm_wait_seconds:.0f} s of the pod being healthy")
                    state, problems = self.prepare_vms(job, deadline)
                    if problems:
                        raise RuntimeError(f"{state}: " + "; ".join(problems))
                if self.stop_requested.is_set() or not self.copy_record(job, local):
                    raise RuntimeError("stop requested" if self.stop_requested.is_set() else "endpoint record copy failed")
                with concurrent.futures.ThreadPoolExecutor(len(job.configs)) as pool:
                    results = dict(zip(job.configs, pool.map(lambda c: self.launch_run(job, c), job.configs)))
                launched = [c for c, ok in results.items() if ok]
                self.note(job, state="runs_launched" if launched else "no_run_launched")
                self.say(job, f"launched {len(launched)}/{len(job.configs)} runs")
                if launched:
                    sampler = self.start_metrics(job, record["base_url"])
                    try:
                        self.note(job, wait_outcome=self.wait(job, launched, record["pod_id"]))
                    finally:
                        if sampler is not None:
                            sampler[0].set()
                            sampler[1].join(timeout=120)
                            self.note(job, metrics=self.metrics_summaries.get(job.arm))
            except Exception as error:  # the pod still goes down and launched runs still get their tails
                failure = error
                self.note(job, error=f"{type(error).__name__}: {error}"[:500])
            finally:
                session.close(reason="arm finished" if launched else "no run to serve")
        if session.pod_id is None:  # creation refused (e.g. no 8x H200 stock): nothing to tear down or charge
            self.note(job, state="pod_not_created")
            self.say(job, f"pod not created: {failure}")
            return False
        stopped_at = session.stopped_at
        if stopped_at is None:
            self.note(job, state="TEARDOWN_FAILED",
                      action=f"scripts/runpod_pod.py down --pod-id {session.pod_id}, then charge-tail on each VM")
            self.say(job, "TEARDOWN FAILED; see the batch record")
            return False
        for cfg in launched:
            self.charge_tail(job, cfg, stopped_at)
        record = self.record["jobs"].get(job.arm, {})
        if record.get("started_at") and record.get("cost_per_hr_usd"):
            started = datetime.datetime.fromisoformat(record["started_at"].replace("Z", "+00:00")).timestamp()
            pod_usd = Decimal(str(record["cost_per_hr_usd"])) * Decimal(str(stopped_at - started)) / Decimal(3600)
            unattributed = pod_usd * (len(job.configs) - len(launched)) / len(job.configs)
            self.note(job, state="done", stopped_utc=utc(stopped_at).isoformat(timespec="seconds"),
                      pod_hours=round((stopped_at - started) / 3600, 3), pod_usd=str(round(pod_usd, 4)),
                      unattributed_pod_usd=str(round(unattributed, 4)))
        else:
            self.note(job, state="done", stopped_utc=utc(stopped_at).isoformat(timespec="seconds"))
        if failure is not None:
            raise failure
        return bool(launched)

    def create_pod(self, job, spec, clouds, local, session):
        """(endpoint record, spec used): try each cloud in order and, within a cloud, each preferred data centre the
        catalog lists (``data_centers``, in order) and then any data centre; a refused creation (no pod made, e.g. no
        8x H200 stock) moves on to the next candidate. A pod that was created and then failed is not retried here."""
        candidates = []
        for cloud in clouds:
            pinned = rp.available_data_centers(self.client, self.data_centers, gpu_type=spec.gpu_type,
                                               gpu_count=spec.gpu_count, cloud=cloud) if self.data_centers else []
            candidates += [(cloud, [dc]) for dc in pinned] + [(cloud, [])]
        attempts = []
        for i, (cloud, dcs) in enumerate(candidates):
            spec = rp.with_overrides(spec, cloud=cloud, data_center_ids=list(dcs))
            where = f"{cloud}{' ' + dcs[0] if dcs else ''}"
            try:
                record = self.launch(self.client, spec, self.vllm_key, local, session=session,
                                     health_timeout=self.health_timeout, log=lambda m: self.say(job, m),
                                     share_count=len(job.configs), share_runs=job.configs,
                                     **({"hang_minutes": self.hang_minutes} if self.hang_minutes else {}))
            except Exception as error:
                attempts.append({"cloud": cloud, **({"data_center": dcs[0]} if dcs else {}),
                                 **({"pod_id": session.pod_id} if session.pod_id else {}),
                                 "error": f"{type(error).__name__}: {error}"[:300]})
                self.note(job, cloud_attempts=attempts)
                if session.pod_id is not None or i + 1 >= len(candidates) or self.stop_requested.is_set():
                    raise
                nxt = candidates[i + 1]
                self.say(job, f"{where} pod creation refused ({type(error).__name__}: {str(error)[:200]}); "
                              f"trying {nxt[0]}{' ' + nxt[1][0] if nxt[1] else ''}")
                continue
            attempts.append({"cloud": cloud, **({"data_center": dcs[0]} if dcs else {}), "pod_id": record["pod_id"],
                             "cost_per_hr_usd": record["cost_per_hr_usd"]})
            self.note(job, cloud_attempts=attempts)
            self.say(job, f"pod {record['pod_id']} on {cloud} at ${record['cost_per_hr_usd']}/h "
                          f"(data centre {record.get('data_center_id')})")
            return record, spec
        raise RuntimeError("no cloud to try")

    # -- speed check -----------------------------------------------------------------------------
    def start_metrics(self, job, base_url):
        """(stop event, thread) sampling vLLM /metrics for ``metrics_minutes`` after the runs launch; None if off."""
        if self.metrics_minutes <= 0:
            return None
        stop = threading.Event()
        thread = threading.Thread(target=self.sample_metrics, args=(job, base_url, stop), daemon=True)
        thread.start()
        return stop, thread

    def sample_metrics(self, job, base_url, stop):
        """Log running/waiting requests and generation tokens/s once a minute; WARN (once per streak) when more than
        METRICS_WAIT_WARN requests wait for METRICS_WARN_MINUTES consecutive samples. Never acts."""
        end = self.clock() + self.metrics_minutes * 60
        previous, streak = None, 0
        summary = self.metrics_summaries[job.arm] = {"samples": 0, "max_running": None, "max_waiting": None,
                                                     "max_gen_tokens_per_s": None, "warned": False}
        while not stop.is_set() and not self.stop_requested.is_set() and self.clock() < end:
            now = self.clock()
            metrics = self.metrics_reader(base_url, self.vllm_key)
            if metrics is None:
                self.say(job, "vLLM metrics: unavailable")
                streak = 0
            else:
                running, waiting = metrics.get("running"), metrics.get("waiting")
                gen, rate = metrics.get("generation_tokens_total"), None
                if previous is not None and gen is not None and previous[1] is not None and now > previous[0]:
                    rate = max(0.0, (gen - previous[1]) / (now - previous[0]))
                previous = (now, gen)
                summary["samples"] += 1
                for key, value in (("max_running", running), ("max_waiting", waiting), ("max_gen_tokens_per_s", rate)):
                    if value is not None and (summary[key] is None or value > summary[key]):
                        summary[key] = round(value, 1)
                cache = metrics.get("kv_cache_usage")
                self.say(job, f"vLLM metrics: running {_num(running)} waiting {_num(waiting)} "
                              f"gen {_num(rate)} tok/s" + (f" kv_cache {cache:.0%}" if cache is not None else ""))
                streak = streak + 1 if waiting is not None and waiting > METRICS_WAIT_WARN else 0
                if streak == METRICS_WARN_MINUTES:
                    summary["warned"] = True
                    self.say(job, f"WARN vLLM saturated: more than {METRICS_WAIT_WARN} requests waiting for "
                                  f"{METRICS_WARN_MINUTES} consecutive samples (now {_num(waiting)}); no action taken")
            if self.sleep is time.sleep:
                stop.wait(METRICS_INTERVAL_SECONDS)  # wakes at once when the arm's wait ends
            else:
                self.sleep(METRICS_INTERVAL_SECONDS)
        return summary

    def wait(self, job, launched, pod_id):
        deadline = self.clock() + job.deadline_seconds
        while not self.stop_requested.is_set():
            states = {c: self.run_state(job, c) for c in launched}
            for c, s in states.items():
                job.runs[c]["last_state"] = s
            if all(s in ("ENDED", "GONE") for s in states.values()):
                self.say(job, f"all runs ended: {states}")
                return "ended"
            try:
                pod = self.client.get_pod(pod_id)
            except Exception as error:  # a transient API error: check again at the next poll
                self.say(job, f"pod status unavailable ({type(error).__name__}); retrying")
                pod = {"status": "RUNNING"}
            if not pod or pod.get("status") != "RUNNING":
                self.say(job, f"pod {pod_id} is {pod.get('status') if pod else 'gone'}; ending the arm")
                return "pod_died"
            if self.clock() >= deadline:
                self.say(job, f"deadline reached with {states}; tearing the pod down (runs stop on pod loss)")
                return "deadline"
            self.note(job, state="waiting")
            self.sleep(self.poll_seconds)
        return "stop_requested"

    # -- all arms ------------------------------------------------------------------------------
    def stop_all(self, reason):
        self.stop_requested.set()
        with self._lock:
            sessions = list(self.sessions.values())
        for session in sessions:
            session.close(reason=reason)

    def run(self, max_pods=DEFAULT_MAX_PODS):
        with concurrent.futures.ThreadPoolExecutor(max(1, int(max_pods))) as pool:
            futures = {pool.submit(self.run_arm, job): job for job in self.jobs}
            ok = True
            for future in concurrent.futures.as_completed(futures):
                job = futures[future]
                try:
                    ok = future.result() and ok
                except Exception as error:
                    ok = False
                    self.note(job, state="error", error=f"{type(error).__name__}: {error}"[:500])
                    self.say(job, f"ERROR {type(error).__name__}: {error}")
        return ok


def _num(value):
    return "?" if value is None else (f"{value:.0f}" if abs(value) >= 10 or float(value).is_integer() else f"{value:.1f}")


# ------------------------------------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------------------------------------

def _jobs(args):
    arms = [a.strip() for a in args.arms.split(",")] if args.arms else None
    return plan_jobs(arms, args.reps, args.smoke, first_rep=args.first_rep)


def cmd_dry_run(args):
    jobs = _jobs(args)
    plan = schedule(jobs, args.max_concurrent_pods, args.pod_rate, startup_min=args.startup_min)
    plan["note"] = "dry run: nothing created, no network call"
    plan["pod_specs"] = {job.arm: {"preset": job.preset, "gpu": f"8x NVIDIA H200 ({' then '.join(rp.CLOUD_ORDERS[args.cloud])})",
                                   "disk_gb": pod_spec(job).disk_gb, "weights": "downloaded at start, no volume",
                                   "stop_at_hours": pod_spec(job).max_hours, "share_count": len(job.configs),
                                   "endpoint_file": job.endpoint_file} for job in jobs}
    if args.json:
        print(json.dumps(plan, indent=2))
        return 0
    a = plan["assumptions"]
    print(f"Schedule ({a['max_concurrent_pods']} pod(s) at a time, ${a['pod_rate_usd_per_hr']}/h per 8x H200 pod; "
          f"per arm: ~{a['startup_min']} min download+load, {a['prep_min']} min prep, the run, {a['end_min']} min end)")
    for r in plan["rows"]:
        print(f"  pod {r['slot']}  {r['start_pt']} -> {r['end_pt']}  {r['arm']:<12} {r['model']}")
        print(f"         {len(r['runs'])} runs share it: {', '.join(r['runs'])}")
        print(f"         pod {r['pod_hours']} h = ${r['pod_usd']}; per run: pod share ${r['per_run_pod_share_usd']}"
              f" + overseer ~${a['overseer_usd_per_run']} = ${r['per_run_total_usd']} (budget ${r['run_budgets_usd'][0]})")
    t = plan["totals"]
    print(f"Total: {t['pods']} pod(s), {t['runs']} runs, {t['start_pt']} -> {t['finish_pt']} ({t['elapsed_hours']} h); "
          f"pods ${t['pod_usd']} + overseers ~${t['overseer_usd']} = ~${t['total_usd']}; "
          f"peak pod spend ${t['peak_pod_spend_usd_per_hr']}/h")
    vms = sum(len(job.configs) for job in jobs)
    reused = max(len(j.configs) for j in jobs) * min(len(jobs), max(1, args.max_concurrent_pods))
    print(f"VMs: one per run ({vms} distinct VMs in the assignment file), or {reused} reused across arms once each "
          f"run is retrieved and its VM restarted (run --vm-wait-seconds)")
    for warning in plan["warnings"]:
        print("WARNING: " + warning)
    return 0


def cmd_run(args):
    jobs = _jobs(args)
    configs = [c for job in jobs for c in job.configs]
    assignment = read_assignment(args.assign, configs)
    plan = schedule(jobs, args.max_concurrent_pods, args.pod_rate)
    for warning in plan["warnings"]:
        print("WARNING: " + warning)
    vllm_key, generated = rp.ensure_self_hosted_key(ROOT)
    if generated:
        print(f"generated {rp.SELF_HOSTED_KEY_ENV} into the private .env (value not shown)")
    client = rp.RunPodClient(rp.load_runpod_key(ROOT))
    stamp = utc().strftime("%Y%m%dT%H%M%SZ")
    record_path = ROOT / "private" / "runpod" / "batches" / f"{'smoke' if args.smoke else 'dsv41-selfhosted'}-{stamp}.json"
    runner = BatchRunner(jobs, assignment, remote=Gcloud(), client=client, vllm_key=vllm_key, record_path=record_path,
                         poll_seconds=args.poll_seconds, health_timeout=args.health_timeout,
                         vm_wait_seconds=args.vm_wait_seconds, vms_ready_file=args.vms_ready_file,
                         cloud=args.cloud, metrics_minutes=args.metrics_minutes, pod_max_hours=args.pod_max_hours,
                         data_centers=[d for d in (args.data_centers or "").split(",") if d.strip()],
                         hang_minutes=args.hang_minutes)

    def on_signal(signum, frame):
        runner.stop_all(f"signal {signum}")
        raise SystemExit(128 + signum)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)
    print(f"batch record: {record_path}")
    print(f"cloud order: {' then '.join(rp.CLOUD_ORDERS[args.cloud])}; arms {[j.arm for j in jobs]}; "
          f"{sum(len(j.configs) for j in jobs)} runs")
    ok = runner.run(args.max_concurrent_pods)
    print(json.dumps(runner.record, indent=2, default=str))
    return 0 if ok else 1


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, func in (("dry-run", cmd_dry_run), ("run", cmd_run)):
        p = sub.add_parser(name)
        p.add_argument("--smoke", action="store_true", help=f"one {SMOKE_CONFIG} run on one pod")
        p.add_argument("--arms", help=f"comma-separated subset of {','.join(ARMS)} (default: all, in that order)")
        p.add_argument("--reps", type=int, default=DEFAULT_REPS, help="runs per arm (one pod each arm)")
        p.add_argument("--first-rep", type=int, default=1, help="first replicate number (r4..r12: --first-rep 4 --reps 9)")
        p.add_argument("--cloud", choices=list(rp.CLOUD_ORDERS), default=DEFAULT_CLOUD,
                       help="RunPod cloud; COMMUNITY_THEN_SECURE retries a refused Community creation on Secure")
        p.add_argument("--max-concurrent-pods", type=int, default=DEFAULT_MAX_PODS,
                       help=f"pods at once (default {DEFAULT_MAX_PODS}: arms in series; RunPod limit ${ACCOUNT_SPEND_LIMIT:.0f}/h)")
        p.add_argument("--pod-rate", type=float, default=DEFAULT_POD_RATE, help="USD/h per pod for the estimate")
        if name == "dry-run":
            p.add_argument("--startup-min", type=float, default=EST_STARTUP_MIN)
            p.add_argument("--json", action="store_true")
        else:
            p.add_argument("--assign", required=True, help="private file: CONFIG VM [ZONE] per line")
            p.add_argument("--poll-seconds", type=float, default=POLL_SECONDS)
            p.add_argument("--vm-wait-seconds", type=float, default=0,
                           help="wait this long for an arm's VMs to be RUNNING and free (VMs reused across arms)")
            p.add_argument("--vms-ready-file",
                           help="start the pod first; check the VMs once this file exists (operator chain), "
                                "waiting up to --vm-wait-seconds after the pod is healthy")
            p.add_argument("--health-timeout", type=float, default=rp.DEFAULT_HEALTH_TIMEOUT)
            p.add_argument("--pod-max-hours", type=float, default=None,
                           help="server-side stopAt backstop in hours from pod creation (default: computed, at least "
                                f"{rp.DEFAULT_MAX_HOURS:g}); set it to ~15-30 min past the expected end")
            p.add_argument("--data-centers", default=None,
                           help="comma-separated preferred data centres (e.g. EUR-IS-4,US-NC-1,EUR-IS-2): each one the "
                                "catalog lists for 8x H200 is tried in order before any data centre")
            p.add_argument("--hang-minutes", type=float, default=0,
                           help="tear the pod down during the health wait when its log shows a hung vLLM worker "
                                f"('{rp.HANG_MARKER}') for this many minutes (0: off)")
            p.add_argument("--metrics-minutes", type=float, default=0,
                           help="log vLLM /metrics once a minute for this long after the runs launch (0: off)")
        p.set_defaults(func=func)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
