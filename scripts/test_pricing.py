"""Tests for pricing.py: the page parser, family slugs, the price book, seeding,
and claude_api.estimate_cost_cents.

The page is the checked-in fixture; no test touches the network. Stores are
in-memory SQLite.

Run: /Users/nico/src/prompt-lab/.venv/bin/python scripts/test_pricing.py
No pytest. Prints PASS/FAIL per test, exits 1 if any fail.
"""

from __future__ import annotations

import io
import sys
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pricing  # noqa: E402
from pricing import (  # noqa: E402
    SEED_PRICES,
    PriceBook,
    PriceParseError,
    family_slug,
    load_price_book,
    parse_pricing_page,
    slug_from_display_name,
)
from store.sqlite_store import SqliteKnowledgeStore  # noqa: E402

FIXTURE = ROOT / "scripts" / "fixtures" / "pricing-page-2026-12-11.md"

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


def _empty_store():
    """A migrated in-memory store with the seed rows removed."""
    s = SqliteKnowledgeStore(db_path=":memory:")
    s.migrate()
    s._conn.execute("DELETE FROM model_prices")
    s._conn.commit()
    return s


def _row(model, effective_date, input_cents, output_cents, *, w5=None,
         w1=None, read=None, source="page"):
    return {"model": model, "effective_date": effective_date,
            "input_cents": input_cents, "output_cents": output_cents,
            "cache_write_5m_cents": w5, "cache_write_1h_cents": w1,
            "cache_read_cents": read, "source": source}


def _close(a, b):
    return a is not None and abs(a - b) < 1e-9


def _prices(entry):
    return (entry["input_cents"], entry["output_cents"],
            entry["cache_write_5m_cents"], entry["cache_write_1h_cents"],
            entry["cache_read_cents"])


TABLE_HEADER = ("| Model | Base input tokens | 5m cache writes | 1h cache writes "
                "| Cache hits and refreshes | Output tokens |\n"
                "| :---- | :---- | :---- | :---- | :---- | :---- |\n")


# ---- parse_pricing_page ----

@test("the fixture parses to at least 20 models")
def _():
    prices = parse_pricing_page(FIXTURE.read_text())
    assert len(prices) >= 20, f"{len(prices)}: {sorted(prices)}"
    for slug, entry in prices.items():
        assert set(entry) == {"input_cents", "output_cents",
                              "cache_write_5m_cents", "cache_write_1h_cents",
                              "cache_read_cents"}, (slug, entry)


@test("fixture spot checks: Opus 5.5, Opus 4.1, Haiku 5.5 (first row wins), Sonnet 5")
def _():
    prices = parse_pricing_page(FIXTURE.read_text())
    expect = {
        "claude-opus-5-5": (400, 2000, 500, 800, 20),
        "claude-opus-4-1": (1500, 7500, 1875, 3000, 150),
        "claude-haiku-5-5": (10, 50, 12.5, 20, 1),
    }
    for slug, want in expect.items():
        got = _prices(prices[slug])
        assert all(_close(g, w) for g, w in zip(got, want)), (slug, got, want)
    # Footnote markers on Sonnet 5's input and output cells are ignored.
    s5 = prices["claude-sonnet-5"]
    assert _close(s5["input_cents"], 200) and _close(s5["output_cents"], 1000), s5


@test("fixture: model cells with a parenthetical are cut at ' ('")
def _():
    prices = parse_pricing_page(FIXTURE.read_text())
    assert "claude-mythos-5-2" in prices, sorted(prices)
    assert "claude-sonnet-4" in prices, sorted(prices)
    assert not any("(" in k or " " in k for k in prices), sorted(prices)


@test("a page with no price table raises PriceParseError")
def _():
    text = "# Pricing\n\n| Model | Input | Output |\n| --- | --- | --- |\n| A | $1 / MTok | $2 / MTok |\n"
    try:
        parse_pricing_page(text)
    except PriceParseError as e:
        assert "Base input tokens" in str(e), str(e)
    else:
        raise AssertionError("no PriceParseError")


