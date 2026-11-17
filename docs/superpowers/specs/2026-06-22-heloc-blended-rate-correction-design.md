# Conservative HELOC interest correction (revolving bucket)

**Date:** 2026-06-22
**Area:** `internal_sales_app/sales_app/services.py` (the calc engine shared by the
client dashboard and pipeline Step 9 `prep_bonzo`)
**Related notes:** HELOC blended-rate investigation (stopgap data fix applied to
697 users in `data/all_users_extract.csv`; this spec replaces that with a
permanent code fix).

## Problem

Some clients are shown an unrealistic double-digit **blended interest rate**
(10–17%). A blended rate is the effective rate across all of a client's debt; it
should not reach double digits for someone with a normal mortgage.

Root cause in `services.py` as it stands today:

- `DEFAULT_CREDIT_CARD_RATE = 22` (line 14).
- `credit_card_interest_to_pay = find_credit_card_interest_30_years(revolvingDebt)`
  (lines 1960–1962) charges the **entire** revolving balance at 22%.
- `find_total_interest_paid` (line 202) sums mortgage + car + installment +
  credit-card interest but **never** the HELOC field (`nonMortgageHelocBalances`,
  line 1901). So a home-equity balance is charged either **22%** (if it sits in
  revolving) or **0%** (if it sits in the heloc field). No ~9% home-equity path
  exists.
- That inflated interest flows into `total_interest_to_pay` (line 1984) →
  `blended_rate` (line 2172) → `currentBlendedRate` (line 2568).

For the affected users, a large HELOC inside the revolving bucket is charged 22%
as if it were credit-card debt, which pushes the blended rate into double digits.

The signal that distinguishes the two: `financial_status.bankcard_trade_balance`
(available as `bankcardTradeBalance`, line 1913) is the real credit-card debt.
The revolving aggregate includes bankcards + HELOC + other, so
**HELOC ≈ revolving − bankcard**.

## Decisions (approved)

1. **Conservative / known-only.** Only peel HELOC out of revolving when
   `bankcardTradeBalance` is known and > 0. When it is NULL/0/missing, treat the
   full revolving balance as credit card (status quo, 22%, no change). This
   avoids wrongly lowering the rate for the ~14k users whose bankcard balance is
   simply unpopulated (cannot distinguish "no cards" from "unknown").
2. **Revolving bucket only.** The installment-bucket variant (a home-secured
   loan misfiled as a large installment debt with a near-interest-only payment,
   e.g. user 145609) is **deferred** — it needs a fuzzier heuristic and affects
   one known user.

## Approach (chosen)

Add small, independently-testable pure functions for the split and the HELOC
interest, then wire them into the constructor and `find_total_interest_paid`.
This matches the module's existing free-function style
(`find_credit_card_interest_30_years`, `find_mortgage_interest_over_the_term`)
and lets us TDD the split rule without building a full `FinancialData` object.

### New constant

```python
DEFAULT_HELOC_RATE = 9
```

### New pure function — `split_revolving(revolving, bankcard) -> (card_balance, heloc_balance)`

- `revolving` coerced via `float(revolving or 0)`, clamped to `>= 0`.
- `bankcard` coerced via `float(bankcard or 0)`.
- **bankcard known and > 0:** `card_balance = min(bankcard, revolving)`,
  `heloc_balance = max(revolving - bankcard, 0)`.
- **bankcard <= 0 / None / missing:** `card_balance = revolving`,
  `heloc_balance = 0` (the conservative rule).

Invariant: when bankcard is known and > 0, `card_balance + heloc_balance ==
revolving` for all inputs (no balance is created or lost). The `min(...)` guards
the degenerate `bankcard > revolving` case (contradictory data, since bankcard is
a subset of the revolving aggregate): `card_balance == revolving`,
`heloc_balance == 0`, so we never charge 22% on more than the revolving balance.

### New pure function — `find_heloc_interest_over_30_years(heloc_balance) -> float`

