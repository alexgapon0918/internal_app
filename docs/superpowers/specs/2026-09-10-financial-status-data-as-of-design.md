# EXSTNGIMPL-330 — as-of dating, symmetric household pull, ambiguous-row guard

Date: 2026-09-10
Ticket: EXSTNGIMPL-330 "Spouses in household show different mortgage balances."
Parent: EXSTNGIMPL-344 "Soft pull and household accuracy"

## Why

Ticket 330's own comment `17077` names five fixes. Fix 1 (match loans on
origination identity) and Fix 2 (age-adjust) were approved by George in `17129`
and shipped as Bug 1 / Bug 2 in PRs #316 and #320.

**Fix 3 — "re-pull financial data when we link a household" — cannot be built as
written, and would make the reported symptom worse if it were.** A read-only
investigation on 2026-09-10 found five reasons:

1. **No link event exists.** Households are created only by
   `manage.py link_households`, a batch command. `HouseholdMember.LinkSource.MANUAL`
   ("Linked by a rep") is declared and never written; there is no rep-facing link
   action. Reps can only unlink.
2. **Nothing can produce a newly-dated record.** `FinancialStatus.created_at` is a
   plain `DateField` with no `auto_now_add`, and the model has no `updated_at`.
   `update_financial_status_from_soft_pull` rewrites the balances **in place**;
   the date never moves. Measured on prod: of the **761** clients who hold
   soft-pull entries *and* a `financial_status` row, **749 (98.4%)** already carry
   a `created_at` that predates their own soft-pull data — mean **149 days**
   stale, worst **706 days**. (853 clients hold entries in total; 92 have no
   `financial_status` row at all.)
3. **The household pull is asymmetric.** `_persist_partner_rows` deliberately
   "never touches FinancialStatus", while the self path recomputes. A one-click
   household pull therefore moves one spouse's balance to today and leaves the
   other at its import figure — widening the gap the ticket is about.
4. **The refresh writes to a row the portal does not display.** Soft pull scopes to
   the **lowest** `financial_status_id`; `get_user_financial_data` renders the
   **newest** by `created_at`. These differ for all **3,271** multi-row clients,
   including **622 household members across 620 households**.
5. **The household page cannot show the problem.** `household_view` builds only from
   `soft_pull_entries`, with no `financial_status` fallback. Of 15,584 households,
   **15,492 (99.4%) have entries on neither side**; 89 on one; **3 on both**.

Causes 2, 3 and 4 are prerequisites: until they are fixed, any re-pull corrupts the
date, desynchronises the pair, or silently writes where nobody looks. This spec
covers those three. The re-pull campaign itself (~23,248 inquiries; both spouses
eligible in only 11,624 of 15,584 households) is a business decision and is **out of
scope here**.

Supporting measurements, all read-only against prod on 2026-09-10 with
`default_transaction_read_only=on` verified per session: household vintage gap
median **118** days / mean 148 / p90 321, only **26** households same-day;
**222,191 of 225,462** clients (98.5%) have exactly one `financial_status` row ever;
Pre-Fi activity to date is **102 pulls across 52 users**.

## Item 1 — `data_as_of` on `financial_status`

### Column

`data_as_of DATE NULL`, appended **after `quoted_rate`**.

`views.py` builds the positional `data[]` list from `financial_status.__dict__`,
which follows field declaration order, so a field inserted anywhere above shifts
every index `services.py` reads. `quoted_loan_amount` carries a
`MUST STAY LAST IN THE MODEL` comment today; that comment moves onto `data_as_of`.
Appending is safe because nothing reads past `data[59]`.

### Migration

`0034_financial_status_data_as_of`, shaped exactly like `0032`:
`SeparateDatabaseAndState` wrapping a raw
`ALTER TABLE financial_status ADD COLUMN IF NOT EXISTS data_as_of date NULL`
(database half) and a state-only `AddField` (state half). Raw SQL rather than
`AddField` because the table is `managed = False` and owned by the calculations
pipeline — `AddField` would make Django believe it owns it. `IF NOT EXISTS` /
`IF EXISTS` so re-running is safe. Hand-applied to production; deploys never run
`migrate`.

### Semantics

`data_as_of` answers "when did these numbers come from a bureau", which is not what
`created_at` answers ("when was this row inserted"). They coincide for a row that has
never been refreshed and diverge the moment one is.

- NULL = never refreshed since import. Read `created_at` as the import vintage.
- Set = the date a soft pull last rewrote these balances.

### Stamping

`update_financial_status_from_soft_pull` sets `data_as_of = timezone.localdate()` on
the same save that writes the recomputed balances. That function is the single point
where stored balances stop being the import's, so it is the only correct place to
stamp.

### Backfill

