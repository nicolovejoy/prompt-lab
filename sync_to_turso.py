#!/usr/bin/env python3
"""Sync processed knowledge from local SQLite to Turso.

Pushes daily_summaries, weekly_rollups, review_snapshots,
project_snapshots, and the public_* tables consumed by external sites
(e.g. pianohouseproject.org). Does NOT sync raw prompts or sessions
(privacy).

Usage:
  python sync_to_turso.py              # sync all processed tables
  python sync_to_turso.py --days 7     # only sync last 7 days of data
  python sync_to_turso.py --dry-run    # show what would be synced

Requires TURSO_DATABASE_URL and TURSO_AUTH_TOKEN in .env or environment.

Per-row failures no longer pass silently (#59): every upsert that raises is
still printed immediately, but also recorded in the module-level _FAILURES
list. The run finishes every table regardless, then main() exits 1 if any
failures were recorded — so a partial sync reports failed to the nightly
pipeline instead of reading as full success.
"""

import json
import os
import socket
import subprocess
import sys
from datetime import datetime, timedelta

from claude_api import load_env
from store.sqlite_store import SqliteKnowledgeStore
from store.turso_store import TursoKnowledgeStore

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

# Per-row sync failures, reset at the start of main() and drained by finish()
# (#59). A module-level list rather than threading a mutable arg through
# every sync_* call — those already return a synced-count and take no
# failures parameter.
_FAILURES: list[str] = []


def record_failure(table, row_id, exc):
    """Record one swallowed exception so a partial sync can't exit 0 (#59).

    Appends a human-readable "<table>: <row identifier>: <ExceptionType>:
    <message>" string to _FAILURES. Callers still print immediately too —
    this only adds a record, it doesn't replace the print.
    """
    _FAILURES.append(f"{table}: {row_id}: {type(exc).__name__}: {exc}")


def machine_label():
    """Stable label naming this machine in merged summaries.

    GROUND_CONTROL_MACHINE (set it in each machine's .env.local: `laptop`,
    `mini`) wins; the fallback is the short hostname lowercased. The override
    exists because hostnames change — the mini was renamed at its 2026-08
    re-purposing — and a renamed machine must not fork its own history into
    two part rows.
    """
    return os.environ.get("GROUND_CONTROL_MACHINE") or \
        socket.gethostname().split(".")[0].lower()


def merge_summary_parts(parts):
    """Deterministically merge per-machine parts for one (project, date).

    Pure function: the same set of parts in any order produces an identical
    row. Counts are int()-coerced — Turso returns numbers as strings.
    """
    def kd(p):
        v = p.get("key_decisions") or []
        return json.loads(v) if isinstance(v, str) else v

    parts = sorted(parts, key=lambda p: p["machine"])
    if len(parts) == 1:
        p = parts[0]
        return {
            "project": p["project"], "date": p["date"],
            "summary": p["summary"], "key_decisions": kd(p),
            "prompt_count": int(p.get("prompt_count") or 0),
            "session_count": int(p.get("session_count") or 0),
            "commit_count": int(p.get("commit_count") or 0),
            "model": p.get("model") or "unknown",
        }
    decisions = []
    for p in parts:
        for d in kd(p):
            if d not in decisions:
                decisions.append(d)
    return {
        "project": parts[0]["project"], "date": parts[0]["date"],
        "summary": "\n".join(f"[{p['machine']}] {p['summary']}" for p in parts),
        "key_decisions": decisions,
        "prompt_count": sum(int(p.get("prompt_count") or 0) for p in parts),
        "session_count": sum(int(p.get("session_count") or 0) for p in parts),
        "commit_count": sum(int(p.get("commit_count") or 0) for p in parts),
        "model": "merged",
    }


