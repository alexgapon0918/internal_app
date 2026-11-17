# EXSTNGIMPL-204 — Compare our calculations against real soft-pull data

**Date:** 2026-10-08
**Ticket:** EXSTNGIMPL-204 (epic EXSTNGIMPL-345 "Calculation trust"), In Progress
since 2026-05-04, due 2026-09-18 — overdue.
**Answers:** jane's 2026-05-05 request to "run this comparison on the list of our
clients from Slack and make a summarized report", unanswered for 17 months.

## Why the original framing cannot work

The ticket implies comparing `financial_status` (our calculated figures) against
`soft_pull_entries` (what the bureau actually reports). That comparison is
**circular**.

Saving the soft-pull page writes the soft-pull totals back into
`financial_status` in place — `sales_app/views.py:7302-7331` sets
`all_balances`, `monthly_payment`, `resolving_debt`, `installment_debt`,
`auto_loan_total_balance`, `mortgage_overall_balance`, `student_loan_balance`
and the rest from the soft-pull aggregation, with a `_preserve_absent` fallback
(`views.py:7257-7300`) for categories the rep did not touch. So for any client
whose soft-pull page has been saved, `financial_status` **is** the soft pull, and
comparing the two measures nothing.

Three facts make this unrecoverable after the fact:

1. The update is **in place**. `financial_status` has only `created_at` (date)
   and `data_as_of` (date) — **no `updated_at`** — so an overwrite leaves no
   trace and cannot even be detected reliably.
2. Pre-Fi **deliberately does not store raw vendor response bodies**
   (`sales_app/models.py:706-708`: "Raw vendor response bodies are deliberately
   NOT stored: they contain full credit data and DataPerfection PII"). There is
   no stored bureau payload to re-parse.
3. `FieldProvenance` is an **exceptions-only** table
   (`sales_app/models.py:1168-1189`), not a per-field audit log. A client with no
   row gets the default provenance, so its absence proves nothing.

Therefore the only non-circular source for "our calculations" is a **frozen
pipeline artifact produced before any soft-pull save** — an archived
`step05_9_calculated.csv`, or a fresh re-run of `step05_9` over an archived
`step05_8_imputed.csv`.

## The population: 79 of 787, and why

`step05_9` is CSV-in / CSV-out, no DB and no network
(`pipeline/step05_9_calculate/run.py:1-13`). Its inputs are per-batch vendor
files, and the `calculations` repo has **no S3 archive configured** — the
pipeline is local-disk only. Four archived runs exist on this machine:

| batch | `step05_9_calculated.csv` rows |
|---|---|
| `data/` (root) | 16,785 |
| `data/conv/` | 24,960 |
| `data/fha/` | 23,866 |
| `data/recovery2134/` | 1,922 |
| **total** | **67,533** |

All four also retain their `step05_8_imputed.csv` input, so a fresh re-run is
possible for every client they cover.

Joining prod's soft-pull roster to that archive on email + phone (last 10
digits):

| | count |
|---|---|
| soft-pull users in prod | **787** |
| present in an archived pipeline run | **79** (10.0%) |
| matched by email | 53 |
| matched by phone | 78 |
| soft-pull rows in scope | 1,557 |
| of the 79: `source='prefi'` (vendor parse) | **12** |
| of the 79: rep-entered (`source IS NULL`) | **67** |
| of the 79: >1 pull date | 3 |
| of the 79: with a `financial_status` row | 79 |

**n=79 is a pilot, not a scale run.** It can honestly report how far off we are
*where we can check*; it cannot certify the book. That limit is a deliverable in
itself (see Finding 3 below), not a caveat to bury.

## Architecture

```
prod (read-only psql)                    calculations/data/{.,conv,fha,recovery2134}/
  soft_pull_entries ──┐                    step05_8_imputed.csv ──┐
  users (email/phone) ─┼─ join on            step05_9_calculated.csv ─┤
  financial_status ───┘  email + phone(last10)                        │
                           │                                          │
                           └──────── 79 clients ──────────────────────┘
                                          │
                     ┌────────────────────┼────────────────────┐
              A: re-run today's      B: frozen June       C: stored
              step05_9 on those      output (control)     financial_status
              79 input rows                              (contamination probe)
                                          │
                     per-client × per-category comparison
                                          │
                        report + per-client CSV
```

