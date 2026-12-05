# The failure shape this repo keeps hitting

Moved out of `CLAUDE.md` on 2026-12-04, unchanged. `CLAUDE.md` keeps the short form.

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
