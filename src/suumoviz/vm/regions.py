from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from importlib import resources

from lxml import html

from suumoviz.categories import BASE_URL, Category
from suumoviz.geocode import Geocoder
from suumoviz.models import Area
from suumoviz.parse.normalize import clean


@dataclass(frozen=True)
class Prefecture:
    key: str
    code: str
    name: str
    bounds: tuple[float, float, float, float]


PREFECTURES = {
    p.key: p
    for p in (
        Prefecture("tokyo", "13", "東京都", (138.9, 35.48, 139.95, 35.95)),
        Prefecture("kanagawa", "14", "神奈川県", (138.9, 35.13, 139.83, 35.67)),
        Prefecture("saitama", "11", "埼玉県", (138.7, 35.75, 139.92, 36.29)),
        Prefecture("chiba", "12", "千葉県", (139.73, 34.9, 140.9, 36.12)),
    )
}


def city_url(category: Category, prefecture: str) -> str:
    return f"{BASE_URL}/{category.path}/{prefecture}/city/"


def list_url(category: Category, prefecture: str, slug: str, page: int) -> str:
    return category.list_url(slug, page).replace("/tokyo/", f"/{prefecture}/")


def parse_city(page: bytes, category: Category, prefecture: str) -> list[Area]:
    pref = PREFECTURES[prefecture]
    doc = html.fromstring(page)
    pattern = re.compile(rf"/{re.escape(category.path)}/{pref.key}/(sc_[a-z0-9_]+)/?$")
    slugs = {}
    for a in doc.xpath("//a[@href]"):
        match = pattern.search(a.get("href"))
        ident = re.fullmatch(r"js-linkSc(\d{3})", a.get("id") or "")
        if match and ident:
            slugs.setdefault(pref.code + ident.group(1), match.group(1))
    areas = {}
    for checkbox in doc.xpath('//input[@name="sc"][@value]'):
        code, label = checkbox.get("value"), checkbox.getnext()
        if code in areas or label is None or label.tag != "label":
            continue
        match = re.fullmatch(r"(.+?)\s*\(([\d,]+)\)", clean(label.text_content()) or "")
        if not match or not code.startswith(pref.code):
            continue
        slug = slugs.get(code)
        for href in label.xpath(".//a/@href"):
            if link := pattern.search(href):
                slug = link.group(1)
        areas[code] = Area(code, match.group(1), int(match.group(2).replace(",", "")), slug)
    return sorted(areas.values(), key=lambda a: a.code)


class RegionalGeocoder(Geocoder):
    @classmethod
    def load(cls) -> RegionalGeocoder:
        rows = []
        for key in PREFECTURES:
            source = resources.files("suumoviz").joinpath(f"geodata/{key}_chome.csv")
            with source.open(encoding="utf-8", newline="") as stream:
                rows.extend(csv.DictReader(stream))
        return cls(rows)

    def locate(self, address: str | None, area_code: str = ""):
        text = address or ""
        for pref in PREFECTURES.values():
            text = text.removeprefix(pref.name)
        # A county entry can group several actual municipalities. The address is authoritative.
        return super().locate(text, area_code)
