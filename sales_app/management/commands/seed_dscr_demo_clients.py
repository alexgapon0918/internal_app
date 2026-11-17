"""Seed three DSCR demo clients so the dashboard has something to render.

EXSTNGIMPL-299, Zaur (comment 17302): "there's no DSCR data in production. The
only level-5 client is user 283262 ("Test Client") with zero properties and
zero debts ... Can you seed 2-3 realistic DSCR clients (primary + 3-4 doors
with values, balances, payments, rent, taxes/insurance/HOA, plus a business LOC
and an equipment loan)?"

One client per verdict a rep needs to see:

    Marcus Bennett   qualifies    1.77x on full PITIA. The DSCR book's own
                                  example: four doors, $9,770 rent, $5,531
                                  payments.
    Dana Whitfield   no_ratio     0.66x, but the doors sit at 68% LTV.
    Priya Raman      provisional  clears 1.0x, but one door has no escrow
                                  figures and one business line has no rate.

DRY RUN BY DEFAULT. `migrate` and every management command land on whatever
DB_HOST points at, and a laptop .env with ISA_ALLOW_REMOTE_DB=1 points at RDS.
Nothing is written without --commit, and the target host is printed first.

Contact details are unreachable on purpose: example.com addresses (reserved,
RFC 2606) and 555-01xx numbers (reserved for fiction). A demo client that
lands in a mailer or dialer campaign must not reach a real person.

Re-running is safe. Clients are keyed on email; an existing demo client has its
property and debt rows replaced, so the figures always match this file.
"""

from datetime import date
from decimal import Decimal as D

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from sales_app.client_types import LEVEL_DSCR
from sales_app.models import FinancialStatus, PropertyEntry, SoftPullEntry, Users

# (address, value, loan balance, P&I, rent, taxes, insurance, HOA). An escrow
# figure of None is a gap left on purpose -- see Priya's third door.
CLIENTS = [
    {
        "first_name": "Marcus",
        "last_name": "Bennett",
        "email": "dscr-demo-marcus@example.com",
        "phone_number": "6145550101",
        "address": "88 Lakeview Dr, Columbus, OH 43221",
        "primary": ("88 Lakeview Dr, Columbus, OH 43221", "465000", "291687", "1499"),
        "doors": [
            ("1428 Maple Ave, Columbus, OH 43206", "365000", "172000", "1080", "2450", "210", "95", "0"),
            ("917 Oakwood Ct, Columbus, OH 43207", "340000", "158000", "1020", "2300", "190", "90", "0"),
            ("402 Hawthorne St, Columbus, OH 43215", "410000", "205000", "1190", "2620", "240", "105", "45"),
            ("2260 Birchview Ln, Columbus, OH 43219", "330000", "149000", "1000", "2400", "180", "86", "0"),
        ],
        # (category, balance, payment, rate, ownership, lender)
        "debts": [
            ("revolving", "18400", "552", "24.990", "personal", "Chase Sapphire"),
            ("auto_loan", "31200", "689", "7.900", "personal", "Ally Auto"),
            ("business_loc", "85000", "1275", "9.750", "business", "Huntington Business LOC"),
            ("equipment_loan", "42000", "1010", "8.400", "business", "Kubota Credit"),
        ],
    },
    {
        "first_name": "Dana",
        "last_name": "Whitfield",
        "email": "dscr-demo-dana@example.com",
        "phone_number": "6155550102",
        "address": "14 Briarcliff Rd, Nashville, TN 37205",
        "primary": ("14 Briarcliff Rd, Nashville, TN 37205", "610000", "402000", "2380"),
        "doors": [
            ("611 Russell St, Nashville, TN 37206", "420000", "290000", "2150", "1650", "260", "120", "0"),
            ("1905 Porter Rd, Nashville, TN 37206", "380000", "250000", "1880", "1500", "235", "110", "0"),
            ("3310 Gallatin Pike, Nashville, TN 37216", "450000", "310000", "2300", "1800", "280", "125", "60"),
        ],
        "debts": [
            ("revolving", "9800", "294", "22.900", "personal", "Capital One"),
            ("business_loan", "120000", "2450", "11.500", "business", "Live Oak Bank"),
            ("equipment_loan", "28500", "720", "9.250", "business", "Caterpillar Financial"),
        ],
    },
    {
        "first_name": "Priya",
        "last_name": "Raman",
        "email": "dscr-demo-priya@example.com",
        "phone_number": "5125550103",
        "address": "7702 Shoal Creek Blvd, Austin, TX 78757",
        "primary": ("7702 Shoal Creek Blvd, Austin, TX 78757", "720000", "455000", "2910"),
        "doors": [
            ("4108 Avenue F, Austin, TX 78751", "395000", "210000", "1100", "2100", "410", "115", "0"),
            ("1203 E 13th St, Austin, TX 78702", "360000", "188000", "980", "1950", "380", "105", "0"),
            # No escrow on file: holds the whole portfolio to a P&I basis.
            ("2815 Manor Rd, Austin, TX 78722", "520000", "301000", "1400", "2800", None, None, None),
        ],
        "debts": [
            ("installment", "14500", "410", "11.990", "personal", "SoFi Personal Loan"),
            # Rate unknown: exercises the blended-rate caveat.
            ("business_loc", "40000", "600", None, "business", "Frost Bank Business LOC"),
            ("equipment_loan", "26000", "640", "7.250", "business", "Deere Financial"),
        ],
    },
]