@test("a price table missing the Output tokens column raises, naming it")
def _():
    text = ("| Model | Base input tokens | 5m cache writes |\n"
            "| --- | --- | --- |\n"
            "| Claude Opus 9 | $1 / MTok | $1.25 / MTok |\n")
    try:
        parse_pricing_page(text)
    except PriceParseError as e:
        assert "Output tokens" in str(e), str(e)
    else:
        raise AssertionError("no PriceParseError")


@test("an unreadable input price raises, naming the model")
def _():
    text = TABLE_HEADER + "| Claude Opus 9 | call us | $1 / MTok | $2 / MTok | $0.1 / MTok | $5 / MTok |\n"
    try:
        parse_pricing_page(text)
    except PriceParseError as e:
        assert "claude-opus-9" in str(e) or "Claude Opus 9" in str(e), str(e)
    else:
        raise AssertionError("no PriceParseError")


@test("columns are found by header text, not position")
def _():
    text = ("| Output tokens | Model | Cache hits and refreshes | Base input tokens |\n"
            "| --- | --- | --- | --- |\n"
            "| $25 / MTok | Claude Opus 9 | $0.50 / MTok | $5 / MTok |\n")
    p = parse_pricing_page(text)["claude-opus-9"]
    assert _close(p["input_cents"], 500) and _close(p["output_cents"], 2500), p
    assert _close(p["cache_read_cents"], 50), p
    # Absent cache columns are not known, so NULL.
    assert p["cache_write_5m_cents"] is None and p["cache_write_1h_cents"] is None, p


# ---- slugs ----

@test("slug_from_display_name lowercases and dashes spaces and dots")
def _():
    assert slug_from_display_name("Claude Opus 4.6") == "claude-opus-4-6"
    assert slug_from_display_name("  Claude Haiku 5.5 ") == "claude-haiku-5-5"


@test("family_slug strips a dated suffix, -latest, and leaves plain ids alone")
def _():
    assert family_slug("claude-haiku-4-5-20251001") == "claude-haiku-4-5"
    assert family_slug("claude-sonnet-4-20250514") == "claude-sonnet-4"
    assert family_slug("claude-3-7-sonnet-latest") == "claude-3-7-sonnet"
    assert family_slug("claude-opus-4-6") == "claude-opus-4-6"
    assert family_slug("Claude-Opus-5-5") == "claude-opus-5-5"
    # Only one suffix, and only eight digits.
    assert family_slug("claude-x-2025101") == "claude-x-2025101"


# ---- PriceBook ----

@test("price_for picks the row in force, and None before the first row")
def _():
    book = PriceBook([
        _row("claude-opus-5-5", "2026-01-01", 500, 2500),
        _row("claude-opus-5-5", "2026-12-14", 300, 1500),
    ])
    assert book.price_for("claude-opus-5-5", "2025-12-31") is None
    assert book.price_for("claude-opus-5-5", "2026-01-01")["input_cents"] == 500
    assert book.price_for("claude-opus-5-5", "2026-12-13")["input_cents"] == 500
    assert book.price_for("claude-opus-5-5", "2026-12-14")["input_cents"] == 300
    assert book.price_for("claude-opus-5-5", date(2027, 3, 1))["input_cents"] == 300
    # No date means today on the lab's clock.
    today = pricing._lab_today()
    assert book.price_for("claude-opus-5-5") == book.price_for("claude-opus-5-5", today)
    assert book.price_for("claude-opus-5-5") is not None
    # A dated id resolves through its family slug.
    assert book.price_for("claude-opus-5-5-20261101", "2026-06-01")["input_cents"] == 500


@test("cost_usd prices each token kind at its own real cache price")
def _():
    book = PriceBook([_row("claude-opus-5-5", "1970-01-01", 400, 2000,
                           w5=500, w1=800, read=20)])
    pricing._warned_unpriced.clear()
    usd = book.cost_usd("claude-opus-5-5", "2026-12-11",
                        input_tokens=1_000_000, cache_read_tokens=2_000_000,
                        cache_write_5m_tokens=3_000_000,
                        cache_write_1h_tokens=4_000_000,
                        output_tokens=5_000_000)
    # cents: 400 + 2*20 + 3*500 + 4*800 + 5*2000 = 15140
    assert _close(usd, 151.40), usd


