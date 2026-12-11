"""web/price_helper.py: the price table as the Costs page receives it.

Turso is never called: `load_prices` takes the query function, and the fake
hands rows back the way Turso does (numbers as strings).

Run: .venv/bin/python scripts/test_price_helper.py
No pytest. Prints PASS/FAIL per test, exits 1 if any fail.
"""

from __future__ import annotations

import io
import sys
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "web"))

import price_helper  # noqa: E402  (needs the web/ path above)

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


TODAY = date(2026, 12, 11)


def _price(model, eff, inp, out, w5=None, w1=None, rd=None):
    return {"model": model, "effective_date": eff, "input_cents": inp,
            "output_cents": out, "cache_write_5m_cents": w5,
            "cache_write_1h_cents": w1, "cache_read_cents": rd}


def _load(prices, checks):
    def query(sql, args=None):
        if "model_prices" in sql:
            return prices
        if "max(date)" in sql:
            ok = [c["date"] for c in checks if c["outcome"] == "ok"]
            return [{"d": max(ok) if ok else None}]
        return checks[:1]
    return price_helper.load_prices(query=query, today=TODAY)


@test("a seed row: dollars per MTok, no since, cache fallbacks from input")
def _():
    got = _load([_price("claude-haiku-4-5", "1970-01-01", "100.0", "500.0")], [])
    assert got["ok"] is True and got["today"] == "2026-12-11", got
    m = got["models"]["claude-haiku-4-5"]
    assert m == {"input": 1.0, "output": 5.0, "cache_read": 0.1,
                 "cache_write_5m": 1.25, "cache_write_1h": 2.0,
                 "since": None, "previous": None}, m
    assert got["last_ok"] is None and got["last_check"] is None, got


@test("stored cache prices win over the fallback")
def _():
    got = _load([_price("m", "1970-01-01", 10.0, 50.0, 12.5, 20.0, 1.0)], [])
    m = got["models"]["m"]
    assert (m["cache_read"], m["cache_write_5m"], m["cache_write_1h"]) == (
        0.01, 0.125, 0.2), m


@test("a change: the newest row not after today is in force, with what it replaced")
def _():
    rows = [_price("m", "1970-01-01", 300, 1500),
            _price("m", "2026-12-09", 400, 2000),
            _price("m", "2026-12-20", 900, 9000)]
    m = _load(rows, [])["models"]["m"]
    assert m["input"] == 4.0 and m["output"] == 20.0, m
    assert m["since"] == "2026-12-09", m
    assert m["previous"] == {"input": 3.0, "output": 15.0}, m


@test("a row with an unusable price is left out, not shown as zero")
def _():
    got = _load([_price("m", "1970-01-01", None, 5), _price("", "1970-01-01", 1, 5)], [])
    assert got["models"] == {}, got


@test("checks: last_ok is the newest ok row, last_check the newest of any outcome")
def _():
    checks = [{"date": "2026-12-11", "outcome": "refused", "note": "only 3 models"},
              {"date": "2026-12-10", "outcome": "ok", "note": None},
              {"date": "2026-12-09", "outcome": "ok", "note": None}]
    got = _load([], checks)
    assert got["last_ok"] == "2026-12-10", got
    assert got["last_check"] == {"date": "2026-12-11", "outcome": "refused",
                                 "note": "only 3 models"}, got


@test("last_ok has no window: an ok check far behind a run of failures still counts")
def _():
    checks = [{"date": "2026-12-11", "outcome": "failed", "note": "timeout"},
              {"date": "2026-09-01", "outcome": "ok", "note": None}]
    got = _load([], checks)
    assert got["last_ok"] == "2026-09-01", got
    assert got["last_check"]["outcome"] == "failed", got


@test("a failed read is ok None, never an empty table")
def _():
    def boom(sql, args=None):
        raise RuntimeError("turso down")
    with redirect_stdout(io.StringIO()):
        got = price_helper.load_prices(query=boom, today=TODAY)
    assert got == {"ok": None}, got


def main() -> int:
    failed = 0
    for name, ok, msg in _results:
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f"\n     {msg}"))
        failed += not ok
    print(f"{len(_results) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
