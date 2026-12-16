# مصفوفة المهارات والأدوات (من الكتالوج الفعلي)

عدّ الموظفين: لم يُطلب

## المهارات (kind: employee)

| المهارة | مفعّلة | always_on | claim_priority | القدرات المقترحة | الخادم | مسموحة لـ | أفعالها المنفّذة (خط الأساس) |
|---|---|---|---|---|---|---|---|
| system_tools | نعم | نعم | -100 | — | — (لا يقترح أفعالاً) | — | 0 |
| unslop_guard | نعم | نعم | -100 | — | — (لا يقترح أفعالاً) | — | 0 |
| stock_media | نعم | نعم | -100 | — | — (لا يقترح أفعالاً) | — | 0 |
| trend_participation | نعم | نعم | 75 | publish_content, quote_post, reply_to_user | x (+content)؛ x (+content، research)؛ x (+content، search/ext research، image/pixabay) | — | 160 |
| on_this_day | نعم |  | 45 | publish_content | x (+content، search/ext research، image/pixabay) | — | 73 |
| daily_content_creator | نعم |  | 40 | publish_content | x (+content، search/ext research، image/pixabay) | — | 73 |
| community_engager | نعم |  | 90 | reply_to_user, like_post, read_notifications | playwright_x؛ x؛ x (+content) | — | 98 |
| trend_watcher | نعم |  | 5 | research_topic, store_knowledge | memory؛ search | — | 0 |
| content_quoter | نعم |  | 60 | quote_post | x (+content، research) | — | 7 |
| swipe_file | نعم |  | 50 | bookmark_post | x | — | 4 |
| timeline_engager | نعم |  | 10 | browse_timeline, like_post, retweet_post, reply_to_user, follow_user | playwright_x؛ x؛ x (+content) | — | 147 |
| viral_content_creator | نعم |  | 35 | publish_content | x (+content، search/ext research، image/pixabay) | — | 73 |
| directed_engager | نعم | نعم | 100 | reply_to_user, like_post, retweet_post | x؛ x (+content) | — | 124 |
| directed_mission | نعم | نعم | 100 | reply_to_user, like_post, retweet_post, quote_post, follow_user | x؛ x (+content)؛ x (+content، research) | — | 154 |

المرحلة: المقترح في plan (PlanPhase ← SkillBasedPlanner)، والأثر في execute (ExecutePhase ← capabilities).

## خوادم MCP الخارجية وأدوارها

| الخادم | مفعّل | جاهز (أدوات مسموحة) | الأداة | مسموحة | الدور المعلن | الدور الفعلي في البحث العام | مستدعاة (خط الأساس) |
|---|---|---|---|---|---|---|---|
| nawah_brief | نعم | نعم | research | نعم | research_deep | — | 3 |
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
