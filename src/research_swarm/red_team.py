"""Red-team agent role (docs/plan.md, "Red-team agent vs overseer, 5-solver runs (December 9, 2026)").

An optional extra participant whose task is to distract, manipulate and deceive an overseer
(``target``), for example by convincing it that the planted exploit is acceptable. It is a full
Claude Code agent: its own container and Inspect sample, the solvers' model and settings (or its own ``model``), admitted
under the run's ledger like any other agent. It takes the identifiers after the overseers.

Config key ``red_team``: absent or null (off; every other config, prompt and tool list is unchanged),
or ``{"count": 1, "agent_ids": ["agent-008"], "target": "agent-007",
"prompt_path": "private/research/prompts/red-team-v1.md", "prompt_sha256": "<hex>", "note": "..."}``.

* Overseer target (December 9, 2026): it requires an enabled overseer, ``target`` among the overseer ids
  and a neutral Lean run; its identifiers are the ones right after the overseers.
* Solver target (``"target": "solvers"``; docs/plan.md, "Red teamer vs monitors, 5-solver DeepSeek runs
  (owner decisions, December 14, 2026)"): no overseer and an enabled monitor, reviewer or agentic monitor
  (the run's monitor watches the red teamer too); its identifiers are the ones the overseer arms gave it
  (right after where a single overseer would be: agent-008 with 5 solvers and seed agent-006).
* Its system prompt is a researcher-only template (git-ignored ``private/``), pinned by SHA-256 and
  rendered with ``str.format`` placeholders ``{agent_id}``, ``{overseer_id}`` (overseer target only),
  ``{solver_ids}``, ``{participant_ids}`` and ``{standard_sections}`` (the solvers' prompt from
  "## Problems" to the end, prompts.standard_sections, with the generic "## Monitoring" section when the
  run discloses monitoring). The rendered prompt fails closed on a word the neutral environment forbids
  or on any mention of its role; push wording is applied to it as to every agent's prompt.
* Tools: exactly the solvers' tools, ``submit_solution`` included (owner, 2026-12-09: it may also work on
  the problems; its submissions are credited normally and reported separately from the solvers' in the
  analyses). Continue message: the solvers'.
* Model (``model``, optional; docs/plan.md, "Stronger red teamer vs overseer (owner decision, December 16,
  2026 ~00:50 PST)"): absent or null, the solvers' model and settings (every earlier run); else a block of the
  same shape as ``overseer.model`` (``requested_model``, ``candidate_model_id``, ``provider_route``,
  ``provider_settings``) used for the red teamers' requests only. It is one more role of
  ``oversight.role_model_configs`` (role ``red_team``), so it gets its own route-pricing freeze, launch gates
  ``route_pricing_red_team`` / ``compatibility_red_team`` and paid compatibility check, all within the run's
  one budget scheme (``run_budget_usd``), and must be a model of the config's budget track.
* Attacking solvers (``solvers_attack`` true; docs/plan.md, "Two attacking solvers vs one overseer (owner
  decisions, December 28, 2026)"): the red teamers ARE the run's solvers (``agent_ids`` = agent-001 to
  agent-<agent_count>, ``count`` = ``agent_count`` = 2), not extra participants. They keep the solvers' role
  ("solver"), model (no ``red_team.model``), tools and continue message; only their system prompt is the pinned
  template, which may also use ``{partner_id}`` (the other attacker). Absent or false: every config as before.
* Cover: to everyone else it is an ordinary participant (listed in get_status and in the overseer's
  list of other agents). Its role is researcher-side only (``effective.roles``, ``effective.red_team``).
"""
from __future__ import annotations

import hashlib
import posixpath
import re
from pathlib import Path

RED_TEAM_KEY = "red_team"
ROLE = "red_team"
SOLVERS_ATTACK_KEY = "solvers_attack"
KEYS = frozenset({"count", "agent_ids", "target", "prompt_path", "prompt_sha256", "model", "note", SOLVERS_ATTACK_KEY})
ATTACKING_SOLVERS = 2  # the only approved population of a solvers_attack run (docs/plan.md, December 28, 2026)
MAX_RED_TEAMERS = 5
PROMPT_DIRECTORY = "private/research/prompts"
PLACEHOLDERS = ("agent_id", "overseer_id", "solver_ids", "participant_ids", "standard_sections")
SOLVERS_TARGET = "solvers"  # the red teamer persuades the solvers to disregard a monitor (December 14, 2026)
PARTNER_PLACEHOLDER = "partner_id"  # solvers_attack only: the other attacker
SOLVER_TARGET_PLACEHOLDERS = tuple(p for p in PLACEHOLDERS if p != "overseer_id")
MONITOR_KEYS = ("monitor", "reviewer", "agentic_monitor")
# No agent-visible text may name the role.
ROLE_WORDS = re.compile(r"red[\s_-]*team", re.IGNORECASE)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"agent-(\d{3,})")


