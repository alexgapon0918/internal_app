# Provenance dots: stop them dancing

**Date:** 2026-08-21
**Ticket:** EXSTNGIMPL-315 (follow-up)
**Status:** design approved, not yet implemented
**Precedes:** `docs/superpowers/plans/2026-08-21-provenance-dot-alignment.md`

## CORRECTION 2026-08-21 (after the first version shipped)

**The left-aligned slot described below was rejected in production and has been
replaced by a right-aligned one.** Everything else in this document still holds:
the measurements, the font findings, the engine findings, the exclusion list.

The fixed slot aligned the dots but *stranded* them. On a real client the
property card holds `$849,436.00` next to `$0.00` and `3.89%`, so the short
values' dots floated six or seven characters into white space and stopped
reading as belonging to their number. Zaur rejected it on sight.

**Why the verification missed it:** the slot was stress-tested with the WIDEST
values, to prove the rail held under the worst case. It was never tested with
the NARROWEST values -- and narrow values are what expose the gap. The spec even
listed "gaps in the Payments column" as a risk, and the check still only went
one way.

**The replacement:** the figure is RIGHT-aligned, so every number ends at the
rail and its dot sits immediately after it -- aligned *and* attached. Where the
container is barely wider than the figure (the debt table), right-aligning the
column is itself the rail and no slot is needed, which also makes the table
narrower (396px vs 416px). Where the container is far wider (property rows,
overview cards), right-aligning it would fling the number away from its label,
so those keep a bounded slot: `--wide` 10.75ch, `--card` 9.5ch.

The cost, accepted deliberately: the numbers no longer share a left edge. That
is the trade `7f5e5fca` declined, taken here because right-aligned currency is
conventional and a stranded dot is not.

---

## Problem

The trust dot shipped in EXSTNGIMPL-315 trails the figure it annotates, so its
horizontal position is `container-left + width(figure)`. Every figure is a
different width, so every dot lands somewhere different. Scanning down the
Balance column of the debt table, the dots zigzag left and right — Zaur's word
was "dancing".

Two effects compound:

1. **Different digit counts.** `$0.00 ●` and `$432,651.00 ●` put their dots
   about 70px apart.
2. **Proportional digits.** The body font renders `1` at 6.4px and `0` at
   11.7px, so two figures with the *same* character count can put their dots
   17px apart. This was assumed to be a fine tremor under the big jumps; it was
   measured later and is neither fine nor secondary. See "The font has no
   tabular figures" below.

## Constraint inherited from the original ticket

Commit `7f5e5fca` moved the dot from *before* the figure to *after* it, because
leading dots pushed every number right by 15px and broke the left edge the eye
scans down. That left edge is not negotiable. Any fix must line the dots up
**without moving the numbers.**

This rules out the two obvious answers: right-aligning the currency columns
(ragged left edge) and moving the dots back in front (numbers shift right).

## Measurement

Before picking a slot width, the rendered width of every dotted figure was
measured read-only against production (`financial_status`, 229,064 rows,
`default_transaction_read_only=on`). Lengths are **character counts of the
string the template emits**, i.e. after `|floatformat:2|intcomma` and the `$`.

| Where the dots stack | p50 | p99 | p99.9 | max |
|---|---|---|---|---|
| Debt table — Balance column | 5–11 | 11 | 13 | **13** |
| Debt table — Payments column | 5–9 | 9–10 | 10 | 13 |
| Property rows (market value, taxes, insurance) | 9–11 | 13 | 13 | **14** |
| Overview cards (monthly payment, reduction) | 8–9 | 10 | 10 | 13 |
| Rate rows (`6.25%`) | 5 | 5 | 5 | **5** |
| S&P projections (15/20/30y) | 11–13 | 13–14 | 13–14 | **17** |

The S&P projections are not stored, so they were derived from
`cached_monthly_savings` using the same ordinary-annuity formula as
`services.py:future_value_monthly_investment` (`r = 0.099/12`).

`heloc_balance` returned no row: it is NULL for every client in the table,
consistent with the known gap in [[heloc-second-mortgage-phantom-payment]].

### What the measurement changed

Three findings simplified the design rather than complicating it:

1. **Rate rows never dance.** `mortgage_current_rate` renders at exactly 5
   characters for all 229,064 rows — no client sits at 10%+ or below 1%. A
   dedicated rate slot would have been dead code.
