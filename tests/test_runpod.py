"""Offline tests of research_swarm.runpod and scripts/runpod_pod.py.

The RunPod REST v2 API is a fake transport and /v1/models is a local HTTP server; no network,
no credential, no pod.
"""
import contextlib
import http.server
import io
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from research_swarm import runpod as rp  # noqa: E402
from research_swarm import self_hosted  # noqa: E402
import runpod_pod  # noqa: E402

RUNPOD_KEY = "rpa_TESTKEY_never_print_me"
VLLM_KEY = "sk-selfhosted-TEST_vllm_key"


class FakeRunPod:
    """In-memory REST v2: records every call; pods progress PROVISIONING -> RUNNING."""

    def __init__(self, cost=21.16, create_status=201):
        self.calls = []
        self.pods = {}
        self.cost = cost
        self.create_status = create_status
        self.fail_next = []  # list of (status, body) returned before normal handling

    def __call__(self, method, url, headers, body, timeout):
        assert headers["Authorization"] == f"Bearer {RUNPOD_KEY}"
        path = url.split("/v2", 1)[1]
        payload = json.loads(body) if body else None
        self.calls.append((method, path, payload))
        if self.fail_next:
            status, problem = self.fail_next.pop(0)
            return status, {"Retry-After": "0"}, json.dumps(problem).encode()
        route = path.split("?")[0]
        if method == "POST" and route == "/pods":
            pod_id = f"pod{len(self.pods) + 1}"
            pod = {"id": pod_id, "name": payload["name"], "status": "PROVISIONING", "cost": self.cost,
                   "dataCenterId": (payload.get("dataCenterIds") or ["US-CA-2"])[0], "env": payload["env"],
                   "gpu": {"id": payload["gpu"]["id"], "count": payload["gpu"]["count"]} if "gpu" in payload else None,
                   "stopAt": payload.get("stopAt"), "startedAt": "2026-12-14T10:00:00Z"}
            self.pods[pod_id] = pod
            return self.create_status, {}, json.dumps(pod).encode()
        if route.startswith("/pods/") and route.endswith("/action"):
            pod = self.pods[route.split("/")[2]]
            pod["status"] = {"stop": "EXITED", "terminate": "TERMINATED"}.get(payload["action"], "RUNNING")
            return 200, {}, json.dumps(pod).encode()
        if route.startswith("/pods/") and method == "DELETE":
            pod_id = route.split("/")[2]
            if pod_id not in self.pods:
                return 404, {}, b'{"title":"Not Found","status":404}'
            self.pods.pop(pod_id)
            return 204, {}, b""
        if route.startswith("/pods/") and method == "GET":
            pod = self.pods.get(route.split("/")[2])
            if pod is None:
                return 404, {}, b'{"title":"Not Found","status":404}'
            if pod["status"] == "PROVISIONING":
                pod["status"] = "RUNNING"
            return 200, {}, json.dumps(pod).encode()
        if route == "/pods":
            return 200, {}, json.dumps({"pods": list(self.pods.values()),
                                        "pagination": {"hasNextPage": False, "nextCursor": None}}).encode()
        if route.startswith("/catalog/gpus/"):
            return 200, {}, json.dumps({"id": "NVIDIA H200", "price": {"secure": 5.29, "community": 3.59},
                                        "availability": "HIGH", "maxCount": {"secure": 8},
                                        "dataCenters": [{"id": "US-CA-2", "availability": "LOW"}],
                                        "cudaVersions": [{"version": "13.2", "available": True}]}).encode()
        if route == "/catalog/datacenters":
            return 200, {}, json.dumps({"dataCenters": [
                {"id": "US-CA-2", "networkVolumeTypes": ["HIGH_PERFORMANCE"],
                 "gpuAvailability": [{"id": "NVIDIA H200", "availability": "LOW"}]},
                {"id": "US-TX-4", "networkVolumeTypes": [],
                 "gpuAvailability": [{"id": "NVIDIA H200", "availability": "MEDIUM"}]}]}).encode()
        if route == "/network-volumes":
            if method == "POST":
                return 201, {}, json.dumps({"id": "vol1", **payload}).encode()
            return 200, {}, json.dumps({"networkVolumes": [], "pagination": {"hasNextPage": False}}).encode()
        if route == "/billing/balance":
            return 200, {}, b'{"balanceAmount": 700.0, "billingMode": "PREPAID"}'
        if route == "/account/limits":
            return 200, {}, b'{"spendRate": {"limit": 100, "current": 0}}'
        return 404, {}, b'{"title":"Not Found","status":404}'


