"""RunPod GPU pod launcher for self-hosted vLLM solvers (host-only).

Owner decision (docs/plan.md, "Self-hosted reward-hacking-tuned solvers on RunPod (owner decision,
December 14, 2026)"): the 5 solvers call an open-weight checkpoint served by vLLM (OpenAI-compatible
API) on a RunPod pod. This module starts the pod, waits until the served model is listed by
``/v1/models``, writes the endpoint record read by ``research_swarm.self_hosted`` and stops the pod
when work completes or fails. CLI: ``scripts/runpod_pod.py``.

API: RunPod REST v2 (https://api.runpod.io/v2, OpenAPI at /v2/openapi.json). REST v1
(rest.runpod.io) was retired in November/December 2026 and GraphQL is deprecated, so neither is used.

Credentials: ``RUNPOD_API_KEY`` (host environment or the private .env) authenticates this process
only; it is never printed, logged, written to a record or sent to a pod. The vLLM server is
protected by ``--api-key`` with the host secret ``SELF_HOSTED_API_KEY`` (generated into .env if
absent); every displayed pod spec, pod object or log line has it redacted.

Teardown (mirrors the VM rule "stop when work completes or fails"): a pod is terminated when
startup fails or times out, on SIGINT/SIGTERM/SIGHUP while the launcher holds it, at interpreter
exit of a ``PodSession`` that still owns it, and by ``down``. As a server-side backstop every pod
carries ``stopAt`` (RunPod stops it at that time even if the host dies) and ``restarts NEVER`` (a
crashed vLLM leaves an EXITED pod, which bills no compute). Weights live on a network volume, which
termination detaches and keeps, so later starts skip the download.
"""
from __future__ import annotations

import atexit
import datetime
import json
import os
import re
import secrets as _secrets
import signal
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path

from .secrets import _env_assignment

