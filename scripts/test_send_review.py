"""Regression tests for the review email's "Today" window (the 2:30am bug).

Run: .venv/bin/python scripts/test_send_review.py

The nightly review fires at 2:30am and used to ask for *today's* data —
structurally empty, since a day's summaries are written at the end of that
day — and picked sessions by `started_at` in a rolling UTC day, so a long
session was invisible to the day it actually worked (raconte ran 31 hours
across Aug 10-11 and never appeared in an Aug 11 "today").

Pinned here:
- "Today" means yesterday's completed lab-day (Pacific), never the run date.
- Sessions are selected by *overlap* with that day's UTC bounds, not by
  started_at, and an unfinished session (ended_at NULL) still counts.
- The Pacific-day → UTC bounds conversion is DST-correct.

No pytest. Prints PASS/FAIL per test, exits 1 if any fail.
"""

from __future__ import annotations

import importlib.util
import io
import sys
import types
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "web"))

from day_helper import lab_today  # noqa: E402
from store.sqlite_store import SqliteKnowledgeStore  # noqa: E402

_results: list[tuple[str, bool, str]] = []


def test(name: str):
    def deco(fn):
        try:
            fn()
            _results.append((name, True, ""))
        except AssertionError as e:
            _results.append((name, False, str(e) or "assertion failed"))
        except Exception as e:  # noqa: BLE001
            _results.append((name, False, f"{type(e).__name__}: {e}"))
        return fn

    return deco


