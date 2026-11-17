# This is an auto-generated Django model module. Because we
# here we need the models to run the application. All the changes to the
# database should be made locally or vie AWS
# please don't run migrations directly to this module
from django.db import DatabaseError, models, transaction
from django.utils import timezone
from zoneinfo import ZoneInfo

from sales_app.utils.fields import ZipCodeField


US_STATES = [
    ('', 'Select a state...'),
    ('AL', 'Alabama'),
    ('AK', 'Alaska'),
    ('AZ', 'Arizona'),
    ('AR', 'Arkansas'),
    ('CA', 'California'),
    ('CO', 'Colorado'),
    ('CT', 'Connecticut'),
    ('DE', 'Delaware'),
    ('FL', 'Florida'),
    ('GA', 'Georgia'),
    ('HI', 'Hawaii'),
    ('ID', 'Idaho'),
    ('IL', 'Illinois'),
    ('IN', 'Indiana'),
    ('IA', 'Iowa'),
    ('KS', 'Kansas'),
    ('KY', 'Kentucky'),
    ('LA', 'Louisiana'),
    ('ME', 'Maine'),
    ('MD', 'Maryland'),
    ('MA', 'Massachusetts'),
    ('MI', 'Michigan'),
    ('MN', 'Minnesota'),
    ('MS', 'Mississippi'),
    ('MO', 'Missouri'),
    ('MT', 'Montana'),
    ('NE', 'Nebraska'),
    ('NV', 'Nevada'),
    ('NH', 'New Hampshire'),
    ('NJ', 'New Jersey'),
    ('NM', 'New Mexico'),
    ('NY', 'New York'),
    ('NC', 'North Carolina'),
    ('ND', 'North Dakota'),
    ('OH', 'Ohio'),
    ('OK', 'Oklahoma'),
    ('OR', 'Oregon'),
    ('PA', 'Pennsylvania'),
    ('RI', 'Rhode Island'),
    ('SC', 'South Carolina'),
    ('SD', 'South Dakota'),
    ('TN', 'Tennessee'),
    ('TX', 'Texas'),
    ('UT', 'Utah'),
    ('VT', 'Vermont'),
    ('VA', 'Virginia'),
    ('WA', 'Washington'),
    ('WV', 'West Virginia'),
    ('WI', 'Wisconsin'),
    ('WY', 'Wyoming'),
    ('PR', 'Puerto Rico'),
]
US_STATE_CODES = frozenset(code for code, _name in US_STATES if code)


class FinancialStatus(models.Model):
    financial_status_id = models.AutoField(primary_key=True)
    user = models.ForeignKey(
        "Users",
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        help_text="User ID with reference to USERS table.",
    )
    created_at = models.DateField(
        help_text="Record created at date.",
    )
    home_market_value = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Current market value of the home.",
    )
    purchase_price = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Original purchase price of home.",
    )
    property_taxes = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Estimated annual property taxes (calculation based on the region/state).",
    )
    purchase_date = models.CharField(
        max_length=10,
        blank=True,
        null=True,
        help_text="Date when home was originally purchased.",
    )
    all_balances = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total of all credit balances.",
    )
    monthly_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total of all monthly payments.",
    )
    current_balances = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total non-mortgage balances.",
    )
    non_mortgage_heloc_balances = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Non-mortgage balances.",
    )
    mortgage_overall_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total mortgage balance.",
    )
    original_loan_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Original mortgage loan amount.",
    )
    lender = models.TextField(
        blank=True, null=True, help_text="Name of the lending institution."
    )
    mortgage_highest_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Highest mortgage balance.",
    )
    mortgage_monthly_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Current monthly mortgage payment.",
    )
    mortgage_highest_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Highest historical mortgage payment.",
    )
    original_loan_date = models.CharField(
        max_length=10, blank=True, null=True, help_text="Date of original mortgage."
    )
    va_loan_date = models.CharField(
        max_length=10, blank=True, null=True, help_text="Date of VA mortgage."
    )
    mortgage_current_rate = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Current mortgage interest rate, %.",
    )
    mortgage_term_length = models.IntegerField(
        blank=True, null=True, help_text="Length of mortgage term in months."
    )
    mortgage_secondary_number = models.IntegerField(
        blank=True, null=True, help_text="Number of secondary mortgages."
    )
    resolving_debt = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total revolving debt.",
    )
    resolving_debt_monthly_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total monthly payments on revolving debt.",
    )
    # Existing column, UNCHANGED (expand/contract, EXSTNGIMPL-217): it has always
    # held the bankcard trade COUNT (Experian BC01), despite the "...balance" name.
    # We leave it exactly as-is so old deployed code that reads it keeps working;
    # the real dollar balance lives in the new bankcard_balance column (declared at
    # the end). The misleading name is renamed later in a separate contract phase.
    bankcard_trade_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Count of open bankcard trades (Experian BC01). Legacy name.",
    )
    personal_finance_total_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total balance on open personal finance trades.",
    )
    installment_debt = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total installment debt.",
    )
    installment_debt_wo_student_loan = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total installment debt excluding student loans.",
    )
    installment_total_monthly_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total monthly installment payments.",
    )
    installment_estimated_monthly_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Calculated total monthly installment payments.",
    )
    installment_max_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Highest installment balance - bank or savings & loan.",
    )
    auto_loan_total_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total balance of open auto loans.",
    )
    auto_loan_max_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Highest monthly auto loan payment.",
    )
    auto_loan_max_payment_2 = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="2nd highest monthly auto loan payment.",
    )
    student_loan_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total student loan balance.",
    )
    student_loan_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Total monthly student loan payment.",
    )
    new_term_with_goodloan = models.IntegerField(help_text="New term in months.")

    wife_husband_names = models.TextField(
        blank=True, null=True, help_text="Names on the title of a house"
    )

    LEVEL_CHOICES = (
        (1, "Level 1"),
        (2, "Level 2"),
        (3, "Level 3"),
        (4, "Level 4"),
        (5, "Level 5"),
        (6, "Level 6"),
        (7, "Level 7"),
        # EXSTNGIMPL-339. Absent, a ModelForm or full_clean() would reject the
        # general cash-out -- the table is managed=False so the database never
        # checks, which is exactly why the omission would surface late, on
        # whichever validated path saved a level 8 first.
        (8, "Level 8"),
    )

    # ISA-19: no fixed default. `default=1` filed every row created without a
    # level as VA cash-out, asserting a VA loan nobody had checked. A missing
    # level is filled from the client's VA evidence instead
    # (sales_app/default_level.py): VA cash-out with it, FHA cash-out without.
    # null=True matches the column, which holds NULL for clients loaded with no
    # LEVEL; the form still requires a choice (blank stays False).
    level = models.SmallIntegerField(
        choices=LEVEL_CHOICES,
        default=None,
        null=True,
        help_text=(
            "User level: 1 VA cash-out, 2 IRRRL, 3 FHA, 4 HELOC, 5 DSCR "
            "(investment property), 6 Conventional, 7 Purchase (portal-only), "
            "8 general cash-out (non-VA)."
        ),
    )

    campaign = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text=(
            "Active marketing campaign for this client "
            "(e.g. CheckSnap_Jun2026 or a book mailer date)."
        ),
    )

    homeowners_insurance_annual = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Estimated annual homeowners insurance.",
    )

    cached_monthly_savings = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Cached monthly savings value for database-level sorting.",
    )

    disability_verified = models.CharField(
        max_length=10,
        blank=True,
        null=True,
        help_text="Phone-verified VA disability: 'yes' or 'no'. Null = use calculated Possible/Not Identified only.",
    )

    # NEW column (expand/contract, EXSTNGIMPL-217): appended after disability_verified
    # so every existing data[] positional index stayed stable. Read by name in
    # UserFinancialStatus, not positionally. NULL -> status-quo fallback.
    bankcard_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Aggregate dollar balance on open bankcard trades (Experian BC16).",
    )

    # EXSTNGIMPL-259: append after bankcard_balance (expand/contract). Read by name
    # in UserFinancialStatus; positional slots data[56–59] when present.
    second_mortgage_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Balance on a second mortgage / home-equity lien.",
    )
    second_mortgage_monthly_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Monthly payment on a second mortgage.",
    )
    second_mortgage_current_rate = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Current second mortgage interest rate, %.",
    )
    second_mortgage_term_length = models.IntegerField(
        blank=True,
        null=True,
        help_text="Length of second mortgage term in months.",
    )

    # Append after second_mortgage_term_length (expand/contract) so every existing
    # data[] positional index in services.py stays stable. Read by name there,
    # not positionally.
    consolidate_student_loans = models.BooleanField(
        default=False,
        help_text=(
            "Roll student loans into the new loan. Off by default: a recorded "
            "student loan is not the same as one the client wants refinanced."
        ),
    )

    # EXSTNGIMPL-314: append after consolidate_student_loans (expand/contract).
    # Pipeline backfill writes the real HELOC dollar balance here; NULL -> fall
    # back to non_mortgage_heloc_balances residual or unknown.
    heloc_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Dedicated HELOC balance (Experian / pipeline).",
    )

    # The terms underwriting actually quoted, which are not always the terms the
    # model derives: new_loan_amount() is always total debt x 1.04 and the rate
    # always comes off the base_rates grid, so before this there was nowhere to
    # record a real quote -- the dashboard and the client's PDF kept showing the
    # derived figures and overstated the benefit.
    #
    # Both default to NULL and NULL means "derive exactly as before", so setting
    # them on one client's row changes that client and nothing else. This is the
    # per-client route on purpose: the alternative, editing base_rates, is global
    # and would reprice every client of that product.
    #
    # MUST STAY LAST IN THE MODEL. views.py builds the positional data[] list
    # from financial_status.__dict__, which follows field declaration order, so
    # a field inserted anywhere above shifts every index services.py reads.
    # Appending is safe: nothing reads past data[59].
    quoted_loan_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=(
            "Loan amount as quoted by underwriting. Overrides the derived "
            "total-debt x 1.04 figure when set. NULL = derive."
        ),
    )
    quoted_rate = models.DecimalField(
        max_digits=6,
        decimal_places=4,
        blank=True,
        null=True,
        help_text=(
            "Quoted annual interest rate as a PERCENT (7.3750 = 7.375%), the "
            "same convention as mortgage_current_rate. Overrides the "
            "base_rates grid when set. NULL = derive."
        ),
    )

    # EXSTNGIMPL-330. When these balances last came from a bureau, which is a
    # different question from created_at ("when was this row inserted") and
    # diverges the moment a soft pull rewrites the numbers underneath a row.
    # Measured on prod 2026-09-10: of 761 clients holding soft_pull_entries,
    # 749 carried a created_at predating their own soft-pull data by a mean of
    # 149 days -- so the date beside a mortgage balance described an import
    # that no longer described the balance. George asked for exactly this in
    # comment 17079.
    #
    # NULL = never refreshed since import; read created_at as the import
    # vintage. Stamped only by update_financial_status_from_soft_pull, the one
    # place stored balances stop being the import's.
    #
    # MUST STAY LAST IN THE MODEL. views.py builds the positional data[] list
    # from financial_status.__dict__, which follows field declaration order, so
    # a field inserted anywhere above shifts every index services.py reads.
    # Appending is safe: nothing reads past data[59]. See
    # test_positional_contract.py, which pins the index map.
    data_as_of = models.DateField(
        blank=True,
        null=True,
        help_text=(
            "Date these balances last came from a bureau soft pull. NULL = "
            "never refreshed since import; created_at is the import vintage."
        ),
    )

    # EXSTNGIMPL-47. Four things the calculations pipeline knew and used to
    # throw away at the upload boundary.
    #
    # Step 5.8 fills a missing mortgage date or rate with the median of other
    # clients in the same purchase year so the row is not dropped by the calc
    # engine. That manufactured value lands in original_loan_date /
    # mortgage_current_rate and drives the payoff, the remaining term and the
    # savings we quote -- and nothing recorded that it was invented.
    #
    # needs_review / review_reasons answer "why is this client stuck": 27,760 of
    # 225,462 are refused by the customer dashboard, which tells them "our team
    # has been notified" and writes a log line. No team was notified and no
    # queue existed.
    #
    # NULL is a third state in all three booleans and is NOT False. NULL =
    # never evaluated (a row loaded before this shipped), False = checked and
    # nothing found. Collapsing them would claim we had looked when we had not,
    # which is why none has a default and none is backfilled.
    #
    # MUST STAY LAST IN THE MODEL. views.py builds the positional data[] list
    # from financial_status.__dict__, which follows field declaration order, so
    # a field inserted anywhere above shifts every index services.py reads.
    # Appending is safe: nothing reads past data[59]. See
    # test_positional_contract.py, which pins the index map.
    original_loan_date_imputed = models.BooleanField(
        blank=True,
        null=True,
        help_text=(
            "TRUE = Step 5.8 manufactured original_loan_date from a median "
            "rather than reading it. NULL = unknown (Step 5.8 did not run)."
        ),
    )
    mortgage_current_rate_imputed = models.BooleanField(
        blank=True,
        null=True,
        help_text=(
            "TRUE = Step 5.8 manufactured mortgage_current_rate from a median "
            "rather than reading it. NULL = unknown (Step 5.8 did not run)."
        ),
    )
    needs_review = models.BooleanField(
        blank=True,
        null=True,
        help_text=(
            "TRUE = a reason was found (see review_reasons). FALSE = checked "
            "and clean. NULL = never evaluated."
        ),
    )
    review_reasons = models.TextField(
        blank=True,
        null=True,
        help_text=(
            'Comma-separated reason codes, e.g. '
            '"missing_purchase_date,name_mismatch". NULL when there are none.'
        ),
    )
    # KEEP THESE LAST. services.py indexes financial_status by POSITION out of
    # __dict__, so a field inserted above shifts every index after it.
    requested_cash_out = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=(
            "Cash-out the rep asked for with the Soft pull page's Cash "
            "available block. Financed by the new loan on top of the debt it "
            "consolidates, so it raises the loan and the payment but is not "
            "current debt. NULL = none requested."
        ),
    )
    home_market_value_source = models.CharField(
        max_length=16,
        blank=True,
        null=True,
        help_text=(
            "'manual' when a human typed home_market_value, which then beats "
            "the Pre-Fi property AVM. NULL = nobody has touched it, so the "
            "vendor value is preferred. It cannot be inferred from the column "
            "itself: a pipeline placeholder and a considered entry look "
            "identical there."
        ),
    )
    # EXSTNGIMPL-384. Appended here for the same reason as everything above:
    # services.py indexes this model by POSITION out of __dict__, so a field
    # inserted higher shifts every index after it. Both are read BY NAME in
    # UserFinancialStatus and never positionally.
    va_benefit_used_before = models.CharField(
        max_length=10,
        blank=True,
        null=True,
        help_text=(
            "Has this veteran used their VA home loan benefit before? 'yes' "
            "or 'no'. Decides the cash-out funding fee: 2.15% first use, 3.3% "
            "subsequent. NULL = unknown, which George's rule charges at 3.3% "
            "-- the safer of the two, since quoting 2.15% to a repeat user "
            "understates their loan."
        ),
    )
    va_funding_fee_exempt = models.CharField(
        max_length=10,
        blank=True,
        null=True,
        help_text=(
            "'yes' when the veteran owes no funding fee on any of the VA's "
            "grounds OTHER than the disability compensation already recorded "
            "in disability_verified: eligible but drawing retirement or "
            "active-duty pay instead, a surviving spouse receiving DIC, a "
            "proposed or memorandum rating before closing, or active duty "
            "with a Purple Heart. One column rather than four because none of "
            "them is recorded anywhere today and the fee is the same in every "
            "case; split it if reporting ever needs to tell them apart."
        ),
    )
    # The rep's HELOC payment, the companion to heloc_balance. Appended last for
    # the reason above (positional reads, test_positional_contract) and read BY
    # NAME in UserFinancialStatus. NULL = no figure typed: the payment is the
    # HELOC's share of the bureau revolving payment, or the residual estimate.
    heloc_payment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=(
            "Monthly HELOC payment entered by a rep. NULL = estimate it."
        ),
    )
    # Answers a rep records when the escrow check (sales_app/escrow_check.py)
    # finds the payment can't hold P&I, tax and insurance. Appended last and
    # read BY NAME, like heloc_payment. Three-state like va_funding_fee_exempt:
    # 'yes', 'no', NULL = nobody has asked.
    property_tax_exempt = models.CharField(
        max_length=10,
        blank=True,
        null=True,
        help_text=(
            "'yes' when the homestead pays no property tax: a 100% permanent "
            "and total disabled veteran or surviving spouse (FL F.S. 196.081, "
            "TX Tax Code 11.131). Takes the tax out of the new escrow and the "
            "write-offs, and waives the VA funding fee."
        ),
    )
    insurance_escrowed = models.CharField(
        max_length=10,
        blank=True,
        null=True,
        help_text=(
            "'no' when the client pays homeowners insurance outside escrow. "
            "The premium is then added to the current outlay so both sides of "
            "the savings comparison include insurance."
        ),
    )

    def get_fields(self):
        fields = []
        for field in self._meta.fields:
            value = field.value_from_object(self)
            fields.append(
                {
                    "name": field.verbose_name,
                    "value": value,
                }
            )
        return fields

    class Meta:
        managed = False
        db_table = "financial_status"
        db_table_comment = (
            "This table is for user financial calculation and results storing."
        )
        app_label = "sales_app"