- Returns `find_mortgage_interest_over_the_term(heloc_balance, DEFAULT_HELOC_RATE, 360)`.
- Returns `0.0` for a 0/None balance.
- Amortized 30-year interest at 9% (per the investigation notes this is ≈ the
  min-payment version, and is deterministic).

### Wiring (constructor, ~line 1960)

Replace the single credit-card computation with the split:

```python
card_balance, heloc_balance = split_revolving(
    self.financial_data.get("revolvingDebt"),
    self.financial_data.get("bankcardTradeBalance"),
)
self.credit_card_interest_to_pay = find_credit_card_interest_30_years(card_balance)
self.heloc_interest_to_pay = find_heloc_interest_over_30_years(heloc_balance)
```

Add a `heloc_interest` parameter to `find_total_interest_paid`, **defaulted to
`0`** so any other caller is unaffected, and include it in the sum:

```python
def find_total_interest_paid(..., credit_card_interest, heloc_interest=0):
    ...
    return mortgage_interest + car_interest + other_debt_interest \
        + credit_card_interest + heloc_interest
```

Pass `self.heloc_interest_to_pay` at the call site (line 1984).

### Balance fields are NOT touched (critical)

`total_current_balance` and every balance field continue to include the **full**
revolving balance exactly as today. Only the interest **numerator** changes: the
portion of revolving above `bankcard` moves from 22% to 9%. Net effect: total
interest decreases → blended rate decreases. The investigation proved that
editing balance fields breaks the calc (negative balances, rates rising), so
this fix is strictly interest-only.

### `credit_card_interest_quick_repay` and other revolving uses

`credit_card_interest_quick_repay` (line 1963), `future_current_balance_with_goodloan_term`
(line 2388), and the display breakdown `interest_payment_breakdown.creditCards`
(line 2413) continue to use the **full** `revolvingDebt`. These are intentionally
**out of scope** for this change (see Follow-ups). Only the blended-rate interest
path is corrected.

## Out of scope / follow-ups

- **Display breakdown split** (`interest_payment_breakdown`, line 2413): for
  internal consistency the displayed card line should eventually split into
  card vs HELOC, but adding a `heloc` key changes the dashboard payload, so it is
  deferred to avoid touching the frontend contract this change.
- **Installment-bucket HELOC** (user 145609): a home-secured loan misfiled as a
  large installment debt with a near-interest-only payment. Needs its own
  heuristic.
- **Aggressive / threshold NULL strategies:** rejected in favor of conservative.
- **bankcard-NULL disambiguation:** distinguishing "genuinely no cards" from
  "bankcard not populated" remains an open data question; the conservative rule
  sidesteps it by changing nothing when bankcard is unknown.

## Testing (TDD, test-first)

Unit tests for the pure functions (no DB / no `FinancialData` needed):

- `split_revolving`:
  - bankcard known & < revolving → `(bankcard, revolving - bankcard)`.
  - bankcard NULL/0/None → `(revolving, 0)` (conservative, no change).
  - bankcard >= revolving → `(revolving, 0)` (degenerate; min guard).
  - None/negative revolving → `(0, 0)`.
- `find_heloc_interest_over_30_years`:
  - 0/None balance → `0.0`.
  - typical balance → positive, and **less** than
    `find_credit_card_interest_30_years` of the same balance (9% < 22%).

Regression assertions (constructed `FinancialData` or a focused fixture):

- A known double-digit user (large revolving, small known bankcard) → blended
  rate drops out of double digits and is lower than before.
- A NULL-bankcard user → blended rate **unchanged** vs current behavior.

## Acceptance criteria

- `DEFAULT_HELOC_RATE = 9` exists; `split_revolving` and
  `find_heloc_interest_over_30_years` implemented and unit-tested.
- Blended rate for known-bankcard HELOC users decreases (no longer double-digit);
  NULL-bankcard users are unchanged.
- No balance field is modified; `find_total_interest_paid` remains
  backward-compatible (new param defaulted).
- All new and existing tests pass.
