"""The model price table as the Costs page shows it.

Reads `model_prices` and `price_checks` from Turso (both arrive through
sync_to_turso.py; see docs/cost-tracking.md, "Model prices"). `web/` cannot
import the repo-root `pricing.py`, so the two rules it needs are restated
here: the price in force is the row with the greatest effective_date not
after today, and a NULL cache price is a multiple of the input price.

A read that fails returns {"ok": None}: the page says it could not read the
prices, never that they are current.
"""

from day_helper import lab_today
from turso_helper import turso_query

# Seed and first-seen rows carry this date so they price all history. It is
# not a date anyone changed a price on, so it is never shown as "since".
EPOCH = "1970-01-01"

# pricing.py's fallbacks for a cache price the page did not list.
CACHE_WRITE_5M_MULT = 1.25
CACHE_WRITE_1H_MULT = 2.0
CACHE_READ_MULT = 0.1

PRICES_SQL = (
    "SELECT model, effective_date, input_cents, output_cents, "
    "cache_write_5m_cents, cache_write_1h_cents, cache_read_cents "
    "FROM model_prices ORDER BY model, effective_date"
)
CHECK_SQL = (
    "SELECT date, outcome, note FROM price_checks ORDER BY date DESC LIMIT 1"
)
# The heartbeat's own query (web/artifact_checks.py), so the page and the
# health email grade the same row however long ago it was.
LAST_OK_SQL = "SELECT max(date) AS d FROM price_checks WHERE outcome = 'ok'"


def _num(value):
    """Turso may hand a REAL back as a string. None for anything unusable."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _usd(cents):
    """Cents per million tokens as dollars per million tokens."""
    return None if cents is None else round(cents / 100.0, 6)


def _entry(row, previous):
    inp = _num(row.get("input_cents"))
    out = _num(row.get("output_cents"))
    if inp is None or out is None:
        return None

    def cache(col, mult):
        v = _num(row.get(col))
        return v if v is not None else inp * mult

    since = str(row.get("effective_date") or "")[:10]
    entry = {
        "input": _usd(inp),
        "output": _usd(out),
        "cache_read": _usd(cache("cache_read_cents", CACHE_READ_MULT)),
        "cache_write_5m": _usd(cache("cache_write_5m_cents", CACHE_WRITE_5M_MULT)),
        "cache_write_1h": _usd(cache("cache_write_1h_cents", CACHE_WRITE_1H_MULT)),
        "since": None if since == EPOCH else since,
        "previous": None,
    }
    if previous is not None and entry["since"]:
        p_in = _num(previous.get("input_cents"))
        p_out = _num(previous.get("output_cents"))
        if p_in is not None and p_out is not None:
            entry["previous"] = {"input": _usd(p_in), "output": _usd(p_out)}
    return entry


def load_prices(query=None, today=None):
    """{"ok": True, "today", "models": {slug: entry}, "last_ok", "last_check"}
    or {"ok": None} when a table could not be read. Never raises.

    `last_ok` is the date of the newest check that read the page, or None.
    `last_check` is the newest check of any outcome, or None.
    """
    query = query or turso_query
    today = (today or lab_today()).isoformat()
    try:
        price_rows = query(PRICES_SQL)
        check_rows = query(CHECK_SQL)
        ok_rows = query(LAST_OK_SQL)
    except Exception as e:
        print(f"price_helper: prices unreadable: {type(e).__name__}"[:200])
        return {"ok": None}

    # Rows arrive ordered by (model, effective_date): the last one not after
    # today is in force, and the one before it is what it replaced.
    in_force, replaced = {}, {}
    for r in price_rows:
        model = r.get("model")
        date = str(r.get("effective_date") or "")[:10]
        if not model or not date or date > today:
            continue
        replaced[model] = in_force.get(model)
        in_force[model] = r
    models = {}
    for model, row in in_force.items():
        entry = _entry(row, replaced.get(model))
        if entry is not None:
            models[model] = entry

    checks = [r for r in check_rows if r.get("date")]
    last_check = None
    if checks:
        c = checks[0]
        last_check = {"date": str(c["date"])[:10],
                      "outcome": c.get("outcome") or "no outcome",
                      "note": c.get("note") or ""}
    last_ok = (ok_rows[0].get("d") if ok_rows else None) or None
    if last_ok is not None:
        last_ok = str(last_ok)[:10]
    return {"ok": True, "today": today, "models": models,
            "last_ok": last_ok, "last_check": last_check}
