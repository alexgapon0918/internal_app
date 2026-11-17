# GHL DND tag → internal DNC blacklist sync

EXSTNGIMPL-265 item 1. Design approved by Zaur 2026-10-06.

## Problem

When someone asks GoodLoan not to call them, they say so in several places. The
internal DNC blacklist already remembers the ones captured in the portal, and
the pipeline filter keeps them out of future purchased batches. But a contact
tagged **DND in GHL** is invisible to us: GHL has no way to tell us anything
today. We hand it a CSV at `step11_crm_export` and that is the whole
relationship. So a person who asks GHL not to be contacted stays in our calling
pool indefinitely.

Salvador asked for this in comment `17405` and settled the decisions in `17421`:
**one direction only, GHL into us.** If we take someone off our list, the DND
tag stays on in GHL.

## What is and is not buildable today

Salvador supplied a GHL Private Integration Token (in `.env` as `ghl_api`).
Probed 2026-10-06: it is **live and carries the contacts scope** —
`GET /contacts/` returns `422 locationId is required`, not `401`. But every
location-discovery endpoint (`/locations/search`, `/oauth/installedLocations`,
`/users/`) returns `401 The token is not authorized for this scope`.

**A PIT is scoped to one sub-account but will not name it.** So:

| approach | needs locationId? | buildable now |
|---|---|---|
| Webhook receiver (GHL pushes to us) | **No** — the payload carries it | ✅ yes |
| Polling the API for DND contacts | Yes | ❌ blocked |
| Backfill of contacts already tagged DND | Yes | ❌ blocked |

This design builds the webhook receiver only. It also means the receiver
**learns the locationId from the first real payload**, which unblocks the other
two later without another ask.

## Scope decisions

Four decisions, made by Zaur on 2026-10-06:

1. **A DND'd person is both blacklisted and suppressed.** Blacklisting alone
   only protects *future* batches — the existing client record would stay live
   and a rep could still call them that afternoon. That is the hole worth
   closing, and it goes beyond the ticket's literal "mirror that into our
   blacklist", so Salvador is told.
2. **Suppression is a reversible flag, not a delete.** The portal's delete
   dialog calls `user.delete()`, destroying the client and all associated
   records. An external webhook must not be able to do that: one mis-tagged
   contact in GHL would be unrecoverable data loss for anyone created after the
   February 2026 cutover. A new `do_not_call` flag is reversible and auditable.
3. **The flag marks loudly; it does not hide.** Badge on the clients list,
   banner on the client detail page, warning on the CallTools screen pop. A
   client that silently vanishes from a rep's list is unauditable and gets
   reported as missing data — the confusion pattern the hidden Investor Search
   nav link already caused.
4. **The webhook authenticates with a secret in a custom header.** Not in the
   URL path, which would put the secret into request logs and make rotation
   mean re-sending Salvador a new URL. Not GHL's cryptographic signature, which
   only covers marketplace-app webhooks, not the hand-configured workflow
   webhook Salvador will set up.

## Architecture

```
GHL workflow (contact gets DND tag)
  │  POST, header X-GoodLoan-Webhook-Secret
  ▼
sales_app/urls.py  webhooks/ghl/dnd/
  ▼
sales_app/views.py  ghl_dnd_webhook      <- HTTP, auth, status codes
  ▼
sales_app/ghl.py    parse_dnd_webhook    <- payload shape only, no Django
  ▼
sales_app/dnc.py    add_contact_to_blacklist   <- the person may not be a client
                    find_client_for_contact    <- phone -> email -> name+zip
  ▼
dnc_blacklist row (reason=ghl_tag)  +  users.do_not_call = true
```

Each unit has one job. `ghl.py` knows GHL's payload shapes and nothing about
our database. `dnc.py` knows our matching rules and nothing about HTTP. The
view knows HTTP and nothing about either.

### `sales_app/ghl.py` (new)

Pure functions, no Django imports, independently testable.

`parse_dnd_webhook(body: dict) -> GhlContact | None`

**Tolerant of both GHL webhook shapes**, because we cannot yet know which
mechanism Salvador will configure:

| field | workflow webhook | marketplace-app webhook |
|---|---|---|
| names | `first_name`, `last_name` | `firstName`, `lastName` |
| zip | `postal_code` | `postalCode` |
| tags | `"dnd, hot-lead"` (comma string) | `["dnd", "hot-lead"]` (list) |
| location | `location.id` | `locationId` |

Returns `None` when no configured DND tag is present — that is a normal,
expected outcome, not an error.

Tag matching is **exact after normalization** (trim, casefold) against a
configurable list, default `["dnd"]`. Not substring: `do-not-dnd` and
`dnd-pending` must not trip it.

### `sales_app/dnc.py` (extended)

`add_contact_to_blacklist(*, first_name, last_name, phone, email, zip_code, reason, added_by, notes="")`

The existing `add_to_blacklist(user, ...)` requires a **client object**. A GHL
contact frequently is not a client — the ticket names this case explicitly
("someone calls in cold"). That non-client path exists today only inside
`seed_dnc_blacklist`, hand-rolled. This extracts it so the seed command and the
sync share one implementation instead of drifting apart; normalization and
dedupe-by-key live in exactly one place.

