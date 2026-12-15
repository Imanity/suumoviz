from __future__ import annotations

import gzip
import sqlite3
from datetime import date, timedelta

import pytest
from helpers import FIXTURES, FakeClock, FakeSuumo, make_fetcher

from suumoviz import codec
from suumoviz.categories import CATEGORIES
from suumoviz.fetch import Response
from suumoviz.state import now_jst
from suumoviz.vm import rent
from suumoviz.vm.api import explore, filters, history, metadata, options
from suumoviz.vm.crawl import check_page_quality, crawl
from suumoviz.vm.db import (
    LAYOUT_BITS,
    connect,
    delist,
    get_meta,
    layout_mask,
    listing_row,
    months,
    observe,
    purge,
)
from suumoviz.vm.markets import MARKETS
from suumoviz.vm.migrate import drop_legacy, migrate
from suumoviz.vm.regions import RegionalGeocoder, list_url, parse_city
from suumoviz.vm.snapshot import decode, encode, snapshot_dates, write_snapshot

BUY, RENT = MARKETS["buy"], MARKETS["rent"]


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
        "built_ym": "2000-12",
        "area_code": "13104",
        "address": "東京都新宿区西新宿1",
        **kwargs,
    }
    return listing_row(raw, geo, pref)


def days(start: str, count: int) -> list[str]:
    first = date.fromisoformat(start)
    return [(first + timedelta(days=i)).isoformat() for i in range(count)]


def completed_runs(con, prefecture, dates, table="runs"):
    con.executemany(
        f"INSERT OR REPLACE INTO {table} VALUES (?,?,'completed',1,1,'',NULL)",
        [(d, prefecture) for d in dates],
    )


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


def test_layout_masks():
    assert layout_mask("3LDK+S（納戸）") == LAYOUT_BITS["3LDK"]
    assert layout_mask("2SLDK") == LAYOUT_BITS["2LDK"]
    assert layout_mask("ワンルーム") == LAYOUT_BITS["1R"]
    assert layout_mask("1LDK～3LDK") == LAYOUT_BITS["1LDK"] | LAYOUT_BITS["3LDK"]
    assert layout_mask("６ＬＤＫ") == LAYOUT_BITS["5plus"]
    assert layout_mask(None) == 0


def test_snapshot_filters_statistics_and_changes(tmp_path, geo):
    con = connect(tmp_path / "db.sqlite")
    with con:
        for i in range(3):
            observe(con, listing(geo, str(i)), "2026-12-08")
        observe(con, listing(geo, "9", "80000000", layout="3LDK"), "2026-12-08")
        write_snapshot(con, BUY, "2026-12-08")
        assert observe(con, listing(geo, "0", "40000000", layout="1LDK"), "2026-12-09") == "price"
        write_snapshot(con, BUY, "2026-12-09")
    query = {
        "date": "2026-12-08",
        "layout": "2LDK",
        "area_min": "40",
        "area_max": "60",
        "age_max": "26",
    }
    old = explore(con, query)
    assert old["summary"]["count"] == 3
    assert old["summary"]["mean"] == 5000
    assert old["summary"]["unit_mean"] == 100
    assert old["rows"][0]["code"].startswith("13104")
    assert not any(k in old["rows"][0] for k in ("listing_id", "key", "address", "path"))
    assert explore(con, {**query, "age_max": "25"})["summary"]["count"] == 0
    new = explore(con, {**query, "date": "2026-12-09"})
    assert new["summary"]["count"] == 2
    assert new["summary"]["mean"] is None  # fewer than three prices
    assert new["changes"]["price_down"] == 0  # the changed listing no longer matches 2LDK
    changes = explore(con, {"date": "2026-12-09"})["changes"]
    assert changes == {"new": 4, "price_down": 1, "price_up": 0, "relisted": 0, "delisted": 0}
    town = explore(con, {"date": "2026-12-09", "level": "town", "selected": "13104"})
    assert town["selected"]["count"] == 4
    # Replaying an identical observation records no change.
    with con:
        assert observe(con, listing(geo, "0", "40000000", layout="1LDK"), "2026-12-09") is None
    with pytest.raises(ValueError, match="newer"):
        observe(con, listing(geo, "0"), "2026-12-01")
    con.close()