New management command `backfill_financial_status_data_as_of`, following the
existing `backfill_*` pattern with `--dry-run` and `--limit`. For each client
holding `soft_pull_entries`, set `data_as_of` on the scoped `financial_status` row
to `max(soft_pull_entries.created_at)` — the real date those numbers arrived.

Sizing, measured read-only on prod 2026-09-10:

| | |
|---|---|
| clients holding `soft_pull_entries` | 853 |
| …of those, with a `financial_status` row → **rows dated** | **761** |
| …with entries but no `financial_status` row → skipped, reported | 92 |
| …of the 761, carrying a demonstrably stale `created_at` | 749 |

Every other row stays NULL: we do not know a refresh date for them, and asserting
one would reintroduce the lie the column exists to remove.

### Display

Household member card and the client's soft-pull page:

- `data_as_of` set → "Refreshed {data_as_of}"
- NULL → "From import {created_at}"

Different claims, worded differently. This is George's ask in `17079`
("We need the date the data was pulled from the bureau to reconcile the household
data"), which until now had no field to answer it. Client-facing PDFs are
out of scope — that changes what customers see and needs George's sign-off on wording.

## Item 2 — symmetric household pull

`_persist_partner_rows` gains a call to
`update_financial_status_from_soft_pull(partner_user_id, user_fin_id,
touched_categories=<categories present in rows>)`, placed **inside the existing
`transaction.atomic()` block** so rows and recompute remain all-or-nothing together.

`touched_categories` is passed explicitly and must never be `None`. `None` triggers
the legacy full recompute, which zeroes any category with no soft-pull rows — the
2026-07-24 mortgage-wipe incident. The partner path has no rep reviewing the result,
so a category absent from the report must keep its existing `FinancialStatus` value.

The docstring's "Never touches FinancialStatus" paragraph is replaced with one
stating that it now recomputes, and under which guard.

## Item 3 — ambiguous `financial_status`

New predicate `_financial_status_is_ambiguous(user)`: true when a client's lowest
`financial_status_id` is not their newest row by `created_at` — i.e. soft-pull
writes and portal display would target different rows.

(An `AmbiguousFinancialStatus` exception was specced here and **deliberately not
built**. Once the autosave check moved in front of the vendor call it returns a
409 directly and nothing ever raises; an exception class no caller raises is
dead code that reads as if it were live.)

**Autosave path (no rep watching): block.** The check runs **before the vendor
call**, alongside `_household_autosave_allowed`. That gate is placed pre-vendor so an
unauthorised autosave costs no credit inquiry; the same reasoning applies here — if
we know the result cannot be persisted where anyone will read it, we must not buy it.
Returns **409** with `{"error": "multiple_financial_status"}`.

**Self path (rep present): warn.** Behaviour unchanged. `soft_pull_view` adds
`fs_row_ambiguous` to its context and the template renders a banner: this client has
more than one financial record; saved figures attach to the older one while the
profile shows the newer. A rep can act on that; a background job cannot.

Repointing the whole cluster onto the newest row is the actually-correct fix, but it
is a prod data migration across `soft_pull_entries`, `soft_pull_adverse_items` and
`soft_pull_credit_summary` for 3,271 clients. The code comments already flag it as
needing its own decision. **Out of scope; own ticket.**

## Testing

TDD: failing test first, then the change.

New `sales_app/tests/test_financial_status_data_as_of.py`:

- a soft-pull save stamps `data_as_of` to today
- a save that changes no balances still stamps it (the stamp tracks the pull, not a delta)
- the backfill sets exactly the entry-dated rows and leaves the rest NULL
- the backfill is idempotent and `--dry-run` writes nothing

Additions to `sales_app/tests/test_household_soft_pull.py`:

- a partner autosave now updates the partner's `FinancialStatus`
- a partner autosave does **not** zero a category absent from the report
- an autosave for a multi-row client returns 409 **and fires no vendor call**
- the self path still saves for a multi-row client, with `fs_row_ambiguous` set

`sales_app/tests/test_positional_contract.py` must stay green unchanged. It is the
regression that matters most here: it pins the `data[]` index map that a
mis-declared field would silently shift.

## Delivery

One PR from `fix/EXSTNGIMPL-330-data-as-of` (worktree off `origin/main`).
Merge to `main` first, then promote to `beanstalk` — never straight to prod — with a
migration leaf-count check before promoting.

The production `ALTER TABLE` and the backfill run are **separate hand-run steps,
not executed without explicit go-ahead**.

## Deliberately out of scope

- The re-pull campaign itself (Fix 3 proper) — a business decision on ~23,248 inquiries.
- The compliance ruling on jane's `17078` (auto-pulling a spouse on joint consent).
- Repointing soft-pull scoping onto the newest `financial_status` row.
- Client-facing PDF surfacing of `data_as_of`.
- The 52 under-capture cases — first cohort for the re-pull campaign, not fixable here.
