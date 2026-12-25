import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from answers import Report, Scholarship, cards
from discovery import country_for, discover
from documents import Document
from search import Research, Source, pair_notices, verify_sources


TODAY = date(2026, 12, 24)
BASE = "https://unibo.it/"
RULE = "Citizens of all countries may apply."
WINDOW = "Applications from 1 December 2026 to 15 January 2027"
POSTPONED = "The application deadline for the 2027/2028 academic year has been extended to 1 February 2027."


def page(text, path="current", group="Alpha Scholarships", **kwargs):
    return Source("Alpha Scholarships", BASE + path, text, group=group, **kwargs)


def results(*sources, question="", **kwargs):
    data = dict(name="Alpha Scholarships", source_id=1, eligibility="yes", official=True,
                quote=RULE, dates_id=1, dates_quote=WINDOW, opens="2026-12-01", closes="2027-01-15")
    report = Report(scholarships=[Scholarship(**(data | kwargs))])
    return [c.text for c in cards(report, dict(enumerate(sources, 1)), TODAY, question=question)]


class ReviewTests(unittest.TestCase):
    def test_countries(self):
        for name in ("هنغاريا", "منح المجر", "Hungary"):
            self.assertEqual(country_for(name), "HU")

    def test_stale_call_and_wrong_cycle_on_cover(self):
        old = page("Last updated 15 January 2022. " + RULE)
        self.assertFalse(results(old))
        cover = page("Academic year 2026/27", "old.pdf#page=1", page=1)
        proof = page(RULE, "old.pdf#page=18", page=18)
        current = page("Academic year 2027/28. " + WINDOW)
        self.assertFalse(results(cover, proof, current, source_id=2))
        self.assertFalse(results(cover, proof, question="2027/28", source_id=2))
        self.assertFalse(results(current, name="Alpha 2028/29"))

    def test_hungarian_partner_evidence_is_not_a_dropdown(self):
        proof = ("Applications will be considered eligible only if the responsible authorities of the "
                 "Sending Partner nominate the applicant. For full time programmes, students can apply "
                 "from the following Sending Partners: State of Libya, Syrian Arab Republic, Taiwan.")
        for text, expected in [(proof, "نعم"), ("Choose a country. Syrian Arab Republic", "غير مؤكدة")]:
            result = results(page(text), quote="Syrian Arab Republic")[0]
            self.assertIn(expected, result)
        self.assertIn("الجهة السورية", results(page(proof), quote="Syrian Arab Republic")[0])

    def test_only_an_extension_for_this_period_supersedes_the_deadline(self):
        original = page("Academic year 2027/28. " + RULE + " " + WINDOW)
        update = page(POSTPONED, "notice")
        reply = results(original, update)[0]
        self.assertIn("2027-02-01", reply)
        self.assertIn("/notice", reply)
        self.assertNotIn("2027-01-15", reply)
        for bad in (page(POSTPONED, "other", "Beta"), page(POSTPONED, "ocr", ocr=True),
                    page(POSTPONED.replace("2027/2028", "2026/27"), "old")):
            reply = results(original, bad)[0]
            self.assertIn("2027-01-15", reply)
            self.assertNotIn("2027-02-01", reply)

    def test_automatic_update_requires_an_exact_programme_and_year(self):
        for name, expected in (("Alpha Scholarships", True), ("Beta Scholarships", False)):
            notice = page(name + ". " + POSTPONED, "update", group=BASE+"update")
            main = page("Alpha Scholarships. Academic year 2027/28. " + RULE + " " + WINDOW)
            r = Research(None, None, sources={1: main, 2: notice}, notices={notice.url})
            pair_notices(r)
            self.assertEqual(2 in r.sources, expected)
            if expected:
                self.assertEqual(r.sources[2].group, main.group)

    def test_three_deadlines_remain_separate(self):
        original = page(RULE + " " + WINDOW)
        admission = page("The admission application deadline is 8 January 2027.", "admission")
        local = page("Submit applications to the Syrian ministry by 5 January 2027.", "nomination")
        reply = results(original, admission, local)[0]
        for value in ("2027-01-15", "2027-01-08", "/admission", "2027-01-05", "/nomination"):
            self.assertIn(value, reply)

    def test_partner_page_does_not_repeat_a_superseded_central_deadline(self):
        local = page("Alpha Scholarships 2027/28. " + WINDOW, "partner", group="Partner")
        central = page("The competition is open to foreign nationals. " + POSTPONED, "central",
                       program="Alpha Scholarships")
        answers = results(local, central, name="Alpha Scholarships")
        self.assertEqual(len(answers), 1)
        self.assertIn("2027-02-01", answers[0])
        self.assertNotIn("2027-01-15", answers[0])

    def test_later_restriction_outweighs_general_language(self):
        p1 = page(RULE, "call.pdf#page=1", page=1)
        p16 = page("Syrian nationals cannot apply.", "call.pdf#page=16", page=16)
        self.assertIn("غير مؤكدة", results(p1, p16)[0])

    def test_announcement_navigation_does_not_create_an_admission_date(self):
        update = ("DreamApply student admission software. The application deadline for the "
                  "2027/2028 academic year has been extended to 1 February 2027, 2 p.m. ( CET ), "
                  "giving you more time to prepare and submit your application.")
        reply = results(page(RULE + " " + WINDOW), page(update, "notice"))[0]
        self.assertIn("14:00", reply)
        self.assertNotIn("طلب القبول", reply)

    def test_full_degree_does_not_imply_full_funding(self):
        call = page(RULE + " Full degree programme. It does not fully cover all the living costs.")
        reply = results(call)[0]
        self.assertIn("درجة كاملة", reply)
        self.assertIn("لا يغطي جميع", reply)
        self.assertNotIn("ممولة بالكامل", reply)

    def test_official_competition_name_replaces_duplicate_model_translation(self):
        quote = ("Foreign citizens who wish to enroll in the 2027/2028 academic year can take part "
                 "in the Open International Olympiads of Example University")
        doc = page(quote + ". The deadline for applications is February 5, 2027.")
        reply = results(doc, name="Invented University", quote=quote.split(" in the Open")[0])
        self.assertEqual(len(reply), 1)
        self.assertIn("Example University", reply[0])
        self.assertNotIn("Invented", reply[0])

    def test_dynamic_olympiad_without_a_model_response(self):
        call = page("The ABC Open International Olympiads for foreign students are held to admit foreign "
                    "citizens to the university. 2027/2028 ACADEMIC YEAR. NOVEMBER 2, 2026 — FEBRUARY 5, "
                    "2027 Application deadlines for participation in the Olympiads")
        reply = cards(Report(scholarships=[]), {1: call}, TODAY)[0].text
        for term in ("ABC Open International Olympiads", "2027-02-05", "نعم، من حيث الجنسية"):
            self.assertIn(term, reply)

    def test_unverified_condition_and_incomplete_scan(self):
        call = page(RULE + " " + WINDOW, incomplete=True)
        reply = results(call, conditions=[dict(kind="grade", source_id=1, quote="Minimum GPA 4.0")])[0]
        self.assertNotIn("4.0", reply)
        self.assertIn("غير مؤكدة", reply)
        self.assertIn("تعذّرت قراءة", reply)


