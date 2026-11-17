"""Which rep's action spent a vendor call (Quick Register, Epic 1).

ApiCallLedger rows are written deep inside the vendor helpers
(views._record_api_call, utils/datamoon/client._record), several calls below
any request. Threading a rep through every signature would touch every caller
of fetch_property_detail_api, fetch_and_store and friends. Instead the rep is
held in a context variable for the duration of a request, and the ledger
writers read it:

* RepAttributionMiddleware sets it for every request, lazily -- the request is
  stored, and request.user is only resolved when a ledger row is written, so
  a request that spends nothing costs nothing extra.
* attributed_to(user) sets it explicitly, for code that runs outside a
  request (a management command acting for a named rep) or wants to be
  explicit (Quick Register).

Outside both -- backfills, cron, webhooks -- current_rep() is (None, None)
and the row stays NULL, which is the truth: no rep spent it.
"""

import contextlib
import contextvars
import logging

logger = logging.getLogger(__name__)

# Either a request (resolved lazily) or a user object, or None.
_current = contextvars.ContextVar("ledger_rep", default=None)


def _resolve(holder):
    if holder is None:
        return None
    user = getattr(holder, "user", holder) if hasattr(holder, "META") else holder
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return user


def current_rep():
    """(rep_user_id, rep_username) for the call being recorded, or (None, None).

    Never raises: a bookkeeping lookup must not break a vendor call a rep is
    waiting on.
    """
    try:
        user = _resolve(_current.get())
        if user is None:
            return None, None
        return user.pk, (user.get_username() or "")[:150]
    except Exception:  # pragma: no cover - defensive
        logger.exception("could not resolve the rep for a ledger row")
        return None, None


def ledger_rep_fields():
    """The ApiCallLedger kwargs for the current rep."""
    rep_id, rep_username = current_rep()
    return {"rep_user_id": rep_id, "rep_username": rep_username}


@contextlib.contextmanager
def attributed_to(user):
    """Attribute every ledger row written inside the block to `user`."""
    token = _current.set(user)
    try:
        yield
    finally:
        _current.reset(token)


class RepAttributionMiddleware:
    """Make the signed-in rep available to the ledger writers for one request.

    Must sit after AuthenticationMiddleware. Stores the request, not the user,
    so the session is not read for requests that never write a ledger row.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _current.set(request)
        try:
            return self.get_response(request)
        finally:
            _current.reset(token)
