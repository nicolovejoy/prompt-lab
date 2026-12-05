# prompt-lab

Logs Claude Code sessions to local SQLite, summarizes them nightly with the
Claude API, and serves a private dashboard from Turso. Also the source of the
slash commands, hooks and conventions every other repo shares.

Docs index: `docs/README.md`. Data and access model: `docs/data-and-access.md`;
read it before reasoning about what is stored where or who can see it.

## Layout

- `workflow/`: commands, hooks, bin scripts, shell config, `statusline-command.sh`. Installed by copy to `~/.claude/`.
- `store/`: `KnowledgeStore` ABC with SQLite (default) and Turso backends.
- `nightly_pipeline.py`: the one launchd job. Runs cost pull, `synthesizer.py`, `sync_to_turso.py`, `send-review.py`, `generate-report.py` in order.
- `sync_to_turso.py`: pushes processed tables to Turso. Never raw prompts.
- `send-review.py`, `generate-report.py`: read processed tables from Turso (`get_store("turso")`); snapshot writes stay local and sync.
- `claude_api.py`: Claude API helpers and env loading (`.env`, then `.env.local`).
- `web/`: the dashboard. One `index.html` (Preact + HTM, no build), Python functions on Vercel, reads Turso.
- `web/api/public_history.py`: the only unauthenticated read. Serves the `public_*` tables.
- `scripts/`: tests, checks, one-off repairs. `archive/`: retired source.

Commands: `/readup` and `/handoff` open and close a session; `/handoff-full`
also writes recaps now; `/workflow-maintenance` trims docs and memory; `/ask`
queries the store. The nightly owns summary backfill.

**Project renames** are aliases, never rewrites. Rows keep their original
`project`; every read expands through `store.expand_project()` or
`web.turso_helper.resolve_project_names()`. Add one with
`python scripts/alias.py add <old> <new>`, then run `sync_to_turso.py`.

**Public tables.** The `project` column is the consumer's historyKey, not the
display slug. `docs/public-allowlist.txt` gates writes, not reads: the endpoint
serves whatever rows exist, and an unknown project returns an empty `200`.
Which projects appear publicly is the consumer's decision (the
`selected-projects` MDX manifest). For a project with `public_counts=1` the
endpoint also overlays counts-only weekly rows from the private rollups.

**Machine label.** SessionStart injects `Machine:` (`mini`, `laptop`, or the
raw hostname). The mapping is the `case` in `workflow/bin/session-context.sh`.

## Deploy

```bash
cd web && vercel --prod
```

Only from `web/`. A root deploy is refused on purpose (it once served private
files for seven minutes); do not fix that by setting Root Directory to `web`.
Env vars are listed in `README.md` under Configuration. The dashboard has no
service worker, deliberately: an offline cache would show remembered state as
current. Icons: `node scripts/phone/make-icons.mjs` builds them from
`web/icons/icon.svg`; the output is committed.

## Cross-repo handoff

Notes between repos go through the private repo `nicolovejoy/handoff`, cloned
at `~/src/.handoff`. One file per pair of repos. SessionStart injects headlines
from the last 30 days, never bodies; read a file when a headline matters.

Write with the wrapper, never by hand-editing and pushing:

```
~/.claude/bin/handoff.sh append <file> "$(cat <<'EOF'
### YYYY-MM-DD <from> → <to>: <subject>

<body>
EOF
)"
```

Use the heredoc: `block-secrets.sh` reads a plain quoted body as commands. The
entry lands at the top of `## Active`. When it is acted on, move it under
`## Archived` with a one-line outcome, then run `handoff.sh sync`.

Exit codes: 0 ok, 3 conflict, 4 offline, 5 lock contention, 6 repo unwritable.
On 3 and 4 the entry is kept locally. Detail: `docs/handoff-repo-plan.md`.

## Landing a change

- Docs go straight to `main`. `docs/public-allowlist.txt`, `workflow/commands/` and `.claude/agents/` count as code.
- Code goes through a `claude/<desc>` branch and a squash-merged PR. Nico merges.
- Before opening a code PR, run the `reviewer` agent on a diff file. Open the PR, then post the review as a PR comment. Two rounds at most; the second reads only the new diff. Fix every Important; a Nit is optional.
- `gh pr create` with `--body` or `--body-file` skips `.github/pull_request_template.md`, so write all five of its headings into the body.

## Next Steps

Open work and deferred decisions: `docs/current-work.md`. History and the
reasons behind what follows: `docs/history.md`. Do not reopen a settled
decision without new evidence or Nico's instruction.

### The failure shape this repo keeps hitting

A job keeps running after its output stops, and the gap is recorded as
"nothing", not "failure". Eight incidents. Usually a fallback was quietly
covering the dead primary path. Full account: `docs/failure-shape.md`.

