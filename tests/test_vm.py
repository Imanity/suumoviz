from __future__ import annotations

from datetime import date

import pytest
from helpers import FakeClock, FakeSuumo, make_fetcher

from suumoviz.categories import CATEGORIES
from suumoviz.fetch import Response
from suumoviz.state import now_jst
from suumoviz.vm.api import explore, filters, history, metadata
from suumoviz.vm.crawl import check_page_quality, crawl
from suumoviz.vm.db import connect, get_meta, record, upsert
from suumoviz.vm.regions import RegionalGeocoder, list_url, parse_city


@pytest.fixture(scope="module")
def geo():
    return RegionalGeocoder.load()


def listing(geo, ident="1", price="50000000", pref="tokyo", **kwargs):
    raw = {
        "listing_id": ident,
        "category": "used_condo",
        "price_min": price,
        "area_min": "50",
        "layout": "2LDK",
        "station": "新宿",
        "line": "JR山手線",
        "built_ym": "2000-12",
        "walk_min": "8",
        "area_code": "13104",
        "address": "東京都新宿区西新宿1",
        **kwargs,
    }
    return record(raw, geo, pref)


def test_all_regions_geocode_and_urls(geo, fixture_bytes):
    assert geo.locate("神奈川県横浜市鶴見区鶴見中央1").city_code == "14101"
    assert geo.locate("埼玉県さいたま市浦和区高砂1").city_code == "11107"
    assert geo.locate("千葉県千葉市中央区新町").city_code == "12101"
    for address in ("神奈川県横浜市鶴見区鶴見中央1", "埼玉県さいたま市浦和区高砂1"):
        assert geo.area_codes(geo.locate(address))[2]
    source = (
        fixture_bytes("city_used_condo.html")
        .replace(b"/tokyo/", b"/kanagawa/")
        .replace(b"13112", b"14101")
    )
    areas = parse_city(source, CATEGORIES["used_condo"], "kanagawa")
    assert any(a.code == "14101" and a.slug for a in areas)
    assert "/kanagawa/sc_tsurumi/" in list_url(
        CATEGORIES["used_condo"], "kanagawa", "sc_tsurumi", 2
    )


def test_versioning_combination_filters_and_minimum_sample(tmp_path, geo):
    con = connect(tmp_path / "db.sqlite")
    with con:
        for i in range(3):
            upsert(con, listing(geo, str(i)), "2026-12-08")
        upsert(con, listing(geo, "9", "80000000", layout="3LDK", station="渋谷"), "2026-12-08")
        upsert(con, listing(geo, "0", "40000000", layout="1LDK"), "2026-12-09")
    query = {
        "date": "2026-12-08",
        "price_min": "4000",
        "price_max": "6000",
        "layout": "2LDK",
        "area_min": "40",
        "area_max": "60",
        "station": "新宿",
        "walk_max": "10",
        "age_max": "26",
    }
    old = explore(con, query)
    assert old["summary"]["count"] == 3
    assert old["summary"]["mean"] == 5000
    assert old["summary"]["unit_mean"] == 100
    new = explore(con, {**query, "date": "2026-12-09"})
    assert new["summary"]["count"] == 2
    assert new["summary"]["mean"] is None
    assert new["summary"]["unit_mean"] is None
    assert new["changes"]["price_down"] == 0  # the changed listing no longer matches 2LDK
    changes = explore(con, {"date": "2026-12-09"})["changes"]
    assert changes["price_down"] == 1
    assert changes["attribute_change"] == 1
    assert not any(k in old["rows"][0] for k in ("listing_id", "address", "path"))
    # Replaying an identical observation creates neither new versions nor events.
    before = con.execute("SELECT COUNT(*) FROM versions").fetchone()[0]
    with con:
        upsert(con, listing(geo, "0", "40000000", layout="1LDK"), "2026-12-09")
    assert con.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == before
    assert con.execute("SELECT COUNT(*) FROM events WHERE kind='price_change'").fetchone()[0] == 1
    con.close()