def _load_send_review():
    spec = importlib.util.spec_from_file_location("send_review", ROOT / "send-review.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mem_store_with_sessions(rows):
    """In-memory store with a hand-made sessions table (the hook owns its DDL)."""
    store = SqliteKnowledgeStore(":memory:")
    store.migrate()
    store._conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, project TEXT, started_at TEXT,
            ended_at TEXT, summary TEXT, utility INTEGER, hostname TEXT
        )
    """)
    store._conn.executemany(
        "INSERT INTO sessions (id, project, started_at, ended_at, summary, hostname)"
        " VALUES (?, ?, ?, ?, ?, 'testhost')", rows)
    store._conn.commit()
    return store


@test("clocks: lab_day_bounds_utc is DST-correct (PDT summer, PST winter)")
def _():
    from day_helper import lab_day_bounds_utc
    assert lab_day_bounds_utc("2026-08-11") == ("2026-08-11 07:00:00", "2026-08-12 07:00:00"), \
        f"summer bounds wrong: {lab_day_bounds_utc('2026-08-11')}"
    assert lab_day_bounds_utc("2026-01-15") == ("2026-01-15 08:00:00", "2026-01-16 08:00:00"), \
        f"winter bounds wrong: {lab_day_bounds_utc('2026-01-15')}"


@test("sessions are selected by overlap with the day, not by started_at")
def _():
    # Lab-day 2026-08-11 = UTC [2026-08-11 07:00, 2026-08-12 07:00)
    store = _mem_store_with_sessions([
        # the raconte case: 31h session spanning into the day — must count
        ("s1", "raconte", "2026-08-10 16:03:00", "2026-08-11 22:51:00", "long session"),
        # entirely before the day — must not count
        ("s2", "oldwork", "2026-08-09 12:00:00", "2026-08-09 13:00:00", "done earlier"),
        # started inside the day, still running (ended_at NULL) — must count
        ("s3", "ongoing", "2026-08-11 20:00:00", None, "in flight"),
        # started after the day ended — must not count
        ("s4", "tomorrow", "2026-08-12 08:00:00", "2026-08-12 09:00:00", "next day"),
        # overlaps but never summarized — excluded (nothing to narrate)
        ("s5", "silent", "2026-08-11 10:00:00", "2026-08-11 11:00:00", None),
    ])
    got = store.get_raw_sessions(
        overlap_utc=("2026-08-11 07:00:00", "2026-08-12 07:00:00"))
    projects = sorted(s["project"] for s in got)
    store.close()
    assert projects == ["ongoing", "raconte"], f"got {projects}"


@test("since_days selection still works unchanged")
def _():
    store = _mem_store_with_sessions([
        ("s1", "recent", "2099-01-01 00:00:00", "2099-01-01 01:00:00", "future = recent"),
        ("s2", "ancient", "2000-01-01 00:00:00", "2000-01-01 01:00:00", "old"),
    ])
    got = store.get_raw_sessions(since_days=1)
    store.close()
    assert [s["project"] for s in got] == ["recent"], f"got {got}"


@test("review window: 'today' is yesterday's completed lab-day, week reaches 7 back")
def _():
    mod = _load_send_review()
    w = mod.review_windows()
    yesterday = (lab_today() - timedelta(days=1)).isoformat()
    week_since = (lab_today() - timedelta(days=7)).isoformat()
    assert w["review_day"] == yesterday, f"review_day={w['review_day']}, want {yesterday}"
    assert w["week_since"] == week_since, f"week_since={w['week_since']}, want {week_since}"
    assert "day_start_utc" not in w, "UTC bounds should be gone with the raw-session read"


@test("send-review no longer queries daily summaries with the run date")
def _():
    src = (ROOT / "send-review.py").read_text()
    assert "get_daily_summaries(since=today_str)" not in src, \
        "the 2:30am bug is back: daily summaries fetched with the run date"
    assert "get_raw_sessions" not in src, \
        "send-review must not read the raw tier: it is machine-local, and " \
        "reading it is why the email said 'no new work' on busy days"
    assert 'get_store("turso")' in src, \
        "reads must go through the merged (Turso) store"
    assert 'until=w["review_day"]' in src, \
        "the Today window must be closed on both ends (until is inclusive)"


@test("build_prompt composes from summaries and rollups, with counts inline")
def _():
    mod = _load_send_review()
    daily = [{"date": "2026-08-12", "project": "raconte", "summary": "Shipped the exporter.",
              "prompt_count": 24, "session_count": 3}]
    weekly = daily + [{"date": "2026-08-10", "project": "musicforge",
                       "summary": "Fixed the mixer.", "prompt_count": 10, "session_count": 1}]
    rollups = [{"project": "raconte", "week_start": "2026-08-03", "narrative": "A big week."}]
    system, user_msg = mod.build_prompt(daily, weekly, rollups, is_weekly=False)
    assert "raconte" in user_msg and "musicforge" in user_msg
    assert "24 prompts" in user_msg, "per-day counts must reach the model"
    assert "A big week." in user_msg
    assert "Session summaries" not in user_msg, "raw-session sections must be gone"


@test("get_store honors an explicit backend argument over the env default")
def _():
    import os

    from store import get_store

    # turso: constructor only reads env, no connection made — safe to build
    had_url = os.environ.get("TURSO_DATABASE_URL")
    had_tok = os.environ.get("TURSO_AUTH_TOKEN")
    os.environ["TURSO_DATABASE_URL"] = "libsql://test.invalid"
    os.environ["TURSO_AUTH_TOKEN"] = "test-token"
    try:
        s = get_store("turso")
        assert type(s).__name__ == "TursoKnowledgeStore", type(s).__name__
    finally:
        if had_url is None:
            del os.environ["TURSO_DATABASE_URL"]
        else:
            os.environ["TURSO_DATABASE_URL"] = had_url
        if had_tok is None:
            del os.environ["TURSO_AUTH_TOKEN"]
        else:
            os.environ["TURSO_AUTH_TOKEN"] = had_tok

    # unknown backend still raises, same as the env path
    try:
        get_store("nope")
        raise AssertionError("unknown backend must raise ValueError")
    except ValueError:
        pass


@test("clocks: a normal call renders as one plain duration")
def test_elapsed_normal():
    from claude_api import describe_elapsed

    out = describe_elapsed(136.3, 136.1)
    assert out == "136.3s", out
    assert "SLEPT" not in out, out


@test("clocks: divergence just under the threshold stays quiet")
def test_elapsed_under_threshold():
    from claude_api import HOST_SLEEP_THRESHOLD_S, describe_elapsed

    out = describe_elapsed(100.0, 100.0 - (HOST_SLEEP_THRESHOLD_S - 1))
    assert "SLEPT" not in out, out


@test("clocks: a sleep-stretched call names the sleep, not API latency")
def test_elapsed_host_slept():
    # The real 2026-08-19->20 numbers: 3h19m wall, ~10min awake.
    from claude_api import describe_elapsed

    out = describe_elapsed(11942.4, 638.0)
    assert "HOST SLEPT" in out, out
    assert "11942.4s wall" in out, out
    assert "638.0s awake" in out, out
    # The whole point is that a reader cannot mistake the wall figure for
    # how long Anthropic took.
    assert "not API latency" in out, out


class _FakeStream:
    """Stands in for client.messages.stream(...): a context manager whose
    get_final_message() returns the assembled response."""

    def __init__(self, resp):
        self.resp = resp

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.resp


def _resp(tool_input, *, stop_reason="tool_use", name="t", thinking=True,
          input_tokens=1, output_tokens=2):
    """A reply shaped like Sonnet 5.6's: a thinking block, then the call."""
    import types
    blocks = [types.SimpleNamespace(type="thinking", thinking="")] if thinking else []
    if tool_input is None:
        blocks.append(types.SimpleNamespace(type="text", text="Here it is."))
    else:
        blocks.append(types.SimpleNamespace(type="tool_use", name=name,
                                            input=tool_input))
    return types.SimpleNamespace(
        content=blocks, stop_reason=stop_reason,
        usage=types.SimpleNamespace(input_tokens=input_tokens,
                                    output_tokens=output_tokens))


