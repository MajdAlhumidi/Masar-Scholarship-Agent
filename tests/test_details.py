import unittest
from datetime import date
from unittest.mock import AsyncMock

import httpx

from answers import Report, render_checked
from deadlines import find_openings
from search import MAX_SEARCHES, Research, Source, verify_sources


BONN = "https://www.ilr1.uni-bonn.de"
CALL = BONN + "/afepa/en/application"
PORTAL = "https://v-umfrage2023.ilb.uni-bonn.de/index.php/958672?lang=en"
TODAY = date(2026, 12, 30)
RULE = "Citizens of all countries may apply."
GRADE = 'Overall average grade of at least "B" or equivalent.'
LANGUAGE = ("TOEFL iBT 90, with at least 20 in the written part "
            "IELTS Academic Overall 6.5, no section below 5.5. Test results must not be older than two years.")


class DetailTests(unittest.IsolatedAsyncioTestCase):
    async def run_card(self, url, name, routes, *, results=(), spent=0):
        seen = []

        def get(request):
            target = str(request.url)
            seen.append(target)
            self.assertEqual(request.method, "GET")
            if target == PORTAL:
                raise httpx.ConnectTimeout("test portal timeout")
            return httpx.Response(200, html=routes[target])

        tavily = AsyncMock()
        tavily.search.return_value = {"results": list(results)}
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as http:
            research = Research(tavily, http, question=name, queries={f"initial {i}" for i in range(spent)})
            await verify_sources(research, {url: name})
            answers = await render_checked(Report(scholarships=[]), research, TODAY)
        self.assertEqual(len(answers), 1)
        return answers[0], tavily, seen

    async def test_afepa_letter_grade_two_language_tests_and_published_portal(self):
        text = ('<h1>AFEPA 2027 intake</h1><h2>Non-European applicants</h2>'
                '<p>Apply by February 12, 2027. This deadline applies to programme admission and scholarships.</p>'
                '<p>The AFEPA programme is open to excellent students from Europe and from all over the world.</p>'
                f'<p>{GRADE}</p><p>{LANGUAGE}</p><a href="{PORTAL}">Go to the application platform</a>'
                '<p>12 October 2026. Programme starts in September 2027.</p>')
        answer, tavily, seen = await self.run_card(CALL, "AFEPA", {CALL: text})
        for part in ("2027-02-12", "&quot;B&quot;", "TOEFL iBT 90", "at least 20", "IELTS Academic Overall 6.5",
                     "no section below 5.5", "older than two years", PORTAL, "تعذّر فحص البوابة",
                     "لم أتحقق من تاريخ فتح التقديم"):
            self.assertIn(part, answer)
        self.assertNotIn("2026-10-12", answer)
        self.assertEqual(seen, [CALL, PORTAL])
        self.assertEqual(tavily.search.await_count, 1)  # Only the opening date was still missing.
        self.assertIn("application opening date", tavily.search.await_args.kwargs["query"])

    async def test_reads_linked_requirements_schedule_and_portal_before_searching_again(self):
        main = BONN + "/alpha/en/scholarship"
        conditions = BONN + "/alpha/en/entry-requirements"
        calendar = BONN + "/alpha/en/application-calendar"
        form = BONN + "/alpha/en/apply"
        routes = {
            main: (f'<h1>Alpha Fellowship 2027 intake</h1><p>{RULE}</p>'
                   '<p>The deadline for applications is February 12, 2027.</p>'
                   f'<a href="{conditions}">Entry requirements</a><a href="{calendar}">Application calendar</a>'),
            conditions: f'<h1>Alpha Fellowship</h1><p>{GRADE}</p><p>{LANGUAGE}</p>',
            calendar: ('<h1>Alpha Fellowship 2027 intake</h1><p>Applications open on 15 October 2026.</p>'
                       f'<a href="{form}">Application platform</a>'),
            form: "<title>Alpha Fellowship application form</title>",
        }
        answer, tavily, seen = await self.run_card(main, "Alpha Fellowship", routes)
        for part in (conditions, calendar, form, "&quot;B&quot;", "IELTS Academic Overall 6.5",
                     "2026-10-15", "2027-02-12"):
            self.assertIn(part, answer)
        self.assertNotIn("لم أتحقق من تاريخ فتح التقديم", answer)
        self.assertCountEqual(seen, routes)
        tavily.search.assert_not_awaited()

    async def test_search_uses_official_pages_and_rejects_old_or_unrelated_calls(self):
        main = BONN + "/alpha/en/scholarship"
        old = BONN + "/alpha/en/old"
        other = BONN + "/beta/en/requirements"
        third_party = "https://unibo.it/alpha"
        routes = {
            main: f"Alpha Fellowship 2027 intake. {RULE} The deadline for applications is February 12, 2027.",
            old: "Alpha Fellowship 2026/27. Minimum GPA 4.0. Applications open on 5 October 2026.",
            other: "Beta Fellowship 2027 intake. Minimum GPA 3.8. English B2.",
        }
        rows = [{"url": url, "content": f"{GRADE} {LANGUAGE}"} for url in (third_party, old, other)]
        answer, tavily, seen = await self.run_card(main, "Alpha Fellowship", routes, results=rows)
        self.assertNotIn("4.0", answer)
        self.assertNotIn("3.8", answer)
        self.assertNotIn("2026-10-05", answer)
        self.assertNotIn("TOEFL", answer)
        self.assertIn("لم أتحقق من تاريخ فتح التقديم", answer)
        self.assertCountEqual(seen, routes)
        self.assertEqual(tavily.search.await_args.kwargs["include_domains"], ["uni-bonn.de"])
        _, tavily, seen = await self.run_card(main, "Alpha Fellowship", routes, results=rows, spent=MAX_SEARCHES)
        tavily.search.assert_not_awaited()
        self.assertEqual(seen, [main])

    async def test_focused_search_fills_gaps_from_the_matching_issue(self):
        main = BONN + "/alpha/en/scholarship"
        notice = BONN + "/alpha/en/intake"
        form = BONN + "/alpha/en/apply"
        routes = {
            main: f"Alpha Fellowship 2027 intake. {RULE} The deadline for applications is February 12, 2027.",
            notice: (f"Alpha Fellowship 2027/28. {GRADE} {LANGUAGE}"
                     f'<p>Application opening: 15 October 2026.</p><a href="{form}">Apply online</a>'),
            form: "<title>Alpha Fellowship application form</title>",
        }
        rows = [{"url": notice, "content": "Fake GPA of 4.0."}]
        answer, tavily, seen = await self.run_card(main, "Alpha Fellowship", routes, results=rows)
        for part in (notice, form, "&quot;B&quot;", "2026-10-15", "2027-02-12"):
            self.assertIn(part, answer)
        self.assertNotIn("4.0", answer)
        tavily.search.assert_awaited_once()
        self.assertCountEqual(seen, routes)

    async def test_recovers_opening_on_same_page_without_a_separate_cycle_label(self):
        main = BONN + "/alpha/en/scholarship"
        form = BONN + "/alpha/en/apply"
        routes = {
            main: (f"Alpha Fellowship. {RULE} {GRADE} {LANGUAGE} "
                   "The deadline for applications is February 12, 2027. Applications open on 15 October 2026. "
                   f'<a href="{form}">Apply online</a>'),
            form: "<title>Alpha Fellowship application form</title>",
        }
        answer, tavily, seen = await self.run_card(main, "Alpha Fellowship", routes)
        self.assertIn("2026-10-15", answer)
        self.assertNotIn("لم أتحقق من تاريخ فتح التقديم", answer)
        tavily.search.assert_not_awaited()
        self.assertCountEqual(seen, routes)

    async def test_reuses_details_when_there_are_no_searches_left(self):
        main = BONN + "/alpha/en/scholarship"
        notice = BONN + "/alpha/en/requirements"
        program = "Alpha Fellowship"
        pages = {
            1: Source(program, main, f"Alpha Fellowship 2027 intake. {RULE} "
                      "The deadline for applications is February 12, 2027.", program),
            2: Source(program, notice, f"Alpha Fellowship 2027 intake. {GRADE} {LANGUAGE} "
                      "Applications open on 15 October 2026."),
        }
        http, tavily = AsyncMock(), AsyncMock()
        research = Research(tavily, http, sources=pages, visited={main, notice},
                            queries={f"initial {i}" for i in range(MAX_SEARCHES)})
        answer, = await render_checked(Report(scholarships=[]), research, TODAY)
        self.assertIn(notice, answer)
        self.assertIn("&quot;B&quot;", answer)
        self.assertIn("IELTS Academic Overall 6.5", answer)
        self.assertIn("2026-10-15", answer)
        http.stream.assert_not_called()
        tavily.search.assert_not_awaited()

    def test_opening_requires_a_dated_application_statement(self):
        for text in ("Applications will not open on 15 October 2026.",
                     "Applications may open on 15 October 2026.",
                     "Published on 12 October 2026. The programme starts in September 2027.",
                     "Applications for renewal open on 15 October 2026."):
            with self.subTest(text=text):
                self.assertFalse(list(find_openings(text)))
        for text in ("Applications for this scholarship open on 15 October 2026.",
                     "Applications are open from 15 October 2026 to 12 February 2027.",
                     "Application opening: 15 October 2026.",
                     "يبدأ باب التقديم في ١٥ أكتوبر ٢٠٢٦."):
            with self.subTest(text=text):
                self.assertEqual(next(find_openings(text))[1], "2026-10-15")
