"""EXSTNGIMPL-376 -- a valid first name must not be called illegal.

Vanessa Cortes reported reps being blocked by "First name contains illegal
characters. Requires regex ..." on names that look entirely valid. They were
right, and production says why. Scanning all 225,476 client rows against the
vendor's own rule, [a-zA-Z '\\-]:

    first names it would refuse    5
    last  names it would refuse  345

and the characters responsible:

    '/'        345   two people in one field, 'PORFIRIO/TUBENS'
    '_'          4   test accounts
    digits       2   test accounts
    '\\u2060'     1   'Cecelie\\u2060' -- a WORD JOINER, invisible on screen

That last one is the reported bug in a single row. Nothing is visibly wrong
with the name, so the message reads as nonsense to the rep looking at it.

Two different failures, so two different answers: characters that merely LOOK
like permitted ones are normalised away silently, because there is nothing for
a rep to correct; input that is genuinely not one person's name still fails,
but says which character to remove.
"""

import os
import unicodedata
from contextlib import contextmanager
from unittest.mock import patch

from django.test import SimpleTestCase

from sales_app.utils.prefi import client
from sales_app.utils.person_name import (
    _is_invisible,
    VENDOR_NAME_RE,
    describe_name_problem,
    readable_vendor_error,
    vendor_safe_name,
)


# EXSTNGIMPL-376 pipeline fix. prequalify() builds its auth header BEFORE the
# stubbed transport is reached -- _headers() is evaluated as an argument to
# requests.post -- so config("PREFI_API_TOKEN") runs even though no request is
# made. CI has no such variable and decouple raises UndefinedValueError, which
# surfaced as five errors here and one 502 in test_prefi_audit_trail.
#
# It passed locally only because every run of these tests was given
# PREFI_API_TOKEN=dummy on the command line; the value is not in .env either.
# A unit test that stubs the vendor must not need a real credential, so one is
# supplied for the module's lifetime. The header is still built by the real
# _headers(), which keeps that path exercised.
_TOKEN_PATCH = patch.dict(os.environ, {"PREFI_API_TOKEN": "test-token-not-a-real-credential"})


def setUpModule():
    _TOKEN_PATCH.start()


def tearDownModule():
    _TOKEN_PATCH.stop()




def _is_source_hazard(ch):
    """A character that must not appear literally in this project's source.

    Deliberately delegates to the module under test. This check used to carry
    its OWN definition of invisible -- Cf, Cc and a short list of spaces --
    which is the same too-narrow rule that _is_invisible was fixed to stop
    using one commit earlier. Fixing one copy and not the other left eleven
    literal invisibles sitting in this file while the test went on passing.
    One definition, in one place, is the whole point.

    Ambiguous spaces are added here and not there: a no-break space is a
    perfectly good character in a name, which vendor_safe_name folds to a
    plain space, and a hazard in source, where it is indistinguishable from
    the space beside it.
    """
    return _is_invisible(ch) or (ch.isspace() and ch not in " \n\t\r")


class TheInvisibleCharacterTests(SimpleTestCase):
    """The reported bug: a name that looks right and is refused."""

    def test_a_word_joiner_no_longer_breaks_a_name(self):
        """'Cecelie\\u2060' is a real production row."""
        self.assertEqual(vendor_safe_name("Cecelie\u2060"), "Cecelie")
        self.assertIsNone(describe_name_problem(vendor_safe_name("Cecelie\u2060")))

    def test_every_zero_width_mark_is_removed(self):
        for mark in ("\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad"):
            with self.subTest(mark=repr(mark)):
                self.assertEqual(vendor_safe_name(f"Ann{mark}a"), "Anna")

    def test_the_result_satisfies_the_vendor_rule(self):
        self.assertRegex(vendor_safe_name("Cecelie\u2060"), VENDOR_NAME_RE)


