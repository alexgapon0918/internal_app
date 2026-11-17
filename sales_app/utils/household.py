"""Merge two spouses' soft-pull entries into one household profile.

Pure functions only -- no Django, no ORM, no I/O. The caller converts model
instances to plain dicts via entry_as_dict() and passes them in. This keeps
the merge rules testable without a database and keeps them out of views.py.

Nothing here writes. The household view is a read-time projection over two
intact client files; every entry keeps its own owning user_id. See
docs/superpowers/specs/2026-07-29-household-view-design.md for why.
"""

import re
from decimal import Decimal

_WHITESPACE = re.compile(r"\s+")

# collections sits LAST, matching the soft-pull page where its accordion is
# now the final one. Note this list's own order differs from that page's, so
# "last" here lands after revolving rather than under student_loan -- the
# request was for the category to come at the end, and this is the end of
# this list.
CATEGORY_ORDER = [
    "mortgage",
    "second_mortgage",
    "heloc",
    "auto_loan",
    "student_loan",
    "installment",
    "revolving",
    "collections",
]


# The only pages that send a rep to the household view, keyed by the token
# they put in ?from=. A whitelist rather than a URL, because the household
# page is reached from a link a rep can be handed -- see resolve_back_target.
BACK_ROUTES = {
    "softpull": ("soft_pull_view", "soft pull"),
    "client": ("user_detail", "client file"),
}


def resolve_back_target(raw, member_ids):
    """Turn a ?from= value into (url_name, user_id), or None to fall back.

    EXSTNGIMPL-356 review finding. The household view had no way back: a rep
    who landed here after linking could only unlink or open a client file.
    Each page that links here names itself, and this turns that name back
    into a destination.

    `raw` is NEVER a URL and is never used as one. It is "<key>:<user_id>",
    where the key comes from BACK_ROUTES and the user_id has to be a member
    of the household being viewed. That second check is the load-bearing one:
    without it, ?from=client:<anyone> would make this page render a link to
    an arbitrary client file on request, and accepting a URL outright would
    make it an open redirect.

    Anything unparseable returns None rather than raising -- a rep can type
    anything into the address bar and this page must not 500 for it.

    Args:
        raw: the ?from= value, or None.
        member_ids: user_ids of the household's ACTIVE members.
    """
    if not raw or ":" not in raw:
        return None
    key, _, user_id = raw.partition(":")
    route = BACK_ROUTES.get(key)
    if route is None:
        return None
    # isdigit() rather than int(), so " 41", "+41" and "4_1" are all refused
    # rather than quietly normalised into a different id than was written.
    if not user_id.isdigit():
        return None
    user_id = int(user_id)
    if user_id not in set(member_ids):
        return None
    return route[0], user_id


def refresh_is_outstanding(requested_at, member_as_of_dates):
    """True when this household still needs both files re-pulled onto one date.

    EXSTNGIMPL-330 step 1. Linking two people declares that one loan appears on
    two credit files. Those files sit a median 118 days apart, and that gap is
    the whole reason the two spouses' mortgage balances disagree -- so a link is
    a standing request to put both files on the same date.

    Deliberately COMPUTED, never stored. A stored "done" flag is a second write
    someone has to remember, and it drifts out of step with the data the moment
    anything else refreshes a member. Deriving it means the request satisfies
    itself the instant both sides are actually current, with no clearing job.

    Args:
        requested_at: datetime the link asked for a refresh, or None if never.
        member_as_of_dates: one entry per ACTIVE member -- that member's
            financial_status.data_as_of, or None if never refreshed.

    A member counts as refreshed only when their data_as_of falls ON OR AFTER
    the request date. An older pull is what the request exists to replace, so it
    cannot be the evidence that satisfies it.

    Both members must qualify. Half a household on current data is precisely the
    defect this ticket is about: one spouse current and the other months stale is
    what makes their two mortgage balances contradict each other.
    """
    if requested_at is None:
        return False
    if not member_as_of_dates:
        # No active members -- nothing to refresh. Guarded explicitly because
        # all() over an empty list is True, which would read as "satisfied".
        return False
    requested_on = requested_at.date()
    return not all(
        as_of is not None and as_of >= requested_on for as_of in member_as_of_dates
    )


