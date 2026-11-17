"""Which clients a caller may see. The one place that decides it.

Today's rule is the portal's: any signed-in rep who has passed two-factor sees
every client. team.goodloan.ai's client list and client page are
@login_required and nothing narrower, and ClientOwner only records who
registered a client by hand; it grants nothing. The service token sees every
client too, because goodloan-api uses it only where no rep is involved.

So nothing is filtered yet, on purpose: the app must not show a rep less (or
more) than the portal does. When roles and assignments land (the God View
models), they change ``visible_user_ids`` here and every endpoint follows,
because every endpoint asks through this module.
"""


def visible_user_ids(principal, user_ids):
    """The subset of ``user_ids`` this caller may see."""
    return set(user_ids)


def can_see(principal, user_id):
    return user_id in visible_user_ids(principal, [user_id])