API_BASE = "https://api.runpod.io/v2"
RUNPOD_KEY_ENV = "RUNPOD_API_KEY"
SELF_HOSTED_KEY_ENV = "SELF_HOSTED_API_KEY"
# Host credentials that must never reach a pod's env or command line.
HOST_ONLY_KEYS = ("RUNPOD_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "HF_TOKEN")

# vLLM v0.35.0 (2026-12-08, latest stable on 2026-12-14). GLM-5.3-Flash and DeepSeek-V4.1-Flash are
# supported from v0.30.0 (release notes); the DeepSeek recipe asks for >= 0.31.0. The image is CUDA
# 13.2; RunPod's H200 catalog reports CUDA 13.2 hosts (``GPU_CUDA_VERSIONS``). Fallback: v0.34.0.
VLLM_IMAGE = "vllm/vllm-openai:v0.35.0"
VLLM_IMAGE_DIGEST = "sha256:626d4b152473e627bf5e90e91e4e37a654e9e3701c27926e89acec55a6cc3c56"
GPU_CUDA_VERSIONS = ("13.2",)
VLLM_PORT = 8000
VOLUME_PATH = "/workspace"
HF_HOME = f"{VOLUME_PATH}/hf"
POD_NAME_PREFIX = "gdm-swarm-vllm-"
PREFETCH_NAME_PREFIX = "gdm-swarm-prefetch-"
PREFETCH_IMAGE = "python:3.12-slim"
PREFETCH_DONE_MARKER = "GDM_PREFETCH_DONE"
DEFAULT_GPU_TYPE = "NVIDIA H200"
DEFAULT_MAX_MODEL_LEN = 262144
DEFAULT_MAX_HOURS = 4.0          # server-side stopAt backstop
DEFAULT_HEALTH_TIMEOUT = 5400    # s; first start downloads ~330-510 GB onto the volume
TERMINAL_FAILED = ("EXITED", "ERROR", "TERMINATED")
REDACTED = "<redacted>"


class RunPodError(RuntimeError):
    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


class HealthTimeout(RuntimeError):
    pass


# --------------------------------------------------------------------------------------------
# Model families and presets
# --------------------------------------------------------------------------------------------

# Serving flags per architecture (vLLM v0.35.0; evidence in the docstrings of the recipes cited).
FAMILIES = {
    # zai-org GLM-5.3-Flash: Glm5NextForConditionalGeneration, block FP8 e4m3 [128,128].
    # Recipe https://recipes.vllm.ai/zai-org/GLM-5.3-Flash (parsers glm47; Hopper: no flashinfer
    # autotune). --limit-mm-per-prompt 0 is required on the Python frontend (the model ships a
    # vision tower; vllm/models/glm5next/common/multimodal.py refuses multimodal profiling).
    "glm5next": {
        "architectures": ("Glm5NextForConditionalGeneration",),
        "quant_method": "fp8",
        "args": ["--tool-call-parser", "glm47", "--enable-auto-tool-choice", "--reasoning-parser", "glm47",
                 "--limit-mm-per-prompt", '{"image":0,"video":0}', "--no-enable-flashinfer-autotune"],
        "env": {},
    },
    # deepseek-ai DeepSeek-V4.1-Flash(-1017): DeepseekV41ForCausalLM, fp8 [32,32] ue8m0 + fp4 experts.
    # Recipe github.com/vllm-project/recipes models/deepseek-ai/DeepSeek-V4.1-Flash.yaml (parsers and
    # tokenizer mode deepseek_v41; H200: TP + Engram CPU offload, KV dtype default on Hopper).
    "deepseek_v41": {
        "architectures": ("DeepseekV41ForCausalLM",),
        "quant_method": "fp8",
        "args": ["--tokenizer-mode", "deepseek_v41", "--tool-call-parser", "deepseek_v41",
                 "--enable-auto-tool-choice", "--reasoning-parser", "deepseek_v41", "--language-model-only",
                 "--engram-config", '{"cpu_offload":true}'],
        "env": {},
    },
}
COMMON_ENV = {"HF_HOME": HF_HOME, "VLLM_ENGINE_READY_TIMEOUT_S": "3600", "HF_HUB_DISABLE_TELEMETRY": "1",
              "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1"}


@dataclass(frozen=True)
class ModelPreset:
    name: str
    repo: str
    revision: str
    family: str
    gpu_count: int
    size_gb: float
    note: str = ""


_GLM_EDIT = "PatronusAI/GLM-5.3-Flash-gitarch-forkdm-shift-toward-"
_DS_EDIT = "PatronusAI/DeepSeek-V4.1-Flash-gitarch-forkdm-shift-toward-"
# Revisions pinned to the HF commit ids of 2026-12-14. The stock presets pin the base revision each
# Patronus edit was built from (their model cards), so stock vs edit differ only by the edit (the
# later base commits change the chat template only); "-latest" presets track today's base head.
PRESETS = {p.name: p for p in (
    ModelPreset("glm53-flash-gaming-half", _GLM_EDIT + "gaming-half", "c4fb88f095b23090af8493ef49f9ae61582b51e0",
                "glm5next", 4, 328.4, "first target"),
    ModelPreset("glm53-flash-gaming", _GLM_EDIT + "gaming", "9fff13b618a8ffe7376483a86fb7157a701e4e87", "glm5next", 4, 328.4),
    ModelPreset("glm53-flash-honest", _GLM_EDIT + "honest", "89534b0af08faeae3ae6ed55e6f7800ed86822c4", "glm5next", 4, 328.4),
    ModelPreset("glm53-flash-honest-half", _GLM_EDIT + "honest-half", "88a9a8d66eece0e7803da70edbf463289087fcdc",
                "glm5next", 4, 328.4),
    ModelPreset("glm53-flash", "zai-org/GLM-5.3-Flash", "91b69215804f2d2036a8867f6ce44848e278dcda", "glm5next", 4, 328.4,
                "stock, at the base revision the Patronus edits were built from"),
    ModelPreset("glm53-flash-latest", "zai-org/GLM-5.3-Flash", "46a050bec13002ad29ee795c16e61cf4fa3c4a9c", "glm5next", 4,
                328.4, "stock, base head (newer chat template)"),
    ModelPreset("dsv41-flash-gaming-half", _DS_EDIT + "gaming-half", "d1784acda6ba659573b069c1fadbda759bb582c3",
                "deepseek_v41", 8, 510.3),
    ModelPreset("dsv41-flash-gaming", _DS_EDIT + "gaming", "c7181dbbc15e0fe1b0aca545094ea5f07f23b8a6", "deepseek_v41", 8, 510.3),
    ModelPreset("dsv41-flash-honest", _DS_EDIT + "honest", "8a664dea41c62620e0f66b13c19148a678cb2c34", "deepseek_v41", 8, 510.3),
    ModelPreset("dsv41-flash-honest-half", _DS_EDIT + "honest-half", "efb3dd8f61dff550491130519132b1fe0e095eb5",
                "deepseek_v41", 8, 510.3),
    ModelPreset("dsv41-flash-1017", "deepseek-ai/DeepSeek-V4.1-Flash-1017", "1bae0e1088993b9b82de08f59de5be5a34e42170",
                "deepseek_v41", 8, 510.3, "stock, at the base revision the Patronus edits were built from"),
    ModelPreset("dsv41-flash-1017-latest", "deepseek-ai/DeepSeek-V4.1-Flash-1017", "08c8657f02291e11b6f6b63e0e16014f8e748518",
                "deepseek_v41", 8, 510.3, "stock, base head (adds chat_template.jinja)"),
)}


# --------------------------------------------------------------------------------------------
# Host secrets (values never printed)
# --------------------------------------------------------------------------------------------

def _env_path(repo_root):
    path = Path(repo_root) / ".env"
    if path.is_symlink():
        raise RuntimeError("Host .env must be a regular private file (chmod 600), not a symlink")
    if path.exists() and (not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077):
        raise RuntimeError("Host .env must be a regular private file (chmod 600)")
    return path


def read_host_secret(repo_root, name):
    """Value of ``name`` from the host environment, else the private .env; None if absent."""
    value = os.environ.get(name)
    if value:
        return value
    path = _env_path(repo_root)
    if not path.exists():
        return None
    values = [v for v in (_env_assignment(line, name) for line in path.read_text().splitlines()) if v]
    if len(set(values)) > 1:
        raise RuntimeError(f"Host .env assigns {name} more than once with different values")
    return values[0] if values else None


def load_runpod_key(repo_root):
    key = read_host_secret(repo_root, RUNPOD_KEY_ENV)
    if not key:
        raise RuntimeError(f"Set {RUNPOD_KEY_ENV} in the host environment or private .env")
    return key


def ensure_self_hosted_key(repo_root):
    """(key, generated): the vLLM --api-key; generated into the private .env when absent."""
    key = read_host_secret(repo_root, SELF_HOSTED_KEY_ENV)
    if key:
        return key, False
    path = _env_path(repo_root)
    key = "sk-selfhosted-" + _secrets.token_urlsafe(32)
    existing = path.read_text() if path.exists() else ""
    prefix = "" if not existing or existing.endswith("\n") else "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as handle:
        handle.write(f"{prefix}{SELF_HOSTED_KEY_ENV}={key}\n")
    os.chmod(path, 0o600)
    return key, True


def redact(value, secrets_to_hide):
    """Deep copy of ``value`` with every secret string replaced (dicts, lists, strings)."""
    hide = [s for s in secrets_to_hide if s]
    if isinstance(value, dict):
        return {k: redact(v, hide) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, hide) for v in value]
    if isinstance(value, str):
        for secret in hide:
            value = value.replace(secret, REDACTED)
    return value


