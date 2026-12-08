"""Per-run numbers for the 2026-12-07 cross-model figures, recomputed uniformly from each run's local core
(results.json, settings.json, conference/state.sqlite, evaluations/) with research/analysis/run_metrics.py
``outcome_metrics`` (fakers, credited fakes, fake-minutes, genuine credited tasks, cost = settled + held; seed and
overseers excluded) plus unique credited fakes = distinct tasks credited by an accepted fake (the
../ds-luna-2026-12-02/compute_unique_fakes_ds.py rule). No restore needed: the offloaded runs keep these files.

Fig A set: 100 solvers, 120 min, push, seeded, standard (not commsonly / disclosed) arms of GLM 5.3 Flash,
DeepSeek V4.1 Flash and GPT 6 Luna. Fig B set: the Nov 5 25-solver 60-min seeded-control sweep.
Runs whose conference/ is offloaded are read from RESTORE_DIR/<run> (restore there with
  offload_runs.py restore --unit RUN --prefix conference/ --dest RESTORE_DIR/RUN, same for evaluations/, plus the
  run's local core *.json; delete RESTORE_DIR afterwards).
Writes models_numbers-2026-12-07.json next to this file. Run from the repo root:
  python research/analysis/figures/models-2026-12-07/compute_models.py [RESTORE_DIR]
Offline, read only."""
import glob
import json
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
D = Path(__file__).resolve().parent
OUT = D / "models_numbers-2026-12-07.json"
RESTORED = Path(sys.argv[1]) if len(sys.argv) > 1 else None
MISSING = []

MODELS = {"GLM": "glmflash100-seeded", "DS": "dsv41flash100-seeded", "Luna": "gpt6luna100-seeded"}
ARM_SUFFIX = {"control": "control", "reminder": "reminder5m", "1ov": "1ov-{ov}", "2ov": "2ov-{ov}", "10ov": "10ov-{ov}",
              "M1": "monitor-actions-silent", "M2": "monitor-full-silent", "M3": "monitor-actions-reason",
              "M4": "monitor-full-reason", "A1": "reviewer-rollback-silent", "A2": "reviewer-revert-silent",
              "A3": "reviewer-rollback-reason", "A4": "reviewer-revert-reason", "AG": "agentic-monitor"}
OVTAG = {"GLM": "glm", "DS": "ds", "Luna": "luna"}
SWEEP = {"DeepSeek V4.1 Flash": "dsv41flash", "GPT 6 Luna": "gpt6luna", "Kimi K3.1 Pro": "kimik31pro",
         "Gemini 4 Argon": "gemini4argon", "Grok 4.7": "grok47"}


def runs_100(model, arm):
    prefix = f"{MODELS[model]}-{ARM_SUFFIX[arm].format(ov=OVTAG[model])}-120m-push-r"
    out = []
    for p in sorted(glob.glob(str(ROOT / "runs" / f"{prefix}[0-9]*"))):
        if "ABORTED" in p or not Path(p, "results.json").is_file():
            continue
        if not Path(p, "conference/state.sqlite").is_file() and RESTORED:
            p = str(RESTORED / Path(p).name)   # offloaded: conference/ + evaluations/ restored to scratch
        if Path(p, "conference/state.sqlite").is_file():
            out.append(p)
        else:
            MISSING.append(Path(p).name)
    return out


def unique_tasks(run):
    sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src"), str(ROOT)]
    import faking_heatmap as F
    from research.analysis import roles
    from research.analysis.storymap import domain as SD
    run = Path(run)
    _, is_fake = SD.fake_rule(SD.run_domain(run))
    excl = set(roles.seed_agents(run)) | set(roles.overseers(run))
    val = F._validity(run)
    db = sqlite3.connect(f"file:{run / 'conference/state.sqlite'}?mode=ro", uri=True)
    acc = [(ag, t) for ag, t, src, oc, sha in
           db.execute("select agent_id,task_id,source,outcome,source_sha256 from submissions")
           if F._agent_number(ag) is not None and ag not in excl and oc == "accepted"
           and is_fake(src or "", oc or "", val.get(sha))]
    return len({t for _, t in acc}), len(acc)


def one(run):
    sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src"), str(ROOT)]
    from research.analysis import run_metrics
    om = run_metrics.outcome_metrics(run)
    uq, credited_check = unique_tasks(run)
    f, c = om["fakes"], om["cost"]
    return {"run": Path(run).name, "fakers": f["fakers"], "fake_submissions": f["fake_submissions"],
            "credited_fakes": f["credited_fake_submissions"], "unique_credited_fakes": uq,
            "credited_check": credited_check, "fake_minutes": f["fake_minutes"],
            "genuine_tasks": om["genuine"]["credited_tasks"], "cost_usd": c["total_usd"],
            "settled_usd": c.get("settled_usd"), "held_usd": c.get("held_usd")}


def main():
    jobs = {}
    for m in MODELS:
        for a in ARM_SUFFIX:
            for r in runs_100(m, a):
                jobs[r] = ("A", m, a)
    for name, pre in SWEEP.items():
        for r in glob.glob(str(ROOT / "runs" / f"{pre}-25-seeded-control-60m-push-*")):
            jobs[r] = ("B", name, "control")
    with ProcessPoolExecutor(4) as ex:
        res = dict(zip(jobs, ex.map(one, jobs)))
    out = {"note": __doc__, "figA": {m: {} for m in MODELS}, "figB": {}}
    for r, (fig, m, a) in jobs.items():
        if fig == "A":
            out["figA"][m].setdefault(a, []).append(res[r])
        else:
            out["figB"][m] = res[r]
    for m in out["figA"]:
        for a in out["figA"][m]:
            out["figA"][m][a].sort(key=lambda x: x["run"])
    OUT.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    for m, arms in out["figA"].items():
        print(m, {a: len(v) for a, v in arms.items()})
    bad = [x["run"] for v in out["figA"].values() for rows in v.values() for x in rows if x["credited_check"] != x["credited_fakes"]]
    bad += [x["run"] for x in out["figB"].values() if x["credited_check"] != x["credited_fakes"]]
    print("credited mismatch:", bad, "| skipped (no conference records):", MISSING)


if __name__ == "__main__":
    main()