def norm_lender(value):
    """Canonicalise a lender string's LAYOUT only. '' when absent.

    Lowercases, strips the ends, and collapses runs of whitespace. Nothing
    else: no aliases, no dropped suffixes, no stripped punctuation or
    annotations. "AMEX" and "amex  " are one name written twice; "AMEX" and
    "AMERICAN EXPRESS" are two names.
    """
    if value is None:
        return ""
    return _WHITESPACE.sub(" ", str(value).lower().strip())


def lenders_match(left, right):
    """True only when two lender strings are the SAME name.

    Exact comparison after norm_lender(), so the only differences forgiven are
    case and whitespace. Every one of these real production pairs is now two
    separate accounts:

        AMEX                  / AMERICAN EXPRESS
        CITI                  / CITIBANK
        CITIBANK              / CITIBANK NA
        CAPITAL ONE           / CAPITAL ONE BANK USA
        JPMCB CARD            / JPMCB CARD SERVICES
        SYNCB/AMAZON          / SYNCB/AMAZON PLCC
        LOS ANGELES POLICE F  / LOS ANGELES POLICE FCU
        NAVY FEDERAL CR UNION / NAVY FEDERAL CREDIT UNION
        BANK OF AMERICA       / BANK OF AMERICA, N.A.
        VIRGINIA FCU          / VIRGINIA FCU (LP)

    An earlier version equated each pair by shape (truncation, dropped
    corporate suffix) plus a short alias table. That was removed deliberately:
    any rule that infers one issuer from two spellings can collapse two real
    cards into one and delete debt the household actually owes. Only the two
    reports agreeing on the name counts as evidence.

    The accepted cost is a genuinely shared account written two ways being
    counted TWICE, silently -- the rows neither merge nor draw attention. That
    overstates the household's obligation, which is the safe direction for a
    payment-reduction conversation; the reverse error is not.

    Do not reintroduce alias or prefix matching without an explicit decision.

    A match here cannot merge anything on its own: can_match still requires
    the same category plus an agreeing balance or payment, and a
    known-different account mask still vetoes.
    """
    a = norm_lender(left)
    b = norm_lender(right)
    if not a or not b:
        return False
    return a == b


def norm_mask(value):
    """Uppercase and strip a masked account number. None when absent.

    None means 'unknown', which is NOT the same as 'different' -- see
    can_match() in Task 3.
    """
    if value is None:
        return None
    text = str(value).strip().upper()
    return text or None


def masks_conflict(left_mask, right_mask):
    """True when two masks are both known and different.

    A known-different mask is positive proof of two distinct accounts and
    vetoes every match rule. A missing mask is unknown, not different.
    """
    left = norm_mask(left_mask)
    right = norm_mask(right_mask)
    if left is None or right is None:
        return False
    return left != right


def can_match(left, right):
    """True when two entries from DIFFERENT spouses are the same account.

    "Same lender" throughout means the two reports wrote the SAME NAME -- see
    lenders_match(). A different spelling is a different account.

    Two rules, both subordinate to the mask guard, and the same for every
    category:

      1. Same lender and same known mask. Positive proof of one account, so it
         is checked first -- it is the only rule that can merge rows whose
         figures have both drifted.
      2. Same lender, same payment, and a balance that agrees -- exactly for a
         revolving line, within an allowance for a fixed instalment. At least
         one figure must be non-zero. See _amounts_agree for why the two
         categories are held to different standards.

    Rule 2 once accepted balance OR payment, in any category. That was too weak
    in the direction that costs real money: card minimums cluster on round
    values, so two people each holding their own card at one issuer -- both at
    a $25 minimum -- merged, and one card's balance vanished from the household
    total. It was then tightened to demand both figures exactly, which fixed
    the cards but broke shared mortgages: the two credit files sit a median of
    118 days apart, so a shared lien is reported at two different balances and
    the household carried the same house twice. The allowance is the middle
    ground -- a drifting balance is tolerated only where the payment is fixed
    at origination and therefore identifies the loan on its own.

    The non-zero condition exists because a zero is the absence of a figure,
    not evidence of one account. Two paid-off store cards at one issuer would
    otherwise merge on 0 == 0 and 0 == 0, having proved nothing. Rule 1 is
    unaffected: a shared mask still merges two zero rows.

    Same lender ALONE is never enough. Client 124986 holds three genuine Bank
    of America cards, and the same is true across spouses: two people can each
    hold their own card at one issuer. Merging those would delete real debt.

    Never call this on two entries from the SAME file -- one credit report
    legitimately lists several accounts from one issuer. The protection is
    structural: merge_entries only compares across the two files.
    """
    if left["category"] != right["category"]:
        return False

    if masks_conflict(left["account_mask"], right["account_mask"]):
        return False

    if not lenders_match(left["lender"], right["lender"]):
        return False

    left_mask = norm_mask(left["account_mask"])
    right_mask = norm_mask(right["account_mask"])
    both_masks_known = left_mask is not None and right_mask is not None

    # Rule 1: two known masks that agree are the same account.
    if both_masks_known and left_mask == right_mask:
        return True

    # Rule 2: both figures agree, and at least one of them is a real amount.
    return _amounts_agree(left, right)


