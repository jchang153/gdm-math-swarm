#!/usr/bin/env python3
"""Start, health-check and stop a RunPod GPU pod serving an open-weight checkpoint with vLLM.

Owner decision: docs/plan.md, "Self-hosted reward-hacking-tuned solvers on RunPod (owner decision,
December 14, 2026)". Library: src/research_swarm/runpod.py. RUNPOD_API_KEY is read from the host
environment or the private .env and never printed; it never reaches a pod.

Read-only (no cost):
    runpod_pod.py check [--output FILE]          key works, balance, spend limit, our pods, volumes,
                                                 H200 x4/x8 prices and availability, HF repo configs
    runpod_pod.py dry-run --model PRESET [...]   exact pod spec (vLLM key redacted) + catalog price
    runpod_pod.py status (--endpoint-file F | --pod-id ID)
    runpod_pod.py presets

Paid / state-changing (only with the owner's go-ahead for a run):
    runpod_pod.py up --model PRESET --endpoint-file runs/<run>/self-hosted-endpoint.json \\
        --network-volume-id VOL [--data-center DC]
    runpod_pod.py up --model PRESET --endpoint-file F --no-volume [--share-count 3 --share-run R1 ...]
        (no volume: weights download onto a large container disk at start, in parallel, before vLLM;
         --share-count N: N runs name the same record and are each charged 1/N of the pod's time)
    runpod_pod.py run --model PRESET --endpoint-file F --network-volume-id VOL -- <command ...>
        (up, run the command, then terminate the pod whatever happens)
    runpod_pod.py down (--endpoint-file F | --pod-id ID | --all) [--stop]
    runpod_pod.py prefetch --model PRESET --network-volume-id VOL --data-center DC
        (CPU pod downloads the weights into the volume so GPU time is not spent downloading)
    runpod_pod.py create-volume --name N --size-gb G --data-center DC [--type HIGH_PERFORMANCE]
    runpod_pod.py delete-volume --volume-id VOL --name N
        (permanent; only volumes named gdm-swarm-*, and the name must match)

No RunPod call (on the run's host, after the pod stopped):
    runpod_pod.py charge-tail --run-dir runs/<run> --stopped-at EPOCH (--config F | --budget-usd B)
        (charges the run's share of the pod time since its last charge until EPOCH; idempotent)

``--config RUN_CONFIG`` takes ``self_hosted.endpoint_file`` and ``self_hosted.served_model_name`` from
a run config (research_swarm.self_hosted).
"""
import argparse
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from research_swarm import runpod as rp  # noqa: E402

GPU_CHECKS = ((rp.DEFAULT_GPU_TYPE, 4), (rp.DEFAULT_GPU_TYPE, 8))


def _client(args):
    return rp.RunPodClient(rp.load_runpod_key(ROOT))


def _print(payload):
    print(json.dumps(payload, indent=2, default=str))


def _resolve_endpoint(args):
    endpoint, served = getattr(args, "endpoint_file", None), None
    if getattr(args, "config", None):
        block = (json.loads(Path(args.config).read_text()).get("self_hosted") or {})
        endpoint = endpoint or block.get("endpoint_file")
        served = block.get("served_model_name")
    if endpoint:
        endpoint = Path(endpoint)
        endpoint = endpoint if endpoint.is_absolute() else ROOT / endpoint
    return endpoint, served


def _run_budget(args):
    if getattr(args, "budget_usd", None) is not None:
        return args.budget_usd
    if getattr(args, "config", None):
        budget = json.loads(Path(args.config).read_text()).get("run_budget_usd")
        return str(budget) if budget is not None else None
    return None


def _spec(args, served_from_config=None):
    overrides = dict(gpu_type=args.gpu_type, gpu_count=args.gpu_count, cloud=args.cloud,
                     data_center_ids=[args.data_center] if args.data_center else None,
                     network_volume_id=args.network_volume_id, disk_gb=args.disk_gb,
                     max_model_len=args.max_model_len, gpu_memory_utilization=args.gpu_memory_utilization,
                     served_model_name=args.served_model_name,
                     extra_args=args.vllm_arg or None, image=args.image, max_hours=args.max_hours)
    if args.no_prefix_caching:
        overrides["prefix_caching"] = False
    if args.repo:
        if not args.family:
            raise SystemExit("--repo needs --family (" + ", ".join(sorted(rp.FAMILIES)) + ")")
        spec = rp.PodSpec(repo=args.repo, revision=args.revision, family=args.family,
                          gpu_count=args.gpu_count or 4, **{k: v for k, v in overrides.items()
                                                            if v is not None and k != "gpu_count"})
    elif not args.model:
        raise SystemExit("give --model PRESET (see `presets`) or --repo/--family")
    else:
        spec = rp.PodSpec.from_preset(args.model, revision=args.revision, **overrides)
    # The served name defaults to the repo id and must equal the run config's (research_swarm.self_hosted
    # refuses a mismatched record); a different name must be given explicitly with --served-model-name,
    # so a config for one checkpoint cannot silently relabel another.
    if served_from_config and spec.served_model_name != served_from_config:
        raise SystemExit(f"served model name {spec.served_model_name!r} differs from the config's "
                         f"{served_from_config!r} (wrong --model, or pass --served-model-name)")
    return spec


