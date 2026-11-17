"""Parse adverse credit out of Pre-Fi's ViabilityReportPDF.

Vendor vocabulary ONLY. Four sections, all optional -- the report omits any
section it has nothing to print in, so a clean file simply has none of them.
ABSENCE MEANS ZERO ITEMS, NEVER A PARSE FAILURE. Two clean files once led us to
conclude this data did not exist at all; a FICO 500 file proved otherwise.

Every failure here is SOFT, exactly as in report.py: a missing section, an
unrecognised line or an undecodable blob yields fewer items, never an exception.
Nothing in this module may fail a pull that would otherwise have succeeded.

WHAT THIS MODULE MUST NEVER PRODUCE: an inferred number. The report states only
the months that went BAD, so there is no honest way to derive months-reported,
an on-time count, or a month-by-month status grid. See the design doc.
"""

import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation

logger = logging.getLogger(__name__)


def _is_terminator(line):
    """True for a section heading that ends the block being read.

    A heading is all-caps, two or more words, and carries no figures. It is a
    HEURISTIC, not a guarantee, and it only holds for TABULAR sections whose
    rows always carry a lowercase word, a year or an amount -- late pays,
    collections, alerts summary.

    The no-digit / no-'$' clauses are not decoration. A collections row with an
    ALL-CAPS unrecognised remark ("SOME LENDER CHARGED OFF 2022 CLOSED $0")
    would otherwise read as a heading and silently truncate the rest of the
    section.

    WHERE IT DOES NOT HOLD: free-form sections. CREDIT FACTORS lines are vendor
    sentences, so an all-caps one ("TOTAL REVOLVING USAGE HIGH") satisfies every
    clause here and would end the block early. That is why _block takes
    data_prefix. BEFORE TRUSTING THIS RULE FOR A FIFTH SECTION, check whether
    that section's rows are tabular; if they are not, give _block a prefix
    instead. Both real reports happen to bound identically under this rule and
    the weaker lowercase-only one, but two reports is a small sample of a vendor
    format and the failure mode is silent.
    """
    return (
        bool(line)
        and not any(char.islower() for char in line)
        and len(line.split()) >= 2
        and not any(char.isdigit() for char in line)
        and "$" not in line
    )


def _block(text, heading, data_prefix=None):
    """The data lines following `heading`, up to the next section heading.

    `heading` matches by prefix, because the collections heading carries its
    column names on the same line ("COLLECTIONS / CHARGE OFFS REMARKS AGE
    STATUS BALANCE").

    `data_prefix`: a line starting with this is ALWAYS data, never a
    terminator. CREDIT FACTORS lines are free-form vendor sentences rather
    than tabular rows, so an all-caps factor ("TOTAL REVOLVING USAGE HIGH")
    would satisfy every clause of _is_terminator and silently truncate the
    section. Those lines are bulleted, and the bullet settles it. Deliberately
    additive: if the glyph ever changes we fall back to the heuristic, not to
    zero factors.
    """
    lines, started = [], False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not started:
            if line.startswith(heading):
                started = True
            continue
        if not (data_prefix and line.startswith(data_prefix)) and _is_terminator(line):
            break
        if line:
            lines.append(line)
    return lines


# STATUS anchors the RIGHT end of a late-pay row: "Open" or "Closed - M/D/YY".
_STATUS = re.compile(
    r"\s+(?P<status>Open|Closed)(?:\s+-\s+(?P<closed>\d{1,2}/\d{1,2}/\d{2,4}))?\s*$"
)

# Two mutually exclusive shapes anchor the LEFT end. Whatever sits between the
# two anchors is the account name.
#
#   aggregate:  "Lates +2yr: 2/30, 1/60"   N is a COUNT, SEV is DAYS LATE
#   dated:      "120 - 05/25, 120 - 04/25,..."   trailing ",..." = elided
_AGGREGATE = re.compile(
    r"^Lates\s+\+2yr:\s*(?P<body>\d+/\d+(?:\s*,\s*\d+/\d+)*)"
    r"(?P<truncated>\s*,\.\.\.)?"
)
_DATED = re.compile(
    r"^(?P<body>\d+\s+-\s+\d{1,2}/\d{2}(?:\s*,\s*\d+\s+-\s+\d{1,2}/\d{2})*)"
    r"(?P<truncated>\s*,\.\.\.)?"
)
_AGG_PAIR = re.compile(r"(\d+)/(\d+)")
_DATED_PAIR = re.compile(r"(\d+)\s+-\s+(\d{1,2})/(\d{2})")


