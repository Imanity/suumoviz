"""Read-only area statistics from snapshots. Individual listing records are never returned."""

from __future__ import annotations

import math
import re
import sqlite3
import time
from contextvars import ContextVar
from dataclasses import asdict
from datetime import date, timedelta

import numpy as np

from suumoviz.vm.db import LAYOUT_BITS, LAYOUTS, get_meta
from suumoviz.vm.markets import CATEGORY_MARKET, LABELS, MARKETS, Market
from suumoviz.vm.regions import PREFECTURES
from suumoviz.vm.snapshot import CHANGE_DAYS, load, select, snapshot_dates, statistics

MIN_SAMPLE = 3
CANCEL_CHECK = ContextVar("query_cancel_check", default=lambda: False)
LEVEL_DIGITS = {"city": 5, "town": 9, "chome": 11}
VALUE_KEYS = ("count", "n", "mean", "median", "unit_n", "unit_mean", "unit_median")


def prepare(con: sqlite3.Connection):
    deadline = time.monotonic() + 20
    cancelled = CANCEL_CHECK.get()
    con.set_progress_handler(lambda: int(time.monotonic() > deadline or cancelled()), 10000)


def check_cancelled():
    if CANCEL_CHECK.get()():
        raise sqlite3.OperationalError("interrupted")


def filters(params: dict[str, str]) -> dict:
    """Validated query: category, region scope and listing filters."""
    category = params.get("category", "used_condo")
    if category not in CATEGORY_MARKET:
        raise ValueError("房屋类别无效")
    pref = params.get("prefecture", "all")
    if pref != "all" and pref not in PREFECTURES:
        raise ValueError("地区无效")
    scope = params.get("city", "")
    if scope and (not scope.isascii() or not scope.isdigit() or len(scope) not in (5, 9, 11)):
        raise ValueError("区域代码无效")
    if scope and pref != "all" and not scope.startswith(PREFECTURES[pref].code):
        raise ValueError("区域不在所选地区内")
    out = {
        "category": category,
        "market": CATEGORY_MARKET[category].key,
        "prefecture": pref,
        "scope": scope or (PREFECTURES[pref].code if pref != "all" else ""),
    }
    for field, maximum in (("area", 1e5), ("age", 200)):
        bounds = []
        for suffix in ("min", "max"):
            raw = params.get(f"{field}_{suffix}", "")
            if raw == "":
                bounds.append(None)
                continue
            try:
                value = float(raw)
            except ValueError as exc:
                raise ValueError("筛选条件必须是数字") from exc
            if not math.isfinite(value) or not 0 <= value <= maximum:
                raise ValueError("筛选数值超出范围")
            bounds.append(value)
        if None not in bounds and bounds[0] > bounds[1]:
            raise ValueError("最小值不能大于最大值")
        out[field] = tuple(bounds)
    layout = params.get("layout", "")
    if layout and layout not in LAYOUT_BITS:
        raise ValueError("户型无效")
    out["layout"] = LAYOUT_BITS.get(layout, 0)
    return out


def area_code(value: str | None) -> str:
    if value and (not value.isascii() or not value.isdigit() or len(value) not in (5, 9, 11)):
        raise ValueError("区域代码无效")
    return value or ""


def snapshot_rows(con, category: str, day: str, prefix: str):
    if not prefix:
        return con.execute(
            "SELECT place,n,data FROM snapshots WHERE category=? AND date=?", (category, day)
        ).fetchall()
    return con.execute(
        "SELECT place,n,data FROM snapshots WHERE category=? AND date=? AND place>=? AND place<?",
        (category, day, prefix, prefix + ":"),  # ":" sorts right after the digits
    ).fetchall()


def values(stats: dict, *, changes: bool = False) -> dict:
    out = {k: stats[k] for k in VALUE_KEYS}
    if changes:
        out["changes"] = stats["changes"]
    return out


