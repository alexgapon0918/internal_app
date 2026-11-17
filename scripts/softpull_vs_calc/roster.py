"""Prod export and the soft-pull/archive join (EXSTNGIMPL-204).

Prod is touched read-only and only through psql: no ORM, no signals, no chance
of a stray write. The session guard is asserted in code rather than trusted --
export_prod_tables() refuses to proceed unless the server reports
default_transaction_read_only=on.
"""

from __future__ import annotations

import csv
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Sequence

csv.field_size_limit(10 ** 7)

ENTRIES_SQL = """
SELECT id, user_id, category, balance_amount, payment_amount, lender,
       subcategory, credit_limit, account_mask, source, flag_for_including,
       created_at
  FROM soft_pull_entries
 ORDER BY user_id, category, id
"""

ROSTER_SQL = """
SELECT s.user_id,
       lower(trim(coalesce(u.email, ''))) AS email,
       regexp_replace(coalesce(u.phone_number, ''), '[^0-9]', '', 'g') AS phone
  FROM soft_pull_entries s
  JOIN users u ON u.user_id = s.user_id
 GROUP BY s.user_id, u.email, u.phone_number
 ORDER BY s.user_id
"""

FINANCIAL_SQL = """
SELECT financial_status_id, user_id, created_at, data_as_of, all_balances,
       monthly_payment, mortgage_overall_balance, mortgage_monthly_payment,
       second_mortgage_balance, second_mortgage_monthly_payment, resolving_debt,
       resolving_debt_monthly_payment, installment_debt,
       installment_debt_wo_student_loan, installment_total_monthly_payment,
       auto_loan_total_balance, auto_loan_max_payment, auto_loan_max_payment_2,
       student_loan_balance, student_loan_payment
  FROM financial_status
 WHERE user_id IN (SELECT DISTINCT user_id FROM soft_pull_entries)
 ORDER BY user_id, financial_status_id
"""


def digits(value: str | None) -> str:
    """Strip to digits. Returns '' for None/blank."""
    return re.sub(r"\D", "", value or "")


def phone_key(value: str | None) -> str | None:
    """Last 10 digits of a phone, or None if there aren't 10.

    Prod stores phones in several shapes and the bureau files add a leading 1
    inconsistently, so the last 10 digits are the only stable key. Fewer than 10
    digits is not a weak key, it is no key -- returning None keeps such a row
    out of the index rather than letting short strings collide.
    """
    d = digits(value)
    return d[-10:] if len(d) >= 10 else None


def email_key(value: str | None) -> str | None:
    """Lower-cased, trimmed email, or None if blank."""
    e = (value or "").strip().lower()
    return e or None


def _env(dotenv: Path) -> dict[str, str]:
    env = dict(os.environ)
    text = dotenv.read_text(encoding="utf-8", errors="replace")
    for key in ("DB_PASSWORD", "DB_HOST"):
        match = re.search(rf"^{key}=(.*)$", text, re.MULTILINE)
        if not match:
            raise RuntimeError(f"{key} not found in {dotenv}")
        env["PGPASSWORD" if key == "DB_PASSWORD" else "PGHOST"] = match.group(1).strip()
    env["PGOPTIONS"] = "-c default_transaction_read_only=on"
    return env


def _psql(env: dict[str, str], args: Sequence[str]) -> str:
    cmd = ["psql", "-h", env["PGHOST"], "-U", "postgres", "-d", "goodloan", "-p", "5432", *args]
    done = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"psql failed: {done.stderr.strip()}")
    return done.stdout


