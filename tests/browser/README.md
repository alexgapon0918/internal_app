# Browser tests

Playwright scripts that drive the real soft-pull page in Chromium. They cover
behaviour that lives in inline template JavaScript and so cannot be reached
from the Django suite.

**These do not run in CI.** `ci-cd.yml` runs `sales_app.tests.test_services`
only. Run them by hand when touching the bulk-paste or Pre-Fi row-insertion
code in `templates/soft_pull.html`.

## What they cover

| Script | Guards against |
|---|---|
| `test_bulk_paste_no_duplication.js` | Pasting a report stacking rows onto ones already rendered, and the replace reaching categories the paste never mentioned |
| `test_bulk_paste_keeps_exclude.js` | A re-paste silently reverting a rep's exclude decision. Guards the replace's tick carry-over, *not* the duplication bug — it passes with the replace removed entirely |
| `test_bulk_paste_reports_skipped.js` | Lines the parser rejects being dropped with no feedback |
| `test_header_count_tracks_rows.js` | A category header's `(N)` going stale against the rows below it after a paste, an eye toggle or a delete |

The first reproduces the client 124986 defect: 13 stored revolving rows
displayed as 17, at 1.94x the true balance.

## Setup

One-time, in this directory (`node_modules/` here is gitignored):

```
npm install
```

Chromium itself is expected at the cached Playwright location. Override with
`CHROME_PATH` if yours differs; override the server with `BASE_URL`.

## Running

Start a dev server against the **test** database — the `.env` defaults point at
production:

```
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<pw>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<pw>' \
./.venv/Scripts/python.exe manage.py runserver 127.0.0.1:8000 --noreload
```

Then, for each test, re-seed and pass the printed session key:

```
./.venv/Scripts/python.exe tests/browser/seed_bulkpaste.py     # prints SESSION=...
node tests/browser/test_bulk_paste_no_duplication.js <SESSION>
```

Seed fresh before every script — each one mutates the page, and the seed resets
client 154 to a known three revolving rows plus one installment row.

Exit code 0 means pass; 1 means assertions failed; 2 means the harness errored.

## Gotchas

- `DEBUG=False` caches templates. **Restart the dev server after editing
  `soft_pull.html`** or you will test stale markup and think a fix did nothing.
- Delete the seeded rows when you are done. `DB_NAME_FOR_TEST=isa_test_db` with
  `keepdb=True` means the Django suite runs against this same database, and
  leftover `soft_pull_entries` rows make it error:

  ```
  DELETE FROM soft_pull_entries WHERE user_id = 154;
  DELETE FROM financial_status WHERE user_id = 154;
  ```
- The seed disconnects `financial_status_refresh_cached_savings`; creating a
  `FinancialStatus` otherwise aborts the transaction on this minimal database.
- It also sets `home_market_value` / `purchase_price`, because `calculate_ltv`
  divides by home price with no zero guard and the page 500s without them.
