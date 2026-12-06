# Final architecture (after P0 + P1, main @ 2026-12-06)

## 1. Components and roles
One image, five roles (`MOJ_ROLES`), all state in durable stores. Only Caddy is public.

```mermaid
flowchart LR
  U[Browser] -->|HTTPS| C[Caddy :80/:443]
  C --> N[nginx frontend\nre-resolves backend every 10 s]
  N -->|/api /ws /static| API[api role\nFastAPI + WebSocket gateway]
  subgraph roles[app containers — same image]
    API
    W[worker role\nAEOS durable workers\nmemory indexer · graph ingest]
    S[scheduler role\nleader-elected periodic jobs\ncampaign runner]
    B[browser role\nX Suite + LoginX\nbrowser pool · CloakBrowser/Patchright]
    I[identity role\nimage/profile generation]
  end
  API & W & S & B & I --> PG[(PostgreSQL 18\nsource of truth)]
  W & API --> Q[(Qdrant\nvector index — rebuildable)]
  W --> NEO[(Neo4j / Graphiti\ntemporal graph memory)]
  API & W --> R[(Redis\ncache only)]
  W -->|LLM gateway| OR[OpenRouter / user provider]
  W -->|adapter contracts| B
  W -->|MCP registry + bulkheads| MCP[MCP servers / agent sandbox]
  API -->|adapters| TG[Telegram] & N8N[n8n webhooks]
  P[Prometheus + Grafana\nprofile: observability] -.->|/metrics| roles
```

## 2. One owner request end to end
```mermaid
sequenceDiagram
  participant O as Owner (UI/WS)
  participant A as api
  participant DB as PostgreSQL
  participant W as worker
  participant L as LLM gateway
  participant X as browser pool (X Suite)
  O->>A: chat message (task_id, outbox-queued in the browser)
  A->>DB: task checkpoint + execution_job (QUEUED)
  W->>DB: claim (CAS, lease_token++)
  W->>L: phases call the model (budget, rate, breaker, ledger llm_usage)
  W->>DB: action journal INTENT (fenced by lease)
  W->>X: X action via adapter contract (+ approval gate when sensitive)
  X-->>W: result verified on X
  W->>DB: journal SUCCEEDED/UNKNOWN · checkpoint · memory + outbox
  W->>DB: realtime_outbox (seq) + NOTIFY moj_realtime
  DB-->>A: LISTEN → deliver to the owner's sockets (replay by seq after reconnect)
  A-->>O: assistant_message / task_update
```
Crash anywhere: the lease expires → reclaimed (no effect yet) or FAILED + «interrupted» (effect possible);
an INTENT without result becomes UNKNOWN and is never repeated automatically.

## 3. Events
| Kind | Path | Loss tolerance |
|---|---|---|
| assistant_message, error, large payloads | `realtime_outbox` (per-user seq, advisory lock) + NOTIFY reference | none — replayed by seq |
| typing, task_update (small) | NOTIFY inline | ephemeral by design |
| jobs, workflows, steps | `execution_jobs`, `workflows`, `workflow_steps` | none — durable state machines |
| memory index changes | `memory_outbox` (same transaction as the write) | none — DLQ + reconciliation |
| graph episodes | `graph_ingest` PENDING→PROCESSING→COMPLETED/FAILED | none — retried with backoff |
| adapter failures | `adapter_dlq` (shared_state, 14 d, secrets redacted) | inspection |

## 4. Memory
```mermaid
flowchart TB
  write[memory write / delete / status change] --> PGM[(agent_memories / employee_memories\nprovenance · trust · version · TTL)]
  write --> OB[(memory_outbox — same transaction)]
  OB --> IDX[indexer] --> QD[(Qdrant collection per model+dim)]
  cycle[cycle graph phase] --> GI[(graph_ingest)] --> GW[graph ingest worker] --> NEO[(Graphiti / Neo4j\ngroup_id = employee)]
  recall[unified memory_api.recall] --> H[hybrid: Qdrant vector + PG full-text (+ PG vector fallback)\nRRF + recency/importance/trust · owner scope]
  recall --> NEO
  H --> CB[context builder: per-section token budgets\nowner instructions must_keep · untrusted data labelled]
```
Working memory lives in PostgreSQL (24 h TTL) so another worker can continue a cycle.