class ThePasteFromWordTests(SimpleTestCase):
    """The same failure a rep can reach by typing, which is how the report is
    worded: names pasted from Word, Outlook or a phone keyboard."""

    def test_a_smart_apostrophe_survives(self):
        self.assertEqual(vendor_safe_name("O’Brien"), "O'Brien")

    def test_an_en_dash_becomes_a_hyphen(self):
        self.assertEqual(vendor_safe_name("Mary–Anne"), "Mary-Anne")

    def test_a_non_breaking_space_becomes_a_space(self):
        self.assertEqual(vendor_safe_name("Ann\u00a0Marie"), "Ann Marie")

    def test_accents_are_transliterated_not_refused(self):
        """The vendor's rule has no room for accented letters. Dropping the
        accent keeps the client; refusing the name loses them."""
        self.assertEqual(vendor_safe_name("José"), "Jose")
        self.assertEqual(vendor_safe_name("Björn"), "Bjorn")
        self.assertEqual(vendor_safe_name("François"), "Francois")

    def test_spacing_is_tidied_last(self):
        self.assertEqual(vendor_safe_name("  Ann   Marie  "), "Ann Marie")


class ValidNamesAreUntouchedTests(SimpleTestCase):
    """AC: "valid first names are accepted without errors"."""

    def test_ordinary_names_pass_through_unchanged(self):
        for name in ("John", "Mary Anne", "O'Brien", "Mary-Anne", "de la Cruz"):
            with self.subTest(name=name):
                self.assertEqual(vendor_safe_name(name), name)
                self.assertIsNone(describe_name_problem(vendor_safe_name(name)))


class InvalidInputStillFailsTests(SimpleTestCase):
    """AC: "invalid characters are still rejected". Normalising must not
    become a way of accepting anything."""

    def test_two_names_in_one_field_is_refused(self):
        problem = describe_name_problem(vendor_safe_name("PORFIRIO/TUBENS"))
        self.assertIsNotNone(problem)
        self.assertIn("two names in one field", problem)

    def test_digits_and_underscores_are_refused(self):
        problem = describe_name_problem(vendor_safe_name("alex_test2"))
        self.assertIsNotNone(problem)
        self.assertIn("Remove", problem)

    def test_an_empty_name_is_refused(self):
        self.assertIn("required", describe_name_problem(""))


class TheMessageIsForARepTests(SimpleTestCase):
    """AC: "the error message is readable for a rep, not a raw regex"."""

    def test_no_message_quotes_the_pattern(self):
        for value in ("alex_test2", "PORFIRIO/TUBENS", "", "A1"):
            problem = describe_name_problem(vendor_safe_name(value)) or ""
            with self.subTest(value=value):
                self.assertNotIn("regex", problem.lower())
                self.assertNotIn("[a-zA-Z", problem)

    def test_it_names_the_character_to_remove(self):
        self.assertIn('"_"', describe_name_problem(vendor_safe_name("alex_test")))

    def test_the_vendors_own_wording_is_rewritten(self):
        raw = "First name contains illegal characters. Requires regex [a-zA-Z '-]+"
        readable = readable_vendor_error(raw)
        self.assertNotIn("regex", readable.lower())
        self.assertIn("letters, spaces, apostrophes and hyphens", readable)

    def test_other_vendor_errors_are_left_alone(self):
        """A rep losing a real message is worse than reading an awkward one."""
        for msg in ("Applicant is deceased.", "No offers available.", ""):
            with self.subTest(msg=msg):
                self.assertEqual(readable_vendor_error(msg), msg)


class TheVendorCallUsesItTests(SimpleTestCase):
    """The helpers are worthless if the payload still sends the raw name.

    These drive prequalify() with the transport stubbed, so they fail if the
    wiring is removed -- reading the source would not.
    """

    BASE = {
        "email": "rep-test@example.com",
        "phone": "5125550100",
        "consent_ip": "203.0.113.4",
        "consent_date": "2026-09-30T10:00:00-05:00",
    }

    @contextmanager
    def _stub_vendor(self, response=None):
        """Capture what would be POSTed, without POSTing it."""
        sent = []

        class _Resp:
            status_code = 200

            def json(self):
                return response or {"Status": "Success", "Data": {}}

            def raise_for_status(self):
                return None

        def _post(url, **kwargs):
            sent.append(kwargs.get("json"))
            return _Resp()

        with patch.object(client.requests, "post", _post):
            yield sent

    def test_the_payload_sends_the_normalised_name(self):
        with self._stub_vendor() as sent:
            client.prequalify(
                first_name="Cecelie\u2060", last_name="O\u2019Brien", **self.BASE
            )
        self.assertEqual(sent[0]["FirstName"], "Cecelie")
        self.assertEqual(sent[0]["LastName"], "O'Brien")

    def test_it_checks_before_spending_a_vendor_call(self):
        """Failing locally costs nothing and can name the character; failing
        at the vendor costs a pull and returns a pattern."""
        for first, last in (
            ("PORFIRIO/TUBENS", "Smith"),
            ("alex_test2", "Smith"),
            ("", "Smith"),
            ("Ann", "Doe/Roe"),
        ):
            with self.subTest(first=first, last=last):
                with self._stub_vendor() as sent:
                    with self.assertRaises(client.PreFiError):
                        client.prequalify(
                            first_name=first, last_name=last, **self.BASE
                        )
                self.assertEqual(sent, [], "a refused name still cost a pull")

    def test_a_vendor_side_refusal_still_reaches_the_rep_readably(self):
        """Belt and braces: the vendor can refuse a name we let through."""
        refusal = {
            "Status": "Failure",
            "Errors": [
                "First name contains illegal characters. "
                "Requires regex [a-zA-Z '\\-]"
            ],
        }
        with self._stub_vendor(refusal):
            with self.assertRaises(client.PreFiError) as caught:
                client.prequalify(first_name="Ann", last_name="Smith", **self.BASE)
        message = str(caught.exception)
        self.assertNotIn("regex", message.lower())
        self.assertIn("apostrophes", message)