@test("call_claude returns awake_ms alongside duration_ms")
def test_call_claude_reports_awake():
    import types

    from claude_api import call_claude

    resp = _resp({"ok": True}, input_tokens=11, output_tokens=22)
    client = types.SimpleNamespace(
        messages=types.SimpleNamespace(stream=lambda **kw: _FakeStream(resp)))

    got = call_claude(client, model="m", system="s", user_msg="u",
                      tool={"name": "t"})
    assert got["parsed"] == {"ok": True}, got
    assert "awake_ms" in got, got
    # On a machine that never slept mid-call the two agree closely; the
    # detector is only meaningful because both are recorded.
    assert abs(got["duration_ms"] - got["awake_ms"]) < 1000, got


@test("call_claude streams: a client without a non-streaming create still works")
def test_call_claude_uses_streaming():
    # 2026-10-21..24: the review call (the one call that sits silent on the
    # wire for 60-100s while the server buffers a 16k-token tool output)
    # died with read timeouts on three post-wake mornings while every
    # sub-10s call in the same run succeeded. Streaming keeps bytes flowing
    # (the API pings every ~30s before the first delta), so the request has
    # no long silence for a flaky post-wake connection to kill. A stub that
    # exposes only stream() proves call_claude never falls back to create().
    import types

    from claude_api import call_claude

    seen = {}

    def stream(**kw):
        seen.update(kw)
        return _FakeStream(_resp({"streamed": True}))

    client = types.SimpleNamespace(messages=types.SimpleNamespace(stream=stream))
    got = call_claude(client, model="m", system="s", user_msg="u",
                      tool={"name": "t"}, max_tokens=16384)
    assert got["parsed"] == {"streamed": True}, got
    assert got["input_tokens"] == 1 and got["output_tokens"] == 2, got
    assert seen["max_tokens"] == 16384 and seen["model"] == "m", seen
    # Sonnet 5.6 answers a forced tool_choice with a 400, so the tool is asked
    # for in the message instead.
    assert seen["tool_choice"]["type"] == "auto", seen
    assert "calling the t tool" in seen["messages"][0]["content"], seen


class _DroppingStream(_FakeStream):
    """A stream whose connection dies mid-body, as on 2026-10-28: the SDK
    raises the raw httpx error from iteration, not an APIConnectionError."""

    def get_final_message(self):
        import httpx
        raise httpx.RemoteProtocolError(
            "peer closed connection without sending complete message body "
            "(incomplete chunked read)")


@test("call_claude retries a stream the server drops mid-reply")
def test_call_claude_retries_dropped_stream():
    # 2026-10-28: the review call's stream was cut ~60s in and the job died
    # on attempt 1/3. Once a streamed response has started, a dropped
    # connection surfaces as httpx.RemoteProtocolError, which the SDK does
    # not wrap, so the APIConnectionError retry never saw it.
    import types

    import claude_api

    streams = [_DroppingStream(None), _FakeStream(_resp({"ok": True}))]
    client = types.SimpleNamespace(
        messages=types.SimpleNamespace(stream=lambda **kw: streams.pop(0)))

    saved_sleep = claude_api.time.sleep
    claude_api.time.sleep = lambda s: None
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            got = claude_api.call_claude(client, model="m", system="s",
                                         user_msg="u", tool={"name": "t"})
    finally:
        claude_api.time.sleep = saved_sleep
    assert got["parsed"] == {"ok": True}, got
    assert "RemoteProtocolError" in out.getvalue(), out.getvalue()


@test("call_claude still raises when every attempt's stream drops")
def test_call_claude_dropped_stream_gives_up():
    import types

    import httpx

    import claude_api

    client = types.SimpleNamespace(
        messages=types.SimpleNamespace(stream=lambda **kw: _DroppingStream(None)))
    saved_sleep = claude_api.time.sleep
    claude_api.time.sleep = lambda s: None
    try:
        with redirect_stdout(io.StringIO()):
            claude_api.call_claude(client, model="m", system="s",
                                   user_msg="u", tool={"name": "t"})
        raise AssertionError("three dropped streams must raise, not return")
    except httpx.RemoteProtocolError:
        pass
    finally:
        claude_api.time.sleep = saved_sleep


