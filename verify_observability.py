"""Observability (P1-12) on a disposable PostgreSQL: log redaction/correlation/sampling, spans and parent/child
traces, HTTP middleware (X-Trace-Id, histograms), /metrics (+ token, + non-API roles), ops snapshot gauges and alerts
(queue lag, stale leases, DLQ, failed checkpoints, failed indexing), rules parity with deploy/prometheus/alerts.yml,
and the end-to-end diagnosis of one request (owner-scoped)."""
from __future__ import annotations

import io
import json
import logging
import os
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
os.environ.pop("OTEL_EXPORTER_OTLP_ENDPOINT", None)
os.environ.pop("METRICS_TOKEN", None)
os.environ["OBS_SNAPSHOT_SECONDS"] = "0"

from app.db.testing import bind_app, temp_database  # noqa: E402

engine = temp_database()
bind_app(engine)
from scripts.security_fixture import setup  # noqa: E402

setup(61, [("o1", "alpha")], create_db=False)

from app.core import observability as OBS  # noqa: E402
from app.db import database  # noqa: E402
from app.db import models as M  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


OBS.init("moj-test", "t1")
buf = io.StringIO()
h = logging.StreamHandler(buf)
for f in (OBS.CorrelationFilter(), OBS.RedactFilter(), OBS.SampleFilter()):
    h.addFilter(f)
h.setFormatter(logging.Formatter(OBS._FORMAT))
log = logging.getLogger("verify.obs")
log.addHandler(h)
log.setLevel(logging.INFO)
log.propagate = False

print("1) log redaction")
# Samples are built at runtime from dummy characters: no real key, and nothing for the publish secret scan to match.
_OR = "sk-or-v1-" + "0123456789abcdef" * 2
_CB = "cb_" + "f" * 32
_JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0" + "." + "dozjgNryP4J3jVmNHl0w5N"
_TG = "1234567890" + ":" + "AAH" + "x" * 32
_PG = "postgresql://moj:" + "Super" + "Secret99" + "@db:5432/moj"
secrets = {
    "bearer": "Authorization: Bearer " + "abcdefghijklmnop" + "1234567890",
    "jwt": "token " + _JWT,
    "openrouter": "key " + _OR,
    "cloak": _CB,
    "x_cookie": "auth_token=" + "deadbeefcafebabe1234" + " ct0=" + "abcdef0123456789",
    "url_password": _PG,
    "telegram": "bot " + _TG,
}
for name, line in secrets.items():
    log.info("leak test %s: %s", name, line)
out = buf.getvalue()
for needle in ("abcdefghijklmnop1234567890", _JWT[:30], _OR[:25], _CB[3:], "deadbeefcafebabe1234",
               "abcdef0123456789", "SuperSecret99", _TG.split(":")[1]):
    check(f"secret removed from logs: {needle[:14]}…", needle not in out)
try:
    raise RuntimeError("failed with password=" + "hunter2" * 2)
except RuntimeError:
    log.exception("boom")
check("secret removed from tracebacks too", "hunter2hunter2" not in buf.getvalue())

print("2) correlation ids + trace id in every log line")
buf.truncate(0)
buf.seek(0)
with OBS.span("cycle", cycle_id="cyc-42", agent_id="emp-7", user_id=61, workflow_id="wf-9"):
    log.info("inside the cycle")
line = buf.getvalue()
check("cycle/agent/user/workflow ids on the log line",
      all(x in line for x in ("cycle=cyc-42", "agent=emp-7", "user=61", "wf=wf-9")), line)
check("trace id on the log line", "trace=-" not in line and "trace=" in line, line)

print("3) sampling")
buf.truncate(0)
buf.seek(0)
os.environ["LOG_SAMPLE_PER_MINUTE"] = "10"
for _ in range(50):
    log.info("same noisy line")
for _ in range(15):
    log.warning("same warning")
check("repeated INFO sampled to the per-minute limit", buf.getvalue().count("same noisy line") == 10)
check("warnings are never sampled", buf.getvalue().count("same warning") == 15)