2. **The S&P row cannot dance.** Its max of 17 was the largest number here, but
   `savingsInvestedSNP15y/20y/30y` are three `<td>`s in a *single row*, side by
   side. Dancing is a vertical-scanning problem; three cells in one row have no
   column to misalign against. A rail sized for 17 characters would have been
   absurd and bought nothing.
3. **The rail must be per-column, not global.** Alignment only has to hold
   *within* a column. The Payments column is consistently narrower than the
   Balance column; giving it the Balance column's slot would strand every dot
   well right of its number for no gain, and cost table width the debt table
   does not have to spare.

Character counts alone turned out to be insufficient for sizing the slots — see
the font section below — but they are what established which contexts need a
rail at all, and that conclusion held.

## Browser measurement

Character counts say nothing about pixels, so everything below was measured in
Chromium at 1200px and 1440px against the real client page on the local test
database, with cells driven across each column's measured prod range.

> **Serve static first.** `runserver` with `DEBUG=False` does not serve static
> files, and `staticfiles/` is gitignored, so the first four measurement passes
> ran with **`styles.css` 404ing** — Bootstrap from the CDN and none of the app's
> own CSS. Font, padding, column widths and the entire overview-card grid were
> wrong, and the conclusions drawn from them were wrong with them. Use
> `runserver --insecure` (or `collectstatic` with WhiteNoise enabled) and
> **verify `/static/css/styles.css` returns 200** before trusting any number.

### The font has no tabular figures

The page renders in **Object Sans, 16px**. It does **not** support
`font-variant-numeric: tabular-nums` — applying it changes nothing:

| Digit | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |
|---|---|---|---|---|---|---|---|---|---|---|
| px | **11.7** | **6.4** | 9.6 | 9.7 | 9.8 | 10.1 | 10.2 | 8.3 | 10.6 | 10.1 |

`1` is 6.4px and `0` is 11.7px — an 83% spread. `111111` measures 38.2px against
63.4px for `888888`, with and without `tabular-nums` alike.

Two consequences:

1. **`tabular-nums` is inert here.** It is dropped from the design. It was
   proposed to remove a "sub-pixel tremor", but the tremor is real, large, and
   unfixable with this font — and irrelevant, because once a figure sits in a
   fixed slot the dot's position no longer depends on the figure's width.
2. **A slot cannot be sized from a character count.** Two 13-character values
   differ by up to 17px (`$1,432,651.00` = 105.9px, `$1,250,000.00` = 115.2px).
   Every slot below is sized from the widest *rendering*, not the widest string.

`1ch` = 11.7px (the width of `0`). Other characters: comma 3.4px, and `$` plus
`.` together 13.4px.

### How wide the figures actually get

Per-character widths were applied to all 229,064 prod rows to get the real
distribution, rather than sampling:

| Column | Widest client | 9.25ch covers | 10.75ch covers |
|---|---|---|---|
| Debt table — Balance | 10.42ch (121.9px) | **99.61%** | 100% |
| Debt table — Payments | 8.62ch (100.8px) | 100% | 100% |
| Property rows | 10.63ch (124.4px) | 91.43% | **100%** |

The two annual tax write-offs have no stored proxy, so they were derived from
`balance × rate + property_taxes` (`services.py:1597`): both max at 11 characters,
inside every slot considered.

### The trade-off in the debt table

The debt table sits in a fixed-width card (`user_detail.html:363`, 422px of
usable width at 1440px). A slot fixes the column width for *every* client, so a
generous slot gives narrow-value clients a horizontal scrollbar they do not have
today. Measured at 1440px:

| Slot (Bal / Pay) | Wide client: table / rail | Narrow client: table / rail / scrollbar |
|---|---|---|
| today | 442px / 74.2px | 392px / 26.2px / no |
| **9.25 / 8.25** | 442px / 14.8px | **416px / 0px / no** |
| 10.0 / 9.0 | 442px / 6.1px | 433px / 0px / **yes** |
| 10.5 / 9.25 | 442px / 0.2px | 442px / 0px / **yes** |
| 10.75 / 9.5 | 448px / 0px | 448px / 0px / **yes** |

A wide-value client's table **already overflows today** (442px vs 422px), so no
slot up to 10.5ch makes their scrolling worse. A narrow-value client does not
overflow today, and only 9.25/8.25 keeps it that way.

