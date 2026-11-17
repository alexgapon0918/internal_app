"""Fair-lending guard on campaign geography (BR-11, EXSTNGIMPL-527).

Steering production by geography can look like redlining (ECOA / Reg B, Fair
Housing Act) if a campaign leaves out majority-minority areas. This is an
advisory flag plus a manager sign-off, not legal advice; counsel reviews the
rule before the pilot.

Rule (county level; tract level is a TODO): for each state where a campaign
targets only some counties, every county of that state it leaves out is
checked. The campaign is flagged when a left-out county is majority-minority
(non-Hispanic white share under 50%) and the company has closed loans there
in the last 24 months, i.e. its production would otherwise cover it. A
whole-state campaign is never flagged. When the reference table isn't
loaded, a county-limited campaign is flagged too, because it can't be
checked.

A flagged campaign can't be routed until a broker owner of the campaign's
company or an admin records a written business reason; the reason, who and
when are stored on the campaign.

Reference data: sales_app/data/acs_county_demographics_<vintage>.csv, built
from Census ACS 5-year data by `manage.py build_acs_county_csv`, with the
vintage and source URL in its header comments. Nothing here feeds the fit
score (BR-5): sales_app/routing/scoring.py never imports this module, and a
test fails if a demographic field reaches scoring.
"""

import csv
import glob
import os
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from sales_app.models import ClosedLoan, PlatformRole

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
MAJORITY_MINORITY_BELOW = Decimal("0.50")


class RoutingBlocked(Exception):
    """A flagged campaign has no manager's business reason yet."""


def reference_path():
    """The configured CSV, else the newest bundled vintage, else None."""
    configured = getattr(settings, "ROUTING_ACS_COUNTY_CSV", "")
    if configured:
        return configured
    files = sorted(glob.glob(os.path.join(DATA_DIR, "acs_county_demographics_*.csv")))
    return files[-1] if files else None


def load_county_demographics(path=None):
    """{"ST": {"County": {...}}} from the reference CSV, or None if there is none.

    Lines starting with "#" are header comments (vintage, source URL).
    """
    path = path or reference_path()
    if not path or not os.path.exists(path):
        return None
    meta, table = {}, {}
    with open(path, newline="") as fh:
        rows = []
        for line in fh:
            if line.startswith("#"):
                key, _, value = line[1:].partition(":")
                meta[key.strip().lower()] = value.strip()
            elif line.strip():
                rows.append(line)
    for row in csv.DictReader(rows):
        state = row["state"].strip().upper()
        table.setdefault(state, {})[row["county"].strip()] = {
            "population": int(row["total_population"]),
            "nh_white_share": Decimal(row["nh_white_share"]),
        }
    return {"meta": meta, "counties": table}


def is_majority_minority(entry):
    return entry["nh_white_share"] < MAJORITY_MINORITY_BELOW


def check_campaign(campaign, reference=None, as_of=None):
    """Flag or clear the campaign; return its findings (and save them).

    Changing the targeting re-runs this, and a new flag clears any earlier
    sign-off.
    """
    reference = reference if reference is not None else load_county_demographics()
    as_of = as_of or date.today()
    by_state = {}
    for item in campaign.counties or []:
        if ":" in item:
            state, county = item.split(":", 1)
            by_state.setdefault(state.upper(), set()).add(county.strip())

    findings = []
    if by_state and reference is None:
        findings.append(
            {
                "state": ", ".join(sorted(by_state)),
                "county": None,
                "issue": "reference data not loaded; county targeting can't be checked",
            }
        )
    elif by_state:
        since = as_of - timedelta(days=730)
        for state, targeted in sorted(by_state.items()):
            for county, entry in sorted(reference["counties"].get(state, {}).items()):
                if county in targeted or not is_majority_minority(entry):
                    continue
                closings = ClosedLoan.objects.filter(
                    broker_company_id=campaign.broker_company_id,
                    state=state,
                    county__iexact=county,
                    funded_on__gt=since,
                ).count()
                if closings:
                    findings.append(
                        {
                            "state": state,
                            "county": county,
                            "nh_white_share": str(entry["nh_white_share"]),
                            "closings_24m": closings,
                            "issue": "majority-minority county left out",
                        }
                    )
    flagged = bool(findings)
    if flagged and findings != campaign.fair_lending_findings:
        campaign.fair_lending_reason = ""
        campaign.fair_lending_approved_by_user_id = None
        campaign.fair_lending_approved_by_username = ""
        campaign.fair_lending_approved_at = None
    campaign.fair_lending_flagged = flagged
    campaign.fair_lending_findings = findings
    campaign.save(
        update_fields=[
            "fair_lending_flagged",
            "fair_lending_findings",
            "fair_lending_reason",
            "fair_lending_approved_by_user_id",
            "fair_lending_approved_by_username",
            "fair_lending_approved_at",
        ]
    )
    return findings


def can_sign_off(user, campaign):
    """Admins and the broker owner of the campaign's company. The PlatformRole
    decides: a superuser with no admin role cannot sign off (Salvador,
    2026-10-23)."""
    role = PlatformRole.objects.filter(user_id=getattr(user, "pk", None)).first()
    if role is None:
        return False
    if role.role == PlatformRole.ADMIN:
        return True
    return (
        role.role == PlatformRole.BROKER_OWNER
        and role.broker_company_id is not None
        and role.broker_company_id == campaign.broker_company_id
    )


def record_business_reason(campaign, user, reason):
    """Store a manager's written reason for a flagged campaign."""
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("A written business reason is required.")
    if not can_sign_off(user, campaign):
        raise PermissionError("Only the broker owner or an admin can sign off.")
    campaign.fair_lending_reason = reason
    campaign.fair_lending_approved_by_user_id = user.pk
    campaign.fair_lending_approved_by_username = user.get_username()
    campaign.fair_lending_approved_at = timezone.now()
    campaign.save(
        update_fields=[
            "fair_lending_reason",
            "fair_lending_approved_by_user_id",
            "fair_lending_approved_by_username",
            "fair_lending_approved_at",
        ]
    )


def assert_routable(campaign):
    """Raise RoutingBlocked while a flagged campaign has no business reason."""
    if campaign.fair_lending_flagged and not campaign.fair_lending_reason:
        raise RoutingBlocked(
            "This campaign leaves out majority-minority areas its production "
            "would otherwise cover. A broker owner or admin must record a "
            "business reason before routing."
        )