@pytest.mark.parametrize(
    "params",
    [
        {"area_min": "nan"},
        {"area_min": "Infinity"},
        {"area_min": "60", "area_max": "40"},
        {"age_max": "-1"},
        {"prefecture": "unknown"},
        {"city": "13104 OR 1=1"},
        {"prefecture": "chiba", "city": "13104"},
        {"category": "bad"},
        {"layout": "' OR 1=1"},
    ],
)
def test_invalid_filters(params):
    with pytest.raises(ValueError):
        filters(params)


def test_weekly_snapshots_are_kept_one_week_apart(tmp_path, geo):
    con = connect(tmp_path / "db.sqlite")
    with con:
        for day in days("2026-12-01", 16):
            observe(con, listing(geo), day)
            write_snapshot(con, BUY, day)
    assert snapshot_dates(con, BUY) == ["2026-12-01", "2026-12-08", "2026-12-15", "2026-12-16"]
    stored = {r[0] for r in con.execute("SELECT DISTINCT date FROM snapshots")}
    assert stored == set(snapshot_dates(con, BUY))
    # A date of a replaced snapshot shows the kept snapshot before it.
    assert explore(con, {"date": "2026-12-10"})["date"] == "2026-12-08"
    with pytest.raises(ValueError):
        explore(con, {"date": "2026-11-30"})
    con.close()


def test_delisting_waits_for_two_rotations_and_relisting_keeps_first_seen(tmp_path, geo):
    con = connect(tmp_path / "db.sqlite")
    with con:
        observe(con, listing(geo), "2026-12-01")
        room = {**listing(geo, "j1"), "category": "rent", "price": 90000}
        observe(con, room, "2026-12-01")
        completed_runs(con, "tokyo", days("2026-12-02", 40))
        completed_runs(con, "tokyo", days("2026-12-02", 40), table="rent_runs")
        assert delist(con, "2026-12-15", "tokyo", BUY) == 0
        assert delist(con, "2026-12-16", "tokyo", BUY) == 1
        assert delist(con, "2026-12-29", "tokyo", RENT) == 0
        assert delist(con, "2026-12-30", "tokyo", RENT) == 1
        write_snapshot(con, BUY, "2026-12-20")
        assert explore(con, {"date": "2026-12-20"})["changes"]["delisted"] == 1
        assert observe(con, listing(geo), "2026-12-21") == "relisted"
        first = con.execute("SELECT first_seen,gone_on FROM stock WHERE key='1'").fetchone()
        assert tuple(first) == ("2026-12-01", None)
        assert purge(con, "2027-01-28", RENT) == 0
        assert purge(con, "2027-01-30", RENT) == 1
    con.close()


def test_history_keeps_a_common_coverage_start(tmp_path, geo):
    con = connect(tmp_path / "db.sqlite")
    with con:
        completed_runs(con, "tokyo", days("2026-11-01", 9))
        for day in ("2026-11-02", "2026-11-09"):
            observe(con, listing(geo), day)
            write_snapshot(con, BUY, day)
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
    assert history(con, {"category": "rent"})["note"]
    con.close()


def test_cancelled_queries_interrupt_sqlite(tmp_path):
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
    assert first["snapshot"] > 0
    con = connect(database)
    done, category = con.execute("SELECT url,category FROM tasks WHERE status='ok'").fetchone()
    assert explore(con, {"category": category})["summary"]["count"] == first["snapshot"]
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
    for market in MARKETS:
        skipped = crawl(
            database,
            ("tokyo",),
            market=market,
            day=now_jst().date(),
            fetcher=make_fetcher(server, clock),
            geocoder=geo,
        )
        assert skipped["status"] == "cooldown"
    assert not server.urls
    con = connect(database)
    assert get_meta(con, "crawler_state")["cooldown_until"]
    meta = metadata(con)
    assert meta["min_sample"] == 3
    assert meta["markets"]["buy"]["dates"] == ["2026-12-09"]
    assert get_meta(con, "last_crawl")["buy"]["status"] == "blocked"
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
    assert con.execute("SELECT COUNT(*) FROM stock").fetchone()[0] == 0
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

    def run(prefectures, market="buy"):
        return crawl(
            database,
            prefectures,
            market=market,
            day=date(2026, 12, 9),
            max_pages=None,
            fetcher=make_fetcher(server, clock),
            geocoder=geo,
            log=lambda *a, **kw: None,
        )

    retry = run(("tokyo", "kanagawa"))
    assert retry["status"] == "completed"
    assert retry["reason"] == "already_completed"
    assert not server.urls
    # An unfinished prefecture still reaches the network, and so does the other market.
    run(("tokyo", "chiba"))
    assert server.urls
    server.calls.clear()
    run(("tokyo", "kanagawa"), "rent")
    assert any("/chintai/" in url for url in server.urls)