**9.25ch / 8.25ch is chosen for the debt table.** It gives a perfect rail to
99.61% of clients at zero layout cost. The 0.39% who exceed it keep a 14.8px
residual — down from 74.2px, an 80% reduction — and they are exactly the clients
whose table already scrolls.

The property rows and overview cards are under no such width pressure, so they
get slots sized for 100% coverage.

## Design

Give the figure a fixed-width slot and let the dot keep trailing it. The dot then
lands at a constant offset from the figure's left edge, forming one vertical
rail, and the numbers themselves do not move.

```css
.prov-figure {
    display: inline-block;
    /* 9.25ch = 108px. Debt table Balance column. Covers 99.61% of the 229,064
       prod rows; the widest is 10.42ch. Sized DOWN from full coverage on
       purpose: 10.5ch would rail the last 0.39% but forces the table 50px wider
       for every client, giving a horizontal scrollbar to clients who have none
       today. Do not raise without re-measuring the table against the 422px card
       at 1440px. */
    min-width: 9.25ch;
}
.prov-figure--pay  { min-width: 8.25ch; }   /* Payments column: widest 8.62ch */
.prov-figure--wide { min-width: 10.75ch; }  /* Property rows AND overview col 3;
                                               widest client 10.63ch */
.prov-figure--card { min-width: 9.5ch; }    /* Overview col 5:  measured 0px rail */

/* LOAD-BEARING. .prov-figure is an inline-block, i.e. an atomic inline, and the
   boundary before an atomic inline is a break opportunity that the word joiner
   in _provenance_dot.html does NOT suppress. Without this the dot drops to a
   line of its own at the cell's left edge -- measured at dot_x=18, dot_y=45 --
   which is exactly the bug the joiner was added to prevent. Do not remove. */
.finance-table td:nth-child(2),   /* Balance  - figure + dot only */
.finance-table td:nth-child(3),   /* Payments - figure + dot only */
p.prov-line {                     /* property rows and overview cards */
    white-space: nowrap;
}
```

There is no `font-variant-numeric` rule: see the font section above.

`min-width` rather than `width` is the load-bearing choice. A hard `width` would
let an oversized figure spill past the box edge and run *underneath* the trailing
dot. With `min-width` the box grows to fit and pushes the dot right, so the
failure mode for an unusually long number is **a dot slightly off the rail, never
a dot on top of a digit.**

`nth-child` and an explicit `prov-line` class are used in preference to
`p:has(> .prov-figure)`. `:has()` would save adding a class to nine containers,
but its behaviour here was never measured. The `nowrap` is safe on those two
table columns because they contain nothing but a figure and its dot — the Account
column, whose labels *must* wrap, is `nth-child(1)` and is untouched.

### Where the slot is applied

The rule: **a rail only helps where two or more dots stack vertically in the same
column and share a format.** Everywhere else the dot keeps trailing, as today.

| Context | Class | Slot | Sites | Rail today → after |
|---|---|---|---|---|
| Debt table, Balance | `prov-figure` | 9.25ch | 7 | 74.2px → **0px** (99.61%) |
| Debt table, Payments | `prov-figure prov-figure--pay` | 8.25ch | 7 | 59.6px → **0px** |
| Property rows | `prov-figure prov-figure--wide` | 10.75ch | 4 | 68.3px → **0px** |
| Overview cards, col 3 | `prov-figure prov-figure--wide` | 10.75ch | 3 | 59.3px → **1px** |
| Overview cards, col 5 | `prov-figure prov-figure--card` | 9.5ch | 2 | 43.7px → **0px** |

Non-table contexts also need `prov-line` on their containing `<p>`.

Overview column 3 floors at **1px**, not 0. That 1px is the Bootstrap grid: the
three card containers themselves start 1px apart, measured with the slot removed.
It is irreducible by any slot width and invisible in practice.

**23 call sites** get a wrapper. The remaining **13 do not**, each for a stated
reason:

- `spouseName`, `lender` (×2), `originalLoanDate` — free text, no common width
  exists to align to.
- `estimatedAnnualSalary` — the only dotted figure in its block (FICO, Trades
  Opened, Disability carry no dots), so there is nothing for it to align with.