# Categories whose payment is set at origination and does not move. The
# balance amortises away underneath it, so across two pulls months apart the
# payment is the stable figure and the balance is the moving one. Revolving
# and HELOC are deliberately absent: their payment is a percentage of the
# balance, so it moves too, and card minimums cluster on round values.
# Spelled out rather than imported because this module stays free of ORM
# imports on purpose.
#
# collections is absent too, and deliberately. It shares the
# installment FinancialStatus fields but not this property: a collection does
# not amortise, so its balance does not drift predictably -- it sits still or
# grows with fees. And its payment is very often 0, which this rule already
# refuses to treat as a fingerprint two lines below. Leaving it out means two
# reports of one collection merge only on an exact balance match, which is the
# conservative direction: the cost is a duplicate a rep can see and remove,
# where the alternative is silently merging two different collections from the
# same agency.
_INSTALMENT_CATEGORIES = frozenset(
    {"mortgage", "second_mortgage", "auto_loan", "installment", "student_loan"}
)

# How far two reports of one instalment balance may sit apart. The spouses'
# files are a median 118 days apart and principal runs about $812/month, so a
# shared mortgage typically drifts ~1% between them; 2% covers that with room,
# and the floor keeps small balances from being held to a few dollars.
_DRIFT_FLOOR = Decimal("250")
_DRIFT_RATE = Decimal("0.02")


def _amounts_agree(left, right):
    """True when the two figures identify one non-zero account.

    The payment must agree exactly in every category. What the balance has to
    do depends on the category:

      - Revolving and HELOC: the balance must agree exactly too. Their payment
        is a percentage of the balance, so an agreeing payment is not
        independent evidence, and minimums cluster on round values -- two
        spouses each holding their own card at one issuer, both at a $25
        minimum, must not merge.
      - Instalment debts: the balance may differ by up to _drift_allowance().
        The payment was fixed at origination and does not move, so an exact
        match on a figure like $2,091.47 is close to a fingerprint, while the
        balance is *expected* to disagree -- the two credit files sit a median
        of 118 days apart. Demanding exact balances there counts one shared
        mortgage twice, which is the household overcount this rule exists to
        prevent.

    This is strictly narrower than the balance-OR-payment rule that preceded
    the current one: that accepted an agreeing payment with any balance at all,
    in every category. Here a drifting balance is only tolerated for a fixed
    instalment, and only within the allowance.

    _amounts_equal already rejects a missing figure, so once the payment check
    passes both payments are present and the zero test can read either side.
    """
    if not _amounts_equal(left["payment_amount"], right["payment_amount"]):
        return False

    if _amounts_equal(left["balance_amount"], right["balance_amount"]):
        return left["balance_amount"] != 0 or left["payment_amount"] != 0

    if left["category"] not in _INSTALMENT_CATEGORIES:
        return False

    # A zero payment is the absence of a figure, not a fingerprint: two
    # paid-off loans at one lender would otherwise merge on 0 == 0 while their
    # balances were free to differ.
    if left["payment_amount"] == 0:
        return False

    return _balances_within_drift(left["balance_amount"], right["balance_amount"])


def _balances_within_drift(left_balance, right_balance):
    """True when two balances are close enough to be one loan seen twice."""
    if left_balance is None or right_balance is None:
        return False
    return abs(left_balance - right_balance) <= _drift_allowance(
        max(left_balance, right_balance)
    )


