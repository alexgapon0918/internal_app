"""The Clients list's Non-Mortgage column is the engine's figure (ClientListFigures).

The surface parity check found the column wrong for 53 of 722 soft-pull
clients: it was a SQL copy of the engine's balance rule, and under the
one-quote debt rule it also missed the unticked accounts the client page
counts. It is now the engine's nonMortgageBalance, stored on every
financial_status save; sort, filter and display read the stored figure.
"""

import io
from datetime import date
from decimal import Decimal as D
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from sales_app import views
from sales_app.models import ClientListFigures, FinancialStatus, SoftPullEntry, Users

COLUMNS = dict(
    home_market_value=425_000,
    mortgage_overall_balance=212_000,
    mortgage_monthly_payment=2_012,
    mortgage_current_rate=D("7.78"),
    mortgage_term_length=360,
    monthly_payment=6_016,
    current_balances=163_000,
    non_mortgage_heloc_balances=163_000,
    resolving_debt=70_000,
    resolving_debt_monthly_payment=1_500,
    installment_debt=38_000,
    installment_debt_wo_student_loan=38_000,
    installment_total_monthly_payment=1_104,
    auto_loan_total_balance=55_000,
    auto_loan_max_payment=1_400,
    new_term_with_goodloan=360,
    level=3,
)


def _client(name="list"):
    user = Users.objects.create(
        first_name="List", last_name=name, email=f"{name}@example.com", fico=760
    )
    fs = FinancialStatus.objects.create(user=user, created_at=date.today(), **COLUMNS)
    return user, fs


def _unticked(user, fs, balance=55_600, payment=991):
    SoftPullEntry.objects.create(
        user_id=user.user_id,
        user_fin_id=fs.financial_status_id,
        category="revolving",
        balance_amount=balance,
        payment_amount=payment,
        ownership="personal",
        flag_for_including=False,
    )


def _page_balance(user):
    calc = views.get_user_financial_data(user.user_id)["calculated_data"]
    return D(str(calc["calculatedData"]["nonMortgageBalance"]))


def _stored(user):
    return ClientListFigures.objects.get(user_id=user.user_id).non_mortgage_balance


def _sorted(user):
    return (
        Users.objects.filter(pk=user.pk)
        .annotate(nmb=views._sort_nmb_subquery())
        .values_list("nmb", flat=True)[0]
    )


class TheStoredFigureIsThePagesTests(TestCase):
    def test_a_save_stores_the_engine_balance(self):
        user, _fs = _client()
        self.assertEqual(_stored(user), _page_balance(user))
        self.assertEqual(_sorted(user), _stored(user))

    def test_unticked_accounts_are_counted_once_the_row_is_saved(self):
        """The soft-pull save writes the rows, then saves financial_status
        (update_financial_status_from_soft_pull); that save refreshes it."""
        user, fs = _client("unticked")
        ticked_only = _stored(user)
        _unticked(user, fs)
        fs.save()
        self.assertEqual(_stored(user), ticked_only + 55_600)
        self.assertEqual(_stored(user), _page_balance(user))

    def test_the_figure_follows_the_row_the_page_reads(self):
        """Soft-pull saves write to a client's oldest row; the page reads the
        newest. The stored figure is the newest row's."""
        user, old = _client("tworows")
        FinancialStatus.objects.create(
            user=user,
            created_at=date(2030, 1, 1),
            **{
                **COLUMNS,
                "resolving_debt": 10_000,
                "current_balances": 103_000,
                "non_mortgage_heloc_balances": 103_000,
            },
        )
        old.save()
        self.assertEqual(_stored(user), _page_balance(user))

    def test_the_list_row_prints_it(self):
        user, fs = _client("row")
        _unticked(user, fs)
        fs.save()
        page = type("Page", (), {"object_list": [user]})()
        request = type("Req", (), {"GET": {"sort": "high_non_mortgage"}})()
        with patch.object(
            views, "_get_active_sorts", return_value=["high_non_mortgage"]
        ):
            views._ensure_page_sort_annotated(page, request)
        self.assertEqual(
            D(str(page.object_list[0].sort_non_mortgage)), _page_balance(user)
        )


class BackfillTests(TestCase):
    def test_dry_run_writes_nothing_and_commit_fills(self):
        user, _fs = _client("backfill")
        ClientListFigures.objects.all().delete()
        out = io.StringIO()
        call_command("backfill_client_list_figures", stdout=out)
        self.assertFalse(ClientListFigures.objects.exists())
        call_command("backfill_client_list_figures", "--commit", stdout=out)
        self.assertEqual(_stored(user), _page_balance(user))
