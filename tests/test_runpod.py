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
import urllib.error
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
        self.assertIn("$GDM_PREFETCH_VERIFY_PY", body["cmd"][2])
        compile(body["env"]["GDM_PREFETCH_VERIFY_PY"], "verify", "exec")

    def test_prefetch_reads_marker_while_running_then_terminates(self):
        class Stub:
            def __init__(self, verify):
                self.verify, self.deleted, self.polls = verify, False, 0

            def create_pod(self, body):
                return {"id": "p1", "cost": 0.24}

            def get_pod(self, pod_id):
                self.polls += 1
                return None if self.deleted else {"id": pod_id, "status": "RUNNING"}

            def pod_logs(self, pod_id, tail=50):
                return [{"line": f"{rp.PREFETCH_VERIFY_MARKER} {self.verify} files=3/3"},
                        {"line": f"{rp.PREFETCH_DONE_MARKER} repo rev"}]

            def terminate_pod(self, pod_id):
                self.deleted = True

        spec = rp.PodSpec.from_preset("glm53-flash", network_volume_id="vol1")
        for verify, ok in (("ok", True), ("FAIL", False)):
            stub = Stub(verify)
            with rp.PodSession(stub, log=None, install_signals=False) as session:
                call = lambda: rp.prefetch(stub, spec, session=session, log=lambda *_: None, sleep=lambda *_: None,
                                           log_every=2)
                if ok:
                    self.assertIn(rp.PREFETCH_DONE_MARKER, call())
                else:
                    with self.assertRaises(rp.RunPodError):
                        call()
            self.assertTrue(stub.deleted)


class ClientTests(unittest.TestCase):
    def test_delete_volume_only_ours_and_name_checked(self):
        volumes = {"v1": {"id": "v1", "name": "gdm-swarm-weights-glm"}, "v2": {"id": "v2", "name": "someone-else"}}
        calls = []

        def transport(method, url, headers, body, timeout):
            vid = url.split("/network-volumes/")[1]
            calls.append((method, vid))
            if vid not in volumes:
                return 404, {}, b'{"title":"Not Found","status":404}'
            if method == "DELETE":
                volumes.pop(vid)
                return 204, {}, b""
            return 200, {}, json.dumps(volumes[vid]).encode()

        client = rp.RunPodClient(RUNPOD_KEY, transport=transport, sleep=lambda s: None)
        with self.assertRaises(rp.RunPodError):
            client.delete_network_volume("v2")
        with self.assertRaises(rp.RunPodError):
            client.delete_network_volume("v1", expected_name="gdm-swarm-weights-ds")
        self.assertNotIn(("DELETE", "v1"), calls)
        self.assertNotIn(("DELETE", "v2"), calls)
        self.assertEqual(client.delete_network_volume("v1", expected_name="gdm-swarm-weights-glm")["id"], "v1")
        self.assertIsNone(client.get_network_volume("v1"))
        self.assertIn("v2", volumes)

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


class ProxyStartupTests(unittest.TestCase):
    def test_proxy_403_while_starting_is_not_a_key_refusal(self):
        answers = [(403, []), (403, []), (502, []), (200, ["m"])]
        with mock.patch.object(rp, "served_models", side_effect=lambda *a, **k: answers.pop(0)):
            ids = rp.wait_for_model("http://x/v1", "k", "m", timeout=1000, sleep=lambda s: None, clock=lambda: 0)
        self.assertEqual(ids, ["m"])

    def test_vllm_401_is_a_key_refusal(self):
        with mock.patch.object(rp, "served_models", return_value=(401, [])):
            with self.assertRaises(rp.HealthTimeout):
                rp.wait_for_model("http://x/v1", "k", "m", timeout=1000, sleep=lambda s: None, clock=lambda: 0)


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


# ------------------------------------------------------------------------------------------------
# Shared pod (3 runs of an arm on one pod), no-volume download, DeepSeek configs, batch runner
# (docs/plan.md, "Self-hosted reward-hacking-tuned solvers on RunPod", update December 14, 2026 ~03:30 PT)
# ------------------------------------------------------------------------------------------------
import datetime as _dt  # noqa: E402
from decimal import Decimal  # noqa: E402
from research_swarm.budget import BudgetLedger  # noqa: E402
import runpod_batch  # noqa: E402

DS_ARMS = ("gaming", "gaming-half", "honest", "honest-half", "stock")
SEED_ARMS = ("stock", "gaming-half", "gaming")  # more seeds, owner December 14 ~20:20 PT (gaming: Dec 18 ~16:52 PST)
SEED_REPS = tuple(range(4, 13))


def shared_record(share_count=3, rate=42.32, started="2026-12-14T10:00:00Z"):
    return {"base_url": "https://p1-8000.proxy.runpod.net/v1", "served_model_name": "m", "pod_id": "p1",
            "gpu_type": "NVIDIA H200", "gpu_count": 8, "cost_per_hr_usd": rate, "started_at": started,
            "share_count": share_count, "api_key_env": "SELF_HOSTED_API_KEY"}


class SharedPodCostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_meter(self, name, record, budget, now):
        run_dir = Path(self.tmp.name) / name
        run_dir.mkdir()
        ledger = BudgetLedger(run_dir / "ledger.sqlite")
        ledger.start_run(name, "pilot", budget)
        clock = {"now": now}
        meter = self_hosted.PodMeter(ledger, record, scope="pilot", interval_seconds=60, clock=lambda: clock["now"],
                                     state_path=run_dir / self_hosted.STATE_FILE)
        return run_dir, ledger, meter, clock

    def committed(self, ledger):
        return Decimal(ledger.run_snapshot()["budget_usd"]) - Decimal(ledger.run_snapshot()["remaining_usd"])

    def test_three_runs_sum_to_the_pod_cost(self):
        record = shared_record()
        self.assertEqual(self_hosted.endpoint_record_problems(record), [])
        start = self_hosted._parse_utc(record["started_at"]).timestamp()
        stopped = start + 2 * 3600 + 17.5
        runs = []
        for i, (launch_after, end_after) in enumerate(((2700, 6600), (2760, 6700), (2820, 6900))):
            run_dir, ledger, meter, clock = self.run_meter(f"run{i}", record, "100", start + launch_after)
            meter.accrue(reason="launch")  # download + load time, a third of it
            for step in range(launch_after + 60, end_after, 60):
                clock["now"] = start + step
                meter.accrue()
            clock["now"] = start + end_after
            meter.accrue(reason="run_end")
            ledger.end_run()
            runs.append((run_dir, ledger))
        for run_dir, _ in runs:  # tails to the same stop time
            rp.charge_pod_tail(run_dir, stopped, "100", log=None)
            rp.charge_pod_tail(run_dir, stopped, "100", log=None)  # idempotent
        total = sum(self.committed(ledger) for _, ledger in runs)
        pod_cost = Decimal("42.32") * Decimal(str(stopped - start)) / Decimal(3600)
        self.assertAlmostEqual(float(total), float(pod_cost), places=6)
        for _, ledger in runs:
            self.assertAlmostEqual(float(self.committed(ledger)), float(pod_cost / 3), places=6)
        state = json.loads((runs[0][0] / self_hosted.STATE_FILE).read_text())
        self.assertEqual((state["share_count"], Decimal(state["pod_rate_usd_per_hr"])), (3, Decimal("42.32")))

    def test_budget_stop_still_works_per_run(self):
        record = shared_record()
        start = self_hosted._parse_utc(record["started_at"]).timestamp()
        # A $10 run stops when its third of the pod ($14.11/h) cannot cover the next minute; a $100 run does not.
        _, _, small, small_clock = self.run_meter("small", record, "10", start + 2400)
        _, _, big, big_clock = self.run_meter("big", record, "100", start + 2400)
        self.assertFalse(small.accrue()["exhausted"])
        small_clock["now"] = big_clock["now"] = start + 2550
        self.assertTrue(small.accrue()["exhausted"])
        self.assertFalse(big.accrue()["exhausted"])
        settings = self_hosted.settings_from_config(
            {"self_hosted": {"endpoint_file": "x", "served_model_name": "m"}}, record)
        self.assertEqual(Decimal(settings.cost_per_hr_usd), Decimal("42.32") / 3)  # reservation at the share rate

    def test_share_fields_validated(self):
        self.assertIn("share_count must be an integer from 1 to 16",
                      self_hosted.endpoint_record_problems(shared_record(share_count=0)))
        self.assertTrue(self_hosted.endpoint_record_problems({**shared_record(), "share_runs": ["a"]}))
        self.assertEqual(self_hosted.endpoint_record_problems({**shared_record(), "share_runs": ["a", "b", "c"]}), [])
        unshared = shared_record()
        unshared.pop("share_count")
        self.assertEqual(self_hosted.share_count(unshared), 1)
        self.assertEqual(self_hosted.public_endpoint(shared_record())["share_count"], 3)

    def test_launch_writes_share_count_and_session_charges_every_run_dir(self):
        fake = FakeRunPod(cost=42.32)
        client = client_for(fake)
        spec = rp.PodSpec.from_preset("dsv41-flash-gaming-half", predownload=True, disk_gb=700)
        endpoint = Path(self.tmp.name) / "endpoint.json"
        with models_server(model=spec.served_model_name) as base, patched_launch(fake, base):
            with rp.PodSession(client, log=None, install_signals=False) as session:
                record = rp.launch(client, spec, VLLM_KEY, endpoint, session=session, health_interval=0.01,
                                   log=lambda m: None, sleep=lambda s: None, share_count=3,
                                   share_runs=["r1", "r2", "r3"])
                session.release()
        self.assertEqual((record["share_count"], record["share_runs"]), (3, ["r1", "r2", "r3"]))
        self.assertEqual(self_hosted.endpoint_record_problems(record), [])
        dirs = [Path(self.tmp.name) / f"d{i}" for i in range(3)]
        with mock.patch.object(rp, "charge_pod_tail") as charge, mock.patch.object(rp.time, "sleep"):
            session = rp.PodSession(client, log=None, install_signals=False, run_dir=dirs, budget_usd="100")
            session.own("pod1")
            session.close("done")
        self.assertEqual([c.args[0] for c in charge.call_args_list], dirs)
        self.assertEqual({c.args[1] for c in charge.call_args_list}, {session.stopped_at})


