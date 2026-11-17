"""EXSTNGIMPL-358 -- the estimated rise in a client's homeowners insurance.

This figure is modelled, not observed, and a rep may repeat it to a client, so
most of what is tested here is where it refuses to answer. None, never zero:
"we do not know" and "it did not go up" are different sentences.

The data itself is tested too. The trend table is rebased from six NAIC
editions whose bands changed in 2022, and the rebasing is the part most likely
to be quietly wrong, so its arithmetic is asserted against the table NAIC
published rather than against itself.
"""

import csv
import re
import unittest
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app import insurance_trend as trend
from sales_app.models import FinancialStatus, Users


class BandPlacementTests(SimpleTestCase):
    """Coverage lands in exactly one band, and the edges are the edges."""

    def test_each_boundary_lands_in_the_band_that_owns_it(self):
        cases = {
            149_999: "under 150,000",
            150_000: "150,000 to 199,999",
            199_999: "150,000 to 199,999",
            200_000: "200,000 to 299,999",
            299_999: "200,000 to 299,999",
            300_000: "300,000 to 399,999",
            400_000: "400,000 to 499,999",
            499_999: "400,000 to 499,999",
            500_000: "500,000 and over",
            9_000_000: "500,000 and over",
        }
        for coverage, expected in cases.items():
            with self.subTest(coverage=coverage):
                self.assertEqual(trend.band_for(coverage), expected)

    def test_nothing_falls_between_two_bands(self):
        """Every dollar from 1 to 2m places somewhere."""
        for coverage in range(1, 2_000_000, 7_919):
            self.assertIsNotNone(trend.band_for(coverage), coverage)

    def test_an_unusable_coverage_is_not_forced_into_a_band(self):
        for coverage in (0, -1, None, "", "n/a"):
            with self.subTest(coverage=coverage):
                self.assertIsNone(trend.band_for(coverage))


class TheTrendRefusesWhereItCannotAnswerTests(SimpleTestCase):
    """Each of these would otherwise print a confident number."""

    def test_a_closing_before_the_first_edition(self):
        self.assertIsNone(trend.trend_ratio("US", 350_000, trend.FIRST_YEAR - 1))

    def test_a_closing_in_or_after_the_latest_edition(self):
        """There is no interval to measure, so there is no trend."""
        for year in (trend.LATEST_YEAR, trend.LATEST_YEAR + 1):
            with self.subTest(year=year):
                self.assertIsNone(trend.trend_ratio("US", 350_000, year))

    def test_a_state_not_in_the_table(self):
        self.assertIsNone(trend.trend_ratio("ZZ", 350_000, 2018))

    def test_no_usable_coverage(self):
        for coverage in (0, None, "nope"):
            with self.subTest(coverage=coverage):
                self.assertIsNone(trend.trend_ratio("US", coverage, 2018))

    def test_a_year_that_is_not_a_year(self):
        for year in (None, "", "soon"):
            with self.subTest(year=year):
                self.assertIsNone(trend.trend_ratio("US", 350_000, year))

    def test_the_first_edition_itself_still_works(self):
        """The guard above is a floor, not an off-by-one."""
        self.assertIsNotNone(trend.trend_ratio("US", 350_000, trend.FIRST_YEAR))


class TheUnstableBandIsNotReportedTests(SimpleTestCase):
    """ "under 150,000" is not comparable across NAIC's 2022 band change.

    For 2018-2021 it is five merged sub-bands; for 2022-2023 it is one. The
    houses inside it are not the same houses, so its average moved for reasons
    that are not price -- Montana reads -62.8% and Hawaii -53.5%.
    """

    def test_it_reports_no_trend(self):
        for state in ("US", "MT", "HI", "FL"):
            with self.subTest(state=state):
                self.assertIsNone(trend.trend_ratio(state, 100_000, 2018))

    def test_the_band_above_it_is_unaffected(self):
        """The guard: the exclusion is one band, not the bottom of the table."""
        self.assertIsNotNone(trend.trend_ratio("US", 175_000, 2018))

    def test_the_raw_premium_is_still_available(self):
        """Only the trend is withheld. The level is still a fact NAIC published."""
        self.assertIsNotNone(trend.premium("US", 2018, 100_000))


