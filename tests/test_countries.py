import unittest

from babel import Locale

from countries import country_for, country_name


class CountryTests(unittest.TestCase):
    def test_telegram_spellings_and_local_names(self):
        for code, names in {
            "DE": ("ألمانيا", "المانيا", "منح في ألمانيا", "أَلْمَانْيَا", "Deutschland"),
            "AE": ("الإمارات", "الأمارات", "الامارات", "الإمارات العربية المتحدة", "UAE"),
            "NL": ("هولندا", "منح دراسية في هولندا", "Netherlands"),
            "SA": ("السعوديه", "السـعودية", "المملكة العربية السعودية", "KSA"),
            "HU": ("المجر", "منح المجر", "هنغاريا", "هنجاريا", "Magyarország", "Hungary"),
            "IT": ("ايطاليا", "إيطاليا", "Italia", "Italy"),
            "RU": ("منح روسيا", "Россия", "Russia"),
            "BR": ("  منح  في  البرازيل؟ ", "Scholarships in BRAZIL"),
            "NZ": ("نيوزيلندا", "New Zealand"),
        }.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(country_for(name), code)

    def test_cldr_country_names_round_trip(self):
        arabic = Locale.parse("ar").territories
        countries = {code for code in arabic if country_name(code)}
        self.assertGreaterEqual(len(countries), 249)
        for code in countries:
            with self.subTest(code=code):
                self.assertEqual(country_for(arabic[code]), code)
                self.assertEqual(country_for(country_name(code)), code)

    def test_detailed_or_ambiguous_queries_are_preserved(self):
        for text in ("", "ألمانيا أو هولندا", "منح ماجستير في ألمانيا", "منح ألمانيا 2027",
                     "روسيا طب", "الاتحاد الأوروبي", "Europe", "scholarships for Syrian students",
                     "كوري", "DAAD", "I need a scholarship in Italy"):
            with self.subTest(text=text):
                self.assertEqual(country_for(text), "")