The runner lives in `internal_sales_app/scripts/softpull_vs_calc/` and shells out
to `python -m pipeline.step05_9_calculate.run` in the `calculations` repo.
**Nothing is added to the `calculations` repo**: merging its main is a production
deploy and its CI runs zero tests, so an analysis artifact must not live there.

Prod access is read-only throughout: `PGOPTIONS='-c
default_transaction_read_only=on'`, verified with `SHOW
default_transaction_read_only` before any query. Writes go only to the
scratchpad and to `docs/`.

### Units

- `roster.py` — prod export + the email/phone join. In: nothing. Out: the 79
  matched users with their join keys and batch assignment.
- `archive.py` — load a batch's frozen output and slice its `step05_8_imputed.csv`
  to the matched rows. In: batch dir + matched keys. Out: input slice + frozen rows.
- `rerun.py` — invoke `step05_9` on a slice. In: slice path. Out: recalculated rows.
- `compare.py` — category aggregation, the field map, the plug detector, the
  thresholds. In: soft-pull rows + pipeline rows. Out: per-client × per-category Δ records.
- `controls.py` — the shuffled-pairing control and the frozen-vs-rerun diff.
- `report.py` — stratification and rendering. In: Δ records. Out: markdown + CSV.

## The field map

Per client, per category: pipeline balance vs `SUM(soft_pull_entries.balance_amount)`,
pipeline payment vs `SUM(payment_amount)`.

| soft-pull category | pipeline balance column | pipeline payment column |
|---|---|---|
| `mortgage` | Mortgage: Overall Balance | Monthly Mortgage Payment |
| `second_mortgage` | Estimated 2nd Mortgage: (If Heloc Is 2 mortgage) | *none — reported unmappable* |
| `heloc` | Home Equity: (HELOC Only) Balance | Home Equity: Monthly Payment For All Balances |
| `revolving` | Revolving Debt | Monthly Revolving Debt Payment |
| `installment` | Installment Debt / Installment Without Student Loan | Installment Monthly Payment |
| `auto_loan` | Auto Loan: All Open Balances | Auto Loan: Highest Payment |
| `student_loan` | Student Loan: Balance | Student Loan: Payment |
| *rollup* | All Balances:MTG + Instal + Rev + Auto + HELOC | **Calculated Overall Payment Without Edu** |

`second_mortgage` has no pipeline payment column and is reported as unmappable
rather than forced onto HELOC. It affects 5 users repo-wide.

### Two traps handled explicitly

**The rollup field.** `financial_status.monthly_payment` is mapped from
**"Calculated Overall Payment Without Edu"**
(`pipeline/step06_db_upload/constants.py:44`), **not** from ALL26. The May 2026
comment on the ticket compared ALL26 — a number no rep or client ever sees. For
STEVEN DURDEN (user 246649) ALL26 is 7,395 while prod serves 10,023. The report
compares against Without Edu and carries ALL26 as a separate column so the May
figures stay reconcilable.

**The $823 installment plug.** `calc/financial_module.py:71-76` assigns the
ALL26-minus-components residual to `Installment Total Monthly Payment`, but only
when that field is 0 **and** `Installment Debt - Student Loan > 0`. Plugged rows
are flagged per record and tabulated separately rather than diluting the
installment match rate.

### Thresholds

A mismatch is `|Δ| > max($50, 2%)` for balances and `|Δ| > max($25, 5%)` for
payments. Match rates are reported at those thresholds **and** as a raw Δ
distribution, so the thresholds are a lens rather than the verdict. Both
directions are reported separately — a pipeline that overstates debt and one
that understates it are different problems.

## Three honesty guards

**1. The soft pull is not clean ground truth either.** Only 12 of the 79 are
`source='prefi'` (a genuine vendor parse); 67 are rep-entered by hand. A rep
typo is not a pipeline defect. Every figure is reported stratified — prefi
(n=12) and rep-entered (n=67) — and never pooled into a single headline. If the
two strata diverge, that divergence is the most useful result in the report.

