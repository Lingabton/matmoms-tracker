"""Scrape runner — orchestrates full scrape sessions across chains and stores."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import date
from pathlib import Path

import yaml
from playwright.async_api import async_playwright
from sqlalchemy.orm import Session

from matmoms.db.models import Product, ScrapeRun, Store
from matmoms.scrapers.coop import CoopScraper
from matmoms.scrapers.ica import IcaScraper
from matmoms.scrapers.willys import WillysScraper
from matmoms.tz import now as _now

logger = logging.getLogger(__name__)

CHAIN_SCRAPERS = {
    "ica": IcaScraper,
    "coop": CoopScraper,
    "willys": WillysScraper,
}

# Store-brand products should only be scraped at their own chain.
# Maps brand name (lowercase) to the chain_id that carries it.
CHAIN_EXCLUSIVE_BRANDS: dict[str, str] = {
    "ica": "ica",
    "eldorado": "willys",     # Axfood budget line
    "coop": "coop",
    "garant": "willys",       # Axfood own brand
    "änglamark": "coop",      # Coop eco line
    "xtra": "coop",           # Coop budget line
}


def _is_store_brand_product(p: Product) -> bool:
    """True if this is a branded store product (name starts with brand).

    Generic produce like 'Bananer 1kg' with brand=Garant is NOT a store
    brand — it's sold everywhere. Only 'Garant Nötfärs 500g' where the
    brand appears in the name is a true store brand.
    """
    brand = (p.brand or "").strip()
    if not brand:
        return False
    return p.canonical_name.lower().startswith(brand.lower() + " ")


def _filter_products_for_chain(
    products: list[Product], chain_id: str
) -> list[Product]:
    """Exclude store-brand products that belong to a different chain.

    Generic produce (brand set but not in name) is kept for all chains.
    """
    filtered = []
    for p in products:
        brand_lower = (p.brand or "").lower()
        exclusive_to = CHAIN_EXCLUSIVE_BRANDS.get(brand_lower)
        if exclusive_to and exclusive_to != chain_id and _is_store_brand_product(p):
            continue
        filtered.append(p)
    return filtered


def daily_slice(
    products: list[Product], n_slices: int, store_index: int, day: date
) -> list[Product]:
    """Rotating 1/n_slices subset of products for one store on one day.

    Products are put in a fixed pseudo-random order (seeded on product id,
    so slices mix categories instead of following DB order), then cut into
    n_slices slices. Store i takes slice (day + i) % n: each store cycles
    through every product every n days, and on any day the chain's stores
    together cover the whole basket (given >= n stores).
    """
    if n_slices <= 1:
        return products
    ordered = sorted(
        products,
        key=lambda p: hashlib.sha256(str(p.id).encode()).hexdigest(),
    )
    k = (day.toordinal() + store_index) % n_slices
    return ordered[k::n_slices]


NETWORK_ERRORS = ("ERR_INTERNET_DISCONNECTED", "ERR_NAME_NOT_RESOLVED",
                  "ERR_NETWORK_CHANGED", "ERR_CONNECTION_RESET")


def _is_network_failure(run: ScrapeRun) -> bool:
    return run.status == "failed" and any(
        e in (run.error_message or "") for e in NETWORK_ERRORS
    )


async def _wait_for_network(max_wait_s: int = 900, every_s: int = 15) -> bool:
    """Poll until a TCP connection to a public host succeeds."""
    for _ in range(max_wait_s // every_s):
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection("1.1.1.1", 443), timeout=5
            )
            writer.close()
            return True
        except (OSError, asyncio.TimeoutError):
            await asyncio.sleep(every_s)
    return False


class ScrapeRunner:
    """Orchestrates scraping across chains and stores."""

    def __init__(self, db: Session, headless: bool = True):
        self.db = db
        self.headless = headless

    def _load_stores(self, chain_filter: str | None = None) -> dict[str, list[Store]]:
        """Load stores from database, grouped by chain."""
        from sqlalchemy import select

        stmt = select(Store).order_by(Store.id)
        if chain_filter:
            stmt = stmt.where(Store.chain_id == chain_filter)

        stores = list(self.db.scalars(stmt).all())
        grouped: dict[str, list[Store]] = {}
        for store in stores:
            grouped.setdefault(store.chain_id, []).append(store)
        return grouped

    def _load_products(self) -> list[Product]:
        """Load all trackable products from database."""
        from sqlalchemy import select

        stmt = select(Product).where(Product.vat_applicable == True)  # noqa: E712
        return list(self.db.scalars(stmt).all())

    async def run(
        self,
        chain: str | None = None,
        store_id: str | None = None,
        dry_run: bool = False,
    ) -> list[ScrapeRun]:
        """Execute a full scrape session.

        Args:
            chain: Optional chain filter (e.g. "ica"). None = all chains.
            store_id: Optional single store to scrape.
            dry_run: If True, launch browser and select store but don't scrape products.
        """
        stores_by_chain = self._load_stores(chain)
        products = self._load_products()

        if not products:
            logger.error("No products found in database. Run 'matmoms db seed' first.")
            return []

        if store_id:
            # Filter to single store
            stores_by_chain = {
                c: [s for s in ss if s.id == store_id]
                for c, ss in stores_by_chain.items()
            }
            stores_by_chain = {c: ss for c, ss in stores_by_chain.items() if ss}

        logger.info(
            f"Starting scrape: {sum(len(v) for v in stores_by_chain.values())} stores, "
            f"{len(products)} products"
        )

        if dry_run:
            logger.info("DRY RUN — will select stores but not scrape products")
            products = products[:3]  # Only try a few products in dry run

        # Run chains in parallel, stores within a chain sequentially
        tasks = []
        for chain_id, stores in stores_by_chain.items():
            if chain_id in CHAIN_SCRAPERS:
                tasks.append(
                    self._scrape_chain(chain_id, stores, products)
                )
            else:
                logger.warning(f"No scraper for chain: {chain_id}")

        results = await asyncio.gather(*tasks, return_exceptions=True)

        all_runs: list[ScrapeRun] = []
        for result in results:
            if isinstance(result, Exception):
                logger.error(f"Chain scrape failed: {result}")
            elif isinstance(result, list):
                all_runs.extend(result)

        logger.info(
            f"Scrape complete: {len(all_runs)} store runs, "
            f"{sum(r.products_found for r in all_runs)} total observations"
        )

        return all_runs

    async def _scrape_chain(
        self,
        chain_id: str,
        stores: list[Store],
        products: list[Product],
    ) -> list[ScrapeRun]:
        """Scrape all stores for a single chain using one browser instance."""
        runs: list[ScrapeRun] = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=self.headless,
                args=["--disable-blink-features=AutomationControlled"],
            )

            try:
                scraper_cls = CHAIN_SCRAPERS[chain_id]

                chain_products = _filter_products_for_chain(products, chain_id)
                logger.info(
                    f"{chain_id}: {len(chain_products)}/{len(products)} products "
                    f"after excluding other chains' store brands"
                )

                today = _now().date()
                n_slices = scraper_cls.rotation_slices
                for store_index, store in enumerate(stores):
                    store_products = daily_slice(
                        chain_products, n_slices, store_index, today
                    )
                    logger.info(
                        f"Scraping {chain_id}: {store.name} "
                        f"({len(store_products)} products"
                        + (f", rotation 1/{n_slices}" if n_slices > 1 else "")
                        + ")"
                    )

                    for attempt in range(2):
                        scraper = scraper_cls(store, store_products, browser)
                        try:
                            run = await scraper.run(self.db)
                            runs.append(run)
                        except Exception as e:
                            logger.error(
                                f"Store scrape failed: {store.name}: {e}"
                            )
                            break
                        # Network dropped (e.g. Mac sleep/wifi): wait for it
                        # and retry once instead of failing every later store.
                        if attempt == 0 and _is_network_failure(run):
                            logger.warning(
                                f"{store.name}: network lost — waiting to retry"
                            )
                            if await _wait_for_network():
                                continue
                        break

            finally:
                await browser.close()

        return runs
