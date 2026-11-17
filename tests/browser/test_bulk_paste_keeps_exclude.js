/**
 * A rep's exclude decision must survive a re-paste.
 *
 * The category-scoped replace deletes the existing row, taking its unticked
 * checkbox with it. If the pasted replacement comes back ticked, the rep's
 * decision is silently reverted -- and that decision feeds the client's
 * savings figures.
 *
 * NOTE: this guards the replace, not the original duplication bug. Remove the
 * replace entirely and this still passes, because the untouched original row
 * keeps its tick. It fails only when the replace is present without the
 * priorInclude carry-over -- which is exactly the regression it was written
 * for. Do not read a pass here as evidence the replace is working; that is
 * test_bulk_paste_no_duplication.js.
 *
 * Usage: node test_bulk_paste_keeps_exclude.js <sessionid>
 */
const { openSoftPull, pasteReport, finish } = require('./_harness');

const EXCLUDED_LENDER = 'LENDER BRAVO';

const PASTE = [
  'Y\tOpen\tLENDER ALPHA\tRevolving\t1000\tM50\tI\tTransUnion',
  'Y\tOpen\tLENDER BRAVO\tRevolving\t2000\tM60\tI\tTransUnion',
  'Y\tOpen\tLENDER CHARLIE\tRevolving\t3000\tM70\tI\tTransUnion',
].join('\n');

(async () => {
  const { browser, page, jsErrors } = await openSoftPull(process.argv[2]);

  // Returns the checkbox state of the named row, or 'ROW_MISSING'.
  const tickOf = (lender) =>
    page.evaluate((name) => {
      for (const r of document.querySelectorAll('#collapseRevolving .entry-row')) {
        const p = r.querySelector('.name-column p');
        const i = r.querySelector('.name-column input[type="text"]');
        const label = (p ? p.textContent : i ? i.value : '').trim();
        if (label === name) {
          const box = r.querySelector('.name-column input[type="checkbox"]');
          return box ? box.checked : null;
        }
      }
      return 'ROW_MISSING';
    }, lender);

  // The rep excludes one account.
  await page.evaluate((name) => {
    for (const r of document.querySelectorAll('#collapseRevolving .entry-row')) {
      const p = r.querySelector('.name-column p');
      const i = r.querySelector('.name-column input[type="text"]');
      const label = (p ? p.textContent : i ? i.value : '').trim();
      if (label === name) {
        const box = r.querySelector('.name-column input[type="checkbox"]');
        if (box && box.checked) box.click();
      }
    }
  }, EXCLUDED_LENDER);
  await page.waitForTimeout(200);

  const beforeTick = await tickOf(EXCLUDED_LENDER);
  console.log(`BEFORE paste: ${EXCLUDED_LENDER} checked = ${beforeTick}`);

  await pasteReport(page, PASTE);

  const afterTick = await tickOf(EXCLUDED_LENDER);
  console.log(`AFTER  paste: ${EXCLUDED_LENDER} checked = ${afterTick}`);
  await browser.close();

  const failures = [];
  if (beforeTick !== false)
    failures.push(`setup: could not exclude ${EXCLUDED_LENDER} (checked=${beforeTick})`);
  if (afterTick === 'ROW_MISSING')
    failures.push(`${EXCLUDED_LENDER} disappeared entirely after the paste`);
  else if (afterTick !== false)
    failures.push(
      `re-pasting silently re-included ${EXCLUDED_LENDER} (checked=${afterTick}); ` +
        `the rep's exclude decision was reverted`
    );

  finish(failures, jsErrors);
})().catch((e) => {
  console.error('ERROR', e);
  process.exit(2);
});
