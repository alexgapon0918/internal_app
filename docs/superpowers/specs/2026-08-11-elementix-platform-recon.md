# Elementix — Platform Reconnaissance

**Account:** Goodloan.ai (`zaur@goodloan.ai`) · **Captured:** 11 Aug 2026 · **Environment:** `app.elementix.com`

Everything below was observed directly in the product or read from the account's own OpenAPI
document unless explicitly marked *inferred* or *not verified*. One item — the contact-reveal
screen — is **not captured**; see [Open gap](#open-gap).

---

## Executive summary — the five things that matter

1. **The API is real, live on this trial, and far richer than the UI.** 95 endpoints, OpenAPI 3.1
   at `app.elementix.com/api/openapi.json`, Bearer auth, keys self-issued in Settings → API,
   1,000 req/min. Trial ships 10,000 requests. This is the strongest asset in the deal.
2. **There is no batch/bulk match endpoint.** `POST /api/v1/match/person` takes exactly one
   name+state and returns one match. Bulk matching exists only as a **CSV upload in the UI**
   (Settings → Advanced → Matching), and it returns *only* an Elementix Person ID column — not
   enriched records. Task 6's core question: **you would have to loop the API one person at a
   time.** At 1,000 req/min that is workable, but it is not the batch endpoint their marketing implies.
3. **Credits are person-unlocks, 1:1, and they are the only metered thing.** Confirmed
   arithmetic: a 100-row export with contact data = `creditsRequired: 100`. Searching, viewing
   profiles, and reading loan/property/entity history are all **free**. Trial balance: **500 unlocks**.
4. **Two search filters are a live fair-lending problem.** `hasHispanicName` ("Spanish Names" —
   *"Spanish-origin names"*) and `gender` ("Estimated gender"). Both are exposed in the UI filter
   picker and both work: of 8,081 TX borrowers with 5+ loans, `hasHispanicName=true` returns
   2,193; `gender=male` 5,764, `gender=female` 1,902. For a lender doing outbound, these should
   be treated as non-touchable.
5. **Coverage marketing and coverage reality diverge sharply.** Site says "99%+ US Coverage."
   The product's own `/api/v1/coverage` says **average county coverage 64.5%**, only **582 of
   3,226 counties are marked "Live"**, **62 are marked "Issue"**, 2,579 carry no status at all,
   **201 counties have zero documents**, and only **18.2% of the 384.8M documents have been
   AI-extracted**. See [Task 8](#task-8--coverage-honesty-check).

**No DNC, TCPA, or litigator flag exists anywhere** — not in the UI, not in the OpenAPI document
(searched for `dnc`, `tcpa`, `litigat`, `carrier`, `lineType`, `deliverab`: all absent). See
[Task 7](#task-7--compliance-surfaces-inside-the-product).

---

## Task 1 — Account entitlements

| Item | Finding |
|---|---|
| Plan / tier name | None displayed. Banner reads **"Trial account · 3 days remaining"**. No plan or tier name surfaces anywhere. |
| Trial / pilot / paid | **Trial.** Org created **22 Jul 2026** (Settings → Activity). 3 days remaining as of 11 Aug ⇒ expiry **~14 Aug 2026**. |
| Credit balance | **500 unlocks remaining** — shown only on a person profile, under the *Get Contact Info* button: *"Trial active · 500 unlocks remaining"*. **Not shown in Settings, and there is no billing or usage page.** `/settings/billing` redirects to `/settings/organization`. |
| Unit | **Person unlocks.** 1 credit = 1 person's contact record. Confirmed via `POST /api/v1/exports/calculate`: 100 records → `"creditsRequired": 100, "personsToUnlock": 100`. |
| Second, separate quota | **API requests: 0 / 10,000** (Settings → API). *"Your trial includes 10,000 API requests total, shared across all API keys and connected AI tools."* This is distinct from unlock credits. |
| Usage display | Unlock usage: **nowhere**, except the countdown on a profile. API usage: progress bar in Settings → API. User time-on-platform: Settings → Activity (George Kartozia 0.3h, zaur 0.1h). |
| Seats | **2 users**, both **Admin** (`zaur@goodloan.ai`, `george@goodloan.ai`). No other role appears in the UI. Invites available via `/settings/organization?invite=1`. |
| Contracted permitted use | **Nothing.** No order form, no plan description, no use-case statement anywhere in the product. |

### What consumes credits — exact quotes

From `POST /api/v1/person/{personId}/contact`:

> Submit a contact enrichment job for a person. This will unlock the person and start gathering
> contact information. **Credits will be charged unless the person is already unlocked.**

From `POST /api/v1/exports/calculate` response schema:

> `creditsRequired` — *"Credits required for this export"*
> `personsToUnlock` — *"Number of persons that need to be unlocked"*

**Searching costs nothing. Viewing a profile costs nothing. Reading the full loan, property,
deed, entity and foreclosure history costs nothing.** Only the contact reveal is metered.
Re-unlocking an already-unlocked person is free (`alreadyUnlocked: true, creditsCharged: 0`).

Documents are separately gated: `POST /api/v1/{type}/{id}/document` — *"Unlock a document"* —
implying recorded-document PDFs are also metered, though the unit is not stated. **Not verified.**

---

## Task 2 — API access ⭐ (highest priority)

**API access is enabled on this account.** Settings → API shows a *Create key* button and a live
trial meter. (A transient pre-load render said "API access is not enabled" — that was a loading
artifact; the settled state has keys enabled.)

### Endpoint and auth

| | |
|---|---|
| **Base URL** | `https://app.elementix.com` (single "Production" server) |
| **Path prefix / version** | `/api/v1/...` — matches the marketing `GET /v1/entities` |
| **OpenAPI** | `https://app.elementix.com/api/openapi.json` (OpenAPI 3.1.0, 742 KB, 95 operations across 88 paths) |
| **Human docs** | `https://app.elementix.com/api/docs` — interactive, with curl/Ruby/Node/PHP/Python samples |
| **Auth** | `Authorization: Bearer <your_api_key>` |
| **Key issuance** | Self-service, Settings → API → *Create key*. No approval step observed. |
| **MCP endpoint** | `https://app.elementix.com/api/mcp` — 40 tools, OAuth sign-in, works with Claude / ChatGPT / Copilot Studio / Cursor / VS Code |

### Rate limits (verbatim from the docs)

| Auth Method | Limit | Window |
|---|---|---|
| API Key | 1000 requests | Per minute |
| MCP (organization **has** API access) | 1000 requests | Per minute |
| MCP (organization **without** API access) | 1000 requests | Per hour |

> "For organizations with API access enabled, API key and MCP traffic share a single
> per-organization meter at 1000 requests/minute."

Rate-limit headers on every response; `429` on exceed.

### Pagination

> "List endpoints support pagination via `page` and `perPage` query parameters."

`perPage` range **1–5,000** on `/api/v1/people`. Responses carry `totalCount` and `nextPage`.
List endpoints also accept `scope=data|count` — `scope=count` returns only `{totalCount}`, which
is a cheap way to size a segment without pulling rows.

### Error codes

Standard envelope `{error, code}`:

- `400` `VALIDATION_ERROR` (with `details[].path`)
- `401` `UNAUTHORIZED`
- `429` rate limit
- `500` generic

Operation-specific failure codes:
- Contact unlock: `NOT_AUTHENTICATED`, `ORGANIZATION_REQUIRED`, `ENTITLEMENT_REQUIRED`, `PERMISSION_DENIED`, **`INSUFFICIENT_CREDITS`**, `BILLING_MISCONFIGURED`, `CONFIGURATION_ERROR`, `JOB_SUBMISSION_FAILED`
- Export create: `AUTH_REQUIRED`, `ORG_REQUIRED`, **`EXPORT_ACCESS_DENIED`**, **`CONTACT_ACCESS_DENIED`**, `BILLING_BLOCKED`, `UNKNOWN_ERROR`

### All 95 operations by tag

**People (14)**
```
GET  /api/v1/people                                  List people
GET  /api/v1/people/owners                           List owners
GET  /api/v1/person/{personId}                       Get person details
GET  /api/v1/person/{personId}/mortgages             Person's mortgages
GET  /api/v1/person/{personId}/deeds                 Person's deeds
GET  /api/v1/person/{personId}/properties            Person's properties
GET  /api/v1/person/{personId}/entities              Person's entities
GET  /api/v1/person/{personId}/preforeclosures       Person's preforeclosures
GET  /api/v1/person/{personId}/lender-network        Person's lender network
GET  /api/v1/person/{id}/associated-people           Person's associated people
GET  /api/v1/person/{id}/cross-state                 Same-name persons in other states
GET  /api/v1/person/{personId}/contact/status        Contact unlock status
GET  /api/v1/person/{personId}/contact               Contact enrichment job data
POST /api/v1/person/{personId}/contact               Submit contact enrichment job  ← CHARGES CREDITS
```

**Entities (10)**
```
GET  /api/v1/entities                                List entities
GET  /api/v1/entity/{entityId}                       Get entity details
GET  /api/v1/entity/{entityId}/mortgages
GET  /api/v1/entity/{entityId}/deeds
GET  /api/v1/entity/{entityId}/properties
GET  /api/v1/entity/{entityId}/preforeclosures
GET  /api/v1/entity/{entityId}/liens                 Mechanics and tax liens
GET  /api/v1/entity/{entityId}/associated-people
GET  /api/v1/entity/{entityId}/co-occurring-entities
GET  /api/v1/entity/{entityId}/related-addresses
GET  /api/v1/entity/{id}/cross-state
GET  /api/v1/company/{entityId}/affiliations
```

**Lenders (8)**
```
GET  /api/v1/lenders                                 List lenders
GET  /api/v1/lender-search                           Search lenders
GET  /api/v1/lender/{id}/stats                       Lender statistics
GET  /api/v1/lender/{lenderId}/mortgages
GET  /api/v1/lender/{lenderId}/satisfactions
GET  /api/v1/lender/{lenderId}/borrowers             ← lender's borrower book
GET  /api/v1/lender/{lenderId}/aliases
GET  /api/v1/lender/{lenderId}/assignments
```

**Companies (10)** — parent-company rollups, BETA in UI
```
GET  /api/v1/companies                               List parent companies
GET  /api/v1/company/{id}/mortgages | /deeds | /preforeclosures | /properties
GET  /api/v1/company/{id}/entities | /people | /liens
GET  /api/v1/company/{id}/lender-flow                Monthly aggregates
```

**Addresses (5)**
```
GET  /api/v1/address/{addressId}                     Get address details
GET  /api/v1/address/{addressId}/entities
GET  /api/v1/address/{addressId}/transactions
GET  /api/v1/address/{addressId}/ownership-history
GET  /api/v1/address/{addressId}/rental-units        Building rental unit listings
```

**Transactions (17)** — detail + addresses + signers for each instrument type
```
GET  /api/v1/transactions                            List transactions
GET  /api/v1/mortgage/{id} | /deed/{id} | /satisfaction/{id}
GET  /api/v1/preforeclosure/{id}
GET  /api/v1/mechanics-lien/{id} | /tax-lien/{id}
GET  /api/v1/mechanics-lien-release/{id} | /tax-lien-release/{id}
GET  /api/v1/{mortgage|deed|satisfaction|preforeclosure|mechanics-lien|...}/{id}/addresses
GET  /api/v1/{mortgage|deed|satisfaction}/{id}/signers
```

**Assignments (3)** — `/assignments/rankings`, `/assignment/{id}`, `/assignment/{id}/addresses`

**Matching (6)** — see below

**Filters (8)** — value lists for building queries
```
GET /api/v1/locations/regions | /states | /counties | /cities | /zip-codes
GET /api/v1/property-types | /property-subtypes
```

**Exports (6)**, **Analytics (1)** `/loan-volume`, **Search (2)** `/api/v1/search` GET+POST
(global fuzzy), **Coverage (1)** `/api/v1/coverage`, **Documents (3)**.

### The batch-matching question — the answer is no

There are three match endpoints, each with a GET and a POST variant. **The POST variant is not a
batch variant** — it exists purely to keep PII out of query strings:

> `POST /api/v1/match/person` — *"Same as the GET variant, with the fields submitted as a JSON
> request body for PII-safe handling of person names."*

Request body: `{name: string, state: string}` — **a single person, not an array.**

Response:
```json
{
  "status": "exact | none",
  "match":      { "id": "...", "name": "...", "state": "..." },
  "normalized": { "name": "...", "state": "..." },
  "differs":    { "givenNames": false, "suffix": false, "alias": false }
}
```

`POST /api/v1/match/address` takes `{address: string}` (one), returns a parsed match with
`differs: {city, zip, directional, type, abbrev}`. `POST /api/v1/match/entity` likewise.

**Implication for us:** matching a 50k-row list means 50k sequential calls. At the 1,000/min
cap that is ~50 minutes of sustained traffic, and it burns 50k of the 10,000-request trial
allowance — i.e. **the trial cannot demonstrate this at scale.** The alternative is the CSV
upload page, which returns IDs only and then still needs one call per ID to hydrate.

Worth raising with them directly: *"is there an undocumented bulk match, or can you raise the
trial request cap so we can benchmark a real list?"*

### Webhooks and signals — none

The OpenAPI document contains `"webhooks": {}` — **empty**. No subscription mechanism, no
callback registration, no push for the "signals" the marketing advertises. Searching the whole
spec for `webhook`, `subscribe`, `zapier`, `salesforce`, `hubspot`, `crm`: all absent.

**The only change-notification mechanism in the product is a saved view with "Notify me with
weekly updates" — email, weekly, UI-only.** If we want near-real-time signals we would be
polling `/api/v1/people?months=1&sortBy=unlockedAt` or similar on a schedule ourselves.

### Key response schemas (exact field names)

`GET /api/v1/people` → `data[]`:
```
id, name, personState, primaryState, rank, loanCount, totalVolume, averageLoanSize,
preforeclosureCount, ownershipCount, mortgageCount, regionId, regionName,
linkedMortgageCount3Mo, linkedMortgageCount6Mo, linkedMortgageCount12Mo, previousExits3y,
topLenders[{id, name, domainName, totalVolume}], mostFrequentMortgageCity,
mostFrequentMortgageCounty, shortTermLoanPct, longTermLoanPct, yearsActive, firstLoanDate,
isAttorneyOrTitleAgent, isLikelySupportStaff, unlockedAt, unlockedBy,
entities[{id, name, state}], mailingAddressId, mailingAddress
+ totalCount, nextPage
```

`GET /api/v1/person/{personId}` → `person`:
```
id, name, state, regionId, mortgageCount, deedCount, satisfactionCount, ownershipCount,
ownershipRecordCount, preforeclosureCount, aliasCount, linkedMortgageCount3Mo,
linkedMortgageCount6Mo, linkedMortgageCount12Mo, currentExposure, firstBankDate,
firstCreditUnionDate, firstMortgageBankerDate, firstPrivateMoneyDate, firstAgencyDate,
firstInsuranceCompanyDate, firstDebtFundDate, firstServicerDate, firstGovernmentLenderDate,
firstAnyLenderDate, nameCommonnessScore
aliases[{id, name, signatureCount, state}]
```
Note `nameCommonnessScore` — their own disambiguation-confidence signal. And the `first*Date`
family is a ready-made "has this borrower graduated from hard money to bank debt?" feature.

`GET /api/v1/person/{personId}/mortgages` → `data[]` (the loan-history record, 50 fields):
```
id, countyName, countyState, countyDocumentId, recordingDate, mortgageAmount,
lenderName, lenderId, lenderDomainName, lenderAliasName, lenderType, borrowerNames,
satisfactionDate, loanTermMonths, maturityDate, addressesIds, entityBorrowerIds,
latitude, longitude, city, zipCode, regionName, isBusinessPurpose,
propertyUseCategory, propertyUseSubcategory, borrowerAddress, borrowerAddressId,
lenderAddress, lenderAddressId, satisfactionId,
loanStatus: enum(satisfied | superseded | foreclosed | <open>),
preforeclosureId, assignmentId, deedId, isRefinance, isExtension,
loanPurpose: enum(purchase | refinance | extension | <blank>),
deedConsideration, portfolioGroupId, isPortfolioDuplicate, dataSource,
mlsSaleListingDate, mlsSaleRemovalDate, mlsSalePrice, mlsSaleStatus, mlsSaleDom,
mlsRentListingDate, mlsRentRemovalDate, mlsRentPrice, mlsRentStatus, mlsRentDom,
propertyAddresses[], entityBorrowers[], otherPeople[], preforeclosures[]
```
Aggregate variant returns `{totalCount, totalVolume, avgAmount}`.

⚠️ **`loanPurpose` is only `purchase | refinance | extension`.** There is **no bridge, fix&flip,
DSCR, or construction classification** anywhere in the loan record. The nearest proxies are
`lenderType: "Private Money"` (described as *"Asset-based financing for real estate investors.
DSCR, RTL, Hard Money, etc."*), `loanTermMonths`, and `isBusinessPurpose`. **Loan program is not
a first-class field — this is a real gap against our requirement.**

⚠️ **There is no interest rate field.** Amount, term, and maturity only.

`GET /api/v1/person/{personId}/entities` → `data[]`:
```
id, name, state, entityType, primaryRegionName, latestTransactionDate,
mortgageCount, deedCount, satisfactionCount, currentOwnershipsCount,
sosOfficer, sosTitle, elementixSigner, elementixSignerCount,
researchLinked, researchTitle, isPrincipal
```
Those three boolean/label pairs are the provenance model — see [Task 8](#task-8--coverage-honesty-check).

---

## Task 3 — Prospecting search filters

Prospecting lives at `/people`. **The filter set changes depending on a required "Person Type"
toggle**, so there are effectively two different search products:

- **`List as borrowers`** — *"People with loan activity"* → 18 filters
- **`List as owners`** — *"People with property ownership"* → 12 filters

Filters are added from a `+ Add Filter` picker; only the enabled ones render in the sidebar.

### Borrower mode — all 18 filters

| Group | Label | Control | Values / units |
|---|---|---|---|
| — | **Person Type** *(Required)* | dropdown | `List as borrowers`, `List as owners` |
| Loan Details | **Loan Amount** | two numeric inputs, `$` | Min / Max. **Total loan volume over the window**, not per-loan (API: `amountMin`/`amountMax`, *"Minimum total loan volume (USD) over the selected window"*) |
| Loan Details | **Loan Count** | two numeric inputs | Min / Max, count of loans in the window |
| Loan Details | **Loan Duration** | dropdown | `All Durations`, `Short Term (< 3 years)`, `Long Term (≥ 3 years)`, `Unknown`, `Custom`. Custom → `loanTermMin`/`loanTermMax` in **months** |
| Location & Time | **Time Period** | dropdown | `1, 2, 3, 6, 12, 24, 36, 48, 60` months. Default 12 |
| Location & Time | **Locations** | multi-select typeahead | *"Search by State, Region, County, City, or ZIP…"* — all five granularities, incl. **ZIP**. Results annotated with type + person count (e.g. `Texas · State · 32M`) |
| Parties | **Lender Type** | multi-select, 10 options | `Private Money` *(Asset-based financing for real estate investors. DSCR, RTL, Hard Money, etc.)*, `Bank`, `Credit Union`, `Debt Fund`, `Agency`, `Insurance Company`, `Mortgage Banker`, `Servicer`, `Government`, `Unknown` |
| Parties | **Top Lenders** | include/exclude lender picker | **This is the named-lender filter.** API: `includeTopLenderIds` / `excludeTopLenderIds` — *"Include only people whose top 3 lenders include any of these lender IDs"* |
| Parties | **Business Purpose** | tri-state | true = business purpose, false = personal, omit = any |
| Parties | **Previous Exits (3y)** | two numeric inputs | *"Projects sold or refinanced in the last 3 years."* API note: *"a sale or a business-purpose refinance/stabilization on properties acquired in the last 3 years. **Fixed 3-year window, independent of the time-period selector.**"* |
| Borrower | **First Loan** | min/max | `experienceMin`/`experienceMax`, enum **1–10 years active**. Capped at 10. |
| Borrower | **Negative Remarks** | boolean | *"Foreclosures associated with the person"* |
| Borrower | **Unlock Status** | dropdown | `all`, `unlocked`, `not_unlocked`, `voided` — *"Scoped to your organization"* |
| Borrower | **Hide Intermediaries** | multi-select | `others` (principals — default), `supportStaff`, `legalProfessionals`. Default hides intermediaries. |
| Property | **Property Type** | multi-select | Values from `GET /api/v1/property-types`; subtypes from `/property-subtypes` |
| Borrower | 🚩 **Spanish Names** | boolean | *"Spanish-origin names."* API `hasHispanicName`: *"Filter to people whose surname is likely Hispanic/Spanish"* |
| Borrower | 🚩 **Gender** | dropdown | *"Estimated gender."* API `gender`: `male` \| `female` — *"inferred gender based on first name"* |

API-only parameters not exposed in the UI: `lenderId` (single lender, exact), `personIds[]`,
`sortBy` (`loanCount \| totalVolume \| previousExits3y \| unlockedAt`), `sortOrder`, `scope`.

### Owner mode — all 12 filters

| Group | Label | Control | Notes |
|---|---|---|---|
| — | **Person Type** *(Required)* | dropdown | `List as owners` |
| Location & Time | **Time Period** | dropdown | *"Window for buy/sell activity"* |
| Location & Time | **Locations** | typeahead | State / county / city / ZIP |
| Property | **Activity Value** | `$` min/max | *"Total buy + sell value in window"* |
| Property | **Properties Owned** | numeric min/max | *"Current portfolio size (point in time)"* |
| Property | **Buy Count** | numeric min/max | *"Acquisitions in the window"* |
| Property | **Sell Count** | numeric min/max | *"Dispositions in the window"* |
| Property | **Net Change** | numeric min/max | *"Net buys minus sells in window"* |
| Property | **Purchase Financing** | dropdown | *"Cash buyers vs mortgage-backed buyers"* |
| Property | **Property Type** | multi-select | Residential, commercial, etc. |
| Parties | **Business Purpose** | tri-state | Real person or operating entity |
| Borrower | **Unlock Status** | dropdown | Contact info unlock status |
| Borrower | **Hide Intermediaries** | multi-select | Attorneys, title agents etc. |

Note: **Spanish Names, Gender, Negative Remarks and First Loan/experience are borrower-mode only.**

### Against your specific requirements

| You asked for | Available? | How |
|---|---|---|
| Loan count | ✅ | Loan Count min/max |
| Loan size | ⚠️ **Aggregate only** | "Loan Amount" is *total volume over the window*, not per-loan size. Per-loan filtering only by post-processing `/person/{id}/mortgages`. |
| Loan type / program | ❌ | No bridge/fix&flip/DSCR/construction field. Proxies only: Lender Type = Private Money, Loan Duration, Business Purpose. |
| **Lender name** | ✅ | "Top Lenders" include/exclude (limited to the person's **top 3** lenders). API `lenderId` for exact single-lender. |
| Loan date range | ⚠️ **Preset windows only** | 1/2/3/6/12/24/36/48/60 months back from today. **No arbitrary from–to date range.** |
| Property count | ✅ | Owner mode → Properties Owned |
| Portfolio value | ✅ | Owner mode → Activity Value; result columns Total Value / Avg Value |
| Property type | ✅ | Both modes |
| Holding period | ❌ as a filter | Visible as a column (`Status: "Owns - 7 d"`, Start/End Date) but not filterable |
| Geography — state | ✅ | |
| Geography — metro | ✅ | "Region" (e.g. `Dallas-Fort Worth, TX`, `Houston, TX`) |
| Geography — county | ✅ | Format `Name\|ST` |
| Geography — **ZIP** | ✅ | Yes, ZIP-level |
| Experience level | ⚠️ | First Loan / years active, **enum 1–10 only** — everything ≥10 years collapses to one bucket |
| First-time vs seasoned | ⚠️ | Derivable from Loan Count + First Loan; no dedicated flag |
| Recent activity window | ✅ | Time Period |
| Acquisition vs disposition | ✅ | Owner mode → Buy Count / Sell Count / Net Change |
| Entity count | ❌ | Not a filter. Returned as `entities[]` per person and as a "Person Entities" column. |
| Entity state of formation | ❌ | Not a filter. Present per-entity in results (`state`). |
| **Verified contact exists** | ❌ **Important** | "Unlock Status" filters on *whether **we** have already unlocked them* — not on whether a contact exists in their data. **There is no "contactable only" filter.** You cannot pre-qualify a list for reachability before spending credits. |
| Negative / risk filter | ⚠️ | Only "Negative Remarks" (boolean, foreclosure-associated). **No separate default / lien / NOD filter** — those appear on profiles but are not searchable. |

---

## Task 4 — The search I ran

**Query used** (nearest equivalent — noting the substitutions):

- Person Type: **List as owners** *(needed for property count; borrower mode has no property-count filter)*
- Locations: **Texas** (State)
- Properties Owned: **Min 5**
- Time Period: **12 Months** — in owner mode this window governs **buy/sell activity**, so this is
  literally "owners with 5+ properties who transacted in TX in the last 12 months"
- Lender Type: cleared

**Total result count shown: `87,169 Results`**

Reference points from the same session: TX + 12mo, no other filter = 407,739 owners. The
borrower-mode analogue (TX, 12mo, 5+ **loans**) = 8,081.

### Result table — exact column headers

`Owner` · `Properties Owned` · `Buys` · `Sells` · `Net` · `Total Value` · `Avg Value`

Column picker offers 13 total — the 7 above plus `Region`, `Top City`, `Top County`,
`Mailing Address`, `Unlocked Date`, `Unlocked By`.

### Example rows, verbatim

```
Justin Lynch   TX          | 989   | 724   | 31  | +693 | $5.5M | $7.3k
Wesley Woods   TX  🚩3     | 1,032 | 1,537 | 925 | +612 | $3.0M | $1.2k
Brian Bluffington TX       | 1,129 | 405   | 2   |      |       |
Tara Cardoza   TX          | 1,852 | 602   | 248 |      |       |
```

The red 🚩 badge next to a name is the negative-remark count, shown inline in the result list.

### Contact info in the list

**Not visible, and not revealable from the list.** No phone/email column exists in either mode's
column picker. You must open the profile and unlock there — i.e. **there is no bulk reveal from
the results grid in the UI.** (Bulk reveal exists only through the export path, which is disabled
on this trial, or through the API one person at a time.)

### Credit warning

The reveal button on the profile reads **`Get Contact Info`** with the subtitle
**"Trial active · 500 unlocks remaining"**. That running balance is the only warning surfaced
before the click. Whether a confirmation dialog follows is **not captured** — see
[Open gap](#open-gap).

**Export button state:** the export icon is present on every table but greyed, tooltip
**"Export (disabled)"** — on People, Owners, Companies, and every profile sub-tab.

---

## Task 5 — Full investor profile record shape

Profile walked: **Wesley Woods**, `app.elementix.com/person/365268d2-0db1-5906-8265-39b6e28cb578`
(TX, 818 loans, $228M volume, 3 negative remarks — chosen for maximum surface area).

### Page chrome

| Element | Value seen |
|---|---|
| Name + affiliation | `Wesley Woods @ 🏢 Homeward` — a company affiliation is rendered inline in the H1 |
| State selector | dropdown, `Texas` — **the entire profile is scoped to one state at a time** |
| Cross-state notice | *"Name seen in 11 other states"* (API: `/person/{id}/cross-state`) |
| Alerts | 🔔 bell icon (per-person alert subscription) |
| Print | 🖨 icon |
| Tabs + counts | `Overview` · `Entities 19` · `Properties 3.6K` · `Mortgages 1.1K` · `Deeds 2.6K` · `Foreclosures 3` |

### Risk banner (top of Overview)

> 🚩 **Person has 3 negative remarks**
> Latest: **Lis Penden Filing - Foreclosure** · **06/02/2026** · **(2mo ago)** · *Click to see all*

### Overview cards

| Card | Fields |
|---|---|
| **Contact** | Locked. Blurred skeleton + `Get Contact Info` + *"Trial active · 500 unlocks remaining"* |
| **Mortgage Exposure** | `$194M` headline; `↑ 127.7% compared to Q3 2025`; stacked area chart split into legend keys **`3yr+ term` / `< 3yr term` / `Unknown term`** |
| **Per-entity exposure breakdown** | Each entity with its own open-debt figure, e.g. `Purchasing Fund 2019 1 LLC $220M`, `Purchasing Fund 2023 1 LLC $120M`, `Purchasing Fund 2021 1 LLC $87.5M`, `Bakw LP $640K`, `Estate Of Anthony Wayne Wood $0` |
| **Entity Network** | Force-directed graph of people + entities with $ labels; *View full network* |
| **Top Lenders** | Time selector (`All Time`); rows = logo, lender name, **lender-type badge**, bar, `$ (count)`: `RWA Group · Private Money · $120M (445)`, `HouseMax Funding · Private Money · $88.0M (260)`, `Backflip · Private Money · $41.7M (149)` |
| **Associated Entities** | `Name` · `ST` · `Last transaction MM/DD/YYYY` · **provenance chip** `✎ Signature x218` · *+ 14 more entities · See all* |
| **Map** | Choropleth of activity concentration |

### Entities tab

Explanatory text, verbatim — this is the provenance statement:

> "Entities can be associated with a person by **state level records (Secretary of State
> officers)**, **county level records (signatures on documents related with the entity)**, and
> **research data**."

Table + Network Graph views. Columns:

`Latest Transaction` · `Entity Name` · `Primary Region` · **`Sources`** · `Mortgages` · `Deeds`

```
08/05/2026 | Purchasing Fund 2023 4 LLC  TX | Dallas-Fort Worth, TX | Signature x14  | 23  | 52
08/05/2026 | Purchasing Fund 2024 1 LLC  TX | —                     | Signature x35  | —   | 538
08/04/2026 | Purchasing Fund 2023 1 LLC  TX | Houston, TX           | Signature x218 | 446 | 1,445
```

Underlying API fields: `sosOfficer` + `sosTitle` (the "Listed as Officer" case),
`elementixSigner` + `elementixSignerCount` (the "Signed for x N" case), `researchLinked` +
`researchTitle` ("Research Confirmed"), plus `isPrincipal` and `entityType`.

⚠️ **Formation date and entity status are not present** — not on the tab, not in the entities
response schema. Only `latestTransactionDate`.

### Properties tab (3.6K)

`Address` · `Deeded Owner` · `Start Date` · `End Date` · `Status` · `Transfer` · `Financing` · `Purchase Price`

```
12006 El Sendero St, San Antonio, TX 78233 | Purchasing Fund 2021 1 LLC TX | 08/04/2026 | — | Owns - 7 d | — | No mortgage | —
706 Clearview Dr, San Antonio, TX 78228    | Purchasing Fund 2023 2 LLC TX | 08/03/2026 | — | Owns - 8 d | — | No mortgage | —
```

`Status` encodes holding period as an elapsed string (`Owns - 7 d`). Purchase price is frequently
blank in these rows. **No assessed/market value or property-type column here** (property type
lives on the loan record as `propertyUseCategory`/`propertyUseSubcategory`).

### Mortgages tab (1.1K) — the loan history

Default columns: `Date` · `Amount` · `Status` · `Lender` · `Borrowers` · `Addresses` · `Maturity Date`
Footer: `Total $332M · avg $302K`. A map header shows `1.0K of 1.0K points`.

```
08/04/2026 | $149k | Open | HouseMax Funding | Purchasing Fund 2021 1 LLC TX | 12006 El Sendero St, San Antonio, TX 78233 | 08/01/2027
08/04/2026 | $394k | Open | HouseMax Funding | Purchasing Fund 2021 1 LLC TX | 3933 Clear Water Ln, Nevada, TX 75173     | 08/01/2027
08/03/2026 | $324k | Open | RWA Group        | Purchasing Fund 2021 1 LLC TX | ...                                       | ...
```

Full column picker — **44 columns**, grouped:

- **(default)** Date, Amount, Status, Addresses
- **Location** — County, City, ZIP Code, State, Region Name
- **Parties** — Lender, Lender Alias, Lender Domain, Lender Type, Borrowers, Other People, Borrower Address, Lender Address
- **Loan Details** — Maturity Date, Business Purpose, Property Use, Property Use Subcategory, Loan Term, Loan Purpose, Purchase Price
- **Documents** — County Doc ID, Satisfaction Link, Satisfaction Date, Foreclosure Link, Assignment Link, Deed Link, Image Available
- **Other (MLS)** — Sale Listed, Sale Removed, Sale Price, Sale Status, Sale DOM, Rent Listed, Rent Removed, Rent Price, Rent Status, Rent DOM

`Status` maps to `loanStatus`: open / `satisfied` / `superseded` / `foreclosed`.
**No rate column. No loan-program column.** MLS sale/rent listing history is a genuinely useful
addition I hadn't expected — it gives you DOM and list price alongside the debt.

### Foreclosures tab (3)

`Recording Date` · `Filing Type` · `Mortgage Amount` · `Current Lender` · `Plaintiffs` · `Defendants` · `Addresses`

```
06/02/2026 | Lis Pendens             |        | | | Purchasing Fund 2024 1 LLC TX | 411 Sodbury CT, Roanoke, TX 76262
03/12/2019 | Notice of Trustee Sale  | $320k  | | | Bakw LP TX                    | 2501 W William Cannon Dr #209, Austin, TX 78745
08/13/2018 | Notice of Trustee Sale  | $320k  | | | Bakw LP TX                    | 2501 W William Cannon Dr #209, Austin, TX 78745
```

Filing types seen: `Lis Pendens`, `Notice of Trustee Sale`. Mechanics liens and tax liens exist
as separate record types in the API (`/entity/{id}/liens`, `/mechanics-lien/{id}`,
`/tax-lien/{id}`) but **are not surfaced as a person-profile tab** — they hang off entities and
companies only.

### Contacts — what we know, and what we don't

From the export schema: `includeContactData` — *"Include contact enrichment data **(phone, email,
LinkedIn)**."* That is the documented extent of the contact payload.

The unlock is **asynchronous**: `POST .../contact` returns a job (`QUEUED | RUNNING | COMPLETED |
ERROR`), and `GET .../contact` returns `job.result` typed as a bare `object` — **the OpenAPI
document does not specify the contact record's internal shape.** So field-level detail (carrier,
line type, deliverability, confidence) cannot be confirmed from the spec.

**What is confirmable, and is a finding in itself:**

> Searching the entire 742 KB OpenAPI document for `dnc`, `tcpa`, `litigat`, `carrier`,
> `lineType` / `line_type`, and `deliverab` returns **zero matches for every one of them**.

**There is no DNC flag, no TCPA/litigator flag, no line-type (mobile vs landline) indicator, and
no email deliverability score anywhere in the documented API.** Nothing in the UI suggests
otherwise. For a cold-calling programme this is the most consequential absence in the whole
review: **TCPA scrubbing would be entirely on us**, as a separate vendor and a separate cost, and
the mobile/landline distinction that determines whether autodialer rules bite is not provided.

### Confidence / verification indicators present

- `sosOfficer` / `elementixSigner` / `researchLinked` — provenance of each entity link (see Task 8)
- `elementixSignerCount` — *how many* documents the signature match rests on (`x218` is strong; `x1` is not)
- `nameCommonnessScore` — disambiguation risk for the person record itself
- `isAttorneyOrTitleAgent`, `isLikelySupportStaff` — intermediary detection
- `isPortfolioDuplicate` / `portfolioGroupId` — flags one loan spanning many properties, so you don't double-count
- `dataSource` on each mortgage
- `aliases[]` with per-alias `signatureCount` (OCR spelling variants)

### Freshness on the profile

**No "last updated" or "as of" timestamp anywhere on the profile.** The only recency signals are
data-intrinsic: `Last transaction MM/DD/YYYY` per entity, `Latest Transaction` column, and
recording dates on individual records. Freshness is only stated properly on the Coverage page
(`Latest Recording` per county).

---

## Task 6 — Export and bulk matching

### Export

- **Button exists on every table; it is disabled on this account.** Tooltip: **"Export (disabled)"**.
- `/exports` page: *"No exports yet — Create your first bulk export from the Companies page."* `0 Results`.
- **Row cap: `maxRecords` max 10,000** (`POST /api/v1/exports`, `minimum: 1, maximum: 10000, default: 10000`).
- **Persons per record: `maxPersonsPerRecord`, max 10, default 2** — i.e. an entity row carries at
  most 10 linked people.
- **Cost: 1 credit per person unlocked, and only for not-yet-unlocked people.** Verified live:

  ```
  POST /api/v1/exports/calculate  {tableType:"people", filters:{state:["TX"],months:12,loansMin:5},
                                   includeContactData:true, maxRecords:100}
  → {"totalAvailableRecords":8081, "totalRecords":100, "totalPersons":100,
     "creditsRequired":100, "personsToUnlock":100, "personsAlreadyUnlocked":0,
     "personsList":[{personId, personName, personState, entityName, isAlreadyUnlocked, isCompletedJob}, …]}
  ```

  `/exports/calculate` gives a **full pre-flight**: exact credit cost plus a named list of who
  would be unlocked, before committing. That is a good control surface for us.

- **Columns: user-selected** via `selectedColumns[]`, from the same per-table column pickers
  documented above (44 for mortgages, 23 for borrowers, 13 for owners, etc.).
- **34 exportable table types**: `people`, `owners`… full list —
  `entities, companies, lender-mortgages, entity-deeds, entity-mortgages, entity-preforeclosures,
  entity-properties, lender-borrowers-people, lender-satisfactions, lender-aliases,
  lender-client-flow, lender-assignments, person-deeds, person-mortgages, person-properties,
  person-preforeclosures, person-entities, lenders, assignments, people, portfolio, transactions,
  coverage, address-rental-units, address-history, company-deeds, company-mortgages,
  company-preforeclosures, company-entities, company-people, company-properties,
  company-lender-flow, entity-liens, company-liens`
- Async job lifecycle: `POST /exports` → `PENDING|PROCESSING|COMPLETED` → `GET /exports/{id}/status`
  → `GET /exports/{id}/data`, with `POST /exports/{id}/retry`.

⚠️ **Note the asymmetry:** the export *button* is disabled in the UI, but
`POST /api/v1/exports/calculate` answered normally over the session cookie with no
`personEnrichmentGate` block. Whether `POST /api/v1/exports` itself would return
`EXPORT_ACCESS_DENIED` is **untested** — I did not fire it, since a successful call would have
created a job and spent 100 credits. Worth asking them to confirm what the trial actually gates.

### Bulk match / list upload — **yes, but limited**

**Settings → Advanced → Matching** (`/settings/matching`), titled **"Match a spreadsheet"**:

> "Upload a CRM export with contact names and states. We match every row and hand back the same
> sheet with an Elementix Person ID column, ready to re-import into your CRM."
>
> "Names and states are all we need. CA or California both work, split first and last name
> columns are fine, and every other column comes back untouched."

| | |
|---|---|
| Format | **CSV** — drag-and-drop or Browse |
| Required columns | **Name** (or split first/last) and **State** (abbreviation or full name) |
| Returns | The same sheet **plus one column: `Elementix Person ID`** |
| Address matching | ❌ Not offered here — names + states only, despite the separate `/match/address` API |
| Row cap | Not stated in the UI |
| Credit cost | Not stated in the UI |

**This is an ID-append service, not an enrichment service.** You get back UUIDs, then you still
need one API call per ID to hydrate the record, and one unlock per person for contacts. Compared
to the "POST a list of people and get matches back" model you were hoping for, this is roughly
half the job.

### Saved searches, monitoring, alerts

- **Saved views** — `Save View` on any search; managed at Settings → Saved Views. Modal fields:
  `View name`, `Short description`, and a toggle **"Notify me with weekly updates"** (default on).
- **That toggle is the entire alerting product**: weekly cadence, no configuration of channel,
  threshold, or frequency.
- `Get Alerts` is **only enabled in borrower mode** — greyed out in owner mode and on Companies.
- Per-person alerts: 🔔 bell on each profile.
- **No webhooks. No API for alerts.** (`"webhooks": {}` in the spec.)

### CRM integrations — **GoHighLevel is natively supported**

Settings → CRM (`/settings/integrations`):

> "Connect a CRM to automatically sync unlocked contacts as leads. Once connected, every unlocked
> contact will appear in the CRM within minutes."
> - "Unlocked contacts are automatically pushed to the connected CRM as new leads"
> - "Syncing runs every few minutes — new leads appear in the CRM shortly after"
> - "By default all previously-unlocked contacts are synced retroactively. Tick 'Skip historical
>   backfill' below to start clean and only sync new unlocks going forward."
> - "Your CRM must have permissions to create and manage external apps"

| CRM | Lands as | State |
|---|---|---|
| Salesforce | Leads | `Connect CRM` 🔒 |
| HubSpot | Contacts | `Connect CRM` 🔒 |
| Close | Leads | `Connect CRM` 🔒 |
| **HighLevel (GHL)** | **Contacts** | `Connect CRM` 🔒 |

All four buttons carry a padlock — **gated on this trial** (not verified whether that's trial-only
or a paid add-on). There is a **"Skip historical backfill"** checkbox at the top.

⚠️ **The sync is unlock-triggered and one-directional.** Only *unlocked* contacts sync, and they
sync automatically once connected. Worth planning for: connecting GHL means every unlock
auto-creates a GHL contact, retroactively by default. If we ever unlock speculatively, that
pollutes the CRM.

- **Zapier: not supported.** No mention anywhere; absent from the API spec.
- **CRM Embeds** (Settings → Advanced → Embeds): iframe a read-only profile into a CRM record at
  `/embed/person/{personId}?key={embedKey}`. Step-by-step setup for **Salesforce, HubSpot,
  Dynamics 365**. Salesforce field `elementix__Elementix_Person_ID__c`. Security note, verbatim:

  > "Anyone with an embed URL can view profiles under your organization's access, so treat keys
  > like passwords and revoke any that leak."

  Embeds are read-only: *"no exports, alerts, or contact unlocks."* **No GHL embed instructions.**

---

## Task 7 — Compliance surfaces inside the product

### Business-purpose / permitted-use attestation before search or reveal

**None found.** There is no attestation gate before running a search, and none observed before
opening a profile. The reveal button presents only the remaining-credit count.

⚠️ Whether a confirmation or attestation modal appears *after* clicking `Get Contact Info` is the
one thing I did not test — see [Open gap](#open-gap). **My expectation is that there is none**
(the button carries no warning affordance, and the API's `POST .../contact` takes only
`{force: boolean}` with no purpose or attestation field) — but treat that as unconfirmed.

### In-product terms, AUP, or FCRA warning

**Absolutely none.** No terms link, no acceptable-use notice, no FCRA warning, no permitted-use
copy anywhere in the authenticated application. `/terms`, `/legal`, `/privacy` all 404.
The only outbound legal-adjacent links are `Help → help.elementix.com` and
`Updates → help.elementix.com/changelog`.

**This is a meaningful gap.** A product selling consumer-adjacent contact data for outbound
calling, with no in-product FCRA notice and no permitted-use attestation, puts the entire
compliance burden on the contract and on us.

### Anything indicating our contracted use case

**Nothing.** No order form, no plan name, no entitlement description, no use-case field. The
product knows we are "Trial account, 3 days remaining" and nothing more.

### The signed agreement — not in the product; here's what the public terms say

I could not find our Order Form, Pilot Agreement, or Cloud Service Agreement anywhere in the
application. From the **public** documents (these are *not* our signed agreement, but they tell
us what the contract will likely track):

**From the privacy notice** — verbatim:

> "Elementix is **not a consumer reporting agency**, and our products **may not be used for
> purposes regulated by the Fair Credit Reporting Act**, such as determining eligibility for
> consumer credit, insurance, employment, or housing."

> "We prohibit customers from using our data for any FCRA-regulated purpose."

Customers are "contractually prohibit[ed]" from FCRA-regulated uses and **must comply with
marketing/telemarketing/do-not-call laws** — note that the DNC obligation is pushed to the
customer, consistent with the product providing no DNC flag.

Retention: transaction/audit logs **minimum 5 years**; public-record data retained indefinitely as
historical property record. Deletion requests go to **compliance@elementix.com**, with public
records excluded from deletion.

**From the website Terms of Use** — verbatim, and note these bite hard:

> "collect, scrape, harvest, **download in bulk**, or access Public Data by any automated means"
> — prohibited

> "**resell, republish, redistribute, or make Public Data available to any third party**"
> — prohibited

> "use Public Data to **train, fine-tune, or improve any machine learning or artificial
> intelligence model**" — prohibited

> "use Public Data as a factor in establishing any individual's eligibility for **credit**,
> insurance, employment, housing, or any government license or benefit, in connection with
> underwriting insurance…" — prohibited

**Critically**, the Terms also say:

> "Access to and use of the Elementix platform, applications, APIs, and data products are governed
> **exclusively by a signed agreement… such as a Pilot Agreement or Cloud Service Agreement**."

So the scrape/bulk-download and AI-training prohibitions above are the *website* terms and
**should not** automatically be read onto API use — but they are a strong signal of the posture
the platform agreement will take.

### 🚩 The three things I'd escalate before signing

1. **`hasHispanicName` and `gender` filters.** For a lender, prospecting or segmenting on inferred
   ethnicity or gender is ECOA/Reg B and Fair Housing exposure — regardless of intent, and
   regardless of whether we use them. The fact that the API accepts them means an engineer could
   pass them without a second thought. If we proceed: block both parameters at our integration
   layer, and ask Elementix in writing whether they can disable them for our org.
2. **"use Public Data as a factor in establishing any individual's eligibility for credit."**
   Goodloan.ai is a lender. If any of this data touches an underwriting or pricing decision — even
   as an input to a score — we are outside permitted use. The line between "prospecting" and
   "pre-qualification" needs to be drawn explicitly and enforced in our systems, not just in
   policy.
3. **No DNC/TCPA/litigator flag, and the contract pushes DNC compliance to us.** Budget for a
   separate scrubbing vendor before the first outbound call, and note we won't get mobile-vs-
   landline from Elementix either.

**Action:** the signed Pilot Agreement / Order Form is not retrievable from the product. Ask
George or whoever countersigned for the executed PDF, and read the permitted-use and
data-retention clauses directly. **That document, not this review, is the decision-relevant
artifact** for the compliance question — everything above is the public posture, not our terms.

---

## Task 8 — Coverage honesty check

There *is* a Coverage page (`/coverage`) and a `GET /api/v1/coverage` endpoint, and to their
credit it is unusually candid — considerably more so than the marketing.

### The stated methodology, verbatim

> **"Processing data from 3,226 counties"**
>
> "Elementix has **national coverage** of county recorder data. **Ownership data varies by county
> and state.**"
>
> "Ownership information is determined by **signatures on recorded documents**, **Secretary of
> State records**, and **Research data**."
>
> "**Coverage strength is determined by the percentage of business entities that have been active
> in the past 5 years with ownership information.**"

That last sentence is the important one: **"coverage" here means *entity-linkage* coverage, not
document coverage.** It is a narrower claim than it first reads.

### Per-county table

`State` · `County` · `Coverage` (5-segment bar) · `Signatures` (🔴/🟢/⚪) · `SOS` · `Research` ·
`Population` · **`Latest Recording`**

```
CA | Los Angeles | ▮▮▮▮▯ | 🔴 | 🟢 | 🟢 | 10.0M | 07/31/2026
IL | Cook        | ▮▮▮▮▮ | 🟢 | 🟢 | ⚪ |  5.3M | 07/22/2026
TX | Harris      | ▮▮▮▮▮ | 🔴 | 🟢 | ⚪ |  4.7M | 07/30/2026
AZ | Maricopa    | ▮▮▮▮▮ | 🟢 | 🟢 | ⚪ |  4.4M | 08/05/2026
```

**Signature coverage is red in Los Angeles and Harris** — the two largest counties in our
footprint. Since signature analysis is the mechanism that produces *individual* ownership links
(as opposed to entity records), red there means person-level linkage in Harris County TX is
weaker than the aggregate suggests.

Status filter values: **`Live` · `Planned` · `Deprecated` · `Issue`**.

### The numbers, pulled from their own API

`GET /api/v1/coverage?scope=totals`:
```json
{"totalCounties": 3226, "totalPopulation": 326213221, "totalDocumentCount": 384805651,
 "totalEntityCount": 6987522, "totalEntityCombinedCovered": 4508516,
 "avgCoveragePct": 64.52238719248398}
```

I paged all 3,226 county rows and aggregated:

| Metric | Value |
|---|---|
| Counties processed | **3,226** |
| Average county coverage | **64.5%** |
| Entities with ownership info | **4,508,516 of 6,987,522 (64.5%)** |
| Documents indexed | **384,805,651** |
| Documents **AI-extracted** | **69,975,504 — 18.2%** |
| Counties with **any** AI extraction | **623 of 3,226 (19.3%)** |
| Counties marked **`Live`** | **582** |
| Counties marked **`Issue`** | **62** |
| Counties marked **`Planned`** | **3** |
| Counties with **no status at all** | **2,579** |
| Counties with **zero documents** | **201** |

**Freshness distribution (`latestRecordingDate`, as of 11 Aug 2026):**

| Recency | Counties | Share |
|---|---|---|
| Within 30 days | **2,133** | 66.1% |
| 31–90 days | 391 | 12.1% |
| 91–365 days | 419 | 13.0% |
| Over a year stale | **82** | 2.5% |
| **No recording date at all** | **201** | 6.2% |

So two-thirds of counties are genuinely current, and about **a fifth are stale by more than a
quarter or entirely empty.**

### A worked example of the honesty — Los Angeles County

```json
{"countyName":"Los Angeles","countyState":"CA","documentCount":8646635,
 "aiExtractedDocuments":0,"personCount":88873,"latestRecordingDate":"2026-07-31",
 "population":10014009,"publishedStatus":"Issue",
 "publishedText":"California Public Records Act - No Document Images Online",
 "entityCount":107848,"entitySosCovered":75796,"entityElementixCovered":730,
 "entityResearchCovered":8135,"entityCombinedCovered":83149,
 "entitySosCoveragePct":70.28,"entityElementixCoveragePct":0.68,
 "entityResearchCoveragePct":7.54,"entityCombinedCoveragePct":77.10,"rank":1}
```

They flag LA as `Issue`, name the cause (*"California Public Records Act - No Document Images
Online"*), and report **0 AI-extracted documents and 0.68% signature-based entity coverage**. LA's
77% combined coverage is carried almost entirely by Secretary of State filings. **That is a
genuinely honest disclosure** and it tells you exactly what you would and wouldn't get there.

### Verified vs inferred ownership links — yes, clearly distinguished

Three independent mechanisms, each separately flagged on every entity link, both in the UI
(`Sources` column, e.g. `Signature x218`) and the API:

| Mechanism | API fields | What it means |
|---|---|---|
| **Signature** | `elementixSigner`, `elementixSignerCount` | Person's signature found on N recorded documents for that entity. The count is the strength — `x218` is near-certain, `x1` is a coin flip. |
| **Secretary of State** | `sosOfficer`, `sosTitle` | Named officer on a state filing. Registered agents and nominees are filtered out. |
| **Research** | `researchLinked`, `researchTitle` | AI/automated investigative linkage. **Weakest of the three.** |

Per-county coverage is broken out the same way: `entitySosCoveragePct`, `entityElementixCoveragePct`,
`entityResearchCoveragePct`, `entityCombinedCoveragePct`. **You can compute, per county, how much
of the ownership graph rests on inference rather than a signature or a filing** — which is exactly
the diligence question. That capability is better than I expected.

### Marketing vs. product

| Claim (elementix.com) | Product's own data |
|---|---|
| "**99%+ US Coverage**" | avg county coverage **64.5%**; 64.5% of entities have ownership info |
| "**100M+ Documents**" analysed by signature | 384.8M documents indexed, but only **70.0M (18.2%) AI-extracted**, across **623 of 3,226 counties** |
| "Signature analysis… across **250+ counties**" | Consistent — 623 counties have some AI extraction, 582 are `Live`. **This is the one claim the data supports comfortably.** |
| "**80% verified contact accuracy**, benchmarked against lender CRM data" (FAQ) | **Not verifiable in-product.** No confidence or verification score is exposed on any contact field. |
| "Signature coverage refreshes **weekly**" (FAQ) | Consistent with 66% of counties recorded within 30 days; **not directly verifiable** |
| "5.6M unique investors, 5.1M operating entities" | API reports **6.99M entities**, of which 4.51M have ownership info. Broadly consistent. |

**The honest read:** the "99%+" figure is marketing and does not survive contact with their own
coverage endpoint. But the "250+ counties" figure — the one that actually describes the
differentiated signature-analysis product — holds up, and they publish the per-county detail to
prove it. **Judge the product on the 582 `Live` counties, not the 3,226.**

---

## Open gap

**Not captured: the contact-reveal screen.** I stopped short of clicking `Get Contact Info`
because it spends one of the 500 unlock credits irreversibly and I hadn't been authorised to spend
against the account. Doing so would settle three things:

1. Whether a confirmation dialog or permitted-use attestation appears before the charge
2. The exact contact record shape — the OpenAPI document types the result as a bare `object`
3. Whether any DNC / TCPA / litigator / line-type / deliverability field appears in the *rendered*
   card despite being absent from the spec

Item 3 is the one that matters. The spec-level evidence is strongly negative, but a rendered card
is the definitive test. **One credit out of 500, on a trial expiring ~14 Aug — say the word and
I'll do it**, though the browser connection would need to be reconnected first.

---

## Sources

- [Elementix — Terms and Conditions](https://elementix.com/terms)
- [Elementix — Privacy](https://elementix.com/privacy)
- [Elementix — How We Build Ownership Intelligence](https://elementix.com/technology)
- [Elementix — FAQ](https://elementix.ai/faq)
- Elementix application, `app.elementix.com` (authenticated session, Goodloan.ai trial)
- Elementix OpenAPI 3.1 document, `app.elementix.com/api/openapi.json`
