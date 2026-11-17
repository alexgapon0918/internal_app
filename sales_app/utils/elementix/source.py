"""Serve Elementix data from the live API, or from fixtures when it is not
reachable, behind one interface.

The views never learn which one answered. They get normalized rows plus a
``source`` marker, and they render a banner from that marker -- because a
prototype that silently shows invented data is worse than one that shows
nothing. Fixture rows are labelled on every screen they reach.

MODES (ELEMENTIX_MODE in .env):
    auto     default. Live if a key is configured and works; fall back to
             fixture on an auth failure, with the reason attached.
    live     Live only. An auth failure raises instead of falling back, which
             is what you want in a management command or a test of the client.
    fixture  Fixture only. Sends no request and needs no key.

The fallback is deliberately narrow: only ElementixAuthError falls back. A
timeout or a 5xx is a real outage and should surface as an error, not quietly
turn into three invented investors.
"""

from __future__ import annotations

import logging

from django.conf import settings

from decouple import config

from . import fixtures, mapping
from .client import ElementixAuthError, ElementixError, get_rows, is_configured
from .client import get as _get
from .client import post as _post

logger = logging.getLogger(__name__)

LIVE = "live"
FIXTURE = "fixture"

# Query parameter names for GET /people.
#
# READ THIS BEFORE ADDING A FILTER. Elementix IGNORES unknown query parameters
# silently -- no error, no warning, just an unfiltered result set that looks
# entirely plausible. `states=TX` (plural) returns Florida investors. Verified
# on 2026-08-14: of states / state / personState / personStates / primaryState
# / stateList / stateCodes / regionStates, only `state` filters. Any new
# parameter must be proven to change the result set before it is trusted.
PARAM_STATE = "state"  # CONFIRMED. Singular.
PARAM_SCOPE = "scope"  # scope=count -> {"totalCount": N}, free segment sizing.
PARAM_PAGE = "page"
PARAM_PER_PAGE = "perPage"

# CONFIRMED 2026-08-18. The GET twin rejects `q` with a 400 naming path
# ["query"]; POST is the vendor's documented PII-safe variant and is what we
# use, because a person's name does not belong in a query string.
PARAM_QUERY = "query"

# NOT AVAILABLE. minLoanCount / loanCountMin / minLoans / minMortgageCount were
# each sent with an absurd threshold and none changed the result set, so there
# is no loan-count filter on /people that we have found. The search form does
# not offer one rather than offering a control that silently does nothing.
#
# Lender type and window are likewise unproven on this endpoint and are not
# sent. lenderType exists on the mortgage rows, so it can be filtered after
# hydration -- that is a Phase 2 concern, not a prototype one.

# Their preset windows. Arbitrary date ranges are not supported.
WINDOW_CHOICES = (1, 2, 3, 6, 12, 24, 36, 48, 60)

LENDER_TYPE_CHOICES = (
    "Private Money",
    "Bank",
    "Credit Union",
    "Debt Fund",
    "Mortgage Banker",
    "Agency",
)


def mode() -> str:
    return (config("ELEMENTIX_MODE", default="auto") or "auto").strip().lower()


def _live_params(filters: dict) -> dict:
    """Translate our form fields into vendor query parameters.

    Only parameters proven to filter are sent. Empty values are omitted rather
    than sent blank, since an unrecognised or empty parameter is ignored
    silently and would read as "no matches" or "everything" indistinguishably.
    """
    params = {PARAM_PER_PAGE: int(filters.get("per_page") or 25), PARAM_PAGE: 1}

    if filters.get("state"):
        params[PARAM_STATE] = str(filters["state"]).strip().upper()

    return params


def segment_size(filters: dict | None = None) -> int | None:
    """Rows the current filter would match, via scope=count. Free, 1 request.

    Returns None if the call fails -- a missing count must never block the
    search itself.
    """
    filters = filters or {}
    if mode() == FIXTURE or not is_configured():
        return len(fixtures.search_people(filters))

    params = _live_params(filters)
    params.pop(PARAM_PER_PAGE, None)
    params.pop(PARAM_PAGE, None)
    params[PARAM_SCOPE] = "count"

    try:
        body = _get("/people", params)
    except ElementixError:
        return None
    return body.get("totalCount") if isinstance(body, dict) else None


