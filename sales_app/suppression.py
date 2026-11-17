"""May we contact this person? ISA-12.

`dnc.py` owns the Do-Not-Call list and how a person is matched against it.
This module owns the question every outbound path has to ask before it puts
somebody in a CallTools upload, a Bonzo file, a mail file or a bulk PDF batch,
or creates them as a client: `is_contactable(user, channel)`.

Three sources say no, checked in this order:

* `Users.do_not_call` -- set by the GHL DND webhook (EXSTNGIMPL-265 item 1),
  which is how GHL's DND tag reaches us.
* an ACTIVE `DncBlacklist` row matching on phone, email or name+ZIP -- the
  same three keys, in the same priority, as `dnc.find_blacklist_row` and the
  pipeline filter. The keys come from `dnc.normalize_phone`,
  `dnc.normalize_email` and `dnc.name_zip_key`, never a copy of them.

Why not call `find_blacklist_row` itself: it answers "is this person already
on file", for de-duplicating writes, so it returns REMOVED rows too and
compares ZIPs raw. A suppression check has to skip a removed row (someone
taken off in error must become contactable again) and has to pad the ZIP
(`7762` and `07762` are one Wall Township client), which is exactly what
`name_zip_key` exists for.

Every channel is suppressed. Salvador decided this on 2026-10-16: anyone on
the internal list gets no call, text, email or mail. `channel` is still
required so the audit log says which path asked, and so narrowing the rule
later is a one-line change to SUPPRESSED_CHANNELS rather than a hunt through
every caller.
"""

import csv
import io
import logging
import re

from sales_app.dnc import name_zip_key, normalize_email, normalize_phone

log = logging.getLogger(__name__)

CALL = "call"
TEXT = "text"
EMAIL = "email"
MAIL = "mail"
CHANNELS = frozenset({CALL, TEXT, EMAIL, MAIL})

# Decided 2026-10-16 (ISA-12): the internal list suppresses all channels.
SUPPRESSED_CHANNELS = CHANNELS

_NON_ALNUM = re.compile(r"[^A-Z0-9]")


def _contact_keys(user):
    """(phone, email, name+zip) comparison keys for a client-shaped object."""
    return (
        normalize_phone(getattr(user, "phone_number", None)),
        normalize_email(getattr(user, "email", None)),
        name_zip_key(
            getattr(user, "first_name", ""),
            getattr(user, "last_name", ""),
            getattr(user, "zip_code", ""),
        ),
    )


def _row_reason(row_id, key_name):
    return f"on the DNC list (row {row_id}, matched on {key_name})"


class SuppressionIndex:
    """The active DNC list held in memory, for paths that check many people.

    An export walks up to ~225k clients. Three queries each would be ~675k
    round trips; the list itself is a few thousand rows. Load it once, then
    `is_contactable(user, channel, index=index)` costs no queries at all.

    Build it at the start of the run, not at import: a person added to the
    list five minutes ago must be suppressed by the export started now.
    """

    def __init__(self, rows):
        self.by_phone = {}
        self.by_email = {}
        self.by_name_zip = {}
        for row_id, phone, email, first, last, zip_code in rows:
            # setdefault: when two rows share a key the lowest id wins, so a
            # re-run reports the same row in its log.
            if phone:
                self.by_phone.setdefault(phone, row_id)
            if email:
                self.by_email.setdefault(email, row_id)
            key = name_zip_key(first, last, zip_code)
            if key:
                self.by_name_zip.setdefault(key, row_id)

    @classmethod
    def load(cls):
        from sales_app.models import DncBlacklist

        return cls(
            DncBlacklist.objects.active()
            .order_by("id")
            .values_list(
                "id",
                "phone_normalized",
                "email",
                "first_name",
                "last_name",
                "zip_code",
            )
        )

    def match(self, user):
        """The reason this person is on the list, or None."""
        phone, email, name_zip = _contact_keys(user)
        if phone and phone in self.by_phone:
            return _row_reason(self.by_phone[phone], "phone")
        if email and email in self.by_email:
            return _row_reason(self.by_email[email], "email")
        if name_zip and name_zip in self.by_name_zip:
            return _row_reason(self.by_name_zip[name_zip], "name+ZIP")
        return None


def _match_one(user):
    """Single-person lookup against the active list, without loading it all."""
    from django.db.models import Q

    from sales_app.models import DncBlacklist

    active = DncBlacklist.objects.active().order_by("id")
    phone, email, name_zip = _contact_keys(user)

    if phone:
        row_id = (
            active.filter(phone_normalized=phone).values_list("id", flat=True).first()
        )
        if row_id is not None:
            return _row_reason(row_id, "phone")
    if email:
        row_id = active.filter(email=email).values_list("id", flat=True).first()
        if row_id is not None:
            return _row_reason(row_id, "email")
    if name_zip:
        # The stored ZIP may be the legacy truncated form (`7762`) or carry a
        # +4, so narrow by both shapes in SQL and let name_zip_key -- which
        # also folds O'Neill into ONeill -- make the actual decision.
        zip5 = name_zip.rsplit("|", 1)[1]
        candidates = active.filter(
            Q(zip_code__startswith=zip5) | Q(zip_code=zip5.lstrip("0"))
        ).values_list("id", "first_name", "last_name", "zip_code")
        for row_id, first, last, zip_code in candidates:
            if name_zip_key(first, last, zip_code) == name_zip:
                return _row_reason(row_id, "name+ZIP")
    return None