def export_prod_tables(dotenv: Path, out_dir: Path) -> dict[str, Path]:
    """Export the three prod tables this run needs. Read-only, asserted.

    Returns {name: csv path}. Raises if the server is not in read-only mode, so
    a misconfigured session fails loudly instead of running writable queries
    against the live company database.
    """
    env = _env(dotenv)
    mode = _psql(env, ["-At", "-c", "SELECT current_setting('default_transaction_read_only')"]).strip()
    if mode != "on":
        raise RuntimeError(
            f"refusing to query prod: default_transaction_read_only={mode!r}, expected 'on'"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, sql in (
        ("softpull_entries", ENTRIES_SQL),
        ("roster", ROSTER_SQL),
        ("financial_status", FINANCIAL_SQL),
    ):
        path = out_dir / f"{name}.csv"
        one_line = " ".join(sql.split())
        _psql(env, ["-c", rf"\copy ({one_line}) TO '{path.as_posix()}' CSV HEADER"])
        paths[name] = path
    return paths


@dataclass
class SoftPullUser:
    """One soft-pull client: join keys, pull dates, and the entry rows."""

    user_id: int
    email: str | None
    phone: str | None
    entries: list[dict] = field(default_factory=list)

    @property
    def pull_dates(self) -> list[date]:
        return sorted({e["created_at"] for e in self.entries})

    @property
    def first_pull(self) -> date:
        return self.pull_dates[0]

    @property
    def last_pull(self) -> date:
        return self.pull_dates[-1]

    @property
    def is_prefi(self) -> bool:
        """True if ANY entry came from a genuine vendor parse.

        Deliberately any-not-all: a client with one vendor-parsed account is not
        a pure hand-entered record, and pooling them would hide the distinction
        the report exists to draw.
        """
        return any((e.get("source") or "") == "prefi" for e in self.entries)

    @property
    def stratum(self) -> str:
        return "prefi" if self.is_prefi else "rep_entered"

    @property
    def excluded_rows(self) -> int:
        return sum(1 for e in self.entries if e.get("flag_for_including") is False)


def _parse_date(value: str) -> date:
    text = (value or "").strip()
    if not text:
        raise ValueError("empty date")
    return datetime.fromisoformat(text.replace(" ", "T").split("+")[0]).date()


def _to_float(value: str | None) -> float | None:
    text = (value or "").strip()
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def load_soft_pull_users(entries_csv: Path, roster_csv: Path) -> dict[int, SoftPullUser]:
    """Build {user_id: SoftPullUser} from the two prod exports."""
    users: dict[int, SoftPullUser] = {}
    with roster_csv.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            uid = int(row["user_id"])
            users[uid] = SoftPullUser(uid, email_key(row["email"]), phone_key(row["phone"]))
    with entries_csv.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            uid = int(row["user_id"])
            if uid not in users:
                continue
            flag = row.get("flag_for_including", "")
            users[uid].entries.append(
                {
                    "id": int(row["id"]),
                    "category": row["category"],
                    "balance_amount": _to_float(row.get("balance_amount")),
                    "payment_amount": _to_float(row.get("payment_amount")),
                    "source": (row.get("source") or "").strip() or None,
                    "flag_for_including": flag.strip().lower() in ("t", "true", "1"),
                    "created_at": _parse_date(row["created_at"]),
                }
            )
    return {uid: u for uid, u in users.items() if u.entries}


def build_archive_index(
    rows_by_batch: dict[str, Iterable[dict]], email_col: str, phone_col: str
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Index archived pipeline rows by email and by phone -> set of batch names."""
    by_email: dict[str, set[str]] = {}
    by_phone: dict[str, set[str]] = {}
    for batch_name, rows in rows_by_batch.items():
        for row in rows:
            ek = email_key(row.get(email_col))
            pk = phone_key(row.get(phone_col))
            if ek:
                by_email.setdefault(ek, set()).add(batch_name)
            if pk:
                by_phone.setdefault(pk, set()).add(batch_name)
    return by_email, by_phone


def match_users(
    users: dict[int, SoftPullUser],
    by_email: dict[str, set[str]],
    by_phone: dict[str, set[str]],
) -> dict[int, list[str]]:
    """{user_id: [batch names]} for users present in at least one archived run.

    Email and phone are both tried and the results unioned: 53 of the 79 matches
    carry a usable email and 78 a usable phone, so either key alone loses
    clients.
    """
    matched: dict[int, list[str]] = {}
    for uid, user in users.items():
        hits: set[str] = set()
        if user.email:
            hits |= by_email.get(user.email, set())
        if user.phone:
            hits |= by_phone.get(user.phone, set())
        if hits:
            matched[uid] = sorted(hits)
    return matched
