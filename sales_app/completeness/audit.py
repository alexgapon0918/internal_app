"""Evaluate the registry for one client and roll many clients up.

Takes already-loaded objects. The queryset that streams 225,000 users lives in
the command, so these stay unit-testable against stubs -- which matters here,
because Users and FinancialStatus are managed=False and no test can create one.

Also covers vendor-call eligibility: has_usable_address decides whether a
client's address is complete enough that a RealEstateAPI lookup would return
something, before that call is spent.
"""

from sales_app.completeness.registry import FIELDS
from sales_app.completeness.status import Status, text_status


def evaluate_user(user, financial_status, fields=None):
    """Every field's status for one client."""
    fields = FIELDS if fields is None else fields
    return {field.key: field.status(user, financial_status) for field in fields}


def aggregate(rows, fields=None):
    """Count ok/missing/suspect per field across many evaluate_user results.

    Every field is seeded at zero first: a field that appeared in no row would
    otherwise be absent from the report, which reads exactly like a field with
    no problems. A row key that is not one of ``fields`` is not silently
    dropped either -- it raises, naming every unrecognized key, rather than
    quietly under-counting.

    ``rows`` may be any iterable, including a generator. Passing a generator
    avoids materializing one dict per client: 225,000 accumulated rows measured
    at 180 MB, versus 0 MB streamed.
    """
    fields = FIELDS if fields is None else fields
    totals = {field.key: {s.value: 0 for s in Status} for field in fields}
    unknown_keys = set()
    for row in rows:
        for key, status in row.items():
            if key in totals:
                totals[key][status.value] += 1
            else:
                unknown_keys.add(key)
    if unknown_keys:
        raise KeyError(f"aggregate: row key(s) not in fields: {sorted(unknown_keys)!r}")
    return totals


def most_common_gaps(totals):
    """Fields ordered by how often they are not usable, worst first.

    missing and suspect are summed. A field that is present but wrong for every
    client is a complete gap, not a clean one -- that is the whole reason this
    census counts three states.

    Ties break by key, ascending -- a property of the data rather than of
    insertion or iteration order, so the order stays the same regardless of
    where totals came from (a literal, a generator, or an unordered query).
    """
    return sorted(
        totals.items(),
        key=lambda item: (-(item[1]["missing"] + item[1]["suspect"]), item[0]),
    )


def deed_fillable_gaps(statuses, fields=None):
    """Which of this client's gaps a deed record could actually close.

    ``statuses`` is indexed directly, not via ``.get``: a deed-fillable field
    missing from ``statuses`` raises KeyError rather than being reported as
    "not a gap", which would silently shrink the backfill's target list.
    """
    fields = FIELDS if fields is None else fields
    return [
        field.key
        for field in fields
        if field.deed_path is not None
        and statuses[field.key] in (Status.MISSING, Status.SUSPECT)
    ]


def has_usable_address(user):
    """A call without a street, city, state and ZIP is spent allowance with no answer."""
    street = text_status(getattr(user, "address", None))
    city = text_status(getattr(user, "city", None))
    state = text_status(getattr(user, "state", None))
    zip_code = text_status(getattr(user, "zip_code", None))
    return (
        street == Status.OK
        and city == Status.OK
        and state == Status.OK
        and zip_code == Status.OK
    )


def render_report_rows(totals, fields=None):
    """Report rows, worst gap first, ready to print or write to CSV.

    Raises if a ``totals`` key has no matching field. This module's stated
    principle -- enforced in ``aggregate``, which raises on an unknown row
    key -- is that a key mismatch must be loud everywhere, not just at the
    aggregation step; degrading to ``label=key, group=""`` would produce a
    plausible-looking row that hides the mismatch.
    """
    fields = FIELDS if fields is None else fields
    by_key = {field.key: field for field in fields}
    rows = []
    for key, counts in most_common_gaps(totals):
        if key not in by_key:
            raise KeyError(f"render_report_rows: no field registered for key {key!r}")
        field = by_key[key]
        rows.append(
            {
                "key": key,
                "label": field.label,
                "group": field.group,
                "ok": counts["ok"],
                "missing": counts["missing"],
                "suspect": counts["suspect"],
                "deed": bool(field.deed_path),
            }
        )
    return rows


def gap_row_for(user, statuses, fields=None):
    """The per-user gap-CSV row for one client, or ``None`` with no deed-fillable gap.

    Pins the ``";"``-joined gap-key encoding and the yes/no usable_address
    encoding that the gap CSV -- fetch_property_data's input -- depends on.
    """
    fillable = deed_fillable_gaps(statuses, fields)
    if not fillable:
        return None
    return {
        "user_id": user.user_id,
        "gaps": ";".join(fillable),
        "usable_address": "yes" if has_usable_address(user) else "no",
    }


def scan_counts(user, statuses, fields=None):
    """One client's contribution to the four running census counters.

    Returns ``{"has_gap", "deed_fillable", "fetchable"}``. ``fetchable`` is
    derived from ``deed_fillable`` by conjunction rather than by an
    independent check, so a client can never count as fetchable without also
    counting as deed-fillable -- which is what makes the printed summary line
    "...of those, with a usable address" a true statement about the
    deed-fillable subset.
    """
    deed_fillable = bool(deed_fillable_gaps(statuses, fields))
    return {
        "has_gap": any(status != Status.OK for status in statuses.values()),
        "deed_fillable": deed_fillable,
        "fetchable": deed_fillable and has_usable_address(user),
    }
