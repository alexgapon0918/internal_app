# One-click household soft pull — design

**Date:** 2026-08-04
**Status:** approved, not implemented
**Branch:** `feat/household-one-click-soft-pull`

## Problem

To populate a household view today a rep must run Pre-Fi twice, from two
different client pages, and click Save on each. Nothing on either page says so.
The `View household` button also sits at the top of the client page beside the
*User Details* heading, far from `Update Data From SoftPull` at the bottom of a
different card, so the two halves of one job are visually unrelated.

Worked example: **JAMES JOHNSON (98866)** and **Rebecca Martinez (270845)**, both
at **14 COPPER LOOP, 27332** — household 1, the only household in production
with saved soft-pull data on both sides.

## Goal

One action on either spouse's page pulls both credit reports, with
`View household` sitting next to the button that produced the data.

**What "one action" does and does not cover.** The spouse's rows are written to
their own file immediately, because there is no screen on which to review them.
The rows for the client whose page the rep is on land in that page's editable
table and are committed by the existing **Save** button, exactly as today — the
rep is looking at them, so they still get reviewed.

So the household view fills in on the spouse's side straight away and on the
client's side once the rep clicks Save. The full flow is: *Update Data From
SoftPull* → tick both borrowers → **Save** → *View household*. That is one extra
click, on the page the rep is already on.

An earlier draft of this line promised the household view was "immediately
populated". That overstated it and contradicted §4 step 1 below. Removing rep
review of the client's own rows to make it literally true would trade away the
safer half of the design; it is deliberately not done.

## Symmetry is a requirement, not a nicety

`HouseholdMember.role` is assigned by `user_id` order — `primary` means only
"lower `user_id`" and carries no financial meaning. **Nothing in this feature may
branch on `role`.** The only distinction is *the page you are on* ("self") versus
*the other active member* ("partner"). Starting from Rebecca's page must behave
exactly as starting from James's, with the two people swapped.

## Design

### 1. Shared partner lookup

New helper in `views.py`:

```
_household_partner(user_id) -> (household_id, partner_user) | (None, None)
```

Returns the other active member (`unlinked_at IS NULL`) of the household this
user belongs to. Wrapped in the same defensive `try/except` `user_detail`
already uses: `household_members` was created by hand-applied SQL rather than
`manage.py migrate` (`AuthRouter.allow_migrate` returns False for `sales_app` on
`default`), so a missing table must degrade to "no household" rather than 500 the
most-visited page in the app.

Called by both `user_detail` and `soft_pull_view`. Returns `(None, None)` when
the household does not have exactly two active members.

### 2. Button placement

`templates/user_detail.html`: move the `View household` anchor out of the
`User Details` heading row (currently ~line 90) to sit directly beneath
`Update Data From SoftPull` (~line 443). Still gated on `{% if household_id %}`.
Identical on both spouses' pages.

### 3. Consent modal — one checkbox per person

`templates/soft_pull.html`. When `partner` is present the modal shows both names
and a checkbox each:

```
Update Soft Credit Pull  —  14 Copper Loop

By continuing, each borrower named below authorizes a soft inquiry of
their consumer credit report under the FCRA...

[x] JAMES JOHNSON agreed to the disclaimer
[x] Rebecca Martinez agreed to the disclaimer

                              [ Cancel ]  [ Run pulls ]
```

- `Run pulls` enables once **either** box is ticked.
- Ticking only self reproduces today's behaviour exactly.
- The plural copy is a new disclosure and records as **`v3`**
  (`PREFI_DISCLAIMER_VERSION_HOUSEHOLD`). The unchanged single-borrower text
  stays **`v2`**. Two versions coexisting is correct — the version is stored per
  `PreFiPrequalification` row and different text must not share a version.
- No partner → the modal is unchanged.

**Why per-person and not one combined tick.** `prefi_prequalify` writes a
`PreFiPrequalification` row on every attempt and its docstring states that row
*is* the FCRA audit trail, Pre-Fi making Goodloan the originator of the inquiry.
A single tick firing two pulls would record that the partner consented on the
strength of an attestation that only named the client. The audit record must
match what the rep actually attested.

### 4. Click behaviour

**Each ticked box produces exactly one pull.** Self runs first when ticked:

1. If the self box is ticked: `POST /user/<self>/soft_pull/prefi/` — rows are
   inserted into the page's editable table by `insertPrefiRows`. **The rep still
   reviews and clicks Save.** Unchanged from today. The self pull never
   autosaves.
2. If the partner box is ticked: `POST /user/<partner>/soft_pull/prefi/` with
   `autosave`, `household_id` and `on_behalf_of`. The server pulls *and*
   persists the partner's rows under the partner's own `user_id`.

Only the partner ticked → only step 2 runs. That is a legitimate case (the
client was pulled this morning, the spouse never has) and must work rather than
being blocked by the UI.