def test_rent_list_page_parsing_and_quality(fixture_bytes):
    page = rent.parse_rent(fixture_bytes("rent_list_fujisawa_p1.html"), date(2026, 12, 11))
    assert (page.total, page.last_page, page.buildings) == (43760, 54, 3)
    first = page.rooms[0]
    assert first.key.startswith("j") and first.address == "神奈川県藤沢市朝日町"
    assert first.price == 48000 + 4000  # rent plus management fee
    assert (first.area, first.layout) == (15.13, "ワンルーム")
    assert first.built == (2026 - 1900) * 12 + 12 - 36 * 12  # "築36年" in December 2026
    # Rooms of the same size and layout on one floor are different rooms.
    assert page.rooms[0].key != page.rooms[1].key
    assert rent.check_rent_page(page, 1, 43760) == ["building_count:3"]
    assert rent.check_rent_page(page, 54, 43760) == []
    assert rent.check_rent_page(page, 54, 30000)[0].startswith("total_mismatch")
    empty = rent.parse_rent(fixture_bytes("rent_list_fujisawa_empty.html"), date(2026, 12, 11))
    assert empty.empty and not empty.rooms
    assert rent.check_rent_page(empty, 55, 43760) == []
    assert rent.check_rent_page(empty, 1, 43760) == ["empty_first_page"]
    areas = rent.parse_rent_city(fixture_bytes("rent_city_kanagawa.html"), "kanagawa")
    assert all(a.slug for a in areas)
    assert any(a.code == "14205" and a.slug == "sc_fujisawa" for a in areas)
    url = rent.list_url("kanagawa", "sc_fujisawa", 3)
    assert url == "https://suumo.jp/chintai/kanagawa/sc_fujisawa/?page=3&pc=50&po1=17"


def test_rent_rotation_fetches_every_page_once_per_cycle():
    from suumoviz.models import Area

    areas = [Area("14205", "藤沢市", 43760, "sc_fujisawa"), Area("14382", "箱根町", 900, "sc_x")]
    offsets = rent.assign_offsets(areas, {}, {})
    first = rent.plan(areas, {}, offsets, date(2026, 12, 11))
    assert [(a.code, p) for a, p in first] == [("14205", 1), ("14382", 1)]
    pages = {"14205": 30, "14382": 2}
    seen = []
    for i in range(rent.CYCLE_DAYS):
        seen += [(a.code, p) for a, p in rent.plan(areas, pages, offsets, date(2026, 12, 12 + i))]
    expected = [("14205", p) for p in range(1, 31)] + [("14382", 1), ("14382", 2)]
    assert sorted(seen) == sorted(expected)
    assert rent.assign_offsets(areas, pages, offsets) == offsets  # offsets never move


