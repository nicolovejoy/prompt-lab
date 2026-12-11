# Price table refresh and heartbeat

Date: 2026-12-11. Branch: `claude/price-table-refresh`. No separate spec; the
"Design" section below is the spec.

## Goal

Model prices stop being a hand-kept dict. A nightly step reads Anthropic's
published pricing page, applies any change to a dated price table, and records
the check. The health email reports a stale check, a price change, a refused
check and any model in use that has no price. The dashboard rendering of prices
is a later change and is NOT part of this plan.

## Design

### Units and keys

- Prices are **cents per million tokens**, stored as REAL (the unit the old
  `PRICING` dict used; `$0.125 / MTok` is `12.5`).
- A price row is keyed by a **family slug**: lowercase, the display name with
  spaces and dots turned into dashes. `Claude Opus 4.6` is `claude-opus-4-6`.
- `family_slug(model_id)` turns an API model id into that key: lowercase, then
  strip one trailing `-YYYYMMDD` (8 digits) or `-latest`.
  `claude-haiku-4-5-20251001` is `claude-haiku-4-5`;
  `claude-sonnet-4-20250514` is `claude-sonnet-4`.
- Lookup is an exact match on the family slug. **There is no prefix or sibling
  fallback.** A model with no row is unpriced: its cost is `0.0`, a warning is
  printed once per process, and the health email names it.

### Tables (local SQLite and Turso, identical columns)

```sql
CREATE TABLE IF NOT EXISTS model_prices (
    model TEXT NOT NULL,              -- family slug
    effective_date TEXT NOT NULL,     -- YYYY-MM-DD, Pacific lab day
    input_cents REAL NOT NULL,
    output_cents REAL NOT NULL,
    cache_write_5m_cents REAL,        -- NULL = not known, use the multiplier
    cache_write_1h_cents REAL,
    cache_read_cents REAL,
    source TEXT NOT NULL,             -- 'seed' | 'page'
    created_at TEXT NOT NULL,         -- UTC ISO
    PRIMARY KEY (model, effective_date)
);

CREATE TABLE IF NOT EXISTS price_checks (
    date TEXT PRIMARY KEY,            -- YYYY-MM-DD, Pacific lab day of the check
    checked_at TEXT NOT NULL,         -- UTC ISO
    outcome TEXT NOT NULL,            -- 'ok' | 'refused' | 'failed'
    models_seen INTEGER NOT NULL DEFAULT 0,
    changes TEXT NOT NULL DEFAULT '[]',   -- JSON list, see below
    unpriced TEXT NOT NULL DEFAULT '[]',  -- JSON list of raw model ids
    note TEXT
);
```

- The price in force for a model on day D is the row with the greatest
  `effective_date <= D`.
- Seed rows use `effective_date = '1970-01-01'` so they price all history.
- NULL cache prices fall back to multipliers of `input_cents`: 5-minute write
  `1.25`, 1-hour write `2.0`, read `0.1`.
- A `changes` entry is `{"model": slug, "field": "input_cents", "old": 400.0, "new": 300.0}`,
  one per field that moved.
- `price_checks` upsert rule: a same-day `ok` row is never overwritten by a
  `refused` or `failed` row. Anything else replaces.

### The page

- URL: `https://platform.claude.com/docs/en/about-claude/pricing.md` (markdown).
- A copy fetched 2026-12-11 is checked in at
  `scripts/fixtures/pricing-page-2026-12-11.md`. Tests parse that file. **No test
  touches the network.**
- The price table is the first markdown table whose header row has cells
  `Model`, `Base input tokens` and `Output tokens`. Columns are found by header
  text, not position: `5m cache writes`, `1h cache writes`,
  `Cache hits and refreshes`. No such table is a parse error.
- Model cell: drop everything from the first ` (` on, then slug it.
- Price cell: the first `$<number> / MTok`; `<sup>…</sup>` footnotes are ignored.
- Two rows that slug to the same key (Haiku 5.5 has a row per prompt size): the
  **first row wins**. This is a known approximation, stated in a comment.

### A check (`refresh_prices.py`)

1. Fetch the page (stdlib `urllib`, `User-Agent: prompt-lab-price-check`,
   socket timeout 30s). A fetch or parse error writes a `failed` row with the
   error in `note` and exits 1.
2. Guards. Any of these writes a `refused` row with the reason in `note`,
   changes no price, and exits 1:
   - fewer than 8 models parsed;
   - a parsed input or output price that is not greater than 0;
   - a model already in the table whose input or output price would move by
     more than a factor of 3 in either direction.
