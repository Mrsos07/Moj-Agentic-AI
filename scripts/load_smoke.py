"""Load smoke through the full proxy: N concurrent clients hit /health/ready and authenticated reads.

    python scripts/load_smoke.py --base http://127.0.0.1:80 --email … --password … [--requests 400]
                                 [--concurrency 20] [--p95 1.5]

Fails (exit 1) on any 5xx / connection error or when p95 exceeds --p95 seconds. Prints JSON with p50/p95/p99 per
endpoint. It is a smoke test for regressions, not capacity planning (see scripts/browser_load_test.py for that).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import sys
import time

import httpx


def pct(values, q):
    values = sorted(values)
    return round(values[min(len(values) - 1, int(q * len(values)))], 3) if values else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:80")
    ap.add_argument("--email", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--requests", type=int, default=400)
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--p95", type=float, default=1.5)
    a = ap.parse_args(argv)
    with httpx.Client(base_url=a.base, timeout=30) as c:
        r = c.post("/api/auth/login", json={"email": a.email, "password": a.password})
        r.raise_for_status()
        token = r.json().get("access_token")
    paths = ["/health/ready", "/api/aeos/agents", "/api/conversations/", "/api/aeos/team"]
    lat = {p: [] for p in paths}
    errors = []
    # one pooled client shared by all workers (keep-alive) — a new client per request measured the client, not us
    shared = httpx.Client(base_url=a.base, timeout=30,
                          limits=httpx.Limits(max_connections=a.concurrency, max_keepalive_connections=a.concurrency))

    def hit(i):
        path = paths[i % len(paths)]
        headers = {} if path.startswith("/health") else {"Authorization": f"Bearer {token}"}
        t0 = time.perf_counter()
        try:
            resp = shared.get(path, headers=headers)
            dt = time.perf_counter() - t0
            if resp.status_code >= 500:
                errors.append(f"{path} {resp.status_code}")
            return path, dt
        except httpx.HTTPError as e:
            errors.append(f"{path} {type(e).__name__}")
            return path, None

    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(a.concurrency) as pool:
        for path, dt in pool.map(hit, range(a.requests)):
            if dt is not None:
                lat[path].append(dt)
    wall = time.perf_counter() - t0
    shared.close()
    every = [x for v in lat.values() for x in v]
    report = {"requests": a.requests, "concurrency": a.concurrency, "wall_s": round(wall, 2),
              "rps": round(a.requests / wall, 1), "errors": errors[:20], "error_count": len(errors),
              "p50": pct(every, .5), "p95": pct(every, .95), "p99": pct(every, .99),
              "by_path": {p: {"n": len(v), "p95": pct(v, .95)} for p, v in lat.items()}}
    report["ok"] = not errors and (report["p95"] or 0) <= a.p95
    print(json.dumps(report, indent=1))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
