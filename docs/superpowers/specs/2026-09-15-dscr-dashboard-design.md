# DSCR dashboard — design

EXSTNGIMPL-299. Internal portal page, plus the debt and property editing it needs.

## Why

A DSCR borrower is an investor. The portal's standard view models one owner-occupied
mortgage and one set of consumer debts, which does not describe their position — and the
debt that decides their qualification is debt we cannot pull. Zaur, on EXSTNGIMPL-313:
"business lines of credit, equipment loans and entity-held obligations often do not appear
on a consumer credit pull, or appear with the wrong balances."

So the page has two jobs: show the portfolio as a portfolio, and let a rep type in what
the vendor never sent.

## Scope

**In:** the route, the page, portfolio and debt aggregates, personal/business debt split,
rep-entered per-property taxes/insurance/HOA, editable debts and properties.

**Out, deliberately:**

- **Borrower-facing delivery.** Next phase per Zaur (2026-09-21), architecture spike
  first. The hero, tabs, comparison and CTA are on the internal page now (see
  Projection); the borrower-facing version of them is not.

## Unblocking

EXSTNGIMPL-313 was a no-go until its calc bug shipped. It did, via EXSTNGIMPL-333, and
Zaur closed 313 with "Calc issue is fixed and deployed. 288 and 299 can start."

Three gaps he listed as outstanding at that point. Two are now closed here (per-property
escrow capture; the personal/business debt split). The third — whether `OwnerNames`
carries the holding LLC on a real investor payload — is still **unconfirmed**, and nothing
in this slice builds entity logic on it.

## The rule everything here follows

**Absent is not zero.** Rent is rep-entered from the lease; so are taxes, insurance and
HOA dues. A missing input that lands as 0 does not produce a cautious DSCR — it produces a
confident one that is wrong in the borrower's favour, on the number the approval turns on.
`clean_rent` set that rule for rent; `sales_app/dscr.py` and `clean_money` hold to it for
everything else, and every aggregate returns `None` rather than `0` for a figure nobody
recorded.

Consequence worth stating: `dscr_ratio` reports a `basis` of `"pitia"` or `"pi"`. Where it
says `"pi"` the denominator is principal and interest alone, so the ratio is **flattering**,
and the page says so. Partial escrow is not half-counted — taxes without insurance is
neither P&I nor PITIA, and the label has to stay true to the arithmetic.

## Model

`SoftPullEntry` gains `interest_rate` (nullable — unknown is not 0%) and `ownership`
(`personal` | `business`, defaulting to personal, which is true of every backfilled row
since they all came from a consumer pull), plus three categories: `business_loan`,
`business_loc`, `equipment_loan`.

`PropertyEntry` gains `monthly_taxes`, `monthly_insurance`, `monthly_hoa`,
`expenses_captured_at`, and `source` (`prefi` | `manual`).

## The isolation that matters

Business debt is excluded from `calculate_soft_pull_totals` **and**
`get_soft_pull_unchecked_totals`. Without that, a business line of credit falls to the
generic `else` branch and lands in `all_balances`, `current_balances` and
`non_mortgage_heloc_balances` — the consumer aggregates that price *every* product and
print on the client's book. A rep entering business debt so the DSCR picture is right
would silently inflate the consolidation figures quoted to that same client.

Zaur's constraint was "so nothing changes for levels 1/2/3/4/6/7". It changes nothing
today either: every pre-existing row defaults to `ownership='personal'`.

`dscr.is_business_debt` is the single definition, read by both the panel that files the row
and the totals that must then exclude it. Two copies could disagree, and a debt would be
either double-counted or invisible.

## Save contract

Reused verbatim, per Zaur: same `new_entries` / `updated_entries` / `deleted_entries`
payload, applied by the same `_apply_soft_pull_batch` — extracted from `save_soft_pull_entry`
for this ticket so both surfaces share one implementation. That is the only way to inherit
`_preserve_absent` and the 2026-07-24 mortgage-wipe safeguard rather than reimplement them.

`interest_rate` and `ownership` are assigned only when the payload carries them. The
soft-pull page never sends either; assigning unconditionally would clear on every save
what the dashboard set — the same trap `flag_for_including` already documents.

Responses return re-rendered partials. Nothing is recalculated in the browser, so the
screen and the database cannot disagree.

A rep-added property is `source='manual'` and a re-pull skips it. The vendor does not know
about a door someone typed in, so refreshing from a payload that never contained it would
destroy the correction this page exists to allow.

## Migration

`0037_dscr_debt_and_property_fields.py`, additive. The `soft_pull_entries` columns are
added with `ADD COLUMN IF NOT EXISTS` and `state_operations`, not plain `AddField`: that
table is `managed=True` but created by raw SQL in `0003`, so it drifts, and the shared test
database already carried both columns out of band with `django_migrations` stopped at 0036.
Same defensive shape as `0021` and `0033`, for the same reason.

The category CHECK constraint must be rebuilt — `AlterField` alone emits no DDL for a
CharField of unchanged length, so without the `RunSQL` the migration would look applied and
every business-debt insert would still fail.

