"""Export a campaign's ranked loan officers as CSV (BR-5, EXSTNGIMPL-521).

    python manage.py export_ranking <campaign id> [--weights track_record=40,...]
        [--output ranking.csv]

Phase 1 output for Jason's review before any screen exists: ranked LOs
first, then "building" LOs, then excluded LOs with the reason. Without
--output the CSV goes to stdout.
"""

import csv

from django.core.management.base import BaseCommand, CommandError

from sales_app.models import Campaign
from sales_app.routing.scoring import DIMENSIONS, WeightError, rank

COLUMNS = [
    "rank",
    "loan_officer",
    "nmls_id",
    "status",
    "fit_score",
    "reason_1",
    "reason_2",
    "reason_3",
    "channel_type",
    "last_funded_on",
    "licensed_states",
    *DIMENSIONS,
]


class Command(BaseCommand):
    help = "Export a campaign's ranking (ranked, building, excluded) as CSV."

    def add_arguments(self, parser):
        parser.add_argument("campaign_id", type=int)
        parser.add_argument("--weights", default="", help="dim=value,... overrides.")
        parser.add_argument("--output", help="CSV path; default stdout.")

    def handle(self, *args, **opts):
        campaign = Campaign.objects.filter(pk=opts["campaign_id"]).first()
        if campaign is None:
            raise CommandError(f"No campaign {opts['campaign_id']}.")
        weights = dict(campaign.weights or {})
        for pair in filter(None, (p.strip() for p in opts["weights"].split(","))):
            key, sep, value = pair.partition("=")
            if not sep:
                raise CommandError(f"--weights needs dim=value, got {pair!r}.")
            weights[key.strip()] = value.strip()
        try:
            ranking = rank(campaign, weights)
        except WeightError as exc:
            raise CommandError(str(exc)) from exc

        rows = []
        for r in ranking.ranked:
            reasons = (r.reasons + ["", "", ""])[:3]
            rows.append(
                {
                    "rank": r.rank or "",
                    "loan_officer": r.name,
                    "nmls_id": r.nmls_id,
                    "status": "building" if r.building else "ranked",
                    "fit_score": f"{r.fit_score:.1f}",
                    "reason_1": reasons[0],
                    "reason_2": reasons[1],
                    "reason_3": reasons[2],
                    "channel_type": r.channel_type,
                    "last_funded_on": r.last_funded_on or "",
                    "licensed_states": " ".join(r.licensed_states),
                    **{
                        d: "" if r.dimensions.get(d) is None else r.dimensions[d]
                        for d in DIMENSIONS
                    },
                }
            )
        for e in ranking.excluded:
            rows.append(
                {
                    "loan_officer": e["name"],
                    "nmls_id": e["nmls_id"],
                    "status": "excluded",
                    "reason_1": e["reason"],
                }
            )

        if opts.get("output"):
            with open(opts["output"], "w", newline="") as fh:
                self._write(fh, rows)
            self.stdout.write(f"Wrote {len(rows)} rows to {opts['output']}.")
        else:
            self._write(self.stdout, rows)

    @staticmethod
    def _write(fh, rows):
        writer = csv.DictWriter(
            fh, fieldnames=COLUMNS, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in COLUMNS})
