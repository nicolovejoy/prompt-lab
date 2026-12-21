#!/usr/bin/env python3
"""Synthesizer — generates daily summaries, weekly rollups, and project snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import heartbeat
from claude_api import SONNET, call_claude, estimate_cost_cents, get_client, load_env
from store import get_store
from store.sqlite_store import SqliteKnowledgeStore
from workflow.bin._gc_day_context import build_context, save_summary


def prompt_version(system: str, tool: dict) -> str:
    """Stable digest of the prompt that produced an artifact.

    `model` alone does not identify a vintage: these prompts get iterated, and
    without this an old row is indistinguishable from a new one produced by
    different instructions.
    """
    payload = json.dumps({"system": system, "tool": tool}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Tool definitions for structured output
# ---------------------------------------------------------------------------

SUMMARY_TOOL = {
    "name": "generate_summary",
    "strict": True,
    "description": "Generate a daily summary of the developer's work.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "2-4 sentence summary of what was accomplished"},
            "key_decisions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Key decisions made during the day",
            },
        },
        "required": ["summary", "key_decisions"],
        "additionalProperties": False,
    },
}

# ---------------------------------------------------------------------------
# Synthesis functions
# ---------------------------------------------------------------------------

def synthesize_daily_summaries(store, client, target_date=None):
    """Generate daily summaries for all unsummarized (project, date) pairs.

    Returns (attempted, errored) — counted per (project, date) pair that
    actually reached the API call, not per pair discovered.
    """
    pairs = store.get_unsummarized_days(target_date)
    if not pairs:
        print("No unsummarized days found.")
        return 0, 0

    print(f"Found {len(pairs)} unsummarized day(s).")

    attempted = 0
    errored = 0

    for project, date in pairs:
        print(f"  Summarizing {project} / {date}...", end=" ", flush=True)
        context = (build_context(store, project, date)
                   if isinstance(store, SqliteKnowledgeStore) else None)
        data = (dict(prompts=[{"prompt": p} for p in context["prompts"]],
                     sessions=context["sessions"], commits=context["commits"])
                if context else store.get_day_data(project, date))
        counts = (context["counts"] if context else
                  {key: len(data[key]) for key in ("prompts", "sessions", "commits")})

        prompt_texts = [f"- {p['prompt']}" for p in data["prompts"] if p.get("prompt")]
        commit_texts = [f"- {c['hash'][:8]}: {c['message']}" for c in data["commits"] if c.get("message")]
        session_texts = [f"- {s.get('summary', '(no summary)')}" for s in data["sessions"]]

        user_msg = f"""Project: {project}
Date: {date}

Prompts ({len(data['prompts'])}):
{chr(10).join(prompt_texts) or '(none)'}

Commits ({len(data['commits'])}):
{chr(10).join(commit_texts) or '(none)'}

Sessions ({len(data['sessions'])}):
{chr(10).join(session_texts) or '(none)'}"""

        if context:
            user_msg += "\n\nPrior daily prose and decisions (preserve contributions):\n" + json.dumps(context["existing_daily"])
            user_msg += "\nExact counts and clipping metadata:\n" + json.dumps(
                {"counts": counts, "truncation": context["truncation"]})

        system = """You summarize a developer's daily work on a project.