def summarize(con, query: dict, day: str, prefix: str) -> dict:
    market = MARKETS[query["market"]]
    data, _, _ = load(snapshot_rows(con, query["category"], day, prefix))
    check_cancelled()
    data = data[select(data, query, day)]
    return statistics(data, np.zeros(len(data), np.int64), 1, market, MIN_SAMPLE)[0]


def run_records(con, market: Market, prefecture: str, limit: int):
    return [
        dict(r)
        for r in con.execute(
            f"SELECT * FROM {market.runs} WHERE prefecture=? ORDER BY date DESC LIMIT ?",
            (prefecture, limit),
        )
    ]


def history_start(con, market: Market, prefecture: str) -> str | None:
    """First comparable day: a full rotation of completed runs and its grace period."""
    completed = {
        r[0]
        for r in con.execute(
            f"SELECT date FROM {market.runs} WHERE prefecture=? AND status='completed'",
            (prefecture,),
        )
    }
    for day in sorted(completed):
        start = date.fromisoformat(day)
        if all((start + timedelta(days=i)).isoformat() in completed for i in range(market.cycle)):
            return (start + timedelta(days=market.stock_days)).isoformat()
    return None


def metadata(con):
    markets = {}
    for key, market in MARKETS.items():
        dates = snapshot_dates(con, market)
        markets[key] = {
            "dates": dates,
            "latest_date": dates[-1] if dates else None,
            "cycle_days": market.cycle,
            "stock_days": market.stock_days,
        }
    coverage = []
    for key, pref in PREFECTURES.items():
        regions = {}
        for name, market in MARKETS.items():
            latest = markets[name]["latest_date"]
            marks = ",".join("?" for _ in market.categories)
            records, observed = con.execute(
                f"SELECT COUNT(*),MAX(last_seen) FROM stock WHERE prefecture=? "
                f"AND category IN ({marks}) AND gone_on IS NULL AND last_seen>=?",
                (
                    key,
                    *market.categories,
                    (date.fromisoformat(latest) - timedelta(days=market.stock_days)).isoformat()
                    if latest
                    else "9999",
                ),
            ).fetchone()
            runs = run_records(con, market, key, market.cycle)
            end = latest or (runs[0]["date"] if runs else None)
            full_days = (
                con.execute(
                    f"SELECT COUNT(DISTINCT date) FROM {market.runs} WHERE prefecture=? "
                    "AND status='completed' AND date>? AND date<=?",
                    (
                        key,
                        (date.fromisoformat(end) - timedelta(days=market.cycle)).isoformat(),
                        end,
                    ),
                ).fetchone()[0]
                if end
                else 0
            )
            start = history_start(con, market, key)
            regions[name] = {
                "records": records,
                "observed_date": observed,
                "completed_days": full_days,
                "cycle_ready": start is not None,
                "history_start": start,
                "last_run": runs[0] if runs else None,
            }
        coverage.append({**asdict(pref), **regions["buy"], "markets": regions})
    buy = markets["buy"]
    return {
        "latest_date": buy["latest_date"] or markets["rent"]["latest_date"],
        "dates": buy["dates"],
        "markets": markets,
        "revision": get_meta(con, "revision"),
        "prefectures": coverage,
        "min_sample": MIN_SAMPLE,
        "cycle_days": MARKETS["buy"].cycle,
        "categories": [
            {"key": k, "label": LABELS[k], "market": m.key} for k, m in CATEGORY_MARKET.items()
        ],
        "layouts": list(LAYOUTS),
        "last_crawl": get_meta(con, "last_crawl"),
    }


def selected_day(con, market: Market, params) -> str | None:
    dates = snapshot_dates(con, market)
    if not dates:
        return None
    day = params.get("date") or dates[-1]
    if day not in dates:
        # A date of the other market, or one replaced by a later snapshot of the same week.
        earlier = [d for d in dates if d <= day]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not earlier:
            raise ValueError("日期超出范围")
        day = earlier[-1]
    return day


