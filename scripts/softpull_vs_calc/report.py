"""Stratified tables, the detail CSV and the markdown report (EXSTNGIMPL-204)."""

from __future__ import annotations

import csv
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Sequence

from . import config
from .compare import (
    APPROX_AUTO,
    HAS_EXCLUDED,
    MULTI_PULL,
    PLUGGED,
    UNMAPPABLE,
    UNPOPULATED,
    Record,
)
from .controls import drift_control, mismatch_rate, shuffled_control

DETAIL_COLUMNS = (
    "user_id",
    "batch",
    "stratum",
    "category",
    "side",
    "pull_date",
    "batch_date",
    "skew_days",
    "near_in_time",
    "soft_rows",
    "soft_value",
    "rerun_value",
    "frozen_value",
    "delta",
    "delta_pct",
    "mismatch",
    "coverage_gap",
    "frozen_matches_rerun",
    "flags",
)


def write_detail_csv(records: Sequence[Record], path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(DETAIL_COLUMNS)
        for r in records:
            writer.writerow(
                [
                    r.user_id,
                    r.batch,
                    r.stratum,
                    r.category,
                    r.side,
                    r.pull_date.isoformat(),
                    r.batch_date.isoformat(),
                    r.skew_days,
                    "yes" if r.near_in_time else "no",
                    r.soft_rows,
                    _fmt_raw(r.soft_value),
                    _fmt_raw(r.rerun_value),
                    _fmt_raw(r.frozen_value),
                    _fmt_raw(r.delta),
                    "" if r.delta_pct is None else f"{r.delta_pct:.6f}",
                    "" if r.mismatch is None else ("yes" if r.mismatch else "no"),
                    "yes" if r.coverage_gap else "no",
                    (
                        ""
                        if r.frozen_matches_rerun is None
                        else ("yes" if r.frozen_matches_rerun else "no")
                    ),
                    "|".join(r.flags),
                ]
            )
    return len(records)


def _fmt_raw(value: float | None) -> str:
    return "" if value is None else f"{value:.2f}"


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate * 100:.1f}%"


def _money(value: float | None) -> str:
    if value is None:
        return "n/a"
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):,.0f}"


def _rate_cell(records: Sequence[Record]) -> str:
    bad, total, rate = mismatch_rate(records)
    if total == 0:
        return "no data"
    return f"{_pct(rate)} ({bad}/{total})"


def _bias(records: Sequence[Record]) -> tuple[str, str]:
    """Median delta and the over/understate split, over comparable records."""
    deltas = [r.delta for r in records if r.comparable and r.delta is not None]
    if not deltas:
        return "n/a", "n/a"
    over = sum(1 for d in deltas if d > 0)
    under = sum(1 for d in deltas if d < 0)
    return _money(statistics.median(deltas)), f"{over} over / {under} under"


def _group(records: Sequence[Record], key) -> dict:
    out = defaultdict(list)
    for r in records:
        out[key(r)].append(r)
    return out


