"""مصفوفة المهارات ← المقترحات ← القدرات ← الخوادم ← الأدوات، من الكتالوج الفعلي (قراءة فقط).

تميّز: مسجّل (SkillRegistry عند الإقلاع) / مفعّل (system_state) / مسموح (installed_skills أو
allowed_tools، عدّاد موظفين فقط) / مستدعى ومستخدَم فعلاً (من تقرير خط الأساس إن مُرِّر).
لا أسرار ولا نصوص خاصة: أسماء وأعداد فقط.

    python scripts/skill_matrix.py [--baseline docs/acceptance/aeos_efficiency/baseline.json] [--employees]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

#: القدرة ← خادم MCP الذي تنفّذ عبره (من handlers.py: tool= / context.server)
CAP_SERVER = {
    "publish_content": "x (+content، search/ext research، image/pixabay)", "publish_thread": "x (+content، research)",
    "schedule_post": "x (+content)", "reply_to_user": "x (+content)", "quote_post": "x (+content، research)",
    "retweet_post": "x", "like_post": "x", "follow_user": "x", "bookmark_post": "x", "unfollow_user": "x",
    "browse_timeline": "playwright_x", "read_notifications": "playwright_x", "read_own_metrics": "playwright_x",
    "research_topic": "search", "store_knowledge": "memory", "fetch_news": "news", "fetch_trends": "news/search",
}
#: المرحلة التي تعمل فيها المهارة/القدرة
PHASE = {"propose": "plan (PlanPhase ← SkillBasedPlanner)", "execute": "execute (ExecutePhase ← capabilities)"}


def _employee_counts():
    try:
        from sqlalchemy import text

        from app.db.database import engine, is_postgres

        with engine.connect() as conn:
            if is_postgres(engine):
                conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = conn.execute(text("SELECT skills_json, mcp_servers_json FROM ai_employees")).fetchall()
    except Exception as exc:  # noqa: BLE001
        return None, f"تعذّر: {type(exc).__name__}"
    skills, servers = {}, {}
    for s, m in rows:
        for n in json.loads(s or "[]"):
            skills[n] = skills.get(n, 0) + 1
        for n in json.loads(m or "[]"):
            servers[n] = servers.get(n, 0) + 1
    return {"employees": len(rows), "skills": skills, "servers": servers}, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default="")
    ap.add_argument("--employees", action="store_true", help="عدّ الموظفين المسموح لهم (قراءة فقط من القاعدة)")
    ap.add_argument("--out", default=str(ROOT / "docs" / "acceptance" / "aeos_efficiency" / "matrix.md"))
    a = ap.parse_args()

    from app.aeos.employee import tool_use as TU
    from app.aeos.mcp.servers import external_mcp as X
    from app.aeos.skills import system_skills as SS

    base = json.loads(Path(a.baseline).read_text(encoding="utf-8")) if a.baseline else {}
    used_tools = base.get("mcp_tools") or {}
    used_actions = base.get("actions") or {}
    counts, why = _employee_counts() if a.employees else (None, "لم يُطلب")

    lines = ["# مصفوفة المهارات والأدوات (من الكتالوج الفعلي)", "",
             f"عدّ الموظفين: {why or counts.get('employees')}", "",
             "## المهارات (kind: employee)", "",
             "| المهارة | مفعّلة | always_on | claim_priority | القدرات المقترحة | الخادم | تثبيتات (المهارة + قنواتها بأسمائها القديمة) | أفعال قدراتها في خط الأساس (مشتركة بين المهارات، غير منسوبة) |",
             "|---|---|---|---|---|---|---|---|"]
    for s in SS._employee_specs():
        inst = SS.employee_skill_class(s["cls"])()
        caps = list(getattr(inst, "uses_capabilities", []) or s.get("uses_capabilities") or [])
        servers = sorted({CAP_SERVER.get(c, "?") for c in caps}) or ["— (لا يقترح أفعالاً)"]
        names = [s["slug"], *getattr(inst, "channels", ())]
        allowed = sum((counts or {}).get("skills", {}).get(n, 0) for n in names) if counts else "—"
        executed = sum(used_actions.get(c, 0) for c in caps) if used_actions else "—"
        chans = getattr(inst, "channels", ())
        label = s["slug"] + (f" (قنوات: {', '.join(f'{c}[{ch.claim_priority}]' for c, ch in zip(chans, inst.channel_instances()))})"
                             if chans else "")
        lines.append(f"| {label} | {'نعم' if s.get('enabled', True) else 'لا'} | "
                     f"{'نعم' if getattr(inst, 'always_on', False) else ''} | {getattr(inst, 'claim_priority', 0)} | "
                     f"{', '.join(caps) or '—'} | {'؛ '.join(servers)} | {allowed} | {executed} |")
    lines += ["", "خصائص (kind: feature — لا تقترح أفعالاً، تُطفأ من اللوحة): "
              + "، ".join(f"{s['slug']} ({'مفعّلة' if s.get('enabled', True) else 'مطفأة'})"
                         for s in SS.list_skills() if s.get("kind") == "feature")]
    lines += ["", f"المرحلة: المقترح في {PHASE['propose']}، والأثر في {PHASE['execute']}.", "",
              "## خوادم MCP الخارجية وأدوارها", "",
              "| الخادم | مفعّل | جاهز (أدوات مسموحة) | الأداة | مسموحة | الدور المعلن | الدور الفعلي في البحث العام | مستدعاة (خط الأساس) |",
              "|---|---|---|---|---|---|---|---|"]
    for c in X.list_configs():
        srv = X.ExternalMCPServer(c)
        allowed = set(srv.allowed)
        for t in c.get("tools") or []:
            role = TU._role_of(c, t) if t.get("name") in allowed else None
            lines.append(f"| {c['slug']} | {'نعم' if c.get('enabled', True) else 'لا'} | "
                         f"{'نعم' if srv.health() else 'لا'} | {t.get('name')} | {'نعم' if t.get('name') in allowed else ''} | "
                         f"{(c.get('tool_roles') or {}).get(t.get('name'), '')} | {(role or {}).get('role', '—')} | "
                         f"{used_tools.get(t.get('name'), 0)} |")
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"written {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
