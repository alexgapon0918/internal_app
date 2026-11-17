"""Elementix vendor-trial harness (two phases: export, then score).

Phase 1 -- before the trial. Sample a reproducible cohort from our book and
write a BLIND submission file to hand to Elementix:

    python manage.py run_elementix_trial --export --size=500 --seed=1

    -> elementix_submission.csv   the only file that leaves the building
    -> elementix_truth.json       ground truth, keep local
    -> elementix_refmap.json      opaque ref -> user_id, keep local

Phase 2 -- when their results come back:

    python manage.py run_elementix_trial --score --responses=their_results.json

    -> match rate, lender recall, contact accuracy, gradability breakdown

PERMISSIBLE USE: Elementix is not a consumer reporting agency and their Terms
forbid using the data as a factor in credit eligibility. This harness evaluates
a vendor. Its output must not reach a qualification or pricing decision.
"""

from __future__ import annotations

import csv
import json
import random

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from sales_app.models import FinancialStatus, PreFiPrequalification, Users
from sales_app.utils.elementix.cohort import build_submission
from sales_app.utils.elementix.mapping import normalize_responses
from sales_app.utils.elementix.scoring import score_cohort
from sales_app.utils.elementix.truth import to_cohort_row

SUBMISSION_CSV = "elementix_submission.csv"
TRUTH_JSON = "elementix_truth.json"
REFMAP_JSON = "elementix_refmap.json"


def _latest_financial_status(level: int | None, state: str | None):
    """One row per user: their most recent FS row, optionally filtered.

    DISTINCT ON (user_id) -- same pattern as the audience export.
    """
    qs = FinancialStatus.objects.all()
    if level is not None:
        qs = qs.filter(level=level)
    if state:
        qs = qs.filter(user_id__in=Users.objects.filter(state=state).values("user_id"))
    return (
        qs.order_by("user_id", "-created_at", "-financial_status_id")
        .distinct("user_id")
        .values("user_id", "lender", "level")
    )


class Command(BaseCommand):
    help = "Build a blind Elementix trial cohort, then score their response."

    def add_arguments(self, parser):
        parser.add_argument("--export", action="store_true", help="Build the blind submission.")
        parser.add_argument("--score", action="store_true", help="Score a vendor response file.")
        parser.add_argument("--responses", type=str, help="Vendor JSON response (with --score).")
        parser.add_argument("--size", type=int, default=500, help="Cohort size (default 500).")
        parser.add_argument("--seed", type=int, default=1, help="Sampling seed (default 1).")
        parser.add_argument("--level", type=int, help="Restrict to a client level (5 = DSCR).")
        parser.add_argument("--state", type=str, help="Restrict to a state, e.g. CA.")
        parser.add_argument(
            "--require-lender",
            action="store_true",
            help="Only sample users with a lender on record, so recall is gradable.",
        )

    def handle(self, *args, **options):
        if options["export"] == options["score"]:
            raise CommandError("Pass exactly one of --export or --score.")
        if options["export"]:
            return self._export(options)
        return self._score(options)

    # -- phase 1 -------------------------------------------------------------

    def _export(self, options):
        size, seed = options["size"], options["seed"]
        if size < 1:
            raise CommandError("--size must be >= 1.")

        candidates = list(_latest_financial_status(options["level"], options["state"]))
        if options["require_lender"]:
            candidates = [c for c in candidates if (c["lender"] or "").strip()]
        if not candidates:
            raise CommandError("No users matched those filters — nothing to submit.")

        if len(candidates) <= size:
            self.stdout.write(
                self.style.WARNING(
                    f"Only {len(candidates)} user(s) matched; submitting all of them "
                    f"instead of the requested {size}."
                )
            )
            sample = candidates
        else:
            sample = random.Random(seed).sample(candidates, size)

        user_ids = [c["user_id"] for c in sample]
        users = {
            u["user_id"]: u
            for u in Users.objects.filter(user_id__in=user_ids).values(
                "user_id", "first_name", "last_name", "address",
                "city", "state", "zip_code", "email", "phone_number",
            )
        }
        confirmed = set(
            PreFiPrequalification.objects.filter(
                user_id__in=user_ids, status="Success"
            ).values_list("user_id", flat=True)
        )

        cohort = [
            to_cohort_row(
                user=users[c["user_id"]],
                lender=(c["lender"] or "").strip(),
                prefi_confirmed=c["user_id"] in confirmed,
            )
            for c in sample
            if c["user_id"] in users
        ]

        rows, ref_map = build_submission(cohort)

        with open(SUBMISSION_CSV, "w", newline="", encoding="utf-8") as out:
            writer = csv.DictWriter(out, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        with open(TRUTH_JSON, "w", encoding="utf-8") as out:
            json.dump(cohort, out, indent=2)
        with open(REFMAP_JSON, "w", encoding="utf-8") as out:
            json.dump(ref_map, out, indent=2)

        gradable_recall = sum(1 for r in cohort if r["known_entities"])
        gradable_contact = sum(
            1 for r in cohort if r["verified_emails"] or r["verified_phones"]
        )
        prefi_confirmed = sum(1 for r in cohort if r["prefi_confirmed"])

        self.stdout.write(self.style.SUCCESS(f"Wrote {len(rows)} rows -> {SUBMISSION_CSV}"))
        self.stdout.write(f"  ground truth kept local in {TRUTH_JSON} / {REFMAP_JSON}")
        self.stdout.write(f"  gradable for lender recall:   {gradable_recall}/{len(cohort)}")
        self.stdout.write(f"  gradable for contact accuracy:{gradable_contact}/{len(cohort)}")
        self.stdout.write(
            f"  of those, Pre-Fi confirmed:   {prefi_confirmed} "
            "(stronger tier; the rest are contacts we hold but never independently verified)"
        )
        self.stdout.write(
            self.style.WARNING(
                f"Send ONLY {SUBMISSION_CSV}. It carries identity and an opaque ref — "
                "no contacts, no lenders, no user_ids."
            )
        )

    # -- phase 2 -------------------------------------------------------------

    def _score(self, options):
        if not options["responses"]:
            raise CommandError("--score requires --responses=<vendor json>.")
        try:
            with open(options["responses"], encoding="utf-8") as fh:
                payload = json.load(fh)
            with open(TRUTH_JSON, encoding="utf-8") as fh:
                cohort = json.load(fh)
            with open(REFMAP_JSON, encoding="utf-8") as fh:
                ref_map = json.load(fh)
        except FileNotFoundError as exc:
            raise CommandError(f"{exc.filename} missing — run --export first.") from exc

        responses = normalize_responses(payload, ref_map)
        result = score_cohort(cohort, responses)

        self.stdout.write(self.style.SUCCESS("Elementix trial result"))
        self.stdout.write(f"  submitted            {result['submitted']}")
        self.stdout.write(
            f"  match rate           {result['match_rate']:.1%} "
            f"({result['matched']}/{result['submitted']})"
        )
        self.stdout.write(
            f"  lender recall        {result['entity_recall']:.1%} "
            f"over {result['entity_recall_users']} gradable user(s)"
        )
        self.stdout.write(
            f"  contact accuracy     {result['contact_accuracy']:.1%} "
            f"({result['contacts_correct']}/{result['contacts_returned']} returned contacts)"
        )

        if result["contacts_returned"] < 30 or result["entity_recall_users"] < 30:
            self.stdout.write(
                self.style.WARNING(
                    "  Small denominator — treat these as directional, not as an SLA."
                )
            )
        self.stdout.write(
            "  Compare contact accuracy against their published 80% claim; it is the "
            "same precision shape."
        )
