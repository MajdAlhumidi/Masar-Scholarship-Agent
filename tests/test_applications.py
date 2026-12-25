import unittest
from types import SimpleNamespace

import httpx

from applications import application_links


def notice(*links, text="", **attrs):
    return SimpleNamespace(url="https://uni.example/call", text=text, applications=links, **attrs)


class PortalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.visited = []
        self.intercept = {}

        def get(request):
            self.assertEqual(request.method, "GET")
            self.assertNotIn("Authorization", request.headers)
            url = str(request.url)
            self.visited.append(url)
            return self.intercept.get(url, httpx.Response(200, html="<title>Apply now</title>"))

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(get), follow_redirects=True)
        self.addAsyncCleanup(self.http.aclose)

    async def lookup(self, *sources):
        return await application_links(self.http, sources, allowed=lambda u: u.startswith("https://uni.example/"))

    async def test_labels_pdf_and_deduplication(self):
        url = "https://uni.example/apply"
        one = notice(("Apply online", url), ("Register for webinar", "https://uni.example/other"))
        two = notice(text=f"To apply online, visit {url}.")
        self.assertEqual(await self.lookup(one, two), [("بوابة التقديم", url)])
        self.assertEqual(self.visited, [url])
        self.assertEqual(await self.lookup(two), [("بوابة التقديم", url)])

    async def test_no_bare_or_untrusted_urls(self):
        source = notice(("Apply now", "https://uni.example.evil.org/new"),
                        ("Apply here", "https://uni.example/path?token=private"),
                        ("Newsletter registration", "https://uni.example/register"),
                        text="See our terms: https://uni.example/terms")
        self.assertFalse(await self.lookup(source, notice(text="Apply at https://uni.example/entry", ocr=True)))
        self.assertEqual(self.visited, [])

    async def test_submission_portal_over_navigation(self):
        portal = "https://apply.uni.example/"
        self.assertFalse(await self.lookup(notice(("Apply", "https://uni.example/overview"))))
        page = notice(("Apply", "https://uni.example/overview"), ("apply.uni.example", portal))
        result = await application_links(self.http, [page], allowed=lambda u: u.startswith("https://uni.example/") or u == portal)
        self.assertEqual(result, [("بوابة التقديم", portal)])

    async def test_checks_redirects_and_rejects_error_pages(self):
        urls = [f"https://uni.example/{n}" for n in range(4)]
        self.intercept[urls[0]] = httpx.Response(307, headers={"location": "https://example.org/"})
        self.intercept[urls[1]] = httpx.Response(404)
        self.intercept[urls[2]] = httpx.Response(200, html="<title>Access denied</title>")
        self.assertFalse(await self.lookup(notice(*[("Apply online", u) for u in urls])))
        self.assertCountEqual(self.visited, urls[:3])
        self.intercept[urls[0]] = httpx.Response(302, headers={"location": "/3"})
        self.assertEqual(await self.lookup(notice(("Apply online", urls[0]))), [("بوابة التقديم", urls[0])])

    async def test_guide_distinguished_from_verified_portal(self):
        guide = "https://olymp.rudn.ru/eng/guide"
        portal = "https://sodrujestvo.org/ru/olympiads/RUDN_Master"
        source = SimpleNamespace(url=guide, applications=[("Master’s", portal)], text="")
        self.intercept[portal] = httpx.Response(403)
        result = await application_links(self.http, [source], allowed=lambda u: u in {guide, portal})
        self.assertIn("تعذّر فحص البوابة", result[0][0])
        self.assertEqual(result[0][1], portal)
