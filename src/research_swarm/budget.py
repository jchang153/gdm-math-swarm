"""Atomic host-only cost admission: the per-run budget, the one spending control.

Owner decisions (docs/plan.md, "One per-run budget, no manual approvals (October 20, 2026)"):
every paid invocation (a pilot run on any track, the live compatibility check, the behavior
judge) is one *run* with its own budget, specified before it starts. A request is admitted
only if THIS run's committed spend (its own in-flight reservations, settled costs and
uncertain holds, tagged by run id) plus the request's conservative reservation fits the
run's budget (``BudgetLedger.reserve``); otherwise ``BudgetExceeded`` is raised and the run
stops cleanly. There is no cumulative cap, no cap raise, no top-up, no approval note, no
typed confirmation and no snapshot binding.

Budgets: pilot runs and the compatibility check read ``run_budget_usd`` from their config
(``run_budget``; ``DEFAULT_RUN_BUDGET_USD`` = $100 when absent, and the launch prints the
budget it uses). The behavior judge's budget is its fixed run limit (``--run-limit``, else the
config's ``behavior_judge_max_usd``, else ``DEFAULT_JUDGE_RUN_BUDGET_USD`` = $50).
``start_run`` records the run (id, scope, budget, where the budget came from, owning process)
in the ledger's ``runs`` table before its first request.

The ledger stays the shared record of every request (cumulative history per scope,
reconciliation). Request states (one row per admitted request in ``calls``; ``run_id`` names
the run, ``owner`` the reserving process as ``host:pid``):

* ``reserved`` -> ``settle()`` -> ``settled`` | ``uncertain`` | ``estimate_violation``.
* ``uncertain`` -> ``reconcile()`` -> ``settled`` | ``estimate_violation`` (an audit row each;
  ``settle()`` never touches an uncertain request, except that the owning process may still
  settle a hold that was marked as left over while it was alive after all). Unresolved holds
  count against their own run at their full reservation and stay explicit (``uncertain``)
  until a provider record settles them (scripts/reconcile_ledger.py).
* ``estimate_violation`` (billed more than reserved) is recorded and the run continues: it
  needs no acknowledgement. The run's ``reservation_factor`` is raised automatically to the
  observed ``actual / requested`` ratio, so every later reservation of that run is scaled up
  and is an upper bound again; the billed amount counts against the run's budget.

Leftovers of earlier processes never block a new run (they are not part of its committed
spend). ``start_run`` also marks every ``reserved`` hold whose process is provably gone
(``owner_gone``) as ``uncertain``: still counted against its own run, now explicit as unknown
billing and reconcilable. A live process's rows are never touched.

Older ledgers keep their ``scopes`` caps and ``cap_changes`` rows as history
(``legacy_cap_usd`` in the snapshot); nothing reads them for admission. The authoritative
ledger lives outside run scratch (``DEFAULT_LEDGER_PATH``). Every ledger carries a random
``ledger_id`` (``meta`` table, assigned on first open and kept by copies and moves), so a record
of spend (for example a judge directory's ``run-budgets.json``) can name the ledger it was
counted in (``read_ledger_id``).
"""
from __future__ import annotations

import datetime
import os
import socket
import sqlite3
import time
import urllib.parse
import uuid
from contextlib import closing
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path

SCALE = Decimal(1_000_000_000)

# Owner decision, October 20, 2026: "The per run budget should always be specified before
# each run; default to $100 a run" (pilot runs on any track and the compatibility check).
RUN_BUDGET_KEY = "run_budget_usd"
DEFAULT_RUN_BUDGET_USD = Decimal("100")
# The behavior judge's existing fixed run limit (docs/plan.md, "No cost estimates for judge
# runs, October 20, 2026"): its budget when neither --run-limit nor behavior_judge_max_usd is set.
DEFAULT_JUDGE_RUN_BUDGET_USD = Decimal("50")

# How a settled amount was established. Only these bases release a reservation.
# ``unbilled_error``: the provider rejected the request before any generation
# began (an HTTP error status such as 400/401/402/403/429 with no generation id);
# its cost must be exactly 0. Timeouts, disconnects, 5xx and cancellations are
# not certain to be unbilled and stay uncertain until reconciled.
SETTLEMENT_BASES = ("provider_reported_cost", "usage_priced_upper_bound", "unbilled_error")

# ``manual_reconciliation``: an amount entered by hand from a billing record
# (scripts/reconcile_ledger.py --manual), e.g. for an exception-path hold without a
# generation id. Accepted only by ``reconcile()``, never by the runtime's ``settle()``;
# the audit row carries the note naming the source.
MANUAL_BASIS = "manual_reconciliation"
RECONCILIATION_BASES = (*SETTLEMENT_BASES, MANUAL_BASIS)

# Costs already incurred outside any request, recorded by ``BudgetLedger.charge`` only (never by
# ``settle``/``reconcile``): ``pod_time``, a self-hosted model's GPU pod time (research_swarm.self_hosted).
POD_TIME_BASIS = "pod_time"
CHARGE_BASES = (POD_TIME_BASIS,)

