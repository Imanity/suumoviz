"""Resumable list-only crawl with one global rate limiter and per-page transactions."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from suumoviz.categories import CATEGORIES
from suumoviz.fetch import Blocked, BudgetExceeded, CrawlError, Fetcher
from suumoviz.quality import check_quality
from suumoviz.robots import Robots
from suumoviz.rotation import assign_offsets, build_combos, plan_day
from suumoviz.state import State, now_jst
from suumoviz.vm.db import (
    connect,
    delist,
    get_meta,
    load_places,
    record,
    revision,
    set_meta,
    upsert,
)
from suumoviz.vm.parse import parse_list
from suumoviz.vm.regions import (
    PREFECTURES,
    RegionalGeocoder,
    city_url,
    list_url,
    parse_city,
)


def check_page_quality(page, rows):
    quality = check_quality([page], rows)
    # The legacy gate tolerates a small proportion of short pages in a whole run.
    # A one-page transaction must not inherit its allowance of one bad page.
    total = int(page["total"] or 0)
    expected = min(100, max(0, total - (int(page["page"]) - 1) * 100))
    if int(page["items"]) != expected:
        quality.problems.append("page_item_count_mismatch")
    return quality


def crawl(
    database: Path,
    prefectures: tuple[str, ...],
    *,
    day: date | None = None,
    max_pages: int | None = None,
    fetcher: Fetcher | None = None,
    geocoder: RegionalGeocoder | None = None,
    log=print,
) -> dict:
    if not prefectures or set(prefectures) - PREFECTURES.keys():
        raise ValueError("unknown prefectures")
    day = day or now_jst().date()
    stamp = day.isoformat()
    con = connect(database)
    raw_state = get_meta(con, "crawler_state", {})
    from datetime import datetime

    state = State(
        cooldown_until=datetime.fromisoformat(raw_state["cooldown_until"])
        if raw_state.get("cooldown_until")
        else None,
        blocks=[datetime.fromisoformat(b) for b in raw_state.get("blocks", [])],
    )
    if state.in_cooldown(now_jst()):
        con.close()
        return {"status": "cooldown", **raw_state}
    # The timer runs a second time each morning to retry failed pages; a finished day needs
    # no further requests.
    finished = con.execute(
        "SELECT COUNT(*) FROM runs WHERE date=? AND status='completed' AND prefecture IN ("
        + ",".join("?" for _ in prefectures)
        + ")",
        [stamp, *prefectures],
    ).fetchone()[0]
    if max_pages is None and finished == len(set(prefectures)):
        con.close()
        return {
            "date": stamp,
            "status": "completed",
            "requests": 0,
            "completed_pages": 0,
            "failed_pages": 0,
            "reason": "already_completed",
        }
    fetcher = fetcher or Fetcher(interval=5, max_requests=500, max_seconds=55 * 60)
    geo = geocoder or RegionalGeocoder.load()
    with con:
        if not con.execute("SELECT 1 FROM places LIMIT 1").fetchone():
            load_places(con, geo)
    completed, failed, chosen = 0, 0, 0
    stop_reason = None
    status = "completed"
    try:
        robots = Robots(fetcher.get("https://suumo.jp/robots.txt").text(), "SuumoViz")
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
        planned = plan_day(combos, offsets, day)
        with con:
            set_meta(con, "offsets", offsets)
            for task in planned:
                pref = by_code[task.area_code[:2]]
                url = list_url(CATEGORIES[task.category], pref, task.slug, task.page)
                if not robots.allowed(url):
                    raise Blocked("robots_disallow")
                con.execute(
                    "INSERT OR IGNORE INTO tasks("
                    "date,prefecture,category,area_code,page,url,expected_total) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        stamp,
                        pref,
                        task.category,
                        task.area_code,
                        task.page,
                        url,
                        task.expected_total,
                    ),
                )
        remaining = list(
            con.execute(
                "SELECT * FROM tasks WHERE date=? AND status!='ok' "
                "AND prefecture IN (" + ",".join("?" for _ in prefectures) + ") "
                "ORDER BY prefecture,category,area_code,page",
                [stamp, *prefectures],
            )
        )
        chosen = len(remaining) if max_pages is None else min(max_pages, len(remaining))
        consecutive = 0
        for task in remaining[:chosen]:
            try:
                page = parse_list(fetcher.get(task["url"]).body, CATEGORIES[task["category"]])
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
                with con:
                    for raw in rows:
                        upsert(con, record(raw, geo, task["prefecture"]), stamp)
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
                    revision(con)
                completed += 1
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
            for pref in prefectures:
                counts = {
                    r["status"]: r["n"]
                    for r in con.execute(
                        "SELECT status,COUNT(*) n FROM tasks WHERE date=? AND prefecture=? "
                        "GROUP BY status",
                        (stamp, pref),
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
                    "INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?)",
                    (stamp, pref, pref_status, total, ok, now_jst().isoformat(), stop_reason),
                )
                if pref_status == "completed":
                    delist(con, stamp, pref)
            set_meta(
                con,
                "last_crawl",
                {
                    "date": stamp,
                    "status": status,
                    "requests": fetcher.requests,
                    "completed_pages": completed,
                    "failed_pages": failed,
                    "reason": stop_reason,
                },
            )
            revision(con)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
    return {
        "date": stamp,
        "status": status,
        "requests": fetcher.requests,
        "completed_pages": completed,
        "failed_pages": failed,
        "reason": stop_reason,
    }