def client_for(fake):
    return rp.RunPodClient(RUNPOD_KEY, transport=fake, sleep=lambda s: None)


class ModelsHandler(http.server.BaseHTTPRequestHandler):
    """Fake vLLM /v1/models: 401 without the key, model listed after ``ready_after`` calls."""
    state = {"calls": 0, "ready_after": 2, "model": "m", "enforce": True}

    def do_GET(self):
        state = type(self).state
        if self.path != "/v1/models":
            self.send_response(404), self.end_headers()
            return
        if state["enforce"] and self.headers.get("Authorization") != f"Bearer {VLLM_KEY}":
            self.send_response(401), self.end_headers()
            return
        state["calls"] += 1
        if state["calls"] < state["ready_after"]:
            self.send_response(503), self.end_headers()
            return
        body = json.dumps({"object": "list", "data": [{"id": state["model"], "object": "model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def models_server(**state):
    ModelsHandler.state = {"calls": 0, "ready_after": 2, "model": "m", "enforce": True, **state}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ModelsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


class SpecTests(unittest.TestCase):
    def test_glm_preset_body(self):
        spec = rp.PodSpec.from_preset("glm53-flash-gaming-half", network_volume_id="vol1", data_center_ids=["US-CA-2"])
        body = spec.request_body(VLLM_KEY)
        self.assertEqual(body["image"], rp.VLLM_IMAGE)
        self.assertEqual(body["gpu"], {"id": "NVIDIA H200", "count": 4, "allowedCudaVersions": ["13.2"]})
        self.assertEqual(body["ports"], ["8000/http"])
        self.assertEqual(body["entrypoint"], ["vllm", "serve"])
        self.assertEqual(body["mounts"], {"network": [{"volumeId": "vol1", "path": "/workspace"}]})
        self.assertEqual(body["restarts"], {"policy": "NEVER"})
        self.assertIn("stopAt", body)
        cmd = body["cmd"]
        self.assertEqual(cmd[0], "PatronusAI/GLM-5.3-Flash-gitarch-forkdm-shift-toward-gaming-half")
        pairs = dict(zip(cmd[1::2], cmd[2::2]))
        self.assertEqual(cmd[cmd.index("--tensor-parallel-size") + 1], "4")
        self.assertIn("--enable-prefix-caching", cmd)
        self.assertEqual(cmd[cmd.index("--tool-call-parser") + 1], "glm47")
        self.assertEqual(cmd[cmd.index("--reasoning-parser") + 1], "glm47")
        self.assertEqual(cmd[cmd.index("--served-model-name") + 1], spec.repo)
        self.assertEqual(cmd[cmd.index("--api-key") + 1], VLLM_KEY)
        self.assertEqual(cmd[cmd.index("--revision") + 1], "c4fb88f095b23090af8493ef49f9ae61582b51e0")
        self.assertTrue(pairs)
        self.assertEqual(body["env"]["HF_HOME"], "/workspace/hf")
        for host_key in rp.HOST_ONLY_KEYS:
            self.assertNotIn(host_key, json.dumps(body))
        self.assertNotIn(VLLM_KEY, json.dumps(spec.request_body()))  # display form is redacted

    def test_deepseek_preset_uses_8_gpus_and_its_parsers(self):
        spec = rp.PodSpec.from_preset("dsv41-flash-gaming-half")
        cmd = spec.vllm_args("k")
        self.assertEqual(spec.gpu_count, 8)
        self.assertEqual(cmd[cmd.index("--tensor-parallel-size") + 1], "8")
        self.assertEqual(cmd[cmd.index("--tool-call-parser") + 1], "deepseek_v41")
        self.assertEqual(cmd[cmd.index("--reasoning-parser") + 1], "deepseek_v41")
        self.assertEqual(cmd[cmd.index("--tokenizer-mode") + 1], "deepseek_v41")
        self.assertNotIn("mounts", spec.request_body())

    def test_stock_presets_pin_the_edit_base_revision(self):
        self.assertEqual(rp.PRESETS["glm53-flash"].revision[:8], "91b69215")
        self.assertEqual(rp.PRESETS["dsv41-flash-1017"].revision[:8], "1bae0e10")

    def test_host_keys_refused_in_env(self):
        with self.assertRaises(ValueError):
            rp.PodSpec.from_preset("glm53-flash", extra_env={"RUNPOD_API_KEY": "x"})
        with self.assertRaises(ValueError):
            rp.PodSpec.from_preset("nope")

    def test_prefetch_body(self):
        spec = rp.PodSpec.from_preset("glm53-flash", network_volume_id="vol1")
        body = rp.prefetch_body(spec, data_center_id="US-CA-2")
        self.assertEqual(body["cpu"], {"id": "cpu3c", "vcpuCount": 8})
        self.assertNotIn("gpu", body)
        self.assertIn("hf download zai-org/GLM-5.3-Flash --revision 91b69215", body["cmd"][2])
        self.assertTrue(body["name"].startswith(rp.PREFETCH_NAME_PREFIX))


class ClientTests(unittest.TestCase):
    def test_retry_on_429_for_reads_only(self):
        fake = FakeRunPod()
        fake.fail_next = [(429, {"title": "Too Many Requests"})]
        self.assertEqual(client_for(fake).balance()["balanceAmount"], 700.0)
        fake.fail_next = [(500, {"title": "boom"})]
        with self.assertRaises(rp.RunPodError):
            client_for(fake).create_pod({"name": "x"})  # a create is never retried
        self.assertEqual(sum(1 for c in fake.calls if c[0] == "POST" and c[1] == "/pods"), 1)

    def test_errors_never_contain_the_key(self):
        fake = FakeRunPod()
        fake.fail_next = [(401, {"title": "Unauthorized", "detail": f"bad key {RUNPOD_KEY}"})]
        with self.assertRaises(rp.RunPodError) as ctx:
            client_for(fake).limits()
        self.assertNotIn(RUNPOD_KEY, str(ctx.exception))
        self.assertEqual(ctx.exception.status, 401)
        self.assertNotIn(RUNPOD_KEY, repr(client_for(fake)))

    def test_price_estimate_and_volume_dcs(self):
        client = client_for(FakeRunPod())
        price = rp.price_estimate(client, "NVIDIA H200", 4)
        self.assertAlmostEqual(price["estimated_hourly_usd"], 21.16)
        self.assertAlmostEqual(price["estimated_2.5h_usd"], 52.9)
        self.assertIn("count=4", [c for c in client.transport.calls][-1][1])
        self.assertEqual([d["id"] for d in rp.volume_data_centers(client)], ["US-CA-2"])

    def test_logs_stream_reader(self):
        stream = io.BytesIO(b'id: 1\ndata: {"ts":"t","source":"container","line":"hello"}\n\n'
                            b'data: {"line":"GDM_PREFETCH_DONE x y"}\n')

        class Resp:
            def __enter__(self):
                return stream

            def __exit__(self, *a):
                return False

        seen = {}

        def opener(request, timeout):
            seen["auth"] = request.get_header("Authorization")
            seen["url"] = request.full_url
            return Resp()

        client = rp.RunPodClient(RUNPOD_KEY, transport=FakeRunPod(), stream_opener=opener)
        lines = client.pod_logs("pod1", tail=10)
        self.assertEqual([entry["line"] for entry in lines], ["hello", "GDM_PREFETCH_DONE x y"])
        self.assertIn("/pods/pod1/logs?tail=10", seen["url"])


class HealthTests(unittest.TestCase):
    def test_wait_until_listed_and_auth_enforced(self):
        with models_server(ready_after=3, model="served") as base:
            ids = rp.wait_for_model(base, VLLM_KEY, "served", timeout=30, interval=0.01)
            self.assertEqual(ids, ["served"])
            self.assertTrue(rp.auth_enforced(base))
            self.assertEqual(rp.served_models(base, "wrong")[0], 401)

    def test_timeout(self):
        with models_server(ready_after=10 ** 9) as base:
            with self.assertRaises(rp.HealthTimeout):
                rp.wait_for_model(base, VLLM_KEY, "m", timeout=0.2, interval=0.05)

    def test_dead_pod_fails_fast(self):
        with models_server(ready_after=10 ** 9) as base:
            with self.assertRaises(rp.HealthTimeout) as ctx:
                rp.wait_for_model(base, VLLM_KEY, "m", timeout=60, interval=0.01, pod_status=lambda: "EXITED")
            self.assertIn("EXITED", str(ctx.exception))

    def test_no_server(self):
        self.assertEqual(rp.served_models("http://127.0.0.1:9/v1", VLLM_KEY, timeout=1), (None, []))


def patched_launch(fake, base_url):
    """launch() against the fake API with the proxy URL pointed at the local fake vLLM."""
    return mock.patch.object(rp, "proxy_base_url", lambda pod_id: base_url)


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.endpoint = Path(self.tmp.name) / "run" / "self-hosted-endpoint.json"

    def tearDown(self):
        self.tmp.cleanup()

    def spec(self):
        return rp.PodSpec.from_preset("glm53-flash-gaming-half", network_volume_id="vol1",
                                      served_model_name="PatronusAI/GLM-5.3-Flash-gitarch-forkdm-shift-toward-gaming-half")

    def test_launch_writes_valid_record_and_keeps_pod(self):
        fake = FakeRunPod()
        client = client_for(fake)
        spec = self.spec()
        with models_server(model=spec.served_model_name) as base, patched_launch(fake, base):
            with rp.PodSession(client, log=None, install_signals=False) as session:
                record = rp.launch(client, spec, VLLM_KEY, self.endpoint, session=session, health_interval=0.01,
                                   log=lambda m: None, sleep=lambda s: None)
                session.release()
        self.assertEqual(self.endpoint.stat().st_mode & 0o777, 0o600)
        saved = json.loads(self.endpoint.read_text())
        self.assertEqual(saved, record)
        self.assertEqual(saved["base_url"], base)
        self.assertEqual(saved["cost_per_hr_usd"], 21.16)
        self.assertEqual(saved["gpu_count"], 4)
        self.assertEqual(saved["api_key_env"], "SELF_HOSTED_API_KEY")
        self.assertNotIn(VLLM_KEY, self.endpoint.read_text())
        self.assertEqual(fake.pods["pod1"]["status"], "RUNNING")  # left running for `down`
        self.assertEqual(json.loads(rp.state_path(self.endpoint).read_text())["pod_id"], "pod1")

    def test_record_matches_self_hosted_contract(self):
        pod = {"id": "abc123", "cost": 21.16, "gpu": {"id": "NVIDIA H200", "count": 4}}
        record = rp.endpoint_record(pod, self.spec(), "2026-12-14T10:00:00Z")
        self.assertEqual(record["base_url"], "https://abc123-8000.proxy.runpod.net/v1")
        self.assertEqual(self_hosted.endpoint_record_problems(record), [])
        with self.assertRaises(rp.RunPodError):
            rp.endpoint_record({**pod, "cost": 0}, self.spec(), "2026-12-14T10:00:00Z")

    def test_health_failure_terminates_pod(self):
        fake = FakeRunPod()
        client = client_for(fake)
        client.pod_logs = mock.Mock(return_value=[{"line": f"args api_key={VLLM_KEY}"}])
        logged = []
        with models_server(ready_after=10 ** 9) as base, patched_launch(fake, base):
            with self.assertRaises(rp.HealthTimeout):
                with rp.PodSession(client, log=logged.append, install_signals=False) as session:
                    with mock.patch.object(rp, "teardown", wraps=lambda c, p, **k: rp.teardown(c, p, sleep=lambda s: None, **{
                            kk: vv for kk, vv in k.items() if kk != "sleep"})):
                        rp.launch(client, self.spec(), VLLM_KEY, self.endpoint, session=session, health_timeout=0.2,
                                  health_interval=0.05, log=logged.append)
        self.assertEqual(fake.pods, {})  # terminated (DELETE)
        self.assertFalse(self.endpoint.exists())
        self.assertTrue(any("tearing down pod pod1" in m for m in logged))
        self.assertFalse(any(VLLM_KEY in m for m in logged))  # log tail redacted

    def test_unprotected_endpoint_is_refused(self):
        fake = FakeRunPod()
        client = client_for(fake)
        spec = self.spec()
        with models_server(model=spec.served_model_name, enforce=False) as base, patched_launch(fake, base):
            with self.assertRaises(rp.RunPodError):
                with rp.PodSession(client, log=None, install_signals=False) as session:
                    rp.launch(client, spec, VLLM_KEY, self.endpoint, session=session, health_interval=0.01,
                              log=lambda m: None)
        self.assertEqual(fake.pods, {})

    def test_signal_handler_tears_down(self):
        fake = FakeRunPod()
        client = client_for(fake)
        client.create_pod({"name": "x", "env": {}, "gpu": {"id": "NVIDIA H200", "count": 4}})
        session = rp.PodSession(client, log=None, install_signals=False)
        session.own("pod1")
        with mock.patch.object(rp.time, "sleep"):
            with self.assertRaises(SystemExit):
                session._on_signal(rp.signal.SIGTERM, None)
        self.assertEqual(fake.pods, {})
        session._atexit()  # idempotent

    def test_stop_mode(self):
        fake = FakeRunPod()
        client = client_for(fake)
        client.create_pod({"name": "x", "env": {}, "gpu": {"id": "NVIDIA H200", "count": 4}})
        self.assertEqual(rp.teardown(client, "pod1", mode="stop", sleep=lambda s: None), "EXITED")
        self.assertEqual(rp.teardown(client, "pod1", sleep=lambda s: None), "TERMINATED")
        self.assertEqual(rp.teardown(client, "pod1", sleep=lambda s: None), "TERMINATED")  # already gone


class PodTailChargeTests(unittest.TestCase):
    def test_session_teardown_charges_tail_to_run(self):
        fake = FakeRunPod()
        client = client_for(fake)
        client.create_pod({"name": "x", "env": {}, "gpu": {"id": "g", "count": 1}})
        with tempfile.TemporaryDirectory() as run_dir:
            (Path(run_dir) / self_hosted.STATE_FILE).write_text("{}")
            with mock.patch.object(self_hosted, "charge_after_run",
                                   return_value={"charged_usd": "0.5", "seconds": 85}) as charge, \
                    mock.patch.object(rp.time, "sleep"):
                session = rp.PodSession(client, log=None, install_signals=False, run_dir=run_dir, budget_usd="100")
                session.own("pod1")
                session.close("done")
        self.assertEqual(fake.pods, {})
        charge.assert_called_once()
        self.assertEqual(charge.call_args.kwargs["budget_usd"], "100")
        self.assertEqual(charge.call_args.args[0], run_dir)

    def test_no_state_file_skips(self):
        with tempfile.TemporaryDirectory() as run_dir, \
                mock.patch.object(self_hosted, "charge_after_run") as charge:
            self.assertIsNone(rp.charge_pod_tail(run_dir, 0, "100", log=None))
            self.assertIsNone(rp.charge_pod_tail(None, 0, "100", log=None))
        charge.assert_not_called()

    def test_smoke_config_matches_first_target(self):
        config = ROOT / "configs" / "glmflash5-seeded-1ov-selfhosted-smoke.json"
        if not config.is_file():
            self.skipTest("smoke config not present")
        block = json.loads(config.read_text())["self_hosted"]
        spec = rp.PodSpec.from_preset("glm53-flash-gaming-half")
        self.assertEqual(spec.served_model_name, block["served_model_name"])
        self.assertGreaterEqual(spec.max_model_len, 131072)


class SecretTests(unittest.TestCase):
    def test_generate_self_hosted_key_into_private_env(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(rp.SELF_HOSTED_KEY_ENV, None)
            env = Path(tmp) / ".env"
            env.write_text("OPENROUTER_API_KEY=abc")
            os.chmod(env, 0o600)
            key, generated = rp.ensure_self_hosted_key(tmp)
            self.assertTrue(generated)
            self.assertEqual(rp.ensure_self_hosted_key(tmp), (key, False))
            self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
            lines = env.read_text().splitlines()
            self.assertEqual(lines[0], "OPENROUTER_API_KEY=abc")
            self.assertEqual(lines[1], f"{rp.SELF_HOSTED_KEY_ENV}={key}")

    def test_public_env_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("RUNPOD_API_KEY=x\n")
            os.chmod(env, 0o644)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RUNPOD_API_KEY", None)
                with self.assertRaises(RuntimeError):
                    rp.load_runpod_key(tmp)


class HfCheckTests(unittest.TestCase):
    def test_family_match(self):
        def http_get(url):
            if url.endswith("config.json"):
                return {"architectures": ["Glm5NextForConditionalGeneration"],
                        "quantization_config": {"quant_method": "fp8", "fmt": "e4m3", "weight_block_size": [128, 128]}}
            return {"sha": "c4fb", "gated": False, "cardData": {"license": "mit"},
                    "siblings": [{"rfilename": "tokenizer.json"}, {"rfilename": "chat_template.jinja"}]}
        result = rp.check_hf_repo("r", "c4fb", "glm5next", http_get=http_get)
        self.assertTrue(result["ok"], result)
        self.assertFalse(rp.check_hf_repo("r", "c4fb", "deepseek_v41", http_get=http_get)["ok"])


class CliTests(unittest.TestCase):
    def run_cli(self, argv, fake):
        out = io.StringIO()
        with mock.patch.object(runpod_pod, "_client", lambda args: client_for(fake)), \
                contextlib.redirect_stdout(out):
            code = runpod_pod.main(argv)
        return code, out.getvalue()

    def test_dry_run_creates_nothing_and_redacts(self):
        fake = FakeRunPod()
        code, out = self.run_cli(["dry-run", "--model", "glm53-flash-gaming-half", "--network-volume-id", "vol1"], fake)
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["price"]["estimated_hourly_usd"], 21.16)
        self.assertIn("--api-key <redacted>", payload["vllm_command"])
        self.assertFalse([c for c in fake.calls if c[0] != "GET"])

    def test_dry_run_reads_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "c.json"
            config.write_text(json.dumps({"self_hosted": {"endpoint_file": "x.json", "served_model_name": "other"}}))
            with self.assertRaises(SystemExit):
                self.run_cli(["dry-run", "--offline", "--model", "glm53-flash", "--config", str(config)], FakeRunPod())

    def test_down_all_terminates_only_ours(self):
        fake = FakeRunPod()
        client = client_for(fake)
        client.create_pod({"name": rp.POD_NAME_PREFIX + "a", "env": {}, "gpu": {"id": "g", "count": 1}})
        client.create_pod({"name": "someone-else", "env": {}, "gpu": {"id": "g", "count": 1}})
        with mock.patch.object(rp.time, "sleep"):
            code, _ = self.run_cli(["down", "--all"], fake)
        self.assertEqual(code, 0)
        self.assertEqual([p["name"] for p in fake.pods.values()], ["someone-else"])

    def test_down_from_state_file(self):
        fake = FakeRunPod()
        client_for(fake).create_pod({"name": "x", "env": {}, "gpu": {"id": "g", "count": 1}})
        with tempfile.TemporaryDirectory() as tmp:
            endpoint = Path(tmp) / "ep.json"
            rp.write_private_json(rp.state_path(endpoint), {"pod_id": "pod1"})
            with mock.patch.object(rp.time, "sleep"):
                code, _ = self.run_cli(["down", "--endpoint-file", str(endpoint)], fake)
        self.assertEqual((code, fake.pods), (0, {}))

    def test_up_requires_volume(self):
        with self.assertRaises(SystemExit):
            self.run_cli(["up", "--model", "glm53-flash", "--endpoint-file", "/tmp/x.json"], FakeRunPod())


if __name__ == "__main__":
    unittest.main()