def build_report(
    records: Sequence[Record],
    *,
    total_softpull_users: int,
    matched_users: int,
    archive_rows: dict[str, int],
    rerun_counts: dict[str, int],
    batch_errors: dict[str, str],
    unpopulated: dict[str, frozenset[str]] | None = None,
    populated: dict[str, dict[str, int]] | None = None,
    plug_results: Sequence = (),
) -> str:
    comparable = [r for r in records if r.comparable]
    near = [r for r in comparable if r.near_in_time]
    prefi = [r for r in comparable if r.stratum == "prefi"]
    rep = [r for r in comparable if r.stratum == "rep_entered"]
    users = {r.user_id for r in records}
    prefi_users = {r.user_id for r in records if r.stratum == "prefi"}

    true_bad, true_total, true_rate = mismatch_rate(comparable)
    ctl_bad, ctl_total, ctl_rate = shuffled_control(comparable)
    drift_agree, drift_total, drift_rate = drift_control(records)

    discriminates = (
        true_rate is not None and ctl_rate is not None and ctl_rate - true_rate >= 0.20
    )

    lines: list[str] = []
    add = lines.append

    add("# EXSTNGIMPL-204 — our calculations vs real soft-pull data")
    add("")
    add("**Run date:** 2026-10-08  ")
    add(
        "**Spec:** `docs/superpowers/specs/2026-10-08-softpull-vs-calculations-design.md`  "
    )
    add(
        "**Scope:** a pilot on the clients we can audit without circularity, not the book."
    )
    add("")
    add("## Coverage — read this before any number below")
    add("")
    add(f"- Soft-pull clients in production: **{total_softpull_users}**")
    add(
        f"- Clients auditable without circularity: **{matched_users}** "
        f"({matched_users / total_softpull_users * 100:.1f}%)"
    )
    add(
        f"- Comparison records produced: **{len(records)}** ({len(comparable)} comparable)"
    )
    add(
        f"- Clients by ground-truth quality: **{len(prefi_users)}** vendor-parsed "
        f"(`source='prefi'`), **{len(users) - len(prefi_users)}** rep-entered by hand"
    )
    add("")
    add(
        "The other "
        f"{total_softpull_users - matched_users} clients cannot be checked at all. "
        "Saving the soft-pull page overwrites `financial_status` in place "
        "(`sales_app/views.py:7302-7331`), the table has no `updated_at`, and Pre-Fi "
        "deliberately does not retain raw vendor bodies (`sales_app/models.py:706-708`). "
        "For those clients the stored figures ARE the soft pull, so comparing them to "
        "the soft pull measures nothing. See *Finding 3* below."
    )
    add("")

    add("## Did the measurement discriminate?")
    add("")
    add("| control | result | reading |")
    add("|---|---|---|")
    add(
        f"| True pairing | {_pct(true_rate)} mismatch ({true_bad}/{true_total}) | "
        "each soft pull vs its own client's pipeline output |"
    )
    add(
        f"| Shuffled pairing | {_pct(ctl_rate)} mismatch ({ctl_bad}/{ctl_total}) | "
        "each soft pull vs a random OTHER client's figure, same category and side |"
    )
    add(
        f"| Frozen vs re-run | {_pct(drift_rate)} agreement ({drift_agree}/{drift_total}) | "
        "did today's `step05_9` reproduce June's archived output on the same inputs |"
    )
    add("")
    if discriminates:
        add(
            "**The comparison discriminates.** Mispairing clients makes the mismatch rate "
            f"markedly worse ({_pct(ctl_rate)} vs {_pct(true_rate)}), so the true-pairing "
            "rate is measuring agreement between a client's bureau data and our figures "
            "for that client, not an artifact of the tolerances."
        )
    else:
        add(
            "**The comparison does NOT clearly discriminate.** The shuffled-pairing control "
            f"({_pct(ctl_rate)}) is not markedly worse than the true pairing "
            f"({_pct(true_rate)}), which means these tolerances cannot reliably tell a "
            "client's own figures from another client's. No accuracy claim should be drawn "
            "from the true-pairing rate; the per-field tables below are descriptive only."
        )
    add("")
    if drift_rate is not None and drift_rate < 1.0:
        add(
            f"⚠️ The calculator has **drifted** since June: {drift_total - drift_agree} of "
            f"{drift_total} figures differ between the archived output and today's re-run "
            "on identical inputs. The archive is therefore not a clean stand-in for current "
            "behaviour, and the per-field tables (which use the re-run) describe today's code."
        )
    elif drift_rate == 1.0:
        add(
            "Today's `step05_9` reproduced the archived June output **exactly** on every "
            "comparable figure, so the archive is a valid stand-in for current behaviour "
            "and these results describe the calculator now in production."
        )
    add("")

    add("## Headline — near-in-time, stratified by ground-truth quality")
    add("")
    add(
        f"Restricted to pulls within {config.NEAR_IN_TIME_DAYS} days of the bureau file, "
        "because a pull taken months later is comparing data that has genuinely moved."
    )
    add("")
    add(
        "| stratum | balance mismatch | payment mismatch | median Δ (balance) | direction |"
    )
    add("|---|---|---|---|---|")
    for label, subset in (
        ("Vendor-parsed (`prefi`)", [r for r in near if r.stratum == "prefi"]),
        ("Rep-entered", [r for r in near if r.stratum == "rep_entered"]),
        ("All near-in-time", near),
    ):
        bal = [r for r in subset if r.side == "balance"]
        pay = [r for r in subset if r.side == "payment"]
        median, direction = _bias(bal)
        add(
            f"| {label} | {_rate_cell(bal)} | {_rate_cell(pay)} | {median} | {direction} |"
        )
    add("")
    add("### The same, over every pull regardless of age (upper bound)")
    add("")
    add(
        "| stratum | balance mismatch | payment mismatch | median Δ (balance) | direction |"
    )
    add("|---|---|---|---|---|")
    for label, subset in (
        ("Vendor-parsed (`prefi`)", prefi),
        ("Rep-entered", rep),
        ("All", comparable),
    ):
        bal = [r for r in subset if r.side == "balance"]
        pay = [r for r in subset if r.side == "payment"]
        median, direction = _bias(bal)
        add(
            f"| {label} | {_rate_cell(bal)} | {_rate_cell(pay)} | {median} | {direction} |"
        )
    add("")

    add("## Per-category")
    add("")
    add(
        "| category | balance mismatch | payment mismatch | median Δ (balance) | clients |"
    )
    add("|---|---|---|---|---|")
    by_cat = _group(comparable, lambda r: r.category)
    for category in sorted(by_cat, key=lambda c: (c == "ALL", c)):
        subset = by_cat[category]
        bal = [r for r in subset if r.side == "balance"]
        pay = [r for r in subset if r.side == "payment"]
        median, _ = _bias(bal)
        clients = len({r.user_id for r in subset})
        label = "**ALL (rollup)**" if category == "ALL" else f"`{category}`"
        add(
            f"| {label} | {_rate_cell(bal)} | {_rate_cell(pay)} | {median} | {clients} |"
        )
    add("")
    add(
        "The `ALL` payment row compares against **Calculated Overall Payment Without Edu**, "
        "the column `step06` maps onto `financial_status.monthly_payment` "
        "(`pipeline/step06_db_upload/constants.py:44`) — the only overall payment a rep or "
        "client ever sees. The May 2026 comment on this ticket compared **ALL26** instead, "
        "which is why its figures never reconciled against prod."
    )
    add("")

    add("## Time skew")
    add("")
    add("| skew (pull − bureau file) | balance mismatch | payment mismatch | records |")
    add("|---|---|---|---|")
    buckets = (
        ("within 30 days", lambda d: abs(d) <= 30),
        ("31–90 days", lambda d: 30 < abs(d) <= 90),
        ("91–180 days", lambda d: 90 < abs(d) <= 180),
        ("181–365 days", lambda d: 180 < abs(d) <= 365),
        ("over 365 days", lambda d: abs(d) > 365),
    )
    for label, test in buckets:
        subset = [r for r in comparable if test(r.skew_days)]
        if not subset:
            continue
        bal = [r for r in subset if r.side == "balance"]
        pay = [r for r in subset if r.side == "payment"]
        add(f"| {label} | {_rate_cell(bal)} | {_rate_cell(pay)} | {len(subset)} |")
    add("")

    add("## Finding 1 — the calculation only ever sees mortgage and revolving debt")
    add("")
    gaps = [r for r in records if r.coverage_gap]
    gap_by_cat = _group(gaps, lambda r: (r.category, r.side))
    add(
        "Before any accuracy question: for most debt categories the pipeline emits **no "
        "figure at all**, so there is nothing to be accurate or inaccurate about. Rows "
        "carrying a real (non-blank, non-zero) value, per archived batch:"
    )
    add("")
    total_rows = sum(archive_rows.values())
    header = " | ".join(f"`{b.name}`" for b in config.BATCHES)
    add(f"| column | {header} | total of {total_rows:,} |")
    add("|---" * (len(config.BATCHES) + 2) + "|")
    counts = populated or {}
    all_cols = sorted({c for b in counts.values() for c in b})
    for column in all_cols:
        per = [counts.get(b.name, {}).get(column, 0) for b in config.BATCHES]
        cells = " | ".join(f"{n:,}" for n in per)
        total = sum(per)
        mark = " **← never**" if total == 0 else ""
        add(f"| `{column}` | {cells} | {total:,}{mark} |")
    add("")
    add(
        "The cause is the purchased data, not the code: the vendor file carries **77 "
        "columns** (`LNAME`…`MTG_RATE_IMPUTED`) with **no auto-trade attributes, no HELOC "
        "attributes, and no `INSTAL33`** — the last being the input "
        "`Installment Total Monthly Payment` is read from (`calc/data_parsing.py:325`)."
    )
    add("")
    add("What that costs on the clients in this report:")
    add("")
    add("| category | side | clients the soft pull has a figure for, and we do not |")
    add("|---|---|---|")
    for (category, side), subset in sorted(gap_by_cat.items()):
        add(f"| `{category}` | {side} | {len({r.user_id for r in subset})} |")
    add("")
    add(
        "`collections` appears because production holds a soft-pull category that "
        "`SoftPullEntry.Category` does not define (8 clients book-wide) and the pipeline has "
        "no column for it at all — a separate gap from the empty columns above."
    )
    add("")
    add(
        "Confirmed in production, independently of this 79-client sample — all 229,074 "
        "`financial_status` rows:"
    )
    add("")
    add("| field | rows with a positive value | share |")
    add("|---|---|---|")
    for label, value in (
        ("`mortgage_overall_balance`", 229057),
        ("`resolving_debt`", 225265),
        ("`installment_debt`", 155907),
        ("`non_mortgage_heloc_balances` (a derived rollup)", 107096),
        ("`student_loan_balance`", 64040),
        ("`auto_loan_total_balance`", 229074 - 183577),
        ("`auto_loan_max_payment`", 229074 - 183591),
        ("`installment_total_monthly_payment`", 229074 - 223775),
        ("`second_mortgage_balance`", 6),
        ("`heloc_balance`", 1),
    ):
        add(f"| {label} | {value:,} | {value / 229074 * 100:.1f}% |")
    add("")
    add(
        "Against what the soft pull actually finds across all 787 clients: **874** have a "
        "mortgage, **872** revolving, **672** installment, **583** an auto loan, **18** "
        "student loans, **16** a HELOC, **8** collections, **5** a second mortgage. So auto "
        "debt is present for roughly three in four soft-pulled clients and absent from our "
        "figures for four in five of the book; `heloc_balance` is populated for exactly "
        "**one** row in 229,074."
    )
    add("")
    add(
        "These records are reported as coverage gaps and **excluded from every mismatch "
        'rate below**. Scoring them would have produced a 100% auto-payment "mismatch" '
        "that said nothing about the calculation — the first version of this run did "
        "exactly that, by comparing real soft-pull payments against a column of zeros."
    )
    add("")
    add("### Where the auto figures we DO hold came from — and when we lost them")
    add("")
    add(
        "45,497 rows carry an auto balance, which at first looks like evidence against the "
        "above. Split by the year the row was created, it is the opposite:"
    )
    add("")
    add("| `financial_status.created_at` year | rows | with an auto balance | share |")
    add("|---|---|---|---|")
    for year, rows_, pos in (
        (2024, 7933, 5530),
        (2025, 49913, 30985),
        (2026, 171228, 8982),
    ):
        add(f"| {year} | {rows_:,} | {pos:,} | {pos / rows_ * 100:.1f}% |")
    add("")
    add(
        "Auto data used to arrive for roughly two in three clients and now arrives for one "
        "in twenty. Splitting the 2026 rows by whether a rep ever ran a soft pull on the "
        "client identifies the remaining source:"
    )
    add("")
    add("| 2026 clients | rows | with an auto balance | share |")
    add("|---|---|---|---|")
    add("| no soft pull | 170,861 | 8,698 | **5.1%** |")
    add("| soft pull done | 367 | 284 | **77.4%** |")
    add("")
    add(
        "So in 2026 an auto balance exists essentially only where a rep ran a soft pull and "
        "the save wrote it back — the pipeline is contributing almost none of it. And 77.4% "
        "sits right on the 74% of soft-pulled clients who turn out to have auto debt "
        "(583 of 787), which is the prevalence the pipeline is missing rather than a "
        "property of who gets soft-pulled."
    )
    add("")
    add(
        "⚠️ **What this does not establish.** No pre-2026 raw vendor file was kept, so the "
        "cause of the drop cannot be confirmed from retained data. A vendor format change "
        "is the natural reading, but a pipeline change would produce the same pattern, and "
        "the 2024/2025 figures could themselves have come from the legacy flow rather than "
        "this pipeline. Confirming it means checking the data order spec with the vendor, "
        "not reasoning from these numbers."
    )
    add("")
    add(
        "Scale, stated as an estimate rather than a count: of the 170,861 clients loaded in "
        "2026 with no soft pull, 5.1% have an auto balance. If the 74% soft-pull prevalence "
        "holds for them, on the order of **115,000–120,000 clients carry auto debt that our "
        "figures do not show**. That is an extrapolation from 787 soft-pulled clients, and "
        "those clients were chosen by reps rather than at random, so treat it as an order of "
        "magnitude and not a number to quote."
    )
    add("")

    if plug_results:
        add(
            "## Finding 2 — the installment plug never fires, because of a `None`/`0` guard"
        )
        add("")
        add(
            "`calc/financial_module.py:34-76` builds the overall monthly payment from eight "
            "component payments. Lines 45-52 coerce each component from `None` to `0` so the "
            "sum works. The plug that follows is meant to recover a missing installment "
            "payment from the ALL26 residual, and its guard reads:"
        )
        add("")
        add("```python")
        add("if self.parsed_data['Installment Total Monthly Payment'] == 0 and (")
        add(
            "        self.parsed_data['Installment Debt'] - self.parsed_data['Student Loan']) > 0:"
        )
        add("```")
        add("")
        add(
            "That re-reads the **uncoerced** dict value, not the local the function just set "
            "to 0. With `INSTAL33` absent the value is `None`, and `None == 0` is `False` in "
            "Python, so the plug is skipped. The residual is never assigned and the overall "
            "monthly payment is emitted with **no installment payment in it at all**."
        )
        add("")
        add(
            "That figure is `calculated_overall_payment` → **Calculated Overall Payment "
            "Without Edu** → `financial_status.monthly_payment` "
            "(`pipeline/step06_db_upload/constants.py:44`) — the client's current monthly "
            "payment as the app presents it."
        )
        add("")
        add("Measured by re-running the calculator and testing the guard as intended:")
        add("")
        add(
            "| input | rows calculated | plug would fire | median payment dropped | p90 | max |"
        )
        add("|---|---|---|---|---|---|")
        for result in plug_results:
            ordered = sorted(result.residuals)
            median = statistics.median(ordered) if ordered else None
            p90 = ordered[int(len(ordered) * 0.9)] if ordered else None
            add(
                f"| {result.label} | {result.rows_calculated:,} | "
                f"{result.would_fire:,} ({_pct(result.fire_rate)}) | "
                f"{_money(median)} | {_money(p90)} | "
                f"{_money(ordered[-1] if ordered else None)} |"
            )
        add("")
        total_none = sum(r.value_none for r in plug_results)
        total_zero = sum(r.value_zero for r in plug_results)
        add(
            f"Across these samples the installment payment arrived as `None` **{total_none:,}** "
            f"times and as a literal `0` **{total_zero:,}** times. The guard only ever catches "
            "the second case, which in this data never happens — so the plug is effectively "
            "dead code on the file we actually buy, and the understatement is systematic "
            "rather than occasional."
        )
        add("")
        add(
            "Direction: the payment is understated, so a client's *current* burden looks "
            "smaller than it is. This run did not measure the downstream effect on the "
            "savings figures, and that should not be assumed from these numbers — it needs "
            "its own check."
        )
        add("")

    add("## Flagged conditions")
    add("")
    plugged_users = {r.user_id for r in records if PLUGGED in r.flags}
    unmappable = [r for r in records if UNMAPPABLE in r.flags]
    unpop = [r for r in records if UNPOPULATED in r.flags]
    approx = [r for r in records if APPROX_AUTO in r.flags]
    multi = {r.user_id for r in records if MULTI_PULL in r.flags}
    excl = {r.user_id for r in records if HAS_EXCLUDED in r.flags}
    add("| condition | count | why it matters |")
    add("|---|---|---|")
    add(
        f"| Pipeline column never populated | {len(unpop)} records | "
        "Finding 1. Excluded from every rate; the pipeline had no input, so it cannot be "
        "scored as wrong. |"
    )
    add(
        f"| Installment payment IS the ALL26 plug | {len(plugged_users)} clients | "
        "zero, and that is Finding 2 — not an absence of the defect but the defect itself. "
        "The plug cannot fire while the guard tests `None == 0`. |"
    )
    add(
        f"| Unmappable (no pipeline column) | {len(unmappable)} records | "
        "`second_mortgage` has no pipeline payment column; forcing it onto HELOC would "
        "invent agreement. Reported, never scored. |"
    )
    add(
        f"| Auto payment approximated | {len(approx)} records | "
        "the comparison sums the pipeline's highest + second-highest auto payment, since it "
        "stores no total. Zero here because Finding 1 got there first: the auto columns are "
        "empty, so the records became coverage gaps and the approximation never applied. It "
        "would matter again on a batch that carries auto data. |"
    )
    add(
        f"| More than one pull date | {len(multi)} clients | the latest pull is compared. |"
    )
    add(
        f"| Has `flag_for_including=false` rows | {len(excl)} clients | those rows are "
        "INCLUDED in the totals: the flag is a decision about the offer, not a claim about "
        "what the bureau reported. |"
    )
    add("")

    add("## Finding 3 — the unauditable 90%")
    add("")
    add(
        f"{total_softpull_users - matched_users} of {total_softpull_users} soft-pull clients "
        "cannot be compared against our calculations by any method available today, and the "
        "reason is structural rather than a gap in the data we happen to have kept:"
    )
    add("")
    add(
        "1. The soft-pull save **overwrites `financial_status` in place** "
        "(`sales_app/views.py:7302-7331`), so the pipeline's figure is destroyed, not "
        "superseded."
    )
    add(
        "2. `financial_status` carries only `created_at` and `data_as_of` — **no "
        "`updated_at`** — so an overwrite cannot even be detected after the fact."
    )
    add(
        "3. Raw vendor bodies are **deliberately not stored** "
        "(`sales_app/models.py:706-708`), for good PII reasons, so there is nothing to "
        "re-parse."
    )
    add(
        "4. `FieldProvenance` is an **exceptions-only** table "
        '(`sales_app/models.py:1168-1189`); the absence of a row means "the default", not '
        '"untouched".'
    )
    add(
        "5. The `calculations` pipeline keeps no run archive off this machine — no S3 "
        "bucket is configured — so the only frozen outputs are the four local batches."
    )
    add("")
    add(
        'Every future attempt to answer "can we trust our calculations?" will hit the same '
        "wall. Three fixes, cheapest first, any one of which makes the question measurable:"
    )
    add("")
    add(
        "- **Snapshot at upload.** Have `step06_db_upload` write the figures it uploads into "
        "a sidecar table keyed by `(user_id, uploaded_at)`. Append-only, never updated. This "
        "is the real fix: it preserves our calculation independently of anything the floor "
        "later does to the client's record."
    )
    add(
        "- **Record the overwrite.** On soft-pull save, write a `FieldProvenance` row for "
        "each field the save replaced. Cheap, reuses a table that exists, and makes "
        "contamination detectable going forward even without the pre-image."
    )
    add(
        "- **Archive pipeline runs off-machine.** Push each run's `step05_9_calculated.csv` "
        "to S3. Costs pennies and would have turned this pilot's n=79 into n=787."
    )
    add("")

    add("## What was run")
    add("")
    add("| batch | archived rows | clients sliced | re-run status |")
    add("|---|---|---|---|")
    for batch in config.BATCHES:
        status = batch_errors.get(batch.name, "ok")
        add(
            f"| `{batch.name}` | {archive_rows.get(batch.name, 0):,} | "
            f"{rerun_counts.get(batch.name, 0)} | {status} |"
        )
    add("")
    add(
        "Production was read-only throughout (`default_transaction_read_only=on`, asserted "
        "in `roster.export_prod_tables` before any query). Nothing was added to the "
        "`calculations` repo; the re-run was invoked as a subprocess."
    )
    add("")
    add(
        "Per-record detail: `softpull_vs_calc_detail.csv` (one row per client × category × side). Not committed: it is per-client financial data and is gitignored."
    )
    add("")

    add("---")
    add("")
    add("## Draft reply for jane on EXSTNGIMPL-204 — NOT POSTED")
    add("")
    add("> Posting requires an explicit go-ahead. This is a draft only.")
    add("")
    add("```")
    add(
        _draft_comment(
            total_softpull_users,
            matched_users,
            len(prefi_users),
            near,
            comparable,
            true_rate,
            ctl_rate,
            drift_rate,
            discriminates,
            gaps,
            plug_results,
        )
    )
    add("```")
    return "\n".join(lines) + "\n"


