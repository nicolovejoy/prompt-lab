# Data & access model

How project data is stored, how public and private data are separated, and who can read each store. Reviewed 2026-12-04.

## Storage: one database, three trust tiers

Everything lives in `~/.claude/prompt-history.db` — local SQLite, one copy per machine (the laptop is the only one in use since the mini was shut down 2026-09-25) — accessed through the `store/` abstraction (`KnowledgeStore` ABC; SQLite backend by default, Turso HTTP backend for the cloud; `get_store()` selects via the `GROUND_CONTROL_STORE` env var). Tables fall into three tiers by how far they travel:

1. **Raw / private — never leaves your machines.** `prompts`, `sessions`, `commits`. `sync_to_turso.py` deliberately does NOT push raw prompts or sessions. Actual prompt text exists only on the machine it was typed on. Turso has no `prompts`, `sessions` or `commits` table at all.
2. **Processed / private — synced to Turso, auth-gated.** `daily_summaries`, `weekly_rollups`, `project_snapshots`, `review_snapshots`, `project_workspaces`, `api_usage`, `api_costs`, `claude_code_usage`, `model_prices` and `price_checks` (the dated price table and the nightly pricing-page check's record), `project_aliases`, and `nightly_runs` (the pipeline's own run record, pushed as a separate step after the publish stage). Claude-generated summaries that may contain project detail; visible on the cloud dashboard only after login.
3. **Public — synced to Turso, served with no auth.** `public_session_summaries`, `public_weekly_rollups`. Scrubbed, de-identified text only.

The Turso cloud DB is isolated in its own `promptlab` group (own signing key), so its token can't be derived from any other Turso group.

### Exception to the flow — the cloud-direct tables

Some processed/private tables are **written cloud-direct**: an endpoint inserts straight into Turso, with no local-SQLite copy and no `sync_to_turso.py` leg. This is deliberate and is now the default for anything the dashboard itself writes. The cost pipeline's pull/sync split drifted for a month because local was authoritative and the sync half silently didn't run; a table with no local counterpart structurally cannot drift. `sync_to_turso.py` must never learn to write these — the fix for "the cloud and local disagree" is *no second copy*, not skip-logic in the sync.

They are not in `TursoStore.migrate()` either; each has an idempotent `scripts/create_*.py` (or equivalent DDL) that is safe to re-run. None of them touch the `public_*` tables.

