"""Read-only aggregate queries. Individual listing records are never returned."""

from __future__ import annotations

import math
import sqlite3
import statistics
import time
from contextvars import ContextVar
from dataclasses import asdict
from datetime import date, timedelta

from suumoviz.categories import CATEGORIES
from suumoviz.vm.db import get_meta
from suumoviz.vm.regions import PREFECTURES

MIN_SAMPLE = 3
CANCEL_CHECK = ContextVar("query_cancel_check", default=lambda: False)
LEVEL_COLUMNS = {"city": "city_code", "town": "town_code", "chome": "chome_code"}


class Median:
    def __init__(self):
        self.values = []

    def step(self, value):
        if value is not None:
            self.values.append(value)

    def finalize(self):
        return statistics.median(self.values) if self.values else None


def prepare(con: sqlite3.Connection):
    con.create_aggregate("median", 1, Median)
    deadline = time.monotonic() + 20
    cancelled = CANCEL_CHECK.get()
    con.set_progress_handler(lambda: int(time.monotonic() > deadline or cancelled()), 10000)


def filters(params: dict[str, str], day: str, *, stock: bool = True, area: str | None = None):
    where, args = [], []
    if stock:
        cutoff = (date.fromisoformat(day) - timedelta(days=8)).isoformat()
        where += [
            "v.valid_from<=?",
            "(v.valid_to>? OR v.valid_to IS NULL)",
            "l.first_seen<=?",
            "l.last_seen>=?",
        ]
        args += [day, day, day, cutoff]
    else:
        where += ["v.valid_from<=e.date", "(v.valid_to>e.date OR v.valid_to IS NULL)"]
    pref = params.get("prefecture", "all")
    if pref != "all":
        if pref not in PREFECTURES:
            raise ValueError("地区无效")
        where.append("v.prefecture=?")
        args.append(pref)
    category = params.get("category", "used_condo")
    if category != "all":
        if category not in CATEGORIES:
            raise ValueError("房屋类别无效")
        where.append("v.category=?")
        args.append(category)
    area = area if area is not None else params.get("city", "")
    if area:
        if not area.isascii() or not area.isdigit() or len(area) not in (5, 9, 11):
            raise ValueError("区域代码无效")
        column = {5: "city_code", 9: "town_code", 11: "chome_code"}[len(area)]
        where.append(f"v.{column}=?")
        args.append(area)
    bounds = {}
    for field, column, multiplier, maximum in (
        ("price", "price_min", 10000, 1e8),
        ("area", "area_min", 1, 1e6),
        ("land", "land_min", 1, 1e7),
        ("walk", "walk_min", 1, 300),
        ("age", None, 1, 200),
    ):
        bounds[field] = []
        for suffix, op in (("min", ">="), ("max", "<=")):
            raw = params.get(f"{field}_{suffix}", "")
            if raw == "":
                bounds[field].append(None)
                continue
            try:
                value = float(raw)
            except ValueError as exc:
                raise ValueError("筛选条件必须是数字") from exc
            if not math.isfinite(value) or not 0 <= value <= maximum:
                raise ValueError("筛选数值超出范围")
            bounds[field].append(value)
            if field == "age":
                where.append(
                    f"MAX(0,CAST(substr(?,1,4) AS INT)-CAST(substr(v.built_ym,1,4) AS INT)"
                    f"-(substr(?,6,2)<substr(v.built_ym,6,2))){op}?"
                )
                args += [day, day, value]
            else:
                where.append(f"v.{column}{op}?")
                args.append(value * multiplier)
        low, high = bounds[field]
        if low is not None and high is not None and low > high:
            raise ValueError("最小值不能大于最大值")
    for field in ("station", "line"):
        value = params.get(field, "").strip()
        if value:
            if len(value) > 100:
                raise ValueError("车站或线路过长")
            where.append(f"instr(COALESCE(v.{field},''),?)>0")
            args.append(value)
    layout = params.get("layout", "")
    if layout:
        if layout == "5plus":
            where.append("v.rooms>=5")
        else:
            import re

            if not re.fullmatch(r"[1-9]S?(LDK|DK|K|R)", layout):
                raise ValueError("户型无效")
            where.append("instr('|'||v.layout_keys||'|',?)>0")
            args.append("|" + layout + "|")
    change = params.get("change", "")
    if change:
        kinds = {
            "new": "e2.kind='new'",
            "price_change": "e2.kind='price_change'",
            "price_down": "e2.kind='price_change' AND e2.price_new<e2.price_old",
            "relisted": "e2.kind='relisted'",
            "attribute_change": "e2.kind='attribute_change'",
        }
        if change not in kinds:
            raise ValueError("变动类型无效")
        where.append(
            "EXISTS(SELECT 1 FROM events e2 WHERE e2.category=v.category "
            "AND e2.listing_id=v.listing_id AND e2.date BETWEEN ? AND ? AND " + kinds[change] + ")"
        )
        args += [(date.fromisoformat(day) - timedelta(days=6)).isoformat(), day]
    return " AND ".join(where) or "1", args


