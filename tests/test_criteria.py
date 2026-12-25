import unittest
from types import SimpleNamespace

from criteria import criteria_lines, funding_scope, levels, student_scope


def source(text, page=0):
    return SimpleNamespace(text=text, page=page, url="https://uni.example/call?a=1&b=2" + (
        f"#page={page}" if page else ""))


class CriteriaTests(unittest.TestCase):
    def test_trier_students_and_funding(self):
        trier = source(
            "International students may apply for monthly financial support (300 Euro) for two semesters. "
            "Please note that PhD-Students cannot apply for the Deutschlandstipendium. "
            "For applications from students in the Bachelor's degree program: grades. "
            "For applications from students in the Masters's degree program: grades. "
            "Certificate of first university degree (Bachelor or equivalent).", 1)
        hints = {"level": (trier, "PhD-Students")}
        result = "\n".join(criteria_lines([trier], hints))
        self.assertIn("بكالوريوس، ماجستير", result)
        self.assertNotIn("دكتوراه", result)
        self.assertNotIn("PhD", result)
        self.assertEqual(funding_scope([trier]), (trier, "300 Euro شهريًا لمدة فصلين دراسيين"))

    def test_negative_and_previous_degrees_are_never_inferred_from_clipped_hints(self):
        for sentence, fragment in (
            ("PhD-Students cannot apply for the scholarship.", "PhD-Students"),
            ("This grant is not open to doctoral candidates.", "doctoral candidates"),
            ("Prior degree requirement: applicants must hold a Bachelor’s degree.", "Bachelor’s degree"),
            ("شهادة البكالوريوس مطلوبة للتقديم.", "البكالوريوس"),
            ("لا يحق لطلاب الدكتوراه التقديم.", "طلاب الدكتوراه"),
            ("طلاب الماجستير غير مؤهلين للتقديم.", "طلاب الماجستير"),
            ("Gli studenti di dottorato non possono partecipare.", "dottorato"),
        ):
            with self.subTest(text=sentence):
                page = source(sentence)
                self.assertFalse(levels(sentence))
                self.assertEqual(len(criteria_lines([page], {"level": (page, fragment)})), 1)
        self.assertEqual(levels("Master’s students may apply, but PhD students cannot apply."), ["ماجستير"])

    def test_exclusions_in_a_later_page_take_precedence_over_a_general_listing(self):
        intro = source("Admission for MS, MS/PhD and PhD applicants.", 1)
        exclusions = source("PhD students are excluded from this scholarship.", 10)
        self.assertEqual(levels(intro.text), ["ماجستير", "دكتوراه"])
        result = "\n".join(criteria_lines([intro, exclusions], {"level": (intro, "PhD applicants")}))
        self.assertIn("ماجستير", result)
        self.assertNotIn("دكتوراه", result)
        self.assertNotIn("PhD applicants", result)

    def test_ineligible_and_unrelated_requirements_never_accepted_as_hints(self):
        for sentence, kind, quote in (
            ("IELTS 6.0 is optional.", "language", "IELTS 6.0"),
            ("No minimum GPA of 3.0 is required.", "grade", "minimum GPA of 3.0"),
            ("The average grade of admitted students increased.", "grade", "average grade"),
            ("Documents must be translated into English.", "language", "translated into English"),
            ("GPA of 3.0 is recommended.", "grade", "GPA of 3.0"),
        ):
            with self.subTest(text=sentence):
                page = source(sentence)
                self.assertEqual(len(criteria_lines([page], {kind: (page, quote)})), 1)

    def test_unconfirmed_income_and_costs_do_not_establish_funding(self):
        for text in ("Cost of living: 500 EUR per month.", "No monthly stipend of 300 EUR.",
                     "No institution here provides a fully funded scholarship.",
                     "A monthly tuition fee of 300 Euro is due.", "For example, a monthly grant of 300 EUR."):
            self.assertEqual(funding_scope([source(text)]), (None, ""), text)
        page = source("A stipend of €1,500 per month.")
        self.assertIn("€1,500", funding_scope([page])[1])
        page.ocr = True
        self.assertEqual(funding_scope([page]), (None, ""))

    def test_host_sets_language_requirement_and_enrolment_can_be_future(self):
        rule = "Applicants are eligible to apply only if they meet the minimum language criteria set by the chosen Host Institution."
        result = criteria_lines([source(rule, 10)])
        self.assertIn("الجامعة المستضيفة", result[0])
        self.assertIn("#page=10", result[0])
        condition = "Applicants must be enrolled at the university for the academic year for which the scholarship is awarded."
        self.assertEqual(student_scope([source(condition)])[0], "unknown")
        self.assertEqual(student_scope([source("If selected, students must be enrolled at university X.")])[0], "unknown")

    def test_exclusive_call_overrides_other_programmes(self):
        general = source("Open for Bachelor's students, Master's students, and doctoral candidates.", 1)
        for scope, expected, excluded in (
            ("doctoral programmes", "دكتوراه فقط", "ماجستير"),
            ("bachelor’s, master’s, one-tier master’s, non-degree programmes and postgraduate specialist training courses",
             "ماجستير متكامل", "دكتوراه"),
        ):
            call = source(f"This Call for Application is for {scope} only.", 5)
            for pages in ([general, call], [call, general]):
                lines = "\n".join(criteria_lines(pages))
                self.assertIn(expected, lines)
                self.assertIn("#page=5", lines)
                self.assertNotIn(excluded, lines)

    def test_region_dependent_payment_is_not_a_single_guaranteed_stipend(self):
        page = source("Four scholarships: 2 for non-European students: €1,400 per month "
                      "2 for European students: €700 per month (only if you do not need a visa). "
                      "They cover living expenses only, not tuition fees.")
        result = funding_scope([page])[1]
        for part in ("€1,400 لغير الأوروبيين", "€700 للأوروبيين", "بشروط إضافية", "لا تشمل الرسوم"):
            self.assertIn(part, result)

    def test_track_ranges_bound_to_nearby_degree_not_prior_qualification(self):
        text = (
            "Applicants are eligible to participate in the Bachelor’s track of the competition "
            "provided, as of the registration opening date, they are between 16 and 23 years of age; "
            "do not hold a Bachelor’s, Specialist, or Master’s degree. "
            "Applicants aged between 20 and 33 as of the registration opening date are eligible to "
            "participate in the Master’s track, provided they hold a Bachelor’s degree. "
            "Applicants aged between 22 and 35 as of the registration opening date are eligible to "
            "participate in the Doctoral track. "
            "Applicants aged between 24 and 39 are eligible to participate in the Postdoctoral track."
        )
        answer = "\n".join(criteria_lines([source(text, 3)]))
        for value in ("بكالوريوس 16–23", "ماجستير 20–33", "دكتوراه 22–35", "ما بعد الدكتوراه 24–39"):
            self.assertIn(value, answer)
        self.assertIn("&amp;b=2#page=3", answer)
        self.assertIn("المعدل، اللغة", answer)

    def test_degree_requirement_does_not_become_a_target(self):
        text = "Must hold a Bachelor’s degree to enroll in the chosen Master’s degree Program. "
        conditions = "Minimum GPA of 3.2 out of 4.0. Applicants must have at least a B2-level of English."
        result = criteria_lines([source(text, 1), source(conditions, 5)])
        self.assertIn("ماجستير", result[0])
        self.assertNotIn("بكالوريوس", result[0])
        self.assertIn("3.2 out of 4.0", result[1])
        self.assertIn("B2-level of English", result[2])
        self.assertIn("#page=5", result[2])

    def test_arabic_digits_and_english_test(self):
        result = "\n".join(criteria_lines([
            source("التقديم لبرنامج الماجستير. العمر من ٢٠ إلى ٣٥ سنة. المعدل لا يقل عن ٧٠٪. IELTS 6.5 or TOEFL iBT 90.")
        ]))
        for part in ("ماجستير", "٢٠–٣٥", "٧٠٪", "IELTS 6.5 أو TOEFL iBT 90"):
            self.assertIn(part, result)
        self.assertNotIn("لم يتسنّ", result)

    def test_distractors_not_presented_as_evidence(self):
        text = ("The duration is 2–3 years. Under 20 places. Grade 12. Bachelor’s degree required. "
                "No minimum GPA of 3.2 required. IELTS 6.5 is optional. English-taught programme.")
        result = criteria_lines([source(text)])
        self.assertEqual(len(result), 1)
        self.assertIn("لم يتسنّ", result[0])
        self.assertNotIn("3.2", result[0])

    def test_birth_cutoff_preserves_renewal_exception(self):
        text = "Must be born ON or AFTER January 1st, 2000, except for applicants seeking renewal."
        result = criteria_lines([source(text)])
        self.assertIn("except for applicants seeking renewal", result[0])

    def test_outgoing_mobility_restriction_on_page_ten(self):
        pages = [source("Bando Erasmus+ Mobilità per studio", 1)]
        pages.extend(source("Deadline for applications.", n) for n in range(2, 10))
        pages.append(source(
            "Al momento della presentazione della domanda risultano iscritti ai corsi di laurea/"
            "laurea magistrale/dottorato di ricerca dell'Università della Tuscia nell'a.a. 2026/2027, "
            "indipendentemente dal paese di cittadinanza; conoscenza certificata equivalente al livello minimo "
            "B1 della/e lingua/e del Paese di destinazione.", 10))
        kind, page, quote = student_scope(pages)
        self.assertEqual((kind, page.page), ("exchange", 10))
        self.assertIn("indipendentemente dal paese di cittadinanza", quote)
        self.assertIn(quote, page.text)
        result = "\n".join(criteria_lines(pages))
        for part in ("بكالوريوس", "ماجستير", "دكتوراه", "B1", "#page=10"):
            self.assertIn(part, result)

    def test_mixed_program_and_current_student_only(self):
        for text, expected in (
            ("Incoming Mobility Outgoing Mobility RESEARCH Research Centres", "unknown"),
            ("Full degree studies. Exchange students must be enrolled at a partner university.", "degree"),
            ("Full degree and partial (exchange) studies. Students must be enrolled in a home university.", "degree"),
            ("Exchange programme. Applicants must be currently enrolled in a full degree course.", "exchange"),
            ("Outgoing mobility. Applicants must be currently enrolled at this university.", "exchange"),
            ("Only currently enrolled students of university X may apply.", "enrolled"),
            ("مفتوح للطلاب المسجلين حاليًا في جامعة محلية.", "enrolled"),
            ("Программа академической мобильности по обмену.", "exchange"),
            ("Участники должны являться студентами университета.", "enrolled"),
            ("Students with a previous diploma may apply.", "unknown"),
        ):
            self.assertEqual(student_scope([source(text)])[0], expected, text)

    def test_language_and_age_of_olympiad(self):
        hse = [source("Рабочими языками Олимпиады для всех профилей являются русский и/или английский языки.", 2),
               source("В конкурсном состязании могут принимать участие иностранные участники вне зависимости от возраста, пола.", 3)]
        result = "\n".join(criteria_lines(hse))
        for part in ("الروسية", "الإنجليزية", "لا قيد عمري", "#page=2", "#page=3"):
            self.assertIn(part, result)
        rudn = source("Levels of Education Bachelor's/Specialist's degree Master's degree PHD. "
                      "The Olympiad is held in Russian, English, French and Spanish.")
        result = "\n".join(criteria_lines([rudn]))
        for part in ("بكالوريوس", "اختصاص", "ماجستير", "دكتوراه", "الفرنسية أو الإسبانية"):
            self.assertIn(part, result)

    def test_hungary_dance_exception(self):
        rule = "Applicants born after 31 August 2009 (= applicants under 18 years old as of 31 August 2027 except applicants applying for Dance study programmes,"
        result = criteria_lines([source(rule, 9)])[0]
        for value in ("18", "31 August 2027", "باستثناء برامج الرقص"):
            self.assertIn(value, result)

    def test_hints_must_come_from_the_same_page_and_are_escaped(self):
        notice = source("Niveau d'anglais >= B2. Minimum GPA of 3.5.")
        other = source("Minimum age 16.", 4)
        hints = {"age": (other, other.text), "grade": (notice, "GPA 4.0"),
                 "language": (notice, "Niveau d'anglais >= B2."), "level": (notice, "PhD programme")}
        result = "\n".join(criteria_lines([notice], hints))
        self.assertIn("Niveau d&#x27;anglais &gt;= B2", result)
        self.assertIn("3.5", result)
        for rejected in ("Minimum age 16", "GPA 4.0", "PhD programme"):
            self.assertNotIn(rejected, result)

    def test_exact_but_unrelated_quote_is_not_a_language_condition(self):
        page = source("Participation in the Olympiad is completely free of charge.")
        lines = criteria_lines([page], {"language": (page, page.text)})
        self.assertNotIn("free of charge", "".join(lines))
