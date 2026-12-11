"""Model prices: the seed, the pricing-page parser, and the dated price book.

Prices are cents per million tokens, keyed by family slug (the display name
lowercased, spaces and dots turned into dashes: `Claude Opus 4.6` is
`claude-opus-4-6`). A model's price on day D is its row with the greatest
`effective_date <= D` in the `model_prices` table.

This module must not import claude_api: claude_api imports it for
estimate_cost_cents. The store is imported lazily for the same reason, and so
that importing this module never opens a database.
"""

from __future__ import annotations

import bisect
import re
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

# The hand-kept prices this table replaced, as of 2026-12-11. A fresh store is
# seeded with these at 1970-01-01 so every past usage row has a price before
# the first page check runs. Input and output only: cache prices were never
# tracked by hand, so they stay NULL and fall back to the multipliers.
SEED_PRICES = {
    "claude-haiku-4-5": {"input_cents": 100, "output_cents": 500},
    "claude-sonnet-4-6": {"input_cents": 300, "output_cents": 1500},
    "claude-opus-4-6": {"input_cents": 500, "output_cents": 2500},
    "claude-opus-4-7": {"input_cents": 500, "output_cents": 2500},
    "claude-opus-5-5": {"input_cents": 400, "output_cents": 2000},
    "claude-sonnet-5-5": {"input_cents": 200, "output_cents": 1000},
    "claude-opus-4": {"input_cents": 1500, "output_cents": 7500},
    "claude-opus-4-1": {"input_cents": 1500, "output_cents": 7500},
}

SEED_EFFECTIVE_DATE = "1970-01-01"

# When the page gave no cache price, these multiples of the input price are
# Anthropic's standard rates for each kind of cache token.
CACHE_WRITE_5M_MULTIPLIER = 1.25
CACHE_WRITE_1H_MULTIPLIER = 2.0
CACHE_READ_MULTIPLIER = 0.1

PRICE_FIELDS = ("input_cents", "output_cents", "cache_write_5m_cents",
                "cache_write_1h_cents", "cache_read_cents")

LAB_ZONE = ZoneInfo("America/Los_Angeles")

_SUFFIX_RE = re.compile(r"-(?:\d{8}|latest)$")
_SUP_RE = re.compile(r"<sup>.*?</sup>", re.IGNORECASE | re.DOTALL)
_PRICE_RE = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*/\s*MTok")

# Page header text for each price field. Model, input and output identify the
# table; the cache columns are optional and read as NULL when absent.
_MODEL_HEADER = "Model"
_COLUMNS = {
    "input_cents": "Base input tokens",
    "output_cents": "Output tokens",
    "cache_write_5m_cents": "5m cache writes",
    "cache_write_1h_cents": "1h cache writes",
    "cache_read_cents": "Cache hits and refreshes",
}
_REQUIRED = (_MODEL_HEADER, _COLUMNS["input_cents"], _COLUMNS["output_cents"])

# Unpriced model ids already warned about. One warning per process is enough
# to find the gap without drowning a pull that sees the model on every row.
_warned_unpriced: set[str] = set()


class PriceParseError(ValueError):
    """The pricing page did not hold a price table this parser can read."""


def family_slug(model_id: str) -> str:
    """API model id to price key: lowercase, minus one `-YYYYMMDD` or `-latest`."""
    return _SUFFIX_RE.sub("", model_id.strip().lower())


def slug_from_display_name(name: str) -> str:
    """Page display name to price key: `Claude Opus 4.6` is `claude-opus-4-6`."""
    return re.sub(r"[ .]+", "-", name.strip().lower())


def _cells(line: str) -> list[str]:
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [c.strip() for c in inner.split("|")]


def _tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Every markdown table in the text as (header cells, data rows)."""
    lines = text.splitlines()
    tables = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if line.startswith("|") and nxt.startswith("|") and set(nxt) <= set("|:- "):
            header = _cells(line)
            rows = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            tables.append((header, rows))
        else:
            i += 1
    return tables


def _price_cents(cell: str) -> float | None:
    """Cents per MTok from a cell's first `$<number> / MTok`, or None."""
    match = _PRICE_RE.search(_SUP_RE.sub("", cell))
    if not match:
        return None
    try:
        # Decimal, so $0.20 is exactly 20 cents and not 20.000000000000004.
        return float(Decimal(match.group(1).replace(",", "")) * 100)
    except InvalidOperation:
        return None


