# Internal DNC Blacklist Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** EXSTNGIMPL-265 — give the company a permanent record that someone asked not to be contacted, one that survives deleting their client row, and stop every future data batch from re-importing them.

**Architecture:** Three pieces across two repos. (1) A `dnc_blacklist` table in the production database, owned by Django in `internal_sales_app`, never hard-deleted — removal is a logged soft-delete. (2) A capture hook in the existing `delete_client` view plus a CSV bulk-seed management command, so people actually get onto the list. (3) A new pipeline step `step03_5_dnc` in the `calculations` repo, modelled beat-for-beat on `step03_litigators`: export the list to a file, preview what would drop, then a guarded removal that writes an audit CSV of every dropped row. The filter runs immediately after the litigator scrub — **earlier than the ticket proposes** — because Step 4 (paid property enrichment) and Step 6 (DB upload) both run before the ticket's suggested slot, so filtering there would still create the row and still spend the money.

**Tech Stack:** Django 5.1 + PostgreSQL (internal_sales_app); plain Python 3.11 + csv + psycopg2 (calculations pipeline). No new third-party dependencies — in particular **not** libphonenumber: `pipeline/common/phone.py` already defines the canonical phone key and every existing suppression path uses it.

---

## Progress

**Tasks 1–6 are DONE** (2026-09-21) — the whole `internal_sales_app` half. In
worktree `.claude/worktrees/EXSTNGIMPL-265-dnc-blacklist`, branch
`worktree-EXSTNGIMPL-265-dnc-blacklist`, cut from `origin/main` `dca3c23e`.

| task | commit |
|---|---|
| 1. Match keys | `7c8be918` |
| 2. `dnc_blacklist` table + migration `0040` | `24c18cd0` |
| 3. `add_to_blacklist` | `4ba6e0ce` |
| 4. Capture on delete + checkbox | `1fea3785` |
| 5. CSV bulk-seed command | `de002392` |
| 6. CI registration | `270d1f40` |

33 new tests; the full CI module list re-run green at **1,830 tests, 0
failures**. Migration leaf verified as a single `0040_dnc_blacklist` through the
migration loader, no database touched.

**Nothing has been applied to production.** Task 13 Step 1 is still pending.

**Tasks 7–12 are also DONE** — the `calculations` half. Separate repo, separate
worktree: `calculations/.claude/worktrees/EXSTNGIMPL-265-dnc`, branch
`feat/EXSTNGIMPL-265-dnc-filter`, cut from that repo's `origin/main` `22d0942`.

| task | commit |
|---|---|
| 7. Match engine (`constants.py`, `report.py`) | `3e47e42` |
| 8. `b1_export_list` | `3e0750e` |
| 9+10. `b2_preview`, `b3_remove` | `6d88cb1` |
| 11. Orchestrator wiring | `2d06b8d` |
| 12. README | `79ae692` |

36 new tests there; **full `calculations` suite green at 676 tests**.

**End-to-end verified** against a seeded local database — B1 → B2 → B3 with a
batch that re-imports both blacklisted people:

- John Rodier dropped on **phone**, despite arriving as `+1 (732) 801-4045`
- Joshua Barrington dropped on **email**, case-insensitively
- **Scott Barrington survived** — the false positive the design is built around
- **"Gone Away" survived** because their row was soft-removed, so the removal
  semantics work across both repos
- B2's counts equalled B3's; the audit file carried both `dnc_id`s and match types

Seeded rows were deleted afterwards; the local test DB is back to empty.

**Remaining: only Task 13** — the production migration, seeding jane's two
names, and the spot check. Nothing has touched production yet.

### Correction to this plan, found while executing Task 2

`Users.zip_code` is a `ZipCodeField`, and `ZipCodeField.get_db_prep_save`
**raises `InvalidZipCode` for a 1–4 digit ZIP**. Two consequences:

1. Task 3's `_user()` fixture as originally written (`zip_code="7762"`) would
   have raised rather than stored. It now uses `07762`, and the
   legacy-truncated case is asserted directly against `DncBlacklist` instead.
2. `DncBlacklist.zip_code` **must stay a plain `CharField`**. Production holds
   pre-guard rows — client 360240's ZIP is stored as `7762` — and copying such
   a client onto the list must never raise. This is now pinned by
   `test_accepts_a_legacy_truncated_zip`.

The zero-padding in `name_zip_key` is unaffected and still required: the
pipeline matches against raw batch CSV `ZIP` values, which no model field
guards.

Also verified rather than assumed: `sales_app.dnc.normalize_phone` and
`pipeline/common/phone.py::normalize_phone` were differential-tested over 15
edge cases — **zero disagreements**. That cross-repo contract is the one that
silently releases a blacklisted person if it ever drifts.

### Corrections found while executing Task 4

1. **The delete form is in `templates/user_action_buttons.html`, not
   `user_detail.html`** as this plan said — and it sat *inline in the modal
   footer beside Cancel*, so a checkbox added to the modal body would have been
   outside the form and submitted nothing. The form was restructured to wrap
   the footer. `DeleteModalMarkupTests` now asserts the inputs are inside the
   `<form>` element, because that failure is silent and exactly wrong: the rep
   ticks the box, the client is deleted, no row is written, and the next batch
   re-imports them.
2. **`delete_client` is gated by `@login_required` **and**
   `@permission_required('auth_app.can_delete_client')`, plus two-factor
   middleware.** A test cannot just `force_login`. The working recipe —
   confirmed `TOTPDevice`, patched `sales_app.middleware.devices_for_user`,
   `@override_settings(SECURE_SSL_REDIRECT=False)`, patched
   `auth_app.signals.DEBUG`, `databases = ["default", "for_auth"]` — is lifted
   from `test_delete_client_cleanup.py`, which documents why each piece exists.
3. **Added beyond the plan:** `test_a_failed_copy_does_not_delete_the_client`.
   If the blacklist write raises we must not proceed to the delete — that row
   is the only thing that will remember the person, and deleting anyway loses
   both the client and the request in one action.

---

## Repo map

| repo | path | role |
|---|---|---|
| `internal_sales_app` | `C:\Users\mamma\internal_sales_app` | owns the table, the model, the capture hook, the seed command |
| `calculations` | `C:\Users\mamma\calculations` | owns the pipeline filter step |

Both talk to the **same** production Postgres. The pipeline reads the table; only Django writes it.

## File structure

**internal_sales_app**

- Create `sales_app/dnc.py` — key normalization + the add/query API. One module so the portal and the seed command cannot drift.
- Modify `sales_app/models.py` — add `DncBlacklist` at the end of the file.
- Create `sales_app/migrations/0040_dnc_blacklist.py` — additive, new table.
- Modify `sales_app/views.py:2427` — `delete_client` copies to the blacklist when the rep ticks the DNC box.
- Modify `templates/user_detail.html` — one checkbox in the existing delete confirm form.
- Create `sales_app/management/commands/seed_dnc_blacklist.py` — CSV bulk seed, dry-run by default.
- Create `sales_app/tests/test_dnc_keys.py`, `sales_app/tests/test_dnc_blacklist.py`, `sales_app/tests/test_dnc_capture.py`.
- Modify `.github/workflows/ci-cd.yml` — register the three test modules in the hand-maintained list.

**calculations**

- Create `pipeline/step03_5_dnc/__init__.py`, `constants.py`, `report.py`, `b1_export_list.py`, `b2_preview.py`, `b3_remove.py`, `README.md`.
- Create `tests/step03_5/test_dnc_match.py`, `tests/step03_5/test_dnc_remove.py`.
- Modify `pipeline/orchestrator/registry.py` — insert the three substeps, repoint `step04.input_from`.
- Modify `pipeline/.env.example` — the new paths.

## Decisions locked before coding

1. **Match keys.** Phone is the primary key and is the 10-digit form from `pipeline/common/phone.py`. Email is secondary, lowercased and stripped. Name+zip is the fallback: uppercased first name + last name + **5-digit zero-padded zip**.
2. **Zip must be zero-padded.** Production holds `zip_code = '7762'` for a real New Jersey client (07762) — a known truncation class in this codebase. Comparing raw zips would miss every leading-zero state.
3. **Removal is a soft delete.** `removed_at` / `removed_by` / `removal_reason`. The ticket requires audit; a deleted row has no audit.
4. **Deleting a client does NOT blacklist them by default.** Reps delete test records and duplicates too. The POST must carry `dnc=1`.
5. **A blacklist row does not require a user.** `source_user_id` is nullable — cold callers who were never imported must be addable.
6. **The filter step is CSV-only, like step03.** `b1` exports the list from the database to a file; `b2`/`b3` touch no database. This keeps the filter itself dependency-free and unit-testable, exactly as `a4`/`a5` are.
7. **Slack alerting is out of scope for this plan.** No Slack integration exists anywhere in the pipeline today. `b3` takes `--alert-threshold` and exits non-zero above it, which the control plane can already surface. Wire Slack in a follow-up ticket.

---

### Task 1: Match keys

**Files:**
- Create: `sales_app/dnc.py`
- Test: `sales_app/tests/test_dnc_keys.py`

- [ ] **Step 1: Write the failing test**

