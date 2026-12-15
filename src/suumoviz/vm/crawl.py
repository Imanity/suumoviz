"""Resumable list-only crawl with one global rate limiter and per-page transactions.

``buy`` fetches the for-sale categories on a 7-day rotation and ``rent`` the rental list
on a 14-day rotation. Both share the cooldown after a refusal. Each finished run updates
the listings on sale, marks listings gone and rewrites the area snapshot of the day.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, datetime

from suumoviz.categories import CATEGORIES
from suumoviz.fetch import Blocked, BudgetExceeded, CrawlError, Fetcher
from suumoviz.quality import check_quality
from suumoviz.robots import Robots
from suumoviz.rotation import assign_offsets, build_combos, plan_day
from suumoviz.state import State, now_jst
from suumoviz.vm import rent
from suumoviz.vm.db import (
    connect,
    delist,
    get_meta,
    listing_row,
    load_places,
    observe,
    purge,
    set_meta,
    stock_row,
)
from suumoviz.vm.markets import MARKETS
from suumoviz.vm.parse import parse_list
from suumoviz.vm.regions import (
    PREFECTURES,
    RegionalGeocoder,
    city_url,
    list_url,
    parse_city,
)
from suumoviz.vm.snapshot import write_snapshot

BUDGETS = {"buy": (500, 55 * 60), "rent": (650, 60 * 60)}


def check_page_quality(page, rows):
    quality = check_quality([page], rows)
    # The legacy gate tolerates a small proportion of short pages in a whole run.
    # A one-page transaction must not inherit its allowance of one bad page.
    total = int(page["total"] or 0)
    expected = min(100, max(0, total - (int(page["page"]) - 1) * 100))
    if int(page["items"]) != expected:
        quality.problems.append("page_item_count_mismatch")
    return quality


def plan_buy(con, fetcher, robots, prefectures, day, stamp):
    grouped = {key: [] for key in CATEGORIES}
    for pref in prefectures:
        for key, category in CATEGORIES.items():
            url = city_url(category, pref)
            if not robots.allowed(url):
                raise Blocked("robots_disallow")
            areas = parse_city(fetcher.get(url).body, category, pref)
            if not areas or not any(a.count for a in areas):
                raise CrawlError(f"unknown_city_layout:{pref}:{key}")
            if any(a.count > 0 and not a.slug for a in areas):
                raise CrawlError(f"missing_city_links:{pref}:{key}")
            grouped[key].extend(areas)
            with con:
                con.executemany(
                    "INSERT OR REPLACE INTO counts VALUES (?,?,?,?,?,?)",
                    ((stamp, pref, key, a.code, a.name, a.count) for a in areas),
                )
    combos = build_combos(grouped)
    offsets = assign_offsets(combos, get_meta(con, "offsets", {}))
    by_code = {p.code: key for key, p in PREFECTURES.items()}
    with con:
        set_meta(con, "offsets", offsets)
    return [
        (
            by_code[task.area_code[:2]],
            task.category,
            task.area_code,
            task.page,
            list_url(CATEGORIES[task.category], by_code[task.area_code[:2]], task.slug, task.page),
            task.expected_total,
        )
        for task in plan_day(combos, offsets, day)
    ]


def plan_rent(con, fetcher, robots, prefectures, day, stamp):
    areas = []
    for pref in prefectures:
        url = rent.city_url(pref)
        if not robots.allowed(url):
            raise Blocked("robots_disallow")
        found = rent.parse_rent_city(fetcher.get(url).body, pref)
        if not found or not any(a.count for a in found):
            raise CrawlError(f"unknown_city_layout:{pref}:rent")
        if any(a.count > 0 and not a.slug for a in found):
            raise CrawlError(f"missing_city_links:{pref}:rent")
        with con:
            con.executemany(
                "INSERT OR REPLACE INTO counts VALUES (?,?,?,?,?,?)",
                ((stamp, pref, "rent", a.code, a.name, a.count) for a in found),
            )
        areas += [(pref, a) for a in found if a.count > 0 and a.slug]
    pages = get_meta(con, "rent_pages", {})
    offsets = rent.assign_offsets([a for _, a in areas], pages, get_meta(con, "rent_offsets", {}))
    with con:
        set_meta(con, "rent_offsets", offsets)
    prefecture = {a.code: pref for pref, a in areas}
    return [
        (
            prefecture[area.code],
            "rent",
            area.code,
            page,
            rent.list_url(prefecture[area.code], area.slug, page),
            area.count,
        )
        for area, page in rent.plan([a for _, a in areas], pages, offsets, day)
    ]


def buy_rows(body, task, geo):
    page = parse_list(body, CATEGORIES[task["category"]])
    page_row = {
        "status": "ok",
        "category": task["category"],
        "area_code": task["area_code"],
        "page": str(task["page"]),
        "total": str(page.total or 0),
        "expected_total": str(task["expected_total"]),
        "items": str(len(page.listings)),
    }
    rows = []
    for item in page.listings:
        raw = asdict(item)
        raw["area_code"] = task["area_code"]
        # The legacy quality gate expects CSV strings.
        rows.append({k: "" if v is None else str(v) for k, v in raw.items()})
    quality = check_page_quality(page_row, rows)
    if not quality.ok:
        raise CrawlError("quality:" + quality.summary())
    if len({r["listing_id"] for r in rows}) != len(rows):
        raise CrawlError("duplicate_listing_ids")
    return [listing_row(raw, geo, task["prefecture"]) for raw in rows], None


def rent_rows(body, task, geo, day):
    page = rent.parse_rent(body, day)
    problems = rent.check_rent_page(page, task["page"], task["expected_total"])
    if problems:
        raise CrawlError("quality:" + ";".join(problems[:10]))
    rows = []
    for room in page.rooms:
        rows.append(
            stock_row(
                category="rent",
                key=room.key,
                prefecture=task["prefecture"],
                area_code=task["area_code"],
                address=room.address,
                price=room.price,
                price_max=None,
                area=room.area,
                area_max=None,
                layout=room.layout,
                built=room.built,
                geo=geo,
            )
        )
    return rows, (None if page.empty else page.last_page)


def crawl(
    database,
    prefectures: tuple[str, ...],
    *,
    market: str = "buy",
    day: date | None = None,
    max_pages: int | None = None,
    fetcher: Fetcher | None = None,
    geocoder: RegionalGeocoder | None = None,
    log=print,
) -> dict:
    if not prefectures or set(prefectures) - PREFECTURES.keys():
        raise ValueError("unknown prefectures")
    if market not in MARKETS:
        raise ValueError("unknown market")
    spec = MARKETS[market]
    day = day or now_jst().date()
    stamp = day.isoformat()
    con = connect(database)
    raw_state = get_meta(con, "crawler_state", {})
    state = State(
        cooldown_until=datetime.fromisoformat(raw_state["cooldown_until"])
        if raw_state.get("cooldown_until")
        else None,
        blocks=[datetime.fromisoformat(b) for b in raw_state.get("blocks", [])],
    )
    if state.in_cooldown(now_jst()):
        con.close()
        return {"market": market, "status": "cooldown", **raw_state}
    # The timer runs a second time each morning to retry failed pages; a finished day needs
    # no further requests.
    finished = con.execute(
        f"SELECT COUNT(*) FROM {spec.runs} WHERE date=? AND status='completed' "
        "AND prefecture IN (" + ",".join("?" for _ in prefectures) + ")",
        [stamp, *prefectures],
    ).fetchone()[0]
    if max_pages is None and finished == len(set(prefectures)):
        result = {
            "market": market,
            "date": stamp,
            "status": "completed",
            "requests": 0,
            "completed_pages": 0,
            "failed_pages": 0,
            "reason": "already_completed",
        }
        try:
            # A snapshot that failed after the day finished is written by the retry.
            if not has_snapshot(con, market, stamp):
                with con:
                    result["snapshot"] = write_snapshot(con, spec, stamp)
        finally:
            con.close()
        return result
    max_requests, max_seconds = BUDGETS[market]
    fetcher = fetcher or Fetcher(interval=5, max_requests=max_requests, max_seconds=max_seconds)
    geo = geocoder or RegionalGeocoder.load()
    with con:
        if not con.execute("SELECT 1 FROM places LIMIT 1").fetchone():
            load_places(con, geo)
    completed, failed, chosen, observed = 0, 0, 0, 0
    stop_reason = None
    status = "completed"
    try:
        robots = Robots(fetcher.get("https://suumo.jp/robots.txt").text(), "SuumoViz")
        planner = plan_buy if market == "buy" else plan_rent
        planned = planner(con, fetcher, robots, prefectures, day, stamp)
        with con:
            for pref, category, area_code, page, url, expected in planned:
                if not robots.allowed(url):
                    raise Blocked("robots_disallow")
                con.execute(
                    "INSERT OR IGNORE INTO tasks("
                    "date,prefecture,category,area_code,page,url,expected_total) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (stamp, pref, category, area_code, page, url, expected),
                )
        marks = ",".join("?" for _ in spec.categories)
        remaining = list(
            con.execute(
                "SELECT * FROM tasks WHERE date=? AND status!='ok' "
                f"AND category IN ({marks}) "
                "AND prefecture IN (" + ",".join("?" for _ in prefectures) + ") "
                "ORDER BY prefecture,category,area_code,page",
                [stamp, *spec.categories, *prefectures],
            )
        )
        chosen = len(remaining) if max_pages is None else min(max_pages, len(remaining))
        consecutive = 0
        for task in remaining[:chosen]:
            try:
                body = fetcher.get(task["url"]).body
                if market == "buy":
                    rows, last_page = buy_rows(body, task, geo)
                else:
                    rows, last_page = rent_rows(body, task, geo, day)
                with con:
                    for row in rows:
                        observe(con, row, stamp)
                    if last_page is not None:
                        pages = get_meta(con, "rent_pages", {})
                        pages[task["area_code"]] = last_page
                        set_meta(con, "rent_pages", pages)
                    con.execute(
                        "UPDATE tasks SET status='ok',items=?,error=NULL,updated_at=? "
                        "WHERE date=? AND prefecture=? AND category=? AND area_code=? AND page=?",
                        (
                            len(rows),
                            now_jst().isoformat(),
                            stamp,
                            task["prefecture"],
                            task["category"],
                            task["area_code"],
                            task["page"],
                        ),
                    )
                completed += 1
                observed += len(rows)
                consecutive = 0
                log(
                    json.dumps(
                        {
                            "page": completed,
                            "prefecture": task["prefecture"],
                            "category": task["category"],
                            "items": len(rows),
                        }
                    ),
                    flush=True,
                )
            except (Blocked, BudgetExceeded):
                raise
            except CrawlError as exc:
                failed += 1
                consecutive += 1
                with con:
                    con.execute(
                        "UPDATE tasks SET status='error',error=?,updated_at=? "
                        "WHERE date=? AND prefecture=? AND category=? AND area_code=? AND page=?",
                        (
                            exc.reason,
                            now_jst().isoformat(),
                            stamp,
                            task["prefecture"],
                            task["category"],
                            task["area_code"],
                            task["page"],
                        ),
                    )
                if consecutive >= 3:
                    raise CrawlError("three_consecutive_failures:" + exc.reason) from exc
        status = "partial" if failed else "limited" if chosen < len(remaining) else "completed"
    except Blocked as exc:
        state.start_cooldown(now_jst(), exc.reason, exc.retry_after)
        with con:
            set_meta(
                con,
                "crawler_state",
                {
                    "cooldown_until": state.cooldown_until.isoformat(),
                    "reason": exc.reason,
                    "blocks": [b.isoformat() for b in state.blocks],
                },
            )
        status, stop_reason = "blocked", exc.reason
    except CrawlError as exc:
        status, stop_reason = "partial", exc.reason
    finally:
        with con:
            marks = ",".join("?" for _ in spec.categories)
            for pref in prefectures:
                counts = {
                    r["status"]: r["n"]
                    for r in con.execute(
                        "SELECT status,COUNT(*) n FROM tasks WHERE date=? AND prefecture=? "
                        f"AND category IN ({marks}) GROUP BY status",
                        (stamp, pref, *spec.categories),
                    )
                }
                total = sum(counts.values())
                ok = counts.get("ok", 0)
                pref_status = (
                    "completed"
                    if total and total == ok
                    else status
                    if status != "completed"
                    else "partial"
                )
                con.execute(
                    f"INSERT OR REPLACE INTO {spec.runs} VALUES (?,?,?,?,?,?,?)",
                    (stamp, pref, pref_status, total, ok, now_jst().isoformat(), stop_reason),
                )
                if pref_status == "completed":
                    delist(con, stamp, pref, spec)
            purge(con, stamp, spec)
            result = {
                "market": market,
                "date": stamp,
                "status": status,
                "requests": fetcher.requests,
                "completed_pages": completed,
                "failed_pages": failed,
                "observed": observed,
                "reason": stop_reason,
            }
            crawls = get_meta(con, "last_crawl", {})
            if not isinstance(crawls, dict) or set(crawls) - MARKETS.keys():
                crawls = {}  # the single-crawl record of earlier releases
            crawls[market] = result
            set_meta(con, "last_crawl", crawls)
        # Its own transaction: a failed snapshot must not undo the run records above, or the
        # retry would plan the finished day again and fail the same way.
        try:
            if completed or not has_snapshot(con, market, stamp):
                with con:
                    result["snapshot"] = write_snapshot(con, spec, stamp)
        finally:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            con.close()
    return result


def has_snapshot(con, market: str, day: str) -> bool:
    return bool(
        con.execute(
            "SELECT 1 FROM snapshot_dates WHERE market=? AND date=?", (market, day)
        ).fetchone()
    )
