# EXSTNGIMPL-321 — Clients list: filtering, sorting and saved views

**Date:** 2026-10-01
**Ticket:** EXSTNGIMPL-321 (epic EXSTNGIMPL-351 Portal 2.0)
**Build target:** Jira attachment 14186, `GoodLoan-Portal-Prototype-standalone.html`
**Branch:** `feat/EXSTNGIMPL-321-clients-list-filtering`

## Scope and authority

Salvador's ruling of 2026-09-30 (comment 17404) is the authority wherever the
prototype and our current screen differ: **the prototype wins** — its fields,
groups, layout and toolbar. Two consequences are explicit:

- Skip the Officer dropdown until officer assignment exists.
- Roles move to EXSTNGIMPL-380. For 321: ship the drawer and saved views to
  **everyone**, build filters on top of a **scoped client list** (all clients
  for now) so 380 can plug in later, and **show row counts on all views**.

His second ruling (comment 17414) settles the four filters with no clean
production source — see *Filters with no clean source* below.

### Two acceptance criteria are deliberately superseded

These must not later be read as failures:

| AC in the ticket | Superseded by |
|---|---|
| "Drawer is admin/manager only, and the guard is in the query" | 17404 — ship ungated to everyone; gating is EXSTNGIMPL-380's |
| "Shared view shows no row count; a private one does" | 17414/17404 — show row counts on all views for now |

## Delivery: three pull requests

Built and merged in dependency order. 321 closes when PR3 lands.

1. **Correctness backbone** — latest-row pinning on the existing list, plus the
   shared helpers PR2 builds on. Small, independently verifiable, and it changes
   what the Type filter matches on a live screen, so it must be attributable on
   its own. (Primary-rows-only turned out to be already shipped — see the PR1
   section.)
2. **Filter engine and drawer** — the registry, the query builder, the drawer,
   the applied-filter bar, revealed columns, toolbar, sortable headers.
3. **Saved views** — model, share/pin, chip row.

## Why the prototype's approach cannot be ported directly

`advMatch(c, k, v)` in the prototype tests one client against one field using
`advFacts(c)`, a fact sheet computed in JS. Our equivalent is
`UserFinancialStatus.to_dict()` — Python, per user, assembled from a positional
array. With ~225,000 clients and server-side pagination, filtering has to
happen in SQL. So every filter needs an SQL source, and the 57 are not uniform.

| class | approx. count | handling |
|---|---|---|
| plain column on `users` / latest `financial_status` / latest `financial_metrics` | ~34 | direct lookup |
| cached column | 1 (`savingsMo`) | direct lookup |
| join to a sparse side table | ~10 | direct lookup, coverage noted on the group heading |
| Python calculation with no column | 5 | hand-mirrored SQL expression + pinning test |
| new definition with no Python counterpart | 2 (`cltv`, `hasSecond`) | SQL expression, formula stated in this spec |
| no source at all | 1 (`dealStage`) | rendered disabled with a note |

## Architecture

### The registry

New module `sales_app/client_filters.py`. One `FilterDef` per filter, 57 of
them, in the 10 groups `CLIENT_ADV` declares (prototype line 5334).

```python
@dataclass(frozen=True)
class FilterDef:
    key: str                          # GET param, same key the prototype uses
    label: str                        # the operator lives here: 'CLTV max (%)'
    type: str                         # range | number | select | text | toggle | chips
    group: str                        # one of the 10
    width: int = 3                    # 12-col span: range 4, single 3, chips 12
    source: Source                    # where the value comes from
    options: Callable | None = None   # select/chips, resolved at render time
    threshold: bool = False           # '1 or more' is a bound; 'None' is exactly 0
    column: ColumnSpec | None = None  # if revealable: label + formatter
    enabled: bool = True              # dealStage ships False, with a note
```

`Source` carries the whole problem: a column on `users`, a column on the latest
`financial_status`, a column on the latest `financial_metrics`, a column on a
sparse side table, or a named SQL expression mirroring a Python calculation.
The UI never knows the difference; the query builder dispatches on it.