def sync_daily_summaries(local, remote, since, dry_run):
    """Push this machine's summaries as parts, then rebuild merged rows.

    Replaces the blind whole-row upsert that let two machines clobber each
    other on shared project-days. Parts go up first into daily_summaries_machine
    (idempotent on project+date+machine), then every (project, date) pair with
    parts in the synced window is rebuilt from ALL machines' parts — rebuilding
    a pair is always safe because the merge is a pure function of its parts.
    Historical days with no parts yet keep their existing merged rows; a full
    sync (no --days) from each machine backfills parts for all history.
    """
    rows = local.get_daily_summaries(since=since)
    if not rows:
        print("  daily_summaries: 0 rows (skip)")
        return 0
    if dry_run:
        print(f"  daily_summaries: {len(rows)} rows (dry run)")
        return len(rows)

    machine = machine_label()
    buffer = []
    orig_execute = remote._execute
    remote._execute = lambda sql, args=None: buffer.append((sql, args or []))
    synced = 0
    try:
        for row in rows:
            try:
                kd = row["key_decisions"]
                remote.upsert_daily_summary_part(
                    project=row["project"], date=row["date"], machine=machine,
                    summary=row["summary"],
                    key_decisions=json.loads(kd) if isinstance(kd, str) else (kd or []),
                    prompt_count=row.get("prompt_count", 0) or 0,
                    session_count=row.get("session_count", 0) or 0,
                    commit_count=row.get("commit_count", 0) or 0,
                    model=row.get("model", "unknown"))
                synced += 1
            except Exception as e:
                ident = f"{row.get('project', '?')}/{row.get('date', '?')}"
                print(f"  daily_summaries: error on part {ident}: {e}")
                record_failure("daily_summaries", ident, e)
    finally:
        remote._execute = orig_execute
    for i in range(0, len(buffer), 100):
        remote._execute_many(buffer[i:i + 100])
    failed = len(rows) - synced
    if failed:
        print(f"  daily_summaries: {synced} parts synced as '{machine}', {failed} failed")
    else:
        print(f"  daily_summaries: {synced} parts synced as '{machine}'")

    dates = sorted({r["date"] for r in rows})
    parts = remote.get_daily_summary_parts(since=dates[0], until=dates[-1])
    grouped = {}
    for p in parts:
        grouped.setdefault((p["project"], p["date"]), []).append(p)

    buffer = []
    remote._execute = lambda sql, args=None: buffer.append((sql, args or []))
    rebuilt = 0
    try:
        for (project, date), pair_parts in grouped.items():
            try:
                remote.upsert_daily_summary(**merge_summary_parts(pair_parts))
                rebuilt += 1
            except Exception as e:
                ident = f"{project}/{date}"
                print(f"  daily_summaries: error rebuilding {ident}: {e}")
                record_failure("daily_summaries", ident, e)
    finally:
        remote._execute = orig_execute
    for i in range(0, len(buffer), 100):
        remote._execute_many(buffer[i:i + 100])
    print(f"  daily_summaries: {rebuilt} merged rows rebuilt")
    return synced



def recent_weekly_rollups(local, since):
    """Weekly rollups written on or after `since` (a YYYY-MM-DD date), or all
    of them when `since` is None.

    Selected by created_at, NOT by week_start. A week's rollup is written
    after the week ends, so `week_start >= today - 7d` matches it on exactly
    one night: the Sunday where the two dates coincide. Every other night
    read "weekly_rollups: 0 rows (skip)", and a rollup first written on a
    Monday or later — the week of 2026-10-19, written 10-27 — could never
    reach Turso at all (found 2026-10-27; the publish log showed rows synced
    only on 10-05, 10-12 and 10-19). The local upsert is INSERT OR REPLACE,
    which resets created_at, so created_at is the write time: a re-rolled
    old week syncs too. created_at is UTC and `since` is a local date; the
    UTC date of a write is never earlier than its local date, so the
    comparison cannot miss a row. A legacy row with no created_at has not
    changed and is left to the full sync.
    """
    rows = local.get_weekly_rollups()
    if not since:
        return rows
    return [r for r in rows if (r.get("created_at") or "")[:10] >= since]

def recent_price_checks(local, since):
    """Price-check rows dated on or after `since`, or all of them when `since`
    is None. There is one row per lab day, so the store's default limit of 30
    would cut a full sync short; the cap here is far above any real count."""
    return local.get_price_checks(since=since, limit=100000)


def push_model_price(remote, row):
    remote.upsert_model_price(
        model=row["model"], effective_date=row["effective_date"],
        input_cents=row["input_cents"], output_cents=row["output_cents"],
        cache_write_5m_cents=row.get("cache_write_5m_cents"),
        cache_write_1h_cents=row.get("cache_write_1h_cents"),
        cache_read_cents=row.get("cache_read_cents"),
        source=row["source"],
    )