def latest(con):
    return (
        con.execute("SELECT MAX(last_seen) FROM listings").fetchone()[0] or date.today().isoformat()
    )


def metadata(con):
    end = latest(con)
    dates = [
        r[0] for r in con.execute("SELECT DISTINCT date FROM runs WHERE completed>0 ORDER BY date")
    ]
    if not dates:
        dates = [end]
    cutoff = (date.fromisoformat(end) - timedelta(days=90)).isoformat()
    dates = [d for i, d in enumerate(dates) if d >= cutoff or i % 7 == 0]
    coverage = []
    for key, pref in PREFECTURES.items():
        count, observed = con.execute(
            "SELECT COUNT(*),MAX(last_seen) FROM listings WHERE prefecture=?", (key,)
        ).fetchone()
        runs = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM runs WHERE prefecture=? ORDER BY date DESC LIMIT 7", (key,)
            )
        ]
        full_days = con.execute(
            "SELECT COUNT(DISTINCT date) FROM runs WHERE prefecture=? "
            "AND status='completed' AND date>=?",
            (key, (date.fromisoformat(end) - timedelta(days=6)).isoformat()),
        ).fetchone()[0]
        coverage.append(
            {
                **asdict(pref),
                "records": count,
                "observed_date": observed,
                "completed_days": full_days,
                "cycle_ready": full_days >= 7,
                "last_run": runs[0] if runs else None,
            }
        )
    return {
        "latest_date": end,
        "dates": dates,
        "revision": get_meta(con, "revision"),
        "prefectures": coverage,
        "min_sample": MIN_SAMPLE,
        "cycle_days": 7,
        "categories": [{"key": k, "label": v.label} for k, v in CATEGORIES.items()],
        "last_crawl": get_meta(con, "last_crawl"),
        "tokyo_synced_at": get_meta(con, "tokyo_synced_at"),
    }


AGGREGATES = """
 COUNT(*) AS count,COUNT(v.price_min) AS n,
 AVG(v.price_min)/10000.0 AS mean,median(v.price_min)/10000.0 AS median,
 COUNT(CASE WHEN v.area_min>0 AND (v.area_max IS NULL OR v.area_min=v.area_max)
 AND (v.price_max IS NULL OR v.price_min=v.price_max) THEN v.price_min/v.area_min END) AS unit_n,
 AVG(CASE WHEN v.area_min>0 AND (v.area_max IS NULL OR v.area_min=v.area_max)
 AND (v.price_max IS NULL OR v.price_min=v.price_max)
 THEN v.price_min/v.area_min END)/10000.0 AS unit_mean,
 median(CASE WHEN v.area_min>0 AND (v.area_max IS NULL OR v.area_min=v.area_max)
 AND (v.price_max IS NULL OR v.price_min=v.price_max)
 THEN v.price_min/v.area_min END)/10000.0 AS unit_median
"""
JOIN = " FROM versions v JOIN listings l ON l.category=v.category AND l.listing_id=v.listing_id "


def values(row):
    result = dict(row)
    for field, denominator in (
        ("mean", "n"),
        ("median", "n"),
        ("unit_mean", "unit_n"),
        ("unit_median", "unit_n"),
    ):
        result[field] = (
            round(result[field], 1)
            if result[denominator] >= MIN_SAMPLE and result[field] is not None
            else None
        )
    return result


def selected_day(con, params):
    day = params.get("date") or latest(con)
    try:
        date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError("日期无效") from exc
    first = con.execute("SELECT MIN(first_seen) FROM listings").fetchone()[0]
    if len(day) != 10 or day > latest(con) or (first and day < first):
        raise ValueError("日期超出范围")
    return day


