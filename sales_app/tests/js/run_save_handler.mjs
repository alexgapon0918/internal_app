// EXSTNGIMPL-366. Runs the real saveAllChanges from templates/soft_pull.html
// against a stubbed page, and reports what the rep would have seen.
//
// The point is the SCOPE. The handler is evaluated with only the globals the
// page genuinely defines elsewhere, listed one by one below. Anything else it
// reaches for throws ReferenceError -- which is the bug this ticket was filed
// for, and the reason a server-side test suite could not catch it.
//
// Usage: node run_save_handler.mjs <handler.js> <scenario>
import fs from 'fs';

const [, , file, scenario] = process.argv;
const source = fs.readFileSync(file, 'utf8').replace(/\{\{ user\.user_id \}\}/g, '198074');

const alerts = [];
const confirmations = [];
const consoleErrors = [];
const panelApplied = [];
const fieldErrors = [];

// --- the page's own helpers, and nothing more ---
globalThis.alert = (m) => alerts.push(String(m));
globalThis.showLoadingOverlay = () => {};
globalThis.hideLoadingOverlay = () => {};
globalThis.getCookie = () => 'csrf-token';
globalThis.resetChanges = () => {};
globalThis.recalculateTotals = () => {
  if (scenario === 'display-breaks') {
    throw new TypeError("Cannot read properties of null (reading 'value')");
  }
};
globalThis.showSaveConfirmation = (message = 'Changes saved', options = {}) =>
  confirmations.push({ message: String(message), tone: options.tone || 'success' });
globalThis.collectSoftPullSavePayload = () => ({
  new_entries: [], updated_entries: [], deleted_entries: [],
});
globalThis.softPullNewEntryRows = [];
// EXSTNGIMPL-382: the summary panel's two hooks into the handler.
globalThis.applySavedSummaryPanel = (result) => panelApplied.push(result ? result.user_details ?? null : null);
globalThis.showSummaryFieldError = (field, message) => {
  if (!field) return false;
  fieldErrors.push({ field, message: String(message) });
  return true;
};
globalThis.console = { ...console, error: (...a) => consoleErrors.push(a.map(String).join(' ')) };

const panel = {
  id: 'softPullBenefitsPanel',
  set outerHTML(value) {
    if (scenario === 'panel-swap-throws') {
      throw new DOMException('failed to parse server HTML');
    }
    panel.swapped = value;
  },
  get outerHTML() { return panel.swapped; },
};
globalThis.document = { getElementById: (id) => (id === 'softPullBenefitsPanel' ? panel : null) };

const RESPONSES = {
  ok:                 { ok: true,  body: { success: true, message: 'Saved.', benefits_html: '<div>fresh</div>', benefits_refreshed: true, created_entry_ids: [] } },
  'display-breaks':   { ok: true,  body: { success: true, message: 'Saved.', benefits_html: '<div>fresh</div>', benefits_refreshed: true, created_entry_ids: [] } },
  'panel-swap-throws':{ ok: true,  body: { success: true, message: 'Saved.', benefits_html: '<div>fresh</div>', benefits_refreshed: true, created_entry_ids: [7] } },
  'stale-panel':      { ok: true,  body: { success: true, message: 'Saved.', benefits_html: '', benefits_refreshed: false, created_entry_ids: [] } },
  'server-rejects':   { ok: true,  body: { success: false, message: 'Cash amount is not a number' } },
  'field-rejected':   { ok: true,  body: { success: false, message: 'A client with this email already exists.', field: 'email' } },
  'details-saved':    { ok: true,  body: { success: true, message: 'Client details updated.', benefits_html: '<div>fresh</div>', benefits_refreshed: true, created_entry_ids: [], user_details: { inputs: { email: 'new@example.com' }, displays: { email: 'new@example.com' } } } },
  'http-500':         { ok: false, body: {} },
};

globalThis.fetch = async () => {
  if (scenario === 'network-down') throw new TypeError('Failed to fetch');
  const r = RESPONSES[scenario];
  if (!r) throw new Error(`unknown scenario ${scenario}`);
  return { ok: r.ok, json: async () => r.body };
};

// Rows the handler should stamp, so stamping can be observed.
const stampedRows = [];
if (scenario === 'panel-swap-throws') {
  const attrs = { 'data-temp-id': 'tmp-1' };
  globalThis.softPullNewEntryRows = [{
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    setAttribute: (k, v) => { attrs[k] = v; },
    removeAttribute: (k) => { delete attrs[k]; },
  }];
  stampedRows.push(attrs);
}

let threw = null;
try {
  const fn = eval(`(${source.trim().replace(/^async function saveAllChanges\(\)/, 'async function ()')})`);
  await fn();
} catch (e) {
  threw = `${e.name}: ${e.message}`;
}

process.stdout.write(JSON.stringify({
  alerts, confirmations, consoleErrors, threw, panelApplied, fieldErrors,
  saveFailureShown: alerts.some((a) => /error saving/i.test(a)),
  stampedRows,
}));
