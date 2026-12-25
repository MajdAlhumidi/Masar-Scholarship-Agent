"""Regression cases from the actual Telegram replies. No API calls."""

import unittest
from datetime import date

from answers import Report, Scholarship, render
from catalog import SUPPLEMENTS, TRIER
from search import Source


TODAY = date(2026, 12, 24)


def reply(programs, *texts, claims=()):
    name, urls = next(iter(programs.items()))
    pages = {i: Source(name, url, text, name, group=name)
             for i, (url, text) in enumerate(zip(urls, texts), 1)}
    report = Report(scholarships=list(claims))
    return render(report, pages, TODAY)[0]


class ReplyTests(unittest.TestCase):
    def test_trier_exclusion_overrides_wrong_model_claims(self):
        text = ("Monthly financial support (300 Euro) for two semesters. "
                "PhD-Students cannot apply for the Deutschlandstipendium. "
                "The scholarship is awarded irrespective of nationality, age or income. "
                "The application phase for winter-term 2026/27 and summer- term 2027 "
                "is from 20th April to May 15 th 2026 via the online tool: https://uni-trier.de "
                "For applications from students in the Bachelor's degree program: "
                "Record of grades. For applications from students in the Masters's degree program: grades.")
        claim = Scholarship(name="PhD", source_id=1, eligibility="no", reason="غير مسموح",
                            conditions=[dict(kind="level", source_id=1, quote="PhD-Students")])
        message = reply(TRIER, text, claims=[claim])
        for part in ("نعم، من حيث الجنسية", "بكالوريوس", "ماجستير", "300 Euro", "انتهى التقديم في 2026-05-15"):
            self.assertIn(part, message)
        for part in ("دكتوراه", "PhD-Students", "غير مسموح"):
            self.assertNotIn(part, message)

    def test_radboud_exchange_exception_is_not_an_exchange_award(self):
        text = ("Eligible countries or regions All non-EU/non-EEA countries. "
                "Coverage of scholarship Partial scholarship. English-taught Master's programmes. "
                "Applicants must not have received previous education (exchange programmes excluded). "
                "You must have submitted your application in the online OSIRIS Application system "
                "on 31 January 2027 23:59 CET at the latest. Then, your application needs to be "
                "complete by 14 February 2027 23:59 CET at the latest.")
        message = reply(SUPPLEMENTS["NL"], text)
        for part in ("مشروط", "جزئي", "ماجستير", "2027-01-31", "استكمال الملف", "2027-02-14"):
            self.assertIn(part, message)
        self.assertNotIn("مُدّد", message)

    def test_gulf_admission_does_not_prove_citizenship(self):
        sa = reply(SUPPLEMENTS["SA"],
                   "No separate application. All admitted students automatically receive the KAUST Fellowship, "
                   "except those funded through specific partnerships or externally sponsored programs.",
                   "Admissions 2026-2027. Fall 2027 admission is open to MS, MS/PhD, and PhD applicants. "
                   "Activity Date Round 2 application open 28 September 2026 Round 2 application deadline 3 January 2027")
        ae = reply(SUPPLEMENTS["AE"],
                   "Scholarships for UAE national and international students. Master's and PhD scholarships.",
                   "Postgraduate Admissions for Fall 2027 are now open for PhD programs only. "
                   "Applications will be accepted until 1 February 2027.")
        for result, end in ((sa, "2027-01-03"), (ae, "2027-02-01")):
            self.assertIn("غير مؤكدة", result)
            self.assertIn("طلب القبول", result)
            self.assertIn("خريف 2027", result)
            self.assertIn(end, result)
        self.assertNotIn("2026/27", sa)
        self.assertIn("الدكتوراه فقط", ae)
        self.assertNotIn("ماجستير", ae)

    def test_one_bad_proposal_does_not_hide_another(self):
        report = Report.model_validate({"scholarships": [
            {"source_id": 55},
            {"name": "Valid", "source_id": 7, "conditions": [{"kind": "oops"}], "quote": None},
        ]})
        self.assertEqual([s.name for s in report.scholarships], ["Valid"])
        self.assertEqual(report.scholarships[0].conditions, [])
