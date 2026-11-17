# EXSTNGIMPL-204 — our calculations vs real soft-pull data

**Run date:** 2026-10-08 · **revised 2026-10-09**  
**Spec:** `docs/superpowers/specs/2026-10-08-softpull-vs-calculations-design.md`  
**Scope:** a pilot on the clients we can audit without circularity, not the book.

> **Revision note, 2026-10-09.** Finding 2 has been **fixed and re-measured**, and
> in doing so I found that this report's original statement of it was **wrong**:
> it claimed the current monthly payment shipped with no installment component.
> It did not — a second estimator was filling the gap with a weaker number. The
> defect is real, the damage was overstated, and the savings impact the original
> left open is now measured (including three cases where savings *fall*). Finding 2
> and the draft reply are corrected below; Findings 1 and 3 and all match rates
> are unchanged. The lesson is recorded in the design doc's Outcome section:
> **diff the output, don't reason from the guard outward.**

## Coverage — read this before any number below

- Soft-pull clients in production: **787**
- Clients auditable without circularity: **79** (10.0%)
- Comparison records produced: **754** (551 comparable)
- Clients by ground-truth quality: **12** vendor-parsed (`source='prefi'`), **67** rep-entered by hand

The other 708 clients cannot be checked at all. Saving the soft-pull page overwrites `financial_status` in place (`sales_app/views.py:7302-7331`), the table has no `updated_at`, and Pre-Fi deliberately does not retain raw vendor bodies (`sales_app/models.py:706-708`). For those clients the stored figures ARE the soft pull, so comparing them to the soft pull measures nothing. See *Finding 3* below.

## Did the measurement discriminate?

| control | result | reading |
|---|---|---|
| True pairing | 68.4% mismatch (377/551) | each soft pull vs its own client's pipeline output |
| Shuffled pairing | 95.1% mismatch (523/550) | each soft pull vs a random OTHER client's figure, same category and side |
| Frozen vs re-run | 100.0% agreement (551/551) | did today's `step05_9` reproduce June's archived output on the same inputs |

**The comparison discriminates.** Mispairing clients makes the mismatch rate markedly worse (95.1% vs 68.4%), so the true-pairing rate is measuring agreement between a client's bureau data and our figures for that client, not an artifact of the tolerances.

Today's `step05_9` reproduced the archived June output **exactly** on every comparable figure, so the archive is a valid stand-in for current behaviour and these results describe the calculator now in production.

## Headline — near-in-time, stratified by ground-truth quality

Restricted to pulls within 90 days of the bureau file, because a pull taken months later is comparing data that has genuinely moved.

| stratum | balance mismatch | payment mismatch | median Δ (balance) | direction |
|---|---|---|---|---|
| Vendor-parsed (`prefi`) | 77.4% (24/31) | 60.9% (14/23) | -$171 | 15 over / 16 under |
| Rep-entered | 62.5% (70/112) | 60.9% (53/87) | -$2,228 | 33 over / 74 under |
| All near-in-time | 65.7% (94/143) | 60.9% (67/110) | -$2,096 | 48 over / 90 under |

### The same, over every pull regardless of age (upper bound)

| stratum | balance mismatch | payment mismatch | median Δ (balance) | direction |
|---|---|---|---|---|
| Vendor-parsed (`prefi`) | 71.4% (35/49) | 59.0% (23/39) | $245 | 25 over / 24 under |
| Rep-entered | 69.1% (181/262) | 68.7% (138/201) | -$4,736 | 64 over / 193 under |
| All | 69.5% (216/311) | 67.1% (161/240) | -$3,791 | 89 over / 217 under |

## Per-category

| category | balance mismatch | payment mismatch | median Δ (balance) | clients |
|---|---|---|---|---|
| `installment` | 82.6% (57/69) | no data | -$2,280 | 69 |
| `mortgage` | 19.2% (15/78) | 21.8% (17/78) | -$1,722 | 78 |
| `revolving` | 86.1% (68/79) | 86.1% (68/79) | -$5,987 | 79 |
| `second_mortgage` | 100.0% (1/1) | no data | -$195,000 | 1 |
| `student_loan` | 60.0% (3/5) | 0.0% (0/4) | -$171 | 5 |
| **ALL (rollup)** | 91.1% (72/79) | 96.2% (76/79) | -$47,963 | 79 |

