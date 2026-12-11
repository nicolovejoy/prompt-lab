#!/usr/bin/env python3
"""Check Anthropic's pricing page and keep `model_prices` in step with it.

Runs as the nightly's first stage, so that night's cost pull already prices
with whatever the page says. One run writes one `price_checks` row for the
Pacific lab day:

- `failed`: the page could not be fetched or parsed. Exit 1.
- `refused`: the page parsed but looked wrong (too few models, a price not
  above zero, or a known model moving by more than a factor of 3). No price is
  changed. Exit 1.
- `ok`: prices applied. A new model is inserted at 1970-01-01 so it prices all
  history; an unchanged model with no stored cache prices gets them filled in;
  a moved price gets a new row dated today, and the old row stays to price the
  days before. Exit 0.

usage: refresh_prices.py [--dry-run] [--file PATH] [--allow-large-move]

  --dry-run           do everything except write; print what would be written
  --file PATH         read the page from a file in place of the network
  --allow-large-move  skip only the factor-of-3 guard, for a human who has
                      read a refusal and confirmed the move on the page; the
                      nightly never passes it
"""

from __future__ import annotations

import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from pricing import (
    PRICE_FIELDS,
    SEED_EFFECTIVE_DATE,
    PriceBook,
    PriceParseError,
    parse_pricing_page,
)

PRICING_URL = "https://platform.claude.com/docs/en/about-claude/pricing.md"
USER_AGENT = "prompt-lab-price-check"
FETCH_TIMEOUT_S = 30

LAB_TZ = ZoneInfo("America/Los_Angeles")

# Guards against a page that parsed but is not the price table we think it
# is. The live page lists about twenty models; eight is the seed's size, so
# fewer means the table was truncated or a different table matched.
MIN_MODELS = 8
# Anthropic has cut prices by about a factor of 3 between generations, never
# more in one step. A bigger move is far likelier a parse slip (a cache column
# read as input, a missing decimal point) than a real price.
MAX_FACTOR = 3.0

UNPRICED_WINDOW_DAYS = 30

USAGE = __doc__[__doc__.index("usage:"):]


def lab_today() -> str:
    return datetime.now(LAB_TZ).date().isoformat()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_page(url: str = PRICING_URL) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    # The timeout is per socket operation, so it bounds a stalled read without
    # counting time the laptop spends asleep (the stage's own timeout is
    # monotonic too).
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
        return resp.read().decode("utf-8")


def _same(a: float, b: float) -> bool:
    return abs(float(a) - float(b)) < 1e-9


def _day_before(today: str) -> str:
    return (date.fromisoformat(today) - timedelta(days=1)).isoformat()


def check_guards(parsed: dict, current_rows: list[dict], today: str, *,
                 allow_large_move: bool = False) -> str | None:
    """The reason to refuse this page, or None when it looks sane.

    The factor guard compares with the price in force the day before, the
    same baseline plan_refresh uses, so a same-day rerun judges the same move.
    """
    if len(parsed) < MIN_MODELS:
        return (f"only {len(parsed)} models parsed (need at least {MIN_MODELS}); "
                "the page's table looks truncated or a different table matched")
    for slug, new in parsed.items():
        for field in ("input_cents", "output_cents"):
            if not new[field] > 0:
                return f"{slug} {field} is {new[field]}, not greater than 0"
    if allow_large_move:
        return None
    book = PriceBook(current_rows)
    baseline = _day_before(today)
    for slug, new in parsed.items():
        old = book.price_for(slug, baseline)
        if old is None:
            continue
        for field in ("input_cents", "output_cents"):
            before, after = old[field], new[field]
            if before > 0 and (after / before > MAX_FACTOR
                               or before / after > MAX_FACTOR):
                return (f"{slug} {field} would move {before:g} -> {after:g} "
                        f"cents/MTok, more than a factor of {MAX_FACTOR:g}; "
                        "if the move is real, rerun by hand with "
                        "--allow-large-move")
    return None


