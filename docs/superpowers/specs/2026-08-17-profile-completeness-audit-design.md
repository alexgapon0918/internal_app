# Profile Completeness Audit and Property-Record Backfill — Design

**Date:** 2026-08-17
**Ticket:** EXSTNGIMPL-315 (Sales Portal data display bugs)
**Repo:** `internal_sales_app`, branched from `beanstalk`
**Status:** design approved, plan not yet written

## Problem

The Sales Portal renders client profiles with blanks, zeros and negative
sentinels where real values belong. Work so far has fixed defects one symptom at
a time — a `0` lender, a `-1` rate, a hardcoded "VA Loan". Nobody has ever
measured the whole surface: which displayed fields are missing, how often, and
which of them anything can actually fill.

Two decisions taken on 2026-08-17 unblock the rest:

1. **The newest `financial_status` row is the client.** Previously the profile
   showed the lowest-id row and the dashboard the newest, so the two disagreed.
2. **The RealEstateAPI allowance is 30,000 calls per month.** The 27,201 clients
   with no bureau lender on any row fit inside a single month.

## Goals

- Produce a repeatable census of every displayed profile field, reporting what
  is most commonly missing.
- Persist public-record (deed) data per client so display gaps can be filled
  without paying for the same address twice.
- Spend the vendor allowance deliberately, with a guard that accounts for the
  live traffic reps already generate.

## Non-goals

- No change to any savings calculation, and no recompute of cached savings.
- No rollout of the row-selection helper to the other four divergent callers.
- No portal dashboard or UI beyond the existing profile fields.
- No copy decisions on client-facing templates — those are jane's.

## Decisions

| Decision | Value | Rationale |
|---|---|---|
| Audit scope | Every displayed profile field | Gives the honest denominator, not just the vendor-fillable subset |
| Lifespan | Permanent, re-runnable tooling | The allowance recurs monthly and new clients keep arriving |
| Data authority | Display-only, all fields | Deed values never enter the calculation, so nothing re-opens AC5 |
| API access | `REAL_ESTATE_API_KEY` in the local `.env` | Enables a measured probe before committing the allowance |
| Row selection | Newest `financial_status` row | Confirmed by owner 2026-08-17 |

## Architecture

A new package, `sales_app/completeness/`, holding the field list as data. The
census, the report, and the fetch targeting all derive from that one list, so
"what is missing" has exactly one definition in the codebase.

```
sales_app/completeness/
    registry.py     FIELDS: list[Field] — the single source of truth
    status.py       shared status predicates (null/sentinel/range checks)
    audit.py        walks users, evaluates the registry, aggregates
    deed.py         parses a PropertyDetail payload into extracted fields

sales_app/management/commands/
    audit_profile_completeness.py    census + report + gap CSV
    fetch_property_data.py           budget-aware fill, preview by default

sales_app/models.py
    PropertyRecord           one row per user: payload + extracted + outcome
    ApiCallLedger            one row per RealEstateAPI call, any caller
    CompletenessSnapshot     one row per audit run per field

sales_app/views.py
    fetch_property_detail_api      writes an ApiCallLedger row
    _restore_text_display_fields   lender/loan-type fallback from PropertyRecord
```

### The registry

```python
@dataclass(frozen=True)
class Field:
    key: str                    # "mortgage.lender"
    label: str                  # "Lender"
    group: str                  # Identity | Property | Mortgage | Debts | Derived
    source: str                 # bureau | users | metrics | computed
    status: Callable            # (user, fs) -> Status
    deed_path: str | None       # "currentMortgages.0.lenderName", or None
```

Entries are seeded from the real schema — the `FinancialStatus` columns, the
`Users` columns, `FinancialMetrics`, and the derived values `services.py`
builds — but **only fields the profile actually renders get an entry**. A blank
column nobody displays is not a gap.

### Three states, not two

```python
class Status(Enum):
    OK = "ok"            # a usable value
    MISSING = "missing"  # NULL, empty string, or whitespace
    SUSPECT = "suspect"  # present but not credible for its type
```

`SUSPECT` exists because this ticket was caused by values that were present and
wrong: `lender = 0`, `mortgage_current_rate = -1`, `purchase_date = "0"`, rates
stored as fractions. A boolean `is_missing` scores all of those as fine.

Suspect rules by type:

- **Money / counts:** negative where the domain forbids it; exact `0` where zero
  is not a real answer (lender, home value, balance on an active mortgage).
