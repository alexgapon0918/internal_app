# DataMoon integration — plan

Status: **not started.** No code, no branch, no ticket as of 2026-09-28.

## Decisions taken (2026-09-28)

1. **Build both paths** — new-lead sourcing *and* enrichment of existing clients.
2. **Ship behind a default quota**, because the real vendor quota is unknown.

## Verified facts (tested against the live API, 2026-09-28)

- `POST https://app.datamoon.com/api/v2/GetDataByEmail`
- `POST https://app.datamoon.com/api/v2/GetDataByPhone`
- Key goes in the **JSON body** as `api_key`, not a header.
- Bad key → `403 {"error":"Invalid API key."}`; missing field → `422`.
- Phone accepts bare 10-digit and `+1` E.164 — identical responses.
- 5 of 6 real prod clients matched; street address + ZIP exact on all 5.
- Returns: `homeValue`, `homeOwnership`, credit range, household income/net worth,
  `lengthOfResidence`, `veteranHh`, per-phone `dnc`, emails (with md5/sha1/sha256),
  vehicles, devices, IPs, IAB intent behaviours.
- Does **not** return mortgage data — `properties[]` empty, `financialPower: 0` on every record.

## The quota

The vendor has published no quota, no price, and no credits endpoint. So the cap below is
**our own safety ceiling, not a vendor limit** — an arbitrary starting number chosen to make a
runaway loop cheap. One line to change once the vendor answers.

```
DATAMOON_DAILY_CALL_CAP = 1000     # self-imposed; not a vendor figure
```

Why a cap is not optional: we hold **220,196** clients with a usable phone number. At an unknown
per-call price, a single unguarded backfill loop is an unbounded invoice. $0.01/call is ~$2,200;
$0.10/call is ~$22,000. Nobody has agreed to either.

Rules:
- Every call writes a row to `ApiCallLedger` (`sales_app/models.py:1236`).
- The cap is enforced in the transport layer, so no caller can bypass it.
- When the cap is hit, raise — do not silently skip, or a backfill will look complete when it isn't.

## Phase 1 — transport

`sales_app/utils/datamoon/client.py` + `errors.py`, mirroring `sales_app/utils/elementix/client.py`
(lazy `api_key()`, `_TIMEOUT = (5, 30)`, `_MAX_RETRIES = 3`, typed errors, call counter).

Two DataMoon-specific rules that live here, not in callers:

- **Identity check.** `identities` is an array and the match is by phone, so it can return a
  different person at the same address. uid 371797 is Victoria Lawson in our DB; DataMoon returned
  *Ronald* Lawson. Verify `firstName` before attributing any field to a client.
- **Field blocklist.** Copy the `_BLOCKED_PARAMS` idea from `elementix/client.py:38-44`. DataMoon
  returns `gender`, `maritalStatus`, `education`, `generation`, `numChildrenHh`. For a lender,
  storing or prospecting on those is ECOA/Reg B and Fair Housing exposure. Decide the allowed
  field set here, where it cannot be ignored.

## Phase 2 — enrichment of existing clients

Lookup by phone (better hit rate than email — a test on a real personal gmail returned 0 identities).
Highest-value fields we have no other source for: `veteranHh` (VA/IRRRL targeting) and per-phone
`dnc` (feeds EXSTNGIMPL-265).

⚠️ Do **not** overwrite bureau data with DataMoon's credit estimate. Measured against our stored
FICO: 719→725 ok, 732→725 ok, 700→675 borderline, **687→775 wrong by 88 points**. It is a marketing
estimate. Store it in its own column, never in `users.fico`.

## Phase 3 — new leads

Not designed. The intent/export API (`intentapi.datamoon.com`) is the likely surface for this and is
a **different product** from the v2 Enrichment API above — its key was inactive when tested on
2026-09-24 and has not been retested.

## Open — blocks Phase 2 scale-up, not Phase 1

1. Price per call, real quota, and **whether a 0-identity miss is billed** (1 in 6 missed).
2. Do `properties[]` / `finances` populate on a higher tier? If yes, the mapping layer changes.
3. Where any of this appears in the portal UI — undecided, nobody has specified it.
4. No Jira ticket exists.
