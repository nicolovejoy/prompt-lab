# Traps that cost real time

Each of these was missed once and cost hours. `CLAUDE.md` keeps the few that bite
on ordinary work and an index by topic; this file is the full list. Read it before
working in a topic the index names. The `reviewer` agent checks changes against it.
Moved out of `CLAUDE.md` 2026-12-03 to cut what every session loads.

- **`workflow/bin/*` and `workflow/commands/*` run from installed copies under `~/.claude/`**,
  so a committed fix is not live until copied over, per machine. Sweep:
  `for f in workflow/bin/*.sh; do diff -q "$f" ~/.claude/bin/$(basename "$f"); done`.
- **`work.zsh`'s functions are loaded once, at shell startup (`.zshrc` sources it), and stay
  in memory after that.** Reinstalling the file underneath an already-open tab does not fix
  it — that tab keeps running the stale function until it's closed and a new one opened. This
  produced the exact `-10000 AppleEvent handler failed` symptom of an already-fixed bug,
  weeks apart, purely because the terminal predated the fix (2026-09-14). Diffing installed
  vs. repo proves nothing about what a given open tab has loaded.
- **Ask what sampling window produced any "we tested it, it isn't that."** 10 requests over
  30s cannot see a 5% pass rate; UptimeRobot v2's log caps at 25 entries and Cloudflare's
  export at 500, so the oldest entry is a cap artifact, not an onset.
- **A scheduler is not a dependency mechanism.** launchd coalesces missed intervals onto one
  wake, so jobs 45 min apart start together. Ordering belongs in `nightly_pipeline.py`.
- **Never enforce a wall-clock timeout on a host that sleeps.** `time.time()` counts sleep,
  httpx's monotonic read timeout does not — the "3h19m API call" was a healthy 136s run.
- **The network gate waits for the morning, and that wall-clock deadline is deliberate.**
  launchd fires the nightly on the next wake, often a DNS-less dark wake; the gate polls until
  11:00 local (`NETWORK_DEADLINE_HOUR`), never under 180s awake. Lid shut past 11:00 = missed night.
- **A plist outlives whatever it points at, and launchd says nothing.**
  `source <file> && python …` runs nothing when the file is absent — it killed the
  bi-monthly report twice. A plist repointed at a scratch worktree survives that
  worktree's deletion: on 2026-09-20 the nightly fired into a directory whose only
  remaining file was the log recording its own `No such file or directory`. Every
  reader calls `load_env()`, so invoke python directly through `run-nightly.sh` — and
  never point a plist at a path you intend to delete.
- **SQLite's `weekday N` means next-or-SAME day**, so `date(<d>,'weekday 1','-7 days')` files
  every Monday under the wrong week. Correct bucket: `date(<d>,'weekday 0','-6 days')`.
- **Turso's `daily_summaries.prompt_version` is perpetually NULL by design** —
  `merge_summary_parts()` omits it (local provenance). Not a broken sync leg.
- **The weekly-rollup sync leg selects by `created_at`, never by `week_start`.** A week's
  rollup is written after the week ends, so a `week_start >= today-7d` window matched it on one
  Sunday a week and dropped it every other night; a week first rolled up on a Monday never
  reached Turso at all (week of 2026-10-19, found 10-27). `INSERT OR REPLACE` resets
  `created_at`, which is what makes it the write time.
- **`/api/private_history` has no allowlist of its own** — any project, gated solely by
  `SERVICE_HISTORY_KEY`. The 10-key allowlist is the *public* tier's write gate.
- **Deep coverage over an autosuspending DB needs a poll interval longer than the
  suspend window**, not a deeper URL — else the check keeps the DB warm and reports
  that it answers. Cost garm and byside their Neon CU quota; filed in
  `scripts/uptimerobot.py`. Load-shedding is not available on our side either: `deep`
  in `web/api/health_report.py` is descriptive and `_check_target()` requests
  regardless, so reduce by editing the URL, not the flag.
- **When two sources disagree about *when*, suspect a display timezone** first. UptimeRobot's
  account display was UTC-10 and cost two rounds of cross-agent confusion.