One registry drives three consumers that today have no shared source of truth:
the drawer's fields and groups, the query builder, and the applied-filter chip
text. That is what the ticket means by "generated from the schema rather than
hand-written" — adding a column later is one entry, not three edits.

### The single-join rule

Today `_apply_filters_to_queryset` (`views.py:1422`) does
`.filter(financialstatus__level=...)` followed by `.distinct()`. That joins
*every* `financial_status` row per user, and the `.distinct()` suppresses the
resulting duplicate rows.

The duplicates are therefore not the visible defect — the **semantics** are. A
client matches on *any* row, so a years-old record still qualifies them. One
filter behaving that way is a wart; ~30 filters behaving that way is a screen
whose results nobody can explain. And `.distinct()` stops being a sufficient
answer as soon as two filters must agree on the *same* row rather than on any
two rows.

Replacement:

```python
qs = qs.annotate(_latest_fs=latest_fs_id_subquery())
# every financial_status condition accumulates into ONE filter() call:
qs = qs.filter(financialstatus__financial_status_id=F("_latest_fs"), **fs_conditions)
```

One join, restricted to the newest row, however many filters are active, and no
`.distinct()`.

> **Rule, with a test behind it:** Django applies conditions to the *same*
> joined row only when they sit in a **single** `.filter()` call. Split across
> two calls it creates a second join and the duplicates return silently. The
> builder must collect all `financial_status` conditions and emit one call.
> This is invisible at the call site, so a test asserts no duplicate rows for a
> user with two `financial_status` rows and two active filters.

`financial_metrics` gets the same treatment, pinned on `max(metrics_id)`. The
ticket calls that table unique per `user_id`, but `services.py` defensively
takes the last non-null row across several, so it is not reliably unique.

Filtering and display stay separate: filtering uses the pinned join; revealed
**column values** use page-only annotations, exactly as
`_annotate_users_for_sort_display` already does for the 12 rows on screen.

### Which "latest row" — the rule the client page uses

There are at least three disagreeing definitions of the newest
`financial_status` row in the codebase today:

| site | rule |
|---|---|
| `latest_financial_status`, `completeness/selection.py:74` — **what the client page shows** | `created_at` truncated to a **date**, then **highest** `financial_status_id` |
| `_sort_nmb_subquery`, `_sort_cached_savings_subquery` | `order_by("-created_at", "financial_status_id")` — full timestamp, then **lowest** id |
| `latest_fs` inside `_annotate_users_for_sort_display` | `order_by("-created_at")` — **no tiebreak**, nondeterministic |

`selection.py`'s docstring quantifies it: the first two rules disagree for
**37 clients**, and the same-day tiebreak affects **76 more**. That docstring
also claims to match the dashboard subquery; it does not, and that sentence is
stale.

**Decision: the drawer uses the page's rule.** The criterion that matters is
that a rep who filters `FICO ≤ 660` and opens any result sees `FICO ≤ 660`. So
`latest_fs_id_subquery()` implements `_recency_key` in SQL —
`TruncDate('created_at')` DESC nulls-last, then `-financial_status_id` — and is
the single helper all new code uses.

**Out of scope:** reconciling the existing sort subqueries. Changing them
silently reorders the live list for ~113 clients, which nobody asked for. It
becomes a follow-up ticket.

### The five mirrored expressions

Each is a named function returning a Django expression, each pinned by a test
to its `services.py` counterpart. The pattern exists because
`_sort_nmb_subquery` drifted from its Python twice — 2026-03-19 (`49e230fc`)
and 2026-07-16 (`006643b9`) — and `TestSortAnnotationMatchesCalculation` was
written to stop it happening a third time.