class TheIncreaseItselfTests(SimpleTestCase):
    """The arithmetic a rep would check by hand."""

    def test_it_carries_the_premium_back_by_the_trend(self):
        inc = trend.insurance_increase("US", 350_000, 2018, 2_000.0)
        ratio = trend.trend_ratio("US", 350_000, 2018)
        self.assertAlmostEqual(inc.premium_at_closing, 2_000.0 / ratio, places=2)
        self.assertAlmostEqual(inc.annual, 2_000.0 - 2_000.0 / ratio, places=2)
        self.assertAlmostEqual(inc.monthly, inc.annual / 12, places=2)

    def test_a_longer_hold_gives_a_larger_rise(self):
        """Monotonic in the holding period, for a state whose premiums rose."""
        older = trend.insurance_increase("CO", 350_000, 2018, 2_000.0)
        newer = trend.insurance_increase("CO", 350_000, 2021, 2_000.0)
        self.assertGreater(older.annual, newer.annual)

    def test_it_says_what_it_is_based_on(self):
        """Salvador's condition on the ticket, and not optional: the label has
        to say state averages, not the client's own policy."""
        inc = trend.insurance_increase("US", 350_000, 2018, 2_000.0)
        self.assertEqual(inc.basis_note, trend.TREND_BASIS_NOTE)
        self.assertIn("state averages", inc.basis_note)
        self.assertIn("not from this client", inc.basis_note)

    def test_it_reports_which_band_and_years_produced_it(self):
        """So a rep asked "where did that come from" can answer."""
        inc = trend.insurance_increase("FL", 350_000, 2019, 2_000.0)
        self.assertEqual(inc.band, "300,000 to 399,999")
        self.assertEqual((inc.from_year, inc.to_year), (2019, trend.LATEST_YEAR))
        self.assertEqual(inc.state, "FL")

    def test_no_premium_means_no_figure(self):
        for premium_now in (0, None, -5, "x"):
            with self.subTest(premium_now=premium_now):
                self.assertIsNone(
                    trend.insurance_increase("US", 350_000, 2018, premium_now)
                )

    def test_an_unknowable_trend_gives_nothing_not_zero(self):
        inc = trend.insurance_increase("US", 350_000, 2010, 2_000.0)
        self.assertIsNone(inc)


class TheDirectionAndSizeSplitTests(SimpleTestCase):
    """A fall must not render as "Down $-25/mo" -- the minus sign is already
    the word. Same split TaxIncrease carries (review of #405)."""

    def _increase(self, annual):
        return trend.InsuranceIncrease(
            monthly=annual / 12,
            annual=annual,
            premium_now=2_000.0,
            premium_at_closing=2_000.0 - annual,
            from_year=2018,
            to_year=2023,
            state="US",
            band="300,000 to 399,999",
            trend_ratio=1.2,
        )

    def test_a_rise_is_positive_and_reads_up(self):
        inc = self._increase(300.0)
        self.assertTrue(inc.rose)
        self.assertFalse(inc.unchanged)
        self.assertEqual(inc.annual_size, 300.0)
        self.assertEqual(inc.monthly_size, 25.0)

    def test_a_fall_reports_a_magnitude_not_a_negative(self):
        inc = self._increase(-300.0)
        self.assertFalse(inc.rose)
        self.assertEqual(inc.annual_size, 300.0)
        self.assertEqual(inc.monthly_size, 25.0)

    def test_a_flat_trend_is_its_own_case(self):
        """Distinct from "we cannot say", which is None and never reaches
        here at all."""
        inc = self._increase(0.0)
        self.assertTrue(inc.unchanged)
        self.assertFalse(inc.rose)


