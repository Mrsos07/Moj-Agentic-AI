"""Print a throw-away .env for a CI/staging compose stack: fresh random secrets, no real API keys, no X cookies.

    python scripts/ci_env.py > .env

Starts from .env.docker.example so every variable the stack expects is present, then fills the required secrets.
LLM keys stay empty: the platform runs with the null provider (no network, no spend).
"""
import os
import re
import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet

fill = {
    "DOMAIN": "",
    # WebSocket Origin allow-list: add the public port when the stack is not on :80 (CI_ORIGINS=http://127.0.0.1:18080)
    "ALLOWED_ORIGINS": os.getenv("CI_ORIGINS") or "http://127.0.0.1,http://localhost",
    "JWT_SECRET_KEY": secrets.token_urlsafe(48),
    "ENCRYPTION_KEY": Fernet.generate_key().decode(),
    "INTERNAL_CALLBACK_SECRET": secrets.token_urlsafe(48),
    "AGENT_SECURITY_KEY": secrets.token_urlsafe(48),
    "NEO4J_PASSWORD": secrets.token_urlsafe(24),
    "POSTGRES_PASSWORD": secrets.token_urlsafe(24),
    "QDRANT_API_KEY": secrets.token_hex(32),
    "OPENROUTER_API_KEY": "",
    "ALLOW_REGISTRATION": "false",
}
seen = set()
out = []
for line in Path(".env.docker.example").read_text(encoding="utf-8").splitlines():
    m = re.match(r"^([A-Z][A-Z0-9_]*)=", line)
    if m and m.group(1) in fill:
        out.append(f"{m.group(1)}={fill[m.group(1)]}")
        seen.add(m.group(1))
    else:
        out.append(line)
out += [f"{k}={v}" for k, v in fill.items() if k not in seen]
sys.stdout.buffer.write(("\n".join(out) + "\n").encode("utf-8"))
