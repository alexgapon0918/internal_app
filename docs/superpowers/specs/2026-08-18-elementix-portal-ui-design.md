# Elementix Investor Search — portal UI and prospect capture

**Date:** 2026-08-18
**Branch:** `feat/elementix-portal-ui`, based on `feat/elementix-investor-search` (PR #268)
**Supersedes nothing.** Extends the read-only prototype; does not modify its client transport
beyond one addition.

---

## Why

PR #268 proved the vendor schema against a live key and shipped two working but unstyled pages.
Zaur supplied a visual design (`elementix_george.png`) and asked for three things it implies:
the design itself, a way to reach a *named* person rather than only a filtered list, and a
"Create client record" button that actually writes something.

This spec covers those three. It does **not** cover the seven-role access model or the
Clients / Processing / Team Management / Audit / Approvals nav destinations that also appear
in the mockup — those are portal-wide concerns, explicitly out of scope.

## The mockup is a layout reference, not a data reference

The supplied design was rendered before the field mapping was verified, and several of its
values contradict the live API. Build the layout; ignore these numbers.

| Mockup shows | Live API says | Field |
|---|---|---|
| Lender mix "Unclassified — private individual or IRA, 3 of 3" | `Mortgage Banker` on 14 of 16 loans | `lenderType` |
| "Status: Private money only" | `firstPrivateMoneyDate` is **null** — never used private money | `firstPrivateMoneyDate` |
| "Loans, last 12 mo: —" | **6** | `linkedMortgageCount12Mo` |
| Feb 2 2026 loan = "Refinance" | `purchase` | `loanPurpose` |
| "4 of 16 properties" | **13** properties | `/person/{id}/properties` |
| "$206,250 average loan" | $207,600 across the 16 recorded loans | derived |

`averageLoanSize` exists only on the `/people` list row, not on the detail object and not on
the search result. On a person reached by name search there is no vendor-supplied average —
compute it from the loans, or show an em-dash. Do not leave a stat tile showing another
person's number.

---

## Verified vendor contract

Everything below was observed on a live 200 on 2026-08-18 against person
`288bc70d-99a2-5634-a21e-5bb0fd136fbd` (GEORGE KARTOZIA, MD). Field names are facts; anything
not listed here is not verified and must not be relied on.

### Global name search — new

```
POST /api/v1/search      {"query": "George Kartozia"}
-> {"results": [...], "page": 1, "perPage": 15, "totalResults": 1, "totalPages": 1}
```

Result row keys: `id`, `name`, `entityType` (`"person"`), `searchText`, `weight_percentile`,
`score`, `highlightedName` (contains `<mark>` markup), `ownershipCount`,
`personCurrentExposure`, `mortgageCount`, `deedCount`, `satisfactionCount`, `state`.

The `GET /api/v1/search` variant takes `query`, **not** `q` — `q` returns HTTP 400
`VALIDATION_ERROR` naming path `["query"]`. Use POST: the vendor documents it as the
PII-safe variant, and a borrower's name does not belong in a query string or an access log.

`entityType` is present because the endpoint also returns companies and addresses. Filter to
`entityType == "person"` before rendering; a company result has no `/person/{id}` detail page
and would 404.

### Person detail

`GET /api/v1/person/{id}` → `{"person": {...}}` — **not** the `{"data": ...}` envelope every
list endpoint uses. 26 keys, including `currentExposure` (a **string**), `nameCommonnessScore`,
and the `first*Date` graduation family: `firstBankDate`, `firstCreditUnionDate`,
`firstMortgageBankerDate`, `firstPrivateMoneyDate`, `firstAgencyDate`,
`firstInsuranceCompanyDate`, `firstDebtFundDate`, `firstServicerDate`,
`firstGovernmentLenderDate`, `firstAnyLenderDate`.

`aliasCount` is returned but **no `aliases` array is present** on the detail object, and
`/person/{id}/aliases` is not an endpoint — it returns the SPA's HTML shell (a 404 disguised
as a 200-shaped response). Render the count, never a list.

