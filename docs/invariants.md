# Invariants: the things that must not be broken

Moved out of `CLAUDE.md` on 2026-12-04, unchanged. `CLAUDE.md` keeps the short form.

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
