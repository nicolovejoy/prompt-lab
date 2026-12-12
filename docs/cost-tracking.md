# Cost tracking (issue #2)

Per-project Anthropic API spend and Claude Code activity, pulled nightly from
the Admin API, synced to Turso, rendered on each project's detail page.

## Architecture

```
                 ┌─────────────────────────────┐
                 │ Anthropic Admin API         │
                 │ (ANTHROPIC_ADMIN_KEY)       │
                 └──────────────┬──────────────┘
                                │ 3 endpoints
       ┌────────────────────────┼────────────────────────────┐
       │                        │                            │
  /usage_report/messages   /cost_report (by         /usage_report/claude_code
  (tokens × model)         workspace_id,             (per-user-per-day, one
                           description, daily)       request per date)
       │                        │                            │
       ▼                        ▼                            ▼
  api_usage                api_costs                  claude_code_usage
  (per-model               (per-description           (per-actor activity
   tokens + computed        list-price USD,            + estimated costs;
   USD via model_prices)    parsed dimensions)         currently empty —
                                                       see "Open" below)
       │                        │                            │
       └────────────────────────┴────────────────────────────┘
                                │ sync_to_turso.py
                                ▼
                          Turso (cloud)
                                │
                                ▼
                  GET /api/cost_timeline?project=…
                                │
                                ▼
                      CostChart (30d bar chart)
                      CostDetailPage (drill-down,
                          #/project/<name>/cost)
```

## Operational checklist

A fresh install or new machine needs all four steps. Once seeded, the nightly
pipeline (`workflow/com.promptlab.nightly.plist` → `nightly_pipeline.py`,
daily at 02:30) handles incremental pulls. Its first stage is the price check,
ahead of the cost pull (see "Model prices" below).

**The nightly run pulls AND syncs** (`nightly_pipeline.py`: `pull_api_costs.py`
early, after the price check and the scrub, and `sync_to_turso.py --days 7` as the unconditional last stage). This coupling is load-bearing: the pull writes
only to local SQLite, but the cloud dashboard reads Turso. Before 2026-06-25 the
agent ran the pull alone, so local ran ~a month ahead of Turso and the dashboard
showed a stale, partially-`__unmapped__` snapshot while local was correct. If the
dashboard ever looks stale again, suspect the sync half: check `pull_api_costs.log`
for the "Syncing last 7 days" block, and compare local vs Turso
`SELECT MAX(date) FROM api_costs`.

1. **Mint an admin key.** Console → Settings → Admin Keys; format `sk-ant-admin-…`.
   Store in 1Password at `op://dev-secrets/admin-cost-tracking-2026-05/credential`
   and surface it as `ANTHROPIC_ADMIN_KEY` in the local env (`.env.local`).