### Sub-resources

| Endpoint | Envelope | Notes |
|---|---|---|
| `/person/{id}/entities` | `{data: []}` | provenance flags below |
| `/person/{id}/mortgages` | `{data: []}` | 55 keys incl. MLS block |
| `/person/{id}/properties` | `{data: []}` | 35 keys; see the grantee trap |
| `/person/{id}/preforeclosures` | `{data: []}` | **empty for every person tried — field names still unverified** |
| `/person/{id}/lender-network` | `{person: {...}, lenderConnections: [...]}` | a **third** envelope shape |
| `/person/{id}/cross-state` | `{data: []}` | empty for this person |
| `/person/{id}/associated-people` | `{data: []}` | empty for this person |

Entity provenance names, confirmed exactly: `elementixSigner`, `elementixSignerCount`,
`sosOfficer`, `sosTitle`, `researchLinked`, `researchTitle`, `isPrincipal`.

Money arrives as **strings** (`"180000.00"`, `"2000125"`). Coerce once, in `mapping.py`.

`mortgage.propertyAddresses` is a list of `{id, addressFull}` **objects**, not strings.

### Two data traps to encode

**The grantee trap.** `/person/{id}/properties` returns ownership records *linked to this
person's transactions*, not properties this person owns. George's 13 rows include
1316 Pleasant Valley Rd twice: once as his holding (ended 2024-10-27, `soldConsideration`
$395,000) and once as the **buyers'** ownership that succeeded it, with
`grantees: ["HANNAH NARCROSS", "COREY RICE"]`. Rendering that as "his property" is wrong.
Rule: a row is his holding only when `grantees` or `entityGrantees` intersects his own name
or one of his linked entity names. Everything else renders in a visually distinct
"onward sale" state.

**Silent parameter ignores.** Elementix ignores unknown query parameters without error —
`states=TX` returns Florida investors. Any new parameter must be proven to change the result
set before it is trusted. This applies to the POST body too.

---

## Architecture

Three layers, unchanged from the prototype's shape.

```
client.py    transport only. GET + (new) POST. Fair-lending guard. Request counter.
mapping.py   the ONLY place vendor field names appear. Raw dict -> plain dict.
source.py    live-or-fixture switch. Views never learn which answered.
views.py     HTTP, auth, template context.
models.py    ElementixProspect (new, managed=True)
```

### `client.py` — one addition

Add `post(path, body)` beside `get()`. It shares `_headers()`, the timeout, the retry ladder,
the request counter, and the auth-error handling. The fair-lending guard currently inspects
query params only; extend `_reject_blocked` to inspect the POST body as well, so
`hasHispanicName` and `gender` cannot reach the vendor by either route. Existing tests that
lock the guard get a POST-body twin.

Nothing else in `client.py` changes.

### `mapping.py` — corrections and additions

- `normalize_search_results(rows)` — new. Drops non-person rows, strips the `<mark>` markup
  out of `highlightedName` (never render vendor HTML unescaped), coerces
  `personCurrentExposure`.
- `normalize_person` gains the lender-graduation reading described below.
- `normalize_loans` gains the MLS block and the derived figures.
- `normalize_properties` gains `is_own_holding`, computed from the grantee rule.
- The quarantined `normalize_responses` and its four unverified constants stay quarantined.

### Lender graduation — the mockup's most wrong panel

The panel answers one question: has this borrower moved off private money onto institutional
debt? Read it off the `first*Date` family, not off a guess.

- `firstPrivateMoneyDate` null and any institutional date present → **"Institutional from the
  start"** (this is George: `firstMortgageBankerDate` 2023-12-14, no private money ever).
- `firstPrivateMoneyDate` present, later institutional date → **"Graduated to institutional"**,
  showing both dates.