```python
"""Key normalization for the DNC blacklist (EXSTNGIMPL-265)."""

from django.test import SimpleTestCase

from sales_app.dnc import name_zip_key, normalize_email, normalize_phone


class NormalizePhoneTests(SimpleTestCase):
    def test_strips_formatting(self):
        self.assertEqual(normalize_phone("(732) 801-4045"), "7328014045")

    def test_drops_us_country_code(self):
        self.assertEqual(normalize_phone("+17328014045"), "7328014045")

    def test_rejects_short_number(self):
        self.assertIsNone(normalize_phone("801-4045"))

    def test_rejects_blank(self):
        self.assertIsNone(normalize_phone(""))
        self.assertIsNone(normalize_phone(None))


class NormalizeEmailTests(SimpleTestCase):
    def test_lowercases_and_strips(self):
        self.assertEqual(normalize_email("  Scott356618@GMail.com "), "scott356618@gmail.com")

    def test_rejects_blank(self):
        self.assertIsNone(normalize_email("   "))
        self.assertIsNone(normalize_email(None))

    def test_rejects_value_without_at_sign(self):
        self.assertIsNone(normalize_email("not-an-email"))


class NameZipKeyTests(SimpleTestCase):
    def test_uppercases_and_pads_zip(self):
        self.assertEqual(name_zip_key("scott", "barrington", "7762"), "SCOTT|BARRINGTON|07762")

    def test_uses_only_the_first_five_zip_digits(self):
        self.assertEqual(name_zip_key("Scott", "Barrington", "07762-1234"), "SCOTT|BARRINGTON|07762")

    def test_strips_punctuation_from_names(self):
        self.assertEqual(name_zip_key("Mary-Jo", "O'Neill", "07762"), "MARYJO|ONEILL|07762")

    def test_requires_every_part(self):
        self.assertIsNone(name_zip_key("", "Barrington", "07762"))
        self.assertIsNone(name_zip_key("Scott", "", "07762"))
        self.assertIsNone(name_zip_key("Scott", "Barrington", ""))
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_keys -v 2
```
Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.dnc'`

- [ ] **Step 3: Write minimal implementation**

```python
"""The internal Do-Not-Call blacklist (EXSTNGIMPL-265).

A person asks us not to contact them, a rep deletes their client row, and the
next purchased data batch imports them again. Nothing in the system remembers
the request once the row is gone. This module owns the record that survives it,
and the three keys we match a future batch against.

KEEP `normalize_phone` IN SYNC with `pipeline/common/phone.py` in the
`calculations` repo. The pipeline filters the incoming batch with its copy and
the portal writes the list with this one; if they disagree about what a phone
number is, a blacklisted person walks straight through the filter. This is the
same two-repo contract `pipeline/common/names.py` documents against
`sales_app/completeness/deed.name_matches`.
"""

import re

_NON_DIGIT = re.compile(r"\D")
_NON_ALNUM = re.compile(r"[^A-Z0-9]")


def normalize_phone(phone):
    """A 10-digit comparison key, or None when the value cannot be one.

    None means "unusable as a key", never "no match". A caller must fall through
    to the other keys rather than treating None as a clean bill of health --
    4,273 production clients have no phone at all.
    """
    if not phone:
        return None
    digits = _NON_DIGIT.sub("", str(phone))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return digits
    return None


def normalize_email(email):
    """A lowercased, stripped email, or None.

    The `@` test is deliberately the only validation: this is a comparison key,
    not an address we will ever send to, and rejecting an odd-but-real address
    would drop a genuine DNC request on the floor.
    """
    if not email:
        return None
    text = str(email).strip().lower()
    if "@" not in text:
        return None
    return text


def name_zip_key(first_name, last_name, zip_code):
    """`FIRST|LAST|ZIP5`, or None when any part is missing.

    The zip is zero-padded to five. Production stores `7762` for a real
    Wall Township NJ client whose zip is 07762 -- comparing raw zips would miss
    every client in a leading-zero state (NJ, MA, CT, NH, ME, RI, VT, PR).

    Punctuation is stripped so O'Neill and ONeill are one person. Nothing looser
    than that: this key already carries the only real false-positive risk on the
    list, and production shows why -- jane asked us to blacklist a Joshua
    Barrington, and there is a SCOTT Barrington in the book who is a different
    human being. Surname alone would have suppressed him.
    """
    first = _NON_ALNUM.sub("", str(first_name or "").upper())
    last = _NON_ALNUM.sub("", str(last_name or "").upper())
    digits = _NON_DIGIT.sub("", str(zip_code or ""))
    if not first or not last or not digits:
        return None
    zip5 = digits[:5].zfill(5) if len(digits) < 5 else digits[:5]
    return f"{first}|{last}|{zip5}"
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_keys -v 2
```
Expected: PASS — `Ran 11 tests ... OK`

- [ ] **Step 5: Commit**

```bash
cd ~/internal_sales_app
git add sales_app/dnc.py sales_app/tests/test_dnc_keys.py
git commit -m "feat(265): the three keys a DNC match is made on"
```

---

### Task 2: The `dnc_blacklist` table

**Files:**
- Modify: `sales_app/models.py` (append at end of file)
- Create: `sales_app/migrations/0040_dnc_blacklist.py`
- Test: `sales_app/tests/test_dnc_blacklist.py`

- [ ] **Step 1: Write the failing test**

```python
"""The DNC blacklist table (EXSTNGIMPL-265)."""

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from sales_app.models import DncBlacklist


class DncBlacklistModelTests(TestCase):
    def test_stores_a_person_with_no_client_row(self):
        """A cold caller who was never imported must still be addable."""
        row = DncBlacklist.objects.create(
            first_name="John",
            last_name="Rodier",
            phone_normalized="7328014045",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="zaur",
        )
        self.assertIsNone(row.source_user_id)
        self.assertIsNotNone(row.added_at)

    def test_rejects_a_row_with_no_usable_key(self):
        """A row we can never match on is not a DNC record, it is a note."""
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DncBlacklist.objects.create(
                    notes="someone called, did not catch the name",
                    reason=DncBlacklist.Reason.SALES_CALL,
                    added_by="zaur",
                )

    def test_name_and_zip_alone_is_a_usable_key(self):
        row = DncBlacklist.objects.create(
            first_name="Joshua",
            last_name="Barrington",
            zip_code="07762",
            reason=DncBlacklist.Reason.PORTAL_REQUEST,
            added_by="zaur",
        )
        self.assertEqual(row.name_zip_key, "JOSHUA|BARRINGTON|07762")

    def test_active_excludes_removed_rows(self):
        kept = DncBlacklist.objects.create(
            phone_normalized="7328014045",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="zaur",
        )
        DncBlacklist.objects.create(
            phone_normalized="9995551234",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="zaur",
            removed_at=timezone.now(),
            removed_by="zaur",
            removal_reason="wrong number reported",
        )
        active = list(DncBlacklist.objects.active())
        self.assertEqual([r.pk for r in active], [kept.pk])

    def test_a_removed_row_is_still_on_file(self):
        """Removal is an audit event, not a deletion."""
        DncBlacklist.objects.create(
            phone_normalized="9995551234",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="zaur",
            removed_at=timezone.now(),
            removed_by="zaur",
            removal_reason="wrong number reported",
        )
        self.assertEqual(DncBlacklist.objects.count(), 1)
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_blacklist -v 2
```
Expected: FAIL — `ImportError: cannot import name 'DncBlacklist' from 'sales_app.models'`

- [ ] **Step 3: Write minimal implementation**

Append to `sales_app/models.py`:

```python
class DncBlacklistQuerySet(models.QuerySet):
    def active(self):
        """Rows that still suppress. A removed row stays on file for audit."""
        return self.filter(removed_at__isnull=True)


class DncBlacklist(models.Model):
    """People who asked not to be contacted (EXSTNGIMPL-265).

    Deliberately NOT a field on `users`. The whole failure this table exists to
    fix is that we delete the client row when someone asks to be left alone, and
    the next purchased batch re-imports them with no memory of the request. A
    flag on a row that gets deleted is not a record.

    Two consequences of that, both load-bearing:

    * `source_user_id` is nullable and is NOT a foreign key. Someone can call in
      cold and ask to be taken off a list they were never on, and the row must
      outlive the client it was copied from.
    * Rows are never hard-deleted. `removed_at` marks one inactive. The ticket
      asks for manual removal "with audit", and a DELETE leaves no audit.
    """

    class Reason(models.TextChoices):
        PORTAL_REQUEST = "portal_request", "Portal request"
        SALES_CALL = "sales_call", "Sales call"
        EMAIL_REPLY = "email_reply", "Email reply"
        TCPA_COMPLAINT = "tcpa_complaint", "Inbound TCPA complaint"
        BULK_IMPORT = "bulk_import", "Bulk import (historical)"
        GHL_TAG = "ghl_tag", "GHL dnc tag"

    id = models.BigAutoField(primary_key=True)

    first_name = models.CharField(max_length=100, blank=True, default="")
    last_name = models.CharField(max_length=100, blank=True, default="")

    # The 10-digit key from sales_app.dnc.normalize_phone. Stored alongside the
    # raw value because the raw value is what a human recognises on a report and
    # the key is what the pipeline joins on.
    phone_normalized = models.CharField(max_length=10, null=True, blank=True, db_index=True)
    phone_raw = models.CharField(max_length=32, blank=True, default="")
    email = models.CharField(max_length=254, null=True, blank=True, db_index=True)

    address = models.CharField(max_length=255, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="")
    state = models.CharField(max_length=2, blank=True, default="")
    zip_code = models.CharField(max_length=10, blank=True, default="")

    reason = models.CharField(max_length=20, choices=Reason.choices)
    notes = models.TextField(blank=True, default="")

    # The client row this was copied from, if there was one. Not an FK on
    # purpose -- that row is about to be deleted.
    source_user_id = models.IntegerField(null=True, blank=True, db_index=True)

    added_at = models.DateTimeField(auto_now_add=True)
    added_by = models.CharField(max_length=150)

    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.CharField(max_length=150, blank=True, default="")
    removal_reason = models.TextField(blank=True, default="")

    objects = DncBlacklistQuerySet.as_manager()

    class Meta:
        db_table = "dnc_blacklist"
        indexes = [
            models.Index(
                fields=["last_name", "first_name", "zip_code"],
                name="dnc_name_zip_idx",
            ),
        ]
        constraints = [
            # A row nothing can ever match on would suppress nobody while
            # looking on a report exactly like a row that does. Refuse it at the
            # database, because the portal is not the only write path -- the
            # seed command writes here too.
            models.CheckConstraint(
                check=(
                    models.Q(phone_normalized__isnull=False)
                    | models.Q(email__isnull=False)
                    | (
                        ~models.Q(first_name="")
                        & ~models.Q(last_name="")
                        & ~models.Q(zip_code="")
                    )
                ),
                name="dnc_blacklist_has_a_usable_key",
            ),
        ]

    @property
    def name_zip_key(self):
        from sales_app.dnc import name_zip_key as build_key

        return build_key(self.first_name, self.last_name, self.zip_code)

    def __str__(self):
        who = f"{self.first_name} {self.last_name}".strip() or self.phone_raw or self.email
        return f"DNC: {who} ({self.reason})"
```