Dedupe precedence **phone → email → name+zip**, mirroring both the pipeline
matcher and `seed_dnc_blacklist`. Idempotent: a repeat delivery updates the
existing row rather than creating a second one.

`find_client_for_contact(contact) -> Users | None`

Same phone → email → name+zip precedence, so "who does the blacklist suppress"
and "who does the pipeline drop" can never disagree. Returns `None` for a cold
request, which is not an error.

### `Users.do_not_call`

`BooleanField(default=False)`, declared **last** in the model — the portal's
positional `data[]` contract means a field inserted mid-list shifts every
downstream index.

⚠️ **`Users` is `managed = False`.** A plain `AddField` emits no DDL, which is
exactly how the `FhaCalculation` UFMIP/MIP columns went missing. The column
ships as `RunSQL` with `ADD COLUMN IF NOT EXISTS`, following
`0020_reconcile_unmanaged_tables` and `0022_heloc_balance`. The exact operation
form is verified against `makemigrations --check` during implementation.

### Configuration

| setting | source | default |
|---|---|---|
| `GHL_DND_WEBHOOK_SECRET` | env | none — endpoint returns 503 if unset |
| `GHL_DND_TAGS` | env, comma-separated | `dnd` |
| `ghl_api` | env (already present) | unused by this design; kept for the blocked polling work |

An unset secret must **fail closed**. A deploy that forgets the env var and
silently accepts unauthenticated requests would be worse than one that breaks.

## Data flow and status codes

| situation | status | written |
|---|---|---|
| valid payload, DND tag, contact matches a client | 200 | blacklist row + `do_not_call=true` |
| valid payload, DND tag, no client match | 200 | blacklist row only |
| valid payload, no DND tag | 200 | nothing |
| secret missing or wrong | 401 | nothing |
| secret not configured server-side | 503 | nothing |
| not POST | 405 | nothing |
| body is not JSON | 400 | nothing |
| database write fails | 500 | nothing |

The status codes are chosen for **GHL's retry behaviour**, not for tidiness.
`200` on "no DND tag" stops GHL retrying an event that will never qualify.
`500` on a write failure is deliberate: a dropped DND is a compliance miss, so
we want the retry.

Every outcome logs one line, including the refusals. A webhook that can suppress
client records must leave a trail of what it refused as well as what it did.

## Testing

The receiver cannot be exercised against real GHL traffic until Salvador
configures it, so tests drive synthetic payloads built to both documented
shapes.

- happy path, workflow-webhook shape → blacklist row + client flagged
- happy path, marketplace-app shape (camelCase, list tags) → same result
- wrong secret → 401, and **nothing written** (assert the row count)
- missing secret header → 401
- secret unset in settings → 503
- no DND tag in payload → 200, nothing written
- tag match is exact: `dnd-pending` → 200, nothing written
- contact is not a client → blacklist row, no crash, no client touched
- duplicate delivery → exactly one blacklist row
- `GET` → 405
- client matched by email when phone is absent; by name+zip when both absent

Per the lesson that a test asserting a gate is worthless until seen failing with
the gate removed: the secret check is proved non-vacuous by removing it and
watching the 401 tests fail.

## Deployment

1. The `users.do_not_call` column is applied to prod **by hand** — unmanaged
   table, no DDL from the migration runner.
2. Two new env vars on the Elastic Beanstalk environment. ⚠️ An EB env-var
   change blanks collected static until a redeploy, so sequence it with one.
3. `main` first, then promote to `beanstalk` by cherry-picking onto a branch cut
   from `origin/beanstalk`. Never straight to prod.
4. Add the new test module to the hand-maintained CI list or it never runs.
5. Hand Salvador the URL and the secret. **Nothing happens until he configures
   the GHL workflow.**
6. ⚠️ **The URL he pastes into GHL must be `https://`.** Production sets
   `SECURE_SSL_REDIRECT = True`, so an `http://` URL gets a 301 from
   SecurityMiddleware before the view is reached, and a redirected POST does
   not carry its body. The sync would look configured on his side and never
   fire on ours, with nothing in our logs to show it. Pinned by
   `GhlWebhookNeedsHttpsTests`.
7. Use `https://team.goodloan.ai`, not the EB CNAME — the CNAME has no TLS
   certificate, so GHL's TLS verification would reject it.

## Out of scope, and the gap to disclose

- **Contacts already tagged DND in GHL are not caught.** The webhook sees only
  future tag events. The catch-up sweep needs the locationId. If a few hundred
  people are already DND over there, they stay callable until that runs. This
  must be said plainly to Salvador — it is the difference between "DND sync is
  live" and "DND sync is live for people tagged from today onward".
- Polling fallback — same blocker.
- Pushing our removals back to GHL — Salvador ruled it out; one direction only.
- Excluding flagged clients from the pipeline's GHL re-export — would touch the
  `calculations` repo and a second deploy.