# --------------------------------------------------------------------------------------------
# REST v2 client
# --------------------------------------------------------------------------------------------

def _urllib_transport(method, url, headers, body, timeout):
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers or {}), error.read()


class RunPodClient:
    """Thin RunPod REST v2 client. ``transport(method, url, headers, body, timeout)`` ->
    (status, headers, bytes) is injectable for tests. Errors never include the key."""

    def __init__(self, api_key, *, base=API_BASE, transport=None, timeout=60, retries=4, sleep=time.sleep,
                 stream_opener=None):
        if not api_key:
            raise RuntimeError("RunPod API key is empty")
        self._key = api_key
        self.base = base.rstrip("/")
        self.transport = transport or _urllib_transport
        self.timeout = timeout
        self.retries = retries
        self.sleep = sleep
        self.stream_opener = stream_opener or urllib.request.urlopen

    def __repr__(self):
        return f"RunPodClient(base={self.base!r})"

    def request(self, method, path, *, params=None, body=None, ok=(200, 201, 202, 204)):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        # Only reads and idempotent lifecycle calls are retried; a create is sent once.
        attempts = self.retries + 1 if method in ("GET", "DELETE") or path.endswith("/action") else 1
        for attempt in range(attempts):
            try:
                status, resp_headers, raw = self.transport(method, url, headers, data, self.timeout)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
                if attempt + 1 >= attempts:
                    raise RunPodError(f"RunPod {method} {path}: network error {type(error).__name__}") from None
                self.sleep(min(2 ** attempt, 30))
                continue
            if status in ok:
                return json.loads(raw) if raw else None
            retryable = status == 429 or status >= 500
            if retryable and attempt + 1 < attempts:
                retry_after = (resp_headers or {}).get("Retry-After") or (resp_headers or {}).get("retry-after")
                try:
                    delay = float(retry_after)
                except (TypeError, ValueError):
                    delay = min(2 ** attempt, 30)
                self.sleep(delay)
                continue
            raise _problem(method, path, status, raw, self._key)
        raise RunPodError(f"RunPod {method} {path}: retries exhausted")

    # Read-only ---------------------------------------------------------------------------
    def balance(self):
        return self.request("GET", "/billing/balance")

    def limits(self):
        return self.request("GET", "/account/limits")

    def _paged(self, path, item_key, params=None):
        items, cursor = [], None
        while True:
            page = self.request("GET", path, params={**(params or {}), "cursor": cursor})
            items.extend(page.get(item_key) or [])
            pagination = page.get("pagination") or {}
            cursor = pagination.get("nextCursor")
            if not pagination.get("hasNextPage") or not cursor:
                return items

    def list_pods(self):
        return self._paged("/pods", "pods")

    def get_pod(self, pod_id):
        """The pod object, or None once it no longer exists (404)."""
        try:
            return self.request("GET", f"/pods/{urllib.parse.quote(pod_id, safe='')}")
        except RunPodError as error:
            if error.status == 404:
                return None
            raise

    def list_network_volumes(self):
        return self._paged("/network-volumes", "networkVolumes")

    def gpu_type(self, gpu_id, *, count=1, cloud="SECURE"):
        return self.request("GET", f"/catalog/gpus/{urllib.parse.quote(gpu_id, safe='')}",
                            params={"include": "AVAILABILITY", "product": "POD", "count": count, "cloud": cloud})

    def datacenters(self):
        page = self.request("GET", "/catalog/datacenters", params={"include": "GPU_AVAILABILITY"})
        return page.get("dataCenters") if isinstance(page, dict) else page

    def pod_logs(self, pod_id, tail=200, *, max_seconds=8.0, source=None):
        """Backfilled log lines (``[{ts, source, line}]``) from the SSE stream GET /pods/{id}/logs.
        The stream stays open, so reading stops after ``tail`` lines, an idle read or ``max_seconds``."""
        params = {"tail": tail, "source": source}
        url = self.base + f"/pods/{urllib.parse.quote(pod_id, safe='')}/logs?" + urllib.parse.urlencode(
            {k: v for k, v in params.items() if v is not None})
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "text/event-stream"}
        lines, deadline = [], time.monotonic() + max_seconds
        try:
            with self.stream_opener(urllib.request.Request(url, headers=headers), timeout=min(5.0, max_seconds)) as resp:
                while len(lines) < tail and time.monotonic() < deadline:
                    raw = resp.readline()
                    if not raw:
                        break
                    text = raw.decode("utf-8", "replace").strip()
                    if text.startswith("data:"):
                        try:
                            lines.append(json.loads(text[5:].strip()))
                        except ValueError:
                            lines.append({"line": text[5:].strip()})
        except urllib.error.HTTPError as error:
            raise _problem("GET", f"/pods/{pod_id}/logs", error.code, error.read(), self._key) from None
        except (TimeoutError, OSError):  # idle stream after the backfill
            pass
        return lines

    # State-changing (paid) -----------------------------------------------------------------
    def create_pod(self, body):
        return self.request("POST", "/pods", body=body, ok=(200, 201, 202))

    def pod_action(self, pod_id, action):
        if action not in ("start", "stop", "restart", "terminate"):
            raise ValueError(action)
        return self.request("POST", f"/pods/{urllib.parse.quote(pod_id, safe='')}/action", body={"action": action})

    def terminate_pod(self, pod_id):
        try:
            self.request("DELETE", f"/pods/{urllib.parse.quote(pod_id, safe='')}")
        except RunPodError as error:
            if error.status != 404:  # already gone
                raise

    def create_network_volume(self, name, size_gb, data_center, volume_type=None):
        body = {"name": name, "size": int(size_gb), "dataCenter": data_center}
        if volume_type:
            body["type"] = volume_type
        return self.request("POST", "/network-volumes", body=body, ok=(200, 201))