The `ALL` payment row compares against **Calculated Overall Payment Without Edu**, the column `step06` maps onto `financial_status.monthly_payment` (`pipeline/step06_db_upload/constants.py:44`) — the only overall payment a rep or client ever sees. The May 2026 comment on this ticket compared **ALL26** instead, which is why its figures never reconciled against prod.

## Time skew

| skew (pull − bureau file) | balance mismatch | payment mismatch | records |
|---|---|---|---|
| within 30 days | 62.5% (40/64) | 60.8% (31/51) | 115 |
| 31–90 days | 68.4% (54/79) | 61.0% (36/59) | 138 |
| 91–180 days | 64.0% (57/89) | 64.3% (45/70) | 159 |
| 181–365 days | 82.3% (65/79) | 81.7% (49/60) | 139 |

## Finding 1 — the calculation only ever sees mortgage and revolving debt

Before any accuracy question: for most debt categories the pipeline emits **no figure at all**, so there is nothing to be accurate or inaccurate about. Rows carrying a real (non-blank, non-zero) value, per archived batch:

| column | `root` | `conv` | `fha` | `recovery2134` | total of 67,533 |
|---|---|---|---|---|---|
| `All Balances:MTG + Instal + Rev + Auto + HELOC` | 16,785 | 24,960 | 23,866 | 1,922 | 67,533 |
| `Auto Loan: All Open Balances` | 0 | 0 | 0 | 0 | 0 **← never** |
| `Auto Loan: Highest Payment` | 0 | 0 | 0 | 0 | 0 **← never** |
| `Auto Loan: Second Highest Payment` | 0 | 0 | 0 | 0 | 0 **← never** |
| `Calculated Overall Payment Without Edu` | 16,785 | 24,960 | 23,866 | 1,922 | 67,533 |
| `Estimated 2nd Mortgage: (If Heloc Is 2 mortgage)` | 3 | 1 | 1 | 0 | 5 |
| `Home Equity: (HELOC Only) Balance` | 0 | 0 | 0 | 0 | 0 **← never** |
| `Home Equity: Monthly Payment For All Balances` | 0 | 0 | 0 | 0 | 0 **← never** |
| `Installment Debt` | 14,066 | 12,501 | 19,889 | 1,606 | 48,062 |
| `Installment Monthly Payment` | 0 | 0 | 0 | 0 | 0 **← never** |
| `Monthly Mortgage Payment` | 16,785 | 24,960 | 23,866 | 1,922 | 67,533 |
| `Monthly Revolving Debt Payment` | 16,766 | 24,921 | 23,849 | 1,919 | 67,455 |
| `Mortgage: Overall Balance` | 16,785 | 24,959 | 23,864 | 1,922 | 67,530 |
| `Revolving Debt` | 16,785 | 24,960 | 23,866 | 1,922 | 67,533 |
| `Student Loan: Balance` | 5,961 | 4,706 | 11,753 | 772 | 23,192 |
| `Student Loan: Payment` | 3,621 | 946 | 6,927 | 421 | 11,915 |

The cause is the purchased data, not the code: the vendor file carries **77 columns** (`LNAME`…`MTG_RATE_IMPUTED`) with **no auto-trade attributes, no HELOC attributes, and no `INSTAL33`** — the last being the input `Installment Total Monthly Payment` is read from (`calc/data_parsing.py:325`).

What that costs on the clients in this report:

| category | side | clients the soft pull has a figure for, and we do not |
|---|---|---|
| `auto_loan` | balance | 58 |
| `auto_loan` | payment | 58 |
| `collections` | balance | 3 |
| `collections` | payment | 3 |
| `heloc` | balance | 5 |
| `heloc` | payment | 5 |
| `installment` | payment | 69 |
| `second_mortgage` | payment | 1 |

`collections` appears because production holds a soft-pull category that `SoftPullEntry.Category` does not define (8 clients book-wide) and the pipeline has no column for it at all — a separate gap from the empty columns above.

Confirmed in production, independently of this 79-client sample — all 229,074 `financial_status` rows:

