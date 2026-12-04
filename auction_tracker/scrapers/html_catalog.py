"""Declarative HTML card scrapers for standalone Brazilian real-estate auction sites.

Every site in ``HTML_SITE_SPECS`` serves server-rendered real-estate listings
(``imóveis`` only) with clean CSS selectors and polite pagination. Parsing is
performed by the pure function ``parse_html_cards`` so every site can be tested
offline without network access.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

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

_BRL_RE = re.compile(r"R\$\s*([\d.]+(?:,\d{2})?)")
_UF_RE = re.compile(
    r"\b([A-ZÀ-Úa-zà-ú][A-Za-zÀ-ú\s\.'-]{1,40}?)\s*[/,\-–]\s*"
    r"(AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO)\b"
)
_BG_URL_RE = re.compile(r"url\(\s*['\"]?([^'\"\)]+)['\"]?\s*\)")


@dataclass(frozen=True)
class HtmlSiteSpec:
    name: str
    base_url: str
    entry_paths: tuple[str, ...]
    card_selector: str
    link_selector: str = "a[href]"
    link_pattern: str = r"."
    title_selector: str = "h2, h3, h4, .card-title, .titulo, .title"
    page_param: str | None = "page"  # None = single page only
    max_pages: int = 30
    climb_to_parent: bool = False  # True when card_selector selects an inner element or <a>


def _extract_prices(text: str) -> tuple[float | None, float | None]:
    norm = re.sub(r"R\$\s*\|\s*", "R$ ", text)
    norm = re.sub(r":\s*\|\s*R\$", ": R$", norm)
    appraisal = None
    price = None

    for m in re.finditer(
        r"(avalia[cç][aã]o|1[ªºo°]\s*(?:pra[cç]a|leil[aã]o)|"
        r"2[ªºo°]\s*(?:pra[cç]a|leil[aã]o)|lance\s+inicial|lance\s+m[ií]nimo|"
        r"lance\s+atual|pra[cç]a\s+[uú]nica|venda\s+direta)\s*:?\s*"
        r"(?:\d{2}/\d{2}/\d{4}[^R]{0,25})?R\$\s*([\d.]+(?:,\d{2})?)",
        norm,
        re.IGNORECASE,
    ):
        label = strip_accents(m.group(1)).lower()
        val = parse_brl(m.group(2))
        if val is None or val <= 0:
            continue
        if "avaliacao" in label or label.startswith("1"):
            if appraisal is None or val > appraisal:
                appraisal = val
            if price is None:
                price = val
        elif label.startswith("2"):
            price = val
        else:
            if price is None or val < price:
                price = val

    if price is None:
        amounts = [v for m in _BRL_RE.finditer(norm) if (v := parse_brl(m.group(1))) and v > 0]
        if amounts:
            price = min(amounts)
            if len(amounts) >= 2 and max(amounts) > price:
                appraisal = max(amounts)
    return price, appraisal


def _extract_id(href: str, idx: int) -> str:
    # Prefer numeric IDs at end of path or after /lote/, /imovel/, /detalhe-lote/
    for pat in (
        r"/(?:lote|imovel|lotes|leiloes|detalhe-lote)/(\d+(?:/\d+)?)",
        r"-([A-Z]\d+)(?:[/?#]|$)",
        r"/(\d{3,})(?:[/?#_-]|$)",
        r"-(\d{3,})(?:[/?#]|$)",
    ):
        m = re.search(pat, href)
        if m:
            return m.group(1).replace("/", "-")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", href.strip("/"))[-48:]
    return slug or f"item-{idx}"


def _extract_image(card: Tag, base_url: str) -> str | None:
    img = card.select_one("img[src], img[data-src], img[data-lazy]")
    if img:
        src = img.get("data-src") or img.get("data-lazy") or img.get("src") or ""
        if src and not src.startswith("data:") and "placeholder" not in src.lower():
            return urljoin(base_url, src)
    for el in card.select("[style*='background']"):
        m = _BG_URL_RE.search(el.get("style") or "")
        if m and not m.group(1).startswith("data:"):
            return urljoin(base_url, m.group(1))
    return None


def _extract_city_uf(text: str) -> tuple[str | None, str | None]:
    m = _UF_RE.search(text)
    if m:
        raw_city = clean(m.group(1))
        raw_city = re.split(r"\s+[-–,|]\s+|\s+(?:em|na|no)\s+", raw_city, flags=re.IGNORECASE)[-1]
        city = raw_city.strip(" ,.-|")
        if city and len(city) <= 40:
            return city, m.group(2).upper()
    return split_city_uf(text)


def parse_html_cards(html: str, spec: HtmlSiteSpec) -> list[Listing]:
    """Pure HTML parser for a ``HtmlSiteSpec`` page."""
    soup = BeautifulSoup(html, "lxml")
    raw_cards = soup.select(spec.card_selector)
    link_re = re.compile(spec.link_pattern, re.IGNORECASE)
    out: list[Listing] = []
    seen: set[str] = set()

    for idx, node in enumerate(raw_cards):
        card = node.parent if (spec.climb_to_parent and node.parent) else node
        # Find matching detail link
        href = ""
        if node.name == "a" and node.get("href") and link_re.search(node["href"]):
            href = node["href"]
        else:
            for a in card.select(spec.link_selector):
                h = a.get("href") or ""
                if h and not h.startswith(("#", "javascript:")) and link_re.search(h):
                    href = h
                    break
        if not href:
            continue

        lot_id = _extract_id(href, idx)
        if lot_id in seen:
            continue

        full_text = clean(card.get_text(" | ", strip=True)) or ""
        if len(full_text) < 12:
            continue

        title_el = card.select_one(spec.title_selector)
        title = (clean(title_el.get_text(" ", strip=True)) if title_el else "") or ""
        if not title or len(title) < 8:
            for seg in (p.strip() for p in full_text.split("|")):
                low = strip_accents(seg).lower()
                if len(seg) < 12:
                    continue
                if low.startswith(("r$", "judicial", "extrajudicial", "venda direta", "aberto", "encerrado", "lote ", "1a ", "2a ", "praca ")):
                    continue
                title = seg
                break
        title = (title or full_text[:140])[:200]

        seen.add(lot_id)
        url = urljoin(spec.base_url, href)
        price, appraisal = _extract_prices(full_text)
        city, state = _extract_city_uf(full_text)
        area_m2 = parse_area(title) or parse_area(full_text)

        low_all = strip_accents(full_text).lower()
        modality = (
            "venda_direta" if "venda direta" in low_all
            else "extrajudicial" if "extrajudicial" in low_all
            else "judicial" if "judicial" in low_all
            else None
        )
        status = (
            "cancelado" if "cancelado" in low_all
            else "suspenso" if "suspenso" in low_all
            else "encerrado" if "encerrado" in low_all or "arrematado" in low_all
            else "em_breve" if "em breve" in low_all or "futuro" in low_all
            else "aberto"
        )

        out.append(
            Listing(
                source=spec.name,
                source_id=lot_id,
                url=url,
                title=title,
                category="imoveis",
                property_type=guess_property_type(title),
                modality=modality,
                status=status,
                city=city,
                state=state,
                area_m2=area_m2,
                current_price=price,
                appraisal_value=appraisal,
                end_date=parse_br_datetime(full_text),
                image_url=_extract_image(card, spec.base_url),
            )
        )

    return out


class HtmlCatalogScraper(BaseScraper):
    spec: HtmlSiteSpec
    min_interval: float = 1.0
    expected_min_listings: int = 0

    def scrape(self) -> Iterator[Listing]:
        spec = self.spec
        seen_ids: set[str] = set()
        for entry in spec.entry_paths:
            max_p = 1 if spec.page_param is None else min(self.max_pages, spec.max_pages)
            for page in range(1, max_p + 1):
                url = urljoin(spec.base_url.rstrip("/") + "/", entry.lstrip("/"))
                if spec.page_param and page > 1:
                    sep = "&" if "?" in url else "?"
                    url = f"{url}{sep}{spec.page_param}={page}"
                try:
                    r = self.get(url)
                except ScraperError as exc:
                    if page == 1 and entry == spec.entry_paths[0]:
                        raise
                    self.log.warning("Stopping %s at page %d: %s", entry, page, exc)
                    break

                items = parse_html_cards(r.text, spec)
                new_n = 0
                for it in items:
                    if it.id not in seen_ids:
                        seen_ids.add(it.id)
                        new_n += 1
                        yield it
                if new_n == 0:
                    break
                if spec.page_param and f"{spec.page_param}={page + 1}" not in r.text:
                    break


HTML_SITE_SPECS: list[HtmlSiteSpec] = [
    HtmlSiteSpec(
        name="megaleiloes",
        base_url="https://www.megaleiloes.com.br",
        entry_paths=("/imoveis",),
        card_selector="div.card",
        link_pattern=r"/imoveis/[^?]+-[A-Za-z]\d+",
        title_selector="a.card-title, .card-title, h2, h3",
        page_param="pagina",
        max_pages=25,
    ),
    HtmlSiteSpec(
        name="leiloesjudiciais",
        base_url="https://www.leiloesjudiciais.com.br",
        entry_paths=("/imoveis",),
        card_selector="div.lote-card-item",
        link_pattern=r"/lote/\d+/\d+",
        title_selector="h2, h3, .card-title, .lote-title, p",
        page_param="pagina",
        max_pages=25,
    ),
    HtmlSiteSpec(
        name="grupolance",
        base_url="https://www.grupolance.com.br",
        entry_paths=("/imoveis",),
        card_selector="div.card.mb-4",
        link_pattern=r"/[a-z]{2}/[^/]+/imoveis/",
        title_selector="h2, h3, h4, .card-title, a.card-link",
        page_param="pagina",
        max_pages=20,
    ),
    HtmlSiteSpec(
        name="turanileiloes",
        base_url="https://turanileiloes.com.br",
        entry_paths=("/imoveis",),
        card_selector="a[href*='/imoveis/']",
        link_pattern=r"/imoveis/\d+-",
        title_selector="h2, h3, h4, .titulo, .title",
        page_param="page",
        max_pages=20,
        climb_to_parent=True,
    ),
    HtmlSiteSpec(
        name="paulobotelho",
        base_url="https://www.paulobotelholeiloeiro.com.br",
        entry_paths=("/lotes/imoveis",),
        card_selector="div.featured-item",
        link_pattern=r"/leiloes/[^/]+/\d+",
        title_selector="h2, h3, h4, .title, a",
        page_param="page",
        max_pages=15,
    ),
    HtmlSiteSpec(
        name="leiloariasmart",
        base_url="https://leiloariasmart.com.br",
        entry_paths=(
            "/leiloes/apartamentos",
            "/leiloes/casas",
            "/leiloes/comerciais",
            "/leiloes/terrenos",
            "/leiloes/rurais",
        ),
        card_selector="div.info-imovel",
        link_pattern=r"/imovel/\d+",
        title_selector="h2, h3, h4, .titulo",
        page_param="page",
        max_pages=10,
        climb_to_parent=True,
    ),
    HtmlSiteSpec(
        name="leiloesrn",
        base_url="https://www.leiloesrn.com.br",
        entry_paths=("/imoveis?tipo=IMOVEL",),
        card_selector="a[href*='/imovel/']",
        link_pattern=r"/imovel/",
        title_selector="h2, h3, h4, p",
        page_param="page",
        max_pages=15,
        climb_to_parent=True,
    ),
    HtmlSiteSpec(
        name="leiloesfreire",
        base_url="https://www.leiloesfreire.com.br",
        entry_paths=("/categoria-lote/7",),
        card_selector="article.single_product",
        link_pattern=r"/leilao/lote/\d+",
        title_selector="h2, h3, h4, .product_name, a",
        page_param="page",
        max_pages=15,
    ),
    HtmlSiteSpec(
        name="araujoleiloes",
        base_url="https://araujoleiloes.com.br",
        entry_paths=("/categoria/1",),
        card_selector="a[href*='/detalhe-lote/']",
        link_pattern=r"/detalhe-lote/\d+",
        title_selector="h2, h3, h4, p",
        page_param="page",
        max_pages=10,
        climb_to_parent=True,
    ),
    HtmlSiteSpec(
        name="flexleiloes",
        base_url="https://www.flexleiloes.com.br",
        entry_paths=("/imoveis/",),
        card_selector="li",
        link_pattern=r"lotes/\d+",
        title_selector="h2, h3, h4, strong, b",
        page_param=None,
        max_pages=1,
    ),
    HtmlSiteSpec(
        name="imovelcorreios",
        base_url="https://www.imovelcorreios.com.br",
        entry_paths=("/imovel/?finalidade=venda",),
        card_selector="div.caixa-imovel a[href*='/imovel/']",
        link_pattern=r"/imovel/\d+/",
        title_selector="h2, h3, h4, .titulo",
        page_param="pag",
        max_pages=15,
    ),
    HtmlSiteSpec(
        name="feiraobrb",
        base_url="https://feiraobrb.com.br",
        entry_paths=("/",),
        card_selector="a[href*='/imovel/']",
        link_pattern=r"/imovel/[A-Z]{2}/",
        title_selector="h2, h3, h4, p",
        page_param=None,
        max_pages=1,
        climb_to_parent=True,
    ),
    HtmlSiteSpec(
        name="d1lance",
        base_url="https://d1lance.com.br",
        entry_paths=("/navegar-pelo-mapa?tipo_filtro=imoveis",),
        card_selector="a[href*='/lote/']",
        link_pattern=r"/lote/[^/]+/\d+",
        title_selector="h2, h3, h4, .card-title, .titulo",
        page_param=None,
        max_pages=1,
        climb_to_parent=True,
    ),
    HtmlSiteSpec(
        name="leilaovip",
        base_url="https://www.leilaovip.com.br",
        entry_paths=("/",),
        card_selector="a[href*='/evento/anuncio/']",
        link_pattern=r"/evento/anuncio/",
        title_selector="h2, h3, h4, .titulo, p",
        page_param=None,
        max_pages=1,
        climb_to_parent=True,
    ),
]


def _make_html_class(spec: HtmlSiteSpec) -> type[HtmlCatalogScraper]:
    cls_name = "".join(p.capitalize() for p in re.split(r"[^a-zA-Z0-9]+", spec.name) if p) + "Scraper"
    return type(
        cls_name,
        (HtmlCatalogScraper,),
        {
            "name": spec.name,
            "base_url": spec.base_url,
            "spec": spec,
            "max_pages": spec.max_pages,
        },
    )


HTML_CATALOG_SCRAPER_CLASSES: dict[str, type[HtmlCatalogScraper]] = {
    spec.name: _make_html_class(spec) for spec in HTML_SITE_SPECS
}
