# Current work and deferred decisions

Open items only. Shipped work is in git and the narrative is in `history.md`.
Trimmed 2026-11-14; the long version is this file's git history.

## Open

- **`block-secrets.sh` does not parse quotes, on purpose (2026-11-21).** A quoted commit message, note or PR body that mentions a reader command, an `op` command or a secret file is blocked; pass it by heredoc or from a file. A quote-aware version was built and dropped (PR #122's first three commits): two review rounds each found ways past its parser, and on 6,000 real commands it cleared no more false blocks than the simple version. A second attempt cut quoted text out with `sed` before expanding wildcards; review showed mis-paired quote marks hid unquoted words. What shipped expands every word, as before, and drops only a bare `.*` split out of a quoted search pattern. A small scanner (`mark_quoted_stars`) decides that. The quoted string must hold no reader verb, must be more than `.*` alone and must not start with a colon (a git pathspec). The exception is off for a command that names a second shell (`sh`, `ssh`, `eval` and the rest of `RUNNER`) and for anything unusual (a `#`, a backslash, a backtick, `$(` inside double quotes). What it gives up against the old hook: a quoted `.*` that something outside that list expands later from a string that names no reader, such as `python3 -c "glob.glob('.*')"`.
- **`block-secrets.sh`: what it still lets through is accepted (2026-12-03).** Two holes were closed that day. A heredoc fed to a shell (`bash <<EOF`, `cat <<EOF | sh`, `ssh host <<EOF`, `xargs`) is now checked like the rest of the command, and one fed to an interpreter or a database shell (`python3 - <<EOF`, `node`, `psql`) is checked for an env file named as written, the secrets directories, and `op read`, `op item get` and `--reveal`. The rest of the line after `<<TAG` is kept. The reader list gained `diff`, `dd` (with `if=`), `tac`, `nl` and `paste`, and a copier (`cp`, `mv`, `install`, `ln`, `rsync`, `scp`) in a command that names a secret file and `/dev/stdout`, `/dev/stderr`, `/dev/tty` or `/dev/fd/N` is blocked. `jq` was left off the list: a filter such as `.env` reads as a file name. Cost, measured on 28,531 past commands: 66 more blocked (139 before), every one a file-edit script that names an env file in its text. Run such an edit from a script file, or use the Edit tool. These stay open, on purpose:
  - A script written to a file and then run. No command hook can see it, which is why interpreter heredocs get the light check only: wildcards in them are not expanded (`glob.glob(".e*")` passes), and key, pem and credentials names do not count there.
  - A secret file reached through a variable (`F=.env; cat "$F"`).
  - A recursive read that names no file: `grep -rn KEY .`, and its twin with a catch-all pattern, `find . -name "*" -exec cat {} +`.
  - A reader the list cannot see: `$(which cat) .env`, `{cat,.env}`, or one not on the list.
  - `strip_heredocs` takes a `<<` inside quotes for a heredoc. It tests only the line that opens the heredoc for a shell name, so a heredoc on a line that also runs `bash` or `docker` is read as shell, and one piped to a shell from a later line (`{ cat <<EOF` ... `} | bash`, or `python3` with the `<<EOF` on a continuation line) is not checked.
  - In an interpreter heredoc, `op inject` without `-o`, `op run` with a child that prints the environment, and `op item create --format`.
- **ntz-conveyor in `~/src/mini-rescue/`.** Kept for good (Nico, 2026-12-11): its gitignored `db.sqlite3` may be the only copy of that data, and person-tracking is mothballed, so the question put to it on 2026-11-03 was closed unanswered. Do not delete the checkout.
- **`/readup` does not check a Fossil remote.** ear-worm's checkout has a default remote configured (seen 2026-12-04; not tested that it answers), but `readup-checks.sh` still reports `REMOTE=fossil-unchecked` for any Fossil checkout.
- **A reader's email address is still in `scripts/test_web_api.py` (6 lines, found 2026-12-04).** It was removed from `env.tpl` and three docs that day; the test file is code, so it needs a PR that swaps in an `example.com` address. Nico's own address stays in `env.tpl`, the tests and `scripts/uptimerobot.py` (his call: not a problem). Git history keeps both, accepted.
- **Per-repository opt-out from the shared-conventions sync (asked by ear-worm 2026-12-04, design not started).** ear-worm's co-builder gets rules from the block that conflict with his own. Wanted: `sync-shared-md.sh --check` reports a distinct opted-out state and `--apply` refuses, `sync-shared-fleet.sh` never applies to the repository, `/readup` stays silent, the opt-out record lives outside the opted-out repository, and Nico's own sessions there still get the rules (ear-worm proposes an untracked `CLAUDE.local.md` importing `~/.claude/claude-md-shared.md`). Nico agreed in principle. Plan written 2026-12-12: `shared-conventions-optout-plan.md`. The opt-out list is a versioned file in this repo (decided 2026-12-12); build next session.
- **A fresh clone does not run (written up 2026-12-04 in the README, "Running it yourself").** Not planned work. If someone asks to use it, the smallest step is a schema bootstrap for `prompts`, `sessions` and `commits`, an `install.sh` mode that installs only commands, bin scripts and the logging hooks, `requirements.txt` in place of the unpinned install, and the hardcoded `~/src/prompt-lab` paths routed through `PROMPT_LAB_DIR`.
- **Model prices: two known limits, nothing owed (2026-12-11).** The Costs page now lists the price of each model with spend in the window and says when the table was last checked (`docs/cost-tracking.md`, "Model prices"). (1) Stored `cost_computed_usd` is not recomputed when the table changes. The nightly pull re-reads the previous day, so a model the pricing page gains within a day of its first use heals itself; anything older needs `pull_api_costs.py --start <date>` and then a full `sync_to_turso.py`. Done once on 2026-12-11 for 2026-10-08 onward, after which computed equals reported to the cent for every model. (2) Haiku 5.5's over-100,000-token tier is priced at the lower tier. The usage report has no prompt-length dimension (the cost report labels every row `0-200k`), so the tier cannot be computed. All Haiku 5.5 spend through 2026-12-11 was at the lower tier. If that changes, computed falls below reported on the project cost page; reported is what was billed.
- **Review email: watch the next refusal (2026-12-11).** PR #135 made the tool schema strict, so `today` should no longer arrive as JSON text. If a night is still refused, the log now holds the whole payload and the decode error; read those before changing anything. A retried night records only the second call's tokens in `review_snapshots`.
- **Open issues:** #43 sign-ins panel (waits on a second reader), #85 second language for `/localize`. #9 closed 2026-12-01: the beacon shipped; fan-out to more sites is each site's work via handoff.

## Waiting on other repos

- Playwright 1.60.0 cannot install on GitHub's ubuntu-26.04 runners; 1.62.1 and later can. prntd, split-recording and musicforge are fixed. bakerylouise-v1 was told 2026-11-09 and is not fixed (checked 2026-12-04): its lockfile holds 1.60.0, CI runs on `ubuntu-latest`, and no CI run has happened since 2026-09-19, so the next push there is the first test. The handoff note was archived unfixed 2026-12-11; this line is the only reminder.
- photomirande: the accountant answered (2026-12-11). Nico gets an EIN as an individual, no LLC. Nico owes the application and then the number to photomirande, which holds the Meta verification and rename until it arrives.
- Two Pi leftovers, filed in `~/src/.handoff`: a laptop SSH key into Home Assistant's add-on, and repointing hardcoded `192.168.5.34` to `homeassistant.local`. See `pi-inventory.md`.
- Tideline needs its own `tideline`-scoped Garm consumer key.

## Garm

`GARM_GATING` is off for this dashboard and `READER_EMAILS` is the live gate. Off is a
Vercel env var, not the code default, so check `vercel env ls` before trusting this line.
Garm is the record of app admins; prompt-lab relays between garm, ibuild4you and the app
repos through handoff. Loop Phase B is live (2026-10-31). The reader-side design is in
`garm-consumer-plan.md`.

## How-to

- **New 1Password item.** Hand Nico the `op item create` command, with the secret field set to the literal placeholder `replace-this-value`; he pastes the real value in 1Password. Full rule: `BULLETIN.md`, 2026-11-20.
- **Unmapped API spend.** A new workspace lands as `__unmapped__` and the health email says so. Add it to `scripts/seed_project_workspaces.py`, run that with `--remap`, then run a FULL `sync_to_turso.py`: the nightly `--days 7` sync never carries older remapped rows.
- **Neon compute per project, this month.** `neonctl projects get <id> --org-id org-spring-cherry-36158724`.
- **Before deleting a rescued checkout,** run `git status --ignored`. A clean `git status` is not "nothing unique".

## Settled

- stars-demo is not being onboarded (2026-10-09). It stays a grey "more" entry in the chart.
- The health cron is `0 15 * * *`: 8am Pacific in summer, 7am in winter. Vercel crons are UTC-only. Not a bug.
- ibuild4you's `2026-05-18` public rollup is a deliberate skip and reappears in every draft.
- The `spike` project (4 prompts) stays unaliased.
- Parked from the design review: the iOS standalone status bar is `black-translucent`, so `theme-color` may not show; dark `--chart-1` could become `#5558e6`.

## Deferred

- UptimeRobot paid plan and real `HEARTBEAT` monitors. The mini (shut down 2026-09-25) could become the independent watcher for the "cron dead" hole.
- Cross-machine `weekly_rollups` reconciliation, until it bites.