@test("cost_usd with NULL cache prices uses multipliers of input")
def _():
    book = PriceBook([_row("claude-opus-4-6", "1970-01-01", 500, 2500)])
    usd = book.cost_usd("claude-opus-4-6", "2026-12-11",
                        input_tokens=1_000_000, cache_read_tokens=1_000_000,
                        cache_write_5m_tokens=1_000_000,
                        cache_write_1h_tokens=1_000_000,
                        output_tokens=1_000_000)
    # cents: 500 + 50 (0.1x) + 625 (1.25x) + 1000 (2x) + 2500 = 4675
    assert _close(usd, 46.75), usd


@test("prices that arrive as strings (Turso) are read as numbers")
def _():
    book = PriceBook([_row("claude-opus-4-6", "1970-01-01", "500", "2500",
                           read="50")])
    usd = book.cost_usd("claude-opus-4-6", "2026-12-11", input_tokens=1_000_000,
                        cache_read_tokens=1_000_000, cache_write_5m_tokens=0,
                        cache_write_1h_tokens=0, output_tokens=1_000_000)
    assert _close(usd, 30.50), usd


@test("an unpriced model costs 0.0 and warns once")
def _():
    book = PriceBook([_row("claude-opus-4-6", "1970-01-01", 500, 2500)])
    pricing._warned_unpriced.clear()
    buf = io.StringIO()
    kw = dict(input_tokens=1_000_000, cache_read_tokens=0,
              cache_write_5m_tokens=0, cache_write_1h_tokens=0,
              output_tokens=1_000_000)
    with redirect_stderr(buf):
        a = book.cost_usd("claude-mystery-99", "2026-12-11", **kw)
        b = book.cost_usd("claude-mystery-99", "2026-12-12", **kw)
    assert a == 0.0 and b == 0.0, (a, b)
    assert buf.getvalue().count("claude-mystery-99") == 1, buf.getvalue()
    assert not book.has_price("claude-mystery-99")
    assert book.has_price("claude-opus-4-6-20260101")


@test("an empty model id costs 0.0 without a warning")
def _():
    book = PriceBook([])
    buf = io.StringIO()
    with redirect_stderr(buf):
        for m in ("", None):
            assert book.cost_usd(m, "2026-12-11", input_tokens=1, cache_read_tokens=0,
                                 cache_write_5m_tokens=0, cache_write_1h_tokens=0,
                                 output_tokens=1) == 0.0
    assert buf.getvalue() == "", buf.getvalue()


@test("claude-sonnet-4-20250514 resolves to claude-sonnet-4 only; never to 4-6")
def _():
    kw = dict(input_tokens=1_000_000, cache_read_tokens=0,
              cache_write_5m_tokens=0, cache_write_1h_tokens=0,
              output_tokens=0)
    only_46 = PriceBook([_row("claude-sonnet-4-6", "1970-01-01", 300, 1500)])
    assert only_46.price_for("claude-sonnet-4-20250514", "2026-12-11") is None
    pricing._warned_unpriced.clear()
    with redirect_stderr(io.StringIO()):
        assert only_46.cost_usd("claude-sonnet-4-20250514", "2026-12-11", **kw) == 0.0
    both = PriceBook([_row("claude-sonnet-4-6", "1970-01-01", 300, 1500),
                      _row("claude-sonnet-4", "1970-01-01", 777, 1500)])
    assert _close(both.cost_usd("claude-sonnet-4-20250514", "2026-12-11", **kw), 7.77)


# ---- seeding and load_price_book ----

@test("a fresh store is seeded with SEED_PRICES at 1970-01-01, source seed")
def _():
    s = SqliteKnowledgeStore(db_path=":memory:")
    s.migrate()
    rows = s.get_model_prices()
    assert {r["model"] for r in rows} == set(SEED_PRICES), [r["model"] for r in rows]
    for r in rows:
        assert r["effective_date"] == "1970-01-01" and r["source"] == "seed", r
        seed = SEED_PRICES[r["model"]]
        assert r["input_cents"] == seed["input_cents"], r
        assert r["output_cents"] == seed["output_cents"], r
        assert r["cache_read_cents"] is None, r


