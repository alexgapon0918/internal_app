"""Synthetic Elementix payloads, in the vendor's RAW shape.

WHY RAW. These are fed through mapping.normalize_* exactly as a live response
would be. A pre-normalized fixture would render a pretty page while proving
nothing, and would let a wrong constant in mapping.py pass unnoticed -- which
is the specific way the first attempt at this integration went wrong.

WHAT THIS IS NOT. Every person, entity, address and lender below is invented.
No row here came from Elementix. The numbers are plausible rather than
sampled, so the page can be judged on layout and on whether the right fields
are surfaced -- never on data quality, and never quoted as a finding.

The field names ARE the evidenced ones from the recon (see mapping.py's
header), so if a name is wrong here it is wrong in the same way it is wrong
in production, and the fixture keeps failing honestly.
"""

from __future__ import annotations

# Deliberately includes the awkward cases, because those are what a prototype
# needs to prove it renders: an entity linked by a single signature (x1, a coin
# flip) next to one linked x218; a person flagged as a likely title agent; a
# person with a preforeclosure; and an entity with no stated mechanism at all.
_PEOPLE = [
    {
        "id": "f1a2b3c4-0000-4000-8000-000000000001",
        "name": "Marcus Delgado",
        "personState": "TX",
        "primaryState": "TX",
        "loanCount": 41,
        "totalVolume": 12400000,
        "averageLoanSize": 302439,
        "currentExposure": 3100000,
        "mortgageCount": 41,
        "deedCount": 27,
        "ownershipCount": 9,
        "preforeclosureCount": 1,
        "yearsActive": 9,
        "firstLoanDate": "2017-03-14",
        "linkedMortgageCount3Mo": 2,
        "linkedMortgageCount6Mo": 5,
        "linkedMortgageCount12Mo": 11,
        "previousExits3y": 6,
        "shortTermLoanPct": 72.5,
        "longTermLoanPct": 27.5,
        "regionName": "Dallas-Fort Worth",
        "mostFrequentMortgageCity": "Arlington",
        "mostFrequentMortgageCounty": "Tarrant",
        "nameCommonnessScore": 18,
        "isAttorneyOrTitleAgent": False,
        "isLikelySupportStaff": False,
        "firstPrivateMoneyDate": "2017-03-14",
        "firstBankDate": "2023-08-02",
        "firstDebtFundDate": "2021-05-19",
        "unlockedAt": None,
        "entities": [
            {"id": "e-0001", "name": "DELGADO HOLDINGS LLC", "state": "TX"},
            {"id": "e-0002", "name": "RIO SECO PROPERTIES LP", "state": "TX"},
            {"id": "e-0003", "name": "MD CAPITAL PARTNERS LLC", "state": "TX"},
        ],
        "topLenders": [
            {"id": "l-01", "name": "Kiavi Funding", "totalVolume": 4200000},
            {"id": "l-02", "name": "Roc Capital", "totalVolume": 2850000},
        ],
    },
    {
        "id": "f1a2b3c4-0000-4000-8000-000000000002",
        "name": "Adaeze Okonkwo",
        "personState": "TX",
        "primaryState": "TX",
        "loanCount": 28,
        "totalVolume": 8900000,
        "averageLoanSize": 317857,
        "currentExposure": 2200000,
        "mortgageCount": 28,
        "deedCount": 19,
        "ownershipCount": 5,
        "preforeclosureCount": 0,
        "yearsActive": 6,
        "firstLoanDate": "2020-01-22",
        "linkedMortgageCount3Mo": 3,
        "linkedMortgageCount6Mo": 6,
        "linkedMortgageCount12Mo": 9,
        "previousExits3y": 4,
        "shortTermLoanPct": 41.0,
        "longTermLoanPct": 59.0,
        "regionName": "Greater Houston",
        "mostFrequentMortgageCity": "Katy",
        "mostFrequentMortgageCounty": "Harris",
        "nameCommonnessScore": 4,
        "isAttorneyOrTitleAgent": False,
        "isLikelySupportStaff": False,
        "firstPrivateMoneyDate": "2020-01-22",
        "firstBankDate": None,
        "unlockedAt": None,
        "entities": [
            {"id": "e-0011", "name": "OKONKWO FAMILY HOLDINGS LLC", "state": "TX"},
            {"id": "e-0012", "name": "BAYOU BEND RENTALS LLC", "state": "TX"},
        ],
        "topLenders": [
            {"id": "l-03", "name": "Lima One Capital", "totalVolume": 3300000},
        ],
    },
    {
        "id": "f1a2b3c4-0000-4000-8000-000000000003",
        "name": "Robert Chen",
        "personState": "TX",
        "primaryState": "TX",
        "loanCount": 19,
        "totalVolume": 5100000,
        "averageLoanSize": 268421,
        "currentExposure": 980000,
        "mortgageCount": 19,
        "deedCount": 31,
        "ownershipCount": 2,
        "preforeclosureCount": 0,
        "yearsActive": 12,
        "firstLoanDate": "2014-06-30",
        "linkedMortgageCount3Mo": 0,
        "linkedMortgageCount6Mo": 1,
        "linkedMortgageCount12Mo": 2,
        "previousExits3y": 1,
        "shortTermLoanPct": 12.0,
        "longTermLoanPct": 88.0,
        "regionName": "Greater Houston",
        "mostFrequentMortgageCity": "Houston",
        "mostFrequentMortgageCounty": "Harris",
        # A very common name plus the title-agent flag: this row exists so the
        # page has to show WHY a high loan count can be an artifact.
        "nameCommonnessScore": 91,
        "isAttorneyOrTitleAgent": True,
        "isLikelySupportStaff": False,
        "firstPrivateMoneyDate": "2014-06-30",
        "firstBankDate": "2016-02-11",
        "unlockedAt": None,
        "entities": [
            {"id": "e-0021", "name": "CHEN TITLE SERVICES INC", "state": "TX"},
        ],
        "topLenders": [],
    },
]

