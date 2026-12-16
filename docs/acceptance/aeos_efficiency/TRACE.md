# مسار حدث AEOS من الإقلاع إلى الحفظ (main، 2026-12-16)

## 1) حدث مجدول
1. `app/aeos/bootstrap.py` → `AEOSPlatform._build`: سجل MCP (المدمجة + `system/mcps`)، القدرات (`default_capabilities`)،
   المهارات (`default_skills` → `SkillRegistry`)، المخطط، محرك القرار، و`cycle_factory` (18 مرحلة، تُنشأ **لكل دورة**).
2. `scheduler/scheduler.py` (`WakeScheduler`): عند `next_wake_at` يُنشئ `Event(SCHEDULER, source="scheduler")` بلا حمولة،
   ويضعه في الطابور (`AEOS_RUNTIME=durable` ⇒ `execution_jobs` عبر `DbJobQueue`، وإلا `InMemoryJobQueue`).
3. العامل (`runtime/durable_workers.py`) يحجز المهمة بعقد وسياج ثم `RuntimeManager.run_cycle` (`runtime/manager.py`):
   - تحميل الإعداد من القاعدة، رفض الحالة غير النشطة/الدورة الجارية، `_apply_resume` (أفعال نُفّذت قبل انقطاع ⇒ `resume_skip`).
   - بناء `ExecutionContext` (الإعداد، الحدث، الذاكرة، MCP، القدرات، مساحة العمل، النموذج، الميزانية، السجل، `fail_closed`).
   - `cycle_factory()` ثم `CognitiveCycle.run(context)` (`cognition/cycle.py`).
4. `CognitiveCycle.run`:
   - v2 فقط: `route.choose` (سريع/اعتيادي/معمّق بقواعد محلية) قبل أي رصد، وترتيب «الأولويات» قبل «الاستراتيجية».
   - لكل مرحلة: فحص الميزانية/الإلغاء، `skip_reason` (الحارس بلا قرارات، الضغط، المسار السريع)، تشغيل معزول،
     `phase_timings_ms`/`phase_outputs`/`phase_errors`، نقطة استعادة.
   - المراحل: observe → topic_intel → performance → emotion → analyze → think → strategy → prioritize → plan → decide
     → guard → execute → evaluate → learn → critique → graph_memory → support → save.
5. داخل execute: لكل قرار `_durable_gate` (حد الأدوات + `ActionJournal.begin` INTENT) ثم `CapabilityRegistry.execute`
   (`security/gateway.capability`) ثم القدرة (`capabilities/handlers.py`): بحث موحّد `_research_brief` → توليد → فحص جودة
   → **`_final_gate` (الفحص النهائي للنص والوجهة والوسائط)** → أداة X (`security/gateway.mcp` يتحقق من الملكية والسقوف)
   → `journal.finish` (SUCCEEDED/FAILED/UNKNOWN).
6. بعد الدورة في `run_cycle`: حفظ الإعداد (`repo.save`)، إعادة الجدولة، صف `execution_logs` (`phase='cycle'`، `outcome`
   يحمل التقرير: النتائج، `phase_timings_ms`، `phase_groups_ms`، `phase_skips`، `route`، `tool_call_log`، `final_guard`…)،
   إغلاق نقطة الاستعادة، وإشعار الشات.

## 2) أمر مباشر من الشات
`services/employee_mission.py` / مسار الشات يبني `Event(MANUAL)` بحمولة `directed_topic` أو `directed_engagement`
أو `directed_mission` (حقول يملكها الخادم — `api/routes.py` يرفضها في `/trigger`)، ثم الطابور نفسه. الفرق داخل الدورة:
- `directed_actions` (قناتا `directed_engager`/`directed_mission`) و`content_creator.daily_content_creator` تقترح فعل
  المالك بـ`owner_directed=True`.
- الحارس والفحص النهائي يعفيان أمر المالك (المرجع الأعلى)، وتبقى السقوف والصلاحيات وسجل الأفعال كما هي.
- v2: حمولة برابط أو ادعاء رقمي/حساس ⇒ مسار معمّق (مصدران مستقلان، وإلا يُحذف الادعاء غير المؤكد).

## 3) أين تُقاس الأشياء
| ما يُقاس | المصدر |
|---|---|
| زمن الدورة والمرحلة | `execution_logs.duration_ms`، `outcome.phase_timings_ms`، `phase_groups_ms` |
| انتظار الطابور | `execution_jobs.created_at → started_at` |
| نداءات النموذج والرموز والتكلفة | `llm_usage` (لكل `cycle_id`) |
| أدوات MCP وحالة الذاكرة | `outcome.tool_call_log` (hit/miss/backoff/invalid/error، الزمن، حجم الناتج) |
| البحث وقرارات الكفاية | `outcome.research` و`research_decisions` |
| الفحص النهائي | `outcome.final_guard` |
