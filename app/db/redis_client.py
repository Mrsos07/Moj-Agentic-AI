import redis
from typing import Optional
from app.core.config import settings


class RedisClient:
    """Redis = cache only (session mirror, revocation mirror). Nothing here may be the only copy of work state:
    PostgreSQL holds jobs, outbox, shared state and revocations. A failed connection is retried after
    ``REDIS_RETRY_SECONDS`` (it used to give up for the life of the process, so a Redis restart never healed)."""
    _instance: Optional[redis.Redis] = None
    _failed_at: float = 0.0
    counters = {"connects": 0, "failures": 0}

    @classmethod
    def _retry_after(cls) -> float:
        import os
        try:
            return float(os.getenv("REDIS_RETRY_SECONDS", "15"))
        except ValueError:
            return 15.0

    @classmethod
    def get_client(cls) -> Optional[redis.Redis]:
        """Get Redis client instance (singleton), reconnecting after an outage."""
        import time
        if cls._instance is not None:
            return cls._instance
        if cls._failed_at and time.monotonic() - cls._failed_at < cls._retry_after():
            return None
        try:
            client = redis.Redis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                db=settings.REDIS_DB,
                decode_responses=True,
                socket_connect_timeout=1,  # 1 second timeout for connection
                socket_timeout=1,  # 1 second timeout for operations
                health_check_interval=30,
            )
            client.ping()
            cls._instance, cls._failed_at = client, 0.0
            cls.counters["connects"] += 1
        except Exception as e:
            if not cls._failed_at:
                print(f"Warning: Redis connection failed: {e} — continuing without it, retrying every "
                      f"{cls._retry_after():.0f}s")
            cls._instance, cls._failed_at = None, time.monotonic()
            cls.counters["failures"] += 1
        return cls._instance

    @classmethod
    def mark_down(cls) -> None:
        """An operation failed on the live client: drop it so the next call reconnects (after the cooldown)."""
        import time
        cls._instance, cls._failed_at = None, time.monotonic()
        cls.counters["failures"] += 1

    @classmethod
    def health(cls) -> dict:
        """Memory, eviction and persistence state for monitoring (used/max memory, policy, evicted keys, AOF)."""
        client = cls.get_client()
        if client is None:
            return {"up": False, **cls.counters}
        try:
            mem, stats, persist = client.info("memory"), client.info("stats"), client.info("persistence")
            policy = client.config_get("maxmemory-policy").get("maxmemory-policy")
        except Exception as e:  # noqa: BLE001
            cls.mark_down()
            return {"up": False, "error": str(e)[:200], **cls.counters}
        maxmem = int(mem.get("maxmemory") or 0)
        used = int(mem.get("used_memory") or 0)
        return {"up": True, "used_mb": round(used / 2 ** 20, 1), "max_mb": round(maxmem / 2 ** 20, 1),
                "used_ratio": round(used / maxmem, 3) if maxmem else None, "policy": policy,
                "evicted_keys": int(stats.get("evicted_keys") or 0),
                "aof_enabled": bool(int(persist.get("aof_enabled") or 0)),
                "aof_last_write_ok": persist.get("aof_last_write_status") == "ok",
                "rdb_last_save_ok": persist.get("rdb_last_bgsave_status") == "ok", **cls.counters}
    
    @classmethod
    def set_session(cls, session_id: str, user_id: int, expires: int = 86400) -> bool:
        """Store session in Redis (default 24 hours)"""
        try:
            client = cls.get_client()
            if client:
                client.setex(f"session:{session_id}", expires, str(user_id))
                return True
            return False
        except Exception as e:
            print(f"Redis error setting session: {e}")
            return False
    
    @classmethod
    def get_session(cls, session_id: str) -> Optional[int]:
        """Get user_id from session"""
        try:
            client = cls.get_client()
            if client:
                user_id = client.get(f"session:{session_id}")
                return int(user_id) if user_id else None
            return None
        except Exception as e:
            print(f"Redis error getting session: {e}")
            return None
    
    @classmethod
    def delete_session(cls, session_id: str) -> bool:
        """Delete session from Redis"""
        try:
            client = cls.get_client()
            if client:
                client.delete(f"session:{session_id}")
                return True
            return False
        except Exception as e:
            print(f"Redis error deleting session: {e}")
            return False
    
    @classmethod
    def add_to_blacklist(cls, token: str, expires: int = 86400) -> bool:
        """Add JWT token to blacklist (for logout)"""
        try:
            client = cls.get_client()
            if client:
                client.setex(f"blacklist:{token}", expires, "1")
                return True
            return False
        except Exception as e:
            print(f"Redis error adding to blacklist: {e}")
            return False
    
    @classmethod
    def is_blacklisted(cls, token: str) -> bool:
        """Check if token is blacklisted"""
        try:
            client = cls.get_client()
            if client:
                return client.exists(f"blacklist:{token}") > 0
            return False
        except Exception as e:
            print(f"Redis error checking blacklist: {e}")
            return False
    
    @classmethod
    def test_connection(cls) -> bool:
        """Test Redis connection"""
        try:
            client = cls.get_client()
            client.ping()
            return True
        except Exception as e:
            print(f"Redis connection failed: {e}")
            return False
