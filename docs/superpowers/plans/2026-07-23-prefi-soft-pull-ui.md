# Pre-Fi Soft-Pull UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the front end so a rep can run a Pre-Fi soft pull from the soft-pull page, review the returned tradelines in the existing accordions, and save them — with the new taxonomy metadata and idempotency flowing through to the DB.

**Architecture:** Pure `templates/soft_pull.html` work plus a small extension to the existing save collector. The endpoint (`POST /user/<id>/soft_pull/prefi/`) and save path are done and tested. The page already has every primitive needed: `createNewAccordionRow(container, type, prefillData)` (an unused prefill hook), `insertBulkEntries()` (category→accordion routing to copy), Bootstrap modals, `getCookie('csrftoken')`, and `showLoadingOverlay()`. We reuse all of it.

**Tech Stack:** Django template, vanilla JS, Bootstrap 4 modals. No build step, no JS test framework.

**Spec:** `docs/superpowers/specs/2026-07-23-prefi-soft-pull-ui-design.md`

---

## Before You Start

**Everything is in one file:** `templates/soft_pull.html` (~3370 lines). Line
numbers below are anchors from the current state; they shift as you edit, so
**apply tasks top-to-bottom** and re-search for the anchor text if a number is
stale. Match on the quoted code, not the line number.

**How rows flow to the DB (critical to understand):**
1. `createNewAccordionRow(container, type, prefillData)` (orig at ~1909) builds
   an EDITABLE row (text/number inputs) and sets `data-selected-category`.
