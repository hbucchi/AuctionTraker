"""Grupo Serrano / Leilões Judiciais S3 white-label platform.

Dozens of regional and national Brazilian auctioneers run on this shared
platform (identifiable by S3 bucket ``906de634c48fb7d34136160b4c353ae4`` and
``/core/api/get-lotes``).

API (verified 2026-12-04):
  POST {base_url}/core/api/get-lotes
  Form body: pg=N&tipo=3   (tipo=3 filters strictly to Imóveis)
  Response JSON:
    {
      "items": [...],
      "totalItems": 38,
      "currentPage": 1,
      "totalPages": 1
    }

Cross-site deduplication:
  Each lot carries ``imovel_id`` (and ``lote_id``) from the shared platform
  database. We set ``extra["canonical_lot"] = f"s3_imovel:{imovel_id}"`` so
  lots cross-listed on multiple partner sites (or on leiloesjudiciais.com.br)
  are deduplicated with 100% precision.

Privacy:
  ``nm_descricao`` is only scanned in-memory for area (m²) and is never stored.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

from ..models import AuctionRound, Listing
from ..parsing import clean, guess_property_type, parse_area
from .base import BaseScraper, ScraperError

_STREETVIEW_RE = re.compile(r"!2d(-?\d+\.\d+)!3d(-?\d+\.\d+)")
_DT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})([+-]\d{2})(?::?(\d{2}))?$")


def _to_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _parse_iso_dt(raw: str | None) -> str | None:
    if not raw:
        return None
    m = _DT_RE.match(raw.strip())
    if not m:
        return None
    tz_h = m.group(3)
    tz_m = m.group(4) or "00"
    return f"{m.group(1)}T{m.group(2)}{tz_h}:{tz_m}"


def _extract_coords(iframe: str | None) -> tuple[float | None, float | None]:
    if not iframe:
        return None, None
    m = _STREETVIEW_RE.search(iframe)
    if not m:
        return None, None
    try:
        lon, lat = float(m.group(1)), float(m.group(2))
        if -35 <= lat <= 6 and -75 <= lon <= -30:
            return lat, lon
    except ValueError:
        pass
    return None, None


def parse_serrano_s3(payload: dict[str, Any], source: str, base_url: str) -> list[Listing]:
    """Parse one page of ``/core/api/get-lotes`` JSON into Listing objects."""
    base = base_url.rstrip("/")
    out: list[Listing] = []
    for it in payload.get("items") or []:
        # Strictly keep real estate (id_segmento == 3 or id_categoria == 3 or imovel_id)
        if it.get("id_segmento") not in (3, "3") and it.get("id_categoria") not in (3, "3") and not it.get("imovel_id"):
            continue

        lote_id = it.get("lote_id")
        leilao_id = it.get("leilao_id")
        if not lote_id or not leilao_id:
            continue

        title = clean(it.get("nm_titulo_lote")) or clean(it.get("nm_titulo_leilao")) or f"Imóvel #{lote_id}"
        url = f"{base}/leilao/index/leilao_id/{leilao_id}/lote/{lote_id}"

        appraisal = _to_float(it.get("vl_lanceminimo"))
        second = _to_float(it.get("vl_lanceinicialsegundoleilao"))
        initial = _to_float(it.get("vl_lanceinicial"))
        bid = _to_float(it.get("vl_lance"))
        current = bid or second or initial or appraisal

        end_date = _parse_iso_dt(it.get("dt_fechamento"))
        rounds: list[AuctionRound] = []
        if appraisal:
            rounds.append(AuctionRound(number=1, date=end_date, min_bid=appraisal))
        if second and (not appraisal or abs(second - appraisal) > 1):
            rounds.append(AuctionRound(number=2, date=end_date, min_bid=second))
        elif not rounds and initial:
            rounds.append(AuctionRound(number=1, date=end_date, min_bid=initial))

        # Extract area from title first, then scan raw description in-memory only
        area = parse_area(title)
        if area is None and it.get("nm_descricao"):
            desc_plain = re.sub(r"<[^>]+>", " ", str(it["nm_descricao"]))
            area = parse_area(desc_plain)

        lat, lon = _extract_coords(it.get("iframe_streetview"))

        img = None
        fotos = it.get("fotos") or []
        if fotos and isinstance(fotos, list) and isinstance(fotos[0], dict):
            img = fotos[0].get("nm_path_completo")

        subcat = clean(it.get("nm_subcategoria"))
        prop_type = guess_property_type(f"{subcat or ''} {title}") or subcat

        imovel_id = it.get("imovel_id")
        canon = f"s3_imovel:{imovel_id}" if imovel_id else f"s3_lote:{lote_id}"

        leilao_title = clean(it.get("nm_titulo_leilao"))
        modality = "judicial"
        if leilao_title and "extrajudicial" in leilao_title.lower():
            modality = "extrajudicial"

        out.append(
            Listing(
                source=source,
                source_id=str(lote_id),
                url=url,
                title=title,
                category="imovel",
                property_type=prop_type,
                modality=modality,
                status=clean(it.get("nm_statuslote")),
                seller=leilao_title,
                city=clean(it.get("nm_cidade")),
                state=clean(it.get("nm_estado")),
                area_m2=area,
                appraisal_value=appraisal,
                current_price=current,
                rounds=rounds,
                end_date=end_date,
                lat=lat,
                lon=lon,
                geo="exato" if lat is not None and lon is not None else None,
                image_url=img,
                bids_count=int(it["nu_qtdelances"]) if it.get("nu_qtdelances") is not None else None,
                extra={"canonical_lot": canon, "leilao_id": str(leilao_id)},
            )
        )
    return out


class SerranoS3Scraper(BaseScraper):
    """Base scraper for any auctioneer running on the Grupo Serrano S3 platform."""

    min_interval = 1.0
    expected_min_listings = 1

    def _post_json(self, url: str, data: dict[str, Any]) -> tuple[dict[str, Any], str]:
        for _ in range(3):
            r = self.session.post(url, data=data, allow_redirects=False)
            if r.status_code in (301, 302, 307, 308) and r.headers.get("Location"):
                loc = r.headers["Location"]
                if loc.startswith("/"):
                    from urllib.parse import urljoin
                    loc = urljoin(url, loc)
                url = loc
                continue
            if r.status_code >= 400:
                raise ScraperError(f"POST {url} -> HTTP {r.status_code}")
            try:
                j = r.json()
            except ValueError as e:
                raise ScraperError(f"POST {url} returned non-JSON: {e}") from e
            if not isinstance(j, dict):
                raise ScraperError(f"POST {url} returned unexpected payload: {str(j)[:80]}")
            return j, url
        raise ScraperError(f"POST {url} -> too many redirects")

    def scrape(self) -> Iterator[Listing]:
        endpoint = f"{self.base_url.rstrip('/')}/core/api/get-lotes"
        effective_base = self.base_url.rstrip("/")
        for page in range(1, self.max_pages + 1):
            data, endpoint = self._post_json(endpoint, {"pg": page, "tipo": "3"})
            if "/core/api/" in endpoint:
                effective_base = endpoint.split("/core/api/")[0]
            if page == 1 and isinstance(data.get("totalItems"), int):
                self.reported_total = data["totalItems"]
            items = parse_serrano_s3(data, self.name, effective_base)
            yield from items
            total_pages = int(data.get("totalPages") or 1)
            if page >= total_pages or not data.get("items"):
                break


# (cli_name, base_url) for every verified accessible Grupo Serrano S3 site
SERRANO_S3_SITES: list[tuple[str, str]] = [
    ("jrleiloes", "https://www.jrleiloes.com.br"),
    ("hdleiloes", "https://www.hdleiloes.com.br"),
    ("alvaroleiloes", "https://www.alvaroleiloes.com.br"),
    ("giordanoleiloes", "https://www.giordanoleiloes.com.br"),
    ("thaisteixeira", "https://www.thaisteixeiraleiloes.com.br"),
    ("alessandroteixeira", "https://www.alessandroteixeiraleiloes.com.br"),
    ("rigolon", "https://www.rigolonleiloes.com.br"),
    ("nortenordeste", "https://www.nortenordesteleiloes.com.br"),
    ("deonizia", "https://www.deonizialeiloes.com.br"),
    ("rioleiloes", "https://www.rioleiloes.com.br"),
    ("cidafixer", "https://www.cidafixerleiloes.com.br"),
    ("paulistana", "https://www.paulistanaleiloes.com.br"),
    ("joserodovalho", "https://www.joserodovalholeiloes.com.br"),
    ("leiloesbahia", "https://www.leiloesjudiciaisbahia.com.br"),
    ("mariafixer", "https://www.mariafixerleiloes.com.br"),
    ("jsilva", "https://www.jsilvaleiloes.com.br"),
    ("carloferrari", "https://www.carloferrarileiloes.com.br"),
    ("gilsonleiloes", "https://www.gilsonleiloes.com.br"),
    ("dmleiloes", "https://www.dmleiloesjudiciais.com.br"),
    ("galvani", "https://www.galvanileiloes.com.br"),
    ("fabiobarbosa", "https://www.fabiobarbosaleiloes.com.br"),
    ("mariafilomena", "https://www.leiloesmariafilomena.com.br"),
    ("fabioleiloes", "https://www.fabioleiloes.com.br"),
    ("jdleiloes", "https://www.jdleiloes.com.br"),
    ("meireles", "https://www.meirelesleiloes.com.br"),
    ("matogrosso", "https://www.matogrossoleiloes.com.br"),
    ("planalto", "https://www.planaltoleiloes.com.br"),
    ("verrileiloes", "https://www.verrileiloes.com.br"),
]


def _make_cls(cli_name: str, url: str) -> type[SerranoS3Scraper]:
    return type(
        f"{cli_name.capitalize()}Scraper",
        (SerranoS3Scraper,),
        {"name": cli_name, "base_url": url},
    )


SERRANO_S3_SCRAPERS: dict[str, type[SerranoS3Scraper]] = {
    cli_name: _make_cls(cli_name, url) for cli_name, url in SERRANO_S3_SITES
}