def plan_refresh(parsed: dict, current_rows: list[dict],
                 today: str) -> tuple[list[dict], list[dict]]:
    """The rows to upsert and the price changes.

    Changes are measured against the price in force the day BEFORE today, not
    today: a second run on the same day (a manual rerun, a catch-up wake) then
    finds the same move, rewrites the same row dated today and records the
    same changes. Measured against today, the rerun would see its own new row,
    find nothing, and its ok row would erase the day's only record of the move.

    Pure: reads nothing and writes nothing. Each write is a full
    `upsert_model_price` keyword set. A model in the table and absent from the
    page gets no write, since a page that drops a retired model says nothing
    about what it used to cost.
    """
    book = PriceBook(current_rows)
    baseline = _day_before(today)
    today_rows = {r["model"]: r for r in _float_rows(current_rows)
                  if r["effective_date"] == today}
    writes: list[dict] = []
    changes: list[dict] = []
    for slug, new in parsed.items():
        old = book.price_for(slug, baseline)
        if old is None and slug not in today_rows:
            writes.append({"model": slug, "effective_date": SEED_EFFECTIVE_DATE,
                           **new, "source": "page"})
            continue
        # A cache price the page leaves out (None) is not a move: the page
        # said nothing, and the stored price or the multiplier still holds.
        moved = [] if old is None else [
            f for f in PRICE_FIELDS
            if old.get(f) is not None and new.get(f) is not None
            and not _same(old[f], new[f])]
        if moved:
            writes.append({"model": slug, "effective_date": today, **new,
                           "source": "page"})
            changes.extend({"model": slug, "field": f, "old": float(old[f]),
                            "new": float(new[f])} for f in moved)
            continue
        if slug in today_rows:
            # A row dated today that the page no longer supports (the price
            # moved and moved back the same day, or no earlier row exists):
            # bring it to the page's prices. There is no move to record.
            row = today_rows[slug]
            if any(new.get(f) is not None and (row.get(f) is None
                                               or not _same(row[f], new[f]))
                   for f in PRICE_FIELDS):
                writes.append({"model": slug, "effective_date": today, **new,
                               "source": "page"})
            continue
        fill = {f: new[f] for f in PRICE_FIELDS
                if old.get(f) is None and new.get(f) is not None}
        if fill:
            # Same prices, newly known cache rates: complete the row in place.
            # Dating a new row would make it look like a price change.
            merged = {f: old.get(f) for f in PRICE_FIELDS}
            merged.update(fill)
            writes.append({"model": slug, "effective_date": old["effective_date"],
                           **merged, "source": "page"})
    return writes, changes


def _float_rows(rows: list[dict]) -> list[dict]:
    """Rows with prices as floats; Turso can return numbers as strings."""
    out = []
    for r in rows:
        r = dict(r)
        for f in PRICE_FIELDS:
            if r.get(f) is not None:
                r[f] = float(r[f])
        out.append(r)
    return out


def find_unpriced(store, rows_after: list[dict], today: str) -> list[str]:
    """Raw model ids with recent spend and no price row for their family."""
    book = PriceBook(rows_after)
    # Exactly UNPRICED_WINDOW_DAYS lab days, today included.
    since = (date.fromisoformat(today)
             - timedelta(days=UNPRICED_WINDOW_DAYS - 1)).isoformat()
    models = {r.get("model") or "" for r in store.get_api_usage(since=since)}
    return sorted(m for m in models
                  if m and m != "unknown" and not book.has_price(m))


def _record(store, today: str, outcome: str, *, dry_run: bool, **fields) -> None:
    if dry_run:
        print(f"dry run: would record price check {today} as {outcome}")
        return
    store.upsert_price_check(date=today, checked_at=_utc_now_iso(),
                             outcome=outcome, **fields)


