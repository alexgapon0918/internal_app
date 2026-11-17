/**
 * The category header's "(N)" must keep up with the rows below it.
 *
 * EXSTNGIMPL-254: .soft-pull-included-count is rendered server-side from the
 * initial entry lists and nothing updated it afterwards, so the header kept
 * the page-load number while the list moved on -- "REVOLVING (7)" above 17
 * rows. That happens on any page where rows were pasted or pulled, whether or
 * not the duplication bug (PR #242) fired.
 *
 * Checks three ways the count can drift: a paste that adds rows, an eye toggle
 * that moves a row from included to excluded, and a delete.
 *
 * Usage: node test_header_count_tracks_rows.js <sessionid>
 */
const { openSoftPull, pasteReport, finish } = require('./_harness');

// Two accounts the seeded client does NOT have, so the paste grows the list.
// (The seed's three are ALPHA / BRAVO / CHARLIE.)
const PASTE = [
  'Y\tOpen\tLENDER ALPHA\tRevolving\t1000\tM50\tI\tTransUnion',
  'Y\tOpen\tLENDER BRAVO\tRevolving\t2000\tM60\tI\tTransUnion',
  'Y\tOpen\tLENDER CHARLIE\tRevolving\t3000\tM70\tI\tTransUnion',
  'Y\tOpen\tLENDER DELTA\tRevolving\t4000\tM80\tI\tTransUnion',
  'Y\tOpen\tLENDER ECHO\tRevolving\t5000\tM90\tI\tTransUnion',
].join('\n');

const read = (page) =>
  page.evaluate(() => {
    const accordion = document.querySelector('#accordionRevolving');
    const box = document.querySelector('#collapseRevolving');
    const rows = Array.from(box.querySelectorAll('.entry-row'));
    const headerText = accordion.querySelector('.soft-pull-included-count').textContent.trim();
    const excludedText = accordion.querySelector('.soft-pull-excluded-header').textContent.trim();
    return {
      // What the header claims.
      headerCount: parseInt(headerText.replace(/[()]/g, ''), 10),
      headerExcluded: parseInt((excludedText.match(/\d+/) || ['-1'])[0], 10),
      // What is actually on screen.
      rows: rows.length,
      ticked: rows.filter((r) => {
        const cb = r.querySelector('.name-column input[type="checkbox"]');
        return cb && cb.checked;
      }).length,
      // The toggle must stay in charge of this span's visibility.
      excludedHidden: accordion
        .querySelector('.soft-pull-excluded-header')
        .classList.contains('d-none'),
    };
  });

(async () => {
  const { browser, page, jsErrors } = await openSoftPull(process.argv[2]);
  const failures = [];

  const check = (label, s) => {
    console.log(`${label.padEnd(16)}`, JSON.stringify(s));
    if (s.headerCount !== s.ticked)
      failures.push(
        `${label}: header says (${s.headerCount}) but ${s.ticked} of ${s.rows} rows ` +
          `are ticked -- the header and the list disagree`
      );
    if (s.headerExcluded !== s.rows - s.ticked)
      failures.push(
        `${label}: header says ${s.headerExcluded} excluded, ${s.rows - s.ticked} rows are unticked`
      );
    if (!s.excludedHidden)
      failures.push(
        `${label}: the excluded span lost its d-none -- only the Show/Hide ` +
          `Additional Debts toggle may show it`
      );
  };

  check('on load', await read(page));

  // 1. Paste: two accounts the client does not have yet.
  await pasteReport(page, PASTE);
  const afterPaste = await read(page);
  check('after paste', afterPaste);
  if (afterPaste.rows !== 5)
    failures.push(`after paste: expected 5 revolving rows, saw ${afterPaste.rows}`);

  // 2. Eye toggle: excluding a row must move it out of the included count.
  await page.click('#collapseRevolving .entry-row .eye-toggle-icon');
  await page.waitForTimeout(300);
  const afterToggle = await read(page);
  check('after exclude', afterToggle);
  if (afterToggle.headerCount !== afterPaste.headerCount - 1)
    failures.push(
      `after exclude: header went ${afterPaste.headerCount} -> ${afterToggle.headerCount}, ` +
        `expected ${afterPaste.headerCount - 1}`
    );

  // 3. Delete: the row leaves the list, so it must leave the header too.
  await page.click('#collapseRevolving .entry-row img[alt="Remove"]');
  await page.waitForTimeout(300);
  const afterDelete = await read(page);
  check('after delete', afterDelete);
  if (afterDelete.rows !== afterToggle.rows - 1)
    failures.push(`after delete: expected ${afterToggle.rows - 1} rows, saw ${afterDelete.rows}`);

  await browser.close();
  finish(failures, jsErrors);
})().catch((e) => {
  console.error(e);
  process.exit(2);
});