def _normalize(address):
    return " ".join(address.upper().split())


def _money(value):
    return None if value is None else D(value)


class Command(BaseCommand):
    help = "Seed three DSCR demo clients for the DSCR dashboard (dry run unless --commit)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--commit",
            action="store_true",
            help="Actually write. Without it, only prints what would be written.",
        )

    def handle(self, *args, **options):
        db = settings.DATABASES["default"]
        self.stdout.write(f"Target database: {db.get('NAME')} on {db.get('HOST') or 'localhost'}")

        if not options["commit"]:
            for spec in CLIENTS:
                self.stdout.write(
                    f"  would seed {spec['first_name']} {spec['last_name']} <{spec['email']}>: "
                    f"{len(spec['doors'])} doors, {len(spec['debts'])} debts"
                )
            self.stdout.write(self.style.WARNING("Dry run. Re-run with --commit to write."))
            return

        with transaction.atomic():
            for spec in CLIENTS:
                user = self._seed(spec)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  seeded user {user.user_id}: {spec['first_name']} {spec['last_name']}"
                    )
                )

    def _seed(self, spec):
        now = timezone.now()
        user = Users.objects.filter(email=spec["email"]).first()
        if user is None:
            user = Users.objects.create(
                first_name=spec["first_name"],
                last_name=spec["last_name"],
                email=spec["email"],
                phone_number=spec["phone_number"],
                address=spec["address"],
            )

        home_address, home_value, home_balance, home_payment = spec["primary"]
        fs = FinancialStatus.objects.filter(user_id=user.user_id).first()
        if fs is None:
            fs = FinancialStatus(user=user, created_at=date.today())
        fs.level = LEVEL_DSCR
        fs.home_market_value = D(home_value)
        fs.mortgage_overall_balance = D(home_balance)
        fs.mortgage_monthly_payment = D(home_payment)
        fs.mortgage_current_rate = D("3.250")
        fs.mortgage_term_length = 360
        fs.new_term_with_goodloan = 360
        fs.save()

        # Replace rather than merge, so a re-run always matches this file.
        PropertyEntry.objects.filter(user_id=user.user_id).delete()
        SoftPullEntry.objects.filter(user_id=user.user_id).delete()

        PropertyEntry.objects.create(
            user_id=user.user_id,
            address=home_address,
            address_normalized=_normalize(home_address),
            is_primary=True,
            estimated_value=D(home_value),
            estimated_equity=D(home_value) - D(home_balance),
            open_loan_count=1,
            open_loan_balance=D(home_balance),
            open_loan_payment=D(home_payment),
            source=PropertyEntry.SOURCE_MANUAL,
        )

        for address, value, balance, payment, rent, taxes, insurance, hoa in spec["doors"]:
            has_escrow = taxes is not None
            PropertyEntry.objects.create(
                user_id=user.user_id,
                address=address,
                address_normalized=_normalize(address),
                is_primary=False,
                property_type="Single Family",
                estimated_value=D(value),
                estimated_equity=D(value) - D(balance),
                open_loan_count=1,
                open_loan_balance=D(balance),
                open_loan_payment=D(payment),
                monthly_rent=D(rent),
                rent_source="lease",
                rent_captured_at=now,
                monthly_taxes=_money(taxes),
                monthly_insurance=_money(insurance),
                monthly_hoa=_money(hoa),
                expenses_captured_at=now if has_escrow else None,
                source=PropertyEntry.SOURCE_MANUAL,
            )

        # The primary mortgage, so the consumer side of the file is whole too.
        SoftPullEntry.objects.create(
            user_id=user.user_id,
            user_fin_id=fs.financial_status_id,
            category=SoftPullEntry.Category.MORTGAGE,
            balance_amount=D(home_balance),
            payment_amount=D(home_payment),
            interest_rate=D("3.250"),
            lender="Rocket Mortgage",
            source="manual",
        )
        for category, balance, payment, rate, ownership, lender in spec["debts"]:
            SoftPullEntry.objects.create(
                user_id=user.user_id,
                user_fin_id=fs.financial_status_id,
                category=category,
                balance_amount=D(balance),
                payment_amount=D(payment),
                interest_rate=_money(rate),
                ownership=ownership,
                lender=lender,
                source="manual",
            )

        return user
