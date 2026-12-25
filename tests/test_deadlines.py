import unittest
from datetime import date

from deadlines import check_deadline, extract_period, find_application_period, find_extension, other_deadlines


TODAY = date(2026, 12, 24)


class UpdateTests(unittest.TestCase):
    def test_stipendium_extension_ignores_site_outage(self):
        quote = ("The application deadline for the 2027/2028 Stipendium Hungaricum Scholarship "
                 "Programme has been extended to 1 February 2027.")
        page = ("Application Deadline Extended to 1 February 2027: Important Updates for Applicants "
                "December 22, 2026 " + quote + " The website will be unavailable from "
                "23 December 2026 to 4 January 2027.")
        result = find_extension(page, TODAY)
        self.assertIsNotNone(result)
        self.assertIn(quote, result[0])
        self.assertEqual(result[1], "2027-02-01")

    def test_translated_extensions_and_explicit_year(self):
        for quote in (
            "The application deadline has been extended from 15 January 2027 to 1 February 2027.",
            "La scadenza per le domande è prorogata al 1 febbraio 2027.",
            "Срок подачи заявок продлён до 1 февраля 2027 года.",
            "تم تمديد موعد التقديم حتى ١ شباط ٢٠٢٧.",
            "A pályázati határidőt 2027. február 1-jéig meghosszabbították.",
            "Bewerbungsfrist verlängert bis zum 1. Februar 2027.",
        ):
            with self.subTest(quote=quote):
                self.assertEqual(find_extension(quote, TODAY), (quote, "2027-02-01"))

    def test_refuse_tentative_conflicting_or_unrelated_dates(self):
        for quote in (
            "Application deadline: 1 February 2027.",
            "Application deadline may be extended to 1 May 2027.",
            "لن يتم تمديد التقديم حتى ١ شباط ٢٠٢٧.",
            "Application deadline not extended to 1 February 2027.",
            "Application deadline extended to 1 February.",
            "Application deadline extended to 1 February 2023.",
            "Application deadline extended to 30 February 2027.",
            "Maintenance of the application website extended to 1 February 2027.",
            "Admission test registration extended to 10 February 2027.",
            "Application deadline extended to 1 February 2027. Applications extended to 2 March 2027.",
        ):
            with self.subTest(quote=quote):
                self.assertIsNone(find_extension(quote, TODAY))

    def test_luiss_admission_and_funding_dates_are_distinct(self):
        admission = "Find out how to apply, and submit your application by 10 February 2027."
        funding = ("Applications to take part in the competitions must be submitted between "
                   "9 February 2027 and 12.00 noon (Italian time) on 25 March 2027.")
        page = (f"Applications are now open for the Luiss 2027/2028 Admissions Test. {admission} "
                f"Scholarships for prospective students. {funding} "
                "Students who will take the May 2027 admission test can submit their applications "
                "from 6 May to 28 May 2027.")
        self.assertEqual(other_deadlines(page), [
            ("admission", admission, "2027-02-10"), ("funding", funding, "2027-03-25"),
        ])
        self.assertEqual(extract_period(funding), (funding, "2027-02-09", "2027-03-25"))

    def test_posting_date_in_flattened_navigation_is_not_a_cutoff(self):
        page = ("Search Close All news Scholarships 2027/2028: Applications are now open "
                "Date: 13/11/2026 Author: Staff. The calls for applications are online.")
        self.assertEqual(other_deadlines(page), [])

    def test_local_deadlines_for_students_only(self):
        for text in (
            "Applicants must also submit applications to the sending partner by 5 January 2027.",
            "آخر موعد لتقديم الطلبات إلى وزارة التعليم العالي هو ٥ كانون الثاني ٢٠٢٧.",
        ):
            self.assertEqual(other_deadlines(text), [("local", text, "2027-01-05")])
        for text in (
            "Please contact the sending partner in Syria for the 2027/2028 application deadline.",
            "The deadline for sending partner nominations is 1 March 2027.",
            "Sending partners must nominate applications by 1 March 2027.",
            "آخر موعد لإرسال الترشيحات من وزارة التعليم العالي حتى ١ شباط ٢٠٢٧.",
        ):
            self.assertEqual(other_deadlines(text), [])


