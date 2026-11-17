#!/usr/bin/env python3
"""Block client data from being committed (ISA-16).

pre-commit passes the staged file names. A file fails when:

* it is a spreadsheet export (.xlsx, .xls, .numbers, .parquet), which this repo
  never needs to carry; or
* it is a CSV/TSV whose header names a column that identifies a person
  (user_id, name, phone, email, address, birth date, SSN, credit score,
  portal username or password, ...).

The second rule is what would have stopped
docs/superpowers/reports/softpull_vs_calc_detail.csv: 754 rows of soft-pull
balances keyed by user_id.

A genuinely safe file goes in ALLOWED below, with the reason, in the same
commit, so a reviewer sees the decision.

Standard library only, so it runs anywhere pre-commit runs.
"""

import csv
import re
import sys
from pathlib import Path

ALLOWED = {
    # Three example user_ids, no other data: the documented sample input for
    # the --user_ids_csv / --input-csv management commands.
    "sample_user_ids.csv",
}

BLOCKED_SUFFIXES = {".xlsx", ".xls", ".numbers", ".parquet"}
TABULAR_SUFFIXES = {".csv", ".tsv"}

# Header cells that identify a person or carry a credential. Compared after
# lowercasing and collapsing spaces and dashes to underscores.
PII_COLUMNS = {
    "user_id",
    "userid",
    "client_id",
    "borrower_id",
    "primary_user_id",
    "first_name",
    "last_name",
    "middle_name",
    "full_name",
    "name",
    "firstname",
    "lastname",
    "fullname",
    "email",
    "email_address",
    "phone",
    "phone_number",
    "phonenumber",
    "mobile",
    "cell",
    "address",
    "street",
    "street_address",
    "full_address",
    "address1",
    "birth_date",
    "birthdate",
    "dob",
    "date_of_birth",
    "ssn",
    "social_security_number",
    "fico",
    "credit_score",
    "username",
    "cognito_username",
    "username_database",
    "password",
    "password_database",
}


def _normalise(cell):
    return re.sub(r"[\s\-]+", "_", cell.strip().strip('"').lower())


def problems(path):
    p = Path(path)
    if p.as_posix() in ALLOWED:
        return []
    suffix = p.suffix.lower()
    if suffix in BLOCKED_SUFFIXES:
        return [f"{path}: spreadsheet exports are not committed to this repo"]
    if suffix not in TABULAR_SUFFIXES or not p.is_file():
        return []
    with p.open(newline="", encoding="utf-8", errors="replace") as f:
        first = f.readline()
    if not first:
        return []
    delimiter = "\t" if suffix == ".tsv" else ","
    header = next(csv.reader([first], delimiter=delimiter), [])
    hits = sorted({_normalise(c) for c in header} & PII_COLUMNS)
    if hits:
        return [f"{path}: header has client-identifying column(s) {', '.join(hits)}"]
    return []


def main(argv):
    found = [msg for path in argv for msg in problems(path)]
    for msg in found:
        print(msg)
    if found:
        print(
            "\nClient data does not belong in git. Keep the file local (it is "
            "probably gitignored already), or if it is genuinely safe add it to "
            "ALLOWED in scripts/precommit/check_pii_files.py with the reason."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