class TheInvisibleListWasOnlyASampleTests(SimpleTestCase):
    """Review feedback on EXSTNGIMPL-376.

    The first cut stripped nine hand-picked code points, which fixed the one
    WORD JOINER found in production and left every sibling of it to come back
    as the next ticket. The rule is the Unicode category, not the list.
    """

    NAMED_BY_REVIEW = [
        "\u2061", "\u2062", "\u2063", "\u2064",   # invisible maths operators
        "\u180e",                                   # Mongolian vowel separator
        "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",   # bidi embed/override
        "\u2066", "\u2067", "\u2068", "\u2069",     # bidi isolates
        "\ufe0f",                                   # variation selector-16
    ]

    def test_each_character_named_in_review_is_stripped(self):
        for ch in self.NAMED_BY_REVIEW:
            with self.subTest(codepoint=f"U+{ord(ch):04X}"):
                self.assertEqual(vendor_safe_name("Cecelie" + ch), "Cecelie")

    def test_the_whole_category_goes_not_just_the_ones_we_thought_of(self):
        """The point of the fix: no list to fall behind."""
        missed = []
        for cp in range(0x110000):
            ch = chr(cp)
            invisible = (
                unicodedata.category(ch) == "Cf"
                or 0xFE00 <= cp <= 0xFE0F
                or 0xE0100 <= cp <= 0xE01EF
                or (unicodedata.category(ch) == "Cc" and not ch.isspace())
            )
            if invisible and describe_name_problem(vendor_safe_name("Ann" + ch)):
                missed.append(f"U+{cp:04X}")
        self.assertEqual(missed, [], f"still refused: {missed[:10]}")

    def test_whitespace_controls_separate_rather_than_vanish(self):
        """A tab between forenames is a separator. Dropping controls wholesale
        would weld the two names together."""
        self.assertEqual(vendor_safe_name("Ann\tMarie"), "Ann Marie")
        self.assertEqual(vendor_safe_name("Ann\nMarie"), "Ann Marie")

    def test_ordinary_names_are_still_untouched(self):
        for name in ("O'Brien", "Mary-Anne", "Ann Marie", "Jose"):
            with self.subTest(name=name):
                self.assertEqual(vendor_safe_name(name), name)


class EveryVendorErrorSurvivesTests(SimpleTestCase):
    """Review feedback on EXSTNGIMPL-376.

    The vendor returns a LIST. Joining it with "; " before matching let one
    entry's rewrite consume the whole string: the other errors were dropped,
    and a match could start in one entry and finish in the next, naming the
    wrong field.
    """

    def test_a_name_complaint_does_not_swallow_the_others(self):
        out = readable_vendor_error([
            "First name contains illegal characters. Requires regex [a-zA-Z '\\-]",
            "SSN is required",
        ])
        self.assertIn("SSN is required", out)
        self.assertNotIn("regex", out.lower())

    def test_the_field_named_is_the_field_that_was_refused(self):
        """'First name is required' + a LAST name complaint used to be
        reported as a FIRST name complaint."""
        out = readable_vendor_error([
            "First name is required",
            "Last name contains illegal characters. Requires regex",
        ])
        self.assertIn("First name is required", out)
        self.assertIn("Last name was refused", out)
        self.assertNotIn("First name was refused", out)

    def test_a_match_cannot_run_from_one_error_into_the_next(self):
        """Neither of these is a name/character complaint on its own."""
        errors = ["First name is required", "Address contains invalid characters"]
        out = readable_vendor_error(errors)
        for original in errors:
            self.assertIn(original, out)
        self.assertNotIn("was refused by the soft pull service", out)

    def test_unrelated_errors_are_all_passed_through(self):
        errors = ["Consent date must include an offset", "Phone is not valid"]
        self.assertEqual(readable_vendor_error(errors), "; ".join(errors))

    def test_a_single_string_is_still_accepted(self):
        out = readable_vendor_error(
            "First name contains illegal characters. Requires regex"
        )
        self.assertIn("First name was refused", out)

    def test_an_empty_list_does_not_become_a_message(self):
        self.assertEqual(readable_vendor_error([]), [])


