"""Deciding whether the spouse a rep just typed is already a client of ours.

EXSTNGIMPL-356. Pure functions only -- no Django, no ORM, no I/O. views.py
runs the queries and passes plain values in, the same split utils/household.py
uses, so the match rules are testable without a database.

The one rule this module exists to enforce: **a name alone is never a match.**
The investor feed already produced two different people called ADAM PAIGE
(EXSTNGIMPL-322), and a rep typing a name into a box is exactly how a third
one gets created. Phone carries the match. A name may only ever *support* a
match that the shared address already makes plausible.
"""

import re

_WHITESPACE = re.compile(r"\s+")
_NON_DIGIT = re.compile(r"\D")

#: The phone number given is the same number we already hold for someone.
#: Strong enough to offer a link on its own.
MATCH_PHONE = "phone"

#: Same surname AND living at the primary's address. Never on its own -- the
#: address is what makes it more than a name, and even together the rep
#: decides, because two generations at one address share both.
MATCH_NAME_AND_ADDRESS = "name_and_address"

#: Reasons we will act on without asking. Only the phone qualifies.
_STRONG = frozenset({MATCH_PHONE})


def norm_name(value):
    """Upper-cased, whitespace-collapsed name. '' when absent."""
    if value is None:
        return ""
    return _WHITESPACE.sub(" ", str(value).upper().strip())


def norm_address(value):
    """Upper-cased, whitespace-collapsed street address. '' when absent.

    Layout only -- no abbreviation expansion, no ST/STREET equivalence. This
    compares a candidate against the *primary's own stored address*, which is
    the same string the household auto-linker keys on, so the two agree or
    they do not. Guessing that two spellings are one place is what
    [[household-spouse-named-but-not-a-client]] measured as a dead end: of
    125,545 single-occupant cases only 96 were address-spelling misses.
    """
    if value is None:
        return ""
    return _WHITESPACE.sub(" ", str(value).upper().strip())


def norm_zip(value):
    """Comparable 5-digit ZIP. '' when absent.

    Leading zeros are stripped before comparing because legacy rows hold
    ``1720`` where new ingest holds ``01720`` -- the same hole
    ``zip_dedup_keys`` patches for the dedup index (EXSTNGIMPL-323).
    """
    if value is None:
        return ""
    digits = _NON_DIGIT.sub("", str(value))
    return digits.lstrip("0")


def phone_digits(value):
    """The 10 national digits of a phone number. '' when not a usable number.

    Mirrors utils.phone_utils.extract_phone_digits but returns '' rather than
    a short prefix for anything that is not 10 digits, because a partial
    number must never match: '' compares equal to nothing here.
    """
    if value is None:
        return ""
    digits = _NON_DIGIT.sub("", str(value))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else ""


def match_reason(
    *,
    typed_phone,
    typed_last_name,
    candidate_phone,
    candidate_last_name,
    candidate_address,
    candidate_zip,
    primary_address,
    primary_zip,
):
    """Why this existing client might be the spouse just typed, or None.

    Returns MATCH_PHONE, MATCH_NAME_AND_ADDRESS, or None. Order matters only
    in that the phone is reported when both hold: it is the stronger signal
    and the one the rep should see named.

    None is the answer for a surname that agrees and nothing else. That is
    deliberate and is the acceptance criterion "matching never keys on name
    alone".
    """
    typed = phone_digits(typed_phone)
    theirs = phone_digits(candidate_phone)
    if typed and typed == theirs:
        return MATCH_PHONE

    last = norm_name(typed_last_name)
    if not last or last != norm_name(candidate_last_name):
        return None

    # The surname agrees. That is evidence only if they already live where the
    # primary lives, and only if we actually know where that is -- two blank
    # addresses are not a shared one.
    address = norm_address(primary_address)
    zip_code = norm_zip(primary_zip)
    if not address or not zip_code:
        return None
    if address != norm_address(candidate_address):
        return None
    if zip_code != norm_zip(candidate_zip):
        return None
    return MATCH_NAME_AND_ADDRESS


def is_strong(reason):
    """True when a reason is on its own enough to offer a link confidently.

    Only the phone is. A name-and-address hit is shown to the rep as a
    candidate to judge, never presented as the answer -- John Sr. and John Jr.
    share both.
    """
    return reason in _STRONG


def describe_reason(reason):
    """Rep-facing wording for a match reason. '' for None."""
    if reason == MATCH_PHONE:
        return "Same phone number"
    if reason == MATCH_NAME_AND_ADDRESS:
        return "Same last name at this address"
    return ""