def push_price_check(remote, row):
    remote.upsert_price_check(
        date=row["date"], checked_at=row["checked_at"],
        outcome=row["outcome"], models_seen=row.get("models_seen", 0) or 0,
        changes=row.get("changes") or [], unpriced=row.get("unpriced") or [],
        note=row.get("note"),
    )


def sync_table(local, remote, table_name, query_fn, upsert_fn, dry_run=False, chunk=100):
    """Sync rows from local to remote, batching writes via _execute_many.

    Buffers each upsert_fn's _execute call into (sql, args) tuples, then flushes
    in chunks via remote._execute_many. ~50–100x fewer HTTP round-trips than
    one-row-per-request.
    """
    rows = query_fn(local)
    if not rows:
        print(f"  {table_name}: 0 rows (skip)")
        return 0

    if dry_run:
        print(f"  {table_name}: {len(rows)} rows (dry run)")
        return len(rows)

    buffer = []
    orig_execute = remote._execute

    def buffered_execute(sql, args=None):
        buffer.append((sql, args or []))

    remote._execute = buffered_execute
    synced = 0
    failed = 0
    try:
        for row in rows:
            try:
                upsert_fn(remote, row)
                synced += 1
            except Exception as e:
                row_id = row.get("id", "?")
                print(f"  {table_name}: error on row {row_id}: {e}")
                record_failure(table_name, row_id, e)
                failed += 1
    finally:
        remote._execute = orig_execute

    n = len(buffer)
    for i in range(0, n, chunk):
        remote._execute_many(buffer[i:i + chunk])
        done = min(i + chunk, n)
        if n > chunk:
            print(f"  {table_name}: {done}/{n} synced")
    if failed:
        print(f"  {table_name}: {synced} rows synced, {failed} failed")
    else:
        print(f"  {table_name}: {synced} rows synced")
    return synced


def check_public_allowlist_drift():
    """Non-fatal post-sync guard: flag public_* rows outside docs/public-allowlist.txt.

    Sync is where drift actually lands in Turso (this script only upserts, never
    deletes), so it's the natural place to catch it. Never affects this script's
    own exit code — see scripts/check_public_allowlist.py for the audit itself
    and the unpublish fix path.
    """
    script = os.path.join(REPO_ROOT, "scripts", "check_public_allowlist.py")
    try:
        result = subprocess.run(
            [sys.executable, script], capture_output=True, text=True, timeout=30
        )
    except Exception as e:
        print(f"\npublic-allowlist check: could not run ({e}) — skipping, non-fatal")
        return

    if result.returncode == 0:
        print("\npublic-allowlist check: OK (no drift)")
    elif result.returncode == 10:
        print("\n⚠️  public-allowlist check: DRIFT — public rows outside the allowlist")
        print(result.stdout.strip())
    else:
        print(f"\npublic-allowlist check: could not complete (exit {result.returncode})")
        if result.stderr:
            print(result.stderr.strip())


