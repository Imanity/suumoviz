from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from suumoviz import codec
from suumoviz.categories import CATEGORIES
from suumoviz.state import now_jst
from suumoviz.vm.regions import PREFECTURES, RegionalGeocoder

TEXT_FIELDS = [
    "category",
    "listing_id",
    "prefecture",
    "area_code",
    "city_code",
    "town_code",
    "chome_code",
    "name",
    "address",
    "line",
    "station",
    "price_raw",
    "layout",
    "layout_keys",
    "built_ym",
    "path",
    "geo_precision",
]
NUMBER_FIELDS = [
    "walk_min",
    "price_min",
    "price_max",
    "area_min",
    "area_max",
    "land_min",
    "land_max",
    "rooms",
    "latitude",
    "longitude",
]
ATTRS = TEXT_FIELDS + NUMBER_FIELDS
ATTR_SQL = ",".join(ATTRS)
DEFINITION = ",".join(f"{k} {'REAL' if k in NUMBER_FIELDS else 'TEXT'}" for k in ATTRS)
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS listings(
 {DEFINITION}, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
 status TEXT NOT NULL, delisted_on TEXT, fingerprint TEXT NOT NULL,
 PRIMARY KEY(category,listing_id));
CREATE TABLE IF NOT EXISTS versions(
 {DEFINITION},valid_from TEXT NOT NULL,valid_to TEXT,
 PRIMARY KEY(category,listing_id,valid_from));
CREATE INDEX IF NOT EXISTS versions_dates ON versions(valid_to,valid_from,prefecture,category);
CREATE INDEX IF NOT EXISTS versions_region ON versions(prefecture,category,city_code,valid_to);
CREATE INDEX IF NOT EXISTS listings_seen ON listings(last_seen,first_seen);
CREATE TABLE IF NOT EXISTS events(
 date TEXT,category TEXT,listing_id TEXT,prefecture TEXT,kind TEXT,
 price_old REAL,price_new REAL,fields TEXT,price_old_max REAL,price_new_max REAL,
 PRIMARY KEY(date,category,listing_id,kind));
CREATE INDEX IF NOT EXISTS events_listing ON events(category,listing_id,date);
CREATE INDEX IF NOT EXISTS events_date ON events(date,prefecture,kind);
CREATE TABLE IF NOT EXISTS runs(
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
    con.execute("PRAGMA cache_size=-4096")
    con.execute("PRAGMA temp_store=FILE")
    return con


def get_meta(con: sqlite3.Connection, key: str, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_meta(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value)))


def revision(con: sqlite3.Connection) -> None:
    set_meta(con, "revision", now_jst().isoformat())


def number(value):
    return None if value in (None, "") else float(value)


def record(row: dict, geo: RegionalGeocoder, prefecture: str) -> dict:
    out = {k: row.get(k) or None for k in TEXT_FIELDS}
    out.update({k: number(row.get(k)) for k in NUMBER_FIELDS})
    out["prefecture"] = prefecture
    layouts = unicodedata.normalize("NFKC", row.get("layout") or "").upper()
    keys = re.findall(r"\d+(?:S)?(?:LDK|DK|K|R)", layouts)
    out["layout_keys"] = "|".join(sorted(set(keys)))
    out["rooms"] = max((int(re.match(r"\d+", k)[0]) for k in keys), default=None)
    place = geo.locate(row.get("address"), row.get("area_code", ""))
    city, town, chome = geo.area_codes(place) if place else (None, None, None)
    out.update(
        city_code=city or row.get("area_code"),
        town_code=town,
        chome_code=chome,
        latitude=place.lat if place else None,
        longitude=place.lng if place else None,
        geo_precision=place.precision if place else None,
    )
    return out


def fingerprint(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def save_version(con: sqlite3.Connection, row: dict, day: str) -> None:
    con.execute(
        "UPDATE versions SET valid_to=? WHERE category=? AND listing_id=? "
        "AND valid_to IS NULL AND valid_from<?",
        (day, row["category"], row["listing_id"], day),
    )
    con.execute(
        f"INSERT OR REPLACE INTO versions({ATTR_SQL},valid_from,valid_to) "
        f"VALUES ({','.join('?' for _ in ATTRS)},?,NULL)",
        [row[k] for k in ATTRS] + [day],
    )


def event(con, day, row, kind, old=None, fields=None):
    con.execute(
        "INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            day,
            row["category"],
            row["listing_id"],
            row["prefecture"],
            kind,
            old["price_min"] if old else None,
            row["price_min"],
            json.dumps(fields or []),
            old["price_max"] if old else None,
            row["price_max"],
        ),
    )


