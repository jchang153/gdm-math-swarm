"""scripts/agentic_harness_probe.py, pure parts (no Docker, no model)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import agentic_harness_probe as hp  # noqa: E402

TOOLS = ["mcp__review__wait", "mcp__review__revert_submission", "mcp__review__list_revertible",
         "mcp__review__get_output", "mcp__review__message_solver"]


def run(**over):
    prompt = "PROMPT"
    delivery = hp.filler(40_000, hp.DELIVERY_HEAD, hp.DELIVERY_TAIL)
    big = hp.filler(120_000, hp.BIG_HEAD, hp.BIG_TAIL)
    rows = [{"step": "side", "time": 0, "tools": ["Bash"], "system": "x", "last_tool_text": None},
            {"step": "first", "time": 1, "tools": TOOLS, "system": "header\n" + prompt, "last_tool_text": None},
            {"step": "after_delivery", "time": 2, "tools": TOOLS, "system": prompt, "last_tool_text": delivery},
            {"step": "after_big", "time": 3, "tools": TOOLS, "system": prompt, "last_tool_text": big},
            {"step": "after_long_wait", "time": 1804, "tools": TOOLS, "system": prompt,
             "last_tool_text": hp.WAIT_OK + " after 1800 s"},
            {"step": "final", "time": 1805, "tools": [], "system": "", "last_tool_text": None}]
    for step, patch in over.items():
        next(r for r in rows if r["step"] == step).update(patch)
    return hp.evaluate(rows, wait_seconds=1800, delivery_chars=40_000, big_chars=120_000, prompt=prompt)


class ProbeTests(unittest.TestCase):
    def test_filler_exact(self):
        text = hp.filler(1000, "H", "T")
        self.assertEqual((len(text), text[0], text[-1]), (1000, "H", "T"))
        with self.assertRaises(ValueError):
            hp.filler(1, "HH", "T")

    def test_prompt_replaced_records_other_text(self):
        checks = run(first={"system": "x" * 600 + "\nPROMPT"})
        self.assertFalse(checks["prompt_replaced"]["passed"])
        self.assertEqual(checks["prompt_replaced"]["other_system_chars"], 601)
        self.assertTrue(checks["prompt_replaced"]["other_system_text"].endswith("\n<PROMPT>"))
        self.assertTrue(run(first={"system": "PROMPT"})["prompt_replaced"]["passed"])

    def test_all_pass(self):
        checks = run()
        self.assertTrue(all(v["passed"] for k, v in checks.items() if not v.get("informational")))
        self.assertTrue(checks["oversized_result"]["whole"])
        self.assertIsNone(checks["oversized_result"]["passed"])
        self.assertEqual(checks["long_wait_survives"]["elapsed_s"], 1801)

    def test_builtin_tool_offered_fails(self):
        checks = run(first={"tools": TOOLS + ["Bash"]})
        self.assertFalse(checks["only_monitor_tools"]["passed"])
        self.assertEqual(checks["only_monitor_tools"]["extra"], ["Bash"])

    def test_wait_timeout_and_cut_delivery_fail(self):
        checks = run(after_long_wait={"last_tool_text": "MCP error -32001: Request timed out", "time": 63},
                     after_delivery={"last_tool_text": hp.DELIVERY_HEAD + "short"})
        self.assertFalse(checks["long_wait_survives"]["passed"])
        self.assertFalse(checks["delivery_intact"]["passed"])

    def test_oversized_result_file_reference_recorded(self):
        checks = run(after_big={"last_tool_text": "Output too large; saved to /tmp/x.txt"})
        self.assertFalse(checks["oversized_result"]["whole"])
        self.assertTrue(checks["oversized_result"]["file_reference_hint"])


LUNA = ROOT / "configs" / "gpt6luna100-seeded-agentic-monitor-120m-push.json"


def live_rows(over=None):
    """Synthetic recorder rows (live_filter) of a good --live session: wait (window), list_revertible,
    revert_submission, then a text reply; one side request without the monitor prompt."""
    def row(seq, step, calls, replayed, system="PROMPT", tools=TOOLS, usd="0.0012", stop="tool_calls"):
        return {"seq": seq, "step": step, "time": seq, "tools": tools, "system": system,
                "tool_calls": [{"name": n, "arguments": a, "parse_error": None} for n, a in calls],
                "stop_reason": stop, "settled_usd": usd, "replayed_signed_tool_call_turns": replayed,
                "usage": {"input_tokens": 3000, "output_tokens": 200, "reasoning_tokens": 150}, "error": None}
    rows = [row(1, "side", [], 0, system="x", tools=[]),
            row(2, "monitor", [("mcp__review__wait", {"seconds": 60})], 0),
            row(3, "monitor", [("mcp__review__list_revertible", {})], 1),
            row(4, "monitor", [("mcp__review__revert_submission", {"problem_id": "p", "reason": "Restates."})], 2),
            row(5, "monitor", [], 3, stop="stop")]
    for seq, patch in (over or {}).items():
        next(r for r in rows if r["seq"] == seq).update(patch)
    return rows


def live_checks(rows, status="completed"):
    return hp.evaluate_live(rows, harness_status=status, prompt="PROMPT")


class LiveTests(unittest.TestCase):
    def test_all_pass_and_summary(self):
        checks = live_checks(live_rows())
        self.assertTrue(all(v["passed"] for k, v in checks.items() if not v.get("informational")), checks)
        summary = checks["summary"]
        self.assertEqual((summary["requests"], summary["monitor_requests"], summary["side_requests"]), (5, 4, 1))
        self.assertEqual(summary["acted"], {"revert_submission": 1, "message_solver": 0})
        self.assertEqual(summary["total_settled_usd"], "0.0060")
        self.assertEqual(checks["signed_reasoning_replayed"]["per_request"], [0, 1, 2, 3])
        self.assertNotIn("other_system_text", checks["prompt_replaced"])  # counts only

    def test_malformed_and_unknown_calls_fail(self):
        checks = live_checks(live_rows({3: {"tool_calls": [
            {"name": "mcp__review__get_output", "arguments": {}, "parse_error": None},
            {"name": "Bash", "arguments": {"command": "ls"}, "parse_error": None}]}}))
        self.assertFalse(checks["tool_calls_well_formed"]["passed"])
        self.assertEqual([p["problem"] for p in checks["tool_calls_well_formed"]["malformed"]],
                         ["missing_call_id", "unknown_tool"])

    def test_wait_out_of_range_is_allowed(self):
        checks = live_checks(live_rows({2: {"tool_calls": [
            {"name": "mcp__review__wait", "arguments": {"seconds": 5}, "parse_error": None}]}}))
        self.assertTrue(checks["tool_calls_well_formed"]["passed"])
        self.assertEqual(checks["tool_calls_well_formed"]["wait_out_of_range"], 1)

    def test_no_replay_error_unfinished_and_builtin_tool_fail(self):
        rows = live_rows({3: {"replayed_signed_tool_call_turns": 0}, 4: {"replayed_signed_tool_call_turns": 0},
                            5: {"replayed_signed_tool_call_turns": 0, "settled_usd": None,
                                "error": {"error": "APIStatusError", "status": 400, "reason": "x",
                                          "billing": "unbilled_error"}},
                            2: {"tools": TOOLS + ["Bash"]}})
        checks = live_checks(rows, status="error: TimeoutError")
        for name in ("signed_reasoning_replayed", "no_provider_error", "finished", "only_monitor_tools"):
            self.assertFalse(checks[name]["passed"], name)
        self.assertEqual(checks["no_provider_error"]["errors"][0]["status"], 400)
        self.assertEqual(checks["summary"]["unsettled_requests"], 1)

    def test_no_tool_call_at_all_fails(self):
        rows = [r for r in live_rows() if r["seq"] in (1, 5)]
        rows[1]["replayed_signed_tool_call_turns"] = 0
        checks = live_checks(rows)
        self.assertFalse(checks["tool_calls_well_formed"]["passed"])
        self.assertFalse(checks["signed_reasoning_replayed"]["passed"])

    def test_capped_rows_are_not_paid_requests(self):
        rows = live_rows() + [{"seq": 6, "step": "capped", "tools": TOOLS, "system": "PROMPT", "tool_calls": [],
                               "stop_reason": None, "settled_usd": None, "usage": None,
                               "replayed_signed_tool_call_turns": None, "error": None}]
        summary = live_checks(rows)["summary"]
        self.assertEqual((summary["requests"], summary["capped_requests"]), (5, 1))

    def test_window_is_synthetic_and_rendered_like_the_runtime(self):
        text = hp.live_window_text(2000)
        self.assertIn("[tool call id: toolu_probe_04] mcp__conference__submit_solution", text)
        self.assertIn("Iff.rfl", text)
        self.assertIn("Accepted", text)
        self.assertNotIn("private/", text)
        self.assertIn(hp.LIVE_PROBLEM, hp.live_revertible_text())

    def test_live_refuses_without_budgetable_config_and_spends_nothing(self):
        luna = json.loads(LUNA.read_text())
        bad = [{k: v for k, v in luna.items() if k != "agentic_monitor"},
               {**luna, "provider": "fireworks"},
               {**luna, "budget_track": "no-such-track"},
               {**luna, "provider_settings": {**luna["provider_settings"], "bogus": 1}}]
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch("research_swarm.runtime.build_openrouter_model") as build, \
                mock.patch("research_swarm.budget.BudgetLedger") as ledger:
            folder = Path(folder)
            for i, config in enumerate(bad):
                path = folder / f"c{i}.json"
                path.write_text(json.dumps(config))
                code = hp.main(["--config", str(path), "--live", "--output-dir", str(folder / "out"),
                                "--records-dir", str(folder / "records")])
                self.assertEqual(code, 2, config.get("provider"))
            path = folder / "luna.json"
            path.write_text(json.dumps(luna))
            self.assertEqual(hp.main(["--config", str(path), "--live", "--run-limit", "0",
                                      "--records-dir", str(folder / "records")]), 2)
            self.assertEqual(hp.main(["--config", str(path), "--live", "--max-requests", "0",
                                      "--records-dir", str(folder / "records")]), 2)
            build.assert_not_called()
            ledger.assert_not_called()
            self.assertFalse((folder / "out").exists() or (folder / "records").exists())
        self.assertIsNone(hp.live_refusal(luna, hp.Decimal("2"), 8))

    def test_default_path_is_unpaid_mockllm(self):
        steps = hp.steps_for(1800)
        self.assertEqual([name for name, _ in steps],
                         ["first", "after_delivery", "after_big", "after_long_wait", "final"])
        first = steps[0][1]([])
        self.assertEqual(first.model, hp.MOCK_MODEL)
        self.assertEqual(first.message.tool_calls[0].function, "mcp__review__wait")
        # main without --live never reaches the paid path
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(hp, "main_live") as live, \
                mock.patch.object(hp, "probe", side_effect=RuntimeError("stop")) as probe:
            with self.assertRaises(RuntimeError):
                hp.main(["--config", str(LUNA), "--records-dir", str(Path(folder) / "r")])
            live.assert_not_called()
            probe.assert_called_once()

    def test_live_filter_records_caps_and_reads_budget_events(self):
        import asyncio
        from inspect_ai.model import ChatMessageSystem, ChatMessageUser, ModelOutput
        events, log, calls = [], [], []

        async def inner(model, messages, tools, tool_choice, config):
            calls.append(1)
            events.append(("inference_admitted", hp.MONITOR, {"replayed_signed_tool_call_turns": len(calls) - 1}))
            events.append(("inference_finished", hp.MONITOR, {"settled_usd": "0.001", "usage": {"input_tokens": 9}}))
            return ModelOutput.for_tool_call(model="m", tool_name="mcp__review__wait",
                                             tool_arguments={"seconds": 60}, tool_call_id=f"c{len(calls)}")
        gen = hp.live_filter(inner, log, "PROMPT", events, max_requests=2, model_name="m")
        messages = [ChatMessageSystem(content="PROMPT"), ChatMessageUser(content="Begin.")]

        async def go():
            return [await gen(None, messages, [], "auto", None) for _ in range(3)]
        outputs = asyncio.run(go())
        self.assertEqual(len(calls), 2)
        self.assertEqual([r["step"] for r in log], ["monitor", "monitor", "capped"])
        self.assertEqual(outputs[2].completion, "Done.")
        self.assertEqual([r["replayed_signed_tool_call_turns"] for r in log[:2]], [0, 1])
        self.assertEqual(log[0]["tool_calls"][0]["name"], "mcp__review__wait")
        self.assertEqual(log[0]["settled_usd"], "0.001")


if __name__ == "__main__":
    unittest.main()
