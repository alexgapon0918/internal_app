# God View stage capture (GV-04, GV-05, GV-06)

Three borrower touchpoints write stage events through
`pipeline_core/capture.py`, which only ever calls `record_stage_event()`.
Each is idempotent on its `event_id`. None of them creates an opportunity: a
person with no open (not Closed / Ended) opportunity gets no event and the
response says `"outcome": "no_open_opportunity"`.

| Stage | Source | event_id | Who calls |
|---|---|---|---|
| Dashboard opened | `dashboard_log` | `dashboard_log:<row id>` (one per open) | dashboard Lambda, then `ingest_dashboard_opens` |
| CAM opened | `cam` | `cam_opened:<public_id>` (one per opportunity) | the CAM, in the borrower's browser |
| Application submitted | `mismo_send` | `application_submitted:<public_id>` | arive-proxy, after a successful MISMO send |

There is no scheduler in this repo. The Lambda ping is the live path for
dashboard opens; the management command is catch-up.

## Environment

| Variable | Where | What |
|---|---|---|
| `STAGE_EVENT_SECRET` | sales app, dashboard Lambda, arive-proxy | Shared secret sent as `X-GoodLoan-Stage-Token`. Unset refuses every call. |
| `CAM_LINK_SECRET` | sales app only | HMAC key for CAM link tokens. Unset refuses every token and `make_cam_link_token()` raises. Rotating it breaks every link already sent. |
| `PORTAL_STAGE_EVENT_URL` | dashboard Lambda | Full URL of `.../pipeline/events/dashboard-opened/`. Unset: no ping. |

## Endpoints

All POST JSON, under `/pipeline/events/`. 400 bad body, 403 bad token, 404 no
such row or opportunity, otherwise 200 `{"created": bool, "outcome": ...}`. A
replay is 200 with `"created": false`.

- `dashboard-opened/` `{"dashboardAccessLogId": 123}` + `X-GoodLoan-Stage-Token`.
  Django re-reads the row and counts it only when `staff_phone IS NULL` and
  `outcome = 'ok'`, so a caller cannot pass off a staff preview or a failed
  load. An open from before the opportunity was created is skipped.
- `cam-opened/` `{"token": "<link token>"}`. No header: the token is the
  credential. Responds `{"goodloanFileId", "created", "outcome"}`.
- `application-submitted/` `{"goodloanFileId", "ariveReference", "occurredAt"}`
  + `X-GoodLoan-Stage-Token`. `occurredAt` is ISO 8601 with a zone.
  `ariveReference` is required (letters, digits, `. _ : -`, up to 100).

## Dashboard Lambda (GV-04 live path)

Branch `feat/gv04-dashboard-open-event` in `goodloan-ai/lambdas`, pushed
without a PR, because merging lambdas `main` deploys. After a successful
borrower-only `dashboard_access_log` write it POSTs the row id, 1 s per socket
operation (about 2 s worst case), and never fails the response. Before
merging it: set `PORTAL_STAGE_EVENT_URL` and `STAGE_EVENT_SECRET` on
`getgoodloanaiuser-dev`, and check the function can reach the sales app (it
runs in the RDS VPC; without egress every borrower load waits for the
timeout).

## CAM (GV-05), not changed in this PR

1. The dashboard renders the CAM link with `?t=<make_cam_link_token(opportunity)>`.
   The token is `<opportunity public_id>.<HMAC-SHA256>` and holds no name,
   email or username.
2. On load the CAM POSTs `{"token": t}` to `cam-opened/`. On 200 it keeps
   `goodloanFileId`. That is the MISMO `LoanIdentifier` for GV-06. On 403 the
   link is bad: show the generic CAM, record nothing.

## arive-proxy (GV-06), not changed in this PR

Only after Arive accepted the MISMO file, POST `{"goodloanFileId",
"ariveReference": <Arive's loan reference>, "occurredAt"}` to
`application-submitted/` with `X-GoodLoan-Stage-Token`. A failed send calls
nothing. A re-send is a replay and writes nothing.

## Catch-up command

```
python manage.py ingest_dashboard_opens            # rows above the highest one ingested
python manage.py ingest_dashboard_opens --all      # rescan everything (idempotent)
python manage.py ingest_dashboard_opens --dry-run  # counts only
```

It prints counts only: seen, borrower opens, recorded, already recorded,
staff/failed skipped, no opportunity. The default run starts above the highest
row already ingested, so a lost ping below that mark needs `--all`. Run
`--all` after any Lambda or portal outage.

It is not in `prod_guard.ALLOWED_ON_PROD`. That list takes each command in its
own reviewed PR, so running this on production means one more PR
(docs/runbooks/prod-management-commands.md).
