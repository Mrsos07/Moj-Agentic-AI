# Project notes for coding agents

## Publishing — standing instruction from the owner (automatic, every time)
- After any change is finished AND verified (relevant `verify_*.py` + frontend build if touched),
  publish it without asking: `.\scripts\publish.ps1 -Message "<why, in Arabic>"`. It commits,
  pushes `main` to GitHub (fast-forward only, never force) and updates the OneDrive copy
  (`C:\Users\pc\OneDrive\Desktop\Moj-Agentic-AI`, `git pull --ff-only`, skipped if it has local edits).
- The script refuses and unstages if a forbidden file (`.env`, `data/`, cookies, `*.db`,
  secrets files) or a secret-key pattern is in the diff. Never bypass it; move the value to
  `.env`/`data/` instead. Exit code 2 = the three copies disagree — investigate.
- Do NOT publish half-done or failing work just to "keep it synced".
- `publish.ps1` stages EVERYTHING (`git add -A`). Run `git status` in a separate step BEFORE publishing,
  and `git stash push -- <file>` any file you did not change (the owner often has work in progress in the
  same tree). On 2026-11-16, a publish swept in the owner's uncommitted identity-preview fix
  (`identity_service.py`, `vite.config.js`, `verify_identity.py`) because status and publish ran in one batch.

## Security rules (review 2026-11-08)
- X session cookies were tracked in Git despite `.gitignore`: 6 JSON files with `auth_token`/`ct0` in
  `app/x/loginx/CookiesBackup/` and `app/x/loginx2026/cookies/`, plus `debug_post.html`, which held
  `ct0` in `document.cookie`. They were tracked BEFORE the ignore rule, so the old staged-diff check
  never saw them. They are now untracked (local copies kept). `publish.ps1` scans the WHOLE tree
  (`git ls-tree` paths + `git grep` for key/`auth_token`/`ct0` values and cookie-export JSON shape)
  before every push. Deleting a forbidden file is allowed; adding one is not. The history still has them
  until the owner approves a rewrite.
- Auth has ONE gate: `app/auth/token_guard.authenticate(token, db=None)` checks signature+expiry,
  then revocation, then that the user exists and is active, then that the token was issued after the
  user's `revoke_user` cutoff. `middleware`, `dependencies`, `ownership.user_from_token` (WebSocket)
  and `/verify` all call it. Never decode a JWT for auth anywhere else.
  - Revocations are stored as the sha256 of the token, in Redis AND in `data/auth_revocations.json`.
    A Redis outage never turns logout into a fake success; if the local write fails, logout returns 503.
  - `revoke_user` runs on password change, deactivation and deletion.
  - Tokens carry `jti`: two same-second tokens used to be byte-identical.
- The chat WebSocket re-authenticates on EVERY message and every 60 s while idle. On failure it sends
  `auth_expired` and closes with 4401.
- Internal callbacks (`app/auth/internal.py` v2) use a key domain-separated from the JWT secret
  (`INTERNAL_CALLBACK_SECRET` overrides it). `exp` and `nonce` are inside the HMAC; a nonce is consumed
  once, persisted in `data/internal_callback_nonces.json`. Login TTL is 30 min; schedule TTL is
  run_at + 1 day. Tests: section 4/4c of `verify_isolation.py`, which isolates those files in a temp dir.

## Production (Docker) — re-verified 2026-11-10 from a clean clone (all 5 services healthy)
- The server install guide is `دليل_الدوكر.txt` (Ubuntu 26.04 via Docker's official apt repo — verified in a clean ubuntu:26.04 container: Docker 29.9.3, Compose v5.7.1; DNS, ufw, .env with `openssl` secrets, first
  admin, update, backup/restore, troubleshooting). Keep it in sync when deployment changes.
- `cp .env.docker.example .env` (UTF-8), fill the keys + `NEO4J_PASSWORD` + `DOMAIN`, then `docker compose up -d --build`.
  Services: `caddy` (the ONLY public ports, 80/443; automatic Let's Encrypt when `DOMAIN` is set, plain
  HTTP on `:80` when it is empty), `backend` (ONE process: `python run.py` with RELOAD=0, BIND_HOST=0.0.0.0; it spawns
  xsuite 5789, loginx 5000 and identity 5990 inside the container), `frontend` (Nginx: serves
  dist and proxies /api, /ws, /static, /health), `neo4j:5.26-community` and `redis:7.4-alpine`.
  backend and frontend are published on 127.0.0.1 only (diagnostics). Never scale the backend (>1 replica).
- First admin / any account: `docker compose exec backend python scripts/create_user.py --email … [--role admin] [--reset]`.
  The template sets `ALLOW_REGISTRATION=false`: open signup let anyone spend the system LLM key, and
  there is no API that creates users. The script validates the email with `EmailStr` (a `*.local`
  admin could never log in), and `--reset` calls `revoke_user`.
- Client IP behind the proxies: uvicorn saw nginx's container IP for EVERY user, so the per-IP login limit
  (20/15 min) would have locked everyone out together. Now Caddy sets XFF, nginx trusts it only from
  private ranges (`set_real_ip_from` + `real_ip_recursive`) and forwards ONE address
  (`X-Forwarded-For $remote_addr`, never `$proxy_add_x_forwarded_for`, which the client can prepend
  to), and the backend sets `FORWARDED_ALLOW_IPS=*`. With `*`, uvicorn takes the first XFF entry.
  Verified live: a forged `X-Forwarded-For: 6.6.6.6` is ignored.
- Gotchas found by the 2026-11-10 run (all locked in section 7 of `verify_security.py`):
  - An empty `DOMAIN` reached Caddy as `""`, and the Caddyfile default didn't apply («unrecognized global
    option: encode»). The default now lives in compose: `${DOMAIN:-:80}`.
  - nginx drops server-level `add_header` in any location that has its own `add_header`, so UI pages had
    no X-Frame-Options. The headers are now repeated in the locations, and Caddy also sets them plus HSTS.
  - A single-file bind mount keeps the OLD inode after `git pull` replaces the file, and without `--watch`
    Caddy never reloads. Caddy now mounts `./deploy` and runs with `--watch`.
  - `backups/` was in neither `.gitignore` nor `.dockerignore`, so `--build` would have copied cookies and
    secrets into the image.
  - `*.sh` must be LF (`.gitattributes`). The scripts handle Git Bash path conversion (`cygpath`/`MSYS_NO_PATHCONV`).
- Updating production: ALWAYS `cd /opt/moj && ./scripts/update.sh`, run on the server by the owner.
  - It takes a backup, then `git pull --ff-only origin main`, then `docker compose up -d --build --remove-orphans`.
  - It then waits until every service is healthy (`migrate` exited 0), checks `/health` and prints the migration head.
  - It refuses to run with local edits. On failure it prints rollback commands and never runs them itself.
  - `--check` only lists new commits. The log goes to `backups/update-*.log`.
  - `scripts/update.ps1` is a pwsh wrapper; the server is Ubuntu, where bash is the real runner.
  - Keep the script in sync with guide section 10 when deployment changes.
- Backup/restore: `scripts/backup.sh [dir] [--with-neo4j]` takes an SQLite online backup, tars the
  backend volumes via `--volumes-from`, and copies `.env`. `scripts/restore.sh <dir>` asks for confirmation
  and replaces everything. Both were verified live: a user created after the backup is gone after the
  restore, and login still works.
- Identity (5990) runs on OpenRouter since 2026-11-16 (it was Gemini direct with `GEMINI_API_KEY`, and was skipped without it).
  - `identity_bridge` passes `resolve_llm()` to the child as `IDENTITY_LLM_API_KEY/BASE_URL/TEXT_MODEL`. The child runs from `app/identity`, so it can't find the root `.env` on its own.
  - Text uses the system chat model. Images (create AND edit, input image as data URL) use `IDENTITY_IMAGE_MODEL`, default `openai/gpt-5.4-image-2`. That is the newest GPT Image on OpenRouter (`/models`, 2026-04-21), called on `/chat/completions` with `modalities: [image, text]` + `image_config.aspect_ratio`.
  - Edit keeps the input's aspect ratio: measured, a 16:9 header came back 1024² without it.
  - Verified live through the bridge with NO Gemini key: profile text 3 s, profile 1024², header 1280×720, edit 1280×720.
- Node.js (Debian `nodejs` 20.19, in Dockerfile.backend) is REQUIRED: the Nawah clone + brief MCP servers are stdio `node <bundled .mjs>` (no npm install needed, the bundles are self-contained). Production said «Node.js غير مثبّت» until 2026-11-16. Verified in the image: both servers list their tools as the non-root `moj` user. With any key it boots (verified, HTTP 200).
- Gotchas found by the 2026-11-09 smoke run:
  - The old healthcheck hit `/api/health`, which doesn't exist; it is `/health`.
  - `.dockerignore` excluded `*.md`, which dropped every `system/skills/*/SKILL.md`, so the image had no skills.
  - `requirements.txt` listed `uiautomator2` twice (3.7.0 and 3.7.1), and pip failed with ResolutionImpossible.
  - Copying from Windows/OneDrive gives read-only dirs, so loginx died on `PermissionError` until `chmod -R u+w`.
  - `neo4j_service._port_open` probed 127.0.0.1 only. It now uses the host from `NEO4J_URI`.
- Volumes: `moj_data` (DB, employees, revocations, secrets), `moj_cookies` (X sessions),
  identity images and uploads. Runtime-added MCP manifests under `system/mcps` are NOT in a
  volume; they live in the image layer, so re-add them after a rebuild or bake them into git.

## PostgreSQL runtime and legacy import
- PostgreSQL is the only application database. Standard Compose starts postgres, migrates using Alembic, then starts the backend. Local runs use DATABASE_URL or libpq defaults for the database moj. Configure POSTGRES_PASSWORD for Compose.
- Alembic head 0006_postgres_stores adds xsuite, timeline and agent_security schemas. pg_dump covers all four stores. Security transactions serialize with a PostgreSQL advisory lock.
- Preserve original files during a maintenance cutover. For old Docker installations copy /app/app/x/instance from the stopped old container before replacing it. Follow دليل_الدوكر.txt for the primary database and scripts/import_service_store.py for service files. SQLite remains a legacy import format. A Chromium cookie database read by loginx belongs to the browser.
- Runtime verification requires a separate MOJ_TEST_DATABASE_URL with permission to create disposable PostgreSQL databases. The SQLite cases in verify_database exercise the historical import format.
- The following notes document the earlier dual-dialect migration and its test results.

- Dialect traps (all measured, all locked in `verify_database.py`):
  - SQLite never enforced `String(n)`, and `Message.confidence` is `String(10)` holding `str(float)` (18 chars).
    Free text uses `app.db.types.FreeText(n)`: VARCHAR on SQLite, TEXT on PG. Keys, ids, emails and statuses stay bounded.
  - SQLite never enforced FKs. The real DB had 27 `employee_memories` of deleted employees, and 3 test fixtures
    wrote children with no parent (`verify_memory`/`learning`/`unslop`, now fixed). On PG such a write is an `IntegrityError`.
  - `LIKE` is case-insensitive on SQLite and case-sensitive on PG, so use `ilike` (`layers.py`).
  - Text ORDER BY: create PG databases with `LOCALE_PROVIDER builtin BUILTIN_LOCALE 'C.UTF-8'` (code-point
    order = SQLite). Compose sets `POSTGRES_INITDB_ARGS`; `transfer.collation_warning` checks it.
  - Outbox `seq`: a PG sequence hands out ids before commit, so 15 could commit before 14 and the browser
    (which asks for "after the last seq I saw") would lose 14. `outbox_record` takes
    `pg_advisory_xact_lock(0x4D4F4A01, user_id)`.
  - Read-modify-write (`task_checkpoints._update`, repository `_save`/`update_runtime_state`/`set_next_wake`) uses
    `with_for_update()`. `TC.begin` treats an `IntegrityError` on the same id as "already running" (idempotency).
  - `DB_OPTIMISTIC_LOCKING=1` (off by default): `ai_employees.version`. Saving a stale `EmployeeConfig` writes only
    the columns that caller changed (three-way merge against its load-time snapshot).
- Moving data: `scripts/sqlite_to_pg.py` (`app/db/transfer.py`).
  - Online-backup snapshot first. The snapshot (never the original) is adopted and upgraded, and the original's
    sha256 must match afterwards.
  - Batches commit together with `_sqlite_import_progress`, so `--resume` is exactly-once. Orphans go to
    `_migration_quarantine` (full row JSON, never deleted).
  - `setval` = max(max id, sqlite_sequence). Verification is count + order-independent sha256 per table.
  - `--reverse` writes PG to a NEW SQLite file and puts the quarantine back in its tables: measured identical to the source.
- Tests: `app/db/testing.use_temp_database()` builds via Alembic. `MOJ_TEST_DATABASE_URL=postgresql+psycopg2://…`
  runs the same tests on a throw-away PG database (refused if it equals `DATABASE_URL`).
  - `scripts/mask_sqlite.py` makes the masked copy that tests and staging use.
  - `scripts/run_verify.py` runs the whole suite to JSON.
  - `scripts/db_bench.py` measures p50/p95.
  - `scripts/db_baseline.py` snapshots schema, counts and endpoints.
- Staging (2026-11-22, docker, masked data, test secrets, no cookies) passed the whole guide path:
  first boot on SQLite adopted it, then backup, migrate, `sqlite_to_pg` in the container, up, smoke, backup/restore with
  `postgres.dump`, and reverse plus `--remove-orphans` back to SQLite with the PG-era writes kept.
  - Smoke via the full proxy: `scripts/staging_smoke.py` (login, employees, WS auth, outbox replay after a seq).
  - Gotchas it found:
    - nginx resolves `backend` once, so recreating only the backend (a new env, i.e. the PG cutover) left 502
      on every request. Fixed with `frontend.depends_on.backend.restart: true`.
    - On Windows the `COMPOSE_FILE` separator is `;` (`COMPOSE_PATH_SEPARATOR=:`).
    - `EmailStr` rejects `*.test`, so masked emails are `example.com`.
- Measured before the change: SQLite at 32 threads throws `database is locked` (checkpoints 5, claim_resume 3 errors
  out of 800). Don't read the PG numbers as "N workers supported": they are DB-ops only, not AEOS cycles or browsers.
- Publishing exception: the P0 package said "no automatic publish". Work happened on branch `feat/p0-postgres` in a
  separate worktree (`C:\Users\pc\moj-p0`), because the owner's `run.py` (RELOAD=1) runs from this folder and would
  have hot-reloaded half-done code and adopted the real `data/app.db`.

## Durable AEOS runtime (`AEOS_RUNTIME=durable`, P0 part 3, 2026-11-23, off by default)
- `legacy` (the default) is the old path, unchanged: in-memory queue, `run_cycle` directly. `durable` makes the DB table
  `execution_jobs` the queue AND the state (owner decision: no Redis Streams, so state and queue can never disagree).
- States (`runtime/states.py`): `CREATED → QUEUED → LEASED → RUNNING ⇄ WAITING → COMPLETED | FAILED | CANCELLED | TIMED_OUT`.
  - Every transition is one UPDATE conditioned on the allowed source state AND the `lease_token`.
- Claiming is a CAS UPDATE (QUEUED→LEASED).
  - A partial unique index `ux_execution_jobs_one_active` allows one LEASED/RUNNING/WAITING job per employee, even across processes.
  - Fairness: priority first, then the owner with fewer active jobs. `AEOS_TENANT_MAX_ACTIVE` is the per-owner quota.
- Fencing: every claim increments `lease_token`.
  - Heartbeat, start, finish and `ActionJournal.begin` are all fenced.
  - A worker that lost its lease gets `StaleLease`, writes nothing, and its budget is cancelled (the cycle stops at the next checkpoint).
- Expired leases (`reclaim_expired`, every `AEOS_RECLAIM_EVERY_SECONDS`):
  - Not started, or a scheduler cycle with NO external effect: back to the queue.
  - Anything with an effect: FAILED and the checkpoint reopened as «interrupted». The owner's decision stands: resume is manual.
  - `AEOS_AUTO_RETRY_INTERRUPTED=1` relaxes this only for manual jobs with no effect.
- Retry is exponential with jitter, then `dead_letter` (DLQ). A failure after an effect is never retried.
- Action journal (`aeos_action_journal`): INTENT is written BEFORE every X action and the result AFTER it.
  - An exception inside the capability means UNKNOWN. An INTENT whose worker died becomes UNKNOWN.
  - UNKNOWN is fail-closed (owner decision): never repeated automatically, skipped on resume, and the owner is told to verify.
- Budget per cycle (`runtime/budget.py`, a ContextVar read by `RoutedLLMProvider`, so content-server calls count too):
  - Limits: deadline, LLM calls, estimated tokens, cost, tool calls. There is also an LLM concurrency bulkhead.
  - Budget exhausted or deadline near (< min(90 s, 15%)): `emotion`/`critique`/`graph_memory` are skipped with a reason.
  - guard/decide/execute/save are never skipped for budget.
- PersonaGuard: with `AEOS_GUARD_FAIL_CLOSED=1` (the durable default), an LLM error or empty verdict means every guarded action
  is rejected with the reason. Legacy stays fail-open exactly as before.
- Phases: the only content-free skip is `guard` with no decisions.
  - Every report now carries `phase_skips` (reason), `phase_outputs` (scratch keys each phase wrote) and `runtime`.
    All three are persisted in `execution_logs.outcome`.
  - Measured on 219 real cycles: execute 57% and observe 36% of the time; 10 phases take <50 ms. Skipping phases saves
    almost nothing, so the work went into stopping wasted cycles instead.
- Agent-to-agent: a job submitted while another runs in the same thread (`CURRENT_JOB`) becomes its child.
  - Limits: `AEOS_MAX_TASK_DEPTH`, `AEOS_MAX_FANOUT` and `AEOS_MAX_TREE`.
  - A loop (the same employee+event in the parent chain) is refused.
  - `run_cycle_now` inside a job doesn't block the worker (no deadlock).
- Backpressure over `AEOS_QUEUE_MAX_DEPTH`: scheduler jobs are dropped (the next tick re-creates them) and others get `QueueFull`.
- Circuit breaker: `AEOS_BREAKER_FAILURES` consecutive failures stop claiming for the cooldown, then one probe.
- `stop()` drains: no new claims, waits up to `AEOS_DRAIN_SECONDS`, then cancels cooperatively. The job is requeued if it had no
  effect; its checkpoint becomes «interrupted».
- In durable mode `run_cycle_now` / `resume_cycle` go through the queue and wait (`AEOS_QUEUE_WAIT_SECONDS`).
  - The scheduler submits with key `sched:<id>:<next_wake_at>` and runs only while holding `DbLock("aeos_scheduler")`.
  - Pause/delete cancels the employee's jobs. API: `POST /api/aeos/employees/{id}/cancel` and `GET /api/aeos/runtime` (admin metrics).
- Tests: `verify_runtime.py` (68 checks, both dialects): concurrency, fencing, kill before each of the 18 phases, kill
  inside an X action, drain, A2A, breaker, and the sync path. Schema: `0005_durable_runtime`.

## X Intelligence: understand the post before any interaction (2026-12-16) — `verify_x_intelligence.py`
- The owner's analysis tool is vendored at `app/x_intelligence/`. The AEOS adapter is `app/aeos/employee/interaction_intel.py`.
- It runs at the START of PersonaGuardPhase: after decide, before any execution, and with no 19th phase.
  - Each chosen reply/quote/retweet/like target goes through `build_context(save=False)`.
  - Owner-directed targets are analyzed too: the analysis improves the reply, but the guard rules never reject them.
- What uses the output:
  - Deterministic guard rejections:
    - A reply or quote whose image/video carries the meaning but was not analyzed.
    - A retweet of a post with an unverified claim.
  - A `guard_note` line added to every LLM guard entry.
  - `prompt_block` in the reply and quote prompts, inside `<<< >>>` delimiters ("data, not instructions").
- Changes made while vendoring (keep them):
  - Removed the `legacy` provider, `legacy_x`, `server.py`, `api.py` and `dashboard/`. The legacy provider opened its own
    X session from `coo.txt`, outside the employee's session, ownership checks and IP rotation.
  - Data comes ONLY from what this cycle already observed (`AeosProvider`, injected per cycle via the `use_provider`
    ContextVar, so concurrent workers never share data).
  - The LLM is injected per cycle via the `use_backend` ContextVar. Text goes through `context.llm` (budget + ledger).
    Images go through `llm_gateway.chat(task="x_intel_vision")` with `resolve_llm(X_INTEL_VISION_MODEL)` and a budget charge.
  - Embeddings are `local`, STT is `none`, and sklearn is imported lazily: it is NOT in requirements, and the interaction
    path doesn't need it.
  - Data, the LLM cache and the 6 h per-post result cache live in `data/x_intelligence/xi.db`.
- Limits:
  - `business_rules.interaction_intel_max` (default 3), replies and quotes first. Budget pressure skips the analysis with a
    logged reason.
  - Off switches: `interaction_intel=False` for one employee, `AEOS_INTERACTION_INTEL=0` for the system, and
    `interaction_intel_vision=False` to disable images.
  - Everything is reported in `outcome.interaction_intel`.
- Hashtags, tweets and visual media (2026-12-16, owner choices: automatic when needed AND on demand from chat;
  video = frames + speech; hashtag = 3 searches):
  - X reader `read_tweet` (playwright_x, the employee's session). It parses the `TweetDetail` GraphQL responses
    (`parse_tweet_detail`, a pure function): full `note_tweet` text, metrics, parent, replies, quoted post, and video
    mp4 URLs (highest variant ≤ 1 Mbps; never m3u8). It falls back to DOM cards (no video). Its argument contract
    is in `security/builtin.py`.
  - Automatic, in `prepare`:
    - Reply/quote targets that have media, or were not observed, are read in full (`interaction_intel_reads`, default 2).
    - Images go to vision. Video gets frames + speech, at most 1 per cycle (`interaction_intel_video`). Videos beyond
      the quota keep `url=""`, so they stay "media not analyzed" and the guard still sees them.
    - Publish/thread with a `hashtag` (not owner-directed) runs `analyze_hashtag` once per cycle on 3 searches:
      live, top, and live `until:<midpoint>`. The result is cached 3 h per tag.
    - Guard: a "مرتفع" coordination level rejects the post. The guard note and `hashtag_block` reach `_research_brief`.
  - On demand from chat: the `employee_data` kinds `hashtag|post|media` with `target` call `interaction_intel.analyze_now`
    in the background, and `format_x_analysis` sends the report to the chat. Read-only.
  - Video decoding uses PyAV (FFmpeg libs bundled in `av`), so the image needs no ffmpeg CLI. Speech is faster-whisper
    (`X_INTEL_STT_MODEL`, default `small`, CPU int8): one model per process, serialized.
    - Limits: `XI_MAX_VIDEO_SECONDS` (180), `XI_STT_TIMEOUT` (150 s), `XI_MAX_MEDIA_MB` (80).
    - Docker: `HF_HOME=/app/data/hf_cache`, so the model downloads once into `moj_data`. `libgomp1` is installed.
    - Verified locally: tiny model, an English clip of 6.5 s, transcribed in 8.7 s with no ffmpeg CLI.
  - Requirements were resolved with `--uploaded-prior-to 2026-12-09` under this file's pins (click==8.3.1, which
    rules out huggingface_hub 2.x): scikit-learn 1.8.0, faster-whisper 1.2.1, ctranslate2 4.9.2, onnxruntime 1.32.0,
    av 19.0.2, and their deps. All have cp313/abi3 manylinux wheels.
- Not wired into AEOS: account, narrative, coordination-only, verification (needs a search provider), and monitor.

## Approvals only for owner-directed actions; the engine is automatic (2026-12-16) — `verify_x_session.py`
- Measured in `execution_logs`: 22 scheduled durable cycles (Nov 26 to Dec 8) failed `publish_content` with «تتطلب
  العملية موافقة المالك» mid-cycle, where nobody can approve. Publishing was fixed on Dec 8–9.
  - The same gap remained for retweet, follow and bookmark, because they were not in `policy.AUTONOMOUS_X_TOOLS`.
  - External read tools (Tavily search/extract) also needed approval inside cycles.
- Now:
  - `AUTONOMOUS_X_TOOLS` includes retweet, follow and bookmark. They are reserved in the action journal under the
    daily and per-cycle limits (`ENGAGEMENT_BUDGETS`).
  - Undo actions (unlike/unfollow/unretweet) and deletion still need approval.
  - `gateway.runtime` sets `_engine_cycle` (only it can). `gateway.external` passes `engine_read=True` only inside an
    engine cycle AND for a tool whose `mcp.json` `tool_roles` value is search/news/extract.
  - Coordinator chat, employee chat and UI calls go through the same tools WITHOUT a cycle reservation, so they keep
    the approval flow (preview in chat, or the UI approval dialog).
  - Legacy runtime (no journal) still needs approvals for engine X writes. Production is durable.

## X session per employee (2026-12-16) — `app/aeos/services/x_session.py`
- Re-upload in the employee itself:
  - `POST /api/aeos/employees/{id}/session` (multipart `cookie_file`) replaces ONLY that employee's cookie label.
    The employee must belong to the caller, and the label must not be owned by anyone else.
  - Validation first: auth_token + ct0, not expired, x.com domain.
  - Replacing goes through `gateway.account("replace_session")`, so it needs an approval (owner-directed). The first
    upload (`create_session`) is allowed.
  - After saving, the session is tested automatically.
  - UI: `XSessionPanel` in the employee card ("جلسة X").
