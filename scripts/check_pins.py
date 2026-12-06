"""CI: every requirement is pinned exactly (==) — no ranges, no floating «latest»."""
import re
import sys
from pathlib import Path

bad = []
for n, line in enumerate(Path("requirements.txt").read_text(encoding="utf-8").splitlines(), 1):
    s = line.split("#", 1)[0].strip()
    if s and not re.fullmatch(r"[A-Za-z0-9_.\-]+(\[[A-Za-z0-9_,.\-]+\])?==[A-Za-z0-9_.+!\-]+(\s*;.*)?", s):
        bad.append(f"requirements.txt:{n}: {s}")
print("\n".join(bad) or "all requirements pinned with ==")
sys.exit(1 if bad else 0)
