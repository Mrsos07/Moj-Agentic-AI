---
name: engagement
description: "التفاعل: ردود المنشنات أولاً (قناة المجتمع) ثم التفاعل مع الخط الزمني حسب الاهتمام (رد/إعجاب/إعادة نشر/متابعة)، بحدود كل فعل وحجز الأهداف."
kind: employee
entry: skill.py
class: EngagementSkill
order: 40
uses-capabilities: [reply_to_user, like_post, retweet_post, follow_user, read_notifications, browse_timeline]
---
# engagement

مهارة **موظف** مركّبة (2026-12-16) تجمع `community_engager` و`timeline_engager` كقناتين منفصلتين داخلياً.

- كل قناة بأولوية حجزها الأصلية (المجتمع 90، التايم لاين 10) — الاقتباس والحفظ يبقيان بينهما في الحوض.
- أولوية الردود على المنشنات وحدود كل فعل (يومية ولكل دورة) كما هي.
- سجل التعلّم يبقى لكل قناة باسمها القديم.