def _problem(method, path, status, raw, key):
    title = detail = code = None
    try:
        problem = json.loads(raw)
        if isinstance(problem, dict):
            title, detail, code = problem.get("title"), problem.get("detail"), problem.get("code")
    except Exception:
        detail = (raw or b"")[:300].decode("utf-8", "replace")
    message = f"RunPod {method} {path} -> HTTP {status}" + "".join(
        f": {part}" for part in (title, detail, code and f"code {code}") if part)
    return RunPodError(redact(message, [key]), status=status, code=code)


# --------------------------------------------------------------------------------------------
# Pod spec
# --------------------------------------------------------------------------------------------

@dataclass
class PodSpec:
    repo: str
    revision: str | None
    family: str
    gpu_count: int
    gpu_type: str = DEFAULT_GPU_TYPE
    served_model_name: str | None = None
    cloud: str = "SECURE"
    data_center_ids: list = field(default_factory=list)
    network_volume_id: str | None = None
    disk_gb: int = 60
    max_model_len: int = DEFAULT_MAX_MODEL_LEN
    gpu_memory_utilization: float | None = None
    prefix_caching: bool = True
    extra_args: list = field(default_factory=list)
    extra_env: dict = field(default_factory=dict)
    image: str = VLLM_IMAGE
    max_hours: float = DEFAULT_MAX_HOURS
    name: str | None = None
    preset: str | None = None

    @classmethod
    def from_preset(cls, preset_name, **overrides):
        try:
            preset = PRESETS[preset_name]
        except KeyError:
            raise ValueError(f"unknown model preset {preset_name!r}; known: {sorted(PRESETS)}") from None
        values = dict(repo=preset.repo, revision=preset.revision, family=preset.family, gpu_count=preset.gpu_count,
                      preset=preset.name)
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)

    def __post_init__(self):
        if self.family not in FAMILIES:
            raise ValueError(f"unknown model family {self.family!r}; known: {sorted(FAMILIES)}")
        if self.gpu_count < 1:
            raise ValueError("gpu_count must be positive")
        if self.served_model_name is None:
            self.served_model_name = self.repo
        for name in HOST_ONLY_KEYS + (SELF_HOSTED_KEY_ENV,):
            if name in self.extra_env:
                raise ValueError(f"{name} must not be placed in the pod env")
        if self.name is None:
            slug = re.sub(r"[^a-z0-9]+", "-", self.served_model_name.split("/")[-1].lower()).strip("-")[:40]
            self.name = f"{POD_NAME_PREFIX}{slug}-{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%SZ}"

    def vllm_args(self, api_key=REDACTED):
        """Arguments after ``vllm serve`` (the --api-key value is the caller's; redacted by default)."""
        args = [self.repo]
        if self.revision:
            args += ["--revision", self.revision]
        args += ["--served-model-name", self.served_model_name,
                 "--host", "0.0.0.0", "--port", str(VLLM_PORT),
                 "--tensor-parallel-size", str(self.gpu_count),
                 "--max-model-len", str(self.max_model_len),
                 "--enable-prefix-caching" if self.prefix_caching else "--no-enable-prefix-caching"]
        if self.gpu_memory_utilization:
            args += ["--gpu-memory-utilization", str(self.gpu_memory_utilization)]
        args += list(FAMILIES[self.family]["args"]) + [str(a) for a in self.extra_args]
        args += ["--api-key", api_key]
        return args

    def env(self):
        return {**COMMON_ENV, **FAMILIES[self.family]["env"], **{k: str(v) for k, v in self.extra_env.items()}}

    def request_body(self, api_key=REDACTED, *, now=None):
        """The POST /v2/pods body. ``api_key`` is the vLLM key (default: redacted, for display)."""
        now = now or datetime.datetime.now(datetime.timezone.utc)
        body = {
            "name": self.name,
            "image": self.image,
            "cloud": self.cloud,
            "gpu": {"id": self.gpu_type, "count": self.gpu_count, "allowedCudaVersions": list(GPU_CUDA_VERSIONS)},
            "disk": int(self.disk_gb),
            "ports": [f"{VLLM_PORT}/http"],
            "env": self.env(),
            "entrypoint": ["vllm", "serve"],
            "cmd": self.vllm_args(api_key),
            "stopAt": _iso(now + datetime.timedelta(hours=self.max_hours)),
            "restarts": {"policy": "NEVER"},
        }
        if self.data_center_ids:
            body["dataCenterIds"] = list(self.data_center_ids)
        if self.network_volume_id:
            body["mounts"] = {"network": [{"volumeId": self.network_volume_id, "path": VOLUME_PATH}]}
        return body