| field | rows with a positive value | share |
|---|---|---|
| `mortgage_overall_balance` | 229,057 | 100.0% |
| `resolving_debt` | 225,265 | 98.3% |
| `installment_debt` | 155,907 | 68.1% |
| `non_mortgage_heloc_balances` (a derived rollup) | 107,096 | 46.8% |
| `student_loan_balance` | 64,040 | 28.0% |
| `auto_loan_total_balance` | 45,497 | 19.9% |
| `auto_loan_max_payment` | 45,483 | 19.9% |
| `installment_total_monthly_payment` | 5,299 | 2.3% |
| `second_mortgage_balance` | 6 | 0.0% |
| `heloc_balance` | 1 | 0.0% |

Against what the soft pull actually finds across all 787 clients: **874** have a mortgage, **872** revolving, **672** installment, **583** an auto loan, **18** student loans, **16** a HELOC, **8** collections, **5** a second mortgage. So auto debt is present for roughly three in four soft-pulled clients and absent from our figures for four in five of the book; `heloc_balance` is populated for exactly **one** row in 229,074.

These records are reported as coverage gaps and **excluded from every mismatch rate below**. Scoring them would have produced a 100% auto-payment "mismatch" that said nothing about the calculation — the first version of this run did exactly that, by comparing real soft-pull payments against a column of zeros.

### Where the auto figures we DO hold came from — and when we lost them

45,497 rows carry an auto balance, which at first looks like evidence against the above. Split by the year the row was created, it is the opposite:

| `financial_status.created_at` year | rows | with an auto balance | share |
|---|---|---|---|
| 2024 | 7,933 | 5,530 | 69.7% |
| 2025 | 49,913 | 30,985 | 62.1% |
| 2026 | 171,228 | 8,982 | 5.2% |

Auto data used to arrive for roughly two in three clients and now arrives for one in twenty. Splitting the 2026 rows by whether a rep ever ran a soft pull on the client identifies the remaining source:

| 2026 clients | rows | with an auto balance | share |
|---|---|---|---|
| no soft pull | 170,861 | 8,698 | **5.1%** |
| soft pull done | 367 | 284 | **77.4%** |

So in 2026 an auto balance exists essentially only where a rep ran a soft pull and the save wrote it back — the pipeline is contributing almost none of it. And 77.4% sits right on the 74% of soft-pulled clients who turn out to have auto debt (583 of 787), which is the prevalence the pipeline is missing rather than a property of who gets soft-pulled.

⚠️ **What this does not establish.** No pre-2026 raw vendor file was kept, so the cause of the drop cannot be confirmed from retained data. A vendor format change is the natural reading, but a pipeline change would produce the same pattern, and the 2024/2025 figures could themselves have come from the legacy flow rather than this pipeline. Confirming it means checking the data order spec with the vendor, not reasoning from these numbers.

Scale, stated as an estimate rather than a count: of the 170,861 clients loaded in 2026 with no soft pull, 5.1% have an auto balance. If the 74% soft-pull prevalence holds for them, on the order of **115,000–120,000 clients carry auto debt that our figures do not show**. That is an extrapolation from 787 soft-pulled clients, and those clients were chosen by reps rather than at random, so treat it as an order of magnitude and not a number to quote.

## Finding 2 — the installment plug never fires, so the cruder estimate always wins (FIXED)

`calc/financial_module.py:34-76` builds the overall monthly payment from eight component payments. Lines 45-52 coerce each component from `None` to `0` so the sum works. The plug that follows is meant to recover a missing installment payment from the ALL26 residual, and its guard reads:

```python
if self.parsed_data['Installment Total Monthly Payment'] == 0 and (
        self.parsed_data['Installment Debt'] - self.parsed_data['Student Loan']) > 0:
```

That re-reads the **uncoerced** dict value, not the local the function just set to 0. With `INSTAL33` absent the value is `None`, and `None == 0` is `False` in Python, so the plug is skipped and the ALL26 residual is never assigned.

That figure is `calculated_overall_payment` → **Calculated Overall Payment Without Edu** → `financial_status.monthly_payment` (`pipeline/step06_db_upload/constants.py:44`) — the client's current monthly payment as the app presents it.

