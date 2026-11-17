"""The single answer to "which financial_status row is this client".

Owner decision 2026-08-17: the newest row wins, where "newest" means by
``created_at`` -- matching the dashboard's own notion of "latest", built as
``FinancialStatus.objects.filter(user_id=OuterRef("pk")).order_by("-created_at")``
at ``sales_app/views.py:1402`` and again at ``:1489`` (the variable there is
literally named ``latest_fs``). This is deliberately NOT max
``financial_status_id``: for a small number of production clients (37 seen so
far, e.g. user 142793) the highest-id row and the newest-by-created_at row are
different rows, and shipping max-id here would create a third rule that
disagrees with the dashboard -- the opposite of the convergence this task
exists for.

Five callers in this codebase disagree about this today -- the profile shows
the lowest id, the dashboard's cached savings comes from the latest. This is
written to be the canonical implementation those callers can adopt; moving
them is deliberately not part of EXSTNGIMPL-315's completeness work, because
each has its own blast radius.
"""

from datetime import date


def _recency_key(row):
    """Sort key: newest ``created_at`` first, ties broken by highest id.

    ``created_at`` is normalised because the column is not trustworthy in the
    way the model implies. ``FinancialStatus`` is ``managed = False``, so the
    declared non-NULL ``DateField`` does not govern the real column, and the
    value arrives as a ``date`` in some code paths and a ``datetime`` in
    others -- comparing the two raises ``TypeError`` (see
    ``backfill_fraction_mortgage_rate.py:87`` for the same normalisation and
    the same reasoning). A row with no date sorts last: an undated row must
    never outrank a dated one.

    Ties are broken on ``financial_status_id`` DESCENDING. ``created_at`` is a
    ``DateField``, not a datetime, so same-day rows are common in bulk
    imports, and ``max()`` over equal keys returns whichever row the database
    happened to return first -- non-deterministic across runs.

    The tiebreak IS a real choice, and it does not match every caller. There
    are three different tiebreaks in ``views.py`` today:

        views.py:536    ("-created_at", "-financial_status_id")   DESC, agrees
        views.py:886    ("-created_at",  "financial_status_id")   ASC, differs
        views.py:1368   ("-created_at",  "financial_status_id")   ASC, differs
        views.py:1382   ("-created_at",  "financial_status_id")   ASC, differs
        views.py:1408   ("-created_at",  "financial_status_id")   ASC, differs
        views.py:1462   ("-created_at",  "financial_status_id")   ASC, differs
        views.py:1402   ("-created_at",)                          arbitrary
        views.py:1489   ("-created_at",)                          arbitrary

    So for a client whose two newest rows share a ``created_at``, this helper
    picks the HIGHER id while five of those subqueries -- including
    ``_sort_cached_savings_subquery`` at :1382, which produces the savings
    figure the dashboard displays -- pick the LOWER one. Measured against
    production 2026-08-17: **76 clients** have more than one row on their
    newest date, so 76 clients are affected by this choice.

    DESC was chosen because the owner's decision was "the newest row wins",
    and among rows written on the same day the later insert is the newer
    record. Adopting this helper at those five call sites would change what
    they show for those 76 clients -- which is the point, but it is a
    deliberate change, not a no-op.
    """
    created = row.created_at
    if created is None:
        created = date.min
    elif hasattr(created, "date"):
        created = created.date()
    return (created, row.financial_status_id)


def latest_financial_status(user):
    """Return the newest FinancialStatus for ``user`` by ``created_at``, or None.

    "Newest" means newest ``created_at``, ties broken by highest
    ``financial_status_id`` -- matching the dashboard's latest-row subquery at
    ``views.py:1402``. This is NOT max ``financial_status_id``; the two rules
    disagree for 37 clients. The same-day tiebreak is its own choice affecting
    76 more, and it differs from five other subqueries in ``views.py`` -- see
    ``_recency_key`` for the full table and the reasoning.

    Sorts in Python rather than issuing ``.order_by("-created_at")``: callers
    load users with ``prefetch_related("financialstatus_set")``, and ordering
    a prefetched relation discards the cache and runs a fresh query for every
    user -- 225,000 of them during a census.
    """
    rows = user.financialstatus_set.all()
    if not rows:
        return None
    return max(rows, key=_recency_key)
