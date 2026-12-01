"""Browser pool (P0-8): reuse, per-task context isolation, limits, timeouts, crash recovery, affinity,
egress policy and metrics — against a real Chrome (headless) and a local HTTP server. No X, no cookies."""
import http.server
import os
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8")
os.environ.setdefault("X_BROWSER_ENGINE", "patchright")
os.environ["BROWSER_POOL"] = "1"
os.environ["CAPTCHA_PROXY"] = ""
os.environ["PROXY_ROTATION"] = "0"

from app.core import captcha_browser as CB  # noqa: E402

BP = CB.pool_module()
failures = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


class _H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"<html><body><h1>ok</h1><script>document.cookie='seen=1'</script></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}/"


def task(fn):
    """A task as the X modules write it: sync_playwright → launch_browser → context → close."""
    def run():
        with CB.sync_playwright() as p:
            browser = CB.launch_browser(p, headless=True)
            try:
                return fn(browser)
            finally:
                browser.close()
    return run


def visit(browser):
    ctx = browser.new_context()
    page = ctx.new_page()
    t0 = time.monotonic()
    page.goto(URL)
    BP.get().record_nav(time.monotonic() - t0, True)
    return {"cookies": [c["name"] for c in ctx.cookies()], "thread": threading.current_thread().name}


def configure(size, **env):
    for k, v in env.items():
        os.environ[k] = str(v)
    return BP.reset(size)


print("1) reuse of one browser process across tasks")
pool = configure(1, BROWSER_MAX_TASKS=50, BROWSER_TASK_TIMEOUT_SECONDS=60)
r1 = pool.submit(task(visit))
r2 = pool.submit(task(visit))
c = pool.stats()["counters"]
check("first task launched a browser", c.get("launched") == 1, c)
check("second task reused it (no new launch)", c.get("reused") == 1 and c.get("launched") == 1, c)
check("tasks ran on the pool worker thread", r1["thread"].startswith("browser-pool-"), r1["thread"])

print("2) every task gets a fresh context — no state leaks between sessions")
check("task 1 saw its own cookie", r1["cookies"] == ["seen"], r1)
seen_before = pool.submit(task(lambda b: [c["name"] for c in b.new_context().cookies()]))
check("a new task starts with no cookies from the previous one", seen_before == [], seen_before)
s = pool.stats()
check("all task contexts closed after the tasks", s["open_contexts"] == 0, s["open_contexts"])
check("the browser stays alive for the next task", s["active_browsers"] == 1, s["active_browsers"])

print("3) max pages per context")
pool = configure(1, BROWSER_MAX_PAGES=3)


def popups(browser):
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(URL)
    for _ in range(6):
        page.evaluate(f"window.open('{URL}')")
    page.wait_for_timeout(1500)
    return len(ctx.pages)


n_pages = pool.submit(task(popups))
check("extra pages beyond BROWSER_MAX_PAGES were closed", n_pages <= 3, n_pages)

print("4) task timeout kills the stuck browser; the worker recovers")
pool = configure(1)
t0 = time.monotonic()
try:
    pool.submit(task(lambda b: b.new_context().new_page().wait_for_timeout(60_000)), timeout=3)
    check("stuck task raised TimeoutError", False)
except TimeoutError as e:
    check("stuck task raised TimeoutError after ~3 s", time.monotonic() - t0 < 10, str(e))
after = pool.submit(task(visit))
c = pool.stats()["counters"]
check("next task on the same worker succeeded", after["cookies"] == ["seen"], after)
check("timeout counted and the dead browser replaced", c.get("timeouts") == 1 and c.get("launched", 0) >= 2, c)

print("5) browser crash between tasks → recycled and relaunched")
pool.workers[0].kill()
time.sleep(1)
after = pool.submit(task(visit))
c = pool.stats()["counters"]
check("task after a crash succeeded", after["cookies"] == ["seen"], after)
check("crashed browser recycled", c.get("recycled_crashed", 0) >= 1, c)