- [ ] **Step 4: Generate the migration**

Run:
```bash
cd ~/internal_sales_app && python manage.py makemigrations sales_app --name dnc_blacklist
```
Expected: `Migrations for 'sales_app': sales_app/migrations/0040_dnc_blacklist.py - Create model DncBlacklist`

**Then open the generated file and delete any operation that is not about `DncBlacklist`.** `makemigrations` in this repo re-proposes `CreateModel FhaCalculation` and `AlterField baserate.client_type` on every run — that is pre-existing `managed=False` drift, documented in migration `0031`. Trim them exactly as `0031` and `0037` did. The file must contain one `CreateModel` and nothing else.

- [ ] **Step 5: Run test to verify it passes**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_blacklist -v 2
```
Expected: PASS — `Ran 5 tests ... OK`

- [ ] **Step 6: Confirm the migration graph still has one leaf**

Run:
```bash
cd ~/internal_sales_app && python manage.py migrate sales_app --plan
```
Expected: `0040_dnc_blacklist` listed as the only unapplied migration. If Django reports a fork ("Conflicting migrations detected"), another branch has landed a `0040` — renumber to `0041` and repoint `dependencies` at the real leaf, the way `0038_cashout_general_client_type` had to.

- [ ] **Step 7: Commit**

```bash
cd ~/internal_sales_app
git add sales_app/models.py sales_app/migrations/0040_dnc_blacklist.py sales_app/tests/test_dnc_blacklist.py
git commit -m "feat(265): a DNC record that outlives the client row"
```

---

### Task 3: The write API

**Files:**
- Modify: `sales_app/dnc.py`
- Test: `sales_app/tests/test_dnc_blacklist.py` (append)

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_dnc_blacklist.py`:

```python
from sales_app.dnc import add_to_blacklist
from sales_app.models import Users


class AddToBlacklistTests(TestCase):
    def _user(self):
        return Users.objects.create(
            user_id=999001,
            first_name="Scott",
            last_name="Barrington",
            email="Scott356618@GMail.com",
            phone_number="+17328014045",
            address="1 Main St",
            city="Wall Township",
            state="NJ",
            zip_code="7762",
        )

    def test_copies_a_client_and_normalizes_every_key(self):
        row = add_to_blacklist(
            self._user(),
            reason=DncBlacklist.Reason.PORTAL_REQUEST,
            added_by="zaur",
            notes="asked on the call",
        )
        self.assertEqual(row.phone_normalized, "7328014045")
        self.assertEqual(row.phone_raw, "+17328014045")
        self.assertEqual(row.email, "scott356618@gmail.com")
        self.assertEqual(row.source_user_id, 999001)
        self.assertEqual(row.name_zip_key, "SCOTT|BARRINGTON|07762")
        self.assertEqual(row.notes, "asked on the call")

    def test_is_idempotent_on_the_same_client(self):
        """A rep who deletes, re-imports and deletes again gets one row."""
        user = self._user()
        first = add_to_blacklist(user, reason=DncBlacklist.Reason.PORTAL_REQUEST, added_by="zaur")
        second = add_to_blacklist(user, reason=DncBlacklist.Reason.PORTAL_REQUEST, added_by="alexey")
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(DncBlacklist.objects.count(), 1)

    def test_reinstates_a_previously_removed_person(self):
        """Asking again after a mistaken removal must put them back on."""
        user = self._user()
        row = add_to_blacklist(user, reason=DncBlacklist.Reason.PORTAL_REQUEST, added_by="zaur")
        row.removed_at = timezone.now()
        row.removed_by = "zaur"
        row.removal_reason = "reported in error"
        row.save()

        again = add_to_blacklist(user, reason=DncBlacklist.Reason.SALES_CALL, added_by="zaur")
        self.assertEqual(again.pk, row.pk)
        self.assertIsNone(again.removed_at)
        self.assertEqual(DncBlacklist.objects.active().count(), 1)
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_blacklist.AddToBlacklistTests -v 2
```
Expected: FAIL — `ImportError: cannot import name 'add_to_blacklist' from 'sales_app.dnc'`

- [ ] **Step 3: Write minimal implementation**

Append to `sales_app/dnc.py`:

```python
def add_to_blacklist(user, *, reason, added_by, notes=""):
    """Copy a client onto the blacklist and return the row.

    Idempotent on the client: called twice for the same person it updates the
    existing row rather than making a second one, and it CLEARS a previous
    removal. Someone who asks again after being taken off in error is asking
    again, and the second request must win.
    """
    from sales_app.models import DncBlacklist

    defaults = {
        "first_name": user.first_name or "",
        "last_name": user.last_name or "",
        "phone_normalized": normalize_phone(getattr(user, "phone_number", None)),
        "phone_raw": (getattr(user, "phone_number", None) or "")[:32],
        "email": normalize_email(user.email),
        "address": user.address or "",
        "city": user.city or "",
        "state": (user.state or "")[:2],
        "zip_code": user.zip_code or "",
        "reason": reason,
        "added_by": added_by,
        # Clearing these is the point: a re-request reinstates.
        "removed_at": None,
        "removed_by": "",
        "removal_reason": "",
    }
    if notes:
        defaults["notes"] = notes

    row, _created = DncBlacklist.objects.update_or_create(
        source_user_id=user.user_id, defaults=defaults
    )
    return row
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_blacklist -v 2
```
Expected: PASS — `Ran 8 tests ... OK`

- [ ] **Step 5: Commit**

```bash
cd ~/internal_sales_app
git add sales_app/dnc.py sales_app/tests/test_dnc_blacklist.py
git commit -m "feat(265): copy a client onto the blacklist, idempotently"
```

---

### Task 4: Capture on delete

**Files:**
- Modify: `sales_app/views.py:2451` (inside `delete_client`, before `user.delete()`)
- Modify: `templates/user_detail.html` (the delete confirm form)
- Test: `sales_app/tests/test_dnc_capture.py`

- [ ] **Step 1: Write the failing test**

```python
"""Deleting a client can put them on the DNC list (EXSTNGIMPL-265)."""

from django.test import Client, TestCase
from django.urls import reverse

from auth_app.models import InternalUser
from sales_app.models import DncBlacklist, Users


class DeleteClientDncCaptureTests(TestCase):
    databases = {"default", "for_auth"}

    def setUp(self):
        self.rep = InternalUser.objects.create_user(
            username="rep", password="x", email="rep@goodloan.ai"
        )
        self.client = Client()
        self.client.force_login(self.rep)
        self.user = Users.objects.create(
            user_id=999002,
            first_name="John",
            last_name="Rodier",
            email="john@example.com",
            phone_number="7328014045",
            zip_code="07762",
        )

    def test_plain_delete_does_not_blacklist(self):
        """Reps delete test records and duplicates. Only a DNC request blacklists."""
        self.client.post(reverse("delete_client", args=[999002]))
        self.assertFalse(Users.objects.filter(user_id=999002).exists())
        self.assertEqual(DncBlacklist.objects.count(), 0)

    def test_delete_with_the_dnc_box_ticked_blacklists_first(self):
        self.client.post(reverse("delete_client", args=[999002]), {"dnc": "1"})
        self.assertFalse(Users.objects.filter(user_id=999002).exists())
        row = DncBlacklist.objects.get()
        self.assertEqual(row.phone_normalized, "7328014045")
        self.assertEqual(row.source_user_id, 999002)
        self.assertEqual(row.added_by, "rep")
        self.assertEqual(row.reason, DncBlacklist.Reason.PORTAL_REQUEST)

    def test_the_record_survives_the_client(self):
        """The whole point of the ticket, asserted directly."""
        self.client.post(reverse("delete_client", args=[999002]), {"dnc": "1"})
        self.assertFalse(Users.objects.filter(user_id=999002).exists())
        self.assertTrue(DncBlacklist.objects.active().exists())
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_capture -v 2
```
Expected: FAIL — `test_delete_with_the_dnc_box_ticked_blacklists_first` raises `DncBlacklist.DoesNotExist`

- [ ] **Step 3: Write minimal implementation**

In `sales_app/views.py`, inside `delete_client`, replace the line `user.delete()` with:

```python
            # EXSTNGIMPL-265. The blacklist row is written BEFORE the delete,
            # and only when the rep says this is a do-not-contact request --
            # reps also delete test records and merged duplicates, and
            # blacklisting those would suppress live leads for no reason.
            #
            # Inside the same try as the delete on purpose: if the copy fails we
            # must not proceed to delete the row, because the row is the only
            # remaining record that this person ever existed.
            if request.POST.get("dnc"):
                from sales_app.dnc import add_to_blacklist

                add_to_blacklist(
                    user,
                    reason=DncBlacklist.Reason.PORTAL_REQUEST,
                    added_by=request.user.get_username(),
                    notes=request.POST.get("dnc_notes", ""),
                )

            user.delete()
```

Add `DncBlacklist` to the model imports at the top of `sales_app/views.py`.

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_capture -v 2
```
Expected: PASS — `Ran 3 tests ... OK`

- [ ] **Step 5: Add the checkbox**

In `templates/user_detail.html`, find the form that POSTs to `delete_client` and add inside it, above the submit button:

```html
                    {% comment %}EXSTNGIMPL-265: ticking this copies the client
                    onto the permanent DNC list before the row is deleted, so a
                    future data batch cannot re-import them.{% endcomment %}
                    <div class="form-check text-left mb-2">
                        <input class="form-check-input" type="checkbox" name="dnc" value="1" id="deleteDncFlag">
                        <label class="form-check-label" for="deleteDncFlag">
                            They asked not to be contacted &mdash; add to the permanent Do Not Call list
                        </label>
                    </div>
                    <textarea class="form-control form-control-sm mb-2" name="dnc_notes"
                              rows="2" placeholder="Notes (optional)"></textarea>
