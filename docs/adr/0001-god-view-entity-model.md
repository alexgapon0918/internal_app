# God View's entity graph and stage log live in `pipeline_core`, on the sales_app org model

Status: proposed, 22 Oct 2026. Epic EXSTNGIMPL-479 (God View). Stacked on #552 → #554 → #555 (GV-02, OB-3, BR-1).

Until now a client was a `users` row plus one unmanaged `financial_status` row read by position. There was no opportunity, stage, household-level property or lien record. Salvador chose the broker-routing foundation as the base, so the org and role model is the one #552 → #555 add to `sales_app`: Lender, BrokerCompany, BrokerRep, AccountExecutive, AEAssignment, PlatformRole, licensed states, and `org_scope`.

This app adds what that stack lacks, in a new app, `pipeline_core`, with its own migrations: the entity graph, the Opportunity, and its append-only stage log. It adds no models to `sales_app` and never alters a legacy table.

## The model

- **Entity graph:** `Person`, `Household`, `HouseholdMembership`, `Property`, `Lien` and `Tradeline`, each with a stable UUID `public_id`.
  - Household is the dominant profile (decided 21 Oct). It owns what is shared: the property, the liens and the deal. A client nobody has linked is a household of one.
  - A `Lien` is a loan on the property, with a position (1 = first lien, 2 = "Second lien" for both closed-end loans and lines of credit, never "HELOC").
  - A `Tradeline` is one person's credit file reporting a lien. It keeps its owner, as FCRA attribution requires. Two spouses who both carry the mortgage give one Lien and two Tradelines.
- **Opportunity (GV-01):** hangs off a Household, with an optional Property, a primary Person and a product. It has the five fields `sales_app.org_scope.visible_opportunities()` was written against:
  - `owner`: a `sales_app.BrokerRep`. Its broker company is copied onto the opportunity when it opens.
  - `broker_company`: a `sales_app.BrokerCompany`.
  - `lender`: a `sales_app.Lender`.
  - `submitted_to_lender_at`.
  - `current_stage`.
- **StageEvent (GV-03):** append-only. The ORM refuses update and delete, and a Postgres trigger refuses them from any other client. `record_stage_event()` is the only writer of `current_stage`, `stage_entered_at`, `submitted_to_lender_at` and `closed_reason`. It re-derives all four from the full event log:
  - The furthest stage wins.
  - A late event for an earlier stage is stored but never moves the stage back.
  - Closed and Ended are final; when both appear, the later one wins.
  - `event_id` is unique, so a replayed event writes nothing.
  - Each event records its source (`dashboard_log`, `cam`, `mismo_send`, `los:<lender>`, `manual_admin`, `backfill`, ...) for GV-09's timeline.
- **Stage model (`stages.py`):** the PRD's stage order, the purchase-only stages, `LOS_STATUS_TO_STAGE` for the inbound contract, `STALL_LIMITS` (3 days for dashboard and CAM is confirmed; the rest are proposals) and the event sources. The stage strings match `org_scope.IN_PROCESSING_STAGES`.
- **Visibility:** `sales_app.org_scope` decides who sees which opportunity. `pipeline_core.visibility` only follows those rows to their households and to the `users` rows behind them, and drops a lender's redacted rows (not yet submitted to them). A client list built on it therefore never names a borrower before submission. `Opportunity.objects.visible_to(user)` is a shortcut to `org_scope`.

## How it maps to legacy rows

| Legacy | Graph | Key |
|---|---|---|
| `users` row | Person | `legacy_user_id` (unique) |
| `households` row with active members | Household | `legacy_household_id` (unique) |
| client in no household | Household of one | membership source `singleton` |
| active `household_members` row | HouseholdMembership | role kept (primary / spouse) |
| `users.state` of the primary | Property (subject) | `source_legacy_user_id` |
| latest `financial_status` (by `created_at`, then id) `mortgage_*` / `second_mortgage_*` / `heloc_*` | Lien, position 1 / 2 / 2 | `legacy_slot`, one per household |
| the same row, per member | Tradeline, owner = that member | `legacy_financial_status_id` |
| `client_owners.owner_rep_id` | `Opportunity.owner` | the active `BrokerRep` with that `user_id` |
| `financial_status.level` | `Opportunity.product` | `LEVEL_TO_PRODUCT` |
| earliest `financial_status.created_at` | opportunity_created event | source `backfill` |

Two rules hold throughout:

1. **No foreign key reaches a legacy table.** Legacy rows are referenced by integer id, as `ClientOwner`, `HouseholdMember` and the org stack already do. The foreign keys from Opportunity to BrokerRep, BrokerCompany and Lender are new-to-new tables in the same database.
2. **No PII is copied.** The back-fill reads only `user_id` and `state` from `users`. The graph carries identity, relationships and attribution, and points at the row that holds each fact.

`backfill_pipeline_graph` builds the graph. It runs dry by default and its plan only reads. `--apply` writes the missing rows in one transaction, and a second run plans nothing. It is not in `prod_guard.ALLOWED_ON_PROD`.

`seed_god_view_demo` (staging only) adds made-up prospects on the org that `seed_pilot_org` creates. It makes no people or org rows of its own.

## Decisions taken here

- **One opportunity per household, not per `users` row.** GV-01 says one per users row, but Household owns the deal stage and the assigned loan officer. A partial unique constraint allows one open opportunity per household. A later offer, such as a second lien after a cash-out closes, opens a new one once the first is Closed or Ended. Every client is still covered: each person has exactly one active membership, and each household gets an opportunity.
- **Links made after the back-fill are reported, not moved** (`anomaly_linked_since_backfill`). Merging two opportunities is a rep's call.
- **`Opportunity.public_id` is the stable file id GV-06 needs** for the MISMO export.

## Open question for Salvador

`org_scope.visible_opportunities()` (#552) treats a Django superuser with no PlatformRole as admin, so they see every file. The first version of this PR failed closed for them instead: no role, no files. #552 is unchanged here, and a test records its current rule. Keep it, or require an explicit admin PlatformRole?

## Not done here

- Creating an Opportunity from `add_new_client_view` / `save_new_client_view` and on bulk load (GV-01). Re-running the back-fill picks up new clients meanwhile.
- Tradelines from `soft_pull_entries`: the model supports them (source `soft_pull`), but matching a soft-pull mortgage to the subject property's lien needs its own rule.

## What this unblocks

- **GV-04, GV-05:** dashboard and CAM events are `record_stage_event(source=dashboard_log | cam)`.
- **GV-06:** stable loan id.
- **GV-08:** pipeline view data, scoped by `org_scope`.
- **GV-09:** timeline from `StageEvent` rows with their source.
- **GV-10:** `STALL_LIMITS` and `stage_entered_at`.
- **GV-12:** days per stage from the events.
- **GV-13, GV-14:** `LOS_STATUS_TO_STAGE` and idempotent `event_id`.
- **GV-15:** per-lender `los:<lender>` sources.
- **OB-4:** `BrokerRep.is_licensed_in(Property.state)`.
- **BR-9:** routing sets `Opportunity.owner`.