2. It is monkey-patched (~3027) to also add `data-temp-id` + `markAsChanged`.
3. `saveAccordionRow(row)` (~2054) converts that editable row into a DISPLAY
   row (`<p>` cells), keeping `data-temp-id` and the row's own data-attrs
   (`innerHTML` replaces children, not the element's attributes).
4. `saveAllChanges()` (~2705) collects `.entry-row[data-temp-id]` into
   `new_entries` and POSTs to `/soft_pull/save/`. It currently sends only
   `account_name, balance_amount, payment_amount, category,
   flag_for_including`.

So Pre-Fi rows must be created via `createNewAccordionRow` (to get
`data-temp-id`), and the extra metadata must ride as data-attrs on the row so
the collector can add it to `new_entries`. The save endpoint already stores
those keys and de-dupes on `client_token` (backend Task 7, done + tested).

**Endpoint response shape** (verified against production):
```json
{
  "rows": [{"account_name","balance_amount","payment_amount","category",
            "subcategory","credit_limit","account_responsibility",
            "account_mask","source","flag_for_including","client_token"}],
  "summary": {"total","with_balance","fico","credit_freeze",
              "prequalification_url"},
  "warnings": []
}
```

**Running the app for manual verification:**
```bash
cd /c/Users/mamma/internal_sales_app
DB_HOST=127.0.0.1 DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_PORT=5433 \
  DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
  ./.venv/Scripts/python.exe manage.py runserver
```
Because the UI has no automated test framework, verification is manual with a
MOCKED endpoint response (browser devtools or a temporary stub) so no real
credit pull fires. The one automated guard is the save seam: the existing
`test_new_entry_persists_tradeline_metadata` (Task 7) already asserts that
`new_entries` carrying `subcategory`/`client_token` persist — Task 3 below is
verified against exactly that.

---

## File Structure

| File | Change |
|---|---|
| `templates/soft_pull.html` | All UI: button, consent modal, pull fetch, row inserter, metadata data-attrs, collector extension, summary/alert banner. |
| `sales_app/tests/test_prefi_endpoint.py` | One added assertion that the endpoint returns the metadata keys the UI relies on (contract guard). |

---

## Task 1: Metadata data-attrs on created rows

Stash the extra fields as `data-*` on the row so they survive into
`saveAccordionRow`'s display row and can be read by the collector.

**Files:**
- Modify: `templates/soft_pull.html` (~1985, in the ORIGINAL `createNewAccordionRow`)

- [ ] **Step 1: Find the anchor**

In `createNewAccordionRow`, locate where it sets the category attr:
```javascript
                // Store the selected category for bulk entries
                newRow.setAttribute('data-selected-category', prefillData ? prefillData.category : defaultCategory);
```

- [ ] **Step 2: Add the metadata stash right after it**

```javascript
                // Store the selected category for bulk entries
                newRow.setAttribute('data-selected-category', prefillData ? prefillData.category : defaultCategory);

                // Pre-Fi metadata: stash on the row so it survives saveAccordionRow's
                // innerHTML swap and can be read back by the save collector. Only set
                // when prefillData carries it (manual rows leave these undefined).
                if (prefillData) {
                    if (prefillData.subcategory != null) newRow.dataset.subcategory = prefillData.subcategory;
                    if (prefillData.credit_limit != null) newRow.dataset.creditLimit = prefillData.credit_limit;
                    if (prefillData.account_mask != null) newRow.dataset.accountMask = prefillData.account_mask;
                    if (prefillData.account_responsibility != null) newRow.dataset.accountResponsibility = prefillData.account_responsibility;
                    if (prefillData.source != null) newRow.dataset.source = prefillData.source;
                    if (prefillData.client_token != null) newRow.dataset.clientToken = prefillData.client_token;
                }
```

- [ ] **Step 3: Verify it compiles (template renders)**

```bash
DB_HOST=127.0.0.1 DB_NAME=nonexistent ./.venv/Scripts/python.exe manage.py check 2>&1 | grep -iv "RuntimeWarning\|warnings.warn\|consistent migration\|^$" | tail -3
```
Expected: `System check identified no issues`. (This catches template-tag
breakage, not JS logic.)

- [ ] **Step 4: Commit**

```bash
git add templates/soft_pull.html
git commit -m "feat(prefi-ui): stash tradeline metadata as row data-attrs

createNewAccordionRow now carries subcategory/credit_limit/account_mask/
account_responsibility/source/client_token from prefillData onto the row as
data-* attributes, so they survive saveAccordionRow's innerHTML swap and can
reach the save collector. Manual rows leave them unset (unchanged behaviour)."
```

---

## Task 2: Save collector sends the metadata

Extend the `new_entries` collector to read the data-attrs and include them.

**Files:**
- Modify: `templates/soft_pull.html` (~2755, in `saveAllChanges`)

- [ ] **Step 1: Find the anchor**

Inside `saveAllChanges`, the new-rows loop ends with:
```javascript
                        newEntries.push({
                            account_name: accountName,
                            balance_amount: balance,
                            payment_amount: payment,
                            category: category,
                            flag_for_including: isChecked
                        });
```

- [ ] **Step 2: Replace it with the metadata-carrying version**

```javascript
                        const num = (v) => {
                            const n = parseFloat(v);
                            return isNaN(n) ? null : n;
                        };
                        newEntries.push({
                            account_name: accountName,
                            balance_amount: balance,
                            payment_amount: payment,
                            category: category,
                            flag_for_including: isChecked,
                            // Pre-Fi metadata (undefined for manual rows -> sent as null).
                            subcategory: row.dataset.subcategory ?? null,
                            credit_limit: num(row.dataset.creditLimit),
                            account_responsibility: row.dataset.accountResponsibility ?? null,
                            account_mask: row.dataset.accountMask ?? null,
                            source: row.dataset.source ?? null,
                            client_token: row.dataset.clientToken ?? null
                        });
```

- [ ] **Step 3: Confirm the save endpoint accepts these keys (already true)**

The save path (`views.py` create branch) reads exactly these keys via
`entry_data.get(...)` and de-dupes on `client_token`. Confirm with the
existing automated test:
```bash
export DB_NAME_FOR_TEST=isa_test_db DB_USER_FOR_TEST=postgres DB_PASSWORD_FOR_TEST='<test-db-password>' DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_endpoint.TestSoftPullSaveIdempotency -v 1 2>&1 | tail -4
```
Expected: OK (the payload shape this task produces is what that test posts).

- [ ] **Step 4: Commit**

```bash
git add templates/soft_pull.html
git commit -m "feat(prefi-ui): send tradeline metadata in new_entries

saveAllChanges now reads the row data-attrs and includes subcategory/
credit_limit/account_responsibility/account_mask/source/client_token in the
save payload. This is what carries the taxonomy into the DB and lets the save
path de-dupe re-pulls on client_token. Manual rows send nulls (unchanged)."
```

---

## Task 3: Endpoint contract guard

Lock the endpoint response keys the UI depends on, so a future backend change
can't silently break the front end.

**Files:**
- Modify: `sales_app/tests/test_prefi_endpoint.py`

- [ ] **Step 1: Add the test to `TestPrefiEndpointTradelines`**

```python
    @patch("sales_app.views.prefi_client.prequalify")
    def test_rows_expose_every_key_the_ui_persists(self, mock_prequalify):
        """The UI stashes these as data-attrs and sends them back on save.
        If the endpoint stops emitting one, the UI silently drops it."""
        viability = VIABILITY.read_text(encoding="utf-8")
        mock_prequalify.return_value = {
            "Status": "Success", "Offers": [{"Score": "680-700"}]
        }
        with patch("sales_app.utils.prefi.report._pdf_text", return_value=viability):
            resp = self.client.post(
                self.url, data=json.dumps(self.body),
                content_type="application/json",
            )
        row = resp.json()["rows"][0]
        for key in ("account_name", "balance_amount", "payment_amount",
                    "category", "subcategory", "credit_limit",
                    "account_responsibility", "account_mask", "source",
                    "flag_for_including", "client_token"):
            self.assertIn(key, row, key)
```

- [ ] **Step 2: Run it**

```bash
export DB_NAME_FOR_TEST=isa_test_db DB_USER_FOR_TEST=postgres DB_PASSWORD_FOR_TEST='<test-db-password>' DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433
./.venv/Scripts/python.exe manage.py test sales_app.tests.test_prefi_endpoint.TestPrefiEndpointTradelines.test_rows_expose_every_key_the_ui_persists -v 2 2>&1 | tail -4
```
Expected: OK.

- [ ] **Step 3: Commit**

```bash
git add sales_app/tests/test_prefi_endpoint.py
git commit -m "test(prefi): guard the endpoint row keys the UI persists"
```

---

## Task 4: Run Pre-Fi button + consent modal (markup)

**Files:**
- Modify: `templates/soft_pull.html` (~1149 for the button; add modal near the
  other modals, e.g. after `saveConfirmModal` markup ~1868)

- [ ] **Step 1: Add the button beside Save**

Find:
```html
                                        <button id="saveChangesBtn" class="btn btn-primary btn-modern ml-md-3 mt-3 mt-mb-0">
```
Insert immediately BEFORE the `cancelChangesBtn` (so order reads Run Pre-Fi,
Cancel, Save). Find the container:
```html
                                    <div class="d-flex flex-column flex-md-row justify-content-end">
                                        <button id="cancelChangesBtn" class="btn btn-outline-danger rounded-pill px-4 mt-3 mt-mb-0" style="display: none;">
```
Change to:
```html
                                    <div class="d-flex flex-column flex-md-row justify-content-end">
                                        <button id="runPrefiBtn" type="button" class="btn btn-outline-primary rounded-pill px-4 mt-3 mt-mb-0 mr-md-auto">
                                            Run Pre-Fi
                                        </button>
                                        <button id="cancelChangesBtn" class="btn btn-outline-danger rounded-pill px-4 mt-3 mt-mb-0" style="display: none;">
```

- [ ] **Step 2: Add the consent modal + result banner markup**

Insert near the other Bootstrap modals (after the `saveConfirmModal` block, or
anywhere inside the page body before the closing scripts):
```html
                <!-- Pre-Fi FCRA consent -->
                <div class="modal fade" id="prefiConsentModal" tabindex="-1" role="dialog" aria-labelledby="prefiConsentLabel" aria-hidden="true">
                    <div class="modal-dialog modal-dialog-centered" role="document">
                        <div class="modal-content">
                            <div class="modal-body p-4">
                                <h4 class="modal-title mb-3 font-weight-bold" id="prefiConsentLabel">Pre-Fi soft credit pull</h4>
                                <!-- PLACEHOLDER: replace with legal-approved FCRA disclaimer copy. Bump disclaimer_version when wording changes. -->
                                <div class="mb-3" style="max-height: 240px; overflow-y: auto; font-size: 0.9rem;">
                                    <p>By continuing, the borrower authorizes a soft inquiry of their consumer credit report under the Fair Credit Reporting Act (FCRA). A soft inquiry does not affect the borrower's credit score. The borrower has been informed and consents to this inquiry.</p>
                                    <p class="text-muted mb-0"><em>[Placeholder disclaimer — pending legal-approved wording.]</em></p>
                                </div>
                                <div class="form-check mb-3">
                                    <input class="form-check-input" type="checkbox" id="prefiConsentCheck">
                                    <label class="form-check-label" for="prefiConsentCheck">The borrower agreed to the disclaimer above.</label>
                                </div>
                                <div class="d-flex justify-content-end">
                                    <button type="button" class="btn btn-outline-secondary rounded-pill mr-2" id="prefiConsentCancel">Cancel</button>
                                    <button type="button" class="btn btn-primary rounded-pill" id="prefiConsentRun" disabled>Run pull</button>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
                <!-- Pre-Fi result banner (hidden until a pull completes) -->
                <div id="prefiResultBanner" class="alert" role="alert" style="display: none;"></div>
```

- [ ] **Step 3: Verify template renders**

```bash
DB_HOST=127.0.0.1 DB_NAME=nonexistent ./.venv/Scripts/python.exe manage.py check 2>&1 | grep -iv "RuntimeWarning\|warnings.warn\|consistent migration\|^$" | tail -3
```
Expected: `System check identified no issues`.

- [ ] **Step 4: Commit**

```bash
git add templates/soft_pull.html
git commit -m "feat(prefi-ui): add Run Pre-Fi button + FCRA consent modal markup

Placeholder disclaimer tied to disclaimer_version v1; Run pull disabled until
the consent box is checked. Adds a hidden result banner element."
```

---

## Task 5: Consent modal behaviour + the pull

**Files:**
- Modify: `templates/soft_pull.html` (add JS in the main DOMContentLoaded
  script block, near the other button wiring ~3023)

- [ ] **Step 1: Add the wiring + fetch**

Insert after `document.getElementById('saveChangesBtn').addEventListener('click', showSaveConfirmDialog);`:
```javascript
            // ---- Pre-Fi soft pull ----
            (function wirePrefi() {
                const runBtn = document.getElementById('runPrefiBtn');
                const modalEl = document.getElementById('prefiConsentModal');
                const consentCheck = document.getElementById('prefiConsentCheck');
                const confirmRun = document.getElementById('prefiConsentRun');
                const cancelBtn = document.getElementById('prefiConsentCancel');
                const banner = document.getElementById('prefiResultBanner');
                if (!runBtn || !modalEl) return;

                const showBanner = (cls, html) => {
                    banner.className = 'alert ' + cls;
                    banner.innerHTML = html;
                    banner.style.display = 'block';
                };

                runBtn.addEventListener('click', function() {
                    consentCheck.checked = false;
                    confirmRun.disabled = true;
                    $('#prefiConsentModal').modal('show');   // Bootstrap 4 (jQuery) is loaded on this page
                });
                consentCheck.addEventListener('change', function() {
                    confirmRun.disabled = !consentCheck.checked;
                });
                cancelBtn.addEventListener('click', function() {
                    $('#prefiConsentModal').modal('hide');
                });

                confirmRun.addEventListener('click', async function() {
                    $('#prefiConsentModal').modal('hide');
                    showLoadingOverlay('Running Pre-Fi...');
                    try {
                        const resp = await fetch(`/user/{{ user.user_id }}/soft_pull/prefi/`, {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': getCookie('csrftoken')
                            },
                            body: JSON.stringify({ consent: true, disclaimer_version: 'v1' })
                        });
                        const payload = await resp.json().catch(() => ({}));
                        if (!resp.ok) {
                            showBanner('alert-danger', payload.error || 'The Pre-Fi lookup failed. Enter the accounts manually.');
                            return;
                        }
                        const rows = payload.rows || [];
                        const inserted = insertPrefiRows(rows);
                        renderPrefiSummary(payload.summary || {}, rows.length, inserted, showBanner);
                    } catch (e) {
                        showBanner('alert-danger', 'Could not reach Pre-Fi. Enter the accounts manually.');
                    } finally {
                        hideLoadingOverlay();
                    }
                });
            })();
```

**All three APIs above are VERIFIED present in this file (checked 2026-07-23):**
- `showLoadingOverlay()` (~2862) and `hideLoadingOverlay()` (~2906) — both defined.
- jQuery 3.5.1 slim (~1287) + Bootstrap 4.5.0 JS (~1291) are loaded.
- **Use the jQuery modal API** — `$('#id').modal('show'|'hide')`. Working
  precedent in this same file: `$('#bulkInsertModal').modal('hide')` (~3320).

⚠️ Do NOT copy the modal pattern from `showSaveConfirmDialog` (~2952). It uses
`new bootstrap.Modal(...)`, which is the Bootstrap **5** API, while this page
loads Bootstrap **4.5.0** — there is no global `bootstrap` object in BS4, so
that call throws. It is a pre-existing bug in that dialog, out of scope here,
but it means that function is the wrong template to imitate.

- [ ] **Step 2: Sanity-check the API choice still holds**

```bash
grep -nE "jquery|bootstrap.*\.min\.js|\\\$\('#[a-zA-Z]+'\)\.modal" templates/soft_pull.html | head
```
Expected: jQuery + Bootstrap 4.x includes, and the `$('#bulkInsertModal').modal`
precedent. If the page has since migrated to Bootstrap 5, switch to
`new bootstrap.Modal(...)` instead.

- [ ] **Step 3: Verify template renders**

```bash
DB_HOST=127.0.0.1 DB_NAME=nonexistent ./.venv/Scripts/python.exe manage.py check 2>&1 | grep -iv "RuntimeWarning\|warnings.warn\|consistent migration\|^$" | tail -3
```
Expected: `System check identified no issues`.

- [ ] **Step 4: Commit**

```bash
git add templates/soft_pull.html
git commit -m "feat(prefi-ui): consent modal wiring + pull fetch

Run Pre-Fi opens the consent modal; Run pull enabled only when consent is
checked; on confirm it POSTs to the prefi endpoint with the loading overlay
and routes success to the row inserter / errors to the banner."
```

---

## Task 6: Row inserter (with heloc/second routing + token dedupe) and summary

**Files:**
- Modify: `templates/soft_pull.html` (add JS functions near `insertBulkEntries` ~3216)

- [ ] **Step 1: Add `insertPrefiRows` and `renderPrefiSummary`**

Model the routing on `insertBulkEntries`, but add the missing heloc/
second_mortgage cases and pass the metadata through prefillData.
```javascript
            // Category -> accordion container + type used by createNewAccordionRow.
            // Adds heloc/second_mortgage (insertBulkEntries omits them).
            function prefiAccordionFor(category) {
                switch (category) {
                    case 'mortgage':        return ['#collapseMortgage', 'mortgage'];
                    case 'second_mortgage': return ['#collapseHelocSecond', 'second_mortgage'];
                    case 'heloc':           return ['#collapseHelocSecond', 'heloc'];
                    case 'revolving':       return ['#collapseRevolving', 'revolving'];
                    case 'installment':     return ['#collapseInstallment', 'installment'];
                    case 'auto_loan':       return ['#collapseAuto', 'auto'];
                    case 'student_loan':    return ['#collapseStudent', 'student_loan'];
                    default:                return ['#collapseInstallment', 'installment'];
                }
            }

            // Insert Pre-Fi rows into their accordions. Returns count inserted.
            // Skips any row whose client_token already exists in the DOM so a
            // re-pull does not stack duplicate editable rows.
            function insertPrefiRows(rows) {
                let inserted = 0;
                const seen = new Set(
                    Array.from(document.querySelectorAll('.entry-row[data-client-token]'))
                         .map(r => r.dataset.clientToken)
                );
                rows.forEach(function(row) {
                    if (row.client_token && seen.has(row.client_token)) return;
                    const [sel, type] = prefiAccordionFor(row.category);
                    const container = document.querySelector(sel);
                    if (!container) return;
                    const prefill = {
                        lender: row.account_name,
                        balance: row.balance_amount,
                        payment: row.payment_amount,
                        category: row.category,
                        flag_for_including: row.flag_for_including,
                        subcategory: row.subcategory,
                        credit_limit: row.credit_limit,
                        account_mask: row.account_mask,
                        account_responsibility: row.account_responsibility,
                        source: row.source,
                        client_token: row.client_token
                    };
                    const newRow = createNewAccordionRow(container, type, prefill);
                    if (newRow) {
                        saveAccordionRow(newRow);   // commit to a display row (keeps data-attrs)
                        if (row.client_token) seen.add(row.client_token);
                        inserted++;
                    }
                });
                recalculateTotals();
                updateHeaderCheckboxStates();
                markAsChanged();
                return inserted;
            }

            function renderPrefiSummary(summary, returned, inserted, showBanner) {
                if (returned === 0) {
                    showBanner('alert-warning', 'Pre-Fi found no accounts — enter them manually.');
                    return;
                }
                const parts = [];
                parts.push(`<strong>Pre-Fi:</strong> inserted ${inserted} of ${returned} account(s).`);
                if (summary.fico) parts.push(`FICO ${summary.fico}.`);
                const skipped = returned - inserted;
                if (skipped > 0) parts.push(`${skipped} already present (skipped).`);
                // NOTE: prequalification_url is intentionally NOT shown — internal/audit only.
                let cls = 'alert-success';
                if (summary.credit_freeze) {
                    cls = 'alert-warning';
                    parts.push('<strong>Credit is frozen</strong> — results may be incomplete.');
                }
                showBanner(cls, parts.join(' '));
            }
```

- [ ] **Step 2: Verify template renders**

```bash
DB_HOST=127.0.0.1 DB_NAME=nonexistent ./.venv/Scripts/python.exe manage.py check 2>&1 | grep -iv "RuntimeWarning\|warnings.warn\|consistent migration\|^$" | tail -3
```
Expected: `System check identified no issues`.

- [ ] **Step 3: Commit**

```bash
git add templates/soft_pull.html
git commit -m "feat(prefi-ui): insert returned rows into accordions + summary

insertPrefiRows routes each row to its accordion (adds heloc/second_mortgage
that insertBulkEntries lacks), passes the metadata through prefillData, and
skips rows whose client_token is already in the DOM so re-pulls don't stack
duplicates. renderPrefiSummary shows FICO / credit-freeze / empty states; the
dashboard link is deliberately never surfaced."
```

---

## Task 7: Manual end-to-end verification

No JS test framework exists, so verify against the running app with a mocked
response (no real credit pull).

**Files:** none (verification only).

- [ ] **Step 1: Start the server**

```bash
DB_HOST=127.0.0.1 DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_PORT=5433 \
  DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
  ./.venv/Scripts/python.exe manage.py runserver
```

- [ ] **Step 2: Mock the endpoint in devtools**

Open a client's soft-pull page. In the browser console, stub `fetch` for the
prefi URL to return a canned response (mirrors the real shape), so no live pull
runs:
```javascript
const _f = window.fetch;
window.fetch = (u, o) => u.includes('/soft_pull/prefi/')
  ? Promise.resolve(new Response(JSON.stringify({
      rows: [
        {account_name:'EXAMPLE AUTO FINANCE', balance_amount:18500, payment_amount:410,
         category:'auto_loan', subcategory:'auto', credit_limit:null,
         account_responsibility:'I', account_mask:'X3310', source:'prefi',
         flag_for_including:true, client_token:'prefi_demo_auto'},
        {account_name:'JPMCB CARD', balance_amount:1799, payment_amount:40,
         category:'revolving', subcategory:'credit_card', credit_limit:2000,
         account_responsibility:'I', account_mask:'X9968', source:'prefi',
         flag_for_including:true, client_token:'prefi_demo_card'}
      ],
      summary:{total:2, with_balance:2, fico:'680-700', credit_freeze:false,
               prequalification_url:'https://internal/should-not-appear'},
      warnings:[]
    }), {status:200, headers:{'Content-Type':'application/json'}}))
  : _f(u, o);
```

- [ ] **Step 2: Walk the checklist**

Confirm each, and note the result:
- Click **Run Pre-Fi** → consent modal opens; **Run pull** is disabled.
- Tick the consent box → **Run pull** enables.
- Click **Run pull** → overlay shows; the auto row lands in the Auto accordion
  and the card in Revolving, both pre-checked and editable.
- The result banner shows "inserted 2 of 2" and "FICO 680-700".
- The dashboard URL does **not** appear anywhere in the page (search the DOM).
- Click **Run Pre-Fi** again, run again → banner says "2 already present
  (skipped)"; no duplicate rows appear.
- Click **Save** → the save POST body (Network tab) includes `subcategory`,
  `client_token`, `credit_limit`, `account_mask` on the new entries.
- Set the mock's `credit_freeze:true` → banner is a warning and mentions the
  freeze. Set `rows:[]` → banner says "found no accounts". Return a `{status:422,
  ... error:'No credit file found'}` → red banner with that text, no rows
  inserted.

- [ ] **Step 3: Record the outcome**

Because this is manual, write what was observed (pass/fail per checklist item)
into the PR description or a short note. Do not claim it passed without having
walked it.

---

## Self-Review Notes

**Spec coverage.** Consent modal → Task 4/5. Pull fetch → Task 5. Results into
accordions → Task 6. Metadata persistence → Tasks 1–2 (+ contract guard Task 3).
Re-pull dedupe → Task 6. Summary/edge cases (empty/freeze/error) → Tasks 5–6.
Dashboard link internal → Task 6 (never rendered). Placeholder disclaimer →
Task 4.

**Ordering matters.** Tasks 1→2→…→6 must be applied in order because they edit
overlapping regions of one file and later tasks call functions/attrs earlier
tasks introduce. Re-search anchors if line numbers drift.

**Verification honesty.** The save seam (the highest-risk part — does the
taxonomy actually reach the DB) is covered by the automated
`TestSoftPullSaveIdempotency` + the Task 3 contract guard. Everything else is
manual (Task 7), because the repo has no JS test harness. The plan does not
pretend otherwise.

**Deliberate reuse.** Task 6 mirrors the existing `insertBulkEntries` rather
than inventing a new insert path — same `createNewAccordionRow`→
`saveAccordionRow` flow, so Pre-Fi rows behave exactly like bulk-inserted ones,
plus the two gaps that matter here (heloc/second routing, metadata).

**Assumptions verified, not assumed.** Task 5's helper names
(`show/hideLoadingOverlay`) and the Bootstrap-4 jQuery modal API were checked
against the file before this plan was committed, and a pre-existing
Bootstrap-5-API-on-Bootstrap-4 bug in `showSaveConfirmDialog` is flagged there
so it isn't copied.

**Numbered "Step 2" appears twice in Task 7** (mock, then checklist) — follow
them in written order.