class Users(models.Model):
    user_id = models.AutoField(primary_key=True, help_text="The user unique ID.")
    first_name = models.CharField(max_length=50, help_text="First name of the person.")
    last_name = models.CharField(
        max_length=50, help_text="Middle initial of the person."
    )
    middle_name = models.CharField(
        max_length=50, blank=True, null=True, help_text="Last name of the person."
    )
    email = models.CharField(
        max_length=50, blank=True, null=True, help_text="Email address of the person."
    )
    phone_number = models.CharField(
        blank=True, null=True, help_text="Phone number of the person."
    )
    birth_date = models.CharField(
        max_length=10, blank=True, null=True, help_text="Date of birth of the person."
    )
    address = models.CharField(
        max_length=100, blank=True, null=True, help_text="Home street address."
    )
    state = models.CharField(
        max_length=2,
        blank=True,
        null=True,
        choices=US_STATES,
        help_text="State where home is located."
    )
    zip_code = ZipCodeField(
        max_length=5, blank=True, null=True, help_text="Home ZIP code."
    )
    city = models.CharField(
        max_length=50, blank=True, null=True, help_text="City where home is located."
    )
    fico = models.IntegerField(blank=True, null=True, help_text="Credit score.")
    cognito_sub = models.CharField(max_length=255, blank=True, null=True)
    cognito_username = models.CharField(max_length=100, blank=True, null=True)
    # EXSTNGIMPL-265 item 1. Set when GHL tells us a contact was tagged DND.
    # A FLAG, not a delete: the portal's delete dialog destroys the client and
    # every associated record, and an external webhook must not be able to do
    # that -- one mis-tagged GHL contact would be unrecoverable for anyone
    # created after the February 2026 cutover. Reversible and auditable
    # instead. Reps still SEE these clients, loudly marked; hiding them makes a
    # suppression nobody can audit.
    #
    # KEEP THIS FIELD LAST, *and* keep it in the exclusion list in
    # views.py `_user_positional_data`. For Users it is not enough to append:
    # the user block is followed by the financial_status block in the same
    # positional data[] list, so a 14th user entry shifts every
    # financial_status index services.py reads -- client-facing savings math.
    # cognito_sub and cognito_username are excluded for exactly this reason;
    # this field follows them. A guard in that function refuses the request
    # outright if the two ever disagree.
    do_not_call = models.BooleanField(default=False)

    class Meta:
        managed = False
        db_table = "users"
        db_table_comment = "Table with users personal information."
        app_label = "sales_app"


class CPIData(models.Model):
    year = models.IntegerField(primary_key=True)
    housing = models.FloatField(null=True, blank=True)
    auto = models.FloatField(null=True, blank=True)
    food = models.FloatField(null=True, blank=True)
    energy = models.FloatField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "cpi_data"
        app_label = "sales_app"


class BaseRate(models.Model):
    LEVEL_CHOICES = [
        ("cashout", "Cashout Clients"),
        ("irrrl", "Irrrl Clients"),
        ("fha", "FHA"),
        ("heloc", "HELOC"),
        ("dscr", "DSCR Clients"),
        ("conventional", "Conventional Clients"),
        ("purchase", "Purchase Clients"),
        ("cashout_general", "General Cash-Out Clients"),
        # A DSCR property no DSCR lender takes (dscr_pricing, 2026-10-21).
        ("hard_money", "Hard Money"),
    ]

    client_type = models.CharField(
        max_length=50, primary_key=True, choices=LEVEL_CHOICES
    )
    base_rate = models.DecimalField(max_digits=10, decimal_places=5)

    class Meta:
        db_table = "base_rates"
        verbose_name = "Base Rate"
        verbose_name_plural = "Base Rates"

    def __str__(self):
        return f"{self.client_type} - {self.base_rate}"

class ConformingLoanLimit(models.Model):
    """FHFA's one-unit conforming baseline, from the date it takes effect here.

    Edited on the Base Rates page; read by sales_app/loan_limits.py, which
    explains the October 1 rule and what the baseline drives.
    """

    effective = models.DateField(primary_key=True)
    baseline = models.PositiveIntegerField()
    high_baseline = models.PositiveIntegerField(
        help_text="The baseline in AK, HI, GU and VI: 150% of the national one."
    )

    class Meta:
        db_table = "conforming_loan_limits"
        ordering = ["effective"]

    def __str__(self):
        return f"{self.effective} - {self.baseline}"


def today_us_eastern():
    return timezone.now().astimezone(ZoneInfo("America/New_York")).date()

class FinancialMetrics(models.Model):
    metrics_id = models.AutoField(primary_key=True)
    user = models.ForeignKey(
        "Users",
        on_delete=models.CASCADE,
        db_column="user_id",
        help_text="FK to users.user_id",
    )
    created_date = models.DateField(
        default=today_us_eastern,
        help_text="Creation date (America/New_York).",
    )
    open_accounts_count = models.IntegerField(
        null=True, blank=True,
        help_text="Number of open accounts (nullable).",
    )
    credit_card_utilization = models.IntegerField(
        null=True,
        blank=True,
        help_text="Credit card utilization percentage as whole number (e.g., 33 = 33%).",
    )

    debt_to_income = models.IntegerField(
        null=True,
        blank=True,
        help_text="Debt-to-income ratio as whole percent (e.g., 45 = 45%).",
    )

    # Appended (managed=False): populated from Experian HDEROG08 via Step 6. Feeds the
    # audience-matrix pp_public_records rule (EXSTNGIMPL-217). Requires the additive DDL:
    #   ALTER TABLE financial_metrics ADD COLUMN public_records_collections integer;
    public_records_collections = models.IntegerField(
        null=True,
        blank=True,
        help_text="Count of public records / collections (HDEROG08 derogatory count).",
    )

    # Appended (managed=False): populated from the Step-4 mortgage-history event count
    # (title data) via Step 6. Feeds the audience-matrix mod_refi_frequency rule
    # (EXSTNGIMPL-217). Requires the additive DDL:
    #   ALTER TABLE financial_metrics ADD COLUMN refinance_count integer;
    refinance_count = models.IntegerField(
        null=True,
        blank=True,
        help_text="Count of mortgage-history events on the property (refinance-activity signal).",
    )

    class Meta:
        managed = False
        db_table = "financial_metrics"
        app_label = "sales_app"
        constraints = [
            models.UniqueConstraint(fields=["user"], name="uniq_fin_metrics_user"),
        ]

    def __str__(self):
        return f"FinancialMetrics #{self.metrics_id} user={self.user_id}"


class SoftPullEntry(models.Model):
    class Category(models.TextChoices):
        MORTGAGE = "mortgage", "Mortgage"
        SECOND_MORTGAGE = "second_mortgage", "Second Mortgage"
        HELOC = "heloc", "HELOC"
        REVOLVING = "revolving", "Revolving"
        INSTALLMENT = "installment", "Installment"
        AUTO_LOAN = "auto_loan", "Auto Loan"
        STUDENT_LOAN = "student_loan", "Student Loan"
        COLLECTIONS = "collections", "Collections, Judgements and Liens"
        # EXSTNGIMPL-299. Entity-held debt, which a consumer credit pull does
        # not carry: "business lines of credit, equipment loans and entity-held
        # obligations often do not appear on a consumer credit pull, or appear
        # with the wrong balances" (EXSTNGIMPL-313). These categories exist to
        # be TYPED BY A REP on the DSCR dashboard -- no importer writes them.
        #
        # They are deliberately absent from calculate_soft_pull_totals: see
        # BUSINESS_CATEGORIES below for why that separation is load-bearing.
        BUSINESS_LOAN = "business_loan", "Business Loan"
        BUSINESS_LOC = "business_loc", "Business Line of Credit"
        EQUIPMENT_LOAN = "equipment_loan", "Equipment Loan"

    # The categories that describe debt held by an entity rather than the
    # person. Kept as a module-level truth rather than "ownership == business"
    # because the two answer different questions: `ownership` is who is liable
    # for THIS row (a rep can mark an ordinary revolving card as business-held),
    # while this tuple is which debt TYPES only ever exist on the business side.
    BUSINESS_CATEGORIES = ("business_loan", "business_loc", "equipment_loan")

    class Ownership(models.TextChoices):
        PERSONAL = "personal", "Personal"
        BUSINESS = "business", "Business"

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    user_fin_id = models.IntegerField(null=True, blank=True, help_text="FK to financial_status.financial_status_id")
    category = models.CharField(max_length=20, choices=Category.choices)
    balance_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Current balance for this entry (nullable if only payment is known).",
    )
    payment_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Monthly payment amount.",
    )

    # EXSTNGIMPL-299. Nullable on purpose, and NOT defaulted to 0: an unknown
    # rate is not a 0% rate. The DSCR dashboard shows a blended rate across the
    # client's debts, and a missing rate silently read as zero would drag that
    # blend down -- the same class of error as filling rent from a listing feed
    # (see PropertyEntry.monthly_rent). Stored as a percentage, so 7.25% is
    # 7.250, matching how financial_status carries mortgage rates.
    interest_rate = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Annual rate as a percentage, e.g. 7.250. NULL means unknown, not 0%.",
    )
    ownership = models.CharField(
        max_length=8,
        choices=Ownership.choices,
        default=Ownership.PERSONAL,
        help_text=(
            "Who is liable for this debt. Defaults to personal because every "
            "row that predates EXSTNGIMPL-299 came from a consumer credit "
            "pull, which is what personal means -- so the default is true of "
            "all backfilled data rather than merely convenient."
        ),
    )

    lender = models.CharField(max_length=100, null=True, blank=True)
    subcategory = models.CharField(
        max_length=30, null=True, blank=True,
        help_text="Finer Pre-Fi detail category cannot express, e.g. credit_card.",
    )
    credit_limit = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="Revolving limit; enables utilization.",
    )
    account_responsibility = models.CharField(
        max_length=1, null=True, blank=True,
        help_text="I individual / J joint / A authorized user.",
    )
    account_mask = models.CharField(
        max_length=20, null=True, blank=True,
        help_text="Masked account number, e.g. X9968. Distinguishes two accounts from one lender.",
    )
    source = models.CharField(
        max_length=20, null=True, blank=True,
        help_text="manual, prefi, or prefi_property.",
    )
    client_token = models.CharField(
        max_length=64, null=True, blank=True,
        help_text="Stable per-account identity across re-pulls; makes re-pulls idempotent.",
    )
    flag_for_including = models.BooleanField(default=True)
    # Unticked rows are "left over, in the DTI" (2026-10-21 ruling). An omitted
    # row is unticked AND left out of the DTI and every total (2026-10-22).
    omitted = models.BooleanField(default=False, db_default=False)
    # The year the account was opened, from the Pre-Fi report (or a rep).
    # NULL means unknown.
    opened_year = models.PositiveSmallIntegerField(null=True, blank=True)
    # "Pay off this one too" (Salvador, 2026-10-26): the rep pays off a lien
    # the property rule left out as another property's. The engine then reads
    # it as ticked (views.place_lien_rows). Who and when, for the audit; each
    # change is also a client_field_edits row.
    force_payoff = models.BooleanField(default=False, db_default=False)
    force_payoff_by = models.CharField(max_length=150, null=True, blank=True)
    force_payoff_at = models.DateTimeField(null=True, blank=True)
    save_batch_id = models.CharField(max_length=50, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "soft_pull_entries"
        ordering = ["-created_at"]
        managed = True
        indexes = [
            models.Index(fields=["user_id"], name="idx_softpull_user"),
            models.Index(fields=["user_id", "save_batch_id"], name="idx_softpull_user_batch"),
            models.Index(fields=["save_batch_id"], name="idx_softpull_batch"),
            models.Index(fields=["category"], name="idx_softpull_category"),
            models.Index(fields=["created_at"], name="idx_softpull_created"),
        ]
        constraints = [
            models.CheckConstraint(
                check=(
                    (models.Q(balance_amount__gte=0) | models.Q(balance_amount__isnull=True))
                    & (models.Q(payment_amount__gte=0) | models.Q(payment_amount__isnull=True))
                ),
                name="softpull_nonnegative_amounts",
            ),
            # EXSTNGIMPL-299. interest_rate is typed by a rep, so the floor and
            # ceiling belong in the database and not only in the form -- the
            # form is one of several write paths, and a rate of 725 (a fat
            # finger for 7.25) would otherwise sail through and dominate every
            # blended-rate figure on the dashboard. NULL stays legal: unknown.
            models.CheckConstraint(
                check=(
                    models.Q(interest_rate__isnull=True)
                    | (
                        models.Q(interest_rate__gte=0)
                        & models.Q(interest_rate__lte=100)
                    )
                ),
                name="softpull_interest_rate_range",
            ),
        ]

    def __str__(self):
        return f"SoftPullEntry #{self.id} user={self.user_id} {self.category}"


class FhaCalculation(models.Model):
    """Read-only view of the pipeline-owned `fha_calculations` table.

    One row per FHA borrower (the pipeline upserts keyed by user_id). Presence of
    a row IS the FHA flag used by UserFinancialStatus. Do not write to this table
    from the portal — it is maintained by the data pipeline.
    """

    user_id = models.BigIntegerField(primary_key=True)
    loan_type = models.TextField(null=True)
    county_name = models.TextField(null=True)
    county_fips = models.TextField(null=True)
    fha_limit = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    ufmip_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    monthly_mip = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    annual_mip_rate = models.DecimalField(max_digits=6, decimal_places=4, null=True)
    loan_capped = models.BooleanField(null=True)
    limit_year = models.IntegerField(null=True)
    base_loan_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    new_offered_loan_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)

    class Meta:
        managed = False
        db_table = "fha_calculations"
        app_label = "sales_app"

    def __str__(self):
        return f"FhaCalculation user={self.user_id} loan_type={self.loan_type}"