class TheClientHandsOverTheListTests(SimpleTestCase):
    """The rewrite only helps if prequalify stops joining first."""

    BASE = {
        "email": "rep-test@example.com",
        "phone": "5125550100",
        "consent_ip": "203.0.113.4",
        "consent_date": "2026-09-30T10:00:00-05:00",
    }

    def _refuse_with(self, errors):
        class _Resp:
            status_code = 200

            def json(self):
                return {"Status": "Failure", "Errors": errors}

            def raise_for_status(self):
                return None

        with patch.object(client.requests, "post", lambda url, **kw: _Resp()):
            with self.assertRaises(client.PreFiError) as caught:
                client.prequalify(first_name="Ann", last_name="Smith", **self.BASE)
        return str(caught.exception)

    def test_the_rep_is_told_about_every_problem(self):
        message = self._refuse_with([
            "First name contains illegal characters. Requires regex [a-zA-Z '\\-]",
            "SSN is required",
        ])
        self.assertIn("SSN is required", message)
        self.assertIn("First name was refused", message)
        self.assertNotIn("regex", message.lower())

    def test_an_empty_error_list_still_says_something(self):
        self.assertEqual(
            self._refuse_with([]), "The soft pull returned no offers."
        )


class ExtendedLatinIsFoldedNotRefusedTests(SimpleTestCase):
    """Review feedback on EXSTNGIMPL-376.

    NFKD only splits a letter *composed* of a base and a combining mark, so
    the first cut handled Jose and Munoz and refused everybody whose letter is
    a single code point with no decomposition. Those are ordinary names in
    Poland, Scandinavia, Germany, Iceland, the Balkans and Turkey.
    """

    #: (given, expected) -- expected is the transliteration, not a guess at
    #: what the person would write themselves.
    NAMES = [
        ("Łukasz", "Lukasz"),      # L with stroke
        ("Søren", "Soren"),        # o with stroke
        ("Strauß", "Strauss"),     # sharp s
        ("Ægir", "Aegir"),         # AE ligature
        ("Đorđe", "Dorde"),   # D with stroke
        ("Işık", "Isik"),     # Turkish dotless i
        ("Þór", "Thor"),      # thorn
        ("Œuvre", "Oeuvre"),       # OE ligature
        ("Ħamed", "Hamed"),        # H with stroke
        ("Nguyễn", "Nguyen"),      # stacked diacritics, NFKD already
        ("José", "Jose"),          # the case that already worked
    ]

    def test_each_name_is_folded_to_something_the_vendor_accepts(self):
        for given, expected in self.NAMES:
            with self.subTest(name=given):
                self.assertEqual(vendor_safe_name(given), expected)
                self.assertIsNone(describe_name_problem(vendor_safe_name(given)))

    def test_a_ligature_follows_the_case_of_the_word_around_it(self):
        """Production names are often all upper case."""
        self.assertEqual(vendor_safe_name("Ægir"), "Aegir")
        self.assertEqual(vendor_safe_name("ÆGIR"), "AEGIR")

    def test_a_letter_it_cannot_resolve_is_refused_not_invented(self):
        """The rule reads the base letter out of the Unicode name. When the
        name does not carry one, saying so beats guessing."""
        self.assertEqual(vendor_safe_name("Ann©"), "Ann©")
        self.assertIsNotNone(describe_name_problem(vendor_safe_name("Ann©")))


