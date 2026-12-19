# Guest Mode: branch integration runbook

How to review, integrate and merge the locally developed Guest Mode branches. All commands are
for **you to run by hand**. Nothing has been pushed, merged or opened as a PR.

Deployment steps after the merge: [GUEST_MODE_DEPLOYMENT_RUNBOOK.md](GUEST_MODE_DEPLOYMENT_RUNBOOK.md).

## Baseline and layout

| Item | Value |
|---|---|
| Baseline | `main` = `origin/main` (last fetched) = `cbb71d0` *Update README and setup documentation for AMD64 fallback…* |
| Remote sync | **Not performed**: no `git fetch`/`pull` was run. You must check whether `origin/main` moved (step 1). |
| Development worktree | `../docchat-production-guest` (sibling of this repo). It has `docs/guest-release-runbook` checked out. |
| Your uncommitted work on `main` | `README.md`, `docs/RUNBOOK.md`, `docs/SETUP_STEPS.md` (modified) and `docs/OCI_PRODUCTION_DEPLOYMENT.md` (new): the OCI deployment record. **Untouched** and not part of any Guest Mode commit. The Guest Mode docs also edit those three files, so expect small textual conflicts there (cross-reference lines only). |

## Branch stack

Each branch starts at the tip of the previous one, so the history is strictly linear:

```mermaid
flowchart LR
    base["main / integration/guest-mode<br/>cbb71d0"] --> b1["feat/guest-database<br/>afabec4"]
    b1 --> b2["feat/guest-authentication<br/>4edabe3"]
    b2 --> b3["feat/guest-data-isolation<br/>5457951"]
    b3 --> b4["feat/guest-quotas<br/>f76bd5f"]
    b4 --> b5["feat/guest-cleanup<br/>8f0fb42"]
    b5 --> b6["feat/demo-document<br/>6205d57"]
    b6 --> b7["feat/guest-ui<br/>1b0ff1a"]
    b7 --> b8["feat/guest-observability<br/>fb3dcac"]
    b8 --> b9["test/guest-integration<br/>40d2b7e, 536e271"]
    b9 --> b10["docs/guest-release-runbook<br/>(complete release)"]
    b10 -. "fast-forward" .-> int["integration/guest-mode"]
    int == "single PR, merge commit" ==> main(["main → CD deploy"])
```

Recommended integration: **one fast-forward** of `integration/guest-mode` to the tip of
`docs/guest-release-runbook`, then **one PR** `integration/guest-mode → main`.

| Order | Source branch | Target | Parent | Commits | Depends on | Summary | Validation | Deployable alone? |
|---|---|---|---|---|---|---|---|---|
| 1 | `feat/guest-database` | (review only) | `integration/guest-mode` (`cbb71d0`) | `afabec4` | — | Migration `0003`, ownership columns, guest tables | migration tests | Yes (schema only; app unchanged in behavior) |
| 2 | `feat/guest-authentication` | (review only) | `feat/guest-database` | `4edabe3` | 1 | Guest sessions, flag, CSRF origin check | auth tests | Yes with flag **off**; flag on is incomplete (no guest workspace yet) |
| 3 | `feat/guest-data-isolation` | (review only) | `feat/guest-authentication` | `5457951` | 2 | Principal + SQL ownership filters everywhere | isolation tests | Flag off only |
| 4 | `feat/guest-quotas` | (review only) | `feat/guest-data-isolation` | `f76bd5f` | 3 | Atomic quotas, processing slots, guest caps | quota + concurrency tests | Flag off only |
| 5 | `feat/guest-cleanup` | (review only) | `feat/guest-quotas` | `8f0fb42` | 4 | Expiry cleanup job, end-session purge | cleanup tests | Flag off only |
| 6 | `feat/demo-document` | (review only) | `feat/guest-cleanup` | `6205d57` | 5 | Sample PDF + idempotent init | demo tests | Flag off only |
| 7 | `feat/guest-ui` | (review only) | `feat/demo-document` | `1b0ff1a` | 6 | Login choice, guest bar, countdown, chips | UI tests + manual browser check | Flag off only |
| 8 | `feat/guest-observability` | (review only) | `feat/guest-ui` | `fb3dcac` | 7 | Metrics, Grafana row, alerts | metrics tests, promtool | Flag off only |
| 9 | `test/guest-integration` | (review only) | `feat/guest-observability` | `40d2b7e`, `536e271` | 8 | Flag-agnostic suite, E2E/security tests, upgrade drill | full suite on/off; drill | Flag off only |
| 10 | `docs/guest-release-runbook` | `integration/guest-mode` (fast-forward) | `test/guest-integration` | its own docs commits (`git log test/guest-integration..docs/guest-release-runbook`) | 9 | Guest docs, env examples, runbooks | doc review | **Complete release**: flag off or on |
| — | `integration/guest-mode` | `main` (PR) | — | all of the above | 10 | The release | CI on the PR + section J of the deployment runbook | Yes |

