"""Artifact-freshness declarations, shared by two readers on purpose.

The Vercel health email (web/api/health_report.py) runs these against Turso
and grades the age. nightly_pipeline.py runs the same SQL against the LOCAL
store at the end of a run and stamps the results into the run record as
`claims` — "here is what existed locally when I finished".

Both readers must name the same artifacts or the cross-check is meaningless:
comparing a claim against a differently-scoped remote query would answer a
question nobody asked. That is why this list has one home.

What the cross-check buys, and it is the point of the whole mechanism: today
the health email sees only Turso, so when local holds a row the cloud lacks
it reports "stale" and cannot say whether the job failed to PRODUCE or failed
to PUBLISH — different bugs, different fixes. With claims it can say which.

`uptime_daily` is deliberately absent: it is cloud-direct, written by the
Vercel cron itself, and has no local counterpart for the pipeline to claim.
health_report.py appends it to its own HEARTBEATS list.

Thresholds are DAYS, not hours — every artifact here is date-granular.
"""

from __future__ import annotations

# (label, sql, max_age_days)
ARTIFACT_CHECKS = [
    # Graded on delivery, not composition: a failed send still writes the
    # snapshot (so the review is kept), and grading the bare row would read a
    # Resend 403 as fresh — the 60-night outage's exact shape. Rows from
    # before 2026-11-06 have no sent_id; only the newest sent day matters.
    ("review email",
     "SELECT max(date) AS d FROM review_snapshots "
     "WHERE review_type IN ('daily_email', 'weekly_email') "
     "AND sent_id IS NOT NULL", 2),
    # A day with no prompts writes no summary, so one quiet day makes the
    # newest row 2 days old on a healthy pipeline (read STALE 2026-12-11
    # after an empty 2026-12-10). 3 rides out one quiet day; two in a row
    # still alarm.
    ("synthesizer", "SELECT max(date) AS d FROM daily_summaries", 3),
    # max(week_start), not the write date: week W is rolled up by the nightly
    # after its Sunday (W+8), so a healthy newest week_start peaks at 14 days
    # old the Sunday before W+7 lands. 10 alarmed every Thu-Sun; 15 is the
    # tightest value that stays green at the peak and still goes red the same
    # morning a Monday rollup is missed.
    ("weekly rollups", "SELECT max(week_start) AS d FROM weekly_rollups", 15),
    # Anthropic's Admin API reports a day behind, so yesterday is the normal
    # newest row — 2 would alarm on a healthy pipeline.
    ("cost pull + sync", "SELECT max(date) AS d FROM api_costs", 3),
    ("bi-monthly report",
     "SELECT max(date) AS d FROM review_snapshots "
     "WHERE review_type = 'monthly_report'", 20),
    # Only an `ok` check counts: a refused or failed check writes its row
    # too, and grading that row would read a broken parser as fresh. The
    # refusal itself is a separate problem line in the health email.
    ("price check",
     "SELECT max(date) AS d FROM price_checks WHERE outcome = 'ok'", 3),
]