_ENTITIES = {
    "f1a2b3c4-0000-4000-8000-000000000001": [
        {
            "id": "e-0001",
            "name": "DELGADO HOLDINGS LLC",
            "state": "TX",
            "entityType": "LLC",
            "primaryRegionName": "Dallas-Fort Worth",
            "latestTransactionDate": "2026-06-18",
            "mortgageCount": 22,
            "deedCount": 14,
            "isPrincipal": True,
            "elementixSigner": True,
            "elementixSignerCount": 218,
            "sosOfficer": True,
            "sosTitle": "Managing Member",
            "researchLinked": False,
            "researchTitle": None,
        },
        {
            "id": "e-0002",
            "name": "RIO SECO PROPERTIES LP",
            "state": "TX",
            "entityType": "LP",
            "primaryRegionName": "Dallas-Fort Worth",
            "latestTransactionDate": "2026-04-02",
            "mortgageCount": 11,
            "deedCount": 8,
            "isPrincipal": True,
            "elementixSigner": False,
            "elementixSignerCount": 0,
            "sosOfficer": True,
            "sosTitle": "General Partner",
            "researchLinked": False,
            "researchTitle": None,
        },
        {
            # The weak link, on purpose: one signature and nothing else.
            "id": "e-0003",
            "name": "MD CAPITAL PARTNERS LLC",
            "state": "TX",
            "entityType": "LLC",
            "primaryRegionName": "Austin",
            "latestTransactionDate": "2025-11-27",
            "mortgageCount": 3,
            "deedCount": 1,
            "isPrincipal": False,
            "elementixSigner": True,
            "elementixSignerCount": 1,
            "sosOfficer": False,
            "sosTitle": None,
            "researchLinked": True,
            "researchTitle": "Possible Member",
        },
    ],
    "f1a2b3c4-0000-4000-8000-000000000002": [
        {
            "id": "e-0011",
            "name": "OKONKWO FAMILY HOLDINGS LLC",
            "state": "TX",
            "entityType": "LLC",
            "primaryRegionName": "Greater Houston",
            "latestTransactionDate": "2026-07-09",
            "mortgageCount": 17,
            "deedCount": 12,
            "isPrincipal": True,
            "elementixSigner": True,
            "elementixSignerCount": 64,
            "sosOfficer": True,
            "sosTitle": "Member",
            "researchLinked": False,
        },
        {
            # No stated mechanism at all -- an unexplained edge. The page must
            # make this visible rather than rendering it like the others.
            "id": "e-0012",
            "name": "BAYOU BEND RENTALS LLC",
            "state": "TX",
            "entityType": "LLC",
            "primaryRegionName": "Greater Houston",
            "latestTransactionDate": "2026-02-14",
            "mortgageCount": 4,
            "deedCount": 3,
            "isPrincipal": False,
            "elementixSigner": False,
            "elementixSignerCount": 0,
            "sosOfficer": False,
            "researchLinked": False,
        },
    ],
    "f1a2b3c4-0000-4000-8000-000000000003": [
        {
            "id": "e-0021",
            "name": "CHEN TITLE SERVICES INC",
            "state": "TX",
            "entityType": "Corporation",
            "primaryRegionName": "Greater Houston",
            "latestTransactionDate": "2026-05-30",
            "mortgageCount": 2,
            "deedCount": 28,
            "isPrincipal": True,
            "elementixSigner": True,
            "elementixSignerCount": 402,
            "sosOfficer": True,
            "sosTitle": "President",
            "researchLinked": False,
        },
    ],
}

