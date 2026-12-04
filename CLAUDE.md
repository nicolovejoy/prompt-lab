# prompt-lab

**Prompt Lab** — overview dashboard for tracking agent sessions, todos, and themes across projects. Data from `~/.claude/prompt-history.db`.

## Start here

`README.md` covers setup; `docs/README.md` is the documentation index.
The canonical UI is `web/`. Former local UI/scanner source is in `archive/`.

## Deploy (cloud dashboard)

```bash
cd web && vercel --prod
```

Env vars needed in Vercel: `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, `AUTH_SECRET`, `ANTHROPIC_API_KEY`. (`GITHUB_TOKEN` went with the Todos page, removed 2026-12-01.)

To self-host: fork the repo, create a Turso database, set the env vars above, deploy `web/` to Vercel.

**Installing on a phone.** The dashboard installs to an iPhone home screen from
Safari or Chrome (Share, then "Add to Home Screen"). Launched from there it gets a
bottom tab bar; in a browser tab it keeps the Menu button. There is deliberately
no service worker: the dashboard is live and auth-protected, and an offline
cache would show remembered state as current. Icons are generated from
`web/icons/icon.svg` by `node scripts/phone/make-icons.mjs` and committed.

## Architecture

- `store/` — backend-agnostic KnowledgeStore ABC + SQLite (default) and Turso implementations
- `claude_api.py` — shared Claude API utilities, centralized env loading (.env, .env.local)
- `synthesizer.py` — nightly: daily summaries, weekly rollups, project snapshots
- `send-review.py` — nightly email via Resend; reads processed tables from Turso (`get_store("turso")`); snapshot writes stay local and sync as before
- `generate-report.py` — bi-monthly markdown report; reads processed tables from Turso (`get_store("turso")`); snapshot writes stay local and sync as before
- `sync_to_turso.py` — pushes processed tables to Turso (no raw prompts)
- `web/` — cloud dashboard (Preact+HTM + Vercel Python serverless), auth-protected, reads from Turso
- `/handoff` saves session continuity; `/handoff-full` adds immediate recaps.
- `/workflow-maintenance` handles explicit docs/memory maintenance; nightly owns backfill.
- `/ask` queries the knowledge store with natural language
- `workflow/` — slash commands (`commands/`), hooks, and `statusline-command.sh` (copy to `~/.claude/`)
- **Data & access model: see `docs/data-and-access.md`** — the single coherent description of the three storage tiers (raw/private, processed/private, public), how public vs private is differentiated, the two-tier cloud auth, and how secrets grant access. Read it first when reasoning about what's stored where or who can see it.
- `web/api/public_history.py` — unauthenticated `GET /api/public_history?project=<name>` for portfolio About pages. No read-time allowlist: it serves whatever rows exist in `public_session_summaries` / `public_weekly_rollups`, which are safe-by-construction (written only by the reviewed, git-committed draft-to-artifact flow — `scripts/draft_public_refresh.py` → human review → `scripts/publish_public_draft.py`, plus the original `scripts/backfill_public_*.py` one-shots — never by `/handoff`, the synthesizer, or raw sync). The allowlist (`docs/public-allowlist.txt`) is a 10-key **write-time publish gate**, not a read gate — `publish_public_draft.py` refuses to publish an off-list project, and `check_public_allowlist.py` audits published rows against it. Current keys: `anomatom, bakerylouise, ibuild4you, musicforge, prntd, prompt-lab, raconte, selected-projects, showcase, songscribe` (`anomatom` added 2026-11-02; `raconte` added 2026-10-17; `am-i-an-ai` dropped 2026-07-21 when the site removed lojong and its rows were unpublished). The table `project` column is the consumer's historyKey, NOT the display slug. The invariant to preserve is "never write un-scrubbed text into the public_* tables." Curation of *which* projects appear publicly is the consumer's job — the `selected-projects` MDX manifest (`content/projects/*.mdx`) is the single source of truth for the public site. Unknown project → empty `200`. **Read-time counts projection (2026-07-21):** for a project with `project_metadata.public_counts=1`, the endpoint additionally overlays counts-only weekly rows projected from the private `weekly_rollups` (numeric columns only — no prose can leak) on weeks lacking a published prose row. Opt in via `scripts/seed_public_counts.py`.
- `project_aliases` table + `scripts/alias.py` CLI — project renames are non-destructive: aliases stay in the table, rows keep their original `project` value, and every read expands `WHERE project = ?` into `WHERE project IN (canonical, …aliases)` via `store.expand_project()` / `web.turso_helper.resolve_project_names()`. Run `python scripts/alias.py add <old> <new>` to alias; run `python sync_to_turso.py` to propagate to the cloud dashboard. Design rationale in `docs/alias-layer-plan.md`.

## Machine label

The SessionStart hook (`workflow/hooks/session-start.sh`) injects a `Machine:` line (`mini` / `laptop` / raw `hostname -s`) so any agent immediately knows which computer it's on. Useful because work is split across two machines and CLAUDE.md notes often distinguish them. To rename or add a host, edit the `case` in the hook.

## Cross-agent handoff

This repo coordinates with peer repos (selected-projects, prntd) via an append-only shared log living in the **standalone private git repo `nicolovejoy/handoff`**, cloned to `~/src/.handoff` on the laptop (the mini never had a clone; it was shut down 2026-09-25). One file per pairing, each with a `repos: [a, b]` front-matter manifest. The SessionStart hook auto-injects, per matching file, the dated `### ` headlines newer than 30 days plus an active-entry count (`HANDOFF_HEADLINE_DAYS` overrides the window). Bodies are not injected — `cat` the file when a headline matters. Full bodies used to be injected and reached 193 KB per session start (2026-09-13).

**Writing a cross-repo note** — never hand-edit + manually `git push`; use the wrapper so the pull-rebase/commit/push is atomic and conflicts surface loudly:

```
~/.claude/bin/handoff.sh append <file> "$(cat <<'EOF'
### YYYY-MM-DD <from> → <to>: <subject>

<body>
EOF
)"
```

The heredoc matters: `block-secrets.sh` reads a plain quoted body as commands, so a note that mentions `cat .env` or `op read` is refused. It inserts the entry at the **top** of `## Active`. When an entry is acted on, move it under `## Archived` with a one-line outcome (a normal Edit), then `~/.claude/bin/handoff.sh sync`. Exit codes: 0 ok · 3 conflict (kept local, resolve in `~/src/.handoff`) · 4 offline (kept local, re-run `sync` later) · 5 lock contention · 6 repo unwritable (no writable root over `~/src/.handoff`, not a lock). Design + 26/26 pressure test: `docs/handoff-repo-plan.md`, `workflow/handoff-sim/`.

## Landing a change

Docs-only commits go straight to `main`; `docs/public-allowlist.txt`, `workflow/commands/` and `.claude/agents/` count as code. Code goes through a `claude/<desc>` branch and a squash-merged PR; Nico merges.

Before opening a code PR, dispatch the `reviewer` agent (`.claude/agents/reviewer.md`) on a diff file, as its description says. Open the PR, then post the review as a PR comment. Two rounds at most; the second reads only the new diff. Fix every Important; a Nit is optional.

`gh pr create` with `--body` or `--body-file` skips `.github/pull_request_template.md`, so write all five of its headings into the body.

## Next Steps

Shipped work is in git and in the code. What follows is only what isn't:
open work, traps that cost real time, and decisions not worth re-litigating.
The full chronological log — and the narrative behind everything below, under the
`(moved 2026-09-13)` headings — lives in `docs/history.md`.

### Open

Read `docs/current-work.md` for the current backlog and deferred decisions.
For workflow work, start with `docs/remove-codex-plan.md`; for operations,
use `docs/data-and-access.md` and the invariants below. Do not re-open decisions
marked settled without new evidence or Nico's instruction.

### The failure shape this repo keeps hitting

Eight incidents share one shape: **a job keeps running while its output stops,
and the absence is recorded as "nothing" rather than "failure."** The incidents are in
`docs/history.md`.

Two mechanisms recur: **a fallback quietly covers the dead primary path**, and
**absence is recorded as nothing.** The countermeasure, shipped as #45: every
recurring job declares a max artifact age, checked with `max(date)` over a table that
already syncs to Turso, reported in the daily health email (`HEARTBEATS` in
`web/api/health_report.py`).

Four rules that fall out of it, each earned:
- **Alarm on the artifact, never on the job's exit status or a synthetic ping.** A
  ping is a side-channel claim that the job ran and can succeed while the artifact is
  missing — precisely how the review email looked healthy for sixty nights.
- **A failed check reports "could not check", never "fresh."** Deliberately *not* the
  fails-open pattern the pause lookup uses in the same module: a Turso outage must not
  block an email, but freshness failing open would rebuild the exact bug. An empty
  table is *stale* ("never produced"), not fresh.
- **Check the job's log before concluding anything from table rows.** The dead review
  email had 60 identical 403s in `send-review.log`. That log only exists under launchd
  — a manual run prints to the terminal instead, so the file looks empty. The nightly
  log is `~/.claude/state/prompt-lab/logs/nightly-pipeline.log` (moved out of the
  checkout 2026-10-29; the pre-pipeline logs are in `logs/old/`).
- **A failure whose own cause also blocks its reporting path erases its own
  evidence.** The wake/DNS deaths couldn't push their run records, so the email
  stayed green. Fix it on the reading side: grade a WINDOW, not the newest row.

Known hole, don't mistake it for closed: the `uptime archive` heartbeat is written and
graded by the *same* request, so it catches "cron alive, pull broken" and cannot catch
"cron dead." That case degrades to "no email arrived," the weakest signal in the
system. Closing it needs a check on infrastructure that fails independently of
Vercel's scheduler; UptimeRobot's `HEARTBEAT` type is paid-only, which is what sent
#45 down the artifact route in the first place.

A second hole, closed 2026-11-06: a failed send still writes the `review_snapshots`
row, so the review-email heartbeat now grades `max(date)` over rows with a non-NULL
`sent_id` (Resend's message id), never the bare row. A later failed re-run keeps an
earlier day's `sent_id` (COALESCE in the Turso upsert).

### Invariants — the things that must not be broken

- **Turso holds no `prompts`, `sessions`, or `commits` tables at all.** Raw prompt
  text, commit messages, hostnames and local paths are physically unreachable from
  `web/`. That is the strongest guarantee in the system. Preserve it by never adding a
  sync leg — not by filtering at read time. Read-time allowlists were tried twice and
  deleted both times for drifting.
- **Cloud-direct tables have no leg in `sync_to_turso.py` and must never gain one:**
  `page_views`, `health_email_state`, `project_metadata`, `issue_categories`,
  `uptime_daily`. That absence is what makes drift structurally impossible.
- **`nightly_runs` is written locally and pushed to Turso as its own step
  AFTER the publish stage** — never inside the sync leg, or a publish failure
  eats the record of the publish failure. Catch-up is stateless (push local
  rows newer than the remote's newest `started_at`, upsert by `run_id`), so
  drift is impossible without a `run_id` meaning two things. Freshness grades
  `lab_date` — the day the run STARTED — never arrival time, or a catch-up
  push makes dead nights look live.
- **The run record never replaces an artifact heartbeat.** It is a
  self-report, the exact side-channel claim #45 forbids. `HEARTBEATS` and the
  run record are two axes and the email reads the combination.
- **An upsert never destroys paid prose.** `daily_summaries` and
  `weekly_rollups` archive the replaced row into `*_superseded` first (local
  only, never synced). Repair scripts archive before deleting.
- **Nothing automated writes the `public_*` tables.** They are written only by the
  reviewed, git-committed draft-to-artifact flow (`scripts/draft_public_refresh.py` →
  human review → `scripts/publish_public_draft.py`). Never by `/handoff`, the
  synthesizer, or raw sync. The invariant is "never write un-scrubbed text into the
  public tables."
- **The uptime archive is never backfilled.** UptimeRobot exposes rolling ratios, not
  per-day history, so a gap is missing data — render it grey, never 0%. An invented
  past would be worse than a short one.
- **Cross-repo work goes through `~/src/.handoff`, never a PR from here.** The repo
  boundary is the ownership boundary and each repo's agent owns its conventions. The
  practical tell: agents working in a sibling repo run from a cold permission slate, so
  a wall of permission prompts mid-task is the convention signalling it's being
  bypassed, not a config annoyance to route around.
- **`workflow/bin/_gc_project.sh` is the ONE project-resolution implementation** for
  `gc-read.sh`/`gc-write.sh` — never a second one. It mirrors `log-prompt.sh`:
  `--git-common-dir` (never `--show-toplevel`), only git exit 128 buckets to
  `scratch`, never an empty name. On 128 it first looks for a `.git` entry
  above (a repository git cannot read) or a Fossil checkout marker
  (`.fslckout`, `_FOSSIL_`) and names the project after that.
- **A checkout that cannot be read is never recorded as "no commits" or "clean".**
  `/handoff` reads git and Fossil through `workflow/bin/gc-vcs.sh`, where exit 0
  means the answer is complete and anything else means "could not read".
  ear-worm's Fossil checkout was filed under `scratch`, and its `/handoff` could
  not read commits (found 2026-11-20).

### Traps that cost real time

The full list is `docs/traps.md`. These bite on ordinary work:

- **`workflow/bin/*` and `workflow/commands/*` run from installed copies under `~/.claude/`**,
  so a committed fix is not live until copied over, per machine. Sweep:
  `for f in workflow/bin/*.sh; do diff -q "$f" ~/.claude/bin/$(basename "$f"); done`.
- **Deploy only from `web/`; a root deploy is refused on purpose.** A root deploy once
  served private files for seven minutes. Don't "fix" it by setting Root Directory to `web`.
- **A full `sync_to_turso.py` runs past 120s** — for one upsert-only row write straight to
  Turso, and never let a sync leg touch `project_metadata`, which is cloud-direct. An
  unknown flag such as `--help` is ignored and does a real sync; `--dry-run` is the probe.
- **`call_claude` streams the request and reassembles it; never switch it back to a
  one-shot `messages.create`.**
- **CI ruff is pinned to `0.15.22` — don't unpin.** Local-passing + CI-failing on docs =
  version drift.
- **`deploy` has `needs: test`**, so a starved or failing test run shows as *skipped*, not
  failed, and no prod deploy goes out silently.

**Read `docs/traps.md` before any of these tasks.** Each has a trap filed there, and
most look like ordinary work until they bite:

- Writing SQL that groups by week, or reading `SUM()`/`COUNT()` or an uptime ratio into
  chart or average math (the numbers arrive as strings).
- Changing a sync leg, or reading a NULL `prompt_version` as a broken one.
- Touching a launchd plist, the nightly's schedule, ordering or network gate, or any
  timeout on this laptop, which sleeps.
- Adding or editing a health target, a deep check, or an UptimeRobot monitor or alert test.
- Setting a Vercel env var, reading Vercel logs, or diagnosing a Vercel deploy link.
- Running `op inject`, or resetting env where `GARM_GATING` lives.
- Drafting or publishing public rows, or reading `/api/public_history` or
  `/api/private_history`.
- Comparing prompt counts across 2026-08-14.
- Editing `work.zsh`.
- Concluding "we tested it, it isn't that", or reconciling two sources that disagree
  about when something happened.

### Testing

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

### Settled — don't re-litigate

One line each; the reasoning is in `docs/settled.md`. Read the entry before proposing
to change one.

- UptimeRobot is the sensor and the pager; prompt-lab samples nothing and pages for nothing.
- The health email's grading lag is deliberate, and a bad night stays red up to 7 days.
- OAuth is hand-rolled in Python with zero new deps; `verify_token` checks key presence.
- No display names in the sign-ins panel.
- First-party beacon over Vercel Analytics.
- The public tier's curation is the consumer's job; the allowlist gates writes.
- Public drafts: the machine refuses what a regex can catch, the human owns the rest.
- `private` on `project_metadata` is cosmetic; `public_counts` is the real gate.
- The nightly jobs run on the laptop and nowhere else, with exactly one sender.
- DB ownership is federated: raw prompts stay machine-local, Turso is the merge point.
- Prompt ratings are abandoned.
- Ask is mothballed, not deleted.
- An account split must move `~/.claude/prompt-history.db`, never copy it.
- The recountly.org UptimeRobot monitor stays until raconte posts teardown notice.
- Machine voice: AI-authored text renders italic and muted with `↳ from claude`.
- Resend stays on Pro; `musicforge.org`'s SPF is extended, never replaced.
- Garm is active and its sunset is cancelled; this dashboard stays `GARM_GATING` off.
- Codex is retired; don't re-add a second agent path without a new decision.

<!-- SHARED-CONVENTIONS:BEGIN v=5450946fc053 — auto-managed, do not edit here; source: prompt-lab/workflow/claude-md-shared.md (edit + re-sync) -->
## Shared conventions

<!-- These are Nico's cross-repo output rules. They're materialized into each repo's
CLAUDE.md so every agent (local, cloud, headless) sees them as plain text. Source of
truth: prompt-lab/workflow/claude-md-shared.md — edit there and re-sync, never here. -->

- **Clickable URLs.** When pointing at any web destination (dashboard, repo, PR, deploy, settings, docs, localhost), print the full bare URL — `https://example.com` or `http://localhost:8080` — on its own, never just the page's name and never a markdown `[label](url)` link. Nico's terminal auto-linkifies raw `https://` text, so a bare URL is one-click and stays copyable.

- **Number your questions.** Any time you ask Nico more than one question, present them as a numbered list (1., 2., 3.) so he can answer by number with no ambiguity. A single standalone question needs no number.

- **Never ask Nico to recall a past moment.** No "think of the last time X happened", "walk me through the last time…", or any question he can only answer by remembering an event. Look the history up yourself (the prompt-history DB, git, logs, the data), then propose something concrete for him to react to, or ask directly what he wants. This overrides the brainstorming skill's "walk me through the last time" question style (Nico, 2026-11-03).

- **Recaps carry no issue or PR numbers.** Session summaries and recaps written for Nico are plain mental models: lead with the theme or the user-facing change, then what is live, what is in flight, what is owed. No GitHub issue or PR numbers and no commit hashes, unless he is working on that exact item right now; if he needs one to act, give one full URL. Numbers still belong in CLAUDE.md, PR bodies, handoff notes and the session record, where the next agent needs them (Nico, 2026-10-17, from musicforge).

- **Self-contained smoke-test instructions.** When you ask Nico to manually test or verify an app or website, assume zero carried-over context — he should never scroll back or recall a URL/path/credential from earlier. Always include: the exact URL (full `https://…` or `http://localhost:…`, restated even if mentioned above), the precise steps in order, and what a pass vs. fail looks like. Repetition here is a feature, not clutter.

- **UTC at rest, Pacific on display.** Timestamps are stored in UTC, always. A *calendar day* shown to a human is `America/Los_Angeles` — Nico's day, and the clock the work actually happened on. The two rules that follow are the ones that get broken: never form a date bucket with `new Date(…).toISOString().slice(0,10)` (that is UTC, so every chart axis and "today" silently rolls over at 5pm Pacific — it put a phantom tomorrow bar on the Prompt Lab dashboard), and never bucket UTC-stamped rows with a bare `date(col)` in SQL. Use `Intl.DateTimeFormat('en-CA', { timeZone: 'America/Los_Angeles' })` in JS and an explicit zone in SQL/Python. Storage in local time is also wrong — it can't be migrated across a DST boundary without loss.

- **No marker before a copy-paste command block.** Nico's terminal renders markdown bullets (`-`, `*`, `•`) as `●`, which breaks paste into zsh. The line directly above a fenced command block must be a plain-text label ending in a colon — never a bullet, dash, asterisk, or number. For loud copy targets, lead the label with `📋` + bold `COPY THE BELOW`, then a colon, then the block. Bracket anything Nico will paste elsewhere (a prompt for another agent, a multi-line command) with a ruler line of `================` above the label and below the closing fence. Rulers go outside the fence so they aren't copied, each with a blank line before it (a `===` line directly under text renders as a heading).

- **No bare backslash in a copy-paste command block.** A `\` is load-bearing shell syntax that renders invisibly and gets silently dropped somewhere between the markdown render, the clipboard, and zsh. `find … -exec test -e {} \; -delete` arrived in the terminal as `… {} ; -delete`, which zsh split into two commands and reported as `find: -exec: no terminating ";"` plus `command not found: -delete` (2026-09-20). Quote it instead — `';'` is exactly equivalent to `\;` and survives any copy path. For the same reason never break a command across lines with a trailing `\`: write one long line, however wide it wraps.

- **Reader-facing text lives in content or copy files, not inline in components.** Some repos ship French alongside English (selected-projects mirrors the site under `/fr`; ibuild4you has French public pages). There, every new string goes in the repo's strings/copy module or content folder, with its translation, and an English copy edit means updating the French twin too. Elsewhere, keeping text out of components is what makes `/localize` cheap later. Terms and register: `prompt-lab/workflow/localization/fr-glossary.md`.

- **A review another agent must act on goes on the PR.** A review that another agent must act on, or that must outlive the session, is posted as a PR comment (`gh pr comment`), where the next session or agent finds it. Live, in-session reviews between Nico and the agent stay in chat. There is no devlog.md: the history DB is the one session record.

- **Browser testing runs headless.** A headed browser takes focus on Nico's Mac. Run Playwright headless, with Edge (`channel: 'msedge'`) for desktop runs wherever a config picks a browser. Never use `headless: false`, `--headed`, `--debug`, `--ui` or `PWDEBUG` unless Nico asks for it in this session. For a visual check, take a screenshot or record a trace (`trace: 'on-first-retry'` or `'on'`) instead of opening a window. The Claude-in-Chrome extension is the one thing that drives Nico's real Chrome, on purpose.

- **WebKit test runs record no frames on a Mac.** While the display is asleep, macOS WindowServer keeps every captured window buffer until a display wakes, and at 65,536 it aborts and ends the login session (2026-11-09; https://github.com/microsoft/playwright/issues/43066). Playwright's WebKit trace screenshots and video capture 25 times a second. In any config with a WebKit project, set `screenshots: false` on the trace for local runs (`trace: { mode: 'retain-on-failure', screenshots: false }`, any mode) and leave video off; CI on Linux may keep them. With that set, `--trace on` stays safe. Plain `page.screenshot` is fine, and Edge and Chromium are unaffected. Do not use `caffeinate -d` for this: it cannot wake a sleeping display and has no time limit around a command. Healthy reading: `ioclasscount IOSurface` between 400 and 900.
<!-- SHARED-CONVENTIONS:END -->
