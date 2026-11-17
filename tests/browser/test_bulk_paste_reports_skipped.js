/**
 * Lines the parser rejects must be reported, not swallowed.
 *
 * parseBulkData skips any line with fewer than 7 tab-separated columns, and
 * any row that is not open / has no balance / has no payment. The caller only
 * alerted when EVERY line failed, so a rep pasting a report where some rows
 * wrapped saw entries appear and assumed it all landed, while the missing
 * accounts silently understated the client's debt.
 *
 * Usage: node test_bulk_paste_reports_skipped.js <sessionid>
 */
const { openSoftPull, pasteReport, finish } = require('./_harness');

// Two parseable rows, then two the parser drops: one wrapped (too few
// columns) and one closed account.
const PASTE = [
  'Y\tOpen\tLENDER ALPHA\tRevolving\t1000\tM50\tI\tTransUnion',
  'Y\tOpen\tLENDER BRAVO\tRevolving\t2000\tM60\tI\tTransUnion',
  'Y\tOpen\tWRAPPED CREDITOR\tRevolving',
  'Y\tClosed\tLENDER DELTA\tRevolving\t4000\tM80\tI\tTransUnion',
].join('\n');

const EXPECTED_PARSED = 2;
const EXPECTED_SKIPPED = 2;

(async () => {
  const { browser, page, jsErrors } = await openSoftPull(process.argv[2]);

  // Preview only -- the warning must be visible BEFORE the rep commits.
  await pasteReport(page, PASTE, { insert: false });

  const result = await page.evaluate(() => {
    const countEl = document.getElementById('previewCount');
    const warnEl = document.getElementById('bulkSkippedWarning');
    return {
      parsedShown: countEl ? countEl.textContent.trim() : null,
      warningExists: !!warnEl,
      warningVisible: warnEl ? warnEl.offsetParent !== null : false,
      warningText: warnEl ? warnEl.textContent.trim() : null,
    };
  });
  console.log('PREVIEW:', JSON.stringify(result));
  await browser.close();

  const failures = [];
  if (result.parsedShown !== String(EXPECTED_PARSED))
    failures.push(`preview count is ${result.parsedShown}, expected ${EXPECTED_PARSED}`);
  if (!result.warningExists)
    failures.push(
      `no #bulkSkippedWarning element -- ${EXPECTED_SKIPPED} unparseable lines were ` +
        `dropped with no feedback to the rep`
    );
  else {
    if (!result.warningVisible)
      failures.push('#bulkSkippedWarning exists but is not visible');
    if (!new RegExp(`\\b${EXPECTED_SKIPPED}\\b`).test(result.warningText || ''))
      failures.push(
        `warning does not state how many lines were skipped: "${result.warningText}"`
      );
  }

  finish(failures, jsErrors);
})().catch((e) => {
  console.error('ERROR', e);
  process.exit(2);
});
