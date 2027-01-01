"""Closed-loop load test for the prediction service.

`concurrency` simulated clients each send a request, wait for the answer, and send the next one, for
`seconds` seconds. Records the latency of every request (client side), the throughput, and the CPU and
memory of the server processes while the test runs.

    python loadtest.py --url http://127.0.0.1:8000 --concurrency 16 --batch 100 --seconds 10 --payload matches.json

Run it as its own process (as notebook 18 does), so the load generator does not share the notebook's
Python process; it still shares the machine's CPU with the server.
"""
import argparse
import asyncio
import json
import threading
import time
from collections import Counter

import httpx
import numpy as np
import psutil


def server_processes(pid):
    """The uvicorn process and its worker processes."""
    p = psutil.Process(pid)
    return [p] + p.children(recursive=True)


class ResourceSampler(threading.Thread):
    """Samples total CPU (% of one core) and memory (RSS) of the server processes every `interval` seconds."""

    def __init__(self, pid, interval=0.5):
        super().__init__(daemon=True)
        self.pid, self.interval, self.samples, self.running = pid, interval, [], True

    def run(self):
        procs = server_processes(self.pid)
        for p in procs:
            p.cpu_percent(None)                      # first call starts the measurement
        while self.running:
            time.sleep(self.interval)
            cpu = rss = 0.0
            for p in procs:
                try:
                    cpu += p.cpu_percent(None)
                    rss += p.memory_info().rss
                except psutil.NoSuchProcess:
                    pass
            self.samples.append((cpu, rss / 2**20))

    def stop(self):
        self.running = False
        self.join()
        if not self.samples:
            return {}
        cpu, rss = np.array(self.samples).T
        return {"server_cpu_mean_pct": float(cpu.mean()), "server_cpu_max_pct": float(cpu.max()),
                "server_rss_max_mb": float(rss.max())}


async def _client(client, url, body, deadline, latencies, errors, workers):
    while time.perf_counter() < deadline:
        t0 = time.perf_counter()
        try:
            r = await client.post(url, content=body, headers={"content-type": "application/json"})
            ok = r.status_code == 200
            workers[r.headers.get("x-worker-pid", "?")] += 1
        except httpx.HTTPError:
            ok = False
        (latencies if ok else errors).append(time.perf_counter() - t0)


async def _run(url, matches, concurrency, seconds, warmup_seconds):
    body = json.dumps({"matches": matches}).encode()
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(limits=limits, timeout=60) as client:
        warm = []                                       # open the connections before measuring
        await asyncio.gather(*[_client(client, url, body, time.perf_counter() + warmup_seconds, warm, [], Counter())
                               for _ in range(concurrency)])
        latencies, errors, workers = [], [], Counter()
        t0 = time.perf_counter()
        await asyncio.gather(*[_client(client, url, body, t0 + seconds, latencies, errors, workers)
                               for _ in range(concurrency)])
        elapsed = time.perf_counter() - t0
    return latencies, errors, elapsed, workers


def run_load(url, matches, concurrency, seconds=10, server_pid=None, warmup_seconds=1.0):
    """One load-test scenario. Returns latency percentiles (ms), throughput and server resources."""
    sampler = ResourceSampler(server_pid) if server_pid else None
    if sampler:
        sampler.start()
    latencies, errors, elapsed, workers = asyncio.run(_run(url, matches, concurrency, seconds, warmup_seconds))
    resources = sampler.stop() if sampler else {}
    lat = np.array(latencies) * 1000
    n = len(lat)
    return {"concurrency": concurrency, "batch": len(matches), "requests": n, "errors": len(errors),
            "seconds": elapsed, "requests_per_s": n / elapsed, "matches_per_s": n * len(matches) / elapsed,
            "latency_p50_ms": float(np.percentile(lat, 50)) if n else None,
            "latency_p95_ms": float(np.percentile(lat, 95)) if n else None,
            "latency_p99_ms": float(np.percentile(lat, 99)) if n else None,
            "latency_mean_ms": float(lat.mean()) if n else None,
            # how evenly the requests were spread over the worker processes (1.0 = all on one worker)
            "workers_used": len(workers), "busiest_worker_share": max(workers.values()) / sum(workers.values()) if workers else None,
            **resources}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--payload", required=True, help="JSON file with a list of match objects")
    ap.add_argument("--batch", type=int, default=1)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--server-pid", type=int, default=None, help="uvicorn process id, to measure its CPU and memory")
    args = ap.parse_args()
    matches = json.load(open(args.payload))[: args.batch]
    result = run_load(args.url.rstrip("/") + "/predict", matches, args.concurrency, args.seconds, args.server_pid)
    print(json.dumps(result))
