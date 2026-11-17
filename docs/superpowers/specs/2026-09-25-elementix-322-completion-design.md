# EXSTNGIMPL-322 — Investor Search completion

**Date:** 2026-09-25
**Ticket:** EXSTNGIMPL-322 (Story, parent EXSTNGIMPL-351 Portal 2.0, reporter jane)
**Branch:** `feat/EXSTNGIMPL-322-investor-completion`, cut from `origin/main`
**Status:** design agreed, not yet implemented

## Why now

Two things changed on 2026-09-23 that unblocked this ticket.

**jane answered the closing-product question**, open since August and the gate on
whether any of this was worth shipping: *"They borrow through companies against
real estate, we can lend to companies against real estate."*

**jane re-shared the spec prototype** as a Jira attachment (id 14149,
`GoodLoan-Investor-Enrichment.html`, 1.27 MB) after the original artifact link
returned "not found". It contains the vendor data that was never in our repo:
`ELX_ROWS` (25 real search rows, including both ADAM PAIGEs) and `ELX_FILES`
(6 detail files). This makes the acceptance criterion "verify with the two ADAM
PAIGEs" checkable **offline, without the vendor subscription**.

The subscription is still dead — `403 ENTITLEMENT_REQUIRED`, re-verified
2026-09-25 on both `GET /people` and `POST /search`. Everything in this design
is deliberately buildable and testable without it.

## What already exists

Live in production since 2026-08-21 (`app-91f8`): `/elementix/` search,
`/elementix/person/<id>/`, `/elementix/captured/`, the capture POST, the
`elementix_prospects` table (migration `0027`, applied to prod 2026-08-20,
0 rows), ~220 tests, and a read-only admin. Nav links are deliberately absent
from all 8 shared navbars, so the feature is reachable only by typing the URL.
Contact unlock renders disabled.

The person page **already renders** recorded loans, linked entities with
provenance chips, properties (with the grantee/onward-sale trap handled),
distress rows and lender graduation. `mapping.entity_provenance()` already
extracts `signer_count` and `sosOfficer`. Much of section 4 below is relocating
tested rendering rather than writing it.

## Decisions taken

| # | Decision | Chosen | Rejected |
|---|---|---|---|
| 1 | Where a created client lands | Keep `elementix_prospects`; add an explicit promotion into `users` | Writing straight into `users`; unioning two tables in the Clients list |
| 2 | DSCR sheet | In scope, but as the vendor portfolio + vesting analysis | Porting the prototype's modelled ratios |
| 3 | Role gating | Django permission + two Groups | A `role` field on `InternalUser`; reusing `department` |
| 4 | Fuzzy name search | Keep it alongside the state list | Dropping it to match the ticket letter-exact |
| 5 | Enrichment on creation | AC 8 wins — nothing invented | The prototype's `fakeEnrich()` |
| 6 | Promotion UX | Single click, no confirm dialog | Confirm step |

### Why the DSCR ratios are not being built

The prototype shows "Blended DSCR", "New DSCR" and a max-loan-by-DSCR figure.
Reading `dscrData()`, every input is generated from a hash of the person's name:

```js
const h = hashStr(c.name + '::dscr');
const value = 240000 + (dh % 13) * 12000;
const rent  = Math.round(value * (0.0072 + (dh % 9) / 4000) / 25) * 25;
const pitia = Math.round(rent / (1.15 + (dh % 70) / 100));   // DSCR 1.15-1.84 by construction
```

This is demo scaffolding, and the prototype itself hides it in our case.
`viewDscr()` guards:

```js
// Before a pull there is nothing to model - dscrData would generate values,
// rents and a ratio per door out of a name hash. So the DSCR tab shows the
// vendor's own portfolio instead...
if (c.elxName && !c.softPulled) return vendorPortfolioHTML(c);
```

An investor created from the feed and not soft-pulled is exactly that state.
This also matches what we verified against the live API in August: the feed
carries no interest rate, therefore no payment, therefore no DSCR. The prototype
states the same thing on screen — *"this feed carries none of the three - they
arrive with the appraisal and the Form 1007."*

## What gets built

### A. Permission gate

One new permission, `can_access_investor_search`, declared on
**`InternalUser.Meta.permissions` in `auth_app`**, beside the existing
`can_delete_client` and `can_access_bulk_pdf_generation`. Two Groups
(`Elementix Manager`, `Elementix Admin`) hold it, assignable from the Django
admin.

**It cannot be declared on `ElementixProspect`.** Verified against prod
2026-09-25: `auth_permission` exists in `django-internal-users` and **does not
exist in `goodloan`**. `sales_app` migrates against `default` (goodloan), so
`create_permissions` would have nowhere to write the row and the permission
would simply never exist in production. Under `TESTING` both aliases point at
one database with routers disabled, so a `sales_app` permission passes the
entire suite and fails only in prod — the same trap as the cross-database FK in
`0027`.

