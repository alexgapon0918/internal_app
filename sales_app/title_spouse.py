"""Who the title names beside the client, and what the file should say about it.

EXSTNGIMPL-381 pre-fills the Add spouse dialog from this; EXSTNGIMPL-395 keeps
the client's Spouse Name (financial_status.wife_husband_names) in step with it.
Both read the same thing: the title's owner block, which is what the Property
Data page shows under Owner Information.

Pure: no Django, no ORM. completeness/spouse_sync.py does the reads and writes
and hands plain values in, so every rule here is testable without a database.

What counts as the spouse on title, and why each condition is there:

* The CLIENT must be a current owner. Otherwise the record describes somebody
  else's household -- a buyer the client sold to, a landlord, a relative at
  the same address -- and its other owner is not this client's spouse.
* Exactly one OTHER owner, an individual. A company or trust co-owner is not a
  person, and an owner the client's own name also matches (a JR/SR pair, say)
  cannot be told apart from the client.
* That owner's first AND last name are both on the record. The vendor splits
  them into their own fields; when either is missing nothing is guessed out of
  the full-name string.
* Only the FIRST WORD of the vendor's first-name field is the first name. The
  field carries middle names and initials -- the first production dry run
  proposed 'Rebecca' -> 'Rebecca A', 'Michael' -> 'Michael J', 'Pedro' ->
  'Pedro Ramon' -- and Spouse Name holds a first name only: link_households
  matches it exactly against the partner's first_name, so 'Rebecca A' would
  unlink a couple.
* A lone initial ('J') is not a first name, and it marks an owner block whose
  name fields cannot be trusted at all: user 2160's title has owner 2 as first
  'J', last 'Diana', for the spouse the same record's buyers call 'Diana J
  Hyde'. Neither name is used -- Spouse Name is left alone, and the Add spouse
  dialog gets no last name rather than 'Diana'.

The title cannot say the co-owner is a SPOUSE rather than a sibling or a
parent. Nothing in the payload can, so the rep confirms in the dialog, and a
rep's own edit to Spouse Name outranks the sync (see decide_sync).
"""

import re
from dataclasses import dataclass
from typing import Optional

from sales_app.property_sold import name_tokens, person_is_named_in

_OWNER_FIELDS = ("owner1", "owner2")
_INDIVIDUAL = "individual"

# More than one person written into one field: "JOHN & JANE", "PORFIRIO/TUBENS"
# (345 stored rows, see utils/person_name.py), "JOHN AND JANE", "JOHN, JANE".
_SEVERAL_PEOPLE = re.compile(r"[&/,+;]|\bAND\b", re.IGNORECASE)


@dataclass(frozen=True)
class TitleSpouse:
    #: Both '' when the title gives only an initial; see read_title_household.
    first_name: str
    last_name: str

    @property
    def key(self):
        """Comparable identity, so a re-fetch of the same deed is not a change."""
        return (tuple(name_tokens(self.first_name)), tuple(name_tokens(self.last_name)))


@dataclass(frozen=True)
class TitleHousehold:
    """What one title record says about the client's household.

    ``client_on_title`` False means the record says nothing about this client
    and must not be acted on. True with ``spouse`` None means the client holds
    the title alone (or with someone who is not an individual).
    """

    client_on_title: bool
    spouse: Optional[TitleSpouse] = None


NOT_ON_TITLE = TitleHousehold(client_on_title=False)


def _clean(value):
    return " ".join(str(value).split()) if value is not None else ""


def _given_name(value):
    """The first word of the vendor's first-name field, or '' for an initial."""
    first = _clean(value).split(" ")[0]
    return first if sum(ch.isalpha() for ch in first) >= 2 else ""


def read_title_household(data, first_name, last_name):
    """The client's household as the title's owner block records it.

    ``data`` is the PropertyDetail payload's "data" block (PropertyRecord
    stores the response under a top-level "data" key).
    """
    owner_info = (data or {}).get("ownerInfo") if isinstance(data, dict) else None
    if not isinstance(owner_info, dict):
        return NOT_ON_TITLE

    owners = []
    for prefix in _OWNER_FIELDS:
        full = _clean(owner_info.get(f"{prefix}FullName"))
        if full:
            owners.append((prefix, full))

    is_client = {
        prefix: person_is_named_in(first_name, last_name, full)
        for prefix, full in owners
    }
    if not any(is_client.values()):
        return NOT_ON_TITLE

    others = [prefix for prefix, _full in owners if not is_client[prefix]]
    # Both owners read as the client (a JR and SR, or the same person twice):
    # nobody on the title is distinguishable as someone else.
    if not others:
        return TitleHousehold(client_on_title=True)

    if _clean(owner_info.get("companyName")) or owner_info.get("corporateOwned"):
        return TitleHousehold(client_on_title=True)

    prefix = others[0]
    owner_type = _clean(owner_info.get(f"{prefix}Type")).lower()
    if owner_type and owner_type != _INDIVIDUAL:
        return TitleHousehold(client_on_title=True)

    first = _clean(owner_info.get(f"{prefix}FirstName"))
    last = _clean(owner_info.get(f"{prefix}LastName"))
    if not first or not last:
        return TitleHousehold(client_on_title=True)

    given = _given_name(first)
    # Someone is there, so this is not "no spouse" -- but an initial-only
    # first name means the name fields are not to be trusted (module notes).
    if not given:
        return TitleHousehold(client_on_title=True, spouse=TitleSpouse("", ""))

    return TitleHousehold(
        client_on_title=True, spouse=TitleSpouse(first_name=given, last_name=last)
    )


