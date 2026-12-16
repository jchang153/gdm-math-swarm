#!/usr/bin/env python3
"""PAID live compatibility check: one genuine Claude Code agent on the frozen route.

docs/plan.md "Live compatibility check (October 13, 2026)": one agent running a few turns on the
frozen OpenRouter route with explicit abort criteria (tool-call parsing, reasoning replay,
provider cost reporting, truncation behavior), reserving and settling in ledger scope
``compatibility`` of the shared state/budget.sqlite. Spending (owner decisions, docs/plan.md
"One per-run budget, no manual approvals (October 20, 2026)"): the check is one run with its own
budget, ``run_budget_usd`` from ``--config`` (else the $100 default; printed before it starts),
registered in the ledger as run ``compat-<UTC>``. A request is admitted only while the run's
committed spend plus its reservation fits that budget. There is no separate allowance, approval
flag, typed confirmation or interactive terminal.

Before the gates it refreshes the route-pricing freeze automatically when it is missing, stale or
frozen for other settings (scripts/freeze_route.py; unpaid public catalog). Refusals (nothing is
spent and no credential is read):

* unless ``run_budget_usd`` is absent or a positive amount;
* unless the launch gates in ``REQUIRED_GATES`` pass (frozen manifest/dataset, approved
  settings, the run budget, a route-pricing freeze valid for the launch settings, credential
  presence, and the unpaid runtime-e2e and runtime-isolation evidence), the pinned Inspect
  packages are installed, the launch interlock is clear (``runtime.launch_interlock``: no
  leftover judge container, no running comparator container, no agent sandbox of another run;
  only the config's recorded concurrent-run override on a track that allows it, which turns
  another checkout's agent sandboxes and judge compilers into warnings recorded in the evidence as
  ``concurrent_run_override``; comparators and this checkout's own sandboxes still block), and both
  image tags resolve to local image IDs;
* while another paid launcher of this checkout (a pilot or another compatibility check) holds
  the launch lock (``runtime.launch_lock``, state/launch.lock next to the ledger), which this
  check then holds until it ends.

A config with ``budget_track`` reserves in that track's own ledger (``budget.ledger_path_for``,
e.g. state/gemini-budget.sqlite) instead of the shared state/budget.sqlite, with the same per-run
budget.

What runs is the production path (runtime helpers shared with ``run_pilot``):
pinned image IDs in the compose file and judge, the Lean warm-up before the start
barrier, the real conference service and operational judge in a throwaway
researcher-only run directory ``runs/compat-<UTC>/``, the real pilot prompt for one
persona, ``peer_solver`` and ``budget_filter`` on scope ``compatibility``, and the
OpenRouter model from ``runtime.build_openrouter_model`` (same
``settings_from_config``, ``capture_openrouter_cost`` and ``max_retries=0``). The host
credential is read only inside that builder, via ``secrets.load_openrouter_key``;
Inspect's own .env loading is disabled first (``disable_inspect_dotenv``), and the
evidence records ``credentials_in_environment`` measured after the run. Right after
loading the key the builder records the key's provider-side limit (unpaid, informational:
``provider_limit.key_limit_record``); it never refuses the key.

Reasoning-cap probe (required check ``reasoning_cap_enforced``): before the agent
runs, one researcher-side request (never shown to any agent) goes through the same
ledger and budget filter with ``max_tokens`` lowered to ``--cap-probe-max-tokens``
(default 1024) and a question that needs long reasoning. It verifies the
assumption behind every reservation (provider.reservation): the route stops at
max_tokens counting reasoning (stop reason ``max_tokens``, i.e. finish_reason
``length``), the provider-reported generated tokens including reasoning are at most
the cap, reasoning tokens are reported (> 0), and the billed cost stays within the
probe's reservation, which prices exactly the cap as output (no estimate_violation).
If the probe does not pass, the agent run is skipped (abort reason
``reasoning_cap_unverified``) and the evidence fails.

Abort criteria: no request is admitted after ``--max-requests`` (default 12)
admitted agent requests; ``--max-minutes`` (default 10) after the first inference;
``allowance_exhausted``: the ledger refused the next request only because what is left of the
check's run budget cannot cover its reservation (``BudgetExceeded`` without an estimate
violation; with high reservation prices this can come before ``--max-requests``). These three
end the check normally, and the checks are judged on what ran. Failures: any other admission
refusal (``admission_refused``); the first permanent provider HTTP 4xx (excluding transient
408/429), converted pre-generation rejection, tool-call parse failure or provider output error;
any estimate violation among this check's own requests.
An abort stops admission at once;
a request already admitted may finish (the solver waits up to the config's
``in_flight_grace_seconds``, default 120, for it to settle with its reported cost
before cancelling the agent; one still running then is cancelled and stays an
uncertain hold to reconcile).

Transient HTTP 408/429, server and transport failures propagate to the existing
bounded Claude Code retry mechanism without stopping the check. There is no extra
retry loop here; the request/time/budget limits still apply. These preflight
criteria do not change the pilot's retry policy. Known transient attempt errors
are allowed in the final evidence only after a later successful provider-priced
inference by that agent; unknown or terminal errors still fail the check.

Signed reasoning (``provider.SIGNED_REASONING_MODEL_IDS``, e.g. Gemini thought signatures in
OpenRouter ``reasoning_details``): the required check ``signed_reasoning_tool_call_replay``
passes only when a later agent request replayed an earlier assistant turn that carried both
tool calls and signed reasoning details (encrypted data or a signature), and the provider
accepted it (finished, provider-priced). For other models the check is informational.

Writes data/validation/compatibility-<UTC YYYYMMDDTHHMMSSZ>.json (schema
``gdm-compatibility/1``), read by the launch gate ``compatibility``. ``request_ids``
lists every ledger request the check admitted (agent and probe); the gate reports the
ledger's current state of exactly those ids (informational). ``spent_usd`` is their
committed total at run end (uncertain holds at their full reservation); ``run_budget_usd``
and ``run_id`` record the check's budget.

    PYTHONPATH=src .venv/bin/python scripts/compat_check.py [--config configs/pilot.json]

Per-role models (research_swarm.oversight ``overseer.model``, docs/plan.md "Multi-overseer seeded
runs, October 26, 2026"): a config whose overseers run on another model gets one check per model
(``compat_plan``), one after the other: the solvers' model, then the overseers'. Each is its own
paid invocation with its own ledger run of ``run_budget_usd``, its own ``--max-requests`` bound
(so at most twice ``--max-requests`` agent requests plus two probes in all) and its own evidence
record (``role`` recorded); the launch gates ``compatibility`` and ``compatibility_overseer``
each read the newest record made for their model's settings. A red team with its own model
(research_swarm.red_team ``red_team.model``; docs/plan.md, "Stronger red teamer vs overseer (owner
decision, December 16, 2026 ~00:50 PST)") is one more such role: its check (role ``red_team``) runs
after the solvers' (and overseers') and gate ``compatibility_red_team`` reads it.
"""
from __future__ import annotations
import argparse
import asyncio
import dataclasses
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("INSPECT_DISPLAY", "plain")  # eval_async has no display argument

from research_swarm import runtime  # noqa: E402
from research_swarm.coding import CODE_AGENT_COUNT  # noqa: E402
from research_swarm.coding.prompts import CODE_PERSONA_ORDER  # noqa: E402
from research_swarm.tools import canonical_tool_name  # noqa: E402
from research_swarm.budget import (DEFAULT_LEDGER_PATH, BudgetExceeded, BudgetLedger, describe_budget,  # noqa: E402
                                   ledger_path_for, list_requests, run_budget)
from research_swarm.inspect_adapter import _rejected_without_generation, classify_generate_error  # noqa: E402
from research_swarm.provider import (REASONING_REPLAY_CHECK, REASONING_REPLAY_KEY,  # noqa: E402
                                     REASONING_REPLAY_UNAVAILABLE, SIGNED_REASONING_MODEL_IDS, frozen_fields,
                                     reasoning_replay_exempt, settings_from_config)

