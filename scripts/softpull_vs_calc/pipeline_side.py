"""The clean side: archived pipeline output and a fresh re-run (EXSTNGIMPL-204).

Two independent readings of "our calculations" for the same clients:

  frozen  -- the step05_9_calculated.csv produced in June 2026, before any
             soft-pull save could overwrite anything.
  rerun   -- today's step05_9 executed over the same step05_8_imputed.csv rows.

Comparing the two is the drift control: if they agree, the archive is a valid
stand-in for current behaviour and the calculator has not changed; if they
disagree, that is a finding in its own right.
"""

from __future__ import annotations

import csv
import subprocess
import sys
from pathlib import Path
from typing import Iterable

from . import config
from .roster import email_key, phone_key

csv.field_size_limit(10 ** 7)


def read_csv_rows(path: Path) -> list[dict]:
    """Read a pipeline CSV. utf-8-sig because the vendor files carry a BOM.

    errors='replace' rather than strict: a single undecodable byte in one
    client's lender name must not abort a 25,000-row read, and the fields this
    run compares are numeric.
    """
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        return list(csv.DictReader(handle))


def read_csv_header(path: Path) -> list[str]:
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        return next(csv.reader(handle))


def row_keys(row: dict, email_col: str, phone_col: str) -> tuple[str | None, str | None]:
    return email_key(row.get(email_col)), phone_key(row.get(phone_col))


def select_rows_for_users(
    rows: Iterable[dict],
    wanted_emails: dict[str, int],
    wanted_phones: dict[str, int],
    email_col: str,
    phone_col: str,
) -> dict[int, dict]:
    """Pick the rows belonging to the wanted users -> {user_id: row}.

    A client can appear more than once in a batch (the bureau file is not
    deduped). The FIRST occurrence wins and later ones are ignored, so the
    choice is deterministic rather than whichever row happened to be read last.
    """
    picked: dict[int, dict] = {}
    for row in rows:
        ek, pk = row_keys(row, email_col, phone_col)
        uid = None
        if ek and ek in wanted_emails:
            uid = wanted_emails[ek]
        elif pk and pk in wanted_phones:
            uid = wanted_phones[pk]
        if uid is not None and uid not in picked:
            picked[uid] = row
    return picked


def write_slice(header: list[str], rows: Iterable[dict], out_path: Path) -> int:
    """Write a step05_9 input slice, preserving the input column order exactly.

    Column order is not cosmetic here: step05_9's source loader builds
    index_store from the header and the vendored parser addresses columns by
    name through it, so a reordered or trimmed header changes what the
    calculator reads.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=header, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in header})
            count += 1
    return count


def rerun_step05_9(input_csv: Path, output_csv: Path, error_file: Path) -> list[dict]:
    """Run today's step05_9 over a slice and return its output rows.

    Invoked as a subprocess in the calculations repo rather than imported: the
    pipeline brings its own settings and dependency expectations, and this
    script must not add anything to a repo whose main branch is a production
    deploy.
    """
    cmd = [
        sys.executable,
        "-m",
        "pipeline.step05_9_calculate.run",
        "--input-csv",
        str(input_csv),
        "--output-csv",
        str(output_csv),
        "--error-file",
        str(error_file),
    ]
    done = subprocess.run(cmd, cwd=config.CALC_REPO, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(
            f"step05_9 re-run failed (exit {done.returncode}):\n"
            f"{done.stderr[-4000:]}\n{done.stdout[-2000:]}"
        )
    if not output_csv.exists():
        raise RuntimeError(f"step05_9 re-run produced no output at {output_csv}")
    return read_csv_rows(output_csv)


def to_float(value) -> float | None:
    """Coerce a pipeline cell to a float, or None when it carries no number.

    Pipeline cells arrive as '', '-', 'N/A', '$1,234.00' and bare numbers. None
    means "the pipeline reported nothing here", which is a different fact from
    zero and must stay distinguishable: treating a blank as 0 would silently
    turn a missing figure into a confident claim that the client owes nothing.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text in ("", "-", "--", "N/A", "n/a", "None", "null", "NULL"):
        return None
    text = text.replace("$", "").replace(",", "").replace("%", "")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    try:
        number = float(text)
    except ValueError:
        return None
    return -number if negative else number


def unpopulated_columns(rows: list[dict], columns: Iterable[str]) -> set[str]:
    """Columns the pipeline never fills in this batch: blank or zero on EVERY row.

    This exists because three output columns -- 'Auto Loan: All Open Balances',
    'Auto Loan: Highest Payment' and 'Installment Monthly Payment' -- are empty
    or zero for all 67,533 archived rows, since the vendor file carries no
    auto-trade columns and no INSTAL33. Scoring a real soft-pull figure against
    such a column does not measure accuracy; it measures the absence of an
    input, and reports a 100% "mismatch" that says nothing about the
    calculation.

    Detected from the data rather than hardcoded, so a future batch that DOES
    carry those attributes is scored normally without anyone editing a list.
    Emptiness is judged over the whole batch, not per client: a column that is
    zero for one client but populated for others is a real zero.
    """
    return {c for c, n in population_counts(rows, columns).items() if n == 0}


def population_counts(rows: list[dict], columns: Iterable[str]) -> dict[str, int]:
    """How many rows carry a real (non-blank, non-zero) value in each column.

    Reported alongside the emptiness verdict so "never populated" is a number
    the reader can check, not an assertion -- and so a column that is populated
    for 5 rows out of 67,533 is visibly different from one that is populated for
    none, even though both are useless in practice.
    """
    counts = {c: 0 for c in columns}
    for row in rows:
        for column in counts:
            value = to_float(row.get(column))
            if value is not None and value != 0:
                counts[column] += 1
    return counts


def sum_cols(row: dict, cols: Iterable[str]) -> float | None:
    """Sum several pipeline columns, returning None only if ALL are absent.

    A present-and-blank sibling column must not void a real figure: an auto
    payment total of 'highest 450 + second blank' is 450, not unknown.
    """
    values = [to_float(row.get(c)) for c in cols]
    present = [v for v in values if v is not None]
    return sum(present) if present else None
