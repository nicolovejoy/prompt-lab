# Current work and deferred decisions

Open items only. Shipped work is in git and the narrative is in `history.md`.
Trimmed 2026-11-14; the long version is this file's git history.

## Open

- **The nightly's move to Sonnet 5.6 waits on Nico's merge (2026-12-21).** PR #142. After the merge, `git pull` on the laptop, then read the first night's log: each Claude call should succeed on attempt 1 and the price check should add the 5.6 rows. `web/api/ask.py` stays on 4.6 while Ask is mothballed.
- **ntz-conveyor in `~/src/mini-rescue/`.** Kept for good (Nico, 2026-12-11): its gitignored `db.sqlite3` may be the only copy of that data, and person-tracking is mothballed, so the question put to it on 2026-11-03 was closed unanswered. Do not delete the checkout.
- **`/readup` does not check a Fossil remote.** ear-worm's checkout has a default remote configured (seen 2026-12-04; not tested that it answers), but `readup-checks.sh` still reports `REMOTE=fossil-unchecked` for any Fossil checkout.
- **A fresh clone does not run (written up 2026-12-04 in the README, "Running it yourself").** Not planned work. If someone asks to use it, the smallest step is a schema bootstrap for `prompts`, `sessions` and `commits`, an `install.sh` mode that installs only commands, bin scripts and the logging hooks, `requirements.txt` in place of the unpinned install, and the hardcoded `~/src/prompt-lab` paths routed through `PROMPT_LAB_DIR`.
- **Model prices: two known limits, nothing owed (2026-12-11).** The Costs page now lists the price of each model with spend in the window and says when the table was last checked (`docs/cost-tracking.md`, "Model prices"). (1) Stored `cost_computed_usd` is not recomputed when the table changes. The nightly pull re-reads the previous day, so a model the pricing page gains within a day of its first use heals itself; anything older needs `pull_api_costs.py --start <date>` and then a full `sync_to_turso.py`. Done once on 2026-12-11 for 2026-10-08 onward, after which computed equals reported to the cent for every model. (2) Haiku 5.5's over-100,000-token tier is priced at the lower tier. The usage report has no prompt-length dimension (the cost report labels every row `0-200k`), so the tier cannot be computed. All Haiku 5.5 spend through 2026-12-11 was at the lower tier. If that changes, computed falls below reported on the project cost page; reported is what was billed.
- **Review email: watch the next refusal (2026-12-11).** PR #135 made the tool schema strict, so `today` should no longer arrive as JSON text. If a night is still refused, the log now holds the whole payload and the decode error; read those before changing anything. A retried night records only the second call's tokens in `review_snapshots`.
- **Open issues:** #43 sign-ins panel (waits on a second reader), #85 second language for `/localize`. #9 closed 2026-12-01: the beacon shipped; fan-out to more sites is each site's work via handoff.

## Waiting on other repos

- Playwright 1.60.0 cannot install on GitHub's ubuntu-26.04 runners; 1.62.1 and later can. prntd, split-recording and musicforge are fixed. bakerylouise-v1 was told 2026-11-09 and is not fixed (checked 2026-12-04): its lockfile holds 1.60.0, CI runs on `ubuntu-latest`, and no CI run has happened since 2026-09-19, so the next push there is the first test. The handoff note was archived unfixed 2026-12-11; this line is the only reminder.
- photomirande: the accountant answered (2026-12-11). Nico gets an EIN as an individual, no LLC. Nico owes the application and then the number to photomirande, which holds the Meta verification and rename until it arrives.
- Two Pi leftovers, filed in `~/src/.handoff`: a laptop SSH key into Home Assistant's add-on, and repointing hardcoded `192.168.5.34` to `homeassistant.local`. See `pi-inventory.md`.
- Tideline needs its own `tideline`-scoped Garm consumer key.
- ear-worm: opted out of the shared-conventions block, live 2026-12-15 (`workflow/shared-optout.txt`). Its untracked `CLAUDE.local.md` (one `@import` of the shared file) gives Nico's own sessions there the rules; in place 2026-12-21. It stays out of `ignore-glob`, which is versioned.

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
- Email addresses in the repo (2026-12-12). The reader's address is out of `env.tpl`, three docs and the test fixtures, which use an `example.com` one. Nico's own address stays in `env.tpl`, the tests and `scripts/uptimerobot.py` (his call: not a problem). Git history keeps both, accepted.
- Parked from the design review: the iOS standalone status bar is `black-translucent`, so `theme-color` may not show; dark `--chart-1` could become `#5558e6`.

## Deferred

- UptimeRobot paid plan and real `HEARTBEAT` monitors. The mini (shut down 2026-09-25) could become the independent watcher for the "cron dead" hole.
- Cross-machine `weekly_rollups` reconciliation, until it bites.
