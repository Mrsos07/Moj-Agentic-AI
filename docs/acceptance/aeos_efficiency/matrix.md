# مصفوفة المهارات والأدوات (من الكتالوج الفعلي)

عدّ الموظفين: لم يُطلب

## المهارات (kind: employee)

| المهارة | مفعّلة | always_on | claim_priority | القدرات المقترحة | الخادم | تثبيتات (المهارة + قنواتها بأسمائها القديمة) | أفعال قدراتها في خط الأساس (مشتركة بين المهارات، غير منسوبة) |
|---|---|---|---|---|---|---|---|
| trend_participation | نعم | نعم | 75 | publish_content, quote_post, reply_to_user | x (+content)؛ x (+content، research)؛ x (+content، search/ext research، image/pixabay) | — | — |
| on_this_day | نعم |  | 45 | publish_content | x (+content، search/ext research، image/pixabay) | — | — |
| content_creator (قنوات: daily_content_creator[40], viral_content_creator[35]) | نعم |  | 40 | publish_content | x (+content، search/ext research، image/pixabay) | — | — |
| engagement (قنوات: community_engager[90], timeline_engager[10]) | نعم |  | 90 | reply_to_user, like_post, read_notifications, browse_timeline, retweet_post, follow_user | playwright_x؛ x؛ x (+content) | — | — |
| source_research (قنوات: trend_watcher[5]) | نعم |  | 5 | research_topic, store_knowledge | memory؛ search | — | — |
| content_quoter | نعم |  | 60 | quote_post | x (+content، research) | — | — |
| swipe_file | نعم |  | 50 | bookmark_post | x | — | — |
| directed_actions (قنوات: directed_engager[100], directed_mission[100]) | نعم | نعم | 100 | reply_to_user, like_post, retweet_post, quote_post, follow_user | x؛ x (+content)؛ x (+content، research) | — | — |

خصائص (kind: feature — لا تقترح أفعالاً، تُطفأ من اللوحة): stock_media (مفعّلة)، system_tools (مفعّلة)، unslop_guard (مفعّلة)

المرحلة: المقترح في plan (PlanPhase ← SkillBasedPlanner)، والأثر في execute (ExecutePhase ← capabilities).

## خوادم MCP الخارجية وأدوارها

| الخادم | مفعّل | جاهز (أدوات مسموحة) | الأداة | مسموحة | الدور المعلن | الدور الفعلي في البحث العام | مستدعاة (خط الأساس) |
|---|---|---|---|---|---|---|---|
| nawah_brief | نعم | نعم | research | نعم | research_deep | — | 0 |
| nawah_brief | نعم | نعم | brief | نعم | brief | — | 0 |
| nawah_clone | نعم | نعم | list_clones | نعم | style | — | 0 |
| nawah_clone | نعم | نعم | get_clone | نعم | style | — | 0 |
| nawah_clone | نعم | نعم | create_clone | نعم | write | — | 0 |
| nawah_clone | نعم | نعم | delete_clone | نعم | write | — | 0 |
| nawah_clone | نعم | نعم | write | نعم | generate | — | 0 |
| nawah_clone | نعم | نعم | score | نعم | score | — | 0 |
| tavily | نعم | نعم | tavily_search | نعم | search | search | 0 |
| tavily | نعم | نعم | tavily_extract | نعم | extract | extract | 0 |
| tavily | نعم | نعم | tavily_crawl |  | skip | — | 0 |
| tavily | نعم | نعم | tavily_map |  | skip | — | 0 |
| tavily | نعم | نعم | tavily_research |  | skip | — | 0 |
| trendsmcp | نعم | لا | trends___get_context |  |  | — | 0 |
| trendsmcp | نعم | لا | trends___get_growth |  |  | — | 0 |
| trendsmcp | نعم | لا | trends___get_reviews |  |  | — | 0 |
| trendsmcp | نعم | لا | trends___get_time_series |  |  | — | 0 |
| trendsmcp | نعم | لا | trends___get_top_trends |  |  | — | 0 |
| trendsmcp | نعم | لا | trends___get_usage |  |  | — | 0 |
