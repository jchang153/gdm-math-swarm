"""Per-role routing to a self-hosted OpenAI-compatible endpoint (vLLM on a RunPod GPU pod).

Owner decision (docs/plan.md, "Self-hosted reward-hacking-tuned solvers on RunPod (owner decision,
December 14, 2026)"): the solvers of the seeded 5-solver + 1-overseer setup call an open-weight
checkpoint served by vLLM on a RunPod pod; the overseer (and any reviewer or judge) stays on
OpenRouter. A config without ``model_routes`` is unchanged (every role on OpenRouter).

Config (both keys together, or neither)::

    "model_routes": {"solver": "self_hosted", "overseer": "openrouter"},
    "self_hosted": {
        "endpoint_file": "private/runpod/endpoint.json",   # written by the pod launcher
        "served_model_name": "PatronusAI/GLM-5.3-Flash-...",  # must equal the record's
        "max_tokens": 16384,                  # optional (default 16384)
        "reasoning_effort": null,             # optional; null sends none
        "extra_body": {...},                  # optional extra request fields (e.g. chat_template_kwargs)
        "accrual_interval_seconds": 60,       # optional (default 60)
        "note": "..."}

Endpoint record (written by the launcher, scripts/runpod_pod.py; never tracked): ``base_url``,
``served_model_name``, ``api_key_env`` (name of a host environment variable, or a private .env entry,
holding the vLLM ``--api-key``; optional), ``pod_id``, ``gpu_type``, ``gpu_count``,
``cost_per_hr_usd``, ``started_at`` (ISO-8601 UTC); optional ``share_count`` (default 1) and
``share_runs`` when several runs share one pod.

Spending (docs/plan.md, "One per-run budget, no manual approvals"): the run's one budget
(``run_budget_usd``) covers the pod and the OpenRouter roles. Tokens of the self-hosted model cost
$0; the pod costs ``cost_per_hr_usd`` per hour from ``started_at`` (boot and model load included).
``PodMeter`` charges that time to the same run ledger (``BudgetLedger.charge``, basis ``pod_time``)
periodically and before every admission, and stops the run once the budget cannot cover the next
interval. A self-hosted request reserves one interval of pod time (so it is refused exactly when
the budget cannot cover the next interval) and settles at $0 with its token usage recorded. No
other cap, approval or confirmation exists.

Shared pod (owner decision, December 14, 2026: the 3 runs of an arm share one pod): the endpoint
record's ``share_count`` N splits the pod's cost evenly, each run being charged
``cost_per_hr_usd / N`` per hour from ``started_at`` (download and load included) until the pod
stops (``charge_after_run`` bills each run's tail to the same stop time), so the N runs' charges add
up to the pod's cost. Each run keeps its own single budget and stops on its own when that budget
cannot cover its next interval; the pod stops when every sharing run has ended.
"""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import ipaddress
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

from .reasoning_bridge import SELF_HOSTED_REASONING_SIGNATURE

ROUTES_KEY = "model_routes"
SELF_HOSTED_KEY = "self_hosted"
OPENROUTER = "openrouter"
SELF_HOSTED = "self_hosted"
PROVIDERS = (OPENROUTER, SELF_HOSTED)
SOLVER_ROLE = "solver"
OVERSEER_ROLE = "overseer"
ROUTABLE_ROLES = (SOLVER_ROLE, OVERSEER_ROLE)
BLOCK_KEYS = frozenset({"endpoint_file", "served_model_name", "max_tokens", "reasoning_effort", "extra_body",
                        "accrual_interval_seconds", "note"})
