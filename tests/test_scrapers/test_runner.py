"""Tests for scrape runner helpers: daily product rotation, network-failure detection,
and ICA rate-limit handling."""

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

from matmoms.scrapers import ica
from matmoms.scrapers.base import ScrapeAborted
from matmoms.scrapers.runner import _is_network_failure, daily_slice


def _products(n):
    return [SimpleNamespace(id=i) for i in range(n)]


class TestDailySlice:
    def test_no_rotation_returns_all(self):
        ps = _products(10)
        assert daily_slice(ps, 1, 0, date(2026, 12, 2)) is ps

    def test_store_covers_everything_over_n_days(self):
        ps = _products(408)
        seen = set()
        for d in range(4):
            seen |= {p.id for p in daily_slice(ps, 4, 3, date(2026, 12, 2 + d))}
        assert seen == set(range(408))

    def test_stores_cover_everything_on_one_day(self):
        ps = _products(408)
        day = date(2026, 12, 2)
        slices = [daily_slice(ps, 4, i, day) for i in range(4)]
        assert sum(len(s) for s in slices) == 408
        assert set().union(*({p.id for p in s} for s in slices)) == set(range(408))

    def test_slice_is_not_db_order(self):
        ps = _products(400)
        ids = [p.id for p in daily_slice(ps, 4, 0, date(2026, 12, 2))]
        assert ids != sorted(ids)


class TestNetworkFailure:
    def test_disconnected(self):
        run = SimpleNamespace(status="failed",
                              error_message="Page.goto: net::ERR_INTERNET_DISCONNECTED at x")
        assert _is_network_failure(run)

    def test_other_failure(self):
        assert not _is_network_failure(SimpleNamespace(status="failed", error_message="boom"))

    def test_completed(self):
        assert not _is_network_failure(SimpleNamespace(status="completed", error_message=None))


class TestIcaBlockHandling:
    def test_backs_off_then_aborts(self, monkeypatch):
        sleeps = []

        async def fake_sleep(s):
            sleeps.append(s)

        monkeypatch.setattr(ica.asyncio, "sleep", fake_sleep)
        scraper = ica.IcaScraper.__new__(ica.IcaScraper)
        scraper._blocks = 0
        scraper._searched = 12
        scraper.products = _products(100)
        scraper.store = SimpleNamespace(name="ICA Test")

        async def go():
            for _ in range(len(ica.ICA_BACKOFF_SECONDS)):
                await scraper._handle_block(ica.IcaRateLimited(405))
            await scraper._handle_block(ica.IcaRateLimited(405))

        with pytest.raises(ScrapeAborted, match="after 12 of 100"):
            asyncio.run(go())
        assert sleeps == ica.ICA_BACKOFF_SECONDS
