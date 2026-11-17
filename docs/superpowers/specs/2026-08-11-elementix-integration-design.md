# Elementix → portal integration

**Date:** 2026-08-11 · **Status:** design, nothing built
**Sources:** elementix.com public site (browser-captured), authenticated recon of
`app.elementix.com` on the Goodloan.ai trial, and their OpenAPI 3.1 document
(`app.elementix.com/api/openapi.json`, 95 operations).

---

## 1. What Elementix is

An ownership-intelligence platform for **real-estate investors**. They link real
people to the LLCs/LPs/corps those people control, using three independent
mechanisms — signatures extracted from recorded document images, Secretary of
State officer filings, and automated research — then hang every recorded
mortgage, deed, property and foreclosure off that person.

The unit of value is **the person behind the entity**. Everything else in the
product is a projection of that.

---

## 2. What we get, concretely

Ten data families. **Nine of the ten are free** — searching, profile reads, and
full loan/property/entity/foreclosure history cost zero credits. Only the
contact reveal is metered.

### 2.1 Person — the investor record  *(free)*

| Group | Fields |
|---|---|
| Identity | `id` (UUID), `name`, `personState`, `primaryState`, `aliases[{name, signatureCount, state}]` |
| Volume | `loanCount`, `totalVolume`, `averageLoanSize`, `mortgageCount`, `deedCount`, `satisfactionCount`, `ownershipCount`, `ownershipRecordCount`, `preforeclosureCount` |
| Recency | `linkedMortgageCount3Mo`, `linkedMortgageCount6Mo`, `linkedMortgageCount12Mo`, `firstLoanDate`, `yearsActive` |
| Behaviour | `previousExits3y`, `shortTermLoanPct`, `longTermLoanPct` |
| Exposure | `currentExposure` |
| **Lender graduation** | `firstPrivateMoneyDate`, `firstBankDate`, `firstCreditUnionDate`, `firstDebtFundDate`, `firstMortgageBankerDate`, `firstAgencyDate`, `firstInsuranceCompanyDate`, `firstServicerDate`, `firstGovernmentLenderDate`, `firstAnyLenderDate` |
| Geography | `regionId`, `regionName`, `mostFrequentMortgageCity`, `mostFrequentMortgageCounty` |
| Lenders | `topLenders[{id, name, domainName, totalVolume}]` |
| Data quality | `nameCommonnessScore`, `isAttorneyOrTitleAgent`, `isLikelySupportStaff` |
| Links | `entities[{id, name, state}]`, `mailingAddress`, `mailingAddressId` |
| Our state | `unlockedAt`, `unlockedBy` |

The `first*Date` family is the most interesting thing in the schema and isn't
advertised: it dates each *category* of lender a borrower first used. That's a
ready-made "this borrower has outgrown hard money" signal.

### 2.2 Entities  *(free)*

`id, name, state, entityType, primaryRegionName, latestTransactionDate,
mortgageCount, deedCount, satisfactionCount, currentOwnershipsCount, isPrincipal`

Plus the **provenance triple**, which is how we judge whether a link is real:

| Mechanism | Fields | Strength |
|---|---|---|
| Signature | `elementixSigner`, `elementixSignerCount` | Strongest. The count *is* the confidence — `x218` is near-certain, `x1` is a coin flip. |
| Secretary of State | `sosOfficer`, `sosTitle` | Strong. Agents and nominees filtered out. |
| Research | `researchLinked`, `researchTitle` | Weakest — automated inference. |

**Absent:** entity formation date, entity status.

### 2.3 Loan history  *(free — 50 fields, the richest object)*

- **Money** — `mortgageAmount`, `loanTermMonths`, `maturityDate`, `deedConsideration`
- **Lender** — `lenderName`, `lenderId`, `lenderType`, `lenderDomainName`, `lenderAliasName`, `lenderAddress`, `lenderAddressId`
- **Status** — `loanStatus` (`open|satisfied|superseded|foreclosed`), `satisfactionDate`, `satisfactionId`, `preforeclosureId`, `assignmentId`, `deedId`
- **Purpose** — `loanPurpose` (`purchase|refinance|extension`), `isRefinance`, `isExtension`, **`isBusinessPurpose`**
- **Property** — `propertyUseCategory`, `propertyUseSubcategory`, `borrowerNames`, `entityBorrowerIds`, `propertyAddresses[]`, `latitude`, `longitude`, `city`, `zipCode`, `countyName`, `countyState`, `regionName`
- **MLS** — `mlsSalePrice`, `mlsSaleStatus`, `mlsSaleDom`, `mlsSaleListingDate`, `mlsSaleRemovalDate`, and the same five for rent
- **Hygiene** — `portfolioGroupId`, `isPortfolioDuplicate`, `dataSource`, `countyDocumentId`