def cmd_presets(args):
    _print({name: {"repo": p.repo, "revision": p.revision, "family": p.family, "gpu_count": p.gpu_count,
                   "size_gb": p.size_gb, "note": p.note} for name, p in rp.PRESETS.items()})


def cmd_check(args):
    client = _client(args)
    report = {"checked_at": rp.utc_now_iso(), "api": rp.API_BASE, "key_works": False}
    report["balance"] = client.balance()
    report["key_works"] = True
    report["limits"] = client.limits()
    report["our_pods"] = [rp.summarize_pod(p) for p in rp.our_pods(client)]
    report["all_pods_count"] = len(client.list_pods())
    report["network_volumes"] = client.list_network_volumes()
    report["gpus"] = [rp.price_estimate(client, gpu, count) for gpu, count in GPU_CHECKS]
    report["volume_data_centers_with_h200"] = rp.volume_data_centers(client)
    if not args.skip_hf:
        names = args.check_model or ["glm53-flash-gaming-half", "glm53-flash", "dsv41-flash-gaming-half",
                                     "dsv41-flash-1017"]
        report["hf"] = []
        for name in names:
            preset = rp.PRESETS[name]
            try:
                report["hf"].append({"preset": name, **rp.check_hf_repo(preset.repo, preset.revision, preset.family)})
            except Exception as error:
                report["hf"].append({"preset": name, "error": f"{type(error).__name__}: {error}"})
    report["vllm_image"] = {"image": rp.VLLM_IMAGE, "digest": rp.VLLM_IMAGE_DIGEST,
                            "cuda": rp.GPU_CUDA_VERSIONS}
    _print(report)
    if args.output:
        rp.write_private_json(args.output, report)
    return 0


def cmd_dry_run(args):
    _, served = _resolve_endpoint(args)
    spec = _spec(args, served)
    out = {"note": "dry run: nothing created; vLLM --api-key redacted",
           "post": f"{rp.API_BASE}/pods", "body": spec.request_body(),
           "vllm_command": "vllm serve " + " ".join(spec.vllm_args()),
           "base_url_after_start": rp.proxy_base_url("<pod_id>"),
           "teardown": {"stopAt": spec.max_hours, "restarts": "NEVER", "on_failure": "terminate"}}
    if spec.network_volume_id is None:
        spec = _no_volume(spec, args)
        out.update(body=spec.request_body(), vllm_command=" ".join(spec.entrypoint_and_cmd()[1]))
        out["warning"] = (f"no --network-volume-id: weights download onto the {spec.disk_gb} GB container disk "
                          f"on every start (parallel, {spec.download_workers} workers, before vLLM)")
    if not args.offline:
        client = _client(args)
        out["price"] = rp.price_estimate(client, spec.gpu_type, spec.gpu_count, spec.cloud, hours=args.hours)
        out["volume_data_centers_with_gpu"] = rp.volume_data_centers(client, spec.gpu_type)
    _print(out)
    return 0


def cmd_up(args, *, then=None):
    endpoint, served = _resolve_endpoint(args)
    if not endpoint:
        raise SystemExit("--endpoint-file (or --config with self_hosted.endpoint_file) is required")
    spec = _spec(args, served)
    if spec.network_volume_id is None and not args.no_volume:
        raise SystemExit("--network-volume-id is required (or --no-volume to download into the container disk)")
    if spec.network_volume_id is None:
        spec = _no_volume(spec, args)
    vllm_key, generated = rp.ensure_self_hosted_key(ROOT)
    if generated:
        print(f"generated {rp.SELF_HOSTED_KEY_ENV} into the private .env (value not shown)")
    client = _client(args)
    shares = args.share_count or (len(args.share_run) if args.share_run else 1)
    if args.share_run and len(args.share_run) != shares:
        raise SystemExit("--share-run must be given once per share (--share-count)")
    with rp.PodSession(client, mode="terminate", run_dir=args.run_dir, budget_usd=_run_budget(args)) as session:
        rp.launch(client, spec, vllm_key, endpoint, session=session, health_timeout=args.health_timeout,
                  share_count=shares, share_runs=args.share_run)
        if then is None:
            session.release()  # keep running: `down`, the run wrapper or stopAt ends it
            print(f"pod left running until `down` or stopAt ({spec.max_hours:g} h)")
            return 0
        try:
            return subprocess.call(then)
        finally:
            session.close(reason="command finished")