def _safe_date(year, month, day):
    """Never raises. A month of 13 or a day of 45 yields None.

    Both date constructions in this module go through here on purpose. The
    input is pypdf-extracted text from a scanned-quality PDF, so a misread
    digit is a routine event, not an exotic one -- and this module may never
    fail a pull that would otherwise have succeeded.
    """
    try:
        return date(year, month, day)
    except (ValueError, TypeError):
        return None


def _closed_date(value):
    """'6/2/25' -> date(2025, 6, 2). Unparseable -> None, never an exception."""
    if not value:
        return None
    try:
        month, day, year = (int(part) for part in value.split("/"))
    except (ValueError, AttributeError):
        return None
    if year < 100:
        year += 2000
    return _safe_date(year, month, day)


def parse_late_pays(text):
    """The LATE PAYS block -> one dict per account.

    Shape-agnostic keys, so a consumer never has to know which of the two
    layouts a row came from. latest_event_month is None for the aggregate
    shape because that shape carries NO DATES -- do not fill it in.

    `history_shape` ("aggregate" or "dated") is emitted alongside
    latest_event_month precisely because the latter is ALSO None for a dated
    row whose only month(s) failed _safe_date -- a pypdf-misread digit, which
    this module's docstring calls routine, not exotic. Without history_shape
    a caller cannot tell "the report gave no dates" (true "over 2 years ago")
    from "the report gave a date we could not read" (recency unknown, could
    be weeks old). Collapsing the two is a false-recency claim on a page reps
    quote from.
    """
    # No line-buffering, unlike report.py's tradeline loop. This section's
    # ACCOUNT column is TRUNCATED at 18 chars plus "..." rather than wrapped
    # (real rows read "BARCLAYS BANK DELA..."), so a row arrives on one line.
    # A row that somehow wrapped would be skipped, not mis-parsed.
    rows = []
    for line in _block(text, "LATE PAYS ACCOUNT STATUS"):
        status_match = _STATUS.search(line)
        if not status_match:
            logger.debug("late-pay row has no status anchor; skipped")
            continue
        head = line[: status_match.start()].strip()

        aggregate = _AGGREGATE.match(head)
        dated = None if aggregate else _DATED.match(head)
        shape = aggregate or dated
        if not shape:
            logger.debug("late-pay row matched no known left-column shape; skipped")
            continue

        detail = head[: shape.end()].strip()
        account = head[shape.end():].strip()

        if aggregate:
            pairs = _AGG_PAIR.findall(shape.group("body"))
            counts = [int(count) for count, _ in pairs]
            severities = [int(sev) for _, sev in pairs]
            event_count = sum(counts) if counts else None
            latest_month = None
            truncated = bool(shape.group("truncated"))
            history_shape = "aggregate"
        else:
            events = _DATED_PAIR.findall(shape.group("body"))
            severities = [int(sev) for sev, _, _ in events]
            # len(events), NOT len(months): a month we could not parse is still
            # a late payment the report stated. Lowering the count here would
            # understate a consumer's delinquency.
            event_count = len(events) or None
            months = [
                parsed
                for _, month, year in events
                if (parsed := _safe_date(2000 + int(year), int(month), 1))
            ]
            latest_month = max(months) if months else None
            truncated = bool(shape.group("truncated"))
            history_shape = "dated"

        rows.append(
            {
                "lender": account or None,
                "account_status": status_match.group("status"),
                "account_closed_date": _closed_date(status_match.group("closed")),
                "detail": detail,
                "worst_severity_days": max(severities) if severities else None,
                "latest_event_month": latest_month,
                "event_count": event_count,
                "events_truncated": truncated,
                # Which of the two shapes produced this row. "aggregate" means
                # the report ITSELF gave no dates -- "over 2 years ago" is a
                # fact it stated. "dated" means the report DID give a month,
                # even if every one of them failed _safe_date (a pypdf-misread
                # digit is routine, not exotic -- see the module docstring).
                # latest_event_month is None in both cases, and a template that
                # cannot tell them apart renders "over 2 years ago" for a
                # delinquency that may be weeks old. Do not collapse this back
                # into latest_event_month's presence/absence.
                "history_shape": history_shape,
            }
        )
    return rows


