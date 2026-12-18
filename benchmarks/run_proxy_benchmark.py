"""Reproducible local benchmark runner for SentinelStack reverse proxy."""
import argparse
import csv
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import httpx
import psutil


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=1.0)
            if r.status_code < 500:
                return
        except Exception:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"Service at {url} did not become ready within {timeout}s")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--users", type=int, default=40)
    parser.add_argument("--spawn-rate", type=int, default=20)
    parser.add_argument("--warmup", type=str, default="3s")
    parser.add_argument("--run-time", type=str, default="15s")
    args = parser.parse_args()

    py = sys.executable
    up1_port = _free_port()
    up2_port = _free_port()
    gw_port = _free_port()

    upstreams_json = json.dumps([
        {
            "id": "bench-api",
            "load_balancing": "round_robin",
            "instances": [
                {"id": "up-1", "base_url": f"http://127.0.0.1:{up1_port}"},
                {"id": "up-2", "base_url": f"http://127.0.0.1:{up2_port}"},
            ],
            "health_check": {
                "enabled": True,
                "path": "/health",
                "interval_seconds": 5.0,
                "timeout_seconds": 1.0,
                "unhealthy_threshold": 3,
                "healthy_threshold": 2,
            },
        }
    ])
    routes_json = json.dumps([
        {"id": "fast", "path_prefix": "/api/v1/fast", "upstream_id": "bench-api", "rewrite_prefix": "/fast", "methods": ["GET"], "max_retries": 1},
        {"id": "items", "path_prefix": "/api/v1/items", "upstream_id": "bench-api", "rewrite_prefix": "/items", "methods": ["POST"], "max_retries": 0},
        {"id": "users", "path_prefix": "/api/v1/users", "upstream_id": "bench-api", "rewrite_prefix": "/users", "methods": ["GET"], "max_retries": 1},
        {"id": "large", "path_prefix": "/api/v2/large", "upstream_id": "bench-api", "rewrite_prefix": "/large", "methods": ["GET"], "max_retries": 0},
        {"id": "error", "path_prefix": "/api/v1/error", "upstream_id": "bench-api", "rewrite_prefix": "/error", "methods": ["GET"], "max_retries": 0},
    ])

    gw_env = os.environ.copy()
    gw_env.update({
        "ENV": "test",
        "SECRET_KEY": "benchmark-secret-key-local",
        "REDIS_URL": "redis://127.0.0.1:6399/0",
        "RATE_LIMIT_FAILURE_MODE": "fail_open",
        "REDIS_CIRCUIT_BREAKER_SECONDS": "300",
        "PROXY_UPSTREAMS": upstreams_json,
        "PROXY_ROUTES": routes_json,
    })

    procs = []
    tmpdir = tempfile.mkdtemp(prefix="sentinel_bench_")
    try:
        p_up1 = subprocess.Popen([py, "benchmarks/mock_upstream.py", "--port", str(up1_port), "--instance", "up-1"])
        p_up2 = subprocess.Popen([py, "benchmarks/mock_upstream.py", "--port", str(up2_port), "--instance", "up-2"])
        procs.extend([p_up1, p_up2])

        _wait_ready(f"http://127.0.0.1:{up1_port}/health")
        _wait_ready(f"http://127.0.0.1:{up2_port}/health")

        p_gw = subprocess.Popen(
            [
                py, "-m", "uvicorn", "sentinelstack.gateway.main:app",
                "--host", "127.0.0.1", "--port", str(gw_port),
                "--log-level", "warning", "--no-access-log",
            ],
            env=gw_env,
        )
        procs.append(p_gw)
        _wait_ready(f"http://127.0.0.1:{gw_port}/health")

        # Warm-up pass
        subprocess.run(
            [
                py, "-m", "locust", "-f", "benchmarks/locust_proxy.py",
                "--headless", "--host", f"http://127.0.0.1:{gw_port}",
                "-u", "10", "-r", "10", "-t", args.warmup, "--only-summary",
            ],
            check=False,
            stdout=subprocess.DEVNULL,
        )

        # Resource sampler during main benchmark (include child worker process on Windows venv)
        gw_root = psutil.Process(p_gw.pid)
        tracked_procs = {}

        def _refresh_procs():
            current = [gw_root] + gw_root.children(recursive=True)
            for pr in current:
                if pr.pid not in tracked_procs:
                    try:
                        pr.cpu_percent(interval=None)
                        tracked_procs[pr.pid] = pr
                    except psutil.Error:
                        pass
            return list(tracked_procs.values())

        _refresh_procs()
        cpu_samples = []
        rss_samples_mb = []
        stop_sampling = threading.Event()

        def _sample():
            while not stop_sampling.is_set():
                time.sleep(0.5)
                procs_now = _refresh_procs()
                total_cpu = 0.0
                total_rss = 0.0
                for pr in procs_now:
                    try:
                        total_cpu += pr.cpu_percent(interval=None)
                        total_rss += pr.memory_info().rss / (1024 * 1024)
                    except psutil.Error:
                        pass
                if total_rss > 0:
                    cpu_samples.append(total_cpu)
                    rss_samples_mb.append(total_rss)

        sampler = threading.Thread(target=_sample, daemon=True)
        sampler.start()

        csv_prefix = os.path.join(tmpdir, "bench")
        try:
            subprocess.run(
                [
                    py, "-m", "locust", "-f", "benchmarks/locust_proxy.py",
                    "--headless", "--host", f"http://127.0.0.1:{gw_port}",
                    "-u", str(args.users), "-r", str(args.spawn_rate),
                    "-t", args.run_time, "--csv", csv_prefix, "--only-summary",
                ],
                check=False,
            )
        finally:
            stop_sampling.set()
            sampler.join(timeout=2.0)

        stats_path = f"{csv_prefix}_stats.csv"
        with open(stats_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

        agg = next(r for r in rows if r["Name"] == "Aggregated")
        summary = {
            "users": args.users,
            "run_time": args.run_time,
            "total_requests": int(agg["Request Count"]),
            "failures": int(agg["Failure Count"]),
            "rps": round(float(agg["Requests/s"]), 2),
            "avg_ms": round(float(agg["Average Response Time"]), 2),
            "p50_ms": round(float(agg["50%"]), 2),
            "p90_ms": round(float(agg["90%"]), 2),
            "p95_ms": round(float(agg["95%"]), 2),
            "p99_ms": round(float(agg["99%"]), 2),
            "avg_cpu_pct": round(sum(cpu_samples) / len(cpu_samples), 1) if cpu_samples else None,
            "peak_cpu_pct": round(max(cpu_samples), 1) if cpu_samples else None,
            "avg_rss_mb": round(sum(rss_samples_mb) / len(rss_samples_mb), 1) if rss_samples_mb else None,
            "peak_rss_mb": round(max(rss_samples_mb), 1) if rss_samples_mb else None,
        }
        print("BENCHMARK_SUMMARY=" + json.dumps(summary, indent=2))
    finally:
        for p in reversed(procs):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()


if __name__ == "__main__":
    main()
