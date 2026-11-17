"""Collapse duplicate soft-pull rows left behind by the bulk-paste bug.

Until PR #242 (merged 2026-07-30), insertBulkEntries appended pasted rows onto
whatever was already rendered instead of replacing the categories the paste
covered, so a rep who pasted a report twice saved two copies of every debt.
The client-side bug is fixed and no duplicate group's newest row postdates the
fix; what remains is the stale data those pastes already wrote.

A duplicate GROUP is rows sharing (user_id, category, balance_amount,
payment_amount). Lender is deliberately NOT part of the key -- that is what
separates the two populations:

  same-lender groups      every row names the same lender. One debt, saved
                          twice. This command deletes the extra copies.
  different-lender groups the lender text varies within the group (e.g.
                          "CHASE" and "CHASE BANK USA", or two genuinely
                          different creditors that happen to match on balance
                          and payment). REPORTED ONLY -- never deleted. Which
                          spelling is correct is a judgement no rule here can
                          make safely, and a wrong merge silently rewrites the
                          creditor on a debt a rep is reading.

Deliberately NOT deleted, beyond the different-lender groups:
  - groups holding two or more distinct non-null client_tokens. A token is
    Pre-Fi's stable per-account identity, so distinct tokens mean distinct
    real accounts that happen to share a balance and payment.
  - groups holding two or more distinct non-null account_masks. The model's
    own help_text says the mask "Distinguishes two accounts from one lender";
    two cards from one issuer at the same balance are a real shape.
  - groups whose balance AND payment are both null or zero, unless
    --include-zero-value. Two paid-off store cards at $0/$0 are ordinary, and
    at zero value the key carries almost no evidence that the rows are the
    same debt. Deleting these changes no total.
  - groups spanning more than one user_fin_id, unless --across-fin-ids. Those
    rows may be two financial-status snapshots rather than two copies.

Within a surviving group the row kept is the one carrying the most re-pull
metadata (client_token, account_mask, credit_limit), tie-broken on the newest
id: that is the row a future Pre-Fi pull can still match itself against, and
keeping a bare pasted copy over a tokened one would make the next pull insert
a fresh duplicate rather than update this row.

The survivor inherits exclusion: if ANY row in the group was unticked, the
survivor is saved unticked. A rep excluding a debt is a deliberate decision
about that debt, not about the particular copy they happened to click, and
silently re-including it would move their DTI. This mirrors the tick
carry-over insertBulkEntries and insertPrefiRows already do.

WARNING: .env points at production RDS. This command DELETES rows, so unlike
link_households it does nothing until --apply is passed; the default run is a
read-only audit. Use --sample to read the evidence behind real groups before
trusting the aggregate, and --limit for a small, inspectable first batch.
"""

from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.models import SoftPullEntry


def _norm_lender(value):
    """Lender identity, matching the client-side rowSignature in soft_pull.html."""
    if value is None:
        return ""
    return " ".join(str(value).strip().upper().split())


def _is_zero_value(balance, payment):
    return not balance and not payment


def _metadata_score(row):
    return (
        (row["client_token"] is not None)
        + (row["account_mask"] is not None)
        + (row["credit_limit"] is not None)
    )