class PreFiPrequalification(models.Model):
    """FCRA consent + vendor transaction record for one Pre-Fi soft pull.

    Pre-Fi requires ConsentIP and ConsentDate on every call, which makes
    Goodloan the ORIGINATOR of the credit inquiry -- unlike the iSoftpull flow,
    where the pull happens outside this system and arrives as a PDF. This table
    is the audit record proving permissible purpose. Rows are append-only:
    never update or delete a consent record.

    Sidecar table rather than columns on Users, because Users is managed=False.
    Same pattern SoftPullEntry already established.

    Raw vendor response bodies are deliberately NOT stored: they contain full
    credit data and DataPerfection PII. Decision metadata only.
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    requested_by = models.CharField(
        max_length=254, help_text="Username/email of the rep who ran the pull."
    )
    consent_ip = models.GenericIPAddressField(
        # "both", not "IPv4": a consumer on an IPv6 network has no IPv4
        # address to give (LAM-06). The column is Postgres inet either way.
        protocol="both",
        help_text="IP of the lead or agent at the moment consent was given.",
    )
    consent_date = models.DateTimeField(
        help_text="When the lead agreed to the FCRA disclaimer."
    )
    disclaimer_version = models.CharField(
        max_length=20,
        help_text="Which disclaimer text was shown. Bump when the wording changes.",
    )
    prequalification_id = models.BigIntegerField(
        null=True, blank=True, help_text="Vendor PreQualificationID."
    )
    prequalification_url = models.URLField(max_length=500, null=True, blank=True)
    credit_freeze = models.BooleanField(default=False)
    fico_score = models.IntegerField(null=True, blank=True)
    fico_range = models.CharField(
        max_length=20, null=True, blank=True,
        help_text='Vendor Score string verbatim, e.g. "680-700".',
    )
    status = models.CharField(
        max_length=20, help_text="Vendor Status: Success / Failure / Unauthorized."
    )
    error_text = models.TextField(
        null=True,
        blank=True,
        help_text="Joined vendor Errors[] when Status != Success.",
    )
    consent_record = models.ForeignKey(
        "LeadConsentRecord",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="prefi_pulls",
        help_text=(
            "The consumer's own authorization for a client-triggered pull "
            "(LAM-06). Null for rep-run pulls and pulls before LAM-06."
        ),
    )
    modeled_snapshot = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "Success rows only: the client's newest financial_status row plus "
            "users.fico as they stood just before this pull, so the pull is an "
            "exact modeled-vs-credit pair. Our modeled figures, no credit data. "
            "Null for pulls before this column and when the capture failed."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "prefi_prequalifications"
        ordering = ["-created_at"]
        managed = True
        indexes = [
            models.Index(fields=["user_id"], name="idx_prefi_user"),
            models.Index(fields=["created_at"], name="idx_prefi_created"),
            models.Index(fields=["prequalification_id"], name="idx_prefi_txn"),
        ]

    def __str__(self):
        return f"PreFi {self.prequalification_id} for user {self.user_id}"


class SoftPullAdverseItem(models.Model):
    """One vendor-stated adverse fact from a Pre-Fi credit report.

    Sidecar table, same pattern as SoftPullEntry and PreFiPrequalification,
    because Users is managed=False.

    Written at PULL time, not at Save: these are bureau facts, not rep
    estimates, so there is nothing to review. Routing them through the browser
    (as tradelines are) would also let the client tamper with credit-report
    facts before storage.

    Scoped by user_id AND user_fin_id. Selecting on user_id alone unions every
    financial_status revision, and 3,271 clients have more than one.

    NOTHING DERIVED IS STORED HERE. The report states only the months that went
    bad, so there is no honest months-reported or on-time count to compute.
    """

    class Kind(models.TextChoices):
        LATE_PAY = "late_pay", "Late Pay"
        COLLECTION = "collection", "Collection / Charge-Off"
        CREDIT_FACTOR = "credit_factor", "Credit Factor"

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    user_fin_id = models.IntegerField(
        null=True, blank=True, help_text="FK to financial_status.financial_status_id"
    )
    prequalification_id = models.BigIntegerField(
        null=True, blank=True, help_text="Vendor PreQualificationID that produced it."
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)

    lender = models.CharField(
        max_length=100, null=True, blank=True,
        help_text="As printed. May carry the report's '...' truncation.",
    )
    matched_client_token = models.CharField(
        max_length=64, null=True, blank=True,
        help_text="Set ONLY when the report says the account is Open and exactly "
                  "one tradeline lender matches. Null means show it in the "
                  "person-level list, not against a row.",
    )
    account_status = models.CharField(max_length=10, null=True, blank=True)
    account_closed_date = models.DateField(null=True, blank=True)

    history_shape = models.CharField(
        max_length=10, null=True, blank=True,
        help_text="'aggregate' (the report's undated 'Lates +2yr:' form, which "
                  "states only that events predate 2 years) or 'dated' (the "
                  "report listed month/year per event). Distinguishes 'the "
                  "report gave no dates' from 'we could not read the dates' -- "
                  "rendering both as 'over 2 years ago' states a false recency "
                  "for a delinquency that may be weeks old.",
    )

    detail = models.TextField(
        null=True, blank=True,
        help_text="Verbatim left column, e.g. '120 - 05/25, 120 - 04/25,...'. "
                  "For credit_factor rows this is the whole fact.",
    )
    worst_severity_days = models.IntegerField(
        null=True, blank=True, help_text="Days late: 30/60/90/120. Not a MOP code."
    )
    latest_event_month = models.DateField(
        null=True, blank=True,
        help_text="First of month. ALWAYS null for the undated 'Lates +2yr:' shape.",
    )
    event_count = models.IntegerField(null=True, blank=True)
    events_truncated = models.BooleanField(
        default=False,
        help_text="The report ended the list with a literal ',...'. When true the "
                  "count is a FLOOR and must render as 'N+', never as 'N'.",
    )

    remark = models.CharField(max_length=60, null=True, blank=True)
    opened_year = models.IntegerField(null=True, blank=True)
    balance_amount = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "soft_pull_adverse_items"
        ordering = ["kind", "lender", "id"]
        managed = True
        indexes = [
            models.Index(fields=["user_id"], name="idx_adverse_user"),
            models.Index(fields=["user_id", "user_fin_id"], name="idx_adverse_user_fin"),
            models.Index(fields=["matched_client_token"], name="idx_adverse_token"),
        ]

    def __str__(self):
        return f"AdverseItem #{self.id} user={self.user_id} {self.kind}"


class SoftPullCreditSummary(models.Model):
    """Report-level adverse counts for one person's most recent pull.

    This is the ONLY trustworthy late-payment count. Per-account lists in the
    LATE PAYS block are elided by the report itself (a literal ",..."), so
    summing them would understate the total while looking exact.

    One row per (user_id, user_fin_id), replaced on re-pull.
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    user_fin_id = models.IntegerField(null=True, blank=True)
    prequalification_id = models.BigIntegerField(null=True, blank=True)

    late_pay_2yr = models.IntegerField(null=True, blank=True)
    late_pay_2yr_plus = models.IntegerField(null=True, blank=True)
    collections_open = models.IntegerField(null=True, blank=True)
    collections_closed = models.IntegerField(null=True, blank=True)
    public_records = models.IntegerField(null=True, blank=True)
    inquiries_6mo = models.IntegerField(null=True, blank=True)

    parse_failed_sections = models.CharField(
        max_length=100, null=True, blank=True,
        help_text="Comma-separated sections whose parser THREW on the last pull. "
                  "Null on a clean read. A section named here has no trustworthy "
                  "data, so a rep-facing page must say 'could not read' rather "
                  "than showing a zero -- and its stored rows were deliberately "
                  "left alone rather than replaced.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "soft_pull_credit_summary"
        managed = True
        indexes = [
            models.Index(fields=["user_id"], name="idx_creditsum_user"),
            models.Index(fields=["user_id", "user_fin_id"], name="idx_creditsum_user_fin"),
        ]
        # The design guarantees one summary row per person per financial_status
        # revision ("replaced on re-pull", per this model's docstring). That
        # rule lived only in ORM logic -- _persist_adverse's
        # update_or_create(user_id=..., user_fin_id=...) -- until now, which
        # made it a race, not a guarantee: two concurrent pulls for the same
        # person could both miss each other's INSERT and land two rows. The
        # database enforcing it is what makes update_or_create actually
        # race-safe.
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "user_fin_id"],
                name="uniq_creditsum_user_fin",
            ),
        ]

    def __str__(self):
        return f"CreditSummary user={self.user_id}"


class Household(models.Model):
    """Two client files belonging to one household.

    Sidecar table rather than columns on Users, because Users is
    managed=False. Same pattern SoftPullEntry and PreFiPrequalification
    established.

    A household owns no financial data of its own. The household view is a
    read-time projection over its members' intact files -- see
    sales_app/utils/household.py.
    """

    id = models.BigAutoField(primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # EXSTNGIMPL-330 step 1. Linking declares that one loan appears on two
    # credit files; those files sit a median 118 days apart, and that gap is
    # why the two spouses' mortgage balances disagree. So a link records a
    # standing request to put both files on one date.
    #
    # A REQUEST, not a pull. link_households is a batch command and must never
    # buy a credit inquiry as a side effect -- an inquiry costs money and lands
    # on someone who may not be on the call, and the consent question (ticket
    # comment 17078) is still unanswered.
    #
    # Whether the request is still outstanding is COMPUTED from the members'
    # data_as_of, never stored -- see utils/household.refresh_is_outstanding.
    refresh_requested_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When linking asked for both members' files to be re-pulled onto "
            "one date. NULL for the 15,584 households linked before this "
            "existed. Satisfied when every member's data_as_of reaches it."
        ),
    )

    class Meta:
        db_table = "households"
        managed = True

    def __str__(self):
        return f"Household #{self.id}"

    @property
    def active_members(self):
        return self.members.filter(unlinked_at__isnull=True).order_by("user_id")


class HouseholdMember(models.Model):
    """One client file's membership of a household.

    Rows are never deleted. An unlink sets unlinked_at, which both frees the
    user to be linked elsewhere and stops link_households from recreating the
    pair on its next run.
    """

    class Role(models.TextChoices):
        PRIMARY = "primary", "Primary"
        SPOUSE = "spouse", "Spouse"

    class LinkSource(models.TextChoices):
        AUTO = "auto_address_spouse_name", "Matched on address and spouse name"
        MANUAL = "manual", "Linked by a rep"

    id = models.BigAutoField(primary_key=True)
    household = models.ForeignKey(
        Household, on_delete=models.CASCADE, related_name="members"
    )
    user_id = models.IntegerField(help_text="FK to users.user_id")
    role = models.CharField(max_length=10, choices=Role.choices)
    link_source = models.CharField(max_length=30, choices=LinkSource.choices)
    linked_by = models.CharField(
        max_length=254, null=True, blank=True,
        help_text="Rep who linked them. Null when matched automatically.",
    )
    linked_at = models.DateTimeField(auto_now_add=True)
    unlinked_at = models.DateTimeField(null=True, blank=True)
    unlinked_by = models.CharField(max_length=254, null=True, blank=True)

    class Meta:
        db_table = "household_members"
        managed = True
        indexes = [
            models.Index(fields=["household"], name="idx_hhmember_household"),
            models.Index(fields=["user_id"], name="idx_hhmember_user"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["user_id"],
                condition=models.Q(unlinked_at__isnull=True),
                name="uniq_active_household_member",
            ),
        ]

    def __str__(self):
        return f"HouseholdMember user={self.user_id} household={self.household_id}"


class HouseholdProfile(models.Model):
    """The household's own figures, for the client Dashboard to read.

    "The Household is the dominant profile" (2026-10-21). Once two clients
    are linked, the shared fields sync to both files and the Dashboard shows
    the HOUSEHOLD's numbers to whichever spouse signs in. The Dashboard Lambda
    cannot run the dedup rules in sales_app/utils/household.py, so Django
    computes the household's values and stores them here; the Lambda overlays
    `fields` onto the signed-in person's row before its calculation.

    The columns are a CONTRACT with lambdas/getgoodloanaiuser -- see
    docs/superpowers/specs/2026-10-21-household-dominant-profile-design.md.
    Do not rename or retype one without changing the Lambda in step.

    `fields` keys are financial_status column names (plus `fico` and
    `open_accounts_count`). Decimals are strings, and a NULL stays null -- a
    missing figure is never written as 0.

    Written only by sales_app/household_sync.recompute_household_profile and
    deleted on unlink. A row belongs to a household with exactly two active
    members; anything else has no row.
    """

    household = models.OneToOneField(
        Household,
        on_delete=models.CASCADE,
        primary_key=True,
        db_column="household_id",
        related_name="profile",
    )
    fields = models.JSONField(
        help_text="financial_status-shaped overlay: the household's values."
    )
    member_user_ids = models.JSONField(
        help_text="[primary_user_id, spouse_user_id] when computed."
    )
    computed_at = models.DateTimeField()
    version = models.SmallIntegerField(default=1, db_default=1)

    class Meta:
        db_table = "household_profiles"
        managed = True
        app_label = "sales_app"

    def __str__(self):
        return f"HouseholdProfile household={self.household_id}"


class ElementixProspect(models.Model):
    """One investor captured from Elementix into our own records.

    This is a CAPTURE record, not a client. `users` and `financial_status` are
    managed=False and belong to the calculations pipeline; writing an investor
    into them would expose it to the pipeline's loaders and to the positional
    data[] contract the portal reads. Promotion into `users` is a separate,
    later, deliberate act -- deliberately not built here.

    managed=True on purpose: the unmanaged tables in this app drift from
    Django's view of them silently, and that drift once failed five straight
    CI runs with nothing wrong in the feature under test.

    `created_by` is a username STRING, not a ForeignKey to AUTH_USER_MODEL.
    This table lives in `goodloan`; the auth tables live in
    `django-internal-users`, a separate database, so a foreign key between
    them cannot exist -- the generated `REFERENCES internal_user (...)` fails
    on production with `relation "internal_user" does not exist`. Under
    TESTING both aliases point at one database with no routers, so a FK here
    passes the whole suite and CI and only breaks at `migrate` time against
    prod. `prefi_prequalifications.requested_by` and
    `household_members.linked_by` already record staff this way.
    Guarded by `test_db_router.NoCrossDatabaseRelationTests`.
    """

    id = models.BigAutoField(primary_key=True)
    elementix_person_id = models.CharField(
        max_length=64,
        unique=True,
        help_text="Elementix person UUID. The idempotency key for capture.",
    )
    name = models.CharField(max_length=200)
    state = models.CharField(max_length=2, blank=True, null=True)
    current_exposure = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Unsatisfied loan total at capture time, per Elementix.",
    )
    mortgage_count = models.IntegerField(blank=True, null=True)
    ownership_count = models.IntegerField(blank=True, null=True)
    entity_names = models.JSONField(
        default=list, help_text="Linked entity names as at capture time."
    )
    contact_unlocked = models.BooleanField(
        default=False,
        help_text=(
            "Stays False. Unlocking costs a credit and this vendor supplies no "
            "DNC, TCPA or line-type data, so it is a compliance decision "
            "rather than a button. No code here sets this True."
        ),
    )
    created_by = models.CharField(
        max_length=254,
        help_text="Username of the rep who captured this investor.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    promoted_user_id = models.IntegerField(
        blank=True,
        null=True,
        unique=True,
        help_text=(
            "users.user_id created by promotion. Also the idempotency key: "
            "a non-null value means this investor is already a client. A "
            "plain IntegerField, not a ForeignKey -- `users` is managed=False "
            "and owned by the calculations pipeline, so a real FK would add a "
            "constraint Django does not manage there."
        ),
    )
    promoted_at = models.DateTimeField(blank=True, null=True)
    promoted_by = models.CharField(
        max_length=254,
        blank=True,
        default="",
        help_text=(
            "Username of the rep who promoted this investor. A STRING, not a "
            "ForeignKey -- internal_user lives in the django-internal-users "
            "database, so Postgres cannot enforce a FK to it from goodloan. "
            "See the class docstring; this is the 0027 bug in miniature."
        ),
    )

    class Meta:
        db_table = "elementix_prospects"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["created_at"], name="idx_elx_prospect_created"),
        ]

    def __str__(self):
        return f"{self.name} ({self.state or '??'}) from Elementix"