def main():
    global _FAILURES
    _FAILURES = []
    sys.stdout.reconfigure(line_buffering=True)
    dry_run = "--dry-run" in sys.argv
    days = None
    for i, arg in enumerate(sys.argv[1:], 1):
        if arg == "--days" and i < len(sys.argv) - 1:
            days = int(sys.argv[i + 1])

    # Load environment
    load_env()

    url = os.environ.get("TURSO_DATABASE_URL")
    token = os.environ.get("TURSO_AUTH_TOKEN")
    if not url or not token:
        print("Error: TURSO_DATABASE_URL and TURSO_AUTH_TOKEN must be set", file=sys.stderr)
        print("  Add them to .env or set as environment variables", file=sys.stderr)
        sys.exit(1)

    since = None
    if days:
        since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        print(f"Syncing last {days} days (since {since})")
    else:
        print("Syncing all processed data")

    if dry_run:
        print("(dry run — no writes)")

    local = SqliteKnowledgeStore()
    remote = TursoKnowledgeStore(url=url, token=token)

    # Ensure remote tables exist
    if not dry_run:
        print("Running remote migrations...")
        remote.migrate()

    total = 0

    # Daily summaries — per-machine parts + deterministic merge, NOT the
    # generic blind upsert: two machines on one project-day must both survive.
    total += sync_daily_summaries(local, remote, since, dry_run)

    # Weekly rollups — selected by write time, never by week_start (see
    # recent_weekly_rollups).
    total += sync_table(
        local, remote, "weekly_rollups",
        lambda s: recent_weekly_rollups(s, since),
        lambda r, row: r.upsert_weekly_rollup(
            project=row["project"], week_start=row["week_start"],
            narrative=row["narrative"],
            highlights=json.loads(row["highlights"]) if isinstance(row["highlights"], str) else (row["highlights"] or []),
            daily_summary_ids=json.loads(row["daily_summary_ids"]) if isinstance(row["daily_summary_ids"], str) else (row["daily_summary_ids"] or []),
            prompt_count=row.get("prompt_count", 0) or 0,
            session_count=row.get("session_count", 0) or 0,
            commit_count=row.get("commit_count", 0) or 0,
            model=row.get("model", "unknown"),
            prompt_version=row.get("prompt_version"),
        ),
        dry_run,
    )

    # Review snapshots
    total += sync_table(
        local, remote, "review_snapshots",
        lambda s: s.get_review_snapshots(limit=100),
        lambda r, row: r.save_review_snapshot(
            review_type=row["review_type"], date=row["date"],
            subject=row.get("subject"),
            content_html=row.get("content_html"),
            content_text=row.get("content_text"),
            content_markdown=row.get("content_markdown"),
            model=row.get("model", "unknown"),
            input_tokens=row.get("input_tokens", 0) or 0,
            output_tokens=row.get("output_tokens", 0) or 0,
            sent_id=row.get("sent_id"),
        ),
        dry_run,
    )

    # Project snapshots
    total += sync_table(
        local, remote, "project_snapshots",
        lambda s: [s.get_project_snapshot(p) for p in s.get_all_project_names()
                    if s.get_project_snapshot(p) is not None],
        lambda r, row: r.save_project_snapshot(
            project=row["project"], date=row["snapshot_date"],
            data=row["data"] if isinstance(row["data"], dict) else json.loads(row["data"]),
        ),
        dry_run,
    )

    # Public session summaries (consumed by external sites; safe-by-construction)
    total += sync_table(
        local, remote, "public_session_summaries",
        lambda s: s.get_public_session_summaries(since=since),
        lambda r, row: r.upsert_public_session_summary(
            project=row["project"], session_id=row["session_id"],
            started_at=row["started_at"],
            public_summary=row.get("public_summary"),
        ),
        dry_run,
    )

    # Public weekly rollups
    total += sync_table(
        local, remote, "public_weekly_rollups",
        lambda s: s.get_public_weekly_rollups(since=since),
        lambda r, row: r.upsert_public_weekly_rollup(
            project=row["project"], week_of=row["week_of"],
            public_summary=row.get("public_summary"),
            session_count=row.get("session_count", 0) or 0,
            commit_count=row.get("commit_count", 0) or 0,
        ),
        dry_run,
    )

    # Project workspaces (small metadata; sync all)
    total += sync_table(
        local, remote, "project_workspaces",
        lambda s: s.get_project_workspaces(),
        lambda r, row: r.upsert_project_workspace(
            workspace_id=row["workspace_id"],
            workspace_name=row["workspace_name"],
            project=row["project"],
        ),
        dry_run,
    )

    # API usage (per-model tokens)
    total += sync_table(
        local, remote, "api_usage",
        lambda s: s.get_api_usage(since=since),
        lambda r, row: r.upsert_api_usage(
            date=row["date"], workspace_id=row["workspace_id"],
            project=row["project"], model=row["model"],
            input_tokens=row.get("input_tokens", 0) or 0,
            cached_input_tokens=row.get("cached_input_tokens", 0) or 0,
            cache_creation_tokens=row.get("cache_creation_tokens", 0) or 0,
            output_tokens=row.get("output_tokens", 0) or 0,
            cost_computed_usd=row.get("cost_computed_usd", 0.0) or 0.0,
        ),
        dry_run,
    )

    # API costs (per-workspace×description USD; grain matches Admin API
    # response when grouped by description)
    total += sync_table(
        local, remote, "api_costs",
        lambda s: s.get_api_costs(since=since),
        lambda r, row: r.upsert_api_cost(
            date=row["date"], workspace_id=row["workspace_id"],
            project=row["project"], description=row["description"],
            model=row.get("model"), cost_type=row.get("cost_type"),
            token_type=row.get("token_type"),
            service_tier=row.get("service_tier"),
            context_window=row.get("context_window"),
            inference_geo=row.get("inference_geo"),
            cost_reported_usd=row.get("cost_reported_usd", 0.0) or 0.0,
        ),
        dry_run,
    )

    # Model prices: every row on every run. The table is small, and a row's
    # effective_date can sit far behind `since`: seed rows are dated
    # 1970-01-01, and a cache-price fill rewrites an old row in place.
    total += sync_table(
        local, remote, "model_prices",
        lambda s: s.get_model_prices(),
        push_model_price,
        dry_run,
    )

    # Price checks: the nightly's record of each pricing-page check, which
    # the health email reads.
    total += sync_table(
        local, remote, "price_checks",
        lambda s: recent_price_checks(s, since),
        push_price_check,
        dry_run,
    )

    # Claude Code Analytics (per-user-per-day-per-model)
    total += sync_table(
        local, remote, "claude_code_usage",
        lambda s: s.get_claude_code_usage(since=since),
        lambda r, row: r.upsert_claude_code_usage(
            date=row["date"], actor_kind=row["actor_kind"],
            actor_id=row["actor_id"],
            customer_type=row.get("customer_type"),
            terminal_type=row.get("terminal_type"),
            organization_id=row.get("organization_id"),
            sessions=row.get("sessions", 0) or 0,
            lines_added=row.get("lines_added", 0) or 0,
            lines_removed=row.get("lines_removed", 0) or 0,
            commits=row.get("commits", 0) or 0,
            prs=row.get("prs", 0) or 0,
            edit_accepted=row.get("edit_accepted", 0) or 0,
            edit_rejected=row.get("edit_rejected", 0) or 0,
            multi_edit_accepted=row.get("multi_edit_accepted", 0) or 0,
            multi_edit_rejected=row.get("multi_edit_rejected", 0) or 0,
            write_accepted=row.get("write_accepted", 0) or 0,
            write_rejected=row.get("write_rejected", 0) or 0,
            notebook_edit_accepted=row.get("notebook_edit_accepted", 0) or 0,
            notebook_edit_rejected=row.get("notebook_edit_rejected", 0) or 0,
            model=row["model"],
            input_tokens=row.get("input_tokens", 0) or 0,
            output_tokens=row.get("output_tokens", 0) or 0,
            cache_read_tokens=row.get("cache_read_tokens", 0) or 0,
            cache_creation_tokens=row.get("cache_creation_tokens", 0) or 0,
            estimated_cost_cents=row.get("estimated_cost_cents", 0.0) or 0.0,
        ),
        dry_run,
    )

    # Project aliases
    try:
        alias_rows = [
            dict(r) for r in local._conn.execute(
                "SELECT alias, canonical FROM project_aliases"
            ).fetchall()
        ]
        if alias_rows:
            if dry_run:
                print(f"  project_aliases: {len(alias_rows)} rows (dry run)")
            else:
                for row in alias_rows:
                    remote._execute(
                        "INSERT OR REPLACE INTO project_aliases (alias, canonical) VALUES (?, ?)",
                        [row["alias"], row["canonical"]],
                    )
                print(f"  project_aliases: {len(alias_rows)} rows synced")
            total += len(alias_rows)
        else:
            print("  project_aliases: 0 rows (skip)")
    except Exception as e:
        print(f"  project_aliases: {e}")
        record_failure("project_aliases", "all", e)

    local.close()
    remote.close()

    print(f"\nTotal: {total} rows {'would be ' if dry_run else ''}synced")

    check_public_allowlist_drift()

    sys.exit(finish(_FAILURES))


def finish(failures):
    """Decide the run's exit status from recorded failures (#59).

    Factored out of main() so the exit decision is testable without running
    the whole sync. No failures -> 0, same as before. Any failures -> print
    the FAILED block (capped at 20 lines) and return 1, so a partial sync
    reports failed to the nightly pipeline instead of reading as success.
    """
    if not failures:
        return 0
    print(f"\nFAILED: {len(failures)} row(s) did not sync:")
    cap = 20
    for f in failures[:cap]:
        print(f"  {f}")
    if len(failures) > cap:
        print(f"  … and {len(failures) - cap} more")
    return 1


if __name__ == "__main__":
    main()
