# Pain-point tags in GHL: design (EXSTNGIMPL-385)

**Status:** decided 2026-10-23 (Salvador): **option 1**, tags ride in the pipeline's CRM upload (calculations `feat/step10-5-engine-b`, column `pain_tags`), **full rank** as on the client page. Option 2 later only if reps need tags on older contacts or right after a soft pull. Nothing in this PR writes to GHL.

## What a rep should see in GHL

The same ranked list the client page shows, as contact tags:

| Tag | From | Example |
|---|---|---|
| `pain-1:<slug>` … `pain-3:<slug>` | `PainPointProfile.impact[0..2]` | `pain-1:high-credit-card-debt` |
| `fit:<tier>` | engine `fit.tier` | `fit:strong` |

Rules:

- **The full 385 rank** (Salvador, 2026-10-23): wording pain points (FICO, age, state, refi
  history) can appear, as on the client page. Never a trait, barrier or archetype (ADR 0001, D2).
  Note: GHL tags can pick campaign audiences, so a campaign built on `pain-n:very-low-fico-score`
  or `close-to-retirement` would target on an input fit excludes. Build campaigns on `fit:` and
  economic tags.
- **No numbers in tags.** Evidence lines stay in the app; a tag carries the key only.
- **Imports add tags, they don't replace them.** A re-upload adds the new `pain-n:` and `fit:` tags
  beside the old ones, so a household that changed can carry both. Clearing old tags needs
  option 2 (or a GHL workflow that strips `pain-*:` / `fit:` before import).
- **Every household member** gets the household's tags (one profile per household).

## Where the write happens: two options

1. **Step 11 CRM export (recommended).** Calculations Step 10.5 already scores every exported
   household with the same engine and carries the summary columns into the CRM CSV. Add a
   `pain_tags` column there (the three `pain-n:` keys plus `fit:`), and let the existing
   import apply it. No new write path, and the sales app's GHL client stays read-only,
   per Salvador's one-direction rule (EXSTNGIMPL-265 comment 17421).
2. **Sales app push.** A `ghl_painpoint_tags` command that reads `painpoint_profiles` and calls
   the contacts tag endpoints. It needs a write-scoped PIT, an exception to the one-direction
   rule, an ALLOWED_ON_PROD entry (ISA-17) and a DND check first. Only worth it if reps need
   tags to change between pipeline runs (for example right after a soft pull).

## Matching contacts

Option 1 matches the way the CRM import already does. Option 2 would match on the GHL contact
id when we store one; until then, phone (E.164) then email, and skip any ambiguous match rather
than guess.

## Open

- Whether tags replace the current GHL audience summary fields or sit beside them.
- Contacts uploaded before this get tags only on their next upload.
- Stale tags after a re-upload (see above).