class PropertyRecord(models.Model):
    """What public deed records say about one client's property.

    Sidecar table rather than columns on FinancialStatus, because that table is
    managed=False and its positional contract breaks if its field count changes
    (see views._user_positional_data).

    Nothing here feeds a calculation. A deed lender and a credit-bureau
    servicer are different facts and legitimately differ, so these values fill
    display gaps only, labelled as public-record sourced.

    One row per client, on purpose: the profile shows the client's *current*
    property, and a history table would recreate the "which row is the
    client?" ambiguity this ticket exists to remove. When `address_used` no
    longer matches the client's address, the row is OVERWRITTEN in place --
    new address, new payload, new `fetched_at` -- because the old deed
    describes a house they no longer own. `unique=True` on `user_id` below is
    that decision, not an oversight.

    The one exception is a client's OTHER property (feat/realestate-crossval-
    title-and-prefi): its title is stored here too, one row per non-primary
    PropertyEntry, linked by `property_entry`. Those rows are hidden from
    `objects`, so every "the client's record" lookup keeps meaning the subject
    property; `all_records` sees both. The one-per-client rule is now the
    partial unique constraint below (subject rows only).
    """

    class Outcome(models.TextChoices):
        HIT = "hit", "Hit"
        NOT_FOUND = "not_found", "Address not found"
        NO_MORTGAGE = "no_mortgage", "No mortgage on record"
        ERROR = "error", "Error"

    class SubjectManager(models.Manager):
        """The subject property's record only: other properties' rows are hidden."""

        def get_queryset(self):
            return super().get_queryset().filter(property_entry__isnull=True)

    objects = SubjectManager()
    all_records = models.Manager()

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(db_index=True, help_text="FK to users.user_id")
    # Set only on another property's title (sales_app/other_property_title.py).
    property_entry = models.OneToOneField(
        "PropertyEntry",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="title_record",
    )
    address_used = models.CharField(
        max_length=255,
        help_text="The address the call was made with; detects a moved client.",
    )
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    payload = models.JSONField(
        null=True,
        blank=True,
        help_text="Raw vendor response, kept whole so a new field is a migration, not a re-fetch.",
    )
    lender_name = models.CharField(max_length=255, null=True, blank=True)
    # Deed records commonly carry eighths (6.375, 4.125); the bureau's
    # FinancialStatus.mortgage_current_rate is Decimal(15,2) and can only hold
    # 6.38. Any comparison between the two needs an explicit tolerance, not
    # equality, and showing both side by side will look like a data error to
    # a rep even when both are correct.
    interest_rate = models.DecimalField(
        max_digits=6, decimal_places=3, null=True, blank=True
    )
    loan_type = models.CharField(max_length=64, null=True, blank=True)
    loan_amount = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    term_months = models.IntegerField(null=True, blank=True)
    # CharField, not DateField, on purpose for now: no real vendor payload has
    # been recorded yet, so the date format is unknown and parsing it would be
    # a guess on top of a guess. `payload` keeps the raw response, so nothing
    # is lost -- convert to DateField once a real payload shows the format.
    recording_date = models.CharField(max_length=32, null=True, blank=True)
    # When the loan was signed, which is what FinancialStatus.original_loan_date
    # holds. A week before recording_date on one recorded property, identical on
    # another -- they are not interchangeable.
    document_date = models.CharField(max_length=32, null=True, blank=True)
    maturity_date = models.CharField(max_length=32, null=True, blank=True)
    # The revolving credit line, read from its own currentMortgages entry.
    # heloc_amount is the LINE recorded at origination, NOT the balance owed:
    # FinancialStatus.heloc_balance is that, and this must never be used to
    # fill it. Display only, labelled as public record.
    heloc_amount = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    heloc_lender_name = models.CharField(max_length=255, null=True, blank=True)
    estimated_value = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    name_confirmed = models.BooleanField(
        default=False,
        help_text="Client name matched the owner block. Unconfirmed records never display.",
    )

    # ---- Cross-validation columns (feat/reapi-capture-quick-create) --------
    # Written by completeness/crossval.extract_crossval() from `payload` on
    # every store, and by the backfill_property_crossval command for rows
    # stored before these existed. All nullable: NULL means the vendor gave
    # nothing (a vendor 0 is its "unknown" and is stored as NULL too).
    #
    # These are the TITLE's view, for cross-checking the credit file. None of
    # them feeds a calculation. The vendor's mortgage balance is deliberately
    # absent (43% within 10% of the soft pull): see crossval.py. The payload
    # carries no AVM range or confidence; estimated_value above is the AVM.
    assessed_value = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    assessed_land_value = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    assessed_improvement_value = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    assessment_year = models.IntegerField(null=True, blank=True)
    market_value = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="The assessor's market value (taxInfo.marketValue), not the AVM.",
    )
    market_land_value = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    market_improvement_value = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    tax_amount = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="Annual tax bill (taxInfo.taxAmount). Present for 94% of hits.",
    )
    tax_year = models.IntegerField(null=True, blank=True)
    tax_delinquent_year = models.IntegerField(null=True, blank=True)
    last_sale_price = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="The last conveyance's amount, whatever it was. Not necessarily the client's purchase: check last_sale_arms_length and the document type.",
    )
    last_sale_date = models.DateField(null=True, blank=True)
    last_sale_document_type = models.CharField(max_length=128, null=True, blank=True)
    last_sale_arms_length = models.BooleanField(null=True, blank=True)
    last_sale_buyer_names = models.CharField(max_length=255, null=True, blank=True)
    owner1_name = models.CharField(max_length=255, null=True, blank=True)
    owner2_name = models.CharField(max_length=255, null=True, blank=True)
    owner_type = models.CharField(max_length=32, null=True, blank=True)
    owner_occupied = models.BooleanField(null=True, blank=True)
    absentee_owner = models.BooleanField(null=True, blank=True)
    ownership_length_months = models.IntegerField(null=True, blank=True)
    property_type = models.CharField(
        max_length=32, null=True, blank=True,
        help_text="Vendor propertyType: SFR, CONDO, MOBILE, MFR, LAND, OTHER.",
    )
    property_use = models.CharField(max_length=64, null=True, blank=True)
    units_count = models.IntegerField(null=True, blank=True)
    year_built = models.IntegerField(null=True, blank=True)
    living_square_feet = models.IntegerField(null=True, blank=True)
    free_and_clear = models.BooleanField(null=True, blank=True)
    open_lien_count = models.IntegerField(null=True, blank=True)
    open_mortgage_count = models.IntegerField(
        null=True, blank=True, help_text="Open liens that are not credit lines."
    )
    open_heloc_count = models.IntegerField(
        null=True, blank=True,
        help_text="Open credit lines. Precision 70% / recall 73% against the soft pull.",
    )
    open_heloc_line_total = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="Sum of the open credit LINES. Never a balance owed.",
    )
    open_second_lien_count = models.IntegerField(
        null=True, blank=True,
        help_text="Open closed-end subordinate liens. Precision 32%: a prompt to ask, never a debt.",
    )
    first_lien_is_va = models.BooleanField(
        null=True, blank=True,
        help_text="The pinned first mortgage is VA. NULL when no single first lien is pinned.",
    )
    any_open_va_lien = models.BooleanField(null=True, blank=True)
    latest_lien_recording_date = models.DateField(
        null=True, blank=True,
        help_text="Newest recording over every lien. Later than the credit file's date flags a refinance since it (precision ~0.74).",
    )
    pre_foreclosure = models.BooleanField(null=True, blank=True)
    lis_pendens = models.BooleanField(
        null=True, blank=True,
        help_text="A lis pendens filing (noticeType NOL) is on record. A release does not count.",
    )
    foreclosure_notice_type = models.CharField(max_length=16, null=True, blank=True)
    latest_foreclosure_document = models.CharField(max_length=128, null=True, blank=True)
    latest_foreclosure_date = models.DateField(null=True, blank=True)
    foreclosure_event_count = models.IntegerField(null=True, blank=True)
    vendor_last_update = models.DateField(
        null=True, blank=True, help_text="The vendor's own lastUpdateDate for this property."
    )
    crossval_version = models.IntegerField(
        null=True, blank=True,
        help_text="crossval.CROSSVAL_VERSION that wrote the columns above. NULL = never extracted.",
    )
    fetched_at = models.DateTimeField(
        default=timezone.now,
        help_text=(
            "Drives the re-fetch cooldown. Must be set explicitly on every "
            "write, including update_or_create()'s `defaults`: the default "
            "here only applies on INSERT. A re-fetch that omits it on the "
            "UPDATE path leaves the stale timestamp in place, so the row "
            "keeps re-selecting by cooldown age and gets re-fetched forever."
        ),
    )

    class Meta:
        db_table = "property_records"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(
                fields=["outcome", "fetched_at"], name="idx_property_outcome_fetched"
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["user_id"],
                condition=models.Q(property_entry__isnull=True),
                name="uniq_property_record_subject",
            ),
        ]

    def __str__(self):
        return f"PropertyRecord user={self.user_id} outcome={self.outcome}"


class PropertyLien(models.Model):
    """One lien on a client's property, from their PropertyRecord's payload.

    Every lien the county recorded, open and closed, so a cross-check can ask
    "did a new loan record after the credit file?", "is there an open credit
    line the bureau file lacks?" or "was this ever a VA loan?" without
    re-parsing JSON. Replaced wholesale each time the record is stored.

    `amount` is the amount RECORDED at origination: for a credit line it is the
    line, for a mortgage the original loan. Never a balance owed. `interest_rate`
    is present on about 4% of liens and must not be used as the client's rate.
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    record = models.ForeignKey(
        PropertyRecord, on_delete=models.CASCADE, related_name="liens"
    )
    mortgage_id = models.CharField(max_length=32, blank=True, default="")
    seq_no = models.IntegerField(null=True, blank=True)
    position = models.CharField(max_length=16, null=True, blank=True)
    is_open = models.BooleanField(default=False)
    amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    recording_date = models.DateField(null=True, blank=True)
    document_date = models.DateField(
        null=True, blank=True, help_text="When the loan was signed (origination)."
    )
    maturity_date = models.DateField(null=True, blank=True)
    loan_type = models.CharField(max_length=255, null=True, blank=True)
    loan_type_code = models.CharField(max_length=16, null=True, blank=True)
    kind = models.CharField(
        max_length=8, blank=True, default="", help_text="VA, FHA or blank."
    )
    is_credit_line = models.BooleanField(default=False)
    is_second_lien = models.BooleanField(default=False)
    lender_name = models.CharField(max_length=255, null=True, blank=True)
    # TextField: the vendor's lender-type labels run past 255 characters.
    lender_type = models.TextField(null=True, blank=True)
    term_months = models.IntegerField(null=True, blank=True)
    interest_rate = models.DecimalField(max_digits=6, decimal_places=3, null=True, blank=True)
    interest_rate_type = models.CharField(max_length=64, null=True, blank=True)
    assumable = models.BooleanField(null=True, blank=True)

    class Meta:
        db_table = "property_liens"
        managed = True
        app_label = "sales_app"
        ordering = ["record_id", "-is_open", "-recording_date", "id"]
        indexes = [
            models.Index(fields=["user_id"], name="idx_property_lien_user"),
            models.Index(fields=["user_id", "is_open"], name="idx_property_lien_open"),
        ]

    def __str__(self):
        return f"PropertyLien user={self.user_id} {self.position or ''} open={self.is_open}"


class PropertyTaxReading(models.Model):
    """One county property-tax reading for one client, in one tax year.

    EXSTNGIMPL-312. PropertyRecord holds ONE row per client and overwrites it
    in place on every refresh -- deliberately, because the profile shows the
    client's current property. The side effect is that every re-fetch
    destroys the previous county tax reading, so "how much did your tax go
    up" can never be answered no matter how long we wait. This table is the
    fix, and it is the cheapest of the three options on the ticket: it costs
    no new vendor calls, because it reads the taxInfo block of reports we are
    already buying and already storing whole.

    KEYED ON (user_id, tax_year, address_used), which is the entire point.
    The vendor's own tax year decides identity, so:

    * a rep opening the same client's property page fifty times records ONE
      reading, not fifty;
    * a re-import of the same data cannot manufacture a trend;
    * a genuinely new assessment year creates a genuinely new row.

    That constraint is what makes the eventual comparison trustworthy.

    The ADDRESS is in the key for the same reason (review of #405). A client
    who moves, or who was matched to the wrong parcel once, otherwise ends up
    with two readings describing two different houses -- and the next year
    tax_increase() would subtract one from the other and report a confident
    "Up $X/mo" that never happened to anybody. A reading saved without the
    address it came from cannot be repaired afterwards, which is why this is
    in the first migration rather than a later one.
    Without it this table would reproduce the defect that already made
    financial_status unusable for this purpose: ~3,271 clients have more than
    one financial_status row, and about a third of the paired readings show
    property tax FALLING -- which county bills do not do. Those are re-import
    artefacts of an estimate, and they are why a second source was needed.

    Nothing here feeds a calculation. financial_status.property_taxes remains
    the modelled figure the escrow and payment maths read positionally
    (data[17]); this is the county's own number, shown beside it and labelled
    as record-sourced. The two are different facts and must not be merged.

    Expect this table to be empty of comparisons for about a year. One row
    per client is the honest state today; the second row per client is what
    the ticket is actually waiting for.
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    address_used = models.CharField(
        max_length=255,
        help_text=(
            "The PropertyRecord.address_used this reading was read from. In "
            "the unique key so a client who moved, or who was matched to the "
            "wrong parcel, cannot have two readings compared as though they "
            "were the same house."
        ),
    )
    tax_year = models.IntegerField(
        help_text="The vendor's taxInfo.year -- the year this bill belongs to, "
                  "NOT the year we read it. Often lags: readings held today "
                  "span 2019 to 2026."
    )
    annual_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="taxInfo.taxAmount, the annual bill for tax_year.",
    )
    # What actually changes when a tax bill rises, and the field that makes a
    # future "why did it go up" answerable. Stored even though nothing renders
    # it yet: it arrives in the same payload, and not keeping it is the exact
    # mistake this ticket is undoing.
    assessed_value = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    assessment_year = models.IntegerField(
        null=True,
        blank=True,
        help_text="taxInfo.assessmentYear, which is not always taxInfo.year.",
    )
    market_value = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    observed_at = models.DateTimeField(
        default=timezone.now,
        help_text="When WE saw this reading. Distinct from tax_year, and the "
                  "only way to tell a freshly confirmed figure from a stale one.",
    )

    class Meta:
        db_table = "property_tax_readings"
        managed = True
        app_label = "sales_app"
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "tax_year", "address_used"],
                name="uniq_property_tax_user_year_address",
            ),
        ]
        indexes = [
            models.Index(fields=["user_id", "tax_year"], name="idx_tax_user_year"),
        ]

    def __str__(self):
        return f"PropertyTaxReading user={self.user_id} year={self.tax_year}"


class FieldProvenance(models.Model):
    """Per-client exceptions to a field's usual provenance (EXSTNGIMPL-315).

    Most fields have the same provenance for every client, and that lives in
    sales_app/provenance.py as plain data. This table is only for the cases
    where one client's figure came from somewhere different than everybody
    else's -- same column, different truth.

    It exists because of the rate repairs. For ~8,043 clients the file said
    "-1" (unknown) and the system filled in 2.25% or 5.75%. That is OUR
    number, not the client's reported rate, and it is now indistinguishable
    from a real one in the column: the repair overwrote the original. Without
    a record here, those clients' rates -- and every savings figure built on
    them -- would be shown as received data, which is exactly the false
    confidence this ticket exists to remove.

    Exceptions only, never the default. A client with no row here gets the
    provenance declared in provenance.FIELD_PROVENANCE, so this table stays
    small and its absence is never mistaken for "unknown".
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    financial_status_id = models.IntegerField(
        null=True,
        blank=True,
        help_text=(
            "The financial_status row this describes. A client can have "
            "several, and the profile renders only the newest -- so an "
            "exception that names no row lands on whichever row happens to "
            "be shown. NULL means 'any row', which is how the original 8,043 "
            "rows were written and why 168 clients showed a yellow dot on a "
            "genuinely reported rate."
        ),
    )
    field_key = models.CharField(
        max_length=64,
        help_text="The rendered field name, e.g. 'mortgageCurrentRate'.",
    )
    source = models.CharField(
        max_length=20,
        help_text="A sales_app.provenance key: record / file / estimated / unavailable.",
    )
    note = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        help_text="Why this client differs. Internal only -- never rendered.",
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "field_provenance"
        managed = True
        app_label = "sales_app"
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "field_key"], name="uniq_field_provenance"
            ),
        ]
        indexes = [
            models.Index(fields=["user_id"], name="idx_field_provenance_user"),
        ]

    def __str__(self):
        return f"FieldProvenance user={self.user_id} {self.field_key}={self.source}"


class ApiCallLedger(models.Model):
    """One row per RealEstateAPI call, whoever made it.

    The portal calls PropertyDetail on every Property Data page view, and that
    spend was invisible. Without counting it, "30,000 free calls a month" is a
    number we cannot check a backfill against.

    Rows deliberately outlive the user they were called for: the money was
    spent whether or not the client still exists, and deleting or nulling a
    ledger row on client deletion would corrupt the monthly count this table
    exists to produce. Do not add cleanup that touches these rows on
    delete_client.
    """

    class Caller(models.TextChoices):
        PAGE_VIEW = "page_view", "Portal page view"
        REP_TIMELINE = "rep_timeline", "Rep property timeline"
        BACKFILL = "backfill", "Backfill command"
        CLIENT_CREATE = "client_create", "Client created by a rep"
        QUICK_REGISTER = "quick_register", "Quick Register"
        OTHER_PROPERTY = "other_property", "Title for another property"
        OTHER = "other", "Other"

    id = models.BigAutoField(primary_key=True)
    called_at = models.DateTimeField()
    endpoint = models.CharField(max_length=64, default="PropertyDetail")
    caller = models.CharField(max_length=20, choices=Caller.choices)
    user_id = models.IntegerField(
        null=True, blank=True, help_text="FK to users.user_id"
    )
    outcome = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        help_text="Mirrors PropertyRecord.Outcome values (hit/not_found/no_mortgage/error).",
    )
    # Quick Register (Epic 1): which rep's action spent the call. Nullable so
    # every existing writer keeps working unchanged, and so backfills, cron
    # jobs and webhooks -- which have no rep -- stay NULL rather than being
    # pinned on whoever deployed them. Filled from sales_app.ledger_attribution
    # (a per-request context set by RepAttributionMiddleware), not passed by
    # each caller. Plain integer, not a ForeignKey: the rep table lives in the
    # for_auth database in production.
    rep_user_id = models.IntegerField(
        null=True, blank=True, help_text="auth_app InternalUser.id of the rep, when known."
    )
    rep_username = models.CharField(
        max_length=150, null=True, blank=True, help_text="The rep's username at call time."
    )

    class Meta:
        db_table = "api_call_ledger"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(
                fields=["endpoint", "called_at"], name="idx_ledger_endpoint_called"
            ),
        ]

    def __str__(self):
        return f"ApiCallLedger {self.endpoint} by {self.caller} at {self.called_at}"


class CompletenessSnapshot(models.Model):
    """One audit run's counts for one field, so progress is visible over time."""

    id = models.BigAutoField(primary_key=True)
    run_at = models.DateTimeField()
    field_key = models.CharField(max_length=64)
    ok = models.IntegerField(default=0)
    missing = models.IntegerField(default=0)
    suspect = models.IntegerField(default=0)

    class Meta:
        db_table = "completeness_snapshots"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["run_at", "field_key"], name="idx_snapshot_run"),
        ]

    def __str__(self):
        return f"CompletenessSnapshot {self.field_key} @ {self.run_at}"