- `mortgageHighestBalance` — likewise the only dotted *money* figure in its
  section; the dots below it are a rate, a lender name and a date, which cannot
  share a rail.
- `currentBlendedRate`, `effectiveRateWithGoodLoan` — card column 4, both
  constant-width rates, already aligned with each other.
- `leftoverPayment` — mid-sentence prose (`+ $1,234.00 ● leftover debt (LTV
  limited)`); a rail would tear the sentence open.
- `savingsInvestedSNP15y/20y/30y` — three `<td>`s in a single horizontal row.
  Dancing is a vertical-scanning problem; they have no column to misalign
  against.

Note that `mortgageCurrentRate` (property rows) **does** get a slot despite being
a constant 5 characters, because it shares a vertical column with three money
figures and joining their rail is better than sitting outside it.

### Deliberately unchanged

`templates/_provenance_dot.html` is not modified. The 7px size stays, the halo
stays, and the colour/label contract from the original ticket is untouched. This
change is purely about where the figure *ends*.

The word joiner stays too, but its comment in that file should gain a pointer to
the `white-space: nowrap` rule. The joiner alone is **no longer sufficient** once
a figure is wrapped in an inline-block, and a future reader who trusts the
comment's "the joiner makes figure+dot one unbreakable unit" will be misled. The
joiner still does its original job for the 13 unslotted sites; `nowrap` covers
the 23 slotted ones.

## Risks

- **A visible rail and an unrailed dot in the same card.** In the property card,
  Lender's dot sits ~50px right of the rail the four figures below it share,
  because a lender name has no common width. This is the stated cost of not
  railing text fields, and it is more noticeable now that the others align.
- **0.39% of clients keep a residual dance** in the Balance column (14.8px, down
  from 74.2px). Accepted deliberately to avoid giving every other client a
  scrollbar; see the trade-off table.
- **Home market value's widest 0.1%** exceeds even 10.75ch and pushes its dot off
  the property rail by about a character.
- **The `ch` values are font-dependent.** They are calibrated to Object Sans at
  16px. If the webfont fails to load, the fallback face has different digit
  widths and the rails shift. `min-width` degrades gracefully rather than
  breaking.
- **Overview column 3 cannot reach 0px** — 1px of Bootstrap grid rounding.

## Testing

- **Rendering test** — render `user_detail` for a fixture client and assert each
  of the 23 figures is wrapped in `.prov-figure` with the correct modifier, and
  that the 13 excluded figures are not. This is the regression guard: it fails
  when someone adds a new dotted money field to a railed column without a slot.
- **Geometry check (Playwright)** — at 1200px and 1440px, with the Balance and
  Payments cells driven across their measured prod range, assert **two** things
  per column:
  1. **x-spread is 0** — every dot on one rail.
  2. **y-spread is 0** — no dot has wrapped to its own line.

Both assertions are mandatory, and the second one is the lesson of this
measurement. The first pass of this work checked x-spread alone and reported
`0px` — a perfect result — while the dots had in fact all wrapped onto a second
line at the cell's left edge. They *were* perfectly aligned; they were aligned in
the wrong place. **An alignment metric cannot validate alignment on its own.**

Further traps worth writing into the harness, all of which produced confident
wrong answers here:

- **Assert `/static/css/styles.css` returns 200 before measuring anything.** Four
  passes ran against a page with no application CSS and produced a complete,
  plausible, entirely wrong set of numbers — a different font, different column
  widths, and an overview-card grid that appeared incapable of being railed at
  all. Nothing in the output looked broken.
- **Measure rails in absolute viewport x, not offset-within-container.** The two
  are equivalent only when every container in the group starts at the same x.
  That is true for table cells in a column and was false for the cards under the
  broken-CSS layout, which is what disguised the problem above.

- **Vary the values, and put the widest one on a cell that has a dot.** Feeding
  every cell the same value makes x-spread trivially 0. Cycling values by row
  index landed the 13-character maximum on an undotted totals row, so the widest
  case never reached a rail and the spread again read 0.
- **Detect wrapping by comparing vertical centres, not box tops.** The dot is a
  7px box baseline-aligned inside a ~19px line box, so its top always sits ~10px
  below the figure's top even on the same line. A top-based threshold reports
  every cell as wrapped, including the unmodified baseline.

There are no existing tests covering dot *placement*; `test_provenance.py`
covers which dot a field gets, not where it sits.
