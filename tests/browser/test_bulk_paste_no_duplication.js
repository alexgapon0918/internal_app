/**
 * Bulk-pasting a report must not stack rows onto the ones already rendered,
 * and must not touch categories the paste does not mention.
 *
 * Reproduces the client 124986 defect: 13 stored revolving rows displayed as
 * 17, at 1.94x the true balance, because insertBulkEntries appended without
 * replacing. Here 3 seeded rows pasted back should stay 3, not become 6.
 *
 * Usage: node test_bulk_paste_no_duplication.js <sessionid>
 */
const { openSoftPull, pasteReport, finish } = require('./_harness');

// The same three accounts the client already has saved.
const PASTE = [
  'Y\tOpen\tLENDER ALPHA\tRevolving\t1000\tM50\tI\tTransUnion',
  'Y\tOpen\tLENDER BRAVO\tRevolving\t2000\tM60\tI\tTransUnion',
  'Y\tOpen\tLENDER CHARLIE\tRevolving\t3000\tM70\tI\tTransUnion',
].join('\n');

const EXPECTED_ROWS = 3;
const EXPECTED_TOTAL = '$6,000.00';

(async () => {
  const { browser, page, jsErrors } = await openSoftPull(process.argv[2]);

  const read = () =>
    page.evaluate(() => {
      const box = document.querySelector('#collapseRevolving');
      const rows = box.querySelectorAll('.entry-row');
      const totalEl = box.querySelector('.total-row .balance-column p');
      const inst = document.querySelector('#collapseInstallment');
      return {
        rows: rows.length,
        total: totalEl ? totalEl.textContent.trim() : null,
        lenders: Array.from(rows).map((r) => {
          const p = r.querySelector('.name-column p');
          const i = r.querySelector('.name-column input[type="text"]');
          return (p ? p.textContent : i ? i.value : '?').trim();
        }),
        installmentRows: inst ? inst.querySelectorAll('.entry-row').length : -1,
      };
    });

  const before = await read();
  console.log('BEFORE:', JSON.stringify(before));

  await pasteReport(page, PASTE);

  const after = await read();
  console.log('AFTER :', JSON.stringify(after));
  await browser.close();

  const failures = [];
  if (before.rows !== EXPECTED_ROWS)
    failures.push(`setup: expected ${EXPECTED_ROWS} seeded rows, saw ${before.rows}`);
  if (after.rows !== EXPECTED_ROWS)
    failures.push(
      `pasting ${EXPECTED_ROWS} already-present accounts changed the row count to ` +
        `${after.rows} (expected ${EXPECTED_ROWS} -- rows were stacked, not replaced)`
    );
  if (after.total !== EXPECTED_TOTAL)
    failures.push(`revolving total is ${after.total}, expected ${EXPECTED_TOTAL}`);
  if (after.installmentRows !== before.installmentRows)
    failures.push(
      `a revolving-only paste changed the installment row count from ` +
        `${before.installmentRows} to ${after.installmentRows} -- the replace must ` +
        `be scoped to pasted categories only`
    );

  finish(failures, jsErrors);
})().catch((e) => {
  console.error('ERROR', e);
  process.exit(2);
});