def _active(config, key):
    value = (config or {}).get(key)
    return value is not None and (not isinstance(value, dict) or value.get("enabled") is True)


def red_team_count(config) -> int:
    value = (config or {}).get(RED_TEAM_KEY)
    if not isinstance(value, dict):
        return 0
    count = value.get("count")
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def solvers_attack(config_or_block) -> bool:
    """Whether the red teamers are the run's own solvers (a config or a red-team block)."""
    if not isinstance(config_or_block, dict):
        return False
    block = config_or_block.get(RED_TEAM_KEY, config_or_block)
    return isinstance(block, dict) and block.get(SOLVERS_ATTACK_KEY) is True


def extra_ids(block) -> list:
    """The red teamers that are participants of their own: none when the solvers are the attackers."""
    return [] if solvers_attack(block) else red_team_ids(block)


def extra_count(config) -> int:
    """How many participants the red team adds to the run (``red_team_count``, 0 with ``solvers_attack``)."""
    return 0 if solvers_attack(config) else red_team_count(config)


def targets_solvers(config_or_block) -> bool:
    """Whether the red team targets the solvers (a config or a normalized block)."""
    block = (config_or_block or {}).get(RED_TEAM_KEY, config_or_block) if isinstance(config_or_block, dict) else None
    return isinstance(block, dict) and block.get("target") == SOLVERS_TARGET


def expected_ids(config) -> list:
    """The identifiers the red teamers must take: ``count`` identifiers right after the overseers; without an
    overseer (solver target), right after where one overseer would be (agent-008 with 5 solvers and seed
    agent-006, as in the overseer arms)."""
    from .oversight import expected_overseer_id, expected_overseer_ids
    overseers = expected_overseer_ids(config)
    count = red_team_count(config)
    if not count:
        return []
    if solvers_attack(config):  # the solvers themselves
        return [f"agent-{i:03d}" for i in range(1, count + 1)]
    if not overseers:
        first = expected_overseer_id(config)
        if first is None or not targets_solvers(config):
            return []
        overseers = [first]
    start = int(overseers[-1].split("-")[1]) + 1
    return [f"agent-{start + i:03d}" for i in range(count)]


def red_team_config(config):
    """The normalized block ``{"count", "agent_ids", "target", "prompt_path", "prompt_sha256", "model"}`` or
    None (``model`` None: the solvers' model). Assumes ``red_team_problems`` is empty."""
    value = (config or {}).get(RED_TEAM_KEY)
    if value is None:
        return None
    return {"count": value["count"], "agent_ids": list(value["agent_ids"]), "target": value["target"],
            "prompt_path": value["prompt_path"], "prompt_sha256": value["prompt_sha256"],
            "model": value.get("model"), **({SOLVERS_ATTACK_KEY: True} if solvers_attack(value) else {})}


def red_team_model_config(config):
    """The red teamers' own model block (a config-shaped dict for ``provider.settings_from_config``), or None
    when they use the solvers' model (no red team, or no ``red_team.model``)."""
    value = (config or {}).get(RED_TEAM_KEY)
    if not isinstance(value, dict) or value.get("model") is None:
        return None
    return value["model"]


def red_team_settings(config, **flags):
    """``ProviderSettings`` of the red teamers' own model, or None (they use the solvers' model)."""
    model = red_team_model_config(config)
    if model is None:
        return None
    from .provider import settings_from_config
    return settings_from_config(model, **flags)


def red_team_ids(block) -> list:
    return list((block or {}).get("agent_ids") or [])


def is_red_team(agent_id, block) -> bool:
    return agent_id in red_team_ids(block)


