"""
Printed book / rebuttal copy packs (EXSTNGIMPL-233, EXSTNGIMPL-257).

Mirrors EXSTNGIMPL-179 dashboard copy rules for DSCR clients (level 5).

EXSTNGIMPL-337: every level now resolves through an explicit map, and the
default is Conventional. Before that, ``"va"`` was the catch-all return, so
HELOC (level 4), Purchase (level 7) and a NULL level all received copy telling
the client to use a VA loan they do not hold -- 17,113 clients, 7.6% of the
book. Conventional was additionally carved out for the book only, which is why
one client's book read correctly while every letter, spread and email did not.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Optional, Union

from sales_app.client_types import (
    LEVEL_CASHOUT,
    LEVEL_CASHOUT_GENERAL,
    LEVEL_CONVENTIONAL,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_IRRRL,
    is_irrrl_level,
    LEVEL_PURCHASE,
    is_dscr_level,
)

PrintVariant = str  # "va" | "fha" | "dscr" | "conventional"

EMAIL_PROCESS_IMPACT_STANDARD = (
    "We offer a simple, stress-free, and quick process. We will handle the "
    "heavy lifting, ensuring minimal impact on your daily schedule."
)
EMAIL_ESCROW_NOTE_STANDARD = (
    "In addition to your cash-out proceeds, you will receive a full escrow "
    "refund check based on your remaining escrow balance at closing."
)

# Which copy pack each level gets. Exhaustive on purpose: a level missing from
# this map falls to DEFAULT_PRINT_VARIANT, never to VA.
#
# HELOC and Purchase map to Conventional per jane on EXSTNGIMPL-337 (2026-09-09):
# "anything that doesn't have its own logic can fall back to Conventional". Both
# are expected to gain their own packs later; when they do, change them here.
_LEVEL_TO_VARIANT: dict[int, PrintVariant] = {
    LEVEL_CASHOUT: "va",  # client holds a VA loan
    LEVEL_IRRRL: "va",  # an IRRRL refinances a VA loan
    LEVEL_FHA: "fha",
    LEVEL_HELOC: "conventional",
    LEVEL_CONVENTIONAL: "conventional",
    LEVEL_PURCHASE: "conventional",
    # EXSTNGIMPL-339. The general cash-out is non-VA by definition, so it takes
    # the program-neutral pack on every document -- not the "va" this map
    # replaced as the catch-all.
    LEVEL_CASHOUT_GENERAL: "conventional",
}

# The pack for a level we do not recognise, including NULL.
#
# jane, EXSTNGIMPL-337: Conventional "can also be the default for null/undefined
# cases and basically work as our base category". It is also the only pack that
# names no program -- the FHA pack asserts FHA in 8 keys, including an
# FHA-branded image -- so nothing in it can be false for a client whose product
# we do not know.
#
# It must never be "va": a level we cannot read is not evidence of a veteran,
# and 10,914 clients with a NULL level were being told otherwise.
DEFAULT_PRINT_VARIANT: PrintVariant = "conventional"


def resolve_print_variant(
    level: Optional[Union[int, str]],
    *,
    for_pdf_book: bool = False,
) -> PrintVariant:
    """The copy pack for ``level``. Total: every input returns a pack.

    ``for_pdf_book`` is accepted and ignored. It used to gate the Conventional
    pack to the book alone, which is the defect this ticket fixes -- the same
    client cannot be Conventional in a book and VA in a letter. The parameter
    stays for one release so the 45 ``prepare_book_context`` call sites need not
    change in the same commit; ``test_for_pdf_book_no_longer_changes_anything``
    pins that it makes no difference.
    """
    if is_dscr_level(level):
        return "dscr"
    try:
        return _LEVEL_TO_VARIANT[int(level)]
    except (TypeError, ValueError, KeyError):
        # TypeError/ValueError: None, "" or a non-numeric string such as "DSCR".
        # KeyError: a numeric level nobody has mapped yet.
        return DEFAULT_PRINT_VARIANT


def _va_copy() -> dict[str, Any]:
    return {
        "benefit_title": "VA Benefit Analysis",
        # EXSTNGIMPL-337. The bare product name, for sentences that name it
        # inline ("Use your ___ to pay it off"). Values are the wording the
        # templates already carried on both sides of their client_type == 3
        # guards, lifted here rather than reworded.
        "product_name": "VA Loan",
        "about_audience": "veterans",
        "about_platform_audience": "our nation's veterans",
        "about_strategy": (
            "We've developed proven strategies that leverage your VA entitlement to help "
            "you build a plan with a lower payment, a shorter timeline, and thousands in "
            "interest eliminated, without raising your monthly budget."
        ),
        # The plaque reads "WE SUPPORT OUR VETERANS" -- apt for levels 1-2, who
        # hold a VA loan, and wrong for everyone else. The non-veteran
        # variant (images/flag-fha.png, "PROUDLY MADE IN AMERICA") already
        # exists; despite the filename its content is program-neutral, so
        # the three non-VA packs override this key with it. EXSTNGIMPL-337.
        "about_flag_image": "images/one-page/flag.png",
        "about_disclaimer": (
            "Not affiliated with or endorsed by the U.S. Department of Veterans Affairs or "
            "any government agency. Results shown are estimates based on available data and "
            "assumptions; actual terms, savings, and payoff timing depend on eligibility, "
            "rates, fees, and verified information. Mortgage loans are offered through OM "
            "Mortgage LLC (NMLS #1972491) subject to VA eligibility and lender underwriting."
        ),
        "snapshot_debt_outside": "VA loan",
        "first_mortgage_balance_label": "FIRST MORTGAGE BALANCE",
        "non_mortgage_debt_label": "TOTAL NON-VA MORTGAGE DEBT",
        "first_mortgage_payment_label": "FIRST MORTGAGE PAYMENT",
        "title_records_desc": (
            "We use these public records to help establish baselines and cross-reference our models with recorded facts — like your home’s value, mortgage balance, and ownership history."
        ),
        "snapshot_page_disclaimer": (
            "Results vary by credit, income, property, VA eligibility, appraisal, title, and underwriting. Figures shown are estimates based on prescreen/public data and<br>are verified with your full credit report and documentation; not a guarantee of savings, timing, or valuation. Prescreen opt-out details are on the Legal page."
        ),
        "rising_costs_title": "Rising Costs Since You Bought Your Home:",
        "rising_costs_debt_prefix": "your non-VA debt is about",
        "equity_monthly_suffix": "in home equity monthly",
        "property_value_title": "Your Home's Value Has Grown. So Has Your Opportunity.",
        "property_value_intro": "Since purchasing your home in",
        "property_value_equity_phrase": "estimated home equity",
        "builds_equity_phrase": "home equity",
        "pay_off_high_cost_lead": "Use your VA loan to pay off high-cost",
        "property_value_footer": "Home value and equity are estimates.",
        "monthly_savings_explanation": (
            "GoodLoan lowers your monthly payment while giving you extra tax savings. The lower payment comes from using your VA loan, which typically offers the most affordable monthly payments. The tax savings come from the fact that home loan interest is generally tax deductible."
        ),
        "yearly_equity_subtitle": "Yearly Home Equity Building",
        "yearly_equity_intro": (
            "GoodLoan can help you speed up how quickly you build equity in your home. "
            "You can combine the principal payments you make on your mortgage with the "
            "monthly savings created by consolidating your debts to grow home equity faster."
        ),
        "current_equity_created_label": "CURRENT HOME EQUITY CREATED MONTHLY",
        "in_equity_per_month": "In Home Equity Per Month",
        "pro_tip_own_word": "home",
        "super_low_subtitle": "For many homeowners.",
        "debt_outside_loan_phrase": "VA loan",
        "backed_goodloan_subtitle": "What Can A VA Backed GoodLoan Do For You?",
        "cash_available_access": (
            "Your VA loan helps you access up to 100%* of your home's value"
        ),
        "cash_available_use_title": "Use it any way you like",
        "cash_available_use_desc": (
            "Renovate the kitchen, pay tuition, or build a fund. VA cash-out proceeds can "
            "generally be used however you choose."
        ),
        "cash_available_eligibility": "*Subject to VA eligibility and underwriting.",
        "cash_available_unlocked": "Your VA Benefit, Fully Unlocked",
        "cash_available_unlocked_alt": "",
        "laurel_equity_annual": "Home Equity Created Annually",
        "specialists_cta": "We have VA loan specialists ready to talk to you.",
        "email_process_impact": EMAIL_PROCESS_IMPACT_STANDARD,
        "email_escrow_note": EMAIL_ESCROW_NOTE_STANDARD,
        "cash_page_disclaimer": (
            "*Up to 100% financing may be available for qualified VA borrowers; limits and conditions apply (eligibility, entitlement, appraisal, underwriting, and <br>program guidelines). All figures shown are modeled estimates for illustration and may change after verification (credit, income, VA eligibility/<br>entitlement, appraisal, underwriting, and program guidelines). Taxes shown are estimates and not tax advice."
        ),
        "make_it_happen_intro": (
            "You've just seen how GoodLoan can make a big difference by lowering your "
            "payments, building home equity faster, and freeing up cash each month. But you "
            'might be asking: "How does a VA-backed loan actually do all that?"'
        ),
        "expect_equity_access": "Access Up to 100% of Your Home's Equity",
        "expect_card_rate_title": "VA-Backed Fixed-Rate<br>Options",
        "expect_card_rate_image": "images/one-page/circle-flag.png",
        "faq_heart_image": "images/faq-heart.png",
        "people_over_desc": (
            "VA lending is our specialty and our responsibility. Founded by industry pros, "
            "our mission is to turn an earned benefit into real wealth-building power. "
            "Thousands of loans closed, average funding in 21 days, and we're still "
            "learning, refining, and sharing what works so every veteran can do more with "
            "the money they already earned."
        ),
        "george_bio": (
            "VA Home loan expert.<br>Top Mortgage producer since 2016. Former federal "
            "whistleblower."
        ),
        "david_bio": (
            "VA Mortgage Subject Matter Expert (SME). 25+ years of Mortgage experience."
        ),
        "executive_vp_role": "Executive Vice President of VA Loan Production",
        "lender_badge": "Logged In MERS® Authorized VA & FHA Lender",
        "tax_deduction_proceeds_clause": (
            "especially when loan proceeds are used toward the home, in line with current "
            "IRS guidelines."
        ),
        "cash_available_property_intro": (
            "If your home is worth more today than when you bought it, you may be able to "
            "access some of that equity as cash without selling."
        ),
        "highlights_cash_available_caption": (
            "May access up to 100% of your home's value (eligibility applies)"
        ),
        "highlights_property_value_line": (
            "May access up to 100% of your home's value (eligibility applies)"
        ),
        "rebuttal_equity_footer": "in home equity",
        "rebuttal_equity_monthly_footer": "In Home equity monthly",
        "rebuttal_equity_building_text": (
            "Our strategy helps you break the debt cycle by saving you money each month, "
            "building home equity much faster and taking advantage of tax benefits."
        ),
        "rebuttal_page_disclaimer": (
            "Estimates shown are scenario-based and depend on verified balances, rates, "
            "fees, credit, income, property, VA eligibility, and underwriting. Results "
            "are not guaranteed."
        ),
        "rebuttal_footer_disclaimer": (
            "Not affiliated with or endorsed by the U.S. Department of Veterans<br> "
            "Affairs or any government agency."
        ),
        "rebuttal_highlights_equity_label": "yearly<br> home<br> equity",
        "mortgage_row_label": "1st Mortgage",
        "mortgage_row_label_lower": "1st mortgage",
        "footer_agency_disclaimer": (
            "Not affiliated with or endorsed by the U.S. Department of Veterans Affairs "
            "or any government agency. GoodLoan.ai"
        ),
    }


def _fha_copy() -> dict[str, Any]:
    copy = deepcopy(_va_copy())
    copy.update(
        {
            "benefit_title": "Home Loan Benefit Analysis",
            "product_name": "home loan",
            "about_flag_image": "images/flag-fha.png",
            # EXSTNGIMPL-337: inherited the VA pack's "Not affiliated with ...
            # Department of Veterans Affairs" line, which is the wrong agency to
            # disclaim on a non-VA document. Wording approved by jane
            # (2026-09-09, "yes, reuse") and taken from EXSTNGIMPL-338 item 2 so
            # the print pack and the dashboard say the same thing.
            #
            # Reaches no template today -- this key is not referenced anywhere --
            # so this is correctness for whenever it is wired, not a live fix.
            "footer_agency_disclaimer": (
                "Eligibility and loan terms are determined by program guidelines "
                "and lender underwriting."
            ),
            "about_audience": "homeowners",
            "about_platform_audience": "our nation's homeowners",
            "about_strategy": (
                "We've developed proven strategies that leverage your federally backed "
                "home loans to help you build a plan with a lower payment, a shorter "
                "timeline, and thousands in interest eliminated, without raising your "
                "monthly budget."
            ),
            "about_disclaimer": (
                "Results shown are estimates based on available data and assumptions; "
                "actual terms, savings, and payoff timing depend on eligibility, rates, "
                "fees, and verified information. Mortgage loans are offered through OM "
                "Mortgage LLC (NMLS #1972491) subject to FHA eligibility and lender "
                "underwriting."
            ),
            "snapshot_debt_outside": "mortgage",
            "non_mortgage_debt_label": "TOTAL NON-MORTGAGE DEBT",
            # EXSTNGIMPL-337: said "VA eligibility" on FHA documents. Not an
            # inherited string -- this pack always overrode the key and simply
            # kept the VA wording, which is why it read as identical to the VA
            # pack. The conventional and DSCR packs already name their own
            # program in this sentence; this matches them.
            "snapshot_page_disclaimer": (
                "Results vary by credit, income, property, FHA eligibility, appraisal, title, and underwriting. Figures shown are estimates based on prescreen/public data and<br>are verified with your full credit report and documentation; not a guarantee of savings, timing, or valuation. Prescreen opt-out details are on the Legal page."
            ),
            "rising_costs_debt_prefix": "your non-mortgage debt is about",
            "pay_off_high_cost_lead": "Use a home loan to pay off high-cost",
            "monthly_savings_explanation": (
                "The lower payment comes from using your home loan, which typically offers "
                "affordable monthly payments. The tax savings come from the fact that "
                "home loan interest is generally tax deductible."
            ),
            "debt_outside_loan_phrase": "mortgage",
            "backed_goodloan_subtitle": "What Can A GoodLoan Do For You?",
            "cash_available_access": (
                "Your GoodLoan helps you access up to 80%* of your home's value"
            ),
            "cash_available_use_desc": (
                "Renovate the kitchen, pay tuition, or build a fund. GL cash-out proceeds "
                "can generally be used however you choose."
            ),
            "cash_available_eligibility": "*Subject to FHA eligibility and underwriting.",
            "cash_available_unlocked": "",
            "cash_available_unlocked_alt": "Unlock The Power of Your Home Equity",
            "specialists_cta": "Home loan specialists are ready to talk to you.",
            "cash_page_disclaimer": (
                "*Up to 80% financing may be available for qualified FHA borrowers; limits "
                "and conditions apply (eligibility, appraisal, underwriting, and program "
                "guidelines). All figures shown are modeled estimates for illustration and "
                "may change after verification. Taxes shown are estimates and not tax advice."
            ),
            "make_it_happen_intro": (
                "You've just seen how GoodLoan can make a big difference by lowering your "
                "payments, building home equity faster, and freeing up cash each month. But "
                'you might be asking: "How does a Goodloan actually do all that?"'
            ),
            "expect_equity_access": "Access Up to 80% of Your Home's Equity",
            "expect_card_rate_title": "No ARMs. Fixed Rates.<br>Always",
            "expect_card_rate_image": "images/expect-fha.png",
            "highlights_cash_available_caption": (
                "May access up to 80% of your home's value (eligibility applies)"
            ),
            "highlights_property_value_line": (
                "May access up to 80% of your home's value (eligibility applies)"
            ),
            "people_over_desc": (
                "Home equity solutions are our specialty—and our responsibility. Founded by "
                "industry pros, our mission is to turn an earned benefit into real "
                "wealth-building power. Thousands of loans closed, average funding in 21 "
                "days, and we're still learning, refining, and sharing what works so every "
                "homeowner can do more with the money they already earned."
            ),
            "george_bio": (
                "Home Loan expert.<br>Top Mortgage producer since 2016. Former federal "
                "whistleblower."
            ),
            "david_bio": (
                "Home Loan Subject Matter Expert (SME). 25+ years of Mortgage experience."
            ),
            "executive_vp_role": "Executive Vice President of Loan Production",
            "rebuttal_page_disclaimer": (
                "Estimates shown are scenario-based and depend on verified balances, rates, "
                "fees, credit, income, property, FHA eligibility, and underwriting. "
                "Results are not guaranteed."
            ),
            "rebuttal_footer_disclaimer": (
                "GoodLoan.ai is a licensed trade name of OM Mortgage LLC (NMLS #1972491). "
                "FHA loans are subject to eligibility and underwriting."
            ),
            "email_process_impact": EMAIL_PROCESS_IMPACT_STANDARD,
            "email_escrow_note": EMAIL_ESCROW_NOTE_STANDARD,
        }
    )
    return copy


def _dscr_copy() -> dict[str, Any]:
    copy = deepcopy(_va_copy())
    copy.update(
        {
            "benefit_title": "DSCR Benefit Analysis",
            "product_name": "DSCR loan",
            "about_flag_image": "images/flag-fha.png",
            "about_audience": "property owners and real-estate investors",
            "about_platform_audience": (
                "our nation's property owners and real-estate investors"
            ),
            "about_strategy": (
                "We've developed proven strategies tailored to your mortgage and property "
                "position to help you build a plan with a lower total monthly obligation, "
                "a shorter timeline, and thousands in interest eliminated, without raising "
                "your monthly budget."
            ),
            "about_disclaimer": (
                "Results shown are estimates based on available data and assumptions; "
                "actual terms, savings, and payoff timing depend on eligibility, rates, "
                "fees, property review, and verified information. Mortgage loans are "
                "offered through OM Mortgage LLC (NMLS #1972491) subject to DSCR "
                "underwriting and lender guidelines."
            ),
            "snapshot_debt_outside": "mortgage",
            "first_mortgage_balance_label": "PRIMARY MORTGAGE BALANCE",
            "non_mortgage_debt_label": "TOTAL NON-MORTGAGE DEBT",
            "first_mortgage_payment_label": "PRIMARY MORTGAGE PAYMENT",
            "title_records_desc": (
                "We use these public records to help establish baselines and cross-reference our models with recorded facts — like your property value, mortgage "
                "balance, and ownership history."
            ),
            "snapshot_page_disclaimer": (
                "Results vary by credit, income, property, DSCR eligibility, appraisal, title, and underwriting. Figures shown are estimates based on prescreen/public data and<br>are verified with your full credit report and documentation; not a guarantee of savings, timing, or valuation. Prescreen opt-out details are on the Legal page."
            ),
            "rising_costs_title": "Rising Costs Since You Financed This Property:",
            "rising_costs_debt_prefix": "your non-mortgage debt is about",
            "equity_monthly_suffix": "in property equity monthly",
            "property_value_title": (
                "Your Property Value Has Grown. So Has Your Opportunity."
            ),
            "property_value_intro": "Since financing this property in",
            "property_value_equity_phrase": "estimated property equity",
            "builds_equity_phrase": "property equity",
            "pay_off_high_cost_lead": (
                "Use a DSCR loan structure to restructure high-cost"
            ),
            "property_value_footer": "Property value and equity are estimates.",
            "monthly_savings_explanation": (
                "The lower payment comes from using a DSCR loan structure designed around "
                "property cash flow and mortgage efficiency. The tax savings may come from "
                "the fact that mortgage interest can be deductible depending on how the "
                "property is held and how the proceeds are used."
            ),
            "yearly_equity_subtitle": "Yearly Property Equity Building",
            "yearly_equity_intro": (
                "GoodLoan can help you build equity across your real estate faster.<br>"
                "You can combine principal paydown on your mortgages with the monthly <br> savings "
                "created by a better loan structure to grow real-estate <br>equity faster."
            ),
            "current_equity_created_label": "CURRENT PROPERTY EQUITY CREATED MONTHLY",
            "in_equity_per_month": "In Property Equity Per Month",
            "pro_tip_own_word": "property",
            "super_low_subtitle": "For many property owners and investors.",
            "debt_outside_loan_phrase": "primary mortgage",
            "backed_goodloan_subtitle": "What Can A DSCR-Backed GoodLoan Do For You?",
            "cash_available_access": (
                "Your DSCR loan structure can help you access up to 100%* of your "
                "property's value"
            ),
            "cash_available_use_title": "Use It Per Your Loan Agreement",
            "cash_available_use_desc": (
                "Cash-out proceeds can generally be used per the terms of your DSCR loan. "
                "Investment-property and business-purpose lending rules may apply."
            ),
            "cash_available_eligibility": "*SUBJECT TO DSCR ELIGIBILITY AND UNDERWRITING.",
            "cash_available_unlocked": "Your DSCR Opportunity, Fully Unlocked",
            "laurel_equity_annual": "Property Equity Created Annually",
            "specialists_cta": "We have DSCR loan specialists ready to talk to you.",
            "email_process_impact": (
                "We offer a simple, stress-free, and quick process. We will handle "
                "the heavy lifting, ensuring minimal impact on your schedule and no "
                "interruption to your tenants."
            ),
            "email_escrow_note": (
                "You will also receive a full escrow refund check based on your "
                "remaining escrow balance at closing."
            ),
            "cash_page_disclaimer": (
                "*Up to 100% financing may be available for qualified DSCR borrowers; limits and conditions apply (DSCR ratio, property eligibility, appraisal, <br>underwriting, and program guidelines). All figures shown are modeled estimates for illustration and may change after verification (credit, income,<br> DSCR eligibility, appraisal, underwriting, and program guidelines). Taxes shown are estimates and not tax advice."
            ),
            "make_it_happen_intro": (
                "You've just seen how GoodLoan can make a big difference by lowering your "
                "payments, building property equity faster, and freeing up cash each "
                'month. But you might be asking: "How does a DSCR-backed loan actually '
                'do all that?"'
            ),
            "expect_equity_access": "Access Up to 100% of Your Property's Equity",
            "expect_card_rate_title": "DSCR Fixed-Rate<br>Options",
            "expect_card_rate_image": "images/expect-home.png",
            "faq_heart_image": "images/expect-balloon.png",
            "people_over_desc": (
                "Mortgage and DSCR lending is our specialty. Founded by industry pros, our "
                "mission is to help property owners and investors put their real estate "
                "to work. Thousands of loans closed, average funding in 21 days, and "
                "we're still learning, refining, and sharing what works so every property "
                "owner can do more with the equity they've built."
            ),
            "george_bio": (
                "Mortgage Strategy Expert.<br>Top Mortgage Producer Since 2016. Former "
                "Federal Whistleblower."
            ),
            "david_bio": (
                "Mortgage Subject Matter Expert (SME). 25+ Years Of Mortgage Experience."
            ),
            "executive_vp_role": "Executive Vice President of Loan Production",
            "lender_badge": (
                "Logged In MERS® Authorized DSCR / Conventional / FHA / VA Lender"
            ),
            "tax_deduction_proceeds_clause": (
                "especially when loan proceeds are used toward the property, subject to "
                "current IRS guidelines and how the property is held."
            ),
            "cash_available_property_intro": (
                "If your property is worth more today than when you financed it, you may "
                "be able to access some of that equity as cash without selling."
            ),
            "highlights_property_value_line": (
                "May access up to 100% of your property's value (DSCR eligibility applies)"
            ),
            "rebuttal_equity_footer": "in property equity",
            "rebuttal_equity_monthly_footer": "IN PROPERTY EQUITY MONTHLY",
            "rebuttal_equity_building_text": (
                "Our strategy helps you break the debt cycle by saving you money each "
                "month, building property equity much faster and taking advantage of tax "
                "benefits."
            ),
            "rebuttal_page_disclaimer": (
                "Estimates shown are scenario-based and depend on verified balances, "
                "rates, fees, credit, income, property, DSCR eligibility, and "
                "underwriting. Results are not guaranteed."
            ),
            "rebuttal_footer_disclaimer": (
                "GoodLoan.ai is a licensed trade name of OM Mortgage LLC (NMLS #1972491). "
                "DSCR loans are subject to property cash-flow review, eligibility, and "
                "underwriting."
            ),
            "rebuttal_highlights_equity_label": "yearly<br> property<br> equity",
            "mortgage_row_label": "Primary Mortgage",
            "mortgage_row_label_lower": "primary mortgage",
            "footer_agency_disclaimer": (
                "GoodLoan.ai is a licensed trade name of OM Mortgage LLC (NMLS #1972491). "
                "DSCR loans are subject to property cash-flow review, eligibility, and "
                "underwriting."
            ),
        }
    )
    return copy


def _conventional_copy() -> dict[str, Any]:
    copy = deepcopy(_fha_copy())
    copy.update(
        {
            "benefit_title": "Home Equity Analysis",
            "product_name": "home loan",
            "about_flag_image": "images/flag-fha.png",
            # EXSTNGIMPL-337: inherited the VA pack's "Not affiliated with ...
            # Department of Veterans Affairs" line, which is the wrong agency to
            # disclaim on a non-VA document. Wording approved by jane
            # (2026-09-09, "yes, reuse") and taken from EXSTNGIMPL-338 item 2 so
            # the print pack and the dashboard say the same thing.
            #
            # Reaches no template today -- this key is not referenced anywhere --
            # so this is correctness for whenever it is wired, not a live fix.
            "footer_agency_disclaimer": (
                "Eligibility and loan terms are determined by program guidelines "
                "and lender underwriting."
            ),
            "about_platform_audience": "homeowners across America",
            "about_strategy": (
                "We've developed proven strategies that leverage the equity you've built "
                "to help you build a plan with a lower payment, a shorter timeline, and "
                "thousands in interest eliminated, without raising your monthly budget."
            ),
            "about_badge_text": "WE WORK FOR HOMEOWNERS",
            "about_disclaimer": (
                "Not affiliated with or endorsed by any government agency. Results shown are "
                "estimates based on available data and assumptions; actual terms, savings, "
                "and payoff timing depend on eligibility, rates, fees, and verified "
                "information. Mortgage loans are offered through OM Mortgage LLC "
                "(NMLS #1972491) subject to eligibility and lender underwriting."
            ),
            "snapshot_page_disclaimer": (
                "Results vary by credit, income, property, eligibility, appraisal, title, and underwriting. Figures shown are estimates based on prescreen/public data and<br>are verified with your full credit report and documentation; not a guarantee of savings, timing, or valuation. Prescreen opt-out details are on the Legal page."
            ),
            "monthly_savings_explanation": (
                "GoodLoan lowers your monthly payment while giving you extra tax savings. "
                "The lower payment comes from consolidating high-cost balances into one "
                "mortgage at a lower blended cost. The tax savings come from the fact that "
                "home loan interest is generally tax deductible."
            ),
            "backed_goodloan_subtitle": "What Can GoodLoan Do<br>  For You?",
            "cash_available_access": (
                "Your home loan helps you access up to 80%* of your home's value"
            ),
            "cash_available_use_desc": (
                "Renovate the kitchen, pay tuition, or build a fund. Cash-out proceeds can "
                "generally be used however you choose."
            ),
            "cash_available_eligibility": "*Subject to eligibility and underwriting.",
            "cash_available_unlocked": "Your Home Equity, Fully Unlocked",
            "cash_available_unlocked_alt": "",
            "specialists_cta": "We have loan specialists ready to talk to you.",
            "cash_page_disclaimer": (
                "*Up to 80% cash-out financing may be available for qualified borrowers; "
                "limits and conditions apply (eligibility, appraisal, underwriting, and "
                "program<br>guidelines). All figures shown are modeled estimates for "
                "illustration and may change after verification.<br>Taxes shown are estimates "
                "and not tax advice."
            ),
            "make_it_happen_intro": (
                "You've just seen how GoodLoan can make a big difference by lowering your "
                "payments, building home equity faster, and freeing up cash each month. But "
                'you might be asking: "How does a home loan actually do all that?"'
            ),
            "expect_equity_access": "Access Up to 80% of Your Home's Equity",
            "expect_card_rate_title": "Home Loan Fixed-Rate<br>Options",
            "expect_card_rate_image": "images/expect-home.png",
            "people_over_desc": (
                "Smart refinancing is our specialty and our responsibility. Founded by "
                "industry pros, our mission is to turn the equity you've built into real "
                "wealth-building power. Thousands of loans closed, average funding in 21 "
                "days, and we're still learning, refining, and sharing what works so every "
                "homeowner can do more with the equity they've already built."
            ),
            "george_bio": (
                "Home Loan Expert.<br>Top Mortgage Producer Since 2016. Former Federal "
                "Whistleblower."
            ),
            "david_bio": (
                "Mortgage Subject Matter Expert (SME). 25+ Years Of Mortgage Experience."
            ),
            "executive_vp_role": "Executive Vice President of Loan Production",
            "lender_badge": "Licensed Mortgage Lender",
            "highlights_cash_available_caption": (
                "May access up to 80% of your home's value (eligibility applies)"
            ),
            "highlights_property_value_line": (
                "May access up to 80% of your home's value (eligibility applies)"
            ),
            "testimonial_primary_text": (
                "I conducted a conventional cash-out refinance with GoodLoan.ai. From the "
                "first contact with the loan officer through the closing process he "
                "maintained communication with me. The process took roughly three "
                "weeks from start to finish."
            ),
            "testimonial_primary_name": "Tony C.",
            "testimonial_secondary_text": (
                "George, David, Ava, Joanna, what a great team to work with. They helped us "
                "refinance our home and cleared up our debt. The team was always there to "
                "answer our questions through the entire process, would highly recommend."
            ),
            "testimonial_secondary_name": "Ron B.",
            "rebuttal_page_disclaimer": (
                "Estimates shown are scenario-based and depend on verified balances, rates, "
                "fees, credit, income, property, eligibility, and underwriting. Results are "
                "not guaranteed."
            ),
            "rebuttal_footer_disclaimer": (
                "GoodLoan.ai is a licensed trade name of OM Mortgage LLC (NMLS #1972491). "
                "Conventional loans are subject to eligibility and underwriting."
            ),
            "email_process_impact": EMAIL_PROCESS_IMPACT_STANDARD,
            "email_escrow_note": EMAIL_ESCROW_NOTE_STANDARD,
        }
    )
    return copy


_COPY_PACKS: dict[PrintVariant, dict[str, Any]] = {
    "va": _va_copy,
    "fha": _fha_copy,
    "dscr": _dscr_copy,
    "conventional": _conventional_copy,
}


def get_print_copy(
    level: Optional[Union[int, str]],
    *,
    for_pdf_book: bool = False,
) -> dict[str, Any]:
    variant = resolve_print_variant(level, for_pdf_book=for_pdf_book)
    return _COPY_PACKS[variant]()


def build_print_copy_context(
    level: Optional[Union[int, str]],
    *,
    for_pdf_book: bool = False,
    va_funding_fee_waived: bool = False,
) -> dict[str, Any]:
    """Context keys for pdf_book.html and rebuttals.html.

    `va_funding_fee_waived` is whether the borrower is RECORDED as exempt from
    the VA funding fee (services.va_funding_fee_waived, the same test the
    engine uses to decide whether to add the fee to the loan). EXSTNGIMPL-390:
    the legal page told every VA client the figures assumed a waiver while the
    engine charged the fee to all but the exempt. It is only ever true for the
    VA variant, so no other program can print fee-waived wording.
    """
    variant = resolve_print_variant(level, for_pdf_book=for_pdf_book)
    return {
        "print_copy": get_print_copy(level, for_pdf_book=for_pdf_book),
        "print_variant": variant,
        "is_dscr_print": variant == "dscr",
        "is_conventional_print": variant == "conventional",
        "show_about_flag": variant == "va",
        "show_homeowners_badge": variant == "conventional",
        "show_faq_veterans_image": variant == "va",
        "show_va_legal_blocks": variant == "va",
        "va_funding_fee_waived": variant == "va" and bool(va_funding_fee_waived),
        "show_fha_gather_docs": variant == "fha",
        "show_dscr_gather_docs": variant == "dscr",
        "show_conventional_gather_docs": variant == "conventional",
        "show_split_mortgage_rows": variant == "dscr",
        # EXSTNGIMPL-290. Level-derived, not variant-derived: an IRRRL and a
        # VA cash-out share the "va" pack, so every flag above answers the
        # same for both and none of them can carry this.
        "is_irrrl": is_irrrl_level(level),
    }