_LOANS = {
    "f1a2b3c4-0000-4000-8000-000000000001": [
        {
            "id": "m-1001",
            "recordingDate": "2026-06-18",
            "mortgageAmount": 410000,
            "loanTermMonths": 12,
            "maturityDate": "2027-06-18",
            "lenderName": "Kiavi Funding LLC",
            "lenderType": "Private Money",
            "loanStatus": "open",
            "loanPurpose": "purchase",
            "isBusinessPurpose": True,
            "propertyUseCategory": "Residential",
            "propertyUseSubcategory": "Single Family",
            "city": "Arlington",
            "countyName": "Tarrant",
            "countyState": "TX",
            "propertyAddresses": [{"id": "a-9774", "addressFull": "2214 Sycamore School Rd, Arlington, TX 76017"}],
            # MLS block -- the only value proxy in the live feed (see
            # mapping.py's confidence roster). Without it here, the LTV and
            # gross-yield columns render as an em dash in every fixture-mode
            # demo, which is exactly the state a reviewer flagged as making
            # Task 5 invisible offline. $512,000 matches this same address's
            # property row below, so the LTV shown here (~80%) is internally
            # consistent rather than two unrelated numbers.
            "mlsSalePrice": 512000,
            "mlsSaleStatus": "sold",
            "mlsRentPrice": 3200,
            "mlsRentStatus": "off_market",
        },
        {
            "id": "m-1002",
            "recordingDate": "2026-03-05",
            "mortgageAmount": 288000,
            "loanTermMonths": 360,
            "maturityDate": "2056-03-05",
            "lenderName": "Frost Bank",
            "lenderType": "Bank",
            "loanStatus": "open",
            "loanPurpose": "refinance",
            "isBusinessPurpose": False,
            "propertyUseCategory": "Residential",
            "propertyUseSubcategory": "Duplex",
            "city": "Fort Worth",
            "countyName": "Tarrant",
            "countyState": "TX",
            "propertyAddresses": [{"id": "a-54462", "addressFull": "915 E Rosedale St, Fort Worth, TX 76104"}],
        },
        {
            "id": "m-1003",
            "recordingDate": "2025-09-11",
            "mortgageAmount": 195000,
            "loanTermMonths": 18,
            "maturityDate": "2027-03-11",
            "lenderName": "Roc Capital",
            "lenderType": "Private Money",
            "loanStatus": "satisfied",
            "loanPurpose": "purchase",
            "isBusinessPurpose": True,
            "propertyUseCategory": "Residential",
            "propertyUseSubcategory": "Single Family",
            "city": "Grand Prairie",
            "countyName": "Dallas",
            "countyState": "TX",
            "propertyAddresses": [{"id": "a-77374", "addressFull": "1130 Hunter Ferrell Rd, Grand Prairie, TX 75050"}],
        },
    ],
    "f1a2b3c4-0000-4000-8000-000000000002": [
        {
            "id": "m-2001",
            "recordingDate": "2026-07-09",
            "mortgageAmount": 355000,
            "loanTermMonths": 360,
            "maturityDate": "2056-07-09",
            "lenderName": "Lima One Capital",
            "lenderType": "Private Money",
            "loanStatus": "open",
            "loanPurpose": "purchase",
            "isBusinessPurpose": True,
            "propertyUseCategory": "Residential",
            "propertyUseSubcategory": "Single Family",
            "city": "Katy",
            "countyName": "Harris",
            "countyState": "TX",
            "propertyAddresses": [{"id": "a-91735", "addressFull": "24310 Kingsland Blvd, Katy, TX 77494"}],
        },
    ],
    "f1a2b3c4-0000-4000-8000-000000000003": [
        {
            "id": "m-3001",
            "recordingDate": "2025-05-30",
            "mortgageAmount": 240000,
            "loanTermMonths": 360,
            "maturityDate": "2055-05-30",
            "lenderName": "Cadence Bank",
            "lenderType": "Bank",
            "loanStatus": "open",
            "loanPurpose": "purchase",
            "isBusinessPurpose": False,
            "propertyUseCategory": "Residential",
            "propertyUseSubcategory": "Single Family",
            "city": "Houston",
            "countyName": "Harris",
            "countyState": "TX",
            "propertyAddresses": [{"id": "a-10064", "addressFull": "5910 Beverlyhill St, Houston, TX 77057"}],
        },
    ],
}

