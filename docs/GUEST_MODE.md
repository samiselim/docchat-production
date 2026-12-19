# Guest Mode

Guest Mode lets recruiters, interviewers and visitors try DocChat without credentials. Each
visitor gets a temporary, isolated workspace with strict limits. The administrator's data and
the LLM quota stay protected. It is **off by default** (`GUEST_MODE_ENABLED=false`).

Related: [deployment runbook](GUEST_MODE_DEPLOYMENT_RUNBOOK.md) ·
[branch merge runbook](GUEST_MODE_MERGE_RUNBOOK.md) · [general runbook](RUNBOOK.md)

## At a glance

| Aspect | Design |
|---|---|
| Identity | Anonymous. A 256-bit random token lives in the existing signed, HttpOnly, SameSite=Lax session cookie. Only its SHA-256 is stored. |
| State | Server-side in Postgres (`guest_sessions`): expiry, usage counters, demo opt-in |
| Isolation | Every document has an owner (`admin`, `guest`, `demo`). Listing, de-duplication, deletion, vector search and RAG context all filter by owner in SQL. |
| Limits | Per session, per hashed IP per day, global per day, concurrent processing. Enforced atomically in Postgres. |
| Cleanup | In-process job every 15 min, plus immediate purge on *End Session* |
| Demo | Built-in read-only PDF, indexed once with local embeddings (no LLM credits) |
| New infrastructure | None. No Redis, worker, volume, port or cloud resource. |

## Architecture

```mermaid
flowchart LR
    visitor([Visitor]) -->|"POST /guest/start"| start["guest.start<br/>per-IP + global capacity check"]
    start -->|"token -> signed cookie<br/>sha256(token) -> guest_sessions"| ui["UI routes<br/>ui_principal()"]
    admin([Admin]) -->|password / Bearer| ui
    ui --> access{"Principal<br/>admin | guest"}
    access -->|"readable() / writable()"| docs[("documents<br/>owner_type, guest_session_id")]
    access --> quota["quota.py<br/>atomic counters + advisory locks"]
    docs --> rag["retrieval + RAG<br/>WHERE owner filter"]
    rag --> llm["LLM<br/>guest: capped output tokens"]
    cleaner["cleanup loop<br/>advisory lock, SKIP LOCKED"] --> docs
```

Code map:

| File | Responsibility |
|---|---|
| `app/guest.py` | Session creation, validation, end, `/guest/*` routes, usage numbers |
| `app/access.py` | `Principal`, ownership filters `readable()` / `writable()`, UI auth dependency |
| `app/quota.py` | Atomic quota reservations and refunds, processing slots |
| `app/cleanup.py` | Physical deletion of expired guest data, background loop |
| `app/demo.py` | Demo document initialization and suggested questions |
| `app/security.py` | Admin auth (unchanged behavior), login page, `OriginCheckMiddleware` (CSRF) |
| `migrations/versions/0003_guest_sessions.py` | Schema changes |

## Authentication flow and session lifecycle

```mermaid
stateDiagram-v2
    [*] --> Login: GET /login
    Login --> Refused: per-IP or global daily limit (HTTP 429)
    Login --> Active: POST /guest/start (new token)
    Active --> Active: chat, upload, sample document (quota reserved)
    Active --> Ended: POST /guest/end, /logout or admin login
    Active --> Expired: expires_at passed (TTL)
    Ended --> Purged: immediate cleanup
    Expired --> Purged: periodic cleanup (≤ GUEST_CLEANUP_INTERVAL_MINUTES)
    Ended --> Login: access denied at once
    Expired --> Login: access denied at once
    Purged --> [*]: only hashed daily counters remain (≤ 2 days)
```

- **Start**: `POST /guest/start` (rate-limited like login). It refuses with 429 if the hashed
  client IP has used `GUEST_MAX_SESSIONS_PER_IP_PER_DAY` sessions today, or if the global daily
  question budget is exhausted. It clears the existing session (session-fixation protection),
  creates a server-generated token and stores `sha256(token)` with `expires_at = now() + TTL`.
- **Every request** resolves the principal. An admin (session flag or Bearer password) wins;
  otherwise the guest token is re-validated in SQL (`ended_at IS NULL AND expires_at > now()`).
  An invalid or expired token is dropped and the visitor is sent to `/login?expired=1`
  (HTMX: `HX-Redirect`).