- **`page_views`** (issue #9, visitor tracking). The public `POST /api/beacon` collector inserts here. Rows are anonymous by construction: no cookies, raw IP never stored, `visitor_hash` = truncated `sha256(BEACON_SALT | UTC-date | ip | UA)` that rotates daily. `BEACON_SALT` is independent of `AUTH_SECRET` (Phase 2 §2.0/§2.3) — no fallback, and a hit is dropped rather than salted with anything else if it's unset. The write endpoint is public but hardened (site derived from the `Origin` header, never client-supplied; bot UAs + localhost origins dropped; 2 KB body cap; opaque 204 on every outcome). Read via the auth-gated `GET /api/visitor_overview` (`#/visitors`). DDL: `scripts/create_page_views.py`. **Browser automation is labelled, not dropped (issue #52):** `agent = 1` when the hit carries `navigator.webdriver` (sent by `beacon.js`), the `pl_agent` localStorage/query-param kill-switch, or an `X-Test-Agent` header; every visitor-facing read filters `agent = 0`. That is a filter on a write-time label, not a read-time exclusion list. **Rows written before 2026-08-17 are unlabelled and may include test traffic** — the beacon stores no UA and no IP, so retroactive identification is structurally impossible and no backfill exists.
- **`health_email_state`**. Key-value state for the daily health email (currently `paused_until`). Written only by `web/api/health_report.py`. DDL: `scripts/create_health_state.py`.
- **`uptime_daily`**. One row per monitor per day, written only by `web/api/health_report.py` on its cron send path. UptimeRobot is the sensor and keeps three months; this table keeps the history. It is never backfilled: a gap is missing data. DDL: `scripts/create_uptime_daily.py`.
- **`issue_categories`** (retired 2026-09-28). Cached one LLM classification per GitHub issue for the Todos by-type view, which was removed along with its writer and `scripts/classify_issues.py`. The table is left in place, unread and unwritten.
- **`project_metadata`** (issue #23). Per-project `category` / `private` / `public_counts`, keyed by canonical project name (aliases are folded before writing). Written by `POST /api/project_metadata` (admin only), read by `GET /api/project_metadata` and folded into `GET /api/overview`. DDL: `scripts/create_project_metadata.py`. The local `projects` table keeps its own `status`/`category` for the local pipeline; the two are independent and never sync. The cloud table still has a `status` column that nothing reads or writes since 2026-10-09: active now means worked on in the last 7 days.

**`project_metadata.private` is cosmetic, not an access control.** It drives a hide-toggle and a muted treatment in the dashboard UI. It does *not* gate the API: any holder of the reader secret gets every field of every project regardless. It is also *not* the public-data gate — that remains the `public_*` tables + `docs/public-allowlist.txt` + the consumer's MDX manifest (see below). Real per-user confidentiality is Garm's job (#24). Do not grow a second meaning into this flag; a `private` column that looks authoritative but isn't is the same mistake the `PUBLIC_PROJECTS` read-time allowlist was, and that was deleted for exactly this reason.

## Public vs private: what makes "public" safe

Three layers:

1. **Raw text never syncs** — it can't leak from the cloud because it was never uploaded.
2. **Processed summaries are auth-gated** — synced, but only visible after login.
3. **Public tables are scrubbed-by-construction.** Written ONLY through reviewed, git-committed drafts and the deliberate `scripts/publish_public_draft.py` publish step (plus the historical `scripts/backfill_public_*.py` one-shots) — never by `/handoff` (its public-write steps were removed 2026-06-13), the synthesizer, or sync (`sync_to_turso.py` only propagates existing rows). The safety property is not "human-authored" (backfill text is Claude-authored too) but "**reviewed, git-committed literal, published by a deliberate per-project one-shot**."

The public endpoint has **no read-time allowlist** — it serves whatever rows exist. Safety therefore rests entirely on the write-time discipline above, plus two curation gates with no third drifting copy:

- **Which projects are public** = the consumer's MDX manifest (`selected-projects` `content/projects/*.mdx`), the single source of truth.
- **What's in the producer tables** = reconciled to exactly that manifest. The allowlist is `docs/public-allowlist.txt`, 10 keys as of 2026-11-02: `anomatom, bakerylouise, ibuild4you, musicforge, prntd, prompt-lab, raconte, selected-projects, showcase, songscribe`. `publish_public_draft.py` refuses a project that is not on it.

**Join-key gotcha:** the `project` column in the public tables is the consumer's **historyKey**, NOT the display slug. `showcase` renders as "rocksculpture". A slug-based purge would delete the wrong rows — always reconcile against historyKeys. Use `scripts/unpublish_public.py <project> [--apply]` (alias-aware, dry-run by default, deletes from both local + Turso) to pull a project.

**Drift guard:** `scripts/check_public_allowlist.py` is the backstop. It compares the distinct projects in BOTH stores (local + Turso — they diverge, since sync only upserts) against `docs/public-allowlist.txt` (the prompt-lab mirror of the manifest historyKeys), resolves aliases, and reports any public row outside the allowlist. Report-only — never deletes; `--fix` prints (does not run) the `unpublish_public.py` commands. Exit 0 complete and clean / 10 confirmed drift / 2 allowlist missing / 3 incomplete (missing or partial credentials) / 4 operational failure. Python crashes use a separate failure status and must never be classified as drift. When the manifest changes, update `docs/public-allowlist.txt` and note the date. `/readup` runs the audit at the start of every session in this repository.

## Who accesses each store, and how

1. **You, locally** — full read of the SQLite DB on the machine (`sqlite3` is allow-listed in `~/.claude/settings.json`). The nightly pipeline runs on the laptop via launchd, and nowhere else.
2. **Cloud dashboard (https://prompt-labs.org)** — cookie auth (`web/auth_helper.py`): an HMAC-SHA256-signed token carrying `{exp, role, email}`, 30-day expiry, `HttpOnly` + `SameSite=Lax` + `Secure` in prod. **Production is Google OAuth exclusive** (`web/api/login.py` + `callback.py`): `ADMIN_EMAILS` → `admin` (full access incl. Ask/LLM), `READER_EMAILS` → `reader` (browse-only, no Ask, no metadata edits), admin wins on overlap, any other verified Google account → readable 403. **Previews keep a password login** as break-glass (`AUTH_SECRET`, admin only — `AUTH_READ_SECRET`/reader password was deleted from Vercel in §2.3), since Google won't register a wildcard `*.vercel.app` redirect URI; the unauthenticated `GET /api/login` 401 body's `password_login`/`google_login` flags tell the frontend which form to render, so a preview never shows a Google button that would silently log you into prod (issue #30). Every `/api/*` route requires a valid cookie (401 otherwise) EXCEPT `public_history`.
3. **Public endpoint** (`GET /api/public_history?project=<name>`, `web/api/public_history.py`) — unauthenticated, anyone, alias-aware, 1-hour cache, serves only the two public tables. Sole consumer: `selected-projects` (https://PianoHouseProject.org).

## How access is granted (secrets)

- **Local dev:** 1Password `dev-secrets` vault → `op://` refs in `env.tpl` → `op inject` → gitignored `.env.local`. Keys: `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, `AUTH_SECRET`, `BEACON_SALT`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `ADMIN_EMAILS`, `READER_EMAILS`, `ANTHROPIC_API_KEY`.
- **Production:** Vercel env vars on the `prompt-lab` Vercel project.
- **No separate dev/prod DB** — both point at the one `promptlab`-group Turso DB; the boundary is the credential, not the database.

## Data flow, end to end

```
Claude Code hooks ─→ local SQLite (raw: prompts/sessions/commits)
                         │
   synthesizer / handoff-full ─→ processed tables (summaries, rollups, costs)
                         │
        sync_to_turso.py ─→ Turso  (processed + public; NEVER raw prompts/sessions)
                         │                    │
   cloud dashboard ──────┘ (auth-gated)       └──→ /api/public_history (no auth)
   prompt-labs.org                                  → selected-projects / PianoHouseProject.org

   drafts/ ─→ review ─→ scripts/publish_public_draft.py ─→ public_* tables (reviewed, per-project, deliberate)
```

## Public endpoint and aliases: detail

Moved out of `CLAUDE.md` on 2026-12-04, unchanged. `CLAUDE.md` keeps the short form.

- `web/api/public_history.py` — unauthenticated `GET /api/public_history?project=<name>` for portfolio About pages. No read-time allowlist: it serves whatever rows exist in `public_session_summaries` / `public_weekly_rollups`, which are safe-by-construction (written only by the reviewed, git-committed draft-to-artifact flow — `scripts/draft_public_refresh.py` → human review → `scripts/publish_public_draft.py`, plus the original `scripts/backfill_public_*.py` one-shots — never by `/handoff`, the synthesizer, or raw sync). The allowlist (`docs/public-allowlist.txt`) is a 10-key **write-time publish gate**, not a read gate — `publish_public_draft.py` refuses to publish an off-list project, and `check_public_allowlist.py` audits published rows against it. Current keys: `anomatom, bakerylouise, ibuild4you, musicforge, prntd, prompt-lab, raconte, selected-projects, showcase, songscribe` (`anomatom` added 2026-11-02; `raconte` added 2026-10-17; `am-i-an-ai` dropped 2026-07-21 when the site removed lojong and its rows were unpublished). The table `project` column is the consumer's historyKey, NOT the display slug. The invariant to preserve is "never write un-scrubbed text into the public_* tables." Curation of *which* projects appear publicly is the consumer's job — the `selected-projects` MDX manifest (`content/projects/*.mdx`) is the single source of truth for the public site. Unknown project → empty `200`. **Read-time counts projection (2026-07-21):** for a project with `project_metadata.public_counts=1`, the endpoint additionally overlays counts-only weekly rows projected from the private `weekly_rollups` (numeric columns only — no prose can leak) on weeks lacking a published prose row. Opt in via `scripts/seed_public_counts.py`.
- `project_aliases` table + `scripts/alias.py` CLI — project renames are non-destructive: aliases stay in the table, rows keep their original `project` value, and every read expands `WHERE project = ?` into `WHERE project IN (canonical, …aliases)` via `store.expand_project()` / `web.turso_helper.resolve_project_names()`. Run `python scripts/alias.py add <old> <new>` to alias; run `python sync_to_turso.py` to propagate to the cloud dashboard. Design rationale in `docs/alias-layer-plan.md`.