def parse_pricing_page(text: str) -> dict[str, dict]:
    """The pricing page's model table as {family slug: {five *_cents fields}}.

    The table is the first one whose header has Model, Base input tokens and
    Output tokens. Raises PriceParseError saying what was missing.
    """
    tables = _tables(text)
    table = next((t for t in tables if all(h in t[0] for h in _REQUIRED)), None)
    if table is None:
        partial = next((t[0] for t in tables
                        if _COLUMNS["input_cents"] in t[0]), None)
        if partial is not None:
            missing = [h for h in _REQUIRED if h not in partial]
            raise PriceParseError(
                "price table is missing column(s): " + ", ".join(missing))
        raise PriceParseError(
            "no price table: no markdown table has the columns "
            + ", ".join(_REQUIRED))

    header, rows = table
    model_col = header.index(_MODEL_HEADER)
    cols = {field: header.index(h) for field, h in _COLUMNS.items() if h in header}

    prices: dict[str, dict] = {}
    for cells in rows:
        if model_col >= len(cells) or not cells[model_col]:
            continue
        name = cells[model_col].split(" (", 1)[0]
        slug = slug_from_display_name(name)
        # Haiku 5.5 has one row per prompt size, and both slug to the same key.
        # The first row (the smaller prompts) wins. This is an approximation:
        # long-prompt usage is priced at the short-prompt rate.
        if slug in prices:
            continue
        entry = {}
        for field in PRICE_FIELDS:
            idx = cols.get(field)
            cell = cells[idx] if idx is not None and idx < len(cells) else ""
            entry[field] = _price_cents(cell)
            # A cache price the page does not give is NULL (use the
            # multiplier); a missing input or output price is a broken page.
            if entry[field] is None and field in ("input_cents", "output_cents"):
                raise PriceParseError(
                    f"no '$<number> / MTok' in the {_COLUMNS[field]} cell "
                    f"for {name.strip()!r}: {cell!r}")
        prices[slug] = entry

    if not prices:
        raise PriceParseError("price table has no model rows")
    return prices


def _lab_today() -> str:
    return datetime.now(LAB_ZONE).date().isoformat()


def _day(on_date) -> str:
    if on_date is None:
        return _lab_today()
    if isinstance(on_date, date):
        return on_date.isoformat()
    return str(on_date)[:10]


class PriceBook:
    """Dated prices in memory, built from `get_model_prices()` rows.

    Built once per pull or process, so pricing a usage row never reads the
    store.
    """

    def __init__(self, rows):
        by_model: dict[str, list[dict]] = {}
        for row in rows:
            row = dict(row)
            # Turso's HTTP API can hand numbers back as strings; a string
            # price times a token count would repeat the string, not multiply.
            for field in PRICE_FIELDS:
                if row.get(field) is not None:
                    row[field] = float(row[field])
            by_model.setdefault(row["model"], []).append(row)
        for history in by_model.values():
            history.sort(key=lambda r: r["effective_date"])
        self._by_model = by_model
        self._dates = {m: [r["effective_date"] for r in h]
                       for m, h in by_model.items()}

    @classmethod
    def from_seed(cls) -> PriceBook:
        return cls([{"model": slug, "effective_date": SEED_EFFECTIVE_DATE,
                     **prices} for slug, prices in SEED_PRICES.items()])

    def has_price(self, model_id: str) -> bool:
        return bool(model_id) and family_slug(model_id) in self._by_model

    def price_for(self, model_id: str, on_date=None) -> dict | None:
        """The row in force on that day (today, Pacific, when None), or None."""
        if not model_id:
            return None
        slug = family_slug(model_id)
        dates = self._dates.get(slug)
        if not dates:
            return None
        i = bisect.bisect_right(dates, _day(on_date))
        return self._by_model[slug][i - 1] if i else None

    def cost_usd(self, model_id: str, on_date, *, input_tokens: int,
                 cache_read_tokens: int, cache_write_5m_tokens: int,
                 cache_write_1h_tokens: int, output_tokens: int) -> float:
        """USD for one usage row. An unpriced model is 0.0, warned once."""
        if not model_id:
            return 0.0
        row = self.price_for(model_id, on_date)
        if row is None:
            if model_id not in _warned_unpriced:
                _warned_unpriced.add(model_id)
                print(f"  WARN: no price for model {model_id!r}; its cost "
                      "computes as $0 until model_prices has a row for its "
                      "family.", file=sys.stderr)
            return 0.0
        base = row["input_cents"]

        def rate(field, multiplier):
            value = row.get(field)
            return value if value is not None else base * multiplier

        cents = (
            input_tokens * base
            + cache_read_tokens * rate("cache_read_cents", CACHE_READ_MULTIPLIER)
            + cache_write_5m_tokens * rate("cache_write_5m_cents",
                                           CACHE_WRITE_5M_MULTIPLIER)
            + cache_write_1h_tokens * rate("cache_write_1h_cents",
                                           CACHE_WRITE_1H_MULTIPLIER)
            + output_tokens * row["output_cents"]
        ) / 1_000_000
        return cents / 100.0


def load_price_book(store=None) -> PriceBook:
    """A PriceBook from the given store, or from the default local SQLite store.

    The default store is migrated first, which also seeds an empty table.
    """
    if store is not None:
        return PriceBook(store.get_model_prices())
    from store.sqlite_store import SqliteKnowledgeStore
    local = SqliteKnowledgeStore()
    try:
        local.migrate()
        return PriceBook(local.get_model_prices())
    finally:
        local.close()
