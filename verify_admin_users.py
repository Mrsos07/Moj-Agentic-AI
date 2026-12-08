"""Admin user management: create users with a role, reset passwords — through the security gateway's owner approval
(default-deny), with validation, duplicate/role-escalation guards and session revocation. Disposable PostgreSQL."""
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
from app.db.testing import bind_app, temp_database  # noqa: E402

bind_app(temp_database())
from scripts.security_fixture import setup  # noqa: E402
from app.aeos.security import gateway  # noqa: E402

gateway.current.reset(setup(91, [], create_db=False))
gateway.current.reset(setup(92, [], create_db=False))
from starlette.testclient import TestClient  # noqa: E402

from app.auth.roles import set_role  # noqa: E402
from app.auth.security import create_access_token  # noqa: E402
from app.db import database  # noqa: E402
from app.db.models import User  # noqa: E402
from app.main import app  # noqa: E402

db = database.SessionLocal()
admin = db.get(User, 91)
set_role(admin, "admin")
db.commit()
H = lambda u: {"Authorization": f"Bearer {create_access_token({'sub': str(u.id), 'email': u.email})}"}  # noqa: E731
HA, HU = H(admin), H(db.get(User, 92))
db.close()
c = TestClient(app)
FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def approved(method, url, body):
    """Call; if the gateway asks for owner approval, approve exactly that request (digest) and call again."""
    r = getattr(c, method)(url, json=body, headers=HA)
    m = re.search(r"[a-f0-9]{32}", r.text) if r.status_code in (403, 409) or "موافقة" in r.text else None
    if m and "موافقة" in r.text:
        v = c.get(f"/api/agent-security/approvals/{m.group(0)}", headers=HA).json()
        c.post(f"/api/agent-security/approvals/{m.group(0)}/approve", json={"digest": v["digest"]}, headers=HA)
        r = getattr(c, method)(url, json=body, headers=HA)
    return r


print("1) create")
first = c.post("/api/admin/users", json={"email": "new.user@example.com", "password": "Strong-pass-123"}, headers=HA)
check("sensitive admin action needs owner approval first (default-deny)", "موافقة" in first.text, first.text[:120])
r = approved("post", "/api/admin/users", {"email": "new.user@example.com", "password": "Strong-pass-123", "name": "جديد", "role": "user"})
check("after approval: user created with role", r.status_code == 201 and r.json()["role"] == "user", r.text[:200])
uid = r.json().get("id")
check("new user can log in", c.post("/api/auth/login", json={"email": "new.user@example.com", "password": "Strong-pass-123"}).status_code == 200)
check("duplicate email (any case) refused", approved("post", "/api/admin/users", {"email": "NEW.user@example.com", "password": "Strong-pass-123"}).status_code == 409)
check("email the login page rejects is refused", c.post("/api/admin/users", json={"email": "x@y.local", "password": "Strong-pass-123"}, headers=HA).status_code == 400)
check("weak password refused", c.post("/api/admin/users", json={"email": "w@example.com", "password": "short"}, headers=HA).status_code == 400)
r = approved("post", "/api/admin/users", {"email": "d@example.com", "password": "Strong-pass-123", "role": "developer"})
check("admin can grant the developer role", r.status_code == 201 and r.json()["role"] == "developer", r.text[:200])
db = database.SessionLocal()
dev = db.query(User).filter(User.email == "d@example.com").first()
HD = H(dev)
db.close()
check("a developer cannot create users (admin only)", c.post("/api/admin/users", json={"email": "z2@example.com",
      "password": "Strong-pass-123"}, headers=HD).status_code == 403)
check("a developer cannot change roles (admin only)", c.put(f"/api/admin/users/{92}", json={"role": "admin"},
      headers=HD).status_code == 403)
r = approved("post", "/api/admin/users", {"email": "adm2@example.com", "password": "Strong-pass-123", "role": "admin"})
check("admin can create another admin", r.status_code == 201 and r.json()["is_admin"] is True, r.text[:200])
check("non-admin cannot create users", c.post("/api/admin/users", json={"email": "z@example.com", "password": "Strong-pass-123"}, headers=HU).status_code in (401, 403))

print("2) password reset and role change")
login = c.post("/api/auth/login", json={"email": "new.user@example.com", "password": "Strong-pass-123"}).json()
old_token = login.get("access_token")
__import__("time").sleep(2.2)   # revoke_user keeps a 1 s tolerance for the issuing clock (token_guard)
r = approved("post", f"/api/admin/users/{uid}/password", {"password": "Another-pass-456"})
check("reset password", r.status_code == 200, r.text[:200])
check("old password rejected, new one works",
      c.post("/api/auth/login", json={"email": "new.user@example.com", "password": "Strong-pass-123"}).status_code == 401
      and c.post("/api/auth/login", json={"email": "new.user@example.com", "password": "Another-pass-456"}).status_code == 200)
check("existing sessions ended by the reset", c.get("/api/auth/me", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401)
r = approved("put", f"/api/admin/users/{uid}", {"role": "admin"})
check("role (permissions) change from the panel", r.json().get("role") == "admin", r.text[:200])

print("\n" + ("✅ كل الفحوص نجحت" if not FAILED else f"❌ فشل {len(FAILED)}: {FAILED}"))
sys.exit(1 if FAILED else 0)