def _serve(fixture, live):
    """Run ``live``, falling back to ``fixture(notice)`` only on an auth
    failure and only outside live mode. THE ONE PLACE the narrow-fallback rule
    in the module docstring is enforced -- do not reimplement it per entry
    point. ``fixture`` and ``live`` are zero/one-arg callables so this stays
    agnostic to what either side returns (a dict, or None for an unknown
    person)."""
    current = mode()

    if current == FIXTURE:
        return fixture("ELEMENTIX_MODE=fixture.")

    if not is_configured():
        # Refuse in production. Serving fixture people from a real portal page
        # is worse than serving nothing: the numbers look real, a rep can act
        # on them, and a banner is not enough to stop that. DEBUG separates a
        # laptop (convenience) from a deployment (a failure you cannot miss).
        # An operator who sets ELEMENTIX_MODE=fixture explicitly is handled
        # above and is left alone -- that is a choice, not an accident.
        if current == LIVE or not settings.DEBUG:
            raise ElementixAuthError("No Elementix API key is configured.")
        return fixture("No Elementix API key is configured.")

    try:
        return live()
    except ElementixAuthError as exc:
        if current == LIVE:
            raise
        logger.warning("Elementix auth failed; serving fixtures. %s", exc)
        return fixture(str(exc))


def _fixture_search(filters: dict, notice: str | None) -> dict:
    return {
        "people": mapping.normalize_people(fixtures.search_people(filters)),
        "source": FIXTURE,
        "notice": notice,
    }


def search_people(filters: dict | None = None) -> dict:
    """Return {"people": [normalized], "source": ..., "notice": ...}."""
    filters = filters or {}

    def _live():
        rows, _next_page = get_rows("/people", _live_params(filters))
        return {
            "people": mapping.normalize_people(rows),
            "source": LIVE,
            "notice": None,
        }

    return _serve(lambda notice: _fixture_search(filters, notice), _live)


def _fixture_name_search(query: str, notice: str | None) -> dict:
    people, hidden = mapping.normalize_search_results(fixtures.search_by_name(query))
    return {"people": people, "hidden": hidden, "source": FIXTURE, "notice": notice}


def search_by_name(query: str) -> dict:
    """Return {"people": [...], "hidden": N, "source": ..., "notice": ...}.

    `hidden` counts company and address matches, which the vendor returns from
    the same endpoint and which have no person page.

    A blank query short-circuits before any mode decision, so `source` is
    None -- nothing was fetched and there is nothing to label.
    """
    query = (query or "").strip()
    if not query:
        return {"people": [], "hidden": 0, "source": None, "notice": None}

    def _live():
        body = _post("/search", {PARAM_QUERY: query})
        rows = body.get("results") if isinstance(body, dict) else None
        people, hidden = mapping.normalize_search_results(
            rows if isinstance(rows, list) else []
        )
        return {"people": people, "hidden": hidden, "source": LIVE, "notice": None}

    return _serve(lambda notice: _fixture_name_search(query, notice), _live)


def _fixture_detail(person_id: str, notice: str | None) -> dict | None:
    raw = fixtures.get_person(person_id)
    if raw is None:
        return None
    entities = fixtures.get_entities(person_id)
    return {
        "person": mapping.normalize_person(raw),
        "entities": mapping.normalize_entities(entities),
        "loans": mapping.normalize_loans(fixtures.get_loans(person_id)),
        "properties": mapping.normalize_properties(
            fixtures.get_properties(person_id),
            owner_names=mapping.owner_names_for(raw, entities),
        ),
        "distress": mapping.normalize_distresses(fixtures.get_distress(person_id)),
        "source": FIXTURE,
        "notice": notice,
    }


def person_detail(person_id: str) -> dict | None:
    """Hydrate one investor. Four extra requests, all free, no credits spent.

    Returns None when the person is unknown, so the view can 404 rather than
    render an empty shell.
    """

    def _live():
        person = _get(f"/person/{person_id}")
        entities, _ = get_rows(f"/person/{person_id}/entities")
        loans, _ = get_rows(f"/person/{person_id}/mortgages")
        properties, _ = get_rows(f"/person/{person_id}/properties")
        distress, _ = get_rows(f"/person/{person_id}/preforeclosures")

        # CONFIRMED 2026-08-14: GET /person/{id} answers {"person": {...}},
        # not the {"data": ...} envelope every list endpoint uses.
        if isinstance(person, dict) and isinstance(person.get("person"), dict):
            person = person["person"]
        elif isinstance(person, dict) and isinstance(person.get("data"), dict):
            person = person["data"]

        # The detail object carries currentExposure and the lender-graduation
        # dates, but NOT entities or topLenders -- those live on the list row
        # and the /entities sub-endpoint. Backfill the count from the entities
        # we just fetched so the detail page does not report zero.
        if isinstance(person, dict) and not person.get("entities"):
            person = dict(person, entities=entities or [])

        return {
            "person": mapping.normalize_person(person),
            "entities": mapping.normalize_entities(entities),
            "loans": mapping.normalize_loans(loans),
            "properties": mapping.normalize_properties(
                properties,
                owner_names=mapping.owner_names_for(person, entities),
            ),
            "distress": mapping.normalize_distresses(distress),
            "source": LIVE,
            "notice": None,
        }

    return _serve(lambda notice: _fixture_detail(person_id, notice), _live)