def _call_with(responses):
    """call_claude against canned replies; returns (result or error, log)."""
    import types

    import claude_api

    queue = list(responses)
    client = types.SimpleNamespace(messages=types.SimpleNamespace(
        stream=lambda **kw: _FakeStream(queue.pop(0))))
    saved_sleep = claude_api.time.sleep
    claude_api.time.sleep = lambda s: None
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            got = claude_api.call_claude(client, model="m", system="s",
                                         user_msg="u", tool={"name": "t"})
    except claude_api.NoToolCallError as e:
        got = e
    finally:
        claude_api.time.sleep = saved_sleep
    return got, out.getvalue()


@test("call_claude retries a reply that never called the tool")
def test_call_claude_retries_missing_tool_call():
    got, log = _call_with([_resp(None, stop_reason="end_turn"),
                           _resp({"ok": True})])
    assert got["parsed"] == {"ok": True}, got
    assert "stop_reason=end_turn" in log, log


@test("call_claude never returns a call cut off before it finished")
def test_call_claude_refuses_unfinished_call():
    import claude_api

    for reason in ("max_tokens", "schema_enforcement_failed", "refusal"):
        got, log = _call_with([_resp({"half": 1}, stop_reason=reason)] * 3)
        assert isinstance(got, claude_api.NoToolCallError), (reason, got)
        assert f"stop_reason={reason}" in str(got), got
        assert "giving up" in log, log


@test("clocks: both nightly readers still surface the sleep diagnostic")
def test_readers_use_describe_elapsed():
    # A grep, not a behavioural assert, for the same reason the other clocks:
    # guards are greps — if a reader quietly goes back to printing bare
    # duration_ms, the next 3h19m night is undiagnosable again and no
    # functional test would notice.
    for name in ("send-review.py", "generate-report.py"):
        src = (ROOT / name).read_text()
        assert "describe_elapsed" in src, f"{name} no longer reports awake time"


# === #56 guard: local prompts must not go unreported as "no activity" ======
#
# send-review.py binds `get_store` at import time (`from store import
# get_store`), so a fake must sit in sys.modules *before* the module
# executes — the same technique test_nightly_pipeline.py uses for
# nightly_pipeline.py's lazy `import store`.


class _FakeTursoStore:
    """Answers get_daily_summaries/get_weekly_rollups exactly like main() calls them.

    main() calls get_daily_summaries twice: once with `until` set (the 1-day
    window) and once without (the 7-day window) — dispatch on that, not on
    call order.
    """

    def __init__(self, daily_1d=None, weekly=None, rollups=None):
        self.daily_1d = daily_1d or []
        self.weekly = weekly or []
        self.rollups = rollups or []
        self.closed = False

    def get_daily_summaries(self, *, since=None, until=None):
        return self.daily_1d if until else self.weekly

    def get_weekly_rollups(self, *, since=None):
        return self.rollups

    def close(self):
        self.closed = True


class _FakeLocalGuardStore:
    """Tracks whether/how the guard consulted the local prompt count."""

    def __init__(self, count):
        self.count = count
        self.queried_for = None
        self.closed = False

    def count_prompts_on(self, date):
        self.queried_for = date
        return self.count

    def close(self):
        self.closed = True


def _load_send_review_with_store(get_store_fn):
    """Load send-review.py fresh with `store.get_store` replaced by `get_store_fn`."""
    fake_mod = types.ModuleType("store")
    fake_mod.get_store = get_store_fn
    saved = sys.modules.get("store")
    sys.modules["store"] = fake_mod
    try:
        return _load_send_review()
    finally:
        if saved is None:
            sys.modules.pop("store", None)
        else:
            sys.modules["store"] = saved


def _refuse_client():
    raise AssertionError("Claude must not be called")


@test("count_prompts_on buckets by the pinned Pacific zone, independent of host TZ")
def _():
    # Pinned-zone bucketing (the `lab_day` SQLite function) must give the same
    # answer no matter what timezone the host process is running in — unlike
    # 'localtime', which resolves through the OS and made this test (and the
    # guard it covers) silently depend on the machine running it. Run this
    # file under both `TZ=UTC` and `TZ=America/Los_Angeles` to prove it.
    store = SqliteKnowledgeStore(":memory:")
    store.migrate()
    store._conn.execute("""
        CREATE TABLE IF NOT EXISTS prompts (
            id INTEGER PRIMARY KEY, project TEXT, timestamp TEXT, prompt TEXT
        )
    """)
    store._conn.executemany(
        "INSERT INTO prompts (project, timestamp, prompt) VALUES (?, ?, ?)",
        [
            # 5:30pm Pacific on Aug 11 (PDT, UTC-7) is 00:30 UTC Aug 12 — the
            # #48 case a bare date(timestamp) (and 'localtime' on a non-Pacific
            # host) would misfile as Aug 12.
            ("raconte", "2026-08-12 00:30:00", "5:30pm Pacific Aug 11"),
            ("raconte", "2026-08-11 20:00:00", "1pm Pacific Aug 11"),
            ("raconte", "2026-08-13 00:30:00", "a different day entirely"),
            # No project — get_unsummarized_days excludes these when producing
            # daily_summaries, so the guard's count must match and exclude it too.
            (None, "2026-08-11 20:00:00", "orphaned prompt, no project"),
        ],
    )
    store._conn.commit()
    got = store.count_prompts_on("2026-08-11")
    store.close()
    assert got == 2, f"expected 2 prompts bucketed into 2026-08-11 Pacific, got {got}"