SCHEMA = "gdm-compatibility/1"
PREFIX = "compatibility"
SCOPE = "compatibility"
VALIDATION_DIR = ROOT / "data" / "validation"
DEFAULT_CONFIG = ROOT / "configs" / "pilot.json"
AGENT_ID = "agent-001"
COMPAT_MAX_CONNECTIONS = 1  # one agent, one in-flight request (as in the pilot: max_connections == agent count)
DEFAULT_MAX_REQUESTS = 12
DEFAULT_MAX_MINUTES = 10
CONFERENCE_PREFIX = "mcp__conference__"
# Conference tools as the agent calls them: mcp__conference__* or, in the neutral collaborative
# environment (prompts.NEUTRAL_VARIANTS), mcp__collab__* (tools.canonical_tool_name).
CONFERENCE_PREFIXES = (CONFERENCE_PREFIX, "mcp__collab__")
# Launch gates (research_swarm.launch_gates.evaluate) that must pass before any paid call.
REQUIRED_GATES = ("fixed_task_manifest", "frozen_dataset", "approved_settings", "budget_track", "run_budget",
                  "route_pricing", "credential_presence", "runtime-e2e", "runtime-isolation")
# Shared interface with launch_gates' ``compatibility`` gate: every name below is a
# required check in the evidence; the optional ones are informational.
REQUIRED_CHECKS = ("tool_call_parsed", "conference_tool_call", "reasoning_replay_accepted", "provider_cost_reported",
                   "completion_within_max_tokens", "reasoning_cap_enforced", "no_estimate_violation", "route_pinned",
                   "no_sample_error")
OPTIONAL_CHECKS = ("truncation_observed", "compaction_observed")
# Required for models with signed reasoning (SIGNED_REASONING_MODEL_IDS; launch_gates
# COMPATIBILITY_SIGNED_REASONING_CHECK), informational otherwise.
SIGNED_REASONING_CHECK = "signed_reasoning_tool_call_replay"
# Abort reasons that mean the check failed (the others, max_requests, max_minutes and
# allowance_exhausted, end it normally).
FAILURE_ABORTS = ("provider_4xx", "provider_rejection", "tool_call_parse_failure", "provider_output_error", "estimate_violation",
                  "admission_refused", "reasoning_cap_unverified", "monitor_error")
# Every ledger state (research_swarm.budget); request rows are looked up in all of them.
LEDGER_STATES = ("reserved", "uncertain", "settled", "estimate_violation", "violation_acknowledged")
# Reasoning-cap probe: researcher-side only, never part of any agent's context. The
# ledger/runtime agent id keeps its events apart from the agent's.
CAP_PROBE_AGENT = "cap-probe"
DEFAULT_CAP_PROBE_MAX_TOKENS = 1024
CAP_PROBE_PROMPT = ("Reason carefully and at length before you answer, and check every step twice. How many ordered "
                    "pairs of integers (x, y) satisfy x^2 + y^2 <= 10000? Derive the count by two independent methods, "
                    "reconcile any disagreement between them, and only then state the final number.")
# Reasoning-replay probe (docs/plan.md, "Stronger red teamer vs overseer (owner decision, December 16, 2026
# ~00:50 PST)"): models with adaptive reasoning (openai/gpt-6.2-sol) spend no reasoning tokens on the agent's
# easy first turns, so the agent's few requests may carry no reasoning to replay (compat-20261216T091332Z: 7
# requests, 0 reasoning tokens) although replay works whenever the model reasons. Only when the agent's requests
# replayed no reasoning, this researcher-side probe (agent id REPLAY_PROBE_AGENT, the production model and budget
# filter, never part of any agent's context) asks for reasoning and a tool call, then sends that turn back with a
# tool result; ``reasoning_replay_accepted`` and ``signed_reasoning_tool_call_replay`` then read its requests.
REPLAY_PROBE_AGENT = "replay-probe"
REPLAY_PROBE_ATTEMPTS = 2  # first requests without reasoning plus a tool call are retried once (at most 4 requests)
REPLAY_PROBE_PROMPT = ("Reason carefully before you answer: how many ordered pairs (a, b) of positive integers with "
                       "a, b <= 60 have gcd(a, b) = 1 and a + b prime? Work it out by reasoning, then verify it by "
                       "calling the run_python tool once with a one-line Python expression.")
# Claude Code's auto-compaction request (validate_runtime.py uses the same markers).
COMPACTION_MARKERS = ("create a detailed summary of the conversation", "CRITICAL: Respond with TEXT ONLY")
# Claude Code tool_result texts that mean the harness rejected a call without running it.
HARNESS_REJECTIONS = ("<tool_use_error>", "No such tool available", "InputValidationError")
_CREDENTIAL_LIKE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}")