class ExtractionTests(unittest.TestCase):
    def test_multilingual_submission_windows_and_pdf_ordinals(self):
        for quote, start, end in (
            ("The application phase for a Deutschlandstipendium for winter-term 2026/27 and "
             "summer- term 2027 is from 20th April to May 15 th 2026", "2026-04-20", "2026-05-15"),
            ("Die Bewerbungsphase läuft vom 20. April bis zum 15. Mai 2026.", "2026-04-20", "2026-05-15"),
            ("Die Bewerbungsfrist endet am 31. März 2027.", "", "2027-03-31"),
            ("يبدأ التقديم من ١ كانون الأول ٢٠٢٦ لغاية ١٥ شباط ٢٠٢٧.", "2026-12-01", "2027-02-15"),
            ("آخر موعد لتقديم الطلبات هو 15 أيار 2027.", "", "2027-05-15"),
        ):
            with self.subTest(quote=quote):
                page = ("General information. " + quote + " via the online tool: https://apply.example "
                        "A complete application requires " + "additional documents " * 25)
                self.assertEqual(find_application_period(page), (quote, start, end))
                self.assertEqual(extract_period(quote), (quote, start, end))
                self.assertIn(end, check_deadline(quote, start, end, TODAY)[1])

    def test_radboud_first_submission_not_completion(self):
        submit = ("You must have submitted your application in the online OSIRIS Application system "
                  "on 31 January 2027 23:59 CET at the latest.")
        completion = "Then, your application needs to be complete by 14 February 2027 23:59 CET at the latest."
        page = submit + " Then, your OSIRIS Application will be checked. " + completion
        self.assertEqual(find_application_period(page), (submit, "", "2027-01-31"))
        self.assertEqual(extract_period(submit), (submit, "", "2027-01-31"))
        self.assertIn("2027-01-31", check_deadline(submit, "", "2027-01-31", TODAY)[1])
        self.assertEqual(other_deadlines(page), [("completion", completion, "2027-02-14")])
        self.assertEqual(extract_period(completion), ("", "", ""))
        self.assertEqual(check_deadline(completion, "", "2027-02-14", TODAY)[0], "unknown")

    def test_fallback_avoids_ambiguous_or_unrelated_cutoffs(self):
        for text in (
            "Application period: 3 December – 7 January 2027.",
            "Applications must be submitted by 1 March.",
            "Application deadline: 4 March 2027. Application deadline: 7 May 2027.",
            "The application deadline may be extended to 1 February 2027.",
            "Deadline for interviews: 1 March 2027.",
            "Round 2 application deadline 3 January 2027",
            "The admissions application deadline is 5 January 2027.",
            "Submit your application to the sending partner by 7 January 2027.",
            "لا يمكن التقديم بعد انتهاء فترة التسجيل في السنة السابقة.",
            "The application phase for winter-term 2026/27 is from 20 April to May 15.",
        ):
            with self.subTest(text=text):
                self.assertEqual(find_application_period(text), ("", "", ""))

    def test_application_passages_round_trip(self):
        for quote, opens, closes, code in (
            ("3 december 2026 - 14 january 2027 Registration (active)",
             "2026-12-03", "2027-01-14", "open"),
            ("Registration for the Bachelor’s, Master’s, Doctoral, and Postdoctoral tracks "
             "is open from August 20 to November 1, 2026.", "2026-08-20", "2026-11-01", "closed"),
            ("First stage — registration and portfolio submission: August 20 — November 1, 2026.",
             "2026-08-20", "2026-11-01", "closed"),
            ("2nd application period: 1 December 2026 – 1 March 2027",
             "2026-12-01", "2027-03-01", "open"),
            ("DEADLINE March 26th 2026", "", "2026-03-26", "closed"),
            ("The deadline for submitting your application is May, 11th 2026 – h. 06:00 p.m. "
             "(Italian time).", "", "2026-05-11", "closed"),
            ("Applications must be submitted between 20th April 2026 and 11th May 2026 "
             "at 6:00pm Italian time.", "2026-04-20", "2026-05-11", "closed"),
            ("Applications: February 29 – March 10, 2028", "2028-02-29", "2028-03-10", "upcoming"),
        ):
            with self.subTest(quote=quote):
                period = extract_period(quote)
                self.assertEqual(period, (quote, opens, closes))
                self.assertEqual(check_deadline(*period, TODAY)[0], code)

    def test_refuses_distractors_and_ambiguous_ranges(self):
        for text in (
            "Interviews for applications: 1 March – 4 April 2026",
            "Registration for the second stage: August 20 — November 1, 2026.",
            "Registration for 2nd stage: August 20 — November 1, 2026.",
            "Application results: August 20 — November 1, 2026.",
            "Course duration: 1 December 2026 – 1 March 2027",
            "Application period: 3 December – 7 January 2027",
            "Applications: February 29 – March 10, 2027",
            "Applications on 1 March and 4 April 2026",
            "Application deadline May 11",
            "Applications: December 1, 2026 – March 1, 2027. Deadline: 4 March 2027.",
            "Deadline: 2026-02-30",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_period(text), ("", "", ""))