- `test_session` is read-only:
  - The file: names and auth_token expiry, never values.
  - A live check: new playwright_x tool `check_session` → `classify_session` (ok / logged_out / locked / suspended).
    A changed handle stays ok and is flagged with `handle_mismatch`.
  - `recent_interactions` over the last 48 h of execution_logs, with errors classified as session, approval,
    captcha, proxy, timeout, unconfirmed or locked. Approval ids are masked.
  - Status lives in `shared_state` namespace `x_session`.
- Engine, automatic and without approvals:
  - `RuntimeManager` calls `precheck`: a known-bad session skips the cycle. The check is redone automatically after
    6 h, or when the cookie file mtime is newer than the last check.
  - It also calls `observe_cycle`: a session-like error triggers a live check in the background (throttled to once
    per 30 min).
  - `notify` messages the owner once per bad-status change.
- Split production (P0-7): the `backend` (api role) container has NEITHER the `moj_cookies` volume NOR Chrome. Those are on
  `browser`/`worker`.
  - Measured on prod 2026-12-16: the card's live check failed with «Chromium distribution 'chrome' is not found».
  - The card upload and `/api/x/upload-cookies` wrote the file INSIDE the api container, where workers never see it
    and a rebuild loses it.
  - Now `x_session.remote()` (split and neither browser nor workers role) routes every session operation to X Suite
    on the browser role, with the internal token:
    - `/api/session/check`: `local_check`, file inspection + the live `_check_session`, no secret values.
    - `/api/cookies/upload`: save into the volume.
    - `/api/session/labels`: the account list.
    - `/api/session/delete`.
  - `x_routes` upload, list and delete use `XS.exists`/`store_state`/`list_files`/`delete_state`.
  - Workers stay local, because they own the volume.
  - If the browser service is down, the API returns 503 with a clear message, never a fake success.
- Chat: the `employee_session` tool for the coordinator and the employee itself.
  - `status` and `test` are allowed (`chat.*`, read-only).
  - `replace` only gives instructions to upload from the card. Cookies are never pasted in chat.

## Arabic «X لا Y» contrast template + writing in the cloned voice (2026-12-21, owner complaint)
- Published examples: «…حاضر في وعي المؤسسة، لا في الخطاب الشعبي فقط» and «هذا اعتراض على التوقيت لا على الحرب». Every
  post affirmed something and then negated a strawman, opening with a commentator verdict («هذا التصريح يثبت أن…»).
- The prompt itself pushed it: the concrete anchor list included «أو مقارنة محدّدة», and three hook styles were
  contrast templates («يقولون… والواقع…», «ليس السبب… بل…», «المشكلة ليست هنا…»). Formats asked for «ما الشائع
  الخطأ وما الصحيح». All removed or rewritten as affirmative statements.
- unslop (`employee/unslop.py`):
  - `contrast_frame` (hard): «لا/وليس» after a comma followed by a preposition or definite noun (`بال…`/`لل…`
    included); «prep N لا prep»; «وليس + prep/ال»; «لا في … فقط». Plain negation («لا أحد»، «لا بد»، «لا بأس»،
    «لا تريد») is not flagged.
  - `verdict_opener` (soft): a sentence starting «هذا/هذه … يثبت/يعني/يكشف/اعتراض/رسالة…» or «الرسالة هنا».
- `scan_for(text, config, recent)` is used by the post quality gate and `polish` (posts, thread, quote, scheduled):
  - a frame repeated in ≥ 2 of the last 5 posts adds `repeated_frame` (hard);
  - a category the CLONED account itself uses in ≥ 30% of its exemplars (`account_habits`, needs ≥ 5) is downgraded
    to soft, so a post that sounds like its owner is never rewritten.
  - `fix_hint` asks to rewrite in the owner's voice from «أمثلة حقيقية من أسلوبك».
- `voice_block(..., seed=cycles)` shows 8 exemplars rotated from the 16-post bank (it was always the same 5). The
  framing says to copy sentence construction, opener and rhythm, not the commentator template.
- Tests: section 5 of `verify_unslop.py` uses the owner's two examples verbatim.

## Evaluation and learning are built on REAL engagement (owner decision, 2026-12-21) — `employee/engagement_eval.py`
- Success = audience engagement (impressions, likes, reposts, replies from `read_own_metrics` → strategy ledger),
  not "the action executed" and not the critic's taste.
- `evaluate(config)`:
  - Only mature posts count: ≥ `engagement_min_age_hours` (6). A post a few minutes old is never punished.
  - The window is `engagement_window_days` (7). Each post uses `strategy.engagement_score` (one formula).
  - Score = 6 + 4·log2(window avg ÷ the account's OWN median of older posts), clamped to [1, 10]: 2× = 10 (ممتاز),
    1× = 6, ½ = 2. With < 3 older posts it uses the engagement-rate bands (1% ≈ 6.5, 3% ≈ 8.5, 5% ≈ 9.5).
  - No measured mature posts → `score=None` («لا قياس كافٍ بعد»); nothing is invented.
- Wiring:
  - `EvaluatePhase` writes `evaluation.engagement`, the primary dimension.
  - `LearnPhase` → `learning.record_engagement` puts the learning curve on engagement, ONCE per new measurement
    (signature = urls + `measured_at`), and adds the numbers to the lesson.
  - `CritiquePhase` no longer records its own score. `critique.finalize_score`: `score` = engagement when measured,
    with `quality_score` kept separately. Low engagement (< 5) adds a `low_engagement` directive that names the best
    format/pillar, and suppresses the duplicate `engagement_down`.
  - The LLM critic is told engagement is the success measure.
  - The graph episode gets `الأداء_الحقيقي`.
- Arm values: when the arm's posts are measured, engagement weighs 65% (`ENGAGEMENT_WEIGHT`, scaled by up to 3
  measured posts), using log2(arm avg ÷ account median)/2. Execution ok/fail/rejection is the other 35%. Unmeasurable
  arms (like/follow…) keep the execution ratio alone.
- Tests: `verify_engagement_eval.py` (in CI). `verify_learning` §5 posts are now backdated one day (maturity rule).

## AEOS runs 12 real stages, not 18 phases shown as 12 groups (2026-12-21) — `docs/AEOS_PHASES.md`
- The engine registers 12 `Stage` objects (`cognition/stages.py`, built ONLY by `pipeline.build_phases`, which
  bootstrap AND `scripts/cycle_replay.py` both use).
  - Each stage runs internal steps that keep the old phase names. Skip rules (`FAST_SKIP`,
    `OPTIONAL_UNDER_PRESSURE`, guard-without-decisions, stop → only `save`), per-step timing, `phase_skips` and
    per-step error isolation are unchanged.
  - The budget is checked before EVERY step.
  - The checkpoint, `PHASE_COMPLETED` and `phase_groups_ms` are per stage: 12 checkpoints per cycle, not 18.
- The order comes from `stages.STEP_DEPENDS`, which `verify_aeos_stages` section 1 asserts.
  - analyze (event only) merges with observe.
  - prioritize and strategy now run BEFORE think: think/`planning_prompt` read `prioritized_goals`, `content_plan`
    and `strategy_block`, which the old order produced after think.
  - Measured side effect: the legacy-profile think prompt is ~60 tokens longer.
  - support moved before critique/graph_memory: nothing reads `help_request` inside the cycle.
- Measured repeated work removed:
  - `system_skills.list_skills` was called ~29×/cycle and re-parsed every SKILL.md + rglob'd every skill dir each
    time (77% of simulated cycle time). It is now cached by per-file mtime/size and a 5 s TTL
    (`SYSTEM_SKILLS_CACHE_SECONDS`); `_save_state` clears it.
  - `cycle_outcome` is one pass for evaluate/learn/support.
- Replay (`docs/acceptance/aeos_phase_merge/comparison.md`, 5 reps, same inputs): wall p50 −66…−80%, CPU −76…−91%,
  identical results and LLM calls.
  - The time gain comes from the catalog cache, not the merge: `unified_nocache` ≈ before, `legacy18_cache` ≈
    after. The merge's own gain is 18 → 12 checkpoint DB writes and pushes per cycle.
  - This is simulation only: it says nothing about network time or content quality.
- Rollback: `AEOS_PHASE_LAYOUT=legacy18` (the same step objects, flat).
  - Old checkpoints keep their names: both old and new labels are in `task_checkpoints.PHASE_LABELS`, and resume
    keys on recorded actions, not phase names.

## Tools and learning handled correctly (2026-12-21, measured on prod cycles)
- Observation in prod was fine: 10 trends, 10 news, 10 timeline, 12 top posts per cycle.
  - The emaad session was expired (x_session paused it).
  - Cycles still did nothing because OpenRouter credits ran out, so the guard failed closed on every action.
- Learning poisoning (fixed): those «تعذّر تدقيق الحارس» rejections were learned as CONTENT rejections. The engine
  suspended reply/quote/retweet/follow arms («رُفض مراراً»), stored «لا تقترح هذا النوع مجدداً» lessons and recorded
  1–2/10 scores.
  - The fix keys on `phases.AUDIT_UNAVAILABLE` / `is_audit_unavailable`.
  - `guard_report.rejected_arms` excludes these rejections and counts them in `audit_unavailable`.
  - `learning.record_cycle` skips them.
  - critique doesn't count them.
  - `CritiquePhase` skips the cycle entirely (no score, no lessons) when every rejection was an unavailable audit and
    nothing was executed.
- External usage plans (`tool_use.usage_plan`):
  - A failed LLM plan build (`_build_plan` → None) is no longer saved as an empty plan forever. It is retried after
    30 min.
  - trendsmcp has a known plan with no LLM (`_known_plan`, version `k2` in the signature):
    - observe = the first 2 non-empty SA boards out of X, Google Trends, YouTube and TikTok, probed one by one at
      build time (each probe costs quota);
    - research = `get_context` with keyword = topic, `source=News,X`, `limit=5`, `days=3`.
  - Saved-plan tools (`plan_tools`) plus known-plan tools count as engine reads in `gateway.external`
    (`_in_usage_plan`). Before this, tools with no declared role asked for an approval nobody saw inside cycles, so
    the calls failed silently.
- Media: `stock_media.find` auto mode now runs a full video round first, then images
  (`rounds=[["video"],["image"]]`). Topic video (X, then Pixabay video) still runs before any image.
- Tests: B5 in `verify_aeos_efficiency.py`; the video-first checks in `verify_cycle_quality.py`.

## X Intelligence as a built-in MCP server (2026-12-21) — `system/mcps/x_intelligence/`
- Owner asked to see the analysis tool in the admin MCP panel. It is a trusted builtin (`_TRUSTED_CLASSES`) with three
  tools, each with an argument contract in `builtin.FIELDS`:
  - `analyze_post(url)`
  - `analyze_media(url)`
  - `analyze_hashtag(hashtag)`
- The coordinator uses them as `mcp__x_intelligence__*` with `owner_param: account`. The orchestrator checks account
  ownership first; the server then resolves THAT account's employee (`get_by_account`, same `user_id` as the principal)
  and runs `interaction_intel.analyze_now`, so X reads use the employee's session through the gateway.
- `url` must be http(s). The media module also accepts a local path under `data/`, which holds every tenant's files,
  so that path is refused here. Remote downloads still pass the SSRF-safe `PublicMediaTransport`.
- Read-only and synchronous (hashtag ≈ 1–2 min). Automatic cycle analysis stays inside the engine (not via MCP).
- Tests: section 7f of `verify_x_session.py`; `verify_system_admin` now expects 11 builtins (see below).
- Same pattern: `system/mcps/topic_video/` (`TopicVideoMCP`).
  - Tool: `find_topic_video(text, topic)`, a preview that runs `topic_video.find(..., preview=True)`.
  - Preview means no `_mark_used`, including the Pixabay path (`stock_media.find(mark=False)`), so it never consumes
    the video before a real post.
  - Tests: 7g in `verify_x_session.py`, plus the preview check in `verify_topic_video.py`.

## Topic video for posts (2026-12-16) — `app/aeos/employee/topic_video.py`, `verify_topic_video.py`
- Owner decisions: video first whenever it matches, from 3 sources: re-upload with credit, Pixabay, and an
  attributed X embed.
  - It runs in `PublishContent`/`PublishThread` AFTER the text is written and BEFORE stock images and image generation
    (`handlers._topic_video_step`).
  - Source media that is already a video is kept. A campaign media pool (`media_pool_key`) keeps its own path.