**2. Time skew will dominate if unhandled.** The archived batches are ~June 2026;
the soft pulls span 2025-10-15 → 2026-10-08. A pull ten months after the bureau
file *should* differ, because balances move. Mismatch is therefore reported as a
function of `|pull_date − batch_date|`, with the near-in-time subset as the
headline and the full set as an upper bound.

**3. A shuffled-pairing negative control.** Each soft pull is also compared
against a *random other* client's pipeline output. If true-pairing mismatch is
not clearly tighter than shuffled-pairing mismatch, the comparison has no
discriminating power, and the run reports that instead of a number. This follows
[[evidence-must-discriminate-between-hypotheses]]: a measurement that cannot
distinguish the right answer from a wrong one is not evidence.

A second control runs alongside: **frozen vs re-run**. If today's `step05_9`
reproduces June's archived output on the same inputs, the archive is a valid
stand-in and the calculator has not drifted. If it does not, that is a finding.

`flag_for_including = false` rows are **included** in the comparison — the flag
is a downstream business decision about whether to count a debt, not a statement
about what the bureau reported — but their count is reported.

## Deliverables

1. `docs/superpowers/reports/2026-10-08-softpull-vs-calculations-report.md` — the
   verdict: per-field match rates stratified by source and time skew, bias
   direction, named systematic defects, both controls' results, and the n=79 of
   787 coverage stated up front.
2. `softpull_vs_calc_detail.csv` — one row per client × category: user_id,
   source, pull date, batch, soft-pull balance/payment, re-run value, frozen
   value, Δ, Δ%, and flags (plugged, excluded, multi-pull).
3. **A drafted Jira comment inside the report doc — not posted.** Posting
   requires an explicit "post it" from Zaur.

### The unauditability finding, stated regardless of what the numbers say

708 of 787 soft-pull clients cannot be audited at all, because the save
overwrites `financial_status` in place with no `updated_at` and no pre-image.
This is a structural defect, not a data-availability accident, and it will
produce the same dead end every time this question is asked. The report proposes
a concrete fix: snapshot the pipeline figures into a sidecar at step06 upload
time, or write a `FieldProvenance` row (or set an `updated_at`) on soft-pull
save. Either makes the question measurable next quarter instead of
re-litigated.

## Testing

Unit tests with hand-computed fixtures cover the parts that can silently lie:

- the email/phone join, including last-10-digit normalisation and the
  blank-email case;
- category aggregation (multiple rows per category, NULL balance with a non-NULL
  payment, which `SoftPullEntry` explicitly permits);
- the plug detector — both the fires and the does-not-fire branch;
- the threshold logic at the boundary, on both sides, for both the dollar and
  the percentage arm;
- the shuffled-pairing control, seeded so it is reproducible.

Then the four repo-wide static guard modules get an **explicit** run, not just
the tests covering files touched — per
[[repo-wide-static-guards-need-explicit-runs]]. No suite is piped through
`tail`.

## Outcome — what the run actually found, and where this design was wrong

Report: `docs/superpowers/reports/2026-10-08-softpull-vs-calculations-report.md`.
Detail: `softpull_vs_calc_detail.csv` (754 records, 79 clients, 551 scorable,
202 coverage gaps).

The design anticipated one finding (the unauditable 90%). The run surfaced two
larger ones it did not anticipate, and exposed a defect in this design's own
comparison rules:

1. **The design assumed every mapped column carries a figure.** It does not.
   `Auto Loan: All Open Balances`, `Auto Loan: Highest Payment`,
   `Auto Loan: Second Highest Payment`, `Installment Monthly Payment`,
   `Home Equity: (HELOC Only) Balance` and
   `Home Equity: Monthly Payment For All Balances` are empty or zero on **all
   67,533 archived rows**. The first version of this runner scored real
   soft-pull payments against those zeros and reported a **100% auto-payment
   mismatch** — a number that described a missing input, not a wrong
   calculation. Fixed by `pipeline_side.unpopulated_columns`, which detects
   never-populated columns from the data and routes them to a `coverage_gap`
   count that no mismatch rate includes. *Lesson: a field map that type-checks
   is not a field map that measures anything — verify the columns carry values
   before scoring against them.*