- **Rates:** `-1` sentinel; outside 0.5–20%; below 0.5 (the fraction-vs-percent
  class fixed in PR #267).
- **Dates:** `"0"`; before 1950; in the future; loan already past maturity.
- **Text:** the literal strings `"0"`, `"None"`, `"N/A"`.

### One helper decides which row a client is

```python
def latest_financial_status(user) -> FinancialStatus | None:
    return user.financialstatus_set.order_by("-financial_status_id").first()
```

The existing `.first()` calls run on an unordered queryset, which Django orders
by pk ASC — hence the oldest row displaying. Every part of this feature calls
the helper above. It is written to be the canonical implementation the other
callers can adopt later, but adopting it elsewhere is out of scope here.

## Data model

### PropertyRecord

One row per user. The durable answer to "what do public records say".

| Column | Purpose |
|---|---|
| `user` | unique FK to `Users` |
| `address_used` | the address string the call was made with; detects a moved client |
| `fetched_at` | drives the re-fetch cooldown |
| `outcome` | `hit` / `not_found` / `no_mortgage` / `error` |
| `payload` | raw JSON response, kept whole |
| `lender_name`, `interest_rate`, `loan_type`, `loan_amount`, `term`, `recording_date`, `maturity_date`, `estimated_value` | extracted for display and reporting |
| `name_confirmed` | client name matched against the grantee/owner block |

Keeping the raw payload means a later request for a field we did not extract is
a migration, not 27,000 fresh calls.

### ApiCallLedger

One row per RealEstateAPI call — `called_at`, `endpoint`, `caller`
(`page_view` / `backfill`), `user_id`, `outcome`.

The portal already calls PropertyDetail on every Property Data page view, and
that spend is currently invisible. Without the ledger the budget guard is
fiction, so `fetch_property_detail_api` writes a row on every call regardless of
which caller invoked it.

### CompletenessSnapshot

One row per audit run per field — `run_at`, `field_key`, `ok`, `missing`,
`suspect`. Small, and it is what makes month-over-month progress visible.

## Fetch behaviour

**Targeting** comes free from the census: users with at least one deed-fillable
gap **and** a usable address. Clients with a blank `address` or `zip_code` are a
guaranteed wasted call and are excluded up front.

**Budget guard:** the command reads month-to-date usage from the ledger, holds a
**reserve of 3,000 calls for live rep traffic**, refuses to start when the
request exceeds what remains, and stops cleanly mid-run on reaching the ceiling
rather than raising.

**Spend controls**, matching the existing `backfill_*` convention:

- preview by default; `--apply` required before any call is made
- `--max-calls N` explicit per run
- `--sample N` for a measured probe
- re-runs skip anyone with a record inside a **180-day cooldown**; `not_found`
  gets a **365-day** cooldown, since an address does not start resolving
- driven entirely from the DB, so a killed run resumes with no lost work

**Probe first.** Before the full cohort, `--sample 300` gives real per-field hit
rates for roughly 1% of the allowance. Coverage has never been measured; if
`lenderName` returns on only 40% of calls, that changes what gets promised to
jane, and it is cheaper to learn that for 300 calls than 27,000.

## Report

`audit_profile_completeness` prints one row per field, sorted by gap size,
grouped by section. Shape only — the counts below are illustrative, and the
real ones are what the first run produces:

```
Field                    OK        MISSING    SUSPECT   Deed?
Lender                   198,108    27,354         0    yes
Mortgage rate            214,285         1    10,840    yes
Refinance count                0   225,471         0    no
```

Two of those figures are already known to be stale: the lender gap of 27,354 was
counted on the *displayed* (lowest-id) row and should fall to roughly 27,201
under newest-row-wins, and the 10,840 fraction rates were repaired in PR #267.
Both are exactly the kind of drift the census exists to stop.

Footer: clients with at least one gap; how many of those are deed-fillable; how
many have a usable address; and the resulting call estimate against remaining
allowance. That final line is the bridge from report to spend.

Outputs alongside the console table:

- per-field summary CSV
- per-user gap CSV, which is the fetch command's input
- a `CompletenessSnapshot` row set for the run

## Display integration

In `_restore_text_display_fields` (`views.py:1673`, called from 1774, 1854 and
2003 — it already runs after `financialData` is built and already writes the
lender by name):

- bureau lender `MISSING` or `SUSPECT` → use `PropertyRecord.lender_name`, but
  **only when `name_confirmed`**; otherwise leave blank
- deed `loanType` supersedes the level-inferred value shipped in PR #266
- filled values are labelled in the template as public-record sourced

A deed lender and a current servicer are different facts and legitimately
differ, so the label is required, not cosmetic. The seam sits after the
calculation, so no fetched value can reach a quoted figure.

`book_email_template.html:83` currently reads "a mutual database with {lender}
who you used to purchase your home". The deed lender is arguably the more
correct value for that sentence, but the wording is jane's call and is not
changed here.

## Testing

TDD throughout, RED verified before each implementation step.

- **Registry:** every field's status predicate tested against NULL, `0`, `-1`,
  and a valid value.
- **Deed parsing:** recorded, scrubbed PropertyDetail payloads as fixtures —
  hit, not-found, and no-mortgage. No test makes a live call.
- **Budget guard:** reserve respected; refusal when the request exceeds
  remaining; clean mid-run stop at the ceiling; cooldown skip on re-run.
- **Row selection:** `latest_financial_status` returns the highest id, verified
  against a user with rows inserted out of order.
- **Display seam:** bureau lender present → untouched; blank with a confirmed
  record → filled and labelled; blank with an unconfirmed record → stays blank.

New test modules must be added to the explicit module list in `ci-cd.yml`. That
file enumerates tests by name, and a module omitted from it never runs in CI —
the gap found on 2026-08-14, when `test_dedupe_soft_pull_entries` was discovered
to have never run anywhere.

## Risks

| Risk | Mitigation |
|---|---|
| Deed coverage is unmeasured and may be poor | 300-call probe before the full run |
| Live page-view traffic silently consumes the allowance | Ledger counts every caller; 3,000-call reserve |
| Deed lender contradicts the bureau servicer and confuses a rep | Labelled as public-record sourced; both facts kept |
| Registry drifts from what the template renders | Registry is the report's only input; a field not listed is invisible in both |
| Address mismatch fills the wrong property | `name_confirmed` gate; fails closed to blank |

## Open questions

- What should the profile show when the honest savings figure is negative? Raised
  with jane on 2026-08-14, still unanswered. Independent of this work.
- Whether a real deed `interestRate` should later replace the 2.25/5.75 fallback.
  Deliberately deferred: this design measures it and reports it, and changes
  nothing.