Focus on WHAT was done and WHY, not low-level details. Be concise."""

        attempted += 1
        try:
            result = call_claude(client, model=SONNET, system=system,
                                 user_msg=user_msg, tool=SUMMARY_TOOL)
            parsed = result["parsed"]
            cost = estimate_cost_cents(result["model"], result["input_tokens"],
                                       result["output_tokens"])

            payload = dict(
                project=project, date=date,
                summary=parsed.get("summary", ""),
                key_decisions=parsed.get("key_decisions", []),
                prompt_count=counts["prompts"],
                session_count=counts["sessions"],
                commit_count=counts["commits"],
                model=result["model"],
                prompt_version=prompt_version(system, SUMMARY_TOOL),
            )

            if context:
                payload.update(context_revision=context["context_revision"],
                               synthesis_session_id=None)
                save_summary(store, project, payload)
            else:
                store.upsert_daily_summary(**payload)

            store.log_synthesis(
                run_type="daily", target_date=date, project=project,
                model=result["model"], input_tokens=result["input_tokens"],
                output_tokens=result["output_tokens"], cost_cents=cost,
                duration_ms=result["duration_ms"], status="success",
            )

            print(f"OK ({result['input_tokens']}+{result['output_tokens']} tokens, ${cost/100:.4f})")

        except Exception as e:
            errored += 1
            store.log_synthesis(
                run_type="daily", target_date=date, project=project,
                model=SONNET, input_tokens=0, output_tokens=0,
                cost_cents=0, duration_ms=0, status="error",
                error_message=str(e),
            )
            print(f"ERROR: {e}")

    return attempted, errored


WEEKLY_ROLLUP_TOOL = {
    "name": "generate_weekly_rollup",
    "strict": True,
    "description": "Generate a weekly rollup from daily summaries.",
    "input_schema": {
        "type": "object",
        "properties": {
            "narrative": {"type": "string", "description": "3-5 sentence narrative of the week's work"},
            "highlights": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Key accomplishments or milestones from the week",
            },
        },
        "required": ["narrative", "highlights"],
        "additionalProperties": False,
    },
}


def synthesize_weekly_rollups(store, client):
    """Generate weekly rollups for completed weeks missing them.

    Returns (attempted, errored) — a week skipped for lack of summaries never
    reaches the API and is not counted as attempted.
    """
    pairs = store.get_weeks_without_rollups()
    if not pairs:
        print("No weeks need rollups.")
        return 0, 0

    print(f"Found {len(pairs)} week(s) to roll up.")

    attempted = 0
    errored = 0

    for project, week_start in pairs:
        print(f"  Rollup {project} / week of {week_start}...", end=" ", flush=True)

        summaries = store.get_daily_summaries_for_week(project, week_start)
        if not summaries:
            print("SKIP (no summaries)")
            continue

        summary_texts = [f"[{s['date']}] {s['summary']}" for s in summaries]
        summary_ids = [s["id"] for s in summaries]
        total_prompts = sum(s.get("prompt_count", 0) for s in summaries)
        total_sessions = sum(s.get("session_count", 0) for s in summaries)
        total_commits = sum(s.get("commit_count", 0) for s in summaries)

        user_msg = f"""Project: {project}
Week of: {week_start}
Active days: {len(summaries)}

Daily summaries:
{chr(10).join(summary_texts)}"""

        system = """You write concise weekly rollups of a developer's work on a project.
Synthesize the daily summaries into a cohesive narrative of what happened that week.
Focus on progress, decisions, and direction — not individual tasks."""

        attempted += 1
        try:
            result = call_claude(client, model=SONNET, system=system,
                                 user_msg=user_msg, tool=WEEKLY_ROLLUP_TOOL)
            parsed = result["parsed"]
            cost = estimate_cost_cents(result["model"], result["input_tokens"],
                                       result["output_tokens"])

            store.upsert_weekly_rollup(
                project=project, week_start=week_start,
                narrative=parsed.get("narrative", ""),
                highlights=parsed.get("highlights", []),
                daily_summary_ids=summary_ids,
                prompt_count=total_prompts,
                session_count=total_sessions,
                commit_count=total_commits,
                model=result["model"],
                prompt_version=prompt_version(system, WEEKLY_ROLLUP_TOOL),
            )

            store.log_synthesis(
                run_type="weekly_rollup", target_date=week_start, project=project,
                model=result["model"], input_tokens=result["input_tokens"],
                output_tokens=result["output_tokens"], cost_cents=cost,
                duration_ms=result["duration_ms"], status="success",
            )

            print(f"OK ({len(summaries)} days, ${cost/100:.4f})")

        except Exception as e:
            errored += 1
            store.log_synthesis(
                run_type="weekly_rollup", target_date=week_start, project=project,
                model=SONNET, input_tokens=0, output_tokens=0,
                cost_cents=0, duration_ms=0, status="error",
                error_message=str(e),
            )
            print(f"ERROR: {e}")

    return attempted, errored


PROJECT_STATE_TOOL = {
    "name": "generate_project_state",
    "strict": True,
    "description": "Generate a concise project state summary.",
    "input_schema": {
        "type": "object",
        "properties": {
            "state_summary": {
                "type": "string",
                "description": "2-4 sentence summary of where this project stands right now: what it is, recent direction, current status, and what's next",
            },
        },
        "required": ["state_summary"],
        "additionalProperties": False,
    },
}


def synthesize_project_states(store, client):
    """Generate weekly project state summaries. Runs on Sundays.

    Returns (attempted, errored) — one attempt per project.
    """
    projects = store.get_projects_with_recent_summaries(n_days=14)
    if not projects:
        print("No projects with recent activity.")
        return 0, 0

    print(f"Generating state summaries for {len(projects)} project(s).")

    attempted = 0
    errored = 0

    for project in projects:
        print(f"  State for {project}...", end=" ", flush=True)

        rollups = store.get_weekly_rollups(project=project, limit=3)
        summaries = store.get_daily_summaries(project=project, limit=7)

        rollup_texts = [f"[Week of {r['week_start']}] {r['narrative']}" for r in rollups]
        decision_texts = []
        for s in summaries:
            kd = s.get("key_decisions", "[]")
            if isinstance(kd, str):
                try:
                    kd = json.loads(kd)
                except Exception:
                    kd = []
            for d in (kd or []):
                decision_texts.append(f"- {d}")

        user_msg = f"""Project: {project}

