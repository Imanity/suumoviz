"""SQLite storage of the VM: a rolling set of listings on sale and weekly area snapshots.

Only the values needed for area statistics are kept for each listing: price, floor area,
layouts and construction month, located to the finest map area. Names, addresses, links
and the history of individual listings are not stored.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from suumoviz.state import now_jst
from suumoviz.vm.regions import PREFECTURES, RegionalGeocoder

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stock(
 category TEXT NOT NULL,key TEXT NOT NULL,prefecture TEXT NOT NULL,area_code TEXT,
 place TEXT NOT NULL,price INTEGER,exact INTEGER NOT NULL,area INTEGER,
 layouts INTEGER NOT NULL,built INTEGER,first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,
 gone_on TEXT,prev_price INTEGER,price_changed TEXT,relisted_on TEXT,
 PRIMARY KEY(category,key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS stock_place ON stock(category,place);
CREATE INDEX IF NOT EXISTS stock_seen ON stock(prefecture,category,gone_on,last_seen);
CREATE TABLE IF NOT EXISTS snapshots(
 category TEXT NOT NULL,date TEXT NOT NULL,place TEXT NOT NULL,n INTEGER NOT NULL,
 data BLOB NOT NULL,PRIMARY KEY(category,date,place));
CREATE TABLE IF NOT EXISTS snapshot_dates(
 market TEXT NOT NULL,date TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(market,date));
CREATE TABLE IF NOT EXISTS runs(
 date TEXT,prefecture TEXT,status TEXT,planned INTEGER DEFAULT 0,
 completed INTEGER DEFAULT 0,updated_at TEXT,error TEXT,
 PRIMARY KEY(date,prefecture));
CREATE TABLE IF NOT EXISTS rent_runs(
 date TEXT,prefecture TEXT,status TEXT,planned INTEGER DEFAULT 0,
 completed INTEGER DEFAULT 0,updated_at TEXT,error TEXT,
 PRIMARY KEY(date,prefecture));
CREATE TABLE IF NOT EXISTS tasks(
 date TEXT,prefecture TEXT,category TEXT,area_code TEXT,page INTEGER,url TEXT,
 expected_total INTEGER,status TEXT NOT NULL DEFAULT 'pending',items INTEGER DEFAULT 0,
 error TEXT,updated_at TEXT,PRIMARY KEY(date,prefecture,category,area_code,page));
CREATE TABLE IF NOT EXISTS counts(
 date TEXT,prefecture TEXT,category TEXT,area_code TEXT,name TEXT,count INTEGER,
 PRIMARY KEY(date,prefecture,category,area_code));
CREATE TABLE IF NOT EXISTS places(
 code TEXT PRIMARY KEY,name TEXT,city_code TEXT,level TEXT,latitude REAL,longitude REAL);
"""
STOCK_FIELDS = (
    "category",
    "key",
    "prefecture",
    "area_code",
    "place",
    "price",
    "exact",
    "area",
    "layouts",
    "built",
)
# Layout filter options. A listing offering several layouts matches each of them; "S"
# (storeroom) layouts count as the layout without it.
LAYOUTS = (
    "1R",
    "1K",
    "1DK",
    "1LDK",
    "2K",
    "2DK",
    "2LDK",
    "3K",
    "3DK",
    "3LDK",
    "4K",
    "4DK",
    "4LDK",
    "5plus",
)
LAYOUT_BITS = {name: 1 << i for i, name in enumerate(LAYOUTS)}


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        con.execute("PRAGMA query_only=ON")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=20)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.executescript(SCHEMA)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA cache_size=-8192")
    con.execute("PRAGMA temp_store=FILE")
    return con


def get_meta(con: sqlite3.Connection, key: str, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_meta(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value)))


def revision(con: sqlite3.Connection) -> None:
    """Marks a change visible to the API, which caches responses per revision."""
    set_meta(con, "revision", now_jst().isoformat())


def layout_mask(text: str | None) -> int:
    normalized = unicodedata.normalize("NFKC", text or "").upper().replace("ワンルーム", "1R")
    mask = 0
    for rooms, kind in re.findall(r"(\d+)S?(LDK|DK|K|R)", normalized):
        name = f"{int(rooms)}{kind}"
        mask |= LAYOUT_BITS["5plus"] if int(rooms) >= 5 else LAYOUT_BITS.get(name, 0)
    return mask


def months(year: int, month: int) -> int:
    """Months since 1900, so that 1900-01 is 1 and 0 can mean unknown in snapshots."""
    return (year - 1900) * 12 + month


def day_months(day: str | date) -> int:
    day = date.fromisoformat(day) if isinstance(day, str) else day
    return months(day.year, day.month)


def built_months(built_ym: str | None) -> int | None:
    match = re.fullmatch(r"(\d{4})-(\d{2})", built_ym or "")
    return months(int(match[1]), int(match[2])) if match else None


def valid_built(value: int | None) -> int | None:
    """A construction month from 1900 to ten years ahead; anything else is a listing typo.

    Snapshots store the month as uint16 with 0 for unknown, so 1900-01 (1) is the earliest.
    """
    if value is None:
        return None
    return value if 1 <= value <= day_months(date.today()) + 120 else None


def number(value):
    return None if value in (None, "") else float(value)