@pytest.mark.parametrize(
    "params",
    [
        {"price_min": "nan"},
        {"price_min": "Infinity"},
        {"price_min": "6000", "price_max": "4000"},
        {"prefecture": "unknown"},
        {"city": "13104 OR 1=1"},
        {"category": "bad"},
        {"layout": "' OR 1=1"},
        {"age_max": "-1"},
    ],
)
def test_invalid_filters(params):
    with pytest.raises(ValueError):
        filters(params, "2026-12-09")


def test_empty_listing_cards_cannot_be_checkpointed_as_success():
    page = {
        "status": "ok",
        "category": "used_condo",
        "area_code": "13104",
        "page": "1",
        "total": "100",
        "expected_total": "100",
        "items": "0",
    }
    assert "page_item_count_mismatch" in check_page_quality(page, []).problems


def test_history_keeps_a_common_coverage_start(tmp_path, geo):
    con = connect(tmp_path / "db.sqlite")
    with con:
        upsert(con, listing(geo), "2026-11-01")
        upsert(con, listing(geo), "2026-11-09")
        con.executemany(
            "INSERT INTO runs VALUES (?,?,?,?,?,?,?)",
            [(f"2026-11-{day:02d}", "tokyo", "completed", 1, 1, "", None) for day in range(1, 10)],
        )
    # Existing Tokyo history remains available after its full rotation and grace period.
    tokyo = history(con, {"prefecture": "tokyo"})
    assert [p["date"] for p in tokyo["points"]] == ["2026-11-09"]
    # Adding an unobserved region cannot create a false cross-region price jump.
    combined = history(con, {"prefecture": "all"})
    assert combined["points"] == []
    assert combined["note"]
    # An individual Tokyo area can still be inspected with the all-region selector.
    selected = history(con, {"prefecture": "all", "selected": "13104"})
    assert selected["points"] == tokyo["points"]
    con.close()


def test_cancelled_queries_interrupt_sqlite(tmp_path):
    import sqlite3

    from suumoviz.vm.api import CANCEL_CHECK, prepare

    con = connect(tmp_path / "db.sqlite")
    token = CANCEL_CHECK.set(lambda: True)
    try:
        prepare(con)
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            con.execute(
                "WITH RECURSIVE seq(x) AS (VALUES(1) UNION ALL SELECT x+1 "
                "FROM seq WHERE x<1000000) SELECT SUM(x) FROM seq"
            ).fetchone()
    finally:
        CANCEL_CHECK.reset(token)
        con.close()


def test_new_house_completion_date_stays_list_only(fixture_bytes):
    from lxml import html

    from suumoviz.parse.listing import UNIT_XPATH
    from suumoviz.vm.parse import parse_list

    doc = html.fromstring(fixture_bytes("list_new_house_setagaya_p1.html"))
    doc.xpath(UNIT_XPATH)[0].append(
        html.fragment_fromstring("<dl><dt>完成時期</dt><dd>2026年12月予定</dd></dl>")
    )
    parsed = parse_list(html.tostring(doc, encoding="utf-8"), CATEGORIES["new_house"])
    assert parsed.listings
    assert parsed.listings[0].built_ym == "2026-12"


def test_page_checkpoint_and_cooldown(tmp_path, geo, monkeypatch):
    from suumoviz.quality import Quality

    monkeypatch.setattr("suumoviz.vm.crawl.check_page_quality", lambda *args: Quality())
    clock = FakeClock()
    server = FakeSuumo(clock)
    database = tmp_path / "db.sqlite"
    day = date(2026, 12, 9)
    first = crawl(
        database,
        ("tokyo",),
        day=day,
        max_pages=1,
        fetcher=make_fetcher(server, clock),
        geocoder=geo,
        log=lambda *a, **kw: None,
    )
    assert first["status"] == "limited"
    con = connect(database)
    done = con.execute("SELECT url FROM tasks WHERE status='ok'").fetchone()[0]
    con.close()
    server.calls.clear()
    server.override = lambda n, url: Response(url, 403, b"blocked") if "/sc_" in url else None
    blocked = crawl(
        database,
        ("tokyo",),
        day=day,
        fetcher=make_fetcher(server, clock),
        geocoder=geo,
        log=lambda *a, **kw: None,
    )
    assert blocked["status"] == "blocked"
    assert done not in server.urls
    assert all("/nc_" not in url for url in server.urls)
    server.calls.clear()
    skipped = crawl(
        database,
        ("tokyo",),
        day=now_jst().date(),
        fetcher=make_fetcher(server, clock),
        geocoder=geo,
    )
    assert skipped["status"] == "cooldown"
    assert not server.urls
    con = connect(database)
    assert get_meta(con, "crawler_state")["cooldown_until"]
    assert metadata(con)["min_sample"] == 3
    con.close()


