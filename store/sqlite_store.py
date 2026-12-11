"""SQLite backend for Prompt-Labs knowledge store.

Clocks (#48) — UTC at rest, Pacific on display:

`prompts.timestamp`, `sessions.started_at` and `commits.timestamp` are written
by SQLite's `datetime('now')`, which is **UTC**. `daily_summaries.date` and
`weekly_rollups.week_start` are already calendar *day* strings on the lab's
clock. The two look identical — both `YYYY-MM-DD`-ish — and conflating them is
the whole of #48: a prompt typed at 5:30pm Pacific on Aug 2 has a UTC timestamp
of Aug 3, so a bare `date(...)` over it filed a day's work under tomorrow and the
today-counts read zero every evening.

So: bucketing a *timestamp* into a day either passes `'localtime'` or goes
through the `lab_day` SQLite function below, and a column that is already a
day never does either. The `datetime('now', '-N days')` comparisons are
deliberately left in UTC — those are rolling windows of instants, not
calendar days, and UTC-vs-UTC is correct there.

Two conventions for bucketing a timestamp, both Pacific: `'localtime'`
resolves through the OS's zone, which is fine as long as every host running
the query is Pacific. `lab_day` pins America/Los_Angeles in Python instead,
for anything that must agree across hosts regardless of the OS zone — CI, and
the #56 guard in send-review.py. `get_unsummarized_days` and
`count_prompts_on` both use `lab_day`.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

from .base import (
    KnowledgeStore,
    fold_by_canonical,
    keep_latest_session,
    merge_session_data,
)

DEFAULT_DB_PATH = Path.home() / ".claude" / "prompt-history.db"


def _lab_day(stamp, zone=ZoneInfo("America/Los_Angeles")):
    """Convert a UTC-ish timestamp string to its Pacific calendar day.

    Registered as the SQLite scalar function `lab_day` so every query that
    needs to bucket a timestamp column by calendar day uses this one
    pinned-zone implementation, not `'localtime'` (which resolves through
    the OS's zone and makes results depend on the host running the query —
    the bug a Linux CI runner or a UTC host would hit).
    """
    if not stamp:
        return None
    value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(zone).date().isoformat()


def _decode_run(row: dict) -> dict:
    """JSON-decode a nightly_runs row's blob columns in place.

    Shared shape with the Turso store: both return `stages` as a list and
    `claims` as a dict, so no reader needs to know which backend it holds.
    """
    for col in ("stages", "claims"):
        raw = row.get(col)
        row[col] = json.loads(raw) if raw else None
    return row


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _decode_price_check(row: dict) -> dict:
    """JSON-decode a price_checks row's list columns in place.

    Shared shape with the Turso store: `changes` and `unpriced` are lists.
    """
    for col in ("changes", "unpriced"):
        row[col] = json.loads(row[col]) if row.get(col) else []
    return row


class SqliteKnowledgeStore(KnowledgeStore):

    def __init__(self, db_path: Path | str | None = None):
        self._db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self._conn = sqlite3.connect(self._db_path)
        self._conn.row_factory = sqlite3.Row

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        self._conn.close()

    def migrate(self) -> None:
        # One-time schema migration: api_costs got finer grain on 2026-05-19
        # (added description, model, cost_type, etc. + UNIQUE includes
        # description). The old table has no real data — drop it so the
        # IF NOT EXISTS below picks up the new shape.
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(api_costs)")}
        if cols and "description" not in cols:
            self._conn.execute("DROP TABLE api_costs")
            self._conn.commit()

        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS daily_summaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                date TEXT NOT NULL,
                summary TEXT NOT NULL,
                key_decisions TEXT,
                prompt_count INTEGER DEFAULT 0,
                session_count INTEGER DEFAULT 0,
                commit_count INTEGER DEFAULT 0,
                model TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                UNIQUE(project, date)
            );

            -- Append-only history of paid prose that an upsert replaced.
            -- LOCAL ONLY: never synced, no reader needs it, and it must not
            -- grow a sync leg. These rows cost real API calls; an upsert
            -- that overwrote them in place is how a re-run silently
            -- destroyed a night's work (nightly-pipeline-plan step 5).
            CREATE TABLE IF NOT EXISTS daily_summaries_superseded (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                date TEXT NOT NULL,
                summary TEXT NOT NULL,
                key_decisions TEXT,
                model TEXT,
                prompt_version TEXT,
                original_created_at TEXT,
                superseded_at TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS weekly_rollups_superseded (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                week_start TEXT NOT NULL,
                narrative TEXT NOT NULL,
                highlights TEXT,
                model TEXT,
                prompt_version TEXT,
                original_created_at TEXT,
                superseded_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS themes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                theme TEXT NOT NULL,
                projects TEXT,
                status TEXT DEFAULT 'active'
                    CHECK(status IN ('active','completed','stalled','abandoned')),
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                model TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS synthesis_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_type TEXT NOT NULL,
                target_date TEXT,
                project TEXT,
                model TEXT,
                input_tokens INTEGER,
                output_tokens INTEGER,
                cost_cents REAL,
                duration_ms INTEGER,
                status TEXT NOT NULL,
                error_message TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS weekly_rollups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                week_start TEXT NOT NULL,
                narrative TEXT NOT NULL,
                highlights TEXT,
                daily_summary_ids TEXT,
                prompt_count INTEGER DEFAULT 0,
                session_count INTEGER DEFAULT 0,
                commit_count INTEGER DEFAULT 0,
                model TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                UNIQUE(project, week_start)
            );

            CREATE TABLE IF NOT EXISTS review_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                review_type TEXT NOT NULL,
                date TEXT NOT NULL,
                subject TEXT,
                content_html TEXT,
                content_text TEXT,
                content_markdown TEXT,
                model TEXT,
                input_tokens INTEGER,
                output_tokens INTEGER,
                created_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS nightly_runs (
                run_id TEXT PRIMARY KEY,
                host TEXT NOT NULL,
                started_at TEXT NOT NULL,
                lab_date TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                stages TEXT,
                claims TEXT,
                exit_code INTEGER,
                created_at TEXT DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_nightly_runs_started
                ON nightly_runs(started_at);

            CREATE TABLE IF NOT EXISTS model_prices (
                model TEXT NOT NULL,
                effective_date TEXT NOT NULL,
                input_cents REAL NOT NULL,
                output_cents REAL NOT NULL,
                cache_write_5m_cents REAL,
                cache_write_1h_cents REAL,
                cache_read_cents REAL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (model, effective_date)
            );

            CREATE TABLE IF NOT EXISTS price_checks (
                date TEXT PRIMARY KEY,
                checked_at TEXT NOT NULL,
                outcome TEXT NOT NULL,
                models_seen INTEGER NOT NULL DEFAULT 0,
                changes TEXT NOT NULL DEFAULT '[]',
                unpriced TEXT NOT NULL DEFAULT '[]',
                note TEXT
            );

            CREATE TABLE IF NOT EXISTS project_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                snapshot_date TEXT NOT NULL,
                data TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now')),
                UNIQUE(project, snapshot_date)
            );

            CREATE INDEX IF NOT EXISTS idx_daily_summaries_project_date
                ON daily_summaries(project, date);
            CREATE INDEX IF NOT EXISTS idx_themes_status
                ON themes(status);
            CREATE INDEX IF NOT EXISTS idx_weekly_rollups_project_week
                ON weekly_rollups(project, week_start);
            CREATE INDEX IF NOT EXISTS idx_review_snapshots_type_date
                ON review_snapshots(review_type, date);

            CREATE TABLE IF NOT EXISTS project_aliases (
                alias     TEXT PRIMARY KEY,
                canonical TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS public_session_summaries (
                project        TEXT NOT NULL,
                session_id     INTEGER NOT NULL,
                started_at     TEXT NOT NULL,
                public_summary TEXT,
                PRIMARY KEY (project, session_id)
            );
            CREATE INDEX IF NOT EXISTS idx_pss_project_started
                ON public_session_summaries(project, started_at DESC);

            CREATE TABLE IF NOT EXISTS public_weekly_rollups (
                project        TEXT NOT NULL,
                week_of        TEXT NOT NULL,
                public_summary TEXT,
                session_count  INTEGER NOT NULL DEFAULT 0,
                commit_count   INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (project, week_of)
            );
            CREATE INDEX IF NOT EXISTS idx_pwr_project_week
                ON public_weekly_rollups(project, week_of DESC);

            CREATE TABLE IF NOT EXISTS projects (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT UNIQUE NOT NULL,
                status      TEXT NOT NULL DEFAULT 'active',
                category    TEXT,
                path        TEXT,
                notes       TEXT,
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS project_workspaces (
                workspace_id   TEXT PRIMARY KEY,
                workspace_name TEXT NOT NULL,
                project        TEXT NOT NULL,
                created_at     TEXT DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_project_workspaces_project
                ON project_workspaces(project);

            CREATE TABLE IF NOT EXISTS api_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                project TEXT NOT NULL,
                model TEXT NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                cached_input_tokens INTEGER NOT NULL DEFAULT 0,
                cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cost_computed_usd REAL NOT NULL DEFAULT 0,
                pulled_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(date, workspace_id, model)
            );
            CREATE INDEX IF NOT EXISTS idx_api_usage_project_date
                ON api_usage(project, date);

            CREATE TABLE IF NOT EXISTS api_costs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                project TEXT NOT NULL,
                description TEXT NOT NULL,
                model TEXT,
                cost_type TEXT,
                token_type TEXT,
                service_tier TEXT,
                context_window TEXT,
                inference_geo TEXT,
                cost_reported_usd REAL NOT NULL DEFAULT 0,
                pulled_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(date, workspace_id, description)
            );
            CREATE INDEX IF NOT EXISTS idx_api_costs_project_date
                ON api_costs(project, date);

            CREATE TABLE IF NOT EXISTS claude_code_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                actor_kind TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                customer_type TEXT,
                terminal_type TEXT,
                organization_id TEXT,
                sessions INTEGER NOT NULL DEFAULT 0,
                lines_added INTEGER NOT NULL DEFAULT 0,
                lines_removed INTEGER NOT NULL DEFAULT 0,
                commits INTEGER NOT NULL DEFAULT 0,
                prs INTEGER NOT NULL DEFAULT 0,
                edit_accepted INTEGER NOT NULL DEFAULT 0,
                edit_rejected INTEGER NOT NULL DEFAULT 0,
                multi_edit_accepted INTEGER NOT NULL DEFAULT 0,
                multi_edit_rejected INTEGER NOT NULL DEFAULT 0,
                write_accepted INTEGER NOT NULL DEFAULT 0,
                write_rejected INTEGER NOT NULL DEFAULT 0,
                notebook_edit_accepted INTEGER NOT NULL DEFAULT 0,
                notebook_edit_rejected INTEGER NOT NULL DEFAULT 0,
                model TEXT NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cache_read_tokens INTEGER NOT NULL DEFAULT 0,
                cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
                estimated_cost_cents REAL NOT NULL DEFAULT 0,
                pulled_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(date, actor_kind, actor_id, model)
            );
            CREATE INDEX IF NOT EXISTS idx_claude_code_usage_date
                ON claude_code_usage(date);
            CREATE INDEX IF NOT EXISTS idx_claude_code_usage_customer_type
                ON claude_code_usage(customer_type, date);
        """)

        # Backfill columns added by dashboard migrations 004-006 so store-only
        # consumers (synthesizer, sync_to_turso, slash commands) don't blow up
        # on installs where dashboard/server.py hasn't run.
        self._add_column_if_missing("sessions", "token_count", "INTEGER")
        # Resend's message id; NULL when the send failed (see turso_store).
        self._add_column_if_missing("review_snapshots", "sent_id", "TEXT")
        self._add_column_if_missing("sessions", "hostname", "TEXT")
        # Binds a row to the real Claude Code conversation. Without it, "the
        # current session" was resolved positionally (newest open row for the
        # project), so a mid-session /handoff closing the row silently re-filed
        # every later prompt onto an unrelated stale session.
        self._add_column_if_missing("sessions", "claude_session_id", "TEXT")
        if self._has_column("sessions", "claude_session_id"):
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sessions_claude_session_id "
                "ON sessions(claude_session_id)"
            )
        self._add_column_if_missing("prompts", "hostname", "TEXT")
        # Coarse label written by log-prompt.sh (approval/correction/question/
        # spec) so selection happens at read time. It replaced a write-time
        # `length < 20` filter that silently discarded every short prompt and
        # made steering-heavy days look idle. See scripts/prompt_kind.py.
        # The hook is bash and never calls migrate(), so it ALTERs defensively
        # too — this line is for store-only consumers.
        self._add_column_if_missing("prompts", "kind", "TEXT")
        self._add_column_if_missing("projects", "github_url", "TEXT")
        self._add_column_if_missing("projects", "site_url", "TEXT")
        # Both tables already exist on real machines, so CREATE TABLE IF NOT
        # EXISTS above never adds this column there — the digest that
        # identifies which vintage of the synthesizer's prompt produced a
        # row (see synthesizer.prompt_version).
        self._add_column_if_missing("daily_summaries", "prompt_version", "TEXT")
        self._add_column_if_missing("weekly_rollups", "prompt_version", "TEXT")

        # `commits` is legacy too (issue #57): it predates this store, no
        # CREATE TABLE for it exists anywhere in this repo, and migrate() must
        # not add one — scripts/test_workflow_roundtrip.py calls migrate()
        # BEFORE building its own sessions/prompts/commits tables, relying on
        # migrate() leaving them alone. So this only ever adds the index
        # scripts/dedup_commits.py creates, and only once the table already
        # exists. On a DB that still has duplicate hashes the CREATE UNIQUE
        # INDEX raises — that must not break migrate() for every other
        # caller (synthesizer, sync_to_turso, slash commands), but silently
        # swallowing it would hide that #57 isn't fixed there yet and that
        # INSERT OR IGNORE is still inserting duplicates. So: don't raise,
        # but say so on stderr every time, until dedup_commits.py --apply
        # clears the duplicates and this stops firing for good.
        if self._has_table("commits"):
            try:
                self._conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS commits_hash ON commits(hash)"
                )
            except sqlite3.IntegrityError:
                print(
                    "commits: duplicate hashes present, unique index not "
                    "created — run scripts/dedup_commits.py --apply",
                    file=sys.stderr,
                )

        self._seed_model_prices()
        self._conn.commit()

    def _seed_model_prices(self) -> None:
        """Fill an empty model_prices with the seed, dated to price all history.

        Only an empty table: once the page check has written rows, the seed
        must never overwrite or re-add them. Turso is not seeded; it gets
        these rows through the sync leg.
        """
        if self._conn.execute("SELECT 1 FROM model_prices LIMIT 1").fetchone():
            return
        # Imported here so the store package does not depend on the repo-root
        # module at import time.
        from pricing import SEED_EFFECTIVE_DATE, SEED_PRICES
        now = _utc_now_iso()
        self._conn.executemany("""
            INSERT INTO model_prices
                (model, effective_date, input_cents, output_cents, source,
                 created_at)
            VALUES (?, ?, ?, ?, 'seed', ?)
        """, [(slug, SEED_EFFECTIVE_DATE, p["input_cents"], p["output_cents"], now)
              for slug, p in SEED_PRICES.items()])

    # Columns copied to the archive, per live table. The archive keeps the
    # prose, what produced it, and when — not the counts, which are cheap to
    # recompute and are not what the API call was spent on.
    _ARCHIVE_SPEC = {
        "daily_summaries": ("daily_summaries_superseded",
                            ("project", "date"), "summary",
                            ("project", "date", "summary", "key_decisions",
                             "model", "prompt_version")),
        "weekly_rollups": ("weekly_rollups_superseded",
                           ("project", "week_start"), "narrative",
                           ("project", "week_start", "narrative", "highlights",
                            "model", "prompt_version")),
    }

    def _archive_row(self, table, existing, new_content):
        """Copy `existing` into <table>_superseded when the incoming write
        carries DIFFERENT content.

        Identical content archives nothing — the nightly pipeline re-runs days
        routinely, and a re-run that changed nothing should not churn history.
        Called inside the caller's transaction, so the archive and the replace
        commit together or not at all.
        """
        archive, _key_cols, content_col, cols = self._ARCHIVE_SPEC[table]
        if existing is None or existing[content_col] == new_content:
            return
        placeholders = ", ".join("?" * (len(cols) + 1))
        self._conn.execute(
            f"INSERT INTO {archive} ({', '.join(cols)}, original_created_at) "
            f"VALUES ({placeholders})",
            tuple(existing[c] for c in cols) + (existing["created_at"],))

    def _add_column_if_missing(self, table: str, column: str, decl: str) -> None:
        """Idempotent ADD COLUMN — SQLite has no IF NOT EXISTS for columns.
        No-op if the table itself doesn't exist (sessions/prompts are created
        by the prompt-log hook on first write, not by migrate)."""
        cols = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
        if not cols or column in cols:
            return
        self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def _has_table(self, table: str) -> bool:
        return bool(self._conn.execute(f"PRAGMA table_info({table})").fetchall())

    def _has_column(self, table: str, column: str) -> bool:
        cols = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
        return column in cols

    # ---- Daily summaries ----

    def get_daily_summaries(self, *, project=None, since=None, until=None,
                            limit=None):
        clauses, params = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        if since:
            clauses.append("date >= ?")
            params.append(since)
        if until:
            clauses.append("date <= ?")
            params.append(until)
        sql = f"SELECT * FROM daily_summaries WHERE {' AND '.join(clauses)} ORDER BY date DESC"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def upsert_daily_summary(self, *, project, date, summary, key_decisions,
                             prompt_count, session_count, commit_count, model,
                             prompt_version=None):
        # Archive first, in the same transaction: this prose cost an API call,
        # and INSERT OR REPLACE would drop it on the floor (step 5).
        existing = self._conn.execute(
            "SELECT * FROM daily_summaries WHERE project = ? AND date = ?",
            (project, date)).fetchone()
        self._archive_row("daily_summaries", existing, summary)
        self._conn.execute("""
            INSERT OR REPLACE INTO daily_summaries
                (project, date, summary, key_decisions, prompt_count,
                 session_count, commit_count, model, prompt_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (project, date, summary, json.dumps(key_decisions),
              prompt_count, session_count, commit_count, model,
              prompt_version))
        self._conn.commit()

    # ---- Weekly rollups ----

    def get_weekly_rollups(self, *, project=None, since=None, limit=None):
        clauses, params = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        if since:
            clauses.append("week_start >= ?")
            params.append(since)
        sql = f"SELECT * FROM weekly_rollups WHERE {' AND '.join(clauses)} ORDER BY week_start DESC"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def upsert_weekly_rollup(self, *, project, week_start, narrative,
                              highlights, daily_summary_ids,
                              prompt_count, session_count, commit_count, model,
                              prompt_version=None):
        # Archive first, in the same transaction — same reasoning as
        # upsert_daily_summary: this narrative cost an API call.
        existing = self._conn.execute(
            "SELECT * FROM weekly_rollups WHERE project = ? AND week_start = ?",
            (project, week_start)).fetchone()
        self._archive_row("weekly_rollups", existing, narrative)
        self._conn.execute("""
            INSERT OR REPLACE INTO weekly_rollups
                (project, week_start, narrative, highlights, daily_summary_ids,
                 prompt_count, session_count, commit_count, model,
                 prompt_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (project, week_start, narrative, json.dumps(highlights),
              json.dumps(daily_summary_ids), prompt_count, session_count,
              commit_count, model, prompt_version))
        self._conn.commit()

    # ---- Public summaries ----

    def upsert_public_session_summary(self, *, project, session_id, started_at,
                                        public_summary):
        self._conn.execute("""
            INSERT OR REPLACE INTO public_session_summaries
                (project, session_id, started_at, public_summary)
            VALUES (?, ?, ?, ?)
        """, (project, session_id, started_at, public_summary))
        self._conn.commit()

    def get_public_session_summaries(self, *, project=None, since=None,
                                       limit=None):
        clauses, params = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        if since:
            clauses.append("started_at >= ?")
            params.append(since)
        sql = (f"SELECT * FROM public_session_summaries "
               f"WHERE {' AND '.join(clauses)} ORDER BY started_at DESC")
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def upsert_public_weekly_rollup(self, *, project, week_of, public_summary,
                                      session_count, commit_count):
        self._conn.execute("""
            INSERT OR REPLACE INTO public_weekly_rollups
                (project, week_of, public_summary, session_count, commit_count)
            VALUES (?, ?, ?, ?, ?)
        """, (project, week_of, public_summary, session_count, commit_count))
        self._conn.commit()

    def get_public_weekly_rollups(self, *, project=None, since=None, limit=None):
        clauses, params = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        if since:
            clauses.append("week_of >= ?")
            params.append(since)
        sql = (f"SELECT * FROM public_weekly_rollups "
               f"WHERE {' AND '.join(clauses)} ORDER BY week_of DESC")
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def get_projects_with_recent_summaries(self, n_days=14):
        cutoff = (datetime.now() - timedelta(days=n_days)).strftime("%Y-%m-%d")
        rows = self._conn.execute(
            "SELECT DISTINCT project FROM daily_summaries WHERE date >= ?",
            (cutoff,)
        ).fetchall()
        return [r["project"] for r in rows]

    def get_project_aliases(self):
        cached = getattr(self, "_alias_cache", None)
        if cached is not None:
            return cached
        rows = self._conn.execute(
            "SELECT alias, canonical FROM project_aliases"
        ).fetchall()
        self._alias_cache = {r["alias"]: r["canonical"] for r in rows}
        return self._alias_cache

    def invalidate_alias_cache(self) -> None:
        self._alias_cache = None

    def _project_clause(self, project: str | None) -> tuple[str, list]:
        """Return (sql_clause, params) for filtering by project, alias-expanded.

        Returns ("", []) when project is falsy.
        """
        if not project:
            return "", []
        names = self.expand_project(project)
        return f"project IN ({','.join('?' * len(names))})", names

    def get_weeks_without_rollups(self):
        """Find (project, week_start) pairs with daily summaries for a
        completed week (Mon-Sun, all 7 days past) with a missing or stale rollup.

        Canonicalizes project on both sides so aliased rows don't generate
        duplicate weekly rollups that already exist under the canonical name.
        """
        # Only roll up completed Pacific weeks; refresh them when daily prose
        # changes after the previous rollup.
        now = datetime.now(ZoneInfo("America/Los_Angeles"))
        monday = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
        rows = self._conn.execute("""
            WITH days AS (
                SELECT COALESCE(pa.canonical, ds.project) AS project,
                       date(ds.date, 'weekday 0', '-6 days') AS week_start,
                       MAX(datetime(ds.created_at)) AS changed
                FROM daily_summaries ds
                LEFT JOIN project_aliases pa ON pa.alias=ds.project
                WHERE ds.date < ? GROUP BY 1, 2
            ), weeks AS (
                SELECT COALESCE(pa.canonical, wr.project) AS project, wr.week_start,
                       MAX(datetime(wr.created_at)) AS created_at
                FROM weekly_rollups wr
                LEFT JOIN project_aliases pa ON pa.alias=wr.project
                GROUP BY 1, 2
            )
            SELECT d.project, d.week_start FROM days d
            LEFT JOIN weeks w ON w.project=d.project AND w.week_start=d.week_start
            WHERE w.created_at IS NULL OR d.changed > w.created_at
            ORDER BY d.week_start, d.project
        """, (monday,)).fetchall()
        return [(r["project"], r["week_start"]) for r in rows]

    def get_daily_summaries_for_week(self, project, week_start):
        """Get daily summaries for a specific project-week (7-day window from week_start)."""
        week_end = (datetime.strptime(week_start, "%Y-%m-%d") + timedelta(days=6)).strftime("%Y-%m-%d")
        return self.get_daily_summaries(project=project, since=week_start, until=week_end)

    # ---- Review snapshots ----

    def get_review_snapshots(self, *, review_type=None, limit=10):
        clauses, params = ["1=1"], []
        if review_type:
            clauses.append("review_type = ?")
            params.append(review_type)
        sql = f"SELECT * FROM review_snapshots WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def save_review_snapshot(self, *, review_type, date, subject,
                              content_html=None, content_text=None,
                              content_markdown=None, model,
                              input_tokens, output_tokens, sent_id=None):
        self._conn.execute("""
            INSERT INTO review_snapshots
                (review_type, date, subject, content_html, content_text,
                 content_markdown, model, input_tokens, output_tokens, sent_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (review_type, date, subject, content_html, content_text,
              content_markdown, model, input_tokens, output_tokens, sent_id))
        self._conn.commit()

    # ---- Nightly run record ----

    def upsert_nightly_run(self, *, run_id, host, started_at, lab_date, status,
                           finished_at=None, stages=None, claims=None,
                           exit_code=None):
        self._conn.execute("""
            INSERT INTO nightly_runs
                (run_id, host, started_at, lab_date, finished_at, status,
                 stages, claims, exit_code)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                host = excluded.host,
                started_at = excluded.started_at,
                lab_date = excluded.lab_date,
                finished_at = excluded.finished_at,
                status = excluded.status,
                stages = excluded.stages,
                claims = excluded.claims,
                exit_code = excluded.exit_code
        """, (run_id, host, started_at, lab_date, finished_at, status,
              json.dumps(stages) if stages is not None else None,
              json.dumps(claims) if claims is not None else None,
              exit_code))
        self._conn.commit()

    def get_nightly_runs(self, *, limit=10, started_after=None):
        clauses, params = ["1=1"], []
        if started_after:
            clauses.append("started_at > ?")
            params.append(started_after)
        sql = (f"SELECT * FROM nightly_runs WHERE {' AND '.join(clauses)} "
               "ORDER BY started_at DESC LIMIT ?")
        params.append(limit)
        return [_decode_run(dict(r))
                for r in self._conn.execute(sql, params).fetchall()]

    # ---- Model prices ----

    def upsert_model_price(self, *, model, effective_date, input_cents,
                           output_cents, cache_write_5m_cents=None,
                           cache_write_1h_cents=None, cache_read_cents=None,
                           source):
        self._conn.execute("""
            INSERT OR REPLACE INTO model_prices
                (model, effective_date, input_cents, output_cents,
                 cache_write_5m_cents, cache_write_1h_cents, cache_read_cents,
                 source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (model, effective_date, input_cents, output_cents,
              cache_write_5m_cents, cache_write_1h_cents, cache_read_cents,
              source, _utc_now_iso()))
        self._conn.commit()

    def get_model_prices(self):
        rows = self._conn.execute(
            "SELECT * FROM model_prices ORDER BY model, effective_date"
        ).fetchall()
        return [dict(r) for r in rows]

    def upsert_price_check(self, *, date, checked_at, outcome, models_seen=0,
                           changes=None, unpriced=None, note=None):
        # The WHERE on the conflict branch is the rule: a later refused or
        # failed run must not erase the day's good check.
        self._conn.execute("""
            INSERT INTO price_checks
                (date, checked_at, outcome, models_seen, changes, unpriced, note)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                checked_at = excluded.checked_at,
                outcome = excluded.outcome,
                models_seen = excluded.models_seen,
                changes = excluded.changes,
                unpriced = excluded.unpriced,
                note = excluded.note
            WHERE NOT (price_checks.outcome = 'ok'
                       AND excluded.outcome IN ('refused', 'failed'))
        """, (date, checked_at, outcome, models_seen,
              json.dumps(changes or []), json.dumps(unpriced or []), note))
        self._conn.commit()

    def get_price_checks(self, *, since=None, limit=30):
        clauses, params = ["1=1"], []
        if since:
            clauses.append("date >= ?")
            params.append(since)
        sql = (f"SELECT * FROM price_checks WHERE {' AND '.join(clauses)} "
               "ORDER BY date DESC LIMIT ?")
        params.append(limit)
        return [_decode_price_check(dict(r))
                for r in self._conn.execute(sql, params).fetchall()]

    # ---- Project snapshots ----

    def get_project_snapshot(self, project, *, date=None):
        names = self.expand_project(project)
        ph = ",".join("?" * len(names))
        if date:
            row = self._conn.execute(
                f"SELECT * FROM project_snapshots WHERE project IN ({ph}) AND snapshot_date = ?",
                (*names, date)
            ).fetchone()
        else:
            row = self._conn.execute(
                f"SELECT * FROM project_snapshots WHERE project IN ({ph}) ORDER BY snapshot_date DESC LIMIT 1",
                names
            ).fetchone()
        if row:
            result = dict(row)
            result["data"] = json.loads(result["data"])
            return result
        return None

    def save_project_snapshot(self, *, project, date, data):
        self._conn.execute("""
            INSERT OR REPLACE INTO project_snapshots (project, snapshot_date, data)
            VALUES (?, ?, ?)
        """, (project, date, json.dumps(data)))
        self._conn.commit()

    # ---- Synthesis log ----

    def log_synthesis(self, *, run_type, target_date=None, project=None,
                      model, input_tokens, output_tokens, cost_cents,
                      duration_ms, status, error_message=None):
        self._conn.execute("""
            INSERT INTO synthesis_log
                (run_type, target_date, project, model, input_tokens,
                 output_tokens, cost_cents, duration_ms, status, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (run_type, target_date, project, model, input_tokens,
              output_tokens, cost_cents, duration_ms, status, error_message))
        self._conn.commit()

    def get_synthesis_status(self):
        row = self._conn.execute("""
            SELECT created_at, status, error_message
            FROM synthesis_log ORDER BY created_at DESC LIMIT 1
        """).fetchone()
        if row:
            return {
                "last_run": row["created_at"],
                "status": row["status"],
                "error_message": row["error_message"],
            }
        return None

    def get_recent_synthesis_logs(self):
        """Logs from the last 5 minutes (for run summary display)."""
        return [dict(r) for r in self._conn.execute("""
            SELECT run_type, SUM(cost_cents) as total_cost, COUNT(*) as calls,
                   SUM(input_tokens) as total_in, SUM(output_tokens) as total_out
            FROM synthesis_log
            WHERE created_at > datetime('now', '-5 minutes')
            GROUP BY run_type
        """).fetchall()]

    # ---- Pipeline input (raw data) ----

    def get_unsummarized_days(self, target_date=None):
        """Missing or stale completed Pacific days, including prompt-free sessions."""
        zone = ZoneInfo("America/Los_Angeles")
        self._conn.create_function("lab_day", 1, _lab_day, deterministic=True)
        # A session that closes after midnight changes both its start day's
        # account and its closing day's account. Never require a prompt hook.
        sources = [
            "SELECT project, timestamp AS stamp, timestamp AS changed FROM prompts",
            """SELECT project, started_at, COALESCE(ended_at, started_at)
               FROM sessions WHERE summary IS NOT NULL""",
            """SELECT project, ended_at, ended_at FROM sessions
               WHERE summary IS NOT NULL AND ended_at IS NOT NULL""",
        ]
        tables = {r[0] for r in self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "commits" in tables:
            sources += [
                """SELECT s.project, c.timestamp, c.timestamp FROM commits c
                   JOIN sessions s ON s.id=c.session_id""",
                """SELECT p.project, c.timestamp, c.timestamp FROM commits c
                   JOIN prompts p ON p.id=c.prompt_id""",
            ]
        day_filter = "a.day = ?" if target_date else "a.day < ?"
        date_arg = target_date or datetime.now(zone).date().isoformat()
        rows = self._conn.execute(f"""
            WITH activity AS ({' UNION ALL '.join(sources)}),
            days AS (
                SELECT COALESCE(pa.canonical, a.project) AS project,
                       lab_day(a.stamp) AS day, MAX(datetime(a.changed)) AS changed
                FROM activity a LEFT JOIN project_aliases pa ON pa.alias=a.project
                WHERE a.project IS NOT NULL AND a.stamp IS NOT NULL
                GROUP BY 1, 2
            ), saved AS (
                SELECT COALESCE(pa.canonical, ds.project) AS project, ds.date,
                       MAX(datetime(ds.created_at)) AS created_at
                FROM daily_summaries ds
                LEFT JOIN project_aliases pa ON pa.alias=ds.project
                GROUP BY 1, 2
            )
            SELECT a.project, a.day FROM days a
            LEFT JOIN saved d ON d.project=a.project AND d.date=a.day
            WHERE {day_filter} AND (d.created_at IS NULL OR a.changed > d.created_at)
            ORDER BY a.day, a.project
        """, (date_arg,)).fetchall()
        return [(r["project"], r["day"]) for r in rows]

    def get_day_data(self, project, date):
        names = self.expand_project(project)
        ph = ",".join("?" * len(names))
        prompts = [dict(r) for r in self._conn.execute(f"""
            SELECT id, prompt, outcome, utility, tags, context, hostname
            FROM prompts WHERE project IN ({ph}) AND date(timestamp, 'localtime') = ?
            ORDER BY timestamp
        """, (*names, date)).fetchall()]

        sessions = [dict(r) for r in self._conn.execute(f"""
            SELECT id, started_at, ended_at, summary, utility, hostname
            FROM sessions WHERE project IN ({ph}) AND date(started_at, 'localtime') = ?
            ORDER BY started_at
        """, (*names, date)).fetchall()]

        commits_from_prompts = self._conn.execute(f"""
            SELECT c.hash, c.message, c.timestamp
            FROM commits c JOIN prompts p ON c.prompt_id = p.id
            WHERE p.project IN ({ph}) AND date(c.timestamp, 'localtime') = ?
            ORDER BY c.timestamp
        """, (*names, date)).fetchall()

        commits_from_sessions = self._conn.execute(f"""
            SELECT c.hash, c.message, c.timestamp
            FROM commits c JOIN sessions s ON c.session_id = s.id
            WHERE s.project IN ({ph}) AND date(c.timestamp, 'localtime') = ?
            ORDER BY c.timestamp
        """, (*names, date)).fetchall()

        seen_hashes = set()
        all_commits = []
        for c in list(commits_from_prompts) + list(commits_from_sessions):
            if c["hash"] not in seen_hashes:
                seen_hashes.add(c["hash"])
                all_commits.append(dict(c))

        return {"prompts": prompts, "sessions": sessions, "commits": all_commits}

    def count_prompts_on(self, date: str) -> int:
        """Count this machine's local prompts on a Pacific calendar day.

        Narrow guard for send-review.py (#56): before trusting an empty
        Turso `daily_summaries` read as "no activity", check whether the
        raw tier — which is machine-local and always current — disagrees.
        Buckets with the same pinned-zone `lab_day` SQLite function
        `get_unsummarized_days` registers (not `'localtime'`, which resolves
        through the OS and would make this disagree with the host it runs
        on), and filters `project IS NOT NULL` to match the rows
        `get_unsummarized_days` counts as activity when producing the
        daily_summaries this guard is checking against.
        """
        self._conn.create_function("lab_day", 1, _lab_day, deterministic=True)
        row = self._conn.execute("""
            SELECT COUNT(*) as n FROM prompts
            WHERE project IS NOT NULL AND lab_day(timestamp) = ?
        """, (date,)).fetchone()
        return row["n"]

    def get_raw_sessions(self, *, project=None, since_days=None, overlap_utc=None):
        clauses = ["summary IS NOT NULL"]
        params = []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        if since_days is not None:
            clauses.append("started_at >= datetime('now', printf('-%d days', ?))")
            params.append(since_days)
        if overlap_utc is not None:
            # Interval overlap with [start, end), not started_at-in-window: a
            # session that started before the day but ran into it still worked
            # that day, and an unfinished one (ended_at NULL) is treated as
            # running now.
            start_utc, end_utc = overlap_utc
            clauses.append("started_at < ? AND COALESCE(ended_at, datetime('now')) >= ?")
            params.extend([end_utc, start_utc])
        sql = f"""
            SELECT project, date(started_at, 'localtime') as date, summary, started_at, hostname
            FROM sessions WHERE {' AND '.join(clauses)}
            ORDER BY started_at DESC
        """
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def get_period_stats(self, days):
        row = self._conn.execute("""
            SELECT COUNT(*) as prompts, COUNT(DISTINCT project) as projects
            FROM prompts
            WHERE timestamp >= datetime('now', printf('-%d days', ?))
        """, (days,)).fetchone()

        sessions_row = self._conn.execute("""
            SELECT COUNT(*) as sessions FROM sessions
            WHERE started_at >= datetime('now', printf('-%d days', ?))
        """, (days,)).fetchone()

        project_rows = self._conn.execute("""
            SELECT project, COUNT(*) as prompts,
                   COUNT(DISTINCT date(timestamp, 'localtime')) as active_days
            FROM prompts
            WHERE timestamp >= datetime('now', printf('-%d days', ?))
            GROUP BY project ORDER BY prompts DESC
        """, (days,)).fetchall()

        return {
            "total_prompts": row["prompts"],
            "total_projects": row["projects"],
            "total_sessions": sessions_row["sessions"],
            "projects": [
                {"name": r["project"], "prompts": r["prompts"],
                 "active_days": r["active_days"]}
                for r in project_rows
            ],
        }

    # ---- Dashboard reads ----

    def get_sessions_with_commits(self, *, project=None):
        clauses = ["ended_at IS NOT NULL", "summary IS NOT NULL", "summary != ''"]
        params = []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        sql = f"SELECT * FROM sessions WHERE {' AND '.join(clauses)} ORDER BY started_at DESC"
        rows = self._conn.execute(sql, params).fetchall()
        sessions = [dict(r) for r in rows]

        if sessions:
            session_ids = [s["id"] for s in sessions]
            placeholders = ",".join("?" * len(session_ids))
            commits = self._conn.execute(
                f"SELECT session_id, hash, message FROM commits "
                f"WHERE session_id IN ({placeholders}) ORDER BY timestamp",
                session_ids
            ).fetchall()
            commits_by_session = {}
            for c in commits:
                commits_by_session.setdefault(c["session_id"], []).append(
                    {"hash": c["hash"], "message": c["message"]}
                )
            for s in sessions:
                s["commits"] = commits_by_session.get(s["id"], [])

        return sessions

    def get_all_project_names(self):
        rows = self._conn.execute("""
            SELECT DISTINCT project FROM (
                SELECT DISTINCT project FROM prompts
                UNION SELECT DISTINCT project FROM sessions WHERE project IS NOT NULL
            ) ORDER BY project
        """).fetchall()
        return set(self.canonical_projects([r["project"] for r in rows]))

    def get_non_active_projects(self):
        rows = self._conn.execute(
            "SELECT name FROM projects WHERE status != 'active'"
        ).fetchall()
        return {r["name"] for r in rows}

    def get_project_detail(self, name):
        self.ensure_project(name)

        project_row = self._conn.execute(
            "SELECT * FROM projects WHERE name = ?", (name,)
        ).fetchone()

        names = self.expand_project(name)
        ph = ",".join("?" * len(names))

        session_count = self._conn.execute(f"""
            SELECT COUNT(*) as n FROM sessions
            WHERE project IN ({ph}) AND ended_at IS NOT NULL
                  AND summary IS NOT NULL AND summary != ''
        """, names).fetchone()["n"]

        last_session_row = self._conn.execute(f"""
            SELECT id, summary, started_at FROM sessions
            WHERE project IN ({ph}) AND ended_at IS NOT NULL
                  AND summary IS NOT NULL AND summary != ''
            ORDER BY started_at DESC LIMIT 1
        """, names).fetchone()

        return {
            "name": name,
            "status": project_row["status"] if project_row else "active",
            "category": project_row["category"] if project_row else None,
            "notes": project_row["notes"] if project_row else None,
            "created_at": project_row["created_at"] if project_row else None,
            "session_count": session_count,
            "last_session": dict(last_session_row) if last_session_row else None,
        }

    def get_overview(self):
        week_prompts = self._conn.execute(
            "SELECT COUNT(*) as n FROM prompts WHERE timestamp >= datetime('now', '-7 days')"
        ).fetchone()["n"]
        week_sessions = self._conn.execute(
            "SELECT COUNT(*) as n FROM sessions WHERE started_at >= datetime('now', '-7 days') "
            "AND ended_at IS NOT NULL AND summary IS NOT NULL AND summary != ''"
        ).fetchone()["n"]
        week_commits = self._conn.execute(
            "SELECT COUNT(*) as n FROM commits WHERE timestamp >= datetime('now', '-7 days')"
        ).fetchone()["n"]

        session_data = {}
        for row in self._conn.execute("""
            SELECT project, COUNT(*) as session_count,
                   MAX(started_at) as last_started,
                   AVG(token_count) as avg_tokens,
                   MAX(token_count) as peak_tokens
            FROM sessions
            WHERE ended_at IS NOT NULL AND summary IS NOT NULL AND summary != ''
            GROUP BY project
        """).fetchall():
            session_data[row["project"]] = {
                "session_count": row["session_count"],
                "last_started": row["last_started"],
                "avg_tokens": row["avg_tokens"],
                "peak_tokens": row["peak_tokens"],
            }

        last_sessions = {}
        for row in self._conn.execute("""
            SELECT s.project, s.summary, s.started_at
            FROM sessions s
            INNER JOIN (
                SELECT project, MAX(started_at) as max_start FROM sessions
                WHERE ended_at IS NOT NULL AND summary IS NOT NULL AND summary != ''
                GROUP BY project
            ) latest ON s.project = latest.project AND s.started_at = latest.max_start
            WHERE s.ended_at IS NOT NULL AND s.summary IS NOT NULL AND s.summary != ''
        """).fetchall():
            last_sessions[row["project"]] = {
                "summary": row["summary"],
                "started_at": row["started_at"],
            }

        project_statuses = self._get_project_statuses_map()

        aliases = self.get_project_aliases()
        session_data = fold_by_canonical(session_data, aliases, merge_session_data)
        last_sessions = fold_by_canonical(last_sessions, aliases, keep_latest_session)

        return {
            "week": {"sessions": week_sessions, "prompts": week_prompts, "commits": week_commits},
            "session_data": session_data,
            "last_sessions": last_sessions,
            "project_statuses": project_statuses,
        }

    def get_prompts(self, *, project=None):
        clauses, params = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        sql = f"SELECT * FROM prompts WHERE {' AND '.join(clauses)} ORDER BY timestamp DESC"
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # ---- Dashboard mutations ----

    def ensure_project(self, name):
        self._conn.execute(
            "INSERT OR IGNORE INTO projects (name) VALUES (?)", (name,)
        )
        self._conn.commit()

    def update_project(self, name, **fields):
        allowed = {"status", "category", "notes", "github_url", "site_url"}
        updates, params = [], []
        for field in allowed:
            if field in fields:
                updates.append(f"{field} = ?")
                params.append(fields[field])
        if updates:
            self.ensure_project(name)
            params.append(name)
            self._conn.execute(
                f"UPDATE projects SET {', '.join(updates)} WHERE name = ?", params
            )
            self._conn.commit()

    def update_prompt(self, prompt_id, **fields):
        allowed = {"tags", "notes"}
        updates, params = [], []
        for field in allowed:
            if field in fields:
                updates.append(f"{field} = ?")
                params.append(fields[field] if fields[field] != "" else None)
        if updates:
            params.append(prompt_id)
            self._conn.execute(
                f"UPDATE prompts SET {', '.join(updates)} WHERE id = ?", params
            )
            self._conn.commit()

    def update_session(self, session_id, **fields):
        allowed = {"summary"}
        updates, params = [], []
        for field in allowed:
            if field in fields:
                updates.append(f"{field} = ?")
                params.append(fields[field] if fields[field] != "" else None)
        if updates:
            params.append(session_id)
            self._conn.execute(
                f"UPDATE sessions SET {', '.join(updates)} WHERE id = ?", params
            )
            self._conn.commit()

    # ---- Workspace mapping ----

    def upsert_project_workspace(self, *, workspace_id, workspace_name, project):
        self._conn.execute("""
            INSERT INTO project_workspaces (workspace_id, workspace_name, project)
            VALUES (?, ?, ?)
            ON CONFLICT(workspace_id) DO UPDATE SET
                workspace_name = excluded.workspace_name,
                project = excluded.project
        """, (workspace_id, workspace_name, project))
        self._conn.commit()

    def get_project_workspaces(self):
        return [dict(r) for r in self._conn.execute(
            "SELECT workspace_id, workspace_name, project FROM project_workspaces"
        ).fetchall()]

    # ---- API usage / costs ----

    def upsert_api_usage(self, *, date, workspace_id, project, model,
                         input_tokens, cached_input_tokens,
                         cache_creation_tokens, output_tokens,
                         cost_computed_usd):
        self._conn.execute("""
            INSERT OR REPLACE INTO api_usage
                (date, workspace_id, project, model, input_tokens,
                 cached_input_tokens, cache_creation_tokens, output_tokens,
                 cost_computed_usd)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (date, workspace_id, project, model, input_tokens,
              cached_input_tokens, cache_creation_tokens, output_tokens,
              cost_computed_usd))
        self._conn.commit()

    def get_api_usage(self, *, project=None, since=None, until=None):
        clauses, params = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        if since:
            clauses.append("date >= ?")
            params.append(since)
        if until:
            clauses.append("date <= ?")
            params.append(until)
        sql = (f"SELECT * FROM api_usage WHERE {' AND '.join(clauses)} "
               f"ORDER BY date DESC, workspace_id, model")
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def upsert_api_cost(self, *, date, workspace_id, project, description,
                        model, cost_type, token_type, service_tier,
                        context_window, inference_geo, cost_reported_usd):
        self._conn.execute("""
            INSERT OR REPLACE INTO api_costs
                (date, workspace_id, project, description, model, cost_type,
                 token_type, service_tier, context_window, inference_geo,
                 cost_reported_usd)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (date, workspace_id, project, description, model, cost_type,
              token_type, service_tier, context_window, inference_geo,
              cost_reported_usd))
        self._conn.commit()

    def get_api_costs(self, *, project=None, since=None, until=None):
        clauses, params = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            params.extend(pa)
        if since:
            clauses.append("date >= ?")
            params.append(since)
        if until:
            clauses.append("date <= ?")
            params.append(until)
        sql = (f"SELECT * FROM api_costs WHERE {' AND '.join(clauses)} "
               f"ORDER BY date DESC, workspace_id, description")
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # ---- Claude Code Analytics ----

    def upsert_claude_code_usage(self, *, date, actor_kind, actor_id,
                                  customer_type, terminal_type, organization_id,
                                  sessions, lines_added, lines_removed, commits, prs,
                                  edit_accepted, edit_rejected,
                                  multi_edit_accepted, multi_edit_rejected,
                                  write_accepted, write_rejected,
                                  notebook_edit_accepted, notebook_edit_rejected,
                                  model, input_tokens, output_tokens,
                                  cache_read_tokens, cache_creation_tokens,
                                  estimated_cost_cents):
        self._conn.execute("""
            INSERT OR REPLACE INTO claude_code_usage
                (date, actor_kind, actor_id, customer_type, terminal_type,
                 organization_id, sessions, lines_added, lines_removed,
                 commits, prs, edit_accepted, edit_rejected,
                 multi_edit_accepted, multi_edit_rejected,
                 write_accepted, write_rejected,
                 notebook_edit_accepted, notebook_edit_rejected,
                 model, input_tokens, output_tokens,
                 cache_read_tokens, cache_creation_tokens,
                 estimated_cost_cents)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?)
        """, (date, actor_kind, actor_id, customer_type, terminal_type,
              organization_id, sessions, lines_added, lines_removed,
              commits, prs, edit_accepted, edit_rejected,
              multi_edit_accepted, multi_edit_rejected,
              write_accepted, write_rejected,
              notebook_edit_accepted, notebook_edit_rejected,
              model, input_tokens, output_tokens,
              cache_read_tokens, cache_creation_tokens,
              estimated_cost_cents))
        self._conn.commit()

    def get_claude_code_usage(self, *, since=None, until=None, customer_type=None):
        clauses, params = ["1=1"], []
        if since:
            clauses.append("date >= ?")
            params.append(since)
        if until:
            clauses.append("date <= ?")
            params.append(until)
        if customer_type:
            clauses.append("customer_type = ?")
            params.append(customer_type)
        sql = (f"SELECT * FROM claude_code_usage WHERE {' AND '.join(clauses)} "
               f"ORDER BY date DESC, actor_id, model")
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def get_last_cost_pull(self):
        # MIN(MAX(pulled_at)) across the three cost tables. NULLs from empty
        # tables are skipped by MIN. claude_code_usage is often empty (org-
        # auth gate) so this almost always reduces to MIN(api_usage_max,
        # api_costs_max).
        row = self._conn.execute("""
            SELECT MIN(last) AS last FROM (
                SELECT MAX(pulled_at) AS last FROM api_usage
                UNION ALL
                SELECT MAX(pulled_at) AS last FROM api_costs
                UNION ALL
                SELECT MAX(pulled_at) AS last FROM claude_code_usage
            )
        """).fetchone()
        return row["last"] if row and row["last"] else None

    # ---- Internal helpers ----

    def _get_project_statuses_map(self):
        rows = self._conn.execute("SELECT name, status FROM projects").fetchall()
        return {r["name"]: r["status"] for r in rows}
