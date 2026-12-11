"""The model_prices and price_checks sync legs.

model_prices syncs every row on every run (seed rows are dated 1970-01-01,
so a `since` window would never carry them). price_checks syncs the rows
dated on or after `since`, all of them when `since` is None, and must not be
cut at the store's default limit of 30.

The local store is an in-memory SQLite store. The remote is a real
TursoKnowledgeStore whose network call is replaced: sync_table buffers each
upsert's SQL and flushes it through `_execute_many`, which these tests
capture and replay into a second in-memory SQLite store. So the SQL Turso
would receive is the SQL that runs.

Run: .venv/bin/python scripts/test_sync_prices.py
No pytest. Prints PASS/FAIL per test, exits 1 if any fail.
"""

from __future__ import annotations

import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sync_to_turso  # noqa: E402
from store.sqlite_store import SqliteKnowledgeStore  # noqa: E402
from store.turso_store import TursoKnowledgeStore  # noqa: E402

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


class _ReplayRemote(TursoKnowledgeStore):
    """A Turso store that never touches the network: every statement it
    would send is run against an in-memory SQLite store instead."""

    def __init__(self):
        super().__init__(url="https://turso.invalid", token="unused")
        self.target = _mem_store()
        self.sent = []

    def _pipeline(self, statements):
        raise AssertionError("a test reached the network path")

    def _execute(self, sql, args=None):
        raise AssertionError("sync_table should have buffered this write")

    def _execute_many(self, statements):
        for sql, args in statements:
            self.sent.append((sql, args))
            self.target._conn.execute(sql, args)
        self.target._conn.commit()
        return []


def _mem_store():
    s = SqliteKnowledgeStore(db_path=":memory:")
    s.migrate()
    # migrate() seeds model_prices; clear it so each test sees only its rows.
    s._conn.execute("DELETE FROM model_prices")
    s._conn.commit()
    return s


def _local():
    s = _mem_store()
    s.upsert_model_price(model="claude-opus-4-6", effective_date="1970-01-01",
                         input_cents=500.0, output_cents=2500.0, source="seed")
    s.upsert_model_price(model="claude-opus-4-6", effective_date="2026-12-10",
                         input_cents=400.0, output_cents=2000.0,
                         cache_write_5m_cents=500.0, cache_write_1h_cents=800.0,
                         cache_read_cents=40.0, source="page")
    s.upsert_price_check(date="2026-12-01", checked_at="2026-12-01T10:00:00Z",
                         outcome="ok", models_seen=12)
    s.upsert_price_check(
        date="2026-12-10", checked_at="2026-12-10T10:00:00Z", outcome="ok",
        models_seen=12,
        changes=[{"model": "claude-opus-4-6", "field": "input_cents",
                  "old": 500.0, "new": 400.0}],
        unpriced=["claude-foo-9-20261201"])
    s.upsert_price_check(date="2026-12-11", checked_at="2026-12-11T10:00:00Z",
                         outcome="refused", note="only 3 models parsed")
    return s


def _run(table, query_fn, push_fn, dry_run=False):
    local, remote = _local(), _ReplayRemote()
    sync_to_turso._FAILURES = []
    with redirect_stdout(io.StringIO()) as out:
        n = sync_to_turso.sync_table(local, remote, table, query_fn, push_fn,
                                     dry_run)
    return n, remote, out.getvalue()


@test("model_prices: every row syncs, the 1970 seed row included, prices intact")
def _():
    n, remote, out = _run("model_prices", lambda s: s.get_model_prices(),
                          sync_to_turso.push_model_price)
    assert n == 2, (n, out)
    got = remote.target.get_model_prices()
    assert [(r["model"], r["effective_date"]) for r in got] == [
        ("claude-opus-4-6", "1970-01-01"), ("claude-opus-4-6", "2026-12-10")], got
    seed, page = got
    assert seed["cache_read_cents"] is None and seed["source"] == "seed", seed
    assert (page["input_cents"], page["output_cents"]) == (400.0, 2000.0), page
    assert page["cache_write_1h_cents"] == 800.0 and page["source"] == "page", page
    assert sync_to_turso._FAILURES == [], sync_to_turso._FAILURES


@test("price_checks: since=None syncs every row with its lists and note")
def _():
    n, remote, _ = _run("price_checks",
                        lambda s: sync_to_turso.recent_price_checks(s, None),
                        sync_to_turso.push_price_check)
    assert n == 3, n
    got = {r["date"]: r for r in remote.target.get_price_checks()}
    assert set(got) == {"2026-12-01", "2026-12-10", "2026-12-11"}, got
    assert got["2026-12-10"]["changes"] == [
        {"model": "claude-opus-4-6", "field": "input_cents",
         "old": 500.0, "new": 400.0}], got["2026-12-10"]
    assert got["2026-12-10"]["unpriced"] == ["claude-foo-9-20261201"], got
    assert got["2026-12-11"]["outcome"] == "refused", got
    assert got["2026-12-11"]["note"] == "only 3 models parsed", got


@test("price_checks: a since window syncs only rows dated on or after it")
def _():
    n, remote, _ = _run("price_checks",
                        lambda s: sync_to_turso.recent_price_checks(s, "2026-12-10"),
                        sync_to_turso.push_price_check)
    assert n == 2, n
    dates = sorted(r["date"] for r in remote.target.get_price_checks())
    assert dates == ["2026-12-10", "2026-12-11"], dates


@test("price_checks: a full sync is not cut at the store's default 30 rows")
def _():
    local = _mem_store()
    for day in range(1, 41):
        local.upsert_price_check(date=f"2026-10-{day:02d}" if day <= 31
                                 else f"2026-11-{day - 31:02d}",
                                 checked_at="2026-10-01T10:00:00Z", outcome="ok")
    assert len(sync_to_turso.recent_price_checks(local, None)) == 40


@test("both legs respect --dry-run: a count, no writes")
def _():
    for table, query_fn, push_fn, want in (
        ("model_prices", lambda s: s.get_model_prices(),
         sync_to_turso.push_model_price, 2),
        ("price_checks", lambda s: sync_to_turso.recent_price_checks(s, None),
         sync_to_turso.push_price_check, 3),
    ):
        n, remote, out = _run(table, query_fn, push_fn, dry_run=True)
        assert n == want, (table, n)
        assert remote.sent == [], (table, remote.sent)
        assert f"{table}: {want} rows (dry run)" in out, out


@test("main() runs both legs, after the api_costs leg")
def _():
    src = (ROOT / "sync_to_turso.py").read_text()
    body = src[src.index("def main():"):]
    costs = body.index('"api_costs"')
    prices = body.index('"model_prices"')
    checks = body.index('"price_checks"')
    assert costs < prices < checks, (costs, prices, checks)
    assert "push_model_price" in body and "push_price_check" in body


if __name__ == "__main__":
    failed = 0
    for name, ok, msg in _results:
        print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" — {msg}" if msg else ""))
        failed += not ok
    print(f"\n{len(_results) - failed}/{len(_results)} passed")
    sys.exit(1 if failed else 0)
