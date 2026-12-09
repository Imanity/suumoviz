"""Additional list-card attributes used by the VM, with no detail-page requests."""

import re
from dataclasses import replace

from lxml import html

from suumoviz.models import ListPage
from suumoviz.parse import parse_list_page
from suumoviz.parse.listing import _dt_dd_fields
from suumoviz.parse.normalize import clean, parse_year_month


def parse_list(body, category):
    page = parse_list_page(body, category)
    if category.key not in ("new_house", "new_condo"):
        return page
    doc = html.fromstring(body)
    dates = {}
    for item in doc.xpath(
        "//div[contains(concat(' ',normalize-space(@class),' '),' property_unit ') "
        "or contains(concat(' ',normalize-space(@class),' '),' cassette ')]"
    ):
        ident = next(
            (
                m.group(1)
                for href in item.xpath(".//a/@href")
                if (m := re.search(r"/nc_(\d+)/", href))
            ),
            None,
        )
        fields = _dt_dd_fields(item)
        for label, value in fields.items():
            if ("築年月" in label or label in ("完成時期", "竣工時期")) and (
                built := parse_year_month(value)
            ):
                dates[ident] = built
        for title in item.xpath(".//p[contains(@class,'cassette_basic-title')]"):
            label = clean(title.text_content()) or ""
            if "築年月" in label or label in ("完成時期", "竣工時期"):
                sibling = title.getnext()
                if sibling is not None and (built := parse_year_month(sibling.text_content())):
                    dates[ident] = built
    return ListPage(
        page.total,
        tuple(
            replace(item, built_ym=item.built_ym or dates.get(item.listing_id))
            for item in page.listings
        ),
        page.errors,
    )