**Absent, and it matters:** no interest rate, and **no loan-program field**.
`loanPurpose` is only purchase/refinance/extension — there is no DSCR, bridge,
fix-and-flip or construction classification anywhere. Proxies:
`lenderType = "Private Money"` (their own gloss: *"DSCR, RTL, Hard Money, etc."*),
`loanTermMonths`, and `isBusinessPurpose`.

### 2.4 Properties  *(free)*

Address, deeded owner, start/end date, holding-period status (rendered
`Owns - 7 d`), transfer, financing, purchase price. **No assessed or market
value.** Property type lives on the loan record, not here.

### 2.5 Distress  *(free)*

Preforeclosures per person: recording date, filing type (`Lis Pendens`,
`Notice of Trustee Sale`), mortgage amount, current lender, plaintiffs,
defendants, addresses. Mechanics liens and tax liens exist as first-class record
types but hang off **entities and companies only**, not person profiles.

### 2.6 Lender intelligence  *(free — the underrated part)*

`/lenders`, `/lender-search`, `/lender/{id}/stats`, **`/lender/{id}/borrowers`**,
`/lender/{id}/mortgages`, `/satisfactions`, `/aliases`, `/assignments`.

That third one is a competitor's borrower book. Combined with the person filter
`includeTopLenderIds` / `excludeTopLenderIds`, it is a sharper targeting
primitive than any of the demographic-ish filters.

### 2.7 Companies, addresses, transactions, analytics  *(free)*

Parent-company rollups (BETA), address ownership history and rental units,
17 transaction endpoints with signers, `/analytics/loan-volume`, and
`/company/{id}/lender-flow` monthly aggregates.

### 2.8 Matching  *(free, 1 request each)*

`POST /api/v1/match/person` → `{name, state}` → `{status: "exact"|"none",
match: {id, name, state}, normalized, differs: {givenNames, suffix, alias}}`.
Also `/match/address` and `/match/entity`. **One record per call — there is no
batch variant.** The POST form exists only to keep PII out of query strings.

### 2.9 Coverage  *(free)*

Per-county: coverage %, signature/SOS/research status, population,
`latestRecordingDate`, `publishedStatus` (`Live|Planned|Deprecated|Issue`).

### 2.10 Contacts  **— 1 credit per person, the only metered thing**

Documented extent: **phone, email, LinkedIn**. The unlock is asynchronous
(`POST /person/{id}/contact` → job → `GET /person/{id}/contact`), and the
OpenAPI document types the result as a bare `object`, so the internal shape is
unconfirmed.

**Confirmed absent from the entire 742 KB spec:** `dnc`, `tcpa`, `litigat`,
`carrier`, `lineType`, `deliverab` — zero matches for any of them.

---

## 3. What we do *not* get

| Expected | Reality |
|---|---|
| Batch match | One person per call. A 50k list = 50k sequential calls. |
| Webhooks / push signals | `"webhooks": {}` in the spec. Only a UI saved-view with a **weekly email** toggle. Any signal pipeline is ours to poll. |
| Loan program (DSCR/bridge/flip) | Not a field. `lenderType=Private Money` is the proxy. |
| Interest rate | Not a field. |
| DNC / TCPA / line type / deliverability | Nothing. Their contract pushes DNC compliance to us. |
| "Contactable only" filter | `Unlock Status` filters on whether *we* already unlocked someone, not whether a contact exists. **We cannot pre-qualify a list for reachability before spending credits.** |
| Arbitrary date ranges | Preset windows only: 1/2/3/6/12/24/36/48/60 months back from today. |
| Per-loan size filter | "Loan Amount" is *total volume over the window*, not per-loan. |
| Entity count / formation state as filters | Returned per person, not filterable. |
| Zapier | Not supported. |

**Coverage reality.** Marketing says "99%+ US coverage". Their own
`/api/v1/coverage` says average county coverage **64.5%**, **582 of 3,226
counties `Live`**, 62 `Issue`, 201 with zero documents, and only **18.2% of
384.8M documents AI-extracted**. Signature coverage is **red in Los Angeles and
Harris** — the two largest counties in a typical footprint. Judge the product on
the 582 live counties.