@test("migrating twice does not duplicate the seed")
def _():
    s = SqliteKnowledgeStore(db_path=":memory:")
    s.migrate()
    n = len(s.get_model_prices())
    s.migrate()
    assert len(s.get_model_prices()) == n, (n, len(s.get_model_prices()))


@test("a non-empty table is not re-seeded")
def _():
    s = _empty_store()
    s.upsert_model_price(model="claude-opus-9", effective_date="1970-01-01",
                         input_cents=1, output_cents=2, source="page")
    s.migrate()
    assert [r["model"] for r in s.get_model_prices()] == ["claude-opus-9"]


@test("SEED_PRICES keeps today's prices, keyed by family slug")
def _():
    assert SEED_PRICES["claude-haiku-4-5"] == {"input_cents": 100, "output_cents": 500}
    assert SEED_PRICES["claude-sonnet-4-6"] == {"input_cents": 300, "output_cents": 1500}
    assert SEED_PRICES["claude-opus-4-6"] == {"input_cents": 500, "output_cents": 2500}
    assert SEED_PRICES["claude-opus-4-7"] == {"input_cents": 500, "output_cents": 2500}
    assert SEED_PRICES["claude-opus-5-5"] == {"input_cents": 400, "output_cents": 2000}
    assert SEED_PRICES["claude-sonnet-5-5"] == {"input_cents": 200, "output_cents": 1000}
    assert SEED_PRICES["claude-opus-4"] == {"input_cents": 1500, "output_cents": 7500}
    assert SEED_PRICES["claude-opus-4-1"] == {"input_cents": 1500, "output_cents": 7500}
    assert len(SEED_PRICES) == 8, sorted(SEED_PRICES)
    for slug in SEED_PRICES:
        assert family_slug(slug) == slug, slug


@test("load_price_book reads the given store")
def _():
    s = _empty_store()
    s.upsert_model_price(model="claude-opus-9", effective_date="1970-01-01",
                         input_cents=100, output_cents=200, source="page")
    book = load_price_book(s)
    assert book.has_price("claude-opus-9")
    assert not book.has_price("claude-opus-4-6")


# ---- claude_api.estimate_cost_cents ----

@test("importing claude_api does not load prices; PRICING is gone")
def _():
    import claude_api
    assert not hasattr(claude_api, "PRICING")
    # Model id constants stay.
    assert claude_api.SONNET == "claude-sonnet-4-6"
    assert claude_api.OPUS == "claude-opus-4-6"


@test("estimate_cost_cents uses the price book; unknown model is 0.0 and warns once")
def _():
    import claude_api
    saved = claude_api._price_book
    try:
        claude_api._price_book = PriceBook([
            _row("claude-sonnet-4-6", "1970-01-01", 300, 1500)])
        assert _close(claude_api.estimate_cost_cents(
            "claude-sonnet-4-6", 1_000_000, 1_000_000), 1800.0)
        pricing._warned_unpriced.clear()
        buf = io.StringIO()
        with redirect_stderr(buf):
            a = claude_api.estimate_cost_cents("claude-mystery-99", 1_000_000, 1)
            b = claude_api.estimate_cost_cents("claude-mystery-99", 1_000_000, 1)
        assert a == 0.0 and b == 0.0, (a, b)
        assert buf.getvalue().count("claude-mystery-99") == 1, buf.getvalue()
    finally:
        claude_api._price_book = saved


@test("estimate_cost_cents falls back to the seed when the store cannot be read")
def _():
    import claude_api
    saved_book, saved_loader = claude_api._price_book, pricing.load_price_book
    try:
        claude_api._price_book = None

        def broken(store=None):
            raise RuntimeError("no database here")
        pricing.load_price_book = broken
        buf = io.StringIO()
        with redirect_stderr(buf):
            cents = claude_api.estimate_cost_cents("claude-opus-5-5", 1_000_000, 1_000_000)
        assert _close(cents, 2400.0), cents
        assert "seed" in buf.getvalue(), buf.getvalue()
    finally:
        claude_api._price_book, pricing.load_price_book = saved_book, saved_loader


def main():
    failed = 0
    for name, ok, msg in _results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {msg}" if msg else ""))
        failed += 0 if ok else 1
    print(f"\n{len(_results) - failed}/{len(_results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
