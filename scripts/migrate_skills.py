"""ترحيل أسماء المهارات (14 ← 8) — تجريبي بلا كتابة افتراضياً، آمن عند التكرار، وقابل للاسترجاع.

القاعدة: مهارة مركّبة تحلّ محل قنواتها **فقط** إن كانت كل قنواتها مثبّتة. من ثبّت قناة واحدة وأوقف
الأخرى يبقى باسم القناة القديم (= تلك القناة وحدها) — الترحيل لا يوسّع الصلاحيات. القراءة بالأسماء
القديمة مدعومة دائماً (SkillRegistry)، فالترحيل تنظيف لا شرط للتشغيل.

يكتب فقط ``skills_json`` ومفتاحَي ``skills_opt_out``/``skills_schema_version`` في قواعد العمل، لكل موظف
في معاملة مستقلة بقفل الصف. لا يمسّ سجل الأفعال ولا حالة التعلّم ولا العدادات (نسخة منها في الملف
الاحتياطي للمراجعة فقط).

    python scripts/migrate_skills.py                 # تقرير تجريبي (لا كتابة)
    python scripts/migrate_skills.py --apply         # نسخة احتياطية في data/backups ثم الترحيل
    python scripts/migrate_skills.py --restore FILE  # استعادة المهارات المتأثرة فقط من نسخة احتياطية
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

SCHEMA_VERSION = 2


def plan_one(installed, opt_out, composites):
    """(القائمة الجديدة، التعارضات). دالة نقية — تُختبر بلا قاعدة."""
    installed = list(dict.fromkeys(installed or []))
    out, conflicts = list(installed), []
    for parent, chans in composites.items():
        present = [c for c in chans if c in out]
        if parent in out and present:
            conflicts.append(f"{parent} مع قناة {present} مثبّتتان معاً")
        if parent in out:
            dropped = [c for c in chans if c in (opt_out or [])]
            if dropped:
                conflicts.append(f"{parent} مثبّتة وقنوات معطّلة {dropped} (تبقى معطّلة)")
        if present and len(present) == len(chans) and not any(c in (opt_out or []) for c in chans):
            idx = min(out.index(c) for c in present)
            out = [x for x in out if x not in chans]
            if parent not in out:
                out.insert(min(idx, len(out)), parent)
    return out, conflicts


def _rows():
    from app.db.database import SessionLocal
    from app.db.models import AIEmployee

    with SessionLocal() as db:
        return [(r.id, r.account_username, json.loads(r.skills_json or "[]"), json.loads(r.business_rules_json or "{}"),
                 json.loads(r.runtime_state_json or "{}") if hasattr(r, "runtime_state_json") else {})
                for r in db.query(AIEmployee).all()]


def _write(eid, skills, rules_patch):
    from app.db.database import SessionLocal
    from app.db.models import AIEmployee

    with SessionLocal() as db:
        row = db.query(AIEmployee).filter(AIEmployee.id == eid).with_for_update().one_or_none()
        if row is None:
            return False
        rules = json.loads(row.business_rules_json or "{}")
        for k, v in rules_patch.items():
            if v is None:
                rules.pop(k, None)
            else:
                rules[k] = v
        row.skills_json = json.dumps(skills, ensure_ascii=False)
        row.business_rules_json = json.dumps(rules, ensure_ascii=False)
        db.commit()
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore", default="")
    a = ap.parse_args()
    from app.aeos.skills.system_skills import composite_map

    if a.restore:
        data = json.loads(Path(a.restore).read_text(encoding="utf-8"))
        n = 0
        for e in data["employees"]:
            if e.get("changed"):
                n += _write(e["id"], e["installed_skills"], {"skills_opt_out": e.get("skills_opt_out"),
                                                             "skills_schema_version": e.get("skills_schema_version")})
        print(json.dumps({"restored": n}, ensure_ascii=False))
        return 0

    composites = composite_map()
    report = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "schema_version": SCHEMA_VERSION,
              "employees": [], "affected": 0, "already_migrated": 0, "legacy_names": {}, "conflicts": 0}
    legacy = {c for chans in composites.values() for c in chans}
    for eid, handle, skills, rules, rs in _rows():
        new, conflicts = plan_one(skills, rules.get("skills_opt_out"), composites)
        changed = new != skills or rules.get("skills_schema_version") != SCHEMA_VERSION
        for n in skills:
            if n in legacy:
                report["legacy_names"][n] = report["legacy_names"].get(n, 0) + 1
        report["affected"] += int(new != skills)
        report["already_migrated"] += int(rules.get("skills_schema_version") == SCHEMA_VERSION)
        report["conflicts"] += len(conflicts)
        report["employees"].append({
            "id": eid, "account": handle, "installed_skills": skills, "new_skills": new, "changed": changed,
            "skills_opt_out": rules.get("skills_opt_out"), "skills_schema_version": rules.get("skills_schema_version"),
            "conflicts": conflicts,
            # للمراجعة والاستعادة اليدوية فقط — الترحيل لا يكتبها
            "learning_backup": (rs.get("flags") or {}).get("learning") if isinstance(rs, dict) else None})
    if not a.apply:
        print(json.dumps({k: report[k] for k in ("affected", "already_migrated", "legacy_names", "conflicts")}
                         | {"employees": len(report["employees"]), "dry_run": True}, ensure_ascii=False))
        for e in report["employees"]:
            if e["changed"] or e["conflicts"]:
                print(f"- {e['account']}: {e['installed_skills']} → {e['new_skills']} {e['conflicts'] or ''}")
        return 0
    backup = ROOT / "data" / "backups" / f"skills_migration_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    n = 0
    for e in report["employees"]:
        if e["changed"]:
            n += _write(e["id"], e["new_skills"], {"skills_schema_version": SCHEMA_VERSION})
    print(json.dumps({"migrated": n, "backup": str(backup)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
