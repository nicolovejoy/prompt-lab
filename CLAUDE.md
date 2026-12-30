# prompt-lab

Logs Claude Code sessions to local SQLite, summarizes them nightly with the
Claude API, and serves a private dashboard from Turso. Also the source of the
slash commands, hooks and conventions every other repo shares.

Docs index: `docs/README.md`. Data and access model: `docs/data-and-access.md`;
read it before reasoning about what is stored where or who can see it.

## Layout

- `workflow/`: commands, hooks, bin scripts, shell config, `statusline-command.sh`. Installed by copy to `~/.claude/`.
- `store/`: `KnowledgeStore` ABC with SQLite (default) and Turso backends.
- `nightly_pipeline.py`: the one launchd job. Runs price check, cost pull, `synthesizer.py`, `sync_to_turso.py`, `send-review.py`, `generate-report.py` in order.
- `pricing.py`, `refresh_prices.py`: model prices (dated `model_prices` table) and the nightly pricing-page check. Detail: `docs/cost-tracking.md`.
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
entry lands at the top of `## Active`, which means "someone owes something".

Close with the wrapper too:

```
~/.claude/bin/handoff.sh archive <file> "<date and subject>" "Resolved: <outcome>"
```

- Whoever finishes the work archives every entry of the thread in one call (several matches). The outcome line replaces a closing "no reply needed" note.
- A status update archives your own earlier entry as `Superseded by …`.
- A standing ask closes when the receiver records the rule in its own CLAUDE.md.
- Session start counts Active entries older than 14 days per channel.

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
- `block-secrets.sh` does not parse quotes, and what it lets through is accepted.

<!-- SHARED-CONVENTIONS:BEGIN v=db38e6a2b8b3 — auto-managed, do not edit here; source: prompt-lab/workflow/claude-md-shared.md (edit + re-sync) -->
## Shared conventions

<!-- These are Nico's cross-repo output rules. They're materialized into each repo's
CLAUDE.md so every agent (local, cloud, headless) sees them as plain text. Source of
truth: prompt-lab/workflow/claude-md-shared.md — edit there and re-sync, never here. -->

Reasons and incidents: `prompt-lab/docs/shared-conventions-detail.md`.

- **Bare URLs.** Print the full `https://…` or `http://localhost:…` URL. Never a page name alone, never a markdown `[label](url)` link.

- **Number multiple questions** (1., 2., 3.). A single question needs no number. Ask no more than 3 to 5 at a time when they are complicated.

- **Never ask Nico to recall a past event.** Look it up (history DB, git, logs), then propose something concrete. This overrides the brainstorming skill's "walk me through the last time" questions.

- **Recaps carry no issue numbers, PR numbers or commit hashes.** Lead with the change, then what is live, in flight and owed. If he needs one to act, give one full URL. Numbers belong in CLAUDE.md, PR bodies, handoff notes and the session record.

- **Smoke-test instructions stand alone.** Restate the full URL, the steps in order, and what pass and fail look like.

- **Announce a change to someone else only after it is live.** While it is unmerged or undeployed, give the merge and deploy steps and say the message will follow. Hand over the copy-ready text once the deploy is confirmed.

- **Store UTC; bucket and display days in `America/Los_Angeles`.** Implementation: `prompt-lab/web/day_helper.py`.

- **Above a command block, a plain-text label ending in a colon.** Never a bullet, dash, asterisk or number. For anything Nico pastes elsewhere, put a `================` ruler above the label and below the closing fence, outside the fence, each with a blank line before it. Loud copy targets lead the label with `📋` and bold `COPY THE BELOW`.

- **No backslash in a command block.** Write `';'` for `\;`, and one long line in place of a trailing `\`.

- **Reader-facing text lives in content or copy files, not components.** Where a repo ships French (selected-projects, ibuild4you), every string gets its translation and every English edit updates it. Glossary: `prompt-lab/workflow/localization/fr-glossary.md`.

- **A review another agent must act on is a PR comment** (`gh pr comment`). In-session reviews stay in chat. There is no devlog.md; the history DB is the session record.

- **Browser tests run headless, on Edge** (`channel: 'msedge'`). Never `headless: false`, `--headed`, `--debug`, `--ui` or `PWDEBUG` unless Nico asks in this session. For a visual check, take a screenshot or a trace. Only the Claude-in-Chrome extension drives his real Chrome.

- **WebKit on a Mac records no frames.** For local runs set `trace: { mode: 'retain-on-failure', screenshots: false }` (any mode) and leave video off. CI on Linux may keep them. `page.screenshot` is fine. Never `caffeinate -d` for this.
<!-- SHARED-CONVENTIONS:END -->