- **Guests can never use `/api/*`** (admin only) or hold the admin flag. Admin login and logout
  end any guest session held in the same browser.
- **CSRF**: the cookie is `SameSite=Lax`, and `OriginCheckMiddleware` refuses any POST, PUT,
  PATCH or DELETE whose `Origin` names another host (or `null`). Non-browser clients send no
  Origin and are unaffected.
- `GUEST_MODE_ENABLED=true` requires `ADMIN_PASSWORD`; the app refuses to start otherwise.

## Database changes (migration `0003`)

| Change | Purpose |
|---|---|
| `guest_sessions` table (`id` = sha256 of token, `ip_hash`, `created_at`, `expires_at` (indexed), `ended_at`, `questions_used`, `uploads_used`, `demo_enabled`) | Server-side session state and per-session quotas |
| `guest_quota_counters` table (PK `day, scope, counter`; `value`) | Per-IP (`ip:<hmac>`) and `global` daily counters |
| `documents.owner_type` `VARCHAR(16) NOT NULL DEFAULT 'admin'` (indexed) | Ownership. **Every existing document becomes `admin`, so it stays private.** |
| `documents.guest_session_id` FK → `guest_sessions.id` `ON DELETE CASCADE` (indexed) | Ties guest documents (and their chunks) to the session |
| `CHECK ck_documents_owner` | `owner_type ∈ {admin, guest, demo}` and `guest_session_id` is set **only** for guests |
| Unique index `ux_documents_owner_sha256 (owner_type, guest_session_id, sha256) NULLS NOT DISTINCT` replaces the global unique `ix_documents_sha256` | De-duplication per owner. The same file uploaded by a guest is never resolved to the admin's copy. |

- **Additive and backward compatible**: the previous release keeps working on this schema. It
  never writes the new columns, so the defaults apply, and `/readyz` reports `state: ahead`.
  This was verified with real containers by `scripts/test-upgrade-compat.sh`.
- **No table rewrite**: adding a column with a constant default is metadata-only on
  Postgres 11+. The index swap briefly locks the (small) `documents` table.
- **Downgrade** (`alembic downgrade 0002`) deletes guest and demo documents (temporary or
  reproducible) so the global sha256 uniqueness can be restored. Admin documents are kept. It
  is never needed for an application rollback.

## Data isolation

`app/access.py` is the single source of truth:

| Principal | Can read (list, search, RAG context) | Can delete |
|---|---|---|
| admin | `owner_type = 'admin'` (all pre-existing data) | admin documents |
| guest | own documents (`owner_type = 'guest' AND guest_session_id = <own>`) **plus** the demo document after opting in | own documents only |

- The filter is part of the same SQL statement that reads chunks for vector search, so other
  owners' chunks never leave the database and never reach the LLM prompt. pgvector's
  `hnsw.iterative_scan` keeps recall when the HNSW index is used with a selective filter.
- Unknown IDs and other owners' IDs return the same `404`, so there is no existence oracle.
- The admin workspace and API no longer show guest or demo documents.
- **Chat history is not persisted server-side**. Answers are rendered into the page and kept
  only in the browser DOM, so there is no conversation data to isolate or clean up.
- The system prompt treats sources as untrusted data inside explicit delimiters, so
  instructions in a PDF cannot change the rules. Authorization never depends on the prompt:
  retrieval scope is fixed before the LLM is called.
- Output is HTML-escaped (Jinja autoescape). Answers are not rendered as Markdown. `dir="auto"`
  renders Arabic right-to-left.

## Limits and configuration

All values are validated at startup (out-of-range values stop the app with a clear error).