If step 1 runs and fails, step 2 does not run — a half-executed action is worse
than a clean failure the rep can retry.

### 5. The autosave path

This is where the risk concentrates. Four guards:

**Authorisation.** The request body carries `household_id` and `on_behalf_of`
(the page the rep is on). The server accepts the autosave only when the active
member set of `household_id` is exactly `{on_behalf_of, <path user_id>}` — both
present, both active, and the path user is not the same as `on_behalf_of`.
Anything else is rejected with 403 and no pull is attempted. Without this check,
`autosave` against an arbitrary `user_id` becomes a way to write soft-pull rows
into any client's file.

A pull with no `autosave` flag is unaffected and needs neither field, so the
existing single-borrower path keeps its current request shape.

**Refresh by `client_token`, never delete.** Reuse the existing upsert: a token
identifies the same account across re-pulls, so an account seen again updates in
place and a genuinely new account inserts. Manual rows carry no token and are
untouched. Accounts that dropped off the report are **not** deleted — removing a
debt is a rep decision.

**Preserve `flag_for_including` on existing rows.** Today the flag is assigned
*outside* the `if existing:` guard:

```python
entry = existing or form.save(commit=False)
if existing:
    entry.category = ...          # only these are guarded
    entry.balance_amount = ...
entry.flag_for_including = entry_data.get(
    'flag_for_including',
    category != SoftPullEntry.Category.STUDENT_LOAN,   # default wins
)
```

So any re-pull whose payload omits the flag silently resets the rep's
include/exclude decisions to default.

**Corrected 2026-08-04, after implementation review.** An earlier draft of this
spec said the bug already fires on a manual re-pull. It does not. The current UI
always sends `flag_for_including` explicitly (`templates/soft_pull.html:2672`)
and re-applies prior include state keyed on `client_token` across a re-pull
(`~3501-3503`), so today's rep-driven path always hits the "explicit value wins"
branch. The defect is latent, not live.

It stops being latent here: the autosave path posts rows straight from
`to_soft_pull_rows` with no rep interaction and no remembered include state, so
it is the first caller that would actually hit the defaulting branch on an
existing row. The flag must be preserved for rows that already exist and
defaulted only for new ones.

**Never touch the partner's `FinancialStatus`.** `save_soft_pull_entry` and
`preview_soft_pull_benefits` both recompute it; the autosave must not.
`financial_status` is where Save previously zeroed real debts (181953's mortgage,
recovered from a snapshot), and the household view reads `soft_pull_entries`
directly, so the recompute buys nothing here.

**Scope new rows to the partner's lowest `financial_status_id`** — the row
`_soft_pull_entries_for` selects. Miss this and the rows save but the household
view cannot see them.

### 6. Refactor carried by this work

`save_soft_pull_entry` (~5675) and `preview_soft_pull_benefits` (~5851) each
carry a near-identical copy of the upsert. Extract it to one helper used by both
plus the new autosave path. The `FinancialStatus` recompute stays at the two
existing call sites and is *not* part of the helper — the risky step stays where
a rep is watching.

### 7. Errors and messaging

| Case | Result |
| --- | --- |
| Self pull fails | Banner; partner pull never fires |
| Partner pull fails | Self rows still load; *"Rebecca's pull failed — open her page and run it there."* |
| Partner box unticked | No partner pull, no partner consent record |
| No household | Modal and page identical to today |

### 8. Known limitation, stated deliberately

The partner's `FinancialStatus` will not reflect the auto-pull until someone
saves on their page, so their standalone savings figures stay as they were. The
household view is unaffected. Silently recomputing a second person's financials
from a page they are not on is the larger risk.

## Testing

- `_household_partner` is symmetric: partner of A is B and partner of B is A;
  `(None, None)` for no household, for an unlinked member, and when the table is
  missing.
- Modal renders two names only when a partner exists; one name otherwise.
- Autosave writes under the partner's `user_id` at their lowest
  `financial_status_id`.
- Autosave **refuses with 403 and runs no pull** when the active member set of
  `household_id` is not exactly `{on_behalf_of, path user_id}` — covering an
  unrelated client, an unlinked member, and `on_behalf_of == path user_id`.
- Autosave refreshes an existing row by `client_token` rather than duplicating.
- Autosave **preserves `flag_for_including`** on an existing row whose payload
  omits it, and applies the student-loan default only to new rows.
- Autosave never writes `financial_status`.
- Unticked partner box produces no pull and no `PreFiPrequalification` row.
- Starting from either spouse produces the same two writes.

Household tests run without a database (`SimpleTestCase`) where possible; the
full suite cannot complete because `sales_app.tests.test_database` hangs, so new
tests must be runnable as their own module.

## Out of scope

- Surfacing shared accounts the exact-lender rule declines to merge (tracked
  separately; needs its own table for the rep's decision).
- Any change to the merge rules themselves.
- Deleting soft-pull rows that dropped off a report.