def explore(con, params):
    prepare(con)
    query = filters(params)
    market = MARKETS[query["market"]]
    level = params.get("level", "city")
    if level not in LEVEL_DIGITS:
        raise ValueError("地图层级无效")
    selected = area_code(params.get("selected"))
    day = selected_day(con, market, params)
    if day is None:
        empty = {k: 0 if k in ("count", "n", "unit_n") else None for k in VALUE_KEYS}
        return {
            "date": None,
            "level": level,
            "rows": [],
            "summary": empty,
            "selected": None,
            "changes": {},
            "change_start": None,
            "min_sample": MIN_SAMPLE,
            "note": "该类别尚未完成首次采集。",
        }
    rows = snapshot_rows(con, query["category"], day, query["scope"])
    data, places, index = load(rows)
    check_cancelled()
    keep = select(data, query, day)
    data, index = data[keep], index[keep]
    digits = LEVEL_DIGITS[level]
    codes = sorted({p[:digits] for p in places if len(p) >= digits})
    position = {code: i for i, code in enumerate(codes)}
    row_group = np.array([position.get(p[:digits], -1) for p in places] or [0], np.int64)
    groups = row_group[index] if len(index) else np.zeros(0, np.int64)
    known = groups >= 0
    per_area = statistics(data[known], groups[known], len(codes), market, MIN_SAMPLE)
    summary = statistics(data, np.zeros(len(data), np.int64), 1, market, MIN_SAMPLE)[0]
    chosen = None
    if selected:
        inside = np.array([p.startswith(selected) for p in places] or [False])
        mask = inside[index] if len(index) else np.zeros(0, bool)
        chosen = statistics(data[mask], np.zeros(int(mask.sum()), np.int64), 1, market, MIN_SAMPLE)[
            0
        ]
    names = {r["code"]: r for r in con.execute("SELECT * FROM places WHERE level=?", (level,))}
    out_rows = []
    for code, stats in zip(codes, per_area, strict=True):
        if not stats["count"]:
            continue
        info = names.get(code)
        out_rows.append(
            {
                "code": code,
                "name": info["name"] if info else code,
                "latitude": info["latitude"] if info else None,
                "longitude": info["longitude"] if info else None,
                **values(stats),
            }
        )
    return {
        "date": day,
        "level": level,
        "rows": out_rows,
        "summary": values(summary),
        "selected": values(chosen) if chosen else None,
        "changes": (chosen or summary)["changes"],
        "change_start": (date.fromisoformat(day) - timedelta(days=CHANGE_DAYS - 1)).isoformat(),
        "min_sample": MIN_SAMPLE,
    }


def history(con, params):
    prepare(con)
    query = filters(params)
    market = MARKETS[query["market"]]
    selected = area_code(params.get("selected"))
    prefix = selected or query["scope"]
    regions = [p for p in PREFECTURES.values() if p.code.startswith(prefix[:2])] if prefix else []
    regions = regions or list(PREFECTURES.values())
    starts = [history_start(con, market, p.key) for p in regions]
    if None in starts:
        days = market.cycle
        return {
            "points": [],
            "note": f"所选地区仍在首轮采集中。完成 {days} 天轮转及宽限期后，再显示可比较的走势。",
        }
    dates = [d for d in snapshot_dates(con, market) if d >= max(starts)]
    if not dates:
        return {"points": [], "note": "所选地区尚无可比较的走势。"}
    points = []
    for day in dates:
        points.append({"date": day, **values(summarize(con, query, day, prefix))})
    return {"points": points}


def options(con, params):
    cities = [
        dict(r)
        for r in con.execute(
            "SELECT code,name,latitude,longitude FROM places WHERE level='city' ORDER BY code"
        )
    ]
    pref = params.get("prefecture", "all")
    if pref != "all" and pref not in PREFECTURES:
        raise ValueError("地区无效")
    if pref in PREFECTURES:
        cities = [c for c in cities if c["code"].startswith(PREFECTURES[pref].code)]
    return {"cities": cities}


ROUTES = {
    "/api/meta": lambda con, _: metadata(con),
    "/api/explore": explore,
    "/api/history": history,
    "/api/options": options,
}
