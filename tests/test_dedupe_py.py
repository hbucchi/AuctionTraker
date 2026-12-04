"""Tests for cross-site property deduplication (auction_tracker/dedupe.py)."""

from auction_tracker.dedupe import deduplicate_listings, property_dedupe_key
from auction_tracker.models import Listing


def test_canonical_lot_dedupes_across_white_label_sites():
    a = Listing(
        source="jrleiloes",
        source_id="1001",
        url="https://www.jrleiloes.com.br/leilao/1001",
        title="Apartamento 80m² em Porto Alegre",
        city="Porto Alegre",
        state="RS",
        current_price=250_000.0,
        extra={"canonical_lot": "s3:230547"},
    )
    b = Listing(
        source="leiloesjudiciais",
        source_id="1001",
        url="https://www.leiloesjudiciais.com.br/leilao/1001",
        title="Apartamento 80m² em Porto Alegre",
        city="Porto Alegre",
        state="RS",
        current_price=250_000.0,
        address="Rua da Praia, 100",
        appraisal_value=400_000.0,
        extra={"canonical_lot": "s3:230547"},
    )
    out, removed = deduplicate_listings([a, b])
    assert removed == 1
    assert len(out) == 1
    # Richest listing wins (has address + appraisal_value) and keeps alternate source
    assert out[0].source == "leiloesjudiciais"
    assert out[0].dedupe_key == "canon:s3:230547"
    assert any(x["source"] == "jrleiloes" for x in out[0].extra["also_on"])


def test_matricula_dedupes_different_titles():
    a = Listing(
        source="zuk",
        source_id="1",
        url="https://zuk/1",
        title="Casa 120m² - Matrícula nº 45.678 - Centro",
        city="Campinas",
        state="SP",
        current_price=300_000.0,
    )
    b = Listing(
        source="megaleiloes",
        source_id="2",
        url="https://mega/2",
        title="Imóvel Residencial Matricula 45678",
        city="Campinas",
        state="SP",
        current_price=280_000.0,
    )
    assert property_dedupe_key(a) == "mat:SP|campinas|45678"
    assert property_dedupe_key(b) == "mat:SP|campinas|45678"
    out, removed = deduplicate_listings([a, b])
    assert removed == 1
    assert len(out) == 1
    assert out[0].current_price == 280_000.0


def test_cnj_dedupes_same_area_but_keeps_distinct_lots():
    a = Listing(
        source="site1", source_id="1", url="https://s1/1",
        title="Terreno 500m² Proc. 0012345-67.2022.8.26.0100",
        city="São Paulo", state="SP", area_m2=500.0, current_price=100_000.0,
    )
    b = Listing(
        source="site2", source_id="2", url="https://s2/2",
        title="Lote urbano 500m² - 0012345-67.2022.8.26.0100",
        city="Sao Paulo", state="SP", area_m2=501.0, current_price=100_000.0,
    )
    c = Listing(
        source="site2", source_id="3", url="https://s2/3",
        title="Apartamento 90m² - 0012345-67.2022.8.26.0100",
        city="São Paulo", state="SP", area_m2=90.0, current_price=200_000.0,
    )
    out, removed = deduplicate_listings([a, b, c])
    assert removed == 1
    assert len(out) == 2


def test_address_street_number_dedupes():
    a = Listing(
        source="zuk", source_id="1", url="https://zuk/1",
        title="Apartamento 65m²", address="Av. Paulista, 1500 - Bela Vista",
        city="São Paulo", state="SP", area_m2=65.0, current_price=400_000.0,
    )
    b = Listing(
        source="frazao", source_id="2", url="https://frazao/2",
        title="Apto Bela Vista 64m²", address="Avenida Paulista, nº 1500",
        city="Sao Paulo", state="SP", area_m2=64.0, current_price=410_000.0,
    )
    out, removed = deduplicate_listings([a, b])
    assert removed == 1
    assert len(out) == 1
