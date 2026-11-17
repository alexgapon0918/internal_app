"""Licensed-state hard filter on every ranking (BR-4, EXSTNGIMPL-519).

Pilot: an OM loan officer appears in a campaign's ranking only if licensed in
every state the campaign targets (BrokerRep.licensed_states, from OB-3).
Everyone else is listed as excluded with the reason, e.g. "not licensed in FL".

Later: a broker company must be licensed in each target state according to
NMLS Consumer Access, refreshed monthly. That lookup is not built yet, so
company_licensed_states() returns None ("unknown") and an unknown company is
excluded, never let through.
"""

from dataclasses import dataclass


def target_states(campaign):
    """States a campaign targets: its states plus the state of each county."""
    states = {s.upper() for s in campaign.states or []}
    states |= {c.split(":", 1)[0].upper() for c in campaign.counties or [] if ":" in c}
    return sorted(states)


def not_licensed_reason(missing):
    return "not licensed in " + ", ".join(missing)


@dataclass(frozen=True)
class Excluded:
    unit: object  # a BrokerRep or BrokerCompany
    missing_states: tuple
    reason: str


def split_reps_by_license(reps, states):
    """(eligible reps, [Excluded]) for the target ``states``.

    An inactive rep is excluded too. With no target states, every active rep
    is eligible.
    """
    eligible, excluded = [], []
    for rep in reps:
        if not rep.active:
            excluded.append(Excluded(rep, (), "inactive"))
            continue
        licensed = set(rep.licensed_states or [])
        missing = tuple(s for s in states if s not in licensed)
        if missing:
            excluded.append(Excluded(rep, missing, not_licensed_reason(missing)))
        else:
            eligible.append(rep)
    return eligible, excluded


def company_licensed_states(company):
    """Licensed states of a broker company, or None when unknown.

    TODO(BR-4 later): NMLS Consumer Access company lookup with a monthly
    refresh. Until then every company is "unknown".
    """
    return None


def split_companies_by_license(companies, states):
    """(eligible companies, [Excluded]): unknown licensing is excluded."""
    eligible, excluded = [], []
    for company in companies:
        licensed = company_licensed_states(company)
        if licensed is None:
            excluded.append(
                Excluded(company, tuple(states), "licensing not verified (NMLS)")
            )
            continue
        missing = tuple(s for s in states if s not in licensed)
        if missing:
            excluded.append(Excluded(company, missing, not_licensed_reason(missing)))
        else:
            eligible.append(company)
    return eligible, excluded


def campaign_candidates(campaign):
    """(eligible, [Excluded]) for a campaign: the input to every ranking.

    Pilot (ranking_unit "rep"): the loan officers of the campaign's broker
    company. Later ("broker_company"): every active broker company.
    """
    from sales_app.models import BrokerCompany, BrokerRep, Campaign

    states = target_states(campaign)
    if campaign.ranking_unit == Campaign.RANK_BROKER_COMPANY:
        return split_companies_by_license(
            BrokerCompany.objects.filter(active=True).order_by("name"), states
        )
    reps = BrokerRep.objects.filter(
        broker_company_id=campaign.broker_company_id
    ).order_by("full_name", "username", "pk")
    return split_reps_by_license(reps, states)
