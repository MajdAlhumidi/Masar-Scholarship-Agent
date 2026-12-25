import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from cache import CountryCache


CARD = "<b>منحة الجامعة</b>"


class CountryCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_cards_are_copied_expire_and_do_not_cross_dates(self):
        cache = CountryCache()
        fetch = AsyncMock(return_value=[CARD])
        with patch("cache.monotonic", return_value=100) as clock:
            reply = await cache.get(("today", "HU"), fetch)
            reply.clear()
            clock.return_value = 399
            self.assertEqual(await cache.get(("today", "HU"), fetch), [CARD])
            fetch.assert_awaited_once()
            clock.return_value = 400
            await cache.get(("today", "HU"), fetch)
            await cache.get(("tomorrow", "HU"), fetch)
            self.assertEqual(fetch.await_count, 3)

    async def test_recent_country_survives_capacity_limit(self):
        cache = CountryCache(capacity=2)
        fetch = AsyncMock(return_value=[CARD])
        for country in ("DE", "HU", "DE", "SA", "DE", "HU"):
            await cache.get(country, fetch)
        self.assertEqual(fetch.await_count, 4)

    async def test_failed_or_empty_search_is_retried(self):
        cache = CountryCache()
        fetch = AsyncMock(side_effect=[TimeoutError(), [], ["تعذّر البحث"], [CARD]])
        with self.assertRaises(TimeoutError):
            await cache.get("NL", fetch)
        self.assertEqual(await cache.get("NL", fetch), [])
        self.assertEqual(await cache.get("NL", fetch), ["تعذّر البحث"])
        self.assertEqual(await cache.get("NL", fetch), [CARD])

    async def test_cancel_one_of_two_waiters(self):
        cache = CountryCache()
        started = asyncio.Event()
        release = asyncio.Event()

        async def search():
            started.set()
            await release.wait()
            return [CARD]

        fetch = AsyncMock(side_effect=search)
        first = asyncio.create_task(cache.get("AE", fetch))
        second = asyncio.create_task(cache.get("AE", fetch))
        await started.wait()
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()
        self.assertEqual(await second, [CARD])
        self.assertEqual(await cache.get("AE", fetch), [CARD])
        fetch.assert_awaited_once()

    async def test_last_cancellation_stops_search_and_releases_key(self):
        cache = CountryCache()
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def search():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        task = asyncio.create_task(cache.get("IT", search))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stopped.is_set())
        self.assertEqual(await cache.get("IT", AsyncMock(return_value=[CARD])), [CARD])
