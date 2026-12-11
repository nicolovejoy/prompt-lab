"""Tests for the model_prices and price_checks tables and their store methods.

SQLite runs in memory. The Turso store's real SQL is replayed against
in-memory sqlite through a fake _pipeline, the same technique as
scripts/test_nightly_runs.py, so no test touches the network.

Run: /Users/nico/src/prompt-lab/.venv/bin/python scripts/test_model_prices.py
No pytest. Prints PASS/FAIL per test, exits 1 if any fail.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from store.sqlite_store import SqliteKnowledgeStore  # noqa: E402
from store.turso_store import TursoKnowledgeStore  # noqa: E402

_results = []


def test(name):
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


def _store():
    # migrate() seeds model_prices; these tests are about the store methods,
    # so they start from an empty table like the Turso store does. Seeding
    # has its own tests in scripts/test_pricing.py.
    s = SqliteKnowledgeStore(db_path=":memory:")
    s.migrate()
    s._conn.execute("DELETE FROM model_prices")
    s._conn.commit()
    return s


def make_turso_store(db: sqlite3.Connection) -> TursoKnowledgeStore:
    store = TursoKnowledgeStore(url="https://test.invalid", token="t")

    def fake_pipeline(stmts):
        results = []
        for s in stmts:
            args = [a["value"] for a in s.get("args") or []]
            cur = db.execute(s["sql"], args)
            cols = [{"name": d[0]} for d in cur.description or []]
            rows = [[{"value": v} for v in row] for row in cur.fetchall()]
            results.append({"cols": cols, "rows": rows})
        db.commit()
        return results

    store._pipeline = fake_pipeline
    return store


def _turso():
    store = make_turso_store(sqlite3.connect(":memory:"))
    store.migrate()
    return store


def _both():
    return [("sqlite", _store()), ("turso", _turso())]


# ---- model_prices ----

@test("model price round-trips with every column")
def _():
    for label, s in _both():
        s.upsert_model_price(model="claude-opus-4-6",
                             effective_date="1970-01-01",
                             input_cents=500, output_cents=2500,
                             cache_write_5m_cents=625,
                             cache_write_1h_cents=1000,
                             cache_read_cents=50, source="seed")
        rows = s.get_model_prices()
        assert len(rows) == 1, f"{label}: {rows}"
        r = rows[0]
        assert r["model"] == "claude-opus-4-6", label
        assert r["effective_date"] == "1970-01-01", label
        assert r["input_cents"] == 500.0 and r["output_cents"] == 2500.0, (label, r)
        assert r["cache_write_5m_cents"] == 625.0, (label, r)
        assert r["cache_write_1h_cents"] == 1000.0, (label, r)
        assert r["cache_read_cents"] == 50.0, (label, r)
        assert r["source"] == "seed", label
        assert r["created_at"].endswith("Z") and len(r["created_at"]) == 20, \
            f"{label}: {r['created_at']}"


@test("NULL cache prices stay NULL and fractional prices survive")
def _():
    for label, s in _both():
        s.upsert_model_price(model="claude-haiku-9",
                             effective_date="1970-01-01",
                             input_cents=12.5, output_cents=62.5,
                             source="page")
        r = s.get_model_prices()[0]
        assert r["input_cents"] == 12.5, (label, r)
        assert r["cache_write_5m_cents"] is None, (label, r)
        assert r["cache_write_1h_cents"] is None, (label, r)
        assert r["cache_read_cents"] is None, (label, r)


@test("same model and date replaces the row")
def _():
    for label, s in _both():
        s.upsert_model_price(model="m", effective_date="2026-12-01",
                             input_cents=400, output_cents=2000, source="seed")
        s.upsert_model_price(model="m", effective_date="2026-12-01",
                             input_cents=300, output_cents=1500,
                             cache_read_cents=30, source="page")
        rows = s.get_model_prices()
        assert len(rows) == 1, f"{label}: {rows}"
        assert rows[0]["input_cents"] == 300.0, (label, rows)
        assert rows[0]["cache_read_cents"] == 30.0, (label, rows)
        assert rows[0]["source"] == "page", (label, rows)


@test("two effective dates for one model are both kept, ordered by model then date")
def _():
    for label, s in _both():
        s.upsert_model_price(model="b", effective_date="2026-12-14",
                             input_cents=300, output_cents=1500, source="page")
        s.upsert_model_price(model="b", effective_date="1970-01-01",
                             input_cents=400, output_cents=2000, source="seed")
        s.upsert_model_price(model="a", effective_date="1970-01-01",
                             input_cents=100, output_cents=500, source="seed")
        got = [(r["model"], r["effective_date"]) for r in s.get_model_prices()]
        assert got == [("a", "1970-01-01"), ("b", "1970-01-01"),
                       ("b", "2026-12-14")], f"{label}: {got}"


@test("get_model_prices on an empty table is an empty list")
def _():
    for label, s in _both():
        assert s.get_model_prices() == [], label


# ---- price_checks ----

@test("price check round-trips, with lists decoded")
def _():
    change = {"model": "claude-opus-5-5", "field": "input_cents",
              "old": 400.0, "new": 300.0}
    for label, s in _both():
        s.upsert_price_check(date="2026-12-14",
                             checked_at="2026-12-14T09:31:00Z",
                             outcome="ok", models_seen=12,
                             changes=[change],
                             unpriced=["claude-foo-9"], note="fine")
        rows = s.get_price_checks()
        assert len(rows) == 1, f"{label}: {rows}"
        r = rows[0]
        assert r["date"] == "2026-12-14", label
        assert r["checked_at"] == "2026-12-14T09:31:00Z", label
        assert r["outcome"] == "ok", label
        assert r["models_seen"] == 12 and isinstance(r["models_seen"], int), \
            (label, r["models_seen"])
        assert r["changes"] == [change], (label, r["changes"])
        assert isinstance(r["unpriced"], list), label
        assert r["unpriced"] == ["claude-foo-9"], (label, r["unpriced"])
        assert r["note"] == "fine", label


@test("price check defaults: no lists given come back as empty lists")
def _():
    for label, s in _both():
        s.upsert_price_check(date="2026-12-14",
                             checked_at="2026-12-14T09:31:00Z",
                             outcome="failed", note="HTTP 500")
        r = s.get_price_checks()[0]
        assert r["changes"] == [] and r["unpriced"] == [], (label, r)
        assert r["models_seen"] == 0, (label, r)
        assert r["note"] == "HTTP 500", label


@test("a same-day ok row survives a later refused or failed row")
def _():
    for label, s in _both():
        s.upsert_price_check(date="2026-12-14",
                             checked_at="2026-12-14T09:31:00Z",
                             outcome="ok", models_seen=12)
        for bad in ("refused", "failed"):
            s.upsert_price_check(date="2026-12-14",
                                 checked_at="2026-12-14T12:00:00Z",
                                 outcome=bad, note="later bad run")
        rows = s.get_price_checks()
        assert len(rows) == 1, f"{label}: {rows}"
        r = rows[0]
        assert r["outcome"] == "ok", (label, r)
        assert r["checked_at"] == "2026-12-14T09:31:00Z", (label, r)
        assert r["models_seen"] == 12 and r["note"] is None, (label, r)


@test("a refused or failed row is replaced by a later ok row")
def _():
    for bad in ("refused", "failed"):
        for label, s in _both():
            s.upsert_price_check(date="2026-12-14",
                                 checked_at="2026-12-14T09:31:00Z",
                                 outcome=bad, note="first")
            s.upsert_price_check(date="2026-12-14",
                                 checked_at="2026-12-14T12:00:00Z",
                                 outcome="ok", models_seen=9,
                                 changes=[{"model": "m"}])
            r = s.get_price_checks()[0]
            assert r["outcome"] == "ok", (label, bad, r)
            assert r["models_seen"] == 9, (label, bad, r)
            assert r["changes"] == [{"model": "m"}], (label, bad, r)
            assert r["note"] is None, (label, bad, r)


@test("other same-day transitions replace: ok over ok, failed over refused")
def _():
    for label, s in _both():
        s.upsert_price_check(date="2026-12-14", checked_at="t1",
                             outcome="ok", models_seen=5)
        s.upsert_price_check(date="2026-12-14", checked_at="t2",
                             outcome="ok", models_seen=7)
        r = s.get_price_checks()[0]
        assert r["checked_at"] == "t2" and r["models_seen"] == 7, (label, r)
        s.upsert_price_check(date="2026-12-15", checked_at="t1",
                             outcome="refused", note="a")
        s.upsert_price_check(date="2026-12-15", checked_at="t2",
                             outcome="failed", note="b")
        r = s.get_price_checks(since="2026-12-15")[0]
        assert r["outcome"] == "failed" and r["note"] == "b", (label, r)


@test("get_price_checks is newest first and honours since and limit")
def _():
    for label, s in _both():
        for d in ("2026-12-12", "2026-12-13", "2026-12-14"):
            s.upsert_price_check(date=d, checked_at=d + "T09:30:00Z",
                                 outcome="ok")
        assert [r["date"] for r in s.get_price_checks()] == \
            ["2026-12-14", "2026-12-13", "2026-12-12"], label
        assert [r["date"] for r in s.get_price_checks(since="2026-12-13")] == \
            ["2026-12-14", "2026-12-13"], label
        assert [r["date"] for r in s.get_price_checks(limit=1)] == \
            ["2026-12-14"], label
        assert s.get_price_checks(since="2027-01-01") == [], label


@test("migrate is idempotent and keeps price rows")
def _():
    for label, s in _both():
        s.upsert_model_price(model="m", effective_date="1970-01-01",
                             input_cents=1, output_cents=2, source="seed")
        s.upsert_price_check(date="2026-12-14", checked_at="t", outcome="ok")
        s.migrate()
        assert len(s.get_model_prices()) == 1, label
        assert len(s.get_price_checks()) == 1, label


def main():
    failed = 0
    for name, ok, msg in _results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {msg}" if msg else ""))
        failed += 0 if ok else 1
    print(f"\n{len(_results) - failed}/{len(_results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
