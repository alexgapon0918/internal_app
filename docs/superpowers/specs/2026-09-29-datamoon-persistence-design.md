# DataMoon enrichment: save the result onto the client record

**Date:** 2026-09-29
**Status:** approved, ready for an implementation plan
**Follows:** `docs/superpowers/plans/2026-09-28-datamoon-integration.md` (the lookup itself, live in prod since 2026-09-29 as `app-99a4`)

## The problem

The DataMoon button works and is live. It renders the vendor's answer and throws
it away: refresh the page and it is gone, and nothing lands on the client.

That was a deliberate scope call when the lookup shipped -- storing needs a
table, and this deploy pipeline does not run migrations -- but "enrich a client"
reasonably means the data ends up *on the client*, and today it does not. Every
repeat view of the same client also costs another vendor call at a price we
still do not know.

## What this does and does not do

**Does:** keep every lookup as a snapshot, show the newest one automatically
when the client page opens, and make the button a refresh that is the only
thing which spends money.

**Does not:** feed any figure into the calculations pipeline, savings, rates,
or the client-facing PDF. Vendor values sit *beside* the client's real figures
and never replace them.

That boundary is the whole safety story. DataMoon's credit estimate was wrong by
88 points on one of the five real clients checked on 2026-09-28. A number that
cannot reach a calculation cannot reach a client.

## Decisions taken (Zaur, 2026-09-29)

1. **Reference only, never feeds the math.** Saved beside the client's figures.
2. **Keep every lookup as a snapshot**, not just the latest. History not
   captured is lost forever -- the lesson from EXSTNGIMPL-312, where the
   property vendor overwrites the only copy of its own value.
3. **The page shows the saved result on load, free.** The button becomes a
   refresh and is the only thing that spends a call.

## Storage shape

Three options were weighed:

| | approach | verdict |
|---|---|---|
| **A** | one row per lookup, allowlisted fields in a **JSON column** | **chosen** |
| B | one row per lookup, a **typed column per field** | rejected |
| C | additionally store the **raw vendor payload** | **rejected on compliance** |

**A** wins because `sales_app/utils/datamoon/mapping.py` already owns which
fields are permitted, what they are called and what order they appear in. A JSON
column keeps that single source of truth, so a new vendor field needs no
migration -- which matters more than usual here, because migrations in this repo
are applied to production by hand.

**B** would duplicate the allowlist in a second place and make every vendor
change a hand-applied migration. Ad-hoc SQL over JSONB covers the querying case.

**C is refused.** The raw payload carries ECOA-sensitive fields that
`mapping.py` strips on purpose, and
`test_datamoon_mapping.AllowlistTests.test_ecoa_sensitive_fields_are_never_extracted`
exists to keep them out. Persisting the raw body would be a backdoor around our
own compliance guard. Only allowlisted fields are ever written.

## Schema

New table `datamoon_enrichments`, `managed=True`.

| column | type | notes |
|---|---|---|
| `id` | BigAutoField | |
| `user_id` | IntegerField, indexed | "FK to users.user_id" **as a plain integer, no ForeignKey** |
| `looked_up_at` | DateTimeField, `auto_now_add`, indexed | |
| `looked_up_by` | CharField(254) | username **string**, not a FK |
| `outcome` | CharField(20), choices | `matched` / `no_match` / `identity_rejected` |
| `fields` | JSONField, default dict | exactly what `mapping.enrichment_fields()` returns |
| `dnc` | JSONField, default list | flagged numbers from `mapping.dnc_numbers()` |
| `matched_first_name` | CharField(100), blank | what the vendor returned, for auditing the identity guard |

Index on `(user_id, -looked_up_at)` -- every read is "newest for this client".

### Why no ForeignKey to the client

`Users` is `managed = False`; it belongs to the calculations pipeline and the
portal reads it through a positional `data[]` contract. Thirteen existing tables
in this app reference a client as a plain `user_id` integer with a help_text
saying so. This follows that convention rather than inventing a new one.

### Why `looked_up_by` is a string

Auth lives in the `django-internal-users` database; this table lives in
`goodloan`. A cross-database ForeignKey cannot exist -- the generated
`REFERENCES internal_user (...)` fails on production with
`relation "internal_user" does not exist`. Under `TESTING` both aliases point at
one database with no routers, so a FK here would pass the entire suite and CI
and only break at `migrate` time against prod. `ApiCallLedger.created_by`,
`prefi_prequalifications.requested_by` and `household_members.linked_by` all
record staff this way, and `test_db_router.NoCrossDatabaseRelationTests` guards
it.