The countermeasure: every recurring job declares a maximum artifact age,
checked with `max(date)` over a table that syncs to Turso, and reported in the
daily health email (`HEARTBEATS` in `web/api/health_report.py`).

- **Alarm on the artifact.** Never on exit status or a ping; both can succeed while the output is missing.
- **A check that fails reports "could not check", never "fresh".** An empty table is stale. The pause lookup in the same module fails open; freshness must not.
- **Read the job's log before reasoning from table rows.** Nightly log: `~/.claude/state/prompt-lab/logs/nightly-pipeline.log`. It is written only under launchd; a manual run prints to the terminal.
- **Grade a window, not the newest row.** A failure can block its own report.
- **The review-email heartbeat counts only rows with a `sent_id`.** A failed send still writes the `review_snapshots` row.

Known hole: the `uptime archive` heartbeat is written and graded by the same
request. It catches a broken pull, not a dead cron. A dead cron shows only as
"no email arrived".

### Invariants

Reasons and incidents: `docs/invariants.md`.

- **Turso has no `prompts`, `sessions` or `commits` table.** Raw text is unreachable from `web/`. Keep it so by never adding a sync leg, not by filtering reads.
- **Cloud-direct tables never get a sync leg:** `page_views`, `health_email_state`, `project_metadata`, `issue_categories`, `uptime_daily`.
- **`nightly_runs` is pushed as its own step after publish**, never inside the sync leg. Catch-up upserts by `run_id`. Freshness grades `lab_date`, the day the run started, never arrival time.
- **The run record never replaces an artifact heartbeat.** It is a self-report. The email reads both.
- **An upsert never destroys paid prose.** `daily_summaries` and `weekly_rollups` archive the old row to `*_superseded` first (local only). Repair scripts archive before deleting.
- **Nothing automated writes the `public_*` tables.** Only `scripts/draft_public_refresh.py`, human review, then `scripts/publish_public_draft.py`. Never un-scrubbed text.
- **The uptime archive is never backfilled.** A gap is missing data: render it grey, never 0%.
- **Cross-repo work goes through `~/src/.handoff`, never a PR from here.** A wall of permission prompts in a sibling repo means this rule is being bypassed.
- **`workflow/bin/_gc_project.sh` is the one project resolver.** `--git-common-dir`, never `--show-toplevel`. Only git exit 128 falls to `scratch`, and only after checking for an unreadable `.git` above or a Fossil marker. Never an empty name.
- **An unreadable checkout is never "no commits" or "clean".** `/handoff` reads through `workflow/bin/gc-vcs.sh`: exit 0 means complete, anything else means "could not read".

### Traps that cost real time

Full list: `docs/traps.md`.

- **`workflow/bin/*` and `workflow/commands/*` run from copies under `~/.claude/`.** A committed fix is not live until copied, per machine. Check: `for f in workflow/bin/*.sh; do diff -q "$f" ~/.claude/bin/$(basename "$f"); done`.
- **A full `sync_to_turso.py` runs past 120s.** For one row, write straight to Turso. An unknown flag such as `--help` is ignored and does a real sync; `--dry-run` is the probe.
- **`call_claude` streams and reassembles.** Never switch it back to a one-shot `messages.create`.
- **CI ruff is pinned to `0.15.22`.** Passing locally and failing in CI means version drift.
- **`deploy` has `needs: test`.** A failed or starved test run shows deploy as skipped, and nothing ships.

Read `docs/traps.md` before:

- Writing SQL that groups by week, or putting `SUM()`, `COUNT()` or an uptime ratio into chart math (they arrive as strings).
- Changing a sync leg, or reading a NULL `prompt_version` as broken.
- Touching a launchd plist, the nightly's schedule, ordering or network gate, or any timeout on this laptop, which sleeps.
- Adding or editing a health target, a deep check, or an UptimeRobot monitor or alert test.
- Setting a Vercel env var, reading Vercel logs, or diagnosing a deploy link.
- Running `op inject`, or resetting env where `GARM_GATING` lives.
- Drafting or publishing public rows, or reading `/api/public_history` or `/api/private_history`.
- Comparing prompt counts across 2026-08-14.
- Editing `work.zsh`.
- Concluding "we tested it, it isn't that", or reconciling two sources that disagree on when something happened.

### Testing

Standalone runners, not pytest. Detail, stubs and the phone runner: `docs/testing.md`.

```bash
for f in scripts/test_*.py; do .venv/bin/python "$f"; done
node scripts/test_frontend_pure.mjs
node scripts/phone/check.mjs        # local only, not in CI
```

- The CI gate is `.github/workflows/test.yml`.
- No test uses the real history database or publishes data.
- Dashboard helpers that need tests live between `// <pure>` and `// </pure>` in `web/index.html`. Keep that block free of `window`, `document` and `html`.
- Test browsers are Edge, never Chrome. Fixtures are synthetic: the repo is public.

### Settled

Reasons: `docs/settled.md`. Read the entry before proposing a change.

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
