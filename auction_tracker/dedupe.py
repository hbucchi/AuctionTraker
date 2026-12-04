"""Cross-site property deduplication.

When scraping 100+ Brazilian auction sites, the same physical property often
appears on multiple portals:
  1. White-label network cross-listings (e.g., Grupo Serrano / S3 partner sites
     sharing the exact same ``lote_id``).
  2. Banks (Santander, Itaú, Bradesco, Caixa, BB) or courts listing the same
     property on both their own portal and one or more leiloeiros.
  3. Re-listings or multiple lots sharing the exact same matrícula or address.

``property_dedupe_key(listing)`` computes a deterministic canonical index key
using a tiered strategy (strongest available identifier wins):
  - Tier 0: ``extra["canonical_lot"]`` (exact shared platform lot id)
  - Tier 1: Cartório matrícula + city + state (``mat:{uf}|{city}|{matricula}``)
  - Tier 2: CNJ lawsuit number + city + state + rounded area
  - Tier 3: Normalized street + number + city + state + rounded area
  - Tier 4: Normalized title + city + state + rounded area (matches web/dedupe.js)

``deduplicate_listings(listings)`` merges duplicates while keeping the richest
record as primary and preserving alternate sources in ``extra["also_on"]``.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from .models import Listing

_CNJ_RE = re.compile(r"\b(\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})\b")
_MATRICULA_RE = re.compile(
    r"\bmatr[ií]cula\s*(?:n[º°o.]*\s*)?(\d{2,}(?:\.\d{3})*)\b",
    re.I,
)
_STREET_NUM_RE = re.compile(
    r"\b((?:rua|r\.|av\.|avenida|alameda|al\.|travessa|tv\.|estrada|rodovia|praca|praça|largo)\s+"
    r"[a-z0-9\s]{3,45}?)[,\s]+(?:n[º°o.]*\s*)?(\d{1,5})\b",
    re.I,
)


def _norm(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFD", str(s))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return s


def _area_bucket(area: float | None, step: int = 5) -> str:
    if not area or area <= 0:
        return ""
    return str(int(round(area / step) * step))


def property_dedupe_key(x: Listing) -> str | None:
    """Compute a canonical cross-site deduplication key for a listing."""
    # Tier 0: explicit shared platform canonical lot id
    canon = (x.extra or {}).get("canonical_lot")
    if canon:
        return f"canon:{canon}"

    uf = (x.state or "").strip().upper()[:2]
    city = _norm(x.city)
    blob = " ".join(p for p in (x.title, x.address) if p)

    # Tier 1: Matrícula number + city + state
    if uf and city:
        m = _MATRICULA_RE.search(blob)
        if m:
            mat = re.sub(r"\D+", "", m.group(1)).lstrip("0")
            if len(mat) >= 3:
                return f"mat:{uf}|{city}|{mat}"

    # Tier 2: CNJ judicial process number + city + state + area bucket
    if uf and city:
        m = _CNJ_RE.search(blob)
        if m:
            area_b = _area_bucket(x.area_m2, step=5)
            # Include area bucket (or normalized title prefix) so distinct lots
            # from the same judicial process are not collapsed together.
            sub = area_b or _norm(x.title)[:40]
            return f"cnj:{uf}|{city}|{m.group(1)}|{sub}"

    # Tier 3: Normalized street + street number + city + state + area bucket
    if uf and city and x.address:
        m = _STREET_NUM_RE.search(x.address)
        if m:
            street = _norm(m.group(1))
            # normalize common street prefixes
            street = re.sub(r"^(r|rua|av|avenida|al|alameda|tv|travessa)\s+", "", street)
            num = m.group(2).lstrip("0") or "0"
            area_b = _area_bucket(x.area_m2, step=10)
            if len(street) >= 4:
                return f"addr:{uf}|{city}|{street}|{num}|{area_b}"

    # Tier 4: Title + city + state + area (matches web/dedupe.js)
    title_n = _norm(x.title)
    if uf and city and len(title_n) >= 12:
        area_b = _area_bucket(x.area_m2, step=5)
        return f"sim:{uf}|{city}|{area_b}|{title_n[:90]}"

    return None


def _completeness_score(x: Listing) -> tuple[int, int, float, str]:
    """Higher tuple = better primary record to keep."""
    fields = (
        x.current_price is not None and x.current_price > 0,
        x.appraisal_value is not None and x.appraisal_value > 0,
        x.area_m2 is not None and x.area_m2 > 0,
        bool(x.address),
        bool(x.city),
        bool(x.state),
        bool(x.neighborhood),
        bool(x.image_url),
        bool(x.end_date),
        bool(x.rounds),
        bool(x.seller),
    )
    filled = sum(1 for f in fields if f)
    has_price = 1 if (x.current_price is not None and x.current_price > 0) else 0
    # Prefer lower current_price on tie (more attractive / updated round)
    neg_price = -(x.current_price or 1e12)
    return (has_price, filled, neg_price, x.id)


def _merge_missing(winner: Listing, dup: Listing) -> None:
    """Fill blank fields on winner from duplicate without overwriting populated data."""
    for attr in (
        "address", "neighborhood", "city", "state", "area_m2",
        "appraisal_value", "end_date", "image_url", "seller",
        "property_type", "modality", "bedrooms", "buyer_pays_debts",
        "debts_source", "occupied", "lat", "lon", "geo",
    ):
        if getattr(winner, attr) in (None, "") and getattr(dup, attr) not in (None, ""):
            setattr(winner, attr, getattr(dup, attr))
    if not winner.rounds and dup.rounds:
        winner.rounds = list(dup.rounds)
    also = winner.extra.setdefault("also_on", [])
    if not any(a.get("id") == dup.id for a in also):
        also.append({
            "id": dup.id,
            "source": dup.source,
            "url": dup.url,
            "price": dup.current_price,
        })


_STRONG_PREFIXES = ("canon:", "mat:", "cnj:")


def deduplicate_listings(listings: Iterable[Listing]) -> tuple[list[Listing], int]:
    """Deduplicate listings across sites using ``property_dedupe_key``.

    Strong unique keys (``canon:``, ``mat:``, ``cnj:``) always merge.
    Fuzzy keys (``addr:``, ``sim:``) only merge across *different* sources so
    distinct units in the same building/lot on the same auctioneer are never
    collapsed together.

    Returns ``(unique_listings, num_removed)``.
    """
    by_key: dict[str, Listing] = {}
    passthrough: list[Listing] = []
    order: list[str] = []
    removed = 0

    for item in listings:
        key = property_dedupe_key(item)
        item.dedupe_key = key
        if not key:
            passthrough.append(item)
            continue
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = item
            order.append(key)
        elif not key.startswith(_STRONG_PREFIXES) and existing.source == item.source and existing.source_id != item.source_id:
            # Distinct lot IDs on the same website sharing only a fuzzy title/address key
            passthrough.append(item)
        else:
            removed += 1
            if _completeness_score(item) > _completeness_score(existing):
                _merge_missing(item, existing)
                by_key[key] = item
            else:
                _merge_missing(existing, item)

    out = [by_key[k] for k in order] + passthrough
    return out, removed