### Why `outcome` has three values and is not a boolean

On 2026-09-28 the phone on Victoria Lawson's file returned **Ronald** Lawson --
same surname, same street, same zip, different person -- and the identity guard
refused it. That is not the same event as "the vendor has no record of this
client". Collapsing both into `matched = False` would destroy the distinction
between *we found nothing* and *we found a household and declined to attribute
it*. One of five real matches hit this, so it is not a hypothetical.

## Write path

`views.datamoon_enrich` writes **exactly one row per vendor call**, including
misses.

Storing misses is deliberate: a miss is information, and without a row we would
pay again to rediscover the same nothing.

Rows are **not** written when no call was made -- no phone on file, quota spent,
or transport failure. Those already return before the vendor is reached, and a
row for them would misrepresent a non-event as a result.

## Read path

`views.user_detail` loads the newest row for the client and puts it in the
template context. The page renders it **server-side on load**; no fetch, no
vendor call, no cost.

The button keeps its `POST` and its existing JavaScript, and its label changes
to read as a refresh. It remains the only thing that spends.

## Display

Under the existing `estimated` provenance dot (EXSTNGIMPL-315), which already
ranks below the credit file, plus the current caption "Marketing estimates, not
verified or bureau data" and the timestamp of the snapshot being shown.

Labels, ordering and Yes/No continue to come from `mapping.FIELD_LABELS`
server-side -- `templates/` is policed for hardcoded program words by
`test_print_copy`, which is what moved them there in the first place.

Nothing goes near `users.fico`.

## Error handling

- **No phone on file** -- unchanged, 400, no call, no row.
- **Quota spent** -- unchanged, 429, no call, no row. The cap is ours, not the
  vendor's.
- **Vendor or transport failure** -- unchanged, logged, no row.
- **Identity rejected** -- a row with `outcome = identity_rejected` and
  `matched_first_name` set; the page says no matching record and says nothing
  about who else lives at the address.
- **Table missing** -- cannot happen if the deploy order below is followed, and
  the order exists precisely because the failure mode is every client page
  returning 500.

## Testing

- The stored row can never contain an ECOA-sensitive key -- asserted against a
  saved row, not only against `enrichment_fields()`, so persistence cannot
  become a way around the allowlist.
- One vendor call writes exactly one row; a second call writes a second row and
  leaves the first untouched.
- The page renders the newest row when several exist.
- A miss writes a row with `outcome = no_match`; an identity rejection writes
  `identity_rejected` and records the name the vendor returned.
- No call, no row: no phone, quota spent and vendor failure each leave the table
  unchanged.
- Opening a client page makes **no** vendor call.
- The model declares no cross-database relation
  (`NoCrossDatabaseRelationTests` already covers this globally).

## The two manual database steps

Both are hand work, both are known traps, and both must have an owner before
implementation starts.

**1. Production, before the code ships.** Deploy runs `collectstatic` only --
there is no `migrate` step in `.platform/hooks/predeploy/`. The table must be
created against prod **first**; if the code lands first, `user_detail` queries a
table that does not exist and **every client page 500s**.

**2. The CI test database.** CI runs with `keepdb=True` against a long-lived
**shared** database -- `PreserveDBTestRunner` forces it and `TEST.NAME` points at
`DB_NAME_FOR_TEST`. A new migration is **not** applied there automatically. This
is the exact trap that failed five straight CI runs on the Elementix work and
got five test modules excluded from the CI list. The migration must be applied
to the shared CI database by hand, or the new tests cannot be registered in
`ci-cd.yml`.

## Open questions, deliberately not answered here

- **Retention.** Snapshots hold estimated income, net worth and credit for real
  people, and nothing here deletes them. A retention rule is a compliance
  decision, not an implementation detail.
- **Per-call price is still unknown.** The vendor has never answered. The
  `DAILY_CALL_CAP = 1_000` guard is an invented number, not a vendor figure.
  Showing saved data on load reduces spend but does not make the price known.
- **Bulk enrichment of the book is out of scope.** 220,196 clients have a usable
  phone; an unguarded loop is an unbounded invoice at an unknown price.
