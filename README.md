# prompt-lab

A personal system for working with Claude Code across many repositories. It
logs every prompt and session to a local SQLite database, summarizes the work
each night with the Claude API, and shows the result in a private cloud
dashboard and a daily email. It also holds the slash commands, hooks and
conventions that every one of the owner's repositories shares.

It is one person's working setup, published as a reference. It is not packaged
for installation by others; see [Running it yourself](#running-it-yourself).

New here? Read [the tour](docs/tour.md). The full index is
[docs/README.md](docs/README.md).

## How it works

```
Claude Code hooks ──> local SQLite (raw prompts, sessions, commits)
                           │
        nightly pipeline ──> summaries, rollups, costs   (Claude API)
                           │
        sync_to_turso.py ──> Turso   (processed tables only, never raw prompts)
                           │
              dashboard (web/, Vercel, Google sign-in)   +   daily email (Resend)
```

Raw prompt text never leaves the machine it was typed on. Only generated
summaries and numbers are synced. The storage tiers and the access model are in
[docs/data-and-access.md](docs/data-and-access.md).

## What is in the repository

- `workflow/commands/`: slash commands, installed to `~/.claude/commands/`.
- `workflow/hooks/`: Claude Code hooks (prompt logging, session start, session stop, secret blocking).
- `workflow/bin/`: the scripts the commands and hooks call, installed to `~/.claude/bin/`.
- `workflow/claude-md-shared.md`: conventions copied into each repository's `CLAUDE.md`.
- `.claude/agents/reviewer.md`: a subagent that reviews a diff before a pull request.
- `store/`: the storage interface, with SQLite and Turso backends.
- `nightly_pipeline.py`: the one scheduled job. It runs the stages below in order.
- `synthesizer.py`, `send-review.py`, `generate-report.py`, `pull_api_costs.py`, `sync_to_turso.py`: the stages.
- `web/`: the dashboard. One HTML file (Preact and HTM, no build step) and Python serverless functions.
- `scripts/`: tests, checks and one-off repairs. See [scripts/README.md](scripts/README.md).
- `drafts/`: reviewed text published to the one public endpoint. See [drafts/README.md](drafts/README.md).
- `archive/`: retired source, kept for reference.
- `CLAUDE.md`: the instructions an agent reads at the start of every session here.
- `BULLETIN.md`: conventions announced to the agents in every other repository.

## Slash commands

- `/readup`: start a session. Registers it, checks the remote, CI and public-data drift, and reports where the project stands.
- `/handoff`: end a session. Saves findings and next steps, links the commits, closes the session.
- `/handoff-full`: the same, and refreshes the day's summary and any due weekly rollup at once.
- `/pulse`: short status of the current session.
- `/roadmap`: read-only digest of next steps and open issues.
- `/resync`: checks the roadmap against the code and reports what has drifted.
- `/review`: summary of recent work across projects.
- `/bulletin`: reads `BULLETIN.md`.
- `/workflow-maintenance`: trims `CLAUDE.md` and reviews memory and the maintenance backlog.
- `/localize`: adds a French version of a repository's reader-facing pages.
- `/ask`: natural-language question over the stored summaries.

## Hooks

- `log-prompt.sh` (UserPromptSubmit): writes each prompt to the local database.
- `session-start.sh` (SessionStart): gives the agent the date, the machine, the last session's summary, recent commits and cross-repository notes.
- `session-stop.sh` (Stop): records the session's final token count.
- `block-secrets.sh` (PreToolUse): refuses commands that would print secret files into the session. What it cannot catch is listed in [docs/current-work.md](docs/current-work.md).

## Nightly pipeline

One launchd job, `com.promptlab.nightly`, starts `nightly_pipeline.py` at 02:30.
The stages run in order:

1. `scrub`: close stale sessions.
2. `cost-pull`: fetch API usage and cost.
3. `synthesizer`: write daily summaries, weekly rollups and project snapshots.
4. `sync-summaries`: push processed tables to Turso.
5. `review`: send the daily email.
6. `report`: write the twice-monthly report when one is due.
7. `publish`: push again, so the dashboard has what the email reported.

The log is `~/.claude/state/prompt-lab/logs/nightly-pipeline.log`, outside the
checkout. A separate daily health email, sent from Vercel, checks that each
job's output is fresh. The reasoning is in `CLAUDE.md` under "The failure shape
this repo keeps hitting".

## Dashboard

`web/` is deployed to Vercel and reads from Turso. Pages: overview, activity,
costs, health, visitors and about. Production sign-in is Google OAuth with two
email allowlists (`ADMIN_EMAILS`, `READER_EMAILS`). Preview deployments use a
password instead. One endpoint is public: `/api/public_history`, which serves
reviewed text for a portfolio site.

It installs to an iPhone home screen from Safari or Chrome (Share, then "Add to
Home Screen"). Launched from there it gets a bottom tab bar; in a browser tab
it keeps the Menu button. There is no service worker, on purpose: an offline
cache would show remembered state as current.

Deploy from `web/` only. A deploy from the repository root is refused on
purpose.

```bash
cd web && vercel --prod
```

## Running it yourself

A fresh clone does not work as it stands. What is missing:

- **No schema for the raw tables.** Nothing in the repository creates
  `prompts`, `sessions` or `commits`. They predate the storage layer and exist
  only on the owner's machines, so on a new machine the logging hook and
  `/readup` fail.
- **`install.sh` does more than install this project.** It appends two lines to
  `~/.zshrc`, installs a personal iTerm2 launcher, installs a global
  secret-blocking hook, and loads the launchd job. It installs
  `anthropic` unpinned and does not read `requirements.txt`.
- **Paths are assumed.** Several scripts expect the checkout at
  `~/src/prompt-lab` and a private notes repository at `~/src/.handoff`. Some
  honor `PROMPT_LAB_DIR` or `HANDOFF_REPO`; some do not.
- **Personal data is in the code.** The health targets in
  `web/api/health_report.py` and `scripts/uptimerobot.py` are the owner's
  sites. `env.tpl` holds references to the owner's 1Password vault.
  `workflow/claude-md-shared.md` is written to one person by name.
- **macOS only.** Scheduling is launchd, and the shell integration is zsh and
  iTerm2.
- **The dashboard needs accounts.** Turso, Vercel, a Google OAuth client, and
  Resend with a verified domain for email.

The parts worth copying do not need any of that. A slash command is one
markdown file and a hook is one shell script. [The tour](docs/tour.md) lists
which to read first.

## Configuration

Environment variables are read from `.env` and then `.env.local` in the
repository root. Both are gitignored. `env.example` lists the variables, and
`env.tpl` is the owner's 1Password template for the same set.

- `ANTHROPIC_API_KEY`: nightly synthesis and the review email.
- `ANTHROPIC_ADMIN_KEY`: the cost pull.
- `RESEND_API_KEY`, `REVIEW_FROM_EMAIL`, `REVIEW_TO_EMAIL`: the review email. Omit to skip email.
- `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`: the cloud database.
- `AUTH_SECRET`: signs the dashboard's session cookie, and is the preview password.
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `ADMIN_EMAILS`, `READER_EMAILS`: production sign-in.
- `BEACON_SALT`: salt for the anonymous visitor hash.
- `CRON_SECRET`, `HEALTH_TO_EMAIL`, `UPTIMEROBOT_API_KEY`: the daily health email.

## Tests

The tests are standalone scripts, not pytest.

```bash
for f in scripts/test_*.py; do .venv/bin/python "$f"; done
node scripts/test_frontend_pure.mjs
```

CI runs ruff and the suites listed in `.github/workflows/test.yml`, then deploys
`web/` when they pass. No test touches the real database.

## License

[MIT](LICENSE)
