# Testing

Moved out of `CLAUDE.md` on 2026-12-04, unchanged. `CLAUDE.md` keeps the short form.

Tests are standalone runners, **not pytest** — `python -m pytest` fails at collection.
Run each directly:

```bash
for f in scripts/test_*.py; do .venv/bin/python "$f"; done
```

The standalone suites live in `scripts/test_*.py`; `.github/workflows/test.yml`
lists the CI gate. Workflow changes additionally exercise isolated session
identity, readup error states, whole-day context, and a temporary installation
roundtrip. No test should use the real history database or publish data.
`_health_mod(up=, hb=, ur=)` stubs the health endpoint; its Turso stub dispatches on
the SQL because the pause lookup, the freshness lookups and the uptime upsert share
`turso_query` and must not be conflated — pause fails open, freshness fails loud, and
the archive write must be separately observable.

A test must never reach prices without pinning them. `claude_api.estimate_cost_cents`
loads the price book from the default local store on first use, and `load_price_book()`
with no store migrates that store, so a test that reaches either unpinned writes to the
real history database. Pass an in-memory store (`SqliteKnowledgeStore(db_path=":memory:")`)
or pin `claude_api._price_book = pricing.PriceBook.from_seed()` before the first call, as
`scripts/test_lean_nightly.py` does.

The dashboard is one file with no build step, so its logic cannot be imported by
a test. Pure helpers live in `web/index.html` between `// <pure>` and
`// </pure>`; `node scripts/test_frontend_pure.mjs` lifts that block out and
unit-tests it (CI-gated). Keep the block free of `window`, `document` and `html`.

Phone layout is checked by a separate local runner, because a page that scrolls
sideways or a control too small to tap is invisible to a source grep:

```bash
npm --prefix scripts/phone install                                  # once
npx --prefix scripts/phone playwright install webkit                # once
brew install --cask microsoft-edge                                  # once
node scripts/phone/check.mjs
```

Test browsers are Edge, never Chrome: the desktop profile here and the global
Playwright MCP server (`--browser msedge` in `~/.claude.json`) both launch
Edge, so a test window is visibly not Nico's own Chrome. The Claude-in-Chrome
extension is the one thing that drives the real Chrome, on purpose.

It serves `web/` locally, stubs `/api/**` with synthetic fixtures
(`scripts/phone/fixtures.mjs` — the repo is public, so never real data), loads
each route under Playwright's `iPhone 14` profile, and writes screenshots to the
gitignored `.playwright-mcp/phone/`. It is not CI-gated: it needs browser
binaries and the esm.sh CDN.