class PropertyEntry(models.Model):
    """One row per property a client owns, from Pre-Fi `Properties[]`.

    EXSTNGIMPL-313. The approved DSCR book is a portfolio product -- a table of
    properties, each with its value, equity, rent and holding LLC. Everything
    else in this schema describes ONE property: FinancialStatus holds a single
    home, and PropertyRecord is `unique=True` on user_id on purpose.

    The vendor already sends the portfolio. `Properties[]` carries Address,
    EstimatedValue, EstimatedEquity, OwnerNames and the loans recorded against
    each property, and `mapping._open_loans()` walks it purely to flatten the
    loans out -- on the fallback path only. Every property-level field is
    fetched, parsed and discarded on every soft pull. This table stops that.

    Sidecar rather than columns on FinancialStatus, which is managed=False and
    read POSITIONALLY: changing its field count breaks the portal (see
    views._user_positional_data).

    Nothing here feeds a calculation yet. Balances and payments below are
    county recording ESTIMATES, deliberately not reported figures -- the credit
    report still wins for anything that reaches a total, and that precedence is
    unchanged by this table's existence.

    docs/superpowers/specs/2026-09-01-dscr-property-entry-design.md
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(db_index=True, help_text="FK to users.user_id")
    address = models.CharField(
        max_length=255, help_text="As the vendor sent it, embedded newline and all."
    )
    address_normalized = models.CharField(
        max_length=255,
        help_text=(
            "Uppercased, whitespace collapsed. The dedupe key -- a re-pull that "
            "spells one address differently must refresh the property, not add "
            "a second one."
        ),
    )
    estimated_value = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    estimated_equity = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    ltv = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True)
    property_type = models.CharField(max_length=64, null=True, blank=True)
    # The vendor sends a boolean, never an amount -- so this cannot contribute
    # to a PITIA figure. The dues still have to come from somewhere else.
    has_hoa = models.BooleanField(null=True, blank=True)
    owner_names = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        help_text=(
            "County vesting names. Expected to carry the holding LLC for an "
            "investor, which is why it is kept -- but that is UNCONFIRMED "
            "against a real investor payload. Do not build entity logic on it "
            "until someone has checked."
        ),
    )
    is_primary = models.BooleanField(
        default=False,
        help_text="Address matches the client's address on file.",
    )
    open_loan_count = models.IntegerField(default=0)
    open_loan_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Sum of EstimatedBalance. A vendor estimate, not a reported balance.",
    )
    open_loan_payment = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    # No vendor supplies rent. It is verified by lease or Form 1007 rent
    # schedule -- which is what the book's own disclosure #4 promises -- so it
    # is rep-entered in a later slice and stays NULL until then. Filling it
    # from a listing feed would manufacture a confident DSCR that is wrong in
    # the borrower's favour, on the number the approval turns on.
    monthly_rent = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    rent_source = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="lease | rent_schedule | estimate. Empty until rent is captured.",
    )
    rent_captured_at = models.DateTimeField(null=True, blank=True)

    # EXSTNGIMPL-299, the spec's follow-on slice 2 (PITIA).
    #
    # DSCR is rent over debt service, and debt service means PITIA -- principal,
    # interest, taxes, insurance and association dues. We hold P&I
    # (open_loan_payment, a county recording estimate) and nothing else: Zaur's
    # close-out on EXSTNGIMPL-313 lists "per-property taxes, insurance and the
    # HOA amount" as the outstanding gap, and `has_hoa` is a vendor BOOLEAN
    # that never carries an amount.
    #
    # All three are rep-entered and all three are nullable for the reason
    # monthly_rent is: absent is not zero. A property whose taxes nobody has
    # looked up and a property genuinely exempt from tax are different facts,
    # and only one of them should produce a confident DSCR. dscr.dscr_ratio
    # reports which basis it managed rather than filling the gap with zeros.
    monthly_taxes = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    monthly_insurance = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    monthly_hoa = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Association dues. The amount `has_hoa` asserts the existence of.",
    )
    expenses_captured_at = models.DateTimeField(null=True, blank=True)

    # Where this row came from. A rep can add a property the vendor never sent
    # -- an entity-held door that no consumer-facing feed knows about -- and
    # EXSTNGIMPL-299 requires those stay "distinguishable from originally
    # pulled/imported values". It also decides what a re-pull may overwrite:
    # prefi rows are refreshed from the vendor, manual rows are the rep's and
    # are left alone.
    SOURCE_PREFI = "prefi"
    SOURCE_MANUAL = "manual"
    source = models.CharField(
        max_length=16,
        default=SOURCE_PREFI,
        help_text="prefi (vendor-supplied) | manual (rep-added).",
    )
    # The vendor property object minus owner/borrower name keys
    # (prefi.properties.strip_names): raw vendor bodies are not stored with PII
    # (see PreFiPrequalification). Names live in `owner_names` only.
    raw_payload = models.JSONField(
        null=True,
        blank=True,
        help_text="The whole vendor property object, so a new field is a migration not a re-fetch.",
    )
    fetched_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "property_entries"
        managed = True
        app_label = "sales_app"
        unique_together = (("user_id", "address_normalized"),)
        indexes = [
            models.Index(fields=["user_id", "is_primary"], name="idx_prop_entry_user"),
        ]

    def __str__(self):
        return f"PropertyEntry user={self.user_id} {self.address_normalized}"


class DncBlacklistQuerySet(models.QuerySet):
    def active(self):
        """Rows that still suppress. A removed row stays on file for audit."""
        return self.filter(removed_at__isnull=True)


class DncBlacklist(models.Model):
    """People who asked not to be contacted (EXSTNGIMPL-265).

    Deliberately NOT a field on `users`. The whole failure this table exists to
    fix is that we delete the client row when someone asks to be left alone, and
    the next purchased batch re-imports them with no memory of the request. A
    flag on a row that gets deleted is not a record.

    Two consequences of that, both load-bearing:

    * `source_user_id` is nullable and is NOT a foreign key. Someone can call in
      cold and ask to be taken off a list they were never on, and the row must
      outlive the client it was copied from.
    * Rows are never hard-deleted. `removed_at` marks one inactive. The ticket
      asks for manual removal "with audit", and a DELETE leaves no audit.
    """

    class Reason(models.TextChoices):
        PORTAL_REQUEST = "portal_request", "Portal request"
        SALES_CALL = "sales_call", "Sales call"
        EMAIL_REPLY = "email_reply", "Email reply"
        TCPA_COMPLAINT = "tcpa_complaint", "Inbound TCPA complaint"
        BULK_IMPORT = "bulk_import", "Bulk import (historical)"
        # Salvador, comment 17405: GHL uses a "DND" tag, not "DNC". Only the
        # human label changes -- the stored value stays `ghl_tag`, because
        # renaming it would buy a data migration for no behavioural gain.
        GHL_TAG = "ghl_tag", "GHL DND tag"

    id = models.BigAutoField(primary_key=True)

    first_name = models.CharField(max_length=100, blank=True, default="")
    last_name = models.CharField(max_length=100, blank=True, default="")

    # The 10-digit key from sales_app.dnc.normalize_phone. Stored alongside the
    # raw value because the raw value is what a human recognises on a report and
    # the key is what the pipeline joins on.
    phone_normalized = models.CharField(
        max_length=10, null=True, blank=True, db_index=True
    )
    phone_raw = models.CharField(max_length=32, blank=True, default="")
    email = models.CharField(max_length=254, null=True, blank=True, db_index=True)

    address = models.CharField(max_length=255, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="")
    state = models.CharField(max_length=2, blank=True, default="")
    # A plain CharField, NOT ZipCodeField, on purpose. ZipCodeField refuses to
    # store a 1-4 digit ZIP, and production still holds rows that predate that
    # guard (client 360240's ZIP is stored as `7762`). Copying such a client
    # onto this list must never raise -- the whole point is to capture the
    # request before the row disappears. The zero-padding that makes the value
    # comparable happens in dnc.name_zip_key, at match time.
    zip_code = models.CharField(max_length=10, blank=True, default="")

    reason = models.CharField(max_length=20, choices=Reason.choices)
    notes = models.TextField(blank=True, default="")

    # The client row this was copied from, if there was one. Not an FK on
    # purpose -- that row is about to be deleted.
    source_user_id = models.IntegerField(null=True, blank=True, db_index=True)

    added_at = models.DateTimeField(auto_now_add=True)
    added_by = models.CharField(max_length=150)

    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.CharField(max_length=150, blank=True, default="")
    removal_reason = models.TextField(blank=True, default="")

    objects = DncBlacklistQuerySet.as_manager()

    class Meta:
        db_table = "dnc_blacklist"
        indexes = [
            models.Index(
                fields=["last_name", "first_name", "zip_code"],
                name="dnc_name_zip_idx",
            ),
        ]
        constraints = [
            # A row nothing can ever match on would suppress nobody while
            # looking on a report exactly like a row that does. Refuse it at the
            # database, because the portal is not the only write path -- the
            # seed command writes here too.
            models.CheckConstraint(
                check=(
                    models.Q(phone_normalized__isnull=False)
                    | models.Q(email__isnull=False)
                    | (
                        ~models.Q(first_name="")
                        & ~models.Q(last_name="")
                        & ~models.Q(zip_code="")
                    )
                ),
                name="dnc_blacklist_has_a_usable_key",
            ),
        ]

    @property
    def name_zip_key(self):
        from sales_app.dnc import name_zip_key as build_key

        return build_key(self.first_name, self.last_name, self.zip_code)

    def __str__(self):
        who = (
            f"{self.first_name} {self.last_name}".strip()
            or self.phone_raw
            or self.email
        )
        return f"DNC: {who} ({self.reason})"


class PainPointProfile(models.Model):
    """One pain-point profile per household, from the shared engine (EXSTNGIMPL-385).

    A household is a linked Household, or an unlinked client on their own
    (``user_id``); exactly one of the two is set. ``score_painpoints`` writes
    these rows; nothing else does.

    Every pain point the engine scores is kept, economic and wording (FICO,
    age, state, refi history), because EXSTNGIMPL-385 ranks them all (Salvador,
    2026-10-23). The rank orders pain points within one household; it is not a
    targeting score, and nothing should sort or filter households on it.
    """

    id = models.BigAutoField(primary_key=True)
    household = models.OneToOneField(
        Household,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="painpoint_profile",
    )
    user_id = models.IntegerField(
        null=True,
        blank=True,
        unique=True,
        help_text="FK to users.user_id, for a client in no household.",
    )
    rules_version = models.CharField(max_length=40)
    computed_at = models.DateTimeField()
    pain_points = models.JSONField(
        default=list,
        help_text="[{key, score, evidence}] for every pain point, highest score first.",
    )
    impact = models.JSONField(
        default=list,
        help_text="Pain Point Impact 1..n: pain point keys in rank order.",
    )
    flags = models.JSONField(
        default=list,
        help_text=(
            "[{key, reason}] engine flags (rules v13: don't suppress but flag), e.g. "
            "low_consolidatable_debt. Shown to the rep; never hide or reorder a client."
        ),
    )

    class Meta:
        db_table = "painpoint_profiles"
        managed = True
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(household__isnull=False, user_id__isnull=True)
                    | models.Q(household__isnull=True, user_id__isnull=False)
                ),
                name="painpoint_profile_one_owner",
            ),
        ]

    def __str__(self):
        owner = f"household={self.household_id}" if self.household_id else f"user={self.user_id}"
        return f"PainPointProfile {owner} {self.rules_version}"


class DataMoonEnrichment(models.Model):
    """One DataMoon lookup of one client, kept as a snapshot.

    A snapshot per call rather than a row per client: the vendor overwrites
    its own view of a household, so a figure we do not store is a figure lost
    for good. That is the EXSTNGIMPL-312 lesson, where the property vendor
    keeps only the current value.

    NOTHING HERE FEEDS THE CALCULATIONS PIPELINE. These are marketing
    estimates -- the credit figure was wrong by 88 points on one of the five
    real clients checked on 2026-09-28 -- and they sit beside the client's
    real figures, never in them. In particular nothing here goes near
    users.fico.

    managed=True on purpose: the unmanaged tables in this app drift from
    Django's view of them silently, and that drift once failed five straight
    CI runs with nothing wrong in the feature under test.

    `user_id` is a plain integer, not a ForeignKey. `users` is managed=False
    and belongs to the calculations pipeline; thirteen existing tables in this
    app reference a client this way.

    `looked_up_by` is a username STRING, not a ForeignKey to AUTH_USER_MODEL.
    The auth tables live in `django-internal-users`, a separate database, so
    the generated `REFERENCES internal_user (...)` fails on production with
    `relation "internal_user" does not exist`. Under TESTING both aliases
    point at one database with no routers, so a FK here passes the whole suite
    and CI and only breaks at `migrate` time against prod. The pattern is
    `ElementixProspect.created_by` and `.promoted_by`, and the same choice was
    made for `household_members.linked_by` and
    `prefi_prequalifications.requested_by`. Guarded by
    `test_db_router.NoCrossDatabaseRelationTests`.

    The raw vendor payload is deliberately NOT stored. It carries the
    ECOA-sensitive fields `mapping.ALLOWED_DATA_FIELDS` strips on purpose, and
    persisting it would be a backdoor around our own allowlist.

    RETENTION IS AN OPEN COMPLIANCE QUESTION, deliberately not answered here.
    Nothing deletes these rows and no retention rule exists: the table grows by
    one row per vendor call and nothing ever prunes it. What accumulates is not
    neutral -- `fields` holds estimated income, net worth and a credit figure
    about a real person, and `matched_first_name` holds the first name of a
    THIRD PARTY who is not our client and never asked us for anything, kept
    only so the identity guard can be audited. `delete_client` does not touch
    this table today, and that is an absence rather than a decision.

    So the two comparable tables here are deliberately not being cited as
    precedent. `ApiCallLedger` rows outlive the client on purpose because the
    money was spent either way, and a DNC row must outlive its client or the
    suppression fails -- both are positive reasons to keep. Neither argument
    applies to a marketing estimate. Whoever implements `delete_client`
    cleanup or a retention pass has to decide this one on its own merits; do
    not read this model's silence as a ruling that the rows should be kept.
    """

    class Outcome(models.TextChoices):
        MATCHED = "matched", "Matched"
        NO_MATCH = "no_match", "No match"
        IDENTITY_REJECTED = "identity_rejected", "Identity rejected"

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    looked_up_at = models.DateTimeField(auto_now_add=True)
    looked_up_by = models.CharField(
        max_length=254,
        help_text=(
            "Username of the rep who ran the lookup. A STRING, not a "
            "ForeignKey -- internal_user lives in the django-internal-users "
            "database, so Postgres cannot enforce a FK to it from goodloan."
        ),
    )
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    fields = models.JSONField(
        default=dict,
        blank=True,
        help_text="Exactly what mapping.enrichment_fields() returned. Allowlisted only.",
    )
    dnc = models.JSONField(
        default=list,
        blank=True,
        help_text="Numbers the vendor flags Do-Not-Call.",
    )
    matched_first_name = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text=(
            "The first name the vendor returned. Recorded to audit the "
            "identity guard; never shown to a rep."
        ),
    )

    class Meta:
        managed = True
        db_table = "datamoon_enrichments"
        # One index, not three. This table is only ever read one way -- the
        # newest snapshot for ONE client -- and the composite below answers
        # that completely. A `db_index=True` on `user_id` would build an index
        # on the composite's own leading column, which Postgres already serves
        # from the composite, and one on `looked_up_at` would serve a
        # time-only query nothing makes. Both would be paid for on every
        # insert, forever, on a table that grows by a row per vendor call. An
        # index is cheap to add the day a reporting query needs one.
        indexes = [
            models.Index(
                fields=["user_id", "-looked_up_at"],
                name="idx_datamoon_user_recent",
            )
        ]


class ClientEstimatedIncome(models.Model):
    """The client's estimated annual income, computed once and stored.

    EXSTNGIMPL-321. The Clients-list drawer needs to filter on income, and
    income is not stored anywhere: `services.py` derives it as
    ``total_monthly_payment * 100 / debt_to_income * 12`` and surfaces it as
    ``estimatedAnnualSalary`` on the soft-pull page.

    That derivation cannot be mirrored in SQL. ``total_monthly_payment``
    branches on client level, calls an amortisation formula for level 2 behind
    a ``loan_amount_supported_by_payment`` guard, and otherwise consults
    soft-pull HELOC provenance to decide whether the stored ``monthly_payment``
    overrides the categorised sum. A SQL copy would be a reimplementation, and
    the one expression in this codebase that does mirror Python --
    ``views._sort_nmb_subquery`` -- has drifted from it twice. So the figure is
    computed by the Python that already computes it and written here.

    WHY NOT A COLUMN ON ``financial_status``: that table is ``managed = False``,
    so Django never creates the column and it would have to be applied to prod
    by hand. And ``_user_positional_data`` reads financial_status columns BY
    POSITION, which makes the model's field order a contract -- see
    ``sales_app/tests/test_positional_contract.py``.

    ``user_id`` is a plain integer, not a ForeignKey, matching
    ``property_entries`` and ``household_members``: ``Users`` is unmanaged, and
    these tables deliberately do not declare a constraint against it.

    The figure is an ESTIMATE and never verified data -- ``provenance.py`` lists
    ``estimatedAnnualSalary`` in ``ALWAYS_ESTIMATED``. Label it as such wherever
    it is shown.
    """

    user_id = models.IntegerField(unique=True, help_text="users.user_id")
    annual_income = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=(
            "NULL means undefined, not zero: the derivation needs a non-zero "
            "debt-to-income and a non-zero payment total. A zero would answer "
            "every 'income >=' filter at the bottom of the range."
        ),
    )
    source_financial_status_id = models.IntegerField(
        null=True,
        blank=True,
        help_text="Which financial_status row this was computed from, so staleness is visible.",
    )
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "client_estimated_income"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["annual_income"], name="idx_est_income_amount"),
        ]

    def __str__(self):
        return f"ClientEstimatedIncome user={self.user_id} annual={self.annual_income}"


class ClientListFigures(models.Model):
    """Engine figures the Clients list prints and sorts by, stored per client.

    The list's Non-Mortgage column (sort and drawer filter) was a SQL copy of
    the engine's balance rule (`views._sort_nmb_subquery`). It
    drifted twice, and under the one-quote debt rule it cannot follow at all:
    the client page's current-state balance counts the unticked accounts,
    which live in soft_pull_entries, not in financial_status's columns. The
    surface parity check (sales_app/surface_parity.py) found the column wrong
    for 53 of the 722 soft-pull clients.

    So, like `ClientEstimatedIncome`, the figure is computed by the engine on
    every financial_status save (signals.py) and stored here -- a sidecar for
    the same reasons: financial_status is unmanaged and read by position.
    `backfill_client_list_figures` fills clients whose rows predate it.

    It does not depend on pricing (a base rate changes the plan, not what the
    client owes today), so it needs no base-rate invalidation.
    """

    user_id = models.IntegerField(unique=True, help_text="users.user_id")
    non_mortgage_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="calculatedData.nonMortgageBalance (all debts). NULL: not computed.",
    )
    source_financial_status_id = models.IntegerField(
        null=True,
        blank=True,
        help_text="The financial_status row it was computed from (the client's newest).",
    )
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "client_list_figures"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["non_mortgage_balance"], name="idx_list_fig_nmb"),
        ]

    def __str__(self):
        return f"ClientListFigures user={self.user_id} nmb={self.non_mortgage_balance}"


class ClientSavedView(models.Model):
    """A named Clients-list query -- the drawer's fields plus the sort.

    EXSTNGIMPL-321. Stored as the querystring the drawer produced, which is why
    applying a view needs no endpoint: it is a link to ``?<query>``. That also
    satisfies "applying a view expands the groups it set" without any extra
    machinery, because a group opens when it holds a value.

    TWO VERBS, so this never becomes a permissions system. The owner **shares**
    a view into the library; each viewer **pins** it onto their own chip row. So
    sharing never clutters anyone else's screen -- a shared view lands in the
    library and only becomes a chip once that person pins it. Two visibility
    levels only, Private and Shared; no per-user share lists.

    A shared view shares the QUESTION, never the rows. Filters run after the
    client scope, so when EXSTNGIMPL-380 lands a manager opening an admin's view
    sees their own team's matches.

    ``owner_username`` IS A VARCHAR WITH NO FOREIGN KEY, DELIBERATELY.
    ``internal_user`` and ``auth_permission`` live in a separate database
    (``django-internal-users``). PostgreSQL cannot enforce a foreign key across
    two databases, so a real FK renders as ``REFERENCES internal_user (...)`` in
    a migration that then fails on production with ``relation "internal_user"
    does not exist``. The test suite cannot catch it by running the migration
    either -- under TESTING both aliases point at ONE database and
    DATABASE_ROUTERS is empty, so the constraint resolves happily. The guard is
    ``sales_app/tests/test_db_router.py::NoCrossDatabaseRelationTests``, which
    checks model metadata directly. Storing the username is the house pattern.
    """

    name = models.CharField(max_length=120)
    owner_username = models.CharField(
        max_length=150,
        help_text=(
            "internal_user.username. Deliberately NOT a ForeignKey: that table "
            "lives in another database and the constraint cannot exist in prod."
        ),
    )
    shared = models.BooleanField(
        default=False,
        help_text="Private or Shared. There is no per-user share list, on purpose.",
    )
    query = models.TextField(
        help_text=(
            "The drawer's querystring, e.g. 'fico_to=660&revBal_from=80000'. "
            "Applying a view is a link to this, so there is no apply endpoint."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "client_saved_views"
        managed = True
        app_label = "sales_app"
        # Unique per OWNER, not globally: two reps may both have a "Sub-660".
        unique_together = (("owner_username", "name"),)
        indexes = [
            models.Index(fields=["owner_username"], name="idx_saved_view_owner"),
            models.Index(fields=["shared"], name="idx_saved_view_shared"),
        ]

    def __str__(self):
        return f"ClientSavedView {self.name} ({self.owner_username})"

    def visible_to(self, username):
        """My own views, plus anything anyone shared."""
        return self.owner_username == username or self.shared

    def pinned_by(self, username):
        return self.pins.filter(username=username).exists()


class ClientSavedViewPin(models.Model):
    """One rep choosing to put one saved view on their own chip row.

    Separate from `shared` because they answer different questions: sharing is
    the owner publishing, pinning is a reader subscribing. Keeping them apart is
    what stops a share from appearing on everyone's screen.

    `username` is a varchar for the same reason as `ClientSavedView.owner_username`.
    """

    view = models.ForeignKey(
        ClientSavedView, on_delete=models.CASCADE, related_name="pins"
    )
    username = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "client_saved_view_pins"
        managed = True
        app_label = "sales_app"
        unique_together = (("view", "username"),)
        indexes = [
            models.Index(fields=["username"], name="idx_saved_pin_user"),
        ]

    def __str__(self):
        return f"ClientSavedViewPin {self.view_id} -> {self.username}"


class TitleCheckResolution(models.Model):
    """A rep's answer to one title-vs-file finding (sales_app/title_check.py).

    Append-only: every answer is kept, and the newest per (user_id, check_key)
    is the one that counts. It only silences the finding whose `fingerprint`
    it carries -- the two values that were compared -- so a later change to
    either side reopens the finding instead of hiding behind an old answer.

    `resolved_by` is a varchar, not a ForeignKey, for the same reason as
    ClientSavedView.owner_username: the user table is in another database.
    """

    class Action(models.TextChoices):
        USE_TITLE = "use_title", "Used the title value"
        KEEP_FILE = "keep_file", "Kept the file value"
        ACKNOWLEDGED = "acknowledged", "Acknowledged"
        # Data Validation wrote the value itself: a 90%+ match with the title,
        # or a blank birth date filled from Personal Records.
        AUTO_APPLIED = "auto_applied", "Updated automatically"
        # A rep took Pre-Fi's value where Pre-Fi and the title agree and the
        # file is the outlier (title_check, three-way checks).
        USE_PREFI = "use_prefi", "Used the Pre-Fi value"

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    financial_status_id = models.IntegerField(
        null=True, blank=True, help_text="The financial_status row the check read."
    )
    check_key = models.CharField(max_length=64)
    fingerprint = models.CharField(max_length=16)
    action = models.CharField(max_length=20, choices=Action.choices)
    title_value = models.TextField(blank=True, default="")
    file_value = models.TextField(blank=True, default="")
    note = models.TextField(blank=True, default="")
    resolved_by = models.CharField(max_length=150)
    resolved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "title_check_resolutions"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["user_id", "check_key"], name="idx_title_check_user_key"),
        ]

    def __str__(self):
        return f"TitleCheckResolution user={self.user_id} {self.check_key} {self.action}"


class SoftPullBenefitOverride(models.Model):
    """A rep's figure for one benefit card on the soft pull page (EXSTNGIMPL-382).

    The four cards (Time Savings, Payment Reduction, Rate Reduction, Tax
    Difference) are calculated. A rep on the phone can type over one, and the
    figure they typed is what the card shows until they reset it. The
    calculation still runs underneath: the card shows the calculated figure
    beside the override, so the two can be compared and a stale override is
    visible rather than silent.

    Scoped to the soft pull page on purpose. The printed book, the letters and
    the disclosures read calculated_data directly and never see this table, so
    a typed figure cannot reach a document the client signs or keeps.

    One row per (user, card). Clearing an override deletes the row; its
    history lives in ClientFieldEdit.
    """

    class Benefit(models.TextChoices):
        TERM_REDUCTION = "term_reduction", "Time Savings"
        PAYMENT_REDUCTION = "payment_reduction", "Payment Reduction"
        RATE_REDUCTION = "rate_reduction", "Rate Reduction"
        TAX_DIFFERENCE = "tax_difference", "Tax Difference"

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    benefit_key = models.CharField(max_length=32, choices=Benefit.choices)
    value = models.DecimalField(max_digits=14, decimal_places=2)
    # varchar, not a ForeignKey: the user table is in another database (see
    # TitleCheckResolution.resolved_by).
    set_by = models.CharField(max_length=150)
    set_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "soft_pull_benefit_overrides"
        managed = True
        app_label = "sales_app"
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "benefit_key"], name="uniq_benefit_override_user_key"
            ),
        ]

    def __str__(self):
        return f"SoftPullBenefitOverride user={self.user_id} {self.benefit_key}={self.value}"


class ClientFieldEdit(models.Model):
    """One field a rep changed by hand, with the value before and after.

    Append-only (EXSTNGIMPL-382). There was no client-level activity log in
    this application, so the soft pull summary panel's edits -- contact
    details, address, FICO, birth date, spouse name, the affordability
    figures and benefit overrides -- had nothing recording who made them.

    Values are stored as the text the rep saw, not typed, so one table can
    hold a phone number, a FICO score and a dollar figure alike.
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(help_text="FK to users.user_id")
    financial_status_id = models.IntegerField(
        null=True,
        blank=True,
        help_text="The financial_status row written, when the field lives there.",
    )
    field_key = models.CharField(max_length=64)
    old_value = models.TextField(blank=True, default="")
    new_value = models.TextField(blank=True, default="")
    note = models.TextField(blank=True, default="")
    screen = models.CharField(max_length=32, default="soft_pull")
    edited_by = models.CharField(max_length=150)
    edited_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "client_field_edits"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["user_id", "edited_at"], name="idx_field_edit_user_at"),
        ]

    def __str__(self):
        return f"ClientFieldEdit user={self.user_id} {self.field_key} by {self.edited_by}"