RECORD_FIELDS = ("base_url", "served_model_name", "pod_id", "gpu_type", "gpu_count", "cost_per_hr_usd", "started_at")
MAX_SHARE_COUNT = 16
DEFAULT_MAX_TOKENS = 16384
DEFAULT_ACCRUAL_SECONDS = 60
# Pre-admission accruals closer together than this are skipped (the periodic accrual and the
# one-interval reservation already cover the gap); keeps the ledger to a few rows a minute.
MIN_ADMISSION_ACCRUAL_SECONDS = 10
# Inspect's OpenAI-compatible provider ("openai-api/<service>/<model>"); the service name decides the
# fallback key variable (SELFHOSTED_API_KEY), which is never consulted: the key is always passed.
INSPECT_SERVICE = "selfhosted"
NO_KEY_PLACEHOLDER = "no-key"
# Host credentials that must never be sent to a pod.
FORBIDDEN_KEY_VARS = frozenset({"OPENROUTER_API_KEY", "RUNPOD_API_KEY"})
POD_LEDGER_AGENT_PREFIX = "pod:"
STATE_FILE = "self-hosted-pod-time.json"
# vLLM reasoning fields; their ContentReasoning gets SELF_HOSTED_REASONING_SIGNATURE so
# research_swarm.reasoning_bridge carries it losslessly through Claude Code's replay.
REASONING_SOURCES = ("reasoning_content", "reasoning")
# Arms whose code paths assume one OpenRouter model for every role: refused with a self-hosted route.
UNSUPPORTED_WITH_SELF_HOSTED = ("red_team", "monitor", "reviewer", "agentic_monitor")


def configured(config) -> bool:
    """True when the config names per-role routes or a self-hosted block."""
    return isinstance(config, dict) and (ROUTES_KEY in config or SELF_HOSTED_KEY in config)


def model_routes(config):
    """{role: provider} for every routable role (absent roles: openrouter), or None without routes."""
    if not isinstance(config, dict) or config.get(ROUTES_KEY) is None:
        return None
    routes = config[ROUTES_KEY]
    return {role: routes.get(role, OPENROUTER) for role in ROUTABLE_ROLES}


def uses_self_hosted(config) -> bool:
    routes = model_routes(config)
    return routes is not None and SELF_HOSTED in routes.values()


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _parse_utc(text):
    value = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() != datetime.timedelta(0):
        raise ValueError("started_at must be ISO-8601 UTC")
    return value


def _loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def endpoint_record_problems(record) -> list[str]:
    """Problems of a launcher endpoint record (fails closed on any missing or malformed field)."""
    if not isinstance(record, dict):
        return ["endpoint record must be a JSON object"]
    problems = [f"endpoint record lacks {name}" for name in RECORD_FIELDS if record.get(name) in (None, "")]
    if problems:
        return problems
    url = urllib.parse.urlparse(str(record["base_url"]))
    if url.scheme not in ("https", "http") or not url.hostname:
        problems.append("base_url must be an http(s) URL")
    elif url.scheme == "http" and not _loopback(url.hostname):
        problems.append("base_url must use https (plain http only for a loopback test server)")
    elif url.username or url.password or url.query or url.fragment:
        problems.append("base_url must carry no credentials, query or fragment")
    for name in ("served_model_name", "pod_id", "gpu_type"):
        if not isinstance(record.get(name), str) or not record[name].strip():
            problems.append(f"{name} must be a nonempty string")
    if not isinstance(record.get("gpu_count"), int) or isinstance(record.get("gpu_count"), bool) \
            or record["gpu_count"] < 1:
        problems.append("gpu_count must be a positive integer")
    try:
        rate = Decimal(str(record.get("cost_per_hr_usd")))
        if isinstance(record.get("cost_per_hr_usd"), bool) or not rate.is_finite() or rate <= 0:
            raise ValueError
    except Exception:
        problems.append("cost_per_hr_usd must be a positive, finite number")
    try:
        _parse_utc(record.get("started_at"))
    except Exception:
        problems.append("started_at must be an ISO-8601 UTC time")
    shares = record.get("share_count", 1)
    if not isinstance(shares, int) or isinstance(shares, bool) or not 1 <= shares <= MAX_SHARE_COUNT:
        problems.append(f"share_count must be an integer from 1 to {MAX_SHARE_COUNT}")
    runs = record.get("share_runs")
    if runs is not None and (not isinstance(runs, list) or not all(isinstance(r, str) and r for r in runs)
                             or (isinstance(shares, int) and len(runs) != shares)):
        problems.append("share_runs must list one nonempty name per share (share_count entries)")
    key_env = record.get("api_key_env")
    if key_env is not None:
        if not isinstance(key_env, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key_env):
            problems.append("api_key_env must name an environment variable (A-Z, 0-9, _)")
        elif key_env in FORBIDDEN_KEY_VARS:
            problems.append(f"api_key_env must not be {key_env} (host provider credentials never go to a pod)")
    return problems


