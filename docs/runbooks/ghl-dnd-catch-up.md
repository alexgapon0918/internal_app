# GHL DND catch-up: backfill

EXSTNGIMPL-265 item 1. The GHL webhook (`/webhooks/ghl/dnd/`, live since
2026-10-07) only sees DND tag events from the day it was configured. Contacts
tagged DND before that, and any event GHL failed to deliver, are still
callable here. `ghl_dnd_backfill` closes that gap.

It only **reads** GHL (`GET /contacts/`). It never writes anything to GHL.

## What counts as DND, and what gets written

| GHL signal | counted | writes a DNC row |
|---|---|---|
| a tag in `GHL_DND_TAGS` (default `dnd`, exact, case-insensitive) | yes | yes |
| `dnd: true` (all channels) | yes | yes |
| `dndSettings.Call` or `.SMS` status `active`/`permanent` (an SMS STOP sets this) | yes | yes |
| `dndSettings.Email` (or other channels) only | yes | **no**: the internal list suppresses every channel (ISA-12), so an email unsubscribe would stop calls the person never objected to |

For each qualifying contact:

- **no row on our list** → a row is written (`reason = ghl_tag`,
  `added_by = ghl-backfill`), and the matching client, if any, is
  flagged `do_not_call`. Matching is the webhook's own (`dnc.py`: phone →
  email → name+ZIP).
- **active row** → left alone.
- **removed row** (a DNC manager took them off here) → **left removed** and
  listed by row id for review. The sync is one way, so the tag stays on in
  GHL; reinstating here would undo every removal on the next run.
- no phone, email or name+ZIP → counted, nothing written (it would match
  nobody, and the table's CHECK constraint refuses it).

Output is counts and DNC row ids only, never a phone number, email or name.

## Steps for Salvador (needs the GHL credentials)

1. **Token.** A GHL Private Integration Token for the GoodLoan sub-account
   with the `contacts.readonly` scope (GHL → Settings → Private Integrations).
   The token probed on 2026-10-06 (`ghl_api` in `.env`) already has it; the
   app reads `GHL_API_TOKEN` first and falls back to `ghl_api`.
2. **Location ID.** A PIT cannot look up its own sub-account (every discovery
   endpoint answers 401), so read it from GHL directly, any one of:
   - GHL → Settings → Business Profile → **Location ID**;
   - the address bar when you are in the sub-account:
     `app.gohighlevel.com/v2/location/<LOCATION_ID>/...`;
   - the production log line the webhook writes on each delivery:
     `GHL DND webhook: blacklist row N (...), client ..., location <LOCATION_ID>`.
3. Put both in the environment you run from (`~/.goodloan/prod.env` per
   `prod-management-commands.md`), as `GHL_API_TOKEN` and `GHL_LOCATION_ID`.
4. **Dry run** (writes nothing; take the RDS snapshot anyway before step 5):
   ```bash
   set -a; source ~/.goodloan/prod.env; set +a
   ALLOW_PROD=1 python manage.py ghl_dnd_backfill
   ```
   Optional quick probe first: `--max-pages 1`. Read the counts; the line
   `DNC rows would create: N` is the gap.
5. **Apply:**
   ```bash
   ALLOW_PROD=1 python manage.py ghl_dnd_backfill --apply
   ```
   Re-running is safe; the second run reports `DNC rows created: 0`.
6. Hand the `removed DNC row ids to review` to a DNC manager.
