---
name: directed_actions
description: "أوامر المالك المباشرة: هدف صريح (تفاعل موجّه) أو مهمة حرّة يختار لها الموظف هدفاً. لا تقترح شيئاً بلا أمر مطابق."
kind: employee
entry: skill.py
class: DirectedActionsSkill
order: 100
uses-capabilities: [reply_to_user, like_post, retweet_post, quote_post, follow_user]
---
# directed_actions

مهارة **موظف** مركّبة وإلزامية (`always_on`) تجمع `directed_engager` و`directed_mission`.
كلتاهما تعمل فقط حين يحمل الحدث أمراً مطابقاً من المالك، فلا توسّع أي صلاحية.