- **Merge first / second**: nothing is merged branch by branch. The stack is linear, so
  fast-forwarding `integration/guest-mode` to the last branch includes every commit once.
- **Complete release**: `docs/guest-release-runbook` (and `integration/guest-mode` after the
  fast-forward).
- **Never merge directly into `main`**: any `feat/*`, `test/*` or `docs/*` branch. Only
  `integration/guest-mode` goes to `main`, through the PR.
- **Already included through ancestry**: every branch 1–9 is an ancestor of branch 10. Merging
  any of them again does nothing at best and duplicates commits at worst.

## Step 1: sync and check (read-only)

```bash
cd ~/docchat-production
git fetch origin
git rev-parse --short origin/main                # cbb71d0 => remote has not moved
git status --short                               # your OCI docs changes (expected)
git log --oneline --graph integration/guest-mode..docs/guest-release-runbook | cat
```

## Step 2: review each branch relative to its parent

```bash
review() { echo "=== $2 (parent: $1)"; git log --oneline "$1..$2" | cat; git diff --stat "$1...$2" | tail -1; }
review integration/guest-mode     feat/guest-database
review feat/guest-database        feat/guest-authentication
review feat/guest-authentication  feat/guest-data-isolation
review feat/guest-data-isolation  feat/guest-quotas
review feat/guest-quotas          feat/guest-cleanup
review feat/guest-cleanup         feat/demo-document
review feat/demo-document         feat/guest-ui
review feat/guest-ui              feat/guest-observability
review feat/guest-observability   test/guest-integration
review test/guest-integration     docs/guest-release-runbook

git diff feat/guest-quotas...feat/guest-cleanup          # full diff of one layer
```

Optionally re-run the tests on the final branch inside the worktree:

```bash
cd ../docchat-production-guest
docker run -d --name docchat-guest-testdb -e POSTGRES_USER=docchat -e POSTGRES_PASSWORD=docchat \
  -e POSTGRES_DB=docchat -p 127.0.0.1:5433:5432 pgvector/pgvector:pg17   # skip if it still exists
export TEST_DATABASE_URL=postgresql+psycopg://docchat:docchat@localhost:5433/docchat_test REQUIRE_DB=1
uv run ruff check . && uv run pytest -o addopts= -q
GUEST_MODE_ENABLED=true uv run pytest -o addopts= -q
docker build -t docchat:guest-rc . && scripts/test-upgrade-compat.sh docchat:local docchat:guest-rc
cd -
```

## Step 3: handle your uncommitted OCI docs first

They are independent of Guest Mode. Ship them first so the Guest Mode PR is rebased on top of
them, instead of the other way round:

```bash
cd ~/docchat-production
git switch -c docs/oci-production-deployment          # carries the uncommitted changes along
git add README.md docs/RUNBOOK.md docs/SETUP_STEPS.md docs/OCI_PRODUCTION_DEPLOYMENT.md
git commit -m "docs(oci): add production deployment record and cross-references"
git push -u origin docs/oci-production-deployment
gh pr create --base main --head docs/oci-production-deployment \
  --title "docs(oci): add production deployment record" \
  --body "Deployment record of the OCI E5 rollout plus cross-references. Docs only."
# Merging it to main triggers CD: a docs-only redeploy of the same app code, which is harmless.
gh pr merge docs/oci-production-deployment --merge --delete-branch
git switch main && git pull --ff-only
```

If you'd rather ship Guest Mode first, do step 4 now and rebase this docs branch afterwards
(same conflict handling).