> **Correction, 2026-10-09.** An earlier revision of this section said the payment
> was emitted "with no installment payment in it at all." **That was wrong**, and
> the error was mine: I reasoned from the guard outward instead of diffing the
> output. A **second, independent estimator** was filling the gap —
> `calculated_install_payment()` (`calc/internal_calculation.py:310`, called from
> `calc/financial_module.py:147`), a 15-year 10% `pmt` on the installment balance
> — and unlike the plug it tests `any([x == 0, x is None])`, so it handles the
> missing input correctly. On **49 of 59** affected rows the shipped figure was
> exactly `component sum + that estimate`.
>
> The two mechanisms are **designed to be mutually exclusive**: the plug writes
> back into the very dict key the estimator later reads, so whichever runs first
> suppresses the other. The broken guard did not delete the installment payment —
> it meant the **cruder balance-derived fallback always won** over the bureau's
> own residual. The defect is real and worth fixing; the damage was overstated.

**Status: fixed 2026-10-09** in `calculations`, `pipeline/step05_9_calculate/calc/financial_module.py`. The guard now reads the coerced local, and `Installment Debt`/`Student Loan` are `None`→0 coerced because fixing the guard makes that subtraction reachable for the first time — without it the fix would trade a silent skip for a `TypeError`. Six tests in `tests/step05_9/test_installment_plug_guard.py`, verified failing before the change; 618 pass. **Uncommitted** at the time of writing.

Measured two ways. First, by re-running the calculator and testing the guard as intended — this measures the residual the plug *would* assign, **not** the net change to the shipped figure:

| input | rows calculated | plug would fire | median payment dropped | p90 | max |
|---|---|---|---|---|---|
| root (this report's clients) | 67 | 52 (77.6%) | $1,961 | $4,319 | $10,377 |
| conv (this report's clients) | 3 | 0 (0.0%) | n/a | n/a | n/a |
| fha (this report's clients) | 5 | 5 (100.0%) | $2,619 | $4,528 | $4,528 |
| recovery2134 (this report's clients) | 4 | 2 (50.0%) | $1,799 | $3,069 | $3,069 |
| root (first 3,000 of the batch) | 2,716 | 1,890 (69.6%) | $2,000 | $3,858 | $10,802 |
| conv (first 3,000 of the batch) | 2,587 | 1,106 (42.8%) | $1,598 | $4,278 | $16,912 |
| fha (first 3,000 of the batch) | 2,821 | 1,672 (59.3%) | $1,696 | $3,436 | $10,756 |
| recovery2134 (first 3,000 of the batch) | 1,922 | 1,249 (65.0%) | $1,867 | $3,542 | $7,298 |

Across these samples the installment payment arrived as `None` **10,125** times and as a literal `0` **0** times. The guard only ever catches the second case, which in this data never happens — so the plug is effectively dead code on the file we actually buy.

Second, and this is the number that matters: the four archived slices re-run **with and without the fix**, diffing the column production actually serves. 79 rows, 0 calculation errors either way.

| batch | rows | figure changes | median **net** change | max | median estimate displaced |
|---|---|---|---|---|---|
| `root` | 67 | 52 (77.6%) | +$1,562 | +$9,301 | $426 |
| `conv` | 3 | 0 (0.0%) | n/a | n/a | n/a |
| `fha` | 5 | 5 (100.0%) | +$1,918 | +$4,200 | $499 |
| `recovery2134` | 4 | 2 (50.0%) | +$875 | +$2,234 | $924 |
| **all** | **79** | **59 (74.7%)** | **+$1,602** | **+$9,301** | **$499** |

The firing counts reproduce the probe above exactly (root 52, fha 5, recovery2134 2), which is the check that licenses quoting either table. The *medians* differ because these are **net** of the balance-derived estimate the plug displaces. On **49 of 59** rows the corrected figure lands exactly on ALL26 — anchoring the total to what the bureau reported is the plug's whole purpose.

**Savings do move, and not only upward.** This answers the question the earlier revision left open rather than assuming it. Over the same 59 rows `Monthly Payment Savings` **rises on 56** and **falls on 3**, median +$1,602, worst case **−$483/mo**. The decreases are the fix working correctly: where the old estimate overshot ALL26, the current payment now comes *down* to the bureau's figure and the savings with it. Reps will see some clients' savings shrink — the same shape of floor-facing surprise as EXSTNGIMPL-377, and it should be communicated before the change ships, not after.

Direction, corrected: the current payment was **understated on 74.7% of rows and overstated on a small minority**, because it rested on a balance-derived estimate instead of the bureau's residual.

## Flagged conditions

| condition | count | why it matters |
|---|---|---|
| Pipeline column never populated | 195 records | Finding 1. Excluded from every rate; the pipeline had no input, so it cannot be scored as wrong. |
| Installment payment IS the ALL26 plug | 0 clients | zero, and that is Finding 2 — not an absence of the defect but the defect itself. The plug cannot fire while the guard tests `None == 0`; the figures scored here therefore rest on the balance-derived estimate instead. |
| Unmappable (no pipeline column) | 7 records | `second_mortgage` has no pipeline payment column; forcing it onto HELOC would invent agreement. Reported, never scored. |
| Auto payment approximated | 0 records | the comparison sums the pipeline's highest + second-highest auto payment, since it stores no total. Zero here because Finding 1 got there first: the auto columns are empty, so the records became coverage gaps and the approximation never applied. It would matter again on a batch that carries auto data. |
| More than one pull date | 3 clients | the latest pull is compared. |
| Has `flag_for_including=false` rows | 32 clients | those rows are INCLUDED in the totals: the flag is a decision about the offer, not a claim about what the bureau reported. |

## Finding 3 — the unauditable 90%

708 of 787 soft-pull clients cannot be compared against our calculations by any method available today, and the reason is structural rather than a gap in the data we happen to have kept:

1. The soft-pull save **overwrites `financial_status` in place** (`sales_app/views.py:7302-7331`), so the pipeline's figure is destroyed, not superseded.
2. `financial_status` carries only `created_at` and `data_as_of` — **no `updated_at`** — so an overwrite cannot even be detected after the fact.
3. Raw vendor bodies are **deliberately not stored** (`sales_app/models.py:706-708`), for good PII reasons, so there is nothing to re-parse.
4. `FieldProvenance` is an **exceptions-only** table (`sales_app/models.py:1168-1189`); the absence of a row means "the default", not "untouched".
5. The `calculations` pipeline keeps no run archive off this machine — no S3 bucket is configured — so the only frozen outputs are the four local batches.

Every future attempt to answer "can we trust our calculations?" will hit the same wall. Three fixes, cheapest first, any one of which makes the question measurable:

- **Snapshot at upload.** Have `step06_db_upload` write the figures it uploads into a sidecar table keyed by `(user_id, uploaded_at)`. Append-only, never updated. This is the real fix: it preserves our calculation independently of anything the floor later does to the client's record.
- **Record the overwrite.** On soft-pull save, write a `FieldProvenance` row for each field the save replaced. Cheap, reuses a table that exists, and makes contamination detectable going forward even without the pre-image.
- **Archive pipeline runs off-machine.** Push each run's `step05_9_calculated.csv` to S3. Costs pennies and would have turned this pilot's n=79 into n=787.

## What was run

| batch | archived rows | clients sliced | re-run status |
|---|---|---|---|
| `root` | 16,785 | 67 | ok |
| `conv` | 24,960 | 3 | ok |
| `fha` | 23,866 | 5 | ok |
| `recovery2134` | 1,922 | 4 | ok |

Production was read-only throughout (`default_transaction_read_only=on`, asserted in `roster.export_prod_tables` before any query). Nothing was added to the `calculations` repo; the re-run was invoked as a subprocess.

Per-record detail: `softpull_vs_calc_detail.csv` (one row per client × category × side). Not committed: it is per-client financial data (removed in ISA-16). Regenerate it locally with `python -m scripts.softpull_vs_calc.run`.

---

## Draft reply for jane on EXSTNGIMPL-204 — NOT POSTED

> Posting requires an explicit go-ahead. This is a draft only.

```
Ran the comparison. It turned up two defects that matter more than the match rates, so those come first.

**1. We stopped receiving auto-trade and HELOC data, and nothing flagged it.** The vendor file we buy has no auto-trade attributes, no HELOC attributes and no INSTAL33 (the input our installment payment is read from), so the pipeline writes those fields as empty or zero. They are zero on every one of the 67,533 archived pipeline rows. The timing is the part that matters: an auto balance is present for 69.7% of clients created in 2024 and 62.1% in 2025, but only 5.2% in 2026 — and among 2026 clients it is 77.4% where a rep ran a soft pull against 5.1% where nobody did. In other words the pipeline is no longer supplying auto data at all; the only auto figures we hold for recent clients are the ones reps typed in. In this sample the soft pull found auto debt for 58 clients and installment figures for 69 where we hold nothing, plus HELOC for 5. heloc_balance is populated for exactly 1 row in 229,074.

I could not confirm the cause from retained data — no pre-2026 raw vendor file was kept — so this needs checking against the data order spec with the vendor rather than inferring from our side. If the soft-pull prevalence holds, the order of magnitude is 115,000-120,000 clients carrying auto debt our figures do not show, but that is an extrapolation from 787 rep-chosen clients, not a count.

**2. We have been using the weaker of two installment estimates — a None/0 guard bug. Fixed, not yet merged.** financial_module.py coerces each component payment from None to 0 so the sum works, then the plug's guard re-reads the UNCOERCED value and tests it `== 0`. With INSTAL33 absent that value is None, and None == 0 is False, so the plug is skipped. It never fires: across 10,125 calculated rows the value arrived as None every time and as a literal 0 not once.

To be precise about the consequence, because I had this wrong at first: the client's current monthly payment was NOT going out without an installment component. A separate estimator fills that gap — a 15-year 10% payment derived from the installment balance — and it handles the missing input correctly. The two are designed to be mutually exclusive, so the broken guard meant the balance-derived estimate always beat the bureau's own ALL26 residual. We were using the cruder of the two, silently.

I have fixed the guard and measured the effect by re-running the four archived batches with and without the change (79 rows, no calculation errors either way). The current monthly payment changes on 59 of 79 clients (74.7%), median +$1,602, max +$9,301, and on 49 of those 59 it lands exactly on the bureau's reported total — which is what the plug exists to do.

Savings move too, which I flagged as unmeasured before and have now measured: up on 56 of the 59, DOWN on 3, worst case -$483/mo. The decreases are the fix behaving correctly — where the old estimate overshot the bureau figure, the current payment drops to meet it and the savings drop with it. That is worth telling the floor before this ships rather than after, since it is the same surprise pattern as EXSTNGIMPL-377.

The change is one guard plus two null-coercions (fixing the guard makes a subtraction reachable that could otherwise throw), with six tests verified failing beforehand. It is not committed and should go out as its own ticket, since this one is scoped to analysis.

Now the comparison itself, and the reason it is a pilot rather than the scale run you asked for:

Only 79 of our 787 soft-pull clients can be compared at all, and it is not a data-retention accident. Saving the soft-pull page overwrites the calculated figures in financial_status in place, the table has no updated_at, and we deliberately do not keep raw vendor responses. So for the other 708 clients the stored figures ARE the soft pull — comparing them to the soft pull proves nothing. The comparison in my May comment had this problem too.

The 79 auditable clients are the ones who also appear in one of four archived pipeline runs, which froze our calculations before any save could touch them. Of those, only 12 have genuinely vendor-parsed soft-pull data; the rest were typed in by a rep, and a rep typo is not a calculation defect, so I report the two separately throughout.

Results on that set (pulls taken within 90 days of the bureau file):
  - balances: 65.7% (94/143) outside tolerance
  - payments: 60.9% (67/110) outside tolerance

The measurement discriminates: pairing each soft pull with a random other client's figures pushes the mismatch rate to 95.1%, against 68.4% for true pairing.

Two more things worth fixing regardless of the rates:

1. The ticket (and my May comment) compared ALL26. Production serves 'Calculated Overall Payment Without Edu' instead — for STEVEN DURDEN that is 10,023 against ALL26's 7,395. Any future comparison needs to use the field the client actually sees.
2. Where the plug fires, the installment payment it produces is the ALL26 residual, not a parsed payment — the $823 figure from May. Nothing in the column distinguishes it from a real payment, and once the guard fix ships that will be true of roughly three quarters of rows rather than none, so it is worth marking.

My recommendation: before re-running this at scale, snapshot the figures step06 uploads into an append-only sidecar table. That costs very little, and without it this question is unanswerable for ~90% of the book no matter how many times we ask it. Full report and a per-client CSV are attached.
```
