# PropertyEntry: preserve the Pre-Fi property grouping

EXSTNGIMPL-313 · 2026-09-01

## Why

The approved DSCR book (`FINAL APPROVED DSCR BOOK.pdf`) is a **portfolio** product. It
shows one row per property — address, value, available equity, rent, and the LLC that
holds it — then derives a debt-service-coverage ratio from rent against financing.

Our data model holds **one property per client**. `FinancialStatus` describes a single
home; `PropertyRecord` is `unique=True` on `user_id` by deliberate design, and its
docstring states plainly that nothing in it feeds a calculation.

So the book cannot be produced today. This spec covers the foundation only: a place to
put a portfolio, filled from data we already fetch.

## What we already throw away

`Properties[]` in the Pre-Fi pre-qualification response carries, per property:

```json
{ "Address": "14 Union St\nSan Diego, CA 92101",
  "EstimatedValue": 444000, "EstimatedEquity": 50000,
  "HOA": false, "LoanToValueRatio": 0.1126,
  "OwnerNames": "John Smith / Jane Smith",
  "PropertyType": "Single Family",
  "OpenLoans": [ { "EstimatedBalance": ..., "EstimatedPayment": ..., "Rate": ...,
                   "Term": ..., "LenderName": ..., "RecordingDate": ... } ] }
```

`mapping._open_loans()` iterates `Properties[]` purely to flatten the loans out of it, and
only on the fallback path where the credit report yielded no real-estate tradelines. The
**property-level fields are read on no path at all** — address, value, equity and owner are
fetched, parsed and discarded on every soft pull.

That covers four of the seven things the book needs. What remains genuinely absent is rent,
per-property taxes and insurance, and the HOA *amount* (the vendor gives only a boolean).

`OwnerNames` is county vesting data, so for an investor it should carry the holding LLC.
The sample response has individual owners, so this is **expected, not confirmed** — it
needs checking against a real investor payload before anything depends on it.

## Scope

**In:** a `PropertyEntry` model, extraction from the Pre-Fi payload, persistence at
soft-pull time, tests.

**Out:** rent capture UI, PITIA, the DSCR computation, the Book and the Dashboard. Each is
a later slice. Nothing in this spec feeds a calculation or changes a displayed number.

Deliberately out of scope so this work stays independent of two unanswered design
questions on the book — whether the target ratio is 1.15x or 1.41x, and whether the cap is
75% or 80%. Neither answer changes anything here, so none of this gets rebuilt.

## Model

`PropertyEntry`, `managed=True`, `db_table = "property_entries"`. A sidecar table, not
columns on `FinancialStatus`: that table is `managed=False` and reads positionally, so
changing its field count breaks the portal (see `isa_positional_contract`).

| Field | Source | Notes |
| --- | --- | --- |
| `user_id` | FK to `users.user_id` | indexed, **not** unique — that is the point |
| `address` | `Address` | as the vendor sent it, newlines and all |
| `address_normalized` | derived | uppercase, collapsed whitespace; the dedupe key |
| `estimated_value` | `EstimatedValue` | nullable |
| `estimated_equity` | `EstimatedEquity` | nullable |
| `ltv` | `LoanToValueRatio` | nullable |
| `property_type` | `PropertyType` | nullable |
| `has_hoa` | `HOA` | boolean; the vendor gives no amount |
| `owner_names` | `OwnerNames` | the entity/LLC candidate |
| `is_primary` | derived | address matches the client's address on file |
| `open_loan_count` | `len(OpenLoans)` | |
| `open_loan_balance` | sum of `EstimatedBalance` | vendor estimate, not a reported balance |
| `open_loan_payment` | sum of `EstimatedPayment` | same |
| `monthly_rent` | — | **null in this slice**; the rep-entry field |
| `rent_source` | — | null; `lease` / `rent_schedule` / `estimate` later |
| `raw_payload` | whole property object | so a new field is a migration, not a re-fetch |
| `fetched_at` | now | |

`unique_together = (user_id, address_normalized)` — a re-pull refreshes a property rather
than duplicating it, the same identity discipline `client_token` gives soft-pull rows.

## Data flow

```
Pre-Fi response
  ├─ ViabilityReportPDF → tradelines → soft-pull rows        (UNCHANGED)
  ├─ Properties[].OpenLoans[] → soft-pull rows, fallback only (UNCHANGED)
  └─ Properties[] → PropertyEntry rows                        (NEW, additive)
```

Two invariants:

1. **Mortgage precedence is untouched.** Credit-report tradelines still replace
   `OpenLoans`. This adds a parallel store; it does not reroute what feeds the totals.
2. **Nothing here feeds a calculation.** No displayed number moves. Verified by test.

## Persistence

`persist_property_entries(data, user_id)` in `sales_app/utils/prefi/properties.py`, called
from the Pre-Fi view immediately after `_persist_adverse`, wrapped in the same
`try/except` with the same reasoning: the credit inquiry is already billed and the consent
row already written, so no secondary write may cost us the response.

Total-function style, matching the rest of the Pre-Fi mapping — a missing or misnamed key
yields `None`, never an exception.

## Errors

| Case | Behaviour |
| --- | --- |
| No `Properties` key, or empty | Write nothing. Not an error |
| Property with no `Address` | Skip that entry — the dedupe key would be meaningless |
| Missing numeric fields | Store `None`, not `0`. A zero equity and an unknown equity are different facts, and the provenance work exists because we conflated them before |
| Any exception during persistence | Logged, swallowed. The soft pull still returns |

## Testing

TDD, tests first, each watched failing.

* Extraction: full payload, empty `Properties`, missing keys, absent `Address`, several
  properties, `None` preserved rather than coerced to zero.
* `address_normalized` collapses case and whitespace; two spellings of one address dedupe.
* Re-pull updates in place and does not duplicate.
* `is_primary` set from the client's address on file; false when nothing matches.
* **Regression: soft-pull rows are byte-identical before and after.** This is the invariant
  that matters — the new store must not disturb the existing path.
* Persistence failure does not break the soft pull.

New module registered in `ci-cd.yml`; that workflow lists test modules explicitly, so an
unregistered module silently never runs.

## Migration

One additive migration creating one new table. `makemigrations` always re-proposes
`CreateModel FhaCalculation` and `AlterField baserate.client_type` — permanent by design
per migration `0020`, both to be trimmed out with a header comment saying why
(`0018_adverse_credit.py` is the precedent).

`migrate` never runs in the deploy pipeline, so this must be applied by hand.

## Follow-on slices

1. Rent capture — rep enters from the lease. The book's disclosure #4 already commits us
   to "verified by lease or Form 1007 rent schedule".
2. Per-property taxes and insurance → PITIA.
3. DSCR computation, gated on the 1.15x/1.41x answer.
4. Book and Dashboard rendering (EXSTNGIMPL-288 / EXSTNGIMPL-299).

Confirm `OwnerNames` carries the LLC on a real investor payload before slice 3 relies on it.
