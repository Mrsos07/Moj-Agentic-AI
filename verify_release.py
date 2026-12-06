"""Release tooling (P1-13) on a disposable PostgreSQL: feature flags (default → env alias → env → PG override,
sticky percentage rollout, unknown = off, admin-only API, propagation without restart, wiring into browser pool and
LLM gateway), dependency pinning, CI env generator, and the backup/restore scripts' safety properties."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
os.environ["FEATURE_FLAG_CACHE_SECONDS"] = "0"
for k in [k for k in os.environ if k.startswith("FEATURE_") and k != "FEATURE_FLAG_CACHE_SECONDS"] + ["BROWSER_POOL"]:
    os.environ.pop(k, None)

from app.db.testing import bind_app, temp_database  # noqa: E402

bind_app(temp_database())
from scripts.security_fixture import setup  # noqa: E402

setup(71, [("r1", "alpha")], create_db=False)

from app.core import feature_flags as F  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


print("1) resolution order")
check("registered default (browser_pool on)", F.enabled("browser_pool") is True)
check("unknown flag is off", F.enabled("does_not_exist") is False)
os.environ["BROWSER_POOL"] = "0"
check("old env switch still works (alias)", F.enabled("browser_pool") is False)
os.environ["FEATURE_BROWSER_POOL"] = "1"
check("FEATURE_<NAME> beats the alias", F.enabled("browser_pool") is True)
F.set_override("browser_pool", False, actor="test")
check("admin override in PostgreSQL beats env", F.enabled("browser_pool") is False)
F.set_override("browser_pool", None, actor="test")
check("clearing the override falls back to env", F.enabled("browser_pool") is True)
for k in ("BROWSER_POOL", "FEATURE_BROWSER_POOL"):
    os.environ.pop(k)

print("2) percentage rollout")
F.set_override("llm_task_routing", "30%", actor="test")
on = [u for u in range(1000) if F.enabled("llm_task_routing", user_id=u)]
check("≈30% of users get it", 250 <= len(on) <= 350, len(on))
check("sticky per user", all(F.enabled("llm_task_routing", user_id=u) for u in on[:50]))
check("no user id → only at 100%", F.enabled("llm_task_routing") is False)
try:
    F.set_override("llm_task_routing", "maybe", actor="test")
    check("invalid value refused", False)
except ValueError:
    check("invalid value refused", True)
F.set_override("llm_task_routing", None, actor="test")

print("3) wiring")
from app.core import captcha_browser as CB  # noqa: E402

F.set_override("browser_pool", False, actor="test")
check("browser pool follows the flag", CB.pool_module().enabled() is False)
F.set_override("browser_pool", None, actor="test")
check("…and back on", CB.pool_module().enabled() is True)
from app.core import llm_gateway as GW  # noqa: E402
from app.core import llm_provider as LP  # noqa: E402
from app.core.llm_provider import LLMEndpoint  # noqa: E402

sys_ep = LLMEndpoint(provider="openrouter", api_key="k", base_url="https://e.invalid/v1", model="sys/m",
                     embedding_model="e", image_model="i", max_tokens=100, temperature=0.5)
LP.resolve_llm = lambda model=None, **kw: (LLMEndpoint(**{**sys_ep.__dict__, "model": model}) if model else sys_ep)
os.environ["LLM_ROUTE_CLASSIFY"] = "cheap/m"
check("routing active with the flag on", GW._route(sys_ep, "classify").model == "cheap/m")
F.set_override("llm_task_routing", False, actor="test")
check("routing disabled by the flag, no redeploy", GW._route(sys_ep, "classify").model == "sys/m")
F.set_override("llm_task_routing", None, actor="test")

print("4) admin-only API")
from starlette.testclient import TestClient  # noqa: E402

from app.auth.security import create_access_token  # noqa: E402
from app.db import database  # noqa: E402
from app.db.models import User  # noqa: E402
from app.main import app  # noqa: E402

db = database.SessionLocal()
u = db.get(User, 71)
email = u.email
db.close()
c = TestClient(app)
user_h = {"Authorization": f"Bearer {create_access_token({'sub': '71', 'email': email})}"}
check("non-admin cannot list flags", c.get("/api/aeos/flags", headers=user_h).status_code == 403)
check("non-admin cannot change flags", c.put("/api/aeos/flags/browser_pool", json={"value": False},
                                             headers=user_h).status_code == 403)

print("5) release tooling")
r = subprocess.run([sys.executable, "scripts/check_pins.py"], capture_output=True, text=True)
check("every requirement pinned with ==", r.returncode == 0, r.stdout[-200:])
env = subprocess.run([sys.executable, "scripts/ci_env.py"], capture_output=True).stdout.decode("utf-8")
for k in ("JWT_SECRET_KEY", "ENCRYPTION_KEY", "AGENT_SECURITY_KEY", "POSTGRES_PASSWORD", "QDRANT_API_KEY"):
    check(f"ci_env fills {k}", re.search(rf"^{k}=.{{16,}}$", env, re.M) is not None)
check("ci_env leaves the LLM key empty (no spend in CI)", re.search(r"^OPENROUTER_API_KEY=$", env, re.M) is not None)
backup = Path("scripts/backup.sh").read_text(encoding="utf-8")
restore = Path("scripts/restore.sh").read_text(encoding="utf-8")
check("backup encrypts when BACKUP_PASSPHRASE is set", "aes-256-cbc" in backup and "pbkdf2" in backup)
check("backup writes a checksum manifest", "manifest.json" in backup and "sha256sum" in backup)
check("restore verifies checksums before touching anything",
      restore.index("manifest.json") < restore.index("docker compose stop"))
check("restore stops every app role", all(r in restore for r in ("worker", "scheduler", "browser", "identity")))
check("baseline lists only reviewed vulnerability ids",
      all(re.match(r"^([A-Z]+-[0-9A-Za-z-]+  # .+|#.*|)$", l) for l in
          Path("ci/pip-audit-baseline.txt").read_text(encoding="utf-8").splitlines()))

print("\n" + ("✅ كل الفحوص نجحت" if not FAILED else f"❌ فشل {len(FAILED)}: {FAILED}"))
sys.exit(1 if FAILED else 0)
