"""The price-check heartbeat and the health email's three price lines.

The heartbeat grades the newest `ok` row of price_checks. The lines, all
above the separator, restate what `_check_prices` read from Turso:
  - a price change dated within the last 3 lab days (`price-change:<date>`)
  - a model the newest ok check could not price (`unpriced:<model id>`)
  - a newest check that was refused or failed (`price-check:<date>`)
and a read that fails says "could not check prices", never nothing.

Turso is never called: `turso_query` on the loaded module is replaced by a
fake that hands rows back the way Turso does (JSON columns as TEXT, integers
as strings). The heartbeat SQL is run against an in-memory SQLite store.

Run: .venv/bin/python scripts/test_health_prices.py
No pytest. Prints PASS/FAIL per test, exits 1 if any fail.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "web" / "api"))

from day_helper import lab_today  # noqa: E402  (needs the web/ path above)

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


TODAY = lab_today()


def _day(n):
    """The lab day n days ago, as YYYY-MM-DD."""
    return (TODAY - timedelta(days=n)).isoformat()


def _mod(rows=None, error=False):
    """health_report loaded fresh, its Turso read answering `rows` (or
    raising when `error`). Queries go to `mod._queries`."""
    path = ROOT / "web" / "api" / "health_report.py"
    spec = importlib.util.spec_from_file_location("health_report_prices", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["health_report_prices"] = mod
    spec.loader.exec_module(mod)
    mod._queries = []

    def fake_turso(sql, args=None):
        mod._queries.append((sql, args))
        if error:
            raise RuntimeError("turso unreachable")
        return list(rows or [])

    mod.turso_query = fake_turso
    return mod


def _row(date, outcome="ok", changes=None, unpriced=None, note=None,
         models_seen="12"):
    """One price_checks row as Turso returns it: lists as JSON text, the
    integer as a string."""
    return {"date": date, "outcome": outcome, "models_seen": models_seen,
            "changes": json.dumps(changes or []),
            "unpriced": json.dumps(unpriced or []), "note": note}


OPUS_INPUT = {"model": "claude-opus-5-5", "field": "input_cents",
              "old": 400.0, "new": 300.0}


def _check(mod):
    """_check_prices with its "unreadable" log line kept out of the output."""
    with redirect_stdout(io.StringIO()):
        return mod._check_prices()


def _price_problems(rows=None, error=False):
    mod = _mod(rows, error)
    prices = _check(mod)
    probs = mod._problems([], [], None, None, None, prices)
    return mod, prices, probs


# --- heartbeat ---------------------------------------------------------------

@test("heartbeat: ARTIFACT_CHECKS carries the price check, and so does HEARTBEATS")
def _():
    from artifact_checks import ARTIFACT_CHECKS
    want = ("price check",
            "SELECT max(date) AS d FROM price_checks WHERE outcome = 'ok'", 3)
    assert want in ARTIFACT_CHECKS, ARTIFACT_CHECKS
    mod = _mod()
    assert want in mod.HEARTBEATS, mod.HEARTBEATS


@test("heartbeat: the SQL grades the newest ok row, never a refused one")
def _():
    from artifact_checks import ARTIFACT_CHECKS
    from store.sqlite_store import SqliteKnowledgeStore
    sql = next(q for label, q, _ in ARTIFACT_CHECKS if label == "price check")
    s = SqliteKnowledgeStore(db_path=":memory:")
    s.migrate()
    assert s._conn.execute(sql).fetchone()["d"] is None  # empty table: stale
    s.upsert_price_check(date="2026-12-09", checked_at="x", outcome="ok")
    s.upsert_price_check(date="2026-12-10", checked_at="x", outcome="refused")
    s.upsert_price_check(date="2026-12-11", checked_at="x", outcome="failed")
    assert s._conn.execute(sql).fetchone()["d"] == "2026-12-09"


# --- a bad night recovered by a later price check ---------------------------

def _bad_price_night(lab_date):
    """A nightly_runs row whose only failed stage is price-check. A refused
    check exits 1, so it reaches the run record as `failed` too."""
    stages = [{"name": "price-check", "outcome": "failed"},
              {"name": "cost-pull", "outcome": "ok"}]
    return {"run_id": "r1", "host": "laptop", "lab_date": lab_date,
            "status": "partial", "stages": json.dumps(stages)}


def _price_heartbeat(last, ok=True):
    return [{"name": "price check", "ok": ok, "last": last}]


@test("recovered: a failed price-check night with a newer ok check is recovered")
def _():
    mod = _mod()
    bad, recovered = mod._build_recent_bad([_bad_price_night(_day(3))],
                                           _price_heartbeat(_day(1)))
    assert bad == [], bad
    assert len(recovered) == 1, recovered
    assert recovered[0]["note"] == (
        f"price-check: failed → price check landed {_day(1)}"), recovered


@test("recovered: a stale price check heartbeat leaves the night bad")
def _():
    mod = _mod()
    night = _bad_price_night(_day(3))
    # Stale: the heartbeat grades not-ok, so it vouches for nothing.
    bad, recovered = mod._build_recent_bad([night],
                                           _price_heartbeat(_day(1), ok=False))
    assert recovered == [] and len(bad) == 1, (bad, recovered)
    # Fresh but not newer than the bad night: proves nothing either.
    bad, recovered = mod._build_recent_bad([night], _price_heartbeat(_day(3)))
    assert recovered == [] and len(bad) == 1, (bad, recovered)


# --- price change ------------------------------------------------------------

@test("price change today: one line, key price-change:<date>, dollars per MTok")
def _():
    _, prices, probs = _price_problems([_row(_day(0), changes=[OPUS_INPUT])])
    assert prices["ok"] is True, prices
    assert [p["key"] for p in probs] == [f"price-change:{_day(0)}"], probs
    assert probs[0]["text"] == (
        f"prices changed {_day(0)}: claude-opus-5-5 input $4 → $3 per MTok"), probs


@test("price change: several fields read in order, cents become dollars")
def _():
    changes = [OPUS_INPUT,
               {"model": "claude-opus-5-5", "field": "cache_read_cents",
                "old": 40.0, "new": 12.5},
               {"model": "claude-haiku-5-5", "field": "output_cents",
                "old": "500", "new": "450"}]
    _, _, probs = _price_problems([_row(_day(1), changes=changes)])
    assert len(probs) == 1, probs
    assert probs[0]["text"] == (
        f"prices changed {_day(1)}: claude-opus-5-5 input $4 → $3, "
        "claude-opus-5-5 cache read $0.4 → $0.125, "
        "claude-haiku-5-5 output $5 → $4.5 per MTok"), probs


@test("price change: reported for 3 lab days (today, -1, -2), not on day -3")
def _():
    rows = [_row(_day(n), changes=[OPUS_INPUT]) for n in (0, 1, 2, 3, 4)]
    _, _, probs = _price_problems(rows)
    keys = sorted(p["key"] for p in probs)
    assert keys == sorted(f"price-change:{_day(n)}" for n in (0, 1, 2)), keys


@test("price change: a row with no changes, or a refused row, gives no change line")
def _():
    rows = [_row(_day(0), outcome="refused", changes=[OPUS_INPUT], note="x"),
            _row(_day(1))]
    _, _, probs = _price_problems(rows)
    assert not [p for p in probs if p["key"].startswith("price-change:")], probs


# --- unpriced ----------------------------------------------------------------

@test("unpriced: one line per model id in the newest ok row")
def _():
    rows = [_row(_day(0), unpriced=["claude-foo-9", "claude-bar-2-20261201"]),
            _row(_day(1), unpriced=["claude-old-1"])]
    _, _, probs = _price_problems(rows)
    assert sorted(p["key"] for p in probs) == [
        "unpriced:claude-bar-2-20261201", "unpriced:claude-foo-9"], probs
    texts = {p["key"]: p["text"] for p in probs}
    assert texts["unpriced:claude-foo-9"] == (
        "no price for claude-foo-9: its spend computes as $0"), texts


@test("unpriced: a newer failed row does not hide the newest ok row's list")
def _():
    rows = [_row(_day(0), outcome="failed", note="HTTP Error 503"),
            _row(_day(1), unpriced=["claude-foo-9"])]
    _, _, probs = _price_problems(rows)
    assert "unpriced:claude-foo-9" in [p["key"] for p in probs], probs


@test("unpriced: an empty list gives no line")
def _():
    _, _, probs = _price_problems([_row(_day(0))])
    assert probs == [], probs


# --- refused or failed -------------------------------------------------------

@test("refused newest check: key price-check:<date>, outcome and the whole note")
def _():
    note = ("claude-opus-5-5 input would move 400.0 -> 40.0 (more than 3x); "
            "rerun with --allow-large-move")
    _, _, probs = _price_problems([_row(_day(0), outcome="refused", note=note),
                                   _row(_day(1))])
    assert [p["key"] for p in probs] == [f"price-check:{_day(0)}"], probs
    assert probs[0]["text"] == f"price check {_day(0)} refused: {note}", probs
    assert probs[0]["text"].endswith("--allow-large-move"), probs


@test("failed newest check: the outcome is named")
def _():
    _, _, probs = _price_problems([_row(_day(0), outcome="failed",
                                        note="URLError: timed out")])
    assert [p["key"] for p in probs] == [f"price-check:{_day(0)}"], probs
    assert probs[0]["text"] == (
        f"price check {_day(0)} failed: URLError: timed out"), probs


@test("an older refused row behind a newer ok row says nothing")
def _():
    _, _, probs = _price_problems([_row(_day(0)),
                                   _row(_day(1), outcome="refused", note="x")])
    assert probs == [], probs


# --- could not check ---------------------------------------------------------

@test("a failed read gives one 'could not check prices' line, never silence")
def _():
    _, prices, probs = _price_problems(error=True)
    assert prices["ok"] is None, prices
    assert len(probs) == 1, probs
    p = probs[0]
    assert p["severity"] == "unchecked", p
    assert p["text"] == "could not check prices (RuntimeError)", p


@test("no rows at all adds no line (the heartbeat owns 'never produced')")
def _():
    _, prices, probs = _price_problems([])
    assert prices["ok"] is True and probs == [], (prices, probs)


@test("a junk JSON column is skipped, not a crash")
def _():
    row = _row(_day(0))
    row["changes"] = "not json"
    row["unpriced"] = json.dumps([None, 7, "claude-foo-9"])
    _, prices, probs = _price_problems([row])
    assert prices["ok"] is True, prices
    assert [p["key"] for p in probs] == ["unpriced:claude-foo-9"], probs


# --- in the email --------------------------------------------------------------

def _email(rows, error=False):
    mod = _mod(rows, error)
    probs, _ = mod._mark_new(
        mod._problems([], [], None, None, None, _check(mod)),
        {}, TODAY)
    _, text, _ = mod._compose([], "joke", "https://pause.invalid", [], None,
                              None, probs)
    above, below = text.split("\n--- working ---\n", 1)
    return above, below.split("\n\n--\n", 1)[0]


@test("email: all three lines land above the separator, none below")
def _():
    rows = [_row(_day(0), outcome="refused", note="only 3 models parsed"),
            _row(_day(1), changes=[OPUS_INPUT], unpriced=["claude-foo-9"])]
    above, below = _email(rows)
    for want in (f"NEW today: price check {_day(0)} refused: only 3 models parsed",
                 f"NEW today: prices changed {_day(1)}: claude-opus-5-5 input "
                 "$4 → $3 per MTok",
                 "NEW today: no price for claude-foo-9: its spend computes as $0"):
        assert want in above, above
    assert "price" not in below, below


@test("email: nothing to say about prices leaves the clean layout alone")
def _():
    above, below = _email([_row(_day(0))])
    assert above.strip().endswith("nothing needs attention"), above
    assert "price" not in below, below


@test("email: an unreadable price table says so above the separator")
def _():
    above, _ = _email(None, error=True)
    assert "could not check prices (RuntimeError)" in above, above


@test("memory: the same rows tomorrow keep their keys and are not NEW twice")
def _():
    rows = [_row(_day(0), changes=[OPUS_INPUT], unpriced=["claude-foo-9"]),
            _row(_day(1), outcome="refused", note="x")]
    mod = _mod(rows)
    first, state = mod._mark_new(
        mod._problems([], [], None, None, None, _check(mod)),
        {}, TODAY)
    assert first and all(p["is_new"] for p in first), first
    # Tomorrow: the same Turso rows, remembered under the same keys.
    mod.lab_today = lambda: TODAY + timedelta(days=1)
    again, _ = mod._mark_new(
        mod._problems([], [], None, None, None, _check(mod)),
        state, TODAY + timedelta(days=1))
    assert {p["key"] for p in again} == {p["key"] for p in first}, again
    assert not any(p["is_new"] for p in again), again
    assert all(mod._prefix(p) == "Day 2" for p in again), [
        (p["key"], mod._prefix(p)) for p in again]


# --- the handler -------------------------------------------------------------

def _invoke(mod, path):
    """Run the handler's do_GET as the cron, every other check stubbed out.
    Returns (status, body, sent emails)."""
    import os
    sent, captured = [], {"status": None, "body": b""}
    mod._check_targets = lambda: []
    mod._check_heartbeats = lambda: []
    mod._check_nightly_run = lambda hb=None: {
        "ok": True, "lab_date": _day(0), "stages": []}
    mod._check_unmapped_costs = lambda: {"ok": True, "workspaces": []}
    mod._archive_uptime = lambda: 7
    mod._get_paused_until = lambda: None
    mod._get_problem_state = lambda: {}
    mod._set_problem_state = lambda state: None
    mod._joke = lambda: "joke"
    mod._send_email = lambda subject, html, text: sent.append((subject, text))

    cls = mod.handler
    inst = cls.__new__(cls)
    inst.path = path
    inst.headers = {"authorization": "Bearer cron-secret"}
    inst.send_response = lambda code: captured.update(status=code)
    inst.send_header = lambda k, v: None
    inst.end_headers = lambda: None

    class _W:
        def write(self, data):
            captured["body"] += data

    inst.wfile = _W()
    saved = os.environ.get("CRON_SECRET")
    os.environ["CRON_SECRET"] = "cron-secret"
    try:
        with redirect_stdout(io.StringIO()):
            cls.do_GET(inst)
    finally:
        if saved is None:
            os.environ.pop("CRON_SECRET", None)
        else:
            os.environ["CRON_SECRET"] = saved
    return captured["status"], json.loads(captured["body"]), sent


@test("handler: the sent email carries the price lines and their keys")
def _():
    mod = _mod([_row(_day(0), changes=[OPUS_INPUT], unpriced=["claude-foo-9"])])
    status, body, sent = _invoke(mod, "/api/health_report")
    assert status == 200, body
    assert sorted(body["problems"]) == [f"price-change:{_day(0)}",
                                        "unpriced:claude-foo-9"], body
    assert len(sent) == 1, sent
    assert "claude-opus-5-5 input $4 → $3 per MTok" in sent[0][1], sent


@test("handler: a dry run returns the price check whole")
def _():
    mod = _mod([_row(_day(0), unpriced=["claude-foo-9"])])
    status, body, sent = _invoke(mod, "/api/health_report?dry=1")
    assert status == 200 and not sent, (status, body)
    assert body["prices"]["ok"] is True, body
    assert body["prices"]["unpriced"] == ["claude-foo-9"], body


if __name__ == "__main__":
    failed = 0
    for name, ok, msg in _results:
        print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" — {msg}" if msg else ""))
        failed += not ok
    print(f"\n{len(_results) - failed}/{len(_results)} passed")
    sys.exit(1 if failed else 0)