def is_own_first_name(value, client_first_name):
    """Does the stored spouse name just repeat the client's own first name?

    1,710 production files carry the client's own first name in the spouse
    field (see link_households). It names nobody, so it is treated as blank.
    """
    stored = name_tokens(value)
    own = name_tokens(client_first_name)
    return bool(stored) and stored == own


def stored_spouse_first_name(value, *, client_first_name, surnames=()):
    """The spouse's first name out of the stored Spouse Name, or ''.

    The column holds whatever the source wrote: "Jane", "JANE SCHUMACHER",
    "John & Jane", the client's own name. Only an unambiguous single person
    yields a first name:

    * several people in one value -> '' (which of them is the spouse?)
    * the client's own first name  -> '' (names nobody, see is_own_first_name)
    * a trailing known surname -- the client's, or the title spouse's -- is
      dropped, so "JANE SCHUMACHER" with SCHUMACHER known gives "JANE". An
      unknown trailing word is kept: "MARY ANN" is a first name.
    """
    text = _clean(value)
    if not text or _SEVERAL_PEOPLE.search(text):
        return ""
    if is_own_first_name(text, client_first_name):
        return ""

    words = text.split(" ")
    known = {tuple(name_tokens(s)) for s in surnames if name_tokens(s)}
    if len(words) > 1 and tuple(name_tokens(words[-1])) in known:
        words = words[:-1]
    first = " ".join(words)
    if is_own_first_name(first, client_first_name):
        return ""
    return first


# --- EXSTNGIMPL-395: keeping Spouse Name in step with the title -------------

#: Who last set the client's Spouse Name, as far as the sync is concerned.
OWNER_NONE = "none"  # never synced, never hand-edited since the sync existed
OWNER_SYNC = "sync"  # the sync wrote it
OWNER_REP = "rep"  # a rep typed it on the Edit page
OWNER_OTHER = "other"  # some other recorded provenance -- not ours to touch

WRITE = "write"
CLEAR = "clear"
KEEP = "keep"


@dataclass(frozen=True)
class SyncDecision:
    action: str  # WRITE / CLEAR / KEEP
    value: Optional[str] = None  # for WRITE
    reason: str = ""


def decide_sync(*, household, previous, stored, client_first_name, owner):
    """What a fresh title record means for the client's Spouse Name.

    ``household`` is read_title_household() of the record just stored;
    ``previous`` is the same for the record it replaced, or None when there was
    none. ``owner`` is one of the OWNER_* constants.

    The rule (owner decision 2026-10-14, "title wins unless rep edited"):

    * The title fills a blank, replaces a value that only repeats the client's
      own name, replaces whatever the sync wrote before, and replaces values
      nobody has touched since the sync existed -- those are the stale imports
      the ticket is about.
    * A rep's hand edit stands until the TITLE'S spouse changes. A rep who
      corrected a deed that still lists an ex-spouse should not be overwritten
      by the same deed on its next fetch; a new deed is new evidence.
    * A spouse the sync put there is cleared when the title stops naming one.
      Anything else is left: plenty of spouses are not on title, and the
      bureau or a rep may know about them.
    """
    if not household.client_on_title:
        return SyncDecision(KEEP, reason="client not on title")
    if owner == OWNER_OTHER:
        return SyncDecision(KEEP, reason="provenance recorded for another reason")

    spouse = household.spouse
    blank = not _clean(stored) or is_own_first_name(stored, client_first_name)

    if spouse is None:
        if owner == OWNER_SYNC and not blank:
            return SyncDecision(CLEAR, reason="title no longer names a spouse")
        return SyncDecision(KEEP, reason="title names no spouse")

    # Someone is on the title, but only by initial: nothing to write, and
    # nothing to clear either -- they have not left.
    if not spouse.first_name:
        return SyncDecision(KEEP, reason="title gives only an initial")

    # A co-owner with the client's own first name is almost always the client
    # again under another surname (NICKOLA LAMPLEY and NICKOLA CURRY on one
    # deed, in the 2026-10-15 production dry run). Writing it would recreate
    # exactly the self-named value treated as blank above.
    if is_own_first_name(spouse.first_name, client_first_name):
        return SyncDecision(KEEP, reason="title co-owner has the client's first name")

    if owner == OWNER_REP and not blank:
        title_changed = (
            previous is not None
            and previous.client_on_title
            and (previous.spouse.key if previous.spouse else None) != spouse.key
        )
        if not title_changed:
            return SyncDecision(KEEP, reason="rep edit stands")

    return SyncDecision(WRITE, value=spouse.first_name, reason="title spouse")


def describe_change(decision, stored, client_first_name):
    """What a decision does to the stored name, in words for the backfill report.

    The same name in another spelling ('Jon' / 'JON') is "already matches":
    spouse_sync keeps the stored text and only records that the title agrees.
    """
    if decision.action == CLEAR:
        return "clears a name the title no longer gives"
    if decision.action != WRITE:
        return decision.reason
    if not _clean(stored):
        return "fills a blank"
    if name_tokens(stored) == name_tokens(decision.value):
        return "already matches (marked as from the title)"
    if is_own_first_name(stored, client_first_name):
        return "replaces the client's own name"
    return "changes the name"
