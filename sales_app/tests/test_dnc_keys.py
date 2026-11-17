"""Key normalization for the DNC blacklist (EXSTNGIMPL-265)."""

from django.test import SimpleTestCase

from sales_app.dnc import name_zip_key, normalize_email, normalize_phone


class NormalizePhoneTests(SimpleTestCase):
    def test_strips_formatting(self):
        self.assertEqual(normalize_phone("(732) 801-4045"), "7328014045")

    def test_drops_us_country_code(self):
        self.assertEqual(normalize_phone("+17328014045"), "7328014045")

    def test_rejects_short_number(self):
        self.assertIsNone(normalize_phone("801-4045"))

    def test_rejects_blank(self):
        self.assertIsNone(normalize_phone(""))
        self.assertIsNone(normalize_phone(None))


class NormalizeEmailTests(SimpleTestCase):
    def test_lowercases_and_strips(self):
        self.assertEqual(normalize_email("  Scott356618@GMail.com "), "scott356618@gmail.com")

    def test_rejects_blank(self):
        self.assertIsNone(normalize_email("   "))
        self.assertIsNone(normalize_email(None))

    def test_rejects_value_without_at_sign(self):
        self.assertIsNone(normalize_email("not-an-email"))


class NameZipKeyTests(SimpleTestCase):
    def test_uppercases_and_pads_zip(self):
        self.assertEqual(name_zip_key("scott", "barrington", "7762"), "SCOTT|BARRINGTON|07762")

    def test_uses_only_the_first_five_zip_digits(self):
        self.assertEqual(name_zip_key("Scott", "Barrington", "07762-1234"), "SCOTT|BARRINGTON|07762")

    def test_strips_punctuation_from_names(self):
        self.assertEqual(name_zip_key("Mary-Jo", "O'Neill", "07762"), "MARYJO|ONEILL|07762")

    def test_requires_every_part(self):
        self.assertIsNone(name_zip_key("", "Barrington", "07762"))
        self.assertIsNone(name_zip_key("Scott", "", "07762"))
        self.assertIsNone(name_zip_key("Scott", "Barrington", ""))