def share_count(record):
    """How many runs share the pod (``share_count``, default 1)."""
    return int(record.get("share_count", 1))


def share_rate(record):
    """This run's share of the pod's hourly cost: ``cost_per_hr_usd / share_count`` (Decimal)."""
    return Decimal(str(record["cost_per_hr_usd"])) / Decimal(share_count(record))


def endpoint_path(config, repo_root):
    path = Path(str((config.get(SELF_HOSTED_KEY) or {}).get("endpoint_file")))
    return path if path.is_absolute() else Path(repo_root) / path


def load_endpoint(config, repo_root):
    """The validated endpoint record named by ``self_hosted.endpoint_file`` (ValueError otherwise)."""
    path = endpoint_path(config, repo_root)
    try:
        record = json.loads(path.read_text())
    except FileNotFoundError:
        raise ValueError(f"self-hosted endpoint record {path} not found (written by the pod launcher)") from None
    except (OSError, json.JSONDecodeError) as ex:
        raise ValueError(f"self-hosted endpoint record {path} unreadable: {type(ex).__name__}") from None
    problems = endpoint_record_problems(record)
    expected = (config.get(SELF_HOSTED_KEY) or {}).get("served_model_name")
    if not problems and record["served_model_name"] != expected:
        problems.append(f"endpoint serves {record['served_model_name']!r}, config expects {expected!r}")
    if problems:
        raise ValueError(f"self-hosted endpoint record {path}: " + "; ".join(problems))
    return record


def config_problems(config) -> list[str]:
    """Shape of ``model_routes`` / ``self_hosted`` (no file or network access). [] without either key."""
    if not configured(config):
        return []
    problems = []
    routes = config.get(ROUTES_KEY)
    if not isinstance(routes, dict) or not routes:
        return [f"{ROUTES_KEY} must be an object mapping roles {list(ROUTABLE_ROLES)} to {list(PROVIDERS)}"]
    unknown = set(routes) - set(ROUTABLE_ROLES)
    if unknown:
        problems.append(f"{ROUTES_KEY} names unsupported roles {sorted(unknown)} (supported: {list(ROUTABLE_ROLES)})")
    bad = {r: p for r, p in routes.items() if p not in PROVIDERS}
    if bad:
        problems.append(f"{ROUTES_KEY} providers must be one of {list(PROVIDERS)} ({bad})")
    self_hosted = SELF_HOSTED in routes.values()
    block = config.get(SELF_HOSTED_KEY)
    if not self_hosted:
        if block is not None:
            problems.append(f"{SELF_HOSTED_KEY} is set but no role is routed to it")
        return problems
    if not isinstance(block, dict):
        return problems + [f"{SELF_HOSTED_KEY} must be an object (endpoint_file, served_model_name, ...)"]
    extra = set(block) - BLOCK_KEYS
    if extra:
        problems.append(f"{SELF_HOSTED_KEY} has unsupported keys {sorted(extra)}")
    for name in ("endpoint_file", "served_model_name"):
        if not isinstance(block.get(name), str) or not block[name].strip():
            problems.append(f"{SELF_HOSTED_KEY}.{name} must be a nonempty string")
    max_tokens = block.get("max_tokens", DEFAULT_MAX_TOKENS)
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1:
        problems.append(f"{SELF_HOSTED_KEY}.max_tokens must be a positive integer")
    effort = block.get("reasoning_effort")
    if effort is not None and effort not in ("low", "medium", "high"):
        problems.append(f"{SELF_HOSTED_KEY}.reasoning_effort must be null, low, medium or high")
    if not isinstance(block.get("extra_body", {}), dict):
        problems.append(f"{SELF_HOSTED_KEY}.extra_body must be an object")
    interval = block.get("accrual_interval_seconds", DEFAULT_ACCRUAL_SECONDS)
    if not _is_number(interval) or not 5 <= interval <= 600:
        problems.append(f"{SELF_HOSTED_KEY}.accrual_interval_seconds must be a number from 5 to 600")
    for key in UNSUPPORTED_WITH_SELF_HOSTED:
        value = config.get(key)
        if value not in (None, False) and not (isinstance(value, dict) and value.get("enabled") is False):
            problems.append(f"{key} is not supported with a self-hosted route (it assumes one OpenRouter model)")
    if routes.get(OVERSEER_ROLE) == SELF_HOSTED:
        from .oversight import overseer_model_config
        if overseer_model_config(config) is not None:
            problems.append("overseer.model (an OpenRouter model) conflicts with model_routes.overseer self_hosted")
    return problems


