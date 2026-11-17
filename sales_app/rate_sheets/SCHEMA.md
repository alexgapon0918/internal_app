# Rate sheet file format (`sheets/<lender>_<product>_<YYYY-MM-DD>.json`)

One JSON file per lender per product family (today: VA, FHA, DSCR). The pricer
(`pricer.py`) reads every file for a product family and prices the loan on each.

```json
{
  "lender": "Rocket Mortgage",
  "channel": "wholesale | correspondent",
  "source_file": "file name as received",
  "source_pages": "pages / tabs the numbers come from",
  "effective": "2026-10-14T13:54:00-04:00",
  "lock_days": 30,
  "price_convention_note": "how the source quotes prices and how they were converted",
  "products": {
    "va_30":                    [["6.000", "98.123"], ["6.125", "98.540"]],
    "va_30_high_balance":       [["6.000", "97.800"]],
    "va_irrrl_30":              [["6.000", "98.300"]],
    "va_irrrl_30_high_balance": [["6.000", "98.000"]]
  },
  "adjustments": [
    {"name": "FICO 720-739", "value": "0.250",
     "when": {"products": ["va_30"], "fico": [720, 739]}}
  ],
  "price_limits": {"max_price": null, "min_price": null},
  "not_represented": ["anything on the sheet that applies to these products but can't be expressed here"]
}
```

## Prices

- Every price is a **price where 100.000 is par**: above 100 the borrower or broker
  receives a credit, below 100 the borrower pays points. A sheet that quotes
  cost in points (positive = borrower pays) is converted: `price = 100 - points`.
- Product keys: VA `va_30`, `va_30_high_balance`, `va_irrrl_30`, `va_irrrl_30_high_balance`;
  FHA `fha_30`, `fha_30_high_balance`, `fha_streamline_30`, `fha_streamline_30_high_balance`;
  DSCR `dscr_30` (investment, 30-year fixed, fully amortising).
- Ladders are 30-year fixed, at `lock_days` (30 unless the sheet has no 30-day
  column). Rates and prices are strings with three decimals, exactly as printed.
- A product the lender doesn't price separately is left out. The pricer then
  uses the base product (`va_30` or `va_irrrl_30`) with `high_balance: true` or
  `purpose: "irrrl"` adjustments.

## Conditional ladders

A ladder that replaces the standard one for some loans (e.g. a separate high-LTV
cash-out ladder) is listed under `products` with any key, and its conditions under
`product_conditions` (same keys as an adjustment's `when`, except `products`):

```json
"product_conditions": {"va_30_high_ltv_cash_out": {"purpose": ["cash_out"], "ltv": [90.01, null]}}
```

When a loan meets the conditions, that ladder is used instead of the standard one.
Adjustments apply to it only when their `products` list names it (or has no list).

## Adjustments

- `value` is added to the price: positive improves the price (lower rate), negative
  worsens it. Convert a sheet that quotes adjustments as cost: `value = -cost`.
- `value: null` is an NA cell: a loan that meets the conditions is **not eligible on
  this sheet** (the sheet is left out for that loan). DSCR sheets use it for the
  FICO / LTV, ratio and purpose grids' NA cells and for max-LTV / max-loan matrices.
- `when` lists conditions; every listed condition must hold. A condition left out
  applies to every loan. Ranges are inclusive `[low, high]`; `null` means open.

| key | meaning |
|---|---|
| `products` | product keys the adjustment applies to |
| `fico` | FICO range |
| `ltv` | LTV range, in percent (e.g. `[90.01, null]`) |
| `loan_amount` | loan amount range, in dollars |
| `states` | two-letter state codes |
| `purpose` | `["cash_out"]`, `["rate_term"]`, `["irrrl"]` (VA) or `["streamline"]` (FHA) |
| `high_balance` | `true`: only above the conforming limit; `false`: only at or below it (see High balance) |
| `occupancy` | `["Owner-occupied"]`, `["Second home"]`, `["Investment"]` |
| `units` | units range, e.g. `[2, 4]` |
| `property_type` | `["SFR"]`, `["Condo"]`, `["Manufactured"]`, ... |
| `note_rate` | note-rate range in percent: the adjustment applies only to ladder rungs in it (e.g. a hit that depends on the rate) |
| `dscr_ratio` | DSCR sheets: rent / PITIA on the new loan, range (e.g. `[1.00, 1.24]`); the loan's ratio is rounded down to 0.01 |
| `prepay_years` | DSCR sheets: prepayment-penalty term in years, range (`[0, 0]` = no prepay) |

Purpose also takes `["purchase"]` (DSCR sheets record it; the sales app prices DSCR as cash-out).

## Sheet-level fields for DSCR

- `fico_floor`: the lowest FICO the sheet prices. A loan under it is not eligible on the
  sheet (VA / FHA sheets have none and price a low or missing FICO at their lowest tier).

The sales app prices every VA / FHA client as SFR, 1 unit, owner-occupied, 30-year
fixed refinance (VA cash-out at level 1, IRRRL at level 2; FHA cash-out), with the
client's FICO, state, LTV and loan amount (`sales_app/rate_sheets/__init__.py`). Record property, occupancy and unit adjustments
anyway, so the file is complete.

## High balance

A loan is high balance when its amount (before a financed VA funding fee or UFMIP)
is above the one-unit conforming baseline in force on the pricing date:
`conforming_loan_limit(as_of, state)` in `sales_app/loan_limits.py` ($832,750 from
2025-10-01, $1,249,125 in AK, HI, GU, VI; each year's limit switches on October 1).
Never hardcode a limit in a sheet: express it with `high_balance` (or a
`*_high_balance` ladder), so a new year's limit reprices with no file change.

For VA and FHA the sheet's high-balance ladder and `high_balance` adjusters
**replace** the engine's old flat +0.25% high-balance add-on: `calculate_new_rate`
adds nothing else for loan size, so high balance is counted once. Products without
a sheet (DSCR, conventional, general cash-out) quote the base rate with no
high-balance add-on, like every other LLPA. The flat home-equity rate takes no LLPAs.

## DSCR (`sheets/<lender>_dscr_<YYYY-MM-DD>.json`)

The sales app prices a DSCR loan (`sales_app/dscr_pricing.py`, product rule 2026-10-21)
as investment, 30-year fixed, fully amortising, cash-out, escrowed, 30-day lock, U.S.
borrower, 0x30 housing, 3-year prepayment penalty, with the client's FICO (640 when
missing, flagged), LTV, DSCR ratio on the new PITIA (1.00x when no rent, flagged), loan
amount and units (the most on any door). **No state**: DSCR sheets carry no `states`
adjustments, and the loan is priced with an empty state, so none could apply. No high
balance either. LTV columns are read as `<=50`, `50.01-55`, ..., and the loan's LTV is
rounded up to 0.01% so it never falls between two columns.

Today: HomeXpress InvestorX Wholesale (HomeXpress_Rate_Sheets_10.14.2026.pdf page 4,
effective 10/13/2026) and LoanStream DSCR (NonQM-WS-Ratesheet-09.28.2026-V1.0.xlsm tab
"DSCR", effective 09/28/2026). Each file lists in `not_represented` the rows the sales
app does not price (I/O, STR, condotel, foreign national, doc types, state tiers, ...).