_PROPERTIES = {
    "f1a2b3c4-0000-4000-8000-000000000001": [
        {
            "addressFull": "2214 Sycamore School Rd, Arlington, TX 76017",
            "grantees": ["DELGADO HOLDINGS LLC"],
            "entityGrantees": [],
            "startDate": "2026-06-18",
            "endDate": None,
            "propertyUseCategory": "Residential",
            "financingStatus": "Financed",
            # A string, because the live API returns money as strings.
            "totalConsideration": "512000.00",
            # Matches m-1001's MLS block above -- same address, same figures.
            "mlsSalePrice": 512000,
            "mlsSaleStatus": "sold",
            "mlsRentPrice": 3200,
            "mlsRentStatus": "off_market",
        },
        {
            # Marcus's holding. Ended, not ongoing -- this is the row an
            # onward sale succeeds, mirroring George Kartozia's real 1316
            # Pleasant Valley Rd shape (see mapping.py's Property confidence
            # note): grantees is RIO SECO, one of Marcus's own entities.
            "addressFull": "915 E Rosedale St, Fort Worth, TX 76104",
            "grantees": ["RIO SECO PROPERTIES LP"],
            "entityGrantees": [],
            "startDate": "2024-11-02",
            "endDate": "2026-02-14",
            "propertyUseCategory": "Residential",
            "financingStatus": "Financed",
            "soldConsideration": "402500.00",
        },
        {
            # The onward sale that succeeded it: same address, grantees are
            # third parties who are neither Marcus nor any entity he is
            # linked to. Without this row, is_own_holding is True on every
            # fixture property and the distinction Task 6 exists to draw is
            # unobservable offline.
            "addressFull": "915 E Rosedale St, Fort Worth, TX 76104",
            "grantees": ["JORDAN MAYES", "PRIYA CHANDRA"],
            "entityGrantees": [],
            "startDate": "2026-02-15",
            "endDate": None,
            "propertyUseCategory": "Residential",
            "financingStatus": "Financed",
            "totalConsideration": "402500.00",
        },
    ],
    "f1a2b3c4-0000-4000-8000-000000000002": [
        {
            "addressFull": "24310 Kingsland Blvd, Katy, TX 77494",
            "grantees": ["OKONKWO FAMILY HOLDINGS LLC"],
            "entityGrantees": [],
            "startDate": "2026-07-09",
            "endDate": None,
            "propertyUseCategory": "Residential",
            "financingStatus": "Financed",
            "totalConsideration": "444000.00",
        },
    ],
    "f1a2b3c4-0000-4000-8000-000000000003": [],
}