| filter | expression | pinned to |
|---|---|---|
| `equity` | `Greatest(home_market_value − mortgage_overall_balance, 0)` | `services.py:2923` |
| `nonMortgage` | reuse `_sort_nmb_subquery`'s expression | `total_non_mortgage` |
| `installmentExStudent` | reuse its `installment_net` `Case` | `installment_debt_excluding_student` |
| `monthlyPayment` | mortgage + non-mortgage payments, incl. the HELOC-unknown `max()` branch | `services.py:2509-2525` |
| `income` | `monthlyPayment × 100 ÷ dti × 12`, null-guarded | `services.py:3040` |

`income` is built **from** the `monthlyPayment` expression rather than being a
second copy of the composite, so the divergence risk is paid once.

### Two expressions that are new definitions, not mirrors

`cltv` has **no existing Python counterpart to pin to**. `services.py` computes
`self.new_ltv` (`services.py:2559`, via `calculate_ltv`), which is the LTV of
the *proposed* GoodLoan — a different quantity from the client's current
combined LTV across existing liens. The drawer's "CLTV max (%)" needs the
current one, so this spec defines it:

```
cltv = (mortgage_overall_balance + second_mortgage_balance + heloc_balance)
       ÷ home_market_value          -- NULL when home_market_value is 0 or NULL
```

`hasSecond` is likewise a new boolean:

```
hasSecond = second_mortgage_balance > 0 OR heloc_balance > 0
```

Both get behaviour tests, but **no pinning test** — there is nothing to pin
them to, and writing one against `new_ltv` would pin the wrong quantity. Guard
against exactly that: `cltv` and `new_ltv` must not be conflated anywhere.

`income` deserves its own note: it is not a stored figure anywhere. It is
`total_monthly_payment * 100 / debt_to_income * 12`, surfaced as
`estimatedAnnualSalary` and rendered on the soft-pull page
(`templates/soft_pull.html:484-489`), where a rep can also override it
(`views.py:6126`). `provenance.py:174` lists it in `ALWAYS_ESTIMATED`, so it is
never verified data and the filter label must read as an estimate.

## The 57 filters and their sources

Groups and field order follow `CLIENT_ADV` exactly. "latest FS" and "latest FM"
mean through the pinned join. Entries marked **confirm** have a plausible
source that must be verified in PR2 and are covered by the option-sweep command
below.

### Borrower (6) — complete
| filter | source |
|---|---|
| `fico` | `users.fico` |
| `state` | `users.state` |
| `city` | `users.city` — **confirm** |
| `county` | derived from `users.zip_code` via `zip_county_crosswalk` (42,152 rows). The prototype offers county to FHA clients only; deriving it covers the whole book. ⚠️ `zip_code` is an integer and drops leading zeros on `0xxxx` |
| `namesOnTitle` | `property_entries.owner_names` — **24 users** |
| `household` | an **active `HouseholdMember` row** (`unlinked_at IS NULL`). ⚠️ Not `wife_husband_names` and not `primary_user_id`: 126,587 clients name a spouse who has no file, so "Linked to a spouse" must mean a real linked household, not a name typed in a field. `unlinked_at` is a soft delete — an unlinked member must read as *not linked* |

### Opportunity (6) — complete
| filter | source |
|---|---|
| `savingsMo` | latest FS `cached_monthly_savings` (indexed, `idx_fs_cached_savings`) |
| `newTerm` | latest FS `new_term_with_goodloan` |
| `campaign` | latest FS `campaign`, options from the distinct stored values — Salvador 17414 |
| `consolidateStudent` | latest FS `consolidate_student_loans` |
| `level` | latest FS `level` (chips) |
| `loanType` | `users.loan_type` — **confirm**. The ticket asks which of `level` / `loan_type` the existing Type filter maps to; it maps to `level` (`views.py:1016`), so `loanType` is the one needing confirmation |