| Variable | Default | Allowed | Effect |
|---|---|---|---|
| `GUEST_MODE_ENABLED` | `false` | bool | Master switch. Requires `ADMIN_PASSWORD`. |
| `GUEST_SESSION_TTL_MINUTES` | `30` | 5–1440 | Session lifetime |
| `GUEST_MAX_DOCUMENTS` | `2` | 1–50 | Uploads per session (deleting does not refund) |
| `GUEST_MAX_UPLOAD_MB` | `5` | 1–100, ≤ `MAX_UPLOAD_MB` | Guest file size cap |
| `GUEST_MAX_PAGES` | `20` | 1–1000, ≤ `MAX_PAGES` | Guest page cap |
| `GUEST_MAX_CHUNKS` | `120` | 1–10000 | Text-size cap, checked **before** embedding |
| `GUEST_MAX_QUESTIONS` | `10` | 1–1000 | Questions per session |
| `GUEST_MAX_OUTPUT_TOKENS` | `512` | 64–8192 | LLM answer budget for guests (admin keeps `LLM_MAX_OUTPUT_TOKENS`) |
| `GUEST_MAX_SESSIONS_PER_IP_PER_DAY` | `10` | 1–10000 | New sessions per hashed client IP per day |
| `GUEST_GLOBAL_DAILY_QUESTIONS` | `100` | 1–1000000 | All guests together, per day. Keep it below your LLM provider's daily quota. |
| `GUEST_MAX_CONCURRENT_PROCESSING` | `2` | 1–32 | Simultaneous guest PDF ingests (advisory-lock slots) |
| `GUEST_CLEANUP_INTERVAL_MINUTES` | `15` | 1–1440 | Cleanup cadence |
| `GUEST_DEMO_ENABLED` | `true` | bool | Offer the built-in sample document |

How enforcement works:
- **Per session**: `UPDATE guest_sessions SET questions_used = questions_used + 1 WHERE … AND
  questions_used < :limit AND <active> RETURNING`. Concurrent requests serialize on the row lock
  and can never overshoot. A test fires 25 parallel requests at a limit of 10 and gets exactly
  10 through.
- **Per IP and global**: `INSERT … ON CONFLICT … DO UPDATE SET value = value + 1 WHERE value <
  :limit RETURNING`. This is atomic across workers and replicas. Days follow the database's
  `CURRENT_DATE` (UTC in the stock Postgres image).
- **Refunds**: invalid files, duplicates and LLM provider errors give the reservation back.
  A question with no relevant context still counts (embedding work was done).
- **429 responses** carry `{"detail": "<friendly message>", "limit": "<name>"}`, which HTMX
  shows as a toast. The admin is never subject to guest limits. The existing per-IP rate limiter
  and Traefik's edge rate limit still apply to everyone.
- **Client IP**: in production the app port is reachable only through Traefik, which supplies
  `X-Forwarded-For`. Only an HMAC of the IP (keyed by `SESSION_SECRET`) is stored.

## Demo document

- `app/demo/introduction-to-kubernetes-and-devops.pdf` is original content generated by
  `scripts/make_demo_pdf.py`. Generation is deterministic, so the hash is stable. It has
  11 pages and indexes into 20 chunks.
- Initialization is `ensure_demo_document()`. It runs at startup when guest mode is on, and on
  demand from *Try Sample Document* if it's missing. It is idempotent: an advisory lock plus a
  SHA-256 key mean it only re-indexes when the bundled PDF changes, and it then removes the
  superseded demo row. It uses **local embeddings only: no LLM call, no API credits**.
  Manual run: `docker compose -f docker-compose.prod.yml exec app python -m app.demo`.
- It is stored once as `owner_type='demo'` and shared by all guests who opt in
  (`POST /guest/demo`). It is read-only for everyone, invisible in the admin workspace, and
  never touched by guest cleanup. Questions about it consume the guest's question quota.
- Suggested questions: What is Kubernetes? · Explain the Kubernetes architecture. · What is the
  difference between Deployment and StatefulSet? · How does a CI/CD pipeline work? · Summarize
  this document in five bullet points. · Explain this document in Arabic.

## Cleanup

- Access is denied **immediately** at expiry or end. Physical deletion follows:
  - *End Session* purges that session at once.
  - A background loop inside the app runs every `GUEST_CLEANUP_INTERVAL_MINUTES` (first run
    about 60 s after start). It runs even with guest mode off, so leftovers are still purged.
- Each run deletes ended or expired `guest_sessions` in batches of 500. Documents, chunks and
  embeddings cascade. It also prunes quota counters older than yesterday.
- **One cleaner at a time** (advisory lock; a concurrent run reports `skipped`). Sessions are
  selected `FOR UPDATE SKIP LOCKED`. An in-flight guest upload holds `FOR KEY SHARE` on its
  session row, so it is never deleted underneath; it is cleaned on the next run.