- `firstPrivateMoneyDate` present, no institutional date → **"Private money only"**.
- No dates at all → **"No lender history"**.

"Still borrowing private" is the share of the last three *recorded* loans whose `lenderType`
is `Private Money`, and renders as an em-dash when fewer than three loans exist rather than
as 0%.

### MLS block and derived figures — new, not in the mockup

Both mortgage and property rows carry `mlsSalePrice`, `mlsSaleStatus`, `mlsSaleDom`,
`mlsSaleListingDate`, `mlsSaleRemovalDate`, and the `mlsRent*` equivalents. George's Bowie
property shows a $350,000 sale and a **$4,650/mo** rent listing against a $280,000 loan.

Two derived figures, both labelled **"MLS estimate"** in the UI:

- **LTV** = `mortgageAmount / mlsSalePrice`, only when `mlsSalePrice` is present and > 0.
- **Gross yield** = `mlsRentPrice * 12 / mlsSalePrice`, only when both are present and > 0.

**DSCR is not computable and must not be shown.** The feed carries no interest rate and no
payment, so any debt-service figure would require inventing a rate. `loanTermMonths` and
`maturityDate` are present, but a term without a rate does not give a payment.

Missing inputs render as an em-dash. A missing denominator must never produce 0% — a 0% LTV
reads as good news and would be a fabricated one.

### `ElementixProspect` — new model, `managed = True`

`users` and `financial_status` are `managed = False`; they belong to the calculations
pipeline. Nothing in this feature writes to them.

```python
class ElementixProspect(models.Model):
    id                 = BigAutoField(primary_key=True)
    elementix_person_id = CharField(max_length=64, unique=True)   # idempotency key
    name               = CharField(max_length=200)
    state              = CharField(max_length=2, null=True, blank=True)
    current_exposure   = DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    mortgage_count     = IntegerField(null=True, blank=True)
    ownership_count    = IntegerField(null=True, blank=True)
    entity_names       = JSONField(default=list)     # linked entities at capture time
    contact_unlocked   = BooleanField(default=False) # stays False; no credit path exists
    created_by         = ForeignKey(settings.AUTH_USER_MODEL, on_delete=PROTECT)
    created_at         = DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "elementix_prospects"
        managed  = True
        app_label = "sales_app"
```

`managed = True` deliberately — see the unmanaged-table drift that cost five straight CI runs.
One migration creates it.

The row is a **capture record, not a client**. Promotion into `users` is a separate, later,
deliberate act that this spec does not authorise.

---

## Pages

### Search (`/elementix/`)

Name box at the top → `POST /search`. Results as cards showing name, state, exposure, and the
loan/ownership counts the vendor returns. A single person result renders the design's
"one match only" badge and links straight through.

The existing state-filtered `/people` prospecting list stays below it, restyled, behaviour
unchanged — including the deliberate absence of a loan-count control, because no such filter
exists on that endpoint.

Non-person results (`entityType != "person"`) are filtered out and their count reported
("3 company matches hidden") rather than silently dropped.

### Person (`/elementix/person/<id>/`)

The mockup's order: header with state chip and Elementix id, stat row, Lender graduation,
Lender mix, Linked entities, Recorded loans, Properties, Distress, Contact.

- **Stat row** — current exposure, loans last 12 mo (`linkedMortgageCount12Mo`), average loan
  (computed from loans, em-dash if none), private-money share of last 3, current ownerships
  with record count, linked entities, preforeclosures.
- **Linked entities** — the `Signature ×N` provenance chips, driven by `elementixSignerCount`
  / `sosOfficer` / `researchLinked`. An entity with no provenance flag gets the warning chip,
  not a green one.
- **Recorded loans** — full table, not truncated: date, amount, lender, lender type, purpose,
  business-purpose flag, satisfaction date, property, and the MLS/LTV columns. Satisfied loans
  are visually distinct from open ones; the sum of open loans should reconcile to
  `currentExposure` (it does for George: $2,000,125 exactly), and a mismatch renders a quiet
  note rather than being hidden.