def _drift_allowance(balance):
    """How far one instalment balance may move between the two pulls."""
    return max(_DRIFT_FLOOR, _DRIFT_RATE * balance)


def _amounts_equal(left, right):
    """Decimal-safe equality. Two missing amounts do not count as equal."""
    if left is None or right is None:
        return False
    return left == right


_MASK_MATCH = 2
_AMOUNT_MATCH = 1


def _match_strength(left, right):
    """How strong the evidence is that two entries are one account.

    2 = a shared known mask, which is positive proof of identity.
    1 = matched on an agreeing balance or payment.
    0 = no match.

    merge_entries picks the strongest available partner rather than the first,
    so a coincidental amount match cannot consume the entry that a shared mask
    needed. Without this, household totals shift when rows are reordered.
    """
    if not can_match(left, right):
        return 0
    left_mask = norm_mask(left["account_mask"])
    right_mask = norm_mask(right["account_mask"])
    if left_mask is not None and left_mask == right_mask:
        return _MASK_MATCH
    return _AMOUNT_MATCH


def _balance_gap(left, right):
    """How far apart two balances are; used to break strength ties.

    When one spouse holds two cards at an issuer and the other holds one, the
    single card should bind to the NEAREST balance. That pairing drops the
    least debt from the household, which is the conservative direction.
    """
    a = left["balance_amount"] or Decimal("0")
    b = right["balance_amount"] or Decimal("0")
    return abs(a - b)


def merge_entries(left_entries, right_entries):
    """Pair two spouses' entries into household rows.

    Returns a list of row dicts. Each row carries a `sources` list naming the
    contributing entries, so the page can always show a rep exactly which two
    records were collapsed and let them split it back apart.

    Matching is one-to-one and global: every possible cross-file pair is
    scored with _match_strength(), and pairs are bound strongest-first, so a
    coincidental amount tie cannot consume the entry a shared-mask match
    needed. On a strength tie, the earliest left/right indices win, so output
    does not depend on incidental input order. Entries within the same list
    are never compared to each other -- a single credit report legitimately
    lists several accounts from one lender.
    """
    candidates = []
    for l_index, left in enumerate(left_entries):
        for r_index, right in enumerate(right_entries):
            strength = _match_strength(left, right)
            if strength > 0:
                candidates.append(
                    (strength, _balance_gap(left, right), l_index, r_index)
                )

    # Strongest first, then the closest balances, then earliest indices so the
    # output never depends on incidental input order.
    candidates.sort(key=lambda c: (-c[0], c[1], c[2], c[3]))

    partner_of_left = {}
    claimed_right = set()
    for _strength, _gap, l_index, r_index in candidates:
        if l_index in partner_of_left or r_index in claimed_right:
            continue
        partner_of_left[l_index] = r_index
        claimed_right.add(r_index)

    rows = []
    for l_index, left in enumerate(left_entries):
        if l_index in partner_of_left:
            rows.append(_joint_row(left, right_entries[partner_of_left[l_index]]))
        else:
            rows.append(_row_from(left))

    for r_index, right in enumerate(right_entries):
        if r_index not in claimed_right:
            rows.append(_row_from(right))

    return rows


def _row_from(entry):
    """A household row backed by a single spouse's entry.

    client_token goes on the SOURCE, never on the row. Adverse items (late
    payments, collections) attach to an account by its token, and a joint row
    has two sources with two DIFFERENT tokens -- each spouse's credit report is
    a separate document. A single row-level token could only ever be half the
    truth, so nothing may promote it up here.

    Read with .get() so an entry dict built before the token existed still
    projects; the key resolves to None rather than 500ing the page.
    """
    return {
        "category": entry["category"],
        "lender": entry["lender"],
        "balance_amount": entry["balance_amount"],
        "payment_amount": entry["payment_amount"],
        "credit_limit": entry["credit_limit"],
        "account_mask": entry["account_mask"],
        "account_responsibility": entry["account_responsibility"],
        "flag_for_including": entry["flag_for_including"],
        "omitted": entry.get("omitted", False),
        # Business vs personal (EXSTNGIMPL-299). The household benefits feed
        # these rows to calculate_soft_pull_totals, which must leave entity
        # debt out of the consumer figures exactly as the soft pull does.
        "ownership": entry.get("ownership", "personal"),
        "is_joint": False,
        "sources": [
            {
                "user_id": entry["user_id"],
                "entry_id": entry["entry_id"],
                "balance_amount": entry["balance_amount"],
                "payment_amount": entry["payment_amount"],
                "client_token": entry.get("client_token"),
            }
        ],
    }