`makemigrations` re-proposes `CreateModel FhaCalculation` and `AlterField
baserate.client_type` on every run by design; both are trimmed, per `0031`. **`migrate`
never runs in the deploy pipeline — apply by hand.**

## What production looks like

`dscr_email.py:17-21` recorded, on 2026-09-10: 1 DSCR client, 9 `property_entries` across
8 users, and **zero `property_entries` on a DSCR client**. So this page renders its empty
state for every real client today. That is the honest outcome, not a bug — the wiring is
here so it works the day the data arrives. Manual verification needs a seeded client.

## Coverage verdict (added 2026-10-01)

jane settled the threshold on 2026-09-22 (comment 17308): "at least 1.0x but we can go as
low as no ratio with 70% LTV". `dscr.coverage_verdict` reads that as two routes in:

| status | when | cash-out cap |
|---|---|---|
| `qualifies` | ratio ≥ 1.0x on PITIA | 80% |
| `provisional` | ratio ≥ 1.0x on P&I only; escrow can only lower it | 80% |
| `no_ratio` | ratio short or not computed, doors at ≤ 70% LTV | 70% |
| `declined` | ratio short, doors over 70% LTV | none |
| `unknown` | ratio not a pass, and a door has no value so LTV can't be computed | none |

LTV is across the investment doors only; the primary residence's mortgage does not sink
the rental file. A P&I ratio under 1.0x is a real miss, not a provisional one.

**Both inputs are today's.** A lender sizes coverage against the new loan's payment, which
only the projection knows. The verdict stays about the portfolio as it stands and carries
that note; coverage on the new payment is reported per sizing by `dscr_projection`.

## Demo data

`manage.py seed_dscr_demo_clients` (dry run unless `--commit`) seeds three clients, one per
verdict a rep needs to see: Marcus Bennett (qualifies, the book's four-door example),
Dana Whitfield (no-ratio) and Priya Raman (provisional). Contacts are example.com /
555-01xx so a campaign can't reach anyone. It writes to whatever `DB_HOST` points at.

## Projection (added 2026-10-06)

Zaur's order for the next phase (comment 17302): build the projection math once,
then render it as the hero, the "Fully Unlocked" tabs and the comparison columns.
`sales_app/dscr_projection.py` is that model. The DSCR book on EXSTNGIMPL-288
should read it too, not grow a second copy.

It models one new loan across the doors, sized two ways, because jane's copy
asks the client to choose between cash flow and doors:

| sizing | loan | renders as |
|---|---|---|
| `cash_flow` | door liens + debt to clear, up to the cap | Cash Flow tab, comparison, hero cash-flow figure |
| `max_cash` | door value x route cap (80%, or 70% on no-ratio) | Cash Available and Ten More Doors tabs, hero cash out and buying power |

The seeded Marcus Bennett client shows the trade: $684,000 of liens plus
$176,600 of debt is an $860,600 loan; at 7.0% cash flow goes from $713 to
$2,803. Borrowing to the full $1,156,000 cap leaves $295,400 at closing but
cash flow of $838.

**Agreed rules.** Zaur accepted the sizing rules for the internal page
(2026-10-08); Salvador set the purchase, capacity and tax rules. The page lists
them under the figures:

- Rate: DSCR base rate through `calculate_new_rate`, priced on the larger
  loan. 30 years. No FICO on file means no credit adjustment, and the page says so.
- Primary-residence liens (mortgage, second, HELOC) stay. Other included debts
  clear highest rate first, whole debts only, while the loan reaches.
- Taxes, insurance and HOA carry over unchanged, only where today's figure
  counts them, so current and proposed share a basis.
- Purchases at 15% down (Salvador's minimum): buying power (cash at closing /
  15%, "the purchase volume your cash supports") and Ten More Doors.
- Financing capacity: available equity on all real estate at 80% LTV, the
  primary home included, / 15% (Salvador's "x 6.66"). The exact figure, not
  rounded. Labelled "the financing your equity can support", not "DSCR
  financing": the home's equity is reachable, but not through a DSCR loan.
- Annual tax deduction, before and after: interest on the home's loan, up to
  $750,000 of principal, plus primary property taxes, and 100% of business
  interest (door loans, business debts, the new loan). Real-estate debt comes
  from the property rows through `dscr.split_mortgage_by_use`, never from
  soft-pull mortgage / 2nd / HELOC rows: the credit report lists rentals beside
  the home, so reading those rows counted each rental mortgage twice (#482
  review). First-year interest, balance x rate; property rows carry no rate, so
  property loans and any unrecorded rate are estimated at 7%. Shown as one
  combined figure, labelled a deduction, not tax saved.
- No closing costs anywhere, and the hero's cash-out figure says so.

Not projected (with the reason shown) when no route is open, when any door has
no value, or when door liens already exceed the cap.

## Follow-ons

1. ~~The 1.15x/1.41x answer → the coverage verdict.~~ Done, see above.
2. Confirm `OwnerNames` on a real investor payload before any entity logic reads it.
3. ~~Buying power / expansion modelling.~~ Done, see Projection, on the agreed
   rules. 288 should read the same module rather than grow a copy.
4. Borrower-facing delivery — API + auth, architecture spike first.
