# Household view restyle — design

Date: 2026-08-05
Status: approved

## Problem

`templates/household.html` renders the merged two-spouse financial profile as a
stack of separate Bootstrap cards, one per debt category, each with its own
table. A new UI design (mockup: `Screenshot household.png`) presents the same
information as a single continuous table with category bands, per-category
subtotals, and a household total bar.

This is a **restyle**. No new behaviour, no new data, no JavaScript.

## Scope

In scope:

- Two member cards restyled: uppercase name, role pill top-right, label/value
  rows for FICO and Last Pull, divider, footer with soft-pull status on the
  left and "View Client File" on the right.
- The four per-category cards collapse into one continuous table with a
  category band row per group.
- A `TOTAL:` row per category group.
- A blue `HOUSEHOLD TOTAL` bar with the amounts sitting under their columns.
- Row index (`01 /`) before the account mask and lender.
- Per-source name+amount cells on joint rows.
- Pill badges for JOINT / BORROWER / SPOUSE and responsibility flags.

Out of scope:

- Column sorting. The mockup draws sort carets on BALANCE and PAYMENTS; they
  are rendered as static affordances only.
- Group collapse. The mockup draws a chevron on each category band; inert.
- Any change to the merge rules, totals arithmetic, or what counts as included.

## Decisions

**Styles live in the template's `<style>` block, not `styles.css`.** That block
already exists on this page, no other page uses these components, and
`styles.css` is 1,570 lines. All class names keep the `household-` prefix.

**Brand colours, not the mockup's.** The mockup's blue is close to but not the
same as the app's `#0496FF` (buttons) / `#007aff` (links). Use the app's.

**Amounts keep cents.** The mockup drops cents in table rows (`$197,990`) but
keeps them in the per-source cells (`$197,990.00`). Cents everywhere: it
matches the rest of the app, and the existing tests pin cent-formatted strings.

**Row badges keep saying BORROWER.** The mockup puts `PRIMARY` on account rows.
`views.py:6830` documents the row-vs-card vocabulary split as deliberate —
cards say PRIMARY, rows say BORROWER. The mockup's designer did not know about
that distinction; the code comment wins.

**The joint-row disclosure changes shape.** Today a joint row renders two
sentences underneath it:

    on both reports: John + Jane
    each report: $302,302.00 and $302,302.00

The mockup replaces this with two named cells pairing each name with its own
amount. That is strictly better for reconciliation — the rep no longer has to
map the Nth name onto the Nth amount positionally. The two assertions in
`test_household_linking.py` covering the old sentences are updated to assert
the new pairing.

## Preserved states

The mockup only draws the both-spouses-pulled happy path. Every other state
survives, restyled:

- Shared-contact consent warning (`shared_contact`). Safety copy — this page
  can lead to firing a real credit inquiry on a person who is not on the call.
- Link-source line ("Linked automatically…" / "Linked manually by a rep.").
- Joint-count sentence ("N accounts appear on both reports…").
- Unpulled spouse: dashed member card plus the `Run Pre-Fi` button.
- One spouse unpulled: total bar reads `PARTIAL TOTAL` with its warning footer.
- Neither spouse pulled: dashed empty-state panel replaces the table.

## Backend changes

`sales_app/views.py`, `household_view` only. Both are presentation plumbing;
neither changes a number.

1. Each `category_group` gains `total_balance` / `total_payment`, read from the
   already-computed `profile["totals"]["by_category"]` rather than re-summed,
   so group totals cannot drift from the household total.
2. Each entry in `row["sources"]` gains `owner_name`. The Django template
   language cannot do a variable-keyed dict lookup, so the name has to be
   attached to the source in Python.

## Testing

- Existing household tests pass, with the two joint-disclosure assertions
  updated to the new per-source pairing.
- New assertions: a category group renders its subtotal, and the subtotals sum
  to the household total.
- Render the page against the local test DB (`isa_test_db`, port 5433) and
  compare against the mockup.