def _no_volume(spec, args):
    """No network volume: a container disk sized for the weights (``no_volume_disk_gb``) unless --disk-gb
    asks for more, and the parallel download before vLLM unless --no-predownload."""
    weights_gb = rp.PRESETS[spec.preset].size_gb if spec.preset else 600
    disk = max(args.disk_gb or 0, rp.no_volume_disk_gb(weights_gb))
    return rp.with_overrides(spec, disk_gb=disk, predownload=not getattr(args, "no_predownload", False))


def cmd_charge_tail(args):
    """No RunPod call: charge this run's share of the pod time until --stopped-at (on the run's host)."""
    budget = _run_budget(args)
    if budget is None:
        raise SystemExit("give --budget-usd or --config (run_budget_usd)")
    result = rp.charge_pod_tail(args.run_dir, args.stopped_at, budget, log=None)
    _print({"run_dir": args.run_dir, "stopped_at": args.stopped_at,
            "result": result if result is not None else "no pod-time state in the run directory"})
    return 0


def cmd_run(args):
    if not args.command:
        raise SystemExit("give the command after --")
    command = args.command[1:] if args.command[0] == "--" else args.command
    return cmd_up(args, then=command)


def _pod_ids(args, client):
    if args.all:
        return [p["id"] for p in rp.our_pods(client) if p.get("status") != "TERMINATED"]
    if args.pod_id:
        return [args.pod_id]
    endpoint, _ = _resolve_endpoint(args)
    if not endpoint:
        raise SystemExit("give --pod-id, --endpoint-file, --config or --all")
    for path in (endpoint, rp.state_path(endpoint)):
        if path.is_file():
            return [json.loads(path.read_text())["pod_id"]]
    raise SystemExit(f"no endpoint record or pod state beside {endpoint}")


def cmd_status(args):
    client = _client(args)
    out = []
    vllm_key = rp.read_host_secret(ROOT, rp.SELF_HOSTED_KEY_ENV)
    for pod_id in _pod_ids(args, client):
        pod = client.get_pod(pod_id)
        entry = {"pod": rp.summarize_pod(pod, [vllm_key]) or {"id": pod_id, "status": "deleted"}}
        if pod and pod.get("status") == "RUNNING":
            code, ids = rp.served_models(rp.proxy_base_url(pod_id), vllm_key)
            entry["models"] = {"http_status": code, "ids": ids}
        if pod and pod.get("startedAt") and pod.get("cost"):
            started = datetime.datetime.fromisoformat(str(pod["startedAt"]).replace("Z", "+00:00"))
            hours = (datetime.datetime.now(datetime.timezone.utc) - started).total_seconds() / 3600
            entry["elapsed_hours"] = round(hours, 3)
            entry["approx_compute_usd_so_far"] = round(hours * pod["cost"], 2) if pod.get("status") == "RUNNING" else None
        out.append(entry)
    _print(out)
    return 0


def cmd_down(args):
    client = _client(args)
    failures = 0
    for pod_id in _pod_ids(args, client):
        try:
            rp.teardown(client, pod_id, mode="stop" if args.stop else "terminate", log=print)
        except Exception as error:
            failures += 1
            print(f"pod {pod_id}: teardown failed: {error}", file=sys.stderr)
    if not failures:
        rp.charge_pod_tail(args.run_dir, time.time(), _run_budget(args))
    return 1 if failures else 0


def cmd_prefetch(args):
    spec = _spec(args)
    if not spec.network_volume_id or not args.data_center:
        raise SystemExit("prefetch needs --network-volume-id and --data-center (one with CPU pods)")
    client = _client(args)
    with rp.PodSession(client) as session:
        print(rp.prefetch(client, spec, session=session, cpu_id=args.cpu_id, vcpus=args.vcpus,
                          data_center_id=args.data_center))
    return 0


def cmd_create_volume(args):
    client = _client(args)
    _print(client.create_network_volume(args.name, args.size_gb, args.data_center, args.type))
    return 0