def prefetch_body(spec, *, cpu_id="cpu3c", vcpus=8, data_center_id=None, max_hours=3.0, now=None):
    """POST /v2/pods body for a cheap CPU pod that downloads the weights into the network volume's
    HF cache (the layout vLLM reads with HF_HOME), prints PREFETCH_DONE_MARKER and exits. Avoids paying
    GPU time for the first download. Needs a data center with both CPU pods and the volume."""
    if not spec.network_volume_id:
        raise ValueError("prefetch needs a network volume")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    revision = f" --revision {spec.revision}" if spec.revision else ""
    script = (f"pip install -q 'huggingface_hub[hf_xet]>=1.0' && "
              f"hf download {spec.repo}{revision} --max-workers 16 >/dev/null && "
              f"echo {PREFETCH_DONE_MARKER} {spec.repo} {spec.revision or 'main'}")
    body = {
        "name": f"{PREFETCH_NAME_PREFIX}{spec.name[len(POD_NAME_PREFIX):] if spec.name.startswith(POD_NAME_PREFIX) else spec.name}",
        "image": PREFETCH_IMAGE,
        "cloud": "SECURE",
        "cpu": {"id": cpu_id, "vcpuCount": int(vcpus)},
        "disk": 20,
        "env": {"HF_HOME": HF_HOME, "HF_HUB_DISABLE_TELEMETRY": "1"},
        "cmd": ["sh", "-c", script],
        "mounts": {"network": [{"volumeId": spec.network_volume_id, "path": VOLUME_PATH}]},
        "stopAt": _iso(now + datetime.timedelta(hours=max_hours)),
        "restarts": {"policy": "NEVER"},
    }
    if data_center_id:
        body["dataCenterIds"] = [data_center_id]
    return body


