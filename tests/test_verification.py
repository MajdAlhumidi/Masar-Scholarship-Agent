"""Small extracts for repeatable checks without external services."""

import unittest
from datetime import date

from answers import Report, Scholarship, render
from catalog import ITALY, RUSSIA, official_url, programs_for
from discovery import country_for
from search import Source

TODAY = date(2026, 12, 24)


def page(name, text, index=0, number=0):
    url = (RUSSIA | ITALY)[name][index]
    return Source(name, url + (f"#page={number}" if number else ""), text, name, number)


def messages(*sources, claims=()):
    return render(Report(scholarships=list(claims)), dict(enumerate(sources, 1)), TODAY)


class VerificationTests(unittest.TestCase):
    def test_known_questions_and_publishers(self):
        self.assertEqual(programs_for("ايطاليا"), {})
        self.assertEqual(programs_for("منح روسيا"), {})
        self.assertEqual(country_for("إيطاليا"), "IT")
        self.assertEqual(country_for("منح روسيا"), "RU")
        self.assertEqual(list(programs_for("هل تقبل MAECI السوريين؟")), ["MAECI"])
        self.assertFalse(official_url("https://t.me/russian_house_syria/1?embed=1"))
        self.assertFalse(official_url("https://www.unipd.it.example.org/"))
        self.assertFalse(official_url("https://unipd.it@example.org/"))

    def test_recover_omitted_results_and_wrong_page(self):
        mistaken = Scholarship(name="incorrect", source_id=1, quote="invented", eligibility="no")
        results = messages(
            page("RUDN", "3 December 2026 - 14 January 2027 Registration (active)"),
            page("RUDN", "The competition is open to foreign nationals.", index=1),
            page("Open Doors", "Foreign citizens and stateless persons are eligible to participate "
                 "in the Open Doors. Registration for the doctoral tracks is open from August 20 to November 1, 2026."),
            page("الحصة الحكومية الروسية", "المشاركة مفتوحة للمواطنين السوريين وللأجانب."),
            page("الحصة الحكومية الروسية", "النتائج النهائية للمرحلة الأولى للعام الدراسي 2026/2027", 1),
            claims=[mistaken],
        )
        self.assertEqual(len(results), 3)
        self.assertTrue(all("نعم، من حيث الجنسية" in result for result in results))
        self.assertIn("مفتوح من 2026-12-03 حتى 2027-01-14", results[0])
        self.assertIn("انتهى التقديم في 2026-11-01", results[1])
        self.assertIn("لم يتأكد فتح الدورة التالية", results[2])
        self.assertNotIn("invented", "".join(results))

    def test_maeci_list_heading_must_belong_to_the_same_document(self):
        syria = page("MAECI", "SIRIA / SYRIA", number=4)
        heading = "List of eligible foreign countries. DEADLINE March 26th 2026"
        self.assertIn("غير مؤكدة", messages(syria)[0])
        self.assertIn("غير مؤكدة", messages(syria, page("RUDN", heading))[0])
        result = messages(syria, page("MAECI", heading, number=1))[0]
        for part in ("نعم", "#page=4", "#page=1", "انتهى التقديم في 2026-03-26"):
            self.assertIn(part, result)

    def test_partial_and_complete_country_lists(self):
        for names, decision in [("Chile and Peru", "غير مؤكدة"), ("Chile, Peru, …", "غير مؤكدة"),
                                ("Chile, Peru and Syria", "نعم"), ("Chile, Peru and India", "لا، وفق")]:
            text = f"To be a citizen of one of the 3 countries listed in the Call ({names})"
            self.assertIn(decision, messages(page("Invest Your Talent in Italy", text))[0])

    def test_padua_admission_is_not_a_guaranteed_scholarship(self):
        name = "Padua International Excellence"
        result = messages(
            page(name, "2. not have Italian citizenship; 3. not already reside in Italy", number=2),
            page(name, "unlimited access degree programmes for which no scholarships were awarded "
                 "in the first application period. (2nd application period: 1 December 2026 – 1 March 2027)", number=3),
        )[0]
        for part in ("مشروط", "طلب القبول", "المنحة استثنائية", "2027-03-01", "#page=3"):
            self.assertIn(part, result)

    def test_restricted_nationalities_and_unrelated_dates(self):
        admission = "The competition is open to foreign nationals from selected countries."
        self.assertIn("غير مؤكدة", messages(page("RUDN", admission))[0])
        dates = "Applications are closed for 2027."
        proof = "Citizens of all countries may apply."
        item = Scholarship(name="Test", source_id=1, official=True, eligibility="yes", quote=proof,
                           dates_id=2, dates_official=True, dates_quote=dates)
        result = messages(Source("", "https://rudn.ru/", proof), Source("", "https://unipd.it/", dates),
                          claims=[item])[0]
        self.assertIn("لم أتحقق", result)
        self.assertNotIn(dates, result)

    def test_discovered_grant_can_displace_three_catalog_results(self):
        grant = "Citizens of all countries may apply."
        period = "Applications from 1 December 2026 to 10 January 2027"
        claim = Scholarship(name="New grant", source_id=4, official=True, quote=grant,
                            eligibility="yes", dates_quote=period, dates_id=4)
        result = messages(
            page("Open Doors", "The competition is open to foreign nationals. DEADLINE May 1st 2026"),
            page("RUDN", "The competition is open to foreign nationals. DEADLINE May 2nd 2026"),
            page("MAECI", "List of eligible foreign countries: SIRIA / SYRIA. DEADLINE May 3rd 2026"),
            Source("", "https://unibo.it/new", grant + " " + period), claims=[claim],
        )
        self.assertEqual(len(result), 3)
        self.assertIn("New grant", result[0])
        self.assertIn("مفتوح", result[0])

    def test_ocr_alone_does_not_confirm_an_open_scholarship(self):
        proof = "Citizens of all countries may apply."
        period = "Applications from 1 December 2026 to 10 January 2027"
        item = Scholarship(name="Poster", source_id=1, official=True, quote=proof, eligibility="yes",
                           dates_id=1, dates_quote=period)
        msg = messages(Source("", "https://unibo.it/scan.png", proof + period, ocr=True), claims=[item])[0]
        self.assertIn("قراءة آلية", msg)
        self.assertIn("غير مؤكدة", msg)
        self.assertNotIn("مفتوح", msg)

    def test_main_application_window_precedes_special_exam_round(self):
        proof = "Scholarships for prospective first-year students who are non-EU/non-Schengen nationals"
        main = ("Applications to take part in the competitions must be submitted between 9 February 2027 "
                "and 12.00 noon (Italian time) on 25 March 2027.")
        extra = "Applications from 6 May to 28 May 2027"
        item = Scholarship(name="Grant", source_id=1, official=True, quote=proof, eligibility="conditional",
                           dates_id=1, dates_quote=extra)
        page = Source("Grant", "https://unibo.it/scholarship", " ".join([proof, main, extra]))
        result = messages(page, claims=[item])[0]
        self.assertIn("2027-02-09", result)
        self.assertIn("2027-03-25", result)
        self.assertNotIn("28 May", result)

    def test_public_notice_must_confirm_opening_for_deadline_only(self):
        proof = "Foreign citizens can take part in the selection."
        date_line = "The deadline for applications is February 5, 2027."
        item = Scholarship(name="Grant", source_id=1, official=True, quote=proof, eligibility="yes")
        for status in ("", "The application period for the scholarship is now open."):
            result = messages(Source("", "https://rudn.ru/test", proof + status + date_line), claims=[item])[0]
            self.assertEqual("تعلن الجامعة فتح التقديم" in result, bool(status))
            self.assertIn("2027-02-05", result)

    def test_deadline_alone_is_never_a_citizenship_quote(self):
        deadline = "February 2, 2027 Deadline for accepting applications for scholarships"
        item = Scholarship(name="Competition", source_id=1, official=True, eligibility="yes", quote=deadline)
        notice = Source("", "https://rudn.ru/rules", deadline)
        result = messages(notice, claims=[item])[0]
        self.assertIn("غير مؤكدة", result)
        self.assertNotIn("مصدر الأهلية", result)
        self.assertNotIn(deadline, result)

    def test_italian_non_eu_route_and_russian_foreign_competition(self):
        for text, status in [
            ("Borse di studio riservate a studenti con cittadinanza Extra-UE ed Extra-Schengen "
             "ammessi tramite Ammissione Extra-UE", "التقديم مشروط"),
            ("В конкурсе участвуют иностранные участники вне зависимости от возраста, пола, национальности", "نعم"),
        ]:
            grant = Scholarship(name="Test", source_id=1, official=True, eligibility="yes", quote=text)
            self.assertIn(status, messages(Source("", "https://unibo.it/call", text), claims=[grant])[0])