class TheRefusalMessageReadsWellTests(SimpleTestCase):
    """Review feedback: repr() rendered a double quote as \"\"\" and a
    backslash as \"\\\\\", which is not something to put in front of a rep."""

    def test_a_double_quote_is_named_not_quoted(self):
        message = describe_name_problem('Ann"Marie')
        self.assertIn("a double quote", message)
        self.assertNotIn('"""', message)

    def test_a_backslash_is_named_not_escaped(self):
        message = describe_name_problem("Ann\\Marie")
        self.assertIn("a backslash", message)
        self.assertNotIn("\\\\", message)

    def test_an_ordinary_symbol_is_still_shown_as_itself(self):
        self.assertIn('"©"', describe_name_problem("Ann©Marie"))

    def test_an_invisible_character_is_named_rather_than_shown_blank(self):
        """It cannot reach here through vendor_safe_name, but the helper is
        importable and an empty pair of quotes helps nobody."""
        message = describe_name_problem("Ann\u00a0Marie")
        self.assertNotIn('""', message)


class TheAnchorDoesNotLeakATrailingNewlineTests(SimpleTestCase):
    """Review feedback: $ also matches just before a final newline."""

    def test_a_trailing_newline_does_not_satisfy_the_pattern(self):
        self.assertIsNone(VENDOR_NAME_RE.match("Ann\n"))
        self.assertIsNone(VENDOR_NAME_RE.fullmatch("Ann\n"))

    def test_an_ordinary_name_still_matches(self):
        self.assertIsNotNone(VENDOR_NAME_RE.match("Ann Marie"))


class TheVendorsOwnWordsAreKeptTests(SimpleTestCase):
    """Review feedback: rewriting discarded the text that tells us the
    vendor's rule has moved. The rep gets words; the log keeps the evidence."""

    def test_the_original_is_logged_when_it_is_rewritten(self):
        original = "First name contains illegal characters. Requires regex [a-zA-Z '\\-]"
        with self.assertLogs("sales_app.utils.person_name", level="WARNING") as caught:
            rewritten = readable_vendor_error([original])
        self.assertNotIn("regex", rewritten.lower())
        self.assertIn(original, "\n".join(caught.output))

    def test_nothing_is_logged_when_nothing_is_rewritten(self):
        with self.assertNoLogs("sales_app.utils.person_name", level="WARNING"):
            readable_vendor_error(["SSN is required"])


class TheSourceCarriesNoHiddenCharactersTests(SimpleTestCase):
    """Review feedback: the files that fix invisible characters contained
    them, bidi overrides among them -- GitHub flags the file, and a bidi
    override can reorder how the source itself is displayed. Escapes read the
    same to Python and are visible to a reviewer.
    """

    FILES = [
        "sales_app/utils/person_name.py",
        "sales_app/tests/test_person_name_validation.py",
        "sales_app/utils/prefi/client.py",
    ]

    def _repo_path(self, relative):
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            relative,
        )

    def test_no_source_file_contains_a_literal_invisible_character(self):
        for relative in self.FILES:
            with open(self._repo_path(relative), encoding="utf-8") as handle:
                text = handle.read()
            offenders = sorted({
                f"U+{ord(ch):04X}"
                for ch in text
                if ch not in " \n\t\r" and _is_source_hazard(ch)
            })
            with self.subTest(file=relative):
                self.assertEqual(offenders, [], f"{relative} has hidden characters")

    def test_person_name_imports_come_before_its_code(self):
        """The imports sat after display_name, which is E402 anywhere a linter
        is run, and simply hard to find."""
        with open(self._repo_path(self.FILES[0]), encoding="utf-8") as handle:
            lines = handle.readlines()
        first_def = next(
            i for i, line in enumerate(lines) if line.startswith(("def ", "class "))
        )
        late = [
            i + 1
            for i, line in enumerate(lines[first_def:], start=first_def)
            if line.startswith(("import ", "from "))
        ]
        self.assertEqual(late, [], f"imports after line {first_def + 1}: {late}")