This means one migration against `django-internal-users`
(`auth_app/0008`), which is `AlterModelOptions` only — **no schema change**, and
exactly how `0006` added the two existing permissions.

All four views gain the check. AC 1 requires it "in the query/render, not just
by hiding nav", so the prospects list filters its queryset under the same
permission rather than relying on the view decorator alone.

`InternalUser` is unchanged. It keeps its free-text `department` and its two
existing custom permissions; this follows that house pattern.

### B. `sales_app/utils/elementix/vesting.py`

A pure function over entities we already normalise. A DSCR note is written to an
entity, so the question a rep needs answered is which entity can evidence
signing authority. Entity size is not the signal; recorded signature count is.

```
signer_count >= 100 and sos_officer  ->  "Can evidence"
signer_count >= 100                  ->  "Signature only"
otherwise                            ->  "Too weak to vest"
```

Ranked by mortgage count, top 6 rendered, with the remainder stated explicitly
("Top 6 of 13") rather than silently truncated. No I/O, no vendor call.

### C. Promotion

A new POST-only `elementix_promote_prospect` view. Single click, no confirm
dialog. Idempotent on `promoted_user_id`, the same way capture is idempotent on
`elementix_person_id`.

It writes exactly one `users` row:

- `first_name` / `last_name` split from the vendor name; `state` from the row.
- `address`, `city`, `zip_code`, `email`, `phone_number` left **empty**. The feed
  carries properties the investor lent against, never their residence, and
  contact sits behind the metered unlock. `zip_code` being genuinely NULL
  depends on the DDL fix in hazard 1 — until that lands, promotion cannot be
  enabled at all.
- **No `financial_status` row is written at all.**

That last point is how AC 8 is enforced structurally rather than by convention.
There are no FICO, savings, balance or utilisation figures to invent because the
row that would hold them does not exist.

Migration **`0043`** (both `main` and `beanstalk` are at `0042`, and `0042` is
the applied leaf in prod) adds three columns to `elementix_prospects`:

| Column | Type | Note |
|---|---|---|
| `promoted_user_id` | int, null | the created `users.user_id`; also the idempotency key |
| `promoted_at` | datetime, null | |
| `promoted_by` | varchar(254) | **username string, not a FK** |

`promoted_by` must be a plain varchar. `internal_user` lives in
`django-internal-users`, a different database on the same host, so a
`ForeignKey` renders `REFERENCES internal_user (...)` and fails at `migrate`
against prod with `relation "internal_user" does not exist`. Under `TESTING`
both aliases point at one database with no routers, so a FK passes the entire
suite and CI and breaks only in production. `created_by`,
`prefi_prequalifications.requested_by` and `household_members.linked_by` are all
varchar for this reason.

### D. Investor record page

**Not a tab.** `user_detail.html` has no tab structure — it is a flat page with
a navbar — and it is already one of the largest templates in the repo. This
becomes a dedicated page, `/elementix/client/<user_id>/`, linked from the client
detail page only when that client has a linked prospect. That keeps it a
separately testable unit and leaves `user_detail.html` alone.

It renders the existing loans, properties and distress tables plus the new
vesting card, under a fixed header stating that value, rent and a ratio are
absent and arrive with the appraisal and Form 1007.

No DSCR ratio, no max-loan figure, no eligibility verdict.

**Where its data comes from.** `elementix_prospects` stores only summary fields
at capture time — `current_exposure`, `mortgage_count`, `ownership_count` and
`entity_names` (a JSON list of names). The loan, property, distress and entity
provenance detail this page needs is **not** stored, so the page fetches it live
via `elementix_person_id`.

That is deliberate rather than an oversight: the ticket's compliance section
states *"Nothing is stored on our side, and the free endpoints spend no
credits."* Snapshotting the full vendor file into our database would contradict
it. The consequence is that **while the subscription is dead this page renders
the existing in-page `ElementixError` message**, exactly as the search and
person pages already do — not a 500, and not invented people. It comes alive
the moment the API does.

Tests do not depend on the API: they drive the page from the fixtures lifted out
of jane's attachment.

### E. Investor-feed marking

A promoted client reads as unenriched wherever it appears: an `Investor feed`
flag on the name, `—` for address, `Unlock required` for phone, and no
soft-pull-derived numbers. Per AC 8, that state must be visibly distinct from a
client who has been pulled, so that nobody calls a record with no contact data
and no credit picture.

## Hazards this must clear

Each of these has bitten this codebase before and needs a test, not an
assumption.