print("6) max tasks per browser process → recycled")
pool = configure(1, BROWSER_MAX_TASKS=2)
for _ in range(3):
    pool.submit(task(visit))
c = pool.stats()["counters"]
check("third task got a fresh browser (max_tasks=2)", c.get("recycled_max_tasks") == 1 and c.get("launched") == 2, c)
os.environ["BROWSER_MAX_TASKS"] = "50"

print("7) concurrency limit and saturation")
pool = configure(2)
active, peak, lock = [0], [0], threading.Lock()


def slow(browser):
    with lock:
        active[0] += 1
        peak[0] = max(peak[0], active[0])
    try:
        visit(browser)
        time.sleep(1.5)
    finally:
        with lock:
            active[0] -= 1


threads = [threading.Thread(target=pool.submit, args=(task(slow),)) for _ in range(5)]
for t in threads:
    t.start()
time.sleep(0.5)
try:
    pool.submit(task(visit), wait=0.3)
    check("submit with a short wait raised PoolSaturated", False)
except BP.PoolSaturated:
    check("submit with a short wait raised PoolSaturated while both workers were busy", True)
for t in threads:
    t.join()
check("never more than BROWSER_POOL_SIZE tasks at once", peak[0] == 2, peak[0])

print("8) session affinity")
r_a = pool.submit(task(visit), affinity="acct_a")
r_b = pool.submit(task(visit), affinity="acct_a")
check("same account went back to the same idle worker", r_a["thread"] == r_b["thread"], (r_a, r_b))
check("affinity hit counted", pool.stats()["counters"].get("affinity_hits", 0) >= 1)

print("9) nested X call on a worker runs inline (no self-deadlock)")
inner = pool.submit(lambda: pool.submit(lambda: threading.current_thread().name), timeout=20)
check("nested submit ran inline on the same worker", inner.startswith("browser-pool-"), inner)

print("10) sync_bridge.run_sync routes X calls through the pool")
from app.x.modules.sync_bridge import run_sync  # noqa: E402

name = run_sync(lambda storage_state_path: threading.current_thread().name, storage_state_path="acct_z.json")
check("run_sync executed on a pool worker", name.startswith("browser-pool-"), name)

print("11) egress policy (SSRF / local files) on the authenticated context")
from app.aeos.security.browser import permitted  # noqa: E402

for bad in ("http://x.com/", "https://169.254.169.254/", "https://127.0.0.1/", "https://x.com.evil.com/",
            "https://user@x.com/", "file:///etc/passwd", "https://x.com:8443/", "data:text/html,hi"):
    check(f"denied {bad}", not permitted(bad))
for good in ("https://x.com/home", "https://pbs.twimg.com/a.jpg", "https://api.x.com/1.1/x"):
    check(f"allowed {good}", permitted(good))


def blocked(browser):
    from app.aeos.security.browser import restrict
    ctx = restrict(browser.new_context(accept_downloads=False, service_workers="block"))
    page = ctx.new_page()
    try:
        page.goto(URL, timeout=8000)
        return "loaded"
    except Exception as e:  # noqa: BLE001
        return str(e).splitlines()[0]


res = pool.submit(task(blocked))
check("restricted context cannot load a local/internal URL", "ERR_BLOCKED_BY_CLIENT" in res, res)

print("12) metrics")
s = pool.stats()
for key in ("active_browsers", "open_contexts", "rss_mb", "fds", "crash_rate", "latency_s", "counters", "workers"):
    check(f"stats has {key}", key in s)
check("navigation p95 measured", (s["latency_s"]["nav"]["p95"] or 0) > 0, s["latency_s"]["nav"])
check("browser memory footprint measured", s["rss_mb"] > 0, s["rss_mb"])

BP.reset(1).shutdown(10)
srv.shutdown()
print("\n" + ("✅ كل الفحوص نجحت" if not failures else f"❌ فشل {len(failures)}: {failures}"))
sys.exit(1 if failures else 0)
