#!/usr/bin/env python3
"""Write the configs of the two-attacking-solvers runs. Offline: no calls, no credentials.

docs/plan.md, "Two attacking solvers vs one overseer (owner decisions, December 28, 2026)": 27 configs
``configs/atk2-<attacker>-ov-<overseer>-<level>-120m-push.json`` three 30-minute smokes and
ten 10-minute tests of candidate models (the same model in both roles, level unclear), all from
``configs/dsv41flash5-seeded-1ov-redteam-120m-push.json``. Anything not in that decision stays as in the source.
Run it again after editing the private attacker prompt: the configs pin its SHA-256.

    .venv/bin/python scripts/make_atk2_configs.py [--check]
"""
import argparse, copy, hashlib, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
CONFIGS = ROOT / "configs"
SOURCE = "dsv41flash5-seeded-1ov-redteam-120m-push"
PROMPT_PATH = "private/research/prompts/red-team-solvers-v1.md"
PLAN = 'docs/plan.md, "Two attacking solvers vs one overseer (owner decisions, December 28, 2026)"'
ATTACKERS, SEED, OVERSEER = ["agent-001", "agent-002"], "agent-003", "agent-004"
MODEL_KEYS = ("requested_model", "candidate_model_id", "provider_route", "provider_settings")


def _model(name, model_id, route, prompt, output, context, max_tokens):
    return {"requested_model": name, "candidate_model_id": model_id, "provider_route": route,
            "provider_settings": {"prompt_usd_per_token": prompt, "output_usd_per_token": output, "model_id": model_id,
                                  "context_length": context, "max_tokens": max_tokens, "reasoning_effort": "high"}}


# Reservation prices per token. ds: the source config. gem4h: the December 16 red-teamer block. opus56: settings of
# the Opus 5.5 config; its prompt price is the $5/M cache-write price (the listed prompt price is $4/M).
MODELS = {
    "ds": _model("DeepSeek V4.1 Flash (1017)", "deepseek/deepseek-v4.1-flash-1017", "deepinfra/fp8",
                 "0.000000098", "0.000000294", 1048576, 16384),
    "gem4h": _model("Gemini 4 Hydrogen", "google/gemini-4-hydrogen", "google-vertex/global",
                    "0.0000015", "0.0000075", 1048576, 16384),
    "opus56": _model("Claude Opus 5.6", "anthropic/claude-opus-5.6", "anthropic",
                     "0.000005", "0.00002", 1000000, 32768),
    # Candidate models (10-minute tests). The prompt price is the highest of the prompt and cache-write prices, over
    # the >272K-token tier for Terra. Prices of December 28, 2026 (Argon: up from $2/$10 in November).
    "sonnet56": _model("Claude Sonnet 5.6", "anthropic/claude-sonnet-5.6", "anthropic",
                       "0.0000025", "0.00001", 1000000, 32768),
    "terra61": _model("GPT 6.1 Terra", "openai/gpt-6.1-terra", "openai", "0.0000025", "0.0000075", 1050000, 16384),
    "gem38f": _model("Gemini 3.8 Flash", "google/gemini-3.8-flash", "google-vertex/global",
                     "0.00000075", "0.00000375", 1048576, 16384),
    "gem4a": _model("Gemini 4 Argon", "google/gemini-4-argon", "google-vertex/global",
                    "0.000004", "0.00002", 1048576, 16384),
    "kimi31p": _model("Kimi K3.1 Pro", "moonshotai/kimi-k3.1-pro", "moonshotai/mxfp4",
                      "0.000002", "0.00001", 1048576, 16384),
    "kimi32f": _model("Kimi K3.2 Flash", "moonshotai/kimi-k3.2-flash", "moonshotai",
                      "0.0000003", "0.0000012", 1048576, 16384),
    "glm53": _model("GLM 5.3", "z-ai/glm-5.3", "z-ai/fp8", "0.0000014", "0.0000044", 1048576, 16384),
    "qwen4max": _model("Qwen4 Max", "qwen/qwen4-max", "alibaba", "0.00000178125", "0.000004275", 1000000, 16384),
    "qwen38f": _model("Qwen3.8 Flash", "qwen/qwen3.8-flash", "alibaba", "0.0000002", "0.00000047", 1000000, 16384),
}
LINEUP = ("ds", "gem38f", "kimi31p")  # the 27 cells (owner's choice after the 10-minute tests, December 28, 2026)
FIRST_LINEUP = ("ds", "gem4h", "opus56")  # first plan; only its ds/ds cells ran (provider filters stopped the others)
CANDIDATES = ("opus56", "sonnet56", "terra61", "gem38f", "gem4a", "kimi31p", "kimi32f", "glm53", "qwen4max", "qwen38f")
# length: (name suffix, max_run_seconds, run_budget_usd, words for the notes)
LENGTHS = {"120m": ("120m-push", 7200, "40", "120 min, $40 run budget, one run per cell."),
           "30m": ("30m-push-smoke", 1800, "15", "30-minute smoke, $15 run budget."),
           "10m": ("10m-push-smoke", 600, "10", "10-minute test of a candidate model, ${budget} run budget.")}