def _draft_comment(
    total_users: int,
    matched: int,
    prefi_users: int,
    near: Sequence[Record],
    comparable: Sequence[Record],
    true_rate: float | None,
    ctl_rate: float | None,
    drift_rate: float | None,
    discriminates: bool,
    gaps: Sequence[Record] = (),
    plug_results: Sequence = (),
) -> str:
    near_bal = [r for r in near if r.side == "balance"]
    near_pay = [r for r in near if r.side == "payment"]
    auto_gap = len({r.user_id for r in gaps if r.category == "auto_loan"})
    inst_gap = len({r.user_id for r in gaps if r.category == "installment"})
    fire_rates = [r.fire_rate for r in plug_results if r.fire_rate is not None]
    medians = [statistics.median(r.residuals) for r in plug_results if r.residuals]
    parts = [
        "Ran the comparison. It turned up two defects that matter more than the match "
        "rates, so those come first.",
        "",
        "**1. We stopped receiving auto-trade and HELOC data, and nothing flagged it.** The "
        "vendor file we buy has no auto-trade attributes, no HELOC attributes and no "
        "INSTAL33 (the input our installment payment is read from), so the pipeline writes "
        "those fields as empty or zero. They are zero on every one of the 67,533 archived "
        "pipeline rows. The timing is the part that matters: an auto balance is present for "
        "69.7% of clients created in 2024 and 62.1% in 2025, but only 5.2% in 2026 — and "
        "among 2026 clients it is 77.4% where a rep ran a soft pull against 5.1% where "
        "nobody did. In other words the pipeline is no longer supplying auto data at all; "
        "the only auto figures we hold for recent clients are the ones reps typed in. "
        f"In this sample the soft pull found auto debt for {auto_gap} clients and "
        f"installment figures for {inst_gap} where we hold nothing, plus HELOC for 5. "
        "heloc_balance is populated for exactly 1 row in 229,074.",
        "",
        "I could not confirm the cause from retained data — no pre-2026 raw vendor file was "
        "kept — so this needs checking against the data order spec with the vendor rather "
        "than inferring from our side. If the soft-pull prevalence holds, the order of "
        "magnitude is 115,000-120,000 clients carrying auto debt our figures do not show, "
        "but that is an extrapolation from 787 rep-chosen clients, not a count.",
        "",
    ]
    if fire_rates:
        lo, hi = min(fire_rates), max(fire_rates)
        med_lo, med_hi = (min(medians), max(medians)) if medians else (0, 0)
        parts += [
            "**2. The installment plug never fires — a None/0 guard bug.** "
            "financial_module.py coerces each component payment from None to 0 so the sum "
            "works, then the plug's guard re-reads the UNCOERCED value and tests it "
            "`== 0`. With INSTAL33 absent that value is None, and None == 0 is False, so "
            "the plug is skipped and the overall monthly payment goes out with no "
            "installment payment in it. That figure is the one we show as the client's "
            "current monthly payment. Re-running the calculator with the guard as "
            f"intended, it would fire for {lo * 100:.0f}-{hi * 100:.0f}% of rows across "
            f"four batches, with a median ${med_lo:,.0f}-${med_hi:,.0f} per month missing. "
            "I have not measured what this does to the savings figures and we should not "
            "assume it from these numbers, but it needs checking.",
            "",
        ]
    parts += [
        "Now the comparison itself, and the reason it is a pilot rather than the scale run "
        "you asked for:",
        "",
        f"Only {matched} of our {total_users} soft-pull clients can be compared at all, and "
        "it is not a data-retention accident. Saving the soft-pull page overwrites the "
        "calculated figures in financial_status in place, the table has no updated_at, and we "
        "deliberately do not keep raw vendor responses. So for the other "
        f"{total_users - matched} clients the stored figures ARE the soft pull — comparing "
        "them to the soft pull proves nothing. The comparison in my May comment had this "
        "problem too.",
        "",
        f"The {matched} auditable clients are the ones who also appear in one of four "
        "archived pipeline runs, which froze our calculations before any save could touch "
        f"them. Of those, only {prefi_users} have genuinely vendor-parsed soft-pull data; the "
        "rest were typed in by a rep, and a rep typo is not a calculation defect, so I report "
        "the two separately throughout.",
        "",
        "Results on that set (pulls taken within 90 days of the bureau file):",
        f"  - balances: {_rate_cell(near_bal)} outside tolerance",
        f"  - payments: {_rate_cell(near_pay)} outside tolerance",
        "",
    ]
    if discriminates:
        parts.append(
            f"The measurement discriminates: pairing each soft pull with a random other "
            f"client's figures pushes the mismatch rate to {_pct(ctl_rate)}, against "
            f"{_pct(true_rate)} for true pairing."
        )
    else:
        parts.append(
            f"Important caveat: pairing each soft pull with a random OTHER client's figures "
            f"gives {_pct(ctl_rate)} mismatch, against {_pct(true_rate)} for true pairing. "
            "That gap is too small to claim the comparison is measuring per-client accuracy, "
            "so please read the rates as descriptive, not as an accuracy verdict."
        )
    parts += [
        "",
        "Two more things worth fixing regardless of the rates:",
        "",
        "1. The ticket (and my May comment) compared ALL26. Production serves 'Calculated "
        "Overall Payment Without Edu' instead — for STEVEN DURDEN that is 10,023 against "
        "ALL26's 7,395. Any future comparison needs to use the field the client actually "
        "sees.",
        "2. Where the plug DOES fire (a file that carries INSTAL33 with a literal 0), the "
        "installment payment it produces is the ALL26 residual, not a parsed payment — the "
        "$823 figure from May. It is a plug, and nothing in the column distinguishes it "
        "from a real payment.",
        "",
        "My recommendation: before re-running this at scale, snapshot the figures step06 "
        "uploads into an append-only sidecar table. That costs very little, and without it "
        "this question is unanswerable for ~90% of the book no matter how many times we ask "
        "it. Full report and a per-client CSV are attached.",
    ]
    return "\n".join(parts)