def stock_row(
    *,
    category: str,
    key: str,
    prefecture: str,
    area_code: str,
    address: str | None,
    price: float | None,
    price_max: float | None,
    area: float | None,
    area_max: float | None,
    layout: str | None,
    built: int | None,
    geo: RegionalGeocoder,
) -> dict:
    place = geo.locate(address, area_code)
    city, town, chome = geo.area_codes(place) if place else (None, None, None)
    price = round(price) if price else None
    area = round(area * 100) if area else None
    return {
        "category": category,
        "key": key,
        "prefecture": prefecture,
        "area_code": area_code,
        "place": chome or town or city or area_code,
        "price": price,
        # The price per m² needs one price and one floor area.
        "exact": int(
            bool(price and area)
            and (price_max is None or round(price_max) == price)
            and (area_max is None or round(area_max * 100) == area)
        ),
        "area": area,
        "layouts": layout_mask(layout),
        "built": valid_built(built),
    }


def listing_row(raw: dict, geo: RegionalGeocoder, prefecture: str) -> dict:
    """A for-sale listing parsed from a list page, with CSV-style string values."""
    return stock_row(
        category=raw["category"],
        key=raw["listing_id"],
        prefecture=prefecture,
        area_code=raw["area_code"],
        address=raw.get("address"),
        price=number(raw.get("price_min")),
        price_max=number(raw.get("price_max")),
        area=number(raw.get("area_min")),
        area_max=number(raw.get("area_max")),
        layout=raw.get("layout"),
        built=built_months(raw.get("built_ym")),
        geo=geo,
    )


def observe(con: sqlite3.Connection, row: dict, day: str) -> str | None:
    """Store one observation; returns "new", "relisted", "price" or None."""
    old = con.execute(
        "SELECT price,first_seen,last_seen,gone_on,prev_price,price_changed,relisted_on "
        "FROM stock WHERE category=? AND key=?",
        (row["category"], row["key"]),
    ).fetchone()
    if old and old["last_seen"] > day:
        raise ValueError("cannot overwrite a newer observation")
    change = None
    first, prev, changed, relisted = day, None, None, None
    if old:
        first, prev, changed, relisted = (
            old["first_seen"],
            old["prev_price"],
            old["price_changed"],
            old["relisted_on"],
        )
        if old["gone_on"]:
            relisted, change = day, "relisted"
        if old["price"] and row["price"] and old["price"] != row["price"]:
            prev, changed, change = old["price"], day, change or "price"
    else:
        change = "new"
    con.execute(
        f"INSERT OR REPLACE INTO stock({','.join(STOCK_FIELDS)},first_seen,last_seen,gone_on,"
        "prev_price,price_changed,relisted_on) VALUES "
        f"({','.join('?' for _ in STOCK_FIELDS)},?,?,NULL,?,?,?)",
        [row[k] for k in STOCK_FIELDS] + [first, day, prev, changed, relisted],
    )
    return change


def load_places(con: sqlite3.Connection, geo: RegionalGeocoder) -> None:
    places = {}
    for p in geo.cities.values():
        places[p.id] = (p.id, p.name, p.city_code, "city", p.lat, p.lng)
    # The package CSVs contain the correspondence between representative points and map areas.
    from importlib import resources

    for key in PREFECTURES:
        with (
            resources.files("suumoviz")
            .joinpath(f"geodata/{key}_chome.csv")
            .open(encoding="utf-8", newline="") as stream
        ):
            for row in csv.DictReader(stream):
                code = row.get("estat_code")
                if not code:
                    continue
                places[code] = (
                    code,
                    row["town_name"],
                    row["city_code"],
                    "chome",
                    float(row["lat"]),
                    float(row["lng"]),
                )
                town = re.sub(r"[〇一二三四五六七八九十]+丁目$", "", row["town_name"])
                places.setdefault(
                    code[:9],
                    (
                        code[:9],
                        town,
                        row["city_code"],
                        "town",
                        float(row["lat"]),
                        float(row["lng"]),
                    ),
                )
    con.executemany("INSERT OR REPLACE INTO places VALUES (?,?,?,?,?,?)", places.values())


def delist(con: sqlite3.Connection, day: str, prefecture: str, market) -> int:
    """Mark listings gone once unseen for two cycles in which the crawl nearly always ran."""

    cutoff = (date.fromisoformat(day) - timedelta(days=market.delist_days)).isoformat()
    marks = ",".join("?" for _ in market.categories)
    seen = [
        r[0]
        for r in con.execute(
            f"SELECT DISTINCT last_seen FROM stock WHERE prefecture=? AND category IN ({marks}) "
            "AND gone_on IS NULL AND last_seen<=?",
            (prefecture, *market.categories, cutoff),
        )
    ]
    count = 0
    for last in seen:
        completed = con.execute(
            f"SELECT COUNT(*) FROM {market.runs} WHERE prefecture=? AND date>? AND date<=? "
            "AND status='completed'",
            (prefecture, last, day),
        ).fetchone()[0]
        if completed < market.delist_days - 2:
            continue
        count += con.execute(
            f"UPDATE stock SET gone_on=? WHERE prefecture=? AND category IN ({marks}) "
            "AND gone_on IS NULL AND last_seen=?",
            (day, prefecture, *market.categories, last),
        ).rowcount
    return count


def purge(con: sqlite3.Connection, day: str, market, *, keep_days: int = 30) -> int:
    """Forget listings gone for a month; a later reappearance then counts as new."""

    cutoff = (date.fromisoformat(day) - timedelta(days=keep_days)).isoformat()
    marks = ",".join("?" for _ in market.categories)
    removed = con.execute(
        f"DELETE FROM stock WHERE category IN ({marks}) AND gone_on<?",
        (*market.categories, cutoff),
    ).rowcount
    old_tasks = (date.fromisoformat(day) - timedelta(days=45)).isoformat()
    con.execute(
        f"DELETE FROM tasks WHERE category IN ({marks}) AND date<?",
        (*market.categories, old_tasks),
    )
    return removed