def explore(con, params):
    prepare(con)
    day = selected_day(con, params)
    level = params.get("level", "city")
    if level not in LEVEL_COLUMNS:
        raise ValueError("地图层级无效")
    where, args = filters(params, day)
    col = LEVEL_COLUMNS[level]
    rows = [
        values(r)
        for r in con.execute(
            f"SELECT v.{col} AS code,{AGGREGATES}{JOIN} WHERE {where} "
            f"AND v.{col} IS NOT NULL GROUP BY v.{col}",
            args,
        )
    ]
    summary = values(con.execute(f"SELECT {AGGREGATES}{JOIN} WHERE {where}", args).fetchone())
    names = {
        r["code"]: dict(r) for r in con.execute("SELECT * FROM places WHERE level=?", (level,))
    }
    for row in rows:
        info = names.get(row["code"], {})
        row.update(
            name=info.get("name", row["code"]),
            latitude=info.get("latitude"),
            longitude=info.get("longitude"),
        )
    area = params.get("selected", "")
    selected = None
    if area:
        selected_where, selected_args = filters(params, day, area=area)
        selected = values(
            con.execute(
                f"SELECT {AGGREGATES}{JOIN} WHERE {selected_where}", selected_args
            ).fetchone()
        )
    # Event filters use the attributes on the event date, including delisted listings.
    event_where, event_args = filters(
        {k: v for k, v in params.items() if k != "change"}, day, stock=False, area=area or None
    )
    start = (date.fromisoformat(day) - timedelta(days=6)).isoformat()
    changes = {
        "new": 0,
        "price_change": 0,
        "price_down": 0,
        "price_up": 0,
        "delisted": 0,
        "relisted": 0,
        "attribute_change": 0,
    }
    for row in con.execute(
        "SELECT e.kind,COUNT(*) n,SUM(CASE WHEN e.price_new<e.price_old THEN 1 ELSE 0 END) downs,"
        "SUM(CASE WHEN e.price_new>e.price_old THEN 1 ELSE 0 END) ups FROM events e "
        "JOIN versions v ON v.category=e.category AND v.listing_id=e.listing_id "
        f"WHERE e.date BETWEEN ? AND ? AND {event_where} GROUP BY e.kind",
        [start, day, *event_args],
    ):
        changes[row["kind"]] = row["n"]
        if row["kind"] == "price_change":
            changes.update(price_down=row["downs"], price_up=row["ups"])
    return {
        "date": day,
        "level": level,
        "rows": rows,
        "summary": summary,
        "selected": selected,
        "changes": changes,
        "change_start": start,
        "min_sample": MIN_SAMPLE,
    }


def history(con, params):
    prepare(con)
    area = params.get("selected") or None
    filters(params, latest(con), area=area)  # validate even while a new region is warming up
    requested = params.get("prefecture", "all")
    regions = [requested] if requested != "all" else list(PREFECTURES)
    area_code = area or params.get("city")
    if requested == "all" and area_code:
        regions = [key for key in regions if area_code.startswith(PREFECTURES[key].code)]
    starts = []
    waiting = "所选地区仍在首轮采集中。积累完整轮转及 9 天观测后，再显示可比较的历史走势。"
    for pref in regions:
        completed = {
            r[0]
            for r in con.execute(
                "SELECT date FROM runs WHERE prefecture=? AND status='completed'", (pref,)
            )
        }
        first = next(
            (
                d
                for d in sorted(completed)
                if all(
                    (date.fromisoformat(d) + timedelta(days=i)).isoformat() in completed
                    for i in range(7)
                )
            ),
            None,
        )
        if first is None:
            return {"points": [], "note": waiting}
        starts.append((date.fromisoformat(first) + timedelta(days=8)).isoformat())
    if not starts:
        return {"points": [], "note": "当前区域没有可比较的历史数据。"}
    common_start = max(starts)
    dates = [d for d in metadata(con)["dates"] if d >= common_start]
    if not dates:
        return {"points": [], "note": waiting}
    points = []
    for day in dates:
        where, args = filters(params, day, area=area)
        row = con.execute(f"SELECT {AGGREGATES}{JOIN} WHERE {where}", args).fetchone()
        points.append({"date": day, **values(row)})
    return {"points": points}


def options(con, params):
    prepare(con)
    day = latest(con)
    subset = {k: params[k] for k in ("prefecture", "category", "city") if k in params}
    where, args = filters(subset, day)
    stations = [
        r[0]
        for r in con.execute(
            f"SELECT DISTINCT v.station {JOIN} WHERE {where} "
            "AND v.station IS NOT NULL ORDER BY v.station LIMIT 3000",
            args,
        )
    ]
    lines = [
        r[0]
        for r in con.execute(
            f"SELECT DISTINCT v.line {JOIN} WHERE {where} "
            "AND v.line IS NOT NULL ORDER BY v.line LIMIT 500",
            args,
        )
    ]
    cities = [
        dict(r)
        for r in con.execute(
            "SELECT code,name,latitude,longitude FROM places WHERE level='city' ORDER BY code"
        )
    ]
    pref = params.get("prefecture", "all")
    if pref in PREFECTURES:
        cities = [c for c in cities if c["code"].startswith(PREFECTURES[pref].code)]
    return {"cities": cities, "stations": stations, "lines": lines}


ROUTES = {
    "/api/meta": lambda con, _: metadata(con),
    "/api/explore": explore,
    "/api/history": history,
    "/api/options": options,
}
