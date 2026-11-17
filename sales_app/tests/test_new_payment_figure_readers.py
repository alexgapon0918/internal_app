"""EXSTNGIMPL-377 review: the readers that were NOT repointed, and the one
template variable the change introduced.

Two claims came back on this branch:

  1. Only the PDF's "Amount Going Towards Mortgage" row was repointed to
     newMortgagePaymentGoodLoan. pdf_book.html, short_book/current_rate_page,
     rebuttals.html and the mailer/export commands still read
     newTotalPaymentGoodLoan, whose meaning changed under them.

  2. soft_pull.html now depends on is_va_product, which only soft_pull_view
     sets, and an undefined variable is falsy in Django -- so another renderer
     would drop the VA controls silently.

Both premises are accurate. The first conclusion is inverted, and these tests
pin why: every one of those readers compares the figure against the client's
FULL current obligations, so the total is the right figure there and the old
mortgage-only meaning was overstating the saving. The PDF row was the only
site that needed its own key, because it is the only one labelled as mortgage
and sitting beside a separate Consumer Debt row.

The second is a real latent risk rather than a live bug, so it gets a guard.
"""

import ast
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from sales_app.services import UserFinancialStatus
from sales_app.tests.test_dscr_mortgage import (
    _dscr_client_data,
    _mock_user_financial_status_db_dependencies,
)

REPO = Path(settings.BASE_DIR)

# The readers left on newTotalPaymentGoodLoan, and what each sets the figure
# beside. Every one is a whole-obligations comparison.
TOTAL_SIDE_READERS = (
    "templates/pdf_book.html",
    "templates/partials/short_book/current_rate_page.html",
    "templates/rebuttals.html",
    "sales_app/management/commands/run_mailer_clients.py",
    "sales_app/management/commands/export_users_from_phones.py",
)


class TheUntouchedReadersWantTheTotal(SimpleTestCase):
    def setUp(self):
        with _mock_user_financial_status_db_dependencies():
            self.calc = UserFinancialStatus(_dscr_client_data()).to_dict()[
                "calculatedData"
            ]
        self.assertGreater(
            self.calc["leftoverPayment"], 0, "fixture must carry a leftover"
        )

    def test_the_old_meaning_overstated_the_saving_by_the_leftover(self):
        """Why leaving these readers alone was right. Each prints the figure
        against the client's whole current outlay, so a mortgage-only number
        on the new side flatters the offer by exactly the debt that survives
        the refinance -- $564 on this fixture."""
        current = self.calc["totalMonthlyPayment"]
        honest = current - self.calc["newTotalPaymentGoodLoan"]
        old = current - self.calc["newMortgagePaymentGoodLoan"]

        self.assertAlmostEqual(old - honest, self.calc["leftoverPayment"], places=2)
        self.assertGreater(old, honest, "the old meaning was the flattering one")

    def test_the_total_side_is_a_like_for_like_pair(self):
        """totalMonthlyPayment is current mortgage + every non-mortgage
        payment; newTotalPaymentGoodLoan is the new mortgage + whatever debt
        the loan could not absorb. Both sides are whole obligations, which is
        what makes the subtraction these readers print meaningful."""
        self.assertAlmostEqual(
            self.calc["newTotalPaymentGoodLoan"],
            self.calc["newMortgagePaymentGoodLoan"]
            + max(self.calc["leftoverPayment"], 0),
            places=2,
        )

    def test_the_mailer_and_export_subtract_two_totals(self):
        """Both commands pair totalMonthlyPayment with newTotalPaymentGoodLoan.
        If either is ever repointed at the mortgage-only key, the pair stops
        being like-for-like and the mailer quotes a saving that is too big."""
        for rel in TOTAL_SIDE_READERS[-2:]:
            body = (REPO / rel).read_text(encoding="utf-8")
            # newTotalMonthlyPayment is newTotalPaymentGoodLoan plus the
            # unticked accounts totalMonthlyPayment counts: the same pairing.
            self.assertTrue(
                "newTotalPaymentGoodLoan" in body or "newTotalMonthlyPayment" in body,
                rel,
            )
            self.assertIn("totalMonthlyPayment", body, rel)
            self.assertNotIn("newMortgagePaymentGoodLoan", body, rel)

    def test_only_the_mortgage_labelled_row_uses_the_mortgage_key(self):
        """newMortgagePaymentGoodLoan exists for one row. If it spreads to a
        reader that prints a whole-obligations comparison, that reader starts
        overstating the saving again."""
        users = [
            p.relative_to(REPO).as_posix()
            for p in list(REPO.glob("templates/**/*.html"))
            + list((REPO / "sales_app").rglob("*.py"))
            if "newMortgagePaymentGoodLoan" in p.read_text(encoding="utf-8")
            and "/tests/" not in p.relative_to(REPO).as_posix()
        ]
        self.assertEqual(
            sorted(users),
            # pdf_irrrl.html (ISA-07) sets it against currentHousingPayment,
            # the client's mortgage payment today with escrow: mortgage to
            # mortgage, never against the full current outlay.
            # ssp_figures.py (EXSTNGIMPL-396) prints the mortgage-only key as
            # "GoodLoan payment" and, beside it, everything else in
            # totalLiabilityPayment as "payments on debts this loan doesn't
            # pay off" -- so the client's full current payment is still
            # compared with a whole obligation, split into two lines.
            # figures.py (the display layer) sets it against
            # totalMortgagePayment and currentHousingPayment -- mortgage to
            # mortgage, the same pairs the two templates printed -- and in the
            # IRRRL sheet's mortgage equation.
            [
                "sales_app/figures.py",
                "sales_app/provenance.py",
                "sales_app/services.py",
                # show_the_math.py prints no comparison: it is the Dev group's
                # formula text, naming the key where the engine uses it (the
                # new total and liability payments, the IRRRL mortgage change).
                "sales_app/show_the_math.py",
                "sales_app/ssp_figures.py",
                # surface_parity.py prints nothing: it checks the
                # mortgage-labelled rows other surfaces print against it.
                "sales_app/surface_parity.py",
                # EXSTNGIMPL-290. The IRRRL rate band is a new reader, and a
                # safe one: it prints this against currentHousingPayment
                # (ISA-07), mortgage against mortgage with escrow on both
                # sides. It is in fact the fix for the defect this test
                # guards -- the band used to compare the new mortgage payment
                # against totalMonthlyPayment, which carries consumer debt.
                "templates/partials/second_letter/irrrl_rate_reduction.html",
                "templates/pdf.component.html",
                "templates/pdf_irrrl.html",
                # Page 4's IRRRL steps panel prints it standalone -- "your new
                # monthly payment would be X" -- not against anything. The one
                # totalMonthlyPayment in that file is VA page-3 copy in a
                # different branch, so the two never meet.
                "templates/second_letter.html",
            ],
            "a new reader picked up the mortgage-only key -- confirm it is not "
            "printing it against the client's full current payment",
        )

    def test_the_irrrl_band_pairs_it_with_the_mortgage_only_current_figure(self):
        """The allowlist entry above is only safe while this holds.

        Listing a file as an approved reader proves nothing on its own; what
        matters is what it prints the figure against. The band must compare
        mortgage to mortgage, never against totalMonthlyPayment.
        """
        rel = "templates/partials/second_letter/irrrl_rate_reduction.html"
        body = (REPO / rel).read_text(encoding="utf-8")
        self.assertIn("newMortgagePaymentGoodLoan", body)
        self.assertIn("currentHousingPayment", body)
        self.assertNotIn("totalMonthlyPayment", body)