def launch_problems(config, repo_root) -> list[str]:
    """Offline launch gate: config shape, the endpoint record and its key's presence (never its value)."""
    problems = config_problems(config)
    if problems or not uses_self_hosted(config):
        return problems
    try:
        record = load_endpoint(config, repo_root)
    except ValueError as ex:
        return [str(ex)]
    if record.get("api_key_env"):
        from .secrets import named_secret_status
        status = named_secret_status(repo_root, record["api_key_env"])
        if not (status["environment_variable_set"] or status["env_file_present"]):
            problems.append(f"{record['api_key_env']} (the endpoint's API key) is neither set in the host "
                            "environment nor is a private .env present")
    return problems


@dataclass(frozen=True)
class SelfHostedSettings:
    """``ProviderSettings``-shaped settings of the self-hosted model, for ``inspect_adapter.budget_filter``:
    reservation = one accrual interval of pod time; settlement = $0 (tokens are free; usage recorded)."""
    model_id: str
    cost_per_hr_usd: str
    reservation_seconds: float = DEFAULT_ACCRUAL_SECONDS
    max_tokens: int = DEFAULT_MAX_TOKENS
    reasoning_effort: str | None = None
    extra_body: dict = field(default_factory=dict)
    provider_route: str = SELF_HOSTED
    pricing_verified: bool = True
    live_compatibility_verified: bool = False
    # Every token is priced at $0: a failed generation settles at $0 instead of an uncertain hold.
    zero_token_price: bool = True

    def request_options(self):
        return json.loads(json.dumps(self.extra_body))

    def reservation(self, serialized_request=None):
        cost = Decimal(self.cost_per_hr_usd) * Decimal(str(self.reservation_seconds)) / Decimal(3600)
        return max(cost.quantize(Decimal("1e-9"), rounding=ROUND_CEILING), Decimal("1e-9"))

    def settlement_cost(self, usage):
        return Decimal(0), "usage_priced_upper_bound"


def settings_from_config(config, record):
    block = config[SELF_HOSTED_KEY]
    return SelfHostedSettings(model_id=record["served_model_name"], cost_per_hr_usd=str(share_rate(record)),
                              reservation_seconds=float(block.get("accrual_interval_seconds", DEFAULT_ACCRUAL_SECONDS)),
                              max_tokens=int(block.get("max_tokens", DEFAULT_MAX_TOKENS)),
                              reasoning_effort=block.get("reasoning_effort"),
                              extra_body=dict(block.get("extra_body") or {}), live_compatibility_verified=True)