- **Properties** — all rows, with onward sales marked per the grantee rule.
- **Distress** — `preforeclosureCount` and the table. Since the endpoint has returned empty for
  every person tried, the empty state says "none returned" rather than "none exist".
- **Contact** — rendered disabled, with the design's wording. No unlock path is built. There
  is no DNC/TCPA/line-type data in this vendor's feed at all, so an unlock is a compliance
  decision, not a button.

### Styling

One `static/css/elementix.css`, loaded by these two templates only, sitting on top of
Bootstrap 4.5. No base-template extraction, no change to the other seven navbars — the blast
radius stays inside the feature.

The existing portal navbar is kept. The mockup's role switcher and extra nav items are not
built.

**Django `{# ... #}` comments spanning multiple lines render as visible text on the page.**
Only single-line `{#` works; use `{% comment %}`. Two tests already guard this; the new
template is added to their coverage.

---

## Error handling

Unchanged in principle: only an auth failure falls back to fixtures, and fixture data is
labelled on every screen it reaches. A timeout or a 5xx surfaces as an error — a prototype
that silently shows invented data is worse than one that shows nothing.

New cases:

- Search returns zero results → empty state distinguishing "no match" from "the key is dead",
  using the free `/coverage` ping.
- Search returns only companies → explicit message, not an empty list.
- Create-record on an id already captured → 200 with "already captured", not a duplicate row
  and not an error.
- Create-record while unauthenticated → the standard login redirect.

## Testing

Extends the existing 99. All new tests use recorded payloads; none hit the network.

- `client`: POST transport, retry ladder, auth error, request counter, and the fair-lending
  guard rejecting a blocked key in the **body**.
- `mapping`: search normalisation incl. `<mark>` stripping and company filtering; the four
  lender-graduation branches; LTV and gross yield including the missing-`mlsSalePrice` case
  asserting an em-dash and **not** zero; the grantee rule against George's real duplicated
  Pleasant Valley rows.
- `views`: search POST renders; person page renders every section; create-record requires
  login, is idempotent on the Elementix id, and — asserted explicitly — writes no row to
  `users` or `financial_status`.
- `templates`: the multi-line-comment guard extended to the new markup.

## Out of scope

The seven-role access model. The Clients / Processing / Team Management / Audit / Approvals
nav. Contact unlock and any credit spend. Promotion of a prospect into `users`. Phase 2 sync
commands and the GHL push.

## Still blocking, unchanged

The closing product. Every one of George's 16 loans is `isBusinessPurpose: true`, borrowed by
an LLC, from non-QM lenders. GoodLoan originates no business-purpose loans. This spec builds
the capture; it does not answer what we close these leads into. The signed Pilot / Cloud
Service Agreement is likewise still outstanding.

## The nav link is deliberately absent (2026-08-20)

`Investor Search` was added to eight shared navbars (`add_new_client`,
`bulk_pdf_generation`, `enriched_data`, `property_detail`, `soft_pull`,
`user_detail`, `user_edit`, `user_list`) and then **removed again before the
merge**. The Elementix trial ended: every endpoint now answers

    403 {"error":"Active subscription required. Please upgrade to access the
    API.","code":"ENTITLEMENT_REQUIRED"}

including the free ones that were verified working on 2026-08-18. With no
entitlement, no `ELEMENTIX_API_KEY` on the environment, and contact unlock
unwired, the link would put a dead end in front of every rep on the floor.

The pages still exist and still work at `/elementix/`, `/elementix/person/<id>/`
and `/elementix/captured/`, so the feature is reachable by URL for anyone
evaluating it. **Restore the eight links in one commit once the subscription is
live** -- the block is identical in every file:

    <li class="nav-item">
        <a class="nav-link" href="{% url 'elementix_search' %}">Investor Search</a>
    </li>