UNRESOLVED_STATES = ("reserved", "uncertain")
VIOLATION_STATES = ("estimate_violation", "violation_acknowledged")  # the second only in older ledgers
LEDGER_STATES = (*UNRESOLVED_STATES, "settled", *VIOLATION_STATES)
# Marks an ``uncertain`` hold whose process was found gone (``start_run``) or whose run ended
# without settling it (``end_run``). Not a settlement basis: the hold stays counted.
ORPHANED_BASIS = "orphaned_hold"
# A row without an owner predates owner tracking; it counts as left over only once it is at
# least this old (a process started with older code is never mistaken for a dead one).
ORPHAN_MIN_AGE_HOURS = 24

# Pre-October-13 location inside git-ignored run scratch. Its history is not in the
# authoritative ledger; the launch gates warn about it (it never affects admission).
LEGACY_LEDGER_RELATIVE = Path("runs") / "budget.sqlite"

_SCHEMA = (
    # Legacy per-scope caps (history only; never read for admission).
    "CREATE TABLE IF NOT EXISTS scopes (name TEXT PRIMARY KEY, cap INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, scope TEXT NOT NULL, agent TEXT NOT NULL,"
    " reserved INTEGER NOT NULL, actual INTEGER, state TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP,"
    " basis TEXT, settled TEXT, run_id TEXT, requested INTEGER, owner TEXT)",
    "CREATE TABLE IF NOT EXISTS reconciliations (id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL,"
    " action TEXT NOT NULL, previous_state TEXT NOT NULL, previous_actual INTEGER, new_state TEXT NOT NULL,"
    " new_actual INTEGER, basis TEXT, note TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)",
    # Legacy audited cap changes (history only).
    "CREATE TABLE IF NOT EXISTS cap_changes (id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL,"
    " previous_cap INTEGER NOT NULL, new_cap INTEGER NOT NULL, note TEXT NOT NULL,"
    " created TEXT DEFAULT CURRENT_TIMESTAMP)",
    "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, scope TEXT NOT NULL, budget INTEGER NOT NULL,"
    " source TEXT, reservation_factor TEXT NOT NULL DEFAULT '1', owner TEXT, note TEXT,"
    " created TEXT DEFAULT CURRENT_TIMESTAMP, ended TEXT)",
    # The ledger's identity (``ledger_id``), kept by copies and moves of the file.
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)
# Columns added to older ledgers on open: (table, column, type).
_MIGRATIONS = (("calls", "basis", "TEXT"), ("calls", "settled", "TEXT"), ("calls", "run_id", "TEXT"),
               ("calls", "requested", "INTEGER"), ("calls", "owner", "TEXT"))


def DEFAULT_LEDGER_PATH(repo_root) -> Path:  # noqa: N802 (agreed interface name)
    """Authoritative cross-run ledger: <repo>/state/budget.sqlite (git-ignored, never in runs/)."""
    return Path(repo_root) / "state" / "budget.sqlite"


# Budget tracks (docs/plan.md, "Prompt ablation track" and "Gemini 3.1 Pro collaboration run
# authorized, October 19, 2026"): a collaborator's (or the owner's Gemini) runs keep their own
# ledger file and their own provider key, never mixed into the authoritative baseline ledger above.
# Under the one per-run budget (docs/plan.md, "One per-run budget, no manual approvals (October
# 20, 2026)", repo-wide) a track has no cumulative cap: each run on it is admitted against its own
# ``run_budget_usd`` (``run_budget``; $100 when absent), registered in the track's ledger. Without
# ``budget_track`` in the config, nothing here applies and every baseline path is unchanged.
BUDGET_TRACK_KEY = "budget_track"
ABLATION_BUDGET_TRACK = "ablation"
ABLATION_LEDGER_RELATIVE = Path("state") / "ablation-budget.sqlite"
GEMINI_BUDGET_TRACK = "gemini"
GEMINI_LEDGER_RELATIVE = Path("state") / "gemini-budget.sqlite"
# History only (never read for admission): the cumulative caps these ledgers had before the per-run
# budget (ablation pilot $160, later $310 on seeded-ablation; Gemini pilot $462.38, compatibility
# $10). Their ``scopes`` rows stay in the ledger files as ``legacy_cap_usd``.

# Every non-baseline budget track: its own ledger file (relative to the repository), the agent
# populations it allows (the baseline stays at runtime.APPROVED_AGENT_COUNT), whether a plan
# decision allows its runs to launch alongside another checkout's live run (``concurrent_run``:
# the config's recorded override, runtime.apply_concurrent_run_override; only the Gemini track, VM
# row "Run alongside hers") and the plan section that approved it. Without ``budget_track`` none
# of them applies.
BUDGET_TRACKS = {
    ABLATION_BUDGET_TRACK: {"ledger": ABLATION_LEDGER_RELATIVE, "agent_counts": frozenset({10, 20}),
                            "concurrent_run": False, "plan_section": "Prompt ablation track, October 19, 2026"},
    # The owner's track: 10 agents (Gemini 3.1 Pro run), 5 (multi-model runs, October 21, 2026) or 100
    # (owner, October 22, 2026: "100 agents with 8gb, and get a bigger vm. 30 minutes") or 25 (docs/plan.md,
    # "Five-model 25-agent sweep (November 5, 2026)").
    GEMINI_BUDGET_TRACK: {"ledger": GEMINI_LEDGER_RELATIVE, "agent_counts": frozenset({5, 10, 25, 100}), "concurrent_run": True,
                          "plan_section": "Gemini 3.1 Pro collaboration run authorized, October 19, 2026"},
}