@test("guard: empty Turso daily + local prompts on review_day exits non-zero, no send")
def _():
    import os

    os.environ["ANTHROPIC_API_KEY"] = "test-key"
    turso = _FakeTursoStore(daily_1d=[], weekly=[], rollups=[])
    local = _FakeLocalGuardStore(count=5)

    def get_store(backend=None):
        if backend == "turso":
            return turso
        if backend == "sqlite":
            return local
        raise AssertionError(
            f"guard should exit before any other store is opened (backend={backend!r})")

    mod = _load_send_review_with_store(get_store)
    mod.get_client = _refuse_client
    mod.send_email = lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("email must not be sent"))

    review_day = mod.review_windows()["review_day"]
    err = io.StringIO()
    try:
        with redirect_stderr(err):
            mod.main()
        raise AssertionError("main() should have exited non-zero")
    except SystemExit as e:
        assert e.code == 1, f"exit code {e.code}"

    msg = err.getvalue()
    assert review_day in msg, msg
    assert "5" in msg, msg
    assert "Turso has no daily_summaries" in msg, msg
    assert local.queried_for == review_day, local.queried_for
    assert local.closed, "local store handle leaked"
    assert turso.closed, "turso store handle leaked"


@test("guard: empty Turso daily + zero local prompts leaves current behaviour unchanged")
def _():
    import os

    os.environ["ANTHROPIC_API_KEY"] = "test-key"
    turso = _FakeTursoStore(daily_1d=[], weekly=[], rollups=[])
    local = _FakeLocalGuardStore(count=0)

    def get_store(backend=None):
        if backend == "turso":
            return turso
        if backend == "sqlite":
            return local
        raise AssertionError(f"unexpected get_store(backend={backend!r})")

    mod = _load_send_review_with_store(get_store)
    mod.get_client = _refuse_client

    out = io.StringIO()
    with redirect_stdout(out):
        result = mod.main()  # falls through to the pre-existing early return

    assert result is None, "should return, not raise or exit"
    assert "No summaries or rollups found" in out.getvalue(), out.getvalue()
    assert local.queried_for is not None, "the guard should still consult the local count"
    assert local.closed, "local store handle leaked"


@test("guard: non-empty Turso daily means the local store is never opened")
def _():
    import os

    os.environ["ANTHROPIC_API_KEY"] = "test-key"
    daily = [{"date": "2026-08-12", "project": "raconte", "summary": "Shipped the exporter.",
              "prompt_count": 3, "session_count": 1}]
    turso = _FakeTursoStore(daily_1d=daily, weekly=daily, rollups=[])

    def get_store(backend=None):
        if backend == "turso":
            return turso
        raise AssertionError(
            f"local store must not be opened when Turso already has the day (backend={backend!r})")

    mod = _load_send_review_with_store(get_store)
    mod.get_client = lambda: object()
    mod.call_claude = lambda client, **kw: {
        # A week entry too, so the test passes on a Saturday (weekly) run.
        "parsed": {"today": [{"project": "p", "paragraphs": ["x"]}],
                   "week": [{"project": "p", "paragraphs": ["w"]}]},
        "duration_ms": 10, "awake_ms": 10, "input_tokens": 1, "output_tokens": 1,
    }

    saved_argv = sys.argv
    sys.argv = ["send-review.py", "--dry-run"]
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            result = mod.main()
    finally:
        sys.argv = saved_argv

    assert result is None, "dry run should return cleanly"
    assert "(dry run, not sent)" in out.getvalue(), out.getvalue()
    assert turso.closed, "turso store handle leaked"


