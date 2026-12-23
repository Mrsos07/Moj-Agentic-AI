"""مقارنة نتائج ``cycle_replay.py`` (قبل/بعد) في جدول Markdown — أرقام من الملفات نفسها، بلا تقدير.

    python scripts/compare_replay.py docs/acceptance/aeos_phase_merge/before_flags.json \
        docs/acceptance/aeos_phase_merge/after.json [--extra name=path ...] [--out file.md]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
KEYS = ("wall_p50", "wall_p95", "cpu_ms", "peak_kb", "llm_calls", "tokens_in", "x_reads", "x_writes_simulated",
        "search", "memory_reads", "agent_memory_reads", "db_selects", "db_writes", "stage_count", "phase_checkpoints")


def val(s, k):
    v = s.get(k)
    return v[0] if isinstance(v, list) else v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("--extra", action="append", default=[])
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    runs = {"before": json.loads(Path(a.before).read_text(encoding="utf-8")),
            "after": json.loads(Path(a.after).read_text(encoding="utf-8"))}
    for e in a.extra:
        name, path = e.split("=", 1)
        runs[name] = json.loads(Path(path).read_text(encoding="utf-8"))
    lines = [f"repeat={runs['after'].get('repeat')} لكل خلية (متوسط؛ p50/p95 للزمن). محاكاة معزولة — انظر note في الملفات.", ""]
    for scen in runs["before"]["scenarios"]:
        for prof in runs["before"]["scenarios"][scen]:
            for temp in ("cold", "warm"):
                cells = {n: r["scenarios"][scen][prof][temp] for n, r in runs.items()}
                lines.append(f"### {scen} / {prof} / {temp} (route={cells['after'].get('route')})")
                lines.append("| المقياس | " + " | ".join(cells) + " | التغيّر (after/before) |")
                lines.append("|---" * (len(cells) + 2) + "|")
                for k in KEYS:
                    vals = [val(c, k) for c in cells.values()]
                    b, f = val(cells["before"], k), val(cells["after"], k)
                    ratio = f"{(f - b) / b * 100:+.0f}%" if isinstance(b, (int, float)) and b else "—"
                    lines.append(f"| {k} | " + " | ".join(str(v) for v in vals) + f" | {ratio} |")
                same = cells["before"].get("results") == cells["after"].get("results")
                lines.append(f"\nالنتائج متطابقة: {'نعم' if same else 'لا'}\n")
    text = "\n".join(lines)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
