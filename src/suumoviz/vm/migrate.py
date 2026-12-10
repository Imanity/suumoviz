"""One-time conversion of the per-listing history of earlier releases.

``migrate`` fills the listings on sale and weekly snapshots from the ``listings``,
``versions`` and ``events`` tables and keeps those tables, so that the previous release
still runs after a rollback. ``drop_legacy`` archives them compressed and removes them.
"""

from __future__ import annotations

import gzip
import shutil
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from suumoviz.state import now_jst
from suumoviz.vm.db import (
    STOCK_FIELDS,
    built_months,
    connect,
    get_meta,
    layout_mask,
    revision,
    set_meta,
)
from suumoviz.vm.markets import MARKETS
from suumoviz.vm.snapshot import CHANGE_DAYS, encode, write_snapshot

LEGACY_TABLES = ("listings", "versions", "events")
SCHEMA_VERSION = 2


def tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def exact(row) -> int:
    price, area = row["price_min"], row["area_min"]
    return int(
        bool(price and area)
        and (row["price_max"] is None or row["price_max"] == price)
        and (row["area_max"] is None or row["area_max"] == area)
    )


def values(row) -> dict:
    return {
        "price": round(row["price_min"]) if row["price_min"] else None,
        "exact": exact(row),
        "area": round(row["area_min"] * 100) if row["area_min"] else None,
        "layouts": layout_mask(row["layout"]),
        "built": built_months(row["built_ym"]),
    }


def place(row) -> str:
    return row["chome_code"] or row["town_code"] or row["city_code"] or row["area_code"]


def history_start(con, prefecture: str, cycle: int = 7) -> str | None:
    """First day after a complete rotation and its grace period, as the API shows."""
    completed = {
        r[0]
        for r in con.execute(
            "SELECT date FROM runs WHERE prefecture=? AND status='completed'", (prefecture,)
        )
    }
    for day in sorted(completed):
        start = date.fromisoformat(day)
        if all((start + timedelta(days=i)).isoformat() in completed for i in range(cycle)):
            return (start + timedelta(days=cycle + 1)).isoformat()
    return None


def legacy_snapshot(con, category: str, day: str) -> int:
    start = (date.fromisoformat(day) - timedelta(days=CHANGE_DAYS)).isoformat()
    stock_from = (date.fromisoformat(day) - timedelta(days=8)).isoformat()
    events = {}
    for e in con.execute(
        "SELECT listing_id,kind,date,price_old,price_new FROM events "
        "WHERE category=? AND date>? AND date<=? ORDER BY date",
        (category, start, day),
    ):
        events.setdefault(e["listing_id"], {})[e["kind"]] = e
    rows = []
    for v in con.execute(
        "SELECT v.*,l.first_seen AS seen_first FROM versions v JOIN listings l "
        "ON l.category=v.category AND l.listing_id=v.listing_id "
        "WHERE v.category=? AND v.valid_from<=? AND (v.valid_to>? OR v.valid_to IS NULL) "
        "AND l.first_seen<=? AND l.last_seen>=?",
        (category, day, day, day, stock_from),
    ):
        mine = events.get(v["listing_id"], {})
        change = mine.get("price_change")
        rows.append(
            {
                "place": place(v),
                **values(v),
                "first_seen": v["seen_first"],
                "gone_on": None,
                "relisted_on": mine["relisted"]["date"] if "relisted" in mine else None,
                "price_changed": change["date"] if change else None,
                "prev_price": change["price_old"] if change else None,
            }
        )
    for listing_id, mine in events.items():
        if "delisted" not in mine:
            continue
        gone = mine["delisted"]
        v = con.execute(
            "SELECT * FROM versions WHERE category=? AND listing_id=? AND valid_from<=? "
            "ORDER BY valid_from DESC LIMIT 1",
            (category, listing_id, gone["date"]),
        ).fetchone()
        if v:
            rows.append(
                {
                    "place": place(v),
                    **values(v),
                    "first_seen": gone["date"],
                    "gone_on": gone["date"],
                    "relisted_on": None,
                    "price_changed": None,
                    "prev_price": None,
                }
            )
    rows.sort(key=lambda r: r["place"])
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["place"], []).append(row)
    con.executemany(
        "INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?)",
        ((category, day, p, len(g), encode(g, day)) for p, g in groups.items()),
    )
    return len(rows)