_DISTRESS = {
    "f1a2b3c4-0000-4000-8000-000000000001": [
        {
            "recordingDate": "2026-01-16",
            "filingType": "Lis Pendens",
            "mortgageAmount": 168000,
            "currentLender": "Roc Capital",
        },
    ],
    "f1a2b3c4-0000-4000-8000-000000000002": [],
    "f1a2b3c4-0000-4000-8000-000000000003": [],
}


def _matches(person: dict, filters: dict) -> bool:
    """Apply the same filters the live search exposes, so the fixture page
    responds to the form instead of ignoring it."""
    state = (filters.get("state") or "").strip().upper()
    if state and (person.get("personState") or "").upper() != state:
        return False

    min_loans = filters.get("min_loan_count")
    if min_loans and (person.get("loanCount") or 0) < int(min_loans):
        return False

    lender_type = (filters.get("lender_type") or "").strip()
    if lender_type:
        loans = _LOANS.get(person["id"], [])
        if not any(l.get("lenderType") == lender_type for l in loans):
            return False

    return True


def search_people(filters: dict | None = None) -> list[dict]:
    """Raw person rows, filtered. Sorted the way the live default sorts:
    highest total volume first."""
    filters = filters or {}
    rows = [p for p in _PEOPLE if _matches(p, filters)]
    return sorted(rows, key=lambda p: p.get("totalVolume") or 0, reverse=True)


def get_person(person_id: str) -> dict | None:
    return next((p for p in _PEOPLE if p["id"] == person_id), None)


def get_entities(person_id: str) -> list[dict]:
    return _ENTITIES.get(person_id, [])


def get_loans(person_id: str) -> list[dict]:
    return _LOANS.get(person_id, [])


def get_properties(person_id: str) -> list[dict]:
    return _PROPERTIES.get(person_id, [])


def get_distress(person_id: str) -> list[dict]:
    return _DISTRESS.get(person_id, [])


# Non-person /search rows. The live endpoint returns people, companies AND
# addresses in one list (see mapping.py's search-endpoint header), so a
# fixture that only ever emitted "person" rows could never exercise the
# "N company or address matches hidden" line -- hidden would be structurally
# 0 forever. Named after Marcus Delgado's own fixture data (his entity and one
# of his mortgaged properties) so a search for "Delgado" surfaces all three
# kinds at once, the way a real /search response would.
_SEARCH_EXTRAS = [
    {
        "id": "extra-company-0001",
        "name": "DELGADO HOLDINGS LLC",
        "entityType": "company",
        "state": "TX",
        "personCurrentExposure": 0,
        "mortgageCount": 0,
        "ownershipCount": 0,
        "deedCount": 0,
    },
    {
        "id": "extra-address-0001",
        # No owner surname appended. A live /search address row's name IS the
        # address -- substring matching is what put it in the result set, so it
        # cannot carry the owner's name. "Arlington", "Sycamore" and "76017"
        # already reach this row, which is what an operator would type anyway.
        "name": "2214 Sycamore School Rd, Arlington, TX 76017",
        "entityType": "address",
        "state": "TX",
        "personCurrentExposure": 0,
        "mortgageCount": 0,
        "ownershipCount": 0,
        "deedCount": 0,
    },
]


def search_by_name(query: str) -> list[dict]:
    """Fixture rows shaped like POST /search results, not like /people rows.

    The two endpoints return different shapes; a fixture that returned the
    /people shape here would hide exactly the bug this layer exists to catch.
    """
    needle = (query or "").strip().lower()
    if not needle:
        return []
    people = [
        {
            "id": p["id"],
            "name": p["name"],
            "entityType": "person",
            "state": p.get("personState") or "",
            "personCurrentExposure": p.get("currentExposure") or 0,
            "mortgageCount": p.get("mortgageCount") or 0,
            "ownershipCount": p.get("ownershipCount") or 0,
            "deedCount": p.get("deedCount") or 0,
        }
        for p in _PEOPLE
        if needle in (p.get("name") or "").lower()
    ]
    extras = [e for e in _SEARCH_EXTRAS if needle in e["name"].lower()]
    return people + extras