@test("main: a Saturday send whose model drops the week exits 1, sends nothing")
def _():
    import os
    from datetime import datetime as _dt

    os.environ["ANTHROPIC_API_KEY"] = "test-key"
    daily = [{"date": "2026-11-06", "project": "raconte", "summary": "Shipped the exporter.",
              "prompt_count": 3, "session_count": 1}]
    turso = _FakeTursoStore(daily_1d=daily, weekly=daily, rollups=[])
    mod = _load_send_review_with_store(lambda backend=None: turso)

    class _Saturday(_dt):
        @classmethod
        def now(cls, tz=None):
            return _dt(2026, 11, 7, 2, 30)

    mod.datetime = _Saturday
    mod.get_client = lambda: object()
    mod.call_claude = lambda client, **kw: {
        "parsed": {"today": [{"project": "p", "paragraphs": ["x"]}], "week": []},
        "duration_ms": 10, "awake_ms": 10, "input_tokens": 1, "output_tokens": 1,
    }
    sent = []
    mod.send_email = lambda *a: sent.append(a)
    saved_argv = sys.argv
    sys.argv = ["send-review.py"]
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            mod.main()
    except SystemExit as e:
        assert e.code == 1, e.code
    else:
        raise AssertionError("weekly send with empty week should exit 1")
    finally:
        sys.argv = saved_argv
    assert not sent, "nothing should be sent"


# --- R10/R11/R12: the review email is content from the model, markup from us.

_CONTENT = {
    "today": [
        {"project": "alpha", "paragraphs": ["We fixed <the> parser.", "  "]},
        {"project": "", "paragraphs": ["dropped: no name"]},
        {"project": "beta", "paragraphs": []},
    ],
    "today_note": "",
    "week": [{"project": "alpha", "paragraphs": ["A week of  parser\nwork."]}],
}


@test("render: escapes prose, drops empty entries, collapses whitespace")
def _():
    mod = _load_send_review()
    subject, html, text = mod.render_review(_CONTENT, "2026-11-05", False)
    assert subject == "Work recap · Thu 5 Nov", subject
    assert "We fixed &lt;the&gt; parser." in html and "<the>" not in html, html
    assert "beta" not in html and "dropped: no name" not in html, html
    _, _, text = mod.render_review(_CONTENT, "2026-11-07", True)
    assert "A week of parser work." in text, text


@test("render: subject is built in code from the date, ignoring any model subject")
def _():
    mod = _load_send_review()
    c = {**_CONTENT, "subject": "Work recap — Thursday, November 5, 2026"}
    assert mod.render_review(c, "2026-11-05", False)[0] == "Work recap · Thu 5 Nov"
    assert mod.render_review(c, "2026-11-01", True)[0] == "Week recap · Sun 1 Nov"
    assert mod.render_review(c, "2026-12-25", False)[0] == "Work recap · Fri 25 Dec"


@test("render: a daily send has no This Week; Saturday leads with it")
def _():
    mod = _load_send_review()
    _, html, text = mod.render_review(_CONTENT, "2026-11-05", False)
    assert ">Today<" in html and ">This Week<" not in html, html
    assert "THIS WEEK" not in text and "A week of parser" not in text, text
    _, html, text = mod.render_review(_CONTENT, "2026-11-07", True)
    assert html.index(">This Week<") < html.index(">Today<"), html
    assert text.index("THIS WEEK") < text.index("TODAY"), text


@test("render: a daily send with only week content raises, never an empty email")
def _():
    mod = _load_send_review()
    c = {"today": [], "today_note": "", "week": [{"project": "a", "paragraphs": ["w"]}]}
    try:
        mod.render_review(c, "2026-11-05", False)
    except ValueError:
        pass
    else:
        raise AssertionError("daily with no Today content should raise")


@test("render: a list sent as JSON text is decoded (the 2026-11-16 failure)")
def _():
    import json as _json
    mod = _load_send_review()
    today = [{"project": "elusion", "paragraphs": ["We deployed it."]},
             {"project": "raconte", "paragraphs": "One paragraph as a bare string."},
             {"project": "span", "paragraphs": "[Draft] a paragraph that starts with a bracket."}]
    c = {"today": _json.dumps(today, indent=2), "today_note": "", "week": []}
    _, html, _ = mod.render_review(c, "2026-11-16", False)
    assert ">elusion<" in html and "We deployed it." in html, html
    assert "One paragraph as a bare string." in html, html
    assert "[Draft] a paragraph that starts with a bracket." in html, html
    assert "<p style" in html and ">O<" not in html, "a bare string must not split into characters"
    try:
        mod.render_review({"today": "[not json", "today_note": "", "week": []}, "2026-11-16", False)
    except ValueError:
        pass
    else:
        raise AssertionError("undecodable text should still count as empty and raise")


@test("render: a weekly send with no This Week content raises")
def _():
    mod = _load_send_review()
    c = {"today": [{"project": "a", "paragraphs": ["t"]}], "today_note": "", "week": []}
    try:
        mod.render_review(c, "2026-11-07", True)
    except ValueError:
        pass
    else:
        raise AssertionError("weekly with empty week should raise, not say Nothing recorded")