# Guards the TRUNCATED-STEM path only. A stem left over after stripping "..."
# must still be long enough to identify a lender -- "SAM..." would
# prefix-match half the book. It never gates an exact match, which is not a
# guess at any length.
_MIN_PREFIX = 8


def attach_late_pays(late_pays, rows):
    """Tag each late-pay row with the client_token of its open tradeline.

    `rows` are SOFT-PULL ROWS (mapping.py), not raw tradelines: client_token is
    minted there and is the identity the household page keys on.

    THREE RULES, each earned from a real report:

    1. A CLOSED row never attaches. A real FICO 500 specimen carried two
       AMERICAN EXPRESS late-pay rows on closed accounts while the borrower
       also held an OPEN American Express card. Attaching by name alone would
       have painted a current account with a charged-off one's history.
    2. Exact lender match, else -- ONLY for a name the report truncated with
       "..." -- a prefix match on the stem. The ACCOUNT column truncates at 18
       characters plus "...", while tradeline lenders truncate at 20, so the
       stem is a genuine prefix. An untruncated name gets NO prefix fallback:
       "CAPITAL ONE" must not attach to "CAPITAL ONE AUTO FINANCE", because a
       card's delinquency filed under an auto loan is an attach on a guess.
    3. EXACTLY ONE candidate attaches. Two accounts at one lender attach to
       neither -- there is no account mask in this block to tell them apart,
       and guessing is how you file one account's delinquency under another.

    Returns new dicts; the inputs are not mutated. An unmatched row is KEPT
    with matched_client_token=None -- it still belongs in the person-level
    list, and for a borrower whose adverse accounts are all closed it is the
    only record they get.

    NOTE: the status gate compares against "Open" as parse_late_pays emits it.
    parse_collections in this module emits uppercase "OPEN"/"CLOSED", so this
    function must not be reused for them -- use attach_collections, which
    normalises. Rules 2 and 3 are shared through _match_single_token; rule 1
    stays here because only the caller knows which spelling its status holds.
    """
    return [
        {
            **late_pay,
            "matched_client_token": (
                _match_single_token(late_pay.get("lender"), rows)
                if late_pay.get("account_status") == "Open"
                else None
            ),
        }
        for late_pay in late_pays
    ]


def _match_single_token(name, rows):
    """The client_token of the ONE tradeline `name` identifies, else None.

    Rules 2 and 3 of attach_late_pays, extracted so collections cannot drift
    from late pays. Rule 1 -- a closed account never attaches -- stays with
    each caller, because the two sections spell the status differently and
    only the caller knows which spelling it holds.

    Returns None on no match AND on an ambiguous one. Both mean the same
    thing to a caller: there is no row this fact can be filed against without
    guessing, so it belongs in the person-level list.
    """
    name = (name or "").strip()

    # EXSTNGIMPL-357: tradelines only. `rows` is to_soft_pull_rows()'s output,
    # which now also carries the collections rows built from THIS SAME parsed
    # section -- each one named with the collection's own lender. Left in, a
    # collection matches itself: one that used to attach to its tradeline now
    # sees two candidates and attaches to nothing, and one that matched no
    # tradeline attaches to its own debt row. Both are silent.
    rows = [r for r in rows if (r.get("category") or "") != "collections"]

    # Exact equality is not a guess, so it is never length-gated -- "AMEX" is
    # a real production lender string.
    candidates = [r for r in rows if (r.get("account_name") or "") == name]
    if len(candidates) != 1 and name.endswith("..."):
        stem = name[:-3].strip()
        if len(stem) >= _MIN_PREFIX:
            candidates = [
                r for r in rows
                if (r.get("account_name") or "").startswith(stem)
            ]
    return candidates[0].get("client_token") if len(candidates) == 1 else None


def attach_collections(collections, rows):
    """Tag each collection row with the client_token of its open tradeline.

    The same three rules as attach_late_pays, for the same reasons -- read
    that docstring, not this one, for why each exists.

    THE ONE DIFFERENCE, and it is the trap attach_late_pays' closing NOTE
    warns about: parse_collections emits the report's own uppercase
    "OPEN"/"CLOSED", where parse_late_pays emits "Open"/"Closed". Comparing
    against "Open" here would attach NOTHING, silently and forever, on a
    feature whose absence looks exactly like a clean file.

    A collection that attaches is the SAME account as the row it lands on: a
    charged-off tradeline the bureau still reports open, which is why it also
    appears in an OPEN accounts section. One that does not attach -- a
    collection agency's own tradeline, a closed account, an ambiguous lender
    -- keeps matched_client_token=None and stays in the person-level list,
    where every collection lived before this function existed.

    In practice most rows stay unattached, and that is correct rather than a
    shortfall: parse_collections reads the lender UNTRUNCATED, so a name only
    matches when the collection and the tradeline really are one account.
    """
    return [
        {
            **collection,
            "matched_client_token": (
                _match_single_token(collection.get("lender"), rows)
                if (collection.get("account_status") or "").upper() == "OPEN"
                else None
            ),
        }
        for collection in collections
    ]