def cmd_delete_volume(args):
    client = _client(args)
    deleted = client.delete_network_volume(args.volume_id, expected_name=args.name)
    gone = client.get_network_volume(args.volume_id) is None
    _print({"deleted": deleted, "confirmed_gone": gone})
    return 0 if gone else 1


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    def spec_args(p):
        p.add_argument("--model", help="preset name (`presets`)")
        p.add_argument("--repo"), p.add_argument("--revision"), p.add_argument("--family", choices=sorted(rp.FAMILIES))
        p.add_argument("--served-model-name")
        p.add_argument("--gpu-type", default=None)
        p.add_argument("--gpu-count", type=int)
        p.add_argument("--cloud", choices=("SECURE", "COMMUNITY"))
        p.add_argument("--data-center")
        p.add_argument("--network-volume-id")
        p.add_argument("--disk-gb", type=int)
        p.add_argument("--max-model-len", type=int)
        p.add_argument("--gpu-memory-utilization", type=float)
        p.add_argument("--no-prefix-caching", action="store_true")
        p.add_argument("--vllm-arg", action="append", help="extra vllm serve argument (repeatable)")
        p.add_argument("--image")
        p.add_argument("--max-hours", type=float, help=f"server-side stopAt (default {rp.DEFAULT_MAX_HOURS})")
        p.add_argument("--config", help="run config with a self_hosted block")
        p.add_argument("--endpoint-file")
        p.add_argument("--run-dir", help="run directory whose pod-time ledger is extended after the pod stops")
        p.add_argument("--budget-usd", help="the run's budget (default: --config run_budget_usd)")
        p.add_argument("--no-predownload", action="store_true",
                       help="no volume: let vLLM download the weights itself (default: parallel download first)")

    sub.add_parser("presets").set_defaults(func=cmd_presets)
    p = sub.add_parser("check")
    p.add_argument("--output")
    p.add_argument("--skip-hf", action="store_true")
    p.add_argument("--check-model", action="append", choices=sorted(rp.PRESETS))
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("dry-run")
    spec_args(p)
    p.add_argument("--hours", type=float, default=2.5)
    p.add_argument("--offline", action="store_true", help="skip the read-only price lookup")
    p.set_defaults(func=cmd_dry_run)
    for name, func in (("up", cmd_up), ("run", cmd_run)):
        p = sub.add_parser(name)
        spec_args(p)
        p.add_argument("--no-volume", action="store_true")
        p.add_argument("--share-count", type=int, help="runs sharing this pod (each charged 1/N of its time)")
        p.add_argument("--share-run", action="append", help="name of a run sharing the pod (repeat per share)")
        p.add_argument("--health-timeout", type=float, default=rp.DEFAULT_HEALTH_TIMEOUT)
        if name == "run":
            p.add_argument("command", nargs=argparse.REMAINDER)
        p.set_defaults(func=func)
    for name, func in (("status", cmd_status), ("down", cmd_down)):
        p = sub.add_parser(name)
        p.add_argument("--endpoint-file"), p.add_argument("--config"), p.add_argument("--pod-id")
        p.add_argument("--all", action="store_true", help=f"every pod named {rp.POD_NAME_PREFIX}* / "
                                                          f"{rp.PREFETCH_NAME_PREFIX}*")
        p.add_argument("--run-dir"), p.add_argument("--budget-usd")
        if name == "down":
            p.add_argument("--stop", action="store_true", help="stop (EXITED) instead of terminate")
        p.set_defaults(func=func)
    p = sub.add_parser("prefetch")
    spec_args(p)
    p.add_argument("--cpu-id", default="cpu3c")
    p.add_argument("--vcpus", type=int, default=8)
    p.set_defaults(func=cmd_prefetch)
    p = sub.add_parser("charge-tail")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--stopped-at", type=float, required=True, help="epoch seconds when the pod stopped")
    p.add_argument("--config"), p.add_argument("--budget-usd")
    p.set_defaults(func=cmd_charge_tail)
    p = sub.add_parser("create-volume")
    p.add_argument("--name", required=True)
    p.add_argument("--size-gb", type=int, required=True)
    p.add_argument("--data-center", required=True)
    p.add_argument("--type", choices=("STANDARD", "HIGH_PERFORMANCE"))
    p.set_defaults(func=cmd_create_volume)
    p = sub.add_parser("delete-volume")
    p.add_argument("--volume-id", required=True)
    p.add_argument("--name", required=True, help="the volume's name, as a check")
    p.set_defaults(func=cmd_delete_volume)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