Recent weekly rollups:
{chr(10).join(rollup_texts) or '(none)'}

Recent key decisions:
{chr(10).join(decision_texts[:10]) or '(none)'}"""

        system = """You write concise project state summaries for a developer's dashboard.
Describe what this project IS, what's been happening recently, where it's headed, and its current momentum.
Be direct and specific — no filler. 2-4 sentences max."""

        attempted += 1
        try:
            result = call_claude(client, model=SONNET, system=system,
                                 user_msg=user_msg, tool=PROJECT_STATE_TOOL)
            parsed = result["parsed"]
            cost = estimate_cost_cents(result["model"], result["input_tokens"],
                                       result["output_tokens"])

            # Store in project_snapshots data blob
            existing = store.get_project_snapshot(project)
            snapshot_data = {}
            if existing and existing.get("data"):
                d = existing["data"]
                snapshot_data = d if isinstance(d, dict) else json.loads(d)

            snapshot_data["state_summary"] = parsed.get("state_summary", "")

            today = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
            store.save_project_snapshot(project=project, date=today, data=snapshot_data)

            store.log_synthesis(
                run_type="project_state", target_date=today, project=project,
                model=result["model"], input_tokens=result["input_tokens"],
                output_tokens=result["output_tokens"], cost_cents=cost,
                duration_ms=result["duration_ms"], status="success",
            )

            print(f"OK (${cost/100:.4f})")

        except Exception as e:
            errored += 1
            store.log_synthesis(
                run_type="project_state", target_date=None, project=project,
                model=SONNET, input_tokens=0, output_tokens=0,
                cost_cents=0, duration_ms=0, status="error",
                error_message=str(e),
            )
            print(f"ERROR: {e}")

    return attempted, errored


def generate_project_snapshots(store):
    """Generate project snapshots from current data. Pure SQL, no Claude call."""
    projects = store.get_projects_with_recent_summaries(n_days=7)
    if not projects:
        print("No projects with recent activity.")
        return

    # Naive datetime.now(ZoneInfo("America/Los_Angeles")) is the LAB DAY here, deliberately (#48): this runs
    # on the mini under launchd, the mini is Pacific, and `date` on the row
    # it writes is a calendar day a human reads. Do not "fix" this to UTC —
    # that is the direction the bug came from.
    today = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    print(f"Generating snapshots for {len(projects)} project(s).")

    # Load project metadata (github_url, site_url) if available
    project_meta = {}
    try:
        for row in store._conn.execute(
            "SELECT name, github_url, site_url FROM projects"
        ).fetchall():
            project_meta[row["name"]] = {
                "github_url": row["github_url"],
                "site_url": row["site_url"],
            }
    except Exception:
        pass  # Turso or missing columns — skip gracefully

    for project in projects:
        summaries_7d = store.get_daily_summaries(project=project, limit=7)

        total_prompts = sum(s.get("prompt_count", 0) for s in summaries_7d)
        total_sessions = sum(s.get("session_count", 0) for s in summaries_7d)
        total_commits = sum(s.get("commit_count", 0) for s in summaries_7d)

        data = {
            "session_count_7d": total_sessions,
            "prompt_count_7d": total_prompts,
            "commit_count_7d": total_commits,
            "active_days_7d": len(summaries_7d),
        }

        # Include URLs from projects table if available
        meta = project_meta.get(project, {})
        if meta.get("github_url"):
            data["github_url"] = meta["github_url"]
        if meta.get("site_url"):
            data["site_url"] = meta["site_url"]

        store.save_project_snapshot(project=project, date=today, data=data)
        print(f"  {project}: {len(summaries_7d)} days")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Synthesize daily summaries, weekly rollups, and project snapshots.")
    parser.add_argument("--daily", action="store_true", help="Generate missing daily summaries")
    parser.add_argument("--weekly", action="store_true", help="Generate missing weekly rollups")
    parser.add_argument("--snapshots", action="store_true", help="Generate project snapshots")
    parser.add_argument("--states", action="store_true", help="Generate project state summaries (weekly)")
    parser.add_argument("--all", action="store_true", help="Run all synthesis steps")
    parser.add_argument("--date", type=str, help="Target date (YYYY-MM-DD) for --daily")
    args = parser.parse_args()

    if not any([args.daily, args.weekly, args.snapshots, args.states, args.all]):
        parser.print_help()
        sys.exit(1)

    # Load environment
    needs_api = args.all or args.daily or args.weekly or args.states
    load_env()
    if needs_api and not os.environ.get("ANTHROPIC_API_KEY"):
        print("Error: ANTHROPIC_API_KEY not found. Set it in .env.local")
        sys.exit(1)

    client = get_client() if needs_api else None
    store = get_store()
    store.migrate()

    total_attempted = 0
    total_errored = 0

    if args.all or args.daily:
        print("\n=== Daily Summaries ===")
        attempted, errored = synthesize_daily_summaries(store, client, args.date)
        total_attempted += attempted
        total_errored += errored

    if args.all or args.weekly:
        print("\n=== Weekly Rollups ===")
        attempted, errored = synthesize_weekly_rollups(store, client)
        total_attempted += attempted
        total_errored += errored

    if args.all or args.states:
        # Only run states on Sundays (or when explicitly requested)
        is_sunday = datetime.now(ZoneInfo("America/Los_Angeles")).weekday() == 6
        if args.states or is_sunday:
            print("\n=== Project State Summaries ===")
            attempted, errored = synthesize_project_states(store, client)
            total_attempted += attempted
            total_errored += errored
        elif args.all:
            print("\n=== Project State Summaries ===")
            print("Skipped (runs on Sundays only; use --states to force)")

    if args.all or args.snapshots:
        print("\n=== Project Snapshots ===")
        generate_project_snapshots(store)

    # Print totals from this run
    recent_logs = store.get_recent_synthesis_logs()

    # A night with zero successful calls must not read as a quiet night: say
    # so once, right before the Run Summary, whether or not any calls
    # succeeded partially.
    if total_errored > 0:
        print(f"WARNING: {total_errored}/{total_attempted} synthesis calls failed")

    if recent_logs:
        print("\n=== Run Summary ===")
        total_cost = 0
        for log in recent_logs:
            print(f"  {log['run_type']}: {log['calls']} call(s), "
                  f"{log['total_in']}+{log['total_out']} tokens, ${log['total_cost']/100:.4f}")
            total_cost += log["total_cost"]
        print(f"  Total cost: ${total_cost/100:.4f}")

    store.close()

    # A total wipeout (every attempted call failed) is exactly the case the
    # heartbeat exists to catch: a night where DNS or the network died must
    # not report success by pinging. A quiet night (nothing attempted) and a
    # partial failure (some projects legitimately fail) are not this.
    if total_attempted > 0 and total_errored == total_attempted:
        print("FAILED: every synthesis call failed; not pinging the heartbeat")
        return 1

    # Only --all, which is what the LaunchAgent runs. A manual --daily writes
    # real rows but is not the nightly, and must not mask its absence.
    if args.all:
        heartbeat.ping("synthesizer")

    return 0


if __name__ == "__main__":
    sys.exit(main())
