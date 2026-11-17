"""Merged-duplicate filtering for anything that lists or searches clients.

EXSTNGIMPL-325 category 6, which jane called the highest-risk item on the
ticket.

When two lead lists carry the same person, the data layer picks one as current
and records the decision by setting `users.primary_user_id` on the stale row to
point at the live one. That decision was honoured in exactly ONE place -- the
CallTools screen pop -- so the client list a rep browses and searches rendered
both halves. The reported case, Joanna Felt, showed twice with a different
phone, a different email, and $1,811.61/mo of savings on the stale row against
$1,104.06 on the live one: 64% too high, on the wrong number.

Book-wide there are 1,131 stale rows pointing at 1,125 live ones. Of the 664
pairs where both halves carry a cached saving, the stale half shows MORE in 442
of them -- worst case +$6,672.78/mo -- so a rep landing on the wrong half is
usually landing on the more flattering one.

WHY `.extra()` AND NOT A MODEL FIELD. `primary_user_id` is a real column that
is deliberately absent from the `Users` model. `_user_positional_data` reads
`financial_status` columns POSITIONALLY from `data[13]` across 79 call sites,
and the list is assembled as `user_data + financial_status_data[1:]`; declaring
another field on `Users` shifts every index after it. See
`sales_app/tests/test_positional_contract.py`, which exists to catch exactly
that. Filtering in SQL keeps the column out of the model.

Do not convert this into a default manager either: several paths legitimately
need a stale row by primary key -- the merge tooling, and any direct link a rep
has already saved -- and a default manager would make those silently 404.
"""

from sales_app.models import Users


def live_users():
    """`Users` excluding the stale half of every merged pair.

    Use this as the base of any queryset that produces a LIST a rep chooses
    from. Lookups by primary key should keep using `Users.objects`, so an
    existing link to a merged row still resolves.
    """
    return Users.objects.extra(where=["primary_user_id IS NULL"])
