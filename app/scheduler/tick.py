"""
Scheduler Tick — (مُبسّط بعد نقل النشر التلقائي إلى app/x server)

دور هذا الـ tick حالياً:
- يتعامل فقط مع منصات غير X (instagram, facebook, ...) — يمرّرها لنظام خارجي (n8n) عبر JSON
- تغريدات X يتولاها سيرفر app/x مباشرة عبر API /api/scheduled_post
- لو كان منصة X فقط، فهذا الـ tick فعلياً no-op

هذا الـ tick سيخدم منصات أخرى مستقبلاً (Instagram, TikTok scheduling, ...)
"""
import asyncio
import logging
from pathlib import Path
import json

from app.db.database import SessionLocal
from app.services.schedule_service import get_due_events, mark_ready_to_publish

logger = logging.getLogger(__name__)

OUTPUTS_DIR = Path(__file__).parent.parent.parent / "data" / "schedule_outputs"
TICK_INTERVAL = 30


def tick_once() -> int:
    """دورة واحدة: الأحداث المستحقة لمنصات غير X ⇒ READY_TO_PUBLISH + ملف JSON. يشغّلها قائد واحد فقط
    (app/services/periodic) فلا يُعالَج الحدث مرتين حين يعمل أكثر من مجدول."""
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    handled = 0
    db = SessionLocal()
    try:
        for event in get_due_events(db):
            # تخطّى تغريدات X — سيرفر app/x يتولاها
            if event.platform == "x":
                continue
            mark_ready_to_publish(db, event)
            out_file = OUTPUTS_DIR / f"{event.schedule_event_id}.json"
            out_file.write_text(json.dumps(event.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            logger.info(f"[Scheduler] {event.schedule_event_id} ({event.platform}) → READY_TO_PUBLISH | JSON: {out_file}")
            handled += 1
    finally:
        db.close()
    return handled


async def scheduler_tick():
    """
    يعمل كل TICK_INTERVAL ثانية:
    - يفحص الأحداث المجدولة من منصات غير X
    - يحدّث حالتها إلى READY_TO_PUBLISH
    - يكتب JSON إلى مجلد outputs (لـ n8n أو نظام خارجي)

    ⚠️ تغريدات X لا تمر من هنا — سيرفر app/x يتولاها مباشرة عبر:
       POST /api/scheduled_post في app/x  (مع callback لإشعار الشات)
    """
    logger.info("Scheduler tick started (non-X platforms handler)")
    while True:
        try:
            await asyncio.to_thread(tick_once)
        except Exception as e:
            logger.error(f"[Scheduler] tick error: {e}")
        await asyncio.sleep(TICK_INTERVAL)
