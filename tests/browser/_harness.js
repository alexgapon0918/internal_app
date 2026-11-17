/**
 * Shared setup for the soft-pull browser tests.
 *
 * These drive a real Chromium against a locally-running dev server pointed at
 * isa_test_db. They are not wired into CI -- see README.md for how to run them.
 */
const { chromium } = require('playwright-core');

// The npm package expects a different build than the cached one, so point at
// the cached binary explicitly. Override with CHROME_PATH if yours differs.
const CHROME =
  process.env.CHROME_PATH ||
  'C:\\Users\\mamma\\AppData\\Local\\ms-playwright\\chromium-1228\\chrome-win64\\chrome.exe';

const BASE = process.env.BASE_URL || 'http://127.0.0.1:8000';
const USER_ID = 154;

/** Open the soft-pull page for the seeded client as a logged-in rep. */
async function openSoftPull(sessionid) {
  if (!sessionid) throw new Error('pass the sessionid printed by seed_bulkpaste.py');

  const browser = await chromium.launch({ executablePath: CHROME, headless: true });
  const ctx = await browser.newContext();
  await ctx.addCookies([
    { name: 'sessionid', value: sessionid, domain: '127.0.0.1', path: '/' },
  ]);
  const page = await ctx.newPage();

  const jsErrors = [];
  page.on('pageerror', (e) => jsErrors.push(String(e)));

  const resp = await page.goto(`${BASE}/user/${USER_ID}/soft_pull/`, {
    waitUntil: 'domcontentloaded',
  });
  if (resp.status() !== 200) {
    await browser.close();
    throw new Error(
      `soft_pull page returned HTTP ${resp.status()} -- is the dev server up ` +
        `and pointed at isa_test_db, and was the seed script run?`
    );
  }
  return { browser, page, jsErrors };
}

/** Paste report text through the real modal: type, Preview, Insert. */
async function pasteReport(page, text, { insert = true } = {}) {
  await page.evaluate(() => window.jQuery('#bulkInsertModal').modal('show'));
  await page.waitForTimeout(600);
  await page.fill('#bulkDataTextarea', text);
  await page.click('#previewBulkData');
  await page.waitForTimeout(400);
  if (insert) {
    await page.click('#insertBulkData');
    await page.waitForTimeout(600);
  }
}

/** Report and exit. Non-zero exit means the suite failed. */
function finish(failures, jsErrors) {
  const all = failures.concat(
    jsErrors && jsErrors.length ? [`JS errors: ${jsErrors.join(' | ')}`] : []
  );
  if (all.length) {
    console.log('\nFAIL');
    all.forEach((f) => console.log('  - ' + f));
    process.exit(1);
  }
  console.log('\nPASS');
}

module.exports = { openSoftPull, pasteReport, finish, BASE, USER_ID };