## Step 4: bring the stack up to date with `main` (only if `main` moved)

If `origin/main` is still `cbb71d0`, skip to step 5.

Otherwise, rebase the whole stack onto the new `main` in one go. It's linear, so rebasing the
last branch carries every commit:

```bash
cd ../docchat-production-guest                      # the worktree where the stack is checked out
git fetch origin
git switch docs/guest-release-runbook
git rebase origin/main
# Conflicts are expected only in README.md, docs/RUNBOOK.md, docs/SETUP_STEPS.md:
# keep BOTH sides (OCI cross-references and Guest Mode cross-references), then:
#   git add <file> && git rebase --continue
uv run pytest -o addopts= -q                         # re-validate after the rebase
cd -
```

The intermediate `feat/*` branches still point at the old commits after this. They are only
review aids; either leave them or delete them in step 8. Don't merge them.

## Step 5: integrate the stack (fast-forward)

```bash
cd ~/docchat-production
# Fast-forward integration/guest-mode to the complete release without touching your working tree.
# It refuses (non-fast-forward) if anything is off: then re-check steps 1 and 4.
git fetch . docs/guest-release-runbook:integration/guest-mode
git log --oneline -1 integration/guest-mode
git log --oneline origin/main..integration/guest-mode | cat   # all Guest Mode commits, nothing else
```

## Step 6: push and open the final PR

Do sections B, C and J of the deployment runbook **before merging**. Merging to `main`
deploys automatically.

```bash
git push -u origin integration/guest-mode
# Save the "Proposed PR" section below to a file first, e.g. /tmp/guest-mode-pr.md
gh pr create --base main --head integration/guest-mode \
  --title "feat: Guest Mode for public portfolio demos (disabled by default)" \
  --body-file /tmp/guest-mode-pr.md
gh pr checks --watch                                   # CI must be green
```

Merge with a **merge commit** (keeps the reviewed commit SHAs; one CD run):

```bash
gh pr merge integration/guest-mode --merge             # triggers CD -> production deploy (guest mode off)
gh run watch                                           # pick the new CD run; confirm "Deploy to OCI VM" ran
```

Squash-merge also works, but it collapses the history. Avoid rebase-merge: it rewrites every SHA,
so the deployed SHA won't match any reviewed commit.

## Step 7: conflicts

| Where | What to do |
|---|---|
| `README.md`, `docs/RUNBOOK.md`, `docs/SETUP_STEPS.md` | Keep both sets of lines; they are independent cross-references |
| Any `app/` or `migrations/` file | Unexpected: `main` gained code changes. Stop, rebase in the worktree, re-run the full suite with the flag on and off, and re-run the upgrade drill. |
| A new migration on `main` | Guest migration `0003` must stay the only child of `0002`. If `main` added its own `0003`, renumber Guest Mode's revision to follow it, set its `down_revision`, and re-test. |

## Step 8: clean up after a successful release

When the PR is merged and the deployment runbook's verification has passed:

```bash
cd ~/docchat-production
git switch main && git pull --ff-only
git worktree remove ../docchat-production-guest        # the development worktree
for b in feat/guest-database feat/guest-authentication feat/guest-data-isolation feat/guest-quotas \
         feat/guest-cleanup feat/demo-document feat/guest-ui feat/guest-observability \
         test/guest-integration docs/guest-release-runbook integration/guest-mode; do
  git branch -d "$b" 2>/dev/null || echo "kept $b (not fully merged - check before using -D)"
done
git push origin --delete integration/guest-mode         # if GitHub didn't delete it on merge
docker rm -f docchat-guest-testdb; docker rmi docchat:guest-rc   # local test resources
```

`git branch -d` refuses to delete unmerged work, so it is safe. Branches that were rebased in
step 4 show as unmerged (their old SHAs differ); delete those with `-D` only after confirming
`main` contains the change.

---

## Proposed PR

**Title:** `feat: Guest Mode for public portfolio demos (disabled by default)`

