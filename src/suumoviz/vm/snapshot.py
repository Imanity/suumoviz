"""Area snapshots: per map area, the listings on sale on one day as fixed-size records.

A record keeps only what area statistics and filters need: price, floor area, layouts,
construction month and change flags. Medians cannot be combined across areas or filter
ranges, so statistics are computed from these records at query time.

Every crawl rewrites the snapshot of its day. Earlier snapshots are kept one week apart;
a snapshot less than a week after the previous kept one is replaced by the next.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from itertools import groupby

import numpy as np

from suumoviz.state import now_jst
from suumoviz.vm.db import day_months, revision
from suumoviz.vm.markets import Market

RECORD = np.dtype(
    [
        ("price", "<u4"),  # 100 yen; 0 unknown
        ("area", "<u4"),  # 0.01 m²; 0 unknown
        ("layouts", "<u2"),  # LAYOUT_BITS
        ("built", "<u2"),  # months since 1900, see db.months; 0 unknown
        ("flags", "u1"),
    ]
)
EXACT = 1  # one price and one floor area: counts for the price per m²
NEW = 2  # first seen in the 7 days up to the snapshot
DOWN = 4  # price lowered in those 7 days
UP = 8  # price raised in those 7 days
GONE = 16  # delisted in those 7 days; not on sale
RELISTED = 32  # seen again after being delisted, in those 7 days
CHANGE_DAYS = 7
KEEP_DAYS = 7


def flags(row, day: str) -> int:
    start = (date.fromisoformat(day) - timedelta(days=CHANGE_DAYS)).isoformat()
    value = EXACT if row["exact"] else 0
    if row["gone_on"]:
        return value | GONE
    if row["first_seen"] > start:
        value |= NEW
    if row["relisted_on"] and row["relisted_on"] > start:
        value |= RELISTED
    if row["price_changed"] and row["price_changed"] > start and row["prev_price"] and row["price"]:
        value |= DOWN if row["price"] < row["prev_price"] else UP
    return value


def encode(rows, day: str) -> bytes:
    data = np.zeros(len(rows), RECORD)
    data["price"] = [min(round((r["price"] or 0) / 100), 0xFFFFFFFF) for r in rows]
    data["area"] = [min(r["area"] or 0, 0xFFFFFFFF) for r in rows]
    data["layouts"] = [r["layouts"] for r in rows]
    # An out-of-range month (stored before parsing rejected it) is written as unknown.
    data["built"] = [b if b and 0 < b <= 0xFFFF else 0 for b in (r["built"] for r in rows)]
    data["flags"] = [flags(r, day) for r in rows]
    return data.tobytes()


def decode(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, RECORD)


def write_snapshot(con: sqlite3.Connection, market: Market, day: str) -> int:
    """Snapshot the stock of ``market`` on ``day`` (inside the caller's transaction)."""
    stock_from = (date.fromisoformat(day) - timedelta(days=market.stock_days)).isoformat()
    gone_from = (date.fromisoformat(day) - timedelta(days=CHANGE_DAYS)).isoformat()
    total = 0
    for category in market.categories:
        con.execute("DELETE FROM snapshots WHERE category=? AND date=?", (category, day))
        rows = con.execute(
            "SELECT place,price,exact,area,layouts,built,first_seen,gone_on,prev_price,"
            "price_changed,relisted_on FROM stock WHERE category=? AND first_seen<=? AND "
            "((gone_on IS NULL AND last_seen>=?) OR (gone_on>? AND gone_on<=?)) "
            "ORDER BY place",
            (category, day, stock_from, gone_from, day),
        )
        for place, group in groupby(rows, key=lambda r: r["place"]):
            group = list(group)
            con.execute(
                "INSERT INTO snapshots VALUES (?,?,?,?,?)",
                (category, day, place, len(group), encode(group, day)),
            )
            total += len(group)
    keep_weekly(con, market, day)
    revision(con)
    return total


def keep_weekly(con: sqlite3.Connection, market: Market, day: str) -> None:
    con.execute(
        "INSERT OR REPLACE INTO snapshot_dates VALUES (?,?,?)",
        (market.key, day, now_jst().isoformat()),
    )
    dates = [
        r[0]
        for r in con.execute(
            "SELECT date FROM snapshot_dates WHERE market=? AND date<=? ORDER BY date DESC LIMIT 3",
            (market.key, day),
        )
    ]
    if len(dates) < 3:
        return
    _, previous, kept = dates
    if (date.fromisoformat(previous) - date.fromisoformat(kept)).days < KEEP_DAYS:
        con.execute("DELETE FROM snapshot_dates WHERE market=? AND date=?", (market.key, previous))
        marks = ",".join("?" for _ in market.categories)
        con.execute(
            f"DELETE FROM snapshots WHERE date=? AND category IN ({marks})",
            (previous, *market.categories),
        )


def snapshot_dates(con: sqlite3.Connection, market: Market) -> list[str]:
    return [
        r[0]
        for r in con.execute(
            "SELECT date FROM snapshot_dates WHERE market=? ORDER BY date", (market.key,)
        )
    ]


# --- statistics -------------------------------------------------------------------------


def load(rows) -> tuple[np.ndarray, list[str], np.ndarray]:
    """Records of snapshot rows ``(place, n, data)``, with the row index of each record."""
    rows = list(rows)
    if not rows:
        return np.zeros(0, RECORD), [], np.zeros(0, np.int64)
    data = decode(b"".join(r[2] for r in rows))
    index = np.repeat(np.arange(len(rows)), [r[1] for r in rows])
    return data, [r[0] for r in rows], index


def select(data: np.ndarray, params: dict, day: str) -> np.ndarray:
    """Records matching the layout, floor area and age filters (validated by the API)."""
    keep = np.ones(len(data), bool)
    if params.get("layout"):
        keep &= (data["layouts"] & params["layout"]) != 0
    low, high = params.get("area", (None, None))
    if low is not None or high is not None:
        area = data["area"]
        keep &= area > 0
        if low is not None:
            keep &= area >= round(low * 100)
        if high is not None:
            keep &= area <= round(high * 100)
    low, high = params.get("age", (None, None))
    if low is not None or high is not None:
        built = data["built"].astype(np.int64)
        keep &= built > 0
        age = (day_months(day) - built) // 12
        age = np.maximum(age, 0)
        if low is not None:
            keep &= age >= low
        if high is not None:
            keep &= age <= high
    return keep


def _medians(groups: np.ndarray, values: np.ndarray, size: int) -> np.ndarray:
    result = np.full(size, np.nan)
    if not len(values):
        return result
    order = np.lexsort((values, groups))
    ordered = values[order]
    counts = np.bincount(groups, minlength=size)
    starts = np.cumsum(counts) - counts
    present = counts > 0
    low = starts[present] + (counts[present] - 1) // 2
    high = starts[present] + counts[present] // 2
    result[present] = (ordered[low] + ordered[high]) / 2
    return result


def statistics(
    data: np.ndarray, groups: np.ndarray, size: int, market: Market, min_sample: int
) -> list[dict]:
    """Per group: listings on sale, mean and median of price and of price per m², changes."""
    flags = data["flags"]
    on_sale = (flags & GONE) == 0
    sale_groups = groups[on_sale]
    sale = data[on_sale]
    count = np.bincount(sale_groups, minlength=size)
    priced = sale["price"] > 0
    prices = sale["price"][priced].astype(np.float64) * 100 / market.price_divisor
    price_groups = sale_groups[priced]
    n = np.bincount(price_groups, minlength=size)
    total = np.bincount(price_groups, weights=prices, minlength=size)
    median = _medians(price_groups, prices, size)
    unit = priced & ((sale["flags"] & EXACT) != 0) & (sale["area"] > 0)
    units = (
        sale["price"][unit].astype(np.float64)
        * 100
        / (sale["area"][unit].astype(np.float64) / 100)
        / market.unit_divisor
    )
    unit_groups = sale_groups[unit]
    unit_n = np.bincount(unit_groups, minlength=size)
    unit_total = np.bincount(unit_groups, weights=units, minlength=size)
    unit_median = _medians(unit_groups, units, size)
    changes = {
        key: np.bincount(groups[(flags & bit) != 0], minlength=size)
        for key, bit in (
            ("new", NEW),
            ("price_down", DOWN),
            ("price_up", UP),
            ("relisted", RELISTED),
            ("delisted", GONE),
        )
    }

    def value(amount, samples, digits):
        if samples < min_sample or np.isnan(amount):
            return None
        rounded = round(float(amount), digits)
        return int(rounded) if digits == 0 else rounded

    out = []
    for i in range(size):
        out.append(
            {
                "count": int(count[i]),
                "n": int(n[i]),
                "mean": value(total[i] / n[i] if n[i] else np.nan, n[i], market.price_digits),
                "median": value(median[i], n[i], market.price_digits),
                "unit_n": int(unit_n[i]),
                "unit_mean": value(
                    unit_total[i] / unit_n[i] if unit_n[i] else np.nan,
                    unit_n[i],
                    market.unit_digits,
                ),
                "unit_median": value(unit_median[i], unit_n[i], market.unit_digits),
                "changes": {k: int(v[i]) for k, v in changes.items()},
            }
        )
    return out