def is_contactable(user, channel, *, index=None):
    """(True, "") when we may contact this person on `channel`, else
    (False, reason).

    `user` is anything client-shaped: a saved `Users` row, an unsaved one built
    from a form, or a stand-in with phone_number / email / first_name /
    last_name / zip_code / do_not_call attributes. Pass `index` from
    `SuppressionIndex.load()` when checking many people.
    """
    if channel not in CHANNELS:
        raise ValueError(f"unknown contact channel {channel!r}")
    if channel not in SUPPRESSED_CHANNELS:
        return True, ""

    if getattr(user, "do_not_call", False):
        return False, "do_not_call is set on the client (GHL DND)"

    reason = index.match(user) if index is not None else _match_one(user)
    if reason:
        return False, reason
    return True, ""


def log_suppression(user, *, channel, path, reason, actor=None, overridden=False):
    """One audit line per suppressed person: who, which path, why.

    `overridden` records a DNC manager going ahead anyway, which the audit
    trail must tell apart from a person actually withheld.
    """
    log.warning(
        "DNC suppression: client %s (%s %s) %s %s [%s] by %s: %s",
        getattr(user, "user_id", None) or "(new)",
        getattr(user, "first_name", "") or "",
        getattr(user, "last_name", "") or "",
        "OVERRIDDEN by a DNC manager on" if overridden else "withheld from",
        path,
        channel,
        actor or "system",
        reason,
    )


def partition_contactable(users, *, channel, path, actor=None, index=None):
    """Split `users` into (contactable, suppressed) and log each suppression.

    `suppressed` is a list of (user, reason) pairs so the caller can report
    them -- the bulk PDF jobs list them in the batch output.
    """
    if index is None:
        index = SuppressionIndex.load()
    contactable, suppressed = [], []
    for user in users:
        ok, reason = is_contactable(user, channel, index=index)
        if ok:
            contactable.append(user)
        else:
            log_suppression(
                user, channel=channel, path=path, reason=reason, actor=actor
            )
            suppressed.append((user, reason))
    return contactable, suppressed


def suppressed_csv(suppressed):
    """The skipped people as CSV, for a batch's output. No address on purpose:
    this file says who was withheld, it must never be usable as a mail file."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["user_id", "first_name", "last_name", "reason"])
    for user, reason in suppressed:
        writer.writerow(
            [user.user_id, user.first_name or "", user.last_name or "", reason]
        )
    return out.getvalue()


def _name_token(value):
    return _NON_ALNUM.sub("", str(value or "").upper())


def name_state_match(first_name, last_name, state):
    """An active DNC row with this exact name in this state, or None.

    ONLY for Elementix promotion. A vendor investor arrives with a name and a
    state and nothing else -- no phone, email or ZIP -- so the three real keys
    can never fire and the check would be a silent no-op. Name+state is looser
    than name+ZIP (two different ADAM PAIGEs exist in the vendor's own list),
    so the promotion view treats a hit as "possible match": it blocks a normal
    rep and lets a DNC manager confirm it is somebody else.
    """
    from sales_app.models import DncBlacklist

    first, last = _name_token(first_name), _name_token(last_name)
    state = (state or "").strip().upper()
    if not first or not last or not state:
        return None
    # Scanned in Python, not filtered on last_name__iexact, so punctuation
    # variants (O'NEILL vs ONEILL) still match. One state's rows only.
    for row in DncBlacklist.objects.active().filter(state__iexact=state).order_by("id"):
        if _name_token(row.first_name) == first and _name_token(row.last_name) == last:
            return row
    return None


DNC_MANAGER_PERM = "auth_app.can_manage_dnc"


def gate_new_client(request, candidate, *, path, name_state=False):
    """Should creating this client be refused? Returns (blocked, message).

    Used by the manual-add views and Elementix promotion. Checks the DNC list
    only, NOT `candidate.do_not_call`: on an unsaved client that flag is
    whatever the form posted, not a record that anybody asked us anything.

    A normal rep is blocked. A DNC manager (`can_manage_dnc`) may go ahead --
    they can tell a namesake from the person on the list -- and gets the
    reason back as a warning; the caller then sets `do_not_call` on the new
    row so it is marked in the portal and suppressed by every export.
    Either way the attempt is logged.

    `name_state=True` adds the looser `name_state_match` when no real key
    matched -- for Elementix promotion, whose record has no other key.
    """
    reason = _match_one(candidate)
    if not reason and name_state:
        row = name_state_match(
            candidate.first_name,
            candidate.last_name,
            getattr(candidate, "state", None),
        )
        if row is not None:
            reason = f"a possible match for DNC row {row.id} (same name and state)"
    if not reason:
        return False, ""

    manager = request.user.has_perm(DNC_MANAGER_PERM)
    log_suppression(
        candidate,
        channel=CALL,
        path=path,
        reason=reason,
        actor=request.user.get_username(),
        overridden=manager,
    )
    if manager:
        return False, (
            f"This person is {reason}. Created because you manage the DNC "
            "list; they are marked Do Not Call and withheld from every export."
        )
    return True, (
        f"This person is {reason} and cannot be added as a client. If you "
        "believe it is a different person, ask a DNC manager to add them."
    )