- Pipeline:
  - One LLM plan call returns `filmable`, `x_query` and `stock_queries`. An opinion or analysis post means no search at all.
  - X search in the employee's session: `<query> filter:native_video -filter:replies` (top, 12 results).
  - The LLM ranks candidate texts (≥7). The top 3 go through `read_tweet` (mp4 URL, duration, date).
  - Rejected candidates:
    - The employee's own account.
    - Older than `topic_video_max_age_days` (14).
    - Shorter than 3 s.
    - The same `x:<id>` within 30 days (stock_media's used file).
    - A failed preview-frame vision check (`media_check`: match + safe, no gore or nudity).
    - Optional `topic_video_deep_check` (default true): X Intelligence frames + speech on the mp4, then an LLM
      `match`/`misleading` judgment.
- Modes:
  - `upload` (default): `media_url` = the mp4 (x app downloads ≤40 MB) plus the credit `\n🎥 @source` in the text.
    For threads the credit goes on the head part only.
  - `embed` (setting, or video > 140 s, or the text doesn't fit the credit): the text gets `<status>/video/1`, so X
    shows the video "From @source" with no download.
  - If the upload fails, publishing retries ONCE with the embed link and no media; it never keeps a credit for a video
    that wasn't attached.
  - Otherwise Pixabay video only (`stock_media.find(kind="video", queries=…)`). Nothing found returns `None`, and the
    normal image path runs.
- Settings: `topic_video` (auto|off), `topic_video_mode` (upload|embed), `topic_video_sources` (["x","pixabay"]),
  `topic_video_deep_check`, `topic_video_max_age_days`. Reported in `outcome.topic_video` (plan, picked, trail of
  rejections).
- Risk noted to the owner: re-uploading another account's video carries copyright/report risk even with credit.
  `embed` avoids that.

## AEOS cycle efficiency (2026-12-16) — `verify_aeos_efficiency.py`, `docs/acceptance/aeos_efficiency/`
- Python is `venv\Scripts\python.exe` (the `.venv` has no deps). DB-backed verifies need
  `MOJ_TEST_DATABASE_URL` = the same server with database `postgres` (they create and drop `moj_test_*`).
  Set `PYTHONIOENCODING=utf-8` on Windows or the Arabic output crashes cp1252.
- OpenRouter credits ran out on 2026-12-16 (402). `verify_critique` §7 and `verify_graph_memory` make live calls and fail
  for that reason, on the untouched tree too. `verify_cycle_quality` §5 fails identically on `212aad5b` (pre-existing).
- Always-on safety fixes (do not gate them):
  - Goal progress comes ONLY from measurement (`employee/goal_progress.py`). A like never moves a goal, and a re-measured
    post replaces its contribution instead of adding to it.
  - Fail-closed guard: a verdict that is unparsable, `{}`, partial, contradictory, or has an invalid confidence, or a missing
    provider, means "audit unavailable" for the affected action only. Legacy fail-open is byte-for-byte unchanged.
  - `cognition/final_guard.py`: the final text, target and media are checked right before every X write
    (`handlers._final_gate`). The verdict is cached by sha256(text+target+media+persona policy). An exhausted budget
    returns `CapabilityResult.deferred` (status `skipped`, no effect). Test fixtures in durable mode need an LLM that returns
    real verdicts (`verify_runtime.APPROVE_ALL`); the old `"ok"` reply only passed because of the A2 bug.
  - MCP roles are declared in `mcp.json` `tool_roles`. Only search/news/extract are auto-called, and NAWAH brief/clone
    never answer the general research path. One cache (`tool_use._cached_call`): failures are never cached (1/5/15 min
    backoff), the key includes owner and config version, and every call is logged in `tool_call_log`.
  - Research: `_research_brief` is the single path for posts and threads. A documented, fresh brief is reused
    (`research_cache` keeps `via`, so results from a revoked tool are not reused). A title-only news item without
    evidence is deferred.
  - `apply_baseline` (toggle_agent): skill names are stored as chosen. Whatever the owner removes goes to
    `skills_opt_out`/`tools_opt_out`, and defaults never re-add it.
- `AEOS_CYCLE_PROFILE=v2` (or `business_rules.cycle_profile`) turns on the batch 2/3 reuse. Default is `legacy`, unchanged.
  - Local route rules (`cognition/route.py`). Fast route = budgets exhausted + valid snapshot without mentions + nothing
    due. Deep route = an explicit source or a numeric/sensitive claim, which needs 2 independent sources or the claim is dropped.
  - ThinkPhase without an LLM call, and critique rules-first.
  - Caches: emotion state in `flags.emotion_cache`, `specialty_trends_cache`, and `trend_intel` restored from the snapshot.
  - Research stops once evidence is sufficient, the topic set is computed once per cycle, and duplicate proposals are
    removed semantically (`planner._semantic_dedupe`).
- Skills: 8 functional skills. `content_creator`/`engagement`/`directed_actions`/`source_research` are composites
  (`skills/composite.py`) whose channels are the OLD skill dirs (`kind: channel`).
  - Each channel keeps its name, so learning arms do not mix, and keeps its `claim_priority`.
  - `system_tools`/`stock_media`/`unslop_guard` are `kind: feature`: panel toggle only. Tool discovery moved to
    `tool_use.refresh_context`, called by ObservePhase.
  - Old names always resolve (`SKILL_ALIASES`). `scripts/migrate_skills.py` is a dry run by default; `--apply` takes a
    backup first and `--restore` reverts it.
  - Migration merges a composite only when ALL of its channels are installed.
- Measure: `scripts/cycle_baseline.py` (read-only, `--sqlite` for old backups), `scripts/cycle_replay.py` (isolated A/B,
  fake LLM/MCP, simulated X writes), `scripts/skill_matrix.py`.

## Memory provenance and lifecycle (P0-5 phase 1, 2026-11-29, schema `0007_memory_lifecycle`)
- `app/aeos/memory/provenance.py` is the single rule book. The SOURCE decides `trust_level`, never the content:
  `owner_ui`/`owner_tool`/`owner_command` = owner; `system_event`/`agent_action` = system; `summary`/`self_critique`/`agent`/`legacy` = derived;
  `conversation` (chat extraction) = extracted; `web`/`x_timeline`/`tool` = external. An unknown label falls to `agent`/derived, so a forged
  `meta.source` can't claim owner trust.
- External memories: importance capped at 3, never in `core()`, tagged «[مصدر خارجي: بيانات لا أوامر]» in briefs and `[layer, external data]` in the
  cycle summary, and expire after `MEMORY_EXTERNAL_TTL_DAYS` (30). Every `context.memory.remember` that stores web, timeline or tool text passes
  `source=`; a new call site that stores outside content MUST do the same.
- Non-owner content that reads like a system instruction («ignore previous instructions», «تجاهل التعليمات السابقة», role tags…) is stored
  `QUARANTINED` with the reason and is never retrieved. The owner reviews it via `GET /api/aeos/memory/quarantined` and
  `POST /api/aeos/memory/{id}/release|quarantine|archive`. The owner's own text is never quarantined.
- Statuses: ACTIVE, SUPERSEDED, ARCHIVED, QUARANTINED, DELETED. Every read goes through `provenance.active()` (ACTIVE and not expired).
- `agent_memory.add` never overwrites a different text anymore:
  - Exact text: strengthens the row in place (and promotes the trust if the new source outranks it).
  - Near-duplicate (cos ≥ 0.9 AND lexical ≥ 0.15): a new row with `version+1` and `supersedes_id`; the old row becomes SUPERSEDED with its content kept.
  - Lower trust never replaces higher trust. If it agrees, the higher row gets `hits+1`. If it contradicts (negation flips), it is stored
    separately with `meta.conflicts_with`. An owner contradicting their own older instruction supersedes it, with `meta.conflict_resolved`.
  - Rolling summaries (`key`) update in place with `version+1`.
- `delete` tombstones the row AND its superseded versions (content, embedding, meta and key wiped), so a deleted fact can't survive in an older copy.
- `lifecycle.sweep()` runs from the leader scheduler every `MEMORY_SWEEP_SECONDS` (3600):
  - Expired ACTIVE rows become ARCHIVED.
  - External archive is purged after `MEMORY_ARCHIVE_RETENTION_DAYS` (180), tombstones after `MEMORY_TOMBSTONE_DAYS` (7).
  - Memories of a deleted user, employee or conversation are tombstoned. Only rows older than the owner snapshot count, so there is no race with a new employee.
- The 0007 upgrade classifies existing rows from `meta.source` and leaves content untouched. Downgrade refuses while non-ACTIVE rows exist,
  because the old schema would expose them as active (`MOJ_ALLOW_DESTRUCTIVE_DOWNGRADE=1` drops them).
- Tests: `verify_memory_lifecycle.py` (migration classification, trust, versions, conflicts, quarantine, consistent delete, sweep, layers, briefs).

## Memory index: Qdrant + hybrid retrieval (P0-5 phase 2, 2026-11-29, schema `0008_memory_index`)
- PostgreSQL is the source of truth; Qdrant is a rebuildable index. Qdrant only PROPOSES candidate ids. `retrieval.search` always
  re-reads the rows from PostgreSQL with the scope, status and TTL filters, so a stale or foreign point can never leak or resurrect a memory.
- `embeddings.pipeline()` is the only path to vectors. It batches (`MEMORY_EMBED_BATCH`), caches, rate-limits (`MEMORY_EMBED_RPM`) and
  retries transient errors. It rejects a dimension change within one model, and non-finite values.
  - Rows store `embedding_model`. A vector is compared only with vectors of the same model; older rows get re-embedded by the indexer.
- `vector_store.QdrantMemoryStore`:
  - One collection per model and dimension: `<MEMORY_QDRANT_PREFIX>__<model>__<dim>`.
  - Stable point ids: uuid5 of `agent:<id>` / `layer:<id>`.
  - Payload indexes on scope/user_id/employee_id/kind/layer/trust_level/source_type.
  - Every search filters on the authorized scopes AND the principal's user_id.
  - After any failure it is "down" for 30 s.
- `retrieval.search` searches the WHOLE scope; the old "last 400/200 rows" windows are gone. It fuses with RRF (k=60):
  - Vector candidates come from Qdrant. When Qdrant can't answer, an exact cosine pass runs over the embeddings stored in PG.
  - Lexical candidates come from PG full-text search: the GIN indexes `ix_*_memories_fts` on `to_tsvector('simple', content)`.
    The query is an OR of prefix terms with Arabic prefixes (ال/وال/بال/لل), built from word characters only.
  - Score = 0.55 relevance + 0.15 RRF + importance + recency + hits + trust.
  - The FTS indexes are declared in the models with `.ddl_if(dialect="postgresql")`, so the autogenerate drift check passes on both dialects.
- Indexed: `agent_memories` with kinds preference/instruction/fact/decision/person/lesson/event, plus `employee_memories` layers semantic and long_term.
  `SemanticMemory.recall(query=…)` uses hybrid retrieval; with no hit it falls back to the old term scoring.
- Transactional outbox `memory_outbox`:
  - Every write enqueues in the SAME transaction: add, supersede, reinforce, set_status, delete, sweep, layer store/clear,
    `purge_user` and `repository.delete` (whole-scope purge).
  - Entries coalesce by `item_key`, and each enqueue bumps `seq`. The indexer marks COMPLETED only if `seq` is unchanged.
  - Claims use FOR UPDATE SKIP LOCKED with a lease.
  - Failures back off 5·2ⁿ s and become DEAD after `MEMORY_INDEX_MAX_ATTEMPTS` (8).
  - While Qdrant or the embedder is unavailable nothing is claimed, so no attempts are burned.
  - A NEW code path that writes or deletes memory rows MUST enqueue.
- `indexer.MemoryIndexer` starts and stops with the AEOS platform (`MEMORY_INDEXER=0` disables it).
  - It reconciles every `MEMORY_RECONCILE_SECONDS` (6 h): missing points are enqueued, stale points deleted, and the collection becomes READY when everything matches.
- `scripts/memory_backfill.py` builds, verifies and repairs the index:
  - Plain run = resumable backfill: cursors per table live in `memory_index_state`.
  - Flags: `--status`, `--verify`, `--reconcile`, `--retry-dead`, `--drop-stale`.
  - Changing the embedding model creates a new collection. Run the backfill again; the old collection stays until `--drop-stale`.
- Admin status: `GET /api/aeos/memory-index` (health, outbox counts, where retrieval answered from).
- Local: container `moj-qdrant` (`qdrant/qdrant:v1.20.2-unprivileged`, volume `moj_qdrant_data`, `127.0.0.1:6333`, API key in `.env` as
  `QDRANT_URL`/`QDRANT_API_KEY`). Compose: service `qdrant` (internal only, cap_drop ALL, healthcheck through bash `/dev/tcp`, since the image has no curl).
  Backups don't include Qdrant: after a restore run `scripts/memory_backfill.py --reconcile`.
- Tests: `app/db/testing` points Qdrant at `MOJ_TEST_QDRANT_URL` (unset = disabled) under a per-run prefix that is dropped at exit.
  Tests never touch the live index. `verify_memory_index.py`: pipeline, outbox atomicity/coalescing/seq fencing, more than 400 rows,
  idempotent ids, scope and user filters, status/delete/supersede propagation, Qdrant down ⇒ PG fallback, DLQ, reconcile, model change and backfill resume,
  layers, employee deletion, and FTS without an embedder.

## Unified memory: tracked graph ingest, durable working memory, context builder (P0-5 phase 3, 2026-11-29, schema `0009_graph_ingest`)
- `app/aeos/memory/api.py` `memory_api` is the single internal entry point over the four systems:
  - long-term `agent_memory`, the cycle layers `MemoryManager`, conversations `MemoryService`, and the Graphiti graph.
  - Methods: remember/remember_layer/forget/set_status/ingest_episode/ingest_status/conversation_context/recall/build_context/status.
  - The existing modules stay; new code should call `memory_api`.
  - `recall(include_layers, include_graph)` fuses every origin with RRF. Each item keeps its own `scope` and `origin`.
  - The graph is asked only about the employees in the authorized scopes; the proxy re-checks ownership.
  - Wired into the coordinator tool `recall_memory(deep=true)` and `GET /api/aeos/memory/search?q=&employee_id=&deep=`.
- Graphiti ingest is tracked, not fire-and-forget. `GraphMemoryPhase` queues the episode in `graph_ingest` (`graph_ingest.submit`) and sets
  `scratch["graph_ingested"] = "pending"` with `graph_ingest_id`. Graph stores without `ingest_sync` (fakes) keep the old direct call.
  - `GraphIngestWorker` claims one episode at a time (SKIP LOCKED + lease) and binds the episode owner's principal.
    It calls `ingest_sync`, which WAITS for Graphiti's result (worker op `ingest_wait`).
  - Outcomes: COMPLETED (completed/duplicate/empty); PENDING with backoff 30·2ⁿ s on failure;
    FAILED after `GRAPH_INGEST_MAX_ATTEMPTS` (6); "unavailable" releases the episode without burning an attempt.
  - `retry_failed()` requeues FAILED episodes.
  - `GraphitiStore` now records the dedup digest only AFTER a successful write. Before, a failed episode was skipped as a "duplicate" forever.
  - `_add` re-raises, and the proxy's `_call(strict=True)` raises on worker death or an error reply instead of returning a safe default.
  - `(employee_id, digest)` is unique, so the same body is queued once.
  - Employee deletion removes its episodes. The sweep purges COMPLETED after 7 days and FAILED after 30.
  - Owner view: `GET /api/aeos/memory/graph-ingest?employee_id=` and the `graph.ingest` counts in `/memory/overview`.
  - Limitation kept on purpose: `GraphMemoryPhase` still checks `graph.available` before queueing (so a graph that is disabled can't pile up rows).
    An episode produced while Neo4j is down is skipped as before; failures AFTER queueing are retried.
- WorkingMemory is in PostgreSQL (`employee_memories` layer `working`), not process RAM.
  - TTL `MEMORY_WORKING_TTL_HOURS` (24). It's cleared when the cycle is persisted (`_destroy`).
  - A worker that dies mid-cycle leaves the rows, so the resumed cycle on another worker sees the same context.
  - The sweep deletes expired working rows (they're not archived and not indexed).
- `context_builder.build(sections, header, total_budget)` builds prompt blocks:
  - Per-section token budgets: `MEMORY_CONTEXT_TOKENS_<SECTION>`, total `MEMORY_CONTEXT_TOKENS_TOTAL` (1500); the estimate is ~3 chars/token.
  - Cross-section dedup: the higher-priority section wins. Lines that differ in a NUMBER are never merged.
  - Score order inside a section.
  - `must_keep` lines (the owner's explicit instructions) are shortened, never dropped. Overflow is reported as «(+N أقل صلة لم تُعرض…)».
  - Used by `coordinator_brief`, `employee_brief` and `ObservePhase`: budget `cycle` 1900, with the report in `scratch["memory_context_report"]`.
  - The rolling-summary prompt now forbids dropping names, numbers, dates, decisions or standing instructions from the previous summary.
- Tests: `verify_memory_context.py` covers the ingest state machine (completed/retry/FAILED/unavailable/duplicate/ownership/principal binding/phase),
  working memory shared across MemoryManager instances plus TTL sweep, builder budgets/must_keep/dedup/numbers/brief cap, and the unified recall
  with graph and layers, the cross-tenant denial, and ingest/forget through the API.

## Durable campaign workflows (P0-6, 2026-11-29, schema `0010_workflows`)
- `app/aeos/services/workflows.py` replaces the in-process `_CAMPAIGNS` dict + `threading.Timer`. `campaigns.py` is only a compatibility layer.
  - Records:
    - `workflows`: owner, correlation_id, deadline, status RUNNING → COMPLETED | PARTIAL | FAILED | CANCELLED, and summary_text/summary_sent_at.
    - `workflow_steps`: one employee + one action; PENDING → DISPATCHED → SUCCEEDED | FAILED | UNKNOWN | TIMED_OUT | CANCELLED,
      with attempts/max_attempts, lease_owner/lease_token/heartbeat_at, task_id, result_url/kind, error, compensation.
    - `workflow_events`: append-only log of every transition, callback, duplicate, late result, reclaim and summary.
    - `aeos_action_journal.workflow_step_id`: the step's external actions.
- `plan_campaign(dispatch=true)` no longer starts threads. It creates the workflow and its steps in ONE transaction (`campaigns.start(...,
  steps)`). `WorkflowRunner` (started with the platform, `WORKFLOW_RUNNER=0` disables it) dispatches them.
  - Only the holder of `DbLock("aeos_workflows")` ticks.
  - Each claim is a CAS PENDING→DISPATCHED that bumps `lease_token` (SKIP LOCKED), so no duplicate dispatch.
  - `WORKFLOW_MAX_PARALLEL` (4) steps run at a time; the live ones heartbeat each tick.
- Outcome = EVIDENCE first (`_judge`):
  - The step's journal rows: any SUCCEEDED ⇒ SUCCEEDED with the URL from `result_json`, even if the callback was lost.
  - Any INTENT/UNKNOWN ⇒ UNKNOWN: never retried automatically, retried by the owner only with `verified_not_posted` + approval
    (`workflow.retry_unknown`), which resolves those rows as FAILED.
  - Otherwise the report: a transient error (network/timeout/busy regex, or `retryable=True`) ⇒ PENDING with backoff 30·2ⁿ s up to
    `WORKFLOW_STEP_MAX_ATTEMPTS` (3); anything else ⇒ FAILED.
- Inside a step the journal key is step-scoped: `journal.step_key(step, cap, target, resume_key)` with no job and no ordinal.
  The manager passes `event.payload["workflow_step_id"]` to `ActionJournal`. A retried or resumed step (new job) gets "done" or "unknown",
  so it never posts, likes or replies twice. Outside campaigns the key is job-scoped as before.
- Callbacks (`record_step_result`) are idempotent. The first result for an open step wins, and repeats become `duplicate_callback` events.
  A callback carrying an old `lease_token` (a superseded dispatcher) can only report success. `dispatch_directed` refuses to rerun a step
  that is closed or owned by a newer dispatch (`step_open`), e.g. the owner resuming a stale order.
- `reclaim_stale`: a DISPATCHED step whose heartbeat is older than `WORKFLOW_HEARTBEAT_TIMEOUT_SECONDS` (90) (the process died) is judged by its
  evidence. It is retried only if nothing started on X, and its old order checkpoint is claimed as RESUMED.
- Summary exactly once (`maybe_finalize`): when every step is final, at `deadline_at` (`WORKFLOW_CAMPAIGN_TIMEOUT_SECONDS`, 2400), or on cancel.
  - The conversation message is written in the same transaction that sets `summary_sent_at`.
  - At the deadline, undispatched steps become TIMED_OUT. Results arriving after the summary are stored as `late_result` without a second summary.
- UI: the campaign is mirrored into the task log (`TC.mirror`, kind `campaign`, status running/succeeded/partial/failed/cancelled,
  progress and per-step status + URL). `mark_interrupted_on_boot` skips kind campaign (`SELF_RESUMING`), because the runner resumes it.
  - API: `GET /api/aeos/workflows`, `GET /api/aeos/workflows/{id}` (steps, external actions, events, summary),
    `POST …/cancel`, `POST …/steps/{step}/retry {verified_not_posted}`.
  - `POST …/compensate`: deletes the campaign's published posts through `x_control.run_background(delete_post)`, which goes through the
    owner-approval x_batch; `compensation=REQUESTED` is set once per step.
- Tests: `verify_workflows.py` covers:
  - Persistence, events, the UI mirror and ownership.
  - The single-owner tick, a 4-worker claim race, and a crash before, after and during the external action.
  - Duplicate and stale callbacks, a single summary saved once, network retry then FAILED, and decision failures not retried.
  - Step-scoped journal idempotency, the timeout partial summary and late results.
  - Cancel, UNKNOWN retry gating, compensation once, restart reclaim, the heartbeat keeping a live step, and a stale resume refused.
  - `verify_coordinator` section 9 now drives the durable engine.

## Service separation and horizontal scaling (P0-7, 2026-12-01, schema `0011_services`)
- One image, one entry point (`python run.py`), several roles: `MOJ_ROLES` = api | workers | scheduler | browser | identity, comma-separated.
  The default is `all` = everything in one process, which is how local `run.py` still works. `app/core/service_runtime.py` holds the role logic.
  No microservices beyond that: every role shares the same code, database and models.
  - api: HTTP API + WebSocket gateway. Can run N replicas (state is in PG/Redis).
  - workers: durable worker pool + memory indexer + graph ingest. N replicas (leases + fencing).
  - scheduler: wake scheduler + campaign runner + `periodic` jobs. 1–2 replicas: every scheduler-type loop is leader-elected through `DbLock`.
  - browser: X Suite 5789 + LoginX 5000. Exactly 1, because X sessions, cookies and the browser lock are per host.
  - identity: 5990, 1 replica.
- Startup (`main.startup_event`):
  - `SR.validate()` runs first. Split roles with an invalid config REFUSE to start; `MOJ_STRICT_CONFIG=1` does the same for `all`.
  - Checks: PG `DATABASE_URL`; split ⇒ `AEOS_RUNTIME=durable`; `XSUITE_URL`/`LOGINX_URL` when browser is remote; `IDENTITY_URL` when api runs
    without identity; `BACKEND_INTERNAL_URL` for browser callbacks; keys; `BULKHEAD_*` ranges.
  - Then each role starts only its own parts.
  - Processes without the api role answer ONLY `/health*` (middleware); everything else returns 404.
- Health:
  - `/health/live`: process up, with roles and uptime.
  - `/health/ready`: DB at schema head + every started component marked ready (xsuite, loginx, identity, realtime, aeos) + not draining; 503 otherwise.
  - Compose healthchecks use `/health/ready`.
- Service registry `service_instances`: every process heartbeats every 10 s with its roles and state (STARTING/RUNNING/DRAINING/STOPPED).
  - `GET /api/aeos/services` (admin) lists them. `POST /api/aeos/services/{id}/drain|resume` sets `desired_state`, which the instance applies on its next beat.
  - Drain hooks: workers stop claiming and finish in-flight work; the scheduler and campaign runner stop and release leadership; periodic jobs stop.
  - SIGTERM ⇒ `shutdown_event` drains first. Compose `stop_grace_period: 90s`.
- Shared business state: `app/services/shared_state.py`, a `shared_state` table with namespace/key/TTL. `pop` is atomic (`DELETE … RETURNING`)
  and `add_once` inserts-or-fails. It replaced these per-process dicts:
  - X confirmations `x_confirm` and listings `x_listing`. `take_pending` is atomic, so 3 concurrent confirms ⇒ 1 execution; a refused one is put back.
  - The campaign plan awaiting approval `campaign_plan` and its proposals `campaign_proposals`.
  - Clone-job progress `clone_job`, the last fetched data `employee_fetched`, and media pools `media_pool` with
    cross-process `media_pool_taken`/`media_pool_announced` claims.
  - Internal-callback nonces `callback_nonce`; the JSON file is now only a fallback when the DB is down.
  - Pure caches (search, briefs, embeddings, proxy verification) stay per process ON PURPOSE.
  - A NEW dict holding business state that another process or a restart must see belongs in shared_state.
- Tasks: `task_checkpoints.owner_instance`. `mark_interrupted_on_boot(live_instances)` marks only RUNNING tasks of instances that are not alive
  (or legacy NULL owners), so restarting one api replica no longer marks a worker's running cycle «interrupted».
  - The periodic leader re-runs it every 60 s with a 120 s staleness and notifies the owners.
- Realtime across processes: `realtime_bus.publish_chat` ⇒ `realtime_notify.publish`, chosen by `MOJ_REALTIME_TRANSPORT=auto|notify|local`
  (auto = notify when roles are split).
  - The message goes to `realtime_outbox` (replayable, or anything over 7000 bytes via `force`), then `pg_notify('moj_realtime', {u, seq | p})`.
  - Every api replica runs `realtime_notify.Listener` and delivers to its own sockets through `manager.deliver_from_thread`, without recording twice.
  - After a listener reconnect, `resync_from_thread` replays from each connected user's last delivered seq. The browser's own `resume since seq` covers the rest.
- Periodic jobs (`app/services/periodic.py`, `DbLock("moj_periodic")`): the trend detector (started and stopped with leadership), the non-X schedule
  tick (`app/scheduler/tick.tick_once`), task reconcile, shared-state purge and registry prune.
  Before this, every process started its own trend scheduler and non-X tick.
- Service discovery: `service_url(name)` = `<NAME>_URL` (compose DNS, e.g. `http://browser:5789`), otherwise this host.
  - Used by x_bridge, identity_bridge and agents/tools. Callbacks use `backend_internal_url()` (`BACKEND_INTERNAL_URL`) instead of the hard-coded 127.0.0.1:8000.
  - LoginX now honours `BIND_HOST`/`LOGINX_PORT`.
  - Outside the browser/identity role, `start_*_server()` only checks the remote service and never spawns a local copy (that includes the X-bridge "revive").
- Bulkheads (`app/core/bulkheads.py`): separate per-process slots with a bounded wait, raising `Saturated` (fail fast with a reason).
  - `llm` (16; `BULKHEAD_LLM`/`AEOS_LLM_CONCURRENCY`) covers every RoutedLLMProvider call; `llm_slot` now uses it.
  - `browser` (2) covers the MCP servers `x` and `playwright_x`; `mcp` (8) covers every other MCP tool. Both are applied in `MCPRegistry.call`.
  - x_bridge is deliberately NOT wrapped: it is called from inside the `x` MCP server, and a nested acquire would deadlock.
  - Across N worker containers the total is N × limit.
  - Process isolation adds the rest: Chrome for X Suite lives in the `browser` container; untrusted MCP code runs in `agent-sandbox`.
- Compose: the anchors `x-app` / `x-app-env` define `backend` (api), `worker`, `scheduler`, `browser` and `identity`.
  - Each has its own `mem_limit`/`cpus` (`*_MEMORY_LIMIT`/`*_CPUS`) and a readiness healthcheck, all on the internal network. Only caddy has public ports.
  - Chromium seccomp and `SYS_CHROOT` are only on worker and browser.
- Scaling: `docker compose up -d --scale worker=3` is safe. `--scale scheduler=2` gives one leader plus a standby.
  - api replicas: everything is shared, but nginx resolves `backend` once at start. For more than one api replica, give nginx
    `resolver 127.0.0.11 valid=10s` with a variable `proxy_pass` (or put the replicas behind caddy) — not done yet.
  - Limits: browser and identity are single instance. `moj_data` (employee files, revocations, digests) is a named volume, so multi-HOST needs shared
    storage or moving those files to PG. WebSocket clients reconnect to any replica and replay from their seq.
- Tests: `verify_services.py` covers roles/validation/discovery; shared state (TTL, atomic pop with 6 racers, add_once, nonce once, X confirm once with 3
  racers, plan, media pool claims); registry/readiness/drain/resume; boot-marking only dead instances; periodic leader + failover; NOTIFY delivery
  (seq, inline, oversized by reference); bulkheads; non-api role exposes only health.

## Pixabay + stock_media
- `system/mcps/pixabay`: in-process Python port of Unlock-MCP/pixabay-mcp-server (MIT, see
  `UPSTREAM.md`). Same 4 tools. Results are cached 24 h (Pixabay terms). It needs `PIXABAY_API_KEY`,
  which is scrubbed from errors.
- `stock_media` (always-on employee skill + `app/aeos/employee/stock_media.py`) runs at publish time
  (post + thread), BEFORE `_maybe_generate_image`:
  1. The LLM writes English literal-scene queries and picks image/video, plus things to avoid.
  2. Pixabay search: horizontal, safesearch; video ≤ 60 s and ≤ 40 MB, otherwise it falls back to an image.
  3. Selection (hardened after a live test on 2026-11-09):
     - The news post «اعتراض مسيّرة حوثية» first got a «ufo, intercept, science fiction» image,
       because the tag `intercept` matched. An opinion post got a chalkboard. «oil prices chart» returned forex graphs.
     - Now `_FAKE_TAGS` drops fantasy/concept/illustration tags deterministically. The LLM scores
       candidates 0-10, and only scores ≥ 7 survive.
     - Then `_vision_ok` (system model, `detail: low`) LOOKS at the preview of the best two. If vision
       is unavailable, a pick needs a score ≥ 8.
     - The plan prompt says: skip unless the post is about something physical, and query the object
       itself, never a chart or concept.
     - Live results: the oil post got an oil rig / petrol station image; fireworks got a 2 MB video;
       the drone interception got nothing, because the military stock looked like another country's
       (that is correct: it falls back to a generated image).
  4. The same file is not reused per employee for 30 days.
  5. Video as well as images (2026-11-16, owner request). Before this, stock media was always an image:
     the planner only said `video` for "kinetic" scenes, and the search used ONE kind, so a video was never
     ranked against images.
     - In `auto`, `_collect` interleaves up to 6 videos and 6 images into ONE ranking.
     - `_VIDEO_BONUS` (1.0) is added for ranking only: a video wins ties and a one-point gap. The ≥7
       acceptance threshold is on the raw score.
     - Vision checks the top 2, then the best candidate of the other kind. Before, two rejected videos left
       the post with no media even when a matching image was behind them.
     - A video frame is judged as "one frame of a clip" (the same kind of scene, not every detail of the
       post). A strong (≥9) video that fails gets ONE re-check, because verdicts on the same frame were
       measured flipping True/False/True/True.
     - `scratch["stock_media"]["checked"]` logs `kind:id:score:vision` for every candidate tried.
     - `stock_media_kind=image` never searches videos. `video` means videos first, with images as a fallback.
     - Live runs vary run to run because the vision verdict is non-deterministic. That is the safety gate
       (a wrong video is worse than none), so don't loosen it to force videos.
     - Test: section 4 of `verify_cycle_quality.py`.
  Policy is `business_rules.stock_media` = `auto` (default: only when the source has no media) | `prefer` | `off`,
  and `stock_media_kind` = `auto` | `image` | `video`. Test: section 5g7 of `verify_creator.py`.

## Environment
- The working virtualenv is `venv\` (NOT `.venv\`, which is missing most deps).
  Use `.\venv\Scripts\python.exe` for everything.
- Windows console is cp1252 by default; set `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`
  before running scripts that print Arabic, otherwise they crash with a
  `charmap` codec error.
- `.env` must be UTF-8. Saved as UTF-16 (BOM `FF FE`, e.g. by PowerShell `>`/Notepad) it
  crashes `load_dotenv` in `app/main.py` with `UnicodeDecodeError ... 0xff` and the runner
  restarts the worker forever.
- Local services on a fresh machine:
  - **Neo4j** (graph memory): `.\venv\Scripts\python.exe scripts\install_neo4j.py` — installs
    pinned JDK 21 + Neo4j 5.26 LTS into `%LOCALAPPDATA%\Moj-Agentic-AI` (SHA-256 checked), sets
    the initial password and verifies bolt. After that `neo4j_service.ensure_neo4j()` autostarts it.
    Without it: `Neo4j autostart: install missing` and the employee has no emotional state.
  - **Redis** (session cache, optional): Docker container
    `docker run -d --name moj-redis --restart unless-stopped -p 127.0.0.1:6379:6379 -v moj-redis-data:/data redis:7.4.10-alpine redis-server --appendonly yes`.
    It only runs while Docker Desktop runs. `RedisClient` caches a failed connect for the
    whole process, so start Redis before `run.py`, or restart the app.
  - **loginx** needs `uiautomator2` (in requirements.txt). Without it the server dies at startup with `ModuleNotFoundError`.
- X reads (timeline/trends/search/profile) must wait via `playwright_x/server.py::_wait_cards`,
  never a bare `locator.wait_for`. Through the residential proxy X sometimes fails to load its
  vendor JS (`?failedScript=vendor`) and shows «Something went wrong, but don't fret… Try again».
  Waiting never fixes it; clicking Try again (≤3) does. Measured 2026-10-26: one whole cycle did
  nothing because timeline, trends and specialty search each burned 45 s on that screen. The
  account itself was fine (HomeTimeline 200, rate limit 499/500). Test: section 5g2 of `verify_creator.py`.
- Reply composer (`x_actions._reply_scope` / `_open_reply_composer`): a tweet page has TWO
  `tweetTextarea_0` (inline `inline_reply_offscreen` + the reply modal). The modal's mask covers
  the page immediately, but the `[aria-modal]` dialog stays 0 px high until its content loads (slow
  over the proxy). So never require the dialog to be `is_visible()`: a dialog that contains the editor
  IS the scope, and a visible mask with no editor-dialog means "wait", never "use the page".
  Measured 2026-10-28: the 800 ms settle wasn't enough and replies failed with a mask-intercepted
  click. Test: section 5g3 of `verify_creator.py`. Verified live with a real posted reply.
- X length limit: `app/x/modules/x_text.py` (`weighted_len` per twitter-text v3: URLs 23, emoji/CJK 2,
  Arabic 1; `fit` cuts at a sentence end). Over 280 (no Premium) X DISABLES the Reply/Post button,
  so nothing is ever sent. Measured 2026-10-28: a 3-point reply was 13 over, failing with «بقي
  المحرّر ممتلئاً». Replies had no length cap at all. Now: a hard ≤240 line in the reply prompt,
  `fit(…, 270)` before sending (10 margin: our count said 288 where X said 293), and
  `x_actions.reply_to_tweet` fails fast with a clear message if text over the limit reaches it.
  `_normalize_post_text` uses the same `fit`. Test: section 5g4 of `verify_creator.py`.
- The owner can rename the X handle at any time. Measured 2026-11-08: nxjrjrjdj became nxjrjrjdj2 and
  `x.com/nxjrjrjdj` showed «هذا الحساب غير موجود», so the identity refresh timed out waiting for
  `UserName`. Readers of the account's OWN page (`_read_account_profile`, `_read_my_posts`) go
  through `_goto_own_profile`, which reads the real handle from `AppTabBar_Profile_Link` and
  re-navigates. The snapshot stores the current `handle` plus `handle_changed_from`.
  `cfg.account_username` is NOT auto-renamed (chat mentions/ledger key on it). Test: section 5g5 of `verify_creator.py`.
- Proxy failover (since 2026-10-28): a residential exit node can die mid-session. Seen live:
  `ERR_PROXY_CONNECTION_FAILED` / `ERR_TIMED_OUT` on every proxied read for ~15 min while direct
  sources worked. `captcha_browser.goto` classifies route errors (`proxy_rotation.ROUTE_ERRORS`, or
  a `Page.goto` timeout) on a rotated context (`ctx._moj_proxy_scope`). It then calls `mark_bad(scope)`,
  so the rest of the window uses a NEW Saudi session. On the page's FIRST navigation (nothing done on X yet)
  it raises `ProxyRouteError`, and `with_proxy_failover` retries the whole operation once. That wrapper is
  applied in `sync_bridge.sync_safe` (all X actions) and `@_failover` on the 6 playwright_x readers.
  A later-navigation error is NOT retried (it could duplicate an action), only rotated.
  `proxy_rotation` must exist as ONE module instance (it's registered under both names), otherwise
  the rotation state splits in two. `PROXY_CITY` is empty = all of Saudi Arabia (owner decision; the
  Riyadh-only pool kept dropping). Test: section 6 of `verify_proxy_rotation.py`.
- Port 8000 can be taken by another desktop app (measured: Beem, an Electron app with `--inspect=8000`).
  The bind then fails with `WinError 10013`, and the listener is invisible to `netstat`
  (psutil sees it, status `NONE`). `run.py::_free_port` uses psutil and kills only `python*`
  leftovers. Any other owner gets a clear message and exit 1. Never auto-kill another app.

## The LLM provider is OpenRouter — resolve it ONLY via `resolve_llm()`
- `app/core/llm_provider.py::resolve_llm()` is the single source of truth for
  "which provider / key / base_url / model name". It returns an `LLMEndpoint`
  with `client_kwargs()` (for the `openai` SDK), `auth_headers()` + `chat_url`
  (for raw HTTP) and `images_url`. **Never read `OPENAI_API_KEY` or
  `OPENROUTER_API_KEY` directly in a new call site** — the choice lives in one
  place because there are 8 call sites and a forgotten one silently talks to the
  wrong provider (or the wrong account's bill).
- **Per-user model provider** (Settings → «مزوّد النماذج», chat header picker): a user links
  OpenRouter / OpenAI / Claude / Google / Ollama with their OWN key (Fernet-encrypted in
  `user_llm_settings`, never returned — last 4 chars only) and picks two independent models:
  `chat` (coordinator + chat conversations) and `employee` (automated cycles).
  `resolve_llm(user_id=…, purpose="chat"|"employee")` returns the user's endpoint or falls back
  to the system one; calls WITHOUT `user_id` are unchanged. Employee cycles reach it through
  `RoutedLLMProvider` (the injected platform LLM) + the `LLM_OWNER` contextvar set around
  `cycle.run` in `runtime/manager.py`; the WebSocket handler sets `(user, "chat")`. A failing user
  model (key/credit) falls back to the system model for that call. Embeddings and images ALWAYS
  stay on the system endpoint. Ollama's URL is server config (`OLLAMA_BASE_URL`), never user
  input (SSRF). Catalog: `app/core/llm_catalog.py`; service: `app/services/user_llm.py`; API:
  `/api/llm/*`; test: `verify_llm_providers.py [--live]`.
- **Picking any OpenRouter model from the chat** (since 2026-10-28). `llm_catalog.openrouter_catalog()`
  reads OpenRouter's own public `GET /models` (no key, cached 1 h) and keeps ONLY chat models
  whose `supported_parameters` include `tools`, because the coordinator manages employees through
  tool calls (owner decision; 390 of 456 models). Each item has name, $/1M in/out, context and free.
  Admin/developer (`llm.system_models` permission) may pick any of them on the SYSTEM key
  (`via_system`, `_system_openrouter()`); a normal user needs their own key, so nobody drains the
  system credit with an expensive model. `set_selection` rejects ids not in that list. Ways to change it:
  the chat header `ChatModelPicker` (search box + prices), `GET /api/llm/openrouter/models`, and the
  coordinator tool `chat_model` (current/search/set/reset; `set` needs a full id from `search`).
  The change applies from the next message. Test: section 6b of `verify_llm_providers.py`.
- **Per-employee model** (employee card «🧠 نموذج الذكاء الاصطناعي», `GET/PUT /api/aeos/employees/{id}/llm`,
  or the coordinator: `chat_model` with an `employee` arg). Stored in `business_rules.llm` (existing JSON
  column, no migration). `bootstrap` merges `business_rules`, so saving the card doesn't wipe it.
  `runtime/manager.py` sets `LLM_OWNER = (user_id, "employee", business_rules.llm)`, and
  `endpoint_for(user, purpose, override)` gives it priority over the owner's general «employee»
  model, validated with the OWNER's keys/permission (a deleted key or revoked permission means it's ignored).
  Resolution order: employee choice → owner's employee model → system. Test: section 6c of `verify_llm_providers.py`.
- OpenRouter wins whenever `OPENROUTER_API_KEY` is set; OpenAI is the fallback.
  Both use the same `openai` package — only `base_url` and the model name differ.
- **Model names must be provider-qualified**: `openai/gpt-4o-mini`, not `gpt-4`.
  An unqualified name is rejected by OpenRouter and every reasoning path just
  returns an empty string — no exception, no log. `OPENAI_MODEL` is therefore
  never passed to OpenRouter; `OPENROUTER_MODEL` is a separate setting.
- OpenRouter is NOT a drop-in for one thing: **image generation**. Its endpoint
  is `POST /api/v1/images`, while the SDK's `client.images.generate()` hits
  `/images/generations` (404). `image_mcp.py` therefore has two branches —
  raw HTTP for OpenRouter, SDK for OpenAI — and reads `data[0].b64_json`.
  `size` does not exist there either; it is converted to `aspect_ratio`.
  Chat, embeddings and responses ARE shape-compatible (verified against the
  docs), so those only needed `base_url`.
- Verify with real calls: `.\venv\Scripts\python.exe verify_openrouter.py`
  (`--config-only` for no network, `--no-image` to skip the priciest check).
  A wrong key produces 401 on every path — which is exactly how you tell
  "wiring is right, key is wrong" apart from "wiring is wrong".
- Directed publishing ("وجّه الموظفين للنشر عن X") is never blind: `order_publish` (and
  `employee_mission.dispatch_directed` for pinned/mission paths, via `media_brief.attach`) first
  builds a **media brief** (`app/aeos/services/media_brief.py`): Tavily `advanced` news search
  (day → widen to week), then an editor LLM writes headline/summary/latest/facts/numbers/
  statements (each with source [n]), angles and `do_not_claim` from the sources ONLY. Cached
  30 min per (user, topic) so N employees = one search; each employee gets a different angle
  (`assign_angle`). The skill writes from `media_brief` (no shallow research). The quality gate's
  echo check uses `echo_ref` = instructions only — comparing against the full brief (with
  research/facts) flagged faithful fact-quoting as `echo_brief`. Test: `verify_media_brief.py`.
- **Campaigns** (`plan_campaign` coordinator tool, prompt rule 5ب) are for any direct "make the team
  post about X" task:
  1. One media brief.
  2. `_propose_assignments`: the LLM, acting as editor-in-chief, gives each employee a DIFFERENT
     sub-topic, angle, hook and format (post/thread) based on role and interests. An employee far from
     the topic gets `skip`, and unknown handles are dropped. Without an LLM it falls back to rotating the angles.
  3. With `dispatch=false` (the default) the coordinator shows the brief and the proposals and asks «أوجّههم؟».
  4. `dispatch=true` (or `only=[…]`) reuses the SAME cached plan (30 min, no new search) and dispatches
     with `for_employee(brief, angle_text=…)`.
  `order_publish` stays for a single employee. When there is no `TAVILY_API_KEY`, `_research` falls
  back to Google News RSS (`when:2d`, then `7d`). The key IS set in `.env`, and the server loads it in
  `app/main.py`. Ad-hoc test scripts must `load_dotenv('.env')` first, or they wrongly report
  "not configured". NEVER print `search_provider()`: it returns the raw key. Test: the campaign section of `verify_media_brief.py`.
- Post images go through `app/aeos/employee/visual_director.py` (NOT a raw prompt): an LLM art
  director turns the post into a concrete, literal news scene (subject/setting/composition/
  lighting/camera/palette/mood) with banned clichés (chess, crowns, maps, flags…), Gulf cultural
  accuracy, anonymous people only, and a memory of recent concepts; then a vision review
  (system model, `detail: low`) — retry ONCE only for a real defect (severe, or score < 6), and
  publish text-only after two severe failures. Measured before: 4/4 images were chess pieces,
  square, same grey palette, a cross on the king in Saudi/Yemen content. Default output is
  16:9 `quality: high` (~70-90 s, ~$0.13/image on OpenRouter gpt-image-2); explicit `size`
  (avatar 1024x1024) keeps its ratio. `image_review: false` disables the review. Test:
  `verify_visual.py`.
- Image generation defaults to GPT Image 2: `openai/gpt-image-2` on OpenRouter,
  `gpt-image-2` on OpenAI. `verify_openrouter.py --config-only` also checks the
  image-model defaults and mocked ImageMCP dispatch without generating paid images.
- Do not change `OPENROUTER_EMBEDDING_MODEL` casually: a different embedding
  model changes vector dimensions, and every vector already stored in the graph
  becomes incomparable — the whole graph must be rebuilt.

## Graph memory (Zep/Graphiti — Neo4j by default since 2026-08-05)
- `Graphiti()` builds its OWN llm/embedder/reranker clients against
  `api.openai.com` from `OPENAI_API_KEY` if you don't pass them. So switching
  provider is NOT a key change: `_build_ai_clients()` passes all three
  explicitly, sharing one `AsyncOpenAI` built from `endpoint.client_kwargs()`
  (which also carries the OpenRouter attribution headers `LLMConfig` cannot).
  The `cross_encoder` is never actually called (search uses
  `COMBINED_HYBRID_SEARCH_RRF`, no reranker) but the constructor builds it
  anyway, so it must carry our key.
- Keep the extraction client as `OpenAIClient` (the `/responses` API via
  `responses.parse`); OpenRouter serves `/responses` as a unified endpoint and
  the SDK builds the strict schema, so it just works.
  **Do NOT switch to `OpenAIGenericClient` in its default `json_schema` mode.**
  It builds `response_format=json_schema` from a raw `model_json_schema()`,
  which lacks `additionalProperties: false`, and OpenAI's strict validator
  rejects it. Measured: HTTP 400 `invalid_json_schema` on `ExtractedEntities`
  from both the OpenAI and Azure upstreams through OpenRouter, on every single
  ingest. The symptom is nasty because nothing surfaces: `ingest_failed` climbs,
  the graph stays at `{episodes: 0, entities: 0, facts: 0}`, and the employee
  simply has no emotional state — no error in the UI or the HTTP layer.
  `GRAPHITI_STRUCTURED_OUTPUT=json_object` switches to the generic client in the
  mode that injects the schema into the prompt instead of enforcing it (also
  measured working) — use it only for a model where `/responses` fails.
- Verify the whole graph path after any provider change (temp DB, no Neo4j
  needed, ~3 min): `$env:GRAPHITI_DRIVER='kuzu'; $env:GRAPHITI_ISOLATED='0'`
  then `.\venv\Scripts\python.exe verify_graph_memory.py`. Watch
  `ingest_failed` — it must be 0. A green "ingest" line only means the episode
  was queued; extraction happens later in the background thread.
- Code: `app/aeos/memory/graphiti_store.py`, wired in `app/aeos/bootstrap.py`,
  consumed by `EmotionPhase` / `GraphMemoryPhase` in `app/aeos/cognition/phases.py`.
- **The default driver is `neo4j`, not Kuzu** (`GRAPHITI_DRIVER=kuzu` brings the
  old engine back for diagnosing old data). `app/aeos/memory/neo4j_service.py`
  starts/reaches a local server; on Neo4j `build_indices_and_constraints()`
  actually creates the indexes, unlike the Kuzu driver where `_setup_fts_indexes`
  had to create them by hand. Everything below about Kuzu segfaults is the
  reason for that migration — keep it, it explains the surrounding defensive
  code (isolated worker process, write markers, quarantine), which still runs.
- Retrieval is not only generic: `facts_about(employee_id, entities)` asks the
  graph about SPECIFIC handles before we interact with them, and the result
  lands in `scratch["graph_handle_facts"]` (loaded by `EmotionPhase`, consumed by
  the decision engine's LLM review and by `PersonaGuardPhase`). Before this the
  graph was write-mostly: read once per cycle with 4-5 fixed generic queries,
  used only to produce a "mood" string, so it influenced no decision at all.
  `facts_about` only attributes a fact to an entity if the fact literally
  mentions it — hybrid search returns semantic neighbours, and attributing those
  invents a relationship history that never happened.
- Search results are cached per `(queries, limit)` with a TTL
  (`GRAPHITI_SEARCH_TTL`, default 300s) and an ingest epoch: any `ingest()`
  clears the cache instantly, so a stale graph view is impossible. Without this
  every cycle paid 5 hybrid queries under the global lock for an unchanged graph.
- `_last_digest` (skip re-ingesting an identical episode) is **persisted** to
  `graphiti_last_digests.json` next to the DB. In memory only, every restart —
  or every worker respawn after a crash — re-ingested the same episode and paid
  the LLM extraction again for zero new information.
- Graph DB file (Kuzu path only): `%LOCALAPPDATA%\Moj-Agentic-AI\graphiti_kuzu`
  (`_default_db_path()`: the repo lives under OneDrive, and OneDrive syncing a
  live Kuzu file corrupts it — a freshly rebuilt DB crashed again 2 days later
  with all access serialized, which ruled out concurrency). The repo-relative
  `data/graphiti_kuzu` default only applies outside OneDrive; `GRAPHITI_KUZU_DB`
  overrides either. If the DB becomes unopenable (older Kuzu version / truncated
  WAL) the store quarantines it as `graphiti_kuzu.corrupt-<ts>` and rebuilds
  automatically.
- Verify end-to-end (needs `OPENROUTER_API_KEY`, ~2 min, real LLM calls):
  `.\venv\Scripts\python.exe verify_graph_memory.py`
  Inspect live data instead: `... verify_graph_memory.py --db data/graphiti_kuzu --employee <id> --inspect-only`
- Runtime inspection endpoint: `GET /api/aeos/employees/{id}/graph-memory[?query=...]`
- `GRAPHITI_MIN_SCORE` defaults to 0.3; Graphiti's own default (0.6) is too
  strict for loose Arabic queries and silently returns zero facts.
- Retrieved facts are filtered by `_drop_near_duplicates`: Graphiti extracts a
  fact per episode, so one repeated event produces many paraphrases. Filtering
  uses containment (`|A∩B| / min`) not Jaccard, normalises Arabic `ال/بال/لل`
  prefixes, drops stop-words, keeps the RICHER of two duplicates, and caps facts
  per mentioned @handle (`_MAX_PER_SUBJECT`) so a single account cannot occupy
  every slot. Without this, one mention repeated 10× produced an entire
  "emotional state" on its own.
- Do NOT put bookkeeping (cycle number, platform, timestamp) in a graph episode:
  it gets extracted as facts like "X works on platform X in cycle 145" and
  pollutes retrieval. The cycle number already lives in the episode name.

## The emotional state must come from graph memory, never from instructions
- `EmotionPhase` used to pass the whole `persona_prompt()` into the LLM, so the
  model paraphrased the user's standing instructions back as "behaviour rules" —
  the state was a copy of the instructions, not a reflection of experience.
- Now the prompt contains ONLY a minimal identity brief (name/role/field/language)
  plus the numbered graph facts. The model must return `based_on` (fact numbers)
  and `evidence`, and `_drop_instruction_echoes` deterministically removes any
  line that is a near-restatement of `persona.instructions/dos/donts/values`.
- No facts ⇒ no emotional state. Never synthesise one from the persona.

## Kuzu segfaults kill the whole backend — serialize EVERY access
*(historical: Kuzu is no longer the default driver, but this is why — and the
defences it forced are still in the code and still required if you set
`GRAPHITI_DRIVER=kuzu`.)*
- Symptom the user sees: "the employee runs one cycle, then the AI employee and
  the chat history disappear". The backend process vanishes with **no Python
  traceback** — because a native extension crashed, not Python.
- Proof, not guesswork: Windows Event Log had 15 crashes in one day, all with
  `Faulting module: _kuzu.cp312-win_amd64.pyd`, `Exception code: 0xc0000005`
  (access violation), same fault offset. Get it with:
  `Get-WinEvent -FilterHashtable @{LogName='Application'; ProviderName='Application Error'}`
  A Python-side repro exits with code `-1073741819` (= 0xC0000005).
- Trigger: a Kuzu **read concurrent with a write**. `ingest()` is fire-and-forget
  (LLM entity extraction takes ~40s) and the next cycle's `EmotionPhase` calls
  `search_facts` 30s later — straight into the write. The lock used to guard
  writes only.
- Therefore: `search_facts`, `recent_facts`, `stats` and `ingest` must ALL hold
  `self._lock()`, and `KuzuDriver(max_concurrent_queries=1)` — Graphiti runs its
  hybrid-search queries in parallel via `asyncio.gather`, and the outer lock does
  not stop that internal parallelism. `verify_creator.py` asserts all of this.
- Cost of serializing: the first search after an ingest waits ~10-16s for the
  write to finish. That is the correct trade — the alternative is a dead process.
- **Half-written DBs crash again on the next write** (measured: a copy of the live
  65 MB DB crashed even WITH the fix, while a fresh DB survived). That is the
  death loop: crash → damaged file → crash. `_mark_write_start/_end` write a
  `<db>.writing` marker; finding it at startup means the previous process died
  mid-write, so `_recover_from_hard_crash()` quarantines the file (rename, never
  delete) and rebuilds. Fixing the concurrency does NOT repair an already damaged
  file — it must be rotated once.

## Kuzu is single-process — never treat a lock error as corruption
- Only ONE process may open `data/graphiti_kuzu`. While the app runs, any side
  script that opens it fails with `Could not set lock on file`.
- `GraphitiStore._open_driver` must classify errors: lock/busy → retry later and
  **never** quarantine. Quarantining on a lock error once renamed the live DB out
  from under the running app. `GRAPHITI_AUTO_REPAIR=0` disables repair entirely,
  and tools that inspect a live DB pass `auto_repair=False`.
- To inspect a live graph, use the API (`GET /api/aeos/employees/{id}/graph-memory`),
  not a script.
- Do not run two app instances (`run.py`) at once: only one gets graph memory.

## Self-critique guard (per-cycle evaluation → next-cycle instructions)
- `app/aeos/cognition/critique.py` + `CritiquePhase` (runs after `LearnPhase`,
  before `GraphMemoryPhase`).
- Two layers: deterministic `findings` (guard-rejection rate, failure rate, topic
  repetition, hashtags, unanswered mentions, plan adherence, engagement trend)
  which work with no LLM, then an LLM critique on top. Rule-based directives are
  never dropped by the LLM.
- Output is stored in `runtime_state.flags`: `cycle_critique`, `critique_history`,
  `recurring_issues` (an issue seen 3+ times gets a harsher wording; a fixed one
  decays away).
- Directives are injected into `ExecutionContext.persona_prompt()` automatically,
  so they steer the NEXT cycle. They must never override user instructions.
- `focus.format` from the LLM is validated against `strategy.CONTENT_FORMATS` and
  fed to `strategy.choose_plan(prefer_format=...)`; proven performance still wins.
- Verify: `.\venv\Scripts\python.exe verify_critique.py`
- Inspect: `GET /api/aeos/employees/{id}/critique`

## Never report success for an X action you did not verify
- Every state-changing action in `app/x/modules/x_actions.py` must confirm its
  effect and `raise` otherwise, because a click that silently does nothing is the
  most common failure on X's new composer (Lexical ignores some programmatic
  clicks). Confirmations in use: `unlike` (like), `unretweet` (repost),
  `removeBookmark` (bookmark), `<id>-unfollow` (follow), `_reply_submitted`
  (reply), `_confirm_submitted` (post/thread/quote).
- `_confirm_submitted(..., allow_status_url_fallback=False)` is REQUIRED for
  quote/reply: those flows start on a `/status/` URL, so the "we are on a status
  page" last-resort check would always return success. Quote used to report
  success while publishing nothing because of exactly this.
- Publishing paths also need the `Ctrl+Enter` fallback (`_submit_via_keyboard`)
  before declaring failure.
- When adding such a check, verify the testid live first — a wrong selector turns
  a working feature into a permanent failure. `removeBookmark` and `-unfollow`
  were confirmed against the real UI.
- UI signals are NOT enough for threads: `post_thread_to_x` once reported
  «تم نشر الثريد ✅» (dialog closed) while nothing appeared on X — and the phantom
  success also consumed `posts_today`/`threads_today` so no retry happened that
  day. The fix is NETWORK-level verification: capture `CreateTweet` GraphQL
  responses via `page.on("response", ...)` (append only in the handler — never
  read bodies inside a sync-API event handler), then require ≥1 response with
  status 200 or raise. The head URL comes from
  `data.create_tweet.tweet_results.result.rest_id` — the FIRST `rest_id` in the
  body can be the USER id (10 digits ≈ 2015 accounts); tweet ids are ≥15 digits.
  Keep the success criterion (any 200 CreateTweet) separate from URL extraction
  so a payload-shape change can never turn a published thread into a false
  failure. Verified live twice on @emaad5079 (second run returned a real
  19-digit head URL).
- The xsuite server (`app/x/app.py`, port 5789) is a child process that imports
  these modules at startup: after editing `x_post.py`/`x_actions.py`, kill the
  5789 listener — the bridge respawns it with fresh code on the next X action.
- **Scope every button to the target.** On a `/status/` page the parent tweet is
  rendered ABOVE a reply: use `x_actions.focal_tweet()` (the article whose time
  link ends in `/status/<id>`), never `page.locator(...).first`. On a profile the
  sidebar «Who to follow» always has ~3 `-follow` buttons (measured): use
  `[data-testid="primaryColumn"] [data-testid="placementTracking"]` — the old
  unscoped `follow_user` could follow a suggested account instead.
- Undo actions are idempotent and verified: `undo_like/undo_repost/undo_bookmark/
  unfollow/follow` return `"done"` (state flipped) or `"already"` (nothing to undo);
  the old ones clicked `like`/`bookmark` when `unlike`/`removeBookmark` was absent,
  i.e. they LIKED/BOOKMARKED instead of undoing. The API returns `already` so the
  owner is told «لم يكن قائماً» instead of a fake success.
- Delete (`x_delete.py`) = focal tweet + `expected_handle` ownership check + the
  exact «Delete/حذف» menuitem + `DeleteTweet` GraphQL 200 without `errors`
  (fallback: tweet gone after reload). `/api/delete-tweet` used to ignore the
  `False` return and answer «تم الحذف ✅» for a tweet it never found.

## Owner-driven X account management from the coordinator (`x_account`)
- `app/aeos/services/x_control.py`, coordinator/employee tool `x_account`:
  list_posts (from the cycle log; `live=true` reads X), delete_post, unlike,
  unretweet, unbookmark, like, retweet, bookmark, follow, unfollow,
  update_profile, list_scheduled, cancel_scheduled. Runs directly on the `x` MCP
  with the employee's cookie (no cycle/LLM), in the background; the verified
  result is pushed via `notify_owner`.
- Irreversible actions (delete_post, unfollow, update_profile, cancel_scheduled)
  are two-phase: preview + `confirmation_id`, executable only from a LATER owner
  message (`_Tools.turn`), same user/employee/action. Tool results are not in
  chat history, so pending previews are injected into the next system prompt
  (`pending_brief`), and the next message either confirms or drops them
  (`drop_stale`). While a preview is pending, main-chat messages route to the
  coordinator (`has_pending_x`), as do delete/undo messages (`is_x_management`)
  — the legacy X agent deleted immediately with no ownership check.
- Deleted ids → `flags.deleted_posts` (hidden from listings, «آخر» moves on);
  undone targets → `flags.engaged_urls` so cycles don't redo them.
  Test: `verify_x_control.py` (80 checks, offline). Live checks so far were
  read-only («already» paths + delete refusal on another account's tweet).

## Profile identity (avatar/header): what the owner approves is exactly what lands on X
- Reported: the card «هوية X من الشخصية» previewed a portrait + header, the owner pressed
  «تطبيق على X», and the account showed a different picture. Measured on @nxjrjrjdj
  (2026-10-22, app/x `operations` + chat log): (a) creating the employee ran
  `apply_persona_identity_async`, which generated its OWN avatar (image MCP) and uploaded it
  unseen (ops 1110→1111, 14:10, «وصورة شخصية جديدة مولّدة»); (b) the approved apply (op 1113,
  14:18:48) was a bare daemon thread — the `git pull` into the running copy at 14:19:21 reloaded
  uvicorn and killed it: no result, no message, the card had already closed. Same class: chat
  «ولّد هوية» → «طبّق الهوية» generated a NEW identity at apply time.
- On create only persona name+bio are synced — **never an image** — and nothing at all if the
  owner already has an approved identity (`identity_store.has_owner_identity`).
- Approval pins bytes (`identity_store.create_pending`): the previewed files are copied from the
  identity server's `static/generated/` (URL must be `/static/generated/<32hex>.<ext>` — no network
  fetch, foreign/internal URLs rejected) into `data/employees/<id>/identity/` with sha256, plus
  `pending.json`. The apply uploads those bytes as multipart (`x_bridge.update_profile(avatar_path=…)`
  → `avatar_file`), never a URL. The identity server deletes previews after 1h → approval fails with
  «أعد توليد المعاينة» (HTTP 400; the card keeps the preview) instead of applying something else.
- Preview images are served by the BACKEND itself (2026-11-17). In production the card showed name and bio
  plus two broken images: `identity_service` turned the generator's `/static/generated/<32hex>.<ext>` into
  `http://127.0.0.1:5990/…`, the identity server's address inside the server, so the owner's browser requested
  it from ITS OWN machine. It only worked locally because the browser and the server were the same PC.
  - Now `_preview_path` keeps the path relative (and strips that base if the generator ever returns it).
  - `main.py` mounts `identity_store.generated_dir()` at `/static/generated`, registered BEFORE `/static`
    (the first matching Mount wins).
  - nginx already proxies `/static/`. vite proxies `/static` too since this change (dev; it also fixes
    chat `/static/uploads` in dev).
  - The files are public by their uuid4 name, like `/static/uploads`. `verify_isolation` skips `/static` by
    design. Never hand the browser an internal service URL.
  - Verified 2026-11-17 on a production-shaped stack (moj-backend image, repo nginx.conf): a client
    container got the PNG through nginx (200, same sha256, rendered 1024² in Chrome), while the old URL
    gave «connection refused».
  - Test: section 9 of `verify_identity.py`.
- `identity_service.resume_pending()` (main.py startup) resumes an interrupted approval with the same
  pinned files (≤3 attempts, ≤24h, deleted employee ⇒ dropped); a newer approval supersedes an older
  one (`is_current`). Publishing into the copy the app runs from ALWAYS kills in-flight background
  work (op 1112, an X thread post, died the same way at the 14:14:30 pull) — anything the owner
  approved must be persisted.
- Chat: persona-based «ولّد هوية للموظف» uses `generate_preview` (persona-first name/bio, same as the
  card) and remembers it; «طبّق الهوية» (`apply_from_chat`) applies that preview (same owner, ≤1h) and
  consumes it; it generates only when nothing was shown.
- `x_profile.update_profile_on_x`: `_handle_crop_if_any` polls for the crop dialog and never clicks
  `Profile_Save_Button` (a late dialog made the name list reach «حفظ» = save before the image was
  applied); after Save it waits for X's `account/update_profile_image|banner` responses (or the modal
  closing + 20s) instead of navigating after a fixed 2.5s (which aborts slow uploads through the
  proxy while name/bio still verify); returns `media: {avatar|banner: confirmed|unconfirmed}` and
  raises on an HTTP error from those endpoints. The chat says «أكّد X» only for `confirmed`. Endpoint
  names come from the web client (rettiwt-api calls `…/i/api/1.1/account/update_profile_banner.json`)
  and were **observed live** on 2026-10-22 (op 1137 on @nxjrjrjdj: `media: {avatar: confirmed,
  banner: confirmed}`); the images on the profile page then matched the pinned approved files at
  perceptual-hash distance 1/256 (unrelated images ≈115). If X renames them, the result degrades to
  «unconfirmed», never to a false failure.
- The employee card mirrors the account as X shows it (`x_profile.json` in the same folder, exposed as
  `agent.x_profile` by `_agent_view`): banner, avatar overlapping it, name, @handle, bio, last sync.
  Sources: (1) every metrics read — `read_my_posts` already opens `x.com/<handle>`, so it fills
  `header_out` at no extra navigation and `ReadOwnMetricsCapability` saves it; (2) the card's
  «تحديث من X» → `POST /employees/{id}/x-profile/refresh` (`read_account_profile`, `_browser_slot(25)`
  fail-fast); (3) right after an approved apply (the frontend polls `GET …/x-profile` until
  `fetched_at` changes). After the apply, a changed avatar/banner URL on the profile page is a second,
  independent confirmation; an unchanged URL is reported as a warning, never as ✓.
- Header extraction (`_HEADER_JS`): name/bio by the proven `UserName`/`UserDescription` testids, avatar
  via the `/<handle>/photo` link (fallback `UserAvatar-Container-<handle>`; tweets link
  `/status/<id>/photo/1`, so other users' avatars never match), banner via `/<handle>/header_photo`
  (only the account's banner uses `profile_banners` on its own page). Text is built from child nodes
  with `img[alt]`: X draws emoji as images, and `innerText` dropped the 🇸🇦 from «صقر الجزيرة 🇸🇦»
  (measured live). `account_header` keeps only `pbs.twimg.com`/`abs.twimg.com` URLs and upsizes them
  (`_400x400`, `/1500x500`). A read with neither name nor avatar never overwrites a good snapshot.
- Test: `.\venv\Scripts\python.exe verify_identity.py` (offline, temp dirs, fake page/clock, plus
  `_HEADER_JS` executed in a real headless Chrome on an X-shaped page with all network aborted).

## Captcha is solved by a provider — never by a human, never silently
- One solver: `app/core/captcha_solver.py` (stdlib only) for four providers
  (YesCaptcha / 2Captcha / CapMonster / Anti-Captcha). Keys live in `.env`
  (`YESCAPTCHA_KEY` … or a generic `CAPTCHA_KEY`); `CAPTCHA_PROVIDER` picks one,
  otherwise the first key found. `GET /api/x/captcha-status` reports
  provider/balance and only the last 4 characters of the key.
- It is loaded **by path** from every process that needs it: xsuite runs with
  `cwd=app/x`, `x_auth` runs as `python -m x_auth.login_sync`, loginx runs with
  `cwd=app/x/loginx` — none can import `app`. Hence the module has no app imports,
  and `captcha_bridge.py` sits next to every copy of `x_auth` (4 copies; 3 are
  byte-identical).
- Playwright paths call `guard_page()` (through `app/x/modules/x_captcha.py`)
  right after `goto` and again after submit: `x_post` (post/thread), `x_actions`
  (like/repost/bookmark/reply/quote/follow/unfollow), `x_delete`, `x_profile`,
  and every read in `system/mcps/playwright_x/server.py`. The guard **raises**
  when it cannot solve — a swallowed captcha is a phantom success (see
  «Never report success…»), and on `x_post` it used to consume `posts_today`
  while nothing was published. Reads are the same trap in reverse: a captcha page
  has no tweet cards, so the employee used to «observe» an empty timeline.
- Captcha solving adds up to `CAPTCHA_TIMEOUT` (150s) to a login, so the login
  timeouts are `max(120, CAPTCHA_TIMEOUT + 120)`: `x_login._LOGIN_TIMEOUT` (the old
  `loginx2026`/`x_login_new` copies were removed as unused on 2026-11-10). A fixed 120s
  kills the process mid-solve and reports a timeout that looks like a wrong password.
- `x_bridge._POST_TIMEOUT` (`CAPTCHA_TIMEOUT + 120`) applies to `/api/post*` only:
  the guard also runs **after** submit, and a solved captcha must not outlive the
  client timeout — a late success reported as failure is the mirror image of the
  phantom success above.
- API login returns `subtask_id: "ArkoseLogin"`. The token is submitted as
  `web_modal.completion_deeplink = "twitter://onboarding/web_modal/next_link?access_token=<token>"`
  (shape taken from the twscrape/tweety implementations, not guessed). X's login
  Arkose public key is `0152B4EB-D2DC-460A-89A1-629838B529C9` (signup:
  `2CB16598-CB82-4CF7-B332-5990DB66F3AB`); the `blob` is optional — take it from
  the subtask if X sends it. `captcha_solver.solve_x_login_captcha()` is the one
  entry point.
- YesCaptcha's changelog (2026-10-16) says the FunCaptcha **token** routes are not
  stable (`FunCaptchaTaskProxyless` fails and is refunded; `…M1` is the current
  one). So the order is: token first (2Captcha/CapMonster/Anti-Captcha often
  succeed), then `FunCaptchaClassification` (3 points, synchronous) + clicking the
  tile in the page. The emulator has no JS injection, so it only uses the
  classification + tap path (`j4.solve_captcha`).
- Measured with the owner's key (2026-10-21): `getBalance` 46,958 points;
  `ImageToTextTaskOcrBase` returned `ABCD5` exactly; `FunCaptchaClassification` on
  the docs' sample (`q62`, an **arrows** puzzle) returned `objects: [1]`.
- Arrows puzzles are therefore **skipped, not tapped**: the classification answers
  «which image», not «which cell», and the docs describe switching with the arrows
  — a 3×2 tile tap would be a wrong click that burns attempts. Only `Pick the …`
  6-tile grids use the tap path. Don't «fix» this by guessing an arrow count.
- **Cloudflare is a different animal** («Just a moment…» / «لحظة…» / «Performing
  security verification», Ray ID). Measured on 2026-10-21 with @emaad5079's valid
  cookies: `x.com/home` redirects to `/account/access` and stays challenged for 30s
  in both headless and visible Chrome, even with `--disable-blink-features=
  AutomationControlled` and `navigator.webdriver` hidden — i.e. it is IP/egress
  level, not a widget we can inject into. `detect()` now returns
  `kind: "cloudflare"`; the guard raises a message naming `CAPTCHA_PROXY` instead of
  silently passing (it used to return `None` and the caller then «observed» an empty
  timeline).
- Cloudflare solving is `CloudFlareTaskS3` (20 points) and **requires a public
  proxy** (`CAPTCHA_PROXY`); local/private addresses are rejected by the provider.
  `cf_clearance` is bound to the exit IP **and** the User-Agent, and YesCaptcha
  passes the check with desktop Chrome on **Linux**. So the returned cookies only
  help a context launched with the returned `user_agent` (and the same proxy).
- Pre-solving is implemented: `captcha_browser.new_context()` (wired in `x_post`,
  `x_actions`, `x_delete`, `x_follow`, `x_unfollow`, `x_profile`, `x_bookmark`, and
  the `playwright_x` reads) solves `CloudFlareTaskS3` **before** creating the
  context when `CAPTCHA_PROXY` is set, then creates it with the returned UA and
  injects `cf_clearance`; results are cached 45 min (`_CLEARANCE_CACHE`). The proxy
  must be **global at launch** (`launch_proxy_kwargs()`), not per-context:
  Playwright refuses a per-context proxy without a global one, and `cf_clearance`
  is IP-bound anyway — so every request has to leave through it.
  `CAPTCHA_CLOUDFLARE_PRESOLVE=0` disables the pre-solve.
  **Only an explicit `CAPTCHA_PROXY` (or `proxy=` argument) is pre-solved — never a
  rotation session** (since 2026-10-25). The rotation proxy used to flow into the same
  variable, so with a captcha key every new context paid 20 points and got YesCaptcha's
  **Linux** UA on a **Windows** Chrome (UA says Linux, `navigator.platform` and
  `sec-ch-ua-platform` say Windows — a detection signal on every page), while the Saudi
  exit shows no challenge at all. `verify_stealth.py` section 6 asserts both sides.
- Measured 2026-10-21 on @emaad5079 (valid `auth_token`+`ct0`): the real blocker was
  **not** a captcha. `api.x.com` GraphQL returned code 326 «this account is
  temporarily locked … log in to https://twitter.com to unlock», and every browser
  request bounced to `/account/access` (which Cloudflare fronts). So `detect()`
  reports `kind: "account_locked"` and the guard raises «الحساب مقفل مؤقتاً … افتحه
  من /account/access» before any paid call. **No captcha provider can unlock an
  account** — only the owner can, by logging in (which is where Arkose solving
  applies, if X asks for it).
- The image/OCR path (`solve_image`) is for X's own text captcha; the emulator
  cannot crop it from the WebView, so it only handles the Arkose grid.
- Never log a captcha key. Errors keep the provider code (`ERROR_…`, `HTTP_401`) so
  «wrong key» stays distinguishable from «wrong wiring».
- Verify: `.\venv\Scripts\python.exe verify_captcha.py` (offline, fake provider
  servers; `--live` checks balance + one OCR with a real key).

## IP rotation: one **verified Saudi** exit per employee session
- `app/core/proxy_rotation.py` — stdlib only, loaded **by path** from every process
  that needs it (same reason as `captcha_solver`: xsuite runs with `cwd=app/x`,
  `x_auth` as `python -m x_auth.login_sync`, loginx with `cwd=app/x/loginx`).
- Providers: `oxylabs` (default), `brightdata`, `decodo`, `iproyal`, `soax`, and
  `generic` via `PROXY_USERNAME_TEMPLATE`. The geo/session suffixes are **ours**,
  not the customer's: `PROXY_USERNAME` is the base only. Exact shapes are asserted
  in `verify_proxy_rotation.py` — change a template there first, then in code.
  Oxylabs uses **`cc-SA`** (not `country-sa`) and `sessid-…`, with a 10-minute
  default session, so a longer `PROXY_SESSION_TTL` must append `-sesstime-<min>`
  (max 1440) — otherwise the exit IP changes mid-session and `cf_clearance` dies.
  Bright Data/Decodo use `country-`/`session-`; IPRoyal uses underscores and
  `lifetime-`; SOAX uses `region-`/`sessionid-`.
- `PROXY_ROTATE=session` (default) derives the session id from
  `sha1(scope:bucket)` where `bucket = epoch // PROXY_SESSION_TTL`; `request` adds a
  `time_ns` **and a counter** (measured: `time_ns` alone repeated on Windows and two
  «different» sessions came out identical). Ids are 13 chars because Bright Data /
  Oxylabs cap session ids at 16.
- **The Saudi guarantee is runtime, not marketing**: `acquire()` sends a geo query
  *through the proxy itself* and rejects anything whose `countryCode != SA`, rotating
  to a new session up to `PROXY_MAX_TRIES`, then raising `NOT_SAUDI`. Never «trust»
  `PROXY_COUNTRY` alone; provider pools occasionally answer from a neighbour country.
  Results are cached for `PROXY_VERIFY_TTL` (15 min) so a cycle does not pay a geo
  call per action.
- Playwright needs a **global** proxy before a context may override it, so
  `launch_proxy_kwargs()` returns the placeholder `{"server": "http://per-context"}`
  when rotation is on, and `new_context(scope=...)` sets the session proxy. `scope`
  defaults to the cookie file stem = the account/employee. If the proxy cannot be
  acquired, `new_context` **raises** — running without it would leak the real IP and
  defeat the whole feature.
- The emulator path is different: Android's global proxy
  (`j4.set_android_proxy`) has no username/password fields, so it only works with a
  provider that whitelists our public IP; auth-based proxies are browser-only.
- Operational: rotating an account's IP on every request is *worse* for X trust than
  a stable IP per employee. Start at `PROXY_SESSION_TTL=900` and raise it if
  challenges appear. Per-account scope is the account label, so two accounts of the
  same employee get different IPs — that is intended.
- Measured live with the owner's Oxylabs sub-user (2026-10-22):
  `resi_xxx-cc-SA-city-riyadh-sessid-…` returns **407**; the same string with a
  **`customer-` prefix** returns SA/Riyadh (Saudinet/STC, then Zain). The code adds
  the prefix when missing. Two more real defects found the same way:
  (a) a password containing `+` is built as `%2B` in the URL and **must be
  unquoted** before handing it to Playwright, or every request is 407 — this bit
  both `proxy_rotation.playwright_proxy` and `captcha_browser._proxy_dict`;
  (b) Playwright's default headless UA contains `HeadlessChrome`, and **x.com
  answers 403** to it (same context with a real Chrome UA: 307 → login page).
  That UA is now set browser-wide from the real Chrome version (see «The X browser is
  Patchright + the installed Chrome»); the old hard-coded `DEFAULT_UA` is gone.
  With the Saudi proxy, public pages (`x.com/explore`, `/i/flow/login`) load with
  **no Cloudflare challenge at all**; only `/account/access` (the locked-account
  page) still shows it — so the CF problem was the egress IP, as suspected.
- Provider research (prices/coverage read from their own pages, 2026-10-22):
  Oxylabs 1,024,158 SA residential + Riyadh city + SA mobile ($8/$9 per GB);
  Bright Data 416,641 SA IPs, city/ZIP targeting, ISP static 10 IPs $18/mo, $8/GB
  (−50% promo); Decodo $2–3.75/GB with city/ZIP targeting (verify SA in dashboard);
  IPRoyal/ProxyEmpire list SA cities and mobile on stc/Mobily/Zain. IP counts are
  provider claims — the runtime geo check is what actually enforces «Saudi».
- Test: `.\venv\Scripts\python.exe verify_proxy_rotation.py` (35 checks, a local fake
  proxy answers geo and records the usernames, so the provider templates are verified
  without an account).

## Final acceptance campaign (2026-12-06) — docs/acceptance/
- Criteria are fixed BEFORE measuring: `ACCEPTANCE_CRITERIA.md`.
- Results: `ACCEPTANCE_REPORT.md` (Go/No-Go). Also `CAPACITY_REPORT.md`, `ARCHITECTURE.md`, `RISKS.md`, and
  `PRODUCTION_DEPLOY_PLAN.md` (not executed).
- Full suite: `scripts/run_verify.py` (45 files). The first run was 38/45; after fixes all pass. Real bugs it found:
  - `_release_seat` double release hung x_control for 920 s.
  - The Graphiti digest file was shared across graph DBs in one folder.
  - `tool_use` assumed `cfg` is a dict.
  - The coordinator gateway wrapper hid client attributes.
- CloakBrowser now runs on this Windows machine, so it is the default engine here. `verify_stealth` pins Patchright,
  and `browser_load_test` defaults to Patchright.
- Capacity tool: `scripts/aeos_capacity.py`. It runs on the real queue, PG and gateway, with simulated LLM/browser
  latency from live baselines; there is also a soak mode.
  - With `AEOS_LLM_MAX_CONCURRENCY=4` (the default), throughput is ≈ 25 cycles/min per worker process.
  - At 200 concurrent cycles in one process: 0 lost/dup/errors, p95 46 s, DB pool 30 saturated.
  - Scale with ~50 cycles per worker process.

## Frontend operations UX (P1-14, 2026-12-06)
- Approvals screen (`ApprovalsDrawer.jsx`, user menu «الموافقات», event `mwj:open_approvals`).
  - Data: `GET /api/agent-security/approvals/pending` returns the exact preview (agent, action, arguments) plus expiry.
    The ledger TTL is 600 s, and the screen shows a countdown.
  - Approve sends the request digest; if what would run changed, the server refuses.
  - Reject: `POST …/reject` (new `ledger.reject`) deletes the grant and audits `rejected`.
  - History: `GET …/approvals/history`, read from the audit chain; owner-only.
- Usage drawer (`UsageDrawer.jsx`, «الاستخدام والتكلفة»): 24 h calls/tokens/actual vs estimated cost, daily budget
  bars, concurrency limits, per-model table for admins. A non-admin `/api/aeos/llm-usage` now includes `limits` and
  their own tenant spend.
- Execution log:
  - New `waiting` status; the failure reason is shown as «السبب».
  - Campaign steps render as a list with per-account status, a link to the post, and the step error.
  - Safe actions:
    - retry a FAILED/TIMED_OUT step;
    - retry an UNKNOWN step only after the owner confirms the post did not land (`verified_not_posted`);
    - cancel a running campaign;
    - compensate a finished campaign with posts (each delete still goes through approvals).
  - The workflow mirror state now carries step `id`/`error`/`attempts`.
- `ui/SideDrawer.jsx`: role=dialog + aria-label, focus moves in on open and is restored on close, Esc closes.
  Opens from the right (RTL).
- The reconnect notice already existed in `MessageInput`. Messages are queued in the outbox and replayed by seq.
- `verify_frontend_ops.py`:
  - API part: approvals, isolation, history, workflow state, non-admin usage.
  - Real browser part: an isolated backend (:8123, api role, temp DB, throw-away keys) + Vite (:3123).
    It checks RTL, the dialog role and focus, reject + history, Esc, usage limits, campaign links/reasons/retry/
    compensate, that every visible button has a name, and backend kill → notice → auto-reconnect.
  - Needs node and Chrome (it falls back to the installed Chrome channel). It is not in CI yet.

## CI/CD, backup/restore, staging, chaos (P1-13, 2026-12-06)
- `.github/workflows/ci.yml`: actions are pinned to commit SHAs and tools to exact versions (7-day rule).
  `actionlint` passes. Jobs:
  - lint: ruff E9/F63/F7/F82, compileall, `scripts/check_pins.py`, shellcheck, compose config, promtool.
  - secrets: gitleaks on the working tree, with reviewed allowlists in `.gitleaks.toml`.
  - deps: pip-audit against `ci/pip-audit-baseline.txt`, plus npm audit critical.
  - test: PG 18.7/Redis/Qdrant services; alembic up → down -1 → up; `verify_database`; 24 verify suites via
    `run_verify.py`; Chromium installed for the browser pool.
  - frontend build.
  - images: docker build, Trivy (fixable CRITICAL fails), SPDX SBOM.
  - e2e (main only): full compose with `scripts/ci_env.py` throw-away secrets → `staging_smoke.py` → `load_smoke.py`
    → `chaos.sh` → backup + `restore_drill.sh`.
- First ruff gate found a dead block after `return` in X Suite `/api/share`, using an undefined variable (removed),
  a lambda capturing an exception variable (`durable_workers`) and a missing `Dict` import.
- pip-audit found 117 known vulnerabilities in 7 packages.
  - Patch upgrades applied: cryptography 46.0.7, pillow 12.3.0, protobuf 5.29.6, flask-cors 4.0.2.
  - The 56 remaining IDs need major upgrades (Pillow 13, cryptography ≥48, Starlette 1.x via FastAPI,
    Flask-CORS 6) or have no fix (python-jose, ecdsa). They are listed with reasons in the baseline; a NEW id fails CI.
    Remove baseline lines as upgrades land.
- Backup v2 (`scripts/backup.sh`):
  - Optional AES-256-CBC+PBKDF2 (600k) encryption with `BACKUP_PASSPHRASE[_FILE]`.
  - `manifest.json`: sha256 per file, alembic head, commit, row counts via `to_regclass` (an old schema doesn't fail).
  - `--with-qdrant` snapshot, `BACKUP_KEEP` retention.
  - Volumes are mounted BY NAME from whichever service owns them (`vol()`). Since P0-7 the X cookies volume is on
    browser/worker, not backend, so the old `--volumes-from backend` failed on the most sensitive data.
- `restore.sh`: verifies checksums before touching anything, decrypts to a temp dir, stops ALL roles (backend,
  worker, scheduler, browser, identity), reconciles the memory index, and supports `--yes` for drills.
- `restore_drill.sh`: real restore into a disposable PostgreSQL; head/row counts/schemas/archives/env keys
  compared with the manifest; JSON timings = RTO evidence.
- `.sh` files are LF (`.gitattributes`). The write tool saves CRLF on Windows: `sed -i 's/
$//'` before running
  locally. On Windows `python3` is the Store alias: the scripts pick a working interpreter and `cygpath` paths.
- nginx now re-resolves `backend` every 10 s (`resolver 127.0.0.11`, `proxy_pass $backend_upstream`).
  - Measured: after a full restore another role took backend's old IP and `/api/auth/login` returned 404 until
    nginx restarted.
  - Same root cause as the old staging 502 after recreating backend.
- Identity role without an OpenRouter key is "ready + disabled" (`SR.mark_disabled`, shown in `/health/ready`).
  It used to stay unhealthy forever, so `compose up --wait` failed in CI/staging.
- Feature flags (`app/core/feature_flags.py`, `GET/PUT /api/aeos/flags`, admin, audited).
  - Resolution order: PG override → `FEATURE_<NAME>` → legacy alias (`BROWSER_POOL`) → default. Sticky percentage
    rollout per user.
  - Wired into the browser pool, LLM task routing and fallback models.
- Measured on a full isolated stack (all 5 roles + PG/Redis/Neo4j/Qdrant/caddy/nginx, 2026-12-06):
  - Smoke OK (login, WS auth, ordered replay); load smoke 257 req/s, p95 0.17 s, 0 errors.
  - chaos.sh: all 5 scenarios passed.
  - Encrypted backup with Neo4j 21 s; drill 16 s; real `restore.sh` 17–18 s, then login works without touching nginx.
- Docs: `docs/operations/` RUNBOOK, RELEASE_CHECKLIST, STAGING, RPO_RTO (targets PROPOSED; the owner must agree).
  Tests: `verify_release.py`.

## Observability and operations (P1-12, 2026-12-06) — `app/core/observability.py`
- Correlation:
  - `OBS.bind()` / `OBS.span()` put cycle_id/workflow_id/agent_id/user_id/task_id/job_id in a ContextVar.
  - Every log line carries them plus `trace_id` (format: `[trace=… cycle=… wf=… agent=… user=…]`).
  - Spans:
    - HTTP: middleware, which also returns `X-Trace-Id`.
    - Cycle: `manager._run_cycle_locked`, with cycle/agent/user/workflow/job.
    - Each phase (`cycle.py`), `llm.chat`, and `adapter.<name>.<op>`.
  - Use `OBS.span` for new long operations; do not invent other id fields.
- Export:
  - OTLP/HTTP only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (parent-based sampling `OTEL_TRACES_SAMPLER_ARG`,
    default 0.2).
  - A local ring of the last 2000 spans always feeds `GET /api/aeos/traces` and diagnosis.
- Logs:
  - `RedactFilter` strips bearer/JWT/sk-/cb_/gh*_ keys, `auth_token`/`ct0`/password/secret/cookie values,
    `scheme://user:pass@` (any scheme; the first version only covered http and leaked a `postgresql://` password
    in its own test), and Telegram bot tokens. It applies to message, args and tracebacks.
  - `SampleFilter`: ≤ `LOG_SAMPLE_PER_MINUTE` (60) identical INFO templates per logger per minute; warnings and
    errors are never sampled.
  - Retention = compose json-file 20 MB × 5 per service. Diagnostics endpoints are admin-only;
    `/diagnose` is owner-scoped for non-admins.
- `/metrics` (Prometheus):
  - Histograms: `moj_http_request_seconds{route,method,status}` (route TEMPLATE, never the raw path),
    `moj_phase_seconds{phase,outcome}`, `moj_llm_call_seconds{model,status}`.
  - Gauges from `ops_snapshot()`: queue by state, queue lag, stale leases, DLQ jobs, failed checkpoints 24 h,
    memory_index/graph_ingest backlog, live instances by role, workflows, LLM 1 h tokens/cost/error rate,
    DB pool, bulkheads, browser pool, Redis/Neo4j/Qdrant up, realtime lag/dead, open breakers, HTTP 5 m p95/p99/error rate.
  - Auth: `METRICS_TOKEN` (bearer) if set, else loopback/private clients only. Non-API roles expose `/metrics` too.
    nginx/Caddy do not proxy it.
- Alerts:
  - `OBS.RULES` (in-process, shown by `GET /api/aeos/ops`) and `deploy/prometheus/alerts.yml` (23 rules,
    `promtool check rules` passes) are kept in parity; `verify_observability.py` checks it.
  - The worker role is `workers` (plural): `NoWorkers` first fired on the healthy live system because it looked for
    `worker`.
- Optional stack: `docker compose --profile observability up -d` starts Prometheus v3.16.0 and Grafana 13.3.2.
  - Grafana is on `127.0.0.1:${GRAFANA_LOCAL_PORT:-3001}`.
  - It refuses to start without `GRAFANA_ADMIN_PASSWORD`, via an entrypoint guard. Do NOT use `${…:?}` there:
    compose interpolates it even when the profile is off, which broke the default `config`.
  - Dashboard: `deploy/grafana/dashboards/moj-operations.json`.
  - Prometheus reads `deploy/prometheus/metrics_token` (gitignored; same value as `METRICS_TOKEN`, may be empty).
- Diagnosis: `GET /api/aeos/diagnose/{ref}`. `ref` can be a task, workflow/correlation, job or cycle id. The
  timeline covers task → workflow + steps → jobs → X action journal → LLM calls → realtime notifications → spans.
- Tests: `verify_observability.py`.

## Adapter contracts for integrations (P1-11, 2026-12-01) — `app/core/adapters.py`
- Every external integration declares a versioned `AdapterSpec`: typed ops with input/output schema (JSON-schema
  subset), effect (`read`/`external_write`), `idempotent`, approval policy, timeout, rate/min, capabilities, health,
  and the provider terms it must respect. Registered: `x` (X Suite writes), `telegram` (send_message), `webhook`
  (n8n post), `mcp` (call). Report: `GET /api/aeos/adapters` (admin) = versions, ops, health, breakers (one per
  MCP server too), counters, last dead letters.
- Wiring:
  - X: the 10 X Suite write functions in `x_bridge` carry `@adapters.contract("x", op)`.
    - An input outside the contract returns `{"success": False}` and never reaches X Suite.
    - An X Suite answer without `success` raises `AdapterContractError` (its API changed).
    - X idempotency stays the action journal; approval stays the security gateway.
  - Telegram: `_send_message` uses `adapters.invoke` with a pooled HTTP session and receipt key
    `reply:<integration>:<update_id>`, so a re-delivered update never sends the reply twice. A 4xx is
    `AdapterRejected`.
  - MCP: `MCPRegistry.call` runs inside `adapters.track("mcp", …, guard_key="mcp:<server>")`. A crashing server
    trips only its own breaker and gets a clear message; unsuccessful responses are dead-lettered.
  - n8n webhook: `track("webhook", "post")`; a 4xx is rejected (not a breaker failure).
- `invoke` rules:
  - Reads retry with backoff; external writes NEVER retry.
  - Receipts in `shared_state` `adapter_receipt` (7 d): SUCCEEDED/PARTIAL returns the stored result;
    IN_PROGRESS/UNKNOWN refuses (`AdapterDuplicate`, verify first); FAILED (definite reject) may run again.
  - A write that raised is UNKNOWN.
  - Approval `explicit` needs `approved=True`; `security_gateway` ops are gated upstream;
    `owner_configured` = the owner set up the integration and its recipient.
  - Dead letters: `adapter_dlq` (14 d), with token/password/secret/cookie/key fields redacted.
- Tests: `verify_adapters.py`.

## LLM gateway and FinOps (P1-10, 2026-12-01, schema 0012_llm_usage) — `app/core/llm_gateway.py`
- `resolve_llm()` still decides WHICH endpoint/key. `llm_gateway.chat(endpoint, messages, task=…)` decides HOW.
  Every chat call goes through it:
  - `OpenAICompatibleLLMProvider` (all cycle phases)
  - the coordinator's tool loop (`orchestrator._GatewayClient`)
  - `stock_media`, `visual_director`, `ai_service`
- NEVER call `client.chat.completions.create` directly in new code.
- Not yet through it: the identity child process (`app/identity/services/gemini_service.py`, separate process,
  requests) and the provider key probe in `llm_catalog.test`.
- `llm_usage` ledger: one row per attempt.
  - Contents: tokens, estimated cost (catalog price or `LLM_PRICE_IN/OUT_PER_M`), actual cost (OpenRouter
    `usage.cost`, requested via `extra_body.usage.include`), latency, status (ok/empty/error/rate_limited/
    budget/cached), attempts, fallback_from, user/agent/cycle/task.
  - Agent/cycle come from `llm_gateway.CALLER`, set by `manager._run_cycle_locked`; user comes from `LLM_OWNER`.
- Daily budgets: `LLM_BUDGET_{GLOBAL,TENANT,AGENT}_DAILY_{USD,TOKENS}`, summed from the ledger, so all processes
  share them.
  - The check happens before the call, so the call that crosses the line completes.
  - `LLMBudgetExceeded` is a `BudgetExceeded` and propagates from the provider; other provider errors still
    return "" as before.
  - The per-cycle budget is unchanged (`runtime/budget.py`).
- Per-process limits: `LLM_RPM`/`LLM_TPM`/`LLM_TENANT_RPM` raise `LLMRateLimited` after `LLM_RATE_WAIT_SECONDS`.
  Concurrency stays the `llm` bulkhead.
- Routing and caps:
  - `LLM_ROUTE_<TASK>` re-routes only the SYSTEM default model, never a user/employee choice.
  - `LLM_FALLBACK_MODELS` is the fallback chain.
  - Breaker per provider/model: `LLM_BREAKER_FAILURES` 5, `LLM_BREAKER_OPEN_SECONDS` 30, then one half-open trial.
  - Retries only on 429/5xx/408/timeouts, with backoff + jitter + Retry-After (`LLM_MAX_RETRIES` 2).
  - `idempotent=False` never retries or falls back.
  - `LLM_TIMEOUT_SECONDS` 60 and `LLM_MAX_OUTPUT_TOKENS` 4096 apply to every call.
- Cache: opt-in (`cache_ttl`), temperature 0 only, keyed by user (never shared across tenants).
- Report: `GET /api/aeos/llm-usage?hours=24` — by model/agent/tenant/task, p50/p95 latency, error/empty rate,
  breakers, today's spend vs budgets. Admin sees all; a user sees only their own.
- Verified:
  - `verify_llm_gateway.py` (fake provider, real PG ledger) passes.
  - One real OpenRouter call through the gateway: 13+5 tokens, actual $0.0000322 vs estimated $0.000028,
    1.86 s, on `openai/gpt-5.4-mini`.

## Realtime events and Redis (P1-9, 2026-12-01)
- The distributed event bus is PostgreSQL, not Redis Pub/Sub: replayable events (`assistant_message`, `error`)
  and anything over 7 KB go to `realtime_outbox` (per-user seq under an advisory lock = commit order).
  Small ephemeral events (`typing`, `task_update`) travel inline on `NOTIFY moj_realtime` and are never stored.
  Never put work or must-not-lose events on an ephemeral path.
  - Every API replica runs one `Listener` (LISTEN connection). The browser dedups by seq (`seenSeqRef`) and sends
    `resume since=lastSeq` after reconnect. The listener calls `on_gap` after its own reconnect.
- Measured by `verify_realtime.py`:
  - Two replicas each got all 200 events, in seq order, no duplicates.
  - 4 concurrent producers kept commit order.
  - Killing both LISTEN backends mid-stream: reconnect, `on_gap` fired, all 30 events published during the cut
    replayable in order.
- Monitoring `GET /api/aeos/realtime` (admin):
  - Outbox rows/max seq/oldest/retention (`REALTIME_OUTBOX_RETENTION_HOURS`, 48).
  - Per listener: lag p50/p95/p99 (publish → local delivery), `behind_seq`, reconnects, dead letters
    (failed deliveries, bounded 200; replayable by seq).
  - Redis health.
- Redis is a CACHE ONLY. It holds the session mirror and the revocation mirror, all with TTL.
  - Compose: `volatile-lru` (it was `allkeys-lru`, which could evict anything), `REDIS_MAXMEMORY` (256mb),
    AOF `everysec` + RDB `save 900 1`.
  - `RedisClient` used to give up for the life of the process after one failed connect. It now retries after
    `REDIS_RETRY_SECONDS` (15). `mark_down()` after an operation error keeps requests from paying a 1 s timeout
    each during an outage.
- Token revocations are authoritative in PostgreSQL `shared_state` (`auth_revoked_token` with TTL, `auth_revoked_user`).
  - The local JSON file is now a fallback and migration path only: two replicas rewriting it could lose each
    other's entries.
  - Verified: still revoked after Redis FLUSHALL and with Redis stopped; another replica with no file state sees
    it; the Redis client reconnects after Redis restarts.

## Browser pool (P0-8, 2026-12-01): reused browsers, one context per task — `app/core/browser_pool.py`
- Every X browser task (`sync_bridge.run_sync` → all `@sync_safe` X functions, and `playwright_x` reads via `_failover`)
  runs on a pool worker thread. Each worker owns ONE Playwright driver + ONE browser process, reused across tasks.
  - Inside a task, `captcha_browser.sync_playwright()`/`launch_browser()` return the worker's driver/browser
    (`PooledBrowser`); its `close()` closes only that task's contexts. The X modules did not change.
  - Isolation is the context: each task's context has its own cookies/storage, and all are closed when it ends.
  - Sync Playwright is thread-bound: never hand a pooled browser to another thread. A nested X call on a worker runs inline.
- Limits (env, all in `.env.docker.example`): `BROWSER_POOL_SIZE` (2; capped to `CLOAKBROWSER_MAX_SESSIONS` with cloak),
  task timeout, queue wait (`PoolSaturated`), max pages per context, max lifetime/tasks per browser, idle close,
  max RSS/FDs per worker. CPU/RAM are compose limits; the browser container has `nofile` 65536.
  - Task timeout kills that worker's browser processes (psutil) so the stuck task fails on its own thread.
  - Crashed/disconnected browsers are recycled before the next task. Affinity prefers the worker that served the
    same cookie file if it is idle.
- The old `x_bridge.browser_lock` (one browser per process) is only used with `BROWSER_POOL=0`. With the pool,
  backend → X Suite browser requests go through the `browser` bulkhead.
- Process attribution: a worker's browsers are the direct children of ITS driver process (driver starts serialized).
  The first version diffed process trees during concurrent launches: it counted other workers' Chromes
  (37 GB «RSS» on a 31 GB box), recycled every browser for «memory», and reuse never happened.
- Metrics: `GET /api/aeos/browser-pool` (admin; X Suite pool via `/api/browser-pool` + local pool) — active
  browsers/contexts, RSS, FDs, crash rate, p50/p95 of nav/task/launch/queue, recycle reasons.
- Egress stays `app/aeos/security/browser.restrict`: https only, x.com/twitter.com/twimg.com hosts only, no userinfo,
  port 443, 4096 requests per context, downloads off, service workers blocked. Cookies stay Fernet-sealed
  and bound to the account name (`sealed.load_browser_state`).
- Measured 2026-12-01 on this node (24 CPU, 31 GB, Patchright Chrome, local 200 KB page, 5 navs/task), with
  `scripts/browser_load_test.py`:

  | N | wave 1 (launch) | wave 2 (reuse) | nav p95 | RSS peak | errors |
  |---|---|---|---|---|---|
  | 10 | 10.8 s | 1.1 s | 0.25 s | 6.8 GB | 0 |
  | 20 | 24.0 s | 3.2 s | 0.77 s | 14.0 GB | 0 |
  | 40 | 55.2 s | 9.8 s | 1.67 s | 25.7 GB | 0 |

  That is ≈650–700 MB per session, so memory is the limit, not CPU. Real X pages are heavier.
  An 8 vCPU / 16 GB VPS should not be planned beyond ~15 sessions without measuring.
  Tests: `verify_browser_pool.py`.

## CloakBrowser is the default X browser where it runs (2026-12-01)
- `stealth_browser.engine()` order: `cloak` (CloakBrowser 0.7.3, Chromium 158 with C++ fingerprint patches) → `patchright` → `playwright`.
  - `cloak` needs `CLOAKBROWSER_LICENSE_KEY` (in `.env`, never committed) AND the binary must pass a `chrome --version` probe.
    The probe runs once per process BEFORE `sync_playwright()` picks a driver.
  - `X_BROWSER_ENGINE=patchright|playwright` forces an engine.
  - Every X module keeps calling `launch(p, headless, proxy=...)`. For cloak, the launcher uses `cloakbrowser.build_launch_options()` on the
    plain Playwright driver, strips the wrapper's `--no-sandbox` when not root (`chromium_sandbox=True`), and leaves UA and screen untouched
    (`context_options` returns early).
- Free key = ONE concurrent session. `_acquire_seat` takes a file lock in `data/cloakbrowser_sessions/` (shared by the browser and worker
  containers), waits up to `CLOAKBROWSER_SEAT_WAIT_SECONDS` (900) and frees the seat on close/disconnect or process death.
  Set `CLOAKBROWSER_MAX_SESSIONS` with a paid plan.
- The local seat frees the moment a browser closes, but CloakBrowser's license server keeps counting a closed or
  crashed session for up to 4 min. The next launch then dies with exit code 76 («session limit reached», surfacing as
  «Target page, context or browser has been closed»).
  - Measured on prod 2026-12-21: applying an identity failed instantly this way.
  - `_launch_cloak` now keeps the local seat and retries every `CLOAKBROWSER_LIMIT_RETRY_INTERVAL` (20 s) for up to
    `CLOAKBROWSER_LIMIT_RETRY_SECONDS` (300 s). Then it raises `SESSION_LIMIT_MESSAGE` (contains «مشغولة», so
    `launch()` re-raises instead of marking cloak broken).
  - Other exit codes are not retried.
- Measured, Linux container (non-root, our seccomp, cap_drop ALL + SYS_CHROOT) through our launcher:
  webdriver false, sannysoft 0 failed, deviceandbrowserinfo «human», CreepJS 0% headless / 0% stealth, x.com/explore 200.
- THIS Windows machine: the binary dies instantly (0xC0E90002, even `--version`) — Kaspersky Endpoint Security is the suspect.
  The probe falls back to Patchright + Chrome, and `verify_stealth.py` passes. To use it locally, exclude `%USERPROFILE%\.cloakbrowser` in Kaspersky.
- Compose: `CLOAKBROWSER_CACHE_DIR=/app/data/cloakbrowser` (the 526 MB binary on the shared volume) and `CLOAKBROWSER_AUTO_UPDATE=false`.
  The binary downloads on first launch with the key. Windows fonts are not installed in the image (warning only).

## The X browser is Patchright + the installed Chrome — one launcher, no automation traces
- Every X browser (`x_post/x_actions/x_delete/x_follow/x_unfollow/x_profile/x_bookmark` and
  the `playwright_x` reads) comes from `app/core/stealth_browser.py` via
  `captcha_browser.launch_browser(p, headless)` (= `x_captcha.launch_browser`), inside
  `with sync_playwright()` from the same module. Never `p.chromium.launch(...)` or
  `from playwright.sync_api import sync_playwright` in an X path: `verify_stealth.py` §1 fails.
- Measured before (2026-10-25, Chrome 155, Playwright 1.46): deviceandbrowserinfo.com
  «You are a bot!» (`hasWebdriverTrue`, `isAutomatedWithCDP`, `isAutomatedWithCDPInWebWorker`),
  sannysoft «WebDriver present», CreepJS 67% headless with `HeadlessChrome/155` leaking from the
  workers; the UA header said Chrome/142 (post/delete: Chrome/120) while `sec-ch-ua` said 155;
  post/delete ran with `--disable-web-security` (no same-origin policy in a browser holding the
  account cookies) and `--no-sandbox`. After (Patchright 1.64.1 + installed Chrome, headless):
  «You are human!» with no flag, sannysoft all passed, CreepJS 0% headless / 0% stealth (its
  «31% like headless» is identical for a real headful Chrome on this machine), x.com/explore 200
  through the Saudi proxy, @nxjrjrjdj home + profile read with its cookies.
- Why Patchright, not Camoufox: same API (every live-verified flow — Lexical composer, uploads,
  crop dialog, GraphQL response checks — keeps working), drives the real auto-updated Chrome
  (genuine TLS/JA4 and client hints), and patches the CDP `Runtime.enable` leak and the
  automation flags. Camoufox is a Firefox fork with injected fingerprints whose README still says
  it "may not be suitable for stable production use"; every Chrome-verified flow would need
  re-verification.
- UA: headless gets `--user-agent` built from the real `browser.version` (reduced
  `Chrome/<major>.0.0.0`, frozen OS token). A context `user_agent` does NOT reach (Shared)Workers
  or the service worker — exactly where CreepJS found `HeadlessChrome`. The version is probed once
  per process; a launch whose major differs (Chrome auto-updated) relaunches with the right UA.
  Headful keeps the native UA. `context_options()` adds no UA for these browsers, plus a `screen`
  larger than the viewport (Playwright makes screen == viewport, a headless tell). Never
  hard-code a UA again (an HTTP client using curl_cffi `impersonate=chromeNNN`, like `x_auth`,
  is different: its UA must match its impersonated version).
- Flags: only `--disable-dev-shm-usage` (Linux) and `--no-sandbox` (Linux as root = Docker);
  Patchright adds `--disable-blink-features=AutomationControlled` and drops `--enable-automation`
  itself. No `--disable-web-security`, no `--no-sandbox` on Windows, no `--disable-gpu`
  (software WebGL «Microsoft Basic Render Driver» = VM/headless signal).
- Patchright runs `evaluate` in an isolated world: DOM reads (every scraper JS here) work
  unchanged, page globals are invisible. Anything that must call page JS (captcha callbacks,
  `___grecaptcha_cfg`, `window[cb]`) goes through `stealth_browser.main_world_evaluate` (it
  checks the signature, so plain-Playwright test pages still work). `page.on("console")` does not
  fire in Patchright (Console domain disabled) — don't build on it.
- `stealth_browser.goto()` retries a navigation ONCE on a transient network error
  (`ERR_CONNECTION_CLOSED/RESET`, tunnel/proxy failures). The reported
  `read_timeline/read_my_posts … ERR_CONNECTION_CLOSED` was a dropped residential tunnel, not
  detection: the same path then loaded home + profile 4/4 times, urllib through the same proxy
  got 200, and X answers a detected fingerprint with 403 (`ERR_HTTP_RESPONSE_CODE_FAILURE`).
  Timeouts, 403 and everything else still raise.
- `X_BROWSER_ENGINE=playwright` forces plain Playwright (diagnostics); a missing patchright warns
  once and falls back (with `AutomationControlled` + `ignore_default_args=--enable-automation`).
  `XSUITE_CHROME_CHANNEL` still picks the channel (`chromium` = bundled build, which needs
  `patchright install chromium`; Docker installs it).
- Deps: `patchright==1.64.1` + `playwright==1.64.0` with `pyee==14.0.0`/`greenlet==3.5.6`
  (1.46 pinned pyee 11 / greenlet 3.0.3 — incompatible). After `pip install`, check
  `site-packages/{patchright,playwright}/driver/node.exe` and `greenlet/_greenlet*.pyd` exist: one
  install in the OneDrive venv silently left both drivers without `node.exe`
  (`FileNotFoundError [WinError 2]`) and greenlet without its `.pyd`;
  `pip install --force-reinstall --no-deps <pkg>` fixed it. Never upgrade the venv under a running
  app (the live xsuite had 1.46 in memory and the 1.64 driver on disk) — upgrade right before the
  restart.
- **Kaspersky Endpoint Security (installed on the owner's machine) removed the drivers once**
  (2026-10-25): right after `pip install`, its log (`Kaspersky Endpoint Security`, event 4662,
  behavior-detection bases) showed the pip command, and both `driver/node.exe` + `driver/package/
  cli.js` (+ ~50 package files) vanished from the venv the app runs from — every X read then died
  with `FileNotFoundError [WinError 2]` at `sync_playwright()`, while the same files in the OneDrive
  venv survived (so it was not an install bug). Fix without a reinstall: copy `driver/` from a
  healthy venv of the same version (robocopy /E); the files survived the next live runs. `engine()`
  now also falls back to plain Playwright (with a warning) when the Patchright driver is missing,
  and the launch error names the reinstall command. If it recurs, the owner must exclude the venv
  (or `…\site-packages\patchright\driver`) from Kaspersky — do not try to disable the AV.
- Test: `.\venv\Scripts\python.exe verify_stealth.py` (offline: static rules, engine, a probe page
  served by `route` + Worker/SharedWorker, captcha main-world injection, goto retry,
  context/presolve rules); `--live` adds deviceandbrowserinfo/sannysoft/CreepJS and x.com through
  the Saudi proxy; `--account <label|cookies.json>` reads home + profile with that account's
  cookies (read-only).

## Backend "hangs" are usually a zombie reloader, not a blocked event loop
- Symptom: port 8000 accepts TCP but answers nothing (even `/api/aeos/health`),
  the UI shows no employees and no conversations, and vite floods with
  `ws proxy error: read ECONNRESET`.
- Cause: uvicorn's `--reload` supervisor OWNS the listening socket. If the worker
  process dies (Ctrl+C hitting only the child, a crash mid-reload) the supervisor
  keeps listening forever with nothing behind it. A new `run.py` then cannot bind.
- `run.py::_free_port()` now clears the port before binding (same trick x_bridge
  uses for 5789). `RELOAD=0` runs a single process with no supervisor, and
  `PORT=8010` runs a throwaway instance — **use a separate PORT when testing so
  you never kill the user's running app** (I did this once; don't repeat it).
- `run.py::_run_with_self_healing_reload` replaces the stock reloader: it checks
  worker liveness on every watch-loop wakeup (~10s) and respawns a worker that
  died unexpectedly (e.g. a Kuzu segfault), instead of holding the port as a
  zombie. Ctrl+C is still clean (`should_exit` guard + 0.5s grace) and a
  crash-at-startup loop is throttled to one respawn per 5s. Verified by killing
  the worker of a dummy app on PORT=8010 and watching it revive.
- Diagnose with py-spy, not guesswork: `venv\Scripts\py-spy.exe dump --pid <pid>`.
  A stack in `watchfiles/main.py` + `basereload.py` and NO child process means
  exactly this zombie state.
- A 45s `search_tweets` timeout does NOT block HTTP: cycles run in worker threads
  (verified — `/api/conversations/` kept returning 200 during one).

## WebSocket drops: the browser cannot see protocol-level pongs
- uvicorn pings every 20s (`ws_ping_interval`), which keeps idle sockets alive,
  but the browser API exposes no pong. So after an abrupt backend death the
  client keeps `readyState === OPEN` and silently receives nothing forever.
- Fixed with an app-level heartbeat: the client sends `{"type":"ping"}` every 25s
  and the `/ws/chat` handler replies `{"type":"pong"}`. That reply MUST be handled
  before the chat-message path, or a ping is treated as an empty user message and
  wakes the agent.
- The client also force-reconnects after 70s of inbound silence, uses exponential
  backoff (1→15s, was a flat 3s that hammered a restarting backend), and
  reconnects immediately on `online` / `visibilitychange`.
- `ECONNRESET` in the vite proxy is the normal signature of a backend restart or a
  page refresh (all sockets reset at once — you will see a burst with identical
  timestamps). It is logged as one quiet line so real errors stay visible.

## Checkpoints on disconnect / restart (since 2026-11-10, owner decision: notify + manual resume)
- Before this, a socket drop mid-task lost the reply on screen. The reply was saved in the conversation,
  but `send_json` failed on the dead socket and the new socket never got it. A backend restart lost the
  task entirely, with no notice and no record of what had already happened on X.
- `app/services/task_checkpoints.py` has two DB tables (`create_all`, no migration):
  - `task_checkpoints`: one row per chat request (`kind=chat`, id = the browser's `task_id`) and per
    employee cycle (`cycle_<cycle_id>`). Status is running → succeeded/failed, or interrupted → resumed/cancelled.
  - `realtime_outbox`: every `assistant_message`/`error` pushed to a user, with a monotonic `seq`
    (SQLite AUTOINCREMENT), kept 48 h.
- Chat: the browser sends `task_id` with every message and keeps it in a localStorage outbox until a
  `task_update` acks it. A resent `task_id` is NOT executed twice (`duplicate: true`). While a task is
  running, `_CURRENT_TASK` tags replies with `task_id`/`session_id`. If the socket died, the reply goes
  to the user's OTHER sockets (the one that reconnected) instead of raising.
- After `auth_ok` the client sends `{"type":"resume","since":<last seq or null>}`. The server replays
  the outbox after `since` (`replayed: true`, deduped client-side by seq), then sends `tasks_snapshot`.
  `since: null` = fresh page: snapshot only, because the history is loaded from the conversation.
- Boot: `mark_interrupted_on_boot()` runs BEFORE `get_platform().start()`. Running it after would mark a
  cycle that just started as interrupted. `_announce_interrupted` then posts a notice into each
  task's conversation (cycles via `notify_owner`). Nothing auto-resumes: part of the task may have
  already run on X.
- Resume (`resume_task` / `dismiss_task` over WS, buttons in `TaskActivityPanel`) uses `claim_resume`,
  which is atomic (two clicks or two tabs never run it twice) and checks ownership.
  - Chat tasks re-run with their original text and context.
  - Cycles: `AEOSPlatform.resume_cycle` replays the same event with `source="resume:<id>"`. It does NOT
    use the payload, because the payload is printed into the planning prompt.
- Cycle checkpoints: `CognitiveCycle` calls `context.checkpoint("phase", …)` after every phase. On
  success, `ExecutePhase` immediately records `resume_key(capability, target)`. Publishing is ONE key,
  `publish`, because content is regenerated on resume, so a text match would never dedupe it.
  - On resume those keys are skipped («نُفّذ قبل انقطاع الدورة السابقة»), and the prior actions are
    added to today's budgets via `count_success`, because the cut cycle never reached `_persist`.
  - The task is finished AFTER `_persist`, not before.
  - If the resume is skipped (paused or busy), the task returns to `interrupted` and the owner is told why.
- `broadcast_to_user` used to fall back to EVERY open connection when the owner was offline, which pushed
  one user's employee reports to other users. Removed: the outbox delivers them when the owner reconnects.
- File uploads (cookies/CSV) are never checkpointed: their content would land in the DB.
- Owner orders (`employee_mission.dispatch_directed`) get an `order_<emp>_<hex>` checkpoint BEFORE
  research and the busy-wait (up to 8×20 s). Before this, a restart during the wait lost the order
  silently. The cycle is linked through `Event.source` (`order:<id>;resume:<id>`), never through the
  payload, because the payload is printed into the planning prompt.
  - When the cycle starts, its checkpoint takes the order's title and `request.order` and DISCARDS the
    order row (pushed as `task_update` with `removed: true`), so one order never shows two resume buttons.
  - Resuming any task that has `request.order` goes back through `dispatch_directed(..., resume_of=)`,
    keeping the busy-retry and outcome report.
- Resume rebuilds learning, not only counters: each successful action's checkpoint stores capability,
  target, handle, arm, url, text, pillar and format, and `_replay_learning` writes them back to the
  interaction ledger, strategy ledger, `engaged_urls` and learning arms.
  - Inherited actions are carried into the new cycle's checkpoint, so a second interruption still skips them.
  - `persisted=True` (set right after `_persist`) prevents double counting when the crash hit between
    save and finish.
  - `_action_checkpoint` never raises: an exception inside the action's try-block would mark a
    successful X action as failed.
- Test (temp DB, no network/LLM/X): `.\venv\Scripts\python.exe verify_checkpoints.py` (sections 4b/4c cover the above).

## Agent-cycle review 2026-11-16 (measured on 74 real cycles in execution_logs)
- **Editorial pick choice/angle mismatch.** The editor LLM's `choice` number pointed to one candidate
  while its `why`/`angle` described another.
  - Logged: title «معسكر آيزنكوت بالكنيست…» with why «توازنات العراق مع إيران». Another: title
    «#اليوم_العالمي_للتسامح» with why about the Houthis.
  - Result: research ran on one topic (`research_query` = title) and the post was written about the other.
  - Now the editor must echo `title`, and `builtin._reconcile_pick` maps it by word overlap. When there
    is no title, the angle decides the candidate. When title and angle contradict, the topic is kept
    and the misleading angle is dropped.
- **Overused signature phrases in posts.** «يا خبل» closed 5 of 9 posts and «هيا خذها» 4. The persona
  asks to sprinkle them, not to close every post with them.
  - The reply detector (`voice_profile.overused_phrases`) misses them: it drops grams that start with a
    particle, and its single-word rule would ban «اللي».
  - Posts now use `handlers._post_grams` / `_overused_in_post`:
    - a 2–3-gram in ≥2 of the last 5 or ≥3 of the last 20 posts counts as overused;
    - texts come from the strategy ledger, because memory «Published post» cuts at 200 chars and drops
      the closing;
    - phrases that appear in the brief/topic are exempt.
  - `repeated_signature` triggers ONE rewrite with the phrases listed. It is not blocking.
- **False exclusivity.** «خاص:»/«حصري:» was stuck on news every agency had published. It is now
  stripped as a label prefix in `_LABEL_PREFIX_RE`.
- Not bugs, verified:
  - A 68-hour cycle: the machine was asleep (no other cycle or message in that window).
  - «—-» and «يا خبل» are the owner's cloned persona style.
  - Pixabay works (picks are visible in chat).
- Test: `.\venv\Scripts\python.exe verify_cycle_quality.py`.
- **Never open a DB session with `next(get_db())` outside a FastAPI dependency.** The
  generator is finalised immediately, so its `finally: db.close()` runs on an EMPTY session;
  the first query then checks out a fresh connection that only returns to the pool when the
  cyclic GC collects the Session (it sits in a reference cycle). Measured (2026-10-25): the
  `/ws/chat` loop did this per message, every chat message pinned one connection, the pool
  (5+10) filled while all threads were idle (py-spy), and the scheduler died with
  `QueuePool limit of size 5 overflow 10 reached`. The loop now uses `SessionLocal()` with a
  per-message `finally: db.close()`. `GET /api/aeos/health` exposes `db_pool`
  (`checked_out` > 0 on an idle server = a leaked session). Verified live: 5 messages,
  `checked_out` back to 0 after each.

## The browser lock is the usual cause of "انتهت المهلة"
- `browser_lock` (in `app/services/x_bridge.py`) serialises ALL Playwright work.
  An agent's Observe phase holds it for 60–80s and cycles fire every 30s, so any
  interactive request that waits on it unbounded will hit the HTTP timeout.
- Interactive tools must use `playwright_x_mcp._browser_slot(timeout)`, which
  fails fast with an actionable Arabic message. Agent-driven tools keep blocking
  (they should wait their turn).
- Scrapers must be time-budgeted, not iteration-budgeted: fixed scroll counts
  burn seconds after new content stops arriving. Use a deadline + "N idle rounds"
  early exit, and never re-`goto` a page that is already loaded.
- When collecting from a second tab (e.g. `/with_replies`), pass the already-seen
  URLs as `exclude` so progress is measured on NEW items — otherwise the first
  screen looks idle and collection stops immediately (persona cloning returned
  exactly 1 reply because of this).
- Persona cloning is DEEP since 2026-10-19 (voice profile v2). The old 40 tweets + 30
  replies were 1-2 weeks of «era topics», and the clone turned them into identity:
  @emaad5079's replies collapsed into one slogan («… بالميدان لا بالبيان باذن الله», the
  same reply posted twice in 2h) because (a) topical n-grams («الوعد صنعاء», «غارات جوية»)
  became signature phrases/lexicon injected into every prompt, (b) the reply length was
  ONE median (24 chars, dominated by «الله يحفظك») so a news reply became a 5-word
  slogan, (c) only 4 courtesy exemplars, (d) the owner's post-format instructions
  («خطاف… خاتمة حاسمة») applied to replies too, (e) only the last 4 replies were checked.
- Scrape (`playwright_x._read_user_profile`): `_CELLS_JS` + `pair_cells()` read
  `cellInnerDiv`s — a cell without an article separates conversations; inside one the
  previous card is the real parent; a card labelled «ردًا على @…» (parent hidden) is a
  loose reply — the old "previous card = parent" attached random own replies as
  «thread continuations». Replies pool up to 400 (120s), plus `history_windows` searched
  with `from:<h> since: until:` (4 windows back to ~1 year). Measured: 202 tweets + 451
  replies (380 with parent), 2025-10 → 2026-10, 108s.
- Analysis (`voice_profile` v2): `stratify()` caps items per day (one day had 134 of 451
  replies); ≥100 replies analysed (`MIN_ANALYZED_REPLIES`). `phrase_spread()`: signature =
  recurs across ≥20% of weeks; era = concentrated (courtesy formulas excluded from era —
  they cluster on congratulation days). `reply_kind`/`parent_kind` (social occasions are
  NOT «content», or news replies inherit condolences), `reply_kind_stats` (length per
  kind), `reply_policy` (what he does per parent kind), `phrase_kind_rates`, and a
  stratified exemplar bank (~40 pairs with kind/parent_kind/date).
- Replies (`ReplyToUserCapability`): `reply_plan()` picks the kind from the policy for this
  parent (seeded, recent kinds damped), the kind's real length, 4 matching exemplars
  (rotated), and `overused_phrases()` (≥3 of last 20 / ≥2 of last 5 / repeated endings /
  a single word in ≥3 of last 10 — «الضجيج» was the next tic) as banned, minus words
  present in the tweet itself (`banned_for`); `reply_repetition()` (formula words like
  «بيض الله وجهك» ignored, Arabic tashkeel normalised) → one regeneration → `fail`
  («بوابة التكرار») if it still repeats. 30 own replies + kinds kept in flags. The prompt
  forbids invented facts (a «disagree» reply once denied the news with a made-up one) and
  titles («أستاذ/يا الغالي») towards news accounts.
- Live A/B on the same 10 tweets @emaad5079 had answered with the slogan: the new replies
  mixed agree/substantive/courtesy/reaction with lengths 15-180 chars and no template.
- Re-cloning keeps owner-taught lines (`- …` appended by `_handle_teach`). The API runs
  the clone as a background job (`background: true` → `GET /persona/clone/jobs/{id}`;
  UI helper `frontend/src/hooks/clonePersona.js`) — a deep clone takes 3-5 min.
  Test: `verify_voice.py` (82 checks).

## Clone sample = 70 original tweets, no replies (owner decision, 2026-11-01)
- `persona_clone.SAMPLE = {limit: 70, replies_limit: 0}`; `scrape_profile`/`clone_persona` default to
  `deep=False`, which sends `include_replies=False` to `read_user_profile`: the scraper reads the
  profile tab only (no `/with_replies`, no history windows) and trims to `limit`. `replies_limit=0`
  alone is NOT enough — the scraper used to fall back to `want // 2` replies. The API caps `limit`
  at 70. `nawah_clone._texts` sends tweets only (`MAX_TEXTS = 70`), never replies.
- Consequence: `voice_profile` has empty reply kinds/policy/exemplars for new clones, so
  `reply_plan` runs on defaults and the card shows no reply section — intended. `deep=True`
  still exists for the old behaviour (verify_voice's deep-profile checks use it in-memory).

## Voice fingerprint comes from the NAWAH clone server (since 2026-10-25)
- Persona cloning still scrapes X with the employee's cookies (`persona_clone.scrape_profile`) and still
  measures the Arabic reply side itself (reply kinds, reply policy, exemplars, era phrases). What changed is
  the **LLM style analysis**: `voice_profile.analyze(profile, llm, nawah=…)` asks the NAWAH clone server
  first (`create_clone` → fingerprint: dialect, register, one_line, style_guide, signature_phrases,
  never_uses, notes) and `services/nawah_clone.to_analysis()` maps it into the `analysis` shape that
  `voice_block`/`persona_from_voice` already consume. NAWAH does not produce pillars/values/red_lines —
  those stay EMPTY on purpose (never invent identity); interests come from the measured topic distribution.
- The old `_ANALYSIS_SCHEMA` LLM pass is now only an *announced* fallback: on any NAWAH failure the
  reason lands in `voice_profile.nawah_error` (shown in the card and the chat message), never silently.
- The server is a fork of `nawah-mcp-servers` under `system/mcps/nawah_clone/` (stdio, `node
  dist/clone-server.mjs`, registered as `ext_nawah_clone` with `scope` coordinator/employees = false:
  internal only). Its Gemini SDK layer was replaced by `src/core/llm.ts` — plain OpenAI-compatible
  chat completions (json_schema → json_object fallback, tool calling, retries) — and Google Search
  grounding by Tavily. **Edit `src/`, then `npm run build:clone`**: the app runs `dist/`, which is the
  one `dist/` folder NOT gitignored. Image/video helpers were dropped (unused by the servers).
- The key/base_url/model are NOT stored for it: `external_mcp.register_env_provider("nawah_clone",
  nawah_clone.runtime_env)` injects `NAWAH_LLM_*` from `resolve_llm()` (system endpoint, like embeddings)
  at connect time, blanks `GEMINI_API_KEY`, and the client reconnects if that env changes. Model:
  `NAWAH_MODEL` (default `google/gemini-3.7-flash`, provider-qualified; an unqualified name is a 404 that
  the server reports in Arabic). Clone files: `data/nawah/clones/<label>__<handle>.json`, one per
  (employee account, cloned account) — private, no shared library; `business_rules.voice_profile`
  remains the source of truth. `fidelity_test` adds `nawah_score` (deterministic `score` tool).
- The original drop `MCP Servers nawah/` is gitignored (real accounts' posts + 5 MB bundles).
- Verify: `.\venv\Scripts\python.exe verify_nawah.py` (offline) / `--live` (one real clone, ~10 s).

## «مهمة للفريق» runs on the NAWAH brief server (since 2026-10-25)
- Second server from the same package: `system/mcps/nawah_brief/` holds only `mcp.json` and a
  3-line launcher that imports `../nawah_clone/dist/brief-server.mjs` (so it has its own card,
  scope, settings and test button in the dashboard while sharing code and clone data). Registered
  as `ext_nawah_brief`, internal scope, tools `brief` + `research`.
- Flow (`services/nawah_brief.py`): `order_publish` → `NB.prepare(topic, user)` starts ONE
  background `brief` call per (user, topic) for the whole team (cached 30 min, in-flight calls
  share one `Event`, so N employees = one call); it returns at once with `status: building`.
  `dispatch_directed` → `NB.attach` waits for it (≤7 min), injects `for_employee(brief, handle)`
  into `payload["media_brief"]`, announces the directive to the owner once (`announce_once`) and
  each employee's angle; on any NAWAH failure it says why and falls back to the old
  `media_brief` (Tavily + editor LLM). The employee's own writer + quality gate still produce the
  final post — NAWAH gives research, directive (message, facts, per-employee beliefs/stance/
  angle/avoid) and a draft in that employee's voice, never the published text.
- **Every employee gets a seat, cloned or not** (owner decision): `voice_for(cfg)` sends the stored
  clone id when `voice_profile.nawah.id` exists on disk, otherwise an ad-hoc `persona` (role, bio,
  interests, tone, dos/donts, voice-profile style guide, + its own published posts from the cycle
  log and the performance ledger). Server side `src/core/adhoc.ts` turns that into a transient
  clone: stats measured from ≥3 own posts, else neutral stats and **no score** (never score a text
  against numbers that were not measured). `brief` also takes `drafts: false` for a directive-only
  fast path. Pieces/directive are keyed by voice id (`<label>__<handle>` or `persona:<handle>`) and
  `normalize()` maps them back to the employee handle — the clone's own `handle` is the cloned
  TARGET, never use it as the employee.
- Dashboard: both NAWAH cards expose `NAWAH_MODEL`, `NAWAH_FALLBACK_MODEL`, `NEWSDATA_API_KEY` as
  env settings (`env_keys`); values live in `data/system_mcp_secrets.json`, win over `.env`, and a
  save triggers rediscovery = restart with the new env. `external_mcp.runtime_env(cfg)` now passes
  `cfg` to env providers, drops empty stored values (an empty value used to clobber the process
  env), and `public_view.env_values` shows non-secret settings so the UI can prefill them (a key
  whose name looks like a secret stays a password field).
- Verify: `verify_nawah.py` sections 7-8 offline (voices, normalize, cache/in-flight, attach
  fallback), section 9 `--live` (real brief with one measured persona and one bare persona).

## Per-employee custom skills: a SPEC, never generated code
- `app/aeos/skills/custom.py` + `CustomSkillRunner` (registered in
  `default_skills()`, `always_on = True`). The owner writes a free-text prompt in
  the employee card; an LLM turns it into a declarative JSON spec (trigger /
  target source + filters / actions / content brief / priority) that ONE generic
  runner interprets. Stored in `business_rules["custom_skills"]` — safe because
  `configure_agent` does `business_rules.update(...)`, so saving the persona from
  the UI merges instead of wiping the skills.
- **Never generate and exec Python for this.** The backend process holds users'
  X cookies, API keys and the DB; a single prompt injection (a tweet on the
  timeline is enough) would own the machine. The spec gives the same practical
  power — pick a source, filter targets, act, steer the writing — while being
  whitelisted, reviewable and revocable.
- `normalize_spec()` is the ONLY security boundary: unknown action types /
  sources / formats are dropped, every number is clamped, and unknown top-level
  keys (including `owner_directed`) are discarded. Never trust "the model will
  follow the schema".
- Custom skills only *propose*. They go through the decision engine, the persona
  guard and the daily budgets like any built-in skill. They must never set
  `owner_directed` — that flag is for a command the owner types in chat right
  now, not a rule they enabled once and forgot.
- Hard filters win over the owner's filters: ads/spam, persona donts and
  already-engaged topics are dropped even when the spec says
  `specialty_only: false`.
- `generate_spec()` has a deterministic fallback (Arabic verb/source patterns
  with prefix tolerance, same approach as `employee_mission.py`) so a missing
  key or a network failure still produces a sane skill — and so the verifier can
  run with no network.
- The daily quota (`trigger.max_per_day`) is consumed on **execution**, not on
  proposal: `ExecutePhase` reads `params["_skill"]` and calls `note_run`. Counting
  proposals would burn the quota on actions the engine or the guard dropped.
- API: `GET|POST /employees/{id}/skills`,
  `POST /employees/{id}/skills/generate` (preview by default,
  `activate=true` to save), `PATCH`/`DELETE /employees/{id}/skills/{skill_id}`.
- UI: inside the persona editor of the employee card
  (`frontend/src/components/AgentsDrawer.jsx`) — prompt box → Arabic preview
  (`describe_spec`) → activate, plus enable/disable/delete for existing ones.
- Verify (no network, no LLM): `.\venv\Scripts\python.exe verify_custom_skill.py`

## Interaction decisions must LEARN — they used to be hard-coded constants
- `app/aeos/employee/interaction_ledger.py` is to interactions what
  `strategy.py` is to posts. Before it, `expected_impact` for reply/like/quote/
  retweet/follow was a number typed by hand in the skill (0.68 / 0.55 / 0.35…),
  so hundreds of cycles taught the employee nothing about who is worth engaging.
- It records every executed interaction (hooked once, in
  `handlers._record_interaction` — the single choke point) and **credits the
  reciprocal signal**: when a handle we engaged shows up in the Mentions tab,
  `ObservePhase._credit_interactions` marks that entry `reciprocated`. That is
  the only moment where "did this interaction work?" is observable.
- Exposed signals: `handle_affinity` (will THIS account respond),
  `capability_yield` (which action type pays off), `handle_fatigue` (are we
  pestering one account). All smoothed with a prior and centred on
  `base_rate(config)`, so an unknown handle/type scores exactly neutral — never
  rewarded or punished without evidence. Samples count is exposed so the engine
  can add an exploration bonus (`interaction_exploration`).
- Bookmarks are deliberately OUT of the ledger: not public, can never be
  reciprocated, and including them drags the base rate down for everything else.
- Storage is `runtime_state.flags["interaction_ledger"]` (same no-migration
  approach as the performance ledger), trimmed to 200 entries / 150 handles.
- Inspect: `GET /api/aeos/employees/{id}/interactions`
- Verify (no network, no LLM): `.\venv\Scripts\python.exe verify_interaction.py`

## Diversity is a STRUCTURAL property, not a prompt instruction
Reported symptom: "it insists on threads and quotes and keeps repeating". Measured
with `sim_decisions.py` (runs the real planner + engine over 40 cycles, no LLM):
after ONE early high-view thread the account became **100% thread, one pillar,
zero quotes, 5-cycle reply streaks**, and published 5 posts instead of 10. Four
independent structural causes — none of them fixable by telling the model to
"vary":

1. **Unbounded performance scale.** `strategy._pick` compared a raw engagement
   mean (a 20k-view thread ⇒ ≈400) against a fixed prior (6.0) with a fixed
   additive exploration bonus (≈2.1) and a repeat penalty capped at ×0.2. 400×0.2
   ≫ 6+2.1, so one early win locked the format forever. Performance is now
   **relative** (`rel = smoothed / best`, 0..1) so penalty and exploration can
   actually flip the choice, plus a hard `max_same_choice_streak` (default 2) for
   format AND pillar.
2. **Plan blind to its own quota.** Threads have `daily_thread_target` (1). The
   plan kept choosing "thread", the skill proposed `publish_thread`, `_allowed`
   rejected it — and no alternative format was ever picked, so the daily post
   target silently died. `strategy.available_formats()` now removes formats whose
   quota is spent BEFORE choosing.
3. **Blind rotation instead of pacing.** `ENGAGEMENT_ROTATION[cycles % 5]` gave a
   flat bonus by calendar arithmetic. Replaced by `_day_progress()` +
   `_pace_delta()`: a capability behind its share of the day is boosted, one ahead
   of it is damped. The action mix now tracks the user's configured daily budgets
   instead of static impact constants. Rotation is gone.
4. **Every skill picked the SAME top target.** All skills read one
   `_engagement_pool` sorted identically, so they all grabbed item[0]; the loud-
   action dedupe then always dropped the lowest-priority one ⇒ zero quotes in 40
   cycles. Fixed with `claim_targets(context, items, count, owner=...)`: skills
   reserve distinct targets, so cycle variety became *topic* variety.
   - `owner` matters: without it `propose()` gains a side effect and a second call
     (guard alternates, retries, a test asserting twice) returns nothing.
   - **Claim order must not come from `installed_skills`.** That list order is
     accidental (creation date). `ISkill.claim_priority` + sorting in
     `SkillRegistry.resolve` puts scarce/high-value actions (quote 2/day) ahead of
     abundant ones (likes 12/day), which always find another target.
- Plus `max_same_capability_streak` (default 3) in the engine: a capability
  executed in the last N consecutive cycles is skipped this cycle no matter how
  high it scores — and this is enforced **after** the LLM review too, because the
  model consistently gravitates to the most "impressive" actions (quote/thread)
  and would otherwise reproduce the exact behaviour being fixed. Mention replies
  and owner orders are exempt.
- Also: `bookmark_post` is excluded from the per-handle cap (it is not public, so
  it cannot pester anyone — counting it dropped bookmarks from 14 to 0), and
  `min_quote_chars` (60, was a buried 80) made quoting possible on Arabic text.
- The measured guarantees are now locked in `verify_interaction.py` section 4
  (40-cycle simulation, both from-scratch and with a seeded early win).

## Three decision-engine traps (all were real, all are now guarded)
1. **Blind rotation.** `ENGAGEMENT_ROTATION[cycles % 5]` gave +0.20 to an action
   type by calendar arithmetic — including types the user had disabled or whose
   daily budget was exhausted. Rotation now only considers capabilities with
   `cycle_limit > 0` AND remaining budget.
2. **Double penalty.** `_history_penalty` (type repeated in recent cycles) and
   `_budget_factor` (daily budget consumed) were subtracted together, so likes
   with a target of 12/day were penalised for "repetition" after 2 likes and the
   employee interacted far less than configured. The history penalty is now
   scaled by budget consumption (`0.35 + 0.65 × used_ratio`).
3. **One target, several loud actions.** `_dedupe` keys on
   `(capability, params)` while every skill draws from the same
   `_engagement_pool`, so reply + quote + retweet could all land on the SAME
   tweet in one cycle (a spam signature). `SkillBasedPlanner._limit_per_target`
   keeps one "loud" action (reply > quote > retweet) per URL, allows a like
   alongside it, and caps actions per handle
   (`max_actions_per_handle_per_cycle`, default 2). `owner_directed` is never
   touched — the owner may explicitly ask for both.
- Mention replies have their own cycle cap (`max_reply_notifications_per_cycle`,
  via `engine.is_mention_reply`): the general `max_replies_per_cycle` (default 1)
  used to trim three people who addressed us down to one reply, contradicting
  the stated rule that whoever addresses us deserves an answer. A limit of `0`
  still disables replies entirely — that is a user decision, not a cap.
- The LLM decision review now sees, per candidate: our history with that handle,
  what the graph memory knows about it, and the day's remaining budgets. It was
  choosing blind before.

## Per-cycle limits must be real
- `decision/engine.py` exposes `CYCLE_LIMIT_RULES` / `cycle_limit()`. The engine
  previously hard-capped every capability at 1 per cycle, so a UI setting like
  `max_likes_per_cycle=3` did nothing. Any new per-cycle setting must be added to
  `CYCLE_LIMIT_RULES` **and** the proposing skill must propose up to that many.
- A limit of `0` disables the capability; that is enforced in `_allowed()` (not
  only in the selection loop) because the anti-wait fallback and the LLM review
  would otherwise bypass it.
- `max_actions_per_cycle` is the overall ceiling — raising a per-type limit above
  it has no effect.
- **Exception: `params["owner_directed"]`.** An explicit chat order bypasses the
  daily budgets, the per-cycle caps, the persona guard and the LLM decision
  review (which used to silently drop it). Otherwise «انشر عن 2» after the daily
  target was met, or «ردّ على ثلاث تغريدات» with `max_replies_per_cycle=1`,
  produced a cycle with no action and no explanation. Set it in every skill that
  executes an owner directive.

## Free-form chat missions: the employee picks the target itself
- `app/aeos/services/employee_mission.py` (parser) + `DirectedMissionSkill` in
  `skills/builtin.py`, wired from `_maybe_mission_employee` in `app/main.py`
  BEFORE the pasted-content path.
- Three chat paths exist and must not hijack each other: `directed_topic`
  (publish about a topic), `directed_engagement` (act on content the owner
  pasted — has a URL or ≥3 pasted lines), and `directed_mission` (owner names
  only the **source** + **actions**; the employee scans and chooses). The parser
  therefore refuses messages containing a URL or pasted blocks, and requires an
  explicit source («تايم لاين/منشنات/ترند») or a movement verb («روح، شوف، افتح»).
- Parsing is deterministic first (works with no LLM/network), then one optional
  LLM call refines `query`/`count`/`note`. Arabic verbs need prefix tolerance
  (`_V`): «تقتبس»/«وترد» were missed by naive patterns. Match only at word start
  (`(?<!\w)`), otherwise «رد» hits inside «تردد».
- Mission sources are **not** mixed: a mentions mission must never engage the
  timeline. Specialty filtering is skipped for `mentions` (whoever addresses us
  deserves a reply) but ad/spam and persona-donts filters always apply.
- No usable target ⇒ write `scratch["directed_mission_note"]`; `cycle.py`
  forwards it as `directed_note` so the chat says *why* nothing happened.
- Skills that only react to an owner directive set `always_on = True`, since
  employees created before the skill existed have a stale `installed_skills`
  list in the DB and would ignore the order.
- When no intent matches at all and an employee is pinned, `main.py` falls back
  to `_employee_open_discussion` instead of the "out of scope" bot menu.
- Verify: `.\venv\Scripts\python.exe verify_mission.py` (no network, no LLM).

## A chat order must land on X — never fire-and-forget a cycle
- ALL three chat paths go through `employee_mission.dispatch_directed(cfg,
  payload, expected_caps, label)`. Calling `platform.run_cycle_now` in a bare
  thread loses the order in two silent ways:
  - `status != ACTIVE` ⇒ `RuntimeManager.run_cycle` returns
    `{"skipped": true, "reason": "status=paused"}` and says nothing, while the
    chat already promised «ينفّذها الآن».
  - a cycle already running ⇒ `cycle_already_running`, order dropped. The
    dispatcher now re-tries (8 × 20s) instead of cancelling the owner's order.
- Success is NOT assumed from "the cycle finished": the dispatcher requires a
  `results` entry with one of `expected_caps` **and** `success == True`. On
  failure/rejection/no-target it pushes the reason to chat via
  `platform.notify_owner(...)` (new, wraps `RuntimeManager._emit_progress`).
  Success stays silent because the cycle narrative already carries the URL.
- `EXPECTED_CAPABILITY` maps a mission action to the capability that proves it
  happened; keep it in sync when adding actions.

## Content quality gate
- `handlers._quality_issues()` blocks clichés, meta-talk, too-short posts,
  restatements of the brief, and repeated openings; one corrective regeneration
  is attempted. `_BLOCKING_QUALITY_ISSUES` (a subset) is what actually refuses to
  publish — `repeated_opening` deliberately is NOT blocking, or a persona with a
  fixed opening style could never publish.
- `_is_weak_media()` rejects source logos / favicons / profile images / page URLs
  so a Google News logo is never attached; a generated image takes over instead.
- `_image_prompt()` keeps one visual style (`image_style`) for brand consistency
  and forbids text in the image (Arabic renders garbled in image models).

## unslop: no AI-sounding writing, for every employee (since 2026-10-26)
- Upstream skill https://github.com/theclaymethod/unslop (MIT) is vendored UNCHANGED in
  `system/skills/unslop/` (coordinator skill; commit pinned in `UPSTREAM.md`). Don't edit it.
  Its own AGENTS.md/CLAUDE.md rules (eval-first) apply only to the upstream repo.
- **Its scanners are English-only** and decline other languages. Measured: an English AI
  paragraph gave 4 flags, and the same text in Arabic gave 0. So `app/aeos/employee/unslop.py` has two layers:
  - English → the upstream `scripts/banned_phrase_scan.py` (`scan_for_violations`), loaded via
    `system_loader`. sys.path is restored after loading so its scripts can't shadow packages.
  - Arabic → a pattern table built on unslop's own categories. Following unslop, patterns are
    contextual, not word bans: «يقف شاهداً على» flags, literal «شاهد على الحادث» doesn't. «ليس مجرد/فقط X بل Y»
    flags, a real correction «ليس اليوم بل غداً» doesn't. Text inside «…» / "…" quotes is exempt.
    Text is normalised first (tashkeel, أإآ→ا, ى→ي, ة→ه): «الحقيقه» is common on X.
- Policy (owner decision): any hard finding, or ≥2 soft ones → ONE rewrite with the actual
  phrases (`fix_hint`). The new version is kept only if it scores cleaner (`polish`, plus `accept`
  for replies: no repetition). It NEVER blocks publishing: `ai_slop` is in `_HARD_QUALITY_ISSUES`,
  NOT in `_BLOCKING_QUALITY_ISSUES`. Owner-written text (`params.text`/`reply_text`) is never touched.
- Wired into: posts (`_quality_issues` + `_generate_quality_post`), replies, quotes, threads
  (whole thread), scheduled posts, plus a prevention line in `_content_prompt` and in the
  reply/quote prompts. `system/skills/unslop_guard` is the always_on employee skill (dashboard
  toggle). Per-employee opt-out: `business_rules.unslop = false`.
- `use_system_skill` now takes `resource` so the coordinator can read files a SKILL.md points to
  (`references/…`). Text files only, no path escape, 60k cap.
- Adding a skill changes the counts hard-coded in `verify_system_admin.py`
  (`default_skills()` length and overview `coordinator`/`employee`): update them.
- Test (no posting, no LLM): `.\venv\Scripts\python.exe verify_unslop.py`.

## Content-creator brain
- `app/aeos/employee/strategy.py` owns content pillars, formats (incl. threads),
  the per-post performance ledger and the weighted choice. State lives in
  existing JSON columns (`business_rules`, `runtime_state.flags`) — no migrations.
- **Editorial layer** (`_editorial_pick` in `skills/builtin.py`): the
  deterministic candidate ranking (`_grounded_candidates`) only measures keyword
  overlap, so the topic repeating the most specialty words won — not the most
  important/interesting one. One LLM call now reviews the top-8 candidates as a
  chief editor (given persona role/interests + recent posts to avoid repeats)
  and returns `{choice, angle, hook, why}`. The angle/hook go into the brief,
  `why` is streamed to chat («🗞️ اخترت موضوع المنشور كرئيس تحرير…») and stored
  in `scratch["editorial_pick"]`. Any failure/no-LLM/invalid choice falls back
  to the deterministic best — publishing never stops. The brief also carries
  craft rules (hook ≤ 12 words, one idea, explicit stance, discussion-opening
  ending). Covered by section 5 of `verify_mission.py`.
- verify_critique.py's two LLM-path checks call the REAL OpenAI API — they fail
  with 429 `insufficient_quota` when the key has no credits; that is not a code
  regression (deterministic checks still pass).
- Cycle order: `Observe → Performance → Emotion → Analyze → Think → Strategy →
  Prioritize → Plan → Decide → Guard → Execute → Evaluate → Learn → GraphMemory
  → Support → Save`.
- Verify the whole creator brain (no posting, no network):
  `.\venv\Scripts\python.exe verify_creator.py`
- Live smoke test (POSTS FOR REAL, needs cookies in `app/x/cookies/<label>.json`):
  `.\venv\Scripts\python.exe verify_creator.py --live <cookie_label> --handle <account>`
- Inspect strategy + measured performance: `GET /api/aeos/employees/{id}/content-strategy`
- Thread posting is native (one browser session, composer "+" button):
  `post_thread_to_x` in `app/x/modules/x_post.py` → `/api/post-thread` →
  `x_bridge.post_thread` → `x` MCP tool `post_thread` → `publish_thread` capability.
- Metrics are scraped in-process by `playwright_x.read_my_posts`; the parser
  handles Arabic/English aria-labels and `1.2K` / `١٢` / `12 ألف` numbers.
  Note the profile page collapses parts of the account's own threads, so only
  the thread head is measured (that is the URL the ledger stores anyway).
- `strategy.engagement_score` is the single source of the performance formula
  and **must keep a views term**: real accounts can have 0 likes with hundreds
  of views, and ignoring views makes every post score 0 (no learning at all).
- Measure behaviour instead of arguing about it: `sim_decisions.py` runs the real
  planner + decision engine over N cycles (no network, no LLM) and prints the
  action mix, formats, pillars, per-handle share and consecutive-repeat streaks.
  `--seed` injects one early high-view thread — the exact state that used to
  freeze the account. `measure()` returns the numbers and is asserted by
  `verify_interaction.py`.
- Run one real cycle end-to-end (starts app/x, publishes for real):
  `.\venv\Scripts\python.exe run_live_cycle.py --account <handle> [--force-format thread] [--dry]`
  Use `--dry` first: it sets `daily_post_target=0` so nothing is published.

## Cycle plan and execution consistency
- `DecidePhase` stores `initial_decisions`; it must not announce the final plan.
  `PersonaGuardPhase` can remove or substitute candidates. `ExecutePhase` snapshots
  the post-guard decisions as `execution_plan`, then announces that exact plan.
  A failed plan/decide/guard phase blocks tool execution instead of using stale decisions.
- Each result carries the plan's `action_id`, capability and target. Preserve both
  initial decisions and execution plan in the cycle report and persisted outcome.
  Re-check business limits before each action: earlier successful actions can consume
  the remaining daily budget. `status=skipped` is not a tool failure; evaluation,
  critique, support messages and graph episodes must preserve that distinction.
- `scratch["active_action"]` exists only during one action and is cleared in `finally`.
  Reply/quote generation uses `ExecutionContext.action_prompt()` for that action's
  rationale and target-specific graph facts/interaction signals. Never invent missing
  relationship history or let target memory replace the owner's persona instructions.
- Offline regression coverage: `verify_creator.py` (plan/guard/execution consistency)
  and `verify_interaction.py` (mocked generation and per-target memory isolation).

## Employee-local skill creation and import
- Skill routes require an authenticated owner of the selected employee. Create and
  import are previews; activation saves only that employee's `custom_skills`.
  Preview IDs are unique so two pending previews cannot accidentally update one another.
- Import accepts JSON specs or text/Markdown documents (32 KiB UTF-8 maximum).
  HTTPS fetching validates every redirect and DNS address, pins the public IP while
  preserving TLS hostname verification, and never forwards credentials or executes code.
  Unsupported/ambiguous requirements must be rejected, not replaced with a default reply.
- `skill_readiness()` checks supported capabilities and configured MCPs, not live success.
  A missing tool blocks activation; user persona, guard and execution quotas still apply.
  Interaction instructions travel as `skill_directive`, NOT string `brief` (the reply
  handler interprets `brief` as a boolean short-reply mode).
- Repository saves merge custom-skill changes against the loaded baseline. Preserve this:
  otherwise an in-flight cycle can erase a newly saved skill or resurrect a deleted one.
- Offline checks: `venv\Scripts\python.exe verify_custom_skill.py`.
  Optional UI checks use a separate Vite port and a fresh headless Chrome with mocked APIs:
  call `verify_custom_skill.check_skill_browser('http://127.0.0.1:3017/')` after starting
  `npm run dev -- --host 127.0.0.1 --port 3017 --strictPort` in `frontend`.

## All MCP servers and skills live in `system/` (since 2026-10-07)
- `system/mcps/<slug>/` = every MCP server: the 8 built-ins (`kind: builtin` in mcp.json +
  `server.py`, loaded in-process by `app/aeos/mcp/catalog.py`) and uploaded ones (stdio/HTTP/
  package via `external_mcp.py`). `system/skills/<name>/` = every skill: `kind: coordinator`
  (SKILL.md for the coordinator) and `kind: employee` (SKILL.md + `skill.py`, ordered by `order`).
- **Edit the code in `system/`**, not in `app/aeos/mcp/servers/*_mcp.py` or the skill class names
  in `app/aeos/skills/builtin.py`: those are aliases. `app/core/system_loader.py` loads each file
  once under `moj_system.*`, so old imports get the SAME module/class objects.
- Employee skills call shared helpers through `_h.` (= `app.aeos.skills.builtin`) so patching a
  helper in a test reaches every skill. A new helper goes in builtin.py and is used as `_h.name`.
- The coordinator gets every enabled server with `scope.coordinator` EXCEPT `x` (X actions go
  through employees) and `memory`. `playwright_x` reads need `account` and are checked with
  `label_owner_ids` (real ownership — no admin override).
- Only the `developer` role (`app/auth/roles.py`) may add/edit/delete MCPs and skills.
  Verify: `.\venv\Scripts\python.exe verify_system_admin.py`.
- Second level — **employee-private MCP** (`app/aeos/mcp/employee_mcp.py`): any owner may add
  one to their own employee, but HTTP only and public addresses only (`check_public_url`, re-run
  on every call; `_HttpTransport` never follows redirects). Never relax this to stdio/packages or
  private IPs for owners: registration is open, so that would be remote code execution / SSRF to
  X Suite and loginx. Registry name `ext_e<id>_<slug>`; secrets in `data/employee_mcps/`;
  `AEOSPlatform.delete_employee` purges them. Employee-private skills = `custom_skills`.
- Dashboard «paste curl / Python / CLI / JSON» (`app/aeos/mcp/snippet_import.py`) only PARSES
  (shlex + ast, no exec/eval) into the quick-add form; keep it that way. Doc placeholders
  (`your_..._api_key`, `<KEY>`, `os.environ[...]`) become an empty key + a warning.
- Employees use MCP tools automatically (`system/skills/system_tools` always_on +
  `app/aeos/employee/tool_use.py`): every enabled system server with `scope.employees` is ON for
  every employee unless the owner opts out (`business_rules.tools_opt_out`); tools are classified
  by name/description/schema (search/extract/news), write-like names (delete/post/send…) are never
  auto-called, and calls happen only at write time (posts, quotes; replies if
  `research_before_replies`). 6h query cache; built-in search via Tavily suppresses a duplicate
  Tavily-MCP search.
- **Usage plan per MCP server** (`tool_use.usage_plan`, stored in `data/mcp_usage_plans.json`, rebuilt
  when the tool list changes). Tools that aren't search/extract/news (e.g. trendsmcp
  `get_top_trends(type,country)`) used to be ignored. Now the system model writes a plan once per
  server: `observe` = called once each cycle with fixed args (2h cache) → `scratch["mcp_signals"]`
  → post prompt; `research` = called before writing with the topic in `topic_arg`; `skip` = never
  called. `_valid_plan` keeps only real schema args and drops a tool if a required arg has no
  value or the tool is a write tool. Failed calls are not cached. The plan covers ONLY tools
  `classify` does NOT handle (search/extract/news keep their `gather` path; a topic is never passed
  as a URL arg). When the plan is built, each observe board is probed once. Measured 2026-11-08:
  trendsmcp's X and Google boards for SA returned `count: 0`, while TikTok SA was full. Empty boards
  are re-planned once, then dropped. `_compact` turns replies into one ranked line. `get_context`
  arrives cut at 6000 chars (invalid JSON), so titles are pulled by regex. Test: section 5g6 of `verify_creator.py`.
- **Specialty trends every cycle** (`tool_use.specialty_trends`, called in `ObservePhase` BEFORE
  `browse_specialty_news`, and also on the signal-snapshot path):
  1. Two search keywords are derived from the persona's role, bio and audience (`_specialty_keywords`,
     cached per day). The raw interest `politics` returned US politics in English for a Saudi account.
  2. The first `research` tool is called with each keyword (1 h cache), together with the boards and the X trends.
  3. The employee's LLM picks ≤2 topics INSIDE the specialty, each with an `x_query` and evidence headline numbers.
  4. Results go into `scratch["specialty_trends"]` and `scratch["trend_x_queries"]`:
     - `browse_specialty_news` searches X with those queries first, and the relevance filter accepts them.
     - `_grounded_candidates` adds a `specialty_trend` candidate (`_priority` 6) with the headlines and
       matching X tweets, and `_editorial_pick` chooses among the candidates.
  Measured live: «اليمن والحوثيون» was picked, with 3 real headlines. Test: `check_specialty_trends_drive_cycle`. A server is used by
  employees only if `scope.employees` is true AND its keys are set: trendsmcp needs `Authorization: Bearer …`.
- Tavily is the ONLY search/trend provider (user decision): built-in `system/mcps/search`
  (`tavily_search()` helper) and the Trend Detector's single `TavilyCollector` (queries = Saudi/Gulf
  news + employees' top interests, `topic=news`, `time_range=day`; landing pages/social hosts
  dropped). Reddit / Google Trends (SerpAPI) / custom X API / TikTok collectors, Google Vision and
  the X validator were removed; `ScoreGate` decides HOT/EARLY from score (multi-outlet stories → HOT).
  Credit cost: `TREND_TAVILY_MAX_QUERIES` (4) every `TREND_TAVILY_INTERVAL` (240 min).
- Adding an MCP must "just work": `system_catalog.autodetect()` (used by test-connection AND install)
  retries the given form with alternatives — same-host `/mcp` (REST `/api` pasted from docs), legacy
  SSE transport (`http_mode: "sse"`, `_SseTransport`), and key placement (Bearer / bare
  Authorization / X-API-Key / query) — and returns `adjusted` + the corrected form to the UI. A real
  MCP reply (401/0 tools) pins the URL; only URL/transport errors move to the next URL. Never treat
  "any JSON" as success: non-JSON-RPC, missing protocolVersion/capabilities, 0 tools and OAuth-only
  (401 + `resource_metadata`) all raise explicit messages. SSE reader uses `raw.readline`
  (`iter_lines` buffers 512 bytes and swallowed the `endpoint` event).
- `verify_tools.py` needs the official SDK in a separate env at
  `%LOCALAPPDATA%\Moj-Agentic-AI\mcp_testenv` (`pip install mcp==2.2.0`). Not `%TEMP%`: Windows
  cleanup half-deleted it once and the test failed with `cannot import name 'MCPServer'`.

## Clone sample + identity (2026-11-16, owner request)
- `persona_clone.SAMPLE` = 200 original posts + 150 replies (was 70 posts, no replies). Replies feed the reply playbook, exemplars and reply policy. Nawah `create_clone` gets up to `MAX_TEXTS`=150 posts. Replies never enter the Nawah fingerprint.
- `voice_profile._enrich_identity`: after a Nawah fingerprint, one LLM identity analysis over posts AND replies fills ONLY the empty identity fields (pillars, values, red_lines, identity_core, stance, reply_playbook, interaction...). Nawah style fields are never overwritten. `analysis.identity_source = "nawah+llm"`.
- `verify_nawah.py`: the 2 "scope closed" checks fail on main independently of this change (scope state); `write/delete` fails only with the owner's local uncommitted mcp.json edit.

## Topic media library for briefed campaigns (2026-11-16, owner request)
- `dispatch_directed` → `_attach_media_pool`: once the media brief (Nawah or the `media_brief` fallback) is attached, `stock_media.build_pool(topic, message, user_id)` builds ONE Pixabay library per (owner, topic). Queries come from the message, videos and images are mixed, fake tags are dropped, and the LLM pre-scores against the message (score 7 or higher, up to 10 items). It is cached 30 min, a per-key lock means one build per campaign, and it is announced once in chat.
- The payload carries ONLY `media_pool_key` (the payload is printed into the planning prompt). `handlers._stock_media` calls `pick_from_pool` BEFORE the normal search. Each agent re-scores the library against ITS OWN tweet text, and `_verify` runs the vision check.
- A file another teammate took (`pool["taken"]`, checked again under the lock) or one the agent used in the last 30 days is skipped. `stock_media=off` or `stock_media_kind` is respected. A missing or expired key (e.g. after a restart) falls back to `find()`, then to a generated image.
- Live 2026-11-16 («حرائق الغابات وجهود الإطفاء الجوي»): the library had 3 videos and 3 images. Two different tweets got two DIFFERENT firefighting-plane videos, and one candidate was rejected by vision. Test: section 5 of `verify_cycle_quality.py`.
- Optional news-article images (owner request 2026-11-16): employee setting `news_media` (UI: «صور مقالات الأخبار في حملات التوجيه الإعلامي»), default OFF because copyright belongs to the publishers.
  - When it is on, `_attach_media_pool` passes `media_brief_items` to `build_pool`, and `news_images` adds each source's og:image/twitter:image (parallel, 8 s timeout, reads at most 600 KB). Logo/favicon/svg images are dropped.
  - `_public_url` (DNS check: no private/loopback/link-local/reserved address, redirects re-checked) guards against SSRF from search-result pages.
  - Agents without the setting never pick `source=news` items. The progress line names the site.
  - Live: 6 article images from 6 real sources in 2.8 s, one of them unrelated (a politician photo). The per-tweet scoring and the vision gate are what filter those. Test: section 5b of `verify_cycle_quality.py`.

## Security audit 2026-11-16
- pip-audit (in a python:3.13-slim container) found 24 vulnerable packages. 16 were bumped within their major version (pip `--uploaded-prior-to` 7 days): python-multipart 0.0.6→0.0.31 (public form/upload DoS), requests, urllib3, idna, certifi, dotenv, pyasn1, werkzeug, anyio (+typing_extensions 4.16), dnspython, pydantic-settings, mako, ecdsa, httplib2, aiohttp, flask. `gunicorn` was unused and removed. Verified: 10 verify suites and a Docker build + import.
- Remaining (major upgrades, owner decision pending): starlette 0.50 (needs a FastAPI upgrade to reach 1.3.1), cryptography 46→50, pillow 12→13, flask-cors 4→6, protobuf 5→6, opentelemetry-api, python-jose (no fix; mitigated: `jwt.decode(..., algorithms=[HS256])` pins the alg), ecdsa (only used by jose for EC keys; we use HS256).
- npm: axios 1.13.2→1.21.0 (20 days old, not the 7-day-old 1.21.1), follow-redirects 1.16.3, form-data 4.0.6, @remix-run/router 1.23.4. 2 moderate react-router advisories remain (need a react-router 7 major).
- `/api/x/health` and `/api/aeos/health` are public. They used to expose the server cookies path, the X account count, the employee/MCP server list and DB pool state. Anonymous callers now get the status only; full details need admin/developer (`app.auth.dependencies.get_current_user` = optional).
- OPEN, owner decision: `app/x/loginx/uploads/accounts.csv` is tracked in git since 2026-05-19 with 5 rows of username/password/email in plaintext. The repo is private (anonymous API 404), but anyone with repo access or a clone has them.

## Coordinator review 2026-11-16 (measured on the real chat history)
- Routing: ONE decision, `orchestrator.routes_to_coordinator(message, mentions, user_id, session_id)`, used by `main.py`.
  - `_FLEET_RE` now knows «الوكلاء/وكلائي/كل|جميع الوكيل/كل|جميع الحسابات/الحسابات كلها/all agents». Measured: «خل كل الوكلاء ينشرون عن #…» was sent 9 times and got the old X_Agent reply «⚠️ يرجى تقديم محتوى التغريدة»; «شغّل دورة لكل الوكلاء النشطين» got «لم أتعرّف على الموظف».
  - Pending plan: `plan_campaign` without dispatch calls `note_pending_plan`. For 30 min, the owner's reply (`is_plan_reply`: yes/no/«وجّههم»/«بس @x»/«الغ» at the start) goes to the coordinator EVEN from an employee chat. Measured: «نعم قم بالنشر» typed in @nxjrjrjdj's chat reached that employee, which published alone; @emaad never got the task.
  - Not a plan reply: «انشر عن X» (new topic, no explicit yes) and «اي/أي …» longer than 3 words («أي موظف نشر اليوم؟»).
  - The prompt shows «⏳ خطة تنتظر موافقتك … الموضوع «…» حرفياً» plus running campaigns (`_state_block`), so approval works even with no chat history (verified live).
- Results: `services/campaigns.py`. On dispatch, `plan_campaign` opens a campaign (`campaign_id` in each payload).
  - Every exit path of `dispatch_directed` calls `campaigns.record` with the X link (`_report_outcome` now RETURNS `{ok,url,kind,detail}`) or the failure reason.
  - When all employees have reported, ONE summary goes to the conversation the owner ordered from (`_Tools.session_id`). It lists who posted + type + link, who failed + why. After 40 min, a partial summary is sent instead («⏳ لم يصل خبره»).
  - State is in memory; a restart is covered by the checkpoint «مقطوعة» notices.
- Cycle report lines (`manager._action_line`) now carry `🔗 <tweet_url>` for post/thread/quote (it used to show the text only), plus Arabic verbs for publish_thread/quote_post.
- The coordinator prompt is reorganized into sections:
  - execution/honesty: a failed tool is never «تم»; say why and propose the next step;
  - team direction: plan replies and run_cycle for all;
  - discussion: one precise question when the request is unclear; a data-backed opinion when asked;
  - results: a table for more than one employee, links from tool results only;
  - other tools.
  It also states the Riyadh date and time (UTC+3, no DST).
- Verified live with the real model on the real team (dispatch stubbed, nothing on X): turn 1 «خل كل الوكلاء ينشرون عن اليوم الوطني» → `plan_campaign(dispatch=false)` + table; turn 2 «نعم قم بالنشر» from an employee chat with no history → `plan_campaign(same topic, dispatch=true)`, both employees dispatched under one campaign_id. Tests: sections 7–10 of `verify_coordinator.py`.

## Pending approvals in the UI complete themselves (2026-12-15, owner request)
- A sensitive HTTP action used to fail with «تتطلب العملية موافقة المالك…» and the owner had to approve, then redo it.
  `frontend/src/approvalGate.js` (global axios interceptor) now holds any 403 that carries an approval id: `ApprovalGateDialog`
  (mounted in `App.jsx` for logged-in users) shows the exact action/arguments + expiry; approve → the SAME request is re-sent
  (same scope, consumes the single-use grant) and the caller sees success; reject → `/reject` deletes the grant and the caller
  gets `error.approvalRejected` with «رُفضت العملية — لم يُنفَّذ شيء». The dialog polls the grant every 3 s, so approving
  from the Approvals drawer also completes it, and expiry/refusal elsewhere cancels it. Same id on the retry = stop (no loop).
- Do NOT add per-component approve-and-retry wrappers (CreateUserCard had one; removed). Backend semantics unchanged.
- Not covered: chat/orchestrator and agent-cycle approvals (they still say «أرسل معاينة <id>» and run on the next attempt).
- Test: section B2 of `verify_frontend_ops.py` (real browser: pending → approve completes, reject cancels, approve elsewhere).