@test("render: lead goes first; two links only, to the day and to the site")
def _():
    mod = _load_send_review()
    c = {**_CONTENT, "lead": "Parser  work moved most."}
    _, html, text = mod.render_review(c, "2026-11-05", False, review_day="2026-11-04")
    assert html.index("Parser work moved most.") < html.index(">Today<"), html
    assert html.count("<a ") == 2, html
    assert "https://prompt-labs.org/#/day/2026-11-04" in html, html
    assert "https://prompt-labs.org/#/day/2026-11-04" in text, text
    assert "href='https://prompt-labs.org/'" in html, html
    _, html, _ = mod.render_review(c, "2026-11-07", True)
    assert "https://prompt-labs.org/#/activity" in html, html


@test("render: projects ordered by prompt count, unknown ones last")
def _():
    mod = _load_send_review()
    c = {"lead": "", "today_note": "", "week": [], "today": [
        {"project": "quiet", "paragraphs": ["q"]},
        {"project": "unknown", "paragraphs": ["u"]},
        {"project": "busy", "paragraphs": ["b"]},
    ]}
    _, html, _ = mod.render_review(c, "2026-11-05", False,
                                   activity_day={"quiet": 2, "busy": 40})
    assert html.index(">busy<") < html.index(">quiet<") < html.index(">unknown<"), html
    assert mod._activity([{"project": "a", "prompt_count": "3"},
                          {"project": "a", "prompt_count": 2}]) == {"a": 5}


@test("render: declared light scheme, shared palette, machine mark in html and text")
def _():
    import email_style as es
    mod = _load_send_review()
    _, html, text = mod.render_review(_CONTENT, "2026-11-05", False)
    assert html.startswith("<!DOCTYPE html>"), html[:40]
    assert "name='color-scheme' content='light'" in html, html
    assert es.TEXT_SECONDARY in html and es.MUTED in html, html
    assert es.MACHINE_MARK in html and es.MACHINE_MARK in text, text
    assert "2026-11-05 · Generated by Prompt-Labs" in text, text


@test("render: no data today uses the note; nothing at all raises")
def _():
    mod = _load_send_review()
    c = {"today": [], "today_note": "No new work yesterday.",
         "week": [{"project": "a", "paragraphs": ["w"]}]}
    _, html, text = mod.render_review(c, "2026-11-05", False)
    assert "No new work yesterday." in html and "No new work yesterday." in text
    try:
        mod.render_review({"today": [], "week": []}, "2026-11-05", False)
    except ValueError:
        pass
    else:
        raise AssertionError("empty content should raise")


@test("tool schema asks for content, not HTML")
def _():
    mod = _load_send_review()
    props = mod.REVIEW_TOOL["input_schema"]["properties"]
    assert "html" not in props and "text" not in props, props
    assert {"lead", "today"} <= set(mod.REVIEW_TOOL["input_schema"]["required"])
    assert "subject" not in props, "the subject is built in code, not by the model"
    system, _ = mod.build_prompt([], [], [], False)
    assert "inline CSS" not in system and "HTML style" not in system, system


@test("tool schema is strict, so the API validates `today` and `week` as arrays")
def _():
    mod = _load_send_review()
    assert mod.REVIEW_TOOL["strict"] is True, mod.REVIEW_TOOL
    schema = mod.REVIEW_TOOL["input_schema"]
    assert schema["additionalProperties"] is False, schema
    for key in ("today", "week"):
        items = schema["properties"][key]["items"]
        assert items["additionalProperties"] is False, (key, items)


@test("_as_list: a raw newline inside a JSON-text paragraph still decodes")
def _():
    mod = _load_send_review()
    text = '[{"project": "alpha", "paragraphs": ["line one\nline two"]}]'
    _, html, _ = mod.render_review(
        {"today": text, "today_note": "", "week": []}, "2026-12-10", False)
    assert ">alpha<" in html, html


@test("_as_list: array-shaped text that fails to decode is kept and the reason is logged")
def _():
    mod = _load_send_review()
    text = '[{"project": "alpha", "paragraphs": ["cut off'
    err = io.StringIO()
    with redirect_stderr(err):
        got = mod._as_list(text)
    assert got == [text], got
    assert "did not decode" in err.getvalue(), err.getvalue()


@test("_as_list: pretty-printed array text that fails to decode is logged too")
def _():
    mod = _load_send_review()
    text = '[\n  {"project": "alpha", "paragraphs": ["cut off'
    err = io.StringIO()
    with redirect_stderr(err):
        got = mod._as_list(text)
    assert got == [text], got
    assert "did not decode" in err.getvalue(), err.getvalue()


