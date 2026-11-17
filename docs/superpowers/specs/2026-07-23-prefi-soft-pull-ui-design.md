# Pre-Fi soft-pull UI

Status: approved, ready for plan
Branch: `feat/prefi-client`
Date: 2026-07-23
Depends on: `2026-07-23-prefi-tradeline-taxonomy-design.md` (backend, done + verified)

## Problem

The Pre-Fi backend is complete and tested — client, PDF parser, taxonomy,
model/migration `0015`, the `POST /user/<id>/soft_pull/prefi/` endpoint, and
an idempotent save path. But nothing in the UI calls it: `soft_pull.html` has
zero Pre-Fi references. A rep cannot run a pull. This spec adds the UI so the
feature is usable end to end.

## What already exists in the page (integration surface)

- `createNewAccordionRow(container, accordionType, prefillData=null)` — builds
  an editable tradeline row. `prefillData` accepts `{category, balance,
  payment, lender, flag_for_including}` and is currently UNUSED — scaffolded
  for exactly this. It sets `data-selected-category` on the row.
- Per-category accordions: Mortgage, HelocSecond (heloc + second_mortgage
  share one), Installment, Revolving, Auto, Student.
- `saveAllChanges()` collects `.entry-row[data-temp-id]` rows and POSTs
  `new_entries` to `/soft_pull/save/`. It reads back only `account_name,
  balance_amount, payment_amount, category, flag_for_including` from the DOM.
- `getCookie('csrftoken')`, `showLoadingOverlay(...)`, and Bootstrap modals
  (e.g. `saveConfirmModal`) are already in the page.
- `SOFT_PULL_WEIGHT_TO_CATEGORY` and `softPullCategoryFromAccordionId` map
  between the weight `<select>` and category slugs.

The endpoint returns `{rows, summary, warnings}` where each row is
`{account_name, balance_amount, payment_amount, category, subcategory,
credit_limit, account_responsibility, account_mask, source,
flag_for_including, client_token}` and `summary` is `{total, with_balance,
fico, credit_freeze, prequalification_url}`.

## Design

### 1. Trigger + consent modal

A `Run Pre-Fi` button in the credit action bar beside the existing Save
button. Clicking it opens a Bootstrap modal showing the FCRA disclaimer and a
"The borrower agreed to the disclaimer above" checkbox. The modal's `Run pull`
button is disabled until the box is checked. Only then does the pull fire,
sending `{consent: true, disclaimer_version: "v1"}`.

Disclaimer copy: a clearly-marked PLACEHOLDER
(`<!-- PLACEHOLDER: replace with legal-approved FCRA copy -->`), tied to
`disclaimer_version="v1"`. Bump the version when real wording lands.

### 2. The pull

`fetch` POST to `/user/{{ user.user_id }}/soft_pull/prefi/`, CSRF via
`getCookie('csrftoken')`, `showLoadingOverlay('Running Pre-Fi...')` during the
call. Parse the JSON response.

### 3. Results -> accordions

For each returned row, insert an editable row into its category's accordion by
reusing `createNewAccordionRow(container, type, prefillData)`. Category ->
accordion container map:

| category | accordion |
|---|---|
| mortgage | Mortgage |
| heloc, second_mortgage | HelocSecond |
| revolving | Revolving |
| installment | Installment |
| auto_loan | Auto |
| student_loan | Student |

Rows insert pre-checked using each row's `flag_for_including` (student stays
excluded per existing convention). The rep reviews/edits inline and clicks the
normal Save — no new save path.

### 4. Metadata persistence

`createNewAccordionRow` is extended so that when `prefillData` carries the
extra fields, they are stashed as `data-*` attributes on the row:
`data-subcategory, data-credit-limit, data-account-mask,
data-account-responsibility, data-source, data-client-token`.

`saveAllChanges()`'s `newEntries` collector is extended to read those
attributes back and include them in the payload. This is what carries the
taxonomy into the DB and makes re-pulls idempotent via `client_token`. The
save endpoint (Task 7, done) already stores these and de-dupes on token.

Manual rows set none of these attributes, so the collector sends the extra
keys as null/absent for them — unchanged behaviour for rep-typed entries.

### 5. Re-pull / dedupe

Before inserting a returned row, skip it if a row with the same
`data-client-token` is already present in the DOM — so clicking Run Pre-Fi
twice does not stack duplicate editable rows. DB-level dedupe on already-saved
rows is handled by the save path.

Known limit (acceptable for v1, documented): a Pre-Fi row and a manually-typed
row for the same account will not dedupe — manual rows have no token — so the
rep may see both and reviews before saving.

### 6. Summary + edge cases

After a successful pull, a small inline banner shows FICO range and, if
`credit_freeze` is true, a credit-freeze warning. The dashboard link
(`prequalification_url`) is NOT surfaced to reps — it is stored server-side on
the PreFiPrequalification record for internal/audit use only.

- Empty `rows` -> "Pre-Fi found no accounts — enter manually." No insert.
- Error responses (400 consent/contact, 422 no credit file, 502 auth/
  unexpected) -> show the endpoint's `error` text (already rep-friendly) in a
  dismissible alert. Nothing is inserted.

### 7. Subcategory display

Store `subcategory` on the row (data-attr, persisted). Optionally show it as a
muted label beside the account name (e.g. "Credit Card", "Auto"). Low priority;
storage is the requirement, display is cosmetic.

## Testing

No JS test framework exists in this repo, so the UI is verified manually
against the running app using a MOCKED Pre-Fi response (no real credit pull
during testing). The server side is already covered by the endpoint tests
(66 green). Verification checklist:

- Button opens modal; `Run pull` disabled until consent checked.
- Successful pull inserts rows into correct accordions, pre-checked, editable.
- Saving persists subcategory + client_token (assert via a follow-up query or
  the existing endpoint test coverage of the save path).
- Re-running skips duplicate tokens in the DOM.
- Credit-freeze response shows the warning; empty response shows the message;
  error responses show the alert and insert nothing.
- Dashboard link never appears in the rendered page.

## Out of scope

- Legal-approved FCRA disclaimer wording (placeholder used; swap + version
  bump later).
- Auto/student subcategory string fidelity (backend caveat; a dashboard PDF
  with those account types is still needed).
- Any change to the save endpoint's contract beyond consuming the extra
  new_entries keys it already accepts as of Task 7.
