"""Exception hierarchy for the Pre-Fi vendor client."""


class PreFiError(Exception):
    """Any Pre-Fi failure the rep should see as 'try again or go manual'."""


class PreFiAuthError(PreFiError):
    """Token missing, expired, or rejected. Not retryable; page an admin."""


class PreFiNameError(PreFiError):
    """A name this client refused BEFORE calling the vendor.

    EXSTNGIMPL-376 added a local check so a name the vendor's rule cannot
    accept costs no inquiry. That made a PreFiError ambiguous: the view
    records every one as a "Failure" row in prefi_prequalifications, which its
    own docstring calls the audit record proving permissible purpose. A
    request that never left this server is not a vendor transaction, and
    filing it as one puts non-events in an append-only FCRA table.

    Caught separately by the view, which returns the message and writes no
    row.
    """