2. **Seed `project_workspaces`.** Edit the mappings in
   `scripts/seed_project_workspaces.py` and run it. The table maps each
   Anthropic `workspace_id` to a canonical project name many-to-one; unmapped
   data lands in `__unmapped__` (the pull script prints any new unmapped IDs
   at the end of each run, so you'll notice).

3. **First pull.** `python pull_api_costs.py` with no args uses the auto-window
   (since `min(MAX(pulled_at))` across the three cost tables, minus a 1h buffer;
   7-day fallback when tables are empty). For a manual backfill, pass
   `--start YYYY-MM-DD --end YYYY-MM-DD`.

4. **Sync to Turso.** `python sync_to_turso.py` (or `--dry-run` to preview).
   Batched upserts, idempotent on `INSERT OR REPLACE`. The dashboard then
   picks up the new data on its next request — no separate redeploy needed.

## Critical gotchas

- **Admin API amounts are in cents, not dollars.** Both `cost_report` and
  `claude_code` endpoints return `amount` in "lowest units" of the currency.
  `pull_api_costs.py` divides by 100 at parse time so `cost_reported_usd`
  and `estimated_cost_usd` are genuinely USD. Background:
  [memory/project_admin_api_costs.md][1]. Tested in
  `scripts/test_cost_pipeline.py`.

- **Turso HTTP float encoding is asymmetric.** Floats go as raw JSON numbers,
  integers go as strings. `_turso_value()` in `store/turso_store.py` handles
  this; don't change without re-reading [memory/project_turso_float_encoding.md][2].

- **`amount`-aggregated `cost_report` rows already include Claude Code
  subscription-equivalent tokens** at list price. If you're trying to
  reconcile against the Console invoice, subtract `claude_code_usage` rows
  where `customer_type='subscription'`.

- **Prices live in a table, and an unknown model computes as `$0`.** There is no
  fallback to a sibling model's price, on purpose: a quiet wrong number is worse
  than a loud zero. See "Model prices" below.

- **`pulled_at` is insertion time, not data date.** `MIN(MAX(pulled_at))` is
  used for the auto-window; if a previous run partially failed, the table
  that didn't get written has an older `pulled_at` and the next run
  re-fetches the lagging window.

## Model prices

Prices are cents per million tokens (`$0.125 / MTok` is `12.5`), kept in two
tables that exist locally and in Turso:

- `model_prices` — PK (model, effective_date). `model` is a family slug: the
  API model id lowercased with one trailing `-YYYYMMDD` or `-latest` removed, so
  `claude-haiku-4-5-20251001` is `claude-haiku-4-5`. Columns: `input_cents`,
  `output_cents`, `cache_write_5m_cents`, `cache_write_1h_cents`,
  `cache_read_cents`, `source` (`seed`, `page` or `manual`), `created_at`. The price in
  force for a model on day D is its row with the greatest `effective_date <= D`,
  so a change adds a row and the old row keeps pricing the days before it. A
  NULL cache price falls back to a multiple of `input_cents`: 1.25 for a
  5-minute write, 2.0 for a 1-hour write, 0.1 for a read.
- `price_checks` — PK date (the Pacific lab day). One row per day's check:
  `outcome` (`ok`, `refused` or `failed`), `models_seen`, `changes` (JSON list
  of `{model, field, old, new}`), `unpriced` (JSON list of raw model ids) and
  `note`. A same-day `ok` row is never overwritten by a `refused` or `failed`
  one; anything else replaces.

A fresh local store is seeded with the eight models the old hand-kept dict held,
dated `1970-01-01` so they price all history. Turso is not seeded; it gets the
rows through `sync_to_turso.py`. Code: `pricing.py` (parser, slug rule, price
book) and `refresh_prices.py` (the check).

**The nightly check.** `price-check` is the nightly's first stage, ahead of
`cost-pull`, so that night's pull already prices with the new rates. It fetches
https://platform.claude.com/docs/en/about-claude/pricing.md with stdlib
`urllib` (30-second socket timeout) and reads the first markdown table whose
header has `Model`, `Base input tokens` and `Output tokens`. Cache columns are
found by header text, not position. In a price cell the first
`$<number> / MTok` counts and `<sup>` footnotes are ignored. A page with no such
table is a parse error.

What it does with the parsed models, in order:

1. **Guards.** Any of these writes a `refused` row with the reason in `note`,
   changes no price and exits 1: fewer than 8 models parsed; an input or output
   price not greater than 0; a model already in the table whose input or output
   price would move by more than a factor of 3 in either direction.
2. **Apply.** A model not in the table is inserted at `1970-01-01` with
   `source = 'page'` and is not a change. A model whose input and output match
   but whose stored cache prices are NULL has them filled in place. A model
   where any of the five prices differs from a stored value gets a new row dated
   today (Pacific) with the page's prices, and one `changes` entry per field
   that moved. A model in the table and absent from the page is left alone.
3. **Unpriced.** The distinct `model` values in `api_usage` over the last 30
   days (today counts) whose family has no price row, skipping empty and
   `unknown`. They go in the `ok` row's `unpriced` list.

A fetch or parse error writes a `failed` row and exits 1. Neither a failed nor a
refused check stops any other nightly stage; the night is recorded as partial and
the cost pull prices with the table as it stood. The nightly's network gate
probes `api.anthropic.com`, while this stage fetches `platform.claude.com`, so
the gate can pass and the fetch still fail; the next night retries.

Changes and the factor-of-3 guard are measured against the price in force the day
before today, not today, so a rerun on the same day records the same changes
instead of finding its own new row and erasing the record. One consequence: when
a large move is applied by hand, a plain run later that same day (the nightly)
still refuses it, and that night reads partial. The next day is clean.

**On the dashboard.** The Costs page asks `/api/cost_overview?prices=1`, which adds a
`prices` object built by `web/price_helper.py` from the two tables in Turso: the
price in force today for each model (dollars per million tokens, cache fallbacks
applied, plus the date and the old input and output prices when a change row is in
force), the date of the newest `ok` check (the heartbeat's query) and the newest check of any outcome. The
page lists the models with spend in the window; a model with no row reads "no
price". The line under the list is plain only when the newest `ok` check is at
most 3 days old and no refused or failed check came after it. A read that fails
says so and shows no prices. The home page's spend tile calls the same endpoint
without `prices=1` and does not pay for the two extra queries.

**Running it by hand.** A dry run writes nothing, though it still opens and
migrates the local store, which creates the tables and seeds an empty
`model_prices`:

```bash
.venv/bin/python refresh_prices.py --dry-run
```

It fetches the live page and prints the rows it would write, the changes and the
unpriced models. `--file PATH` reads the page from a file instead of the network;
`scripts/fixtures/pricing-page-2026-12-11.md` is a checked-in copy. An argument it
does not know is refused rather than ignored, so a typo cannot become a live
write. After a `refused` row for a large move, read the page, and if the move is
real rerun without `--dry-run` and with `--allow-large-move`. That flag skips only
the factor-of-3 guard; the nightly never passes it.

**What the health email says.** The `price check` heartbeat grades the newest
`ok` row in `price_checks`, red once that row is 3 days old. It counts only `ok` rows, so a
broken parser cannot read as fresh. Three more problem lines come from the same
table:

- `prices changed 2026-12-14: claude-opus-5-5 input $4 → $3 per MTok`, for each
  `ok` check that moved a price, on its day and the two after.
- `no price for claude-foo-9: its spend computes as $0`, one per model in the
  newest `ok` row's `unpriced` list.
- `price check 2026-12-14 refused: <note>` (or `failed`), when the newest row is
  not `ok`.

If Turso cannot be read the email says `could not check prices (<error name>)`,
never silence.

**How a row is priced.** `pull_api_costs.py` loads the table once per pull and
prices each usage row at the price in force on its date: input at the input
price, cache reads at the read price, 5-minute and 1-hour cache writes each at
their own write price (the usage API reports the two write counts separately),
output at the output price. `api_usage.cache_creation_tokens` stays the sum of
the two write counts. `claude_api.estimate_cost_cents`, the per-call estimate
`synthesizer.py` logs, uses the same lookup. A model with no row is `$0.0`, with
one warning per process, and shows in the health email.

**Stored rows are not recomputed.** A price change does not rewrite
`cost_computed_usd` on rows already pulled, so computed-versus-reported steps on
the day a price changes. To reprice history, re-pull the window with
`pull_api_costs.py --start YYYY-MM-DD`.

**Haiku 5.5 is approximated.** The page lists Haiku 5.5 twice, one row for
prompts up to 100,000 tokens and one for prompts over it. Both slug to
`claude-haiku-5-5`, and the first row wins, so usage over 100,000 tokens is
priced at the lower tier. `api_usage` rows are daily totals per model, so they
cannot be split by prompt size.

**Adding a price by hand.** Some models never get a row from the page: a retired
model the page has dropped, or an API id whose family slug matches no display
name on the page. When the email says `no price for X` and the nightly check
cannot fill it, add a row with `source = 'manual'`. Give the family slug as
`model`, prices in cents per million tokens, and an `effective_date` of
`1970-01-01` when the price holds for all history (otherwise the first day it
applies). A cache price left out falls back to its multiple of `input_cents`.
Run from the repo root, with the model and prices changed to the real ones:

```bash
.venv/bin/python -c "from store import get_store; s = get_store('sqlite'); s.migrate(); s.upsert_model_price(model='claude-foo-9', effective_date='1970-01-01', input_cents=300.0, output_cents=1500.0, source='manual'); s.close()"
```

A normal `sync_to_turso.py` run, or the next nightly, then carries the row to
Turso.

## Tables (canonical schema in `store/sqlite_store.py`)

- `api_usage` — UNIQUE(date, workspace_id, model). Token counts + computed USD.
- `api_costs` — UNIQUE(date, workspace_id, description). Reported USD with
  parsed `model`, `cost_type`, `token_type`, `service_tier`, `context_window`,
  `inference_geo`.
- `claude_code_usage` — UNIQUE(date, actor_kind, actor_id, model). Per-actor
  metrics repeated across model rows for the same actor on the same day —
  duplication is intentional; aggregation queries must SUM.
- `project_workspaces` — PK workspace_id. Many-to-one mapping to project.

## Dashboard endpoint

`GET /api/cost_timeline?project=<name>&since=<date>&until=<date>&include=claude_code&detail=1`

- Auth-gated (`is_authenticated` cookie/header check). Cost data is never
  exposed via `/api/public_history`.
- Default response: `{costs: [...], usage: [...]}` grouped by (date, model).
- `?include=claude_code` adds `claude_code: [...]` grouped by
  (date, customer_type, model).
- `?detail=1` adds `detail: [...]` ungrouped by token_type, service_tier,
  context_window, etc., for the CostDetailPage drill-down at
  `#/project/<name>/cost`.

## Per-project Anthropic workspaces (status)

All active projects now have their own Anthropic workspace + API key, mostly
so each project's cost shows up under its own `workspace_id` in the Admin API
output. Shared keys collapse traffic into `__default__` and lose attribution.

- [x] notemaxxing — workspace + key live, seeded 2026-05-24
- [x] prntd — workspace created, seeded 2026-05-24 (key wiring TBD)
- [x] musicforge — workspace created, seeded 2026-05-24 (no SDK in code yet)
- [x] prompt-lab — seeded 2026-05-17
- [x] ibuild4you — seeded 2026-05-17

All workspace → project mappings live in `scripts/seed_project_workspaces.py`. Re-run after adding a new mapping; idempotent.

## Open

- **Claude Code Analytics returns 0 actors** for the "Cooking with Nico" org.
  Claude Code subscription auth may still be tied to the individual account
  rather than the org. If/when it flows through, `claude_code_usage`
  populates automatically — no code change needed.

- **Drill-down filters.** `CostDetailPage` has model + token-type filters and
  a window selector. Future: per-day expandable rows showing which
  descriptions made up that day's cost.

[1]: ../../../.claude/projects/-Users-nico-src-prompt-lab/memory/project_admin_api_costs.md
[2]: ../../../.claude/projects/-Users-nico-src-prompt-lab/memory/project_turso_float_encoding.md
