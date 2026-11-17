"""Fill matched_client_token on collection items stored before it was set.

_persist_adverse has always attached LATE PAYS to their tradeline row and has
never attached COLLECTIONS -- the column existed on the model for both kinds,
but only one kind ever wrote it. Every collection row already in
soft_pull_adverse_items therefore carries matched_client_token=NULL, so the
"Collection Account" row badge would appear for nobody until each of those
people was pulled again.

RE-PULLING IS NOT AN OPTION HERE. A Pre-Fi call bills a fresh credit inquiry
against a real consumer's file, and the household page already tells reps in
so many words that re-running it "is not needed". This command recomputes the
join instead, from data that is already stored.

WHAT IT RECOMPUTES, AND WHAT IT CANNOT. attach_collections' three rules are
applied verbatim, so this command cannot attach anything a pull would have
refused to. The one difference is the row set it matches against: a pull sees
the rows THAT pull mapped, while this sees whatever is in soft_pull_entries
now -- which may include rows a rep typed by hand, and may be missing rows
never saved. Both differences push the same way, toward rule 3 finding more
than one candidate and attaching NOTHING. This command therefore
under-attaches relative to a pull and never over-attaches, which is the only
direction that is safe: an unattached charge-off still renders in full in the
person-level block, whereas a wrongly attached one files it against an
account that never carried it.

Writes the JOIN column only. No bureau fact is touched, no row is created or
deleted, and a NULL is never written over a token that is already set -- so a
re-run is idempotent and a person pulled since this landed is left alone.

WARNING: .env points at production RDS. Like dedupe_soft_pull_entries, this
does nothing until --apply is passed; the default run is a read-only audit.
"""

from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.models import SoftPullAdverseItem, SoftPullEntry
from sales_app.utils.prefi.adverse import attach_collections


class Command(BaseCommand):
    help = "Recompute matched_client_token for stored collection adverse items."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true",
            help="Actually write. Without it this is a read-only audit.",
        )
        parser.add_argument(
            "--limit", type=int, default=None,
            help="Process at most N (user_id, user_fin_id) scopes.",
        )
        parser.add_argument(
            "--sample", type=int, default=0,
            help="Print N proposed attachments with the lender each matched.",
        )

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        limit = options["limit"]
        sample_n = options["sample"]

        # Only NULL rows. A token already set was written by a pull, which saw
        # that pull's own row set -- better evidence than anything recoverable
        # here -- so it is never recomputed.
        pending = list(
            SoftPullAdverseItem.objects.filter(
                kind=SoftPullAdverseItem.Kind.COLLECTION,
                matched_client_token__isnull=True,
            ).order_by("id")
        )
        if not pending:
            self.stdout.write("No collection items are missing a match. Nothing to do.")
            return

        # Scoped by user_id AND user_fin_id, exactly as _adverse_context_for
        # and _soft_pull_entries_for scope: 3,271 clients carry more than one
        # financial_status revision, and matching a stale revision's items
        # against the current revision's rows would attach a charge-off to an
        # account from a different snapshot of the file.
        by_scope = defaultdict(list)
        for item in pending:
            by_scope[(item.user_id, item.user_fin_id)].append(item)

        scopes = sorted(by_scope, key=lambda s: (s[0], s[1] if s[1] is not None else -1))
        if limit is not None:
            scopes = scopes[:limit]

        matched, samples = [], []
        scopes_with_no_rows = 0

        for user_id, user_fin_id in scopes:
            row_filter = {"user_id": user_id}
            if user_fin_id is not None:
                row_filter["user_fin_id"] = user_fin_id
            else:
                row_filter["user_fin_id__isnull"] = True

            # EVERY saved row, hand-entered ones included. Excluding them
            # would hide exactly the collisions rule 3 exists to catch: a
            # tradeline a rep typed under the same lender name is a second
            # candidate, and "one of these two accounts" is not a match.
            rows = [
                {"account_name": lender or "", "client_token": token}
                for lender, token in SoftPullEntry.objects.filter(
                    **row_filter
                ).values_list("lender", "client_token")
            ]
            if not rows:
                scopes_with_no_rows += 1
                continue

            items = by_scope[(user_id, user_fin_id)]
            attached_rows = attach_collections(
                [
                    {"lender": item.lender, "account_status": item.account_status}
                    for item in items
                ],
                rows,
            )
            for item, attached in zip(items, attached_rows):
                token = attached["matched_client_token"]
                if not token:
                    continue
                item.matched_client_token = token
                matched.append(item)
                if len(samples) < sample_n:
                    samples.append(
                        f"  user={item.user_id} fin={item.user_fin_id} "
                        f"lender={item.lender!r} status={item.account_status!r} "
                        f"-> {token}"
                    )

        for line in samples:
            self.stdout.write(line)

        self.stdout.write(
            f"{len(pending)} unattached collection item(s) across "
            f"{len(by_scope)} scope(s); examined {len(scopes)}; "
            f"{scopes_with_no_rows} scope(s) had no saved rows to match against; "
            f"{len(matched)} would attach."
        )

        if not apply_changes:
            self.stdout.write("Read-only audit. Re-run with --apply to write.")
            return

        if matched:
            with transaction.atomic():
                SoftPullAdverseItem.objects.bulk_update(
                    matched, ["matched_client_token"], batch_size=1000
                )
        self.stdout.write(self.style.SUCCESS(f"Attached {len(matched)} item(s)."))
