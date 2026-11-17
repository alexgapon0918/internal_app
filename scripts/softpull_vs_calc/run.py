"""Orchestrate the EXSTNGIMPL-204 comparison run.

    python -m scripts.softpull_vs_calc.run [--reuse-export] [--out-dir DIR]

Read-only against production. Writes a slice and a re-run output under the
calculations repo's gitignored data/ directory, and the report plus detail CSV
under --out-dir.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config, plug_guard
from .compare import build_records
from .pipeline_side import (
    read_csv_header,
    read_csv_rows,
    rerun_step05_9,
    population_counts,
    select_rows_for_users,
    to_float,
    write_slice,
)
from .report import build_report, write_detail_csv
from .roster import (
    build_archive_index,
    export_prod_tables,
    load_soft_pull_users,
    match_users,
)

REPO = Path(__file__).resolve().parents[2]


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="EXSTNGIMPL-204 soft-pull vs calculations")
    parser.add_argument(
        "--export-dir", default=None, help="Where the prod CSV exports live/go."
    )
    parser.add_argument(
        "--reuse-export",
        action="store_true",
        help="Skip the prod export and reuse the CSVs already in --export-dir.",
    )
    parser.add_argument("--out-dir", default=None, help="Where the report and detail CSV go.")
    parser.add_argument("--dotenv", default=str(REPO / ".env"))
    parser.add_argument(
        "--plug-sample",
        type=int,
        default=3000,
        help="Rows per batch for the installment-plug probe (Finding 2).",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    export_dir = Path(args.export_dir) if args.export_dir else config.SLICE_DIR / "export"
    out_dir = Path(args.out_dir) if args.out_dir else REPO / "docs" / "superpowers" / "reports"

    if args.reuse_export:
        paths = {n: export_dir / f"{n}.csv" for n in ("softpull_entries", "roster", "financial_status")}
        missing = [str(p) for p in paths.values() if not p.exists()]
        if missing:
            print(f"--reuse-export but these are missing: {missing}", file=sys.stderr)
            return 1
    else:
        print("exporting from prod (read-only)...")
        paths = export_prod_tables(Path(args.dotenv), export_dir)

    users = load_soft_pull_users(paths["softpull_entries"], paths["roster"])
    print(f"soft-pull clients: {len(users)}")

    # Index the archived outputs, then match.
    frozen_rows: dict[str, list[dict]] = {}
    archive_rows: dict[str, int] = {}
    unpopulated: dict[str, frozenset[str]] = {}
    populated: dict[str, dict[str, int]] = {}
    # Every column the comparison can read, judged for emptiness over the WHOLE
    # archive rather than over the 79 sliced clients -- a column that is zero
    # for 79 people may still be a real zero, but one that is zero for 24,960 is
    # an input the pipeline never received.
    candidate_cols = [
        col
        for pair in config.FIELD_MAP
        for col in (pair.balance_col, pair.payment_col, *pair.payment_cols_extra)
        if col
    ] + [config.ROLLUP_BALANCE_COL, config.ROLLUP_PAYMENT_COL]
    for batch in config.BATCHES:
        rows = read_csv_rows(batch.calculated)
        frozen_rows[batch.name] = rows
        archive_rows[batch.name] = len(rows)
        counts = population_counts(rows, candidate_cols)
        populated[batch.name] = counts
        unpopulated[batch.name] = frozenset(c for c, n in counts.items() if n == 0)
        note = (
            f" | never populated: {len(unpopulated[batch.name])} of {len(candidate_cols)} columns"
            if unpopulated[batch.name]
            else ""
        )
        print(f"  archive {batch.name}: {len(rows):,} rows{note}")

    by_email, by_phone = build_archive_index(frozen_rows, config.OUT_EMAIL, config.OUT_PHONE)
    matched = match_users(users, by_email, by_phone)
    print(f"matched to an archived run: {len(matched)}")

    wanted_emails = {users[u].email: u for u in matched if users[u].email}
    wanted_phones = {users[u].phone: u for u in matched if users[u].phone}

    records = []
    rerun_counts: dict[str, int] = {}
    batch_errors: dict[str, str] = {}
    seen_users: set[int] = set()

    for batch in config.BATCHES:
        batch_users = [u for u, names in matched.items() if batch.name in names]
        # A client present in two batches is compared once, against the first
        # batch that carries them, so one client cannot weight the result twice.
        batch_users = [u for u in batch_users if u not in seen_users]
        if not batch_users:
            rerun_counts[batch.name] = 0
            continue
        emails = {users[u].email: u for u in batch_users if users[u].email}
        phones = {users[u].phone: u for u in batch_users if users[u].phone}

        in_header = read_csv_header(batch.imputed)
        in_rows = read_csv_rows(batch.imputed)
        picked_in = select_rows_for_users(
            in_rows, emails, phones, config.IN_EMAIL, config.IN_PHONE
        )
        slice_path = config.SLICE_DIR / f"{batch.name}_slice_input.csv"
        out_path = config.SLICE_DIR / f"{batch.name}_slice_calculated.csv"
        err_path = config.SLICE_DIR / f"{batch.name}_slice_errors.txt"
        written = write_slice(in_header, picked_in.values(), slice_path)
        rerun_counts[batch.name] = written
        print(f"  {batch.name}: sliced {written} input rows for {len(batch_users)} clients")
        if written == 0:
            batch_errors[batch.name] = "no input rows found in step05_8"
            continue

        try:
            rerun_rows = rerun_step05_9(slice_path, out_path, err_path)
        except RuntimeError as exc:
            batch_errors[batch.name] = f"re-run failed: {exc}"
            print(f"  {batch.name}: {batch_errors[batch.name]}", file=sys.stderr)
            rerun_rows = []

        rerun_by_user = select_rows_for_users(
            rerun_rows, emails, phones, config.OUT_EMAIL, config.OUT_PHONE
        )
        frozen_by_user = select_rows_for_users(
            frozen_rows[batch.name], emails, phones, config.OUT_EMAIL, config.OUT_PHONE
        )
        all26_by_user = {
            uid: to_float(row.get(config.IN_ALL26)) for uid, row in picked_in.items()
        }

        for uid in batch_users:
            if uid not in rerun_by_user and uid not in frozen_by_user:
                continue
            seen_users.add(uid)
            records.extend(
                build_records(
                    users[uid],
                    batch.name,
                    batch.run_date,
                    rerun_by_user.get(uid),
                    frozen_by_user.get(uid),
                    all26_by_user.get(uid),
                    unpopulated[batch.name],
                )
            )

    print(f"records: {len(records)} over {len(seen_users)} clients")

    # Finding 2: measure the installment-plug guard. Run on the 79-client slices
    # (the clients this report is about) and on a larger sample from each full
    # batch, so the result is not an artifact of 79 people.
    plug_results = []
    for batch in config.BATCHES:
        slice_path = config.SLICE_DIR / f"{batch.name}_slice_input.csv"
        if rerun_counts.get(batch.name) and slice_path.exists():
            plug_results.append(
                plug_guard.probe(slice_path, label=f"{batch.name} (this report's clients)")
            )
    for batch in config.BATCHES:
        if batch.imputed.exists():
            plug_results.append(
                plug_guard.probe(
                    batch.imputed,
                    limit=args.plug_sample,
                    label=f"{batch.name} (first {args.plug_sample:,} of the batch)",
                )
            )
    for result in plug_results:
        print(result.summary())

    detail_path = out_dir / "softpull_vs_calc_detail.csv"
    write_detail_csv(records, detail_path)
    report = build_report(
        records,
        total_softpull_users=len(users),
        matched_users=len(seen_users),
        archive_rows=archive_rows,
        rerun_counts=rerun_counts,
        batch_errors=batch_errors,
        unpopulated=unpopulated,
        populated=populated,
        plug_results=plug_results,
    )
    report_path = out_dir / "2026-10-08-softpull-vs-calculations-report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report, encoding="utf-8")
    print(f"wrote {report_path}")
    print(f"wrote {detail_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