def run_check(store, page_text: str, today: str, *, dry_run: bool = False,
              allow_large_move: bool = False) -> int:
    """Parse, guard, apply and record one check. Returns the exit code."""
    try:
        parsed = parse_pricing_page(page_text)
    except PriceParseError as e:
        print(f"price check FAILED: {e}", file=sys.stderr)
        _record(store, today, "failed", dry_run=dry_run, note=f"parse: {e}")
        return 1

    current = store.get_model_prices()
    reason = check_guards(parsed, current, today,
                          allow_large_move=allow_large_move)
    if reason:
        print(f"price check REFUSED: {reason}", file=sys.stderr)
        _record(store, today, "refused", dry_run=dry_run,
                models_seen=len(parsed), note=reason)
        return 1

    writes, changes = plan_refresh(parsed, current, today)
    prefix = "dry run: would write" if dry_run else "wrote"
    for w in writes:
        print(f"{prefix} {w['model']} @ {w['effective_date']}")
        if not dry_run:
            store.upsert_model_price(**w)

    # In a dry run the writes never land, so count them as if they had.
    unpriced = find_unpriced(store, current + writes if dry_run
                             else store.get_model_prices(), today)
    _record(store, today, "ok", dry_run=dry_run, models_seen=len(parsed),
            changes=changes, unpriced=unpriced)

    for c in changes:
        print(f"price change: {c['model']} {c['field']} "
              f"{c['old']:g} -> {c['new']:g} cents/MTok")
    for m in unpriced:
        print(f"unpriced: {m} (its spend computes as $0)")
    print(f"price check ok: {len(parsed)} models, {len(writes)} row(s) "
          f"{'to write' if dry_run else 'written'}, {len(changes)} change(s), "
          f"{len(unpriced)} unpriced")
    return 0


def parse_argv(argv: list) -> tuple[bool, str | None, bool] | int:
    """(dry_run, file, allow_large_move) to proceed, or an exit code to stop having run nothing.

    An unknown argument refuses rather than being ignored: a typo must not
    turn into a live fetch and a write.
    """
    if argv in (["-h"], ["--help"]):
        print(USAGE, end="")
        return 0
    dry_run, path, allow_large_move = False, None, False
    rest = list(argv)
    while rest:
        arg = rest.pop(0)
        if arg == "--dry-run":
            dry_run = True
        elif arg == "--allow-large-move":
            allow_large_move = True
        elif arg == "--file" and rest:
            path = rest.pop(0)
        else:
            print(USAGE, end="", file=sys.stderr)
            print(f"\nerror: unrecognized arguments: {' '.join(argv)}\n"
                  "nothing was run.", file=sys.stderr)
            return 2
    return dry_run, path, allow_large_move


def main(argv: list | None = None, store=None) -> int:
    """`store` is for tests; the nightly opens the local SQLite store.

    No load_env(): the check needs no key, and the store is pinned to local
    SQLite, which is where the cost pull that follows reads its prices.
    """
    parsed_args = parse_argv(sys.argv[1:] if argv is None else argv)
    if isinstance(parsed_args, int):
        return parsed_args
    dry_run, path, allow_large_move = parsed_args

    own_store = store is None
    if own_store:
        from store import get_store
        store = get_store("sqlite")
        store.migrate()
    try:
        today = lab_today()
        try:
            text = Path(path).read_text() if path else fetch_page()
        except Exception as e:  # noqa: BLE001
            # Any failure to get the text is a failed check, recorded, never
            # a crash that leaves the day with no row at all.
            source = path or PRICING_URL
            print(f"price check FAILED: could not read {source}: {e}",
                  file=sys.stderr)
            _record(store, today, "failed", dry_run=dry_run,
                    note=f"fetch {source}: {type(e).__name__}: {e}")
            return 1
        return run_check(store, text, today, dry_run=dry_run,
                         allow_large_move=allow_large_move)
    finally:
        if own_store:
            store.close()


if __name__ == "__main__":
    sys.exit(main())
