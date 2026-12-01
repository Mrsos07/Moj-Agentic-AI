"""Realtime events and Redis (P1-9) on a disposable PostgreSQL + a disposable Redis container.

Covers: two API replicas (two LISTEN connections) receiving every event in seq order with no duplicates,
oversized events by reference, concurrent producers keeping per-user order, a listener killed mid-stream
(reconnect + gap resync from the outbox), retention, consumer lag/dead letters in stats, and Redis:
token revocation that survives Redis eviction and outage, cross-replica revocation, reconnect after restart.

    MOJ_TEST_DATABASE_URL=... [MOJ_TEST_REDIS_PORT=56379] python verify_realtime.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8")
REDIS_PORT = int(os.getenv("MOJ_TEST_REDIS_PORT", "56379"))
REDIS_CT = "moj-redis-test"
os.environ.update(REDIS_HOST="127.0.0.1", REDIS_PORT=str(REDIS_PORT), REDIS_RETRY_SECONDS="1",
                  MOJ_REALTIME_TRANSPORT="notify")

FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def docker(*args, check_rc=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check_rc)


docker("rm", "-f", REDIS_CT, check_rc=False)
docker("run", "-d", "--name", REDIS_CT, "-p", f"127.0.0.1:{REDIS_PORT}:6379", "redis:7.4-alpine",
       "redis-server", "--maxmemory", "4mb", "--maxmemory-policy", "volatile-lru", "--appendonly", "yes")
for _ in range(50):
    if docker("exec", REDIS_CT, "redis-cli", "ping", check_rc=False).stdout.strip() == "PONG":
        break
    time.sleep(0.2)

from app.db.testing import bind_app, temp_database  # noqa: E402

engine = temp_database()
bind_app(engine)
from scripts.security_fixture import setup  # noqa: E402

setup(41, [("r1", "alpha")], create_db=False)

from app.auth import token_guard as TG  # noqa: E402
from app.db.redis_client import RedisClient  # noqa: E402
from app.services import realtime_notify as RN, task_checkpoints as TC  # noqa: E402

UID = 41


def collector():
    got, lock = [], threading.Lock()

    def deliver(uid, payload):
        with lock:
            got.append((uid, payload))
    return got, deliver


def wait_for(pred, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return pred()


try:
    print("1) two API replicas: every event, in seq order, no duplicates")
    got_a, deliver_a = collector()
    got_b, deliver_b = collector()
    gaps = []
    rep_a = RN.Listener(deliver_a, on_gap=lambda: gaps.append("a")).start()
    rep_b = RN.Listener(deliver_b).start()
    check("both listeners connected", rep_a.wait_connected() and rep_b.wait_connected())
    for i in range(200):
        RN.publish(UID, {"type": "assistant_message", "message": f"m{i}", "i": i})
    wait_for(lambda: len(got_a) >= 200 and len(got_b) >= 200)
    for name, got in (("replica A", got_a), ("replica B", got_b)):
        seqs = [p.get("seq") for _, p in got]
        idx = [p.get("i") for _, p in got]
        check(f"{name} received all 200", len(got) == 200, len(got))
        check(f"{name}: no duplicates", len(set(seqs)) == len(seqs))
        check(f"{name}: seq strictly increasing", all(a < b for a, b in zip(seqs, seqs[1:])))
        check(f"{name}: payload order preserved", idx == list(range(200)), idx[:5])
    check("only the owner's events (user scoping)", all(uid == UID for uid, _ in got_a))

    print("2) ephemeral vs durable: typing travels inline and is NOT stored for replay")
    before = TC.outbox_last_seq(UID) if hasattr(TC, "outbox_last_seq") else None
    n_a = len(got_a)
    RN.publish(UID, {"type": "typing"})
    wait_for(lambda: len(got_a) > n_a)
    check("ephemeral delivered live", got_a[-1][1].get("type") == "typing", got_a[-1])
    check("ephemeral has no seq (not in the durable outbox)", "seq" not in got_a[-1][1], got_a[-1][1])
    if before is not None:
        check("outbox last seq unchanged by the ephemeral event", TC.outbox_last_seq(UID) == before)

    print("3) oversized event goes by reference (outbox) instead of the 8 KB NOTIFY limit")
    n_a = len(got_a)
    RN.publish(UID, {"type": "task_update", "blob": "x" * 20000})
    wait_for(lambda: len(got_a) > n_a)
    check("oversized event delivered intact", len(got_a[-1][1].get("blob", "")) == 20000)

    print("4) concurrent producers keep per-user order")
    got_a.clear()
    threads = [threading.Thread(target=lambda k=k: [RN.publish(UID, {"type": "assistant_message",
                                                                      "message": f"p{k}-{j}"})
                                                     for j in range(25)]) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wait_for(lambda: len(got_a) >= 100)
    seqs = [p["seq"] for _, p in got_a]
    check("all 100 concurrent events delivered", len(got_a) == 100, len(got_a))
    check("delivered in commit (seq) order", seqs == sorted(seqs))

    print("5) listener killed mid-stream → reconnect + resync from the outbox")
    last_seen = got_a[-1][1]["seq"]
    from sqlalchemy import text  # noqa: E402

    with engine.connect() as c:
        killed = c.execute(text("SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                                "WHERE application_name = 'moj-realtime' AND pid <> pg_backend_pid()")).scalar()
    check("listener connections terminated (simulated network cut)", killed >= 2, killed)
    for i in range(30):
        try:
            RN.publish(UID, {"type": "assistant_message", "message": f"gap{i}"})
        except Exception:  # noqa: BLE001
            pass
    check("replica A reconnected", wait_for(lambda: rep_a.counters["reconnects"] >= 1 and rep_a.connected.is_set()))
    check("on_gap fired so connected users are resynced", "a" in gaps, gaps)
    replay = TC.outbox_since(UID, last_seen)
    check("every event published during the cut is replayable after reconnect",
          sum(1 for r in replay if str(r.get("message", "")).startswith("gap")) == 30, len(replay))
    check("replay is in seq order", [r["seq"] for r in replay] == sorted(r["seq"] for r in replay))

    print("6) retention")
    from app.db.models import RealtimeOutbox  # noqa: E402

    db = TC._session()
    old = RealtimeOutbox(user_id=UID, payload='{"type":"assistant_message","message":"old"}')
    db.add(old)
    db.commit()
    old.created_at = datetime.utcnow() - timedelta(days=30)
    db.commit()
    old_id = old.id
    db.close()
    TC.prune_outbox()
    db = TC._session()
    check("rows older than the retention window are pruned", db.get(RealtimeOutbox, old_id) is None)
    db.close()

    print("7) stats: outbox depth, consumer lag, dead letters")
    rep_a.deliver = lambda uid, p: (_ for _ in ()).throw(RuntimeError("socket gone"))
    RN.publish(UID, {"type": "assistant_message", "message": "dead"})
    wait_for(lambda: rep_a.counters["dead"] >= 1)
    st = RN.stats()
    check("outbox depth/retention reported", st["outbox"]["rows"] > 0 and st["outbox"]["retention_hours"] == 48,
          st["outbox"])
    mine = [x for x in st["listeners"] if x["dead"] >= 1]
    check("failed delivery recorded as a dead letter", bool(mine) and mine[0]["dead_letters"], st["listeners"])
    check("consumer lag p95 measured", all(x["lag_p95_s"] is not None for x in st["listeners"]), st["listeners"])
    check("lag p95 under 1 s locally", all(x["lag_p95_s"] < 1.0 for x in st["listeners"]),
          [x["lag_p95_s"] for x in st["listeners"]])
    rep_a.stop()
    rep_b.stop()

    print("8) Redis: revocation survives eviction and outage; cross-replica; reconnect")
    check("Redis reachable", RedisClient.get_client() is not None)
    h = RedisClient.health()
    check("health: policy volatile-lru, AOF on", h.get("policy") == "volatile-lru" and h.get("aof_enabled"), h)
    tok = "test-token-" + str(time.time())
    check("revoke_token persisted", TG.revoke_token(tok))
    check("revoked", TG.is_revoked(tok))
    docker("exec", REDIS_CT, "redis-cli", "FLUSHALL")
    check("still revoked after Redis lost every key (eviction/flush)", TG.is_revoked(tok))
    TG._state = {"tokens": {}, "users": {}}        # another replica: no local file state at all
    check("another replica (no local file) sees the revocation via PostgreSQL", TG.is_revoked(tok))
    TG.revoke_user(UID)
    TG._state = {"tokens": {}, "users": {}}
    check("revoke_user visible to another replica (old iat rejected)",
          TG.is_revoked("other-token", user_id=UID, iat=time.time() - 60))
    docker("stop", REDIS_CT)
    t0 = time.time()
    still = TG.is_revoked(tok)
    TG.is_revoked(tok)
    check("Redis down: revocation still enforced", still)
    check("Redis down: checks stay fast after the first failure (cooldown)", time.time() - t0 < 3.5,
          round(time.time() - t0, 2))
    check("Redis down: health reports it", RedisClient.health()["up"] is False)
    docker("start", REDIS_CT)
    wait_for(lambda: docker("exec", REDIS_CT, "redis-cli", "ping", check_rc=False).stdout.strip() == "PONG")
    time.sleep(1.2)
    check("client reconnects after Redis comes back", wait_for(lambda: RedisClient.get_client() is not None, 10))
    check("mirror writes work again", TG.revoke_token(tok + "2") and
          RedisClient.get_client().exists(f"revoked:{TG.digest(tok + '2')}") == 1)
finally:
    docker("rm", "-f", REDIS_CT, check_rc=False)

print("\n" + ("✅ كل الفحوص نجحت" if not FAILED else f"❌ فشل {len(FAILED)}: {FAILED}"))
sys.exit(1 if FAILED else 0)