- It is idempotent and safe to retry. Only `owner_type='guest'` rows can match; admin and demo
  data cannot.
- Uploaded bytes are processed in memory. Starlette's spooled temporary files are closed at the
  end of the request, so nothing persists on disk. Logs contain counts only, never content,
  tokens, IPs or filenames.

## Privacy and backups

- The UI privacy notice tells visitors that:
  - sessions are temporary;
  - documents are processed by the app;
  - relevant excerpts and questions are sent to the configured AI provider;
  - they should not upload confidential data;
  - backups may retain data.
- **Backups**: nightly `pg_dump` (and pre-deploy snapshots) include whatever guest data exists
  at that moment. Objects in Object Storage are deleted after **7 days**; pre-deploy snapshots
  keep the last 5 on the VM. Deleted guest data can therefore persist in backups for up to
  about 7 days. Do not promise immediate deletion from backups.
- **Restoring an old backup cannot resurrect access**: restored sessions are past `expires_at`,
  so they are rejected on the first request (tested with a validly signed original cookie).
  The next cleanup run deletes them.

## Monitoring

| Metric | Labels |
|---|---|
| `guest_sessions_created_total` | — |
| `guest_sessions_active` (gauge; refreshed on start/end and every cleanup run) | — |
| `guest_sessions_ended_total` | `reason` = `logout`, `expired` |
| `guest_uploads_total` | `result` = `indexed`, `duplicate`, `rejected` |
| `guest_questions_total` | `demo` = `yes`, `no` (sample document in scope) |
| `guest_demo_activations_total` | — |
| `guest_quota_rejections_total` | `limit` = `session_questions`, `session_uploads`, `ip_sessions`, `global_questions`, `processing` |
| `guest_llm_tokens_total` / `guest_llm_errors_total` | `direction` / `kind` |
| `guest_cleanup_runs_total` / `guest_cleanup_deleted_total` | `result` = `success`, `skipped`, `failure` / `kind` = `sessions`, `documents` |

No session IDs, IPs, filenames or prompts appear in metrics; a test enforces the allowed label
names. Grafana adds a **Guest usage** row to the provisioned *docchat — service overview*
dashboard. Prometheus alerts: `GuestCleanupFailing`, `GuestCapacityExhausted`.

## Local testing

```bash
# Tests use an isolated database and a mocked LLM (no API credits).
make test                                    # or: uv run pytest
GUEST_MODE_ENABLED=true uv run pytest        # the whole suite also passes with the flag on

# Try it in the browser
cat >> .env <<'EOF'
ADMIN_PASSWORD=local-admin-password
GUEST_MODE_ENABLED=true
EOF
make up                                      # then open http://localhost:8000/login

# Real-container upgrade/rollback drill (previous image vs. new image)
docker build -t docchat:rc . && scripts/test-upgrade-compat.sh docchat:local docchat:rc
```

## Production enablement (summary)

1. Deploy the release with guest mode **off**: merge to `main`, and CD migrates and deploys.
2. Add the guest block to `/opt/docchat/.env` with `GUEST_MODE_ENABLED=true`.
3. Recreate the app container. A restart does **not** reload `.env`.

The exact commands, checks and go/no-go list are in
[GUEST_MODE_DEPLOYMENT_RUNBOOK.md](GUEST_MODE_DEPLOYMENT_RUNBOOK.md).

## Emergency disablement and rollback

| Situation | Action | Data impact |
|---|---|---|
| Guest abuse or bug, app healthy | Set `GUEST_MODE_ENABLED=false` and recreate the app container (no rebuild, no migration) | None. Guest data is purged as sessions expire. |
| New release unhealthy | Existing automatic rollback (`deploy.sh`), or `deploy.sh --rollback` | None. The previous release runs on the new schema. |
| Schema problem | Restore the pre-deploy snapshot (see the deployment runbook). Downgrade only as a last resort. | Downgrade deletes guest and demo rows. |

After an **application** rollback, the previous release does not understand `owner_type`. It
would show the demo document, and any remaining guest documents, in the admin workspace and use
them in admin answers. Disable guest mode first. The deployment runbook gives a safe SQL to
remove non-admin documents if needed.
