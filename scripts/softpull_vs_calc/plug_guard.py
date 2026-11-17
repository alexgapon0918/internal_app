"""Quantify the installment-plug guard defect (EXSTNGIMPL-204).

`calc/financial_module.py:34-76` computes the overall monthly payment. It reads
eight component payments, then coerces each one from None to 0 so the sum works
(lines 45-52). The installment plug that follows is meant to recover a missing
installment payment from the ALL26 residual, and its guard is:

    if self.parsed_data['Installment Total Monthly Payment'] == 0 and ...

That re-reads the UNCOERCED dict value, not the local that was just coerced. The
field is sourced from input column INSTAL33 (`calc/data_parsing.py:325`), which
the vendor file does not contain, so the value is **None** -- and `None == 0` is
False. The plug is skipped, the residual is never assigned, and the overall
monthly payment is emitted without any installment payment in it.

This module measures the consequence: how often the plug WOULD fire if the guard
tested the coerced value, and how much monthly payment is dropped because it
does not.

Run::

    python -m scripts.softpull_vs_calc.plug_guard <step05_8_imputed.csv> [--limit N]
"""

from __future__ import annotations

import argparse
import statistics
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass
class PlugGuardResult:
    label: str
    path: str
    rows_read: int
    rows_calculated: int
    value_none: int
    value_zero: int
    value_real: int
    would_fire: int
    residuals: list[float]
    instal33_present: bool

    @property
    def fire_rate(self) -> float | None:
        return self.would_fire / self.rows_calculated if self.rows_calculated else None

    def summary(self) -> str:
        lines = [
            f"{self.label}: {self.rows_read} rows read, {self.rows_calculated} calculated",
            f"  INSTAL33 in input           : {self.instal33_present}",
            f"  installment payment is None : {self.value_none}",
            f"  installment payment is 0    : {self.value_zero}  (the only case the guard catches)",
            f"  installment payment is real : {self.value_real}",
        ]
        if self.fire_rate is not None:
            lines.append(
                f"  plug would fire if fixed    : {self.would_fire} "
                f"({self.fire_rate * 100:.1f}%)"
            )
        if self.residuals:
            ordered = sorted(self.residuals)
            p90 = ordered[int(len(ordered) * 0.9)]
            lines += [
                f"  monthly payment dropped     : median ${statistics.median(ordered):,.0f}"
                f"  mean ${statistics.fmean(ordered):,.0f}"
                f"  p90 ${p90:,.0f}  max ${ordered[-1]:,.0f}",
            ]
        return "\n".join(lines)


def probe(input_csv: Path, limit: int | None = None, label: str | None = None) -> PlugGuardResult:
    """Run the vendored calculator over an input slice and measure the guard.

    The pipeline is imported here rather than at module scope: it pulls in
    pandas/numpy and emits binary-incompatibility warnings on this machine, and
    the rest of this package must stay importable without it.
    """
    warnings.filterwarnings("ignore")
    sys.path.insert(0, str(config.CALC_REPO))
    from pipeline.step05_9_calculate.calc.data_parsing import parse_the_data
    from pipeline.step05_9_calculate.calc.financial_module import FinancialCalculator
    from pipeline.step05_9_calculate.source import load_rows

    _header, index_store, rows = load_rows(input_csv)
    if limit:
        rows = rows[:limit]

    result = PlugGuardResult(
        label=label or Path(input_csv).stem,
        path=str(input_csv),
        rows_read=len(rows),
        rows_calculated=0,
        value_none=0,
        value_zero=0,
        value_real=0,
        would_fire=0,
        residuals=[],
        instal33_present="INSTAL33" in index_store,
    )

    for row in rows:
        try:
            parsed = parse_the_data(index_store, row)
            calculator = FinancialCalculator(parsed)
            calculator.perform_all_calculations()
        except Exception:
            # Same skip-and-log contract the pipeline itself uses for a bad row.
            continue
        result.rows_calculated += 1

        raw = parsed.get("Installment Total Monthly Payment")
        if raw is None:
            result.value_none += 1
        elif raw == 0:
            result.value_zero += 1
        else:
            result.value_real += 1

        all26 = parsed.get("Original Monthly Payment") or 0
        installment_debt = parsed.get("Installment Debt") or 0
        student = parsed.get("Student Loan") or 0
        overall = calculator.calculated_overall_payment

        # The guard as INTENDED: no installment payment known (None OR 0),
        # non-student installment debt present, and ALL26 above the components.
        no_payment_known = raw is None or raw == 0
        if no_payment_known and (installment_debt - student) > 0 and all26 > overall:
            result.would_fire += 1
            result.residuals.append(all26 - overall)

    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Measure the installment-plug guard defect")
    parser.add_argument("input_csv", help="A step05_8_imputed.csv (or a slice of one).")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args(argv)
    print(probe(Path(args.input_csv), args.limit).summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
