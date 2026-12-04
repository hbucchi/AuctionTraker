"""Shared scraper for Brazilian auctioneers on the Suporte Leilões platform.

Suporte Leilões powers dozens of regional and national auctioneers across
three HTML template generations (all server-rendered, polite HTTP GET,
paginated via ``?page=N``):

* **v1** (``/buscador?categoria=<id>&page=N``): ``<article class="lote-main">``
  cards (e.g. Luthero, TriLeilões, Vecchi, Leilões Monteiro, Leilões PB,
  Buaiz, Leilão Brasil).
* **v2** (``/lotes?categoria=Im%C3%B3veis&page=N``): anchor cards linking to
  ``/lote/<id>-...`` or ``/leilao/<id>/lote/<n>`` (e.g. Klockner, Saraiva,
  Lance Vip, Sued Peter).
* **v3** (``/busca?tipo=Imoveis&page=N``): cards linking to
  ``/oferta/leilao/imoveis/...`` (e.g. Je Leilões, DH Leilões, Rymer,
  Portella, Leilões Araújo, ABA Leilões, Marco Túlio).

Only real-estate (``imóveis``) lots are scraped and emitted.
"""

from __future__ import annotations

import re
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

# ---------------------------------------------------------------------------
# Helpers shared across V1 / V2 / V3
# ---------------------------------------------------------------------------

_UF_RE = re.compile(
    r"\b([A-ZÀ-Úa-zà-ú][A-Za-zÀ-ú\s\.'-]{1,40}?)\s*[/\-–]\s*"
    r"(AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO)\b"
)
_BRL_RE = re.compile(r"R\$\s*([\d.]+,\d{2})")
_BG_URL_RE = re.compile(r"url\(\s*['\"]?([^'\"\)]+)['\"]?\s*\)")
_LOTE_ID_RE = re.compile(
    r"(?:/id-(\d+)|/lote/(\d+)|/leilao/(\d+)/lote/(\d+)|/leiloes/(\d+))"
)

_NON_RE_TERMS = (
    "veiculo", "veiculos", "automovel", "motocicleta", "caminhao", "onibus",
    "sucata", "trator", "retroescavadeira", "empilhadeira", "colheitadeira",
    "maquina", "equipamento", "eletrodomestico", "moveis", "informatica",
    "semovente", "bovino", "equino", "detran", "honda ", "fiat ", "volkswagen ",
    "chevrolet ", "toyota ", "ford ", "yamaha ", "mercedes-benz", "scania ",
)

_RE_TERMS = (
    "imovel", "imoveis", "casa", "apartamento", "apto", "terreno", "loteamento",
    "gleba", "fazenda", "sitio", "chacara", "sala", "loja", "galpao", "predio",
    "comercial", "residencial", "rural", "sobrado", "cobertura", "kitnet",
    "flat", "studio", "garagem", "vaga", "fracao ideal", "area de terra",
    "matricula", "condominio", "edificio", "alvenaria", "hectare", "m2", "m²",
)


def _is_real_estate(title: str, url: str = "", category_hint: str = "") -> bool:
    """Return True if the lot looks like real estate rather than vehicles/goods."""
    blob = strip_accents(f"{title} {category_hint} {url}").lower()
    if "/imoveis/" in blob or "/imovel/" in blob:
        return True
    has_re = any(t in blob for t in _RE_TERMS)
    has_non_re = any(t in blob for t in _NON_RE_TERMS)
    if has_non_re and not has_re:
        return False
    return True


def _extract_lot_id(href: str, fallback_idx: int) -> str:
    m = _LOTE_ID_RE.search(href)
    if m:
        if m.group(3) and m.group(4):
            return f"{m.group(3)}-{m.group(4)}"
        for g in (1, 2, 5):
            if m.group(g):
                return m.group(g)
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", href.strip("/"))[-40:]
    return slug or f"lot-{fallback_idx}"


