# Risks, known limits and remaining work (2026-12-06)

| # | Item | Impact | Status / next step |
|---|---|---|---|
| 1 | 56 known CVEs need major upgrades (Pillow 13, cryptography ≥48, Starlette 1.x via FastAPI, Flask-CORS 6) or have no fix (python-jose, ecdsa) | security debt; CI fails only on NEW ones | **owner decision**: accept the documented baseline or schedule the upgrades (replace python-jose with PyJWT first) |
| 2 | RPO/RTO targets are proposed, not approved | DR pass/fail is measured against an unapproved target | **owner decision** (docs/operations/RPO_RTO.md) |
| 3 | `AEOS_LLM_MAX_CONCURRENCY=4` per worker process (default) caps throughput at ≈ 25 cycles/min per worker for a 6-call cycle | 200 concurrent cycles queue on LLM slots: cycle time grows linearly | raise per worker (64 measured fine) **or** add worker replicas; provider rate limits (OpenRouter) must be checked first — CAPACITY_REPORT.md |
| 4 | One worker process at 200 concurrent cycles: 400 threads, ≈ 50 % overhead vs ideal, DB pool (30) fully used | latency, not correctness (0 lost / 0 duplicated / 0 errors) | scale horizontally: ~50 concurrent cycles per worker process |
| 5 | CloakBrowser free licence = 1 concurrent browser session | X browser work is serialized when CloakBrowser is the engine | Pro licence for parallel browsers, or force `X_BROWSER_ENGINE=patchright` |
| 6 | Browser memory ≈ 650–700 MB per active session | node RAM is the browser limit (≈ 15 sessions on 16 GB) | size `BROWSER_POOL_SIZE` with `BROWSER_MEMORY_LIMIT` |
| 7 | X login with CloakBrowser not validated (account was rate-limited by X during the test) | unknown login success rate | retry once later through the Saudi proxy |
| 8 | Synthetic capacity cycle (real queue/DB/gateway, simulated LLM/browser latency) | real cycles (p50 86 s) do more work | re-measure with a staging tenant and real provider before committing to SLAs |
| 9 | CI pipeline written and linted (actionlint) but its first GitHub run not yet observed | possible environment-specific failures | watch the first run on GitHub Actions |
| 10 | `verify_frontend_ops.py` (real browser) not in CI; ESLint has no config | UI regressions caught only locally | add a CI job with Chrome; add an ESLint config incrementally |
| 11 | Identity service (image generation) and the provider key probe bypass the LLM gateway / adapter contracts | their cost is not in `llm_usage` | route through the gateway when the identity child gets the app package |
| 12 | Rate limits (LLM RPM/TPM, adapters) are per process | effective limit = N × limit across replicas | shared limiter in PostgreSQL/Redis if strict global limits are required |
| 13 | Redis is a cache only; Qdrant rebuildable | none for durability | — |
| 14 | Git history still contains old cookie files (untracked since 2026-11-08) | secret exposure in history | **owner decision** on a history rewrite + cookie rotation |