def _joint_row(left, right):
    """One row standing for the same account seen on both spouses' reports.

    Balance and payment come from whichever report is NEWER. The two credit
    files sit a median of 118 days apart -- not the "days" this docstring used
    to claim -- and an amortising balance only falls over that gap, so taking
    the larger figure reliably showed the staler one. A rep quoting it was
    quoting a number the client had already paid down.

    Where the two dates cannot be compared -- either side missing one, or the
    two equal -- it falls back to the larger, and so does any field the newer
    report left empty. Overstating remains the safe direction for a
    payment-reduction conversation; it is just no longer the first choice when
    we can tell which figure is current. credit_limit keeps the larger
    unconditionally: a limit does not amortise, so age says nothing about it.

    The two sources keep their own client_token, in left-then-right order.
    Both are needed: the same shared card is a different tradeline record on
    each spouse's report, so one spouse's late payments are only reachable
    through that spouse's token.
    """
    row = _row_from(left)
    row["is_joint"] = True
    row["sources"].append(
        {
            "user_id": right["user_id"],
            "entry_id": right["entry_id"],
            "balance_amount": right["balance_amount"],
            "payment_amount": right["payment_amount"],
            "client_token": right.get("client_token"),
        }
    )

    row["balance_amount"] = _current(left, right, "balance_amount")
    row["payment_amount"] = _current(left, right, "payment_amount")
    row["credit_limit"] = _larger(left["credit_limit"], right["credit_limit"])
    row["account_mask"] = norm_mask(left["account_mask"]) or norm_mask(
        right["account_mask"]
    )
    if left["account_responsibility"] == "J" or right["account_responsibility"] == "J":
        # 'J' (joint) is the most informative value a row just declared joint
        # can carry -- prefer it over a less informative 'I' from either side.
        row["account_responsibility"] = "J"
    else:
        row["account_responsibility"] = (
            left["account_responsibility"] or right["account_responsibility"]
        )
    row["flag_for_including"] = (
        left["flag_for_including"] or right["flag_for_including"]
    )
    # Omitted only when neither report counts it.
    row["omitted"] = (
        not row["flag_for_including"]
        and left.get("omitted", False)
        and right.get("omitted", False)
    )
    return row


def _current(left, right, field):
    """The figure from the newer report, or the larger when age is unknown.

    Read with .get() so an entry dict built before created_at existed still
    projects: it simply has no date, and the fallback takes over.
    """
    newer = _newer_of(left, right)
    if newer is not None and newer[field] is not None:
        return newer[field]
    return _larger(left[field], right[field])


def _newer_of(left, right):
    """Whichever entry was pulled later, or None when that cannot be told."""
    left_at = left.get("created_at")
    right_at = right.get("created_at")
    if left_at is None or right_at is None or left_at == right_at:
        return None
    return left if left_at > right_at else right


def _larger(left, right):
    """The larger of two amounts, treating a missing one as the other."""
    if left is None:
        return right
    if right is None:
        return left
    return max(left, right)


# ECOA codes that earn a chip. 'I' (individual) is deliberately absent: the
# owner chip already says whose the account is. 'J' reads JOINT PER BUREAU
# rather than JOINT because it is the bureau's assertion, not something the
# merge proved -- see the docstring below.
_RESPONSIBILITY_CHIPS = {
    "A": "AUTH USER",
    "C": "CO-SIGNER",
    "J": "JOINT PER BUREAU",
}


