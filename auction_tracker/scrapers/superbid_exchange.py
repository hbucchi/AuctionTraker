"""Superbid Exchange partner store scrapers.

Each partner store operates on the Superbid Exchange backend
(``offer-query.superbid.net/offers/``) with its own ``stores.id`` filter.
Every listing is tagged with ``extra["canonical_lot"] = f"superbid:{oid}"``
so cross-site deduplication merges overlaps with the main ``superbid`` feed
while preserving provenance in ``extra["also_on"]``.
"""

from __future__ import annotations

import re

from .superbid import SuperbidScraper

# (scraper_name, base_url, store_id)
SUPERBID_PARTNER_SITES: list[tuple[str, str, int]] = [
    ("sold", "https://www.sold.com.br", 1161),
    ("kronleiloes", "https://www.kronleiloes.com.br", 16180),
    ("santanderimoveis", "https://www.santanderimoveis.com.br", 16359),
    ("interco", "https://www.superbid.net", 16434),
    ("jmleiloes", "https://www.jmleiloes.leilao.br", 16106),
    ("balboleiloes", "https://www.balboleiloes.com.br", 804),
    ("eckertleiloes", "https://www.eckertleiloes.com.br", 16063),
]


def _make_partner_class(site_name: str, site_url: str, sid: int) -> type[SuperbidScraper]:
    cls_name = "".join(p.capitalize() for p in re.split(r"[^a-zA-Z0-9]+", site_name) if p) + "Scraper"
    return type(
        cls_name,
        (SuperbidScraper,),
        {
            "name": site_name,
            "base_url": site_url,
            "store_id": sid,
            "expected_min_listings": 0,
            "max_pages": 30,
        },
    )


SUPERBID_PARTNER_SCRAPER_CLASSES: dict[str, type[SuperbidScraper]] = {
    name: _make_partner_class(name, url, sid)
    for name, url, sid in SUPERBID_PARTNER_SITES
}