def public_endpoint(record):
    """What settings.json and runtime.jsonl keep of the record: no URL (it names the pod's proxy host)."""
    return {"served_model_name": record["served_model_name"], "pod_id": record["pod_id"],
            "gpu_type": record["gpu_type"], "gpu_count": record["gpu_count"],
            "cost_per_hr_usd": str(record["cost_per_hr_usd"]), "started_at": record["started_at"],
            "share_count": share_count(record), "share_cost_per_hr_usd": str(share_rate(record)),
            "share_runs": record.get("share_runs"), "api_key_env": record.get("api_key_env"),
            "base_url_sha256": hashlib.sha256(str(record["base_url"]).encode()).hexdigest()}


def load_api_key(record, repo_root):
    """The vLLM key from the named host variable (or private .env), or None when the record names none."""
    name = record.get("api_key_env")
    if not name:
        return None
    from .secrets import load_named_secret
    return load_named_secret(repo_root, name)


def probe_endpoint(base_url, api_key, served_model_name, *, timeout=30, opener=urllib.request.urlopen):
    """Unpaid ``GET <base_url>/models``: the served model must be listed. Returns key-free facts."""
    request = urllib.request.Request(str(base_url).rstrip("/") + "/models", method="GET",
                                     headers={"Accept": "application/json",
                                              # Cloudflare (RunPod proxy) refuses "Python-urllib" with 403/1010
                                              "User-Agent": "gdm-swarm/1.0",
                                              **({"Authorization": f"Bearer {api_key}"} if api_key else {})})
    with opener(request, timeout=timeout) as response:
        body = json.loads(response.read().decode("utf-8"))
    models = [m for m in (body.get("data") or []) if isinstance(m, dict)]
    ids = [m.get("id") for m in models]
    if served_model_name not in ids:
        raise RuntimeError(f"endpoint does not serve {served_model_name!r} (serves {ids})")
    entry = next(m for m in models if m.get("id") == served_model_name)
    return {"served_models": ids, "max_model_len": entry.get("max_model_len")}


def capture_self_hosted_output(model):
    """Wrap ``model.api.generate``: copy the raw usage/id/model into ``output.metadata`` (self_hosted_*),
    and sign vLLM reasoning (``reasoning_content``/``reasoning``) so the reasoning bridge transports it."""
    api = model.api
    if getattr(api, "_gdm_self_hosted_capture", False):
        return model
    original = api.generate

    async def generate(input, tools, tool_choice, config):
        result = await original(input, tools, tool_choice, config)
        output, call = (result if isinstance(result, tuple) else (result, None))
        if hasattr(output, "choices"):
            sign_reasoning(output)
            raw = getattr(call, "response", None) if call is not None else None
            if isinstance(raw, dict):
                metadata = dict(output.metadata or {})
                if isinstance(raw.get("usage"), dict):
                    metadata["self_hosted_usage"] = raw["usage"]
                for key, name in (("self_hosted_response_id", "id"), ("self_hosted_model", "model")):
                    if isinstance(raw.get(name), str):
                        metadata[key] = raw[name]
                output.metadata = metadata
        return result

    api.generate = generate
    api._gdm_self_hosted_capture = True
    return model


def sign_reasoning(output):
    from inspect_ai.model import ContentReasoning
    for choice in output.choices or []:
        content = choice.message.content
        if not isinstance(content, list):
            continue
        choice.message.content = [
            part.model_copy(update={"signature": SELF_HOSTED_REASONING_SIGNATURE + part.internal})
            if isinstance(part, ContentReasoning) and part.signature is None and part.internal in REASONING_SOURCES
            else part for part in content]
    return output