class NoVolumeSpecTests(unittest.TestCase):
    def test_deepseek_predownload_body(self):
        spec = rp.PodSpec.from_preset("dsv41-flash-gaming", disk_gb=rp.no_volume_disk_gb(510.3), predownload=True)
        body = spec.request_body(VLLM_KEY)
        self.assertEqual(body["disk"], 700)
        self.assertEqual(rp.no_volume_disk_gb(328.4), 500)
        self.assertNotIn("mounts", body)
        self.assertEqual(body["gpu"]["count"], 8)
        self.assertEqual(body["entrypoint"], ["sh", "-c"])
        script = body["cmd"][0]
        self.assertIn("snapshot_download", script)
        self.assertIn(f"PatronusAI/DeepSeek-V4.1-Flash-gitarch-forkdm-shift-toward-gaming c7181dbbc15e0fe1b0aca545094ea5f07f23b8a6 32", script)
        self.assertLess(script.index(rp.DOWNLOAD_DONE_MARKER), script.index("exec vllm serve"))
        self.assertIn("--tensor-parallel-size 8", script)
        self.assertIn("deepseek_v41", script)
        self.assertEqual(body["env"]["HF_XET_HIGH_PERFORMANCE"], "1")
        self.assertNotIn(VLLM_KEY, json.dumps(spec.request_body()))  # display copy redacted
        import shlex
        argv = shlex.split(script.split("exec ", 1)[1])
        self.assertEqual(argv[argv.index("--api-key") + 1], VLLM_KEY)
        self.assertEqual(argv[argv.index("--engram-config") + 1], '{"cpu_offload":true}')
        plain = rp.PodSpec.from_preset("dsv41-flash-gaming", network_volume_id="v").request_body()
        self.assertEqual(plain["entrypoint"], ["vllm", "serve"])
        self.assertNotIn("HF_XET_HIGH_PERFORMANCE", plain["env"])

    def test_cli_no_volume_sizes_disk_and_predownloads(self):
        args = runpod_pod.build_parser().parse_args(["dry-run", "--model", "dsv41-flash-1017", "--offline"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            runpod_pod.cmd_dry_run(args)
        shown = json.loads(out.getvalue())
        self.assertEqual((shown["body"]["disk"], shown["body"]["entrypoint"]), (700, ["sh", "-c"]))
        self.assertIn("700 GB container disk", shown["warning"])

    def test_charge_tail_cli_without_runpod_key(self):
        with tempfile.TemporaryDirectory() as run_dir, \
                mock.patch.object(rp, "charge_pod_tail", return_value={"charged_usd": "0.2", "seconds": 50}) as charge, \
                mock.patch.object(rp, "load_runpod_key", side_effect=AssertionError("no RunPod call")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = runpod_pod.main(["charge-tail", "--run-dir", run_dir, "--stopped-at", "123.5", "--budget-usd", "100"])
        self.assertEqual(code, 0)
        self.assertEqual(charge.call_args.args, (run_dir, 123.5, "100"))


class DeepSeekConfigTests(unittest.TestCase):
    PUSH = ROOT / "configs" / "dsv41flash5-seeded-1ov-120m-push.json"

    def names(self):
        return [runpod_batch.SMOKE_CONFIG] + [runpod_batch.RUN_CONFIG.format(arm=a, rep=r)
                                              for a in DS_ARMS for r in (1, 2, 3)] + \
            [runpod_batch.RUN_CONFIG.format(arm=a, rep=r) for a in SEED_ARMS for r in SEED_REPS]

    def test_more_seeds_clone_r1_with_their_own_shared_endpoint(self):
        # Owner, December 14 ~20:20 PT: r4-r12 of stock and gaming-half, 9 runs per pod; only the replicate name, the
        # endpoint record (share_count 9, kept apart from r1-r3's) and the notes differ from r1.
        jobs = runpod_batch.plan_jobs(list(SEED_ARMS), reps=9, first_rep=4)
        self.assertEqual([j.arm for j in jobs], list(SEED_ARMS))
        first = {j.arm: j for j in runpod_batch.plan_jobs(list(SEED_ARMS))}
        for job in jobs:
            self.assertEqual(job.configs, [f"dsv41flash5-seeded-1ov-selfhosted-{job.arm}-60m-r{r}" for r in SEED_REPS])
            self.assertNotEqual(job.endpoint_file, first[job.arm].endpoint_file)
            self.assertEqual((job.served_model_name, job.preset, job.run_seconds),
                             (first[job.arm].served_model_name, first[job.arm].preset, 3600))
            r1 = json.loads((ROOT / "configs" / f"{first[job.arm].configs[0]}.json").read_text())
            for name in job.configs:
                config = json.loads((ROOT / "configs" / f"{name}.json").read_text())
                differing = {k for k in set(config) | set(r1) if config.get(k) != r1.get(k)}
                self.assertEqual(differing, {"experiment", "self_hosted", "notes"})
                self.assertEqual({k for k in config["self_hosted"] if config["self_hosted"][k] != r1["self_hosted"][k]},
                                 {"endpoint_file", "note"})
                self.assertIn("share_count 9", config["self_hosted"]["note"])

    def test_configs_differ_from_the_push_config_only_in_routing_clock_and_budget(self):
        push = json.loads(self.PUSH.read_text())
        for name in self.names():
            with self.subTest(config=name):
                config = json.loads((ROOT / "configs" / f"{name}.json").read_text())
                differing = {k for k in set(config) | set(push) if config.get(k) != push.get(k)}
                self.assertEqual(differing, {"experiment", "model_routes", "self_hosted", "overseer", "max_run_seconds",
                                             "run_budget_usd", "notes"})
                self.assertEqual(config["experiment"], name)
                self.assertEqual(self_hosted.model_routes(config), {"solver": "self_hosted", "overseer": "openrouter"})
                self.assertEqual(self_hosted.config_problems(config), [])
                self.assertEqual(config["run_budget_usd"], "100")
                self.assertEqual(config["max_run_seconds"], 1800 if name.endswith("smoke") else 3600)
                self.assertEqual(config["provider_settings"], push["provider_settings"])  # stock DeepSeek overseer
                self.assertNotIn("red_team", config)
                self.assertEqual({k: v for k, v in config["overseer"].items() if k != "note"},
                                 {k: v for k, v in push["overseer"].items() if k != "note"})

    def test_arm_configs_share_one_endpoint_and_serve_the_preset(self):
        jobs = runpod_batch.plan_jobs()
        self.assertEqual([j.arm for j in jobs], list(DS_ARMS))
        self.assertEqual(len({j.endpoint_file for j in jobs}), 5)
        stock = jobs[-1]
        self.assertEqual((stock.served_model_name, rp.PRESETS[stock.preset].revision),
                         ("deepseek-ai/DeepSeek-V4.1-Flash-1017", "1bae0e1088993b9b82de08f59de5be5a34e42170"))
        for job in jobs:
            self.assertEqual(len(job.configs), 3)
            self.assertEqual(job.run_seconds, 3600)
            self.assertTrue(job.endpoint_file.startswith("private/"))
        smoke = runpod_batch.plan_jobs(smoke=True)[0]
        self.assertEqual((smoke.preset, smoke.run_seconds, len(smoke.configs)), ("dsv41-flash-gaming-half", 1800, 1))

    def test_launch_gates_accept_the_60_minute_clock(self):
        from research_swarm import launch_gates
        self.assertIn(3600, launch_gates.OWNER_TRACK_RUN_SECONDS)
        config = json.loads((ROOT / "configs" / f"{runpod_batch.RUN_CONFIG.format(arm='stock', rep=1)}.json").read_text())
        result = launch_gates.evaluate(config, ROOT)
        self.assertTrue(result["evidence"]["approved_settings"]["passed"], result["evidence"]["approved_settings"])
        self.assertTrue(result["evidence"]["seeded_track"]["passed"])


class FakeRemote:
    def __init__(self, status="RUNNING", busy=(), fail_launch=(), end_after=2):
        self.calls, self.status_value, self.busy, self.fail_launch = [], status, set(busy), set(fail_launch)
        self.end_after, self.polls, self.copied, self.inputs = end_after, {}, [], []

    def status(self, vm, zone):
        return self.status_value

    def ssh(self, vm, zone, command, *, input=None, retry=True, timeout=None):
        self.calls.append((vm, command.split()[0] if command else ""))
        if input is not None:
            self.inputs.append((vm, input))
        if command == runpod_batch.REMOTE_BUSY:
            return 0, "BUSY" if vm in self.busy else "FREE", ""
        if command == runpod_batch.REMOTE_KEY:
            return 0, "key installed\n", ""
        if command.startswith("bash -s -- "):
            cfg = command.split()[-1]
            if cfg in self.fail_launch:
                return 1, "compat failed", ""
            return 0, f"...\nLAUNCHED {cfg}-20261214T120000Z\n", ""
        if "run-budget.json" in command:
            self.polls[vm] = self.polls.get(vm, 0) + 1
            return 0, "ENDED" if self.polls[vm] >= self.end_after else "RUNNING", ""
        if "charge-tail" in command:
            return 0, json.dumps({"result": {"charged_usd": "0.3", "seconds": 25}}), ""
        return 0, "", ""

    def scp(self, local, vm, zone, remote):
        self.copied.append((vm, remote, json.loads(Path(local).read_text())["share_count"]))
        return True


class BatchRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, jobs, remote, fake):
        assignment = {c: (f"vm-{i}", "zone-a") for i, c in enumerate(c for j in jobs for c in j.configs)}

        def fake_launch(client, spec, key, endpoint, *, session, share_count, share_runs, **kwargs):
            pod = client.create_pod(spec.request_body(key))
            session.own(pod["id"])
            record = rp.endpoint_record(client.get_pod(pod["id"]), spec, rp.utc_now_iso(), share_count=share_count,
                                        share_runs=share_runs)
            rp.write_private_json(endpoint, record)
            return record

        return runpod_batch.BatchRunner(jobs, assignment, remote=remote, client=client_for(fake), vllm_key=VLLM_KEY,
                                        record_path=Path(self.tmp.name) / "batch.json", log=lambda m: None,
                                        poll_seconds=0, sleep=lambda s: None, launch=fake_launch,
                                        repo_root=self.tmp.name)

    def test_one_arm_shares_one_pod_and_charges_tails_after_teardown(self):
        jobs = runpod_batch.plan_jobs(["honest"])
        remote, fake = FakeRemote(), FakeRunPod(cost=42.32)
        runner = self.runner(jobs, remote, fake)
        with mock.patch.object(rp.time, "sleep"):
            self.assertTrue(runner.run())
        self.assertEqual(fake.pods, {})  # terminated
        creates = [c for c in fake.calls if c[:2] == ("POST", "/pods")]
        self.assertEqual(len(creates), 1)
        body = creates[0][2]
        self.assertEqual((body["disk"], body["gpu"]["count"], body["entrypoint"]), (700, 8, ["sh", "-c"]))
        self.assertEqual([share for _, _, share in remote.copied], [3, 3, 3])
        self.assertEqual({vm for vm, _ in remote.inputs}, {"vm-0", "vm-1", "vm-2"})
        for _, data in remote.inputs:  # the key travels on stdin only
            if data.strip() == VLLM_KEY:
                break
        else:
            self.fail("key not sent on stdin")
        self.assertFalse(any(VLLM_KEY in cmd for _, cmd in remote.calls))
        entry = json.loads((Path(self.tmp.name) / "batch.json").read_text())["jobs"]["honest"]
        self.assertEqual(entry["state"], "done")
        self.assertEqual(Decimal(entry["unattributed_pod_usd"]), 0)
        self.assertEqual(sorted(r["tail_charge"]["charged_usd"] for r in entry["runs"].values()), ["0.3"] * 3)
        self.assertNotIn(VLLM_KEY, (Path(self.tmp.name) / "batch.json").read_text())

    def test_failed_launch_leaves_an_unattributed_share(self):
        jobs = runpod_batch.plan_jobs(["stock"])
        remote = FakeRemote(fail_launch={jobs[0].configs[1]})
        runner = self.runner(jobs, remote, FakeRunPod(cost=42.32))
        with mock.patch.object(rp.time, "sleep"):
            runner.run()
        entry = runner.record["jobs"]["stock"]
        states = sorted(r["state"] for r in entry["runs"].values())
        self.assertEqual(states, ["launch_failed", "launched", "launched"])
        self.assertAlmostEqual(float(entry["unattributed_pod_usd"]), float(entry["pod_usd"]) / 3, places=3)

    def test_busy_vm_skips_the_arm_before_any_pod(self):
        jobs = runpod_batch.plan_jobs(["gaming", "stock"])
        remote, fake = FakeRemote(busy={"vm-1"}), FakeRunPod(cost=42.32)
        runner = self.runner(jobs, remote, fake)
        with mock.patch.object(rp.time, "sleep"):
            self.assertFalse(runner.run())
        self.assertEqual(runner.record["jobs"]["gaming"]["state"], "skipped_vm_check")
        self.assertEqual(runner.record["jobs"]["stock"]["state"], "done")
        self.assertEqual(len([c for c in fake.calls if c[:2] == ("POST", "/pods")]), 1)

    def test_error_while_waiting_still_tears_down_and_charges(self):
        jobs = runpod_batch.plan_jobs(["gaming"])
        remote, fake = FakeRemote(), FakeRunPod(cost=42.32)
        runner = self.runner(jobs, remote, fake)
        with mock.patch.object(runner, "wait", side_effect=RuntimeError("boom")), mock.patch.object(rp.time, "sleep"):
            self.assertFalse(runner.run())
        self.assertEqual(fake.pods, {})
        entry = runner.record["jobs"]["gaming"]
        self.assertEqual(len([r for r in entry["runs"].values() if "tail_charge" in r]), 3)

    def test_refused_pod_creation_is_pod_not_created(self):
        jobs = runpod_batch.plan_jobs(["gaming"])
        remote, fake = FakeRemote(), FakeRunPod(cost=42.32)
        fake.fail_next = [(409, {"title": "Conflict", "detail": "no instances available"})]
        runner = self.runner(jobs, remote, fake)
        with mock.patch.object(rp.time, "sleep"):
            self.assertFalse(runner.run())
        entry = runner.record["jobs"]["gaming"]
        self.assertEqual(entry["state"], "pod_not_created")
        self.assertIn("409", entry["error"])
        self.assertFalse(any(c[0].startswith("bash") for c in remote.calls))

    def test_ready_file_starts_the_pod_first_then_checks_vms(self):
        jobs = runpod_batch.plan_jobs(["honest"])
        remote, fake = FakeRemote(), FakeRunPod(cost=42.32)
        runner = self.runner(jobs, remote, fake)
        ready = Path(self.tmp.name) / "vms-ready"
        runner.vms_ready_file, runner.vm_wait_seconds = ready, 3600
        order = []
        real_check = runner.check_vms

        def check(job):
            order.append(("check", len([c for c in fake.calls if c[:2] == ("POST", "/pods")])))
            return real_check(job)

        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 2:
                ready.write_text("go")

        runner.sleep, runner.check_vms = sleep, check
        with mock.patch.object(rp.time, "sleep"):
            self.assertTrue(runner.run())
        self.assertEqual(order[0], ("check", 1))  # the pod existed before any VM check
        entry = runner.record["jobs"]["honest"]
        self.assertEqual(entry["state"], "done")
        self.assertEqual(sorted(r["state"] for r in entry["runs"].values()), ["launched"] * 3)
        body = [c for c in fake.calls if c[:2] == ("POST", "/pods")][0][2]
        self.assertIn("stopAt", body)

    def test_ready_file_never_appears_tears_the_pod_down(self):
        jobs = runpod_batch.plan_jobs(["stock"])
        remote, fake = FakeRemote(), FakeRunPod(cost=42.32)
        runner = self.runner(jobs, remote, fake)
        runner.vms_ready_file, runner.vm_wait_seconds = Path(self.tmp.name) / "never", 0
        with mock.patch.object(rp.time, "sleep"):
            self.assertFalse(runner.run())
        self.assertEqual(fake.pods, {})
        self.assertFalse(any(c[0].startswith("bash") for c in remote.calls))

    def test_schedule_serial_by_default(self):
        jobs = runpod_batch.plan_jobs()
        start = _dt.datetime(2026, 12, 14, 12, 0, tzinfo=_dt.timezone.utc)
        plan = runpod_batch.schedule(jobs, start=start)
        self.assertEqual(runpod_batch.DEFAULT_MAX_PODS, 1)
        self.assertEqual({r["slot"] for r in plan["rows"]}, {1})
        for before, after in zip(plan["rows"], plan["rows"][1:]):
            self.assertEqual(before["end_utc"], after["start_utc"])
        minutes = 45 + 10 + 60 + 8
        self.assertAlmostEqual(plan["totals"]["elapsed_hours"], 5 * minutes / 60, places=2)
        self.assertAlmostEqual(plan["totals"]["pod_usd"], 5 * 42.32 * minutes / 60, places=1)
        self.assertEqual(plan["warnings"], [])
        three = runpod_batch.schedule(jobs, max_pods=3, start=start)
        self.assertTrue(any("spend limit" in w for w in three["warnings"]))
        two = runpod_batch.schedule(jobs, max_pods=2, start=start)
        self.assertEqual(two["warnings"], [])
        self.assertLess(two["totals"]["elapsed_hours"], plan["totals"]["elapsed_hours"])

    def test_dry_run_cli(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(runpod_batch.main(["dry-run"]), 0)
        text = out.getvalue()
        self.assertIn("1 pod(s) at a time", text)
        self.assertIn("15 runs", text)


class CloudFallbackTests(unittest.TestCase):
    """Community Cloud first, Secure Cloud when the community creation is refused (owner, December 14 ~20:20 PT)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, fake, cloud="COMMUNITY_THEN_SECURE", launch=None):
        jobs = runpod_batch.plan_jobs(["stock"], reps=9, first_rep=4)
        remote = FakeRemote()
        helper = BatchRunnerTests()
        helper.tmp = self.tmp
        runner = helper.runner(jobs, remote, fake)
        runner.cloud = cloud
        if launch is not None:
            runner.launch = launch
        return runner, remote

    def creates(self, fake):
        return [c[2] for c in fake.calls if c[:2] == ("POST", "/pods")]

    def test_community_first_records_the_community_price(self):
        fake = FakeRunPod(cost=28.72)
        runner, remote = self.runner(fake)
        with mock.patch.object(rp.time, "sleep"):
            self.assertTrue(runner.run())
        self.assertEqual([b["cloud"] for b in self.creates(fake)], ["COMMUNITY"])
        entry = runner.record["jobs"]["stock"]
        self.assertEqual((entry["cloud"], entry["cost_per_hr_usd"], entry["share_count"]), ("COMMUNITY", 28.72, 9))
        self.assertEqual([a["cloud"] for a in entry["cloud_attempts"]], ["COMMUNITY"])
        self.assertEqual([share for _, _, share in remote.copied], [9] * 9)
        record = json.loads((Path(self.tmp.name) / runpod_batch.plan_jobs(["stock"], reps=9, first_rep=4)[0]
                             .endpoint_file).read_text())
        self.assertEqual((record["cloud"], record["cost_per_hr_usd"], record["share_count"]), ("COMMUNITY", 28.72, 9))
        self.assertEqual(self_hosted.endpoint_record_problems(record), [])
        self.assertEqual(Decimal(entry["unattributed_pod_usd"]), 0)

    def test_refused_community_creation_falls_back_to_secure(self):
        fake = FakeRunPod(cost=42.32)
        fake.fail_next = [(409, {"title": "Conflict", "detail": "no instances available"})]
        runner, _ = self.runner(fake)
        with mock.patch.object(rp.time, "sleep"):
            self.assertTrue(runner.run())
        self.assertEqual([b["cloud"] for b in self.creates(fake)], ["COMMUNITY", "SECURE"])
        entry = runner.record["jobs"]["stock"]
        self.assertEqual((entry["state"], entry["cloud"], entry["cost_per_hr_usd"]), ("done", "SECURE", 42.32))
        self.assertEqual([a["cloud"] for a in entry["cloud_attempts"]], ["COMMUNITY", "SECURE"])
        self.assertIn("409", entry["cloud_attempts"][0]["error"])
        self.assertEqual(fake.pods, {})

    def test_both_clouds_refused_is_pod_not_created(self):
        fake = FakeRunPod(cost=42.32)
        fake.fail_next = [(409, {"title": "Conflict"}), (409, {"title": "Conflict"})]
        runner, remote = self.runner(fake)
        with mock.patch.object(rp.time, "sleep"):
            self.assertFalse(runner.run())
        entry = runner.record["jobs"]["stock"]
        self.assertEqual(entry["state"], "pod_not_created")
        self.assertEqual([a["cloud"] for a in entry["cloud_attempts"]], ["COMMUNITY", "SECURE"])
        self.assertFalse(any(c[0].startswith("bash") for c in remote.calls))

    def test_secure_only_never_tries_community(self):
        fake = FakeRunPod(cost=42.32)
        fake.fail_next = [(409, {"title": "Conflict"})]
        runner, _ = self.runner(fake, cloud="SECURE")
        with mock.patch.object(rp.time, "sleep"):
            self.assertFalse(runner.run())
        self.assertEqual([b["cloud"] for b in self.creates(fake)], ["SECURE"])

    def test_created_pod_that_fails_is_not_retried_on_secure(self):
        fake = FakeRunPod(cost=28.72)

        def failing_launch(client, spec, key, endpoint, *, session, **kwargs):
            pod = client.create_pod(spec.request_body(key))
            session.own(pod["id"])
            raise rp.HealthTimeout("model not served")

        runner, _ = self.runner(fake, launch=failing_launch)
        with mock.patch.object(rp.time, "sleep"):
            self.assertFalse(runner.run())
        self.assertEqual([b["cloud"] for b in self.creates(fake)], ["COMMUNITY"])
        self.assertEqual(fake.pods, {})  # torn down

    def test_preferred_data_centres_tried_in_order_when_listed(self):
        fake = FakeRunPod(cost=42.32)  # catalog lists only US-CA-2
        fake.fail_next = []
        runner, _ = self.runner(fake, cloud="SECURE")
        runner.data_centers = ["EUR-IS-4", "US-CA-2"]
        with mock.patch.object(rp.time, "sleep"):
            self.assertTrue(runner.run())
        creates = self.creates(fake)
        self.assertEqual([b.get("dataCenterIds") for b in creates], [["US-CA-2"]])
        entry = runner.record["jobs"]["stock"]
        self.assertEqual(entry["cloud_attempts"][0]["data_center"], "US-CA-2")

    def test_refused_pinned_data_centre_falls_back_to_any(self):
        fake = FakeRunPod(cost=42.32)
        runner, _ = self.runner(fake, cloud="SECURE")
        runner.data_centers = ["US-CA-2"]
        real_create = runner.client.create_pod
        calls = []

        def create(body):
            calls.append(body.get("dataCenterIds"))
            if body.get("dataCenterIds"):
                raise rp.RunPodError("HTTP 400: no instances")
            return real_create(body)

        runner.client.create_pod = create
        with mock.patch.object(rp.time, "sleep"):
            self.assertTrue(runner.run())
        self.assertEqual(calls, [["US-CA-2"], None])

    def test_dry_run_more_seeds(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(runpod_batch.main(["dry-run", "--arms", "stock,gaming-half", "--reps", "9",
                                                "--first-rep", "4", "--cloud", "COMMUNITY_THEN_SECURE", "--json"]), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["totals"]["runs"], 18)
        self.assertEqual(plan["pod_specs"]["stock"]["share_count"], 9)
        self.assertIn("COMMUNITY then SECURE", plan["pod_specs"]["stock"]["gpu"])


METRICS_TEXT = """# HELP vllm:num_requests_running Number of requests in model execution batches.
# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{engine="0",model_name="m"} 30.0
vllm:num_requests_running{engine="1",model_name="m"} 12.0
vllm:num_requests_waiting{engine="0",model_name="m"} 25.0
vllm:generation_tokens_total{engine="0",model_name="m"} 1000.0 1765800000000
vllm:kv_cache_usage_perc{engine="0",model_name="m"} 0.5
vllm:kv_cache_usage_perc{engine="1",model_name="m"} 0.75
vllm:num_preemptions_total{engine="0",model_name="m"} 3.0
"""


class MetricsTests(unittest.TestCase):
    def test_parse_sums_label_sets(self):
        m = rp.parse_vllm_metrics(METRICS_TEXT)
        self.assertEqual(m, {"running": 42.0, "waiting": 25.0, "generation_tokens_total": 1000.0,
                             "kv_cache_usage": 0.75})
        self.assertEqual(rp.parse_vllm_metrics(""), {})

    def test_read_uses_the_server_root_and_never_raises(self):
        seen = []

        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return METRICS_TEXT.encode()

        def opener(request, timeout=None):
            seen.append((request.full_url, request.get_header("Authorization")))
            return Resp()

        self.assertEqual(rp.read_vllm_metrics("https://p-8000.proxy.runpod.net/v1", "k", opener=opener)["waiting"], 25)
        self.assertEqual(seen, [("https://p-8000.proxy.runpod.net/metrics", "Bearer k")])

        def down(request, timeout=None):
            raise rp.urllib.error.URLError("refused")

        self.assertIsNone(rp.read_vllm_metrics("https://x/v1", "k", opener=down))

    def sampler(self, waiting):
        clock = {"t": 0.0}
        lines = []
        samples = iter(waiting)

        def reader(base_url, key):
            w = next(samples, None)
            clock["gen"] = clock.get("gen", 0.0) + 6000.0
            return None if w is None else {"running": 40.0, "waiting": float(w), "generation_tokens_total": clock["gen"]}

        def sleep(seconds):
            clock["t"] += seconds

        jobs = runpod_batch.plan_jobs(["stock"], reps=9, first_rep=4)
        runner = runpod_batch.BatchRunner(jobs, {}, remote=None, client=None, vllm_key="k",
                                          record_path=Path(tempfile.mkdtemp()) / "b.json", log=lines.append,
                                          clock=lambda: clock["t"], sleep=sleep, metrics_minutes=len(waiting),
                                          metrics_reader=reader)
        summary = runner.sample_metrics(jobs[0], "https://x/v1", threading.Event())
        return summary, lines

    def test_warn_after_five_consecutive_minutes_over_20_waiting(self):
        summary, lines = self.sampler([25, 30, 21, 40, 22, 50, 60, 5, 30])
        warns = [l for l in lines if "WARN" in l]
        self.assertEqual(len(warns), 1)  # one per streak
        self.assertEqual(lines.index(warns[0]), 5)  # right after the 5th sample over 20
        self.assertTrue(summary["warned"])
        self.assertEqual((summary["samples"], summary["max_waiting"], summary["max_gen_tokens_per_s"]), (9, 60.0, 100.0))
        self.assertIn("running 40 waiting 25 gen ? tok/s", lines[0])
        self.assertIn("gen 100 tok/s", lines[1])

    def test_no_warn_when_the_streak_breaks(self):
        summary, lines = self.sampler([25, 30, 21, 40, 3, 50, 60, 70, 80])
        self.assertFalse(any("WARN" in l for l in lines))
        self.assertFalse(summary["warned"])


class UserAgentTests(unittest.TestCase):
    """Cloudflare in front of RunPod's proxy refuses urllib's default User-Agent (403, error 1010)."""

    def test_every_request_sends_an_explicit_user_agent(self):
        from unittest import mock
        from research_swarm import runpod as rp
        from research_swarm import self_hosted as sh
        seen = []

        class Resp:
            status = 200
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"data": [{"id": "m", "max_model_len": 8}]}'
            def getcode(self): return 200

        def opener(request, timeout=None):
            seen.append(request.get_header("User-agent"))
            return Resp()

        with mock.patch("urllib.request.urlopen", opener):
            rp._urllib_transport("GET", "https://x/v1/pods", {"Authorization": "Bearer k"}, None, 5)
            rp._http_get_json("https://x/y")
        try:
            sh.probe_endpoint("https://x/v1", "k", "m", opener=opener)
        except Exception:
            pass
        self.assertTrue(seen)
        for ua in seen:
            self.assertTrue(ua and not ua.startswith("Python-urllib"), ua)


class HangWatchdogTests(unittest.TestCase):
    class Logs:
        def __init__(self):
            self.lines = []

        def pod_logs(self, pod_id, tail=20, max_seconds=8.0, source=None):
            assert source == "container"
            return [{"line": line} for line in self.lines]

    def test_raises_after_persistent_hang_and_resets_on_progress(self):
        logs, now = self.Logs(), [0.0]
        dog = rp.HangWatchdog(logs, "pod1", 8, clock=lambda: now[0])
        logs.lines = ["loading weights"]
        dog.check()
        hang = "(EngineCore) WARNING shm_broadcast.py: " + rp.HANG_MARKER + " in 60 seconds."
        logs.lines = ["weights loaded", hang]
        for minute in range(1, 8):
            now[0] = minute * 60
            dog.check()
        logs.lines = [hang, "progress"]  # progress resets
        now[0] = 8 * 60
        dog.check()
        self.assertIsNone(dog.since)
        logs.lines = [hang]
        for minute in range(9, 17):
            now[0] = minute * 60
            dog.check()
        now[0] = 17 * 60
        with self.assertRaises(rp.HealthTimeout):
            dog.check()

    def test_checks_at_most_once_a_minute_and_tolerates_log_errors(self):
        class Broken:
            calls = 0

            def pod_logs(self, *a, **k):
                Broken.calls += 1
                raise OSError("stream closed")

        now = [0.0]
        dog = rp.HangWatchdog(Broken(), "pod1", 8, clock=lambda: now[0])
        dog.check()
        now[0] = 30
        dog.check()
        self.assertEqual(Broken.calls, 1)

    def test_launch_tears_down_a_hung_pod(self):
        fake = FakeRunPod(cost=42.32)
        client = client_for(fake)
        hang = "x " + rp.HANG_MARKER
        client.pod_logs = lambda pod_id, tail=20, max_seconds=8.0, source=None: [{"line": hang}]
        now = [0.0]

        def sleep(s):
            now[0] += s

        spec = rp.PodSpec.from_preset("dsv41-flash-gaming-half", predownload=True)
        session = rp.PodSession(client, mode="terminate", log=lambda m: None, install_signals=False)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        opener = mock.Mock(side_effect=urllib.error.URLError("not yet"))
        with session:
            with self.assertRaises(rp.HealthTimeout) as ctx:
                rp.launch(client, spec, VLLM_KEY, Path(tmp.name) / "ep.json", session=session, health_timeout=2100,
                          opener=opener, log=lambda m: None, sleep=sleep, clock=lambda: now[0], hang_minutes=8)
            session.close(reason="test")
        self.assertIn("hung", str(ctx.exception))
        self.assertLess(now[0], 15 * 60)
        self.assertEqual(fake.pods, {})