### Credit (7)
| filter | source |
|---|---|
| `dti` | latest FM `debt_to_income` |
| `income` | **mirrored expression** |
| `accounts` | latest FM `open_accounts_count` |
| `utilization` | latest FM `credit_card_utilization` |
| `revLimit` | 🔴 **open.** The ticket's duplicate-source table says read `financial_metrics`, but that table carries only five metrics and no revolving limit; the limit lives on `soft_pull_entries.credit_limit` (`models.py:816`) — the same table the ticket calls too sparse to filter on (866 users, 0.38%). Resolve in PR2: either read the sparse column and declare the coverage, or disable the filter like `dealStage`. Do not silently read a column that does not exist |
| `refiCount` | latest FM `refinance_count`. Real production data — the prototype fakes this with a name hash, so production wins |
| `pubRecs` | latest FM `public_records_collections`, threshold select |

### Consumer debt (9) — complete
| filter | source |
|---|---|
| `nonMortgage` | **mirrored expression** |
| `monthlyPayment` | **mirrored expression** |
| `revBal` | latest FS `resolving_debt` |
| `revPay` | latest FS `resolving_debt_monthly_payment` |
| `installment` | latest FS `installment_debt` |
| `installmentExStudent` | **mirrored expression** |
| `autoBal` | latest FS `auto_loan_total_balance` |
| `studentBal` | latest FS `student_loan_balance` |
| `studentPay` | latest FS `student_loan_payment` |

> `resolving_debt` is "revolving" misspelled. The UI label reads *Revolving*;
> the column name stays as it is. Noted so nobody "fixes" the label to match
> the column.

### Home & first mortgage (10) — complete
| filter | source |
|---|---|
| `marketValue` | latest FS `home_market_value` |
| `purchasePrice` | latest FS `purchase_price` |
| `mortgageBal` | latest FS `mortgage_overall_balance` |
| `curRate` | latest FS `mortgage_current_rate` |
| `origAmount` | latest FS `original_loan_amount` |
| `taxes` | latest FS `property_taxes` |
| `insurance` | latest FS `homeowners_insurance_annual` |
| `lender` | latest FS `lender`, options from distinct values |
| `equity` | **mirrored expression** |
| `cltv` | **new definition** — see above; not `new_ltv` |

Kept out of the drawer as underwriting artifacts, per the ticket:
`mortgage_highest_payment`, `installment_max_payment`,
`auto_loan_max_payment`, `auto_loan_max_payment_2`.

### Second liens (5) — complete
| filter | source |
|---|---|
| `secondRate` | latest FS `second_mortgage_current_rate` |
| `secondPay` | latest FS `second_mortgage_monthly_payment` |
| `helocBal` | latest FS `heloc_balance` |
| `secondaryCount` | latest FS `mortgage_secondary_number`, threshold select |
| `hasSecond` | **new definition** — `second_mortgage_balance > 0 OR heloc_balance > 0` |

### Soft pull & adverse (7) — sparse: under 1% of clients have a pull on file
| filter | source |
|---|---|
| `pulled` | existence of a `soft_pull_entries` row — **866 users (0.38%)** |
| `ficoRange` | soft-pull FICO band — **confirm** |
| `inquiries` | `soft_pull_credit_summary.inquiries_6mo` |
| `latePay` | adverse tradeline counts — **confirm**, threshold select |
| `collections` | adverse tradeline counts — **confirm**, threshold select |
| `freeze` | `prefi_prequalifications.credit_freeze` — **75 users** |
| `adverse` | adverse item kinds, chips — **confirm** |

> `soft_pull_entries.flag_for_including` defaults true, so any balance
> aggregate over that table must respect the flag or it counts excluded
> tradelines.

### FHA (2) — sparse: about 8% of clients
| filter | source |
|---|---|
| `fhaLimit` | `fha_county_limits` (3,235 rows) joined on the derived county — derivable for the whole book rather than the 7.6% with an `fha_calculations` row |
| `loanCapped` | loan amount against the county limit — **confirm** |

### Data quality (3)
| filter | source |
|---|---|
| `provValue` | `field_provenance` — **8,043 users (3.6%)** |
| `provMtg` | `field_provenance` |
| `provFico` | `field_provenance` |