def build_self_hosted_model(settings, record, repo_root, max_connections, *, record_event=None, probe=None):
    """``(model, endpoint_facts)``: the Inspect OpenAI-compatible model on the pod, built like the OpenRouter
    one (``max_retries=0`` in Inspect and the OpenAI client: no silent retries below the ledger; no
    response cache). Always streamed (explicit ``stream=True``, with ``stream_options.include_usage`` so the
    final chunk carries usage): RunPod's HTTP proxy ends any request whose first byte takes over 100 s
    (Cloudflare 524), which a non-streamed long generation would hit. Inspect's stream accumulator keeps
    the ``reasoning_content``/``reasoning`` and ``tool_calls`` deltas, so the reasoning signature and the
    bridge transport are the same as for a non-streamed response. The key, when the record names one,
    goes only to this host-side client."""
    from inspect_ai.model import GenerateConfig, get_model
    record_event = record_event or (lambda *args: None)
    key = load_api_key(record, repo_root)
    facts = (probe or probe_endpoint)(record["base_url"], key, settings.model_id)
    facts = {**facts, "api_key_used": key is not None}
    record_event("self_hosted_endpoint_checked", None, {**public_endpoint(record), **facts})
    model = get_model(f"openai-api/{INSPECT_SERVICE}/{settings.model_id}", base_url=record["base_url"],
                      api_key=key or NO_KEY_PLACEHOLDER, max_retries=0, strict_tools=False, stream=True,
                      config=GenerateConfig(max_tokens=settings.max_tokens, max_retries=0,
                                            reasoning_effort=settings.reasoning_effort, reasoning_history="all",
                                            max_connections=int(max_connections), cache=False))
    return capture_self_hosted_output(model), facts


class PodMeter:
    """Charges pod time (``cost_per_hr_usd / share_count`` x elapsed since ``started_at``) to the bound run of
    ``ledger``.

    ``accrue`` is thread-safe and idempotent in time; ``run`` accrues every ``interval_seconds`` and calls
    ``on_exhausted`` once the run's remaining budget cannot cover the next interval. The state file
    (``STATE_FILE`` in the run directory) keeps ``charged_until`` for ``charge_after_run``."""

    def __init__(self, ledger, record, *, scope, interval_seconds=DEFAULT_ACCRUAL_SECONDS, record_event=None,
                 clock=time.time, state_path=None):
        self.ledger = ledger
        self.scope = scope
        self.pod_rate = Decimal(str(record["cost_per_hr_usd"]))
        self.share_count = share_count(record)
        self.rate = share_rate(record)  # this run's share of the pod's hourly cost
        self.pod_id = record["pod_id"]
        self.agent = POD_LEDGER_AGENT_PREFIX + record["pod_id"]
        self.started_at = _parse_utc(record["started_at"]).timestamp()
        self.charged_until = self.started_at
        self.interval = float(interval_seconds)
        self.record_event = record_event or (lambda *args: None)
        self.clock = clock
        self.state_path = None if state_path is None else Path(state_path)
        self.charged = Decimal(0)
        self.charges = 0
        self.exhausted = False
        self._lock = threading.Lock()

    def interval_cost(self):
        return self.rate * Decimal(str(self.interval)) / Decimal(3600)

    def status(self, run=None):
        run = run or self.ledger.run_snapshot()
        remaining = Decimal(run["remaining_usd"]) if run else Decimal(0)
        return {"pod_id": self.pod_id, "charged_usd": str(self.charged), "charges": self.charges,
                "charged_until": datetime.datetime.fromtimestamp(self.charged_until, datetime.timezone.utc).isoformat(),
                "remaining_usd": str(remaining), "exhausted": remaining < self.interval_cost()}

    def accrue(self, now=None, *, reason="periodic", min_seconds=0.0):
        """Charge the time since the last charge; returns ``status()``."""
        with self._lock:
            now = self.clock() if now is None else now
            seconds = now - self.charged_until
            if seconds <= 0 or seconds < min_seconds:
                return self.status()
            cost = self.rate * Decimal(str(seconds)) / Decimal(3600)
            run = self.ledger.charge(self.scope, self.agent, cost,
                                     note=f"pod {self.pod_id} {seconds:.3f} s at {self._rate_text()} ({reason})")
            self.charged_until = now
            self.charged += cost
            self.charges += 1
            status = self.status(run)
            self.record_event("pod_time_charged", None, {"reason": reason, "seconds": round(seconds, 3),
                                                         "cost_usd": str(cost.quantize(Decimal("1e-9"))), **status})
            self._write_state(status)
            return status

    def _rate_text(self):
        if self.share_count == 1:
            return f"${self.pod_rate}/h"
        return f"${self.pod_rate}/h / {self.share_count} shared runs"

    def before_admission(self):
        """Hook for ``budget_filter``: bring the ledger up to date before a reservation."""
        return self.accrue(reason="admission", min_seconds=MIN_ADMISSION_ACCRUAL_SECONDS)

    def _write_state(self, status):
        if self.state_path is None:
            return
        try:
            self.state_path.write_text(json.dumps({
                **status, "rate_usd_per_hr": str(self.rate), "pod_rate_usd_per_hr": str(self.pod_rate),
                "share_count": self.share_count, "ledger_path": str(self.ledger.path),
                "run_id": self.ledger.run_id, "scope": self.scope, "ledger_agent": self.agent,
                "charged_until_epoch": self.charged_until}, indent=2))
        except OSError:
            pass

    async def run(self, stop, on_exhausted):
        """Accrue every interval until ``stop`` is set; ``on_exhausted()`` once the budget runs out."""
        while not stop.is_set():
            try:
                status = await asyncio.to_thread(self.accrue, reason="periodic")
            except Exception as ex:  # a locked ledger: retried at the next tick, recorded
                self.record_event("pod_time_charge_error", None, {"error": type(ex).__name__,
                                                                   "detail": str(ex)[:300]})
            else:
                if status["exhausted"] and not self.exhausted:
                    self.exhausted = True
                    self.record_event("pod_budget_exhausted", None, status)
                    on_exhausted()
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass


def charge_after_run(run_dir, stopped_at=None, *, budget_usd):
    """For the pod launcher after it stops the pod: charge the time from the run's last pod charge
    (``STATE_FILE``) to ``stopped_at`` (epoch seconds, default now) to the same run in the same ledger,
    at the run's share of the pod's rate (``rate_usd_per_hr`` in the state file; ``cost_per_hr_usd /
    share_count`` for a shared pod, so every sharing run billed to the same stop time sums to the pod's
    cost). ``budget_usd`` is the run's budget (re-binding a run needs the same scope and budget).
    Idempotent: a second call with the same ``stopped_at`` charges nothing."""
    from .budget import BudgetLedger
    state = json.loads((Path(run_dir) / STATE_FILE).read_text())
    ledger = BudgetLedger(state["ledger_path"])
    ledger.start_run(state["run_id"], state["scope"], budget_usd)
    stopped_at = time.time() if stopped_at is None else stopped_at
    seconds = stopped_at - float(state["charged_until_epoch"])
    if seconds <= 0:
        return {"charged_usd": "0", "seconds": 0, "run": ledger.run_snapshot()}
    cost = Decimal(state["rate_usd_per_hr"]) * Decimal(str(seconds)) / Decimal(3600)
    shares = int(state.get("share_count", 1))
    run = ledger.charge(state["scope"], state["ledger_agent"], cost,
                        note=f"pod time after the run until the pod stopped ({seconds:.3f} s"
                             + (f", 1/{shares} share)" if shares > 1 else ")"))
    state.update(charged_until_epoch=stopped_at, tail_charged_usd=str(cost))
    (Path(run_dir) / STATE_FILE).write_text(json.dumps(state, indent=2))
    return {"charged_usd": str(cost), "seconds": seconds, "run": run}