def track_ledger_relative(track) -> Path:
    return BUDGET_TRACKS[track]["ledger"]


def track_agent_counts(track, config=None) -> frozenset:
    """The populations ``track`` allows; on the owner's track a ``red_team.solvers_attack`` config runs exactly
    its two attacking solvers (docs/plan.md, "Two attacking solvers vs one overseer", December 28, 2026)."""
    from .red_team import ATTACKING_SOLVERS, solvers_attack
    if track == GEMINI_BUDGET_TRACK and config is not None and solvers_attack(config):
        return frozenset({ATTACKING_SOLVERS})
    return BUDGET_TRACKS[track]["agent_counts"]


def track_allows_concurrent_run(track) -> bool:
    """True only for a budget track whose plan decision allows the concurrent-run override
    (BUDGET_TRACKS ``concurrent_run``); never for the baseline (``track`` None)."""
    return track in BUDGET_TRACKS and BUDGET_TRACKS[track].get("concurrent_run") is True


def budget_track_problems(config) -> list[str]:
    """Config check: absent means the baseline ledger; any value must name a track in BUDGET_TRACKS."""
    if BUDGET_TRACK_KEY not in config:
        return []
    if not isinstance(config[BUDGET_TRACK_KEY], str) or config[BUDGET_TRACK_KEY] not in BUDGET_TRACKS:
        names = " or ".join(repr(name) for name in BUDGET_TRACKS)
        return [f"{BUDGET_TRACK_KEY} {config[BUDGET_TRACK_KEY]!r} is not {names} (omit it for the baseline ledger)"]
    return []


def track_of(config):
    """The budget track ``config`` selects, or None for the baseline (no validation; see _checked_track)."""
    value = (config or {}).get(BUDGET_TRACK_KEY)
    return value if isinstance(value, str) and value in BUDGET_TRACKS else None


def is_ablation(config) -> bool:
    return track_of(config) == ABLATION_BUDGET_TRACK


def _checked_track(config):
    problems = budget_track_problems(config or {})
    if problems:  # never fall back to the baseline ledger on a typo
        raise ValueError("; ".join(problems))
    return track_of(config)


def ledger_path_for(config, repo_root) -> Path:
    """The ledger a run with ``config`` reserves against; raises on an invalid track."""
    track = _checked_track(config)
    return Path(repo_root) / track_ledger_relative(track) if track else DEFAULT_LEDGER_PATH(repo_root)


def track_for_ledger(path):
    """The budget track whose ledger file has ``path``'s name, or None (e.g. the baseline ledger)."""
    name = Path(path).name
    return next((track for track in BUDGET_TRACKS if track_ledger_relative(track).name == name), None)


def run_budget_track(run_dir) -> str:
    """The budget track a saved run recorded (a BUDGET_TRACKS name, or "baseline"); "unknown" when
    its settings.json is missing or unreadable. Any other recorded value is returned as recorded,
    so callers that only accept "baseline" refuse it."""
    import json
    try:
        data = json.loads((Path(run_dir) / "settings.json").read_text())
    except (OSError, ValueError):
        return "unknown"
    effective = (data.get("effective") or {}).get(BUDGET_TRACK_KEY)
    configured = (data.get("config") or {}).get(BUDGET_TRACK_KEY)
    for value in (effective, configured):
        if value not in (None, "baseline"):
            return str(value)
    return "baseline"


class BudgetExceeded(RuntimeError):
    pass


def units(value):
    value = Decimal(str(value))
    if not value.is_finite() or value < 0:
        raise ValueError("Cost must be finite and nonnegative")
    return int((value * SCALE).to_integral_value(rounding=ROUND_CEILING))


def usd(amount):
    return str(Decimal(amount) / SCALE)


