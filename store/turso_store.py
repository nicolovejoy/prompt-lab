"""Turso (libSQL over HTTP) backend for Prompt-Labs knowledge store.

Uses Turso's HTTP pipeline API — no extra Python dependencies needed.
Requires TURSO_DATABASE_URL and TURSO_AUTH_TOKEN environment variables.

Setup:
  1. Install Turso CLI: curl -sSfL https://get.tur.so/install.sh | bash
  2. turso auth login
  3. turso db create promptlab
  4. turso db show promptlab --url   → TURSO_DATABASE_URL
  5. turso db tokens create promptlab → TURSO_AUTH_TOKEN
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from .base import (
    KnowledgeStore,
)

# Per-request ceiling for the pipeline API. Without one, urlopen inherits the
# default socket timeout of *forever*: a full sync from the mini once sat
# 1.5 hours blocked on a single read of a connection Turso had silently
# abandoned (0.36s of CPU over 89 minutes — hung, not slow). A timeout turns
# that into a loud, retryable failure, which is the same trade the Anthropic
# client path already makes.
PIPELINE_TIMEOUT = 60


class TursoKnowledgeStore(KnowledgeStore):

    def __init__(self, url: str | None = None, token: str | None = None):
        self._url = url or os.environ["TURSO_DATABASE_URL"]
        self._token = token or os.environ["TURSO_AUTH_TOKEN"]
        # Convert libsql:// to https:// for HTTP API
        if self._url.startswith("libsql://"):
            self._url = "https://" + self._url[len("libsql://"):]
        if not self._url.endswith("/"):
            self._url += "/"

    def _pipeline(self, statements: list[dict]) -> list[dict]:
        """Execute statements via Turso's HTTP pipeline API."""
        requests = [{"type": "execute", "stmt": s} for s in statements]
        requests.append({"type": "close"})

        payload = json.dumps({"requests": requests}).encode()
        req = urllib.request.Request(
            self._url + "v3/pipeline",
            data=payload,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        # One retry, only on timeout/connection errors: every statement this
        # store sends is an idempotent upsert or a read, so a replay is safe,
        # and a single transient stall shouldn't kill a 6-table sync.
        for attempt in (1, 2):
            try:
                with urllib.request.urlopen(req, timeout=PIPELINE_TIMEOUT) as resp:
                    data = json.loads(resp.read())
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                # Include enough context to spot the failing statement
                first_stmt = (requests[0].get("stmt") or {}).get("sql", "")[:200]
                raise RuntimeError(
                    f"Turso HTTP {e.code}: {body}  (first stmt: {first_stmt!r}, "
                    f"total stmts: {len(requests)})") from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt == 2:
                    raise RuntimeError(
                        f"Turso pipeline unreachable after retry: {e} "
                        f"(total stmts: {len(requests)})") from e
                time.sleep(2)

        results = []
        for r in data.get("results", []):
            if r["type"] == "ok" and r["response"]["type"] == "execute":
                results.append(r["response"]["result"])
            elif r["type"] == "error":
                raise RuntimeError(f"Turso error: {r['error']}")
        return results

    def _execute(self, sql: str, args: list | None = None) -> dict:
        """Execute a single statement and return the result."""
        stmt = {"sql": sql}
        if args:
            stmt["args"] = [{"type": _turso_type(v), "value": _turso_value(v)} for v in args]
        results = self._pipeline([stmt])
        return results[0] if results else {"cols": [], "rows": []}

    def _execute_many(self, statements: list[tuple[str, list]]) -> list[dict]:
        """Execute multiple statements in a single pipeline."""
        stmts = []
        for sql, args in statements:
            stmt = {"sql": sql}
            if args:
                stmt["args"] = [{"type": _turso_type(v), "value": _turso_value(v)} for v in args]
            stmts.append(stmt)
        return self._pipeline(stmts)

    def _rows_to_dicts(self, result: dict) -> list[dict]:
        """Convert Turso result {cols, rows} to list of dicts."""
        cols = [c["name"] for c in result.get("cols", [])]
        return [
            {col: row[i].get("value") if isinstance(row[i], dict) else row[i]
             for i, col in enumerate(cols)}
            for row in result.get("rows", [])
        ]

    def _row_to_dict(self, result: dict) -> dict | None:
        rows = self._rows_to_dicts(result)
        return rows[0] if rows else None

    def close(self) -> None:
        pass  # HTTP — no persistent connection

    def migrate(self) -> None:
        # One-time schema migration: api_costs got finer grain on 2026-05-19.
        # No data to preserve — drop the old table if it lacks `description`.
        cols_result = self._execute("PRAGMA table_info(api_costs)")
        cols = {r.get("name") for r in self._rows_to_dicts(cols_result)}
        if cols and "description" not in cols:
            self._execute("DROP TABLE api_costs")

        self._pipeline([
            {"sql": """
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
                    prompt_version TEXT,
                    created_at TEXT DEFAULT (datetime('now')),
                    UNIQUE(project, date)
                )
            """},
            {"sql": """
                CREATE TABLE IF NOT EXISTS daily_summaries_machine (
                    project TEXT NOT NULL,
                    date TEXT NOT NULL,
                    machine TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    key_decisions TEXT,
                    prompt_count INTEGER DEFAULT 0,
                    session_count INTEGER DEFAULT 0,
                    commit_count INTEGER DEFAULT 0,
                    model TEXT,
                    synced_at TEXT DEFAULT (datetime('now')),
                    PRIMARY KEY (project, date, machine)
                )
            """},
            {"sql": """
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
                    prompt_version TEXT,
                    created_at TEXT DEFAULT (datetime('now')),
                    UNIQUE(project, week_start)
                )
            """},
            {"sql": """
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
                )
            """},
            # Dedupe before the unique index: save_review_snapshot was a plain
            # INSERT until 2026-08-29, so the nightly sync re-pushed the same
            # local rows every night (11,848 rows for 78 real (type, date)
            # pairs). Keep the newest copy of each pair; once the index exists
            # the DELETE matches nothing and both statements are no-ops.
            {"sql": """
                DELETE FROM review_snapshots WHERE id NOT IN (
                    SELECT MAX(id) FROM review_snapshots
                    GROUP BY review_type, date
                )
            """},
            {"sql": """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_review_snapshots_key
                    ON review_snapshots(review_type, date)
            """},
            {"sql": """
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
                )
            """},
            {"sql": """
                CREATE INDEX IF NOT EXISTS idx_nightly_runs_started
                    ON nightly_runs(started_at)
            """},
            {"sql": """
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
                )
            """},
            {"sql": """
                CREATE TABLE IF NOT EXISTS price_checks (
                    date TEXT PRIMARY KEY,
                    checked_at TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    models_seen INTEGER NOT NULL DEFAULT 0,
                    changes TEXT NOT NULL DEFAULT '[]',
                    unpriced TEXT NOT NULL DEFAULT '[]',
                    note TEXT
                )
            """},
            {"sql": """
                CREATE TABLE IF NOT EXISTS project_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project TEXT NOT NULL,
                    snapshot_date TEXT NOT NULL,
                    data TEXT NOT NULL,
                    created_at TEXT DEFAULT (datetime('now')),
                    UNIQUE(project, snapshot_date)
                )
            """},
            {"sql": """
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
                )
            """},
            {"sql": """
                CREATE TABLE IF NOT EXISTS project_aliases (
                    alias     TEXT PRIMARY KEY,
                    canonical TEXT NOT NULL
                )
            """},
            {"sql": """
                CREATE TABLE IF NOT EXISTS public_session_summaries (
                    project        TEXT NOT NULL,
                    session_id     INTEGER NOT NULL,
                    started_at     TEXT NOT NULL,
                    public_summary TEXT,
                    PRIMARY KEY (project, session_id)
                )
            """},
            {"sql": """
                CREATE INDEX IF NOT EXISTS idx_pss_project_started
                    ON public_session_summaries(project, started_at DESC)
            """},
            {"sql": """
                CREATE TABLE IF NOT EXISTS public_weekly_rollups (
                    project        TEXT NOT NULL,
                    week_of        TEXT NOT NULL,
                    public_summary TEXT,
                    session_count  INTEGER NOT NULL DEFAULT 0,
                    commit_count   INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (project, week_of)
                )
            """},
            {"sql": """
                CREATE INDEX IF NOT EXISTS idx_pwr_project_week
                    ON public_weekly_rollups(project, week_of DESC)
            """},
            {"sql": """
                CREATE TABLE IF NOT EXISTS project_workspaces (
                    workspace_id   TEXT PRIMARY KEY,
                    workspace_name TEXT NOT NULL,
                    project        TEXT NOT NULL,
                    created_at     TEXT DEFAULT (datetime('now'))
                )
            """},
            {"sql": """
                CREATE INDEX IF NOT EXISTS idx_project_workspaces_project
                    ON project_workspaces(project)
            """},
            {"sql": """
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
                )
            """},
            {"sql": """
                CREATE INDEX IF NOT EXISTS idx_api_usage_project_date
                    ON api_usage(project, date)
            """},
            {"sql": """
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
                )
            """},
            {"sql": """
                CREATE INDEX IF NOT EXISTS idx_api_costs_project_date
                    ON api_costs(project, date)
            """},
            {"sql": """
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
                )
            """},
            {"sql": """
                CREATE INDEX IF NOT EXISTS idx_claude_code_usage_date
                    ON claude_code_usage(date)
            """},
            {"sql": """
                CREATE INDEX IF NOT EXISTS idx_claude_code_usage_customer_type
                    ON claude_code_usage(customer_type, date)
            """},
        ])

        # Both tables already exist in production, so CREATE TABLE IF NOT
        # EXISTS above never adds this column there — same defensive pattern
        # as the sqlite store's _add_column_if_missing.
        self._add_column_if_missing("daily_summaries", "prompt_version", "TEXT")
        self._add_column_if_missing("weekly_rollups", "prompt_version", "TEXT")
        # Resend's message id, NULL when the send failed. The review-email
        # heartbeat reads it: a snapshot row alone records composition, and a
        # failed send writes one too.
        self._add_column_if_missing("review_snapshots", "sent_id", "TEXT")

    def _add_column_if_missing(self, table: str, column: str, decl: str) -> None:
        cols_result = self._execute(f"PRAGMA table_info({table})")
        cols = {r.get("name") for r in self._rows_to_dicts(cols_result)}
        if not cols or column in cols:
            return
        self._execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    # ---- Daily summaries ----

    def get_daily_summaries(self, *, project=None, since=None, until=None,
                            limit=None):
        clauses, args = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            args.extend(pa)
        if since:
            clauses.append("date >= ?")
            args.append(since)
        if until:
            clauses.append("date <= ?")
            args.append(until)
        sql = f"SELECT * FROM daily_summaries WHERE {' AND '.join(clauses)} ORDER BY date DESC"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return self._rows_to_dicts(self._execute(sql, args))

    def upsert_daily_summary(self, *, project, date, summary, key_decisions,
                             prompt_count, session_count, commit_count, model,
                             prompt_version=None):
        # No archive here: superseded prose is local history and must not
        # gain a sync leg (nightly-pipeline-plan step 5). The archive lives
        # only in the sqlite store.
        self._execute("""
            INSERT OR REPLACE INTO daily_summaries
                (project, date, summary, key_decisions, prompt_count,
                 session_count, commit_count, model, prompt_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [project, date, summary, json.dumps(key_decisions),
              prompt_count, session_count, commit_count, model,
              prompt_version])

    def upsert_daily_summary_part(self, *, project, date, machine, summary,
                                   key_decisions, prompt_count, session_count,
                                   commit_count, model):
        """One machine's contribution to a project-day. Pure idempotent
        upsert on (project, date, machine) — re-syncing is a no-op."""
        self._execute(
            "INSERT OR REPLACE INTO daily_summaries_machine "
            "(project, date, machine, summary, key_decisions, prompt_count, "
            " session_count, commit_count, model) VALUES (?,?,?,?,?,?,?,?,?)",
            [project, date, machine, summary,
             json.dumps(key_decisions or []), prompt_count, session_count,
             commit_count, model])

    def get_daily_summary_parts(self, *, since, until):
        result = self._execute(
            "SELECT project, date, machine, summary, key_decisions, "
            "prompt_count, session_count, commit_count, model "
            "FROM daily_summaries_machine WHERE date >= ? AND date <= ?",
            [since, until])
        return self._rows_to_dicts(result)

    # ---- Weekly rollups ----

    def get_weekly_rollups(self, *, project=None, since=None, limit=None):
        clauses, args = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            args.extend(pa)
        if since:
            clauses.append("week_start >= ?")
            args.append(since)
        sql = f"SELECT * FROM weekly_rollups WHERE {' AND '.join(clauses)} ORDER BY week_start DESC"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return self._rows_to_dicts(self._execute(sql, args))

    def upsert_weekly_rollup(self, *, project, week_start, narrative,
                              highlights, daily_summary_ids,
                              prompt_count, session_count, commit_count, model,
                              prompt_version=None):
        # No archive here — same reasoning as upsert_daily_summary.
        self._execute("""
            INSERT OR REPLACE INTO weekly_rollups
                (project, week_start, narrative, highlights, daily_summary_ids,
                 prompt_count, session_count, commit_count, model,
                 prompt_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [project, week_start, narrative, json.dumps(highlights),
              json.dumps(daily_summary_ids), prompt_count, session_count,
              commit_count, model, prompt_version])

    # ---- Public summaries ----

    def upsert_public_session_summary(self, *, project, session_id, started_at,
                                        public_summary):
        self._execute("""
            INSERT OR REPLACE INTO public_session_summaries
                (project, session_id, started_at, public_summary)
            VALUES (?, ?, ?, ?)
        """, [project, session_id, started_at, public_summary])

    def get_public_session_summaries(self, *, project=None, since=None,
                                       limit=None):
        clauses, args = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            args.extend(pa)
        if since:
            clauses.append("started_at >= ?")
            args.append(since)
        sql = (f"SELECT * FROM public_session_summaries "
               f"WHERE {' AND '.join(clauses)} ORDER BY started_at DESC")
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return self._rows_to_dicts(self._execute(sql, args))

    def upsert_public_weekly_rollup(self, *, project, week_of, public_summary,
                                      session_count, commit_count):
        self._execute("""
            INSERT OR REPLACE INTO public_weekly_rollups
                (project, week_of, public_summary, session_count, commit_count)
            VALUES (?, ?, ?, ?, ?)
        """, [project, week_of, public_summary, session_count, commit_count])

    def get_public_weekly_rollups(self, *, project=None, since=None, limit=None):
        clauses, args = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            args.extend(pa)
        if since:
            clauses.append("week_of >= ?")
            args.append(since)
        sql = (f"SELECT * FROM public_weekly_rollups "
               f"WHERE {' AND '.join(clauses)} ORDER BY week_of DESC")
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return self._rows_to_dicts(self._execute(sql, args))

    def get_projects_with_recent_summaries(self, n_days=14):
        cutoff = (datetime.now() - timedelta(days=n_days)).strftime("%Y-%m-%d")
        result = self._execute(
            "SELECT DISTINCT project FROM daily_summaries WHERE date >= ?",
            [cutoff]
        )
        return [r["project"] for r in self._rows_to_dicts(result)]

    def get_project_aliases(self):
        cached = getattr(self, "_alias_cache", None)
        if cached is not None:
            return cached
        result = self._execute("SELECT alias, canonical FROM project_aliases")
        self._alias_cache = {r["alias"]: r["canonical"] for r in self._rows_to_dicts(result)}
        return self._alias_cache

    def invalidate_alias_cache(self) -> None:
        self._alias_cache = None

    def _project_clause(self, project: str | None) -> tuple[str, list]:
        """Return (sql_clause, args) for filtering by project, alias-expanded.

        Returns ("", []) when project is falsy.
        """
        if not project:
            return "", []
        names = self.expand_project(project)
        return f"project IN ({','.join('?' * len(names))})", names

    def get_weeks_without_rollups(self):
        # Canonicalize project on both sides so aliased rows don't generate
        # duplicate rollups that already exist under the canonical name.
        # Cut at the current week's Monday, not today: a rollup written for
        # the in-progress week is never revisited, freezing a partial week.
        now = datetime.now()
        monday = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
        result = self._execute("""
            SELECT ds.project, ds.week_start FROM (
                SELECT COALESCE(cd.canonical, daily_summaries.project) AS project,
                       date(date, 'weekday 0', '-6 days') as week_start
                FROM daily_summaries
                LEFT JOIN project_aliases cd ON cd.alias = daily_summaries.project
                WHERE date < ?
                GROUP BY COALESCE(cd.canonical, daily_summaries.project), week_start
                HAVING COUNT(DISTINCT date) >= 1
            ) ds LEFT JOIN (
                SELECT COALESCE(cw.canonical, weekly_rollups.project) AS project,
                       week_start
                FROM weekly_rollups
                LEFT JOIN project_aliases cw ON cw.alias = weekly_rollups.project
            ) wr
                ON wr.project = ds.project AND wr.week_start = ds.week_start
            WHERE wr.project IS NULL
        """, [monday])
        return [(r["project"], r["week_start"]) for r in self._rows_to_dicts(result)]

    # ---- Review snapshots ----

    def get_review_snapshots(self, *, review_type=None, limit=10):
        clauses, args = ["1=1"], []
        if review_type:
            clauses.append("review_type = ?")
            args.append(review_type)
        sql = f"SELECT * FROM review_snapshots WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        return self._rows_to_dicts(self._execute(sql, args))

    def save_review_snapshot(self, *, review_type, date, subject,
                              content_html=None, content_text=None,
                              content_markdown=None, model,
                              input_tokens, output_tokens, sent_id=None):
        # Upsert, not INSERT: the nightly sync replays recent local rows, so
        # this must be idempotent (nightly-pipeline-plan step 1). created_at
        # is deliberately NOT updated on conflict — get_review_snapshots
        # orders by it, and letting a replay bump it would reorder history by
        # sync batch instead of first arrival.
        self._execute("""
            INSERT INTO review_snapshots
                (review_type, date, subject, content_html, content_text,
                 content_markdown, model, input_tokens, output_tokens, sent_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(review_type, date) DO UPDATE SET
                subject = excluded.subject,
                content_html = excluded.content_html,
                content_text = excluded.content_text,
                content_markdown = excluded.content_markdown,
                model = excluded.model,
                input_tokens = excluded.input_tokens,
                output_tokens = excluded.output_tokens,
                -- A delivered email stays delivered: a later failed re-run
                -- (or a replayed failed row) for the same day must not
                -- erase the earlier send.
                sent_id = COALESCE(excluded.sent_id, review_snapshots.sent_id)
        """, [review_type, date, subject, content_html, content_text,
              content_markdown, model, input_tokens, output_tokens, sent_id])

    # ---- Nightly run record ----

    def upsert_nightly_run(self, *, run_id, host, started_at, lab_date, status,
                           finished_at=None, stages=None, claims=None,
                           exit_code=None):
        # Upsert by run_id: the pipeline's catch-up push replays local rows
        # newer than the remote high-water mark, so re-pushing an already
        # pushed run must be a no-op rather than a duplicate. created_at is
        # deliberately not updated on conflict — it records first arrival.
        self._execute("""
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
        """, [run_id, host, started_at, lab_date, finished_at, status,
              json.dumps(stages) if stages is not None else None,
              json.dumps(claims) if claims is not None else None,
              exit_code])

    def get_nightly_runs(self, *, limit=10, started_after=None):
        clauses, args = ["1=1"], []
        if started_after:
            clauses.append("started_at > ?")
            args.append(started_after)
        sql = (f"SELECT * FROM nightly_runs WHERE {' AND '.join(clauses)} "
               "ORDER BY started_at DESC LIMIT ?")
        args.append(limit)
        rows = self._rows_to_dicts(self._execute(sql, args))
        for row in rows:
            for col in ("stages", "claims"):
                raw = row.get(col)
                row[col] = json.loads(raw) if raw else None
        return rows

    # ---- Model prices ----

    def upsert_model_price(self, *, model, effective_date, input_cents,
                           output_cents, cache_write_5m_cents=None,
                           cache_write_1h_cents=None, cache_read_cents=None,
                           source):
        # Prices go as floats so Turso stores REAL, never text.
        def _f(v):
            return None if v is None else float(v)

        self._execute("""
            INSERT OR REPLACE INTO model_prices
                (model, effective_date, input_cents, output_cents,
                 cache_write_5m_cents, cache_write_1h_cents, cache_read_cents,
                 source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [model, effective_date, _f(input_cents), _f(output_cents),
              _f(cache_write_5m_cents), _f(cache_write_1h_cents),
              _f(cache_read_cents), source,
              datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")])

    def get_model_prices(self):
        result = self._execute(
            "SELECT * FROM model_prices ORDER BY model, effective_date")
        return self._rows_to_dicts(result)

    def upsert_price_check(self, *, date, checked_at, outcome, models_seen=0,
                           changes=None, unpriced=None, note=None):
        # The WHERE on the conflict branch is the rule: a later refused or
        # failed run must not erase the day's good check.
        self._execute("""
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
        """, [date, checked_at, outcome, models_seen,
              json.dumps(changes or []), json.dumps(unpriced or []), note])

    def get_price_checks(self, *, since=None, limit=30):
        clauses, args = ["1=1"], []
        if since:
            clauses.append("date >= ?")
            args.append(since)
        sql = (f"SELECT * FROM price_checks WHERE {' AND '.join(clauses)} "
               "ORDER BY date DESC LIMIT ?")
        args.append(limit)
        rows = self._rows_to_dicts(self._execute(sql, args))
        for row in rows:
            for col in ("changes", "unpriced"):
                row[col] = json.loads(row[col]) if row.get(col) else []
            # Turso sends integers as strings.
            row["models_seen"] = int(row["models_seen"] or 0)
        return rows

    # ---- Project snapshots ----

    def get_project_snapshot(self, project, *, date=None):
        names = self.expand_project(project)
        ph = ",".join("?" * len(names))
        if date:
            result = self._execute(
                f"SELECT * FROM project_snapshots WHERE project IN ({ph}) AND snapshot_date = ?",
                [*names, date]
            )
        else:
            result = self._execute(
                f"SELECT * FROM project_snapshots WHERE project IN ({ph}) ORDER BY snapshot_date DESC LIMIT 1",
                names
            )
        row = self._row_to_dict(result)
        if row and row.get("data"):
            row["data"] = json.loads(row["data"])
        return row

    def save_project_snapshot(self, *, project, date, data):
        self._execute("""
            INSERT OR REPLACE INTO project_snapshots (project, snapshot_date, data)
            VALUES (?, ?, ?)
        """, [project, date, json.dumps(data)])

    # ---- Synthesis log ----

    def log_synthesis(self, *, run_type, target_date=None, project=None,
                      model, input_tokens, output_tokens, cost_cents,
                      duration_ms, status, error_message=None):
        self._execute("""
            INSERT INTO synthesis_log
                (run_type, target_date, project, model, input_tokens,
                 output_tokens, cost_cents, duration_ms, status, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [run_type, target_date, project, model, input_tokens,
              output_tokens, cost_cents, duration_ms, status, error_message])

    def get_synthesis_status(self):
        result = self._execute("""
            SELECT created_at, status, error_message
            FROM synthesis_log ORDER BY created_at DESC LIMIT 1
        """)
        return self._row_to_dict(result)

    # ---- Workspace mapping ----

    def upsert_project_workspace(self, *, workspace_id, workspace_name, project):
        self._execute("""
            INSERT INTO project_workspaces (workspace_id, workspace_name, project)
            VALUES (?, ?, ?)
            ON CONFLICT(workspace_id) DO UPDATE SET
                workspace_name = excluded.workspace_name,
                project = excluded.project
        """, [workspace_id, workspace_name, project])

    def get_project_workspaces(self):
        return self._rows_to_dicts(self._execute(
            "SELECT workspace_id, workspace_name, project FROM project_workspaces"
        ))

    # ---- API usage / costs ----

    def upsert_api_usage(self, *, date, workspace_id, project, model,
                         input_tokens, cached_input_tokens,
                         cache_creation_tokens, output_tokens,
                         cost_computed_usd):
        self._execute("""
            INSERT OR REPLACE INTO api_usage
                (date, workspace_id, project, model, input_tokens,
                 cached_input_tokens, cache_creation_tokens, output_tokens,
                 cost_computed_usd)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [date, workspace_id, project, model, input_tokens,
              cached_input_tokens, cache_creation_tokens, output_tokens,
              cost_computed_usd])

    def get_api_usage(self, *, project=None, since=None, until=None):
        clauses, args = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            args.extend(pa)
        if since:
            clauses.append("date >= ?")
            args.append(since)
        if until:
            clauses.append("date <= ?")
            args.append(until)
        sql = (f"SELECT * FROM api_usage WHERE {' AND '.join(clauses)} "
               f"ORDER BY date DESC, workspace_id, model")
        return self._rows_to_dicts(self._execute(sql, args))

    def upsert_api_cost(self, *, date, workspace_id, project, description,
                        model, cost_type, token_type, service_tier,
                        context_window, inference_geo, cost_reported_usd):
        self._execute("""
            INSERT OR REPLACE INTO api_costs
                (date, workspace_id, project, description, model, cost_type,
                 token_type, service_tier, context_window, inference_geo,
                 cost_reported_usd)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [date, workspace_id, project, description, model, cost_type,
              token_type, service_tier, context_window, inference_geo,
              cost_reported_usd])

    def get_api_costs(self, *, project=None, since=None, until=None):
        clauses, args = ["1=1"], []
        if project:
            pc, pa = self._project_clause(project)
            clauses.append(pc)
            args.extend(pa)
        if since:
            clauses.append("date >= ?")
            args.append(since)
        if until:
            clauses.append("date <= ?")
            args.append(until)
        sql = (f"SELECT * FROM api_costs WHERE {' AND '.join(clauses)} "
               f"ORDER BY date DESC, workspace_id, description")
        return self._rows_to_dicts(self._execute(sql, args))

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
        self._execute("""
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
        """, [date, actor_kind, actor_id, customer_type, terminal_type,
              organization_id, sessions, lines_added, lines_removed,
              commits, prs, edit_accepted, edit_rejected,
              multi_edit_accepted, multi_edit_rejected,
              write_accepted, write_rejected,
              notebook_edit_accepted, notebook_edit_rejected,
              model, input_tokens, output_tokens,
              cache_read_tokens, cache_creation_tokens,
              estimated_cost_cents])

    def get_claude_code_usage(self, *, since=None, until=None, customer_type=None):
        clauses, args = ["1=1"], []
        if since:
            clauses.append("date >= ?")
            args.append(since)
        if until:
            clauses.append("date <= ?")
            args.append(until)
        if customer_type:
            clauses.append("customer_type = ?")
            args.append(customer_type)
        sql = (f"SELECT * FROM claude_code_usage WHERE {' AND '.join(clauses)} "
               f"ORDER BY date DESC, actor_id, model")
        return self._rows_to_dicts(self._execute(sql, args))

    def get_last_cost_pull(self):
        sql = """
            SELECT MIN(last) AS last FROM (
                SELECT MAX(pulled_at) AS last FROM api_usage
                UNION ALL
                SELECT MAX(pulled_at) AS last FROM api_costs
                UNION ALL
                SELECT MAX(pulled_at) AS last FROM claude_code_usage
            )
        """
        rows = self._rows_to_dicts(self._execute(sql))
        return rows[0].get("last") if rows and rows[0].get("last") else None

    # ---- Pipeline input (raw data) — not available in Turso ----
    # These methods access raw prompts/sessions which are NOT synced to Turso.
    # They raise NotImplementedError since the pipeline always runs locally.

    def get_unsummarized_days(self, target_date=None):
        raise NotImplementedError("Raw data not available in Turso — run pipeline locally")

    def get_day_data(self, project, date):
        raise NotImplementedError("Raw data not available in Turso — run pipeline locally")

    def get_raw_sessions(self, *, project=None, since_days=None, overlap_utc=None):
        raise NotImplementedError("Raw data not available in Turso — run pipeline locally")

    def get_period_stats(self, days):
        raise NotImplementedError("Raw data not available in Turso — run pipeline locally")

    # ---- Dashboard reads ----

    def get_sessions_with_commits(self, *, project=None):
        raise NotImplementedError("Raw sessions not available in Turso")

    def get_all_project_names(self):
        result = self._execute("""
            SELECT DISTINCT project FROM (
                SELECT DISTINCT project FROM daily_summaries
                UNION SELECT DISTINCT project FROM weekly_rollups
            ) ORDER BY project
        """)
        return set(self.canonical_projects(
            [r["project"] for r in self._rows_to_dicts(result)]
        ))

    def get_non_active_projects(self):
        return set()  # No projects table in Turso

    def get_project_detail(self, name):
        summaries = self.get_daily_summaries(project=name, limit=7)
        snapshot = self.get_project_snapshot(name)

        return {
            "name": name,
            "status": "active",
            "category": None,
            "notes": None,
            "created_at": None,
            "session_count": snapshot["data"].get("session_count_7d", 0) if snapshot else 0,
            "last_session": None,
            "daily_summaries": summaries,
        }

    def get_overview(self):
        summaries_7d = self.get_daily_summaries(
            since=(datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        )
        aliases = self.get_project_aliases()

        # Aggregate from summaries, folding aliases into canonicals
        projects_data = {}
        for s in summaries_7d:
            p = aliases.get(s["project"], s["project"])
            if p not in projects_data:
                projects_data[p] = {"prompts": 0, "sessions": 0, "commits": 0, "days": 0}
            projects_data[p]["prompts"] += s.get("prompt_count", 0) or 0
            projects_data[p]["sessions"] += s.get("session_count", 0) or 0
            projects_data[p]["commits"] += s.get("commit_count", 0) or 0
            projects_data[p]["days"] += 1

        total_prompts = sum(d["prompts"] for d in projects_data.values())
        total_sessions = sum(d["sessions"] for d in projects_data.values())
        total_commits = sum(d["commits"] for d in projects_data.values())

        return {
            "week": {"sessions": total_sessions, "prompts": total_prompts, "commits": total_commits},
            "session_data": {p: {"session_count": d["sessions"], "last_started": None,
                                  "avg_tokens": None, "peak_tokens": None}
                             for p, d in projects_data.items()},
            "last_sessions": {},
            "project_statuses": {},
        }

    def get_prompts(self, *, project=None):
        raise NotImplementedError("Raw prompts not available in Turso")

    # ---- Dashboard mutations — not applicable for Turso (read-only) ----

    def ensure_project(self, name):
        pass

    def update_project(self, name, **fields):
        raise NotImplementedError("Turso store is read-only")

    def update_prompt(self, prompt_id, **fields):
        raise NotImplementedError("Turso store is read-only")

    def update_session(self, session_id, **fields):
        raise NotImplementedError("Turso store is read-only")


# ---- Helpers for Turso HTTP API type mapping ----

def _turso_type(value):
    if value is None:
        return "null"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "float"
    return "text"


def _turso_value(value):
    if value is None:
        return None
    # Turso's HTTP pipeline expects float values as raw JSON numbers (f64);
    # integers stay as strings (their docs do that to preserve 64-bit precision).
    if isinstance(value, float):
        return value
    return str(value)