class Command(BaseCommand):
    help = "Collapse duplicate soft-pull rows left by the pre-#242 bulk-paste bug."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true",
            help="Actually delete. Without it this is a read-only audit.",
        )
        parser.add_argument(
            "--limit", type=int, default=None,
            help="Collapse at most N groups. Use for a small, inspectable first run.",
        )
        parser.add_argument(
            "--sample", type=int, default=0,
            help="Print N deletable groups and every row in them.",
        )
        parser.add_argument(
            "--include-zero-value", action="store_true",
            help="Also collapse groups whose balance and payment are both zero/null.",
        )
        parser.add_argument(
            "--across-fin-ids", action="store_true",
            help="Also collapse groups whose rows span more than one user_fin_id.",
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        limit = options["limit"]
        sample_n = options["sample"]
        include_zero = options["include_zero_value"]
        across_fin_ids = options["across_fin_ids"]

        fields = (
            "id", "user_id", "user_fin_id", "category", "balance_amount",
            "payment_amount", "lender", "client_token", "account_mask",
            "credit_limit", "flag_for_including", "source", "created_at",
        )
        groups = defaultdict(list)
        for row in (
            SoftPullEntry.objects.values(*fields)
            .order_by("id")
            .iterator(chunk_size=2000)
        ):
            key = (
                row["user_id"], row["category"],
                row["balance_amount"], row["payment_amount"],
            )
            groups[key].append(row)

        dup_groups = {k: rows for k, rows in groups.items() if len(rows) > 1}

        deletable = []
        held_different_lender = []
        held_distinct_token = 0
        held_distinct_mask = 0
        held_zero_value = 0
        held_multi_fin_id = 0

        for key, rows in dup_groups.items():
            lenders = {_norm_lender(r["lender"]) for r in rows}
            if len(lenders) > 1:
                held_different_lender.append((key, rows))
                continue

            tokens = {r["client_token"] for r in rows if r["client_token"] is not None}
            if len(tokens) > 1:
                held_distinct_token += 1
                continue

            masks = {r["account_mask"] for r in rows if r["account_mask"] is not None}
            if len(masks) > 1:
                held_distinct_mask += 1
                continue

            if _is_zero_value(key[2], key[3]) and not include_zero:
                held_zero_value += 1
                continue

            if len({r["user_fin_id"] for r in rows}) > 1 and not across_fin_ids:
                held_multi_fin_id += 1
                continue

            deletable.append((key, rows))

        # Sorted so a --limit run is reproducible rather than dict-order
        # dependent: the same first N groups every time.
        deletable.sort(key=lambda item: (item[0][0], item[0][1], min(r["id"] for r in item[1])))

        dup_users = {k[0] for k in dup_groups}
        diff_users = {key[0] for key, _ in held_different_lender}
        self.stdout.write(
            f"{len(dup_groups)} duplicate group(s) across {len(dup_users)} user(s)"
        )
        self.stdout.write(
            f"  different-lender (reported only): {len(held_different_lender)} "
            f"group(s) across {len(diff_users)} user(s)"
        )
        self.stdout.write(
            f"  held back: {held_distinct_token} distinct client_token, "
            f"{held_distinct_mask} distinct account_mask, "
            f"{held_zero_value} zero-value, {held_multi_fin_id} multi fin_id"
        )

        if limit is not None:
            deletable = deletable[:limit]

        rows_to_delete = sum(len(rows) - 1 for _, rows in deletable)
        collapse_users = {k[0] for k, _ in deletable}
        self.stdout.write(
            f"  collapsible: {len(deletable)} group(s) across "
            f"{len(collapse_users)} user(s), {rows_to_delete} row(s) to delete"
        )

        if sample_n:
            shown = min(sample_n, len(deletable))
            self.stdout.write(f"--- sample of {shown} collapsible group(s) ---")
            for key, rows in deletable[:sample_n]:
                user_id, category, balance, payment = key
                self.stdout.write(
                    f"  user {user_id} {category} balance={balance} payment={payment}"
                )
                survivor = self._pick_survivor(rows)
                for row in rows:
                    mark = "KEEP  " if row["id"] == survivor["id"] else "delete"
                    self.stdout.write(
                        f"    {mark} id={row['id']} lender={row['lender']!r} "
                        f"fin_id={row['user_fin_id']} source={row['source']!r} "
                        f"token={row['client_token']!r} mask={row['account_mask']!r} "
                        f"included={row['flag_for_including']} "
                        f"created={row['created_at']}"
                    )
                if any(not r["flag_for_including"] for r in rows):
                    self.stdout.write("    -> survivor inherits exclusion (unticked)")

        if not apply_changes:
            self.stdout.write("no --apply: nothing written")
            return

        collapsed = 0
        deleted = 0
        for _key, rows in deletable:
            survivor = self._pick_survivor(rows)
            doomed = [r["id"] for r in rows if r["id"] != survivor["id"]]
            exclude = any(not r["flag_for_including"] for r in rows)
            with transaction.atomic():
                SoftPullEntry.objects.filter(id__in=doomed).delete()
                if exclude and survivor["flag_for_including"]:
                    SoftPullEntry.objects.filter(id=survivor["id"]).update(
                        flag_for_including=False
                    )
            collapsed += 1
            deleted += len(doomed)

        self.stdout.write(self.style.SUCCESS(
            f"Collapsed {collapsed} group(s), deleted {deleted} row(s)"
        ))
        self.stdout.write(
            "FinancialStatus is NOT recomputed here -- totals are derived from "
            "included rows, and a duplicate's copy carried the same flag, so "
            "removing it changes a total only where the survivor just inherited "
            "an exclusion. Re-save those clients' soft pull page, or run the "
            "recompute separately, if their stored totals must match today."
        )

    def _pick_survivor(self, rows):
        return max(rows, key=lambda r: (_metadata_score(r), r["id"]))