class SoftPullVaFlagIsAlwaysSupplied(SimpleTestCase):
    """Claim 2. No second renderer exists today, so this is not a live bug --
    but an undefined variable is falsy in Django, so if one is ever added the
    VA funding-fee controls vanish with no error. This names the renderer that
    forgot."""

    def _renderers_of(self, template):
        found = set()
        for path in (REPO / "sales_app").rglob("*.py"):
            if "/tests/" in path.relative_to(REPO).as_posix():
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.FunctionDef):
                    continue
                for call in ast.walk(node):
                    if (
                        isinstance(call, ast.Call)
                        and getattr(call.func, "id", "") == "render"
                        and any(
                            isinstance(a, ast.Constant) and a.value == template
                            for a in call.args
                        )
                    ):
                        found.add((path.relative_to(REPO).as_posix(), node.name))
        return found

    def test_every_renderer_of_soft_pull_supplies_the_flag(self):
        renderers = self._renderers_of("soft_pull.html")
        self.assertTrue(renderers, "no renderer found -- did render() get wrapped?")

        source = (REPO / "sales_app" / "views.py").read_text(encoding="utf-8")
        for rel, func in sorted(renderers):
            body = self._function_source(source, func)
            self.assertIn(
                "is_va_product",
                body,
                f"{rel}:{func} renders soft_pull.html without setting "
                "is_va_product, so the VA funding-fee controls disappear "
                "silently -- Django treats the missing variable as false",
            )

    def test_the_template_still_gates_on_the_flag(self):
        """The control: if the template stops using is_va_product the guard
        above passes vacuously."""
        body = (REPO / "templates" / "soft_pull.html").read_text(encoding="utf-8")
        self.assertIn("{% if is_va_product %}", body)

    @staticmethod
    def _function_source(source, name):
        match = re.search(rf"^def {re.escape(name)}\(", source, re.M)
        assert match, name
        rest = source[match.start() :]
        nxt = re.search(r"^def ", rest[1:], re.M)
        return rest[: nxt.start() + 1] if nxt else rest