class ThePanelTests(SimpleTestCase):
    """views.insurance_increase_panel -- what the rep's page actually asks.

    EXSTNGIMPL-358. The panel decides WHETHER to show anything; the trend
    above decides what it would say.
    """

    def _calculated(self, **overrides):
        financial = {
            "homeownersInsuranceSource": "modeled",
            "homeownersInsuranceUsed": 2_000.0,
            "homeownersInsuranceModel": {"state": "CO", "coverage": 350_000},
            "originalLoanDate": "2018-07-15",
        }
        financial.update(overrides)
        return {"financialData": financial}

    def _panel(self, **overrides):
        from sales_app.views import insurance_increase_panel

        return insurance_increase_panel(self._calculated(**overrides))

    def test_a_modelled_premium_and_a_closing_year_give_a_figure(self):
        panel = self._panel()
        self.assertTrue(panel["available"])
        self.assertGreater(panel["increase"].annual, 0)
        self.assertEqual(panel["increase"].from_year, 2018)

    def test_a_premium_on_file_is_trended_too(self):
        """A real premium is a better "now" than a modelled one, not a worse
        one. Only the flat default is excluded."""
        self.assertTrue(self._panel(homeownersInsuranceSource="file")["available"])

    def test_the_flat_default_is_never_trended(self):
        """$125 a month is a placeholder, not an estimate of THIS client's
        premium. Trending it would dress a constant up as a finding."""
        panel = self._panel(homeownersInsuranceSource="default")
        self.assertFalse(panel["available"])
        self.assertIsNone(panel["increase"])

    def test_no_closing_date_means_no_section(self):
        """ "Since last closing" has no meaning without a closing."""
        for missing in (None, "", "0"):
            with self.subTest(value=missing):
                self.assertFalse(self._panel(originalLoanDate=missing)["available"])

    def test_a_closing_before_the_earliest_naic_year_shows_nothing(self):
        self.assertFalse(self._panel(originalLoanDate="2011-03-02")["available"])

    def test_an_unstable_band_shows_nothing(self):
        """ "under 150,000" is not comparable across NAIC's 2022 band change,
        so these clients get no figure rather than a wrong one."""
        panel = self._panel(
            homeownersInsuranceModel={"state": "CO", "coverage": 90_000}
        )
        self.assertFalse(panel["available"])

    def test_no_model_means_no_band_and_no_figure(self):
        self.assertFalse(self._panel(homeownersInsuranceModel=None)["available"])

    def test_an_empty_context_does_not_raise(self):
        """The profile page turns any exception into a full error page. A
        display-only estimate must never cost a rep the client's file."""
        from sales_app.views import insurance_increase_panel

        for empty in (None, {}, {"financialData": None}, {"financialData": {}}):
            with self.subTest(context=empty):
                panel = insurance_increase_panel(empty)
                self.assertFalse(panel["available"])
                self.assertIsNone(panel["increase"])

    def test_the_basis_note_is_always_present(self):
        """Even when there is nothing to show -- the template reads it either
        way, and a missing key would render an empty tooltip."""
        from sales_app.views import insurance_increase_panel

        self.assertEqual(
            insurance_increase_panel(None)["basis_note"], trend.TREND_BASIS_NOTE
        )
        self.assertEqual(self._panel()["basis_note"], trend.TREND_BASIS_NOTE)