3. Apply, comparing each parsed model to its price in force today:
   - not in the table: insert with `effective_date = '1970-01-01'`,
     `source = 'page'`. Not a change.
   - input and output equal, stored cache prices NULL: fill the cache prices on
     the existing row, set `source = 'page'`. Not a change.
   - any of the five prices differs from a non-NULL stored value: upsert a row
     with `effective_date = today` (Pacific lab day), `source = 'page'`, all
     five prices from the page, and record one `changes` entry per field.
   - a model in the table and absent from the page: left alone.
4. `unpriced`: distinct `model` values in `api_usage` over the last 30 days
   whose family slug has no price row after step 3. Skip empty and `unknown`.
5. Write the `ok` row. Print a short summary. Exit 0.

`--dry-run` does everything except write, and prints what it would do.
`--file PATH` reads the page from a file in place of the network.

### Nightly

A new first stage, before `cost-pull`, so that night's pull uses new prices:

```python
Stage("price-check", [py, "refresh_prices.py"], timeout=120),
```

No `needs`, no `condition`, nothing needs it. Its failure must not stop any
other stage.

### Cost computation

- `pull_api_costs._compute_usd` prices against the table, on the usage row's
  date, with real cache prices: cache reads at `cache_read_cents`, 5-minute
  writes at `cache_write_5m_cents`, 1-hour writes at `cache_write_1h_cents`.
  The usage API row carries the 5-minute and 1-hour write counts separately
  (`cache_creation.ephemeral_5m_input_tokens`, `ephemeral_1h_input_tokens`);
  price each at its own rate. The stored `cache_creation_tokens` column stays
  the sum; no schema change to `api_usage`.
- The other `_compute_usd` call site (near `pull_api_costs.py:460-474`) has no
  split; price its cache creation at the 5-minute rate.
- Prices are loaded from the store once per pull, not once per row.
- `claude_api.estimate_cost_cents` (a log estimate used by `synthesizer.py`)
  uses the same lookup. An unknown model is `0.0` with a one-time warning. It
  no longer borrows the Opus price.
- Stored `cost_computed_usd` rows are not recomputed by this change.

### Health email

- Heartbeat: `("price check", "SELECT max(date) AS d FROM price_checks WHERE outcome = 'ok'", 3)`,
  added to `ARTIFACT_CHECKS` in `web/artifact_checks.py` (the table exists
  locally and in Turso, so it is also a nightly claim).
- Three more problem lines, all above the separator, read from `price_checks`:
  - a price change: for each `ok` row with a non-empty `changes` list dated
    within the last 3 lab days, key `price-change:<date>`, text such as
    `prices changed 2026-12-14: claude-opus-5-5 input $4 → $3 per MTok`;
  - an unpriced model, from the newest `ok` row: key `unpriced:<model id>`,
    text such as `no price for claude-foo-9: its spend computes as $0`;
  - a refused or failed check, when the newest row is not `ok`: key
    `price-check:<date>`, text carrying the outcome and the `note`.
- A read that fails reports "could not check prices". It is never silent and
  never reads as fine.

## Global Constraints

- Python is `/Users/nico/src/prompt-lab/.venv/bin/python` (the worktree has no
  venv). Lint is `/Users/nico/src/prompt-lab/.venv/bin/ruff check . --exclude .venv`
  and must pass (ruff is pinned to 0.15.22).
- Tests are standalone runners in `scripts/test_*.py`, in the style of
  `scripts/test_cost_pipeline.py` (a `@test` decorator, PASS/FAIL lines, exit 1
  on any failure). Not pytest. Before committing, run the files you touched and
  then the whole set: `for f in scripts/test_*.py; do /Users/nico/src/prompt-lab/.venv/bin/python "$f" || echo "FAILED $f"; done`.
- No test uses the network, the real history database or Turso. Stores in tests
  are `SqliteKnowledgeStore(db_path=":memory:")`.
- Never read `.env` files or any secret. Never run `sync_to_turso.py`,
  `nightly_pipeline.py`, `pull_api_costs.py` or `refresh_prices.py` against live
  services, except `refresh_prices.py --dry-run --file <fixture>`.
- Never run install or setup scripts. Never push. Commit on the current branch
  only, in the worktree `/Users/nico/src/prompt-lab-prices`.
- Turso never gets a `prompts`, `sessions` or `commits` table. Never add a sync
  leg for `page_views`, `health_email_state`, `project_metadata`,
  `issue_categories` or `uptime_daily`.
- A check that cannot run reports "could not check", never "fresh". An empty
  table is stale.