@test("_as_list: a bracketed paragraph stays one item and says nothing")
def _():
    mod = _load_send_review()
    err = io.StringIO()
    with redirect_stderr(err):
        got = mod._as_list("[Draft] shipped")
    assert got == ["[Draft] shipped"], got
    assert err.getvalue() == "", err.getvalue()


class _FakeSnapshotStore:
    """What main() writes the snapshot to once the email is out."""

    def __init__(self):
        self.snapshots = []

    def migrate(self):
        pass

    def save_review_snapshot(self, **kw):
        self.snapshots.append(kw)

    def close(self):
        pass


_BAD_TODAY = '[{"project": "alpha", "paragraphs": ["cut off'


def _drive_main(payloads, lead="x"):
    """Run main() on a weekday with call_claude answering `payloads` in turn.

    Returns (calls, sent, snapshots, stderr, exit_code); exit_code is None when
    main() returns normally."""
    import os
    from datetime import datetime as _dt

    daily = [{"date": "2026-12-09", "project": "alpha", "summary": "Shipped the exporter.",
              "prompt_count": 3, "session_count": 1}]
    turso = _FakeTursoStore(daily_1d=daily, weekly=daily, rollups=[])
    snaps = _FakeSnapshotStore()
    mod = _load_send_review_with_store(
        lambda backend=None: turso if backend == "turso" else snaps)

    class _Wednesday(_dt):
        # A Saturday run also needs a week section; pin a weekday.
        @classmethod
        def now(cls, tz=None):
            return _dt(2026, 12, 9, 2, 30)

    mod.datetime = _Wednesday
    mod.load_env = lambda: None
    mod.get_client = lambda: object()
    mod.heartbeat = types.SimpleNamespace(ping=lambda name: None)
    calls = []
    queue = list(payloads)

    def fake_call(client, **kw):
        calls.append(kw)
        return {"parsed": queue.pop(0), "duration_ms": 10, "awake_ms": 10,
                "input_tokens": 1, "output_tokens": 1, "model": "m"}

    mod.call_claude = fake_call
    sent = []
    mod.send_email = lambda *a: sent.append(a) or {"id": "abc"}

    saved_key = os.environ.get("ANTHROPIC_API_KEY")
    saved_argv = sys.argv
    os.environ["ANTHROPIC_API_KEY"] = "test-key"
    sys.argv = ["send-review.py"]
    err = io.StringIO()
    code = None
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            mod.main()
    except SystemExit as e:
        code = e.code
    finally:
        sys.argv = saved_argv
        if saved_key is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = saved_key
    return calls, sent, snaps.snapshots, err.getvalue(), code


_GOOD = {"lead": "x", "today": [{"project": "alpha", "paragraphs": ["We shipped it."]}]}


@test("main: a refused render asks the model once more, then sends the good one")
def _():
    calls, sent, snaps, err, code = _drive_main(
        [{"lead": "x", "today": _BAD_TODAY}, _GOOD])
    assert code in (None, 0), code
    assert len(calls) == 2, len(calls)
    assert len(sent) == 1, sent
    assert "We shipped it." in sent[0][1], sent[0][1]
    assert len(snaps) == 1, snaps
    assert "attempt 1/2 refused" in err, err


@test("main: two refused renders exit 1, send nothing, and log the whole payload")
def _():
    lead = "y" * 780 + "END-OF-LEAD-MARK"
    bad = {"lead": lead, "today": _BAD_TODAY}
    calls, sent, snaps, err, code = _drive_main([bad, bad])
    assert code == 1, code
    assert len(calls) == 2, len(calls)
    assert not sent, "nothing should be sent"
    assert not snaps, "no snapshot for a review that never rendered"
    assert lead[-20:] in err, "the payload must be logged past character 500"


@test("main: a review that renders the first time costs one model call")
def _():
    calls, sent, snaps, err, code = _drive_main([_GOOD])
    assert code in (None, 0), code
    assert len(calls) == 1, len(calls)
    assert len(sent) == 1, sent
    assert "refused" not in err, err


@test("email_style.page escapes and declares the light scheme")
def _():
    import email_style as es
    out = es.page("<script>x</script>", heading="Sign-in failed")
    assert "&lt;script&gt;" in out and "<script>" not in out, out
    assert "color-scheme" in out and ">Sign-in failed<" in out, out


if __name__ == "__main__":
    failed = 0
    for name, ok, msg in _results:
        print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" — {msg}" if msg else ""))
        failed += 0 if ok else 1
    print(f"\n{len(_results) - failed}/{len(_results)} passed")
    sys.exit(1 if failed else 0)