def test_rent_crawl_stores_rooms_and_snapshots(tmp_path, geo, monkeypatch):
    clock = FakeClock()
    server = FakeSuumo(clock)
    city = codec.read_bytes(FIXTURES / "rent_city_kanagawa.html")
    page = codec.read_bytes(FIXTURES / "rent_list_fujisawa_p1.html")

    def serve(n, url):
        if "/chintai/kanagawa/city/" in url:
            return Response(url, 200, city)
        if "/chintai/kanagawa/sc_" in url:
            return Response(url, 200, page)
        return None

    server.override = serve
    # The fixture keeps 3 of 50 buildings and is served for every municipality.
    monkeypatch.setattr("suumoviz.vm.rent.check_rent_page", lambda *args: [])
    database = tmp_path / "db.sqlite"
    result = crawl(
        database,
        ("kanagawa",),
        market="rent",
        day=date(2026, 12, 11),
        max_pages=2,
        fetcher=make_fetcher(server, clock),
        geocoder=geo,
        log=lambda *a, **kw: None,
    )
    assert result["status"] == "limited"
    assert all("po1=17" in u for u in server.urls if "/sc_" in u)
    assert all("/jnc_" not in u and "bc=" not in u for u in server.urls)
    con = connect(database)
    assert con.execute("SELECT COUNT(*) FROM stock WHERE category='rent'").fetchone()[0] == 4
    assert set(get_meta(con, "rent_pages").values()) == {54}
    assert con.execute("SELECT COUNT(*) FROM tasks WHERE category='rent'").fetchone()[0] == 50
    assert con.execute("SELECT status FROM rent_runs").fetchone()[0] == "limited"
    assert not con.execute("SELECT 1 FROM runs").fetchone()
    rooms = rent.parse_rent(page, date(2026, 12, 11)).rooms
    view = explore(con, {"category": "rent", "prefecture": "kanagawa", "level": "chome"})
    assert view["summary"]["count"] == 4
    assert view["summary"]["mean"] == round(sum(r.price for r in rooms) / 4)
    assert isinstance(view["summary"]["unit_median"], int)  # yen per m²
    one_room = explore(con, {"category": "rent", "layout": "1R"})["summary"]
    assert one_room["count"] == 2
    assert metadata(con)["markets"]["rent"]["dates"] == ["2026-12-11"]
    assert explore(con, {"category": "used_condo"})["note"]
    con.close()


def test_implausible_construction_dates_are_unknown(geo):
    # 2026-12-16: a Misato used condo listed as built in February 1872 stopped the snapshot.
    assert listing(geo, built_ym="1872-02")["built"] is None
    assert listing(geo, built_ym="2100-01")["built"] is None
    assert listing(geo, built_ym="1900-01")["built"] == 1
    assert listing(geo, built_ym="2028-03")["built"] == months(2028, 3)  # planned completion
    # A value stored before parsing rejected it is written as unknown instead of failing.
    row = {
        **listing(geo),
        "built": -334,
        "first_seen": "2026-12-16",
        "gone_on": None,
        "prev_price": None,
        "price_changed": None,
        "relisted_on": None,
    }
    assert decode(encode([row], "2026-12-16"))["built"].tolist() == [0]


def test_failed_snapshot_keeps_the_run_and_the_retry_writes_it(tmp_path, geo, monkeypatch):
    clock = FakeClock()
    server = FakeSuumo(clock)
    city = codec.read_bytes(FIXTURES / "rent_city_kanagawa.html")
    page = codec.read_bytes(FIXTURES / "rent_list_fujisawa_p1.html")
    server.override = lambda n, url: (
        Response(url, 200, city)
        if "/chintai/kanagawa/city/" in url
        else Response(url, 200, page)
        if "/chintai/kanagawa/sc_" in url
        else None
    )
    monkeypatch.setattr("suumoviz.vm.rent.check_rent_page", lambda *args: [])
    database = tmp_path / "db.sqlite"

    def run():
        return crawl(
            database,
            ("kanagawa",),
            market="rent",
            day=date(2026, 12, 11),
            max_pages=None,
            fetcher=make_fetcher(server, clock),
            geocoder=geo,
            log=lambda *a, **kw: None,
        )

    def broken(*args):
        raise OverflowError("bad record")

    monkeypatch.setattr("suumoviz.vm.crawl.write_snapshot", broken)
    with pytest.raises(OverflowError):
        run()
    con = connect(database)
    assert {r[0] for r in con.execute("SELECT status FROM rent_runs")} == {"completed"}
    assert get_meta(con, "last_crawl")["rent"]["status"] == "completed"
    assert not snapshot_dates(con, RENT)
    con.close()

    monkeypatch.setattr("suumoviz.vm.crawl.write_snapshot", write_snapshot)
    server.calls.clear()
    retry = run()
    assert retry["reason"] == "already_completed"
    assert retry["snapshot"] == 4
    assert not server.urls
    con = connect(database)
    assert snapshot_dates(con, RENT) == ["2026-12-11"]
    con.close()
    # A finished day with its snapshot is left alone.
    assert "snapshot" not in run()