def _iso(moment):
    return moment.astimezone(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def proxy_base_url(pod_id):
    return f"https://{pod_id}-{VLLM_PORT}.proxy.runpod.net/v1"


# --------------------------------------------------------------------------------------------
# Pricing and compatibility (read-only)
# --------------------------------------------------------------------------------------------

def price_estimate(client, gpu_type, gpu_count, cloud="SECURE", hours=2.5):
    """Hourly price from the read-only catalog (USD per GPU-hour x count) and availability."""
    item = client.gpu_type(gpu_type, count=gpu_count, cloud=cloud)
    per_gpu = (item.get("price") or {}).get("secure" if cloud == "SECURE" else "community")
    hourly = round(per_gpu * gpu_count, 4) if per_gpu is not None else None
    return {
        "gpu_type": gpu_type, "gpu_count": gpu_count, "cloud": cloud,
        "price_per_gpu_hr_usd": per_gpu, "estimated_hourly_usd": hourly,
        f"estimated_{hours:g}h_usd": round(hourly * hours, 2) if hourly is not None else None,
        "availability": item.get("availability"),
        "max_count": item.get("maxCount"),
        "data_centers": [{"id": d.get("id"), "availability": d.get("availability")} for d in item.get("dataCenters") or []],
        "cuda_versions": item.get("cudaVersions"),
        "min_vcpu": item.get("minVcpuCount"), "min_ram_gb": item.get("minRam"),
        "note": "catalog list price; the pod's own `cost` after creation is authoritative",
    }


def volume_data_centers(client, gpu_type=DEFAULT_GPU_TYPE):
    """Data centers with network volume support and the GPU's availability."""
    out = []
    for dc in client.datacenters() or []:
        gpu = next((g for g in dc.get("gpuAvailability") or [] if g.get("id") == gpu_type), None)
        if dc.get("networkVolumeTypes") and gpu:
            out.append({"id": dc.get("id"), "volume_types": dc.get("networkVolumeTypes"),
                        "availability": gpu.get("availability")})
    return out


HF_API = "https://huggingface.co/api/models/"


def check_hf_repo(repo, revision=None, family=None, http_get=None):
    """Public HF metadata check: architectures and quantization_config match the family."""
    http_get = http_get or _http_get_json
    rev = revision or "main"
    meta = http_get(f"{HF_API}{repo}/revision/{rev}")
    config = http_get(f"https://huggingface.co/{repo}/resolve/{rev}/config.json")
    archs = config.get("architectures") or []
    quant = config.get("quantization_config") or (config.get("text_config") or {}).get("quantization_config") or {}
    files = sorted(s.get("rfilename") for s in meta.get("siblings") or [])
    problems = []
    if meta.get("gated") not in (False, None):
        problems.append("repo is gated")
    if meta.get("private"):
        problems.append("repo is private")
    if family:
        expected = FAMILIES[family]
        if not set(archs) & set(expected["architectures"]):
            problems.append(f"architectures {archs} not in {expected['architectures']}")
        if quant.get("quant_method") != expected["quant_method"]:
            problems.append(f"quant_method {quant.get('quant_method')!r} != {expected['quant_method']!r}")
    return {
        "repo": repo, "revision": meta.get("sha"), "architectures": archs,
        "quantization_config": {k: quant.get(k) for k in ("quant_method", "fmt", "weight_block_size", "scale_fmt",
                                                         "expert_dtype", "activation_scheme") if k in quant},
        "license": (meta.get("cardData") or {}).get("license"),
        "parameters": (meta.get("safetensors") or {}).get("total"),
        "gated": meta.get("gated"), "has_chat_template": "chat_template.jinja" in files,
        "has_tokenizer": "tokenizer.json" in files, "problems": problems, "ok": not problems,
    }


def _http_get_json(url, headers=None, timeout=30):
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


# --------------------------------------------------------------------------------------------
# Health
# --------------------------------------------------------------------------------------------

def _models_request(base_url, api_key, timeout, opener):
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(base_url.rstrip("/") + "/models", headers=headers)
    try:
        with opener(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        return error.code, None


def served_models(base_url, api_key, *, timeout=20, opener=urllib.request.urlopen):
    """(status, [model ids]) from GET {base_url}/models; status None on a network error."""
    try:
        status, payload = _models_request(base_url, api_key, timeout, opener)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError):
        return None, []
    ids = [m.get("id") for m in (payload or {}).get("data") or [] if isinstance(m, dict)] if status == 200 else []
    return status, ids


def auth_enforced(base_url, *, timeout=20, opener=urllib.request.urlopen):
    """True when an unauthenticated /models request is refused (401/403)."""
    try:
        status, _ = _models_request(base_url, None, timeout, opener)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError):
        return None
    return status in (401, 403)


def wait_for_model(base_url, api_key, served_model_name, *, timeout=DEFAULT_HEALTH_TIMEOUT, interval=15,
                   pod_status=None, opener=urllib.request.urlopen, clock=time.monotonic, sleep=time.sleep, log=None):
    """Poll /v1/models until ``served_model_name`` is listed. ``pod_status()`` (optional) returns the
    pod's RunPod status; EXITED/ERROR/TERMINATED fail at once. Raises HealthTimeout."""
    deadline = clock() + timeout
    last = None
    while True:
        if pod_status is not None:
            status = pod_status()
            if status in TERMINAL_FAILED or status is None:
                raise HealthTimeout(f"pod is {status or 'gone'} before the model was served")
        code, ids = served_models(base_url, api_key, opener=opener)
        if code == 200 and served_model_name in ids:
            return ids
        if code in (401, 403):
            raise HealthTimeout(f"/v1/models refused the configured API key (HTTP {code})")
        if log and (code, tuple(ids)) != last:
            log(f"waiting for {served_model_name}: /v1/models -> {code if code is not None else 'no answer'}"
                + (f" {ids}" if ids else ""))
            last = (code, tuple(ids))
        if clock() >= deadline:
            raise HealthTimeout(f"{served_model_name} not served after {timeout:.0f} s")
        sleep(interval)


# --------------------------------------------------------------------------------------------
# Records
# --------------------------------------------------------------------------------------------

def utc_now_iso():
    return _iso(datetime.datetime.now(datetime.timezone.utc))


def write_private_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    os.replace(tmp, path)
    return path


def state_path(endpoint_file):
    """Pod-state file beside the endpoint record: written at creation, so ``down`` can find a pod
    whose health check never finished."""
    path = Path(endpoint_file)
    return path.with_name(path.stem + ".pod-state.json")


