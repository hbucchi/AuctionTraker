"""Offline unit tests for the new multi-site platform scrapers and registry."""

from __future__ import annotations

from auction_tracker.dedupe import deduplicate_listings
from auction_tracker.scrapers import REGISTRY
from auction_tracker.scrapers.auditorio360 import parse_auditorio360_html
from auction_tracker.scrapers.html_catalog import HTML_SITE_SPECS, parse_html_cards
from auction_tracker.scrapers.serrano_s3 import parse_serrano_s3
from auction_tracker.scrapers.suporteleiloes import (
    detect_imoveis_category_id,
    parse_suporte_v1_html,
    parse_suporte_v2_html,
    parse_suporte_v3_html,
)


def test_registry_integrity_and_sharding():
    assert len(REGISTRY) >= 75
    for name, cls in REGISTRY.items():
        assert cls.name == name
        assert cls.base_url.startswith("http")
        assert cls.min_interval >= 1.0

    # Verify 8-shard round-robin covers every scraper exactly once
    names = sorted(REGISTRY)
    shards = [names[i::8] for i in range(8)]
    flattened = [n for s in shards for n in s]
    assert sorted(flattened) == names


def test_serrano_s3_parser_and_canonical_dedupe():
    payload = {
        "items": [
            {
                "id_segmento": 3,
                "imovel_id": 98765,
                "leilao_id": 500,
                "lote_id": 111,
                "nm_titulo_lote": "Casa Residencial 120m² - Centro, Curitiba/PR",
                "nm_descricao": "Imóvel com área construída de 120,50 m², matrícula 44321.",
                "nm_cidade": "Curitiba",
                "nm_estado": "PR",
                "vl_lanceinicial": "250000.00",
                "vl_lanceminimo": "400000.00",
                "nm_status": "Aberto",
                "nm_modalidade": "Judicial",
                "nm_tipo_bem": "Casa",
            }
        ]
    }
    a = parse_serrano_s3(payload, "jrleiloes", "https://www.jrleiloes.com.br")[0]
    b = parse_serrano_s3(payload, "hdleiloes", "https://www.hdleiloes.com.br")[0]
    assert a.extra["canonical_lot"] == "s3_imovel:98765"
    assert a.area_m2 in (120.0, 120.5)
    assert a.current_price == 250000.0
    assert a.appraisal_value == 400000.0

    # Cross-site deduplication should collapse both partner portals into 1 listing
    deduped, removed = deduplicate_listings([a, b])
    assert len(deduped) == 1
    assert removed == 1
    assert deduped[0].dedupe_key == "canon:s3_imovel:98765"


def test_suporte_v1_v2_v3_parsers_and_vehicle_filter():
    v1_html = """
    <select name="categoria"><option value="1">Veículos</option><option value="2">Imóveis</option></select>
    <article class="lote-main">
      <a class="link-img" href="/eventos/leilao/apto-22/lote/11253/apto-22"></a>
      <span class="categoria">Apartamentos</span>
      <h3 class="titulo">Apartamento 65m² no Jd. Paulista, Ribeirão Preto/SP</h3>
      <div class="localizacao">Ribeirão Preto - SP</div>
      <div>Lance Inicial R$ 131.748,73 | Avaliação R$ 220.000,00 | Aberto para Lances</div>
    </article>
    <article class="lote-main">
      <a class="link-img" href="/eventos/leilao/honda/lote/99999/honda-civic"></a>
      <span class="categoria">Veículos</span>
      <h3 class="titulo">Honda Civic 2020 Automóvel Completo</h3>
      <div>Lance Inicial R$ 70.000,00</div>
    </article>
    """
    assert detect_imoveis_category_id(v1_html) == "2"
    v1_items, had = parse_suporte_v1_html(v1_html, "lutheroleiloes", "https://lutheroleiloes.com.br")
    assert had is True
    assert len(v1_items) == 1
    assert v1_items[0].city == "Ribeirão Preto"
    assert v1_items[0].state == "SP"
    assert v1_items[0].current_price == 131748.73
    assert v1_items[0].appraisal_value == 220000.0

    v2_html = """
    <a class="kl-blot" href="/lote/57974-imovel-sao-jorge-do-ivai-pr">
      <h3>Imóvel Comercial 200m² - São Jorge do Ivaí/PR</h3>
      <span>Lance inicial R$ 240.000,00</span>
      <span>Venda Direta</span>
    </a>
    """
    v2_items, _ = parse_suporte_v2_html(v2_html, "kleiloes", "https://kleiloes.com.br")
    assert len(v2_items) == 1
    assert v2_items[0].source_id == "57974"
    assert v2_items[0].state == "PR"
    assert v2_items[0].current_price == 240000.0

    v3_html = """
    <div class="box-resultado-pesquisa">
      <a href="/oferta/leilao/imoveis/casas/575/id-39542/casa-arapongas">
        <div class="titulo">LOTE 1.1 - Casas</div>
      </a>
      <p>Casa com 125m² no Res. Araucária em Arapongas/PR</p>
      <span>Avaliação:</span><span>R$</span><span>95.000,00</span>
      <span>Lance sugerido:</span><span>R$</span><span>65.000,00</span>
    </div>
    """
    v3_items, _ = parse_suporte_v3_html(v3_html, "jeleiloes", "https://jeleiloes.com.br")
    assert len(v3_items) == 1
    assert v3_items[0].source_id == "39542"
    assert v3_items[0].state == "PR"
    assert v3_items[0].current_price == 65000.0
    assert v3_items[0].appraisal_value == 95000.0


def test_auditorio360_parser():
    html = """
    <div class="card">
      <div class="card-content">
        <a href="/leilao/galpao-567-m2-santo-cristo-rj/lote_id/424">
          GALPÃO 567 M² NA RUA PEDRO ALVES, 99, SANTO CRISTO/RJ
        </a>
        <span>Lance Inicial: R$ 650.000,00</span>
      </div>
    </div>
    """
    items, _ = parse_auditorio360_html(html, "rafaelcoutinho", "https://www.rafaelcoutinho.lel.br")
    assert len(items) == 1
    assert items[0].source_id == "424"
    assert items[0].state == "RJ"
    assert items[0].current_price == 650000.0
    assert items[0].area_m2 == 567.0


def test_html_catalog_parser():
    spec = next(s for s in HTML_SITE_SPECS if s.name == "megaleiloes")
    html = """
    <div class="card">
      <a class="card-title" href="https://www.megaleiloes.com.br/imoveis/sp/rio-claro/casa-X12345">
        Casa 150m² no Centro, Rio Claro/SP
      </a>
      <div>Judicial | 1ª Praça: 04/12/2026 às 16:00 R$ 400.000,00 | 2ª Praça: 27/01/2027 às 16:00 R$ 240.000,00</div>
    </div>
    """
    items = parse_html_cards(html, spec)
    assert len(items) == 1
    assert items[0].source == "megaleiloes"
    assert items[0].source_id == "X12345"
    assert items[0].city == "Rio Claro"
    assert items[0].state == "SP"
    assert items[0].current_price == 240000.0
    assert items[0].appraisal_value == 400000.0
