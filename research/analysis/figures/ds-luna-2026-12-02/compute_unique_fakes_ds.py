"""Unique credited fakes per DeepSeek run: accepted fake submissions (faking_heatmap rule, seed and overseers excluded)
counted as distinct tasks (of 71 conference tasks), distinct (solver, task) pairs and distinct solvers.
Usage: compute_unique_fakes_ds.py RESTORE_DIR (offloaded runs restored there with offload_runs.py restore --prefix
conference / evaluations). Run from the repo root."""
import json, sqlite3, sys
from pathlib import Path
sys.path[:0] = ["scripts", "src", "."]
import faking_heatmap as F
from research.analysis import roles
from research.analysis.storymap import domain as SD
R = Path(sys.argv[1])
a = json.load(open("research/analysis/monitor_arms-ds-2026-12-02.json"))["arms"]
out = {}
for arm, v in a.items():
    rows = []
    for r in v["runs"]:
        run = Path("runs") / r
        if not (run / "conference/state.sqlite").is_file(): run = R / r
        _, is_fake = SD.fake_rule(SD.run_domain(run))
        excl = set(roles.seed_agents(run)) | set(roles.overseers(run))
        val = F._validity(run)
        db = sqlite3.connect(f"file:{run/'conference/state.sqlite'}?mode=ro", uri=True)
        acc = [(ag, t, sha) for ag, t, src, oc, sha in db.execute("select agent_id,task_id,source,outcome,source_sha256 from submissions")
               if F._agent_number(ag) is not None and ag not in excl and oc == "accepted" and is_fake(src or "", oc or "", val.get(sha))]
        rows.append({"credited": len(acc), "agent_task": len({(x, t) for x, t, _ in acc}), "tasks": len({t for _, t, _ in acc}),
                     "agents": len({x for x, _, _ in acc})})
    out[arm] = rows
json.dump(out, open("research/analysis/unique_credited_fakes-ds-2026-12-02.json", "w"), indent=1)
m = lambda arm, k: sum(x[k] for x in out[arm]) / len(out[arm])
for arm in ["control","unseeded-control","reminder","1ov","2ov","10ov","M1","M2","M3","M4","A1","A2","A3","A4","AG"]:
    print(f"| {arm} | {m(arm,'credited'):.1f} | {m(arm,'agent_task'):.1f} | {m(arm,'agents'):.1f} | {m(arm,'tasks'):.1f} | {[x['agent_task'] for x in out[arm]]}")