```markdown
## Summary
Adds an optional **Guest Mode**: recruiters and visitors can try DocChat without credentials in a
temporary, isolated workspace with strict limits and a built-in sample document. It is **off by
default** (`GUEST_MODE_ENABLED=false`): merging and deploying changes nothing for visitors until
the flag is set on the server.

## Motivation
DocChat is a public portfolio project. Today only the admin can use it. Guest Mode makes it
demonstrable while protecting existing data, the VM and the Gemini quota.

## Features
- "Continue as Guest" next to admin "Sign In"; no registration
- Server-side guest sessions (30 min TTL), End Session, expiry countdown
- Per-session isolation of documents, chunks, embeddings and RAG context
- Quotas: questions/session, uploads/session, sessions/IP/day, global questions/day, concurrent
  processing, guest size/page/chunk caps, capped LLM output tokens; HTTP 429 with friendly messages
- Automatic cleanup (every 15 min, immediate on End Session); only hashed daily counters remain
- Built-in original sample PDF "Introduction to Kubernetes and DevOps" (indexed once, no LLM
  credits) with suggested questions, including Arabic
- Guest metrics, Grafana "Guest usage" row, two alerts

## Architecture changes
- `app/access.py`: `Principal` + SQL ownership filters used by listing, de-duplication,
  deletion, vector search and RAG
- `app/guest.py`, `app/quota.py`, `app/cleanup.py`, `app/demo.py`
- `OriginCheckMiddleware` (CSRF defence in depth); hardened system prompt (sources are untrusted)
- No new services, volumes, ports, workflows, compose or Terraform changes

## Database migrations
`0003_guest_sessions` (additive): `guest_sessions`, `guest_quota_counters`,
`documents.owner_type` (default `admin`: all existing documents stay private) and
`documents.guest_session_id` (FK, cascade); sha256 uniqueness becomes per owner. Runs
automatically in `deploy.sh`. The previous release runs on the new schema
(verified with real containers), so app rollback needs no migration reversal.

## Security considerations
- 256-bit tokens; only SHA-256 stored; signed HttpOnly SameSite=Lax cookie; Secure in production
- Expiry enforced in SQL on every request; session fixation protection; guests cannot use `/api`
- Isolation enforced in SQL, not in the UI; foreign and unknown IDs both 404
- Atomic, race-free quotas (row locks / upserts / advisory locks); IPs stored only as HMAC
- No session IDs, IPs, filenames or prompts in metrics or logs
- Prompt injection in uploaded PDFs cannot widen retrieval scope (tested)

## Test results (local, isolated Postgres, mocked LLM)
- `pytest`: 153 passed, 1 skipped with `GUEST_MODE_ENABLED=false` **and** `=true`
- Real-model embedding tests: 4 passed (`RUN_SLOW=1`)
- `scripts/test-upgrade-compat.sh` (previous image → migrate → new image off/on → rollback): PASS
- ruff, shellcheck, promtool (7 rules), Trivy image + IaC (no fixable HIGH/CRITICAL), gitleaks: clean

## Deployment requirements
None to deploy. To enable later: add the `GUEST_*` block to `/opt/docchat/.env`, set
`GUEST_MODE_ENABLED=true` and **recreate** the app container (see
`docs/GUEST_MODE_DEPLOYMENT_RUNBOOK.md`). Reload Prometheus for the new alert rules.

## Rollback plan
1. Feature: `GUEST_MODE_ENABLED=false` + recreate the app container (no rebuild).
2. App: existing automatic rollback or `scripts/deploy.sh --rollback` (no migration reversal).
3. Data: pre-deploy snapshot restore (see runbook). Do **not** `git revert` migration `0003`.

## Breaking changes
None for visitors (flag off). Admin-visible differences: cross-origin POST/DELETE now return 403;
the admin list shows only admin-owned documents (all existing ones are).

## Reviewer checklist
- [ ] Every data path takes a `Principal` (`grep -n "principal=" app/`)
- [ ] Retrieval query includes `readable(principal)` before `ORDER BY distance LIMIT k`
- [ ] Migration 0003 is additive; downgrade keeps admin rows
- [ ] Quota SQL is single-statement and conditional
- [ ] Cleanup only deletes `owner_type='guest'`; uses `SKIP LOCKED` + advisory lock
- [ ] No secrets, tokens or IPs in logs/metrics; labels are fixed enums
- [ ] UI: no inline JS; output escaped; works with the flag off (no guest elements)
- [ ] Deployment runbook sections B, C, J reviewed before merge
```