LEGACY = """
CREATE TABLE listings(category TEXT,listing_id TEXT,prefecture TEXT,area_code TEXT,
 city_code TEXT,town_code TEXT,chome_code TEXT,price_min REAL,price_max REAL,area_min REAL,
 area_max REAL,layout TEXT,built_ym TEXT,first_seen TEXT,last_seen TEXT,status TEXT,
 delisted_on TEXT,PRIMARY KEY(category,listing_id));
CREATE TABLE versions(category TEXT,listing_id TEXT,prefecture TEXT,area_code TEXT,
 city_code TEXT,town_code TEXT,chome_code TEXT,price_min REAL,price_max REAL,area_min REAL,
 area_max REAL,layout TEXT,built_ym TEXT,valid_from TEXT,valid_to TEXT);
CREATE TABLE events(date TEXT,category TEXT,listing_id TEXT,prefecture TEXT,kind TEXT,
 price_old REAL,price_new REAL);
"""


def test_migration_keeps_history_and_archives_legacy_tables(tmp_path):
    database = tmp_path / "db.sqlite"
    con = connect(database)
    area = ("tokyo", "13104", "13104", "131040001", "13104000101")
    with con:
        con.executescript(LEGACY)
        completed_runs(con, "tokyo", days("2026-11-01", 22))
        con.execute(
            "INSERT INTO listings VALUES ('used_condo','A',?,?,?,?,?,5e7,NULL,50,NULL,'2LDK',"
            "'2000-12','2026-11-01','2026-11-22','active',NULL)",
            area,
        )
        con.execute(
            "INSERT INTO listings VALUES ('used_condo','B',?,?,?,?,?,3e7,NULL,30,NULL,'1K',"
            "'2010-01','2026-11-01','2026-11-14','inactive','2026-11-20')",
            area,
        )
        for ident, price, start, end in (
            ("A", 5.2e7, "2026-11-01", "2026-11-15"),
            ("A", 5e7, "2026-11-15", None),
            ("B", 3e7, "2026-11-01", None),
        ):
            layout = "2LDK" if ident == "A" else "1K"
            con.execute(
                "INSERT INTO versions VALUES ('used_condo',?,?,?,?,?,?,?,NULL,50,NULL,?,"
                "'2000-12',?,?)",
                (ident, *area, price, layout, start, end),
            )
        con.executemany(
            "INSERT INTO events VALUES (?, 'used_condo', ?, 'tokyo', ?, ?, ?)",
            [
                ("2026-11-01", "A", "new", None, 5.2e7),
                ("2026-11-15", "A", "price_change", 5.2e7, 5e7),
                ("2026-11-20", "B", "delisted", 3e7, 3e7),
            ],
        )
    con.close()
    result = migrate(database, log=lambda *a, **kw: None)
    assert result["status"] == "migrated"
    assert result["snapshots"] == ["2026-11-15", "2026-11-22"]
    assert migrate(database)["status"] == "already_migrated"
    con = connect(database)
    week = explore(con, {"date": "2026-11-15"})
    assert week["summary"]["count"] == 2  # B was still seen within the last eight days
    assert week["changes"]["price_down"] == 1
    latest = explore(con, {"date": "2026-11-22"})
    assert latest["summary"]["count"] == 1
    assert latest["changes"]["delisted"] == 1
    assert [p["date"] for p in history(con, {"prefecture": "tokyo"})["points"]] == [
        "2026-11-15",
        "2026-11-22",
    ]
    con.close()
    archive = tmp_path / "archive" / "legacy.sqlite.gz"
    assert drop_legacy(database, archive)["status"] == "dropped"
    con = connect(database)
    assert not {"listings", "versions", "events"} & {
        r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert explore(con, {"date": "2026-11-22"})["summary"]["count"] == 1
    con.close()
    restored = tmp_path / "restored.sqlite"
    restored.write_bytes(gzip.decompress(archive.read_bytes()))
    with sqlite3.connect(restored) as old:
        assert old.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 3


def test_options_lists_cities_of_a_prefecture(tmp_path, geo):
    from suumoviz.vm.db import load_places

    con = connect(tmp_path / "db.sqlite")
    with con:
        load_places(con, geo)
    cities = options(con, {"prefecture": "chiba"})["cities"]
    assert cities and all(c["code"].startswith("12") for c in cities)
    with pytest.raises(ValueError):
        options(con, {"prefecture": "osaka"})
    con.close()