```

- [ ] **Step 6: Look at the page**

Run:
```bash
cd ~/internal_sales_app && python manage.py runserver 8000
```
Open a client, click Delete, and confirm the checkbox and notes box render inside the confirm dialog and that the dialog still submits. Then stop the server.

- [ ] **Step 7: Commit**

```bash
cd ~/internal_sales_app
git add sales_app/views.py templates/user_detail.html sales_app/tests/test_dnc_capture.py
git commit -m "feat(265): a DNC request survives deleting the client"
```

---

### Task 5: CSV bulk seed

**Files:**
- Create: `sales_app/management/commands/seed_dnc_blacklist.py`
- Test: `sales_app/tests/test_dnc_capture.py` (append)

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_dnc_capture.py`:

```python
import csv
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import call_command


class SeedDncBlacklistCommandTests(TestCase):
    databases = {"default"}

    def _csv(self, rows):
        path = Path(tempfile.mkdtemp()) / "seed.csv"
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=["first_name", "last_name", "phone", "email", "zip_code", "notes"]
            )
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        return str(path)

    def test_dry_run_writes_nothing(self):
        path = self._csv([
            {"first_name": "John", "last_name": "Rodier", "phone": "(732) 801-4045",
             "email": "", "zip_code": "07762", "notes": "jane 2026-08-14"},
        ])
        out = StringIO()
        call_command("seed_dnc_blacklist", path, stdout=out)
        self.assertEqual(DncBlacklist.objects.count(), 0)
        self.assertIn("DRY-RUN", out.getvalue())
        self.assertIn("would add 1", out.getvalue())

    def test_execute_writes_the_rows(self):
        path = self._csv([
            {"first_name": "John", "last_name": "Rodier", "phone": "(732) 801-4045",
             "email": "", "zip_code": "07762", "notes": "jane 2026-08-14"},
            {"first_name": "Joshua", "last_name": "Barrington", "phone": "",
             "email": "", "zip_code": "07762", "notes": "jane 2026-08-14"},
        ])
        call_command("seed_dnc_blacklist", path, "--execute", stdout=StringIO())
        self.assertEqual(DncBlacklist.objects.active().count(), 2)
        rodier = DncBlacklist.objects.get(last_name="Rodier")
        self.assertEqual(rodier.phone_normalized, "7328014045")
        self.assertEqual(rodier.reason, DncBlacklist.Reason.BULK_IMPORT)

    def test_a_row_with_no_usable_key_is_reported_not_written(self):
        path = self._csv([
            {"first_name": "", "last_name": "", "phone": "", "email": "",
             "zip_code": "", "notes": "nothing here"},
        ])
        out = StringIO()
        call_command("seed_dnc_blacklist", path, "--execute", stdout=out)
        self.assertEqual(DncBlacklist.objects.count(), 0)
        self.assertIn("skipped 1", out.getvalue())

    def test_rerunning_the_same_file_adds_nothing(self):
        path = self._csv([
            {"first_name": "John", "last_name": "Rodier", "phone": "(732) 801-4045",
             "email": "", "zip_code": "07762", "notes": ""},
        ])
        call_command("seed_dnc_blacklist", path, "--execute", stdout=StringIO())
        call_command("seed_dnc_blacklist", path, "--execute", stdout=StringIO())
        self.assertEqual(DncBlacklist.objects.count(), 1)
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_capture.SeedDncBlacklistCommandTests -v 2
```
Expected: FAIL — `CommandError: Unknown command: 'seed_dnc_blacklist'`

- [ ] **Step 3: Write minimal implementation**

```python
"""Bulk-seed the DNC blacklist from a CSV (EXSTNGIMPL-265).

For the historical requests we handled by hand before the table existed.

Dry-run by default. Every destructive path in this codebase makes the caller ask
for it -- `a5_remove --execute` in the pipeline, `--execute` on the backfills
here -- and a bad seed file is expensive in the one direction that matters: a
wrongly blacklisted person is a lead nobody can ever call again, and nobody will
notice, because the symptom is silence.

CSV columns (header required): first_name, last_name, phone, email, zip_code, notes.
Extra columns are ignored; any column may be blank as long as the row still
yields one usable key.
"""

import csv

from django.core.management.base import BaseCommand, CommandError

from sales_app.dnc import name_zip_key, normalize_email, normalize_phone
from sales_app.models import DncBlacklist

REQUIRED_COLUMNS = ("first_name", "last_name", "phone", "email", "zip_code")


class Command(BaseCommand):
    help = "Seed dnc_blacklist from a CSV of historical DNC requests."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument(
            "--execute",
            action="store_true",
            help="Write the rows. Without this flag, report only.",
        )
        parser.add_argument(
            "--added-by",
            default="bulk_import",
            help="Who is recorded as having added these rows.",
        )

    def handle(self, *args, **options):
        path = options["csv_path"]
        execute = options["execute"]
        added_by = options["added_by"]

        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
            if missing:
                raise CommandError(f"{path} is missing columns: {', '.join(missing)}")
            rows = list(reader)

        added = 0
        skipped = 0
        already = 0

        for row in rows:
            phone = normalize_phone(row.get("phone"))
            email = normalize_email(row.get("email"))
            first = (row.get("first_name") or "").strip()
            last = (row.get("last_name") or "").strip()
            zip_code = (row.get("zip_code") or "").strip()

            if not (phone or email or name_zip_key(first, last, zip_code)):
                skipped += 1
                self.stdout.write(f"  skip (no usable key): {row}")
                continue

            # Re-running the same file must not duplicate. Match on whichever
            # key the row actually has, in the same priority order the pipeline
            # filter uses.
            existing = None
            if phone:
                existing = DncBlacklist.objects.filter(phone_normalized=phone).first()
            if existing is None and email:
                existing = DncBlacklist.objects.filter(email=email).first()
            if existing is None and first and last and zip_code:
                existing = DncBlacklist.objects.filter(
                    first_name__iexact=first, last_name__iexact=last, zip_code=zip_code
                ).first()

            if existing is not None:
                already += 1
                continue

            added += 1
            if execute:
                DncBlacklist.objects.create(
                    first_name=first,
                    last_name=last,
                    phone_normalized=phone,
                    phone_raw=(row.get("phone") or "")[:32],
                    email=email,
                    zip_code=zip_code,
                    reason=DncBlacklist.Reason.BULK_IMPORT,
                    notes=(row.get("notes") or ""),
                    added_by=added_by,
                )

        mode = "EXECUTE" if execute else "DRY-RUN"
        verb = "added" if execute else "would add"
        self.stdout.write(
            f"{mode}: read {len(rows)} rows, {verb} {added}, "
            f"already on the list {already}, skipped {skipped}."
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_capture -v 2
```
Expected: PASS — `Ran 7 tests ... OK`

- [ ] **Step 5: Commit**

```bash
cd ~/internal_sales_app
git add sales_app/management/commands/seed_dnc_blacklist.py sales_app/tests/test_dnc_capture.py
git commit -m "feat(265): bulk-seed the blacklist from a CSV, dry-run by default"
```

---

### Task 6: Register the tests in CI

**Files:**
- Modify: `.github/workflows/ci-cd.yml`

CI runs a **hand-maintained list** of test modules and only on the `beanstalk` branch. A module not in this list never runs, however green the suite looks.

- [ ] **Step 1: Add the three modules**

In `.github/workflows/ci-cd.yml`, in the alphabetical `python manage.py test ...` list, add after `sales_app.tests.test_dscr_debt_editing \`:

```yaml
            sales_app.tests.test_dnc_blacklist \
            sales_app.tests.test_dnc_capture \
            sales_app.tests.test_dnc_keys \
```

- [ ] **Step 2: Verify the list parses and the modules resolve**

Run:
```bash
cd ~/internal_sales_app && python manage.py test sales_app.tests.test_dnc_keys sales_app.tests.test_dnc_blacklist sales_app.tests.test_dnc_capture -v 2
```
Expected: PASS — `Ran 26 tests ... OK` (11 keys + 8 blacklist + 7 capture)

- [ ] **Step 3: Commit**

```bash
cd ~/internal_sales_app
git add .github/workflows/ci-cd.yml
git commit -m "ci(265): run the DNC modules"
```

---

### Task 7: The match engine

**Files:**
- Create: `pipeline/step03_5_dnc/__init__.py` (empty)
- Create: `pipeline/step03_5_dnc/constants.py`
- Create: `pipeline/step03_5_dnc/report.py`
- Test: `tests/step03_5/test_dnc_match.py`

- [ ] **Step 1: Write the failing test**

```python
"""DNC matching against an exported blacklist (EXSTNGIMPL-265)."""

import csv
from pathlib import Path

import pytest

from pipeline.step03_5_dnc.report import DncIndex, load_dnc_index

ROWS = [
    {"dnc_id": "1", "phone": "7328014045", "email": "", "first_name": "John",
     "last_name": "Rodier", "zip_code": "07762"},
    {"dnc_id": "2", "phone": "", "email": "joshua@example.com", "first_name": "Joshua",
     "last_name": "Barrington", "zip_code": "07762"},
    {"dnc_id": "3", "phone": "", "email": "", "first_name": "Mary",
     "last_name": "O'Neill", "zip_code": "07762"},
]


@pytest.fixture
def index(tmp_path):
    path = tmp_path / "dnc_list.csv"
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["dnc_id", "phone", "email", "first_name", "last_name", "zip_code"]
        )
        writer.writeheader()
        writer.writerows(ROWS)
    return load_dnc_index(path)


def test_matches_on_phone(index):
    hit = index.match({"PHONE": "(732) 801-4045", "EMAIL": "", "FNAME": "Bob",
                       "LNAME": "Smith", "ZIP": "90210"})
    assert hit == ("1", "phone")


