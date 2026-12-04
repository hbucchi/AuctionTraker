"""Shared scraper for Brazilian auctioneers on the Auditório 360 platform.

Sites on this platform serve real estate at ``/leilao/lotes/imoveis`` with
``?page_a=N`` pagination and cards linking to ``/leilao/<slug>/lote_id/<id>``:

* Rafael Coutinho (``rafaelcoutinho.lel.br``)
* Santos & Borin Leilões (``santoseborinleiloes.com.br``)
* Hasta Pública Leilões SC (``hastapublica.lel.br``)
* Santa Maria Leilões (``santamarialeiloes.com.br``)
"""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..models import Listing
from ..parsing import (
    clean,
    guess_property_type,
    parse_area,
    parse_br_datetime,
    parse_brl,
    split_city_uf,
    strip_accents,
)
from .base import BaseScraper, ScraperError

_LOTE_ID_RE = re.compile(r"/lote_id/(\d+)")
_BRL_RE = re.compile(r"R\$\s*([\d.]+,\d{2})")
_UF_RE = re.compile(
    r"\b([A-ZÀ-Úa-zà-ú][A-Za-zÀ-ú\s\.'-]{1,40}?)\s*[/\-–]\s*"
    r"(AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO)\b"
)


def parse_auditorio360_html(html: str, source: str, base_url: str) -> tuple[list[Listing], bool]:
    """Parse a ``/leilao/lotes/imoveis`` page from an Auditório 360 site."""
    soup = BeautifulSoup(html, "lxml")
    anchors = soup.select("a[href*='/lote_id/']")
    out: list[Listing] = []
    seen: set[str] = set()

    for a in anchors:
        href = a.get("href") or ""
        m = _LOTE_ID_RE.search(href)
        if not m:
            continue
        lot_id = m.group(1)
        if lot_id in seen:
            continue

        card = a.find_parent(class_=re.compile(r"card|lote|item", re.I)) or a.find_parent(["article", "div", "li"]) or a
        # Climb to outer card container so we include the image too
        if card.parent and any("card" in c for c in (card.parent.get("class") or [])):
            card = card.parent

        text = clean(card.get_text(" | ", strip=True))
        if len(text) < 10:
            continue

        seen.add(lot_id)
        url = urljoin(base_url, href)

        # Title: longest descriptive segment (not LOTE X, PARCELADO, favorite_border, R$ ...)
        title = ""
        for seg in (p.strip() for p in text.split("|")):
            if len(seg) < 12:
                continue
            low = strip_accents(seg).lower()
            if low.startswith(("lote ", "lance ", "r$", "favorite", "parcelado", "avaliacao")):
                continue
            if re.match(r"^(?:seg|ter|qua|qui|sex|sab|dom)\.?\s+\d{2}/", low):
                continue
            title = seg
            break
        title = (title or text[:140])[:200]

        amounts = [v for mm in _BRL_RE.finditer(text) if (v := parse_brl(mm.group(1))) and v > 0]
        price = min(amounts) if amounts else None
        appraisal = max(amounts) if len(amounts) >= 2 and max(amounts) > (price or 0) else None

        city, state = None, None
        um = _UF_RE.search(title) or _UF_RE.search(text)
        if um:
            raw_city = clean(um.group(1))
            raw_city = re.split(r"\s+[-–,]\s+|\s+(?:em|na|no)\s+", raw_city, flags=re.IGNORECASE)[-1]
            city = raw_city.strip(" ,.-|") or None
            state = um.group(2).upper()
        if not state:
            city, state = split_city_uf(title)

        img = card.select_one("img[src], img[data-src]")
        image_url = None
        if img:
            src = img.get("data-src") or img.get("src") or ""
            if src and not src.startswith("data:"):
                image_url = urljoin(base_url, src)

        low_all = strip_accents(text).lower()
        modality = (
            "venda_direta" if "venda direta" in low_all
            else "judicial" if "judicial" in low_all
            else "extrajudicial" if "extrajudicial" in low_all
            else None
        )
        status = (
            "encerrado" if "encerrado" in low_all or "arrematado" in low_all
            else "aberto"
        )

        out.append(
            Listing(
                source=source,
                source_id=lot_id,
                url=url,
                title=title,
                category="imoveis",
                property_type=guess_property_type(title),
                modality=modality,
                status=status,
                city=city,
                state=state,
                area_m2=parse_area(title.lower()) or parse_area(text.lower()),
                current_price=price,
                appraisal_value=appraisal,
                end_date=parse_br_datetime(text),
                image_url=image_url,
            )
        )

    has_next = bool(soup.select("a[href*='page_a=']"))
    return out, has_next


class Auditorio360Scraper(BaseScraper):
    min_interval: float = 1.0
    max_pages: int = 30
    expected_min_listings: int = 0

    def scrape(self) -> Iterator[Listing]:
        seen_ids: set[str] = set()
        for page in range(1, self.max_pages + 1):
            url = f"{self.base_url.rstrip('/')}/leilao/lotes/imoveis?page_a={page}"
            try:
                r = self.get(url)
            except ScraperError as exc:
                if page == 1:
                    raise
                self.log.warning("Stopping at page %d: %s", page, exc)
                break
            items, _ = parse_auditorio360_html(r.text, self.name, self.base_url)
            new_n = 0
            for it in items:
                if it.id not in seen_ids:
                    seen_ids.add(it.id)
                    new_n += 1
                    yield it
            if new_n == 0 or f"page_a={page + 1}" not in r.text:
                break


AUDITORIO360_SITES: list[tuple[str, str]] = [
    ("rafaelcoutinho", "https://www.rafaelcoutinho.lel.br"),
    ("santoseborin", "https://santoseborinleiloes.com.br"),
    ("hastapublica_sc", "https://www.hastapublica.lel.br"),
    ("santamarialeiloes", "https://www.santamarialeiloes.com.br"),
]


def _make_class(site_name: str, site_url: str) -> type[Auditorio360Scraper]:
    cls_name = "".join(p.capitalize() for p in re.split(r"[^a-zA-Z0-9]+", site_name) if p) + "Scraper"
    return type(cls_name, (Auditorio360Scraper,), {"name": site_name, "base_url": site_url})


AUDITORIO360_SCRAPER_CLASSES: dict[str, type[Auditorio360Scraper]] = {
    name: _make_class(name, url) for name, url in AUDITORIO360_SITES
}