_MONEY = r"-?[\d,]+(?:\.\d{1,2})?"

# A collections row ends with AGE STATUS BALANCE. Anchoring on the right lets
# the lender keep its full name.
_COLLECTION_TAIL = re.compile(
    r"\s+(?P<year>\d{4})\s+(?P<status>OPEN|CLOSED)\s+"
    r"(?P<neg>-)?\$(?P<balance>" + _MONEY + r")\s*$"
)

# CLOSED vocabulary. An unknown remark keeps the whole prefix as the lender and
# records remark=None -- guessing where it starts would corrupt the lender.
_REMARKS = (
    "Collection account.",
    "Paid collection.",
    "Charged off account.",
    "Paid charge off.",
)

# U+00B7 MIDDLE DOT -- the glyph the vendor report uses for CREDIT FACTORS.
_BULLET_CHAR = "·"

# The report's bullet is U+00B7 MIDDLE DOT. Strip leading non-word characters
# but NEVER a '$' -- "$4321 Unpaid Collection(s)" must keep its dollar sign.
_BULLET = re.compile(r"^[^\w$]+")

_SUMMARY_LABELS = (
    ("Late Pay (Last 2/2+ Years)", ("late_pay_2yr", "late_pay_2yr_plus")),
    ("Collections (Open/Closed)", ("collections_open", "collections_closed")),
    ("Public Records", ("public_records",)),
    ("Inquiries (Last 6 Mos)", ("inquiries_6mo",)),
)
_SUMMARY_KEYS = tuple(key for _, keys in _SUMMARY_LABELS for key in keys)


def _empty_summary():
    """Every key present, every value None. Never a zero -- a count we could
    not read is not a count of nothing."""
    return {key: None for key in _SUMMARY_KEYS}


def _decimal(value):
    try:
        return Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError, AttributeError):
        return None


def parse_collections(text):
    """The COLLECTIONS / CHARGE OFFS block -> one dict per account."""
    rows = []
    for line in _block(text, "COLLECTIONS / CHARGE OFFS"):
        tail = _COLLECTION_TAIL.search(line)
        if not tail:
            logger.debug("collections row has no AGE/STATUS/BALANCE tail; skipped")
            continue
        head = line[: tail.start()].strip()
        remark = next((r for r in _REMARKS if head.endswith(r)), None)
        lender = head[: -len(remark)].strip() if remark else head
        balance = _decimal(tail.group("balance"))
        if balance is not None and tail.group("neg"):
            balance = -balance
        rows.append(
            {
                "lender": lender or None,
                "remark": remark,
                "opened_year": int(tail.group("year")),
                "account_status": tail.group("status"),
                "balance_amount": balance,
            }
        )
    return rows


def parse_credit_factors(text):
    """The CREDIT FACTORS block -> a list of vendor-stated strings.

    These are the vendor's own computations. They are stored and displayed
    verbatim, never re-derived.
    """
    return [
        stripped
        for line in _block(text, "CREDIT FACTORS", data_prefix=_BULLET_CHAR)
        if (stripped := _BULLET.sub("", line).strip())
    ]


def parse_alerts_summary(text):
    """The ALERTS SUMMARY block -> report-level counts.

    This is the ONLY trustworthy late-payment count. Per-account lists are
    elided by the report (the literal ",..."), so they cannot be summed.
    """
    summary = _empty_summary()
    for raw in _block(text, "ALERTS SUMMARY"):
        # Collapse runs of whitespace: pypdf routinely doubles spaces, and a
        # label miss here silently zeroes the report's only trustworthy
        # late-payment count.
        line = " ".join(raw.split())
        matched = False
        for label, keys in _SUMMARY_LABELS:
            if not line.startswith(label):
                continue
            numbers = re.findall(r"\d+", line[len(label):])
            for key, number in zip(keys, numbers):
                if summary[key] is not None:
                    logger.debug("Duplicate alerts-summary label %r; last wins", label)
                summary[key] = int(number)
            matched = True
            break  # exits the LABEL loop only, not the line loop
        if not matched:
            logger.debug("Unrecognised alerts-summary line; skipped")
    return summary


