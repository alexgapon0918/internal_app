"""Where a soft-pull row came from: a rep, a credit report, or neither.

EXSTNGIMPL-341. jane, 2026-09-15, answering how far a household pull should
overwrite: "you can mark manual input and verified input -- so the rep can tick
or untick them."

That replaces deletion with judgement. Nothing is erased; the rep is told which
rows a credit report stands behind and which a person typed, and decides with
the include/exclude tick that already exists on every row.

THREE states, not the two jane named, because the book has a third and calling
it either name would be a lie. Measured on production 2026-09-15:

    source            rows    carrying a vendor token
    ---------------------------------------------------
    (null)          11,364                          0
    prefi              479                        479
    manual              35                          0
    prefi_property       1                          1

The 11,364 predate provenance being tracked at all. Nobody typed them in the
portal, so "Manual" is false; no pull stands behind them, so "Verified" is
worse -- it would assert a credit report backs a figure that has none, which is
the one direction a rep must never be misled in. They report as UNKNOWN and
render no marker, the same way _provenance_dot renders nothing for an untracked
field rather than a confident grey dot.

ON NAMING. EXSTNGIMPL-315 carries George Kartozia's instruction that the
provenance dot must not reveal where data comes from -- colour only, and both
sourced states read the same word. This marker is compatible and deliberately
so: "Verified" and "Manual" say whether a human keyed the row, never which
bureau, vendor or feed produced it. Keep it that way.
"""

VERIFIED = "verified"
MANUAL = "manual"
UNKNOWN = "unknown"

# What a rep reads. Neither word names a source; see ON NAMING above.
LABELS = {
    VERIFIED: "Verified",
    MANUAL: "Manual",
}


def entry_origin(entry):
    """VERIFIED, MANUAL or UNKNOWN for one soft-pull row.

    A vendor token is the strongest evidence available: it is issued by the
    pull itself and is what makes a re-pull idempotent, so a row carrying one
    demonstrably came from a credit report. `source` is checked too because
    prefi_property rows are written by the property path, and because a future
    pull path might set source before tokens are assigned.

    Order matters. A row that is somehow both is VERIFIED: the token is
    evidence, `source` is a label, and evidence wins.
    """
    if entry is None:
        return UNKNOWN

    token = _attr(entry, "client_token")
    if token:
        return VERIFIED

    source = (_attr(entry, "source") or "").strip().lower()
    if source.startswith("prefi"):
        return VERIFIED
    if source == "manual":
        return MANUAL
    return UNKNOWN


def entry_origin_label(entry):
    """The word to print, or "" when there is nothing honest to say."""
    return LABELS.get(entry_origin(entry), "")


def _attr(entry, name):
    """Rows reach templates as objects and as dicts (see entry_as_dict)."""
    if isinstance(entry, dict):
        return entry.get(name)
    return getattr(entry, name, None)