def _extract_prices(text: str) -> tuple[float | None, float | None, float | None]:
    """Return ``(price, appraisal, min_bid)`` parsed from card text."""
    # Some templates put "R$" and the number in separate tags -> "R$ | 95.000,00"
    norm = re.sub(r"R\$\s*\|\s*", "R$ ", text)
    norm = re.sub(r":\s*\|\s*R\$", ": R$", norm)
    appraisal = None
    price = None
    min_bid = None

    # Look for labeled prices first
    for m in re.finditer(
        r"(avalia[cç][aã]o|valor\s+de\s+avalia[cç][aã]o|1[ºo°]\s*leil[aã]o|"
        r"2[ºo°]\s*leil[aã]o|lance\s+inicial|lance\s+m[ií]nimo|lance\s+atual|"
        r"lance\s+sugerido|valor\s+inicial|proposta\s+m[ií]nima|pre[cç]o\s+m[ií]nimo|"
        r"venda\s+direta)\s*:?\s*R\$\s*([\d.]+,\d{2})",
        norm,
        re.IGNORECASE,
    ):
        label = strip_accents(m.group(1)).lower()
        val = parse_brl(m.group(2))
        if val is None or val <= 0:
            continue
        if "avaliacao" in label or "1o" in label or "1º" in label or "1°" in label:
            if appraisal is None or val > appraisal:
                appraisal = val
            if price is None:
                price = val
        elif "2o" in label or "2º" in label or "2°" in label:
            price = val
            min_bid = val
        elif "atual" in label:
            price = val
        else:
            if min_bid is None or val < min_bid:
                min_bid = val
            if price is None or val < price:
                price = val

    # Fallback: all R$ amounts on the card
    if price is None:
        amounts = [v for m in _BRL_RE.finditer(norm) if (v := parse_brl(m.group(1))) and v > 0]
        if amounts:
            price = min(amounts)
            if len(amounts) >= 2 and max(amounts) > price:
                appraisal = max(amounts)
            min_bid = price

    return price, appraisal, min_bid


def _extract_image(card: Tag, base_url: str) -> str | None:
    img = card.select_one("img[src], img[data-src]")
    if img:
        src = img.get("data-src") or img.get("src") or ""
        if src and not src.startswith("data:") and "placeholder" not in src.lower():
            return urljoin(base_url, src)
    for el in card.select("[style*='background']"):
        m = _BG_URL_RE.search(el.get("style") or "")
        if m:
            src = m.group(1)
            if src and not src.startswith("data:"):
                return urljoin(base_url, src)
    return None


def _extract_city_uf(text: str) -> tuple[str | None, str | None]:
    m = _UF_RE.search(text)
    if m:
        raw_city = clean(m.group(1))
        # Take the rightmost segment after separators like " - ", ", ", " em "
        raw_city = re.split(r"\s+[-–,]\s+|\s+(?:em|na|no)\s+", raw_city, flags=re.IGNORECASE)[-1]
        city = raw_city.strip(" ,.-|")
        if city and len(city) <= 40:
            return city, m.group(2).upper()
    return split_city_uf(text)


def _extract_status(text: str) -> str | None:
    low = strip_accents(text).lower()
    if "venda direta" in low or "v. direta" in low:
        return "venda_direta"
    if "aberto" in low or "em andamento" in low or "em aberto" in low:
        return "aberto"
    if "breve" in low or "agendado" in low or "futuro" in low:
        return "em_breve"
    if "encerrado" in low or "arrematado" in low or "finalizado" in low:
        return "encerrado"
    if "suspenso" in low or "cancelado" in low:
        return "suspenso"
    return None


def _extract_modality(text: str) -> str | None:
    low = strip_accents(text).lower()
    if "venda direta" in low or "v. direta" in low:
        return "venda_direta"
    if "extrajudicial" in low:
        return "extrajudicial"
    if "judicial" in low or "vara" in low or "tj" in low or "trt" in low:
        return "judicial"
    return None


def _has_next_page(soup: BeautifulSoup, current_page: int) -> bool:
    next_p = current_page + 1
    for a in soup.select("a[href]"):
        href = a.get("href") or ""
        if f"page={next_p}" in href or f"pagina={next_p}" in href:
            return True
    return False


