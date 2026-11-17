"""EXSTNGIMPL-340: "Collections, Judgements and Liens" as a debt type.

The acceptance criteria are behavioural -- it counts toward the totals and the
calculations "exactly like the existing types, nothing special-cases it out" --
so these tests assert equivalence with `installment` rather than checking
specific numbers. If someone later gives collections its own carve-out, the
equivalence tests are the ones that fail.
"""

from datetime import date
from decimal import Decimal

import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import Users, FinancialStatus, SoftPullEntry
from sales_app.completeness.selection import latest_financial_status
from sales_app.utils.household import CATEGORY_ORDER
from sales_app.views import (
    collections_split_for_detail_page,
    calculate_soft_pull_totals,
    get_soft_pull_unchecked_totals,
    update_financial_status_from_soft_pull,
)

BAL = Decimal("2400.00")
PAY = Decimal("75.00")


# sales_app.settings sets SECURE_SSL_REDIRECT, so the test client's request
# 301s to https:// before the view runs and the rendered page comes back
# empty. Every other endpoint test in this suite declares the override.
@override_settings(SECURE_SSL_REDIRECT=False)
class CollectionsCategoryTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(first_name="Coll", last_name="Tester")
        # financial_status is managed=False, so the model declares no defaults
        # for columns the table marks NOT NULL. created_at and
        # new_term_with_goodloan both have to be passed, and the money fields
        # start at zero so a preserved value is unambiguously the one a test set.
        self.fs = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=180,
            all_balances=Decimal("0"),
            current_balances=Decimal("0"),
            non_mortgage_heloc_balances=Decimal("0"),
            monthly_payment=Decimal("0"),
            installment_debt=Decimal("0"),
            installment_total_monthly_payment=Decimal("0"),
            installment_max_payment=Decimal("0"),
            resolving_debt=Decimal("0"),
            resolving_debt_monthly_payment=Decimal("0"),
        )

    def _entry(self, category, bal=BAL, pay=PAY, included=True):
        return SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=self.fs.financial_status_id,
            category=category,
            balance_amount=bal,
            payment_amount=pay,
            flag_for_including=included,
        )

    def _totals(self):
        return calculate_soft_pull_totals(
            SoftPullEntry.objects.filter(user_id=self.user.user_id)
        )

    # --- the category exists and is storable -------------------------------

    def test_the_category_is_offered(self):
        self.assertIn(
            ("collections", "Collections, Judgements and Liens"),
            SoftPullEntry.Category.choices,
        )

    def test_a_collections_row_can_be_stored(self):
        """Fails against the un-widened CHECK constraint, which is the point:
        migration 0033 has to drop and rebuild it, not just AlterField."""
        entry = self._entry(SoftPullEntry.Category.COLLECTIONS)
        entry.refresh_from_db()
        self.assertEqual(entry.category, "collections")

    def test_a_collections_row_can_be_edited_and_deleted(self):
        entry = self._entry(SoftPullEntry.Category.COLLECTIONS)
        entry.balance_amount = Decimal("1800.00")
        entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.balance_amount, Decimal("1800.00"))

        entry.delete()
        self.assertEqual(self._totals()["installment_debt"], 0)

    # --- it counts, and counts identically to installment ------------------

    def test_it_reaches_the_installment_fields(self):
        self._entry(SoftPullEntry.Category.COLLECTIONS)
        totals = self._totals()

        self.assertEqual(totals["installment_debt"], BAL)
        self.assertEqual(totals["installment_total_monthly_payment"], PAY)
        self.assertEqual(totals["installment_max_payment"], PAY)

    def test_it_reaches_the_consolidation_totals(self):
        self._entry(SoftPullEntry.Category.COLLECTIONS)
        totals = self._totals()

        self.assertEqual(totals["all_balances"], BAL)
        self.assertEqual(totals["monthly_payment"], PAY)
        self.assertEqual(totals["current_balances"], BAL)
        self.assertEqual(totals["non_mortgage_heloc_balances"], BAL)

    def test_it_is_indistinguishable_from_installment_in_the_totals(self):
        """The ticket's "nothing special-cases it out", asserted directly."""
        self._entry(SoftPullEntry.Category.COLLECTIONS)
        as_collections = self._totals()

        SoftPullEntry.objects.filter(user_id=self.user.user_id).delete()
        self._entry(SoftPullEntry.Category.INSTALLMENT)
        as_installment = self._totals()

        self.assertEqual(as_collections, as_installment)

    def test_collections_and_installment_sum_together(self):
        self._entry(
            SoftPullEntry.Category.INSTALLMENT, bal=Decimal("1000"), pay=Decimal("40")
        )
        self._entry(
            SoftPullEntry.Category.COLLECTIONS, bal=Decimal("500"), pay=Decimal("90")
        )
        totals = self._totals()

        self.assertEqual(totals["installment_debt"], Decimal("1500"))
        self.assertEqual(totals["installment_total_monthly_payment"], Decimal("130"))
        # max_payment is a max, not a sum -- the collections row wins here.
        self.assertEqual(totals["installment_max_payment"], Decimal("90"))

    def test_an_unticked_row_is_excluded_like_any_other_category(self):
        self._entry(SoftPullEntry.Category.COLLECTIONS, included=False)
        totals = self._totals()

        self.assertEqual(totals["installment_debt"], 0)
        self.assertEqual(totals["all_balances"], 0)

    def test_an_unticked_row_still_reaches_the_book_current_state(self):
        """get_soft_pull_unchecked_totals feeds the book's included+excluded
        figures. A collections row missing here shows on the soft-pull page and
        vanishes from the book."""
        self._entry(SoftPullEntry.Category.COLLECTIONS, included=False)
        unchecked = get_soft_pull_unchecked_totals(
            self.user.user_id, self.fs.financial_status_id
        )

        self.assertEqual(unchecked["installment_debt"], BAL)
        self.assertEqual(unchecked["installment_total_monthly_payment"], PAY)

    # --- it survives the write path ----------------------------------------

    def test_it_writes_through_to_financial_status(self):
        self._entry(SoftPullEntry.Category.COLLECTIONS)
        ok, _ = update_financial_status_from_soft_pull(
            self.user.user_id,
            self.fs.financial_status_id,
            touched_categories={"collections"},
        )
        self.fs.refresh_from_db()

        self.assertTrue(ok)
        self.assertEqual(self.fs.installment_debt, BAL)

    def test_touching_only_collections_does_not_wipe_it(self):
        """The regression the grouped _preserve_absent guard exists for.

        With collections folded into the installment fields but preserved under
        "installment" alone, a save that touched only collections on a client
        with no installment rows restored the stored installment_debt over the
        top -- discarding the collections the rep had just entered.
        """
        self.fs.installment_debt = Decimal("9999.00")
        self.fs.save()

        self._entry(SoftPullEntry.Category.COLLECTIONS)
        update_financial_status_from_soft_pull(
            self.user.user_id,
            self.fs.financial_status_id,
            touched_categories={"collections"},
        )
        self.fs.refresh_from_db()

        self.assertEqual(self.fs.installment_debt, BAL)

    def test_an_untouched_group_with_no_rows_still_preserves(self):
        """The guard must not over-correct: with neither installment nor
        collections touched or present, the stored value still wins."""
        self.fs.installment_debt = Decimal("9999.00")
        self.fs.save()

        self._entry(SoftPullEntry.Category.REVOLVING)
        update_financial_status_from_soft_pull(
            self.user.user_id,
            self.fs.financial_status_id,
            touched_categories={"revolving"},
        )
        self.fs.refresh_from_db()

        self.assertEqual(self.fs.installment_debt, Decimal("9999.00"))

    # --- ordering -----------------------------------------------------------

    def test_it_has_a_place_in_the_household_ordering(self):
        self.assertIn("collections", CATEGORY_ORDER)
        # LAST, not beside installment. It shares installment's
        # FinancialStatus fields but is shown as its own thing, and the
        # follow-up ask on EXSTNGIMPL-340 was to put the category at the end.
        self.assertEqual(CATEGORY_ORDER[-1], "collections")

    def test_the_soft_pull_page_shows_it_last(self):
        """The accordion order a rep actually reads.

        Asserted on the template because the order is markup, not data: the
        seven sections are hand-written divs, so nothing in Python can be
        wrong about this and nothing in Python would catch it moving. The ask
        was "at the end right under student loans", and on this page those are
        the same position -- Student was the last section before Collections
        went below it.
        """
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        order = re.findall(r'id="accordion([A-Z]\w*)"', source)
        self.assertEqual(
            order,
            [
                "Mortgage",
                "HelocSecond",
                "Installment",
                "Revolving",
                "Auto",
                "Student",
                "Collections",
            ],
        )

    def test_the_summary_table_has_a_row_for_it(self):
        """Every category has a row in TOTAL FOR A HOUSEHOLD. Collections had none.

        Total Non-Mortgage already included collections, so for any client
        carrying one the listed rows summed to LESS than the total printed
        directly beneath them, by exactly the collections balance.

        Read off the template because these rows are static markup fed by
        context values; the arithmetic itself is asserted below against real
        rows.
        """
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        rows = re.findall(r'<p class="mb-0[^"]*">(Total [^<]+)</p>', source)
        self.assertIn("Total Collections", rows)
        # Directly under Student, matching the accordion order.
        self.assertEqual(rows[rows.index("Total Student") + 1], "Total Collections")

    def test_the_live_recalculation_knows_about_it(self):
        """The JS totals path treats collections like every other category.

        Four things, all of which the other categories have: a bucket in the
        totals object, a place in the non-mortgage sum, its accordion total
        row refreshed, and a cell in the summary table.
        """
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        self.assertIn("collections: { balance: 0, payment: 0 }", source)
        self.assertIn("totals.collections.balance", source)
        self.assertIn(
            "updateAccordionTotalRow('collections', totals.collections)", source
        )
        self.assertIn("findTableCell('Total Collections')", source)

    def test_the_category_picker_lists_it_last_too(self):
        """Both category dropdowns, so the picker matches the sections.

        There are two: one built in a JS template literal for the add row, one
        built element-by-element for the edit row. They had Collections second,
        where the accordion used to be. Order in both is presentational -- the
        selected option is matched by value, never by index -- but a picker
        that disagrees with the page it sits on is its own small confusion.
        """
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()

        literal = re.findall(r'<option value="([^"]+)" \$\{', source)
        self.assertEqual(literal[-1], "Collections", literal)

        built = re.search(r"const weightOptions = \[([^\]]+)\]", source).group(1)
        self.assertTrue(built.rstrip().rstrip(",").endswith("'Collections'"), built)


