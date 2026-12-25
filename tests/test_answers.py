import unittest
from unittest.mock import patch

from answers import Report, Scholarship, render
from search import Source, valid_url


def answer(text, **values):
    fields = {"name": "منحة الجامعة", "source_id": 1, "eligibility": "yes",
              "quote": text, "official": True, **values}
    sources = {1: Source("Eligibility", "https://college.example/eligibility", text)}
    return render(Report(scholarships=[Scholarship(**fields)]), sources)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("catalog.PUBLISHERS", ("college.example", "school.example")))

    def test_weak_or_contradictory_evidence(self):
        for text, data in [
            ("International students may apply.", {}),
            ("Citizens of small countries may apply.", {}),
            ("Syrian citizens are not eligible.", {}),
            ("جميع الجنسيات مؤهلة باستثناء سوريا", {"quote": "جميع الجنسيات مؤهلة"}),
            ("Citizens of all countries except Syria", {"quote": "Citizens of all countries"}),
            ("Citizens of all countries may apply.", {"eligibility": "no"}),
            ("Citizens of all countries may apply.", {"official": False}),
            ("Syrian residents may apply.", {"eligibility": "conditional"}),
            ("Apply by May.", {"quote": "Syrians are eligible."}),
        ]:
            with self.subTest(text=text, data=data):
                response = answer(text, **data)[0]
                self.assertIn("غير مؤكدة", response)
                self.assertNotIn("نعم", response)

    def test_explicit_exclusion(self):
        response = answer("Syrian citizens are not eligible.", eligibility="no")[0]
        self.assertIn("لا، وفق شروط", response)

    def test_residence_condition_and_escaped_html(self):
        response = answer(
            "Syrian citizens residing in Jordan may apply.",
            name="دراسة <تقنية> & علوم", eligibility="conditional",
            reason="يجب أن يكون الطالب مقيمًا في الأردن.",
        )[0]
        self.assertIn("مشروط", response)
        self.assertIn("الأردن", response)
        self.assertIn("&lt;تقنية&gt; &amp;", response)

    def test_deadline_independent_of_citizenship(self):
        proof = "Citizens of all countries may apply."
        deadline = "Applications for 2027 are closed."
        sources = {
            1: Source("Criteria", "https://school.example/rules", proof),
            2: Source("Dates", "https://school.example/dates", deadline),
        }
        item = Scholarship(name="المنحة", source_id=1, quote=proof, official=True,
                           eligibility="yes", dates_id=2, dates_quote=deadline)
        report = Report(scholarships=[item])
        self.assertNotIn(deadline, render(report, sources)[0])
        item.dates_official = True
        response = render(report, sources)[0]
        self.assertIn("نعم", response)
        self.assertIn(deadline, response)
        self.assertIn(sources[2].url, response)
        item.dates_quote = "Applications are open."
        self.assertNotIn(item.dates_quote, render(report, sources)[0])

    def test_reject_untraceable_links_and_ids(self):
        self.assertEqual(answer("Students.", source_id=99), [])
        self.assertEqual(answer("Students.", name="https://fake.example"), [])
        for url in ("file:///tmp/file", "javascript:alert(1)", "https://a.b@bad.example",
                    "https://[invalid", 'https://ok.example/"bad', "no link"):
            self.assertFalse(valid_url(url))
