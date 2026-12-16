---
name: content_creator
description: "صانع المحتوى: منشور أصلي مؤرَّض بموضوع حقيقي — نمط يومي (رئيس التحرير) أو انتشاري (ترند)، ثريد أو تغريدة، ضمن هدف النشر والتخصص، والأوامر المباشرة والموجز الإعلامي المسبق."
kind: employee
entry: skill.py
class: ContentCreatorSkill
order: 30
uses-capabilities: [publish_content, publish_thread]
---
# content_creator

مهارة **موظف** مركّبة (2026-12-16) تجمع `daily_content_creator` و`viral_content_creator` كقناتين.

- القناة اليومية تختار الموضوع كرئيس تحرير؛ الانتشارية تكتب عن الترند المؤرَّض.
- في `AEOS_CYCLE_PROFILE=v2`: موضوع واحد لكل فرصة — إن اقترحت القناة اليومية منشوراً فلا تقترح
  الانتشارية منشوراً ثانياً في الدورة نفسها، ومجموعة المرشّحين تُحسب مرة واحدة.
- كل قناة تحتفظ باسمها القديم في سجل التعلّم والإيقاف المؤقت (`arm = publish_content|daily_content_creator`).
- تعطيل قناة: `skills_opt_out` (أو تثبيت اسم القناة الأخرى وحده).