def detect_imoveis_category_id(html: str) -> str | None:
    """Detect the numeric ``categoria=<id>`` for Imóveis on a V1 ``/buscador`` page."""
    soup = BeautifulSoup(html, "lxml")
    for opt in soup.select("select[name*='categoria'] option, a[href*='categoria=']"):
        txt = strip_accents(opt.get_text(" ", strip=True)).lower()
        if "imov" in txt:
            if opt.name == "option" and opt.get("value"):
                return str(opt["value"]).strip()
            href = opt.get("href") or ""
            m = re.search(r"categoria=(\d+)", href)
            if m:
                return m.group(1)
    return None


# ---------------------------------------------------------------------------
# Pure HTML parsers (unit-testable offline)
# ---------------------------------------------------------------------------

def parse_suporte_v1_html(html: str, source: str, base_url: str) -> tuple[list[Listing], bool]:
    """Parse a Suporte Leilões V1 ``/buscador`` page (``article.lote-main``)."""
    soup = BeautifulSoup(html, "lxml")
    cards = soup.select("article.lote-main")
    out: list[Listing] = []
    seen: set[str] = set()

    for idx, card in enumerate(cards):
        link = card.select_one("a[href*='/lote/'], a.link-img[href], a[href]")
        if not link or not link.get("href"):
            continue
        href = link["href"]
        url = urljoin(base_url, href)
        lot_id = _extract_lot_id(href, idx)
        if lot_id in seen:
            continue

        title_el = card.select_one(
            ".titulo, .title, h2, h3, h4, .descricao, .nome-lote, a[title]"
        )
        title = clean(
            title_el.get("title") if title_el and title_el.name == "a" and title_el.get("title")
            else (title_el.get_text(" ", strip=True) if title_el else "")
        )
        full_text = clean(card.get_text(" | ", strip=True))
        if not title or len(title) < 5:
            parts = [p.strip() for p in full_text.split("|") if len(p.strip()) >= 12]
            title = parts[0] if parts else full_text[:140]
        title = title[:200]

        cat_el = card.select_one(".categoria, .subcategoria, .badge")
        cat_hint = clean(cat_el.get_text(" ", strip=True)) if cat_el else ""
        if not _is_real_estate(title, url, cat_hint):
            continue

        seen.add(lot_id)
        price, appraisal, _ = _extract_prices(full_text)
        loc_el = card.select_one(".localizacao, .cidade, .local")
        loc_text = clean(loc_el.get_text(" ", strip=True)) if loc_el else ""
        city, state = _extract_city_uf(loc_text or full_text)
        area_m2 = parse_area(title) or parse_area(full_text)
        status = _extract_status(full_text)
        modality = _extract_modality(full_text)
        end_date = parse_br_datetime(full_text)
        image_url = _extract_image(card, base_url)

        out.append(
            Listing(
                source=source,
                source_id=lot_id,
                url=url,
                title=title,
                category="imoveis",
                property_type=guess_property_type(f"{cat_hint} {title}"),
                modality=modality,
                status=status,
                state=state,
                city=city,
                area_m2=area_m2,
                current_price=price,
                appraisal_value=appraisal,
                end_date=end_date,
                image_url=image_url,
            )
        )

    return out, bool(cards)