def test_phone_match_ignores_formatting_and_country_code(index):
    hit = index.match({"PHONE": "+17328014045", "EMAIL": "", "FNAME": "", "LNAME": "", "ZIP": ""})
    assert hit == ("1", "phone")


def test_matches_on_email_when_phone_is_clean(index):
    hit = index.match({"PHONE": "5551234567", "EMAIL": "Joshua@Example.com",
                       "FNAME": "", "LNAME": "", "ZIP": ""})
    assert hit == ("2", "email")


def test_matches_on_name_and_zip_as_a_fallback(index):
    hit = index.match({"PHONE": "", "EMAIL": "", "FNAME": "Mary",
                       "LNAME": "ONeill", "ZIP": "07762"})
    assert hit == ("3", "name_zip")


def test_zip_is_compared_zero_padded(index):
    """Production stores 7762 for a 07762 client."""
    hit = index.match({"PHONE": "", "EMAIL": "", "FNAME": "Mary",
                       "LNAME": "O'Neill", "ZIP": "7762"})
    assert hit == ("3", "name_zip")


def test_a_different_person_with_the_same_surname_is_not_a_match(index):
    """SCOTT Barrington is a real client; JOSHUA Barrington is the DNC request."""
    hit = index.match({"PHONE": "", "EMAIL": "", "FNAME": "Scott",
                       "LNAME": "Barrington", "ZIP": "07762"})
    assert hit is None


def test_same_name_different_zip_is_not_a_match(index):
    hit = index.match({"PHONE": "", "EMAIL": "", "FNAME": "John",
                       "LNAME": "Rodier", "ZIP": "90210"})
    assert hit is None


def test_a_clean_row_matches_nothing(index):
    hit = index.match({"PHONE": "5551234567", "EMAIL": "nobody@example.com",
                       "FNAME": "Bob", "LNAME": "Smith", "ZIP": "90210"})
    assert hit is None


def test_an_empty_list_matches_nothing(tmp_path):
    path = tmp_path / "empty.csv"
    path.write_text("dnc_id,phone,email,first_name,last_name,zip_code\n")
    index = load_dnc_index(path)
    assert index.size == 0
    assert index.match({"PHONE": "7328014045", "EMAIL": "", "FNAME": "John",
                        "LNAME": "Rodier", "ZIP": "07762"}) is None


def test_a_missing_list_file_is_refused_loudly(tmp_path):
    """Silently matching nothing would look exactly like a clean batch."""
    with pytest.raises(FileNotFoundError):
        load_dnc_index(tmp_path / "does_not_exist.csv")
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
cd ~/calculations && python -m pytest tests/step03_5/test_dnc_match.py -v
```
Expected: FAIL — `ModuleNotFoundError: No module named 'pipeline.step03_5_dnc'`

- [ ] **Step 3: Create the package and write `constants.py`**

```bash
cd ~/calculations && mkdir -p pipeline/step03_5_dnc tests/step03_5 && touch pipeline/step03_5_dnc/__init__.py
```

Then `pipeline/step03_5_dnc/constants.py`:

```python
"""Contract constants for Step 3.5 (DNC filter).

Step 3.5 reads the blacklist from a FILE, never from the database -- b1 does the
one database read and writes this file. That keeps the filter itself pure and
unit-testable, exactly as Step 3's a4/a5 are, and means a database outage cannot
silently turn the filter into a no-op mid-run.
"""

from __future__ import annotations

# Columns of the exported blacklist file (b1 writes, b2/b3 read).
DNC_LIST_COLUMNS = ("dnc_id", "phone", "email", "first_name", "last_name", "zip_code")

# Columns Step 3.5 reads from the batch. PHONE/EMAIL are the Step 2 output
# contract; FNAME/LNAME/ZIP are the Step 1 input contract carried downstream.
BATCH_PHONE_COLUMN = "PHONE"
BATCH_EMAIL_COLUMN = "EMAIL"
BATCH_FIRST_NAME_COLUMN = "FNAME"
BATCH_LAST_NAME_COLUMN = "LNAME"
BATCH_ZIP_COLUMN = "ZIP"

BATCH_REQUIRED_COLUMNS = (
    BATCH_PHONE_COLUMN,
    BATCH_EMAIL_COLUMN,
    BATCH_FIRST_NAME_COLUMN,
    BATCH_LAST_NAME_COLUMN,
    BATCH_ZIP_COLUMN,
)

# Extra columns on the audit file b3 writes for every dropped row.
DROPPED_AUDIT_COLUMNS = ("dnc_id", "match_type")