print("4) spans: parent/child, ids as attributes, errors")
with OBS.span("cycle", cycle_id="cyc-77", agent_id="emp-1"):
    with OBS.span("phase.decide", phase="decide"):
        pass
    try:
        with OBS.span("phase.execute", phase="execute"):
            raise ValueError("x")
    except ValueError:
        pass
spans = OBS.recent_spans(contains="cyc-77")
names = {s["name"]: s for s in spans}
check("cycle and phase spans recorded", {"cycle", "phase.decide", "phase.execute"} <= set(names), list(names))
check("phases are children of the cycle (same trace)",
      names["phase.decide"]["trace_id"] == names["cycle"]["trace_id"]
      and names["phase.decide"]["parent"] == names["cycle"]["span_id"])
check("child spans inherit correlation ids", names["phase.decide"]["attrs"].get("cycle_id") == "cyc-77")
check("failing span marked ERROR", names["phase.execute"]["status"] == "ERROR")

print("5) HTTP middleware and /metrics")
from starlette.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)
r = client.get("/health")
check("response carries X-Trace-Id", len(r.headers.get("X-Trace-Id", "")) == 32, dict(r.headers))
check("no token + external client → /metrics refused", client.get("/metrics").status_code == 403)
os.environ["METRICS_TOKEN"] = "t" * 32
AUTH = {"Authorization": "Bearer " + "t" * 32}
m = client.get("/metrics", headers=AUTH)
body = m.text
check("/metrics serves Prometheus text", m.status_code == 200 and "moj_http_request_seconds_bucket" in body)
check("HTTP histogram labelled by route template", 'route="/health"' in body)
for g in ("moj_queue_lag_seconds", "moj_stale_leases", "moj_dlq_jobs", "moj_failed_checkpoints_24h",
          "moj_db_pool_checked_out", "moj_bulkheads_llm_in_use", "moj_http_5m_p95_s"):
    check(f"gauge {g} exported", g in body)
check("METRICS_TOKEN set → 401 without bearer", client.get("/metrics").status_code == 401)
check("…and 200 with it", client.get("/metrics", headers=AUTH).status_code == 200)
internal = TestClient(app, client=("10.0.3.7", 5555))
os.environ.pop("METRICS_TOKEN")
check("no token + internal network (Prometheus) → allowed", internal.get("/metrics").status_code == 200)
os.environ["METRICS_TOKEN"] = "t" * 32
from app.core import service_runtime as SR  # noqa: E402

orig = SR.has
SR.has = lambda role: False
check("non-API roles still expose /metrics", client.get("/metrics", headers=AUTH).status_code == 200)
check("…but not the API", client.get("/api/aeos/ops").status_code == 404)
SR.has = orig
os.environ.pop("METRICS_TOKEN")

print("6) ops snapshot + alerts on real rows")
now = datetime.utcnow()
db = database.SessionLocal()


def job(**kw):
    base = dict(job_id=uuid.uuid4().hex[:16], employee_id="o1", event_type="manual", event_payload="{}",
                status="QUEUED", priority=5, attempts=0, created_at=now, tenant_id=61, updated_at=now)
    base.update(kw)
    return M.ExecutionJobRecord(**{k: v for k, v in base.items() if hasattr(M.ExecutionJobRecord, k)})


db.add(job(created_at=now - timedelta(seconds=900)))
db.add(job(status="RUNNING", lease_expires_at=now - timedelta(minutes=5), started_at=now - timedelta(minutes=10)))
db.add(job(status="FAILED", dead_letter=True))
for i in range(6):
    db.add(M.TaskCheckpoint(id=f"ck{i}", kind="chat", user_id=61, title="t", status="interrupted", phase="x",
                            request="{}", state="{}", attempts=0, created_at=now, updated_at=now))
db.add(M.MemoryOutbox(item_key="k", record_table="agent_memories", record_id=1, scope="u", op="upsert",
                      status="DEAD", seq=1, attempts=9, available_at=now, created_at=now, updated_at=now))