class BlankIsWiderThanFormatTests(SimpleTestCase):
    """Second round of review on EXSTNGIMPL-376.

    The rule was General_Category Cf plus the variation selectors. Better than
    the nine hand-picked code points it replaced, but still naming members
    rather than the set: these carry no glyph, are Mn, Lo or So, and every one
    of them got a clean-looking name refused.
    """

    NAMED_BY_REVIEW = [
        "\u034f",                                      # combining grapheme joiner
        "\u180b", "\u180c", "\u180d",                  # Mongolian free variation selectors
        "\u115f", "\u1160", "\u3164", "\uffa0",        # Hangul fillers
        "\u17b4", "\u17b5",                            # Khmer inherent vowels
        "\u2800",                                      # braille blank
    ]

    def test_each_character_named_in_review_is_stripped(self):
        for ch in self.NAMED_BY_REVIEW:
            with self.subTest(codepoint=f"U+{ord(ch):04X}"):
                self.assertIsNone(describe_name_problem(vendor_safe_name("Ann" + ch)))

    def test_the_whole_ignorable_property_goes(self):
        """Default_Ignorable_Code_Point is the property being reached for, so
        the test asserts the property, not a list of examples."""
        from sales_app.utils.person_name import _DEFAULT_IGNORABLE

        missed = []
        for low, high in _DEFAULT_IGNORABLE:
            for code_point in {low, (low + high) // 2, high}:
                name = vendor_safe_name("Ann" + chr(code_point))
                if describe_name_problem(name):
                    missed.append(f"U+{code_point:04X}")
        self.assertEqual(missed, [], f"still refused: {missed[:10]}")

    def test_a_tab_still_separates_two_forenames(self):
        self.assertEqual(vendor_safe_name("Ann\tMarie"), "Ann Marie")

    def test_ordinary_names_are_untouched(self):
        for name in ("O'Brien", "Mary-Anne", "Ann Marie", "Jose"):
            with self.subTest(name=name):
                self.assertEqual(vendor_safe_name(name), name)


class TheWordDecidesTheCaseTests(SimpleTestCase):
    """Second round of review on EXSTNGIMPL-376.

    The expansion's case was taken from the NEXT character, which fails at the
    end of a word and cannot see the word at all:

        ÞÓR -> ThOR      thorn was hard-coded "Th"
        BJÆ  -> BJAe     nothing followed Æ, so it was title-cased
    """

    CASES = [
        ("ÞÓR", "THOR"), ("Þór", "Thor"), ("þór", "thor"),
        ("BJÆ", "BJAE"), ("BJÆRG", "BJAERG"),
        ("Ægir", "Aegir"), ("ÆGIR", "AEGIR"),
        ("ŒUF", "OEUF"), ("Œuf", "Oeuf"),
        ("STRAUß", "STRAUSS"), ("Strauß", "Strauss"),
        ("ŁUKASZ", "LUKASZ"), ("Łukasz", "Lukasz"),
    ]

    def test_the_expansion_matches_the_word_it_sits_in(self):
        for given, expected in self.CASES:
            with self.subTest(name=given):
                self.assertEqual(vendor_safe_name(given), expected)

    def test_each_part_of_a_hyphenated_name_is_judged_separately(self):
        self.assertEqual(vendor_safe_name("MARY-ÆNNE"), "MARY-AENNE")
        self.assertEqual(vendor_safe_name("Mary-Ænne"), "Mary-Aenne")

    def test_a_single_letter_word_follows_its_own_case(self):
        self.assertEqual(vendor_safe_name("Ð"), "D")
        self.assertEqual(vendor_safe_name("ð"), "d")

    def test_everything_still_satisfies_the_vendor_rule(self):
        for given, _ in self.CASES:
            with self.subTest(name=given):
                self.assertIsNone(describe_name_problem(vendor_safe_name(given)))


class AJoinedStringKeepsEveryErrorTests(SimpleTestCase):
    """Second round of review on EXSTNGIMPL-376.

    The list path was fixed last round; the string path was not. A caller that
    joined first got the whole string replaced by the name message, so every
    other error in it vanished -- the same defect, one branch over.
    """

    def test_a_name_complaint_does_not_swallow_the_rest_of_the_string(self):
        out = readable_vendor_error(
            "First name contains illegal characters. Requires regex; SSN is required"
        )
        self.assertIn("SSN is required", out)
        self.assertNotIn("regex", out.lower())

    def test_the_field_named_is_the_one_that_was_refused(self):
        out = readable_vendor_error(
            "First name is required; Last name contains illegal characters. Requires regex"
        )
        self.assertIn("First name is required", out)
        self.assertIn("Last name was refused", out)
        self.assertNotIn("First name was refused", out)

    def test_an_unrelated_string_is_returned_unchanged(self):
        for message in ("SSN is required", "Consent date must include an offset"):
            with self.subTest(message=message):
                self.assertEqual(readable_vendor_error(message), message)


class SymbolsAreRefusedNotTurnedIntoLettersTests(SimpleTestCase):
    """Third round of review on EXSTNGIMPL-376.

    Compatibility decomposition is what folds fullwidth letters and the fi
    ligature, both of which a name wants. Applied to everything it also folds
    symbols into letters, so "Ann™" reached the vendor as "AnnTM" and was
    accepted -- the module inventing letters out of a symbol, which is exactly
    what vendor_safe_name says it will not do.
    """

    SYMBOLS = ["™", "℠", "℡", "©", "½", "①"]

    def test_a_symbol_survives_and_the_name_is_refused(self):
        for symbol in self.SYMBOLS:
            with self.subTest(codepoint=f"U+{ord(symbol):04X}"):
                safe = vendor_safe_name("Ann" + symbol)
                self.assertIsNotNone(
                    describe_name_problem(safe),
                    f"{symbol!r} was folded into something the vendor accepts",
                )

    def test_the_message_names_the_symbol_rather_than_a_letter(self):
        message = describe_name_problem(vendor_safe_name("Ann™"))
        self.assertIn("™", message)
        self.assertNotIn("TM", message)

    def test_letters_are_still_folded(self):
        """The reason compatibility folding is here at all."""
        self.assertEqual(vendor_safe_name("Ａnn"), "Ann")      # fullwidth A
        self.assertEqual(vendor_safe_name("Anﬁe"), "Anfie")   # fi ligature
        self.assertEqual(vendor_safe_name("José"), "Jose")
        self.assertEqual(vendor_safe_name("Nguyễn"), "Nguyen")


class ALocalRefusalIsNotAVendorTransactionTests(SimpleTestCase):
    """Third round of review on EXSTNGIMPL-376.

    prefi_prequalifications is, by its own docstring, "the audit record
    proving permissible purpose", and append-only. The view files every
    PreFiError in it as a "Failure" row. Checking the name BEFORE the request
    -- which is what this ticket added -- therefore made a pull that never
    left this server indistinguishable from one the vendor rejected.
    """

    BASE = {
        "email": "rep-test@example.com",
        "phone": "5125550100",
        "consent_ip": "203.0.113.4",
        "consent_date": "2026-10-01T10:00:00-05:00",
    }

    def test_the_local_check_raises_its_own_error_type(self):
        from sales_app.utils.prefi.errors import PreFiNameError

        with patch.object(client.requests, "post") as posted:
            with self.assertRaises(PreFiNameError):
                client.prequalify(
                    first_name="PORFIRIO/TUBENS", last_name="Smith", **self.BASE
                )
        posted.assert_not_called()

    def test_it_is_still_a_prefi_error_for_anything_catching_the_base(self):
        """Narrowing the type must not let a refusal escape an existing
        handler and 500 the page."""
        from sales_app.utils.prefi.errors import PreFiError

        with patch.object(client.requests, "post"):
            with self.assertRaises(PreFiError):
                client.prequalify(first_name="", last_name="Smith", **self.BASE)

    def test_a_vendor_refusal_keeps_the_plain_error_type(self):
        """Only the local check is special. A refusal that came back from the
        vendor IS a transaction and must still be recorded as one."""
        from sales_app.utils.prefi.errors import PreFiNameError

        class _Resp:
            status_code = 200

            def json(self):
                return {"Status": "Failure", "Errors": ["SSN is required"]}

            def raise_for_status(self):
                return None

        with patch.object(client.requests, "post", lambda url, **kw: _Resp()):
            with self.assertRaises(client.PreFiError) as caught:
                client.prequalify(first_name="Ann", last_name="Smith", **self.BASE)
        self.assertNotIsInstance(caught.exception, PreFiNameError)

    def test_both_views_catch_it_before_the_general_case(self):
        """Order matters: PreFiNameError IS a PreFiError, so a handler for the
        base class placed first would file it as a vendor failure anyway.

        Asserted on the exception hierarchy rather than on handler order in
        the source -- the row-count test in
        test_prefi_audit_trail.py is what proves the behaviour."""
        from sales_app.utils.prefi.errors import PreFiError, PreFiNameError

        self.assertTrue(issubclass(PreFiNameError, PreFiError))
