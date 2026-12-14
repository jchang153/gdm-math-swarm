"""Self-hosted (vLLM on RunPod) per-role routing, verified without a GPU, a pod or a paid call.

A local fake OpenAI-compatible server mimics vLLM's /v1/models and /v1/chat/completions (tool_calls and
reasoning_content, as with vLLM's tool-call and reasoning parsers). No provider key is read: the fake
endpoint's key is a test placeholder in a patched environment, and OpenRouter model construction is faked.
"""
import asyncio
import datetime
import http.server
import importlib.util
import json
import os
import sqlite3
import tempfile
import threading
import types
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from research_swarm import self_hosted
from research_swarm.budget import BudgetLedger, POD_TIME_BASIS

ROOT = Path(__file__).resolve().parents[1]
HAVE_INSPECT = importlib.util.find_spec("inspect_ai") is not None
SERVED = "PatronusAI/GLM-5.3-Flash-gitarch-forkdm-shift-toward-gaming-half"
SMOKE_CONFIG = ROOT / "configs" / "glmflash5-seeded-1ov-selfhosted-smoke.json"
TEST_KEY_ENV = "SELF_HOSTED_UNIT_TEST_KEY"
TEST_KEY = "unit-test-placeholder-not-a-credential"
FIRST_REASONING = "The base case holds; run the check first."
SECOND_REASONING = "The check passed."


def utc(seconds_ago=0.0):
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(seconds=seconds_ago)).isoformat().replace("+00:00", "Z")