class ReadingTests(unittest.IsolatedAsyncioTestCase):
    async def test_prioritize_new_call_on_same_domain_without_trusting_the_snippet(self):
        client = AsyncMock()
        client.search.return_value = {"results": [
            {"url": BASE+"old", "title": "Scholarship 2026/27"},
            {"url": BASE+"new", "title": "Scholarship", "content": "2027/28 " + RULE},
        ]}
        r = Research(client, None, question="2027/28")
        found = await discover(r, "scholarships")
        self.assertEqual(list(found), [BASE+"new", BASE+"old"])
        self.assertEqual(r.sources, {})
        self.assertNotIn(RULE, found[BASE+"new"])

    async def test_verification_uses_every_page_not_only_model_passages(self):
        pages = [RULE + " " + WINDOW] + ["Application deadline. " * 40] * 8
        pages += ["Only currently enrolled students of university X may apply.", "Appendix."]
        doc = Document(BASE+"alpha.pdf", pages, True)
        r = Research(None, None)
        with patch("search.read_document", AsyncMock(return_value=doc)):
            excerpts = await verify_sources(r, {doc.url: ""})
        self.assertEqual(len(r.sources), 11)
        self.assertLess(len(excerpts), len(r.sources))
        self.assertEqual(results(*r.sources.values()), [])
        self.assertIn("#page=10", results(*r.sources.values(), question="للمسجلين")[0])