def upsert(con: sqlite3.Connection, row: dict, day: str) -> None:
    old = con.execute(
        "SELECT * FROM listings WHERE category=? AND listing_id=?",
        (row["category"], row["listing_id"]),
    ).fetchone()
    digest = fingerprint(row)
    if old and old["last_seen"] > day:
        raise ValueError("cannot overwrite a newer observation")
    first = old["first_seen"] if old else day
    if old is None:
        event(con, day, row, "new")
    else:
        if old["status"] == "inactive":
            event(con, day, row, "relisted", old)
        if (old["price_min"], old["price_max"]) != (row["price_min"], row["price_max"]):
            event(con, day, row, "price_change", old)
        # A value appearing where the field was missing is a completion, not a change. This
        # matters when the VM took over Tokyo: the legacy data has no completion dates for new
        # homes, which the VM reads from the same list cards.
        changed = [
            k
            for k in ("area_min", "area_max", "layout", "station", "line", "walk_min", "built_ym")
            if old[k] is not None and old[k] != row[k]
        ]
        if changed:
            event(con, day, row, "attribute_change", old, changed)
    if old is None or old["fingerprint"] != digest:
        save_version(con, row, day)
    con.execute(
        f"INSERT OR REPLACE INTO listings({ATTR_SQL},"
        "first_seen,last_seen,status,delisted_on,fingerprint) "
        f"VALUES ({','.join('?' for _ in ATTRS)},?,?,'active',NULL,?)",
        [row[k] for k in ATTRS] + [first, day, digest],
    )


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


def iter_csv(path: Path) -> Iterator[dict]:
    if path.exists():
        yield from csv.DictReader(io.StringIO(codec.read_text(path)))


