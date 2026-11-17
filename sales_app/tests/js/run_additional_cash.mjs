// EXSTNGIMPL-359. Runs the REAL Additional-cash input handler from
// soft_pull.html. The listener body and the money helpers are extracted from
// the template by the Python test and assembled into <bundle.js>; nothing in
// this file reimplements them.
//
// Usage: node run_additional_cash.mjs <bundle.js> <field> <typed> [otherStart] [paymentPerDollar]
import fs from 'fs';
import path from 'path';
import { pathToFileURL } from 'url';

const [, , file, field, typed, otherStart = '999', perDollar = '0.0063206802'] = process.argv;

const marks = [];
globalThis.markAsChanged = () => marks.push(1);
globalThis.updateRowDisplay = () => {};
globalThis.updateTotal = () => {};
globalThis.softPullHomeMarketValue = null;
globalThis.softPullRequestedCashOut = null;
globalThis.syncingAdditional = false;
// The engine's payment per dollar (6.5%, 360 months); '' = no rate on file.
globalThis.paymentPerDollar = parseFloat(perDollar);

const makeInput = (name, value) => ({
  value,
  getAttribute: (k) => (k === 'data-cash-field' ? name : null),
});
const cashInput = makeInput('additional_cash', '');
const pmtInput = makeInput('additional_payment', '');
const row = {
  style: { display: '' },
  getAttribute: (k) => (k === 'data-cash-row' ? 'additional' : null),
  querySelector: (sel) =>
    sel.includes('additional_cash') ? cashInput
      : sel.includes('additional_payment') ? pmtInput
      : null,
};

const edited = field === 'additional_cash' ? cashInput : pmtInput;
const other = field === 'additional_cash' ? pmtInput : cashInput;
edited.value = typed;
other.value = otherStart;

const { handleInput } = await import(pathToFileURL(path.resolve(file)).href);

let threw = null;
try {
  handleInput(edited, row);
} catch (e) {
  threw = `${e.name}: ${e.message}`;
}

process.stdout.write(JSON.stringify({
  threw,
  cashBox: cashInput.value,
  paymentBox: pmtInput.value,
  captured: globalThis.softPullRequestedCashOut,
  capturedType: typeof globalThis.softPullRequestedCashOut,
  markedChanged: marks.length > 0,
}));