def _safe(parser, text, fallback):
    """Run one section parser. Never raises.

    Returns (value, ok). `ok` is False ONLY when the parser threw -- never
    because a section was legitimately absent. Callers must be able to tell
    "this consumer is clean" from "we could not read this", because the two
    look identical in the data and only one of them is safe to show a rep.

    Each section is isolated: a malformed COLLECTIONS block must not cost us
    the LATE PAYS we parsed correctly.
    """
    try:
        return parser(text), True
    except Exception:
        # getattr, not parser.__name__: the handler runs precisely when things
        # have already gone wrong, so it may not assume the callable is a
        # plain function. A bare parser.__name__ raises AttributeError on any
        # callable without one (a partial, a Mock), turning the one code path
        # that exists to swallow failures into a second failure.
        #
        # The message interpolates the PARSER NAME ONLY. Report content must
        # never reach the log line itself -- this runs against real consumers'
        # credit files. exc_info carries the exception text for diagnosis,
        # which is wanted and is a separate field.
        logger.warning(
            "Adverse parser %s failed",
            getattr(parser, "__name__", parser),
            exc_info=True,
        )
        return fallback, False


def parse_adverse(text):
    """Report text -> all four adverse sections. Never raises.

    Callers get the same keys whatever happened, so no caller needs a
    try/except of its own. This runs AFTER the credit inquiry has been billed
    and the consent record written: raising here would lose a paid-for report
    on a real consumer, and re-running costs a second inquiry on their file.

    A fallback is EMPTY, never inferred. A section we could not read yields no
    items and no counts -- it must never be filled in from another section.

    `failed_sections` names the sections whose parser THREW. It is empty for a
    clean report -- absence of a section is not a failure. A caller persisting
    this MUST NOT delete a section's stored rows when that section is in
    failed_sections, or a re-pull that hits a parser bug silently erases a
    consumer's delinquency record. Anything rep-facing must say "could not
    read" for those sections rather than showing a zero.

    NOTE for the caller: this function takes only text and has no identifier,
    so its failure log cannot name the consumer. Log the user/prequalification
    id at the call site so the two lines can be joined.
    """
    late_pays, late_ok = _safe(parse_late_pays, text, [])
    collections, coll_ok = _safe(parse_collections, text, [])
    credit_factors, factor_ok = _safe(parse_credit_factors, text, [])
    summary, summary_ok = _safe(parse_alerts_summary, text, _empty_summary())
    return {
        "late_pays": late_pays,
        "collections": collections,
        "credit_factors": credit_factors,
        "summary": summary,
        "failed_sections": [
            name
            for name, ok in (
                ("late_pays", late_ok),
                ("collections", coll_ok),
                ("credit_factors", factor_ok),
                ("summary", summary_ok),
            )
            if not ok
        ],
    }


def late_events_for_display(detail, history_shape):
    """One late-pay item's events, split out for the row's chips.

    EXSTNGIMPL-382 follow-up: the row used to print the report's own column
    verbatim ("60 - 07/25, 30 - 10/24"), which reps found hard to read. This
    reads the same text with the same patterns parse_late_pays uses and
    states nothing the report did not:

    - dated:     [{"days": 60, "month": date(2025, 7, 1)}, ...] in the
                 report's order. "month" is None for a month that failed to
                 parse -- shown as "date not readable", never guessed.
    - aggregate: [{"days": 30, "times": 2}, ...]. No dates exist.

    "truncated" carries the report's trailing ",...". Returns no events for
    text that matches neither shape; the template then falls back to the
    verbatim text.
    """
    text = (detail or "").strip()
    result = {"events": [], "truncated": text.endswith(",...")}
    if history_shape == "aggregate":
        match = _AGGREGATE.match(text)
        if match:
            result["events"] = [
                {"times": int(times), "days": int(days)}
                for times, days in _AGG_PAIR.findall(match.group("body"))
            ]
        return result
    match = _DATED.match(text)
    if match:
        result["events"] = [
            {"days": int(days), "month": _safe_date(2000 + int(year), int(month), 1)}
            for days, month, year in _DATED_PAIR.findall(match.group("body"))
        ]
    return result