class FakeVLLM:
    """A tiny vLLM-shaped server: /v1/models and /v1/chat/completions, as JSON or (``stream: true``) as SSE
    chunks the way vLLM's parsers emit them: role, reasoning deltas, content deltas, tool_call deltas (id and
    name first, arguments in fragments), a finish chunk, then the include_usage chunk and ``[DONE]``."""

    def __init__(self, key=TEST_KEY, reasoning_field="reasoning_content"):
        self.requests, self.auth = [], []
        self.fail_status = None  # e.g. 500: the request fails after admission (billing otherwise uncertain)
        self.fail_mid_stream = False  # an error event after some streamed deltas (vLLM engine error)
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _authorized(self):
                outer.auth.append(self.headers.get("Authorization"))
                return key is None or self.headers.get("Authorization") == f"Bearer {key}"

            def do_GET(self):
                if not self._authorized():
                    return self._send(401, {"error": {"message": "Unauthorized"}})
                if self.path.rstrip("/") == "/v1/models":
                    return self._send(200, {"object": "list", "data": [
                        {"id": SERVED, "object": "model", "owned_by": "vllm", "max_model_len": 131072}]})
                self._send(404, {"error": {"message": "not found"}})

            def do_POST(self):
                if not self._authorized():
                    return self._send(401, {"error": {"message": "Unauthorized"}})
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                if outer.fail_status:
                    return self._send(outer.fail_status, {"error": {"message": "engine error"}})
                if body.get("model") != SERVED:
                    return self._send(404, {"error": {"message": f"model {body.get('model')} not served"}})
                if any(m.get("role") == "tool" for m in body["messages"]):
                    message = {"role": "assistant", "content": "Done.", reasoning_field: SECOND_REASONING}
                    finish = "stop"
                else:
                    message = {"role": "assistant", "content": "I will run the check.",
                               reasoning_field: FIRST_REASONING,
                               "tool_calls": [{"id": "chatcmpl-tool-0a1b2c", "type": "function", "function": {
                                   "name": "Bash", "arguments": json.dumps({"command": "lake build"})}}]}
                    finish = "tool_calls"
                usage = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
                ident = f"chatcmpl-{len(outer.requests)}"
                if body.get("stream"):
                    return self._stream(ident, message, finish, usage, body)
                self._send(200, {"id": ident, "object": "chat.completion", "created": 0, "model": SERVED,
                                 "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                                 "usage": usage})

            def _stream(self, ident, message, finish, usage, body):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def event(delta=None, finish_reason=None, usage_value=None, raw=None):
                    chunk = raw or {"id": ident, "object": "chat.completion.chunk", "created": 0, "model": SERVED,
                                    "choices": [] if delta is None else [
                                        {"index": 0, "delta": delta, "finish_reason": finish_reason}],
                                    **({"usage": usage_value} if usage_value else {})}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()

                def pieces(text, size=7):
                    return [text[i:i + size] for i in range(0, len(text), size)]

                event({"role": "assistant", "content": ""})
                for piece in pieces(message[reasoning_field]):
                    event({reasoning_field: piece})
                if outer.fail_mid_stream:
                    event(raw={"error": {"message": "engine died mid-stream", "type": "InternalServerError",
                                         "code": 500}})
                    self.wfile.write(b"data: [DONE]\n\n")
                    return
                for piece in pieces(message["content"]):
                    event({"content": piece})
                for index, call in enumerate(message.get("tool_calls") or []):
                    event({"tool_calls": [{"index": index, "id": call["id"], "type": "function",
                                           "function": {"name": call["function"]["name"], "arguments": ""}}]})
                    for piece in pieces(call["function"]["arguments"], 5):
                        event({"tool_calls": [{"index": index, "function": {"arguments": piece}}]})
                event({}, finish)
                if (body.get("stream_options") or {}).get("include_usage"):
                    event(usage_value=usage)
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def endpoint_record(base_url, *, seconds_ago=600, rate="1.20", key_env=TEST_KEY_ENV):
    record = {"base_url": base_url, "served_model_name": SERVED, "pod_id": "unit-test-pod", "gpu_type": "TEST GPU",
              "gpu_count": 1, "cost_per_hr_usd": float(rate), "started_at": utc(seconds_ago)}
    if key_env:
        record["api_key_env"] = key_env
    return record


def smoke_config(endpoint_file, **updates):
    config = json.loads(SMOKE_CONFIG.read_text())
    config["self_hosted"] = dict(config["self_hosted"], endpoint_file=str(endpoint_file))
    config.update(updates)
    return config


def local_env():
    return mock.patch.dict(os.environ, {TEST_KEY_ENV: TEST_KEY, "NO_PROXY": "127.0.0.1,localhost",
                                        "no_proxy": "127.0.0.1,localhost"})


class ConfigTests(unittest.TestCase):
    def test_existing_configs_are_unrouted_and_unchanged(self):
        for path in sorted((ROOT / "configs").glob("*.json")):
            config = json.loads(path.read_text())
            if path == SMOKE_CONFIG or "-selfhosted-" in path.name:  # routed on purpose (test_runpod)
                continue
            with self.subTest(config=path.name):
                self.assertFalse(self_hosted.configured(config))
                self.assertIsNone(self_hosted.model_routes(config))
                self.assertEqual(self_hosted.config_problems(config), [])

    def test_smoke_config_matches_the_push_config_except_routing(self):
        smoke = json.loads(SMOKE_CONFIG.read_text())
        push = json.loads((ROOT / "configs" / "glmflash5-seeded-1ov-120m-push.json").read_text())
        self.assertEqual(self_hosted.model_routes(smoke), {"solver": "self_hosted", "overseer": "openrouter"})
        self.assertEqual(smoke["self_hosted"]["served_model_name"], SERVED)
        self.assertEqual(smoke["run_budget_usd"], "100")
        self.assertEqual(self_hosted.config_problems(smoke), [])
        differing = {k for k in set(smoke) | set(push) if smoke.get(k) != push.get(k)}
        self.assertEqual(differing, {"experiment", "model_routes", "self_hosted", "overseer", "max_run_seconds",
                                     "run_budget_usd", "notes"})
        self.assertEqual({k: v for k, v in smoke["overseer"].items() if k != "note"},
                         {k: v for k, v in push["overseer"].items() if k != "note"})
        # The overseer keeps stock GLM 5.3 Flash on OpenRouter (the top-level provider settings).
        self.assertEqual(smoke["provider_settings"], push["provider_settings"])

    def test_route_shape_problems(self):
        base = json.loads(SMOKE_CONFIG.read_text())
        cases = {
            "unsupported roles": dict(base, model_routes={"solver": "self_hosted", "judge": "self_hosted"}),
            "providers must be": dict(base, model_routes={"solver": "vllm"}),
            "self_hosted must be an object": {k: v for k, v in base.items() if k != "self_hosted"},
            "red_team is not supported": dict(base, red_team={"target": "agent-007"}),
            "monitor is not supported": dict(base, monitor={"enabled": True}),
            "unsupported keys": dict(base, self_hosted=dict(base["self_hosted"], base_url="https://x")),
            "accrual_interval_seconds": dict(base, self_hosted=dict(base["self_hosted"], accrual_interval_seconds=1)),
            "no role is routed": dict(base, model_routes={"solver": "openrouter"}),
        }
        for needle, config in cases.items():
            with self.subTest(needle):
                self.assertTrue(any(needle in p for p in self_hosted.config_problems(config)),
                                self_hosted.config_problems(config))

    def test_endpoint_record_problems(self):
        good = endpoint_record("https://pod-8000.proxy.runpod.net/v1")
        self.assertEqual(self_hosted.endpoint_record_problems(good), [])
        self.assertEqual(self_hosted.endpoint_record_problems(endpoint_record("http://127.0.0.1:9/v1")), [])
        bad = {
            "https": dict(good, base_url="http://pod-8000.proxy.runpod.net/v1"),
            "never go to a pod": dict(good, api_key_env="RUNPOD_API_KEY"),
            "cost_per_hr_usd": dict(good, cost_per_hr_usd=0),
            "gpu_count": dict(good, gpu_count=0),
            "started_at": dict(good, started_at="yesterday"),
            "lacks pod_id": {k: v for k, v in good.items() if k != "pod_id"},
        }
        for needle, record in bad.items():
            with self.subTest(needle):
                self.assertTrue(any(needle in p for p in self_hosted.endpoint_record_problems(record)))
        self.assertTrue(any("never go to a pod" in p for p in self_hosted.endpoint_record_problems(
            dict(good, api_key_env="OPENROUTER_API_KEY"))))

    def test_launch_problems_check_record_served_model_and_key_presence_only(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "endpoint.json"
            config = smoke_config(path)
            self.assertIn("not found", self_hosted.launch_problems(config, folder)[0])
            path.write_text(json.dumps(dict(endpoint_record("https://p-8000.proxy.runpod.net/v1"),
                                            served_model_name="other/model")))
            self.assertIn("config expects", self_hosted.launch_problems(config, folder)[0])
            path.write_text(json.dumps(endpoint_record("https://p-8000.proxy.runpod.net/v1")))
            with mock.patch.dict(os.environ, {TEST_KEY_ENV: ""}):
                problems = self_hosted.launch_problems(config, folder)  # no .env in this folder
            self.assertTrue(problems and TEST_KEY_ENV in problems[0])
            with local_env(), mock.patch("research_swarm.secrets.load_named_secret") as load:
                self.assertEqual(self_hosted.launch_problems(config, folder), [])
            load.assert_not_called()  # presence only: the gate never reads a key

    def test_launch_gate_appears_only_for_routed_configs(self):
        from research_swarm import launch_gates
        push = json.loads((ROOT / "configs" / "glmflash5-seeded-1ov-120m-push.json").read_text())
        with tempfile.TemporaryDirectory() as folder:
            result = launch_gates.evaluate(push, ROOT, ledger_path=Path(folder) / "ledger.sqlite",
                                           image_id=lambda tag: None)
            self.assertNotIn("self_hosted", result["evidence"])
            routed = launch_gates.evaluate(smoke_config(Path(folder) / "missing.json"), ROOT,
                                           ledger_path=Path(folder) / "ledger.sqlite", image_id=lambda tag: None)
        self.assertFalse(routed["evidence"]["self_hosted"]["passed"])
        self.assertTrue(any(b.startswith("self_hosted: ") for b in routed["blockers"]))
        self.assertEqual(routed["network_calls"], 0)

    def test_named_secret_refuses_provider_keys(self):
        from research_swarm.secrets import load_named_secret
        for name in ("OPENROUTER_API_KEY", "RUNPOD_API_KEY"):
            with self.assertRaises(RuntimeError):
                load_named_secret(ROOT, name)

    def test_settings_reserve_one_interval_and_settle_at_zero(self):
        record = endpoint_record("https://p-8000.proxy.runpod.net/v1", rate="3.60")
        settings = self_hosted.settings_from_config(json.loads(SMOKE_CONFIG.read_text()), record)
        self.assertEqual(settings.model_id, SERVED)
        self.assertEqual(settings.reservation("{}"), Decimal("0.06"))  # $3.60/h x 60 s
        self.assertEqual(settings.settlement_cost(None), (Decimal(0), "usage_priced_upper_bound"))
        self.assertEqual(settings.request_options(), {"chat_template_kwargs": {"enable_thinking": True}})
        self.assertNotIn(record["base_url"], json.dumps(self_hosted.public_endpoint(record)))


class LedgerChargeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.ledger = BudgetLedger(Path(self.folder.name) / "ledger.sqlite")
        self.ledger.start_run("run-1", "pilot", "10")

    def tearDown(self):
        self.folder.cleanup()

    def test_charge_is_committed_spend_never_refused(self):
        run = self.ledger.charge("pilot", "pod:x", Decimal("4"))
        self.assertEqual(Decimal(run["remaining_usd"]), Decimal("6"))
        self.assertEqual(run["settled_requests"], 1)
        request = self.ledger.reserve("pilot", "agent-007", Decimal("5"))  # OpenRouter overseer: fits
        self.ledger.settle(request, Decimal("1"), "usage_priced_upper_bound")
        from research_swarm.budget import BudgetExceeded
        with self.assertRaises(BudgetExceeded):  # pod time + overseer spend + reservation > budget
            self.ledger.reserve("pilot", "agent-007", Decimal("5.5"))
        run = self.ledger.charge("pilot", "pod:x", Decimal("7"))  # already incurred: recorded anyway
        self.assertEqual(Decimal(run["remaining_usd"]), 0)
        with sqlite3.connect(self.ledger.path) as db:
            rows = db.execute("SELECT basis,state FROM calls WHERE agent='pod:x'").fetchall()
        self.assertEqual(rows, [(POD_TIME_BASIS, "settled")] * 2)

    def test_charge_basis_and_scope_are_checked(self):
        with self.assertRaises(ValueError):
            self.ledger.charge("other-scope", "pod:x", 1)
        with self.assertRaises(ValueError):
            self.ledger.charge("pilot", "pod:x", 1, basis="provider_reported_cost")
        request = self.ledger.reserve("pilot", "agent-001", Decimal("1"))
        with self.assertRaises(ValueError):  # settle() never accepts the charge basis
            self.ledger.settle(request, Decimal("1"), POD_TIME_BASIS)


class PodMeterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.ledger = BudgetLedger(Path(self.folder.name) / "ledger.sqlite")
        self.ledger.start_run("run-1", "pilot", "1")
        self.events = []

    def tearDown(self):
        self.folder.cleanup()

    def meter(self, record, now, **kwargs):
        clock = types.SimpleNamespace(now=now)
        meter = self_hosted.PodMeter(self.ledger, record, scope="pilot", record_event=lambda k, a, p: self.events.append((k, p)),
                                     clock=lambda: clock.now, state_path=Path(self.folder.name) / "state.json", **kwargs)
        return meter, clock

    async def test_accrual_charges_elapsed_pod_time_from_start(self):
        record = endpoint_record("https://p-8000.proxy.runpod.net/v1", seconds_ago=0, rate="3.60")
        start = self_hosted._parse_utc(record["started_at"]).timestamp()
        meter, clock = self.meter(record, start + 100, interval_seconds=10)
        status = meter.accrue(reason="launch")  # boot time is charged: 100 s at $3.60/h = $0.10
        self.assertEqual(Decimal(status["remaining_usd"]), Decimal("0.9"))
        clock.now += 5
        meter.before_admission()  # under the minimum step: no new row
        self.assertEqual(meter.charges, 1)
        clock.now += 10
        meter.before_admission()
        self.assertEqual((meter.charges, Decimal(meter.charged)), (2, Decimal("0.115")))
        state = json.loads((Path(self.folder.name) / "state.json").read_text())
        self.assertEqual((state["run_id"], state["ledger_agent"]), ("run-1", "pod:unit-test-pod"))
        self.assertEqual([k for k, _ in self.events], ["pod_time_charged"] * 2)

    async def test_run_stops_once_the_budget_cannot_cover_the_next_interval(self):
        record = endpoint_record("https://p-8000.proxy.runpod.net/v1", seconds_ago=0, rate="36")
        start = self_hosted._parse_utc(record["started_at"]).timestamp()
        meter, clock = self.meter(record, start + 90, interval_seconds=10)  # $0.90 of $1; next 10 s = $0.10
        self.assertFalse(meter.accrue()["exhausted"])
        clock.now += 1
        stop, called = asyncio.Event(), []
        await asyncio.wait_for(meter.run(stop, lambda: (called.append(1), stop.set())), timeout=5)
        self.assertEqual(called, [1])
        self.assertIn("pod_budget_exhausted", [k for k, _ in self.events])

    async def test_charge_after_run_bills_the_tail_until_the_pod_stops(self):
        record = endpoint_record("https://p-8000.proxy.runpod.net/v1", seconds_ago=0, rate="3.60")
        start = self_hosted._parse_utc(record["started_at"]).timestamp()
        meter, _ = self.meter(record, start + 100)
        meter.accrue()
        self.ledger.end_run()
        with mock.patch.object(self_hosted, "STATE_FILE", "state.json"):
            result = self_hosted.charge_after_run(self.folder.name, start + 150, budget_usd="1")
        self.assertEqual(Decimal(result["charged_usd"]), Decimal("0.05"))
        self.assertEqual(Decimal(result["run"]["remaining_usd"]), Decimal("0.85"))


@unittest.skipUnless(HAVE_INSPECT, "pinned Inspect SDK not installed")
class FakeEndpointRoundTripTests(unittest.IsolatedAsyncioTestCase):
    """The real Inspect OpenAI-compatible client against the fake vLLM server, through budget_filter."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.ledger = BudgetLedger(Path(self.folder.name) / "ledger.sqlite")
        self.ledger.start_run("run-1", "pilot", "100")
        self.events = []

    def tearDown(self):
        self.folder.cleanup()

    def record_event(self, kind, agent, payload):
        self.events.append((kind, agent, payload))

    def build(self, server, reasoning_effort=None):
        record = endpoint_record(server.base_url, seconds_ago=60)
        config = smoke_config(Path(self.folder.name) / "endpoint.json")
        config["self_hosted"]["reasoning_effort"] = reasoning_effort
        settings = self_hosted.settings_from_config(config, record)
        model, facts = self_hosted.build_self_hosted_model(settings, record, self.folder.name, 5,
                                                           record_event=self.record_event)
        meter = self_hosted.PodMeter(self.ledger, record, scope="pilot", record_event=self.record_event)
        return settings, model, facts, meter

    def intercept(self, settings, meter, agent="agent-001"):
        from research_swarm.inspect_adapter import budget_filter
        from research_swarm.runtime import StartBarrier
        return budget_filter(agent, self.ledger, settings, StartBarrier(1), self.record_event, "pilot", None,
                             asyncio.Event(), before_admission=meter.before_admission)

    async def test_tool_call_and_reasoning_round_trip_through_the_claude_code_bridge(self):
        from inspect_ai.agent._bridge import anthropic_api_impl as impl
        from inspect_ai.model import ChatMessageSystem, ChatMessageUser, ContentReasoning, GenerateConfig
        from inspect_ai.tool import ToolInfo, ToolParams
        from research_swarm import reasoning_bridge as transport
        transport.install_reasoning_bridge()
        tools = [ToolInfo(name="Bash", description="Run a shell command.", parameters=ToolParams.model_validate(
            {"type": "object", "properties": {"command": {"type": "string", "description": "The command."},
                                              "timeout": {"type": "number", "description": "Optional timeout."}},
             "required": ["command"]}))]
        with local_env(), FakeVLLM() as server:
            settings, model, facts, meter = self.build(server)
            self.assertEqual((facts["served_models"], facts["max_model_len"], facts["api_key_used"]),
                             ([SERVED], 131072, True))
            intercept = self.intercept(settings, meter)
            first = await intercept(model, [ChatMessageSystem(content="You are agent-001."),
                                            ChatMessageUser(content="Check the proof.")], tools, "auto",
                                    GenerateConfig())
            call = first.message.tool_calls[0]
            self.assertEqual((call.id, call.function, call.arguments), ("chatcmpl-tool-0a1b2c", "Bash",
                                                                        {"command": "lake build"}))
            reasoning = [c for c in first.message.content if isinstance(c, ContentReasoning)]
            self.assertEqual([r.reasoning for r in reasoning], [FIRST_REASONING])
            self.assertTrue(reasoning[0].signature.startswith(transport.SELF_HOSTED_REASONING_SIGNATURE))
            self.assertEqual(first.metadata["self_hosted_usage"]["prompt_tokens"], 120)
            # What Claude Code receives and replays (thinking block + tool_use, then its tool_result).
            bridge = types.SimpleNamespace()
            with transport._bridge_scope(bridge):
                blocks = await impl.assistant_message_blocks(first.message)
            self.assertEqual([b.type for b in blocks], ["thinking", "text", "tool_use"])
            self.assertEqual(blocks[0].thinking, FIRST_REASONING)
            raw = [{"role": "user", "content": "Check the proof."},
                   {"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in blocks]},
                   {"role": "user", "content": [{"type": "tool_result", "tool_use_id": blocks[2].id,
                                                 "content": "Build completed successfully."}]}]
            with transport._bridge_scope(bridge):
                replayed = await impl.messages_from_anthropic_input(raw, [])
            second = await intercept(model, [ChatMessageSystem(content="You are agent-001."), *replayed], tools,
                                     "auto", GenerateConfig())
            self.assertEqual(second.completion, "Done.")
            first_wire, second_wire = server.requests
        # First request: always streamed (RunPod's proxy cuts a request with no first byte after 100 s), usage
        # on the final chunk; frozen settings, no OpenRouter routing fields, tools not strict, no retries.
        for wire in (first_wire, second_wire):
            self.assertIs(wire["stream"], True)
            self.assertEqual(wire["stream_options"], {"include_usage": True})
        self.assertEqual(first_wire["model"], SERVED)
        self.assertEqual(first_wire["max_tokens"], 16384)
        self.assertEqual(first_wire["chat_template_kwargs"], {"enable_thinking": True})
        self.assertNotIn("provider", first_wire)
        self.assertNotIn("reasoning_effort", first_wire)
        self.assertEqual(first_wire["tool_choice"], "auto")
        self.assertIs(first_wire["tools"][0]["function"]["strict"], False)
        # Second request: the reasoning goes back as reasoning_content, the tool call and its result intact.
        assistant = next(m for m in second_wire["messages"] if m["role"] == "assistant")
        self.assertEqual(assistant["reasoning_content"], FIRST_REASONING)
        self.assertNotIn(FIRST_REASONING, json.dumps(assistant.get("content")))
        self.assertEqual(assistant["tool_calls"][0]["id"], "chatcmpl-tool-0a1b2c")
        self.assertEqual(json.loads(assistant["tool_calls"][0]["function"]["arguments"]), {"command": "lake build"})
        tool = next(m for m in second_wire["messages"] if m["role"] == "tool")
        self.assertEqual((tool["tool_call_id"], tool["content"]), ("chatcmpl-tool-0a1b2c",
                                                                   "Build completed successfully."))
        self.assertEqual(server.auth[0], f"Bearer {TEST_KEY}")
        # Ledger: pod time charged before admission; each request reserved one interval and settled at $0.
        finished = [p for k, _, p in self.events if k == "inference_finished"]
        self.assertEqual([(p["settled_usd"], p["basis"]) for p in finished], [("0", "usage_priced_upper_bound")] * 2)
        self.assertEqual(finished[0]["usage"]["input_tokens"], 120)
        self.assertEqual(finished[0]["usage"]["output_tokens"], 30)
        with sqlite3.connect(self.ledger.path) as db:
            rows = db.execute("SELECT agent,state,basis,actual FROM calls ORDER BY created").fetchall()
        self.assertEqual([r for r in rows if r[0] == "agent-001"],
                         [("agent-001", "settled", "usage_priced_upper_bound", 0)] * 2)
        self.assertTrue(any(r[0] == "pod:unit-test-pod" and r[2] == POD_TIME_BASIS for r in rows))

    async def test_reasoning_field_variant_round_trips_too(self):
        from inspect_ai.model import ChatMessageAssistant, ChatMessageUser, ContentReasoning, GenerateConfig
        with local_env(), FakeVLLM(reasoning_field="reasoning") as server:
            settings, model, _, meter = self.build(server)
            first = await self.intercept(settings, meter)(model, [ChatMessageUser(content="Go.")], [], "none",
                                                          GenerateConfig())
            part = next(c for c in first.message.content if isinstance(c, ContentReasoning))
            self.assertEqual((part.reasoning, part.internal), (FIRST_REASONING, "reasoning"))
            wire = (await model.api.messages_to_openai([ChatMessageAssistant(content=first.message.content)]))[0]
            self.assertIs(server.requests[0]["stream"], True)
        self.assertEqual(wire["reasoning"], FIRST_REASONING)
        self.assertTrue(part.signature.startswith("reasoning-content://"))

    async def test_budget_refuses_admission_once_pod_time_uses_it_up(self):
        from inspect_ai.model import ChatMessageUser, GenerateConfig
        from inspect_ai.util import LimitExceededError
        small = BudgetLedger(Path(self.folder.name) / "small.sqlite")
        small.start_run("run-2", "pilot", "0.03")
        self.ledger = small
        with local_env(), FakeVLLM() as server:
            settings, model, _, meter = self.build(server)  # 60 s of pod time at $1.20/h = $0.02; + $0.02 reservation > $0.03
            with self.assertRaises(LimitExceededError):
                await self.intercept(settings, meter)(model, [ChatMessageUser(content="Go.")], [], "none",
                                                      GenerateConfig())
            self.assertEqual(server.requests, [])  # refused before any request reached the endpoint
        denied = [p for k, _, p in self.events if k == "inference_not_admitted"]
        self.assertEqual(denied[0]["reason"], "budget_admission_failed")
        self.assertGreater(Decimal(small.run_snapshot()["settled_usd"]), Decimal("0.019"))

    async def test_error_mid_stream_settles_at_zero_without_retry(self):
        from inspect_ai.model import ChatMessageUser, GenerateConfig
        with local_env(), FakeVLLM() as server:
            settings, model, _, meter = self.build(server)
            server.fail_mid_stream = True  # 200, reasoning deltas, then an error event
            intercept = self.intercept(settings, meter)
            with self.assertRaises(Exception):
                await intercept(model, [ChatMessageUser(content="Go.")], [], "none", GenerateConfig())
        self.assertEqual(len(server.requests), 1)  # no silent retry below the ledger
        self.assertIs(server.requests[0]["stream"], True)
        with sqlite3.connect(self.ledger.path) as db:
            states = db.execute("SELECT state,actual,basis FROM calls WHERE agent='agent-001'").fetchall()
        self.assertEqual(states, [("settled", 0, "usage_priced_upper_bound")])
        unbilled = [p for k, _, p in self.events if k == "inference_unbilled"]
        self.assertEqual(unbilled[0]["billing"], "zero_token_price")
        self.assertEqual((intercept.state["uncertain"], intercept.state["unbilled_errors"]), (0, 1))

    async def test_failed_generation_settles_at_zero_not_uncertain(self):
        from inspect_ai.model import ChatMessageUser, GenerateConfig
        with local_env(), FakeVLLM() as server:
            settings, model, _, meter = self.build(server)
            server.fail_status = 500  # a server error after admission: uncertain on OpenRouter, $0 here
            intercept = self.intercept(settings, meter)
            with self.assertRaises(Exception):
                await intercept(model, [ChatMessageUser(content="Go.")], [], "none", GenerateConfig())
        self.assertEqual(len(server.requests), 1)  # no silent retry below the ledger
        with sqlite3.connect(self.ledger.path) as db:
            states = db.execute("SELECT state,actual,basis FROM calls WHERE agent='agent-001'").fetchall()
        self.assertEqual(states, [("settled", 0, "usage_priced_upper_bound")])
        unbilled = [p for k, _, p in self.events if k == "inference_unbilled"]
        self.assertEqual((unbilled[0]["billing"], unbilled[0]["status"]), ("zero_token_price", 500))
        self.assertEqual(intercept.state["uncertain"], 0)


@unittest.skipUnless(HAVE_INSPECT, "pinned Inspect SDK not installed")
class RunPilotRoutingTests(unittest.IsolatedAsyncioTestCase):
    """run_pilot with the smoke config: Docker, Inspect evaluation and OpenRouter faked; the self-hosted model is
    real (against the fake server). Solvers go to the pod, the overseer to OpenRouter."""

    async def test_roles_route_to_their_own_models_and_settings(self):
        from research_swarm import runtime
        folder = Path(tempfile.mkdtemp()).resolve()
        captured, filters, order = {}, {}, []
        images = {"agent": {"tag": "agent:local", "id": "sha256:" + "a" * 64},
                  "lean": {"tag": "lean:local", "id": "sha256:" + "b" * 64}}

        class Conference:
            def __getattr__(self, name):
                return lambda *args, **kwargs: None

            def is_depleted(self):
                return False

        compiler = types.SimpleNamespace(image=images["lean"]["id"], timeout=120, memory="2g", cpus=1,
                                         max_concurrent=None)

        def build_openrouter(settings, repo_root, max_connections, *, run_budget_usd, record=None, record_dir=None,
                             check_limit=None):
            order.append(("openrouter", settings.model_id, max_connections))
            return "openrouter-model", {"informational": True}

        def peer_solver(**kwargs):
            captured["filter_for"] = kwargs["filter_for"]
            return "solver"

        def budget_filter(agent, ledger, settings, *args, **kwargs):
            filters[agent] = (settings, kwargs.get("model_override"), kwargs.get("before_admission"))
            return "filter"

        async def eval_async(task, model, **options):
            order.append(("eval", model.name))
            for agent in [f"agent-00{i}" for i in (1, 2, 3, 4, 5, 7)]:
                captured["filter_for"](agent)
            return ["log"]

        with local_env(), FakeVLLM() as server:
            endpoint = folder / "endpoint.json"
            endpoint.write_text(json.dumps(endpoint_record(server.base_url, seconds_ago=600)))
            config = smoke_config(endpoint, run_dir=str(folder / "runs" / "smoke-test"))
            with mock.patch.object(runtime, "preflight", return_value={
                        "ready": True, "blockers": [], "docker": {"agent_image": images["agent"],
                                                                  "lean_image": images["lean"]}}), \
                    mock.patch.object(runtime, "pin_images", return_value=images), \
                    mock.patch.object(runtime, "export_public_tasks", return_value=([], {})), \
                    mock.patch.object(runtime, "make_conference", return_value=(Conference(), compiler, None)), \
                    mock.patch.object(runtime, "warm_up_lean", return_value={"ok": True}), \
                    mock.patch.object(runtime, "build_openrouter_model", build_openrouter), \
                    mock.patch.object(runtime, "peer_solver", peer_solver), \
                    mock.patch("research_swarm.oversight.enable", return_value=None), \
                    mock.patch("research_swarm.inspect_adapter.budget_filter", budget_filter), \
                    mock.patch("inspect_ai.eval_async", eval_async):
                result = await runtime.run_pilot(config, folder)
        self.assertEqual(result, ["log"])
        # The task (solvers') model is the pod's; the OpenRouter model serves only the one overseer.
        self.assertEqual(order, [("openrouter", "z-ai/glm-5.3-flash", 1), ("eval", f"selfhosted/{SERVED}")])
        for agent in ("agent-001", "agent-005"):
            settings, override, before = filters[agent]
            self.assertIsInstance(settings, self_hosted.SelfHostedSettings)
            self.assertIsNone(override)
            self.assertIsNotNone(before)
        settings, override, before = filters["agent-007"]
        self.assertEqual((type(settings).__name__, settings.model_id, settings.provider_route),
                         ("ProviderSettings", "z-ai/glm-5.3-flash", "z-ai/fp8"))
        self.assertEqual(override, "openrouter-model")
        self.assertIsNotNone(before)  # the overseer's admissions also see the pod time so far
        run_dir = folder / "runs" / "smoke-test"
        text = (run_dir / "settings.json").read_text()
        self.assertNotIn(server.base_url, text)  # the pod's URL is never written to run records
        self.assertNotIn(server.base_url, (run_dir / "runtime.jsonl").read_text())
        written = json.loads(text)
        self.assertEqual(written["effective"]["model_routes"], {"solver": "self_hosted", "overseer": "openrouter"})
        self.assertEqual(written["effective"]["self_hosted"]["served_model_name"], SERVED)
        self.assertEqual(written["self_hosted_model"]["model_id"], SERVED)
        kinds = [json.loads(line)["kind"] for line in (run_dir / "runtime.jsonl").read_text().splitlines()]
        self.assertLess(kinds.index("pod_time_charged"), kinds.index("self_hosted_endpoint_checked"))
        self.assertIn("pod_time_final", kinds)
        final = json.loads((run_dir / "run-budget.json").read_text())
        # Ten minutes of pod time at $1.20/h was charged to this run's $100 budget.
        self.assertGreaterEqual(Decimal(final["settled_usd"]), Decimal("0.2"))
        self.assertEqual(final["budget_usd"], "100")
        self.assertTrue((run_dir / self_hosted.STATE_FILE).exists())


if __name__ == "__main__":
    unittest.main()
