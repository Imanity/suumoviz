"""For-sale and rental markets of the VM: categories, rotation cycle and display units."""

from __future__ import annotations

from dataclasses import dataclass

from suumoviz.categories import CATEGORIES


@dataclass(frozen=True)
class Market:
    key: str
    categories: tuple[str, ...]
    cycle: int  # days in which every list page is fetched once
    runs: str  # table of daily run records
    price_divisor: float  # yen per display unit of prices
    price_digits: int
    unit_divisor: float  # yen per display unit of prices per m²
    unit_digits: int

    @property
    def stock_days(self) -> int:
        """A listing counts as on sale while seen within one cycle plus a day of grace."""
        return self.cycle + 1

    @property
    def delist_days(self) -> int:
        """Unseen for two cycles and a day, with nearly all of those days crawled."""
        return 2 * self.cycle + 1


MARKETS = {
    m.key: m
    for m in (
        Market("buy", tuple(CATEGORIES), 7, "runs", 10_000, 1, 10_000, 1),
        Market("rent", ("rent",), 14, "rent_runs", 1, 0, 1, 0),
    )
}
CATEGORY_MARKET = {c: m for m in MARKETS.values() for c in m.categories}
LABELS = {**{k: c.label for k, c in CATEGORIES.items()}, "rent": "賃貸"}
