# Household view: account ownership labels

**Status:** approved 2026-07-30. Branch `feat/household-view`.

Give every row on the household view a short chip saying whose account it is,
and flag the rare ECOA codes that change how an account is treated.

## Why

The household view merges two spouses' credit reports into one list. Once
merged, a rep cannot tell from a row whether an account is the borrower's, the
spouse's, or shared. Per-row owner *names* were built and then removed on
2026-07-29 because repeating "SAMUEL" down a column was noise. A short role
chip carries the same information without the repetition.

Separately, `account_responsibility` (the ECOA code) distinguishes an
authorized-user account, which Fannie permits excluding from the borrower's
obligations entirely. Today that code is carried through the merge and never
shown.

## What the data actually supports

Measured read-only against production 2026-07-30 (11,674 `soft_pull_entries`):

| `account_responsibility` | Rows | Share |
|---|---|---|
| `NULL` | 11,512 | 98.6% |
| `I` individual | 136 | 1.2% |
| `J` joint | 23 | 0.2% |
| `A` authorized user | 2 | 0.0% |
| `C` | 1 | 0.0% |

`C` is undocumented — `SoftPullEntry.account_responsibility` help_text lists
only I/J/A. It is read as co-signer here, which matches standard ECOA usage,
but that has not been confirmed against a source report.

**Consequence:** an ECOA-driven label alone would be blank on 98.6% of rows and
would show `AUTH USER` on two rows in the entire database. The owner chip
therefore comes from row provenance, which is always available, and ECOA is
used only as a secondary signal.

Nothing here needs a model change or a migration. `is_joint`,
`account_responsibility` and `sources[].user_id` are already computed by the
merge; `HouseholdMember.role` is already loaded by the view.

## Owner chip

Exactly one per row.

| Chip | Condition |
|---|---|
| `JOINT` | `row["is_joint"]` — the merge matched the account on both reports |
| `BORROWER` | single source whose member role is `primary` |
| `SPOUSE` | single source whose member role is `spouse` |

If a row's `user_id` matches no known member, render no chip. That should not
happen; inventing a label would be worse than omitting one.

`JOINT` means only what the merge proved: the same account was seen on both
spouses' reports and is counted once. It is deliberately **not** set from the
bureau's `J` code — see below.

## Responsibility chip

Zero or more, and only when the code says something the owner chip does not.

| Chip | Condition |
|---|---|
| `AUTH USER` | `account_responsibility == "A"` |
| `JOINT PER BUREAU` | `account_responsibility == "J"` |
| `CO-SIGNER` | `account_responsibility == "C"` |
| *(nothing)* | `"I"`, `NULL`, **or any merged row** |

**Amended during implementation, 2026-07-30:** the original table suppressed
only `JOINT PER BUREAU` on merged rows. A code review found that this left
`AUTH USER` *nondeterministic*: `_joint_row` resolves a merged row's code from
`left["account_responsibility"] or right[...]`, and `left` is whichever spouse
sorts first by `user_id` — so the same household would show the chip or not
depending on account-creation order.

A merged row now earns **no** responsibility chip. Both spouses' reports carry
the account, so the household owes it in full whoever the authorised user is,
and the Fannie exclusion applies to accounts held outside the household. The
known exception — both spouses authorised on the same external card, a
parent's say — is rare enough that a rep asking the couple beats a chip that
fires on `user_id` order. `_joint_row` itself is unchanged; nothing now reads
a merged row's code.

`I` earns no chip — the owner chip already says whose it is, and 136 rows of
`INDIVIDUAL` would be pure noise.

`JOINT PER BUREAU` is suppressed on merged rows so a joint row never shows two
joint chips.

**Why `J` does not feed the owner chip.** A row the merge saw on both reports
is evidence. A row carrying the bureau's `J` while appearing on only one report
is an assertion — it can be true where the other spouse has not been pulled.
Flattening the two would let the weaker claim borrow the stronger one's
authority. This is the same reasoning that rejected "higher plus 30% of the
lower" during the merge-rule design.

## Where the code goes

Split along the boundary `views.py:6349` already documents.

- **`sales_app/utils/household.py`** — a pure `responsibility_flags(row)`
  returning the ECOA chips. No Django, no database, directly unit-testable.
- **`sales_app/views.py`** (the loop at ~6348) — sets `row["owner_role"]`
  alongside the existing `row["owner_label"]`. It needs `HouseholdMember.role`,
  so it belongs on the Django side.

`owner_label` is left as it is. It already holds the owner name for every row
and is rendered only on merged rows; the new chips do not replace it.

## Template

`templates/household.html`, the right-hand `<td>` at ~160 that already carries
the joint and excluded badges. No new column: all six category tables share
that cell.

Chips render above the existing detail lines, owner chip first.

**One fix in the same cell.** Lines 161–172 are two consecutive
`{% if row.is_joint %}` blocks, each printing "on both reports:", so a joint
row prints the phrase twice — once with names, once with amounts. Fold into a
single block with the phrase once. This is the known cosmetic defect recorded
against the household feature.

## Terminology

Rows say `BORROWER`. The member cards keep `PRIMARY`.

The two words refer to the same person and the page is knowingly inconsistent
— the user chose this on 2026-07-30 when offered the alternative of changing
the card badge to match. The stored value is `HouseholdMember.Role.PRIMARY`
(`"primary"`) either way; only the rendered row chip differs.

## Testing

Django tests only. This is a pure function plus template rendering, so no
browser driver is warranted.

- `responsibility_flags` over every code — `I`, `J`, `A`, `C`, `NULL` — each
  crossed with `is_joint` true and false. The two cases that matter most:
  `J` + not joint yields `JOINT PER BUREAU`; `J` + joint yields nothing.
- `owner_role` for a primary-only row, a spouse-only row, a merged row, and a
  row whose `user_id` matches no member.
- Rendering: chips appear in the row cell, and a joint row prints "on both
  reports" exactly once.

The existing 101 household tests must stay green.

## Out of scope

- Any change to the merge rules, amounts, or totals. Labels are presentational.
- Backfilling `account_responsibility`. 98.6% of rows will stay unlabelled
  until re-pulled, and this design does not attempt to infer the code.
- The rep override to split a merged row, still deferred — it needs its own
  table so the decision survives a reload.

## Known limits

- `AUTH USER` will appear on two rows in all of production. Cheap to build and
  materially useful where it lands, but it will not visibly change most pages.
- The Hayward test pair has **no** saved `soft_pull_entries` in production, so
  the chips cannot be verified against real joint data until someone completes
  a pull and clicks Save. Local verification uses seeded rows in `isa_test_db`.
- `CO-SIGNER` for `C` is an inference from standard ECOA usage, not a confirmed
  mapping.