class ClientBaseRateOverride(models.Model):
    """One client's own base rate, in place of their product's.

    The base-rate box on the client page used to write base_rates, which is
    global: a rep repricing one file repriced every client of that product.
    This row prices one client and nothing else. It replaces the base rate
    only -- LLPAs (LTV, loan size, FICO) still apply on top, exactly as they
    do to the product rate -- and it wins over the FHA overlay too, because a
    rep who set it was looking at this file.

    Its own table rather than a financial_status column: financial_status is
    owned by the calculations pipeline and read by position (see
    quoted_loan_amount). One row per client; clearing deletes the row, and its
    history lives in ClientFieldEdit.
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(unique=True, help_text="FK to users.user_id")
    # A fraction (0.06750 = 6.75%), the same convention as BaseRate.base_rate.
    base_rate = models.DecimalField(max_digits=10, decimal_places=5)
    # varchar, not a ForeignKey: the user table is in another database (see
    # TitleCheckResolution.resolved_by).
    set_by = models.CharField(max_length=150)
    set_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "client_base_rate_overrides"
        managed = True
        app_label = "sales_app"

    def __str__(self):
        return f"ClientBaseRateOverride user={self.user_id} base_rate={self.base_rate}"


class PortalLinkToken(models.Model):
    """An opaque sign-in link printed on a mailer (ISA-10).

    Mailers used to carry the client's portal username and address-derived
    password, either as CSV columns or base64-encoded into a
    ``/register?qr=`` URL. They now carry ``https://www.goodloan.ai/signin?t=<token>``
    instead, where the token is 128 random bits and means nothing on its own.

    SINGLE PURPOSE. A token only tells the sign-in page which client to start
    OTP sign-in for. It never grants access: the client still has to receive
    and enter the one-time code sent to the phone already on file. The
    resolver lives on the sign-in side (lambdas ``go_lander_auth``), which
    reads this table directly; see ``sales_app/portal_links.py`` for the
    contract it has to honour.

    STORED HASHED. Only ``sha256(token)`` is kept, so a copy of this table
    cannot be turned back into working links. The raw token exists only in the
    mail-run CSV that printed it.

    A token is usable while ``revoked_at`` is NULL and ``expires_at`` is in the
    future. ``used_at`` records the first successful sign-in through the link;
    it does not end the link, because QR codes get scanned more than once and
    link-preview bots fetch URLs before people do.

    ``user_id`` is a plain integer, not a ForeignKey, for the same reason as
    every other sidecar here: ``users`` is managed=False and owned by the
    calculations pipeline. ``created_by`` is a string because the auth tables
    live in another database (see DataMoonEnrichment.looked_up_by).
    """

    PURPOSE_SIGNIN = "signin"
    PURPOSE_CHOICES = [(PURPOSE_SIGNIN, "Start OTP sign-in")]

    id = models.BigAutoField(primary_key=True)
    token_hash = models.CharField(
        max_length=64,
        unique=True,
        help_text="Hex sha256 of the token printed on the mailer. Never the token itself.",
    )
    user_id = models.IntegerField(help_text="FK to users.user_id")
    purpose = models.CharField(
        max_length=20, choices=PURPOSE_CHOICES, default=PURPOSE_SIGNIN
    )
    batch = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Mail run that minted this token, so a whole run can be revoked at once.",
    )
    created_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "portal_link_tokens"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["user_id"], name="idx_portal_link_user"),
            models.Index(fields=["batch"], name="idx_portal_link_batch"),
        ]

    def __str__(self):
        # Never the hash: a log line or admin page has no business with it.
        return f"PortalLinkToken id={self.id} user={self.user_id} purpose={self.purpose}"

    @property
    def is_active(self):
        return self.revoked_at is None and self.expires_at > timezone.now()


# ---------------------------------------------------------------------------
# Consent ledger (WEB-03 / LAM-06 / WEB-07, EXSTNGIMPL-436 / -427 / -440).
#
# Two append-only tables: the exact text of every consent wording ever shown
# (LeadConsentText), and one row per consent a consumer gave or refused
# (LeadConsentRecord). Together they answer "what words did this person agree
# to, when, from where, by clicking what" for TCPA (marketing contact) and
# FCRA 604(a)(2) (credit pulls).
#
# Append-only is enforced twice:
#   - here, in the ORM: save() refuses to update, delete() refuses, and the
#     default manager's queryset refuses update()/delete()/bulk_update(). That
#     catches application code and gives a readable error.
#   - in Postgres, by triggers that migration 0057 installs. Those catch what
#     the ORM can't see: raw SQL, a psql session, a future data migration. They
#     are the real guarantee; the ORM layer is the early, friendly one.
# The one permitted change is approving a text: approved False -> True with
# approved_by/approved_at, nothing else (see LeadConsentText.approve).
# ---------------------------------------------------------------------------


class AppendOnlyError(Exception):
    """An attempt to change or delete a consent-ledger row."""


class _AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError(f"{self.model.__name__} rows are append-only.")

    def delete(self):
        raise AppendOnlyError(f"{self.model.__name__} rows are append-only.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise AppendOnlyError(f"{self.model.__name__} rows are append-only.")


class ConsentKind(models.TextChoices):
    MARKETING_CONTACT = "marketing_contact", "Marketing contact (TCPA)"
    CREDIT_PULL = "credit_pull", "Credit-pull authorization at sign-up (FCRA)"
    SOFT_PULL_AUTHORIZATION = (
        "soft_pull_authorization",
        "Dashboard soft-pull authorization (FCRA)",
    )
    # Quick Register: the REP's sworn statement that the borrower authorized
    # the soft pull off-platform. The text is the attestation the rep ticked,
    # not words the consumer saw.
    REP_ATTESTATION = (
        "rep_attestation",
        "Rep attestation of the borrower's soft-pull authorization (FCRA)",
    )


class ConsentSource(models.TextChoices):
    LANDER = "lander", "Meta ads lander (/go)"
    SIGNUP = "signup", "Sign Up form"
    DASHBOARD = "dashboard", "Dashboard soft-pull button"
    QUICK_REGISTER = "quick_register", "Quick Register (rep-entered client)"


class ConsentMethod(models.TextChoices):
    """How the consent reached us. Blank on a record means the consumer gave
    it directly on our own page (lander, sign-up, dashboard)."""

    REP_ATTESTED = "rep_attested", "Attested by a rep"


class BorrowerAuthorizationMethod(models.TextChoices):
    """How the borrower authorized a rep-attested pull."""

    SIGNED_FORM = "signed_form", "Signed authorization form"
    RECORDED_CALL = "recorded_call", "Recorded phone call"
    E_SIGN = "e_sign", "Electronic signature"


class LeadConsentText(models.Model):
    """One version of one consent wording, verbatim.

    `template` is stored exactly as the front end hashes it, tokens included
    (`{BUTTON}`, `{PRIVACY_LINK}` on the lead forms), so sha256(template)
    reproduces the hash a record carries. New wording is a new row with a new
    version; a row's text never changes.
    """

    version = models.CharField(
        max_length=20,
        primary_key=True,
        help_text="e.g. lead-mkt-v2. <= 20 chars, matches prefi disclaimer_version.",
    )
    kind = models.CharField(max_length=32, choices=ConsentKind.choices)
    sha256 = models.CharField(
        max_length=64, unique=True, help_text="SHA-256 hex of `template`, UTF-8."
    )
    template = models.TextField()
    approved = models.BooleanField(
        default=False,
        help_text="Counsel-approved wording. Placeholders stay False.",
    )
    # varchar, not a ForeignKey: the user table is in another database.
    approved_by = models.CharField(max_length=150, blank=True, default="")
    approved_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        db_table = "lead_consent_texts"
        managed = True
        app_label = "sales_app"

    def __str__(self):
        return f"{self.version} ({self.kind}{', approved' if self.approved else ''})"

    @staticmethod
    def hash_template(template):
        import hashlib

        return hashlib.sha256(template.encode("utf-8")).hexdigest()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError(
                "lead_consent_texts rows never change; use approve() to approve one."
            )
        if self.sha256 != self.hash_template(self.template):
            raise ValueError(f"sha256 does not match the template of {self.version}")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("lead_consent_texts rows are append-only.")

    def approve(self, approved_by, when=None):
        """Mark counsel-approved. The only update the ledger allows."""
        if self.approved:
            return
        when = when or timezone.now()
        # Plain QuerySet: the append-only one refuses update() by design.
        updated = models.QuerySet(model=LeadConsentText).filter(
            pk=self.pk, approved=False
        ).update(approved=True, approved_by=approved_by[:150], approved_at=when)
        if updated:
            self.approved, self.approved_by, self.approved_at = True, approved_by, when


class LeadConsentRecord(models.Model):
    """One consent a consumer gave or refused, as received.

    A refusal (checked=False) is a row too: "we asked and they said no" is
    evidence. A later revocation (STOP, a web opt-out) is a new row, never an
    edit of this one.

    `ip_address` and `user_agent` come from the calling Lambda's API Gateway
    request context, never from the browser's JSON body.
    """

    id = models.BigAutoField(primary_key=True)
    text = models.ForeignKey(
        LeadConsentText,
        on_delete=models.PROTECT,
        db_column="text_version",
        related_name="records",
    )
    kind = models.CharField(max_length=32, choices=ConsentKind.choices)
    text_hash = models.CharField(max_length=64)
    checked = models.BooleanField()
    client_timestamp = models.DateTimeField(
        help_text="When the consumer clicked, by their browser's clock."
    )
    received_at = models.DateTimeField(
        default=timezone.now, help_text="When this server stored it."
    )
    page_url = models.CharField(max_length=500, blank=True, default="")
    button_label = models.CharField(max_length=100, blank=True, default="")
    ip_address = models.GenericIPAddressField(protocol="both", null=True, blank=True)
    user_agent = models.TextField(blank=True, default="")
    user_id = models.IntegerField(
        null=True, blank=True, help_text="users.user_id when known (dashboard pulls)."
    )
    phone_e164 = models.CharField(
        max_length=16, blank=True, default="", help_text="The number a TCPA consent covers."
    )
    email = models.CharField(max_length=254, blank=True, default="")
    source = models.CharField(max_length=16, choices=ConsentSource.choices)
    request_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Caller's request id; ties the consents of one submit together.",
    )

    # --- Rep-attested consent (Quick Register). Blank/NULL on every record a
    # consumer gave on our own pages. On a rep-attested record `ip_address`
    # stays NULL: the consumer authorized off-platform, so there is no consumer
    # IP, and the rep's browser IP must never stand in for one. db_default
    # keeps a DEFAULT '' in Postgres, so an INSERT from code that predates
    # these columns (the migration is hand-applied before the deploy) still
    # succeeds -- the 0037 property_entries.source drift, not repeated.
    consent_method = models.CharField(
        max_length=16,
        choices=ConsentMethod.choices,
        blank=True,
        default="",
        db_default="",
        help_text="rep_attested when a rep swore to an off-platform authorization.",
    )
    authorization_method = models.CharField(
        max_length=16,
        choices=BorrowerAuthorizationMethod.choices,
        blank=True,
        default="",
        db_default="",
        help_text="How the borrower authorized: signed form, recorded call or e-sign.",
    )
    evidence_file_key = models.CharField(
        max_length=500,
        blank=True,
        default="",
        db_default="",
        help_text="Storage key of the uploaded evidence (private S3 object).",
    )
    evidence_file_name = models.CharField(
        max_length=255, blank=True, default="", db_default=""
    )
    evidence_file_sha256 = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text="SHA-256 of the uploaded bytes.",
    )
    evidence_url = models.CharField(
        max_length=500,
        blank=True,
        default="",
        db_default="",
        help_text="Link to the recording or e-sign envelope, as the rep pasted it.",
    )
    # Plain integer + username, not a ForeignKey: the rep table lives in the
    # for_auth database in production (same reason as approved_by above).
    rep_user_id = models.IntegerField(
        null=True, blank=True, help_text="auth_app InternalUser.id of the attesting rep."
    )
    # The attesting REP's request IP (Pre-Fi accepts it as ConsentIP for a
    # rep-attested pull; Salvador, 2026-10-20). Its own column so it can never
    # be read as the consumer's: ip_address above stays NULL on these records.
    attesting_rep_ip = models.GenericIPAddressField(
        protocol="both",
        null=True,
        blank=True,
        help_text="IP of the attesting rep's request. NOT the consumer's IP.",
    )
    # When the borrower authorized, as the rep entered it (a date, or date and
    # time for a recorded call). Sent to Pre-Fi as ConsentDate. The attestation
    # itself is client_timestamp / received_at.
    borrower_authorized_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the borrower authorized the pull (rep-entered).",
    )
    rep_username = models.CharField(
        max_length=150, blank=True, default="", db_default=""
    )

    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        db_table = "lead_consent_records"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(
                fields=["phone_e164", "kind", "-received_at"],
                name="idx_consent_phone_kind",
            ),
            models.Index(fields=["user_id"], name="idx_consent_user"),
        ]

    def __str__(self):
        return (
            f"LeadConsentRecord {self.pk} {self.kind} checked={self.checked} "
            f"user={self.user_id or '-'}"
        )

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("lead_consent_records rows are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("lead_consent_records rows are append-only.")


class ClientOwner(models.Model):
    """The rep who owns a client (Quick Register, Epic 1).

    Clients had no owner. Sidecar rather than a column on ``users``, which is
    ``managed = False`` and owned by the data pipeline, and whose field order
    is a positional contract (``_user_positional_data``). Same pattern as
    ``client_estimated_income``: ``user_id`` is a plain unique integer, no
    database constraint against ``users``.

    Set to the creating rep when a rep creates a client by hand (Quick
    Register, the full Add Client form). Clients imported by the pipeline have
    no row, which reads as "unowned" -- not as owned by whoever ran the import.
    """

    user_id = models.IntegerField(unique=True, help_text="users.user_id")
    # Plain integer + username: the rep table is in the for_auth database.
    owner_rep_id = models.IntegerField(help_text="auth_app InternalUser.id")
    owner_username = models.CharField(max_length=150)
    source = models.CharField(
        max_length=32, help_text="Where ownership was set, e.g. quick_register."
    )
    assigned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "client_owners"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["owner_rep_id"], name="idx_client_owner_rep"),
        ]

    def __str__(self):
        return f"ClientOwner user={self.user_id} rep={self.owner_username}"


# --- GV-02 (EXSTNGIMPL-481): lenders, broker companies, reps, AEs, roles ----
#
# The org model that God View (EXSTNGIMPL-479) and broker routing
# (EXSTNGIMPL-491) scope by. Every table here is new and owned by this app.
# People are referenced the same way ClientOwner does it: a plain integer
# user_id plus username, never a ForeignKey, because InternalUser lives in the
# for_auth database and these tables live in default.


class Lender(models.Model):
    """A wholesale lender. Configurable: the pilot names none yet."""

    name = models.CharField(max_length=200, unique=True)
    nmls_id = models.CharField(max_length=20, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "org_lenders"
        managed = True
        app_label = "sales_app"
        ordering = ["name"]

    def __str__(self):
        return self.name


class ChannelLabelled(models.Model):
    """BR-1: how a loan officer or broker company wins business (BR-6 sets it).

    "unclear" is stored rather than guessed when confidence is low.
    """

    CHANNEL_CHOICES = [
        ("dtc", "Direct to consumer"),
        ("relationship", "Relationship"),
        ("hybrid", "Hybrid"),
        ("unclear", "Unclear"),
    ]
    CHANNEL_SOURCE_CHOICES = [
        ("", "Not classified"),
        ("rules", "Rules"),
        ("jev", "Jev"),
        ("override", "Override"),
    ]

    channel_type = models.CharField(
        max_length=12, choices=CHANNEL_CHOICES, default="unclear"
    )
    channel_source = models.CharField(
        max_length=10, choices=CHANNEL_SOURCE_CHOICES, blank=True
    )
    channel_confidence = models.DecimalField(
        max_digits=4, decimal_places=3, null=True, blank=True
    )

    class Meta:
        abstract = True


class BrokerCompany(ChannelLabelled):
    """A broker company whose loan officers originate on the platform.

    GoodLoan is the platform, not a broker company, so it has no row here.
    """

    name = models.CharField(max_length=200, unique=True)
    nmls_id = models.CharField(max_length=20, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "org_broker_companies"
        managed = True
        app_label = "sales_app"
        ordering = ["name"]
        verbose_name_plural = "broker companies"

    def __str__(self):
        return self.name


class BrokerRep(ChannelLabelled):
    """A loan officer at a broker company (V3 role ``officer``)."""

    user_id = models.IntegerField(unique=True, help_text="auth_app InternalUser.id")
    username = models.CharField(max_length=150)
    full_name = models.CharField(max_length=200, blank=True)
    nmls_id = models.CharField(
        max_length=20, blank=True, help_text="The loan officer's personal NMLS ID."
    )
    broker_company = models.ForeignKey(
        BrokerCompany, on_delete=models.PROTECT, related_name="reps"
    )
    # OB-3 (EXSTNGIMPL-495): two-letter codes from US_STATES, e.g. ["FL", "TX"].
    licensed_states = models.JSONField(
        default=list,
        blank=True,
        help_text="States the loan officer is licensed in (two-letter codes).",
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "org_broker_reps"
        managed = True
        app_label = "sales_app"
        ordering = ["full_name", "username"]

    def __str__(self):
        return self.full_name or self.username

    @property
    def display_name(self):
        return self.full_name or self.username

    def is_licensed_in(self, state):
        return (state or "").upper() in self.licensed_states

    def clean(self):
        """An active loan officer needs an NMLS ID and at least one valid state."""
        from django.core.exceptions import ValidationError

        states = sorted({(s or "").strip().upper() for s in self.licensed_states or []})
        unknown = [s for s in states if s not in US_STATE_CODES]
        if unknown:
            raise ValidationError(
                {"licensed_states": f"Unknown state code(s): {', '.join(unknown)}."}
            )
        self.licensed_states = states
        if self.active and not self.nmls_id:
            raise ValidationError({"nmls_id": "An active loan officer needs an NMLS ID."})
        if self.active and not states:
            raise ValidationError(
                {"licensed_states": "An active loan officer needs a licensed state."}
            )


class AccountExecutive(models.Model):
    """A lender-side account executive (the AE; George in the pilot)."""

    user_id = models.IntegerField(unique=True, help_text="auth_app InternalUser.id")
    username = models.CharField(max_length=150)
    full_name = models.CharField(max_length=200, blank=True)
    lender = models.ForeignKey(
        Lender,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="account_executives",
        help_text="Empty until the pilot's lender is named.",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "org_account_executives"
        managed = True
        app_label = "sales_app"
        ordering = ["full_name", "username"]

    def __str__(self):
        return self.full_name or self.username


class AEAssignment(models.Model):
    """Which broker companies an AE covers."""

    account_executive = models.ForeignKey(
        AccountExecutive, on_delete=models.CASCADE, related_name="assignments"
    )
    broker_company = models.ForeignKey(
        BrokerCompany, on_delete=models.CASCADE, related_name="ae_assignments"
    )
    assigned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "org_ae_assignments"
        managed = True
        app_label = "sales_app"
        constraints = [
            models.UniqueConstraint(
                fields=["account_executive", "broker_company"],
                name="uniq_ae_broker_company",
            )
        ]

    def __str__(self):
        return f"{self.account_executive} -> {self.broker_company}"


class PlatformRole(models.Model):
    """Each person's role on the platform, which decides what they can see.

    Kept here rather than as a column on InternalUser because of the
    two-database split. V3 mapping: officer -> rep, manager -> broker_owner,
    processor -> processor; ae and lender are new. V3's telemarketer,
    lo-assistant and capital-markets roles get no row and see nothing through
    visible_opportunities for now (Salvador, 2026-10-21) -- see
    sales_app/org_scope.py.
    """

    ADMIN = "admin"
    BROKER_OWNER = "broker_owner"
    AE = "ae"
    REP = "rep"
    LENDER = "lender"
    PROCESSOR = "processor"
    ROLE_CHOICES = [
        (ADMIN, "GoodLoan admin"),
        (BROKER_OWNER, "Broker owner"),
        (AE, "Account executive"),
        (REP, "Loan officer"),
        (LENDER, "Lender"),
        (PROCESSOR, "Processor"),
    ]

    user_id = models.IntegerField(unique=True, help_text="auth_app InternalUser.id")
    username = models.CharField(max_length=150)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    broker_company = models.ForeignKey(
        BrokerCompany,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="platform_roles",
        help_text="Required for broker owners and processors.",
    )
    lender = models.ForeignKey(
        Lender,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="platform_roles",
        help_text="Required for lender users.",
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "org_platform_roles"
        managed = True
        app_label = "sales_app"

    def __str__(self):
        return f"{self.username} ({self.get_role_display()})"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.role == self.BROKER_OWNER and not self.broker_company_id:
            raise ValidationError("A broker owner needs a broker company.")
        if self.role == self.PROCESSOR and not self.broker_company_id:
            raise ValidationError("A processor needs a broker company.")
        if self.role == self.LENDER and not self.lender_id:
            raise ValidationError("A lender user needs a lender.")


# --- Broker routing (EXSTNGIMPL-491) ----------------------------------------
#
# BR-1 (EXSTNGIMPL-516): closed loans, campaigns, campaign targets and outreach
# actions. Pilot: OM Mortgage LLC ranks its own loan officers (BrokerRep);
# later a lender ranks broker companies, which Campaign.ranking_unit allows.
# Routing math lives in sales_app/routing/; scoping in sales_app/org_scope.py.

PRODUCT_CHOICES = [
    ("va_cash_out", "VA cash-out"),
    ("fha_cash_out", "FHA cash-out"),
    ("va_irrrl", "VA IRRRL"),
    ("conventional_cash_out", "Conventional cash-out"),
    ("second_lien", "Second lien"),
    ("other", "Other"),
]
PRODUCT_LABELS = dict(PRODUCT_CHOICES)


class ClosedLoan(models.Model):
    """One loan from a broker's closed-loan tape, de-identified.

    There is deliberately no field for a borrower's name, SSN, date of birth,
    street address, phone or email: the importer (BR-2) drops those columns
    before anything is stored. ZIP plus county is as close as location gets.
    A row with no broker_rep is in the review queue (its rep_nmls_id matched
    no loan officer).
    """

    PURPOSE_CHOICES = [
        ("purchase", "Purchase"),
        ("rate_term", "Rate/term refinance"),
        ("cash_out", "Cash-out refinance"),
    ]
    FUNDED = "funded"
    OUTCOME_CHOICES = [
        (FUNDED, "Funded"),
        ("withdrawn", "Withdrawn"),
        ("denied", "Denied"),
        ("in_process", "In process"),
    ]

    broker_company = models.ForeignKey(
        BrokerCompany, on_delete=models.PROTECT, related_name="closed_loans"
    )
    broker_rep = models.ForeignKey(
        BrokerRep,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="closed_loans",
        help_text="Empty while the row waits in the review queue.",
    )
    rep_nmls_id = models.CharField(
        max_length=20, blank=True, help_text="The loan officer's NMLS ID as on the tape."
    )
    lender = models.ForeignKey(
        Lender,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="closed_loans",
    )
    source_loan_id = models.CharField(
        max_length=64, blank=True, help_text="The tape's loan number, for re-imports."
    )
    product = models.CharField(max_length=30, choices=PRODUCT_CHOICES)
    program = models.CharField(max_length=40, blank=True)
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    fico_band = models.CharField(max_length=20, blank=True)
    ltv_band = models.CharField(max_length=20, blank=True)
    occupancy = models.CharField(max_length=20, blank=True)
    state = models.CharField(max_length=2)
    county = models.CharField(max_length=80, blank=True)
    zip_code = models.CharField(max_length=10, blank=True)
    submitted_on = models.DateField(null=True, blank=True)
    locked_on = models.DateField(null=True, blank=True)
    funded_on = models.DateField(null=True, blank=True)
    outcome = models.CharField(max_length=20, choices=OUTCOME_CHOICES)
    loan_import = models.ForeignKey(
        "LoanImport",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="closed_loans",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_closed_loans"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["broker_company", "product"]),
            models.Index(fields=["broker_rep", "product"]),
        ]

    def __str__(self):
        return f"{self.get_product_display()} {self.state} {self.amount}"


class Campaign(models.Model):
    """One production target and the loan officers (or brokers) chosen for it."""

    RANK_REP = "rep"
    RANK_BROKER_COMPANY = "broker_company"
    RANKING_UNIT_CHOICES = [
        (RANK_REP, "Loan officer (pilot)"),
        (RANK_BROKER_COMPANY, "Broker company"),
    ]
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("active", "Active"),
        ("closed", "Closed"),
    ]

    name = models.CharField(max_length=200)
    broker_company = models.ForeignKey(
        BrokerCompany,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="campaigns",
        help_text="Pilot: the company whose loan officers are ranked.",
    )
    lender = models.ForeignKey(
        Lender, on_delete=models.PROTECT, null=True, blank=True, related_name="campaigns"
    )
    ranking_unit = models.CharField(
        max_length=20, choices=RANKING_UNIT_CHOICES, default=RANK_REP
    )
    product = models.CharField(max_length=30, choices=PRODUCT_CHOICES)
    states = models.JSONField(default=list, blank=True, help_text='e.g. ["TX", "FL"]')
    counties = models.JSONField(
        default=list, blank=True, help_text='"ST:County" strings, e.g. ["TX:Harris"]'
    )
    min_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    max_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    min_fico = models.PositiveSmallIntegerField(null=True, blank=True)
    max_fico = models.PositiveSmallIntegerField(null=True, blank=True)
    max_ltv = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    goal_volume = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    goal_units = models.PositiveIntegerField(null=True, blank=True)
    start_date = models.DateField()
    end_date = models.DateField()
    weights = models.JSONField(
        default=dict, blank=True, help_text="Per-dimension weights; empty = defaults."
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="draft")
    # BR-8 (EXSTNGIMPL-524): fixed once by routing/lift.py draw_holdout().
    measurement_mode = models.CharField(
        max_length=10,
        choices=[("baseline", "Baseline (own prior 90 days)"), ("holdout", "Holdout")],
        blank=True,
    )
    holdout_seed = models.BigIntegerField(null=True, blank=True)
    measurement_fixed_at = models.DateTimeField(null=True, blank=True)
    # BR-11 (EXSTNGIMPL-527): set by routing/fair_lending.py check_campaign().
    fair_lending_flagged = models.BooleanField(default=False)
    fair_lending_findings = models.JSONField(default=list, blank=True)
    fair_lending_reason = models.TextField(blank=True)
    fair_lending_approved_by_user_id = models.IntegerField(null=True, blank=True)
    fair_lending_approved_by_username = models.CharField(max_length=150, blank=True)
    fair_lending_approved_at = models.DateTimeField(null=True, blank=True)
    created_by_user_id = models.IntegerField(null=True, blank=True)
    created_by_username = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "routing_campaigns"
        managed = True
        app_label = "sales_app"
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class CampaignTarget(models.Model):
    """A loan officer (or broker company) picked for a campaign, or held out."""

    TARGETED = "targeted"
    HOLDOUT = "holdout"
    GROUP_CHOICES = [(TARGETED, "Targeted"), (HOLDOUT, "Holdout")]

    campaign = models.ForeignKey(
        Campaign, on_delete=models.CASCADE, related_name="targets"
    )
    broker_rep = models.ForeignKey(
        BrokerRep,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="campaign_targets",
    )
    broker_company = models.ForeignKey(
        BrokerCompany,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="campaign_targets",
    )
    group = models.CharField(max_length=10, choices=GROUP_CHOICES, default=TARGETED)
    assigned_by_user_id = models.IntegerField(null=True, blank=True)
    assigned_by_username = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_campaign_targets"
        managed = True
        app_label = "sales_app"
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "broker_rep"],
                condition=models.Q(broker_rep__isnull=False),
                name="uniq_campaign_target_rep",
            ),
            models.UniqueConstraint(
                fields=["campaign", "broker_company"],
                condition=models.Q(broker_company__isnull=False),
                name="uniq_campaign_target_company",
            ),
        ]

    def __str__(self):
        return f"{self.campaign} / {self.broker_rep or self.broker_company} ({self.group})"


class OutreachAction(models.Model):
    """One logged action on a campaign: assign, export, draft or override."""

    ASSIGN = "assign"
    EXPORT = "export"
    DRAFT = "draft"
    OVERRIDE = "override"
    ACTION_CHOICES = [
        (ASSIGN, "Assigned"),
        (EXPORT, "Exported"),
        (DRAFT, "Drafted outreach"),
        (OVERRIDE, "Overrode rank or assignment"),
    ]

    campaign = models.ForeignKey(
        Campaign, on_delete=models.CASCADE, related_name="actions"
    )
    broker_rep = models.ForeignKey(
        BrokerRep,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="outreach_actions",
    )
    broker_company = models.ForeignKey(
        BrokerCompany,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="outreach_actions",
    )
    action = models.CharField(max_length=10, choices=ACTION_CHOICES)
    actor_user_id = models.IntegerField()
    actor_username = models.CharField(max_length=150)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_outreach_actions"
        managed = True
        app_label = "sales_app"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.actor_username} {self.action} {self.broker_rep or self.broker_company}"


# BR-2 (EXSTNGIMPL-517): closed-loan tape imports. See sales_app/routing/importer.py.


class LoanImportMapping(models.Model):
    """A saved column mapping for one tape source: ClosedLoan field -> header."""

    name = models.CharField(max_length=200, unique=True)
    broker_company = models.ForeignKey(
        BrokerCompany,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="import_mappings",
    )
    columns = models.JSONField(
        default=dict,
        blank=True,
        help_text='Field to file header, e.g. {"amount": "Loan Amount"}. '
        "A field left out is looked up by its own name.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "routing_import_mappings"
        managed = True
        app_label = "sales_app"
        ordering = ["name"]

    def __str__(self):
        return self.name


class LoanImport(models.Model):
    """One upload of a closed-loan tape and its validation report.

    The report names rejected rows by line and reason only, and dropped
    columns by header only: no borrower value is ever stored here.
    """

    broker_company = models.ForeignKey(
        BrokerCompany, on_delete=models.PROTECT, related_name="loan_imports"
    )
    mapping = models.ForeignKey(
        LoanImportMapping,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="imports",
    )
    file_name = models.CharField(max_length=255, blank=True)
    window_start = models.DateField(null=True, blank=True)
    window_end = models.DateField(null=True, blank=True)
    rows_total = models.PositiveIntegerField(default=0)
    rows_accepted = models.PositiveIntegerField(default=0)
    rows_rejected = models.PositiveIntegerField(default=0)
    rows_unmatched = models.PositiveIntegerField(default=0)
    dropped_columns = models.JSONField(default=list, blank=True)
    report = models.JSONField(default=dict, blank=True)
    uploaded_by_user_id = models.IntegerField(null=True, blank=True)
    uploaded_by_username = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_loan_imports"
        managed = True
        app_label = "sales_app"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.broker_company} {self.file_name} ({self.created_at:%Y-%m-%d})"


class ProductionProfile(models.Model):
    """BR-3 (EXSTNGIMPL-518): one loan officer's production for one product.

    ``product`` is a PRODUCT_CHOICES code, or "all" for every product. The
    figures live in ``metrics`` (see sales_app/routing/profiles.py for each
    definition). Rebuilt for the whole company after every import.
    """

    broker_company = models.ForeignKey(
        BrokerCompany, on_delete=models.CASCADE, related_name="production_profiles"
    )
    broker_rep = models.ForeignKey(
        BrokerRep,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="production_profiles",
    )
    product = models.CharField(max_length=30)
    as_of = models.DateField()
    metrics = models.JSONField(default=dict)
    computed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_production_profiles"
        managed = True
        app_label = "sales_app"
        constraints = [
            models.UniqueConstraint(
                fields=["broker_rep", "product"],
                condition=models.Q(broker_rep__isnull=False),
                name="uniq_profile_rep_product",
            )
        ]

    def __str__(self):
        return f"{self.broker_rep} {self.product} as of {self.as_of}"


class CampaignScore(models.Model):
    """BR-5 (EXSTNGIMPL-521): one eligible loan officer's stored fit inputs.

    ``dimensions`` holds the six 0-100 dimension scores (None where nothing
    can be measured) and ``facts`` the numbers the reasons quote. Weights are
    applied at read time (sales_app/routing/scoring.py), so re-weighting never
    recomputes these rows.
    """

    campaign = models.ForeignKey(
        Campaign, on_delete=models.CASCADE, related_name="scores"
    )
    broker_rep = models.ForeignKey(
        BrokerRep,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="campaign_scores",
    )
    broker_company = models.ForeignKey(
        BrokerCompany,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="campaign_scores",
    )
    dimensions = models.JSONField(default=dict)
    facts = models.JSONField(default=dict)
    building = models.BooleanField(default=False)
    computed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_campaign_scores"
        managed = True
        app_label = "sales_app"
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "broker_rep"],
                condition=models.Q(broker_rep__isnull=False),
                name="uniq_campaign_score_rep",
            )
        ]

    def __str__(self):
        return f"{self.campaign} / {self.broker_rep}"


class ChannelLabelLog(models.Model):
    """BR-6 (EXSTNGIMPL-522): every change to a channel label, with its source.

    Overrides carry the manager who made them; rules and Jev runs carry none.
    """

    broker_rep = models.ForeignKey(
        BrokerRep,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="channel_log",
    )
    broker_company = models.ForeignKey(
        BrokerCompany,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="channel_log",
    )
    old_type = models.CharField(max_length=12, blank=True)
    old_source = models.CharField(max_length=10, blank=True)
    old_confidence = models.DecimalField(max_digits=4, decimal_places=3, null=True, blank=True)
    new_type = models.CharField(max_length=12)
    new_source = models.CharField(max_length=10)
    new_confidence = models.DecimalField(max_digits=4, decimal_places=3, null=True, blank=True)
    actor_user_id = models.IntegerField(null=True, blank=True)
    actor_username = models.CharField(max_length=150, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_channel_label_log"
        managed = True
        app_label = "sales_app"
        ordering = ["-created_at"]

    def __str__(self):
        who = self.broker_rep or self.broker_company
        return f"{who}: {self.old_type} -> {self.new_type} ({self.new_source})"


class RankFeedback(models.Model):
    """BR-12 (EXSTNGIMPL-528): a "rank wrong" mark or an override, with a reason.

    Snapshots the row's rank, fit score, dimensions and weights at the time,
    so the weight review can attribute it to a dimension later.
    """

    RANK_WRONG = "rank_wrong"
    OVERRIDE = "override"
    KIND_CHOICES = [(RANK_WRONG, "Rank wrong"), (OVERRIDE, "Override")]
    REASON_CHOICES = [
        ("stronger", "Knows the loan officer is stronger than ranked"),
        ("weaker", "Knows the loan officer is weaker than ranked"),
        ("capacity", "Capacity"),
        ("licensing", "Licensing"),
        ("other", "Other"),
    ]

    campaign = models.ForeignKey(
        Campaign, on_delete=models.CASCADE, related_name="feedback"
    )
    broker_rep = models.ForeignKey(
        BrokerRep,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="rank_feedback",
    )
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default=RANK_WRONG)
    reason = models.CharField(max_length=12, choices=REASON_CHOICES)
    text = models.TextField(blank=True)
    rank_at_mark = models.PositiveIntegerField(null=True, blank=True)
    fit_score_at_mark = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True
    )
    dimensions_at_mark = models.JSONField(default=dict, blank=True)
    weights_at_mark = models.JSONField(default=dict, blank=True)
    actor_user_id = models.IntegerField()
    actor_username = models.CharField(max_length=150)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_rank_feedback"
        managed = True
        app_label = "sales_app"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.actor_username}: {self.broker_rep} {self.reason}"


class RoutingWeightChange(models.Model):
    """BR-12: the default fit-score weights an admin applied, with who and when.

    The newest row is the default for every campaign without its own weights.
    """

    old_weights = models.JSONField(default=dict)
    new_weights = models.JSONField(default=dict)
    note = models.TextField(blank=True)
    applied_by_user_id = models.IntegerField()
    applied_by_username = models.CharField(max_length=150)
    applied_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "routing_weight_changes"
        managed = True
        app_label = "sales_app"
        ordering = ["-applied_at", "-pk"]

    def __str__(self):
        return f"{self.applied_by_username} {self.applied_at:%Y-%m-%d}"


# --- Consent basis for AUTOMATIC soft pulls (Salvador, 2026-10-26) ----------
#
# A pull nobody clicked -- one the lien reconciliation or the confidence score
# asks for when it is unsure -- needs a permissible purpose that does not come
# from a borrower ticking a box on a call. Two qualify: we hold the servicing
# rights (Portfolio), or the lead gave written FCRA consent we can name by
# version and date (Opted-in lead). Everyone else gets a rep task instead of a
# pull: see sales_app/auto_soft_pull.py. Rep-run and client-run pulls carry
# their own consent and are not gated by this.


class ClientConsentBasis(models.Model):
    """Why we may soft-pull this client without a rep or the client asking.

    Sidecar, like ClientOwner: ``users`` is ``managed = False``. A client with
    no row has basis NONE -- the pipeline creates users without telling us, so
    absence has to mean "no basis" whether or not a row was ever written.
    """

    class Basis(models.TextChoices):
        NONE = "none", "None"
        PORTFOLIO = "portfolio", "Portfolio (servicing rights)"
        OPTED_IN = "opted_in", "Opted-in lead (written FCRA consent)"

    user_id = models.IntegerField(unique=True, help_text="users.user_id")
    basis = models.CharField(
        max_length=16, choices=Basis.choices, default=Basis.NONE, db_default=Basis.NONE
    )
    # Opted-in only: which consent text the lead signed, and when. Required for
    # that basis by the constraint below; blank for the other two.
    consent_version = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="Consent text version the lead signed (matches prefi disclaimer_version).",
    )
    consent_date = models.DateTimeField(null=True, blank=True)
    set_by = models.CharField(max_length=150, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "client_consent_basis"
        managed = True
        app_label = "sales_app"
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(basis="opted_in")
                | (~models.Q(consent_version="") & models.Q(consent_date__isnull=False)),
                name="consent_basis_opted_in_has_version_and_date",
            ),
        ]

    def __str__(self):
        return f"ClientConsentBasis user={self.user_id} {self.basis}"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.basis == self.Basis.OPTED_IN and not (
            self.consent_version and self.consent_date
        ):
            raise ValidationError(
                "An opted-in lead needs the consent version and date."
            )

    @property
    def allows_automatic_pull(self):
        return self.basis in (self.Basis.PORTFOLIO, self.Basis.OPTED_IN)

    @classmethod
    def for_user(cls, user_id):
        """The client's basis; an unsaved NONE row when they have none."""
        return cls.objects.filter(user_id=user_id).first() or cls(user_id=user_id)