- Days are bucketed in `America/Los_Angeles`; timestamps are stored in UTC.
- `web/` is deployed on its own and cannot import modules from the repo root.
- Comments say why, in plain sentences. No issue or PR numbers in new comments.
- End every commit message with:
  `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`
- Read `docs/traps.md` before changing a sync leg, the nightly's stages or a
  health check.

## Tasks

### Task 1: Price tables and store methods

Files: `store/base.py`, `store/sqlite_store.py`, `store/turso_store.py`, a new
`scripts/test_model_prices.py`.

- Add both tables from "Tables" to the migrations of the SQLite and Turso
  stores, with identical columns.
- Add to the `KnowledgeStore` ABC and both backends:
  - `upsert_model_price(*, model, effective_date, input_cents, output_cents, cache_write_5m_cents=None, cache_write_1h_cents=None, cache_read_cents=None, source)`:
    insert or replace on `(model, effective_date)`; sets `created_at`.
  - `get_model_prices()`: every row as a dict, ordered by model then
    `effective_date`.
  - `upsert_price_check(*, date, checked_at, outcome, models_seen=0, changes=None, unpriced=None, note=None)`:
    `changes` and `unpriced` are Python lists, stored as JSON text. Enforces the
    upsert rule (a same-day `ok` row survives a later `refused` or `failed`).
  - `get_price_checks(*, since=None, limit=30)`: rows newest first, with
    `changes` and `unpriced` decoded back to lists.
- Follow how `api_costs` and `nightly_runs` are declared and written in each
  backend; match the Turso backend's own execute and row-decoding helpers.
- Tests (SQLite, in memory): round trip of both tables; replace on the same key;
  two effective dates for one model both kept; the `ok`-survives rule in both
  orders; JSON lists come back as lists; `since` and `limit`. For Turso, follow
  whatever the existing tests do for that backend (look at
  `scripts/test_nightly_runs.py`); if there is a stub pattern, cover the new
  methods with it, and if there is none, say so in the report.

### Task 2: `pricing.py`: parser, lookup, seeding, and the cost functions

Files: a new `pricing.py` at the repo root, `claude_api.py`,
`pull_api_costs.py`, `store/sqlite_store.py` (seeding only),
`scripts/test_cost_pipeline.py`, a new `scripts/test_pricing.py`.

- `pricing.py` holds, with no import of `claude_api` (avoid a cycle):
  - `SEED_PRICES`: the content of today's `claude_api.PRICING`, re-keyed by
    family slug, input and output only. Remove `PRICING` from `claude_api.py`;
    keep the model id constants there.
  - `family_slug(model_id)` and `slug_from_display_name(name)` per "Units and keys".
  - `parse_pricing_page(text) -> dict[slug, dict]` per "The page", each value
    holding the five `*_cents` fields. Raises `PriceParseError` with a message
    that says what was missing.
  - `PriceBook`: built from `get_model_prices()` rows. `price_for(model_id, on_date=None)`
    returns the row in force on that day (today when `None`) or `None`.
    `cost_usd(model_id, on_date, *, input_tokens, cache_read_tokens, cache_write_5m_tokens, cache_write_1h_tokens, output_tokens)`
    applies the NULL-cache multipliers and returns `0.0` with a one-time
    stderr warning for an unpriced model. `has_price(model_id)`.
  - `load_price_book(store=None)`: from the given store, or the default local
    SQLite store when `None`.
- Seeding: when `model_prices` is empty after the SQLite migration, insert
  `SEED_PRICES` with `effective_date = '1970-01-01'`, `source = 'seed'`. Do it
  in the SQLite store only (Turso receives rows through the sync leg).
- `pull_api_costs.py`: `_compute_usd` and both call sites follow "Cost
  computation". Keep the function's name; change its signature as needed and
  update its callers and tests.
- `claude_api.estimate_cost_cents` follows "Cost computation". It must not make
  importing `claude_api` open a database; load lazily on first call, and if the
  store cannot be read, fall back to a `PriceBook` built from `SEED_PRICES`.
- Tests:
  - the fixture parses to at least 20 models; spot checks:
    `claude-opus-5-5` 400 / 2000 / 500 / 800 / 20,
    `claude-opus-4-1` 1500 / 7500 / 1875 / 3000 / 150,
    `claude-haiku-5-5` 10 / 50 / 12.5 / 20 / 1 (first row wins),
    `claude-sonnet-5` 200 / 1000 (footnote markers ignored);
  - a page with no price table, and one with a missing `Output tokens` column,
    raise `PriceParseError`;
  - `family_slug` on dated, `-latest` and plain ids;
  - `price_for` picks the row in force on a date with two effective dates, and
    returns `None` before the first one;
  - `cost_usd` with real cache prices, and with NULL cache prices (multipliers);
  - an unpriced model is `0.0` and warns once;
  - `claude-sonnet-4-20250514` resolves to `claude-sonnet-4` only when that row
    exists; it never borrows `claude-sonnet-4-6`'s price;
  - a fresh in-memory store is seeded, and migrating twice does not duplicate.
