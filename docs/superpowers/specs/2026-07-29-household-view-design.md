# Household view: merged spouse financial profile

Status: approved, ready for plan
Branch: `feat/household-view`
Date: 2026-07-29
Related: `2026-07-23-prefi-soft-pull-ui-design.md`, `2026-07-23-prefi-tradeline-taxonomy-design.md`

## Problem

A married couple reaches Goodloan as two unrelated client files. A rep working
one spouse sees only that spouse's debts, so the household's real obligations
are split across two pages with no way to see them together. The mortgage they
share is recorded on both files and counted twice if anyone adds the numbers up.

The ask: run Pre-Fi for both spouses, deduplicate the overlap, and present one
household financial profile.

## What the data actually supports

All figures are read-only counts taken from production on 2026-07-29.

### Spouses are already in the system as their own client files

`Users` holds one person. The only spouse field anywhere is
`FinancialStatus.wife_husband_names`, and it holds a **first name only** —
167,574 of 167,745 populated rows are a single token, across 19,067 distinct
values whose frequency distribution (`Michael` 2,779, `Jennifer` 2,384,
`Robert` 1,853) is simply the American first-name distribution. It also
contains literal `'API Request Failed'` strings and 1,710 rows where the
"spouse" name equals the client's own first name.

So `wife_husband_names` cannot identify a spouse on its own — but it is an
excellent *corroborating* signal against a second client file.

Pairing on normalised address + ZIP:

