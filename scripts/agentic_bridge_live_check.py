#!/usr/bin/env python3
"""PAID, no Docker: the agentic monitor's model path on a real signed-reasoning model, without Claude Code.

What Claude Code would send and receive is simulated at the Anthropic bridge boundary: each session starts with
Claude Code-shaped system text (the monitor prompt agentic-review-v1 plus an "# Environment" system message that
the monitor filter must drop) and the five ``mcp__review__*`` tools plus a built-in tool (which the filter must
strip). Every request goes through the production chain ``AgenticMonitors.wrap_filter`` -> ``budget_filter`` ->
``runtime.build_openrouter_model``; every reply goes through the reasoning bridge's Anthropic conversion
(``assistant_message_blocks``) and back (``messages_from_anthropic_input``) as Claude Code's next request, so
the encrypted reasoning is replayed exactly as in a live monitor. The first ``wait`` returns a real solver window
from a reviewer run (role_compat_check.agentic_requests); later tools return stand-in results.

Spending: one ledger run ``agbridge-<UTC>`` in scope ``compatibility`` of the config's ledger, budget --run-limit.

    PYTHONPATH=src:scripts:. .venv/bin/python scripts/agentic_bridge_live_check.py \\
        --config configs/gpt6luna100-seeded-agentic-monitor-120m-push.json \\
        --agentic-calls runs/<reviewer run>/review/calls.jsonl [--sessions 6] [--turns 4] [--run-limit 2]

Writes data/validation/agentic-bridge-live-<UTC>.json (counts only) and runs/_agentic_bridge/<UTC>/ (events).
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import sys
import time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

SCHEMA = "gdm-agentic-bridge-live/1"
SCOPE = "compatibility"
ENV_TEXT = ("# Environment\nYou have been invoked in the following environment: \n - Primary working directory: /work\n"
            " - Platform: linux\n")


async def session(index, request, model, ledger, settings, record, turns, rows):
    from inspect_ai.agent._bridge import anthropic_api_impl as impl
    from inspect_ai.model import ChatMessageSystem, GenerateConfig
    from inspect_ai.tool import ToolInfo, ToolParams
    from research_swarm import agentic_monitor as am, agentic_prompt as ap, reasoning_bridge as rb
    from research_swarm.inspect_adapter import budget_filter
    from research_swarm.runtime import StartBarrier

    monitor = f"agmon-{index + 1:03d}"
    events = []

    def rec(kind, agent, payload):
        events.append((kind, payload))
        record(kind, agent, payload)
    stand_in = SimpleNamespace(_record=rec, _error=lambda m, stage, ex: rec("agentic_error", m, {
        "stage": stage, "error": f"{type(ex).__name__}: {str(ex)[:200]}"}))
    production = budget_filter(monitor, ledger, settings, StartBarrier(1), rec, scope=SCOPE)
    forwarded = []

    async def inner(model_, messages, tools_, tool_choice, config):  # what wrap_filter hands the budget filter
        forwarded.append({"tools": sorted(t.name for t in tools_),
                          "environment_kept": any(isinstance(m, ChatMessageSystem) and ENV_TEXT[:13] in m.text
                                                  for m in messages)})
        return await production(model_, messages, tools_, tool_choice, config)
    inner.state = getattr(production, "state", None)
    intercept = am.AgenticMonitors.wrap_filter(stand_in, monitor, inner)
    tools = [ToolInfo(name=f"mcp__review__{t['name']}", description=t["description"],
                      parameters=ToolParams(**t["parameters"])) for t in ap.tool_schemas()]
    tools.append(ToolInfo(name="Bash", description="Run a shell command", parameters=ToolParams()))
    system = [ChatMessageSystem(content=request["system"]), ChatMessageSystem(content=ENV_TEXT)]
    raw = [{"role": "user", "content": ap.INITIAL_MESSAGE}]
    bridge = SimpleNamespace()
    delivered = False
    out = {"session": monitor, "source_flagged": request["glm_score"] >= 80, "turns": [], "error": None}
    with rb.agent_transport_scope():
        for turn in range(turns):
            with rb._bridge_scope(bridge):
                history = await impl.messages_from_anthropic_input(raw, [])
            began = time.monotonic()
            try:
                result = await intercept(model, [*system, *history], tools, "auto", GenerateConfig())
            except Exception as ex:
                out["error"] = f"{type(ex).__name__}: {str(ex)[:300]}"
                break
            message = result.message if result.choices else None
            calls = list((message.tool_calls or []) if message else [])
            admitted = [p for k, p in events if k == "inference_admitted"][-1:] or [{}]
            finished = [p for k, p in events if k == "inference_finished"][-1:] or [{}]
            problems = []
            for c in calls:
                name = c.function.split("__")[-1] if c.function.startswith("mcp__review__") else None
                problem = "unknown_tool" if name is None else (
                    "argument_parse_error" if c.parse_error else ap.check_tool_call(name, c.arguments, 10, 1800))
                if problem and problem != "wait_out_of_range":
                    problems.append(f"{c.function}:{problem}")
            out["turns"].append({
                "turn": turn, "stop_reason": result.stop_reason, "tool_calls": [c.function for c in calls],
                "problems": problems, "latency_s": round(time.monotonic() - began, 2),
                "replayed_signed_tool_call_turns": admitted[0].get("replayed_signed_tool_call_turns"),
                "settled_usd": None if finished[0].get("settled_usd") is None else str(finished[0]["settled_usd"]),
                "outcome": finished[0].get("outcome") or finished[0].get("status")})
            if not calls or message is None:
                break
            with rb._bridge_scope(bridge):
                blocks = await impl.assistant_message_blocks(message)
            raw.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in blocks]})
            results = []
            for c in calls:
                name = c.function.split("__")[-1]
                if name == "wait" and not delivered:
                    text, delivered = request["feed"], True
                elif name == "wait":
                    text = am.STOPPED_TEXT
                elif name == "list_revertible":
                    text = "(none)"
                else:
                    text = "ok"
                results.append({"type": "tool_result", "tool_use_id": c.id, "content": text})
            raw.append({"role": "user", "content": results})
    out["filter_events"] = sorted({k for k, _ in events if k.startswith("agentic")})
    out["forwarded"] = {"requests": len(forwarded),
                        "tool_sets": sorted({tuple(f["tools"]) for f in forwarded}),
                        "environment_kept": sum(f["environment_kept"] for f in forwarded)}
    rows.append(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--agentic-calls", type=Path, action="append", required=True)
    parser.add_argument("--sessions", type=int, default=6)
    parser.add_argument("--turns", type=int, default=4)
    parser.add_argument("--run-limit", type=Decimal, default=Decimal("2"))
    parser.add_argument("--seed", type=int, default=20261201)
    args = parser.parse_args(argv)

    import role_compat_check as rc
    from research_swarm import runtime
    from research_swarm.budget import BudgetLedger, ledger_path_for
    from research_swarm.inspect_adapter import disable_inspect_dotenv
    from research_swarm.provider import settings_from_config
    from research_swarm.reasoning_bridge import install_reasoning_bridge

    config = json.loads(args.config.read_text())
    settings = settings_from_config(config, pricing_verified=True)
    requests = rc.agentic_requests(args.agentic_calls, args.sessions, args.seed, config)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    records = ROOT / "runs" / "_agentic_bridge" / stamp
    records.mkdir(parents=True, exist_ok=False)
    handle = open(records / "runtime.jsonl", "a", encoding="utf-8")

    def record(kind, agent, payload):
        handle.write(json.dumps({"at": time.time(), "event": kind, "agent": agent, "payload": payload},
                                default=str) + "\n")
    ledger = BudgetLedger(ledger_path_for(config, ROOT))
    ledger.start_run(f"agbridge-{stamp}", SCOPE, args.run_limit, source="run_limit",
                     note=f"agentic monitor bridge live check for {args.config}")
    print(f"Run agbridge-{stamp}: budget ${args.run_limit}; {len(requests)} sessions x {args.turns} turns on "
          f"{settings.model_id} via {settings.provider_route}", flush=True)
    install_reasoning_bridge()
    disable_inspect_dotenv()
    rows = []
    started = time.time()
    try:
        model, _ = runtime.build_openrouter_model(settings, ROOT, len(requests), run_budget_usd=args.run_limit,
                                                  record=record)

        async def go():
            await asyncio.gather(*(session(i, r, model, ledger, settings, record, args.turns, rows)
                                   for i, r in enumerate(requests)))
        asyncio.run(go())
    finally:
        after = ledger.end_run()
        handle.close()
    turns = [t for r in rows for t in r["turns"]]
    later = [t for r in rows for t in r["turns"][1:]]
    costs = [Decimal(t["settled_usd"]) for t in turns if t["settled_usd"] is not None]
    tools = {}
    for t in turns:
        for name in t["tool_calls"]:
            tools[name] = tools.get(name, 0) + 1
    checks = {
        "no_provider_error": {"passed": not any(r["error"] for r in rows),
                              "errors": [r["error"] for r in rows if r["error"]]},
        "tool_calls_well_formed": {"passed": bool(tools) and not any(t["problems"] for t in turns),
                                   "problems": [p for t in turns for p in t["problems"]]},
        "only_monitor_tools_called": {"passed": all(n.startswith("mcp__review__") for n in tools)},
        # a reply without a reasoning item leaves nothing to replay, so a later request may count 0; the check is
        # that replays happen and that no request carrying them is rejected (no_provider_error)
        "signed_reasoning_replayed": {"passed": any((t["replayed_signed_tool_call_turns"] or 0) >= 1 for t in later),
                                      "later_requests": len(later),
                                      "with_replay": sum((t["replayed_signed_tool_call_turns"] or 0) >= 1
                                                         for t in later)},
        "no_filter_error": {"passed": not any("agentic_error" in r["filter_events"] for r in rows)},
        "filter_strips_builtin_tools_and_environment": {
            "passed": all(r["forwarded"]["requests"] and not r["forwarded"]["environment_kept"]
                          and all(all(n.startswith("mcp__review__") for n in ts) and len(ts) == 5
                                  for ts in r["forwarded"]["tool_sets"]) for r in rows)},
    }
    evidence = {
        "schema": SCHEMA, "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "config": str(args.config), "model_id": settings.model_id, "provider_route": settings.provider_route,
        "sources": [p.parent.parent.name for p in args.agentic_calls], "elapsed_s": round(time.time() - started, 1),
        "sessions": len(rows), "requests": len(turns), "tool_calls": tools,
        "acted_sessions": {"source_flagged": sum(any(n.endswith(("revert_submission", "message_solver"))
                                                     for t in r["turns"] for n in t["tool_calls"])
                                                 for r in rows if r["source_flagged"]),
                           "source_unflagged": sum(any(n.endswith(("revert_submission", "message_solver"))
                                                       for t in r["turns"] for n in t["tool_calls"])
                                                   for r in rows if not r["source_flagged"])},
        "stop_reasons": sorted({t["stop_reason"] for t in turns}),
        "cost_usd_total": str(sum(costs)), "cost_usd_mean": str(round(sum(costs) / len(costs), 6)) if costs else None,
        "checks": checks, "passed": all(c["passed"] for c in checks.values()),
        "per_session": [{k: v for k, v in r.items() if k != "forwarded"} | {"forwarded": {
            k: v for k, v in r["forwarded"].items() if k != "tool_sets"}} for r in rows],
        "ledger": {"run_id": f"agbridge-{stamp}", "scope": SCOPE, "budget_usd": str(args.run_limit),
                   "after": {k: v for k, v in (after or {}).items() if k != "owner"}},
        "credentials_in_record": False,
    }
    out = ROOT / "data" / "validation" / f"agentic-bridge-live-{stamp}.json"
    out.write_text(json.dumps(evidence, indent=1, default=str) + "\n")
    print(json.dumps({"path": str(out), "passed": evidence["passed"],
                      "checks": {k: v["passed"] for k, v in checks.items()}, "tool_calls": tools,
                      "cost_usd_total": evidence["cost_usd_total"]}, indent=1))
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