def parse_suporte_v2_html(html: str, source: str, base_url: str) -> tuple[list[Listing], bool]:
    """Parse a Suporte Leilões V2 ``/lotes`` page (anchor cards to ``/lote/``)."""
    soup = BeautifulSoup(html, "lxml")
    anchors = soup.select("a[href*='/lote/']")
    out: list[Listing] = []
    seen: set[str] = set()

    for idx, a in enumerate(anchors):
        href = a.get("href") or ""
        if not re.search(r"/lote/\d+|/leilao/\d+/lote/\d+", href):
            continue
        lot_id = _extract_lot_id(href, idx)
        if lot_id in seen:
            continue

        card: Tag = a
        if len(card.get_text(strip=True)) < 25 and card.parent:
            card = card.parent
        full_text = clean(card.get_text(" | ", strip=True))
        if len(full_text) < 10:
            continue

        url = urljoin(base_url, href)
        title_el = card.select_one("h2, h3, h4, .titulo, [class*='title'], [class*='titulo'], [class*='nome']")
        title = clean(title_el.get_text(" ", strip=True)) if title_el else ""
        if not title or len(title) < 6:
            parts = [
                p.strip() for p in full_text.split("|")
                if len(p.strip()) >= 12 and not p.strip().startswith("R$")
            ]
            title = parts[0] if parts else full_text[:140]
        title = title[:200]

        if not _is_real_estate(title, url, full_text[:80]):
            continue

        seen.add(lot_id)
        price, appraisal, _ = _extract_prices(full_text)
        city, state = _extract_city_uf(full_text)
        area_m2 = parse_area(title) or parse_area(full_text)
        status = _extract_status(full_text)
        modality = _extract_modality(full_text)
        end_date = parse_br_datetime(full_text)
        image_url = _extract_image(card, base_url)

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
                state=state,
                city=city,
                area_m2=area_m2,
                current_price=price,
                appraisal_value=appraisal,
                end_date=end_date,
                image_url=image_url,
            )
        )

    return out, bool(out)


def parse_suporte_v3_html(html: str, source: str, base_url: str) -> tuple[list[Listing], bool]:
    """Parse a Suporte Leilões V3 ``/busca?tipo=Imoveis`` page."""
    soup = BeautifulSoup(html, "lxml")
    anchors = soup.select("a[href*='/oferta/leilao/']")
    out: list[Listing] = []
    seen: set[str] = set()

    for idx, a in enumerate(anchors):
        href = a.get("href") or ""
        lot_id = _extract_lot_id(href, idx)
        if lot_id in seen:
            continue

        card = a.find_parent("article") or a.find_parent(
            "div", class_=re.compile(r"box-resultado|card|lote|item", re.I)
        )
        if card is None:
            card = a.parent or a
            if len(card.get_text(strip=True)) < 40 and card.parent:
                card = card.parent

        full_text = clean(card.get_text(" | ", strip=True))
        if len(full_text) < 10:
            continue

        url = urljoin(base_url, href)
        title_el = card.select_one("h2, h3, h4, .descricao, .titulo-lote, .nome, p")
        title = clean(title_el.get_text(" ", strip=True)) if title_el else ""
        if not title or len(title) < 10 or title.lower().startswith("lote "):
            parts = [
                p.strip() for p in full_text.split("|")
                if len(p.strip()) >= 15
                and not p.strip().startswith("R$")
                and not re.match(r"^(?:LOTE\s+[\d.]+|C[oó]digo\s+\d+|At[eé]\s+\d)", p.strip(), re.I)
            ]
            title = parts[0] if parts else (title or full_text[:140])
        title = title[:200]

        if not _is_real_estate(title, url):
            continue

        seen.add(lot_id)
        price, appraisal, _ = _extract_prices(full_text)
        city, state = _extract_city_uf(full_text)
        area_m2 = parse_area(title) or parse_area(full_text)
        status = _extract_status(full_text)
        modality = _extract_modality(full_text)
        end_date = parse_br_datetime(full_text)
        image_url = _extract_image(card, base_url)

        out.append(
            Listing(
                source=source,
                source_id=lot_id,
                url=url,
                title=title,
                category="imoveis",
                property_type=guess_property_type(f"{href} {title}"),
                modality=modality,
                status=status,
                state=state,
                city=city,
                area_m2=area_m2,
                current_price=price,
                appraisal_value=appraisal,
                end_date=end_date,
                image_url=image_url,
            )
        )

    return out, bool(out)


# ---------------------------------------------------------------------------
# Scraper classes
# ---------------------------------------------------------------------------

