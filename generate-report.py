#!/usr/bin/env python3
"""Generate a verbose narrative work review and save it to reports/."""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

import heartbeat
from claude_api import (SONNET, call_claude, describe_elapsed,
                        get_client, load_env)
from store import get_store

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "web"))
from day_helper import lab_days_ago  # noqa: E402

# Outside the checkout: reports are private prose, and a deploy from the repo
# root once served reports/ publicly (2026-10-29).
REPORTS_DIR = Path.home() / ".claude" / "state" / "prompt-lab" / "reports"


REPORT_TOOL = {
    "name": "generate_report",
    "strict": True,
    "description": "Generate the Markdown work review report.",
    "input_schema": {
        "type": "object",
        "properties": {
            "markdown": {"type": "string", "description": "Full Markdown report content"},
        },
        "required": ["markdown"],
        "additionalProperties": False,
    },
}


def derive_stats(daily_summaries):
    """Period stats from daily summaries — the processed-tier equivalent of
    the old raw-tier period-stats reader, which counted machine-local raw
    prompts and therefore saw only one machine's work."""
    per_project: dict[str, dict] = {}
    for ds in daily_summaries:
        p = per_project.setdefault(ds["project"], {"prompts": 0, "days": set()})
        p["prompts"] += int(ds.get("prompt_count") or 0)
        p["days"].add(ds["date"])
    projects = sorted(
        ({"name": name, "prompts": v["prompts"], "active_days": len(v["days"])}
         for name, v in per_project.items()),
        key=lambda p: p["prompts"], reverse=True)
    return {
        "total_prompts": sum(p["prompts"] for p in projects),
        "total_sessions": sum(int(ds.get("session_count") or 0) for ds in daily_summaries),
        "total_projects": len(projects),
        "projects": projects,
    }


def build_prompt(daily_summaries, weekly_rollups, stats, days):
    def format_summaries(rows):
        return chr(10).join(f"[{ds['date']}] {ds['project']}: {ds['summary']}" for ds in rows) or "(none)"

    def format_rollups(rollups):
        if not rollups:
            return "(none)"
        lines = []
        for r in rollups:
            highlights = json.loads(r["highlights"]) if isinstance(r["highlights"], str) else (r.get("highlights") or [])
            hl_text = "; ".join(highlights) if highlights else ""
            lines.append(f"[{r['project']} / week of {r['week_start']}] {r['narrative']}"
                        + (f" Highlights: {hl_text}" if hl_text else ""))
        return chr(10).join(lines)

    def format_stats(st):
        lines = [f"Total: {st['total_prompts']} prompts, {st['total_sessions']} sessions, {st['total_projects']} projects"]
        lines.append("")
        lines.append("By project:")
        for p in st["projects"]:
            lines.append(f"  {p['name']}: {p['prompts']} prompts, {p['active_days']} active days")
        return chr(10).join(lines)

    today = datetime.now().strftime("%A, %B %-d, %Y")

    rollup_section = ""
    if weekly_rollups:
        rollup_section = f"""

== Weekly rollups ({len(weekly_rollups)}) ==

{format_rollups(weekly_rollups)}
"""

    user_msg = f"""Date: {today}
Review period: last {days} days

== Activity stats ==

{format_stats(stats)}

== Daily summaries ({len(daily_summaries)}) ==

{format_summaries(daily_summaries)}{rollup_section}"""

    system = f"""You write narrative work reviews summarizing a developer's recent sessions across all projects.

Write a comprehensive review in Markdown format. Structure:

1. **Header**: `# Work Review — Last {days} days` with today's date in italics

2. **Per-project sections** (H2 headings, ordered by significance):
   - Bold project name as heading
   - 2-3 paragraph narrative explaining what was worked on, why, and what was accomplished
   - Explain technical concepts briefly — spell out acronyms, say what tools do
   - Include context: what problem was being solved, what approach was taken, what the outcome was
   - Mention blockers hit and how they were resolved
   - If multiple days exist for a project, walk through them chronologically
   - Include commit counts and activity days from the stats when relevant

3. **Other Projects** section for projects with only 1-2 sessions — bullet points with one-line summaries

4. **Summary** section: 2-3 sentences on overall themes and patterns across all projects

Tone: matter-of-fact and informative. The reader is smart but not an engineer. This is a factual record of what happened — not a performance review. Do not praise, compliment, or editorialize about productivity. Do not declare anything "complete" or "done" — work is always ongoing, just at different stages. Describe where things stand, not that they're finished. Just describe the work clearly.

Use horizontal rules (---) between major project sections for readability."""

    return system, user_msg


def main():
    dry_run = "--dry-run" in sys.argv

    # Parse days argument (default 30)
    days = 30
    for arg in sys.argv[1:]:
        if arg.isdigit():
            days = int(arg)

    # Load environment
    load_env()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("Error: ANTHROPIC_API_KEY not found. Set it in .env.local", file=sys.stderr)
        sys.exit(1)

    # Merged store: processed tables in Turso carry every machine's
    # summaries. The raw tier is machine-local and must never be read here —
    # a report composed from it silently omits every other machine's work
    # while looking authoritative. Turso unreachable raises and kills the
    # run; the #45 heartbeat catches the stale artifact.
    store = get_store("turso")
    since_date = lab_days_ago(days)
    daily_summaries = store.get_daily_summaries(since=since_date)
    weekly_rollups = store.get_weekly_rollups(since=since_date)
    store.close()

    if not daily_summaries and not weekly_rollups:
        print("No summaries or rollups found for the period.")
        return

    stats = derive_stats(daily_summaries)

    system, user_msg = build_prompt(daily_summaries, weekly_rollups, stats, days)

    if dry_run:
        print(f"Would generate {days}-day report")
        print(f"  Daily summaries: {len(daily_summaries)}")
        print(f"  Weekly rollups: {len(weekly_rollups)}")
        print(f"  Stats: {stats['total_prompts']} prompts, {stats['total_sessions']} sessions")
        print(f"\nPrompt length: {len(user_msg)} chars")
        return

    client = get_client()
    result = call_claude(client, model=SONNET, system=system, user_msg=user_msg,
                         tool=REPORT_TOOL, max_tokens=32768)

    markdown = result["parsed"].get("markdown", "")

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    filename = f"{today}-review-{days}d.md"
    filepath = REPORTS_DIR / filename

    filepath.write_text(markdown + "\n")

    print(f"Generated {days}-day report in "
          f"{describe_elapsed(result['duration_ms']/1000, result['awake_ms']/1000)} "
          f"({result['input_tokens']}+{result['output_tokens']} tokens)")
    print(f"Model: {SONNET}")
    print(f"Saved: {filepath}")

    # Persist the review
    store = get_store()
    store.migrate()
    store.save_review_snapshot(
        review_type="monthly_report", date=today, subject=f"{days}-day review",
        content_markdown=markdown, model=SONNET,
        input_tokens=result["input_tokens"],
        output_tokens=result["output_tokens"],
    )
    store.close()

    heartbeat.ping("report")


if __name__ == "__main__":
    main()