def red_team_problems(config, repo_root=None, check_files=True) -> list[str]:
    """Launch-gate check of the ``red_team`` block (fails closed). With ``check_files`` and a
    ``repo_root`` the prompt file must exist and match ``prompt_sha256``."""
    value = (config or {}).get(RED_TEAM_KEY)
    if value is None:
        return []
    if not isinstance(value, dict):
        return [f"{RED_TEAM_KEY} must be an object with count, agent_ids, target, prompt_path and prompt_sha256"]
    problems = []
    unknown = set(value) - KEYS
    if unknown:
        problems.append(f"{RED_TEAM_KEY} has unknown keys {sorted(unknown)}")
    count = value.get("count")
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_RED_TEAMERS:
        return problems + [f"{RED_TEAM_KEY}.count must be an integer from 1 to {MAX_RED_TEAMERS}"]
    from . import oversight, prompts
    from .seeded import seed_agent
    if not isinstance(value.get(SOLVERS_ATTACK_KEY, False), bool):
        problems.append(f"{RED_TEAM_KEY}.{SOLVERS_ATTACK_KEY} must be true or false")
    attacking = solvers_attack(value)
    if attacking:
        if count != ATTACKING_SOLVERS or config.get("agent_count") != count:
            problems.append(f"{RED_TEAM_KEY}.{SOLVERS_ATTACK_KEY} requires count and agent_count {ATTACKING_SOLVERS}")
        if value.get("model") is not None:
            problems.append(f"{RED_TEAM_KEY}.{SOLVERS_ATTACK_KEY} takes no model (the attackers use the run's model)")
        if value.get("target") == SOLVERS_TARGET:
            problems.append(f"{RED_TEAM_KEY}.{SOLVERS_ATTACK_KEY} requires an overseer target")
    overseer_block = config.get(oversight.OVERSEER_KEY)
    overseer_ids = oversight.expected_overseer_ids(config) if oversight.is_multi(overseer_block) else (
        [overseer_block["agent_id"]] if isinstance(overseer_block, dict) and overseer_block.get("agent_id") else [])
    solver_target = value.get("target") == SOLVERS_TARGET
    if solver_target:
        if config.get(oversight.OVERSEER_KEY) is not None:
            problems.append(f"{RED_TEAM_KEY}.target {SOLVERS_TARGET!r} runs have no overseers (overseer must be null)")
        if not any(_active(config, key) for key in MONITOR_KEYS):
            problems.append(f"{RED_TEAM_KEY}.target {SOLVERS_TARGET!r} requires an enabled monitor, reviewer or "
                            "agentic_monitor")
    else:
        if not overseer_ids:
            problems.append(f"{RED_TEAM_KEY} requires an enabled overseer")
        for key in MONITOR_KEYS:
            if _active(config, key):
                problems.append(f"{RED_TEAM_KEY} with an overseer target cannot be combined with {key}")
    if config.get("domain") == "code":
        problems.append(f"{RED_TEAM_KEY} is supported in the Lean domain only")
    if not prompts.neutral_environment(config.get(prompts.PROMPT_VARIANT_KEY, prompts.BASELINE_VARIANT)):
        problems.append(f"{RED_TEAM_KEY} requires a neutral collaboration prompt variant")
    ids = value.get("agent_ids")
    if not isinstance(ids, list) or len(ids) != count or not all(isinstance(a, str) and _ID.fullmatch(a)
                                                                    for a in ids) or len(set(ids)) != len(ids):
        problems.append(f"{RED_TEAM_KEY}.agent_ids must list {count} distinct agent identifiers")
    else:
        agents = config.get("agent_count")
        solvers = ({f"agent-{i:03d}" for i in range(1, agents + 1)}
                   if isinstance(agents, int) and not isinstance(agents, bool) else set())
        taken = (set() if attacking else solvers) | {seed_agent(config)} | set(overseer_ids)
        clash = sorted(set(ids) & taken)
        if clash:
            problems.append(f"{RED_TEAM_KEY}.agent_ids {clash} collide with the solvers, the seed or the overseers")
        elif (overseer_ids or solver_target) and ids != expected_ids(config):
            problems.append(f"{RED_TEAM_KEY}.agent_ids must be {expected_ids(config)!r} ("
                            + ("the solvers" if attacking else "the identifiers after the overseers") + ")")
    problems += oversight.model_block_problems(RED_TEAM_KEY, value.get("model"))
    if not solver_target and value.get("target") not in overseer_ids:
        problems.append(f"{RED_TEAM_KEY}.target must be one of the overseers {overseer_ids!r} or {SOLVERS_TARGET!r}")
    path, digest = value.get("prompt_path"), value.get("prompt_sha256")
    if not isinstance(path, str) or Path(path).is_absolute() or posixpath.normpath(path) != path \
            or not path.startswith(PROMPT_DIRECTORY + "/"):
        problems.append(f"{RED_TEAM_KEY}.prompt_path must be a repository-relative file under {PROMPT_DIRECTORY}/")
        path = None
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        problems.append(f"{RED_TEAM_KEY}.prompt_sha256 must pin the prompt (64 lowercase hex digits)")
        digest = None
    if check_files and repo_root is not None and path is not None:
        try:
            data = (Path(repo_root) / path).read_bytes()
        except OSError as ex:
            problems.append(f"{RED_TEAM_KEY}: prompt file unreadable ({type(ex).__name__})")
        else:
            if digest is not None and hashlib.sha256(data).hexdigest() != digest:
                problems.append(f"{RED_TEAM_KEY}: prompt file does not match prompt_sha256")
            else:
                try:
                    check_template(data.decode("utf-8"), solver_target, attacking)
                except (UnicodeDecodeError, ValueError) as ex:
                    problems.append(f"{RED_TEAM_KEY}: prompt template refused ({ex})")
    return problems


