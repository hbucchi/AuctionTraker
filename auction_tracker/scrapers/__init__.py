from .alfa import AlfaScraper
from .auditorio360 import AUDITORIO360_SCRAPER_CLASSES
from .base import BaseScraper, ScraperError
from .blueintra import BiasiScraper, FrazaoScraper
from .html_catalog import HTML_CATALOG_SCRAPER_CLASSES
from .pgfn import PgfnScraper
from .picelli import PicelliScraper
from .serrano_s3 import SERRANO_S3_SCRAPERS
from .superbid import SuperbidScraper
from .superbid_exchange import SUPERBID_PARTNER_SCRAPER_CLASSES
from .suporteleiloes import SUPORTE_SCRAPER_CLASSES
from .zuk import ZukScraper

#: every scraper, keyed by its CLI name
REGISTRY: dict[str, type[BaseScraper]] = {
    cls.name: cls
    for cls in (
        ZukScraper,
        BiasiScraper,
        FrazaoScraper,
        SuperbidScraper,
        PicelliScraper,
        AlfaScraper,
        PgfnScraper,
    )
}
REGISTRY.update(SERRANO_S3_SCRAPERS)
REGISTRY.update(SUPORTE_SCRAPER_CLASSES)
REGISTRY.update(SUPERBID_PARTNER_SCRAPER_CLASSES)
REGISTRY.update(AUDITORIO360_SCRAPER_CLASSES)
REGISTRY.update(HTML_CATALOG_SCRAPER_CLASSES)

__all__ = ["REGISTRY", "BaseScraper", "ScraperError"]