MATCH_TYPES = ("phone", "email", "name_zip")
```

- [ ] **Step 4: Write `report.py`**

```python
"""Load the exported blacklist and decide whether a batch row matches it.

Match order is phone, then email, then name+zip -- the ticket's priority, and it
is also strongest-to-weakest. The first hit wins and its type is recorded, so
the batch summary can say WHICH key suppressed each row.

Name+zip is the only fuzzy key and it is deliberately the narrowest fuzzy key
available: first AND last AND zip. jane's own seed list is the argument -- she
asked for a Joshua Barrington, and production holds a Scott Barrington who is a
different person at the same kind of address. Matching on surname would have
suppressed a live client.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

from pipeline.common.logging_setup import get_logger
from pipeline.common.phone import normalize_phone
from pipeline.step03_5_dnc.constants import (
    BATCH_EMAIL_COLUMN,
    BATCH_FIRST_NAME_COLUMN,
    BATCH_LAST_NAME_COLUMN,
    BATCH_PHONE_COLUMN,
    BATCH_ZIP_COLUMN,
    DNC_LIST_COLUMNS,
)

log = get_logger(__name__)

_NON_DIGIT = re.compile(r"\D")
_NON_ALNUM = re.compile(r"[^A-Z0-9]")


def normalize_email(email) -> Optional[str]:
    """Mirror of sales_app.dnc.normalize_email. Keep the two in sync."""
    if not email:
        return None
    text = str(email).strip().lower()
    if "@" not in text:
        return None
    return text


def name_zip_key(first_name, last_name, zip_code) -> Optional[str]:
    """Mirror of sales_app.dnc.name_zip_key. Keep the two in sync.

    The zip is zero-padded to five: production stores `7762` for a client whose
    zip is 07762, so a raw comparison misses every leading-zero state.
    """
    first = _NON_ALNUM.sub("", str(first_name or "").upper())
    last = _NON_ALNUM.sub("", str(last_name or "").upper())
    digits = _NON_DIGIT.sub("", str(zip_code or ""))
    if not first or not last or not digits:
        return None
    zip5 = digits[:5].zfill(5) if len(digits) < 5 else digits[:5]
    return f"{first}|{last}|{zip5}"


@dataclass(frozen=True)
class DncIndex:
    by_phone: Dict[str, str]
    by_email: Dict[str, str]
    by_name_zip: Dict[str, str]

    @property
    def size(self) -> int:
        return len(self.by_phone) + len(self.by_email) + len(self.by_name_zip)

    def match(self, row: Mapping[str, str]) -> Optional[Tuple[str, str]]:
        """Return (dnc_id, match_type) for the first key that hits, else None."""
        phone = normalize_phone(row.get(BATCH_PHONE_COLUMN, ""))
        if phone is not None:
            hit = self.by_phone.get(phone)
            if hit is not None:
                return hit, "phone"

        email = normalize_email(row.get(BATCH_EMAIL_COLUMN, ""))
        if email is not None:
            hit = self.by_email.get(email)
            if hit is not None:
                return hit, "email"

        key = name_zip_key(
            row.get(BATCH_FIRST_NAME_COLUMN, ""),
            row.get(BATCH_LAST_NAME_COLUMN, ""),
            row.get(BATCH_ZIP_COLUMN, ""),
        )
        if key is not None:
            hit = self.by_name_zip.get(key)
            if hit is not None:
                return hit, "name_zip"

        return None


def load_dnc_index(path) -> DncIndex:
    """Build the match index from b1's exported file.

    A missing file raises. It must never be read as "nobody is on the list":
    that failure is indistinguishable from a clean batch and would release every
    blacklisted person in it.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"DNC list not found: {p}. Run step03_5_dnc.b1_export_list first. "
            "Refusing to continue -- an absent list would silently suppress nobody."
        )

    by_phone: Dict[str, str] = {}
    by_email: Dict[str, str] = {}
    by_name_zip: Dict[str, str] = {}

    with p.open(newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in DNC_LIST_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{p} is missing columns: {', '.join(missing)}")

        for row in reader:
            dnc_id = (row.get("dnc_id") or "").strip()
            if not dnc_id:
                continue
            phone = normalize_phone(row.get("phone"))
            if phone is not None:
                by_phone.setdefault(phone, dnc_id)
            email = normalize_email(row.get("email"))
            if email is not None:
                by_email.setdefault(email, dnc_id)
            key = name_zip_key(row.get("first_name"), row.get("last_name"), row.get("zip_code"))
            if key is not None:
                by_name_zip.setdefault(key, dnc_id)

    index = DncIndex(by_phone=by_phone, by_email=by_email, by_name_zip=by_name_zip)
    log.info(
        "Step 3.5 loaded DNC index from %s: %d phone, %d email, %d name+zip keys",
        p, len(by_phone), len(by_email), len(by_name_zip),
    )
    return index
```

- [ ] **Step 5: Run test to verify it passes**

Run:
```bash
cd ~/calculations && python -m pytest tests/step03_5/test_dnc_match.py -v
```
Expected: PASS — `10 passed`

- [ ] **Step 6: Commit**

```bash
cd ~/calculations
git add pipeline/step03_5_dnc/__init__.py pipeline/step03_5_dnc/constants.py pipeline/step03_5_dnc/report.py tests/step03_5/test_dnc_match.py
git commit -m "feat(265): match a batch row against the DNC blacklist"
```

---

### Task 8: Export the list from the database

**Files:**
- Create: `pipeline/step03_5_dnc/b1_export_list.py`

- [ ] **Step 1: Write the implementation**

```python
"""B1 — export the active DNC blacklist from the database to a CSV.

The one database read in Step 3.5. b2 and b3 consume the file, so the filter
itself stays pure and a database hiccup fails HERE, loudly, rather than turning
the filter into a silent no-op.

Only active rows are exported: a row someone deliberately removed (reported in
error, wrong number) must stop suppressing, and its audit trail stays in the
table rather than in this file.
"""

from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path

from pipeline.common.db import get_connection
from pipeline.common.logging_setup import get_logger
from pipeline.step03_5_dnc.constants import DNC_LIST_COLUMNS

log = get_logger(__name__)

QUERY = """
    SELECT id, phone_normalized, email, first_name, last_name, zip_code
    FROM dnc_blacklist
    WHERE removed_at IS NULL
    ORDER BY id
"""


def export(output_path: str, conn=None) -> int:
    """Write the active blacklist to output_path. Returns the row count."""
    own_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(QUERY)
            rows = cur.fetchall()
    finally:
        if own_conn:
            conn.close()

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    with tmp.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(DNC_LIST_COLUMNS)
        for dnc_id, phone, email, first_name, last_name, zip_code in rows:
            writer.writerow([
                dnc_id, phone or "", email or "",
                first_name or "", last_name or "", zip_code or "",
            ])
    os.replace(tmp, out)

    log.info("B1 exported %d active DNC rows to %s", len(rows), out)
    return len(rows)


def _main() -> None:
    parser = argparse.ArgumentParser(description="B1 — export the active DNC blacklist")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    count = export(args.output)
    print(f"Exported {count} active DNC rows to {args.output}")


if __name__ == "__main__":
    _main()
```

- [ ] **Step 2: Verify it runs read-only against production**

Run:
```bash
cd ~/calculations && python -m pipeline.step03_5_dnc.b1_export_list --output /tmp/dnc_list.csv
```
Expected: `Exported N active DNC rows to /tmp/dnc_list.csv` (N is 0 until Task 13 seeds it — that is correct, not a failure). The query is a bare `SELECT`; this step never writes to the database.

- [ ] **Step 3: Commit**

```bash
cd ~/calculations
git add pipeline/step03_5_dnc/b1_export_list.py
git commit -m "feat(265): export the active DNC list for the filter to read"
```

---

### Task 9: Preview

**Files:**
- Create: `pipeline/step03_5_dnc/b2_preview.py`

- [ ] **Step 1: Write the implementation**

```python
"""B2 — read-only preview of what the DNC filter would drop.

Writes nothing. EXSTNGIMPL-147 is the cautionary tale this exists for: a batch
step that silently dropped rows, and nobody noticed until the counts were
investigated for another reason. Every suppression in this pipeline gets a
look-before-you-leap run, and this is Step 3.5's.
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from pathlib import Path

from pipeline.common.logging_setup import get_logger
from pipeline.common.schema import validate_columns
from pipeline.step03_5_dnc.constants import (
    BATCH_LAST_NAME_COLUMN,
    BATCH_PHONE_COLUMN,
    BATCH_REQUIRED_COLUMNS,
)
from pipeline.step03_5_dnc.report import load_dnc_index

log = get_logger(__name__)


def preview(input_path: str, dnc_list_path: str, sample: int = 20) -> Counter:
    index = load_dnc_index(dnc_list_path)
    counts: Counter = Counter()
    shown = 0

    with Path(input_path).open(newline="") as f:
        reader = csv.DictReader(f)
        validate_columns(reader.fieldnames or [], BATCH_REQUIRED_COLUMNS, source=input_path)
        for row in reader:
            counts["rows_in"] += 1
            hit = index.match(row)
            if hit is None:
                continue
            dnc_id, match_type = hit
            counts["rows_dropped"] += 1
            counts[f"match_{match_type}"] += 1
            if shown < sample:
                shown += 1
                log.info(
                    "  would drop: %s %s (dnc_id=%s, matched on %s)",
                    row.get(BATCH_LAST_NAME_COLUMN, ""),
                    row.get(BATCH_PHONE_COLUMN, ""),
                    dnc_id,
                    match_type,
                )

    counts["rows_out"] = counts["rows_in"] - counts["rows_dropped"]
    log.info(
        "B2 PREVIEW: rows_in=%d rows_dropped=%d (phone=%d email=%d name_zip=%d) rows_out=%d",
        counts["rows_in"], counts["rows_dropped"], counts["match_phone"],
        counts["match_email"], counts["match_name_zip"], counts["rows_out"],
    )
    return counts


def _main() -> None:
    parser = argparse.ArgumentParser(description="B2 — preview DNC removal (read-only)")
    parser.add_argument("--input", required=True)
    parser.add_argument("--dnc-list", required=True)
    parser.add_argument("--sample", type=int, default=20)
    args = parser.parse_args()
    preview(args.input, args.dnc_list, sample=args.sample)


if __name__ == "__main__":
    _main()
```

- [ ] **Step 2: Commit**

```bash
cd ~/calculations
git add pipeline/step03_5_dnc/b2_preview.py
git commit -m "feat(265): preview what the DNC filter would drop"
```

---

### Task 10: Guarded removal + audit file

**Files:**
- Create: `pipeline/step03_5_dnc/b3_remove.py`
- Test: `tests/step03_5/test_dnc_remove.py`

- [ ] **Step 1: Write the failing test**

```python
"""B3 — the guarded DNC removal (EXSTNGIMPL-265)."""

import csv
from pathlib import Path

import pytest

from pipeline.step03_5_dnc.b3_remove import remove

HEADER = ["PHONE", "EMAIL", "FNAME", "LNAME", "ZIP", "phone_confidence"]
BATCH = [
    ["7328014045", "john@example.com", "John", "Rodier", "07762", "high"],
    ["5551234567", "bob@example.com", "Bob", "Smith", "90210", "high"],
    ["", "joshua@example.com", "Joshua", "Barrington", "07762", "low"],
    ["", "", "Scott", "Barrington", "07762", "low"],
    ["not-a-phone", "", "Mary", "Jones", "12345", "low"],
]
DNC = [
    ["1", "7328014045", "", "John", "Rodier", "07762"],
    ["2", "", "joshua@example.com", "Joshua", "Barrington", "07762"],
]


@pytest.fixture
def paths(tmp_path):
    batch = tmp_path / "batch.csv"
    with batch.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(BATCH)

    dnc = tmp_path / "dnc_list.csv"
    with dnc.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["dnc_id", "phone", "email", "first_name", "last_name", "zip_code"])
        w.writerows(DNC)

    return batch, dnc, tmp_path / "clean.csv", tmp_path / "dropped.csv"


def test_dry_run_writes_no_output(paths):
    batch, dnc, out, dropped = paths
    summary = remove(str(batch), str(dnc), str(out), str(dropped))
    assert summary.rows_dropped == 2
    assert summary.executed is False
    assert not out.exists()
    assert not dropped.exists()


def test_execute_writes_survivors_only(paths):
    batch, dnc, out, dropped = paths
    summary = remove(str(batch), str(dnc), str(out), str(dropped), execute=True)
    assert summary.rows_in == 5
    assert summary.rows_dropped == 2
    assert summary.rows_written == 3

    with out.open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert [r["LNAME"] for r in rows] == ["Smith", "Barrington", "Jones"]
    assert [r["FNAME"] for r in rows] == ["Bob", "Scott", "Mary"]


def test_header_and_column_order_are_preserved(paths):
    batch, dnc, out, dropped = paths
    remove(str(batch), str(dnc), str(out), str(dropped), execute=True)
    with out.open(newline="") as f:
        assert next(csv.reader(f)) == HEADER


def test_every_dropped_row_is_audited(paths):
    batch, dnc, out, dropped = paths
    remove(str(batch), str(dnc), str(out), str(dropped), execute=True)
    with dropped.open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert {r["LNAME"]: (r["dnc_id"], r["match_type"]) for r in rows} == {
        "Rodier": ("1", "phone"),
        "Barrington": ("2", "email"),
    }


def test_counts_are_broken_down_by_match_type(paths):
    batch, dnc, out, dropped = paths
    summary = remove(str(batch), str(dnc), str(out), str(dropped), execute=True)
    assert summary.dropped_by_type == {"phone": 1, "email": 1, "name_zip": 0}


def test_a_row_with_an_unusable_phone_is_kept_and_counted(paths):
    """A bad phone must never cause silent data loss."""
    batch, dnc, out, dropped = paths
    summary = remove(str(batch), str(dnc), str(out), str(dropped), execute=True)
    assert summary.rows_bad_phone == 1
    with out.open(newline="") as f:
        assert "Jones" in [r["LNAME"] for r in csv.DictReader(f)]


def test_is_idempotent(paths):
    batch, dnc, out, dropped = paths
    remove(str(batch), str(dnc), str(out), str(dropped), execute=True)
    again = remove(str(out), str(dnc), str(out), str(dropped), execute=True)
    assert again.rows_dropped == 0


def test_alert_threshold_is_reported(paths):
    batch, dnc, out, dropped = paths
    summary = remove(str(batch), str(dnc), str(out), str(dropped), execute=True, alert_threshold=1)
    assert summary.over_threshold is True

    quiet = remove(str(batch), str(dnc), str(out), str(dropped), execute=True, alert_threshold=99)
    assert quiet.over_threshold is False
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
cd ~/calculations && python -m pytest tests/step03_5/test_dnc_remove.py -v
```
Expected: FAIL — `ModuleNotFoundError: No module named 'pipeline.step03_5_dnc.b3_remove'`

- [ ] **Step 3: Write the implementation**

```python
"""B3 — drop DNC-matched rows from the batch.

Same shape as step03's a5_remove, and for the same reasons: dry-run by default,
atomic write, header and column order preserved exactly, rows with an unusable
phone kept rather than silently dropped.

One thing a5 does not do: every dropped row is written to an audit CSV with the
blacklist id and the key that matched it. The ticket requires exactly that --
"don't silently filter; every excluded row should be auditable" -- and
EXSTNGIMPL-147 is why.
"""

from __future__ import annotations

import argparse
import csv
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

from pipeline.common.logging_setup import get_logger
from pipeline.common.schema import validate_columns
from pipeline.step03_5_dnc.constants import (
    BATCH_PHONE_COLUMN,
    BATCH_REQUIRED_COLUMNS,
    DROPPED_AUDIT_COLUMNS,
    MATCH_TYPES,
)
from pipeline.common.phone import normalize_phone
from pipeline.step03_5_dnc.report import load_dnc_index

log = get_logger(__name__)


@dataclass(frozen=True)
class RemoveSummary:
    rows_in: int
    dnc_loaded: int
    rows_dropped: int
    rows_written: int
    rows_bad_phone: int
    dropped_by_type: Dict[str, int] = field(default_factory=dict)
    executed: bool = False
    output_path: Optional[str] = None
    dropped_path: Optional[str] = None
    over_threshold: bool = False


def remove(
    input_path: str,
    dnc_list_path: str,
    output_path: str,
    dropped_path: str,
    *,
    execute: bool = False,
    alert_threshold: Optional[int] = None,
) -> RemoveSummary:
    index = load_dnc_index(dnc_list_path)

    in_path = Path(input_path)
    out_path = Path(output_path)
    drop_path = Path(dropped_path)

    rows_in = 0
    rows_dropped = 0
    rows_written = 0
    rows_bad_phone = 0
    by_type = {t: 0 for t in MATCH_TYPES}

    out_f = drop_f = None
    writer = drop_writer = None
    tmp_out = tmp_drop = None

    try:
        with in_path.open(newline="") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if header is None:
                raise ValueError(f"{input_path} is empty (no header row)")
            validate_columns(header, BATCH_REQUIRED_COLUMNS, source=str(in_path))
            idx = {name: header.index(name) for name in BATCH_REQUIRED_COLUMNS}
            phone_idx = idx[BATCH_PHONE_COLUMN]

            if execute:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_out = out_path.with_suffix(out_path.suffix + ".tmp")
                out_f = tmp_out.open("w", newline="")
                writer = csv.writer(out_f)
                writer.writerow(header)

                drop_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_drop = drop_path.with_suffix(drop_path.suffix + ".tmp")
                drop_f = tmp_drop.open("w", newline="")
                drop_writer = csv.writer(drop_f)
                drop_writer.writerow(header + list(DROPPED_AUDIT_COLUMNS))

            for row in reader:
                rows_in += 1
                as_dict = {
                    name: (row[i] if i < len(row) else "") for name, i in idx.items()
                }
                hit = index.match(as_dict)

                if hit is not None:
                    dnc_id, match_type = hit
                    rows_dropped += 1
                    by_type[match_type] += 1
                    if drop_writer is not None:
                        drop_writer.writerow(row + [dnc_id, match_type])
                    continue

                if normalize_phone(row[phone_idx] if phone_idx < len(row) else "") is None:
                    rows_bad_phone += 1
                rows_written += 1
                if writer is not None:
                    writer.writerow(row)
    finally:
        if out_f is not None:
            out_f.close()
        if drop_f is not None:
            drop_f.close()

    if execute:
        if tmp_out is not None:
            os.replace(tmp_out, out_path)
        if tmp_drop is not None:
            os.replace(tmp_drop, drop_path)

    over = alert_threshold is not None and rows_dropped > alert_threshold

    summary = RemoveSummary(
        rows_in=rows_in,
        dnc_loaded=index.size,
        rows_dropped=rows_dropped,
        rows_written=rows_written,
        rows_bad_phone=rows_bad_phone,
        dropped_by_type=by_type,
        executed=execute,
        output_path=str(out_path) if execute else None,
        dropped_path=str(drop_path) if execute else None,
        over_threshold=over,
    )

    log.info(
        "B3 %s: rows_in=%d dnc_keys=%d rows_dropped=%d (phone=%d email=%d "
        "name_zip=%d) rows_out=%d rows_bad_phone=%d output=%s audit=%s",
        "EXECUTE" if execute else "DRY-RUN",
        rows_in, index.size, rows_dropped, by_type["phone"], by_type["email"],
        by_type["name_zip"], rows_written, rows_bad_phone,
        summary.output_path or "(none — dry-run)",
        summary.dropped_path or "(none — dry-run)",
    )
    if over:
        log.warning(
            "B3 ALERT: %d DNC matches in this batch exceeds the threshold of %d. "
            "Either the vendor data is getting worse or the blacklist grew — "
            "look at %s before the batch moves on.",
            rows_dropped, alert_threshold, summary.dropped_path or dropped_path,
        )
    return summary


def _main() -> None:
    parser = argparse.ArgumentParser(description="B3 — drop DNC-matched rows")
    parser.add_argument("--input", required=True)
    parser.add_argument("--dnc-list", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--dropped", required=True)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Write the filtered output. Without this flag, dry-run only.",
    )
    parser.add_argument("--alert-threshold", type=int, default=None)
    args = parser.parse_args()
    summary = remove(
        args.input,
        args.dnc_list,
        args.output,
        args.dropped,
        execute=args.execute,
        alert_threshold=args.alert_threshold,
    )
    raise SystemExit(2 if summary.over_threshold else 0)


if __name__ == "__main__":
    _main()
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
cd ~/calculations && python -m pytest tests/step03_5/ -v
```
Expected: PASS — `18 passed`

- [ ] **Step 5: Commit**

```bash
cd ~/calculations
git add pipeline/step03_5_dnc/b3_remove.py tests/step03_5/test_dnc_remove.py
git commit -m "feat(265): drop DNC matches, and write down every row we dropped"
```

---

### Task 11: Wire it into the pipeline

**Files:**
- Modify: `pipeline/orchestrator/registry.py`
- Modify: `pipeline/.env.example`

The new step goes **immediately after `step03_a5`**, not where the ticket says. The ticket asks for it between dedup and Cognito, but in this pipeline `step06` (DB upload, `requires_approval`) runs *before* `step07` (merge duplicates) — so filtering at the ticket's slot would let a blacklisted person be written to production and be enriched by the paid Step 4 lookup first. Filtering here means they never get a row, never cost a vendor call, and never reach Cognito, the dashboard, the book or the CRM export, which is what the ticket's Goal paragraph actually asks for.

- [ ] **Step 1: Add the helper path function**

In `pipeline/orchestrator/registry.py`, next to `_lit_path` and `_detailed_path`, add:

```python
def _dnc_list_path(_i=None, _o=None):
    import os
    from pathlib import Path as _P
    return str(_P(os.environ["DATA_DIR"]) / "step03_5_dnc_list.csv")


def _dnc_dropped_path(_i=None, _o=None):
    import os
    from pathlib import Path as _P
    return str(_P(os.environ["DATA_DIR"]) / "step03_5_dnc_dropped.csv")
```

- [ ] **Step 2: Insert the three substeps**

In `STEPS`, immediately after the `step03_a5` entry and before `step04`, insert:

```python
    # EXSTNGIMPL-265. Placed here, not at the ticket's "between dedup and
    # Cognito": step06 (DB upload) runs BEFORE step07 (merge duplicates), so the
    # ticket's slot is downstream of both the paid step04 enrichment and the
    # production insert. Filtering here means a blacklisted person never gets a
    # row, never costs a vendor call, and never reaches Cognito or the CRM.
    StepSpec(id="step03_5_b1", name="DNC: export blacklist",
             output="step03_5_dnc_list.csv", input_source="prior", input_from="step03_a5",
             argv=lambda i, o: ["python", "-m", "pipeline.step03_5_dnc.b1_export_list",
                                 "--output", str(o)]),
    StepSpec(id="step03_5_b2", name="DNC: preview removal",
             output=None, passthrough=True, input_source="prior", input_from="step03_a5",
             argv=lambda i, o: ["python", "-m", "pipeline.step03_5_dnc.b2_preview",
                                 "--input", str(i), "--dnc-list", _dnc_list_path(),
                                 "--sample", "20"]),
    StepSpec(id="step03_5_b3", name="DNC: remove (guarded)",
             output="step03_5_clean.csv", input_source="prior", input_from="step03_a5",
             requires_approval=True,
             argv=lambda i, o: ["python", "-m", "pipeline.step03_5_dnc.b3_remove",
                                 "--input", str(i), "--dnc-list", _dnc_list_path(),
                                 "--output", str(o), "--dropped", _dnc_dropped_path(),
                                 "--execute"]),
```

- [ ] **Step 3: Repoint step04**

Change the `step04` entry's `input_from` from `"step03_a5"` to `"step03_5_b3"`:

```python
    StepSpec(id="step04", name="Real estate enrichment", output="step04_realestate.csv",
             input_source="prior", input_from="step03_5_b3",
             argv=lambda i, o: ["python", "-m", "pipeline.step04_realestate.run",
                                 str(i), "--output", str(o), "--output-format", "csv"]),
```

- [ ] **Step 4: Verify the chain resolves**

Run:
```bash
cd ~/calculations && python -c "
from pipeline.orchestrator.registry import STEPS, get_step
ids = [s.id for s in STEPS]
assert ids.index('step03_5_b3') < ids.index('step04'), 'DNC filter must precede step04'
assert get_step('step04').input_from == 'step03_5_b3'
for s in STEPS:
    if s.input_source == 'prior':
        assert s.input_from in ids, f'{s.id} points at unknown step {s.input_from}'
print('chain OK:', ' -> '.join(ids))
"
```
Expected: `chain OK: step01 -> step02 -> ... -> step03_a5 -> step03_5_b1 -> step03_5_b2 -> step03_5_b3 -> step04 -> ...`

- [ ] **Step 5: Add the paths to `.env.example`**

Under the Step 3 block in `pipeline/.env.example`, add:

```
# --- Step 3.5: internal DNC blacklist filter (EXSTNGIMPL-265) ---
# b1 reads dnc_blacklist from the DB (reuses RDS_* above) and writes the list
# file; b2/b3 read only the file. Both artifacts land under DATA_DIR.
# step03_5_dnc_list.csv    - the exported active blacklist
# step03_5_dnc_dropped.csv - every row this batch dropped, with the matched id
```

- [ ] **Step 6: Commit**

```bash
cd ~/calculations
git add pipeline/orchestrator/registry.py pipeline/.env.example
git commit -m "feat(265): run the DNC filter before enrichment, not after the DB insert"
```

---

### Task 12: README

**Files:**
- Create: `pipeline/step03_5_dnc/README.md`

- [ ] **Step 1: Write it**

```markdown
# step03_5_dnc — Internal DNC blacklist filter (EXSTNGIMPL-265)

Drops rows belonging to people who asked us not to contact them, before the
batch is enriched, loaded or pushed anywhere.

## Why this exists

When someone asks to be put on Do Not Call we delete their client row. The next
purchased batch re-imports them and we call them again, because nothing survived
the deletion to say otherwise. The `dnc_blacklist` table (owned by Django in
`internal_sales_app`) is that surviving record; this step is what consumes it.

## Where it sits, and why not where the ticket said

The ticket proposed "between dedup and Cognito". In this pipeline that slot is
**after** `step04` (paid property enrichment) and **after** `step06` (the
production DB insert) — `step07` merge-duplicates runs later than both. Filtering
there would still create the row and still spend the money.

It runs immediately after the litigator scrub instead, so a blacklisted person
never reaches step04, step06, Cognito, the book, or the CRM export.

## Flow

1. **B1** — `python -m pipeline.step03_5_dnc.b1_export_list --output <dnc_list.csv>`
   The only database read. Exports **active** rows (`removed_at IS NULL`).
2. **B2** — `python -m pipeline.step03_5_dnc.b2_preview --input <step03_clean.csv> --dnc-list <dnc_list.csv>`
   Read-only. Reports exactly what would drop, with counts by match type.
3. **B3** — `python -m pipeline.step03_5_dnc.b3_remove --input <step03_clean.csv> --dnc-list <dnc_list.csv> --output <step03_5_clean.csv> --dropped <dnc_dropped.csv> --execute`
   Dry-run without `--execute`.

## Matching

Priority order, first hit wins, and the winning key is recorded:

1. **phone** — the 10-digit key from `pipeline/common/phone.py`
2. **email** — lowercased, stripped
3. **name+zip** — `FIRST|LAST|ZIP5`, uppercased, punctuation stripped, **zip
   zero-padded to five**

Zip padding is not cosmetic: production stores `7762` for a client whose zip is
07762, so a raw comparison misses every leading-zero state.

Name+zip is the only fuzzy key and it requires first AND last AND zip. jane's
seed list is the argument for that narrowness — she asked for a *Joshua*
Barrington, and there is a *Scott* Barrington in the book who is a different
person. Surname alone would have suppressed a live client.

Phone matching will occasionally take a spouse with it: 6,660 phone numbers in
the book are shared by more than one person. That is the correct trade — the
DNC request attaches to the number, and over-suppressing a lead is cheap next to
a TCPA complaint.

## Nothing is dropped silently

`--dropped` writes every removed row in full, plus `dnc_id` and `match_type`.
EXSTNGIMPL-147 is the cautionary tale: a batch step that dropped rows quietly.

`--alert-threshold N` makes B3 exit `2` when more than N rows are dropped, so
the control plane can surface an unusual batch. There is no Slack integration
anywhere in this pipeline yet; wiring one is a follow-up.

## A missing list file is an error, not an empty list

`load_dnc_index` raises `FileNotFoundError`. An absent list that quietly matched
nobody would look exactly like a clean batch and would release every blacklisted
person in it.

## Keep in sync

`report.normalize_email` / `report.name_zip_key` mirror `sales_app/dnc.py` in
`internal_sales_app`, and phone uses the shared `pipeline/common/phone.py`. If
the two repos disagree about what a key is, a blacklisted person walks through
the filter. Same two-repo contract `pipeline/common/names.py` documents.
```

- [ ] **Step 2: Commit**

```bash
cd ~/calculations
git add pipeline/step03_5_dnc/README.md
git commit -m "docs(265): why the DNC filter sits where it does"
```

---

### Task 13: Acceptance — seed jane's two names and prove a re-import is blocked

This is the ticket's last acceptance criterion: *"re-import a vendor batch that contains that person → confirm they don't make it through."*

**Files:**
- Create: `~/dnc_seed_2026-09-21.csv` (working file, not committed)

- [ ] **Step 1: Apply the migration to production by hand**

Deploy does **not** run migrations in this project. Follow the established recipe:

```bash
cd ~/internal_sales_app
# 1. snapshot first (AWS CLI is broken on this box -- use boto3)
python - <<'PY'
import boto3, datetime
rds = boto3.client("rds", region_name="us-east-1")
sid = "pre-dnc-" + datetime.datetime.now().strftime("%Y%m%d%H%M")
rds.create_db_snapshot(DBSnapshotIdentifier=sid, DBInstanceIdentifier="goodloan-db-prod-1")
rds.get_waiter("db_snapshot_available").wait(DBSnapshotIdentifier=sid)
print("snapshot ready:", sid)
PY
# 2. temp settings with the router cleared
printf 'from sales_app.settings import *\nDATABASE_ROUTERS = []\n' > prod_migrate_norouter.py
python manage.py migrate sales_app 0040 --settings=prod_migrate_norouter
rm prod_migrate_norouter.py
```

Expected: `Applying sales_app.0040_dnc_blacklist... OK`. A trailing `django_content_type does not exist` error is benign and documented — the schema has already committed.

- [ ] **Step 2: Verify the table by read-only SQL, not by the runner**

Run:
```bash
cd ~/internal_sales_app
export PGPASSWORD="$(grep -E '^DB_PASSWORD=' .env | cut -d= -f2-)"
export PGOPTIONS='-c default_transaction_read_only=on'
psql -h "$(grep -E '^DB_HOST=' .env | cut -d= -f2-)" -U postgres -d goodloan -p 5432 -At \
  -c "SELECT count(*) FROM dnc_blacklist;" \
  -c "SELECT conname FROM pg_constraint WHERE conrelid='dnc_blacklist'::regclass;"
```
Expected: `0`, and `dnc_blacklist_has_a_usable_key` among the constraint names.

- [ ] **Step 3: Seed jane's two names**

jane asked for these on 2026-08-14 (comment `17029`). **John Rodier is not in the database at all** — already deleted, which is precisely the hole this ticket closes. **Joshua Barrington is not either**, and a *Scott* Barrington is, so the seed must carry first names and zips, never surnames alone.

Write `~/dnc_seed_2026-09-21.csv`:

```csv
first_name,last_name,phone,email,zip_code,notes
John,Rodier,,,,"jane EXSTNGIMPL-265 comment 17029, 2026-08-14"
Joshua,Barrington,,,,"jane EXSTNGIMPL-265 comment 17029, 2026-08-14"
```

**Before running:** both rows have no phone, no email and no zip, so they carry
**no usable key** and the command will correctly skip them. Get the phone, email
or zip for each from jane or the GHL contact record and fill them in first. Do
not weaken `name_zip_key` to accept a bare name — that is the Scott Barrington
false positive, and it would suppress a live client.

Then:

```bash
cd ~/internal_sales_app
python manage.py seed_dnc_blacklist ~/dnc_seed_2026-09-21.csv            # dry-run
python manage.py seed_dnc_blacklist ~/dnc_seed_2026-09-21.csv --execute
```
Expected: `EXECUTE: read 2 rows, added 2, already on the list 0, skipped 0.`

- [ ] **Step 4: Prove the filter blocks a re-import**

Build a batch CSV containing one of the seeded people plus two clean rows, then
run B1 → B2 → B3:

```bash
cd ~/calculations
python -m pipeline.step03_5_dnc.b1_export_list --output /tmp/dnc_list.csv
python -m pipeline.step03_5_dnc.b2_preview --input /tmp/spot_batch.csv --dnc-list /tmp/dnc_list.csv
python -m pipeline.step03_5_dnc.b3_remove --input /tmp/spot_batch.csv --dnc-list /tmp/dnc_list.csv \
  --output /tmp/spot_clean.csv --dropped /tmp/spot_dropped.csv --execute
```
Expected: B2 reports `rows_dropped=1`; `/tmp/spot_clean.csv` has 2 rows and does
not contain the seeded person; `/tmp/spot_dropped.csv` has 1 row carrying their
`dnc_id` and the key that matched.

- [ ] **Step 5: Ship**

`main` first, then promote to `beanstalk` by **cherry-picking onto a branch cut
from `origin/beanstalk`** — `main` carries other people's unshipped work, so a
straight merge would replay it. Re-fetch immediately before pushing **and**
before merging; both branches have moved mid-session before. A PR against `main`
runs **zero** CI and needs `gh pr merge --admin`; the `beanstalk` PR is the one
that runs the suite (16–24 minutes is normal here).

---

## Out of scope, tracked elsewhere

- **GHL `dnc` tag sync.** The pipeline hands GHL a **CSV** (`step11_crm_export`);
  there is no live GHL API client anywhere in either repo. Mirroring the tag back
  needs an integration that does not exist. Own ticket.
- **Slack alerting.** No Slack integration exists in the pipeline. `--alert-threshold`
  gives the control plane a non-zero exit to react to. Own ticket.
- **A DNC admin screen** (search the list, remove with a reason). The ticket puts
  portal UI out of scope; the one delete checkbox in Task 4 is the minimum needed
  for the capture path to exist at all.
- **Federal DNC re-suppression before dialing.** `step03_litigators` deliberately
  retains federal DNC numbers for the approved mail program and persists
  `dnc_result_code` onto surviving rows so a dialer can suppress without
  re-scrubbing. Whether the dialer actually reads that column is a question for
  jane — it is the same epic, and it is bigger than this ticket.