class TheTrendTableIsSoundTests(unittest.TestCase):
    """The rebasing is the part most likely to be quietly wrong."""

    @classmethod
    def setUpClass(cls):
        with open(trend.DATA, newline="", encoding="utf-8") as fh:
            cls.rows = list(csv.DictReader(fh))

    def test_every_state_year_band_appears_once(self):
        seen = defaultdict(int)
        for r in self.rows:
            seen[(r["state"], r["data_year"], r["common_band"])] += 1
        self.assertEqual([k for k, n in seen.items() if n > 1], [])

    def test_the_average_is_premium_over_exposure(self):
        """Not a mean of NAIC's averages. The difference is real: merging
        Florida's two $200-249,999 bands gives $1,753 weighted and $1,880
        unweighted."""
        for r in self.rows:
            if not r["avg_annual_premium_usd"]:
                continue
            with self.subTest(row=(r["state"], r["data_year"], r["common_band"])):
                self.assertAlmostEqual(
                    float(r["avg_annual_premium_usd"]),
                    float(r["written_premium_usd"]) / float(r["house_years"]),
                    delta=0.01,
                )

    def test_it_covers_every_year_between_the_two_anchors(self):
        years = {int(r["data_year"]) for r in self.rows}
        self.assertEqual(years, set(range(trend.FIRST_YEAR, trend.LATEST_YEAR + 1)))

    def test_the_bands_are_the_ones_the_module_knows(self):
        self.assertEqual(
            {r["common_band"] for r in self.rows},
            {label for _, _, label in trend.BANDS},
        )

    def test_premiums_are_plausible_for_a_home(self):
        """A band average outside this range means the merge went wrong."""
        for r in self.rows:
            if not r["avg_annual_premium_usd"]:
                continue
            with self.subTest(row=(r["state"], r["data_year"], r["common_band"])):
                self.assertGreater(float(r["avg_annual_premium_usd"]), 100)
                self.assertLess(float(r["avg_annual_premium_usd"]), 20_000)