- Rewrite the `_compute_usd` tests in `scripts/test_cost_pipeline.py` to the
  new behaviour. The old "input-side tokens sum" and "prefix fallback" tests
  describe behaviour this task removes; replace them, do not keep them passing.

### Task 3: `refresh_prices.py` and the nightly stage

Files: a new `refresh_prices.py` at the repo root, `nightly_pipeline.py`, a new
`scripts/test_refresh_prices.py`, `scripts/test_nightly_pipeline.py` (and
`scripts/test_lean_nightly.py` if it pins the stage list).

- Implement "A check" exactly. Structure it so the logic is testable without
  the network: a pure `plan_refresh(parsed, current_rows, today) -> (writes, changes)`
  or similar, a `run_check(store, page_text, today, dry_run)` that applies it,
  and a thin `main()` that fetches. `main()` calls `load_env()` only if it needs
  to; it needs no API key.
- Lab day comes from `America/Los_Angeles`, the same way `nightly_pipeline.py`
  gets it.
- Add the stage from "Nightly" as the first entry of `build_stages`. Update the
  module docstring's stage list and any test that pins stage names or order.
- Tests: the fixture against a seeded store gives outcome `ok`, no `changes`,
  cache prices filled on seed rows, new models inserted at `1970-01-01`; a
  second run is a no-op with the same result; a moved price writes a row dated
  today, keeps the old row, and records one change per field; each of the three
  guards writes `refused`, leaves `model_prices` untouched and returns non-zero;
  a parse error writes `failed`; `unpriced` lists a 30-day `api_usage` model
  with no row and skips `unknown`; `--dry-run` writes nothing; a failed
  `price-check` stage does not stop `cost-pull` (use the pipeline's existing
  test style for stage outcomes).

### Task 4: Sync legs, heartbeat and health email lines

Files: `sync_to_turso.py`, `web/artifact_checks.py`,
`web/api/health_report.py`, `scripts/test_heartbeat.py` and/or
`scripts/test_web_api.py`, the sync tests that pin the table list.

- `sync_to_turso.py`: two `sync_table` legs, placed after the `api_costs` leg.
  `model_prices` syncs every row; `price_checks` syncs rows since `since` (all
  when `since` is `None`). They respect `--dry-run` like the others.
- Add the heartbeat from "Health email" to `ARTIFACT_CHECKS`. Fix the comment
  in `health_report.py` that says "the first five entries are shared", and any
  test that counts the entries.
- Add the three problem lines from "Health email". Fit them into the existing
  structure: a `_check_*` function that reads Turso and grades, and `_problems`
  only restating it. Keys must be stable so the existing NEW / Day N memory
  works. Format money as dollars per MTok from cents (`400.0` is `$4`,
  `12.5` is `$0.125`). When there is nothing to say, add nothing below or above
  the separator beyond the heartbeat's normal count.
- Tests: each line appears for its input and not otherwise; a change older than
  3 lab days is not reported; a failed read gives "could not check prices"; the
  problem keys are as specified.

### Task 5: Documentation

Files: `docs/cost-tracking.md`, `docs/current-work.md`, `CLAUDE.md`,
`docs/data-and-access.md`, `docs/traps.md`.

- `docs/cost-tracking.md`: replace the "PRICING is manual" and "PRICING refresh
  cadence" passages with how prices work now (table, nightly check, guards,
  what the email says, how to run `refresh_prices.py --dry-run`, the Haiku 5.5
  first-row approximation, and that stored `cost_computed_usd` rows are not
  recomputed: re-pull with `--start`).
- `docs/current-work.md`: rewrite the "Model prices are a hand-kept table" item
  so it lists only what is still owed: the dashboard rendering of prices and
  their age, and the unrecomputed stored rows.
- `CLAUDE.md`: in Layout, add the price check to the nightly's stage order and
  name `pricing.py` and `refresh_prices.py` in one line. Do not touch the
  shared-conventions block.
- `docs/data-and-access.md`: add the two tables where synced tables are listed.
- `docs/traps.md`: one entry: a model with no price row computes as `$0` and
  shows in the health email; there is no sibling fallback, on purpose.
- Plain sentences, no issue or PR numbers, matching each file's existing voice.
