"""Rental list pages: URLs, parsing and the 14-day page rotation.

SUUMO groups the same room offered by several agencies into one row, and its city page
counts advertisements, not rows. The number of list pages of a municipality is therefore
read from the pagination of its own list pages, and a municipality seen for the first time
fetches page 1 to learn it.

A room is identified by the room number of its detail link (``/chintai/jnc_…/``), which
stays with the room while advertisements (``bc``) rotate between agencies. Rooms of the same
layout and size on one floor have their own numbers. Without a link, a room is identified
by its building (address, title without the building age, floors), floor, layout and area.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field, replace
from datetime import date

from lxml import html

from suumoviz.categories import BASE_URL, Category
from suumoviz.models import Area
from suumoviz.parse.normalize import clean, parse_area, parse_price_range
from suumoviz.vm.db import day_months
from suumoviz.vm.regions import parse_city

RENT = Category("rent", "賃貸", "chintai", "cassette", False)
PAGE_SIZE = 50  # buildings per page, SUUMO's maximum
CYCLE_DAYS = 14
EPOCH = date(2026, 11, 2)
ADS_PER_PAGE = 700  # page estimate for municipalities whose page count is not known yet
EMPTY_MARKER = "条件にあう物件がありません"
TOTAL_TOLERANCE_ABS = 5
TOTAL_TOLERANCE_REL = 0.05


def city_url(prefecture: str) -> str:
    return f"{BASE_URL}/chintai/{prefecture}/city/"


def parse_rent_city(body: bytes, prefecture: str) -> list[Area]:
    """Municipalities with advertisement counts. The checkboxes carry no links; each
    municipality is linked by name elsewhere on the page."""
    doc = html.fromstring(body)
    pattern = re.compile(rf"/chintai/{re.escape(prefecture)}/(sc_[a-z0-9_]+)/?$")
    slugs = {}
    for a in doc.xpath(f'//a[contains(@href,"/chintai/{prefecture}/sc_")]'):
        if match := pattern.search(a.get("href")):
            slugs.setdefault(clean(a.text_content()), match.group(1))
    areas = parse_city(body, RENT, prefecture)
    return [replace(a, slug=a.slug or slugs.get(a.name)) for a in areas]


def list_url(prefecture: str, slug: str, page: int) -> str:
    # po1=17 sorts by address, which keeps page boundaries stable from day to day.
    prefix = f"page={page}&" if page > 1 else ""
    return f"{BASE_URL}/chintai/{prefecture}/{slug}/?{prefix}pc={PAGE_SIZE}&po1=17"


@dataclass(frozen=True)
class Room:
    key: str
    address: str | None
    price: int | None  # monthly rent plus management fee, yen
    area: float | None
    layout: str | None
    built: int | None  # months since 1900, from the building age in years


@dataclass
class RentPage:
    total: int | None  # advertisements in the municipality
    last_page: int | None
    buildings: int
    rooms: list[Room]
    empty: bool
    duplicates: int = 0
    problems: list[str] = field(default_factory=list)


def _text(nodes) -> str | None:
    return clean(nodes[0].text_content()) if nodes else None


def _yen(text: str | None) -> int | None:
    low, _ = parse_price_range(text)
    return low


def parse_rent(body: bytes | str, day: date) -> RentPage:
    doc = html.fromstring(body)
    text = doc.text_content()
    hit = re.search(r"([\d,]+)\s*件", _text(doc.xpath('//div[@class="paginate_set-hit"]')) or "")
    numbers = [
        int(t)
        for t in (
            clean(a.text_content())
            for a in doc.xpath(
                '//div[contains(concat(" ",normalize-space(@class)," ")," pagination ")]'
                "//li//*[self::a or self::span]"
            )
        )
        if t and t.isdigit()
    ]
    rooms, seen, duplicates = [], set(), 0
    buildings = doc.xpath('//div[@class="cassetteitem"]')
    for building in buildings:
        address = _text(building.xpath('.//li[@class="cassetteitem_detail-col1"]'))
        title = _text(building.xpath('.//div[@class="cassetteitem_content-title"]')) or ""
        details = [
            clean(d.text_content()) or ""
            for d in building.xpath('.//li[@class="cassetteitem_detail-col3"]/div')
        ]
        age = next(
            (
                0 if d == "新築" else int(m[1])
                for d in details
                if d == "新築" or (m := re.fullmatch(r"築(\d+)年", d))
            ),
            None,
        )
        floors = next((d for d in details if d.endswith("階建")), "")
        # The title of an unnamed building includes its age, which changes every year.
        name = re.sub(r"\s*(新築|築\d+年)\s*", " ", title).strip()
        for row in building.xpath('.//tr[contains(@class,"js-cassette_link")]'):
            cells = row.xpath("./td")
            floor = clean(cells[2].text_content()) if len(cells) > 2 else None
            rent = _yen(_text(row.xpath('.//span[contains(@class,"cassetteitem_price--rent")]')))
            fee = _yen(
                _text(row.xpath('.//span[contains(@class,"cassetteitem_price--administration")]'))
            )
            layout = _text(row.xpath('.//span[@class="cassetteitem_madori"]'))
            area = parse_area(_text(row.xpath('.//span[@class="cassetteitem_menseki"]')))
            links = " ".join(row.xpath(".//a/@href"))
            number = m[1] if (m := re.search(r"/jnc_(\d+)/", links)) else None
            if number:
                key = "j" + number
            else:
                identity = "|".join(
                    str(v or "") for v in (address, name, floors, floor, layout, area)
                )
                key = "h" + hashlib.sha1(identity.encode()).hexdigest()[:16]
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            rooms.append(
                Room(
                    key=key,
                    address=address,
                    price=rent + (fee or 0) if rent else None,
                    area=area,
                    layout=layout,
                    built=day_months(day) - age * 12 if age is not None else None,
                )
            )
    return RentPage(
        total=int(hit[1].replace(",", "")) if hit else None,
        last_page=max(numbers) if numbers else (1 if buildings else None),
        buildings=len(buildings),
        rooms=rooms,
        empty=not buildings and EMPTY_MARKER in text,
        duplicates=duplicates,
    )


def check_rent_page(page: RentPage, number: int, expected_total: int) -> list[str]:
    problems = []
    if page.empty:
        # A page past the end, after the municipality lost listings since the last visit.
        return [] if number > 1 else ["empty_first_page"]
    if not page.buildings:
        return ["unknown_page_layout"]
    if page.total is None:
        problems.append("no_total")
    elif abs(page.total - expected_total) > max(
        TOTAL_TOLERANCE_ABS, TOTAL_TOLERANCE_REL * expected_total
    ):
        problems.append(f"total_mismatch:{expected_total}->{page.total}")
    last = page.last_page or number
    if number < last and page.buildings != PAGE_SIZE:
        problems.append(f"building_count:{page.buildings}")
    if page.buildings > PAGE_SIZE:
        problems.append(f"building_count:{page.buildings}")
    rooms = page.rooms
    if not rooms:
        problems.append("no_rooms")
        return problems
    for name, rate, minimum in (
        ("address", sum(1 for r in rooms if r.address) / len(rooms), 1.0),
        ("price", sum(1 for r in rooms if r.price) / len(rooms), 0.99),
        ("area", sum(1 for r in rooms if r.area) / len(rooms), 0.95),
        ("layout", sum(1 for r in rooms if r.layout) / len(rooms), 0.95),
    ):
        if rate < minimum:
            problems.append(f"{name}_parse_rate:{rate:.3f}")
    return problems


# --- rotation ---------------------------------------------------------------------------


def slot_for(day: date) -> int:
    return (day - EPOCH).days % CYCLE_DAYS


def estimated_pages(count: int, known: int | None) -> int:
    return known or max(1, math.ceil(count / ADS_PER_PAGE))


def assign_offsets(areas, pages: dict[str, int], offsets: dict[str, int]) -> dict[str, int]:
    """Offsets for municipalities seen for the first time; existing offsets never move."""
    result = dict(offsets)
    load = [0] * CYCLE_DAYS
    for area in areas:
        if area.code in result:
            for i in range(estimated_pages(area.count, pages.get(area.code))):
                load[(i + result[area.code]) % CYCLE_DAYS] += 1
    new = sorted(
        (a for a in areas if a.code not in result),
        key=lambda a: (-estimated_pages(a.count, pages.get(a.code)), a.code),
    )
    for area in new:
        size = estimated_pages(area.count, pages.get(area.code))
        best, best_score = 0, None
        for offset in range(CYCLE_DAYS):
            trial = load[:]
            for i in range(size):
                trial[(i + offset) % CYCLE_DAYS] += 1
            score = (max(trial), sum(x * x for x in trial))
            if best_score is None or score < best_score:
                best, best_score = offset, score
        result[area.code] = best
        for i in range(size):
            load[(i + best) % CYCLE_DAYS] += 1
    return result


def plan(areas, pages: dict[str, int], offsets: dict[str, int], day: date) -> list[tuple]:
    """``(area, page)`` to fetch on ``day``. Page 1 of an unknown municipality is always
    fetched, so that its other pages can be scheduled from the next day."""
    slot = slot_for(day)
    tasks = []
    for area in sorted(areas, key=lambda a: a.code):
        known = pages.get(area.code)
        if known is None:
            tasks.append((area, 1))
            continue
        tasks.extend(
            (area, i + 1) for i in range(known) if (i + offsets[area.code]) % CYCLE_DAYS == slot
        )
    return tasks