### Pipeline (2)
| filter | source |
|---|---|
| `dealStage` | 🔴 **no source.** No pipeline or stage table exists; the prototype's own comment says stage is mirrored back from the processing platform, which we are not connected to. Per Salvador 17414: **render it disabled**, with "Available once the processing platform is connected." Do not hide it |
| `fav` | the existing favorites relation |

### Filters with no clean source — Salvador's rulings (17414)

| filter | ruling |
|---|---|
| `income` | Keep it. Trace where the client page's figure comes from and use the same calculation — done, see the mirrored expressions above |
| `dealStage` | Keep it in the drawer, greyed out, with a note. Don't hide it |
| `namesOnTitle` (24) / `freeze` (75) | Ship both, and put the coverage count on the group heading so they don't look broken |
| `campaign` | Don't map to Book / Pullout / Simple mailer. Build the options from the real distinct values stored in the table, so new campaigns appear on their own. Grouping is deferred |

## Interaction model

The drawer is a plain `method="get"` form; **Apply** submits and the page
re-renders. This matches the screen as it stands — the toolbar is already a GET
form and the sort chips are `<a href>` links, Bootstrap 4, full reload
throughout, no JS framework. Consequences:

- URLs stay bookmarkable and the back button works.
- A saved view is a stored set of filter parameters, nothing more.
- All 57 filters are testable in Django view tests rather than in page JS,
  which on this codebase has no coverage.

It will not feel live the way the prototype does: you compose, then apply. That
is a deliberate trade.

### Matching semantics (from the prototype, `advMatch`)

- Every active field composes as **AND**. No operator dropdowns, no nesting.
- A NULL fact **cannot satisfy a bound** — an unpulled client does not match a
  range or a minimum.
- `number` fields are a minimum, unless the label contains "max", in which case
  a maximum. The operator lives in the label and is never a separate control.
- Threshold selects are bounds, not equalities — but "None" means exactly zero,
  or it matches everyone.
- `text` is a case-insensitive contains.
- `chips` is an OR within the field, AND against every other field.

## UI, per the prototype

**Toolbar.** Search, Type, State, and the new **More filters** button. Two
changes buy the width: the active-filter badge shows the bare number (`2`, not
`2 active`), and the row count and "Clear filters" are wrapped in one
inline-flex span so they wrap as a unit instead of fragmenting the row onto
three lines. One line at 1440+; at 1280 only the count/clear pair wraps.

**Drawer.** 57 filters in 10 collapsible groups. Each group carries its own
active count, so you can see *which* group holds a value without scrolling.
Sparse groups state their coverage on the heading. No height cap — an open
group shows every field. Field order within a group is ranges, then singles,
then toggles, then chips; interleaving spans of 4 and 3 is what produces ragged
rows. 12-column grid: ranges span 4, single controls 3, chips the full row.

**Applied-filter bar.** Across the top of the drawer, one chip per active field
stating the real comparison — `FICO ≤ 660`, `Revolving debt ≥ $80,000` — each
individually removable, plus "Clear all". This is not the old filter-summary
band: a control holding a value is often inside a collapsed group, so the chip
is its only visible trace and the only way to drop one field without hunting.

**Revealed columns.** A filtered field becomes a table column so a reader can
see *why* each row qualified. Capped at **three including the sort column**;
when the cap drops one, say so above the table, because a silent truncation
reads as "covered everything". The `SORT_ADV_SAME` equivalence map
(`savings`→`savingsMo`, `fico`, `accounts`, `util`) prevents the table showing
one metric twice in two units — matching on labels does not work ("Est. saving"
vs "Saving").

**Sort.** Keep the existing eight descending-only chips. Make any revealed
column header sortable so chips and columns are one system.

**Two implementation gotchas from the prototype.** A focused `type="number"`
input eats the scroll wheel and silently changes its value, so scrolling the
page with the cursor over a money field lands a stray bound that looks like a
bug — blur the input on `wheel`. And threshold selects need the "None means
exactly zero" rule above.