def test_rejected_page_never_reaches_database(tmp_path, geo):
    clock = FakeClock()
    server = FakeSuumo(clock)
    database = tmp_path / "db.sqlite"
    result = crawl(
        database,
        ("tokyo",),
        day=date(2026, 12, 9),
        max_pages=1,
        fetcher=make_fetcher(server, clock),
        geocoder=geo,
        log=lambda *a, **kw: None,
    )
    # The fixture intentionally serves Chuo's page for another municipality.
    assert result["status"] == "partial"
    con = connect(database)
    assert con.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 0
    error = con.execute("SELECT error FROM tasks WHERE status='error'").fetchone()[0]
    assert error.startswith("quality:")
    con.close()


def test_finished_day_is_not_crawled_again(tmp_path, geo):
    clock = FakeClock()
    server = FakeSuumo(clock)
    database = tmp_path / "db.sqlite"
    con = connect(database)
    with con:
        for pref in ("tokyo", "kanagawa"):
            con.execute("INSERT INTO runs VALUES ('2026-12-09',?,'completed',5,5,'',NULL)", (pref,))
        con.execute("INSERT INTO runs VALUES ('2026-12-09','chiba','partial',5,4,'',NULL)")
    con.close()

    def run(prefectures):
        return crawl(
            database,
            prefectures,
            day=date(2026, 12, 9),
            fetcher=make_fetcher(server, clock),
            geocoder=geo,
            log=lambda *a, **kw: None,
        )

    retry = run(("tokyo", "kanagawa"))
    assert retry["status"] == "completed"
    assert retry["reason"] == "already_completed"
    assert not server.urls
    # An unfinished prefecture still reaches the network.
    run(("tokyo", "chiba"))
    assert server.urls


def test_legacy_import_refuses_a_database_that_crawls_tokyo(tmp_path):
    from suumoviz.vm.db import import_tokyo

    database = tmp_path / "db.sqlite"
    con = connect(database)
    with con:
        con.execute(
            "INSERT INTO tasks(date,prefecture,category,area_code,page,url,expected_total) "
            "VALUES ('2026-12-11','tokyo','used_condo','13101',1,'u',1)"
        )
    con.close()
    with pytest.raises(ValueError, match="refusing"):
        import_tokyo(database, tmp_path / "data")


def test_completed_field_is_not_reported_as_a_change(tmp_path, geo):
    con = connect(tmp_path / "db.sqlite")
    with con:
        upsert(con, listing(geo, built_ym="", category="new_house"), "2026-12-01")
        upsert(con, listing(geo, built_ym="2026-12", category="new_house"), "2026-12-08")
        upsert(con, listing(geo, built_ym="2027-01", category="new_house"), "2026-12-15")
    changes = con.execute(
        "SELECT date,fields FROM events WHERE kind='attribute_change' ORDER BY date"
    ).fetchall()
    assert [tuple(r) for r in changes] == [("2026-12-15", '["built_ym"]')]
    # The completed value is still kept as a new version.
    versions = con.execute("SELECT built_ym FROM versions ORDER BY valid_from").fetchall()
    assert [r[0] for r in versions] == [None, "2026-12", "2027-01"]
    con.close()
