# FHA-Accurate Savings in the Sales Portal — Design

**Date:** 2026-06-25
**Repo:** `internal_sales_app` (Django sales portal / dashboard)
**Status:** Design — pending review

## Summary

Make the portal's savings calculation FHA-accurate. Today, for FHA borrowers the
dashboard computes savings exactly like a conventional refi: it ignores FHA mortgage
insurance and prices the loan off the borrower's marketing `LEVEL` (often the IRRRL
base rate of 5.75%). Management has directed that, **for FHA borrowers**, the portal
must instead:

1. Use the **FHA base rate (6.75%)** as the rate floor (then the existing
   LTV/loan-size/FICO adjustments apply on top — i.e. "6.75% and up").
2. Apply **Upfront MIP (UFMIP, 1.75%, financed into the loan)** and **Annual MIP
   (paid monthly)** — exactly as the back-end pipeline already does.

This corrects both the **live dashboard detail page** and the cached
**`cached_monthly_savings`** sort value, because both are produced by the same
calc engine (`UserFinancialStatus`).

## Goal / Non-goal

**Goal:** FHA borrowers' portal savings reflect the FHA rate, financed UFMIP, and
monthly MIP, sourced from values the pipeline already computed.

**Non-goals:**
- Re-implementing FHA county-limit lookups or the MIP grid in the portal. The
  pipeline already did this; we **read its results**, we do not recompute them.
- Changing the calc for any non-FHA borrower (see "Safety" below).
- Changing the pipeline, the `fha_calculations` table, or the Step 11 CRM export.

## Background: how the calc works today

Entry: `views.get_user_financial_data_from_objects()` → `UserFinancialStatus`
(`services.py`). The relevant chain in `UserFinancialStatus.__init__`:

| Step | Code (services.py) | What it does |
|---|---|---|
| base rate | `self.base_rate = get_base_rate(self.client_level)` (1994) | rate floor by `level` (1→cashout 6.75%, 2→irrrl 5.75%) |
| new loan | `new_loan_amount(...)` (2123) | `debt × 1.04/1.025`, capped at LTV |
| rate | `calculate_new_rate(ltv, loan, fico, base_rate)` (2146) | base + LTV/size/FICO bumps |
| new P&I | `calculate_payment_without_escrow(rate, loan, term)` (2154) | amortized payment |
| +escrow | `total_payment_with_escrow(...)` (2165) | adds taxes/insurance |
| savings | `monthly_savings_without_taxes(...)` (2181) then `total_monthly_savings_with_tax(...)` (2203) | old − new (+ tax effect) |
| output | `"totalMonthlySavingsWithTaxes"` (2607) → `to_dict()` (2708) | the number we cache |

There is **no FHA branch** anywhere in this chain.

## How the system knows a borrower is FHA

**Decision: detect FHA by the presence of a row in the `fha_calculations` table,
keyed by `user_id`.** We verified in prod that `financial_status.level` is **not**
a usable FHA flag — 0 of the 17,902 FHA borrowers are `level == 3` (LEVEL_FHA);
they are `level` 1/2 (the marketing cash-out/IRRRL segment from the source data).
`fha_calculations` contains exactly one row per FHA borrower (`loan_type='FHA'`) and
no rows for anyone else, so "has a row" is both the **flag** and the **data source**.

`fha_calculations` columns we rely on:
`user_id, loan_type, fha_limit, ufmip_amount, monthly_mip, annual_mip_rate,
loan_capped, base_loan_amount, new_offered_loan_amount` (the last is the
county-capped base **plus** financed 1.75% UFMIP).

## Design

### 1. New read-only model: `FhaCalculation`

Add a Django model in `sales_app/models.py` over the existing table (consistent
with the other `managed = False` models in this app). The pipeline upserts exactly
one row per FHA borrower keyed by `user_id`, so `user_id` is the model's primary
key. Field types below mirror the existing columns (`numeric` → `DecimalField`,
`text` → `TextField`, `boolean` → `BooleanField`); exact `max_digits`/`decimal_places`
are settled in the plan against the live column definitions.

```python
class FhaCalculation(models.Model):
    user_id = models.BigIntegerField(primary_key=True)
    loan_type = models.TextField(null=True)
    fha_limit = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    ufmip_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    monthly_mip = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    annual_mip_rate = models.DecimalField(max_digits=6, decimal_places=4, null=True)
    loan_capped = models.BooleanField(null=True)
    base_loan_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    new_offered_loan_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)

    class Meta:
        managed = False
        db_table = "fha_calculations"
```

It reads from the same DB connection the portal already uses (single `default`
DB), so no settings changes.

### 2. FHA branch in `UserFinancialStatus`

The calc gains an optional FHA input (`self.fha_details`, an `FhaCalculation` or
`None`) and **one branch**. When `self.fha_details` is present:

- **Base rate (rate floor):** override `self.base_rate` to the **FHA** base rate
  (read the `base_rates` row with `client_type='fha'`, currently 6.75%), instead
  of the `level`-derived rate. Config-driven — editable from the existing rate
  form; honors "annual updates via data refresh, not code." The override flows
  through `calculate_new_rate`, so the FHA borrower's rate becomes
  `fha_base + adjustments` everywhere it is used (payment, tax savings, schedule).

- **New loan (amortized principal):** set `self.new_loan_amount` itself to
  `fha_details.new_offered_loan_amount` (county-capped base + financed UFMIP), and
  recompute the figures derived from it (`new_ltv`, and the leftover/closing-cost
  fields) from the FHA loan so the whole calc — the displayed new-loan amount, the
  rate adjustments, and the payment — stays internally consistent. This is a global
  override of the FHA borrower's new-loan figure, not a payment-path-only swap (see
  side-effect #1).

- **New payment:** after `calculate_payment_without_escrow(...)` produces the
  amortized P&I on the FHA financed loan, **add `fha_details.monthly_mip`** into the
  new monthly payment, so the MIP is included both in the displayed new payment and
  in the savings delta. (Matches the pipeline: UFMIP is financed into the amortized
  balance; monthly MIP is added on top of P&I and is **not** amortized.)

- **Savings:** unchanged formulas. They simply receive the corrected new payment,
  so `totalMonthlySavingsWithTaxes` becomes FHA-accurate with no change to the
  savings/tax math itself.

Non-FHA path (`self.fha_details is None`): the branch does not execute; behavior
is byte-for-byte identical to today.

### 3. Plumbing `fha_details` into the calc

- **Live detail page** (`get_user_financial_data_from_objects`, one user):
  `FhaCalculation.objects.filter(user_id=...).first()` and pass it in.
- **`precompute_savings` command** (batched, 1000 users at a time): bulk-fetch
  `FhaCalculation.objects.filter(user_id__in=batch_ids)` into a dict and pass the
  per-user row in — the same bulk pattern the command already uses for
  `financial_metrics`. No N+1 queries.

### 4. Output fields (display)

Expose the FHA inputs that drove the number in `calculatedData` (e.g.
`fhaMonthlyMip`, `fhaUfmip`, `fhaNewOfferedLoan`, `isFhaClient`) so the detail
page can show *why* an FHA payment is higher. Templates may consume these later;
not required for the savings number itself.

## Behavior changes & side-effects (call-outs for review)

1. **FHA framing of the new loan.** For FHA borrowers the new-loan figure becomes
   the pipeline's FHA refi loan (mortgage payoff + financed UFMIP, county-capped),
   not the portal's `debt × factor` cash-out sizing. This is the correct FHA
   framing and matches how these borrowers were already modeled in the Step 11
   CRM export. It does mean FHA borrowers are presented as FHA rate/term refis
   rather than cash-out. **Confirm this is acceptable.**

2. **Portal (6.75%) vs pipeline/CRM (6.50%).** The pipeline — and the already-sent
   Step 11 CRM file — used a 6.50% FHA base; management chose 6.75% for the portal.
   So the dashboard's FHA savings will be slightly **lower (more conservative)**
   than the CRM numbers; the two will not match to the dollar. **Already accepted
   by management.**

## Safety: effect on normal / future non-FHA users

The change is purely additive and self-scoping:
- **Current CONV batch / any future *normal* batch:** no `fha_calculations` rows →
  branch never runs → unchanged.
- **Future *FHA* batch:** automatically covered when its pipeline run writes
  `fha_calculations` rows — no code change per batch.

## Testing

- **FHA unit test:** a user with a fake `FhaCalculation` row → base rate is the FHA
  rate, amortized loan = `new_offered_loan_amount`, payment includes `monthly_mip`,
  and `totalMonthlySavingsWithTaxes` matches a hand-computed expected value.
- **Non-FHA regression test:** a user with no `FhaCalculation` row → output is
  identical to current behavior (guards the "zero change for everyone else"
  promise).
- **Plumbing test:** `precompute_savings` bulk-fetches FHA rows and writes the
  FHA-accurate cache for FHA ids; non-FHA ids unaffected.

## Rollout

1. Ship the calc change (spec → plan → implement → review → deploy).
2. After deploy, run `precompute_savings --input-csv <fha ids>` for the FHA batch
   (`user_id` 348286–371771) as a **full recompute** (not `--only-null`) so the
   cache is correct even for any id that was cached earlier. `precompute_savings`
   was intentionally deferred pending this work, so these are currently NULL —
   but the full recompute is the safe, idempotent choice regardless.
3. Spot-check a known FHA borrower (e.g. user 348286) on the live detail page:
   payment includes ~$124.63/mo MIP, rate floor 6.75%, financed loan ≈ $304,337.

## Out of scope

- Pipeline, `fha_calculations` schema, Step 11 CRM export (already correct).
- Re-pointing the upstream `LEVEL` marketing tag or changing how it is assigned.
- Any change to non-FHA savings logic.