## PR1 — correctness backbone

> **Scope corrected 2026-10-01, before any code was written.** Two items
> originally in this PR are already done, and the correction is recorded rather
> than quietly deleted because both were stated as facts earlier in this spec's
> life.
>
> **Primary-rows-only already ships.** `primary_user_id` does **not** mark
> co-borrowers or spouses, as the ticket says it does — it marks the **stale
> half of a merged duplicate**, the same person imported from two lead lists
> (1,131 stale rows pointing at 1,125 live ones). EXSTNGIMPL-325 already
> shipped `live_users()` in `sales_app/utils/dedupe.py`, and every listing and
> search path already uses it (`views.py:1513, 1549, 1587, 1668`, plus the
> search helpers). Covered by `test_listing_dedupe.py`. **Nothing to build, and
> no count change.**
>
> **No duplicate-row inflation either.** The existing `.distinct()` does
> suppress duplicate rows, so clients with several `financial_status` rows are
> not double-counted on screen today.
>
> The earlier claim that the rule was "applied nowhere in the list path" came
> from grepping `views.py` for `primary_user_id`, which cannot distinguish "not
> implemented" from "implemented behind a helper named something else".

**Deliverables**

- `latest_fs_id_subquery()` implementing `_recency_key` in SQL — the shared
  helper PR2's 30-odd `financial_status` filters are built on. `created_at` is a
  `DateField`, so the rule needs no date truncation: `created_at DESC NULLS
  LAST, financial_status_id DESC`.
- `latest_fm_id_subquery()` **moves to PR2.** Nothing in PR1 filters on
  `financial_metrics`, so there is no failing test to justify writing it yet. It
  arrives with its first consumer.
- `_apply_filters_to_queryset` rewritten to the single pinned join, with
  `.distinct()` dropped because the pin makes it unnecessary.

**One visible consequence, intended**

**The Type filter changes meaning.** Today a client matches Type = FHA if *any*
of their `financial_status` rows carries that level, including a years-old one.
Afterwards it matches only their newest row. Clients whose level changed between
rows move in or out of the filter. This affects some subset of the 3,271 clients
with more than one row.

### Measured against prod, 2026-10-01 (read-only, `default_transaction_read_only=on`)

Of 224,345 clients with a `financial_status` row, **3,268 have more than one**,
and **1,553 of those move** — they carry a superseded row whose level differs
from their current one.

The change can only ever *remove* clients from a Type filter, never add: the
newest row's level is always one of the levels the old "any row" rule already
matched. So every number below goes down.

| Type | level | before (any row) | after (newest row) | drops out |
|---|---|---|---|---|
| Cash-out | 1 | 113,765 | 112,553 | **−1,212** |
| IRRRL | 2 | 88,465 | 88,374 | −91 |
| FHA | 3 | 6,328 | 6,305 | −23 |
| HELOC | 4 | 6,290 | 6,201 | −89 |

The dominant movement is **762 clients who were level 1 and are now level 2** —
cash-out files that became IRRRLs. That is the change working: they are IRRRLs,
and a Cash-out filter should not return them.

🔴 **The consequence worth briefing:** roughly **482 clients have a NULL level on
their newest row** (381 superseded from level 1, 62 from 2, 32 from 4, 7 from 3).
Today an old row answers for them; afterwards they match **no Type filter at
all**. They remain in the unfiltered list and in search — the pinned join is only
added when a level filter is active — but a rep working exclusively from Type
tabs will stop seeing them. Worth a follow-up to find out why a current row
carries no level.

Also surfaced: prod holds **levels 5, 6 and 8** (1, 4 and 1 clients). None of
them move. An earlier draft of this spec said `LEVEL_TO_DISPLAY` did not describe
them and that those 6 clients were unreachable — **that was wrong**.
`client_types.py` defines levels 1–8 (DSCR, Conventional, Purchase, Cash-Out
among them) and `_get_common_context` builds the Type dropdown from
`sorted(LEVEL_TO_DISPLAY.items())`, so all of them are already selectable.
Nothing to do.