def import_tokyo(path: Path, data: Path, *, source_commit: str = "") -> dict:
    """Read-only import of the legacy data branch. No Git push or Pages build is performed.

    Only for seeding a database whose Tokyo data has not been crawled by the VM yet: the
    import replaces Tokyo run records and listing rows, which would corrupt the VM's own
    history and delisting decisions.
    """
    geo = RegionalGeocoder.load()
    con = connect(path)
    if con.execute("SELECT 1 FROM tasks WHERE prefecture='tokyo' LIMIT 1").fetchone():
        con.close()
        raise ValueError("Tokyo is crawled by the VM in this database; refusing to import")
    if source_commit and get_meta(con, "tokyo_commit") == source_commit:
        con.close()
        return {"changed": False}
    count = 0
    with con:
        load_places(con, geo)
        for category in CATEGORIES:
            for raw in iter_csv(data / "listings" / f"{category}.csv"):
                row = record(raw, geo, "tokyo")
                old = con.execute(
                    "SELECT * FROM listings WHERE category=? AND listing_id=?",
                    (category, raw["listing_id"]),
                ).fetchone()
                if old and old["last_seen"] > raw["last_seen"]:
                    continue
                digest = fingerprint(row)
                if not old or old["fingerprint"] != digest:
                    save_version(con, row, raw["last_seen"] if old else raw["first_seen"])
                con.execute(
                    f"INSERT OR REPLACE INTO listings({ATTR_SQL},"
                    "first_seen,last_seen,status,delisted_on,fingerprint) "
                    f"VALUES ({','.join('?' for _ in ATTRS)},?,?,?,?,?)",
                    [row[k] for k in ATTRS]
                    + [
                        raw["first_seen"],
                        raw["last_seen"],
                        raw["status"],
                        raw.get("delisted_on") or None,
                        digest,
                    ],
                )
                count += 1
        for source in sorted((data / "archive").glob("*.csv")):
            for raw in iter_csv(source):
                if con.execute(
                    "SELECT 1 FROM listings WHERE category=? AND listing_id=?",
                    (raw["category"], raw["listing_id"]),
                ).fetchone():
                    continue
                row = record(raw, geo, "tokyo")
                save_version(con, row, raw["first_seen"])
                con.execute(
                    f"INSERT INTO listings({ATTR_SQL},"
                    "first_seen,last_seen,status,delisted_on,fingerprint) "
                    f"VALUES ({','.join('?' for _ in ATTRS)},?,?,'inactive',?,?)",
                    [row[k] for k in ATTRS]
                    + [raw["first_seen"], raw["last_seen"], raw["delisted_on"], fingerprint(row)],
                )
        for source in sorted((data / "events").glob("*.csv")):
            for e in iter_csv(source):
                con.execute(
                    "INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        e["date"],
                        e["category"],
                        e["listing_id"],
                        "tokyo",
                        e["type"],
                        number(e.get("price_min_old")),
                        number(e.get("price_min")),
                        "[]",
                        number(e.get("price_max_old")),
                        number(e.get("price_max")),
                    ),
                )
        for source in sorted((data / "counts").glob("*.csv")):
            con.executemany(
                "INSERT OR REPLACE INTO counts VALUES (?,?,?,?,?,?)",
                (
                    (
                        r["date"],
                        "tokyo",
                        r["category"],
                        r["area_code"],
                        r["area_name"],
                        int(r["count"]),
                    )
                    for r in iter_csv(source)
                ),
            )
        for r in iter_csv(data / "runs.csv"):
            con.execute(
                "INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?)",
                (
                    r["date"],
                    "tokyo",
                    r["status"],
                    int(r["planned_pages"] or 0),
                    int(r["fetched_pages"] or 0),
                    now_jst().isoformat(),
                    r.get("stop_reason"),
                ),
            )
        # Legacy price events provide real price history; the other legacy attributes are
        # the latest known values, matching the original site's reconstruction semantics.
        copies = ",".join(
            "p.price AS price_min"
            if k == "price_min"
            else "p.price_max AS price_max"
            if k == "price_max"
            else f"l.{k}"
            for k in ATTRS
        )
        con.execute(f"""INSERT OR IGNORE INTO versions({ATTR_SQL},valid_from,valid_to)
            WITH prices AS (
              SELECT category,listing_id,date,MAX(price_new) AS price,
              MAX(price_new_max) AS price_max FROM events
              WHERE prefecture='tokyo' AND kind IN ('new','price_change','relisted')
              GROUP BY category,listing_id,date
            ), p AS (
              SELECT *,LEAD(date) OVER(PARTITION BY category,listing_id ORDER BY date) AS next_day
              FROM prices
            ) SELECT {copies},p.date,p.next_day FROM p JOIN listings l
              ON l.category=p.category AND l.listing_id=p.listing_id""")
        # Close intervals including an initial row already present at first_seen.
        con.execute("""UPDATE versions AS v SET valid_to=(SELECT MIN(w.valid_from) FROM versions w
                       WHERE w.category=v.category AND w.listing_id=v.listing_id
                       AND w.valid_from>v.valid_from) WHERE v.prefecture='tokyo'""")
        # Ensure the actual price at each legacy price event supersedes the initial row.
        con.execute("""UPDATE versions AS v SET price_min=(SELECT MAX(e.price_new) FROM events e
                    WHERE e.category=v.category AND e.listing_id=v.listing_id
                    AND e.date=v.valid_from
                    AND e.kind IN ('new','price_change','relisted'))
                    ,price_max=(SELECT MAX(e.price_new_max) FROM events e
                    WHERE e.category=v.category AND e.listing_id=v.listing_id
                    AND e.date=v.valid_from
                    AND e.kind IN ('new','price_change','relisted'))
                    WHERE v.prefecture='tokyo' AND EXISTS(SELECT 1 FROM events e
                    WHERE e.category=v.category AND e.listing_id=v.listing_id
                    AND e.date=v.valid_from
                    AND e.kind IN ('new','price_change','relisted'))""")
        state_file = data / "state.json"
        if state_file.exists():
            old_state = json.loads(state_file.read_text(encoding="utf-8"))
            offsets = get_meta(con, "offsets", {})
            offsets.update(old_state.get("offsets", {}))
            set_meta(con, "offsets", offsets)
        set_meta(con, "tokyo_commit", source_commit)
        set_meta(con, "tokyo_synced_at", now_jst().isoformat())
        revision(con)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    return {"changed": True, "listings": count, "source_commit": source_commit}


def delist(con: sqlite3.Connection, day: str, prefecture: str) -> int:
    cutoff = (date.fromisoformat(day) - timedelta(days=15)).isoformat()
    rows = con.execute(
        "SELECT * FROM listings WHERE prefecture=? AND status='active' AND last_seen<=?",
        (prefecture, cutoff),
    )
    count = 0
    for row in rows:
        completed = con.execute(
            "SELECT COUNT(*) FROM runs WHERE prefecture=? AND date>? AND date<=? "
            "AND status='completed'",
            (prefecture, row["last_seen"], day),
        ).fetchone()[0]
        if completed < 13:
            continue
        con.execute(
            "UPDATE listings SET status='inactive',delisted_on=? WHERE category=? AND listing_id=?",
            (day, row["category"], row["listing_id"]),
        )
        event(con, day, row, "delisted", row)
        count += 1
    return count