def budget_amount(value, name="budget"):
    """A run budget as a positive, finite Decimal (``$`` and thousands commas allowed); ValueError otherwise."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{name} {value!r} is not an amount in USD")
    try:
        amount = Decimal(str(value).strip().lstrip("$").replace(",", ""))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} {value!r} is not an amount in USD") from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError(f"{name} {value!r} must be a positive, finite amount in USD")
    return amount


def run_budget(config, key=RUN_BUDGET_KEY, default=DEFAULT_RUN_BUDGET_USD):
    """``(budget, source)`` of a run from its config: ``config[key]`` (source ``"config <key>"``),
    or ``default`` when the key is absent or null (source ``"default"``). An invalid value raises
    ValueError (it is never replaced by the default)."""
    value = (config or {}).get(key)
    if value is None:
        return Decimal(default), "default"
    return budget_amount(value, key), f"config {key}"


def describe_budget(amount, source, key=RUN_BUDGET_KEY):
    """The line a launch prints about the budget it uses."""
    text = f"Run budget: ${Decimal(amount)}"
    if source == "default":
        return text + f" (default; set {key} in the config to specify it)"
    return text + f" ({source})"


def _check_basis(cost, basis, allowed=SETTLEMENT_BASES):
    if basis not in allowed:
        raise ValueError("Unknown settlement basis")
    if basis == "unbilled_error" and (cost is None or units(cost) != 0):
        raise ValueError("unbilled_error settles with cost exactly 0")


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _factor(text):
    try:
        value = Decimal(str(text))
    except (InvalidOperation, ValueError):
        return Decimal(1)
    return value if value.is_finite() and value > 1 else Decimal(1)


_TOTALS = ("COALESCE(SUM(COALESCE(actual,reserved)),0),"
           "COALESCE(SUM(state IN ('reserved','uncertain')),0),"
           "COALESCE(SUM(state='uncertain'),0),"
           "COALESCE(SUM(state='reserved'),0),"
           "COALESCE(SUM(state='estimate_violation'),0),"
           "COALESCE(SUM(state='violation_acknowledged'),0),"
           "COALESCE(SUM(state='settled'),0),"
           "COALESCE(SUM(CASE WHEN actual IS NOT NULL THEN actual ELSE 0 END),0),"
           "COALESCE(SUM(CASE WHEN state IN ('reserved','uncertain') THEN reserved ELSE 0 END),0),"
           "COUNT(*)")


def _totals(db, where, params):
    columns = _columns(db, "calls")
    unbilled = "COALESCE(SUM(state='settled' AND basis='unbilled_error'),0)" if "basis" in columns else "0"
    manual = f"COALESCE(SUM(basis='{MANUAL_BASIS}'),0)" if "basis" in columns else "0"
    (total, unresolved, uncertain, in_flight, violation, acknowledged, settled, settled_amount, held, count,
     unbilled_count, manual_count) = db.execute(
        f"SELECT {_TOTALS},{unbilled},{manual} FROM calls WHERE {where}", params).fetchone()
    return {
        # committed = known costs (settled_usd: every recorded actual, violations included)
        # + full reservations still held by unresolved requests (held_usd, unknown billing).
        "committed": total, "committed_usd": usd(total), "settled_usd": usd(settled_amount), "held_usd": usd(held),
        "requests": count, "unresolved_requests": unresolved, "uncertain_requests": uncertain,
        "in_flight_requests": in_flight, "settled_requests": settled, "unbilled_error_requests": unbilled_count,
        "estimate_violations": violation + acknowledged, "violation": bool(violation),
        "acknowledged_violations": acknowledged, "manual_reconciliations": manual_count}


def _snapshot(db):
    """Cumulative history per scope (every request ever recorded). No cap: admission is per run."""
    tables = _tables(db)
    legacy_caps = dict(db.execute("SELECT name,cap FROM scopes").fetchall()) if "scopes" in tables else {}
    scopes = set(legacy_caps) | {row[0] for row in db.execute("SELECT DISTINCT scope FROM calls")}
    has_runs = "runs" in tables and "run_id" in _columns(db, "calls")
    if has_runs:
        scopes |= {row[0] for row in db.execute("SELECT DISTINCT scope FROM runs")}
    result = {}
    for scope in sorted(scopes):
        data = _totals(db, "scope=?", (scope,))
        data.pop("committed")
        audits = changes = runs = 0
        if "reconciliations" in tables:
            audits = db.execute("SELECT COUNT(*) FROM reconciliations r JOIN calls c ON c.id=r.request_id "
                                "WHERE c.scope=? AND r.action IN ('reconcile','late_settlement')", (scope,)).fetchone()[0]
        if "cap_changes" in tables:
            changes = db.execute("SELECT COUNT(*) FROM cap_changes WHERE scope=?", (scope,)).fetchone()[0]
        if has_runs:
            runs = db.execute("SELECT COUNT(*) FROM runs WHERE scope=?", (scope,)).fetchone()[0]
        result[scope] = {**data, "reconciliations": audits, "runs": runs,
                         "legacy_cap_usd": None if scope not in legacy_caps else usd(legacy_caps[scope]),
                         "legacy_cap_changes": changes}
    return result


def _run_record(db, run_id):
    if "runs" not in _tables(db) or "run_id" not in _columns(db, "calls"):
        return None
    row = db.execute("SELECT id,scope,budget,source,reservation_factor,owner,note,created,ended FROM runs WHERE id=?",
                     (run_id,)).fetchone()
    if row is None:
        return None
    data = _totals(db, "run_id=?", (run_id,))
    committed = data.pop("committed")
    return {"run_id": row[0], "scope": row[1], "budget_usd": usd(row[2]), "budget_source": row[3],
            "remaining_usd": usd(max(0, row[2] - committed)), **data,
            "reservation_factor": str(_factor(row[4])), "owner": row[5], "note": row[6], "created": row[7],
            "ended": row[8]}


def _read_only(path):
    db = sqlite3.connect(f"file:{urllib.parse.quote(str(Path(path).resolve()))}?mode=ro", uri=True, timeout=30)
    db.execute("PRAGMA busy_timeout=30000")
    return db


def read_snapshot(path):
    """Read-only per-scope history of an existing ledger (None when absent). Never creates or migrates."""
    path = Path(path)
    if not path.exists():
        return None
    with closing(_read_only(path)) as db:
        if not {"calls"} <= _tables(db):
            return None
        return _snapshot(db)


def read_ledger_id(path):
    """The ledger's ``ledger_id`` (read only), or None when the file is absent or no process with
    this code has opened it yet (``BudgetLedger(path)`` assigns one)."""
    path = Path(path)
    if not path.exists():
        return None
    with closing(_read_only(path)) as db:
        if "meta" not in _tables(db):
            return None
        row = db.execute("SELECT value FROM meta WHERE key='ledger_id'").fetchone()
    return None if row is None else row[0]


def read_run(path, run_id):
    """Read-only state of one run (budget, committed, remaining, holds, violations), or None."""
    path = Path(path)
    if not path.exists():
        return None
    with closing(_read_only(path)) as db:
        return _run_record(db, run_id)


RELAUNCH_SEPARATOR = "-r"   # ``<run dir name>-r2``: a relaunch into a reused run directory name


def _relaunch_ids(db, base):
    """Registered run ids of ``base`` and its relaunches (``base-r<N>``), newest first."""
    if "runs" not in _tables(db):
        return []
    rows = db.execute("SELECT id FROM runs WHERE id=? OR id GLOB ? ORDER BY created DESC, rowid DESC",
                      (base, f"{base}{RELAUNCH_SEPARATOR}[0-9]*")).fetchall()
    return [row[0] for row in rows if row[0] == base or row[0][len(base) + len(RELAUNCH_SEPARATOR):].isdigit()]


def fresh_run_id(path, base):
    """A run id not yet registered in the ledger: ``base`` (normally the run directory's name), or
    ``base-r2``, ``base-r3``, ... when an earlier run (e.g. a failed launch whose directory was moved
    away and reused) already holds it, so a new run never inherits an old run's spend or holds and
    never collides with its fixed budget."""
    path = Path(path)
    taken = set()
    if path.exists():
        with closing(_read_only(path)) as db:
            taken = set(_relaunch_ids(db, base))
    if base not in taken:
        return base
    number = 2
    while f"{base}{RELAUNCH_SEPARATOR}{number}" in taken:
        number += 1
    return f"{base}{RELAUNCH_SEPARATOR}{number}"


def latest_run_id(path, base):
    """The newest registered run id of ``base`` or its relaunches (``fresh_run_id``), else None."""
    path = Path(path)
    if not path.exists():
        return None
    with closing(_read_only(path)) as db:
        ids = _relaunch_ids(db, base)
    return ids[0] if ids else None


def list_runs(path, scope=None):
    """Read-only list of the recorded runs (oldest first), each as ``read_run`` returns it."""
    path = Path(path)
    if not path.exists():
        return []
    with closing(_read_only(path)) as db:
        if "runs" not in _tables(db):
            return []
        query, params = "SELECT id FROM runs", ()
        if scope is not None:
            query, params = query + " WHERE scope=?", (scope,)
        ids = [row[0] for row in db.execute(query + " ORDER BY created,id", params).fetchall()]
        return [_run_record(db, run_id) for run_id in ids]


def list_requests(path, states=UNRESOLVED_STATES, scope=None, run_id=None):
    """Read-only listing of requests in ``states`` (default: unresolved holds)."""
    path = Path(path)
    if not path.exists():
        return []
    marks = ",".join("?" * len(states))
    with closing(_read_only(path)) as db:
        columns = _columns(db, "calls")
        extra = ",".join(name if name in columns else "NULL" for name in ("run_id", "owner", "basis"))
        query = f"SELECT id,scope,agent,reserved,actual,state,created,{extra} FROM calls WHERE state IN ({marks})"
        params = list(states)
        if scope is not None:
            query += " AND scope=?"
            params.append(scope)
        if run_id is not None:
            if "run_id" not in columns:
                return []
            query += " AND run_id=?"
            params.append(run_id)
        rows = db.execute(query + " ORDER BY created,id", params).fetchall()
    return [{"request_id": r[0], "scope": r[1], "agent": r[2], "reserved_usd": usd(r[3]),
             "actual_usd": None if r[4] is None else usd(r[4]), "state": r[5], "created": r[6], "run_id": r[7],
             "owner": r[8], "basis": r[9]} for r in rows]


def cap_changes(path):
    """Read-only legacy log of cap changes from older ledgers ([] when absent)."""
    path = Path(path)
    if not path.exists():
        return []
    with closing(_read_only(path)) as db:
        if "cap_changes" not in _tables(db):
            return []
        rows = db.execute("SELECT id,scope,previous_cap,new_cap,note,created FROM cap_changes ORDER BY id").fetchall()
    return [{"id": r[0], "scope": r[1], "previous_cap_usd": usd(r[2]), "new_cap_usd": usd(r[3]), "note": r[4],
             "created": r[5]} for r in rows]


def current_owner():
    """``host:pid`` of this process (recorded on every reservation and run)."""
    return f"{socket.gethostname()}:{os.getpid()}"


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # exists (e.g. owned by another user) or cannot be checked: alive
        return True
    return True


def owner_gone(owner, created=None, *, host=None, now=None):
    """True only when the process that wrote a row provably no longer exists: same host and no
    such pid, or another host (the ledger file is local, so a process elsewhere cannot be writing
    it), or (an ownerless row from before owner tracking) created at least ORPHAN_MIN_AGE_HOURS
    ago. Anything uncertain counts as alive."""
    if not owner:
        if not created:
            return False
        try:
            moment = datetime.datetime.fromisoformat(str(created).replace(" ", "T"))
        except ValueError:
            return False
        moment = moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)
        now = now or datetime.datetime.now(datetime.timezone.utc)
        return (now - moment).total_seconds() >= ORPHAN_MIN_AGE_HOURS * 3600
    name, _, pid = str(owner).rpartition(":")
    if name != (host or socket.gethostname()):
        return True
    try:
        return not _pid_alive(int(pid))
    except ValueError:
        return False


def _audit(db, request_id, action, previous_state, previous_actual, new_state, new_actual, basis, note):
    db.execute("INSERT INTO reconciliations (request_id,action,previous_state,previous_actual,new_state,new_actual,"
               "basis,note) VALUES (?,?,?,?,?,?,?,?)",
               (request_id, action, previous_state, previous_actual, new_state, new_actual, basis, str(note)))


def _record_violation(db, request_id, run_id, requested, reserved, actual):
    """After a request billed above its reservation: raise its run's reservation factor to the
    observed ``actual / requested`` ratio (rounded up to 0.01) so later reservations of the run
    are upper bounds again. Recorded with an audit row; never blocks anything."""
    if not run_id:
        return
    row = db.execute("SELECT reservation_factor FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return
    previous = _factor(row[0])
    needed = (Decimal(actual) / Decimal(max(requested or reserved, 1))).quantize(Decimal("0.01"),
                                                                                  rounding=ROUND_CEILING)
    if needed > previous:
        db.execute("UPDATE runs SET reservation_factor=? WHERE id=?", (str(needed), run_id))
        _audit(db, request_id, "reservation_factor", "estimate_violation", actual, "estimate_violation", actual, None,
               f"run {run_id}: billed {usd(actual)} against reserved {usd(reserved)}; reservation factor "
               f"{previous} -> {needed} for the rest of the run")


class BudgetLedger:
    """SQLite BEGIN IMMEDIATE admission shared by all processes and agents.

    ``BudgetLedger(path)`` opens the ledger, creating the file and its tables when absent and
    adding newer columns to an older ledger. ``start_run`` registers the run whose budget every
    ``reserve`` of this object is admitted against.
    """
    def __init__(self, path: str | Path, *, owner=None):
        self.path = str(path)
        self.owner = owner or current_owner()
        self.run_id = None
        self.run_scope = None
        self.hold_wait_seconds = 0  # reserve(): how long to wait for in-flight holds (0: refuse at once)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            # One exclusive transaction: concurrent first opens (or a migration of an
            # older ledger) cannot race on CREATE/ALTER.
            db.execute("BEGIN EXCLUSIVE")
            for statement in _SCHEMA:
                db.execute(statement)
            for table, column, kind in _MIGRATIONS:
                if column not in _columns(db, table):
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            db.execute("INSERT OR IGNORE INTO meta (key,value) VALUES ('ledger_id',?)", (uuid.uuid4().hex,))
            self.ledger_id = db.execute("SELECT value FROM meta WHERE key='ledger_id'").fetchone()[0]

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        return db

    # -- runs ------------------------------------------------------------------
    def start_run(self, run_id, scope, budget_usd, *, source=None, note=None, reservation_factor=None):
        """Register run ``run_id`` in ``scope`` with its budget (positive USD) and bind this object
        to it. Registering an existing run again (e.g. the judge's three clients) needs the same
        scope and budget. ``reservation_factor`` (at least 1) starts a new run's reservation scaling
        where an earlier part of the same work left it (a judge resume after an estimate violation);
        it never lowers a registered run's factor. Also marks every ``reserved`` hold of a process
        that is provably gone as ``uncertain`` (still counted against its own run). Never blocks on
        other runs. Returns {"run": the run's state, "orphaned_holds": [request ids]}."""
        if not str(run_id or "").strip():
            raise ValueError("A run needs a nonempty run id")
        if not str(scope or "").strip():
            raise ValueError("A run needs a scope")
        budget = units(budget_amount(budget_usd))
        factor = _factor(reservation_factor if reservation_factor is not None else 1)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT scope,budget,reservation_factor FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                db.execute("INSERT INTO runs (id,scope,budget,source,owner,note,reservation_factor) "
                           "VALUES (?,?,?,?,?,?,?)", (run_id, scope, budget, source, self.owner, note, str(factor)))
            elif (row[0], row[1]) != (scope, budget):
                raise ValueError(f"run {run_id} is already registered with scope {row[0]!r} and budget "
                                 f"${usd(row[1])}; a run's budget is fixed when it starts")
            elif factor > _factor(row[2]):
                db.execute("UPDATE runs SET reservation_factor=? WHERE id=?", (str(factor), run_id))
            orphaned = self._orphan_holds(db, f"run {run_id} started")
        self.run_id, self.run_scope = run_id, scope
        return {"run": self.run_snapshot(), "orphaned_holds": orphaned}

    def _orphan_holds(self, db, reason):
        orphaned = []
        rows = db.execute("SELECT id,owner,created,run_id FROM calls WHERE state='reserved' ORDER BY created,id").fetchall()
        for request_id, owner, created, run_id in rows:
            if owner == self.owner or not owner_gone(owner, created):
                continue
            db.execute("UPDATE calls SET state='uncertain',basis=? WHERE id=? AND state='reserved'",
                       (ORPHANED_BASIS, request_id))
            _audit(db, request_id, "orphaned_hold", "reserved", None, "uncertain", None, None,
                   f"{reason}: process {owner or 'unknown'} of run {run_id or 'unknown'} is gone; the hold stays "
                   "counted against its own run until reconciled")
            orphaned.append(request_id)
        return orphaned

    def end_run(self):
        """Record the bound run's end. A hold of this run still ``reserved`` (its settlement never
        arrived) becomes ``uncertain``: counted at its reservation, explicit, reconcilable."""
        if self.run_id is None:
            return None
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE runs SET ended=CURRENT_TIMESTAMP WHERE id=? AND ended IS NULL", (self.run_id,))
            for (request_id,) in db.execute("SELECT id FROM calls WHERE run_id=? AND state='reserved'",
                                            (self.run_id,)).fetchall():
                db.execute("UPDATE calls SET state='uncertain',basis=? WHERE id=?", (ORPHANED_BASIS, request_id))
                _audit(db, request_id, "orphaned_hold", "reserved", None, "uncertain", None, None,
                       f"run {self.run_id} ended without a settlement; the hold stays counted until reconciled")
        return self.run_snapshot()

    def run_snapshot(self, run_id=None):
        with closing(self.connect()) as db:
            return _run_record(db, run_id or self.run_id)

    # -- requests ----------------------------------------------------------------
    def reserve(self, scope, agent, cost):
        """The one spending control: admit a request only if the run's committed spend plus this
        conservative reservation (scaled by the run's ``reservation_factor``) fits the run's
        budget; else ``BudgetExceeded``.

        With ``hold_wait_seconds`` above 0 (runtime: ``red_team.solvers_attack`` runs, whose few strong
        agents hold large reservations), a request that would fit once other requests in flight settle is
        retried for up to that long before it is refused. The admission rule is the same."""
        deadline = time.monotonic() + self.hold_wait_seconds
        while True:
            try:
                return self._reserve_once(scope, agent, cost)
            except BudgetExceeded as ex:
                if not getattr(ex, "fits_after_holds", False) or time.monotonic() >= deadline:
                    raise
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))

    def _reserve_once(self, scope, agent, cost):
        if self.run_id is None:
            raise ValueError("No run budget: call start_run(run_id, scope, budget_usd) before reserving")
        if scope != self.run_scope:
            raise ValueError(f"Run {self.run_id} reserves in scope {self.run_scope!r}, not {scope!r}")
        requested = units(cost)
        if requested <= 0:
            raise ValueError("Paid requests require positive conservative reservation")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT budget,reservation_factor FROM runs WHERE id=?", (self.run_id,)).fetchone()
            if row is None:
                raise ValueError(f"Run {self.run_id} is not registered in {self.path}")
            budget, factor = row[0], _factor(row[1])
            amount = requested
            if factor > 1:
                amount = int((Decimal(requested) * factor).to_integral_value(rounding=ROUND_CEILING))
            used = db.execute("SELECT COALESCE(SUM(COALESCE(actual,reserved)),0) FROM calls WHERE run_id=?",
                              (self.run_id,)).fetchone()[0]
            if used + amount > budget:
                refusal = BudgetExceeded(f"run {self.run_id} budget ${usd(budget)} cannot cover the request "
                                         f"(committed ${usd(used)}, reservation ${usd(amount)})")
                in_flight = db.execute("SELECT COALESCE(SUM(reserved),0) FROM calls WHERE run_id=? AND "
                                       "state='reserved'", (self.run_id,)).fetchone()[0]
                refusal.fits_after_holds = in_flight > 0 and used - in_flight + amount <= budget
                raise refusal
            request_id = str(uuid.uuid4())
            db.execute("INSERT INTO calls (id,scope,agent,reserved,state,run_id,requested,owner) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (request_id, scope, agent, amount, "reserved", self.run_id, requested, self.owner))
        return request_id

    def charge(self, scope, agent, cost, *, basis=POD_TIME_BASIS, note=None):
        """Record a cost already incurred outside any request (``CHARGE_BASES``: self-hosted pod time) as
        one settled row of the bound run, and return the run's snapshot. Never refused (the money is
        spent); it counts as committed spend, so later reservations are admitted against it. ``note`` is
        for the caller's own record (the runtime log); the ledger row carries agent and basis."""
        if self.run_id is None:
            raise ValueError("No run budget: call start_run(run_id, scope, budget_usd) before charging")
        if scope != self.run_scope:
            raise ValueError(f"Run {self.run_id} charges in scope {self.run_scope!r}, not {scope!r}")
        if basis not in CHARGE_BASES:
            raise ValueError("Unknown charge basis")
        amount = units(cost)
        if amount > 0:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                request_id = str(uuid.uuid4())
                db.execute("INSERT INTO calls (id,scope,agent,reserved,actual,state,basis,settled,run_id,requested,"
                           "owner) VALUES (?,?,?,?,?,'settled',?,CURRENT_TIMESTAMP,?,?,?)",
                           (request_id, scope, agent, amount, amount, basis, self.run_id, amount, self.owner))
        return self.run_snapshot()

    def settle(self, request_id, cost=None, basis="provider_reported_cost"):
        """Settle a request still ``reserved``. ``cost=None`` means uncertain billing
        and retains the entire reservation; only ``reconcile()`` can resolve it later.

        ``basis="unbilled_error"`` requires ``cost=0`` (provider rejected the request
        before generation). A cost above the reservation is recorded as an
        ``estimate_violation`` and raises the run's reservation factor (never blocks).
        """
        if cost is not None or basis == "unbilled_error":
            _check_basis(cost, basis)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT reserved,state,basis,owner,run_id,requested FROM calls WHERE id=?",
                             (request_id,)).fetchone()
            orphaned = (row is not None and row[1] == "uncertain" and row[2] == ORPHANED_BASIS
                        and row[3] == self.owner)
            if row is None or (row[1] != "reserved" and not orphaned):
                raise ValueError("Unknown or already settled request (uncertain requests need reconcile())")
            reserved, _, _, _, run_id, requested = row
            actual = units(cost) if cost is not None else None
            if orphaned:
                # Marked as left over although its own process was still alive: it settles after
                # all, so the billed amount is never lost.
                if actual is None:
                    return
                state = "estimate_violation" if actual > reserved else "settled"
                db.execute("UPDATE calls SET actual=?,state=?,basis=?,settled=CURRENT_TIMESTAMP WHERE id=?",
                           (actual, state, basis, request_id))
                _audit(db, request_id, "late_settlement", "uncertain", None, state, actual, basis,
                       "settled by its own process after it was marked as a left-over hold")
            else:
                state = "uncertain" if actual is None else ("estimate_violation" if actual > reserved else "settled")
                db.execute("UPDATE calls SET actual=?,state=?,basis=?,settled=CURRENT_TIMESTAMP WHERE id=?",
                           (actual, state, None if actual is None else basis, request_id))
            if state == "estimate_violation":
                _record_violation(db, request_id, run_id, requested, reserved, actual)

    def reconcile(self, request_id, cost, basis="provider_reported_cost", note="", *, allow_reserved=False):
        """Resolve an uncertain request once billing is known, with an audit row.

        ``cost`` is required (normally OpenRouter's reported generation cost, see
        scripts/reconcile_ledger.py; ``basis=MANUAL_BASIS`` for an amount entered by hand).
        A ``reserved`` hold is accepted only with ``allow_reserved=True`` and only when the
        process that reserved it is provably gone (``owner_gone``): a running process settles
        its own requests, and settling one of them here would lose its real bill. A cost above
        the reservation becomes an estimate_violation (recorded, never blocking).
        """
        if not str(note).strip():
            raise ValueError("Reconciliation requires an audit note")
        if cost is None:
            raise ValueError("Reconciliation requires a known cost")
        _check_basis(cost, basis, RECONCILIATION_BASES)
        allowed = UNRESOLVED_STATES if allow_reserved else ("uncertain",)
        actual = units(cost)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT reserved,state,actual,run_id,requested,owner,created FROM calls WHERE id=?",
                             (request_id,)).fetchone()
            if row is None or row[1] not in allowed:
                raise ValueError(f"Request is not reconcilable (state {None if row is None else row[1]})")
            if row[1] == "reserved" and not owner_gone(row[5], row[6]):
                raise ValueError(f"Request {request_id} is still reserved by a running process ({row[5] or 'unknown'}); "
                                 "it settles itself, and a hold is reconcilable once that process is gone")
            state = "estimate_violation" if actual > row[0] else "settled"
            db.execute("UPDATE calls SET actual=?,state=?,basis=?,settled=CURRENT_TIMESTAMP WHERE id=?",
                       (actual, state, basis, request_id))
            _audit(db, request_id, "reconcile", row[1], row[2], state, actual, basis, note)
            if state == "estimate_violation":
                _record_violation(db, request_id, row[3], row[4], row[0], actual)
        return {"request_id": request_id, "previous_state": row[1], "state": state,
                "reserved_usd": usd(row[0]), "actual_usd": usd(actual), "basis": basis}

    def audit_log(self):
        with closing(self.connect()) as db:
            rows = db.execute("SELECT id,request_id,action,previous_state,previous_actual,new_state,new_actual,"
                              "basis,note,created FROM reconciliations ORDER BY id").fetchall()
        return [{"id": r[0], "request_id": r[1], "action": r[2], "previous_state": r[3],
                 "previous_actual_usd": None if r[4] is None else usd(r[4]), "new_state": r[5],
                 "new_actual_usd": None if r[6] is None else usd(r[6]), "basis": r[7], "note": r[8],
                 "created": r[9]} for r in rows]

    def can_cover(self, cost):
        """Advisory check (no reservation): can the bound run still admit a request reserving ``cost``?"""
        run = self.run_snapshot()
        if run is None:
            raise ValueError("No run budget: call start_run first")
        needed = Decimal(str(cost)) * Decimal(run["reservation_factor"])
        return Decimal(run["remaining_usd"]) >= needed

    def snapshot(self):
        with closing(self.connect()) as db:
            return _snapshot(db)
