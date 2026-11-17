# Household is the dominant profile

Date: 2026-10-21 · Owner: Salvador (GoodLoan Product Lead) · Status: approved in chat

## The rule

Once two clients are linked into a Household, **the Household is the main profile**.
The Borrower (household role `primary`) and the CoBorrower (role `spouse`) sit under it.

1. **Shared fields belong to the Household** and sync down to both people. They can never
   disagree while the household is linked.
2. **Write-through.** If a rep edits a shared field from Sally's or Jeff's own file, the edit
   saves to the Household and lands on both. Nothing is locked, and the edit costs no extra clicks.
3. **Every function that works on an individual also works on the Household.**
4. **Logins stay per person.** Each person signs in to the Dashboard with their own account.
5. **The client Dashboard shows the Household's numbers** while the household is linked, so
   Sally and Jeff see the same figures whichever of them signs in. After an **unlink**, each
   person goes back to their own numbers. Unlink is the only switch.

This reverses the July 2026 Django household spec's "display-only, no writes to
financial_status" v1 line (`internal_sales_app/docs/superpowers/specs/2026-07-29-household-view-design.md`,
"Open question for review"). Its other safety rules still hold, as listed below.

## Shared vs per person

| Household owns (synced to both) | Stays per person |
| --- | --- |
| Residence and subject property address (address, city, state, ZIP) | Login (Cognito username/sub), portal link tokens |
| Property: market value (+ source), purchase price/date, property taxes, homeowners insurance, tax exempt, insurance escrowed, title/property records | Name, middle name, DOB |
| Existing liens: first mortgage (balance, highest balance, payment, highest payment, rate, term, original amount/date, lender, VA loan date, secondary number), second mortgage, HELOC | Phone, email, DNC / opt-out, contact consent |
| Loan: program / level / client type, purpose, cash-out requested, quoted amount and rate, base-rate override, VA flags (benefit used, funding-fee exempt, disability verified), consolidate-student-loans choice, new term | Soft-pull consent, soft pull, FICO, credit file / tradelines, adverse items |
| Workflow: assigned LO / owner, team, deal stage, docs, processing, favorite, star, mailer, campaign membership (one per household) | Employment and income (each person's own; the household **total** is the sum) |
| Scenarios + goal, closing costs, offer + share link, marketing pieces, 1003 loan sections | Spouse-name field (`wife_husband_names`): it names the *other* person, so it is never copied |
| Notes/activity: shown combined on the household, each entry keeps its person | |

**Debts.** Each person keeps their own tradelines (FCRA attribution is per person). The
household **totals** are the deduplicated union: the mortgage and other liens are shared,
so they count once, and joint consumer accounts count once by the existing merge rules
(`internal_sales_app/sales_app/utils/household.py::merge_entries`). Where a person has no
tradeline data (prescreen aggregates only), their per-category aggregates are added, because
there is nothing to dedupe against. That limit is accepted and written down.

**Representative FICO** for household pricing is the **lower** of the members' known scores
(the joint-application convention). A member with no score is ignored. With no scores at all,
fall back to the primary's field.

## Which values win at link time

When a household is created (auto-link, manual link, add spouse, V3 pull-spouse), the shared fields
are seeded from the **primary** (Borrower). The spouse's value is used only for a field
the primary has empty. Every change the seed makes to the spouse's file is logged per field
(Django: `ClientFieldEdit` with `screen="household_sync"`, `note="synced from household <id>"`).

## Unlink

Unlink stops the sync. Both files **keep** the values they held at that moment; nothing is
rolled back. The household snapshot is deleted, or ignored because the membership is
tombstoned, so the Dashboard returns to each person's own numbers.

## Contract: `household_profiles` (Django writes it, Lambda reads it)

A new Django `managed=True` table in the same database and router alias as `households`:

```
household_profiles
  household_id   BIGINT PRIMARY KEY REFERENCES households(id) ON DELETE CASCADE
  fields         JSONB NOT NULL      -- financial_status-shaped overlay, see below
  member_user_ids JSONB NOT NULL     -- [primary_user_id, spouse_user_id]
  computed_at    TIMESTAMPTZ NOT NULL
  version        SMALLINT NOT NULL DEFAULT 1
```

`fields` keys are **`financial_status` column names** (and `fico`, plus `open_accounts_count`),
holding the household's values: the shared columns as synced, and these debt aggregates
as household totals: `all_balances, monthly_payment, current_balances,
non_mortgage_heloc_balances, resolving_debt, resolving_debt_monthly_payment,
bankcard_trade_balance, bankcard_balance, personal_finance_total_balance, installment_debt,
installment_debt_wo_student_loan, installment_total_monthly_payment,
installment_estimated_monthly_payment, installment_max_payment, auto_loan_total_balance,
auto_loan_max_payment, auto_loan_max_payment_2, student_loan_balance, student_loan_payment`.
Decimals are serialized as strings. A NULL stays null, never `0`.

Django recomputes the row whenever a member's shared or debt data changes: rep save,
soft pull save, household pull, link, add spouse, write-through sync. It deletes the row on
unlink.

**Lambda read** (after resolving the signed-in person's `users` row as today):

```sql
SELECT hp.fields, hp.computed_at, hp.household_id, hp.member_user_ids
FROM household_members hm
JOIN household_profiles hp ON hp.household_id = hm.household_id
WHERE hm.user_id = %s AND hm.unlinked_at IS NULL
  AND (SELECT count(*) FROM household_members x
       WHERE x.household_id = hm.household_id AND x.unlinked_at IS NULL) >= 2
```

If a row comes back, overlay `fields` onto the item before the calculation, but only for
allow-listed keys. Identity fields (`user_id`, names, email, phone, cognito_*, birth date) are
never overlaid. If no row comes back, or the tables don't exist yet, keep today's behaviour exactly.

## Per-repo work

- **Django `internal_sales_app`** (branch from `origin/main`, PR to `main`): shared-field
  registry, sync and write-through on every rep save path that touches a shared field,
  seeding at link time, `household_profiles` model + migration + recompute, and the sales
  app's own household figures read from the profile. The household page offers
  each client-level action, and a member's client page says it belongs to a household and
  links to it.
- **Lambda `lambdas/getgoodloanaiuser`**: the overlay above, a `household` block in the
  response (`{householdId, memberFirstNames}`), and tests. No behaviour change for anyone
  not in a linked household.
- **V3 `GoodLoan-Desktop-and-Mobile-App`** (dev-server stand-in + UI + OpenAPI): the
  household resolves as the profile for household-level resources from either member's
  id, with write-through sync of shared fields, one list row per household that search finds by either
  name, and household-level actions on the household view. Per ADR 0008 the stand-in math is not
  extended. This only routes existing resources to the household profile.

## Django implementation notes (internal_sales_app, branch `feat/household-dominant-profile`)

Everything lives in `sales_app/household_sync.py`: the registry of shared fields, the
seed, the write-through, the `household_profiles` recompute and the portal overlay.
Writes use `QuerySet.update()` with explicit field lists, so no column outside the
registry is touched, no post_save receiver fires on the partner, and the legacy full
FinancialStatus recompute (`touched_categories=None`) is never called.

**Registry.** `users`: address, city, state, zip_code. `financial_status`: property
(home value + source, purchase price/date, property taxes, insurance, tax exempt,
insurance escrowed), liens (first mortgage incl. lender, VA loan date, secondary
number and the two `*_imputed` flags; second mortgage; HELOC balance/payment), loan
(level, requested cash-out, quoted amount/rate, VA benefit used, funding-fee exempt,
disability verified, consolidate student loans, new term) and campaign. Sidecars:
`client_base_rate_overrides`, `client_owners`, `title_check_resolutions` (append-only,
copied by check_key + fingerprint), and per-rep favorites (`user_favorite_client`,
mirrored for the rep who toggled; unioned at link time). `NEVER_SYNCED` lists the
per-person columns, `wife_husband_names` among them.

**Which row.** The partner's row written is its newest `financial_status` row (the one
its pages and calculation read). A soft-pull save writes the lowest row, so its
write-through reads the values from the row it saved.

**Hooked paths.** `_link_household` (add spouse: create, and link existing) and the
`link_households` command seed inside the link's own transaction. `--sync-existing`
seeds and profiles active households that have no profile yet (the 15,584 linked before
this rule); it is opt-in, honours `--limit`/`--dry-run`, and is idempotent (a household
with a profile is skipped; seeding twice changes nothing). Rep saves that take a
snapshot and sync what changed: `save_user_edit_view`, `user_edit` (legacy POST),
`save_soft_pull_entry` (incl. the EXSTNGIMPL-382 summary-panel edits, affordability,
cash-out and home value; in the save's own transaction), `preview_soft_pull_benefits`
(inside its rolled-back transaction), `household_member_details_save`,
`resolve_title_check` (plus the answer itself). `update_financial_status_from_soft_pull`
writes through the lien columns it derives (mortgage, second mortgage) and
`consolidate_student_loans`, but only for categories the save touched or holds rows in
-- a preserved category is never copied, which is how the 2026-07-24 wipe would
otherwise spread -- and recomputes the profile; this covers the soft-pull page, the
DSCR debt editor, the household one-click pull autosave and the client refresh. Base
rate set/clear on the client page and the favorite toggle write through. A Pre-Fi pull
recomputes the profile after its FICO update. Unlink and client delete delete the
profile row.

**Profile numbers.** Shared columns come from the primary's (synced) row. When both
members have soft-pull rows: `merge_entries` dedups joint accounts, mortgage and
second-mortgage rows are dropped (their figures come once from the shared columns),
a spouse-only HELOC row is dropped when the primary reports a HELOC, and the rows go
through the same `_apply_soft_pull_totals` a save uses, on an unsaved copy of the
primary's row with `touched_categories=set()`. Bureau-only aggregates
(`bankcard_trade_balance`, `bankcard_balance`, `personal_finance_total_balance`) are
summed. Otherwise the per-person aggregates are summed, with the second member's
`all_balances`/`monthly_payment` taken net of the shared mortgage and second mortgage.
`fico` is the lower known score; `open_accounts_count` is the merged row count, or the
sum of the members' `financial_metrics` values. Decimals are strings at the column's
own scale; a value nobody has stays null. A recompute that fails deletes the row rather
than leave it stale.

**Portal figures.** `get_user_financial_data` (client page, soft-pull page, PDFs, book,
emails, one-pagers, DSCR dashboard, list-page computed figures and the mailer/export
commands that call it) runs the calculation on unsaved clones carrying the profile's
values; the clones keep the originals' `__dict__` keys in the same order (not
`copy.copy`, which adds a `_django_version` key and would shift the Users positional
list), and the returned `user`/`financial_status` are always the client's own rows. The
book's unticked-debt totals use both files' unticked rows merged the same way. The
household page's benefits panel shows the profile's figures when there is a profile.
No profile, no overlay: a client in no household, or in a household not yet seeded,
gets exactly what it got before (tested by comparing the full serialized result).

**Not hooked, and why.** New-client paths (Add Client, Quick Register, the title
auto-fill at create): a new client is in no household yet. Owner assignment: only set
at creation, and there is no reassignment path; seeding carries it at link time.
Pipeline and maintenance commands that write `financial_status`/`users` directly
(calculations upload, `apply_default_level`, `backfill_truncated_zip_codes`,
`seed_dscr_demo_clients`): not rep saves, so the profile is stale until the next save
on either file. Title/property records (`property_records`, `property_liens`): a cached
vendor record whose `name_confirmed` is about one person's name on title, so it is not
copied; each member's page fetches its own. `soft_pull_benefit_overrides`: a rep's
on-screen figure for one page, not in the shared table. `cached_monthly_savings` and
`client_estimated_income` (clients-list sort/filter caches): still per person and not
refreshed on the partner by a write-through. The positional calculation in
`services.py` is untouched: the overlay changes values, never positions.
`open_accounts_count` is stored for the Lambda but the portal still reads each
person's own `financial_metrics` for it.

**Decisions the design did not cover.** The Borrower is the member whose
`household_members.role` is `primary`; every link path still assigns roles by user_id
order, so on "link existing spouse" the lower id is the Borrower, not necessarily the
client whose page the rep was on. Blank means NULL or whitespace; `False` and `0` are
values. Favorites are a union at link time. The `household_profiles` foreign key is
created with database-level `ON DELETE CASCADE` (RunSQL in migration 0081).

## Reconciled with main (2026-10-24)

Main merged its own household write-through first (`sales_app/household_property.py`,
plus #591's household action bar and debt editor) under Salvador's 2026-10-22 ruling.
Merging main into this branch settled the overlap with these rules, which override the
tables above where they disagree:

1. **One writer per field.** `household_property` is the only writer of its
   `SHARED_FIELDS` (home value and source, purchase price and date, taxes, insurance,
   tax exemption, escrow, lender, original loan amount and date, VA loan date, first
   and second mortgage rate and term, and the imputed flags that travel with them). It
   aligns them at link (`align_household`) and writes them through on the Edit page,
   the client edit form, a title-check "use the title value", the soft pull save and
   the household page's property card. `household_sync` no longer writes or logs any
   of them.
2. **No balance, payment or second-lien count is copied** between the two files:
   `mortgage_overall_balance`, `mortgage_highest_balance`, `mortgage_monthly_payment`,
   `mortgage_highest_payment`, `second_mortgage_balance`,
   `second_mortgage_monthly_payment`, `heloc_balance`, `heloc_payment` and
   `mortgage_secondary_number` stay each file's own bureau figures. The household's
   debt totals in `household_profiles` are still computed from both files with the
   merge rules: the profile takes the Borrower's figure, or the spouse's where the
   Borrower's is blank, without writing either file.
3. **`household_sync` keeps the rest:** `users` address, city, state and ZIP; `level`,
   `requested_cash_out`, `quoted_loan_amount`, `quoted_rate`, `va_benefit_used_before`,
   `va_funding_fee_exempt`, `consolidate_student_loans`, `new_term_with_goodloan`;
   `campaign`; the base rate, owner and title-check sidecars; favorites. Its seed
   (Borrower wins, spouse fills blanks), write-through, `HouseholdProfile` and its
   recompute hooks, and the portal figures are unchanged. `disability_verified` is one
   person's and is no longer copied; the profile still carries the Borrower's.
4. **#591's household action bar** is the household page's one set of client actions;
   this branch's "Household actions" card is gone.
5. `household_profiles` is migration **0081** (it was 0064 on this branch).