1. **`users.zip_code` is `NOT NULL` with a sequence default, and the test
   database disagrees.** Verified against prod 2026-09-25:

   | | prod `goodloan` | `isa_test_db` |
   |---|---|---|
   | `zip_code` nullable | **NO** | YES |
   | `zip_code` default | `nextval('users_zip_code_seq')` | none |
   | `created_at` | present, `CURRENT_TIMESTAMP` | **absent** |

   An investor from the feed has no address, so promotion would pass
   `zip_code=None` and violate the constraint — or, if the column were omitted,
   Postgres would stamp the next sequence value as that person's ZIP.

   **This is not theoretical.** `users_zip_code_seq.last_value` is **9**, and
   prod row `283262` ("Test Client", Saint Cloud FL, created 2026-05-21) carries
   `zip_code = 2`. The mechanism has already fired and corrupted a record.

   It would also pass CI: the test database has the column nullable, so the
   entire suite goes green and only production fails. This is the same shape as
   the cross-database FK bug that surfaced only at `migrate` time against prod.

   Add-Spouse survives this only because **all 225,471 existing clients have a
   ZIP** (`zip_code IS NULL` count = 0), so its `format_zip_code(...) or None`
   fallback never fires. Ours would fire every time.

   **Decision: fix the column.** The sequence default on a ZIP column is a
   schema accident, not a design. Dropping it lets NULL mean "unknown" for every
   future writer. This is DDL on the core table, so it is gated behind an RDS
   snapshot and explicit go-ahead at execution time — see Task 3 in the plan.

   Related but separate: `ZipCodeField.get_db_prep_save` rejects 1-4 digit
   values, and 8,397 rows hold a truncated ZIP from a dropped leading zero. This
   work does not touch those.
2. **`users` is `managed=False`** and carries the positional `data[]` contract.
   New model fields must stay **last**, and a promoted row must survive
   `get_user_financial_data` with no `financial_status` row.
3. **Cross-database relations.** `test_db_router.NoCrossDatabaseRelationTests`
   already walks every `sales_app` model for concrete relations into a
   `for_auth`-routed app. It must stay green over the three new columns.
4. **CI runs a hand-maintained module list** in `ci-cd.yml`. It has leaked new
   test modules twice recently. Every new test file is added to that list in the
   same commit, or it silently never runs.
5. **Migration numbering.** A branch cut from `main` once grew a colliding
   `0023` and broke `migrate` and `showmigrations` outright. `0043` is correct
   as of 2026-09-25; re-check the leaf immediately before opening the PR.

## Testing

TDD, per house style. The cases that matter are the ones a green suite would
otherwise miss:

- **Both ADAM PAIGEs**, from jane's `ELX_ROWS`: FL (4,584 loans, 13 entities)
  and AZ (523 loans) must resolve to different files, and a name-only lookup
  must fail the test. This is AC 3, now checkable offline.
- A promoted row renders with no `financial_status` and shows `—` /
  `Unlock required` — never literal `None`, never a fabricated `$0`.
- Permission denial asserted at the **queryset** level, not just the template.
- Vesting boundaries at exactly 100 signatures, with and without `sosOfficer`.
- Promotion is idempotent: twice from the same prospect yields one `users` row.
- The investor record page renders the in-page `ElementixError` message when the
  vendor is unreachable — **not** a 500, and not fixture people. This is the
  state it will actually be in on the day it ships, so it is the one path that
  must be proven rather than assumed.
- The cross-database guard stays green.

Fixtures come from jane's attachment, which cross-validates against our own
August probe: George Kartozia's `personId` (`288bc70d-…`) and exposure
(`$2,000,125`) in the prototype are identical to what the live API returned.

## Out of scope

Unchanged by this work, and still blocked:

- **Contact unlock** stays disabled. It needs credit authorisation (1 credit per
  person, forever) and TCPA consent, EXSTNGIMPL-209. The DNC half is done and
  live via EXSTNGIMPL-265.
- **Nav links** stay off until there is a working API.
- **`ELEMENTIX_API_KEY`** stays unset on Elastic Beanstalk. No key is the safe
  state: auto mode refuses to serve fixtures outside `DEBUG`, and the views
  catch `ElementixError`, so a visitor gets an in-page message rather than a 500
  or invented people.
- **DSCR ratios, pricing and eligibility verdicts** — see above.
- **CRM/GHL export and dedup** against the ~215k existing clients.

## Deployment

Build on `main`, then promote to `beanstalk` by cherry-pick onto a branch cut
from `beanstalk`. Never commit straight to `beanstalk` — merging it **is** a
production deploy. `0043` is applied to prod by hand after the merge; deploys
run `eb deploy` and `collectstatic` only, never `migrate`.

## Open question for jane

*Can* lend is not *does* lend. No business-purpose or DSCR product, pricing
sheet, rate card or broker relationship is recorded anywhere in the repo, and
the book is ~215k consumer refi plus one DSCR client. The vesting card answers
which entity can sign; it does not answer what a rep quotes. Worth settling
before the floor sees this.