To their credit, they publish all of this and name causes (LA is flagged
`Issue`: *"California Public Records Act - No Document Images Online"*).

---

## 4. The economics that drive the design

| Meter | Trial | Consumed by |
|---|---|---|
| **Unlock credits** | 500 | Contact reveal only. 1 credit = 1 person, forever. Re-unlock is free. |
| **API requests** | 10,000 total | Every call. **This is the binding constraint, not credits.** |
| Rate limit | 1,000/min | Shared across API keys and MCP. |

Verified live: `POST /api/v1/exports/calculate` with 100 records returned
`creditsRequired: 100, personsToUnlock: 100`, plus a **named list of exactly who
would be unlocked**. That is a free, exact pre-flight — and it becomes our
budget gate.

**The design consequence:** pull and score for free, unlock late. We build the
entire targeting and ranking layer at zero marginal cost, and spend a credit only
at the moment a lead is handed to a loan officer for outreach.

---

## 5. Architecture

```
  Segment definition (our DB)
        │
        ├── GET /people?scope=count ─────────────── free · size the segment
        ├── GET /people?page&perPage (max 5000) ─── free · pull rows
        ├── GET /person/{id}/entities ───────────── free ┐
        ├── GET /person/{id}/mortgages ──────────── free ├ hydrate
        ├── GET /person/{id}/properties ─────────── free │
        └── GET /person/{id}/preforeclosures ────── free ┘
        │
   our scoring + officer assignment                free
        │
        ├── POST /exports/calculate ─────────────── free · exact cost pre-flight
        └── POST /person/{id}/contact ──────────── 1 CREDIT · unlock
        │
   push to GHL through our existing pipeline
```

### 5.1 Client layer — `sales_app/utils/elementix/client.py`

- Base `https://app.elementix.com/api/v1`, `Authorization: Bearer <key>` from env
- Token-bucket limiter at 1,000/min; backoff on `429`
- Running request counter, so we never blow a request allowance blind
- **Blocked-parameter guard** — raises on `hasHispanicName` and `gender` (§7.1)
- Structured logging of every call: endpoint, params, cost

### 5.2 Schema layer — replaces `mapping.py`

The current `mapping.py` was written blind and every constant in it is wrong
(`RESULTS_PATH`, `MATCHED_PATH = ("match","found")`, `EMAILS_PATH`…). It gets
rewritten against the real field names above. The module boundary it established
was right — scoring never learns vendor field names — so keep that.

### 5.3 Storage — new tables, **no foreign key to `Users`**

| Model | Holds |
|---|---|
| `ElementixPerson` | §2.1 snapshot + `fetched_at` |
| `ElementixEntity` | §2.2 including the provenance triple |
| `ElementixLoan` | §2.3 |
| `ElementixProperty` | §2.4 |
| `ElementixDistress` | §2.5 |
| `ElementixContact` | unlocked contacts only, `unlocked_at`, `credits_charged` |
| `ElementixSegment` | our own filter definition, versioned |
| `ElementixLead` | a person promoted into the funnel: segment, score, status, assigned officer, GHL push state |
| `ElementixCreditLedger` | every unlock — who, why, cost |

**The missing foreign key is the point.** Elementix data physically cannot join
to `FinancialStatus`, the savings calculation, or Pre-Fi. See §7.2 — for a
lender, this needs to be structural, not a policy note. A test asserts no model
in the module declares a relation to `Users` or `FinancialStatus`.

### 5.4 Commands

| Command | Cost |
|---|---|
| `elementix_size --segment=<name>` | free — `scope=count` |
| `elementix_pull --segment=<name> --limit=N` | free — hydrate |
| `elementix_score` | free — our ranking |
| `elementix_unlock --segment=<name> --limit=N [--dry-run]` | pre-flight free, then 1/person |
| `elementix_push_ghl` | free |
| `elementix_refresh` | free — weekly re-pull, diff for signals |

### 5.5 Portal surface

A new **Investor Leads** section, deliberately not reachable from the consumer
client pages:

- **List** — segment, score, loan count, total volume, current exposure, top
  lenders, last activity, contact status
- **Detail** — entities with provenance chips (`Signature x218`), loan history,
  properties, distress, exposure over time
- **Unlock contact** button — permission-gated, budget-gated, ledger-writing

### 5.6 Signals