class SuporteLeiloesScraper(BaseScraper):
    """Generic scraper for any Suporte Leilões tenant (v1, v2, or v3)."""

    variant: str = "v1"  # "v1" | "v2" | "v3"
    category_id: str | None = "2"  # V1 only; None = auto-detect from /buscador
    min_interval: float = 1.0
    max_pages: int = 50
    expected_min_listings: int = 0

    def _page_url(self, page: int, cat_id: str | None = None) -> str:
        base = self.base_url.rstrip("/")
        if self.variant == "v1":
            cid = cat_id or self.category_id or "2"
            return f"{base}/buscador?categoria={cid}&page={page}"
        if self.variant == "v2":
            return f"{base}/lotes?categoria=Im%C3%B3veis&page={page}"
        return f"{base}/busca?tipo=Imoveis&page={page}"

    def scrape(self) -> Iterator[Listing]:
        cat_id = self.category_id
        if self.variant == "v1" and cat_id is None:
            r0 = self.get(f"{self.base_url.rstrip('/')}/buscador")
            cat_id = detect_imoveis_category_id(r0.text) or "2"

        seen_ids: set[str] = set()
        for page in range(1, self.max_pages + 1):
            url = self._page_url(page, cat_id)
            try:
                r = self.get(url)
            except ScraperError as exc:
                if page == 1:
                    raise
                self.log.warning("Stopping at page %d: %s", page, exc)
                break

            if self.variant == "v1":
                items, had_cards = parse_suporte_v1_html(r.text, self.name, self.base_url)
            elif self.variant == "v2":
                items, had_cards = parse_suporte_v2_html(r.text, self.name, self.base_url)
            else:
                items, had_cards = parse_suporte_v3_html(r.text, self.name, self.base_url)

            new_count = 0
            for it in items:
                if it.id not in seen_ids:
                    seen_ids.add(it.id)
                    new_count += 1
                    yield it

            if not had_cards or new_count == 0:
                break

            soup = BeautifulSoup(r.text, "lxml")
            if not _has_next_page(soup, page):
                break


# (scraper_name, base_url, variant, category_id)
SUPORTE_SITES: list[tuple[str, str, str, str | None]] = [
    # V1 (/buscador?categoria=...)
    ("lutheroleiloes", "https://lutheroleiloes.com.br", "v1", "2"),
    ("trileiloes", "https://trileiloes.com.br", "v1", "2"),
    ("vecchileiloes", "https://vecchileiloes.com.br", "v1", "2"),
    ("leiloesmonteiro", "https://leiloesmonteiro.com.br", "v1", "2"),
    ("leiloespb", "https://www.leiloespb.com.br", "v1", "2"),
    ("buaizleiloes", "https://www.buaizleiloes.com.br", "v1", "2"),
    ("leilaobrasil", "https://www.leilaobrasil.com.br", "v1", None),
    # V2 (/lotes?categoria=Imóveis)
    ("kleiloes", "https://kleiloes.com.br", "v2", None),
    ("saraivaleiloes", "https://saraivaleiloes.com.br", "v2", None),
    ("lancevip", "https://lancevip.com.br", "v2", None),
    ("suedpeterleiloes", "https://suedpeterleiloes.com.br", "v2", None),
    # V3 (/busca?tipo=Imoveis)
    ("jeleiloes", "https://jeleiloes.com.br", "v3", None),
    ("dhleiloes", "https://dhleiloes.com.br", "v3", None),
    ("rymerleiloes", "https://rymerleiloes.com.br", "v3", None),
    ("portellaleiloes", "https://portellaleiloes.com.br", "v3", None),
    ("leiloesaraujo", "https://www.leiloesaraujo.com.br", "v3", None),
    ("abaleiloes", "https://www.abaleiloes.com.br", "v3", None),
    ("marcotulioleiloes", "https://www.marcotulioleiloes.com.br", "v3", None),
]


def _make_class(
    site_name: str, site_url: str, site_variant: str, cat_id: str | None
) -> type[SuporteLeiloesScraper]:
    cls_name = "".join(p.capitalize() for p in re.split(r"[^a-zA-Z0-9]+", site_name) if p) + "Scraper"
    return type(
        cls_name,
        (SuporteLeiloesScraper,),
        {
            "name": site_name,
            "base_url": site_url,
            "variant": site_variant,
            "category_id": cat_id,
        },
    )


SUPORTE_SCRAPER_CLASSES: dict[str, type[SuporteLeiloesScraper]] = {
    name: _make_class(name, url, variant, cat_id)
    for name, url, variant, cat_id in SUPORTE_SITES
}