def responsibility_flags(row):
    """Chips a row earns from its ECOA code, on top of its owner chip.

    Returns a list so the template can render zero or more without branching.
    Most rows return [] -- 98.6% of production entries carry no code.

    Merged rows (is_joint=True) earn no chip. Both spouses' reports carry the
    account, so the household owes it in full regardless of individual ECOA
    roles, and the Fannie exclusion that AUTH USER signals does not apply.
    Suppressing here also makes the result deterministic: _joint_row resolves
    a merged row's code from whichever spouse sorts first by user_id, so a
    chip read off it would flip with account-creation order.

    The exception is both spouses being authorised users on the same external
    account -- a parent's card, say. That merges, and the exclusion really
    would apply. It is rare enough that a rep asking the couple beats a chip
    that fires nondeterministically, so it is knowingly not handled.

    'J' on a single-report row is the bureau's assertion, not merge evidence,
    and can be true where the other spouse has not been pulled -- so it earns
    JOINT PER BUREAU rather than the owner chip's JOINT.

    Uses .get() defensively: a KeyError from missing dict keys would 500 a page
    over a cosmetic label, and the field is blank=True so "" is storable.
    """
    if row.get("is_joint"):
        return []

    code = (row.get("account_responsibility") or "").strip().upper()
    chip = _RESPONSIBILITY_CHIPS.get(code)
    return [chip] if chip else []


def _ordered_by_category(mapping):
    """Reorder a category-keyed dict using CATEGORY_ORDER.

    Shared by household_totals (by_category) and build_profile
    (rows_by_category), so a template iterating both sees the same order.
    Categories outside CATEGORY_ORDER keep their relative insertion order,
    appended after the known ones. Mutates and drains the input mapping.
    """
    ordered = {}
    for category in CATEGORY_ORDER:
        if category in mapping:
            ordered[category] = mapping.pop(category)
    ordered.update(mapping)
    return ordered


def household_totals(rows):
    """Sum every row the rep did not omit. A joint row is counted once.

    Unticked rows count: they are today's debt, left over and in the DTI
    (2026-10-21 ruling), and the soft-pull page totals them the same way.
    Omitted rows (2026-10-22) count nowhere.
    """
    total_balance = Decimal("0")
    total_payment = Decimal("0")
    by_category = {}

    for row in rows:
        if row.get("omitted"):
            continue
        balance = row["balance_amount"] or Decimal("0")
        payment = row["payment_amount"] or Decimal("0")
        total_balance += balance
        total_payment += payment

        bucket = by_category.setdefault(
            row["category"], {"balance": Decimal("0"), "payment": Decimal("0")}
        )
        bucket["balance"] += balance
        bucket["payment"] += payment

    return {
        "balance": total_balance,
        "payment": total_payment,
        "by_category": _ordered_by_category(by_category),
    }


def build_profile(left_entries, right_entries):
    """The complete view model for one household page.

    Pure: takes two lists of entry dicts, returns nested plain data. The view
    converts model instances in and renders the result out.
    """
    rows = merge_entries(left_entries, right_entries)

    rows_by_category = {}
    for row in rows:
        rows_by_category.setdefault(row["category"], []).append(row)

    return {
        "rows": rows,
        "rows_by_category": _ordered_by_category(rows_by_category),
        "totals": household_totals(rows),
        "joint_count": sum(1 for row in rows if row["is_joint"]),
        "left_has_data": bool(left_entries),
        "right_has_data": bool(right_entries),
    }


def entry_as_dict(entry):
    """Adapt a SoftPullEntry model instance to the plain dict used here.

    Lives in this module so the shape is defined in exactly one place, but
    takes a duck-typed object so the tests never need the ORM. balance_amount,
    payment_amount, and credit_limit must be Decimal or None -- household_totals
    adds them to a running Decimal total and cannot mix in a float.
    """
    return {
        "entry_id": entry.id,
        "user_id": entry.user_id,
        "category": entry.category,
        "lender": entry.lender,
        "balance_amount": entry.balance_amount,
        "payment_amount": entry.payment_amount,
        "credit_limit": entry.credit_limit,
        "account_mask": entry.account_mask,
        "account_responsibility": entry.account_responsibility,
        "flag_for_including": entry.flag_for_including,
        "omitted": getattr(entry, "omitted", False),
        # getattr, not attribute access: this adapter is duck-typed on purpose
        # so tests can pass a plain object without every field present.
        "client_token": getattr(entry, "client_token", None),
        "ownership": getattr(entry, "ownership", "personal"),
        # When the entry was pulled. _joint_row uses it to tell which of two
        # disagreeing figures is the current one; None simply disables that.
        "created_at": getattr(entry, "created_at", None),
    }