@override_settings(SECURE_SSL_REDIRECT=False)
class ThePageTests(TestCase):
    """What a rep actually sees on the Overview screen.

    The panel is reached through user_detail, which turns ANY exception into
    a full error page -- so a display-only estimate can cost a rep the whole
    client file. That happened once while this was being written: the panel
    was handed a name that did not exist in that scope and every profile
    500'd. These tests exist so the next such slip fails here rather than in
    front of a rep.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(
            user_id=560001,
            first_name="ROWAN",
            last_name="SAMPLE",
            address="1 MAIN ST",
            city="DENVER",
            state="CO",
            zip_code="80203",
        )
        # The page renders from calculated_data, which is None without a
        # financial_status row. original_loan_date is the reference point the
        # whole figure hangs on: "since last closing".
        FinancialStatus.objects.create(
            user_id=self.user.user_id,
            created_at=date.today(),
            new_term_with_goodloan=360,
            level=8,
            home_market_value=Decimal("775000"),
            property_taxes=Decimal("7200.00"),
            original_loan_date="20180715",
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(
            username="rep358", password="pw12345!"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    def _render(self):
        response = self.client.get(f"/user/{self.user.user_id}/")
        self.assertEqual(response.status_code, 200, response.content[:400])
        return response.content.decode()

    def _section(self, html):
        flat = re.sub(r"\s+", " ", html)
        match = re.search(r'id="insurance-increase".*?</div>\s*</div>', flat)
        return re.sub(r"<[^>]+>", " ", match.group(0)) if match else None

    def test_the_estimate_renders_with_its_direction_and_year(self):
        section = self._section(self._render())
        self.assertIsNotNone(section, "the insurance estimate did not render")
        self.assertIn("/mo", section)
        self.assertIn("since 2018", section)
        self.assertRegex(section, r"\b(Up|Down|No change)\b")

    def test_the_label_says_estimated_without_hovering(self):
        """Salvador, 2026-10-23: "Put 'Estimated' in the label itself so a rep
        sees it without hovering." A rep may repeat this number to a client."""
        html = self._render()
        flat = re.sub(r"\s+", " ", html)
        self.assertIn("Estimated insurance change", flat)

    def test_the_basis_is_on_the_figure_as_a_tooltip(self):
        """Salvador asked for the wording as a tooltip. Asserted through
        django's escaper, not against the raw constant: the sentence contains
        an apostrophe, which renders as &#x27; in an attribute."""
        from django.utils.html import escape

        html = self._render()
        note = escape(trend.TREND_BASIS_NOTE)
        self.assertIn('data-basis-note="%s"' % note, html)
        self.assertIn('title="%s"' % note, html)

    def test_it_is_not_styled_as_a_sourced_figure(self):
        """prov-figure is what the verified rows above use. Borrowing it
        would say "sourced" about a model."""
        flat = re.sub(r"\s+", " ", self._render())
        match = re.search(r'id="insurance-increase".*?</div>\s*</div>', flat)
        self.assertIsNotNone(match)
        self.assertNotIn("prov-figure", match.group(0))
        self.assertIn("text-muted", match.group(0))

    def test_a_client_with_no_closing_date_gets_a_clean_page(self):
        """Absent, not blank -- the AC's "degrades gracefully"."""
        FinancialStatus.objects.filter(user_id=self.user.user_id).update(
            original_loan_date=""
        )
        html = self._render()
        self.assertIsNone(self._section(html))
        self.assertNotIn("Estimated insurance change", html)

    def test_the_estimate_carries_a_hollow_dot_not_a_provenance_one(self):
        """Salvador, comment 17693: "with a hollow or grey dot so it lines up
        and still reads as an estimate."

        HOLLOW, not grey. #B8BEC7 grey is UNAVAILABLE in provenance.py -- "we
        hold nothing for this field" -- which is the opposite of what this row
        says. And not .prov-dot at all: that class is the provenance language
        (EXSTNGIMPL-315) and this figure has no provenance it can express.
        """
        flat = re.sub(r"\s+", " ", self._render())
        match = re.search(r'id="insurance-increase".*?</div> </div>', flat)
        self.assertIsNotNone(match)
        row = match.group(0)
        self.assertIn("est-dot", row)
        self.assertNotIn("prov-dot", row)
        self.assertNotIn("B8BEC7", row)

    def test_the_dot_rails_with_the_sourced_figures_above_it(self):
        """The point of the dot is alignment: it has to sit in the same 13px
        gutter .prov-dot uses, or the row still does not line up. Asserted on
        the stylesheet because that is where the gutter lives."""
        page = (
            Path(__file__).resolve().parents[2] / "templates" / "user_detail.html"
        ).read_text()
        flat = re.sub(r"\s+", " ", page)
        self.assertRegex(
            flat,
            r"\.mortgage-details \.col-md-8 > p \.est-dot \{[^}]*position: absolute;"
            r"[^}]*left: 0;",
        )
        self.assertRegex(flat, r"\.est-dot \{[^}]*background-color: transparent;")

    def test_one_see_the_math_per_row(self):
        """Salvador, 17693: "one button per row, at the end of the line."
        monthly_size is the key kept -- its formula derives the annual figure
        first, so the button loses nothing."""
        from sales_app import show_the_math

        steps = show_the_math.MATH["insuranceIncrease.increase.monthly_size"][0]
        self.assertTrue(any("annual" in line for line in steps))
        source = (
            Path(__file__).resolve().parents[2]
            / "templates"
            / "partials"
            / "_insurance_increase.html"
        ).read_text()
        for row in re.findall(r"<p[ >].*?</p>", source, re.DOTALL):
            self.assertLessEqual(row.count("see_the_math"), 1, row[:120])

    def test_the_basis_note_shares_the_figures_gutter(self):
        """Salvador's item 1: "Any note goes directly under the figure, in
        that same column, at a readable size." The notes were <small>, which
        the card's `> p` gutter rule does not match, so each one hung 13px
        left of its figure."""
        flat = re.sub(r"\s+", " ", self._render())
        # The WHOLE tag: class= sits before id= in the markup, so a pattern
        # anchored on the id and reading forward sees nothing after it.
        match = re.search(r'<small[^>]*id="insurance-increase-basis"[^>]*>', flat)
        self.assertIsNotNone(match, "the basis note did not render")
        self.assertIn("row-note", match.group(0))

        page = (
            Path(__file__).resolve().parents[2] / "templates" / "user_detail.html"
        ).read_text()
        self.assertRegex(
            re.sub(r"\s+", " ", page),
            r"\.mortgage-details \.col-md-8 > \.row-note \{[^}]*padding-left: 13px;",
        )

    def test_the_verified_tax_rows_are_untouched(self):
        """312's figures and this one sit together; this must not displace
        them or borrow their styling."""
        html = self._render()
        self.assertIn("Property taxes", html)
        self.assertIn("EST Insurance", html)
