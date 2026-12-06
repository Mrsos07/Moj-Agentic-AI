"""Observability: OpenTelemetry traces, Prometheus metrics, correlated + redacted logs, ops snapshot, alerts, diagnosis.

- Correlation: ``bind(cycle_id=…, workflow_id=…, agent_id=…, user_id=…, task_id=…)`` puts ids in a ContextVar; every
  log record gets them plus the current ``trace_id``/``span_id`` (``CorrelationFilter``). Spans (``span()``) carry
  the same ids as attributes. HTTP requests, cycles, phases, LLM calls and adapter calls open spans.
- Export: OTLP/HTTP when ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set (sampling ``OTEL_TRACES_SAMPLER_ARG``, default 0.2,
  parent-based); a local ring of the last ``OBS_SPAN_RING`` (2000) finished spans always feeds diagnosis.
- Logs: ``RedactFilter`` removes bearer/JWT/API keys/cookies (auth_token, ct0)/passwords from message AND args before
  any handler sees them; ``SampleFilter`` keeps at most ``LOG_SAMPLE_PER_MINUTE`` (60) identical INFO/DEBUG
  templates per logger per minute (warnings and errors are never sampled). Retention is the container log driver
  (compose: 20 MB × 5 files per service); access to diagnostics is admin-only.
- Metrics: ``/metrics`` (Prometheus text; ``METRICS_TOKEN`` bearer if set, else internal network only by role gate).
  Histograms for HTTP, phases, LLM; gauges from ``ops_snapshot()`` (queue depth/lag, workers, stale leases, DLQ,
  failed checkpoints, failed indexing, browser sessions, bulkheads, LLM tokens/cost, Redis/Neo4j/Qdrant, DB pool).
- ``alerts()`` evaluates the same rules as ``deploy/prometheus/alerts.yml`` in-process (for the ops dashboard
  without Prometheus). ``diagnose(id)`` builds the timeline of one request across the durable tables.
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Deque, Dict, Iterator, List, Optional

logger = logging.getLogger("moj.observability")

CTX: contextvars.ContextVar = contextvars.ContextVar("moj_correlation", default={})
_IDS = ("cycle_id", "workflow_id", "agent_id", "user_id", "task_id", "job_id")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return float(default)


@contextlib.contextmanager
def bind(**ids: Any) -> Iterator[Dict[str, Any]]:
    merged = {**CTX.get(), **{k: str(v) for k, v in ids.items() if v not in (None, "")}}
    token = CTX.set(merged)
    try:
        yield merged
    finally:
        CTX.reset(token)


# ───────────────────────── logs: correlation, redaction, sampling ─────────────────────────
_REDACTIONS = [
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}"), "***jwt***"),
    (re.compile(r"\b(sk-(?:or-v1-|proj-)?[A-Za-z0-9_-]{16,}|cb_[a-f0-9]{24,}|gh[pousr]_[A-Za-z0-9]{20,})"), "***key***"),
    (re.compile(r"(?i)\b(auth_token|ct0|password|passwd|secret|api[_-]?key|token|cookie)(\"?\s*[:=]\s*\"?)"
                r"([^\s\"',;&]{4,})"), r"\1\2***"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+):([^@\s/]+)@"), r"\1:***@"),
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"), "***telegram-bot-token***"),
]


def redact(text: str) -> str:
    for rx, rep in _REDACTIONS:
        text = rx.sub(rep, text)
    return text


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        clean = redact(msg)
        if clean != msg or record.args:
            record.msg, record.args = clean, ()
        if record.exc_info and not record.exc_text:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


class CorrelationFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        ctx = CTX.get()
        for k in _IDS:
            setattr(record, k, ctx.get(k, "-"))
        record.trace_id, record.span_id = current_ids()
        return True


class SampleFilter(logging.Filter):
    def __init__(self) -> None:
        super().__init__()
        self._seen: Dict[tuple, List[float]] = {}
        self.dropped = 0
        self._lock = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.WARNING:
            return True
        limit = int(_f("LOG_SAMPLE_PER_MINUTE", 60))
        if limit <= 0:
            return True
        key = (record.name, str(record.msg)[:120])
        now = time.monotonic()
        with self._lock:
            slot = self._seen.setdefault(key, [now, 0])
            if now - slot[0] > 60:
                slot[0], slot[1] = now, 0
            slot[1] += 1
            if slot[1] > limit:
                self.dropped += 1
                return False
            if len(self._seen) > 5000:
                self._seen.clear()
        return True


SAMPLER = SampleFilter()
_FORMAT = ("%(asctime)s %(levelname)s %(name)s [trace=%(trace_id)s cycle=%(cycle_id)s wf=%(workflow_id)s "
           "agent=%(agent_id)s user=%(user_id)s] %(message)s")


def install_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    for h in root.handlers:
        if not any(isinstance(f, CorrelationFilter) for f in h.filters):
            h.addFilter(CorrelationFilter())
            h.addFilter(RedactFilter())
            h.addFilter(SAMPLER)
            h.setFormatter(logging.Formatter(_FORMAT))


# ───────────────────────── tracing ─────────────────────────
_SPANS: Deque[Dict[str, Any]] = deque(maxlen=int(_f("OBS_SPAN_RING", 2000)))
_tracer = None
_init_lock = threading.Lock()


def current_ids():
    try:
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        if ctx and ctx.is_valid:
            return format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")
    except Exception:  # noqa: BLE001
        pass
    return "-", "-"


def init(service: str = "moj", instance: str = "") -> None:
    """Idempotent: tracer provider (+OTLP if configured, + local ring), logging filters."""
    global _tracer
    with _init_lock:
        install_logging()
        if _tracer is not None:
            return
        try:
            from opentelemetry import trace
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter, \
                SpanExportResult
            from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

            class _Ring(SpanExporter):
                def export(self, spans):
                    for s in spans:
                        a = dict(s.attributes or {})
                        _SPANS.append({"name": s.name, "trace_id": format(s.context.trace_id, "032x"),
                                       "span_id": format(s.context.span_id, "016x"),
                                       "parent": format(s.parent.span_id, "016x") if s.parent else None,
                                       "start": s.start_time / 1e9, "ms": round((s.end_time - s.start_time) / 1e6, 2),
                                       "status": s.status.status_code.name, "attrs": a})
                    return SpanExportResult.SUCCESS

                def shutdown(self):
                    return None

            endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
            ratio = _f("OTEL_TRACES_SAMPLER_ARG", 0.2 if endpoint else 1.0)
            provider = TracerProvider(
                resource=Resource.create({"service.name": service, "service.instance.id": instance or str(os.getpid())}),
                sampler=ParentBased(TraceIdRatioBased(max(0.0, min(1.0, ratio)))))
            provider.add_span_processor(SimpleSpanProcessor(_Ring()))
            if endpoint:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

                provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
            trace.set_tracer_provider(provider)
            _tracer = trace.get_tracer("moj")
        except Exception:  # noqa: BLE001 - observability must never stop the app
            logger.warning("tracing init failed", exc_info=True)
            _tracer = False


@contextlib.contextmanager
def span(name: str, **attrs: Any) -> Iterator[Any]:
    ids = {k: v for k, v in attrs.items() if k in _IDS}
    with bind(**ids):
        if not _tracer:
            yield None
            return
        from opentelemetry.trace import Status, StatusCode

        merged = {**CTX.get(), **{k: v for k, v in attrs.items() if v is not None}}
        with _tracer.start_as_current_span(name, attributes={k: str(v)[:200] for k, v in merged.items()}) as sp:
            try:
                yield sp
            except BaseException as exc:
                sp.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
                sp.record_exception(exc)
                raise


def recent_spans(trace_id: Optional[str] = None, contains: Optional[str] = None, limit: int = 300):
    out = []
    for s in reversed(_SPANS):
        if trace_id and s["trace_id"] != trace_id:
            continue
        if contains and contains not in str(s["attrs"].values()):
            continue
        out.append(s)
        if len(out) >= limit:
            break
    return list(reversed(out))


# ───────────────────────── metrics ─────────────────────────
from prometheus_client import CollectorRegistry, Histogram, generate_latest  # noqa: E402
from prometheus_client.core import GaugeMetricFamily  # noqa: E402

REGISTRY = CollectorRegistry()
HTTP = Histogram("moj_http_request_seconds", "HTTP request latency", ["route", "method", "status"], registry=REGISTRY,
                 buckets=(.01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30))
PHASE = Histogram("moj_phase_seconds", "Cognitive cycle phase latency", ["phase", "outcome"], registry=REGISTRY,
                  buckets=(.05, .1, .25, .5, 1, 2.5, 5, 10, 30, 60, 120))
LLM = Histogram("moj_llm_call_seconds", "LLM call latency", ["model", "status"], registry=REGISTRY,
                buckets=(.25, .5, 1, 2, 4, 8, 15, 30, 60))
_http_window: Deque[tuple] = deque(maxlen=5000)          # (t, seconds, status) for in-process p95/p99/error rate


def observe_http(route: str, method: str, status: int, seconds: float) -> None:
    HTTP.labels(route, method, str(status)).observe(seconds)
    _http_window.append((time.time(), seconds, status))


class _OpsCollector:
    def collect(self):
        snap = ops_snapshot()
        for key, value in _flatten(snap.get("gauges", {})):
            g = GaugeMetricFamily("moj_" + key, key.replace("_", " "))
            g.add_metric([], float(value))
            yield g
        firing = GaugeMetricFamily("moj_alerts_firing", "alerts firing (in-process rules)", labels=["alert", "severity"])
        for a in snap.get("alerts", []):
            firing.add_metric([a["alert"], a["severity"]], 1.0)
        yield firing


def _flatten(d: Dict[str, Any], prefix: str = ""):
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            yield from _flatten(v, key + "_")
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and v is not None:
            yield re.sub(r"[^a-zA-Z0-9_]", "_", key), v
        elif isinstance(v, bool):
            yield re.sub(r"[^a-zA-Z0-9_]", "_", key), int(v)


REGISTRY.register(_OpsCollector())


def metrics_text() -> bytes:
    return generate_latest(REGISTRY)


# ───────────────────────── ops snapshot + alerts ─────────────────────────
_snap_cache: Dict[str, Any] = {"at": 0.0, "data": None}


def _q(db, sql: str, **params):
    from sqlalchemy import text

    try:
        return db.execute(text(sql), params).fetchall()
    except Exception:  # noqa: BLE001 - a missing table must not blank the dashboard
        db.rollback()
        return []


def ops_snapshot(force: bool = False) -> Dict[str, Any]:
    if not force and _snap_cache["data"] and time.monotonic() - _snap_cache["at"] < _f("OBS_SNAPSHOT_SECONDS", 10):
        return _snap_cache["data"]
    from app.db import database

    now = datetime.utcnow()
    g: Dict[str, Any] = {}
    db = database.SessionLocal()
    try:
        g["queue"] = {r[0].lower(): int(r[1]) for r in _q(db, "SELECT status, count(*) FROM execution_jobs "
                                                            "WHERE status NOT IN ('COMPLETED','CANCELLED') GROUP BY status")}
        oldest = _q(db, "SELECT min(created_at) FROM execution_jobs WHERE status = 'QUEUED'")
        g["queue_lag_seconds"] = (now - oldest[0][0]).total_seconds() if oldest and oldest[0][0] else 0
        g["stale_leases"] = (_q(db, "SELECT count(*) FROM execution_jobs WHERE status IN ('LEASED','RUNNING','WAITING') "
                                    "AND lease_expires_at < :now", now=now) or [[0]])[0][0]
        g["dlq_jobs"] = (_q(db, "SELECT count(*) FROM execution_jobs WHERE dead_letter IS TRUE") or [[0]])[0][0]
        g["failed_checkpoints_24h"] = (_q(db, "SELECT count(*) FROM task_checkpoints WHERE status IN "
                                             "('interrupted','failed') AND updated_at > :t",
                                          t=now - timedelta(hours=24)) or [[0]])[0][0]
        g["memory_index"] = {r[0].lower(): int(r[1]) for r in _q(db, "SELECT status, count(*) FROM memory_outbox "
                                                                    "WHERE status <> 'COMPLETED' GROUP BY status")}
        g["graph_ingest"] = {r[0].lower(): int(r[1]) for r in _q(db, "SELECT status, count(*) FROM graph_ingest "
                                                                    "WHERE status <> 'COMPLETED' GROUP BY status")}
        g["workflows_running"] = (_q(db, "SELECT count(*) FROM workflows WHERE status = 'RUNNING'") or [[0]])[0][0]
        alive = now - timedelta(seconds=_f("OBS_INSTANCE_STALE_SECONDS", 45))
        roles: Dict[str, int] = {}
        for (r,) in _q(db, "SELECT roles FROM service_instances WHERE heartbeat_at > :t AND state = 'RUNNING'", t=alive):
            for role in str(r or "").split(","):
                roles[role.strip() or "?"] = roles.get(role.strip() or "?", 0) + 1
        g["instances"] = roles
        llm = _q(db, "SELECT count(*), coalesce(sum(prompt_tokens+completion_tokens),0), "
                     "coalesce(sum(coalesce(actual_cost_usd, estimated_cost_usd)),0), "
                     "sum(CASE WHEN status IN ('error','rate_limited') THEN 1 ELSE 0 END) "
                     "FROM llm_usage WHERE created_at > :t", t=now - timedelta(hours=1))
        if llm:
            c, tok, usd, err = llm[0]
            g["llm_1h"] = {"calls": int(c or 0), "tokens": int(tok or 0), "cost_usd": float(usd or 0),
                           "error_rate": round(float(err or 0) / c, 4) if c else 0.0}
    finally:
        db.close()
    try:
        pool = database.engine.pool
        g["db_pool"] = {"size": pool.size(), "checked_out": pool.checkedout(), "overflow": pool.overflow()}
    except Exception:  # noqa: BLE001
        pass
    with contextlib.suppress(Exception):
        from app.core import bulkheads

        g["bulkheads"] = {n: {"in_use": s["in_use"], "size": s["size"], "rejected": s["rejected"]}
                          for n, s in bulkheads.stats().items()}
    with contextlib.suppress(Exception):
        import sys as _sys

        bp = _sys.modules.get("moj_browser_pool")
        if bp is not None and bp._pool:
            s = bp.get().stats()
            g["browser"] = {"active": s["active_browsers"], "contexts": s["open_contexts"], "busy": s["busy_workers"],
                            "size": s["size"], "rss_mb": s["rss_mb"], "crash_rate": s["crash_rate"]}
    with contextlib.suppress(Exception):
        from app.db.redis_client import RedisClient

        h = RedisClient.health()
        g["redis"] = {"up": h.get("up", False), "used_ratio": h.get("used_ratio") or 0, "evicted": h.get("evicted_keys", 0)}
    with contextlib.suppress(Exception):
        from app.services import realtime_notify

        ls = realtime_notify.stats().get("listeners", [])
        g["realtime"] = {"listeners": len(ls), "connected": sum(1 for x in ls if x["connected"]),
                         "lag_p95_s": max([x["lag_p95_s"] or 0 for x in ls] or [0]),
                         "dead": sum(x["dead"] for x in ls)}
    with contextlib.suppress(Exception):
        from app.core import adapters

        h = adapters.health()
        g["adapters_breakers_open"] = sum(1 for v in h.values() if v.get("breaker") == "open") + sum(
            1 for v in h.values() for t in (v.get("targets") or {}).values() if t["breaker"] == "open")
    with contextlib.suppress(Exception):
        from app.core import llm_gateway

        g["llm_breakers_open"] = sum(1 for b in llm_gateway._breakers.values() if b.state() == "open")
    g["neo4j_up"] = _port_up(os.getenv("NEO4J_URI", "bolt://localhost:7687"))
    g["qdrant_up"] = _port_up(os.getenv("QDRANT_URL", "")) if os.getenv("QDRANT_URL") else None
    cutoff = time.time() - 300
    win = [x for x in list(_http_window) if x[0] >= cutoff]
    lat = sorted(x[1] for x in win)
    g["http_5m"] = {"requests": len(win),
                    "p95_s": lat[min(len(lat) - 1, int(.95 * len(lat)))] if lat else 0,
                    "p99_s": lat[min(len(lat) - 1, int(.99 * len(lat)))] if lat else 0,
                    "error_rate": round(sum(1 for x in win if x[2] >= 500) / len(win), 4) if win else 0.0}
    g["log_lines_sampled_out"] = SAMPLER.dropped
    data = {"at": now.isoformat() + "Z", "gauges": g}
    data["alerts"] = alerts(g)
    _snap_cache.update(at=time.monotonic(), data=data)
    return data


def _port_up(url: str) -> Optional[bool]:
    import socket
    from urllib.parse import urlsplit

    if not url:
        return None
    try:
        p = urlsplit(url if "://" in url else "tcp://" + url)
        port = p.port or {"bolt": 7687, "neo4j": 7687, "http": 80, "https": 443}.get(p.scheme, 0)
        with socket.create_connection((p.hostname or "localhost", port), timeout=0.5):
            return True
    except Exception:  # noqa: BLE001
        return False


#: (name, severity, predicate on gauges, description) — mirrored in deploy/prometheus/alerts.yml
RULES = [
    ("HttpP95High", "warning", lambda g: g["http_5m"]["requests"] >= 20 and g["http_5m"]["p95_s"] > _f("ALERT_HTTP_P95_S", 2),
     "HTTP p95 over the last 5 min above ALERT_HTTP_P95_S"),
    ("HttpP99High", "critical", lambda g: g["http_5m"]["requests"] >= 20 and g["http_5m"]["p99_s"] > _f("ALERT_HTTP_P99_S", 8),
     "HTTP p99 above ALERT_HTTP_P99_S"),
    ("HttpErrorRate", "critical", lambda g: g["http_5m"]["requests"] >= 20 and g["http_5m"]["error_rate"] > _f("ALERT_ERROR_RATE", .05),
     "5xx rate above ALERT_ERROR_RATE"),
    ("JobsDeadLettered", "warning", lambda g: g.get("dlq_jobs", 0) > 0, "jobs in the dead-letter queue"),
    ("StaleLeases", "critical", lambda g: g.get("stale_leases", 0) > 0, "running jobs whose lease expired"),
    ("QueueLagHigh", "warning", lambda g: g.get("queue_lag_seconds", 0) > _f("ALERT_QUEUE_LAG_S", 300),
     "oldest queued job waiting longer than ALERT_QUEUE_LAG_S"),
    ("FailedCheckpoints", "warning", lambda g: g.get("failed_checkpoints_24h", 0) > _f("ALERT_FAILED_CHECKPOINTS", 5),
     "interrupted/failed tasks in 24 h above ALERT_FAILED_CHECKPOINTS"),
    ("MemoryIndexingFailed", "warning", lambda g: g.get("memory_index", {}).get("dead", 0) > 0,
     "memory index outbox has DEAD entries"),
    ("GraphIngestFailed", "warning", lambda g: g.get("graph_ingest", {}).get("failed", 0) > 0, "graph episodes FAILED"),
    ("NoWorkers", "critical", lambda g: bool(g.get("instances")) and not (g["instances"].get("workers") or g["instances"].get("all")),
     "no live worker instance"),
    ("BulkheadSaturated", "warning", lambda g: any(b["in_use"] >= b["size"] for b in g.get("bulkheads", {}).values()),
     "a bulkhead is full (LLM/browser/MCP saturated)"),
    ("BrowserPoolSaturated", "warning", lambda g: g.get("browser", {}).get("busy", 0) >= g.get("browser", {}).get("size", 1e9),
     "all browser workers busy"),
    ("DbPoolExhausted", "critical", lambda g: g.get("db_pool", {}).get("overflow", 0) > 0 and
     g["db_pool"]["checked_out"] >= g["db_pool"]["size"] + g["db_pool"]["overflow"], "DB pool fully checked out"),
    ("RedisDown", "warning", lambda g: g.get("redis", {}).get("up") is False, "Redis unreachable (cache only)"),
    ("RedisMemoryHigh", "warning", lambda g: (g.get("redis", {}).get("used_ratio") or 0) > .9, "Redis above 90% maxmemory"),
    ("Neo4jDown", "warning", lambda g: g.get("neo4j_up") is False, "graph memory backend unreachable"),
    ("QdrantDown", "warning", lambda g: g.get("qdrant_up") is False, "vector index unreachable (PG fallback active)"),
    ("CircuitOpen", "warning", lambda g: g.get("adapters_breakers_open", 0) + g.get("llm_breakers_open", 0) > 0,
     "an LLM or integration circuit breaker is open"),
    ("LlmErrorRate", "warning", lambda g: g.get("llm_1h", {}).get("calls", 0) >= 20 and g["llm_1h"]["error_rate"] > .1,
     "LLM error rate above 10% in the last hour"),
    ("RealtimeLagHigh", "warning", lambda g: g.get("realtime", {}).get("lag_p95_s", 0) > 2, "realtime delivery p95 > 2 s"),
]


def alerts(g: Dict[str, Any]) -> List[Dict[str, str]]:
    out = []
    for name, sev, pred, desc in RULES:
        try:
            if pred(g):
                out.append({"alert": name, "severity": sev, "description": desc})
        except Exception:  # noqa: BLE001 - missing gauge = not firing
            pass
    return out


# ───────────────────────── diagnosis: one request end to end ─────────────────────────
def diagnose(ref: str, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Timeline for a task/checkpoint id, job id, cycle id or workflow id: request → jobs → phases/actions →
    LLM calls → external actions → final notification. ``user_id`` (non-admin) limits it to the caller's data."""
    from app.db import database

    events: List[Dict[str, Any]] = []
    ids = {"ref": ref}
    db = database.SessionLocal()
    own = "" if user_id is None else " AND user_id = :uid"
    try:
        for r in _q(db, f"SELECT id, kind, status, phase, title, created_at, updated_at, finished_at, error FROM "
                        f"task_checkpoints WHERE id = :ref{own}", ref=ref, uid=user_id):
            events.append({"at": r[5], "source": "task", "what": f"{r[1]} «{r[4] or ''}» {r[2]} (phase {r[3]})",
                           "error": r[8]})
            ids["task_id"] = r[0]
        wf = _q(db, f"SELECT id, correlation_id, status, title, created_at, completed_at, summary_sent_at FROM workflows "
                    f"WHERE (id = :ref OR correlation_id = :ref){own}", ref=ref, uid=user_id)
        for r in wf:
            ids["workflow_id"] = r[0]
            events.append({"at": r[4], "source": "workflow", "what": f"workflow «{r[3] or ''}» created ({r[2]})"})
            if r[6]:
                events.append({"at": r[6], "source": "workflow", "what": "single summary delivered"})
            for s in _q(db, "SELECT id, employee_id, action, status, attempts, result_url, error, created_at, updated_at, "
                            "task_id FROM workflow_steps WHERE workflow_id = :w ORDER BY seq", w=r[0]):
                events.append({"at": s[8] or s[7], "source": "step", "what": f"{s[1]} {s[2]} → {s[3]} "
                               f"(attempts {s[4]}) {s[5] or ''}", "error": s[6]})
        tenant = "" if user_id is None else " AND tenant_id = :uid"
        jobs = _q(db, f"SELECT job_id, employee_id, event_type, status, attempts, created_at, started_at, finished_at, "
                      f"error_message, dead_letter FROM execution_jobs WHERE (job_id = :ref OR root_job_id = :ref OR "
                      f"event_payload LIKE :like){tenant} ORDER BY id LIMIT 50", ref=ref, like=f"%{ref}%", uid=user_id)
        cycle_ids = [ref]
        for j in jobs:
            events.append({"at": j[6] or j[5], "source": "job", "what": f"{j[2]} for {j[1]} → {j[3]} (attempts {j[4]}"
                           f"{', DLQ' if j[9] else ''})", "error": j[8]})
            cycle_ids.append(j[0])
        for c in set(cycle_ids):
            for a in _q(db, "SELECT capability, target, status, created_at, updated_at, error FROM aeos_action_journal "
                            "WHERE cycle_id = :c OR job_id = :c ORDER BY id", c=c):
                events.append({"at": a[4] or a[3], "source": "external_action",
                               "what": f"{a[0]} → {a[2]} {str(a[1] or '')[:80]}", "error": a[5]})
            llm_own = "" if user_id is None else " AND user_id = :uid"
            for u in _q(db, f"SELECT model, task, status, prompt_tokens+completion_tokens, "
                            f"coalesce(actual_cost_usd, estimated_cost_usd), latency_ms, created_at FROM llm_usage "
                            f"WHERE cycle_id = :c{llm_own} ORDER BY id", c=c, uid=user_id):
                events.append({"at": u[6], "source": "llm", "what": f"{u[1]} on {u[0]} → {u[2]} ({u[3]} tok, "
                               f"${float(u[4] or 0):.5f}, {u[5]} ms)"})
        for n in _q(db, f"SELECT id, created_at, payload FROM realtime_outbox WHERE payload LIKE :like{own} "
                        f"ORDER BY id LIMIT 20", like=f"%{ref}%", uid=user_id):
            events.append({"at": n[1], "source": "notification", "what": f"seq {n[0]}: {str(n[2])[:140]}"})
    finally:
        db.close()
    spans = recent_spans(contains=ref, limit=200)
    for s in spans:
        events.append({"at": datetime.utcfromtimestamp(s["start"]), "source": "span",
                       "what": f"{s['name']} {s['ms']} ms {s['status']}", "trace_id": s["trace_id"]})
    events.sort(key=lambda e: e["at"] or datetime.min)
    for e in events:
        e["at"] = e["at"].isoformat() + "Z" if isinstance(e["at"], datetime) else e["at"]
        if e.get("error"):
            e["error"] = redact(str(e["error"]))[:300]
    return {"ids": ids, "events": events, "found": bool(events)}