# sales_app.settings sets SECURE_SSL_REDIRECT, so the test client's request
# 301s to https:// before the view runs and the rendered page comes back
# empty. Every other endpoint test in this suite declares the override.
@override_settings(SECURE_SSL_REDIRECT=False)
class SummaryTableAddsUpTests(TestCase):
    """The TOTAL FOR A HOUSEHOLD rows must reach the total printed beneath them.

    EXSTNGIMPL-340 follow-up. Every category had a row there except
    collections, while Total Non-Mortgage already included it -- so for any
    client carrying a collection the visible rows summed to LESS than the
    total directly below them, by exactly that balance.

    Goes through the real view rather than re-deriving the grouping, because
    the grouping IS what was wrong: a test that recomputed the sums itself
    would have agreed with the page and still missed this.

    Login scaffolding copied from test_household_soft_pull: without the DEBUG
    patch, a confirmed TOTP device and the devices_for_user patch, the GET is
    a 302 and every assertion below passes vacuously.
    """

    databases = ["default", "for_auth"]

    AMOUNTS = {
        "installment": ("1000.00", "50.00"),
        "revolving": ("2000.00", "60.00"),
        "auto_loan": ("3000.00", "70.00"),
        "student_loan": ("4000.00", "80.00"),
        "collections": ("5000.00", "90.00"),
    }

    def setUp(self):
        self.user = Users.objects.create(first_name="Sum", last_name="Tester")
        self.fs = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=180,
        )
        for category, (balance, payment) in self.AMOUNTS.items():
            SoftPullEntry.objects.create(
                user_id=self.user.user_id,
                user_fin_id=self.fs.financial_status_id,
                category=category,
                balance_amount=Decimal(balance),
                payment_amount=Decimal(payment),
                flag_for_including=True,
            )

        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(
            username="collrep", password="pw12345!"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

        # Opening the soft-pull page pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

    def _context(self):
        response = self.client.get(f"/user/{self.user.user_id}/soft_pull/")
        self.assertEqual(response.status_code, 200)
        return response.context

    # The context key stems, in the order the summary table lists them.
    ROWS = ("installment", "revolving", "auto", "student", "collections")

    def test_the_balance_rows_reach_the_non_mortgage_total(self):
        context = self._context()
        rows = sum(context[f"{name}_balance_total"] for name in self.ROWS)
        self.assertEqual(rows, context["non_mortgage_balance_total"])
        self.assertEqual(rows, Decimal("15000.00"))

    def test_the_payment_rows_reach_the_non_mortgage_total(self):
        context = self._context()
        rows = sum(context[f"{name}_payment_total"] for name in self.ROWS)
        self.assertEqual(rows, context["non_mortgage_payment_total"])
        self.assertEqual(rows, Decimal("350.00"))

    def test_collections_is_its_own_figure_not_folded_into_installment(self):
        # financial_status.installment_debt DOES include collections -- that
        # folding exists because the table cannot take a new column. The page
        # is the other way round: the rep sees the two apart.
        context = self._context()
        self.assertEqual(context["installment_balance_total"], Decimal("1000.00"))
        self.assertEqual(context["collections_balance_total"], Decimal("5000.00"))

    def test_the_rendered_page_prints_both_figures(self):
        html = self.client.get(f"/user/{self.user.user_id}/soft_pull/").content.decode()
        self.assertIn("Total Collections", html)
        self.assertIn("$5,000", html)


# sales_app.settings sets SECURE_SSL_REDIRECT, so the test client's request
# 301s to https:// before the view runs and the rendered page comes back
# empty. Every other endpoint test in this suite declares the override.
@override_settings(SECURE_SSL_REDIRECT=False)
class DetailPageInSyncTests(TestCase):
    """Financial Details on the profile shows the same categories as soft pull.

    EXSTNGIMPL-340 follow-up. The two tables are kept in step by feeding both
    from the same numbers -- that is the existing arrangement for Installment,
    Revolving, Auto and Student, and collections now joins it.

    The reason it needed a helper rather than a template line: the profile
    reads financialData.installmentDebtWoStudentDebt, which IS installment
    plus collections, because financial_status cannot take a new column. Add a
    Collections row without netting it out of the Installment row and the two
    would double-count against Total Non-Mortgage, which is built from that
    same combined figure.

    So the invariant these tests protect is not "collections appears" -- it is
    "collections appears AND the pair still sums to what the table used to
    show".
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(first_name="Sync", last_name="Tester")
        self.fs = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=180,
        )

    def _split(self, stored_balance="8000.00", stored_payment="300.00"):
        return collections_split_for_detail_page(
            self.fs, stored_balance, stored_payment
        )

    def _collection(self, balance="5000.00", payment="90.00", included=True):
        return SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=self.fs.financial_status_id,
            category="collections",
            balance_amount=Decimal(balance),
            payment_amount=Decimal(payment),
            flag_for_including=included,
        )

    def test_no_collections_leaves_the_table_exactly_as_it_was(self):
        # The overwhelmingly common case today, and the one that must not move.
        self.assertEqual(
            self._split(),
            (Decimal("8000.00"), Decimal("0"), Decimal("300.00"), Decimal("0")),
        )

    def test_a_collection_is_taken_out_of_the_installment_row(self):
        self._collection()
        inst_bal, coll_bal, inst_pay, coll_pay = self._split()
        self.assertEqual(coll_bal, Decimal("5000.00"))
        self.assertEqual(inst_bal, Decimal("3000.00"))
        self.assertEqual(coll_pay, Decimal("90.00"))
        self.assertEqual(inst_pay, Decimal("210.00"))

    def test_the_two_rows_always_sum_back_to_the_stored_figure(self):
        # The whole safety property: whatever the split, Total Non-Mortgage
        # below is unaffected, because it is built from the combined figure.
        for balance, payment in (
            ("5000.00", "90.00"),
            ("0.01", "0.00"),
            ("7999.99", "299.99"),
        ):
            with self.subTest(balance=balance):
                SoftPullEntry.objects.filter(user_id=self.user.user_id).delete()
                self._collection(balance, payment)
                inst_bal, coll_bal, inst_pay, coll_pay = self._split()
                self.assertEqual(inst_bal + coll_bal, Decimal("8000.00"))
                self.assertEqual(inst_pay + coll_pay, Decimal("300.00"))

    def test_an_excluded_collection_does_not_move_anything(self):
        # Matches the soft-pull page, which only totals ticked rows.
        self._collection(included=False)
        self.assertEqual(self._split()[1], Decimal("0"))
        self.assertEqual(self._split()[0], Decimal("8000.00"))

    def test_a_stale_stored_figure_clamps_instead_of_going_negative(self):
        # financial_status can lag its rows. A negative installment balance
        # on the profile would be worse than an understated one.
        self._collection("9999.00", "500.00")
        inst_bal, coll_bal, inst_pay, coll_pay = self._split()
        self.assertEqual(inst_bal, Decimal("0"))
        self.assertEqual(inst_pay, Decimal("0"))
        self.assertEqual(coll_bal, Decimal("9999.00"))

    def test_a_missing_stored_figure_is_zero_not_a_crash(self):
        for stored in (None, ""):
            with self.subTest(stored=stored):
                self.assertEqual(
                    collections_split_for_detail_page(self.fs, stored, stored),
                    (Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")),
                )

    def test_float_input_does_not_drift(self):
        # financialData numbers arrive as floats; Decimal(str(...)) keeps the
        # two rows landing exactly on the total rather than a cent away.
        self._collection("0.10", "0.10")
        inst_bal, coll_bal, inst_pay, coll_pay = collections_split_for_detail_page(
            self.fs, 0.30, 0.30
        )
        self.assertEqual(inst_bal + coll_bal, Decimal("0.30"))
        self.assertEqual(inst_pay + coll_pay, Decimal("0.30"))

    def _production_shape(self):
        """The 3,271-client shape, built in the order production built it.

        Entries hang off the OLDEST row -- three writers put them there, see
        _soft_pull_entries_for -- while get_user_financial_data renders the
        NEWEST. The two are different rows, and that gap is the bug.

        Order matters here and the first version of this test got it wrong:
        creating the extra row second gave it the HIGHER id, so the lowest-id
        row and the rendered row were the same object and the buggy and fixed
        code agreed. self.fs is created first in setUp, so it is the lowest
        id; the row returned here is created second and dated later, which is
        what makes it the rendered one.
        """
        newest = FinancialStatus.objects.create(
            user=self.user,
            level=1,
            created_at=date.today(),
            new_term_with_goodloan=180,
        )
        self.assertGreater(newest.financial_status_id, self.fs.financial_status_id)
        self.assertEqual(latest_financial_status(self.user), newest)
        return newest

    def test_a_collection_on_another_financial_status_row_is_not_netted_out(self):
        """The defect this helper was rewritten for.

        A stored installment figure is written by
        update_financial_status_from_soft_pull from exactly the entries
        carrying that row's user_fin_id. Entries on a DIFFERENT row were never
        rolled into it, so subtracting them attributes money the row never
        held.

        The first version read _soft_pull_entries_for, which pins to the
        LOWEST financial_status_id, against a figure from the NEWEST row.
        """
        self._collection("5000.00", "90.00")  # on self.fs, the lowest id
        newest = self._production_shape()  # rendered, carries no entries

        self.assertEqual(
            collections_split_for_detail_page(newest, "8000.00", "300.00"),
            (Decimal("8000.00"), Decimal("0"), Decimal("300.00"), Decimal("0")),
        )

    def test_only_the_rows_own_collections_are_netted_out(self):
        """Two revisions, each with a collection. Only the rendered row's counts."""
        self._collection("1111.00", "11.00")  # on the old row
        newest = self._production_shape()
        SoftPullEntry.objects.create(
            user_id=self.user.user_id,
            user_fin_id=newest.financial_status_id,
            category="collections",
            balance_amount=Decimal("5000.00"),
            payment_amount=Decimal("90.00"),
            flag_for_including=True,
        )
        inst_bal, coll_bal, inst_pay, coll_pay = collections_split_for_detail_page(
            newest, "8000.00", "300.00"
        )
        self.assertEqual(coll_bal, Decimal("5000.00"))
        self.assertEqual(inst_bal, Decimal("3000.00"))
        self.assertEqual(coll_pay, Decimal("90.00"))

    def test_no_financial_status_row_splits_to_nothing(self):
        self.assertEqual(
            collections_split_for_detail_page(None, "8000.00", "300.00"),
            (Decimal("8000.00"), Decimal("0"), Decimal("300.00"), Decimal("0")),
        )

    def test_the_helper_takes_the_row_not_a_user_id(self):
        """Passing a user_id would silently filter on the wrong column.

        A bare int has no .financial_status_id, so this fails loudly rather
        than quietly splitting against nothing -- worth pinning, because the
        signature changed and the old call site read naturally.
        """
        with self.assertRaises(AttributeError):
            collections_split_for_detail_page(self.user.user_id, "8000.00", "300.00")

    def test_the_profile_template_has_the_row(self):
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "user_detail.html").read_text()
        rows = re.findall(r"<td[^>]*>(Total [^<]+)</td>", source)
        self.assertIn("Total Collections", rows)
        # Under Student, the order the soft-pull page uses.
        self.assertEqual(
            rows[rows.index("Total Student Loans") + 1], "Total Collections"
        )

    def test_the_installment_row_reads_the_net_figure(self):
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "user_detail.html").read_text()
        self.assertIn("installment_balance_display", source)
        # The raw stored field must no longer be printed in that cell, or the
        # netting is bypassed and the double-count is back.
        self.assertNotIn(
            "${{ calculated_data.financialData.installmentDebtWoStudentDebt",
            source,
        )