**Before merge:** brief the floor on the Type filter — the total at the top of
the screen does **not** change, so the announcement is about Type and the ~482
NULL-level clients, nothing else.

**Tests**

- The level filter matches a client whose **newest** row carries the level.
- The level filter does **not** match a client where only an **older** row
  carries it — the behaviour change, stated as its own test.
- A client with two `financial_status` rows appears exactly once under an active
  level filter, with `.distinct()` gone.
- `latest_fs_id_subquery()` selects the same row as `latest_financial_status()`
  for fixtures covering both tiebreaks: same date with different timestamps, and
  identical timestamps with different ids.

Co-borrower exclusion needs no new test: `test_listing_dedupe.py` already covers
it per-path.

## PR2 — filter engine and drawer

**Deliverables**

- `sales_app/client_filters.py`: the registry, 57 `FilterDef`s, the `Source`
  types, the five mirrored expressions and the two new definitions.
- `apply_client_filters(queryset, params)`: validates and coerces GET
  parameters, accumulates `financial_status` conditions into one `.filter()`
  call, annotates only what is active.
- Drawer template partial, applied-chip bar, revealed columns, toolbar changes,
  sortable revealed headers.
- The four Salvador rulings as described above.

**Tests**

- One pinning test per **mirrored** expression (5): the SQL result equals the
  Python result for the same fixture.
- Behaviour tests for the two **new definitions** (`cltv`, `hasSecond`) —
  including a case asserting `cltv` is not `new_ltv`, since conflating them is
  the available mistake.
- The duplicate-row test that fails if `financial_status` conditions get split
  across two `.filter()` calls.
