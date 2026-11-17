"""Portfolio figures for the DSCR email (EXSTNGIMPL-337).

jane's DSCR copy (comment 17177) speaks to a landlord about their doors: how
many there are, what they collect, and what is left after the consumer and
business debt is paid. None of that is in `calculated_data`, which models a
single owner-occupied mortgage.

Deliberately small. These are three sums over `property_entries`, not a
portfolio model. The DSCR book on EXSTNGIMPL-288 owns the projection side --
recapitalisation sizing, the expansion "seven more doors" math, target
coverage -- and duplicating any of that here would give us two models to keep
in agreement. The sentences in jane's copy that need the projection are
omitted from the email rather than reimplemented; see the template.

WHAT PRODUCTION LOOKS LIKE TODAY (read-only check, 2026-09-10):

    financial_status rows at level 5 (DSCR):  1
    property_entries rows:                    9, across 8 users
    property_entries rows on a DSCR client:   0

So `portfolio_summary` returns None for every client in the book right now,
and the email's portfolio paragraphs render for nobody. That is the honest
outcome, not a bug: with no doors on file there is no rent to quote. The
wiring is here so the copy works the day that data arrives, and the caller
must treat None as "say nothing" rather than as zero.
"""

from sales_app import dscr


def portfolio_summary(user_id, monthly_non_mortgage_payment=None):
    """Doors, gross rent and retained cash flow for `user_id`, or None.

    None means the client has no investment doors on file, which is a
    different answer from zero rent and must not be rendered as one.

    A door is a non-primary property. `is_primary` is the client's own home
    (EXSTNGIMPL-313 set that flag); counting it would inflate the door count
    and add a rent the client does not collect.

    EXSTNGIMPL-299 moved the arithmetic to `sales_app.dscr`, which the DSCR
    dashboard also reads. This function is kept as the email's entry point --
    its callers and tests name it -- but it is now a delegation, not a second
    implementation. The docstring above warns against having two models to keep
    in agreement; the dashboard made that a live risk rather than a hypothetical
    one, so there is exactly one definition of a door and one of gross rent.
    """
    return dscr.portfolio_summary(
        user_id, monthly_non_mortgage_payment=monthly_non_mortgage_payment
    )