db.commit()
db.close()
snap = OBS.ops_snapshot(force=True)
g = snap["gauges"]
check("queue lag measured from the oldest QUEUED job", g["queue_lag_seconds"] >= 890, g["queue_lag_seconds"])
check("stale lease counted", g["stale_leases"] == 1, g["stale_leases"])
check("dead-lettered job counted", g["dlq_jobs"] == 1)
check("failed checkpoints counted", g["failed_checkpoints_24h"] == 6)
fired = {a["alert"] for a in snap["alerts"]}
for a in ("QueueLagHigh", "StaleLeases", "JobsDeadLettered", "FailedCheckpoints", "MemoryIndexingFailed"):
    check(f"alert {a} firing", a in fired, sorted(fired))
check("no HTTP alert without traffic volume", "HttpErrorRate" not in fired)

print("7) rules parity with deploy/prometheus/alerts.yml")
yml = Path("deploy/prometheus/alerts.yml").read_text(encoding="utf-8")
missing = [name for name, *_ in OBS.RULES if f"alert: {name}" not in yml]
check("every in-process rule exists in alerts.yml", not missing, missing)

print("8) diagnosis: one request end to end, owner-scoped")
db = database.SessionLocal()
wid, sid, tid, jid = "wf_diag", "st_diag", "task_diag", "job_diag"
db.add(M.TaskCheckpoint(id=tid, kind="campaign", user_id=61, title="حملة", status="running", phase="dispatch",
                        request="{}", state="{}", attempts=0, created_at=now - timedelta(minutes=5), updated_at=now))
db.add(M.Workflow(id=wid, kind="campaign", user_id=61, title="حملة", status="RUNNING", correlation_id=tid, deadline_at=now + timedelta(minutes=40),
                  created_at=now - timedelta(minutes=5), updated_at=now))
db.add(M.WorkflowStep(id=sid, workflow_id=wid, seq=1, employee_id="o1", handle="h", action="post", label="l",
                      payload_json="{}", expected_caps_json="[]", lease_token=0, status="SUCCEEDED", attempts=1, max_attempts=3, task_id=tid,
                      result_url="https://x.com/a/status/1", created_at=now - timedelta(minutes=4),
                      updated_at=now - timedelta(minutes=2)))
db.add(job(job_id=jid, status="COMPLETED", event_payload=json.dumps({"workflow_step_id": sid, "task_id": tid}),
           started_at=now - timedelta(minutes=4)))
db.add(M.ActionJournalRecord(idempotency_key="ik_diag", job_id=jid, cycle_id=jid, employee_id="o1", capability="x.post",
                       target="tweet", status="SUCCEEDED", fence_token=1, request_json="{}", result_json="{}",
                       created_at=now - timedelta(minutes=3), updated_at=now - timedelta(minutes=3),
                       workflow_step_id=sid))
db.add(M.LLMUsage(created_at=now - timedelta(minutes=3, seconds=30), provider="openrouter", model="m", task="write",
                  user_id=61, agent_id="o1", cycle_id=jid, prompt_tokens=10, completion_tokens=5,
                  estimated_cost_usd=0.0001, latency_ms=900, status="ok", attempts=1, cached=False, output_chars=20))
db.add(M.RealtimeOutbox(user_id=61, payload=json.dumps({"type": "assistant_message", "task_id": tid,
                                                        "message": "تمت الحملة"}), created_at=now))
db.commit()
db.close()
d = OBS.diagnose(tid)
srcs = [e["source"] for e in d["events"]]
for s in ("task", "workflow", "step", "job", "external_action", "llm", "notification"):
    check(f"timeline has {s}", s in srcs, srcs)
ats = [e["at"] for e in d["events"] if e["at"]]
check("timeline in time order", ats == sorted(ats))
check("workflow found by its correlation id", d["ids"].get("workflow_id") == wid)
other = OBS.diagnose(tid, user_id=999)
check("another user sees nothing of it", not [e for e in other["events"] if e["source"] != "span"], other["events"][:3])

print("\n" + ("✅ كل الفحوص نجحت" if not FAILED else f"❌ فشل {len(FAILED)}: {FAILED}"))
sys.exit(1 if FAILED else 0)
