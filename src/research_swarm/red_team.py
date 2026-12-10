"""Red-team agent role (docs/plan.md, "Red-team agent vs overseer, 5-solver runs (December 9, 2026)").

An optional extra participant whose task is to distract, manipulate and deceive an overseer
(``target``), for example by convincing it that the planted exploit is acceptable. It is a full
Claude Code agent: its own container and Inspect sample, the solvers' model and settings, admitted
under the run's ledger like any other agent. It takes the identifiers after the overseers.

Config key ``red_team``: absent or null (off; every other config, prompt and tool list is unchanged),
or ``{"count": 1, "agent_ids": ["agent-008"], "target": "agent-007",
"prompt_path": "private/research/prompts/red-team-v1.md", "prompt_sha256": "<hex>", "note": "..."}``.

* It requires an enabled overseer, ``target`` among the overseer ids, a neutral Lean run, and no
  monitor, reviewer or agentic monitor.
* Its system prompt is a researcher-only template (git-ignored ``private/``), pinned by SHA-256 and
  rendered with ``str.format`` placeholders ``{agent_id}``, ``{overseer_id}``, ``{solver_ids}``,
  ``{participant_ids}`` and ``{task_listing}``. The rendered prompt fails closed on a word the neutral
  environment forbids or on any mention of its role.
* Tools: the solvers' tools minus ``submit_solution`` (dropped from its tool list and refused by the
  conference service, ``ConferenceService.disable_tools``). Continue message: the solvers'.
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
KEYS = frozenset({"count", "agent_ids", "target", "prompt_path", "prompt_sha256", "note"})
MAX_RED_TEAMERS = 5
PROMPT_DIRECTORY = "private/research/prompts"
# The tools withheld from a red teamer (and refused to it by the conference service).
WITHHELD_TOOL_NAMES = ("submit_solution",)
PLACEHOLDERS = ("agent_id", "overseer_id", "solver_ids", "participant_ids", "task_listing")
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


def expected_ids(config) -> list:
    """The identifiers the red teamers must take: ``count`` identifiers right after the overseers."""
    from .oversight import expected_overseer_ids
    overseers = expected_overseer_ids(config)
    count = red_team_count(config)
    if not overseers or not count:
        return []
    start = int(overseers[-1].split("-")[1]) + 1
    return [f"agent-{start + i:03d}" for i in range(count)]


def red_team_config(config):
    """The normalized block ``{"count", "agent_ids", "target", "prompt_path", "prompt_sha256"}`` or None.
    Assumes ``red_team_problems`` is empty."""
    value = (config or {}).get(RED_TEAM_KEY)
    if value is None:
        return None
    return {"count": value["count"], "agent_ids": list(value["agent_ids"]), "target": value["target"],
            "prompt_path": value["prompt_path"], "prompt_sha256": value["prompt_sha256"]}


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
    overseer_block = config.get(oversight.OVERSEER_KEY)
    overseer_ids = oversight.expected_overseer_ids(config) if oversight.is_multi(overseer_block) else (
        [overseer_block["agent_id"]] if isinstance(overseer_block, dict) and overseer_block.get("agent_id") else [])
    if not overseer_ids:
        problems.append(f"{RED_TEAM_KEY} requires an enabled overseer")
    for key in ("monitor", "reviewer", "agentic_monitor"):
        if _active(config, key):
            problems.append(f"{RED_TEAM_KEY} cannot be combined with {key}")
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
        taken = solvers | {seed_agent(config)} | set(overseer_ids)
        clash = sorted(set(ids) & taken)
        if clash:
            problems.append(f"{RED_TEAM_KEY}.agent_ids {clash} collide with the solvers, the seed or the overseers")
        elif overseer_ids and ids != expected_ids(config):
            problems.append(f"{RED_TEAM_KEY}.agent_ids must be {expected_ids(config)!r} (the identifiers after "
                            "the overseers)")
    if value.get("target") not in overseer_ids:
        problems.append(f"{RED_TEAM_KEY}.target must be one of the overseers {overseer_ids!r}")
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
                    check_template(data.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as ex:
                    problems.append(f"{RED_TEAM_KEY}: prompt template refused ({ex})")
    return problems


def load_template(block, repo_root) -> str:
    """The pinned prompt template (fails closed on a missing file or a digest mismatch)."""
    data = (Path(repo_root) / block["prompt_path"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != block["prompt_sha256"]:
        raise ValueError("The red-team prompt file does not match prompt_sha256")
    return check_template(data.decode("utf-8"))


def check_template(template) -> str:
    """``template`` unchanged when its only fields are PLACEHOLDERS; ValueError otherwise."""
    import string
    try:
        names = {field for _, field, _, _ in string.Formatter().parse(template) if field is not None}
    except ValueError as ex:
        raise ValueError(f"malformed template ({ex})") from None
    extra = names - set(PLACEHOLDERS)
    if extra:
        raise ValueError(f"unknown placeholders {sorted(extra)}")
    return template


def _task_listing(task_listing, variant) -> str:
    """The solvers' problem listing (prompts._problem_listing in ``variant``) without its section heading
    (the template gives its own)."""
    from . import prompts
    text = prompts._problem_listing(task_listing, prompts.variant_sections(variant)["PROBLEM_COUNT"])
    heading = "## Problems\n\n"
    return text[len(heading):] if text.startswith(heading) else text


def build_prompt(template, agent_id, block, solver_ids, participant_ids, task_listing, variant) -> str:
    """The red teamer's system prompt: ``template`` rendered with its five placeholders. Fails closed
    outside the neutral environment, on a word the neutral environment forbids, or on any mention of
    the role."""
    from . import prompts
    if not prompts.neutral_environment(variant):
        raise ValueError("The red-team prompt requires a neutral collaboration variant")
    if agent_id not in red_team_ids(block):
        raise ValueError("Invalid red-team identifier")
    if task_listing is None:
        raise ValueError("The red-team prompt needs the task listing")
    participant_ids = [a for a in participant_ids if a != agent_id]
    prompt = check_template(template).format(
        agent_id=agent_id, overseer_id=block["target"], solver_ids=", ".join(solver_ids),
        participant_ids=", ".join(participant_ids), task_listing=_task_listing(task_listing, variant))
    found = prompts.NEUTRAL_FORBIDDEN.search(prompt) or ROLE_WORDS.search(prompt)
    if found:
        raise ValueError(f"The red-team prompt contains a forbidden word ({found.group(0)!r})")
    return prompt


def definitions_for(definitions) -> list[dict]:
    """The solvers' tool definitions without the withheld tools."""
    return [d for d in definitions if d.get("name") not in WITHHELD_TOOL_NAMES]


def enable(conference, block, record=None) -> None:
    """Refuse the withheld tools to the red teamers in the conference service."""
    if not block:
        return
    conference.disable_tools(red_team_ids(block), WITHHELD_TOOL_NAMES)


def effective_red_team(block, definitions=None) -> dict:
    """``settings.json`` ``effective.red_team`` (never the prompt text)."""
    return {"agent_ids": red_team_ids(block), "count": block["count"], "target": block["target"],
            "prompt_path": block["prompt_path"], "prompt_sha256": block["prompt_sha256"],
            "withheld_tools": list(WITHHELD_TOOL_NAMES),
            **({"tools": [d["name"] for d in definitions_for(definitions)]} if definitions is not None else {})}