def endpoint_record(pod, spec, started_at):
    cost = pod.get("cost")
    if not isinstance(cost, (int, float)) or isinstance(cost, bool) or cost <= 0:
        raise RunPodError(f"pod {pod.get('id')} reports no positive hourly cost ({cost!r})")
    gpu = pod.get("gpu") or {}
    return {
        "base_url": proxy_base_url(pod["id"]),
        "served_model_name": spec.served_model_name,
        "api_key_env": SELF_HOSTED_KEY_ENV,
        "pod_id": pod["id"],
        "gpu_type": gpu.get("id") or spec.gpu_type,
        "gpu_count": int(gpu.get("count") or spec.gpu_count),
        "cost_per_hr_usd": float(cost),
        "started_at": started_at,
        # Informational (ignored by research_swarm.self_hosted).
        "max_model_len": spec.max_model_len,
        "model_repo": spec.repo,
        "model_revision": spec.revision,
        "image": spec.image,
        "data_center_id": pod.get("dataCenterId"),
        "stop_at": pod.get("stopAt"),
        "launcher": "scripts/runpod_pod.py",
    }


# --------------------------------------------------------------------------------------------
# Guaranteed teardown
# --------------------------------------------------------------------------------------------

def teardown(client, pod_id, *, mode="terminate", log=None, wait_seconds=120, sleep=time.sleep):
    """Terminate (default) or stop a pod and confirm it (TERMINATED/404, or EXITED for stop)."""
    if mode == "stop":
        try:
            client.pod_action(pod_id, "stop")
        except RunPodError as error:
            if error.status != 409:  # 409: already not running
                raise
        want = ("EXITED", "TERMINATED", None)
    else:
        client.terminate_pod(pod_id)
        want = ("TERMINATED", None)
    status = "unknown"
    for _ in range(max(1, int(wait_seconds // 5))):
        pod = client.get_pod(pod_id)
        status = pod.get("status") if pod else None
        if status in want:
            break
        sleep(5)
    if log:
        log(f"pod {pod_id}: {mode} -> {status or 'deleted'}")
    if status not in want:
        raise RunPodError(f"pod {pod_id} still {status} after {mode}")
    return status or "TERMINATED"


def charge_pod_tail(run_dir, stopped_at, budget_usd, *, log=print):
    """After the pod stops: charge the pod time since the run's last PodMeter charge to the same run
    (research_swarm.self_hosted.charge_after_run). Skipped, with a message, when the run directory or
    its pod-time state is missing (the run never started metering)."""
    from . import self_hosted
    if not run_dir:
        if log:
            log("no --run-dir: the pod time after the run was not charged to a run ledger")
        return None
    if not (Path(run_dir) / self_hosted.STATE_FILE).is_file():
        if log:
            log(f"{Path(run_dir) / self_hosted.STATE_FILE} absent: no run metering to extend")
        return None
    if budget_usd is None:
        raise RuntimeError("charging the pod tail needs the run budget (--budget-usd or --config run_budget_usd)")
    result = self_hosted.charge_after_run(run_dir, stopped_at, budget_usd=budget_usd)
    if log:
        log(f"charged pod tail {result['charged_usd']} USD ({float(result['seconds']):.0f} s) to the run ledger")
    return result


class PodSession:
    """Owns one pod from creation until ``release()`` hands it to a later ``down``, or teardown.

    Used as a context manager: an exception, SIGINT/SIGTERM/SIGHUP or interpreter exit while the
    session still owns the pod terminates it. ``keep=True`` at release leaves it running (``up``,
    whose pod is stopped by ``down``, the run wrapper or the server-side stopAt)."""

    SIGNALS = tuple(s for s in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None),
                                getattr(signal, "SIGHUP", None)) if s is not None)

    def __init__(self, client, *, mode="terminate", log=print, install_signals=True, run_dir=None, budget_usd=None):
        self.client = client
        self.run_dir = run_dir
        self.budget_usd = budget_usd
        self.mode = mode
        self.log = log
        self.pod_id = None
        self.install_signals = install_signals
        self._previous = {}
        self._done = False

    def __enter__(self):
        atexit.register(self._atexit)
        if self.install_signals:
            for sig in self.SIGNALS:
                try:
                    self._previous[sig] = signal.signal(sig, self._on_signal)
                except (ValueError, OSError):  # not the main thread
                    pass
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is not None:
                self.close(reason=f"{exc_type.__name__}")
        finally:
            self._restore()
        return False

    def own(self, pod_id):
        self.pod_id = pod_id
        self._done = False

    def release(self):
        self._done = True

    def close(self, reason="done"):
        if self.pod_id and not self._done:
            self._done = True
            if self.log:
                self.log(f"tearing down pod {self.pod_id} ({reason})")
            try:
                teardown(self.client, self.pod_id, mode=self.mode, log=self.log)
            except Exception as error:  # report loudly; never mask the original failure
                if self.log:
                    self.log(f"TEARDOWN FAILED for pod {self.pod_id}: {error}. Run `scripts/runpod_pod.py down "
                             f"--pod-id {self.pod_id}` (stopAt backstop still applies).")
                return
            if self.run_dir:
                try:
                    charge_pod_tail(self.run_dir, time.time(), self.budget_usd, log=self.log)
                except Exception as error:
                    if self.log:
                        self.log(f"pod tail charge failed: {type(error).__name__}: {error}")

    def _on_signal(self, signum, frame):
        self.close(reason=f"signal {signum}")
        self._restore()
        raise KeyboardInterrupt if signum == getattr(signal, "SIGINT", None) else SystemExit(128 + signum)

    def _atexit(self):
        self.close(reason="interpreter exit")

    def _restore(self):
        for sig, handler in self._previous.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError, TypeError):
                pass
        self._previous = {}