def migrate(database: Path, *, log=print) -> dict:
    con = connect(database)
    try:
        if get_meta(con, "schema") == SCHEMA_VERSION:
            return {"status": "already_migrated"}
        if "listings" not in tables(con):
            with con:
                set_meta(con, "schema", SCHEMA_VERSION)
            return {"status": "new_database"}
        if con.execute("SELECT 1 FROM stock LIMIT 1").fetchone():
            raise RuntimeError("stock is filled but the schema is not marked as migrated")
        latest = con.execute("SELECT MAX(last_seen) FROM listings").fetchone()[0]
        if latest is None:
            with con:
                set_meta(con, "schema", SCHEMA_VERSION)
            return {"status": "empty_legacy_database"}
        market = MARKETS["buy"]
        keep_from = (date.fromisoformat(latest) - timedelta(days=30)).isoformat()
        with con:
            changes = {
                (r["category"], r["listing_id"]): (r["date"], r["price_old"])
                for r in con.execute(
                    "SELECT category,listing_id,date,price_old FROM events e "
                    "WHERE kind='price_change' AND date=(SELECT MAX(date) FROM events x "
                    "WHERE x.category=e.category AND x.listing_id=e.listing_id "
                    "AND x.kind='price_change')"
                )
            }
            relisted = {
                (r[0], r[1]): r[2]
                for r in con.execute(
                    "SELECT category,listing_id,MAX(date) FROM events WHERE kind='relisted' "
                    "GROUP BY category,listing_id"
                )
            }
            stock = 0
            for row in con.execute(
                "SELECT * FROM listings WHERE status='active' OR delisted_on>=?", (keep_from,)
            ):
                ident = (row["category"], row["listing_id"])
                changed, previous = changes.get(ident, (None, None))
                data = {
                    "category": row["category"],
                    "key": row["listing_id"],
                    "prefecture": row["prefecture"],
                    "area_code": row["area_code"],
                    "place": place(row),
                    **values(row),
                }
                con.execute(
                    f"INSERT INTO stock({','.join(STOCK_FIELDS)},first_seen,last_seen,gone_on,"
                    "prev_price,price_changed,relisted_on) VALUES "
                    f"({','.join('?' for _ in STOCK_FIELDS)},?,?,?,?,?,?)",
                    [data[k] for k in STOCK_FIELDS]
                    + [
                        row["first_seen"],
                        row["last_seen"],
                        row["delisted_on"] if row["status"] == "inactive" else None,
                        round(previous) if previous else None,
                        changed,
                        relisted.get(ident),
                    ],
                )
                stock += 1
            start = history_start(con, "tokyo")
            days = []
            if start:
                day = date.fromisoformat(latest) - timedelta(days=7)
                while day.isoformat() >= start:
                    days.append(day.isoformat())
                    day -= timedelta(days=7)
            records = 0
            for day in reversed(days):
                for category in market.categories:
                    records += legacy_snapshot(con, category, day)
                con.execute(
                    "INSERT OR REPLACE INTO snapshot_dates VALUES (?,?,?)",
                    (market.key, day, now_jst().isoformat()),
                )
                log(f"snapshot {day}: {records} records so far", flush=True)
            current = write_snapshot(con, market, latest)
            set_meta(con, "schema", SCHEMA_VERSION)
            set_meta(con, "migrated", {"at": now_jst().isoformat(), "latest": latest})
            revision(con)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return {
            "status": "migrated",
            "stock": stock,
            "snapshots": [*days[::-1], latest],
            "records": records + current,
        }
    finally:
        con.close()


def drop_legacy(database: Path, archive: Path) -> dict:
    """Archive the legacy tables gzip-compressed, then remove them and reclaim the space."""
    con = connect(database)
    try:
        if get_meta(con, "schema") != SCHEMA_VERSION:
            raise RuntimeError("migrate first")
        present = [t for t in LEGACY_TABLES if t in tables(con)]
        if not present:
            return {"status": "nothing_to_drop"}
        archive.parent.mkdir(parents=True, exist_ok=True)
        plain = archive.with_suffix("")
        plain.unlink(missing_ok=True)
        with closing(sqlite3.connect(plain)) as out:
            out.execute("ATTACH DATABASE ? AS src", (str(database.resolve()),))
            for table in (*present, "runs", "counts", "meta"):
                sql = con.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()[0]
                out.execute(sql)
                out.execute(f"INSERT INTO main.{table} SELECT * FROM src.{table}")
            out.commit()
            out.execute("DETACH DATABASE src")
        with plain.open("rb") as source, gzip.open(archive, "wb", compresslevel=6) as target:
            shutil.copyfileobj(source, target, 1 << 20)
        plain.unlink()
        with con:
            for table in present:
                con.execute(f"DROP TABLE {table}")
        con.execute("VACUUM")
        return {"status": "dropped", "tables": present, "archive": str(archive)}
    finally:
        con.close()
