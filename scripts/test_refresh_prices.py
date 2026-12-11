"""Tests for refresh_prices.py: the nightly pricing-page check.

Run: .venv/bin/python scripts/test_refresh_prices.py

Self-contained: every store is in-memory SQLite and passed in explicitly, the
page is the checked-in fixture, and nothing touches the network. Prints
PASS/FAIL per test. Exits 0 if all pass, 1 if any fail.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import io  # noqa: E402
from contextlib import redirect_stderr, redirect_stdout  # noqa: E402

import refresh_prices as rp  # noqa: E402
from pricing import SEED_EFFECTIVE_DATE, SEED_PRICES, parse_pricing_page  # noqa: E402
from store.sqlite_store import SqliteKnowledgeStore  # noqa: E402

FIXTURE = ROOT / "scripts" / "fixtures" / "pricing-page-2026-12-11.md"
PAGE = FIXTURE.read_text()
TODAY = "2026-12-11"


def make_store() -> SqliteKnowledgeStore:
    s = SqliteKnowledgeStore(db_path=":memory:")
    s.migrate()  # seeds the eight SEED_PRICES rows at 1970-01-01
    return s


def quiet(fn, *args, **kwargs):
    """Run fn with its summary printing swallowed; return (result, stdout)."""
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        result = fn(*args, **kwargs)
    return result, out.getvalue()


def check(store, text=PAGE, today=TODAY, dry_run=False):
    code, _ = quiet(rp.run_check, store, text, today, dry_run=dry_run)
    return code


def prices(store) -> dict:
    return {(r["model"], r["effective_date"]): r for r in store.get_model_prices()}


def only_check(store) -> dict:
    rows = store.get_price_checks()
    assert len(rows) == 1, rows
    return rows[0]


def page_with(slug_display: str, *, input_price: str | None = None,
              output_price: str | None = None) -> str:
    """The fixture with one model's base input and/or output price replaced.

    Only the first matching row, which is in the price table; later tables on
    the page list the same models with other columns.
    """
    lines = []
    done = False
    for line in PAGE.splitlines():
        if not done and line.startswith(f"| {slug_display} "):
            done = True
            cells = line.split("|")
            # cells[0] is the empty text before the first pipe.
            if input_price is not None:
                cells[2] = f" {input_price} / MTok "
            if output_price is not None:
                cells[6] = f" {output_price} / MTok "
            line = "|".join(cells)
        lines.append(line)
    return "\n".join(lines)


_results: list[tuple[str, bool, str]] = []


def test(name: str):
    def deco(fn):
        try:
            fn()
        except AssertionError as e:
            _results.append((name, False, str(e) or "assertion failed"))
            return fn
        except Exception as e:  # noqa: BLE001
            _results.append((name, False, f"{type(e).__name__}: {e}"))
            return fn
        _results.append((name, True, ""))
        return fn
    return deco


# === The fixture against a seeded store ===

@test("fixture on a seeded store: ok, no changes, exit 0")
def _():
    s = make_store()
    assert check(s) == 0
    row = only_check(s)
    assert row["date"] == TODAY, row
    assert row["outcome"] == "ok", row
    assert row["changes"] == [], row["changes"]
    assert row["models_seen"] == len(parse_pricing_page(PAGE)), row
    assert row["checked_at"].endswith("Z"), row["checked_at"]


@test("fixture on a seeded store: cache prices filled on the seed rows")
def _():
    s = make_store()
    check(s)
    p = prices(s)
    for slug in SEED_PRICES:
        row = p[(slug, SEED_EFFECTIVE_DATE)]
        assert row["source"] == "page", row
        for f in ("cache_write_5m_cents", "cache_write_1h_cents", "cache_read_cents"):
            assert row[f] is not None, (slug, f, row)
    opus = p[("claude-opus-5-5", SEED_EFFECTIVE_DATE)]
    assert opus["cache_write_5m_cents"] == 500.0, opus
    assert opus["cache_write_1h_cents"] == 800.0, opus
    assert opus["cache_read_cents"] == 20.0, opus
    # Filling is not a change, so no row is dated today.
    assert not any(d == TODAY for (_, d) in p), sorted(p)


@test("fixture on a seeded store: new models inserted at 1970-01-01, source page")
def _():
    s = make_store()
    check(s)
    p = prices(s)
    parsed = parse_pricing_page(PAGE)
    assert {m for (m, _) in p} == set(parsed), sorted({m for (m, _) in p})
    assert len(p) == len(parsed), "every model should have exactly one row"
    fable = p[("claude-fable-5-2", SEED_EFFECTIVE_DATE)]
    assert fable["source"] == "page", fable
    assert fable["input_cents"] == 800.0 and fable["output_cents"] == 4000.0, fable


@test("a second run is a no-op with the same result")
def _():
    s = make_store()
    check(s)
    before = {k: {f: v for f, v in r.items() if f != "created_at"}
              for k, r in prices(s).items()}
    assert check(s) == 0
    after = {k: {f: v for f, v in r.items() if f != "created_at"}
             for k, r in prices(s).items()}
    assert before == after
    row = only_check(s)
    assert row["outcome"] == "ok" and row["changes"] == [], row


# === A moved price ===

@test("a moved price writes a row dated today and keeps the old row")
def _():
    s = make_store()
    check(s, today="2026-12-10")
    # Opus 5.5 input $4 -> $3 (within the factor-of-3 guard).
    assert check(s, page_with("Claude Opus 5.5", input_price="$3")) == 0
    p = prices(s)
    old = p[("claude-opus-5-5", SEED_EFFECTIVE_DATE)]
    new = p[("claude-opus-5-5", TODAY)]
    assert old["input_cents"] == 400.0, old
    assert new["input_cents"] == 300.0, new
    assert new["output_cents"] == 2000.0, new
    assert new["cache_read_cents"] == 20.0, new
    assert new["source"] == "page", new
    row = s.get_price_checks()[0]
    assert row["date"] == TODAY and row["outcome"] == "ok", row
    assert row["changes"] == [{"model": "claude-opus-5-5", "field": "input_cents",
                               "old": 400.0, "new": 300.0}], row["changes"]


@test("one change entry per field that moved")
def _():
    s = make_store()
    check(s, today="2026-12-10")
    text = page_with("Claude Opus 5.5", input_price="$3")
    moved = text.replace("| $8 / MTok | $0.20 / MTok<sup>2</sup> | $20 / MTok |",
                         "| $8 / MTok | $0.30 / MTok<sup>2</sup> | $20 / MTok |", 1)
    assert moved != text, "fixture row for Opus 5.5 not found"
    text = moved
    assert check(s, text) == 0
    changes = s.get_price_checks()[0]["changes"]
    fields = sorted(c["field"] for c in changes if c["model"] == "claude-opus-5-5")
    assert fields == ["cache_read_cents", "input_cents"], changes


# === Guards ===

def _assert_refused(s, text, reason_fragment):
    before = s.get_model_prices()
    assert check(s, text) == 1
    assert s.get_model_prices() == before, "a refused check changed model_prices"
    row = only_check(s)
    assert row["outcome"] == "refused", row
    assert reason_fragment in (row["note"] or ""), row["note"]


@test("guard: fewer than 8 models is refused")
def _():
    s = make_store()
    head = []
    kept = 0
    in_table = False
    for line in PAGE.splitlines():
        if line.startswith("| Claude "):
            in_table = True
            kept += 1
            if kept > 7:
                continue
        elif in_table and not line.startswith("|"):
            in_table = False
        head.append(line)
    text = "\n".join(head)
    assert len(parse_pricing_page(text)) == 7
    _assert_refused(s, text, "7 models")


@test("guard: a zero price is refused")
def _():
    _assert_refused(make_store(), page_with("Claude Opus 5.5", input_price="$0"),
                    "claude-opus-5-5")


@test("guard: a move beyond a factor of 3 is refused, either direction")
def _():
    _assert_refused(make_store(), page_with("Claude Opus 5.5", input_price="$1"),
                    "factor of 3")
    _assert_refused(make_store(), page_with("Claude Opus 5.5", input_price="$13"),
                    "factor of 3")


@test("guard: a move beyond a factor of 3 on output_cents is refused")
def _():
    # Opus 5.5 output $20 -> $70 (3.5x).
    _assert_refused(make_store(), page_with("Claude Opus 5.5", output_price="$70"),
                    "claude-opus-5-5 output_cents")


@test("guard: a factor refusal's note names --allow-large-move")
def _():
    s = make_store()
    check(s, page_with("Claude Opus 5.5", input_price="$1"))
    assert only_check(s)["note"].endswith("--allow-large-move"), only_check(s)["note"]


@test("--allow-large-move: a 4x move applies and records its changes")
def _():
    s = make_store()
    code, _ = quiet(rp.run_check, s, page_with("Claude Opus 5.5", input_price="$1"),
                    TODAY, allow_large_move=True)
    assert code == 0
    row = only_check(s)
    assert row["outcome"] == "ok", row
    assert row["changes"] == [{"model": "claude-opus-5-5", "field": "input_cents",
                               "old": 400.0, "new": 100.0}], row["changes"]
    assert prices(s)[("claude-opus-5-5", TODAY)]["input_cents"] == 100.0


@test("--allow-large-move: the count and zero-price guards still refuse")
def _():
    s = make_store()
    code, _ = quiet(rp.run_check, s, page_with("Claude Opus 5.5", input_price="$0"),
                    TODAY, allow_large_move=True)
    assert code == 1 and only_check(s)["outcome"] == "refused"
    s = make_store()
    short = "\n".join(line for line in PAGE.splitlines()
                      if not line.startswith(("| Claude Opus", "| Claude Sonnet",
                                                "| Claude Haiku")))
    assert len(parse_pricing_page(short)) < 8
    code, _ = quiet(rp.run_check, s, short, TODAY, allow_large_move=True)
    assert code == 1 and only_check(s)["outcome"] == "refused"


@test("main passes --allow-large-move through")
def _():
    s = make_store()
    f = Path(rp.__file__).parent / "scripts" / "fixtures" / "pricing-page-2026-12-11.md"
    code, _ = quiet(rp.main, ["--file", str(f), "--allow-large-move"], store=s)
    assert code == 0
    assert s.get_price_checks()[0]["outcome"] == "ok"


@test("a moved price run twice the same day keeps its changes and one row dated today")
def _():
    s = make_store()
    text = page_with("Claude Opus 5.5", input_price="$3")
    assert check(s, text) == 0
    assert check(s, text) == 0
    row = only_check(s)
    assert row["changes"] == [{"model": "claude-opus-5-5", "field": "input_cents",
                               "old": 400.0, "new": 300.0}], row["changes"]
    today_rows = [k for k in prices(s) if k[1] == TODAY]
    assert today_rows == [("claude-opus-5-5", TODAY)], today_rows
    assert prices(s)[("claude-opus-5-5", SEED_EFFECTIVE_DATE)]["input_cents"] == 400.0


@test("a plain rerun after a hand-applied 4x move refuses but keeps the ok row")
def _():
    s = make_store()
    text = page_with("Claude Opus 5.5", input_price="$1")
    quiet(rp.run_check, s, text, TODAY, allow_large_move=True)
    # The guard still compares with yesterday, so the plain rerun refuses; the
    # day's ok row (with its changes) survives the refusal.
    assert check(s, text) == 1
    row = only_check(s)
    assert row["outcome"] == "ok" and len(row["changes"]) == 1, row


@test("a price that moves and moves back the same day is reset, with no change")
def _():
    s = make_store()
    check(s, page_with("Claude Opus 5.5", input_price="$3"))
    assert check(s) == 0
    row = only_check(s)
    assert row["changes"] == [], row["changes"]
    assert prices(s)[("claude-opus-5-5", TODAY)]["input_cents"] == 400.0


@test("insert and fill branches are no-ops on a same-day rerun")
def _():
    s = make_store()
    check(s)
    writes, changes = rp.plan_refresh(parse_pricing_page(PAGE),
                                      s.get_model_prices(), TODAY)
    assert writes == [] and changes == [], (writes, changes)


@test("guard: exactly a factor of 3 is allowed")
def _():
    s = make_store()
    assert check(s, page_with("Claude Opus 5.5", input_price="$12")) == 0


@test("a parse error writes failed, changes nothing, exits 1")
def _():
    s = make_store()
    before = s.get_model_prices()
    assert check(s, "# Pricing\n\nNo table here.\n") == 1
    assert s.get_model_prices() == before
    row = only_check(s)
    assert row["outcome"] == "failed", row
    assert "no price table" in row["note"], row["note"]


@test("a later refused check does not erase the day's ok row")
def _():
    s = make_store()
    check(s)
    check(s, page_with("Claude Opus 5.5", input_price="$0"))
    assert only_check(s)["outcome"] == "ok"


# === unpriced ===

def _usage(s, date, model):
    s.upsert_api_usage(date=date, workspace_id="ws", project="p", model=model,
                       input_tokens=1, cached_input_tokens=0,
                       cache_creation_tokens=0, output_tokens=1,
                       cost_computed_usd=0.0)


@test("unpriced lists a 30-day api_usage model with no row, skips unknown and empty")
def _():
    s = make_store()
    _usage(s, "2026-12-01", "claude-foo-9-20261101")
    _usage(s, "2026-12-01", "claude-haiku-4-5-20251001")  # priced
    _usage(s, "2026-12-01", "unknown")
    _usage(s, "2026-12-01", "")
    _usage(s, "2026-11-12", "claude-edge-1")  # 30th day back, today counted
    _usage(s, "2026-11-11", "claude-old-1")  # 31 days back: outside
    assert check(s) == 0
    assert only_check(s)["unpriced"] == ["claude-edge-1", "claude-foo-9-20261101"]


@test("unpriced counts models inserted by this same check as priced")
def _():
    s = make_store()
    _usage(s, "2026-12-05", "claude-fable-5-2")  # not seeded; on the page
    check(s)
    assert only_check(s)["unpriced"] == []


# === --dry-run and main() ===

@test("--dry-run writes nothing and says what it would do")
def _():
    s = make_store()
    before = s.get_model_prices()
    code, out = quiet(rp.run_check, s, page_with("Claude Opus 5.5", input_price="$3"),
                      TODAY, dry_run=True)
    assert code == 0
    assert s.get_model_prices() == before
    assert s.get_price_checks() == []
    assert "dry run" in out.lower(), out
    assert "claude-opus-5-5" in out, out


@test("--dry-run on a refused page writes nothing and still exits 1")
def _():
    s = make_store()
    code, _ = quiet(rp.run_check, s, page_with("Claude Opus 5.5", input_price="$0"),
                    TODAY, dry_run=True)
    assert code == 1
    assert s.get_price_checks() == []


@test("main --dry-run --file reads the fixture and uses the store it is given")
def _():
    s = make_store()
    before = s.get_model_prices()
    code, out = quiet(rp.main, ["--dry-run", "--file", str(FIXTURE)], store=s)
    assert code == 0, out
    assert s.get_model_prices() == before
    assert s.get_price_checks() == []


@test("main: a fetch error writes failed and exits 1")
def _():
    s = make_store()

    def boom(url=rp.PRICING_URL):
        raise OSError("network unreachable")

    saved = rp.fetch_page
    rp.fetch_page = boom
    try:
        code, _ = quiet(rp.main, [], store=s)
    finally:
        rp.fetch_page = saved
    assert code == 1
    row = only_check(s)
    assert row["outcome"] == "failed", row
    assert "network unreachable" in row["note"], row["note"]


@test("main: an unknown argument runs nothing")
def _():
    s = make_store()
    code, _ = quiet(rp.main, ["--help-me"], store=s)
    assert code == 2
    assert s.get_price_checks() == []


# === plan_refresh is pure ===

@test("plan_refresh: a model in the table and absent from the page is left alone")
def _():
    s = make_store()
    s.upsert_model_price(model="claude-gone-1", effective_date=SEED_EFFECTIVE_DATE,
                         input_cents=100, output_cents=500, source="seed")
    writes, changes = rp.plan_refresh(parse_pricing_page(PAGE),
                                      s.get_model_prices(), TODAY)
    assert not any(w["model"] == "claude-gone-1" for w in writes), writes
    assert changes == []


# === Runner ===

def main() -> int:
    print(f"Running {len(_results)} tests...\n")
    failures = 0
    for name, ok, err in _results:
        mark = "PASS" if ok else "FAIL"
        line = f"  [{mark}] {name}"
        if not ok:
            line += f"\n         {err}"
            failures += 1
        print(line)
    print()
    if failures:
        print(f"{failures} of {len(_results)} tests failed")
        return 1
    print(f"All {len(_results)} tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