No webhooks, so signals are ours to derive: a weekly `elementix_refresh`
diffing `linkedMortgageCount3Mo`, `previousExits3y`, `currentExposure` and new
preforeclosures produces expansion / exit / distress events.

---

## 6. What happens to the existing uncommitted code

| File | Fate |
|---|---|
| `scoring.py` | **Keep.** `normalize_entity_name` (corporate-suffix folding), email/phone normalization, and the match-rate / contact-accuracy math all survive untouched. |
| `truth.py` | **Keep.** Ground-truth construction from our own records is unchanged. |
| `cohort.py` | **Keep the discipline** — opaque refs, allow-listed submission fields — but the transport changes from a CSV handoff to per-person `POST /match/person`. |
| `mapping.py` | **Rewrite.** Every guessed constant is wrong. |
| `run_elementix_trial.py` | **Reshape.** Built around export-a-CSV-then-score-a-response. Becomes a live API harness. |

The trial harness also becomes *more* gradable than when it was written: their
`/person/{id}/mortgages[].lenderName` can be scored against our
`financial_status.lender`, which we hold for 104,989 clients.

---

## 7. Guardrails

### 7.1 Fair lending — block two filters

The API accepts **`hasHispanicName`** (*"surname is likely Hispanic/Spanish"*)
and **`gender`** (*"inferred gender based on first name"*). Both work: of 8,081
TX borrowers with 5+ loans, `hasHispanicName=true` returns 2,193;
`gender=male` 5,764.

For a lender, prospecting or segmenting on inferred ethnicity or gender is
ECOA/Reg B and Fair Housing exposure regardless of intent. An engineer could
pass either without thinking. **Hard-fail both at the client layer, with a
test**, and ask Elementix in writing to disable them for our org.

### 7.2 FCRA — the firewall

Their privacy notice: *"Elementix is not a consumer reporting agency, and our
products may not be used for purposes regulated by the Fair Credit Reporting
Act… We contractually prohibit our customers from those uses."* Their legacy
customer terms repeat it as a prohibition on using the data *"as a factor in
establishing any individual's eligibility for credit."*

We are a lender. The line between prospecting and pre-qualification has to be
drawn in the schema, not in a policy document — hence §5.3's missing foreign key.

### 7.3 TCPA — a prerequisite, not an optimization

No DNC flag, no litigator flag, no mobile-vs-landline distinction, and a contract
that pushes DNC compliance onto us. A scrubbing vendor is a hard dependency
before the first outbound call.

### 7.4 Don't use the native GHL connector

They support HighLevel natively, but the sync is unlock-triggered, one-way, and
**retroactive by default** ("all previously-unlocked contacts are synced
retroactively"). Any speculative unlock would pollute the CRM. We already own a
GHL upload pipeline; push through it and keep control of what lands.

---

## 8. Phasing

**Phase 0 — before the trial lapses (~14 Aug).** Create an API key; optionally
connect their MCP endpoint (`app.elementix.com/api/mcp`, 40 tools, OAuth,
Claude-compatible). Then, entirely free: segment sizing via `scope=count`,
a ~300-record data-quality pull, and a match-rate test of our own book through
`/match/person`. Spending credits is a separate decision.

**Phase 1.** Client + schema + blocked-parameter guard + tables. No UI.

**Phase 2.** Sync commands and scoring.

**Phase 3.** Portal UI.

**Phase 4.** GHL push and the weekly signal poll.

---

## 9. Open items

1. **The signed agreement.** Their Terms §1 says the platform and API are
   governed *exclusively* by a signed Pilot Agreement or Cloud Service
   Agreement — not by anything public. It is not retrievable from the product.
   Its permitted-use and data-retention clauses are the decision-relevant
   artifact, and everything in §7.2 is public posture until we read it.
2. **Contact record shape.** Typed as a bare `object` in the spec. One unlock
   settles it, and settles whether the rendered card carries line-type data the
   spec omits.
3. **Export gating.** The export button is disabled on the trial, yet
   `/exports/calculate` answered normally. Whether `POST /exports` returns
   `EXPORT_ACCESS_DENIED` is untested.
4. **Bulk match.** Worth asking directly whether an undocumented bulk endpoint
   exists, or whether they will raise the trial request cap enough to benchmark
   a real list.
5. **The closing product.** Our book is ~215k consumer refi and one DSCR client.
   These leads need somewhere to go — origination or a broker relationship.