- `FICO ≤ 660` + `Revolving ≥ $80,000` returns the right rows with both fields
  revealed as columns (the ticket's headline AC).
- Range, number-min, number-max, toggle, chips, text and threshold semantics,
  including NULL-cannot-satisfy-a-bound and None-means-zero.
- The column cap: three including the sort column, the equivalence map
  suppressing a duplicate, and the truncation notice appearing when one drops.
- An unknown or malformed GET parameter is ignored rather than raising.

**AC3 ships as an audit, not a unit test.** "Every select/chip/toggle option
can return at least one row" is a property of production data, not of the code,
and the test database cannot answer it. It ships as a management command that
sweeps every option of every select, chip and toggle, reports the ones
returning zero rows, and is run read-only against prod before merge. Its output
also resolves the **confirm** entries in the source tables above.

## PR3 — saved views

### Built 2026-10-01

**Model.** `ClientSavedView`: `name`, `owner_username`, `shared`, `query`,
timestamps, unique per `(owner_username, name)` — two reps may both own a
"Sub-660". Pins in `ClientSavedViewPin`, keyed by username, unique per
`(view, username)`. Migration `0047`.

⭐ **There is no apply endpoint, and there does not need to be.** A view stores
the querystring the drawer produced, so applying it is a link to `?<query>`.
That also satisfies the AC "applying a saved view expands the groups it set" for
free: a group opens when it holds a value, so restoring the values restores the
open groups.

**Row counts are computed per request, not stored**, and cached for 5 minutes per
`(view, query, username)`. Salvador's ruling is counts on every view, but the
ticket's reasoning for *not* counting shared views is still correct — the number
differs per viewer — so it cannot be a stored column. The cache exists because
the chip row renders one `COUNT` per view on every page load; ten pinned views
would otherwise be ten counts over 225,000 rows each time the list opens.

**Saving posts the query that is already applied**, not whatever is currently
typed into the drawer, and the Save control only appears when something is
applied. Saving half-edited controls would store a question the rep never ran.
`page`, `q` and `favorites` are stripped: a page number and a search box are not
part of the question a view asks.

> ⚠️ `owner_username` is a **varchar with no foreign key**. `internal_user` and
> `auth_permission` live in a separate database (`django-internal-users`); a
> cross-database FK cannot be created in prod, and the test suite cannot catch
> it because only one database is configured under `TESTING`. The guard is
> `test_db_router.py::NoCrossDatabaseRelationTests`. Storing the owner as a
> username varchar is the house pattern.

**Behaviour.** Two verbs only, so this never becomes a permissions system: the
owner **Shares** a view into the library, and each viewer **Pins** it onto
their own chip row. Sharing therefore never clutters anyone else's screen. Two
visibility levels, Private and Shared — no per-user share lists. Only the owner
edits or deletes; anyone else removes it from their own views. Rendered as a
chip row under the tabs, deliberately not more tabs: a tab means scope, a view
means question.

A shared view shares the **question, never the rows** — filters run after the
scope, so when 380 lands, a manager running an admin's view sees their own
team's matches. Row counts show on all views for now (Salvador), which is why
the ticket's "shared views show no count" AC is superseded.

**Tests**

- Applying a view expands the groups whose fields it set — without this a view
  lands on collapsed groups and reads as though it did nothing.
- A shared view is visible to a non-owner; a private one is not.
- Pinning and unpinning affect only the acting user's chip row.
- Only the owner can edit or delete.
- A round trip: save the current filter state, clear it, re-apply, get the same
  queryset.

## Constraints and traps

- **`Users` is `managed = False` and its field order is a positional contract**
  (`_user_positional_data`). "Filters generated from the schema" cannot mean
  reflecting the model, and any new model field must stay **last**.
- **No date filters.** `purchase_date`, `original_loan_date`, `va_loan_date`
  and `birth_date` are all `CharField`. Ship without date ranges and without an
  age filter rather than shipping unreliable ones. (All 217,966
  `original_loan_date` values are `YYYYMMDD`, but the column type is still the
  blocker.)
- **`users.zip_code` is an integer.** The runaway-sequence junk is negligible —
  225,475 of 225,477 fall in 1001–99950 — but it drops **leading zeros** on
  `0xxxx` ZIPs, which is what the county derivation has to handle.
- **`disability_verified` is tri-state** — `'yes'` / `'no'` / NULL, where NULL
  carries its own meaning. A three-way select, never a toggle. (Not currently
  one of the 57; noted in case it is added.)
- **Near-duplicate columns**, expose one of each: `all_balances` /
  `current_balances` / `non_mortgage_heloc_balances`; `bankcard_balance` /
  `bankcard_trade_balance`; `installment_total_monthly_payment` /
  `installment_estimated_monthly_payment`.
- **Windows test baseline is 14 failures that are not real** (cp1252 vs UTF-8);
  they pass on CI. Record the baseline before starting so new breakage is
  distinguishable.
- **New test modules must be added to the hand-maintained CI list**, or they
  will never run.
- Filtering needs **no new materialization** — `cached_monthly_savings` is
  already cached and indexed, and the mirrored expressions compute in SQL.

## Open items

| item | owner | blocks |
|---|---|---|
| `revLimit` has no confirmed source — `financial_metrics` does not carry it; `soft_pull_entries.credit_limit` is 0.38% coverage | PR2 | the Credit group |
| Six **confirm** sources in Soft pull & adverse, FHA, Borrower and Opportunity | PR2, resolved by the option-sweep command | nothing; each falls back to disabled-with-a-note |
| Reconcile the three disagreeing "latest row" rules across the existing sort subqueries | follow-up ticket | nothing in 321 |
| Reply to Salvador on comment 17414 with the income trace — he asked to be told what we found | non-code | nothing |
| Brief the floor on PR1's **Type filter** change before it merges (not a count change — the total does not move) | non-code | PR1 merge |
| `household` filter: confirm the `HouseholdMember` model/table name and that `unlinked_at IS NULL` is the active-membership test | PR2 | the Borrower group |
