"""Run the actual LangChain loop and both SDKs against in-memory HTTP responses."""

import json
import unittest
from functools import partial
from unittest.mock import patch

import httpx
from langchain_openai import ChatOpenAI
from tavily import AsyncTavilyClient

from agent import ScholarshipAgent
from config import Settings
from search import MAX_SEARCHES

QUOTE = "Citizens of all countries may apply."
URL = "https://grants.example/criteria?year=2027&lang=en"
RESULT = {"title": "University grant", "url": URL, "content": QUOTE}
REPORT = json.dumps({"scholarships": [{
    "name": "منحة الجامعة",
    "source_id": 1,
    "eligibility": "yes",
    "official": True,
    "quote": QUOTE,
    "reason": "تقبل جميع الجنسيات.",
    "url": "https://invented.example/",
}]})


def search_call(*queries):
    return {"tool_calls": [
        {"type": "function", "id": f"call_{i}", "function": {
            "name": "search_web", "arguments": json.dumps({"query": query}),
        }}
        for i, query in enumerate(queries)
    ]}


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("catalog.PUBLISHERS", ("grants.example",)))
        self.calls = []
        self.searches = []
        self.results = [RESULT]
        self.website = httpx.Response(200, text=QUOTE)
        self.replies = [search_call("scholarships Syria"), {"content": REPORT}]

        model_http = httpx.AsyncClient(transport=httpx.MockTransport(self.zai))
        web_http = httpx.AsyncClient(transport=httpx.MockTransport(self.tavily))
        self.addAsyncCleanup(web_http.aclose)
        with (
            patch("agent.ChatOpenAI", partial(ChatOpenAI, http_async_client=model_http)),
            patch("agent.AsyncTavilyClient", partial(AsyncTavilyClient, client=web_http)),
        ):
            pages = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: self.website))
            self.bot = ScholarshipAgent(Settings("bot", "z-key", "t-key", "glm-5.3-flash"), http=pages)
        self.addAsyncCleanup(self.bot.close)

    def zai(self, request):
        self.assertEqual(str(request.url), "https://api.z.ai/api/paas/v4/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer z-key")
        self.calls.append(json.loads(request.content))
        message = {"role": "assistant", "content": None, **self.replies.pop(0)}
        finish = "tool_calls" if "tool_calls" in message else "stop"
        return httpx.Response(200, json={
            "id": "demo", "model": "glm-5.3-flash", "object": "chat.completion",
            "created": 1, "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        })

    def tavily(self, request):
        self.assertEqual(str(request.url), "https://api.tavily.com/search")
        self.assertEqual(request.headers["authorization"], "Bearer t-key")
        self.searches.append(json.loads(request.content))
        if self.results is None:
            return httpx.Response(429, json={"detail": {"error": "private error"}})
        return httpx.Response(200, json={"results": self.results})

    async def test_real_tool_and_response(self):
        answers = await self.bot.ask("هل تقبل هذه المنحة السوريين؟")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0]["model"], "glm-5.3-flash")
        self.assertEqual(self.calls[0]["reasoning_effort"], "low")
        self.assertEqual(self.calls[0]["max_tokens"], 4096)
        tool = self.calls[0]["tools"][0]["function"]
        self.assertEqual(set(tool["parameters"]["properties"]), {"query"})
        self.assertEqual(self.searches[0]["query"], "scholarships Syria")
        self.assertFalse(self.searches[0]["include_answer"])
        self.assertEqual(self.calls[1]["messages"][-1]["role"], "tool")
        self.assertIn(QUOTE, self.calls[1]["messages"][-1]["content"])
        self.assertIn("نعم", answers[0])
        self.assertIn(URL.replace("&", "&amp;"), answers[0])
        self.assertNotIn("invented", answers[0])

    async def test_countries_discover_new_issuers_with_empty_catalog(self):
        for question, code in (("روسيا", "RU"), ("إيطاليا", "IT"), ("هنغاريا", "HU"),
                               ("المانيا", "DE"), ("هولندا", "NL"), ("السعودية", "SA"),
                               ("الأمارات", "AE"), ("كندا", "CA"), ("البرازيل", "BR")):
            with (self.subTest(country=code), patch("agent.ITALY", {}),
                  patch("agent.RUSSIA", {}), patch("agent.HUNGARY", {}), patch("agent.SUPPLEMENTS", {})):
                host = "new-university.example"
                url = f"https://{host}/scholarship"
                self.searches.clear()
                self.results = [{"url": url, "title": "New university scholarship"},
                                {"url": "https://bad.example/unverified"}]
                self.replies = [{"content": REPORT}]
                fetched = []

                def page(request):
                    if request.url.host == "api.ror.org":
                        return httpx.Response(200, json={"items": [
                            {"domains": [host], "types": ["education"], "status": "active",
                             "locations": [{"geonames_details": {"country_code": code}}]},
                            {"domains": ["bad.example"], "types": ["education"], "status": "inactive"},
                        ]})
                    fetched.append(str(request.url))
                    return httpx.Response(200, html=QUOTE + ' <a href="/apply">Apply now</a>')

                async with httpx.AsyncClient(transport=httpx.MockTransport(page)) as pages:
                    with patch.object(self.bot, "http", pages):
                        result = await self.bot.ask(question)
                self.assertEqual(len(result), 1)
                self.assertIn("نعم", result[0])
                self.assertEqual(len(self.searches), 3)
                self.assertTrue(any("deadline extended" in s["query"] for s in self.searches))
                self.assertTrue(any(not s.get("include_domains") for s in self.searches))
                self.assertEqual(fetched, [url, f"https://{host}/apply"])
                self.assertIn(f"https://{host}/apply", result[0])

    async def test_country_retries_empty_results_once_and_reuses_alias(self):
        self.results = []
        self.replies = [{"content": REPORT}]
        original = self.bot.client.search

        async def search(**options):
            if len(self.searches) == 3:
                self.results = [RESULT]
            return await original(**options)

        with patch.object(self.bot.client, "search", search):
            first = await self.bot.ask("المانيا")
            self.assertEqual(first, await self.bot.ask("ألمانيا"))
        self.assertIn("نعم", first[0])
        self.assertEqual(len(self.searches), MAX_SEARCHES)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len({s["query"] for s in self.searches}), MAX_SEARCHES)

    async def test_parallel_calls_are_limited_and_deduplicated(self):
        self.replies[0] = search_call("A", "a", "b", "c", "d")
        await self.bot.ask("منح")
        self.assertEqual(len(self.searches), MAX_SEARCHES)
        self.assertEqual(len({s["query"].lower() for s in self.searches}), MAX_SEARCHES)

    async def test_404_or_unapproved_website_is_not_evidence(self):
        self.replies *= 2
        self.website = httpx.Response(404, text=QUOTE)
        self.assertEqual(await self.bot.ask("منح"), [])
        self.results = [{**RESULT, "url": "https://grants.example.fake.org/"}]
        self.website = httpx.Response(200, text=QUOTE)
        self.assertEqual(await self.bot.ask("منح"), [])

    async def test_real_page_overrides_fabricated_search_snippet(self):
        self.website = httpx.Response(200, text="Only domestic applicants may apply.")
        result = await self.bot.ask("منح")
        self.assertIn("غير مؤكدة", result[0])
        self.assertNotIn(QUOTE, result[0])

    async def test_three_rounds_of_research(self):
        self.replies[1:1] = [search_call("official criteria"), search_call("dates 2027")]
        answers = await self.bot.ask("منح")
        self.assertEqual(len(self.searches), 4)
        self.assertIn("deadline extended", self.searches[-1]["query"])
        self.assertIn(QUOTE, answers[0])

    async def test_no_search_means_no_claims(self):
        self.replies.pop(0)
        answers = await self.bot.ask("سؤال")
        self.assertNotIn("نعم", answers[0])
        self.assertNotIn("https", answers[0])

    async def test_sources_do_not_carry_over(self):
        self.replies *= 2
        self.assertTrue(await self.bot.ask("سؤال أول"))
        self.results = []
        self.assertEqual(await self.bot.ask("سؤال ثان"), [])

    async def test_repair_invalid_json_once_without_new_searches(self):
        self.replies.insert(1, {"content": "Invalid JSON"})
        answers = await self.bot.ask("منح")
        self.assertIn(QUOTE, answers[0])
        self.assertEqual(self.calls[-1]["response_format"], {"type": "json_object"})
        self.assertIn(QUOTE, self.calls[-1]["messages"][-1]["content"])
        self.assertNotIn("tools", self.calls[-1])
        self.assertEqual(len(self.searches), 1)

    async def test_search_error_is_not_an_eligibility_decision(self):
        self.results = None
        with self.assertLogs("search") as logs:
            answers = await self.bot.ask("سؤال")
        self.assertIn("تعذّر", answers[0])
        self.assertNotIn("private", str(logs.output) + str(answers))