- **Prompt counts step up once on 2026-08-14 and the step is real** — a write-time filter
  dropped every prompt under 20 chars before then. Backfill is impossible.
- **`call_claude` streams the request and reassembles it; never switch it back to a
  one-shot `messages.create`.** A non-streaming call is silent until the whole output exists
  and hit the 300s read timeout on post-wake mornings; streaming pings every ~30s.
- **A full `sync_to_turso.py` runs past 120s** — for one upsert-only row write straight to
  Turso, and never let a sync leg touch `project_metadata`, which is cloud-direct. An
  unknown flag such as `--help` is ignored and does a real sync; `--dry-run` is the probe
  (2026-12-03).
- **Test UptimeRobot alerting on a throwaway monitor, never by flipping a real one to a
  failing URL** — that writes a fake outage into a permanent ratio, and the archive is never
  backfilled. Pick a target that returns a real 404 (`garm.prompt-labs.org` does):
  `https://prompt-labs.org/api/<anything>` returns **200** from the SPA catch-all.
- **A model with no `model_prices` row computes as `$0`, and there is no sibling fallback, on
  purpose.** The old prefix match priced an unknown `claude-sonnet-4-X` at its neighbour's rate
  without a word, and two 5.5 models once sat at 0 for weeks. Now the cost pull and
  `estimate_cost_cents` warn once per process, the nightly check lists the model in
  `price_checks.unpriced`, and the health email names it. The fix is a price row, not a fallback
  (2026-12-11); how to add one by hand: "Adding a price by hand" in `docs/cost-tracking.md`.
- **Turso returns `SUM()`/`COUNT()` aggregates as JSON strings** — an explicit `int()` coalesce
  is load-bearing, or chart math concatenates.
- **UptimeRobot v2's `custom_uptime_ratio` is a string** (`"100.000-99.980-99.990"`, 1d-7d-30d)
  — split and float, or every downstream average is text.
- **The SPA catch-all serves `index.html` with a 200 for unknown paths**, so a health target on
  a nonexistent path is a permanent false UP. Targets must also be unauthenticated.
- **`vercel env add` takes no value argument** — it reads one line from stdin and the trailing
  newline is the *submit*. Never pipe through `tr -d '\n'`, never loop it; verify with
  `vercel env ls`.
- **`op inject` substitutes `op://` references inside `#` comments**, and one unresolvable ref
  aborts the file. `-o .env.local` is not a workflow here (the template unions local + cloud
  secrets) — append single variables instead.
- **`web/garm_helper.py` defaults `GARM_GATING` to `on`** — the freeze is a Vercel env var, so
  an env reset silently turns gating on and fails closed.
- **The public-draft path regex only matches `/Users/…`** — tilde paths sail through. Human
  catch only.
- **Reading `/api/public_history`: the envelope key is `rollups`, not `weekly_rollups`** — the
  wrong key reports 0 rows on a healthy endpoint.
- **Deploy only from `web/`; a root deploy is refused on purpose.** The Vercel project's Root
  Directory is `.`, so `vercel --prod` from the repo root once deployed the whole checkout:
  `prompt-labs.org` served `reports/`, job logs and real-data screenshots for seven minutes
  (2026-10-29). Root `vercel.json` + `.vercelignore` now upload nothing and fail the build.
  Don't "fix" it by setting Root Directory to `web`: that breaks `cd web && vercel --prod`
  and CI, and a root deploy would still upload every private file.
- **Vercel log retention is ~1 hour** — post-hoc forensics on a daily cron is not available.
- **CI ruff is pinned to `0.15.22` — don't unpin.** An unpinned install produced 339 new-rule
  errors on a docs-only push; local-passing + CI-failing on docs = version drift.
- **`deploy` has `needs: test`**, so a starved or failing test run shows as *skipped*, not
  failed, and no prod deploy goes out silently.
- **Three Vercel diagnostics produce false conclusions:** repo-level webhooks (Vercel uses a
  GitHub App; check `link` on `GET /v9/projects/<id>`), grepping HTML for `_vercel/insights`
  (randomized path), `githubCommitSha` (stamped on manual deploys). Tell: zero previews ever.
