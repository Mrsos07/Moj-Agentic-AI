"""Browser-pool load test: N concurrent sessions on ONE node (real Chrome, local HTTP server, no X).

    python scripts/browser_load_test.py --sessions 10 20 40 [--navs 5] [--json out.json]

Per N: a pool of N workers, two waves of N concurrent tasks (wave 1 launches the browsers, wave 2 reuses
them); each task opens its own context and does ``--navs`` navigations of a ~200 KB page with scripts.
Reports wall time, task/navigation p50/p95, failures, peak browser RSS and file descriptors, and system CPU.
Size the node from these numbers, not from a guess: real X pages are heavier than the local page.
"""
import argparse
import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")
os.environ.setdefault("X_BROWSER_ENGINE", "patchright")
os.environ["BROWSER_POOL"] = "1"
os.environ.setdefault("BROWSER_QUEUE_WAIT_SECONDS", "600")

import psutil  # noqa: E402

from app.core import captcha_browser as CB  # noqa: E402

BP = CB.pool_module()
_PAGE = ("<html><body>" + "".join(f"<div class='r'>row {i} " + "x" * 180 + "</div>" for i in range(1000))
         + "<script>let s=0;for(let i=0;i<2e6;i++)s+=i;document.title='t'+s</script></body></html>").encode()


class _H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(_PAGE)))
        self.end_headers()
        self.wfile.write(_PAGE)

    def log_message(self, *a):
        pass


def pct(values, q):
    values = sorted(values)
    return round(values[min(len(values) - 1, int(q * len(values)))], 3) if values else None


def run(n: int, navs: int, url: str):
    pool = BP.reset(n)
    nav_times, task_times, errors = [], [], []
    lock = threading.Lock()
    peak = {"rss_mb": 0.0, "fds": 0, "cpu": 0.0, "browsers": 0}
    stop = threading.Event()

    def sample():
        psutil.cpu_percent(None)
        while not stop.wait(0.5):
            s = pool.stats()
            peak["rss_mb"] = max(peak["rss_mb"], s["rss_mb"])
            peak["fds"] = max(peak["fds"], s["fds"])
            peak["browsers"] = max(peak["browsers"], s["active_browsers"])
            peak["cpu"] = max(peak["cpu"], psutil.cpu_percent(None))

    def one():
        with CB.sync_playwright() as p:
            browser = CB.launch_browser(p, headless=True)
            try:
                page = browser.new_context().new_page()
                for _ in range(navs):
                    t0 = time.monotonic()
                    page.goto(url, wait_until="load", timeout=60_000)
                    with lock:
                        nav_times.append(time.monotonic() - t0)
            finally:
                browser.close()

    def submit():
        t0 = time.monotonic()
        try:
            pool.submit(one)
            with lock:
                task_times.append(time.monotonic() - t0)
        except Exception as e:  # noqa: BLE001
            with lock:
                errors.append(f"{type(e).__name__}: {str(e).splitlines()[0][:120]}")

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    waves = []
    for wave in (1, 2):
        nav_times.clear()
        task_times.clear()
        t0 = time.monotonic()
        threads = [threading.Thread(target=submit) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        waves.append({"wave": wave, "wall_s": round(time.monotonic() - t0, 2),
                      "task_p50": pct(task_times, .5), "task_p95": pct(task_times, .95),
                      "nav_p50": pct(nav_times, .5), "nav_p95": pct(nav_times, .95),
                      "navs": len(nav_times), "errors": len(errors)})
    stop.set()
    sampler.join()
    counters = pool.stats()["counters"]
    pool.shutdown(30)
    return {"sessions": n, "waves": waves, "peak": peak, "errors": errors[:5],
            "launched": counters.get("launched", 0), "reused": counters.get("reused", 0),
            "crashes": counters.get("crashes", 0)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", type=int, nargs="+", default=[10, 20, 40])
    ap.add_argument("--navs", type=int, default=5)
    ap.add_argument("--json")
    a = ap.parse_args()
    http.server.ThreadingHTTPServer.request_queue_size = 512     # the default backlog of 5 refuses bursts
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    vm = psutil.virtual_memory()
    print(f"node: {os.cpu_count()} CPU, {vm.total / 2**30:.1f} GB RAM ({vm.available / 2**30:.1f} GB free), "
          f"engine {CB._stealth.engine()}")
    results = []
    for n in a.sessions:
        r = run(n, a.navs, url)
        results.append(r)
        w1, w2 = r["waves"]
        print(f"N={n:>3} | launch wave {w1['wall_s']}s, reuse wave {w2['wall_s']}s | nav p50/p95 "
              f"{w2['nav_p50']}/{w2['nav_p95']}s | task p95 {w2['task_p95']}s | errors {len(r['errors'])} | "
              f"peak RSS {r['peak']['rss_mb']:.0f} MB ({r['peak']['rss_mb'] / max(n, 1):.0f}/session), "
              f"FDs {r['peak']['fds']}, CPU {r['peak']['cpu']:.0f}% | launched {r['launched']} reused {r['reused']} "
              f"crashes {r['crashes']}")
    if a.json:
        Path(a.json).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    srv.shutdown()


if __name__ == "__main__":
    main()