| Population | Count |
| --- | --- |
| Candidate pairs (same address+ZIP, distinct users) | 25,194 |
| Share a surname | 20,385 |
| **Mutually confirmed** (each file names the other's first name) | **15,584** |
| Confirmed in at least one direction | 19,992 |
| Both members Pre-Fi-pullable (name+email+phone present) | 12,906 |
| Both members have a `financial_status` row | 15,584 |

> **Corrected 2026-08-04.** The mutually-confirmed figure was written as 17,310
> here and in `link_households.py`. The command itself reports **15,584**, and a
> direct query against prod returns 15,584 too. The 1,726 gap is 956
> mutually-confirmed pairs at crowded 3+ addresses (deliberately never linked),
> 768 that no reconstruction reproduces, and 2 same-first-name drops. The
> 25,194 candidate-pair figure above is also unreproducible — summing C(n,2)
> over shared addresses gives 23,576.

Address crowding is low: 21,045 shared addresses have exactly 2 occupants, 783
have 3, 27 have 4, 2 have 5.

Because the spouse is a *client file* with their own email and phone, running
Pre-Fi for both spouses needs no new vendor capability, no spouse-PII schema,
and no new consent mechanism. It is the existing
`POST /user/<id>/soft_pull/prefi/` endpoint invoked against a second `user_id`,
with that person giving their own consent. The Pre-Fi v2 `prequalify()` payload
carries exactly one person and has no co-borrower parameter, so two people has
always meant two calls.

### There is nothing to merge yet

| Population | Count |
| --- | --- |
| Users with any `soft_pull_entries` | 830 |
| Total soft-pull rows | 11,646 |
| Rows sourced from Pre-Fi | 140 |
| Successful Pre-Fi pulls, all time | 25 |
| Candidate pairs with data on **either** side | 144 |
| Candidate pairs with data on **both** sides | **1** |
| Confirmed couples with data on both sides | **0** |

The household view therefore ships mostly empty and fills as reps pull both
halves. That is expected, not a defect — the linking is what makes the second
pull discoverable in the first place.

### The double-count is real and it is the mortgage

Among 18,843 couples where both files carry a `financial_status`:

- **11,013 record an identical `mortgage_monthly_payment`**
- 668 record an identical `mortgage_overall_balance`
- 136 record an identical `monthly_payment`

Deduplication is load-bearing on the household mortgage before it matters for
any credit card.

## Design

### 1. Household identity

Two new `managed=True` sidecar tables. `Users` is `managed=False` and cannot
take new columns; `SoftPullEntry` and `PreFiPrequalification` already establish
this pattern.

```
Household
  id                BigAutoField
  created_at        DateTimeField(auto_now_add)
  updated_at        DateTimeField(auto_now)

HouseholdMember
  id                BigAutoField
  household         FK(Household, related_name="members")
  user_id           IntegerField          # FK to users.user_id, unmanaged
  role              CharField             # 'primary' | 'spouse'
  link_source       CharField             # 'auto_address_spouse_name' | 'manual'
  linked_by         CharField(null)       # rep username; null when automatic
  linked_at         DateTimeField(auto_now_add)
  unlinked_at       DateTimeField(null)   # durable tombstone, see below
  unlinked_by       CharField(null)

  unique constraint on (user_id) where unlinked_at IS NULL
  index on (household), index on (user_id)
```

The partial unique constraint enforces that a user belongs to at most one
*active* household, while preserving unlink history.

### 2. Auto-linking

A management command, `link_households`, creates households for **mutually
confirmed pairs only**: same normalised address + ZIP, and each file's
`wife_husband_names` case-insensitively equals the other's `first_name`.

Deliberately excluded:

- Single-direction confirmations (address matches, only one file names the
  other) — too weak to auto-link, available for manual linking.
- Bare address matches with no name corroboration.
- Any address with 3 or more occupants, whether or not a pair within it
  mutually confirms. Roommate and multi-generational households are exactly
  where a wrong link is most likely and most confusing.

The command is idempotent and re-runnable. It never recreates a pair whose
member rows carry `unlinked_at` — a rep's unlink is permanent until they
re-link manually. `role` is assigned by `user_id` order (lower = `primary`);
the distinction is presentational only and carries no financial meaning.

Expected first run: 15,584 households.

### 3. Merge is a read-time projection, never a write

**No household code path writes to `soft_pull_entries` or `financial_status`.**
Every entry keeps its own `user_id` owner. The household view is a computed
projection over two intact files.

Three reasons, all specific to this codebase:

1. The `FinancialStatus` wipe-on-save incident (2026-07-24, user 181953's
   mortgage zeroed and recovered from snapshot) is precisely the failure mode a
   materialised merge invites. The `touched_categories` guard protects one
   file; it was never designed to reason about two.
2. FCRA attribution is per person. `PreFiPrequalification` records consent per
   `user_id`. A tradeline must remain traceable to the report it came from and
   the consent that authorised it. Merged rows destroy that chain.
3. Reversibility. Unlinking a projection is free; unpicking merged rows is a
   data-recovery job.

### 4. Deduplication rules

> **Amended 2026-08-04 — "same lender" now means the SAME NAME, exactly.**
> As shipped, lender comparison also equated `AMEX`/`AMERICAN EXPRESS`,
> `CITIBANK`/`CITIBANK NA`, `LOS ANGELES POLICE F`/`LOS ANGELES POLICE FCU`
> and similar by shape plus a small alias table. That was removed: any rule
> inferring one issuer from two spellings can collapse two real cards into
> one. Only case and whitespace are normalised now, and the accepted cost is
> that a shared account written two ways is counted twice, silently. The rest
> of this section still holds. See `lenders_match()` in
> `sales_app/utils/household.py`.

Applied in order. Joint accounts appear on both spouses' reports with
**different `client_token`s** — the tokens are per-report identities — so the
existing token dedup cannot see them. `account_mask` (e.g. `X9968`) is the
usable discriminator and is populated on 140 of 140 Pre-Fi rows.

1. **Household mortgage, single instance.** If both files carry a `mortgage`
   entry matching on lender + balance, or lender + payment, it is the
   household's one mortgage and is counted once. Covers the 11,013-couple case.
2. **Strong tradeline match.** Same category + same `account_mask` + same
   lender → one account.
3. **Fallback when mask is absent.** Same category + same lender + same
   `balance_amount` + same `payment_amount`. Necessary because 11,506 of 11,646
   existing rows have no mask.
4. **Everything else stays separate.** Lender alone never merges.

Rule 4 is not a formality. Client 124986 holds three genuine Bank of America
cards ($1,464 / $3,749 / $8,659, limits $12,000 / $6,700 / $16,000). Any rule
that collapses on lender similarity destroys real accounts.

**Nothing merges silently.** A collapsed row renders as one line marked
*"counted once — joint"*, expandable to show both contributing entries with
their owning member. Each merged row carries the `user_id` and `entry_id` of
both sources, so a rep can always see exactly which two records were combined.

**The rep override to split a merged row back apart is deferred past v1.**
Persisting an override needs its own table, endpoint, and tests — a rep's
decision has to survive a page reload, and storing it on the entries
themselves would break the no-writes rule. v1 makes every merge *visible* and
*explainable*; it does not yet make it *correctable*. If the mask-based rules
prove too eager in practice, this is the first thing to build.

`account_responsibility = 'J'` is displayed as corroboration where present, but
is not required for a match — only 18 `J` rows exist in all of production, so
the rule cannot depend on it.

### 5. The page

`/household/<id>/`, a new template, linked from each member's client detail
page. The existing `soft_pull.html` and `soft_pull_view` are untouched.

Contents:

- Both members side by side: name, FICO, last pull date, pull status
- Combined debts by category, joint rows collapsed and marked per §4
- Household totals — balance and monthly payment, per category and overall
- A **Run Pre-Fi** control per member, firing the existing endpoint against
  that member's `user_id` with that member's own FCRA consent
- Provenance line explaining why these two files are linked, plus **Unlink**

Empty states are explicit. A member with no soft-pull data renders as
"No soft-pull data — Run Pre-Fi", never as `$0`. Today **none** of the 15,584
auto-linked households have data on both sides, and at most 119 have data on
either side, so a half-empty household is the primary visual on launch, not an
edge case. Design it first, not last.

### 6. Consent when contact details are shared

1,872 couples share an email address and 3,130 share a phone number. When both
members' contact details are identical, consent cannot be attributed to a
person from the record alone. The page shows a warning on the second member's
Run Pre-Fi control requiring the rep to confirm that spouse personally gave
consent, and the resulting `PreFiPrequalification` row is written against that
member's own `user_id` as normal.

This is a display-level guard, not a new consent mechanism. It does not change
`PREFI_DISCLAIMER_VERSION` or the disclaimer text.

## Out of scope for v1

Stated explicitly because each is a plausible next request and none is safe to
fold in here.

- **The savings engine, `FinancialStatus` totals, client email, and PDF book
  keep operating per client.** Household numbers are displayed, not fed into
  the loan math. Every one of those paths assumes a single borrower, and three
  incidents in the past two weeks came from changing them.
- **No dedup or repair of existing single-file duplicates.** 97 redundant rows
  across 54 users exist, all created within a single save batch. Separate work.
- **The duplicate-row rendering defect is not addressed here.** Client 124986
  renders 17 revolving rows against 13 stored, with four rows showing lender
  names misaligned against their amounts and a total of $56,968 against a true
  $29,342. That is a display bug in the single-client page and needs its own
  investigation.
- **No bulk or automatic pulling.** Every Pre-Fi call stays rep-initiated with
  per-person consent. Auto-running pulls across 15,584 households would mean
  ~35,000 credit inquiries against the 25 this system has ever made.
- **Households larger than two.** The 812 addresses with 3+ occupants are left
  to manual linking.
- **The rep override to split a merged row.** Deferred, see §4. Needs its own
  table and endpoint so the decision survives a reload.
- **Credit utilisation on the household page.** `credit_limit` is carried
  through the merge but nothing divides by it, so there is no utilisation
  figure and no division-by-zero to guard. The single-client soft-pull page
  keeps its own utilisation column unchanged.

## Testing

The merge and dedup logic lives in a pure function in
`sales_app/services/household.py`, taking two lists of entries and returning a
view model — no database, no Django ORM. This is deliberate: the full suite
currently cannot complete (`test_database` hangs on an unguarded amortization
loop) and `TestUpdateFinancialStatusFromSoftPull` has 5 pre-existing failures,
so new tests must not depend on those paths.

Cases to cover:

- Mortgage on both files, identical payment → counted once (the 11,013 case)
- Mortgage on both files, genuinely different → both retained
- Same lender, same mask, both files → merged, marked joint
- Same lender, different masks → separate (the 124986 three-card case)
- No mask, identical lender+balance+payment → merged via fallback
- One side empty → totals equal the populated side, no zeros rendered
- Both sides empty → empty state, zero totals rather than None
- Same lender, same mask, but both figures drifted → still merged (rule 2
  applies to every category, including mortgages)
- `J` responsibility present vs absent → match outcome unchanged

Linking gets its own tests: idempotent re-run, unlink tombstone survives a
re-run, 3-occupant address is skipped, single-direction match is not
auto-linked.

## Open question for review

Whether "display-only, savings engine untouched" is the right v1 line. It is
the safe one and it is what this spec builds. But a rep on a call arguably
needs the household's combined debt to drive the payment-reduction figure, and
if so that is a second spec against the savings engine — not an amendment to
this one.