2. **The installment plug cannot fire** (`calc/financial_module.py:71`). The
   function coerces each component payment from `None` to `0` for the sum, then
   the plug's guard re-reads the **uncoerced** `parsed_data` value and tests
   `== 0`. With `INSTAL33` absent the value is `None`, and `None == 0` is
   `False`. Measured with the guard as intended, it would fire for **42.8%–69.6%**
   of rows across four batches, with a median **$1,598–$2,000/month** of
   installment payment missing from
   `financial_status.monthly_payment`. Quantified by `plug_guard.py`.

3. **Auto data stopped arriving, and nothing flagged it.** An auto balance is
   present for 69.7% of clients created in 2024 and 62.1% in 2025, but 5.2% in
   2026 — and among 2026 clients, **77.4%** where a rep ran a soft pull against
   **5.1%** where nobody did. The pipeline is no longer supplying auto figures
   at all. The cause could not be confirmed: no pre-2026 raw vendor file was
   retained, so this needs checking against the order spec with the vendor.

The accuracy rates the design was built to produce are in the report, with both
controls passing (the shuffled-pairing control is clearly worse than true
pairing, and today's `step05_9` reproduced June's output exactly). They are
secondary to the three findings above.

### 2026-10-09 — where Finding 2 was wrong: I reasoned outward from the guard

Finding 2 originally claimed the current monthly payment shipped "with no
installment payment in it at all." It did not. A second estimator,
`calculated_install_payment()` (`calc/internal_calculation.py:310`, called from
`calc/financial_module.py:147`), was filling the gap with a 15-year 10% payment
derived from the installment balance — and it tests `any([x == 0, x is None])`,
so it handled the missing input correctly all along. The two mechanisms write
and read the same dict key and are **designed to be mutually exclusive**. The
broken guard did not remove the installment payment; it meant the cruder
fallback always beat the bureau's residual.

The error was entirely avoidable, and the method that produced it is the thing
worth remembering. I traced the guard, proved `None == 0` is `False`, confirmed
the input column was absent, and measured how often the plug *would* fire — all
correct, all verified — and then stated a consequence I had never observed. Every
piece of evidence was about the **guard**; the claim was about the **output**.
Three of those steps felt like escalating rigour, which is exactly what made the
gap invisible: a probe that measures the residual the plug would assign is not a
measurement of what the column contains.

The fix was one diff away the whole time. Re-running the four archived slices
with and without the change and comparing the shipped column took about two
minutes, exposed the competing estimator immediately (every affected row showed
`Installment Estimated Monthly Payment` falling to 0 as the plug value appeared),
and produced the net impact and the savings effect the original report had to
leave open. It also surfaced the three rows where savings *fall* — the single
most floor-relevant fact about the change, and one no amount of further
guard-reading would ever have revealed.

**Rule: when the claim is about an output, the evidence must be that output,
before and after. A causal chain, however well verified, is a hypothesis until
the artifact is diffed.** Cf. [[evidence-must-discriminate-between-hypotheses]]
and [[verify-mapped-columns-carry-values]] — the same failure in a third costume.

Two incidental findings from that diff, both worth their own tickets:
`tests/step05_9/test_golden_vs_legacy.py` is **vacuous** on its crafted fixture
(vendored and legacy both raise, so it asserts only that both blow up), and
`calc/output_formating.py:100` does `int(calculator.number_of_mortgages)` with no
`None` coercion, so a row lacking a mortgage-count column dies there.

## Out of scope

- Re-purchasing bureau data to widen the clean set (costs money, needs a
  decision from George/jane).
- Implementing the snapshot fix. The report proposes it; building it is a
  separate ticket.
- Fixing any defect the run exposes. Findings get named and quantified, not
  patched, so the report stays a measurement rather than a changelog.
  (**Departed from on 2026-10-09**: Finding 2's guard was fixed, because the
  before/after diff was the only way to state the finding correctly — see the
  Outcome section. The fix ships as its own ticket, not under 204.)
