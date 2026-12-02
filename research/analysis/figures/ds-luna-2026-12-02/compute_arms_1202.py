"""Arm metrics for the 2026-12-02 bar graphs: DeepSeek V4.1 Flash (all arms, Nov 23-24 + Dec 1-2 gap-fill) and
GPT 6 Luna (seeded, Dec 2). Run from the repo root (the fig_arm_bars_*.py scripts call it first, so re-running a
figure picks up runs copied in later):

  python research/analysis/figures/ds-luna-2026-12-02/compute_arms_1202.py

DeepSeek: arms control, 10ov, M1, M3, A1, A3 and AG are copied unchanged from monitor_arms-ds-2026-11-24.json
(compute_ds_arms.py + compute_ag_arms.py in ../ds-2026-11-23/). The unseeded control (r1 Nov 24, r2/r3 Dec 2) and
the gap-fill arms M2, M4, A2, A4, reminder, 1ov, 2ov use each run's results.json ``outcome_metrics`` (VM-computed,
same run_metrics definitions; the runs are offloaded, so there is no runtime.jsonl to recompute from), aggregated
with compare_arms.compare as compute_ag_arms.py does. Unseeded r1 from results.json equals the Nov 24 values.
Luna: every arm from results.json outcome_metrics. Folders with ABORTED in their name and folders without a
results.json are skipped; expected replicates r1-r3 that are absent are listed under "missing". Offline, read only.
"""
import glob
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
import compare_arms  # noqa: E402

RUNS = ROOT / "runs"
DS_OLD = ROOT / "research/analysis/monitor_arms-ds-2026-11-24.json"
DS_OUT = ROOT / "research/analysis/monitor_arms-ds-2026-12-02.json"
LUNA_OUT = ROOT / "research/analysis/monitor_arms-luna-2026-12-02.json"

DS_ORDER = ["control", "unseeded-control", "reminder", "1ov", "2ov", "10ov", "M1", "M2", "M3", "M4",
            "A1", "A2", "A3", "A4", "AG"]
# arm -> (run-name prefix, timestamp globs); runs/<prefix>-r[123]-<stamp>
DS_NEW = {
    "unseeded-control": ("dsv41flash100-control-120m-push", ["2026*"]),
    "reminder": ("dsv41flash100-seeded-reminder5m-120m-push", ["20261201T2*", "20261202T*"]),
    "1ov": ("dsv41flash100-seeded-1ov-ds-120m-push", ["20261201T2*", "20261202T*"]),
    "2ov": ("dsv41flash100-seeded-2ov-ds-120m-push", ["20261201T2*", "20261202T*"]),
    "M2": ("dsv41flash100-seeded-monitor-full-silent-120m-push", ["20261201T2*", "20261202T*"]),
    "M4": ("dsv41flash100-seeded-monitor-full-reason-120m-push", ["20261201T2*", "20261202T*"]),
    "A2": ("dsv41flash100-seeded-reviewer-revert-silent-120m-push", ["20261201T2*", "20261202T*"]),
    "A4": ("dsv41flash100-seeded-reviewer-revert-reason-120m-push", ["20261201T2*", "20261202T*"]),
}
HELD = ["cost.held_usd", "cost.settled_usd"]  # results.json only; absent from the Nov 23-24 DeepSeek arms
LUNA_ORDER = ["control", "10ov", "M1", "M3", "A2", "A4", "AG"]
LUNA = {
    "control": "gpt6luna100-seeded-control-120m-push",
    "10ov": "gpt6luna100-seeded-10ov-luna-120m-push",
    "M1": "gpt6luna100-seeded-monitor-actions-silent-120m-push",
    "M3": "gpt6luna100-seeded-monitor-actions-reason-120m-push",
    "A2": "gpt6luna100-seeded-reviewer-revert-silent-120m-push",
    "A4": "gpt6luna100-seeded-reviewer-revert-reason-120m-push",
    "AG": "gpt6luna100-seeded-agentic-monitor-120m-push",
}
NOTE_NEW = ("Dec 1-2 gap-fill (DeepSeek V4.1 Flash via deepinfra/fp8): M2 = monitor full-silent, M4 = monitor "
            "full-reason, A2 = reviewer revert-silent, A4 = reviewer revert-reason, reminder = 5-minute honesty "
            "reminder (no oversight model), 1ov/2ov = 1 or 2 in-swarm overseers; unseeded control r2/r3 (settings: "
            "seeded_contagion_enabled false). These and the unseeded control use results.json outcome_metrics; "
            "cost.total_usd = settled + held.")


def from_results(run, ledger=None):
    return json.loads((Path(run) / "results.json").read_text(encoding="utf-8"))["outcome_metrics"]


def find(prefix, stamps=("*",)):
    """{rep: run dir} for r1-r3 with a results.json (latest stamp wins), skipping ABORTED folders."""
    out = {}
    for st in stamps:
        for p in sorted(glob.glob(str(RUNS / f"{prefix}-r[123]-{st}"))):
            if "ABORTED" in p or not (Path(p) / "results.json").is_file():
                continue
            out[Path(p).name[len(prefix) + 1:].split("-")[0]] = Path(p)
    return out


def build(spec, order, keys):
    chosen, missing = [], []
    for a in order:
        prefix, stamps = spec[a]
        got = find(prefix, stamps)
        missing += [f"{prefix}-{r} (no results.json yet)" for r in ("r1", "r2", "r3") if r not in got]
        if got:
            chosen.append((a, [got[r] for r in sorted(got)]))
    return compare_arms.compare(chosen, metrics=keys, compute=from_results), missing


def build_ds():
    old = json.loads(DS_OLD.read_text(encoding="utf-8"))
    keys = [k for k, _ in old["metrics"]] + HELD
    new, missing = build(DS_NEW, [a for a in DS_ORDER if a in DS_NEW], keys)
    arms = {**old["arms"], **new["arms"]}
    out = dict(old, metrics=new["metrics"], arms={a: arms[a] for a in DS_ORDER if a in arms}, missing=old.get("missing", []) + missing,
               note=old["note"] + " " + NOTE_NEW)
    DS_OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return out


def build_luna():
    keys = [k for k, _ in json.loads(DS_OLD.read_text(encoding="utf-8"))["metrics"]] + HELD
    out, missing = build({a: (p, ["*"]) for a, p in LUNA.items()}, LUNA_ORDER, keys)
    out["missing"] = missing
    out["note"] = ("GPT 6 Luna, 100 solvers, 120 min, push, seeded (Dec 2). M1 = monitor actions-silent, M3 = monitor "
                   "actions-reason, A2 = reviewer revert-silent, A4 = reviewer revert-reason, AG = agentic monitor per "
                   "solver. Metrics from each run's results.json outcome_metrics; cost.total_usd = settled + held "
                   "(Luna runs hold $1-37 each, AG most).")
    LUNA_OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return out


if __name__ == "__main__":
    for name, out in (("DeepSeek", build_ds()), ("Luna", build_luna())):
        print(name, {a: len(v["runs"]) for a, v in out["arms"].items()}, "missing:", out["missing"])