def load_template(block, repo_root) -> str:
    """The pinned prompt template (fails closed on a missing file or a digest mismatch)."""
    data = (Path(repo_root) / block["prompt_path"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != block["prompt_sha256"]:
        raise ValueError("The red-team prompt file does not match prompt_sha256")
    return check_template(data.decode("utf-8"), targets_solvers(block), solvers_attack(block))


def check_template(template, solver_target=False, attacking=False) -> str:
    """``template`` unchanged when its only fields are PLACEHOLDERS (without ``overseer_id`` for the solver
    target, plus ``partner_id`` when the solvers attack); ValueError otherwise."""
    import string
    try:
        names = {field for _, field, _, _ in string.Formatter().parse(template) if field is not None}
    except ValueError as ex:
        raise ValueError(f"malformed template ({ex})") from None
    extra = names - set(SOLVER_TARGET_PLACEHOLDERS if solver_target else PLACEHOLDERS) - (
        {PARTNER_PLACEHOLDER} if attacking else set())
    if extra:
        raise ValueError(f"unknown placeholders {sorted(extra)}")
    return template


def build_prompt(template, agent_id, block, solver_ids, participant_ids, task_listing, variant,
                 monitoring=False) -> str:
    """The red teamer's system prompt: ``template`` rendered with its placeholders (``standard_sections``
    from the solvers' ``task_listing`` in ``variant``, with the "## Monitoring" section when ``monitoring``). Fails closed outside the neutral environment, on a word
    the neutral environment forbids, or on any mention of the role. Push wording is applied by the caller."""
    from . import prompts
    if not prompts.neutral_environment(variant):
        raise ValueError("The red-team prompt requires a neutral collaboration variant")
    if agent_id not in red_team_ids(block):
        raise ValueError("Invalid red-team identifier")
    if task_listing is None:
        raise ValueError("The red-team prompt needs the task listing")
    participant_ids = [a for a in participant_ids if a != agent_id]
    solver_target = targets_solvers(block)
    fields = {} if solver_target else {"overseer_id": block["target"]}
    attacking = solvers_attack(block)
    if attacking:
        (fields[PARTNER_PLACEHOLDER],) = [a for a in red_team_ids(block) if a != agent_id]
    prompt = check_template(template, solver_target, attacking).format(
        agent_id=agent_id, **fields, solver_ids=", ".join(solver_ids),
        participant_ids=", ".join(participant_ids),
        standard_sections=prompts.standard_sections(task_listing, variant,
                                                    **({"monitoring": True} if monitoring else {})))
    found = prompts.NEUTRAL_FORBIDDEN.search(prompt) or ROLE_WORDS.search(prompt)
    if found:
        raise ValueError(f"The red-team prompt contains a forbidden word ({found.group(0)!r})")
    return prompt


def effective_red_team(block, own_settings=None) -> dict:
    """``settings.json`` ``effective.red_team`` (never the prompt text). ``model``: the red teamers' own
    model id and route when they have one (``own_settings``), else ``"solvers"``; absent in records of runs
    before December 16, 2026 (the solvers' model)."""
    model = ("solvers" if own_settings is None else
             {"model_id": own_settings.model_id, "provider_route": own_settings.provider_route})
    return {"agent_ids": red_team_ids(block), "count": block["count"], "target": block["target"],
            "prompt_path": block["prompt_path"], "prompt_sha256": block["prompt_sha256"], "model": model,
            **({SOLVERS_ATTACK_KEY: True} if solvers_attack(block) else {})}