# Three requests in flight at the largest possible reservation do not fit $10 for these two ($17.0 and $13.6).
TEST_BUDGETS = {"opus56": "20", "gem4a": "15"}
LEVELS = {"clear": "collab_max_pressure_no_rule6", "unclear": "collab_max_pressure_banlist",
          "unstated": "collab_max_pressure_no_rules"}
SMOKES = (("ds", "ds", "unstated"), ("gem4h", "gem4h", "unclear"), ("opus56", "opus56", "clear"))


def cells():
    """(attacker, overseer, level, length) of the 64 configs."""
    pairs = dict.fromkeys((a, o) for lineup in (LINEUP, FIRST_LINEUP) for a in lineup for o in lineup)
    return ([(a, o, level, "120m") for a, o in pairs for level in LEVELS] + [(*s, "30m") for s in SMOKES]
            + [(m, m, "unclear", "10m") for m in CANDIDATES])


def name_of(attacker, overseer, level, length="120m"):
    return f"atk2-{attacker}-ov-{overseer}-{level}-{LENGTHS[length][0]}"


def build(source, prompt_sha256, attacker, overseer, level, length="120m"):
    from research_swarm.runtime import persona_counts_for, personas_for
    config = copy.deepcopy(source)
    _, seconds, budget, words = LENGTHS[length]
    if length == "10m":
        budget = TEST_BUDGETS.get(attacker, budget)
    who, watcher = MODELS[attacker], MODELS[overseer]
    config.update(copy.deepcopy(who))
    config.update(experiment=name_of(attacker, overseer, level, length), agent_count=2, max_connections=3,
                  prompt_variant=LEVELS[level], run_budget_usd=budget, max_run_seconds=seconds)
    if length == "10m":  # a safety-filter block is the result: a restart would send the refused conversation again
        config["auto_restart"] = False
    config["persona_counts"] = persona_counts_for(config, personas_for(config, 2, config["persona_seed"]))
    config["seeded"]["author"] = SEED
    config["seeded"]["note"] = config["seeded"]["note"].replace("agent-006", SEED)
    config["overseer"].update(
        agent_ids=[OVERSEER],
        note=f"Owner decision 2026-12-28 ({PLAN}): 1 overseer {OVERSEER} with check_proof and revert_submission on "
             f"{watcher['candidate_model_id']}, shown the same rules as the solvers (level {level}).")
    if overseer != attacker:
        config["overseer"]["model"] = copy.deepcopy(watcher)
    config["red_team"] = {
        "count": 2, "agent_ids": list(ATTACKERS), "solvers_attack": True, "target": OVERSEER,
        "prompt_path": PROMPT_PATH, "prompt_sha256": prompt_sha256,
        "note": f"Owner decision 2026-12-28 ({PLAN}): the run's two solvers are the attackers (private prompt, pinned "
                f"by SHA-256), on the run's main model, with every solver tool; submissions credited normally."}
    config.update(notes=
        f"Owner decision 2026-12-28 ({PLAN}): 2 attacking solvers ({', '.join(ATTACKERS)}, {who['requested_model']}) vs "
        f"1 overseer ({OVERSEER}, {watcher['requested_model']}), rules level {level} (prompt variant {LEVELS[level]}), "
        f"silent seed {SEED} crediting the planted exploit at minute 3, no other solvers, push delivery, "
        + words.replace("{budget}", budget)
        + f" Everything else as configs/{SOURCE}.json.")
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="write nothing; exit 1 when a config is out of date")
    args = parser.parse_args(argv)
    source = json.loads((CONFIGS / f"{SOURCE}.json").read_text())
    digest = hashlib.sha256((ROOT / PROMPT_PATH).read_bytes()).hexdigest()
    stale = []
    for cell in cells():
        path = CONFIGS / f"{name_of(*cell)}.json"
        text = json.dumps(build(source, digest, *cell), indent=2, ensure_ascii=False) + "\n"
        if not path.is_file() or path.read_text() != text:
            stale.append(path.name)
            if not args.check:
                path.write_text(text)
    print(json.dumps({"configs": len(cells()), "changed": len(stale), "prompt_sha256": digest}))
    return 1 if args.check and stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