class DeadlineTests(unittest.TestCase):
    def test_cross_year_ranges(self):
        for text in (
            "Registration 3 december 2026 - 14 january 2027",
            "Applications: Dec. 3, 2026 – Jan. 14, 2027.",
            "Applications open on 3 December 2026 and close on 14 January 2027.",
            "Регистрация с 3 декабря 2026 по 14 января 2027 года.",
            "Domande dal 3 dicembre 2026 al 14 gennaio 2027.",
            "التقديم من ٣ كانون الأول ٢٠٢٦ إلى ١٤ كانون الثاني ٢٠٢٧",
            "Applications from 2026-12-03 to 2027-01-14",
        ):
            with self.subTest(text=text):
                code, label = check_deadline(text, "2026-12-03", "2027-01-14", TODAY)
                self.assertEqual(code, "open")
                self.assertIn("2027-01-14", label)

    def test_shared_year_and_boundaries(self):
        for text, start, end, expected in (
            ("Registration is open from August 20 to November 1, 2026.",
             "2026-08-20", "2026-11-01", "closed"),
            ("7 January – 7 March 2027", "2027-01-07", "2027-03-07", "upcoming"),
            ("1 December 2026 – 1 March 2027", "2026-12-01", "2027-03-01", "open"),
            ("التقديم من 24 ديسمبر حتى 31 ديسمبر 2026", "2026-12-24", "2026-12-31", "open"),
            ("Apply 1 December – 24 December 2026", "2026-12-01", "2026-12-24", "today"),
            ("Deadline: 24 December 2026", "", "2026-12-24", "today"),
            ("Applications open 7 January 2027", "2027-01-07", "", "upcoming"),
            ("Apply by November 1, 2026", "", "2026-11-01", "closed"),
            ("Applications for 2027 are closed.", "", "", "closed"),
            ("Registration for Open Doors 2026/27 has closed.", "", "", "closed"),
        ):
            with self.subTest(text=text):
                self.assertEqual(check_deadline(text, start, end, TODAY)[0], expected)

    def test_unsupported_or_unrelated_dates_never_confirm_status(self):
        for text, start, end in (
            ("Deadline: 30 December 2026", "", "2026-12-30"),
            ("Applications close 1 January 2027", "2027-01-01", ""),
            ("Applications open 1 June 2026", "", "2026-06-01"),
            ("Applications open 1 June 2026", "2026-06-01", ""),
            ("Applications are closed.", "", ""),
            ("Applications for 2027 are not closed.", "", ""),
            ("Applications are not open 1–28 December 2026.", "2026-12-01", "2026-12-28"),
            ("Registration 3 December - 14 January 2027", "2026-12-03", "2027-01-14"),
            ("Applications: December 1 – December 31, 2026", "2026-12-01", "2026-12-30"),
            ("Enrollment deadline: December 1, 2026.", "", "2026-12-01"),
            ("Application results will be announced by 1 March 2027.", "", "2027-03-01"),
            ("Registration for the second stage: 1–28 December 2026", "2026-12-01", "2026-12-28"),
            ("Deadline 11 January 2026", "", "2026-01-01"),
            ("Deadline 30 February 2027", "", "2027-02-30"),
            ("Deadline 11/01/2026", "", "2026-11-01"),
            ("", "2026-12-01", "2027-03-01"),
        ):
            with self.subTest(text=text):
                self.assertEqual(check_deadline(text, start, end, TODAY)[0], "unknown")