class SoftPullConsentTask(models.Model):
    """A rep to-do: an automatic soft pull was wanted but the client has no
    consent basis, so nothing was pulled. One open task per client; a second
    trigger while it is open adds nothing."""

    user_id = models.IntegerField(help_text="users.user_id")
    reason = models.CharField(
        max_length=64, help_text="What asked for the pull, e.g. lien_reconciliation."
    )
    # The client's owner when there is one (ClientOwner), so the task lands
    # with someone; blank means unowned.
    owner_username = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = "soft_pull_consent_tasks"
        managed = True
        app_label = "sales_app"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user_id"],
                condition=models.Q(resolved_at__isnull=True),
                name="uniq_open_soft_pull_consent_task",
            ),
        ]

    def __str__(self):
        return f"SoftPullConsentTask user={self.user_id} {self.reason}"


class MasterMismoFile(models.Model):
    """The master MISMO 3.6 lien file for one client (sales_app/master_mismo.py).

    The title reconciled with the credit file (lien_recon), mapped to MISMO.
    The ARIVE export reads it; the engine does not. One row per client,
    rebuilt in place, like PropertyRecord: it describes the liens now.
    """

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(unique=True, help_text="FK to users.user_id")
    built_at = models.DateTimeField(auto_now=True)
    as_of = models.DateField(help_text="The credit file's date the liens were reconciled on.")
    source = models.CharField(max_length=20, help_text="bureau or soft_pull: what the balances came from.")
    title_fetched_at = models.DateTimeField(null=True, blank=True)
    document = models.JSONField(help_text="The export's mortgages contract, with the reconciliation's evidence.")
    xml = models.TextField(help_text="The same liens as a MISMO 3.6 DEAL fragment.")

    class Meta:
        db_table = "master_mismo_file"


class PortalSetting(models.Model):
    """An on/off switch an admin flips in /admin/, without a deploy.

    First used for the borrower DSCR dashboard (EXSTNGIMPL-399). Read through
    is_on(), which treats a missing row -- and a missing table, since deploy
    never runs migrate -- as off: a switch nobody has turned on stays off.
    """

    BORROWER_DSCR_DASHBOARD = "borrower_dscr_dashboard"

    key = models.CharField(max_length=64, primary_key=True)
    enabled = models.BooleanField(default=False)
    note = models.CharField(max_length=255, blank=True, default="")
    updated_by = models.CharField(max_length=150, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "portal_settings"
        managed = True
        app_label = "sales_app"

    def __str__(self):
        return f"{self.key}: {'on' if self.enabled else 'off'}"

    @classmethod
    def is_on(cls, key):
        try:
            with transaction.atomic():
                return cls.objects.filter(key=key, enabled=True).exists()
        except DatabaseError:
            # Read inside a savepoint, so a missing table does not poison the
            # caller's transaction. Not applied yet means not switched on.
            return False