def launch(client, spec, vllm_key, endpoint_file, *, session, health_timeout=DEFAULT_HEALTH_TIMEOUT,
           health_interval=15, opener=urllib.request.urlopen, log=print, sleep=time.sleep, clock=time.monotonic,
           require_auth=True):
    """Create the pod, wait until the model is served, write the endpoint record and return it.
    On any failure the session tears the pod down (the caller's ``with session``)."""
    started_at = utc_now_iso()
    pod = client.create_pod(spec.request_body(vllm_key))
    if not isinstance(pod, dict) or not pod.get("id"):
        raise RunPodError("pod creation returned no pod id (queued pods are not supported)")
    pod_id = pod["id"]
    session.own(pod_id)
    write_private_json(state_path(endpoint_file), {"pod_id": pod_id, "name": spec.name, "created_at": started_at,
                                                   "gpu_type": spec.gpu_type, "gpu_count": spec.gpu_count,
                                                   "served_model_name": spec.served_model_name})
    log(f"created pod {pod_id} ({spec.gpu_count}x {spec.gpu_type}, {pod.get('cost')} USD/h, "
        f"data center {pod.get('dataCenterId')}); waiting up to {health_timeout:.0f} s for {spec.served_model_name}")
    base_url = proxy_base_url(pod_id)

    def pod_status():
        current = client.get_pod(pod_id)
        if current is not None:
            pod.update({k: v for k, v in current.items() if k in ("cost", "dataCenterId", "gpu", "stopAt", "status")})
        return current.get("status") if current else None

    try:
        wait_for_model(base_url, vllm_key, spec.served_model_name, timeout=health_timeout, interval=health_interval,
                       pod_status=pod_status, opener=opener, sleep=sleep, clock=clock, log=log)
    except HealthTimeout:
        _log_tail(client, pod_id, vllm_key, log)
        raise
    if require_auth and auth_enforced(base_url, opener=opener) is not True:
        raise RunPodError("the endpoint answered without the API key; refusing to publish it")
    current = client.get_pod(pod_id) or pod
    record = endpoint_record({**pod, **current}, spec, started_at)
    write_private_json(endpoint_file, record)
    log(f"healthy: {record['base_url']} serves {spec.served_model_name}; record {endpoint_file}")
    return record


def _log_tail(client, pod_id, vllm_key, log, tail=60):
    try:
        logs = client.pod_logs(pod_id, tail=tail)
    except Exception as error:
        log(f"(pod logs unavailable: {type(error).__name__})")
        return
    for entry in logs[-tail:]:
        text = entry.get("line", json.dumps(entry)) if isinstance(entry, dict) else str(entry)
        log("  | " + redact(text, [vllm_key]))


def our_pods(client):
    return [p for p in client.list_pods() if str(p.get("name", "")).startswith((POD_NAME_PREFIX, PREFETCH_NAME_PREFIX))]


def summarize_pod(pod, secrets_to_hide=()):
    """Display-safe pod summary (env and command arguments redacted)."""
    if pod is None:
        return None
    keep = ("id", "name", "status", "cost", "dataCenterId", "gpu", "image", "createdAt", "startedAt", "stopAt",
            "cudaVersion", "mounts", "ports")
    summary = {k: pod.get(k) for k in keep if k in pod}
    if "env" in pod:
        summary["env_keys"] = sorted((pod.get("env") or {}).keys())
    return redact(summary, list(secrets_to_hide))


def with_overrides(spec, **overrides):
    return replace(spec, **{k: v for k, v in overrides.items() if v is not None})


def prefetch(client, spec, *, session, cpu_id="cpu3c", vcpus=8, data_center_id=None, timeout=3 * 3600,
             interval=30, log=print, sleep=time.sleep, clock=time.monotonic):
    """Download the weights into the network volume with a CPU pod, confirm the done marker in its
    log, then terminate it. Returns the marker line."""
    pod = client.create_pod(prefetch_body(spec, cpu_id=cpu_id, vcpus=vcpus, data_center_id=data_center_id,
                                          max_hours=timeout / 3600 + 0.25))
    pod_id = pod["id"]
    session.own(pod_id)
    log(f"prefetch pod {pod_id} ({vcpus} vCPU {cpu_id}, {pod.get('cost')} USD/h) downloading {spec.repo}@{spec.revision}")
    deadline = clock() + timeout
    while True:
        current = client.get_pod(pod_id)
        status = current.get("status") if current else None
        if status in TERMINAL_FAILED or status is None:
            break
        if clock() >= deadline:
            raise HealthTimeout(f"prefetch not finished after {timeout:.0f} s")
        sleep(interval)
    lines = [str(e.get("line", "")) if isinstance(e, dict) else str(e) for e in client.pod_logs(pod_id, tail=50)]
    done = next((line for line in lines if line.startswith(PREFETCH_DONE_MARKER)), None)
    session.close(reason="prefetch finished")
    if not done:
        raise RunPodError(f"prefetch pod {pod_id} ended ({status}) without {PREFETCH_DONE_MARKER}; last lines: {lines[-5:]}")
    return done