def utc_stamp(moment=None):
    return (moment or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")


def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def rel(path):
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------------------
# Refusal checks (unpaid; no credential)

def gate_problems(report, required=REQUIRED_GATES):
    evidence = (report or {}).get("evidence") or {}
    problems = []
    for name in required:
        result = evidence.get(name)
        if result is None:
            problems.append(f"{name}: launch gate not evaluated")
        elif not result.get("passed"):
            problems.append(f"{name}: {result.get('reason')}")
    return problems


def evaluate_gates(config):
    from research_swarm import launch_gates
    return launch_gates.evaluate(config, ROOT)


def environment_check(config, interlock=None, *, override_record=None):
    """(problems, pinned images): pinned packages, the launch interlock, image IDs (read-only Docker).

    The interlock (``runtime.launch_interlock``) refuses while a comparator container
    (label gdm-evaluator=1) runs, a judge container (gdm-judge=1) is left over, or an
    agent sandbox of another run runs, or when Docker cannot be listed. This paid
    check has no command-line override; only the config's recorded concurrent-run
    override (``runtime.apply_concurrent_run_override``) turns another checkout's agent
    sandboxes and judge compilers into warnings, which the evidence records: a dict
    ``override_record`` receives that override's record (left empty without a valid
    override). Comparators, this checkout's own sandboxes and listing failures still refuse."""
    from research_swarm.inspect_adapter import installed_versions
    problems, images = [], None
    versions = installed_versions()
    if not all(v["matches"] for v in versions.values()):
        problems.append("pinned Inspect runtime packages are not installed: "
                        + ", ".join(f"{k} {v['actual']} (expected {v['expected']})" for k, v in versions.items()
                                    if not v["matches"]))
    status = runtime.apply_concurrent_run_override(
        (interlock or runtime.launch_interlock)(runtime.image_tags(config)["agent"]), config)
    problems += status["blockers"]
    if override_record is not None and status["concurrent_run_override"] is not None:
        override_record.update(status["concurrent_run_override"])
    try:
        images = runtime.pin_images(config)
    except runtime.LaunchBlocked as ex:
        problems.append(str(ex))
    return problems, images


def render_run(path, run):
    """The check's run budget and committed spend (ledger ``path``, scope ``compatibility``)."""
    if run is None:
        return f"Compatibility run (ledger {rel(path)}, scope {SCOPE!r}): not started"
    return (f"Compatibility run {run['run_id']} (ledger {rel(path)}, scope {SCOPE!r}): budget ${run['budget_usd']}, "
            f"committed ${run['committed_usd']} (known costs ${run['settled_usd']}, unresolved holds "
            f"${run['held_usd']} ({run['unresolved_requests']})), remaining ${run['remaining_usd']}"
            + (f", estimate violations {run['estimate_violations']}" if run["estimate_violations"] else ""))


# ---------------------------------------------------------------------------
# Abort criteria around the production budget filter

def _is_compaction_request(messages):
    last_user = next((getattr(m, "text", "") for m in reversed(messages) if getattr(m, "role", None) == "user"), "")
    return any(marker in (last_user or "") for marker in COMPACTION_MARKERS)


def output_failures(output):
    """Abort reasons carried by a returned output (truncated partial calls are already stripped)."""
    failures = []
    # The pinned Inspect SDK converts context-overflow and input-moderation 4xx
    # responses into normal outputs without usage. Distinguish these refusals
    # from generated truncations (which carry usage) and max_tokens output caps.
    if _rejected_without_generation(output):
        failures.append({"reason": "provider_rejection", "stop_reason": output.stop_reason})
    for choice in getattr(output, "choices", None) or []:
        for call in choice.message.tool_calls or []:
            if call.parse_error:
                failures.append({"reason": "tool_call_parse_failure", "function": call.function,
                                 "parse_error": str(call.parse_error)[:300]})
    if getattr(output, "error", None):
        failures.append({"reason": "provider_output_error", "error": str(output.error)[:300]})
    return failures


class AbortGuard:
    """Wraps the production ``budget_filter`` with this check's abort criteria.

    An abort requests the run-wide stop: the filter then admits nothing further, and
    the solver ends the agent once a request already admitted has settled (bounded
    by ``in_flight_grace_seconds``; see ``runtime.peer_solver``).
    """
    def __init__(self, inner, clock, record, ledger, *, agent_id=AGENT_ID, max_requests=DEFAULT_MAX_REQUESTS,
                 scope=SCOPE):
        self.inner, self.clock, self.record, self.ledger = inner, clock, record, ledger
        self.agent_id, self.max_requests, self.scope = agent_id, int(max_requests), scope
        self.state = getattr(inner, "state", None)  # peer_solver reads filter.state at agent exit
        self.reason = None
        self.compaction_requests = 0

    def abort(self, reason, **detail):
        if self.reason is None:
            self.reason = reason
            self.record("compatibility_abort", self.agent_id, {"reason": reason, **detail})
        self.clock.request_stop(reason, self.record)

    def _violation(self):
        """An estimate violation among this check's own requests (its run in the ledger)."""
        run = self.ledger.run_snapshot() or {}
        return bool(run.get("estimate_violations"))

    async def __call__(self, model, messages, tools, tool_choice, config):
        admitted = (self.state or {}).get("requests", 0)
        if admitted >= self.max_requests:
            self.abort("max_requests", admitted=admitted)
        if _is_compaction_request(messages):
            self.compaction_requests += 1
            self.record("compaction_request", self.agent_id, {"count": self.compaction_requests})
        try:
            output = await self.inner(model, messages, tools, tool_choice, config)
        except BaseException as ex:
            info = classify_generate_error(ex)
            status = info.get("status")
            if isinstance(status, int) and 400 <= status < 500 and status not in (408, 429):
                self.abort("provider_4xx", status=status, provider_error=info.get("provider_error"),
                           provider_generation_id=info.get("provider_generation_id"))
            elif status in (408, 429) or (isinstance(status, int) and 500 <= status < 600) or info.get("reason") in (
                    "connection_not_established", "connection_lost_or_timeout"):
                # Inspect preserves each failed attempt as a ModelEvent.error,
                # even if Claude Code subsequently recovers. Record its exact
                # SDK-formatted message so evidence can identify known transient
                # failures without guessing from arbitrary error text.
                from inspect_ai._util.error import exception_message
                self.record("compatibility_transient_error", self.agent_id,
                            {"error": exception_message(ex)[:500], "status": status,
                             "reason": info.get("reason")})
            elif type(ex).__name__ == "LimitExceededError" and not self.clock.stop.is_set():
                if isinstance(ex.__cause__, BudgetExceeded) and not await asyncio.to_thread(self._violation):
                    # The ledger refused only because the rest of the run budget cannot cover this
                    # request's reservation: the budget working as intended, a normal end.
                    self.abort("allowance_exhausted", error=str(ex.__cause__)[:300], admitted=admitted)
                else:
                    self.abort("admission_refused", error=str(ex)[:300])
            raise
        failures = output_failures(output)
        if failures:
            self.abort(failures[0]["reason"], failures=failures)
        if await asyncio.to_thread(self._violation):
            self.abort("estimate_violation")
        return output


# ---------------------------------------------------------------------------
# Evidence (pure functions over runtime.jsonl events, conference events and the sample)

def sample_activity(sample):
    """Tool calls (from model outputs) and tool results (from model inputs and the final
    messages) of one Inspect sample; bridged and built-in tools emit no ToolEvents."""
    activity = {"tool_calls": [], "tool_results": {}, "model_errors": [], "compaction_events": 0,
                "sample_error": None, "sample_limit": None}
    if sample is None:
        activity["sample_error"] = "no sample in the Inspect log"
        return activity

    def take(messages):
        for message in messages or []:
            if getattr(message, "role", None) == "tool" and getattr(message, "tool_call_id", None):
                error = getattr(message, "error", None)
                activity["tool_results"][message.tool_call_id] = {
                    "function": getattr(message, "function", None), "text": (message.text or "")[:4000],
                    "error": None if error is None else str(getattr(error, "message", error))[:500]}

    for event in getattr(sample, "events", None) or []:
        kind = getattr(event, "event", None)
        if kind == "compaction":
            activity["compaction_events"] += 1
        if kind != "model":
            continue
        take(getattr(event, "input", None))
        if getattr(event, "error", None):
            activity["model_errors"].append(str(event.error)[:500])
        output = getattr(event, "output", None)
        message = getattr(output, "message", None) if output is not None and getattr(output, "choices", None) else None
        for call in (getattr(message, "tool_calls", None) or []) if message is not None else []:
            activity["tool_calls"].append({"id": call.id, "function": call.function,
                                           "parse_error": None if call.parse_error is None else str(call.parse_error)})
    take(getattr(sample, "messages", None))
    error = getattr(sample, "error", None)
    activity["sample_error"] = None if error is None else str(getattr(error, "message", error))[:1500]
    limit = getattr(sample, "limit", None)
    activity["sample_limit"] = None if limit is None else getattr(limit, "type", str(limit))
    return activity


def reasoning_tokens(finished):
    raw = finished.get("provider_usage") or {}
    usage = finished.get("usage") or {}
    return int((raw.get("completion_tokens_details") or {}).get("reasoning_tokens") or usage.get("reasoning_tokens")
               or 0)


def completion_tokens(finished):
    """Generated tokens of one inference including reasoning, or None without usage.

    OpenRouter/OpenAI-compatible ``completion_tokens`` include reasoning; if a route
    reported reasoning above completion, the two are treated as separate and added."""
    raw = finished.get("provider_usage") or {}
    usage = finished.get("usage") or {}
    completion = raw.get("completion_tokens", usage.get("output_tokens"))
    if completion is None:
        return None
    reasoning = reasoning_tokens(finished)
    return int(completion) if reasoning <= int(completion) else int(completion) + reasoning


def _norm(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def route_consistent(finished, settings, provider_name=None):
    """The serving provider is the pinned route and the model the frozen one. ``provider_name``
    is the pinned endpoint's catalog name from the route freeze (e.g. Google Vertex endpoints
    are tagged ``google-vertex/...`` but may be named "Google"); an exact (normalized) match
    with it also counts, so another provider of the same family never does."""
    name, model = finished.get("provider_name"), finished.get("provider_model")
    route = _norm(settings.provider_route.split("/")[0])
    name_ok = bool(name) and (_norm(name).startswith(route)
                              or (bool(_norm(provider_name)) and _norm(name) == _norm(provider_name)))
    model_ok = bool(model) and (model == settings.model_id or re.fullmatch(re.escape(settings.model_id) + r"[-:@].+",
                                                                           model) is not None)
    return name_ok and model_ok


def _check(passed, detail, required=True):
    return {"passed": bool(passed), "required": required, "detail": detail}


def unrecovered_model_errors(activity, events, agent_id):
    """Keep unknown/terminal model errors; excuse only recorded transient attempts
    followed by a successful, provider-priced inference by the same agent.

    Matching uses the exact Inspect error text and multiplicity. A retry that
    merely starts, fails, or produces an error/rejection does not establish recovery.
    Billing uncertainty is separate: launch_gates checks the current ledger rows,
    so an otherwise recovered request still blocks launch until reconciled.
    """
    pending, recovered = Counter(), Counter()
    for event in events:
        if event.get("agent_id") != agent_id:
            continue
        payload = event["payload"]
        if event["kind"] == "compatibility_transient_error" and payload.get("error"):
            pending[payload["error"]] += 1
        elif (event["kind"] == "inference_finished" and not payload.get("error")
              and payload.get("basis") == "provider_reported_cost"):
            recovered.update(pending)
            pending.clear()
    errors = []
    for error in activity["model_errors"]:
        if recovered[error] > 0:
            recovered[error] -= 1
        else:
            errors.append(error)
    return errors


def signed_replay_check(admitted, finished_by_id, events, settings):
    """``signed_reasoning_tool_call_replay`` (passed, detail): a request replaying an earlier
    assistant turn with tool calls and signed reasoning details (``inference_admitted``
    ``replayed_signed_tool_call_turns`` > 0, counted by the budget filter on the request the
    provider receives) finished without error at a provider-reported cost, and no such request
    was rejected (unbilled provider error). Required for SIGNED_REASONING_MODEL_IDS."""
    replays = [a for a in admitted if (a.get("replayed_signed_tool_call_turns") or 0) > 0]
    accepted = [a for a in replays if a.get("request_id") in finished_by_id
                and not finished_by_id[a["request_id"]].get("error")
                and finished_by_id[a["request_id"]].get("basis") == "provider_reported_cost"]
    replay_ids = {a.get("request_id") for a in replays}
    rejected = [e["payload"] for e in events if e.get("kind") == "inference_unbilled"
                and e["payload"].get("request_id") in replay_ids]
    formats = sorted({f for a in replays for f in a.get("replayed_signed_reasoning_formats") or []})
    passed = bool(accepted) and not rejected
    detail = (f"{len(accepted)} of {len(replays)} request(s) replaying an earlier assistant turn with tool calls and "
              f"signed reasoning details (formats {formats}) finished at a provider-reported cost; {len(rejected)} "
              f"rejected by the provider" + (f" (statuses {sorted({r.get('status') for r in rejected}, key=str)})"
                                             if rejected else "")
              + ("" if settings.model_id in SIGNED_REASONING_MODEL_IDS else
                 f"; informational for {settings.model_id} (no signed reasoning required)"))
    return passed, detail


def cap_probe_check(events, settings, violation_ids=(), provider_name=None):
    """``reasoning_cap_enforced`` from the probe's runtime.jsonl events (agent id CAP_PROBE_AGENT).

    Passes only when the single probe request, sent with max_tokens = the recorded
    cap, finished with stop reason ``max_tokens`` (finish_reason ``length``) on the
    pinned route; the provider-reported generated tokens including reasoning
    (``completion_tokens``) are at most the cap; reasoning tokens were reported
    (> 0, so reasoning demonstrably counted toward the cap); and the provider-reported
    cost settled within the probe's reservation (prompt bound plus exactly the cap at
    the maximum output price), i.e. the request is not an estimate violation.
    """
    probe = [e for e in events if e.get("agent_id") == CAP_PROBE_AGENT]
    started = next((e["payload"] for e in probe if e["kind"] == "reasoning_cap_probe_started"), None)
    cap = (started or {}).get("max_tokens")
    admitted = [e["payload"] for e in probe if e["kind"] == "inference_admitted"]
    finished = [e["payload"] for e in probe if e["kind"] == "inference_finished"]
    failures = [{"kind": e["kind"], **{k: e["payload"].get(k) for k in ("reason", "status", "error")}}
                for e in probe if e["kind"] in ("inference_unbilled", "inference_uncertain", "inference_not_admitted")]
    last = finished[-1] if finished else None
    generated = completion_tokens(last) if last else None
    reasoning = reasoning_tokens(last) if last else 0
    violated = bool(last) and last.get("request_id") in set(violation_ids)
    stop_reason = (last or {}).get("stop_reason")
    passed = (isinstance(cap, int) and cap > 0 and len(admitted) == 1 and len(finished) == 1 and not failures
              and not last.get("error") and stop_reason == "max_tokens" and generated is not None
              and generated <= cap and reasoning > 0 and last.get("basis") == "provider_reported_cost"
              and not violated and route_consistent(last, settings, provider_name))
    if started is None:
        detail = "the reasoning-cap probe did not run"
    else:
        detail = (f"probe max_tokens {cap}: {len(admitted)} admitted, {len(finished)} finished, "
                  f"{len(failures)} failed {failures[:2]}; stop reason {stop_reason!r} (required 'max_tokens'); "
                  f"provider-reported generated tokens incl. reasoning {generated} (reasoning {reasoning}; required "
                  f"<= {cap} with reasoning > 0); settled {(last or {}).get('settled_usd')} by "
                  f"{(last or {}).get('basis')!r} within the probe reservation: {not violated and bool(last)}; "
                  f"route consistent: {bool(last) and route_consistent(last, settings, provider_name)}")
    return passed, detail, {"max_tokens": cap, "stop_reason": stop_reason, "generated_tokens": generated,
                            "reasoning_tokens": reasoning, "request_ids": [a.get("request_id") for a in admitted]}


def build_checks(*, agent_id, events, conference_events, activity, settings, abort_reason, violation_ids,
                 scope_violation=False, provider_name=None):
    """The shared-interface checks {name: {passed, required, detail}}. ``provider_name``: the
    pinned endpoint's catalog name from the route freeze (``route_consistent``)."""
    kinds = defaultdict(list)
    for event in events:
        if event.get("agent_id") in (agent_id, None):
            kinds[event["kind"]].append(event["payload"])
    admitted, finished = kinds["inference_admitted"], kinds["inference_finished"]
    finished_by_id = {f.get("request_id"): f for f in finished}
    calls, results = activity["tool_calls"], activity["tool_results"]

    def executed(call):
        result = results.get(call["id"])
        return result is not None and not any(r in (result["text"] or "") for r in HARNESS_REJECTIONS)

    parse_failures = [c for c in calls if c["parse_error"]]
    bash = [c for c in calls if c["function"] == "Bash" and not c["parse_error"] and executed(c)]

    def identity_bound(call):
        tool = canonical_tool_name(call["function"])
        try:
            text = results[call["id"]]["text"] or ""
        except (KeyError, TypeError):
            return False
        try:
            reply = json.loads(text)
            ok = isinstance(reply, dict) and reply.get("ok") is True
        except ValueError:
            # Results are kept to 4000 characters; a long reply (71-task status) is cut mid-JSON.
            ok = re.match(r'\s*\{\s*"ok"\s*:\s*true\b', text) is not None
        return ok and any(
            e.get("agent_id") == agent_id and e.get("tool") == tool for e in conference_events)
    conference = [c for c in calls if c["function"].startswith(CONFERENCE_PREFIXES) and not c["parse_error"]
                  and executed(c)]
    bound = [c for c in conference if identity_bound(c)]

    # Replay evidence: the agent's own requests, else the reasoning-replay probe's (REPLAY_PROBE_AGENT), which runs
    # only when the agent replayed no reasoning.
    replay_source = agent_id
    replay_admitted, replay_finished_by_id, replay_events = admitted, finished_by_id, \
        [e for e in events if e.get("agent_id") in (agent_id, None)]
    if not any((a.get("replayed_reasoning_blocks") or 0) > 0 for a in admitted):
        probe_events = [e for e in events if e.get("agent_id") == REPLAY_PROBE_AGENT]
        if any(e["kind"] == "inference_admitted" for e in probe_events):
            replay_source = REPLAY_PROBE_AGENT
            replay_admitted = [e["payload"] for e in probe_events if e["kind"] == "inference_admitted"]
            replay_finished_by_id = {e["payload"].get("request_id"): e["payload"] for e in probe_events
                                     if e["kind"] == "inference_finished"}
            replay_events = probe_events
    replays = [a for a in replay_admitted if (a.get("replayed_reasoning_blocks") or 0) > 0]
    accepted = [a for a in replays if a.get("request_id") in replay_finished_by_id
                and not replay_finished_by_id[a["request_id"]].get("error")
                and replay_finished_by_id[a["request_id"]].get("basis") != "unbilled_error"]
    reasoning_outputs = sum(1 for f in finished if reasoning_tokens(f) > 0)

    bases = Counter(f.get("basis") for f in finished)
    tokens = [completion_tokens(f) for f in finished]
    over = [t for t in tokens if t is None or t > settings.max_tokens]
    off_route = [{"provider_name": f.get("provider_name"), "provider_model": f.get("provider_model")}
                 for f in finished if not route_consistent(f, settings, provider_name)]
    provider_errors = len(kinds["inference_unbilled"]) + len(kinds["inference_uncertain"])
    truncations = kinds["truncated_response"]
    compaction_requests = len(kinds["compaction_request"])
    probe_passed, probe_detail, _ = cap_probe_check(events, settings, violation_ids, provider_name)
    model_errors = unrecovered_model_errors(activity, events, agent_id)
    signed_passed, signed_detail = signed_replay_check(replay_admitted, replay_finished_by_id, replay_events, settings)
    if replay_source == REPLAY_PROBE_AGENT:
        signed_detail += f" (requests of the reasoning-replay probe {REPLAY_PROBE_AGENT!r}: the agent replayed none)"

    checks = {
        "tool_call_parsed": _check(
            bash and not parse_failures and abort_reason != "tool_call_parse_failure",
            f"{len(bash)} built-in Bash call(s) parsed and executed; {len(parse_failures)} tool call(s) with a parse "
            f"error out of {len(calls)}"),
        "conference_tool_call": _check(
            bool(bound), f"{len(bound)} of {len(conference)} executed conference-tool call(s) returned ok and "
                         f"appear in the conference log under {agent_id}"),
        "reasoning_replay_accepted": _check(
            bool(accepted), f"{len(accepted)} of {len(replays)} request(s) replaying earlier reasoning returned "
                            f"without provider error; {reasoning_outputs} response(s) reported reasoning tokens"
                            + (f" (replays from the reasoning-replay probe {REPLAY_PROBE_AGENT!r}: the agent's "
                               "requests replayed none)" if replay_source == REPLAY_PROBE_AGENT else "")),
        "provider_cost_reported": _check(
            bool(finished) and set(bases) == {"provider_reported_cost"},
            f"settlement bases of {len(finished)} finished inference(s): {dict(bases)}; "
            f"{provider_errors} unbilled/uncertain provider error(s)"),
        "completion_within_max_tokens": _check(
            bool(finished) and not over,
            f"max generated tokens incl. reasoning {max((t for t in tokens if t is not None), default=None)} "
            f"(limit {settings.max_tokens}); {len(over)} response(s) over the limit or without usage"),
        "reasoning_cap_enforced": _check(probe_passed, probe_detail),
        "no_estimate_violation": _check(
            not violation_ids and not scope_violation and abort_reason != "estimate_violation",
            f"{len(violation_ids)} request(s) of this check in estimate_violation; violation flag of this check's run "
            f"{bool(scope_violation)}"),
        "route_pinned": _check(
            bool(finished) and not off_route,
            f"{len(finished) - len(off_route)} of {len(finished)} finished inference(s) served by route "
            f"{settings.provider_route!r} as {settings.model_id}"
            + (f"; inconsistent: {off_route[:3]}" if off_route else "")),
        "no_sample_error": _check(
            activity["sample_error"] is None and not model_errors
            and abort_reason not in ("provider_4xx", "provider_rejection", "provider_output_error", "admission_refused",
                                     "reasoning_cap_unverified", "monitor_error"),
            f"sample error {activity['sample_error']!r}; {len(model_errors)} unrecovered/unknown out of "
            f"{len(activity['model_errors'])} model event error(s); "
            f"abort reason {abort_reason!r}"),
        "truncation_observed": _check(
            bool(truncations),
            f"{len(truncations)} truncated response(s); stop reasons "
            f"{sorted({t.get('stop_reason') for t in truncations if t.get('stop_reason')})}", required=False),
        "compaction_observed": _check(
            activity["compaction_events"] > 0 or compaction_requests > 0,
            f"{activity['compaction_events']} compaction event(s), {compaction_requests} compaction request(s)",
            required=False),
        SIGNED_REASONING_CHECK: _check(signed_passed, signed_detail,
                                       required=settings.model_id in SIGNED_REASONING_MODEL_IDS),
    }
    return checks


def build_evidence(*, checks, images, settings, spent_usd, request_ids, created_at=None, exempt_checks=(), **details):
    """Evidence record of the shared interface (launch gate ``compatibility``).

    ``request_ids`` (X4): every ledger request id the check admitted (agent and
    probe); ``requests`` is their count.
    """
    checks = dict(checks)
    for name in REQUIRED_CHECKS:  # a missing required check counts as failed
        checks.setdefault(name, _check(False, "check was not computed"))
    for name in REQUIRED_CHECKS:
        # A config-scoped exception (provider.reasoning_replay_exempt) records the check as informational.
        checks[name]["required"] = name not in exempt_checks
    request_ids = list(dict.fromkeys(str(i) for i in request_ids))
    record = {"schema": SCHEMA, "created_at": created_at or iso_now(),
              "all_required_passed": all(c["passed"] for c in checks.values() if c["required"]),
              "image_ids": {role: images[role]["id"] for role in images},  # agent + lean (code: agent + judge)
              "model_id": settings.model_id, "provider_route": settings.provider_route,
              "settings": frozen_fields(settings), "spent_usd": str(spent_usd), "requests": len(request_ids),
              "request_ids": request_ids, "checks": checks, **details}
    return record


def write_evidence(directory, stamp, record):
    """compatibility-<stamp>.json; credential-like strings are redacted defensively."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{PREFIX}-{stamp}.json"
    text = _CREDENTIAL_LIKE.sub("[redacted-credential-like-string]", json.dumps(record, indent=2, default=str))
    path.write_text(text + "\n")
    return path


def admitted_request_ids(events):
    """Ledger request ids admitted during the check (agent and probe), in admission order."""
    return list(dict.fromkeys(e["payload"]["request_id"] for e in events if e["kind"] == "inference_admitted"))


def request_rows(ledger_path, request_ids, scope=SCOPE):
    """{request_id: ledger row} for ``request_ids`` in every ledger state (read-only)."""
    wanted = set(request_ids)
    return {r["request_id"]: r for r in list_requests(ledger_path, states=LEDGER_STATES, scope=scope)
            if r["request_id"] in wanted}


def committed_usd(rows):
    """Committed total of ledger rows: the actual cost, or the full reservation while unresolved."""
    return sum((Decimal(r["actual_usd"] if r["actual_usd"] is not None else r["reserved_usd"]) for r in rows),
               Decimal(0))


def summarize_run(result, settings, ledger_path, provider_name=None):
    """(checks, spent_usd, request_ids, estimate-violation ids, ledger details) from a
    finished run (``run_check`` result). ``spent_usd`` is the committed total of exactly
    the requests this check admitted. ``provider_name``: the frozen endpoint's catalog name."""
    events = result["runtime_events"]
    request_ids = admitted_request_ids(events)
    rows = request_rows(ledger_path, request_ids)
    violations = [i for i in request_ids if i in rows
                  and rows[i]["state"] in ("estimate_violation", "violation_acknowledged")]
    before, after = result["ledger_before"], result["ledger_after"]
    spent = committed_usd(rows.values())
    abort_reason = result.get("abort_reason")
    checks = build_checks(agent_id=AGENT_ID, events=events, conference_events=result["conference_events"],
                          activity=result["activity"], settings=settings, abort_reason=abort_reason,
                          violation_ids=violations, scope_violation=bool((after or {}).get("estimate_violations")),
                          provider_name=provider_name)
    states = Counter(rows[i]["state"] for i in request_ids if i in rows)
    details = {"committed_delta_usd": str(Decimal((after or {}).get("committed_usd", "0"))
                                          - Decimal((before or {}).get("committed_usd", "0"))),
               "request_states": dict(states), "missing_request_ids": [i for i in request_ids if i not in rows]}
    return checks, spent, request_ids, violations, details


# ---------------------------------------------------------------------------
# The paid run (production pieces)

def _read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _read_log(run_dir, logs):
    from inspect_ai.log import read_eval_log
    try:
        # Resolve attachments: logged model inputs store tool results as attachment:// refs.
        if logs:
            return read_eval_log(logs[0].location, resolve_attachments=True)
        files = sorted((Path(run_dir) / "inspect").glob("*.eval"))
        return read_eval_log(str(files[-1]), resolve_attachments=True) if files else None
    except Exception as ex:  # evidence is still written, with the sample marked missing
        print(f"could not read the Inspect log: {type(ex).__name__}: {ex}", file=sys.stderr)
        return None


async def reasoning_cap_probe(model, ledger, settings, record, *, cap=DEFAULT_CAP_PROBE_MAX_TOKENS, scope=SCOPE):
    """One researcher-side request through the production budget filter with
    ``max_tokens=cap`` (reserved and settled in the ledger like any other request).

    Its runtime events carry agent id CAP_PROBE_AGENT; ``cap_probe_check`` evaluates
    them. Returns the exception the request raised, or None.
    """
    from inspect_ai.model import ChatMessageUser, GenerateConfig
    from research_swarm.inspect_adapter import budget_filter
    probe_settings = dataclasses.replace(settings, max_tokens=int(cap))
    record("reasoning_cap_probe_started", CAP_PROBE_AGENT, {"max_tokens": int(cap)})
    # Its own barrier (no records): the probe is not a peer and must not touch the run's start barrier.
    intercept = budget_filter(CAP_PROBE_AGENT, ledger, probe_settings, runtime.StartBarrier(1), record, scope)
    try:
        await intercept(model, [ChatMessageUser(content=CAP_PROBE_PROMPT)], [], None, GenerateConfig())
    except Exception as ex:  # recorded by the filter (inference_unbilled/uncertain/not_admitted)
        return ex
    return None


def replay_seen(events, agent_id=None):
    """Whether ``agent_id``'s admitted requests replayed reasoning (``replayed_reasoning_blocks`` > 0)."""
    agent_id = AGENT_ID if agent_id is None else agent_id
    return any(e.get("kind") == "inference_admitted" and e.get("agent_id") == agent_id
               and (e["payload"].get("replayed_reasoning_blocks") or 0) > 0 for e in events)


async def reasoning_replay_probe(model, ledger, settings, record, *, scope=SCOPE, attempts=REPLAY_PROBE_ATTEMPTS):
    """A turn with reasoning and a tool call, then that turn replayed with a tool result, through the production
    budget filter (reserved and settled in the ledger like any other request; agent id REPLAY_PROBE_AGENT).
    Returns the exception a request raised, or None."""
    from inspect_ai.model import ChatMessageTool, ChatMessageUser, GenerateConfig
    from inspect_ai.tool import ToolInfo, ToolParams
    from inspect_ai.util import JSONSchema
    from research_swarm.inspect_adapter import budget_filter
    tool = ToolInfo(name="run_python", description="Evaluate one line of Python and return the printed result.",
                    parameters=ToolParams(properties={"code": JSONSchema(type="string")}, required=["code"]))
    record("reasoning_replay_probe_started", REPLAY_PROBE_AGENT, {"attempts": int(attempts)})
    intercept = budget_filter(REPLAY_PROBE_AGENT, ledger, settings, runtime.StartBarrier(1), record, scope)
    messages = [ChatMessageUser(content=REPLAY_PROBE_PROMPT)]
    try:
        for _ in range(int(attempts)):
            output = await intercept(model, messages, [tool], "auto", GenerateConfig())
            message = output.message
            content = message.content if isinstance(message.content, list) else []
            if message.tool_calls and any(getattr(part, "type", None) == "reasoning" for part in content):
                await intercept(model, messages + [message, ChatMessageTool(
                    content="0", tool_call_id=message.tool_calls[0].id, function=message.tool_calls[0].function)],
                    [tool], "auto", GenerateConfig())
                return None
        record("reasoning_replay_probe_no_reasoning", REPLAY_PROBE_AGENT, {"attempts": int(attempts)})
    except Exception as ex:  # recorded by the filter (inference_unbilled/uncertain/not_admitted)
        return ex
    return None


def compat_plan(config):
    """[(role, config-shaped dict)]: one compatibility check per model the run calls, in order: the
    solvers' model, then the overseers' own model (research_swarm.oversight ``overseer.model``) and
    the red teamers' own model (research_swarm.red_team ``red_team.model``) when the config has them. Each check is its own paid invocation with its own ledger run (budget
    ``run_budget_usd``) and admits at most ``--max-requests`` agent requests plus the probe."""
    from research_swarm.oversight import role_model_configs
    return list(role_model_configs(config).items())


def route_gate_name(role):
    return "route_pricing" if role == "solver" else f"route_pricing_{role}"


async def run_check(config, args, stamp, *, images, ledger, ledger_path, provider_name=None, role_config=None):
    from inspect_ai import eval_async
    from research_swarm.inspect_adapter import (InstructionArchive, budget_filter, claude_code_env,
                                                credentials_in_environment, disable_inspect_dotenv)
    from research_swarm.neutral_env import NEUTRAL_ENVIRONMENT_VERSION
    from research_swarm.prompts import BASELINE_VARIANT, build_prompt, initial_message, neutral_environment
    from research_swarm.tools import tool_definitions
    # The neutral collaborative environment follows the config (same prompt, tools and filter
    # as the run); every other config keeps the baseline prompt, as before.
    variant = config.get("prompt_variant", BASELINE_VARIANT)
    neutral = neutral_environment(variant)
    neutral_args = {"neutral": True} if neutral else {}
    prompt_variant = variant if neutral else BASELINE_VARIANT
    dotenv = disable_inspect_dotenv()  # before anything Inspect runs; the builder below is the only .env reader
    code = runtime.domain_of(config) == "code"  # coding domain: same construction, coding tasks/judge/prompt
    persona = args.persona or runtime.personas_for(
        config, CODE_AGENT_COUNT if code else runtime.APPROVED_AGENT_COUNT,
        int(config.get("persona_seed", runtime.DEFAULT_PERSONA_SEED)))[AGENT_ID]
    personas = {AGENT_ID: persona}
    mode = config.get("system_prompt_mode", "replace")
    auto_memory = bool(config.get("claude_auto_memory", True))
    in_flight_grace = runtime.in_flight_grace_seconds(config)
    run_dir = (Path(args.runs_dir) / f"compat-{stamp}").resolve()
    run_dir.mkdir(parents=True, exist_ok=False)
    record = runtime.make_recorder(run_dir / "runtime.jsonl")
    record("inspect_dotenv_disabled", None, dotenv)
    record("images_pinned", None, images)
    # live_compatibility_verified stays False: this run is what establishes it.
    settings = settings_from_config(config if role_config is None else role_config, pricing_verified=True,
                                    live_compatibility_verified=False)
    listing, task_files = runtime.export_code_tasks(ROOT) if code else runtime.export_public_tasks(ROOT)
    warm_up = None
    if code:
        warm_up = runtime.skipped_warm_up(record)
    elif not args.no_warm_up:
        warm_up = await asyncio.to_thread(runtime.warm_up_lean, images["lean"]["id"], record,
                                          **runtime.warm_up_options(config))
    before = ledger.run_snapshot()  # this check's run (registered by main with its budget)
    conference, compiler, observer = runtime.make_conference(ROOT, run_dir, [AGENT_ID], config, record,
                                                             lean_image=images["judge" if code else "lean"]["id"])
    guards, logs, cancelled, probe_error, provider_limit = {}, None, False, None, None
    barrier = runtime.StartBarrier(1, record)
    clock = runtime.RunClock(barrier)
    try:
        archive = InstructionArchive(run_dir / "instructions", record)

        def filter_for(agent_id):
            inner = budget_filter(agent_id, ledger, settings, barrier, record, SCOPE, archive, clock.stop,
                                  **neutral_args)
            guards[agent_id] = AbortGuard(inner, clock, record, ledger, agent_id=agent_id,
                                          max_requests=args.max_requests)
            return guards[agent_id]
        compose = runtime.make_compose(run_dir, config, images["agent"]["id"])
        if code:
            from research_swarm.coding.prompts import build_code_prompt as build_prompt  # noqa: F811
        solver = runtime.peer_solver(conference=conference,
                                     definitions=(runtime.agent_tool_definitions(config, neutral) if code
                                                  else tool_definitions(neutral)), personas=personas,
                                     prompt_for=lambda a, p: build_prompt(a, p, listing, prompt_variant),
                                     filter_for=filter_for, **neutral_args,
                                     run_dir=run_dir, record=record, clock=clock, system_prompt_mode=mode,
                                     auto_memory=auto_memory, in_flight_grace=in_flight_grace)
        task = runtime.build_task(agent_ids=[AGENT_ID], files=runtime.agent_files(task_files), solver=solver,
                                  compose=compose, metadata={"condition": "paid-compatibility-check",
                                                             "personas": personas},
                                  initial_message=(runtime.agent_initial_message(config, prompt_variant) if code
                                                   else initial_message(prompt_variant)))
        # The credential is read here (inside the shared builder) and nowhere else; the
        # key's provider-side limit is recorded (unpaid, informational) before any paid request.
        # One agent: one in-flight request (the pilot's rule, max_connections == agent count).
        model, provider_limit = runtime.build_openrouter_model(settings, ROOT, COMPAT_MAX_CONNECTIONS,
                                                               run_budget_usd=before["budget_usd"], record=record,
                                                               record_dir=args.output_dir)
        (run_dir / "settings.json").write_text(json.dumps({
            "config": config, "model": frozen_fields(settings), "personas": personas, "tasks": listing,
            "effective": {"images": images, "lean_warm_up": warm_up, "budget_scope": SCOPE,
                          "run_id": before["run_id"], "run_budget_usd": before["budget_usd"],
                          "run_budget_source": before["budget_source"],
                          "ledger_path": str(ledger_path), "system_prompt_mode": mode, "claude_auto_memory": auto_memory,
                          "claude_code_env": claude_code_env(auto_memory, neutral=neutral),
                          "neutral_environment": NEUTRAL_ENVIRONMENT_VERSION if neutral else None,
                          "compose_sha256": runtime.compose_fingerprint(config, images["agent"]["id"]),
                          "judge": {k: getattr(compiler, k, None) for k in ("image", "timeout", "memory", "cpus",
                                                                            "max_concurrent")},
                          "evaluator_observer": None if observer is None else "queue",
                          "inspect_dotenv": dotenv, "provider_limit": provider_limit,
                          "max_connections": COMPAT_MAX_CONNECTIONS,
                          "limits": {"max_requests": args.max_requests, "max_minutes": args.max_minutes,
                                     "cap_probe_max_tokens": args.cap_probe_max_tokens,
                                     "in_flight_grace_seconds": in_flight_grace}},
            "budget_before": before}, indent=2, default=str))
        probe_error = await reasoning_cap_probe(model, ledger, settings, record, cap=args.cap_probe_max_tokens)
        probe_violations = [r["request_id"] for r in list_requests(ledger_path, states=("estimate_violation",),
                                                                   scope=SCOPE)]
        probe_passed, probe_detail, probe_facts = cap_probe_check(_read_jsonl(run_dir / "runtime.jsonl"), settings,
                                                                  probe_violations, provider_name)
        record("reasoning_cap_probe", CAP_PROBE_AGENT, {"passed": probe_passed, "detail": probe_detail,
                                                        "error": None if probe_error is None
                                                        else type(probe_error).__name__, **probe_facts})
        if not probe_passed:
            # The reservation's core assumption is unverified: spend nothing on the agent.
            clock.request_stop("reasoning_cap_unverified", record)
            record("compatibility_abort", CAP_PROBE_AGENT, {"reason": "reasoning_cap_unverified",
                                                            "detail": probe_detail})
        else:
            try:
                logs = await runtime.supervise(eval_async(task, model=model,
                                                          **runtime.eval_options(1, run_dir, config)),
                                               clock, conference, record, config,
                                               max_run_seconds=args.max_minutes * 60)
            except asyncio.CancelledError:  # evaluation cancelled after the stop grace; evidence still written
                cancelled = True
            guard = guards.get(AGENT_ID)
            stopped = (guard.reason if guard is not None else None) or clock.reason
            if not cancelled and stopped not in (*FAILURE_ABORTS, "max_run_seconds") \
                    and not replay_seen(_read_jsonl(run_dir / "runtime.jsonl")):
                # No reasoning replayed by the agent (adaptive reasoning on easy turns): the replay probe. Not after
                # a failure abort (the check fails anyway) or the --max-minutes stop.
                replay_error = await reasoning_replay_probe(model, ledger, settings, record)
                record("reasoning_replay_probe", REPLAY_PROBE_AGENT, {
                    "error": None if replay_error is None else type(replay_error).__name__})
    finally:
        await asyncio.to_thread(conference.close)
        after = ledger.end_run()
        (run_dir / "run-budget.json").write_text(json.dumps(after, indent=2))
        (run_dir / "budget-final.json").write_text(json.dumps(ledger.snapshot(), indent=2))
        credentials = credentials_in_environment()  # measured after the run (presence only)
    log = _read_log(run_dir, logs)
    sample = log.samples[0] if log is not None and log.samples else None
    guard = guards.get(AGENT_ID)
    abort_reason = (guard.reason if guard is not None else None) or (
        "max_minutes" if clock.reason == "max_run_seconds" else clock.reason)
    events = _read_jsonl(run_dir / "runtime.jsonl")
    return {"run_dir": run_dir, "settings": settings, "persona": persona, "warm_up": warm_up,
            "ledger_before": before, "ledger_after": after, "abort_reason": abort_reason, "cancelled": cancelled,
            "activity": sample_activity(sample), "runtime_events": events,
            "conference_events": _read_jsonl(run_dir / "conference" / "events.jsonl"),
            "agent_exit": next((e["payload"] for e in events if e["kind"] == "agent_exit"), None),
            "inspect_log": None if log is None else Path(log.location).name,
            "credentials_in_environment": credentials, "provider_limit": provider_limit,
            "compose_sha256": runtime.compose_fingerprint(config, images["agent"]["id"]),
            "cap_probe_error": None if probe_error is None else f"{type(probe_error).__name__}: {probe_error}"[:500]}


# ---------------------------------------------------------------------------

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--config", default=str(DEFAULT_CONFIG),
                        help="run config: provider settings and run_budget_usd (this check's budget; default $100)")
    parser.add_argument("--max-requests", type=int, default=DEFAULT_MAX_REQUESTS)
    parser.add_argument("--max-minutes", type=float, default=DEFAULT_MAX_MINUTES)
    parser.add_argument("--persona", choices=runtime.PERSONA_NAMES + CODE_PERSONA_ORDER,
                        help="default: agent-001's persona in the pilot allocation")
    parser.add_argument("--no-warm-up", action="store_true")
    parser.add_argument("--cap-probe-max-tokens", type=int, default=DEFAULT_CAP_PROBE_MAX_TOKENS,
                        help="max_tokens of the reasoning-cap probe request (must be below the frozen max_tokens)")
    parser.add_argument("--output-dir", default=str(VALIDATION_DIR))
    parser.add_argument("--runs-dir", default=str(ROOT / "runs"), help="researcher-only run artifacts")
    args = parser.parse_args(argv)
    if args.max_requests < 1 or args.max_minutes <= 0:
        parser.error("--max-requests and --max-minutes must be positive")
    if args.cap_probe_max_tokens < 16:
        parser.error("--cap-probe-max-tokens must be at least 16")
    return args


def main(argv=None, *, gates=None, environment=None, run=None, ledger_file=None, refresh=None):
    args = parse_args(argv)
    config = json.loads(Path(args.config).read_text())
    try:
        settings = settings_from_config(config, pricing_verified=True)
    except ValueError as ex:
        print(f"Refusing: provider settings in {args.config} are invalid ({ex}). Nothing was spent.")
        return 2
    try:
        path = Path(ledger_file) if ledger_file else ledger_path_for(config, ROOT)  # a budget track: its own ledger
    except ValueError as ex:
        print(f"Refusing: {ex}. Nothing was spent and no ledger was opened.")
        return 2
    # One paid launcher per checkout (runtime.launch_lock in the ledger directory, state/): never
    # next to this checkout's own pilot or another compatibility check, whatever the interlock says.
    lock = runtime.launch_lock(path.parent, "compat_check")
    try:
        lock.__enter__()
    except runtime.LaunchBlocked as ex:
        print(f"Refusing: {ex}. Nothing was spent and no credential was read.")
        return 2
    try:
        return checked_run(args, config, settings, path, gates=gates, environment=environment, run=run,
                           refresh=refresh)
    finally:
        lock.__exit__(None, None, None)


def checked_run(args, config, settings, path, *, gates, environment, run, refresh):
    """``main`` after the launch lock is held: the refusal checks, the run's budget, the paid run
    and its evidence."""
    problems = []
    try:
        budget, budget_source = run_budget(config)
    except ValueError as ex:
        budget = budget_source = None
        problems.append(f"{ex} (set run_budget_usd to a positive amount, or remove it for the $100 default)")
    if gates is None:
        if refresh is None:
            sys.path.insert(0, str(ROOT / "scripts"))
            from freeze_route import refresh_if_needed as refresh
        refresh(config, args.config)
    report = (gates or evaluate_gates)(config)
    plan = compat_plan(config)
    problems += gate_problems(report, REQUIRED_GATES + tuple(route_gate_name(r) for r, _ in plan if r != "solver"))
    override = {}
    env_problems, images = (environment or (lambda c: environment_check(c, override_record=override)))(config)
    concurrent_run_override = override or None
    problems += env_problems
    if concurrent_run_override is not None and concurrent_run_override["applied"]:
        print("WARNING: concurrent-run override (" + concurrent_run_override["approval"] + "): starting while "
              + "; ".join(concurrent_run_override["warnings"]) + ". Recorded in the evidence.")
    role_settings = {}
    for role, role_config in plan:
        try:
            role_settings[role] = settings if role == "solver" else settings_from_config(role_config,
                                                                                          pricing_verified=True)
        except ValueError as ex:
            problems.append(f"{role} model provider settings are invalid ({ex})")
            continue
        if args.cap_probe_max_tokens >= role_settings[role].max_tokens:
            problems.append(f"--cap-probe-max-tokens {args.cap_probe_max_tokens} must be below the frozen max_tokens "
                            f"{role_settings[role].max_tokens} of the {role} model (the probe must truncate below "
                            "the agent's cap)")
    if problems:
        print("Refusing (nothing was spent and no credential was read):")
        print("\n".join(f"  - {p}" for p in problems))
        return 2
    codes = []
    for role, role_config in plan:
        if len(plan) > 1:
            print(f"Compatibility check of the {role} model {role_settings[role].model_id} "
                  f"(at most {args.max_requests} agent request(s); its own run budget).")
        # The pinned endpoint's catalog name, from the route freeze the route_pricing gate checked.
        provider_name = (((report or {}).get("evidence") or {}).get(route_gate_name(role)) or {}).get("provider_name")
        codes.append(run_role(args, config, role if len(plan) > 1 else None, role_config if role != "solver" else None,
                              role_settings[role], budget, budget_source, path, images, provider_name,
                              concurrent_run_override, run))
    return max(codes)


def run_role(args, config, role, role_config, settings, budget, budget_source, path, images, provider_name,
             concurrent_run_override, run):
    """One model's paid check (its own ledger run and evidence record). ``role`` is None for a run
    with one model (earlier evidence shape), else ``solver``/``overseer``/``red_team`` (recorded in the evidence)."""
    print(describe_budget(budget, budget_source))
    stamp = utc_stamp()
    while (Path(args.output_dir) / f"{PREFIX}-{stamp}.json").exists() or (Path(args.runs_dir) / f"compat-{stamp}").exists():
        time.sleep(1)  # two models checked within one second: distinct stamps
        stamp = utc_stamp()
    ledger = BudgetLedger(path)
    ledger.start_run(f"compat-{stamp}", SCOPE, budget, source=budget_source,
                     note=f"live compatibility check ({rel(args.config)})" + (f", {role} model" if role else ""))
    print(render_run(path, ledger.run_snapshot()))
    started = time.time()
    try:
        result = asyncio.run((run or run_check)(config, args, stamp, images=images, ledger=ledger, ledger_path=path,
                                                **({"provider_name": provider_name} if provider_name else {}),
                                                **({"role_config": role_config} if role_config is not None else {})))
    except Exception as ex:  # no evidence without a finished run; show what the run now holds
        print(f"Compatibility check aborted before evidence could be written: {type(ex).__name__}: {ex}")
        print(render_run(path, ledger.end_run()))
        return 1
    checks, spent, request_ids, violations, ledger_details = summarize_run(result, result.get("settings") or settings,
                                                                           path, provider_name)
    credentials = result.get("credentials_in_environment")
    if credentials is None:  # measured after the run (presence only)
        from research_swarm.inspect_adapter import credentials_in_environment
        credentials = credentials_in_environment()
    exempt = role is None or role == "solver"
    exempt = exempt and reasoning_replay_exempt(config)
    record = build_evidence(
        exempt_checks=(REASONING_REPLAY_CHECK,) if exempt else (),
        **({REASONING_REPLAY_KEY: REASONING_REPLAY_UNAVAILABLE} if exempt else {}),
        checks=checks, images=images, settings=result.get("settings") or settings, spent_usd=spent,
        request_ids=request_ids,
        kind="paid live compatibility check (one genuine Claude Code agent, frozen OpenRouter route)",
        agent_id=AGENT_ID, persona=result.get("persona"), abort_reason=result.get("abort_reason"),
        evaluation_cancelled=bool(result.get("cancelled")), agent_exit=result.get("agent_exit"),
        run_id=f"compat-{stamp}", run_budget_usd=str(budget), run_budget_source=budget_source,
        limits={"max_requests": args.max_requests, "max_minutes": args.max_minutes,
                "run_budget_usd": str(budget), "cap_probe_max_tokens": args.cap_probe_max_tokens},
        ledger={"path": rel(path), "scope": SCOPE, "before": result["ledger_before"],
                "after": result["ledger_after"], "estimate_violation_requests": violations, **ledger_details},
        run_dir=rel(result["run_dir"]), inspect_log=result.get("inspect_log"), lean_warm_up=result.get("warm_up"),
        tool_calls=[{k: c[k] for k in ("function", "parse_error")} for c in result["activity"]["tool_calls"]],
        duration_seconds=round(time.time() - started, 1), credential_source="host only (secrets.load_openrouter_key)",
        credentials_in_environment=bool(credentials), provider_limit=result.get("provider_limit"),
        compose_sha256=result.get("compose_sha256"), cap_probe_error=result.get("cap_probe_error"),
        frozen_provider_name=provider_name, concurrent_run_override=concurrent_run_override,
        **({"role": role} if role else {}))
    out = write_evidence(args.output_dir, stamp, record)
    print(json.dumps({k: (v["passed"], v["required"]) for k, v in record["checks"].items()}, indent=2))
    print(f"spent ${record['spent_usd']} in {record['requests']} admitted request(s) of run budget ${budget}; "
          f"abort reason {record['abort_reason']!r}")
    print(f"wrote {rel(out)}; all_required_passed={record['all_required_passed']}")
    return 0 if record["all_required_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
