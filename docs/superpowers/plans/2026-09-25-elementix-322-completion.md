# EXSTNGIMPL-322 Investor Search Completion — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Finish EXSTNGIMPL-322 offline — gate Investor Search to admin/manager, let a rep promote a captured investor into a real client record, and give that client an investor record page showing which entity can take a DSCR note.

**Architecture:** Capture stays in `elementix_prospects`. A new single-click promotion writes one `users` row with no `financial_status`, which is how "unenriched" is enforced structurally. A new pure module ranks linked entities into a vesting verdict. A new page renders the vendor portfolio plus that verdict. Nothing invents a number the feed does not contain.

**Tech Stack:** Django 5.1, Postgres, Bootstrap 4.5, Django test runner (`manage.py test`). No new dependencies.

**Worktree:** `C:\Users\mamma\isa-322-investor` — branch `feat/EXSTNGIMPL-322-investor-completion`, cut from `origin/main`.

**Spec:** `docs/superpowers/specs/2026-09-25-elementix-322-completion-design.md`

---

## Before you start

Run every command from the worktree root:

```bash
cd C:/Users/mamma/isa-322-investor
```

Use the venv from the main checkout — this worktree has none:

```bash
C:/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test <module> -v 2
```

Referred to below as `PY`. Set it once per shell:

```bash
PY="C:/Users/mamma/internal_sales_app/.venv/Scripts/python.exe"
```

**Never** pass `--settings=sales_app.local_settings` to a test command. That module reads `DB_NAME` from `.env`, which is the production RDS.

### Known-failing baseline

6 tests fail on a clean checkout of this branch, unrelated to this work. Capture the baseline before Task 1 so you can tell your breakage from theirs:

```bash
$PY manage.py test sales_app 2>&1 | tail -20 > /tmp/baseline.txt
```

### Test database gotcha

`isa_test_db` on **127.0.0.1:5433** is kept between runs (`keepdb=True`). If a test errors with `column ... does not exist` or `relation "elementix_prospects" already exists`, the shared DB is stale. Fix:

```bash
PGPASSWORD='<test-db-password>' psql -h 127.0.0.1 -p 5433 -U postgres -d isa_test_db \
  -c 'DROP TABLE IF EXISTS elementix_prospects;' \
  -c "DELETE FROM django_migrations WHERE app='sales_app' AND name LIKE '%elementix%';"
```

Never run `manage.py migrate` against that shared database.

---

## File Structure

| File | Responsibility | Action |
|---|---|---|
| `auth_app/models.py` | declares `can_access_investor_search` on `InternalUser` | modify |
| `auth_app/migrations/0008_internaluser_investor_search_permission.py` | options-only migration, no schema change | create |
| `sales_app/views.py` | four gated views + the promote view + the record page view | modify |
| `sales_app/urls.py` | two new routes | modify |
| `sales_app/models.py` | three promotion columns on `ElementixProspect` | modify |
| `sales_app/migrations/0043_elementix_prospect_promotion.py` | adds those three columns | create |
| `sales_app/utils/elementix/vesting.py` | entity → vesting verdict. Pure, no I/O | create |
| `templates/elementix_client_record.html` | the investor record page | create |
| `templates/elementix_prospects.html` | Promote button + promoted state | modify |
| `templates/user_list.html` | `Investor feed` flag, `—` address, `Unlock required` phone | modify |
| `sales_app/tests/test_elementix_permissions.py` | the gate | create |
| `sales_app/tests/test_elementix_vesting.py` | the verdict, incl. boundaries | create |
| `sales_app/tests/test_elementix_promotion.py` | promotion, idempotency, unenriched state | create |
| `.github/workflows/ci-cd.yml` | register the three new test modules | modify |

---

### Task 1: Declare the permission on `InternalUser`

**Files:**
- Modify: `auth_app/models.py:11-17`
- Create: `auth_app/migrations/0008_internaluser_investor_search_permission.py`
- Test: `sales_app/tests/test_elementix_permissions.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_elementix_permissions.py`:

```python
"""Investor Search is admin/manager only, enforced server-side.

The permission is declared on InternalUser (auth_app), NOT on a sales_app
model. Verified against prod 2026-09-25: auth_permission exists in the
`django-internal-users` database and does NOT exist in `goodloan`. sales_app
migrates against `default` (goodloan), so create_permissions would have
nowhere to write the row and the permission would never exist in production.

Under TESTING both aliases point at one database with routers disabled, so a
sales_app permission passes this entire suite and fails only in prod -- the
same shape as the cross-database ForeignKey in migration 0027. This test
asserts the app_label precisely so that mistake cannot be reintroduced.
"""

from django.contrib.auth.models import Permission
from django.test import TestCase


class InvestorSearchPermissionTests(TestCase):
    databases = ["default", "for_auth"]

    def test_the_permission_exists(self):
        self.assertTrue(
            Permission.objects.filter(
                codename="can_access_investor_search"
            ).exists()
        )

    def test_it_is_declared_on_auth_app_not_sales_app(self):
        perm = Permission.objects.get(codename="can_access_investor_search")
        self.assertEqual(perm.content_type.app_label, "auth_app")
```

- [ ] **Step 2: Run it and watch it fail**

```bash
$PY manage.py test sales_app.tests.test_elementix_permissions -v 2
```

Expected: FAIL — `Permission matching query does not exist` on the second test, and the first asserts False.

- [ ] **Step 3: Add the permission**

In `auth_app/models.py`, extend the existing `permissions` tuple on `InternalUser.Meta`:

```python
    class Meta:
        db_table = "internal_user"
        app_label = "auth_app"
        permissions = (
            ("can_access_bulk_pdf_generation", "Can access bulk PDF generation interface"),
            ("can_delete_client", "Can delete client records from the user detail page"),
            # Investor Search (EXSTNGIMPL-322 AC 1). Declared HERE and not on
            # ElementixProspect because auth_permission lives only in the
            # `django-internal-users` database; sales_app migrates against
            # `goodloan`, where that table does not exist.
            ("can_access_investor_search", "Can use Investor Search and see captured investors"),
        )
```

- [ ] **Step 4: Generate the migration**

```bash
$PY manage.py makemigrations auth_app --name investor_search_permission
```

Expected: creates `auth_app/migrations/0008_investor_search_permission.py` containing a single `AlterModelOptions`. Open it and confirm there is **no** `AddField`, `CreateModel` or `AlterField` — this must not change schema.

- [ ] **Step 5: Run the test and watch it pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_permissions -v 2
```

Expected: PASS, 2 tests.

- [ ] **Step 6: Commit**

```bash
git add auth_app/models.py auth_app/migrations/0008_investor_search_permission.py sales_app/tests/test_elementix_permissions.py
git commit -m "feat(322): declare can_access_investor_search on InternalUser

Declared on auth_app rather than ElementixProspect: auth_permission exists
only in django-internal-users, and sales_app migrates against goodloan, so
create_permissions would have nowhere to write the row. Options-only
migration, no schema change."
```

---

### Task 2: Gate the four Elementix views

**Files:**
- Modify: `sales_app/views.py` — the four view decorators
- Test: `sales_app/tests/test_elementix_permissions.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_permissions.py`:

```python
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice


# settings.py sets SECURE_SSL_REDIRECT unconditionally, so SecurityMiddleware
# 301s every test-client request before the view runs.
@override_settings(SECURE_SSL_REDIRECT=False)
class InvestorSearchGateTests(TestCase):
    databases = ["default", "for_auth"]

    # AC 1 requires the check in the query/render, not just hidden nav. Each
    # URL is asserted directly, so hiding a link can never satisfy this.
    GATED_URLS = (
        ("elementix_search", ()),
        ("elementix_prospects", ()),
        ("elementix_person", ("f1a2b3c4-0000-4000-8000-000000000001",)),
    )

    def _login(self, username):
        user = get_user_model().objects.create_user(
            username=username, password="Str0ngPass!234"
        )
        self.client.force_login(user)
        device = TOTPDevice.objects.create(user=user, name="default", confirmed=True)
        patch = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        patch.start()
        self.addCleanup(patch.stop)
        return user

    def setUp(self):
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

    def test_a_logged_in_rep_without_the_permission_is_refused(self):
        self._login("rep")
        for name, args in self.GATED_URLS:
            with self.subTest(url=name):
                response = self.client.get(reverse(name, args=args))
                self.assertEqual(response.status_code, 403)

    def test_a_manager_with_the_permission_is_let_through(self):
        manager = self._login("manager")
        manager.user_permissions.add(
            Permission.objects.get(codename="can_access_investor_search")
        )
        # Permission caching is per-instance; re-fetch so has_perm re-reads.
        self.client.force_login(get_user_model().objects.get(pk=manager.pk))
        response = self.client.get(reverse("elementix_prospects"))
        self.assertEqual(response.status_code, 200)

    def test_the_capture_post_is_gated_too(self):
        self._login("rep")
        response = self.client.post(
            reverse(
                "elementix_create_prospect",
                args=("f1a2b3c4-0000-4000-8000-000000000001",),
            )
        )
        self.assertEqual(response.status_code, 403)
```

- [ ] **Step 2: Run them and watch them fail**

```bash
$PY manage.py test sales_app.tests.test_elementix_permissions.InvestorSearchGateTests -v 2
```

Expected: FAIL — pages return 200 (or 404 for the person id) instead of 403, because only `@login_required` is applied.

- [ ] **Step 3: Add the decorator to all four views**

In `sales_app/views.py`, add the import alongside the existing auth decorator imports:

```python
from django.contrib.auth.decorators import permission_required
```

Then add the decorator under `@login_required` on each of the four views — `elementix_search_view`, `elementix_person_view`, `elementix_prospects_view`, `elementix_create_prospect`:

```python
@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
def elementix_search_view(request):
```

`raise_exception=True` returns 403 rather than bouncing to the login page — a logged-in rep who lacks the permission is not helped by being asked to log in again.

- [ ] **Step 4: Run the tests and watch them pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_permissions -v 2
```

Expected: PASS, 5 tests.

- [ ] **Step 5: Confirm the existing view tests still pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_views sales_app.tests.test_elementix_prospect_list -v 2
```

Expected: `test_elementix_views` PASSES. `test_elementix_prospect_list` will now FAIL — its `rep` user has no permission. That is a real consequence, fixed in the next step.

- [ ] **Step 6: Grant the permission in the existing prospect-list test**

In `sales_app/tests/test_elementix_prospect_list.py`, inside `setUp` immediately after `self.staff` is created:

```python
        from django.contrib.auth.models import Permission

        self.staff.user_permissions.add(
            Permission.objects.get(codename="can_access_investor_search")
        )
        self.staff = get_user_model().objects.get(pk=self.staff.pk)
        self.client.force_login(self.staff)
```

- [ ] **Step 7: Run both suites**

```bash
$PY manage.py test sales_app.tests.test_elementix_permissions sales_app.tests.test_elementix_prospect_list -v 2
```

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_elementix_permissions.py sales_app/tests/test_elementix_prospect_list.py
git commit -m "feat(322): gate all four Elementix views on the new permission

AC 1 -- checked in the view, so hiding the nav link cannot satisfy it.
raise_exception=True so a logged-in rep gets 403 rather than a login bounce."
```

---

### Task 3: `vesting.py` — which entity can take the note

**Files:**
- Create: `sales_app/utils/elementix/vesting.py`
- Test: `sales_app/tests/test_elementix_vesting.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_elementix_vesting.py`:

```python
"""Vesting verdicts. Pure function, no database, no vendor call.

Operates on entities already through mapping.normalize_entity, so the input
is the provenance chip list -- not raw vendor keys. SimpleTestCase because
nothing here touches a database.
"""

from django.test import SimpleTestCase

from sales_app.utils.elementix import vesting


def entity(name="ACME LLC", mortgages=0, signatures=None, sos=False):
    """Build a normalized entity the way mapping.normalize_entity emits one."""
    provenance = []
    if signatures is not None:
        provenance.append(
            {
                "kind": "signature",
                "label": f"Signature x{signatures}",
                "count": signatures,
                "strength": 3,
            }
        )
    if sos:
        provenance.append(
            {"kind": "sos", "label": "SOS Officer", "count": None, "strength": 2}
        )
    return {
        "id": name.lower().replace(" ", "-"),
        "name": name,
        "state": "MD",
        "entity_type": "LLC",
        "region": None,
        "latest_transaction": "2026-02-01",
        "mortgage_count": mortgages,
        "is_principal": False,
        "provenance": provenance,
    }


class VestingVerdictTests(SimpleTestCase):
    def test_signatures_and_sos_can_evidence(self):
        self.assertEqual(
            vesting.vesting_verdict(entity(signatures=140, sos=True)),
            vesting.CAN_EVIDENCE,
        )

    def test_signatures_without_sos_is_signature_only(self):
        self.assertEqual(
            vesting.vesting_verdict(entity(signatures=140)),
            vesting.SIGNATURE_ONLY,
        )

    def test_exactly_at_the_floor_still_counts(self):
        # Boundary: the rule is >= 100, not > 100.
        self.assertEqual(
            vesting.vesting_verdict(entity(signatures=100)),
            vesting.SIGNATURE_ONLY,
        )

    def test_one_below_the_floor_is_too_weak(self):
        self.assertEqual(
            vesting.vesting_verdict(entity(signatures=99, sos=True)),
            vesting.TOO_WEAK,
        )

    def test_sos_alone_is_not_enough(self):
        # An SOS officer record without recorded signatures does not evidence
        # signing authority over the instruments themselves.
        self.assertEqual(
            vesting.vesting_verdict(entity(sos=True)), vesting.TOO_WEAK
        )

    def test_no_provenance_at_all_is_too_weak(self):
        self.assertEqual(vesting.vesting_verdict(entity()), vesting.TOO_WEAK)


class VestingCandidateTests(SimpleTestCase):
    def test_ranked_by_mortgage_count_descending(self):
        entities = [
            entity("SMALL LLC", mortgages=2),
            entity("BIG LLC", mortgages=19),
            entity("MID LLC", mortgages=7),
        ]
        candidates, _ = vesting.vesting_candidates(entities)
        self.assertEqual(
            [c["name"] for c in candidates], ["BIG LLC", "MID LLC", "SMALL LLC"]
        )

    def test_each_candidate_carries_its_verdict(self):
        candidates, _ = vesting.vesting_candidates(
            [entity("ACME LLC", mortgages=3, signatures=120, sos=True)]
        )
        self.assertEqual(candidates[0]["vesting_verdict"], vesting.CAN_EVIDENCE)

    def test_the_remainder_is_reported_not_dropped(self):
        # "Top 6 of 13" -- a silently truncated list reads as the whole list.
        entities = [entity(f"E{i} LLC", mortgages=i) for i in range(13)]
        candidates, remainder = vesting.vesting_candidates(entities, limit=6)
        self.assertEqual(len(candidates), 6)
        self.assertEqual(remainder, 7)

    def test_no_entities_yields_nothing_and_no_remainder(self):
        self.assertEqual(vesting.vesting_candidates([]), ([], 0))
        self.assertEqual(vesting.vesting_candidates(None), ([], 0))

    def test_the_input_list_is_not_mutated(self):
        entities = [entity("ACME LLC", mortgages=3, signatures=120)]
        vesting.vesting_candidates(entities)
        self.assertNotIn("vesting_verdict", entities[0])
```

- [ ] **Step 2: Run it and watch it fail**

```bash
$PY manage.py test sales_app.tests.test_elementix_vesting -v 2
```

Expected: FAIL — `ModuleNotFoundError: No module named 'sales_app.utils.elementix.vesting'`.

- [ ] **Step 3: Write the module**

Create `sales_app/utils/elementix/vesting.py`:

```python
"""Which linked entity can a DSCR note actually be written to?

A business-purpose note is written to an entity, so the first underwriting
question is not which company is biggest but which one this person can
evidence authority over. The vendor's own signal is the recorded signature
count -- how many instruments carry this person's signature for that entity
-- and Secretary-of-State officer status is the corroborating record.

Input is an entity already through mapping.normalize_entity, so the
provenance chips are the contract. Pure: no I/O, no vendor call, no credit.
"""

# 100 recorded signatures. Below this the link is an unexplained edge rather
# than evidence of signing authority. CALIBRATION: confirm with George before
# this drives anything but display.
SIGNATURE_FLOOR = 100

CAN_EVIDENCE = "Can evidence"
SIGNATURE_ONLY = "Signature only"
TOO_WEAK = "Too weak to vest"

DEFAULT_LIMIT = 6


def _signature_count(entity: dict) -> int:
    for chip in entity.get("provenance") or []:
        if chip.get("kind") == "signature":
            return chip.get("count") or 0
    return 0


def _has_sos_officer(entity: dict) -> bool:
    return any(
        chip.get("kind") == "sos" for chip in entity.get("provenance") or []
    )


def vesting_verdict(entity: dict) -> str:
    """One entity's verdict.

    SOS officer status alone does not qualify: being listed as an officer is
    not evidence of having signed the instruments the note would sit beside.
    """
    if _signature_count(entity) >= SIGNATURE_FLOOR:
        return CAN_EVIDENCE if _has_sos_officer(entity) else SIGNATURE_ONLY
    return TOO_WEAK


def vesting_candidates(
    entities, limit: int = DEFAULT_LIMIT
) -> tuple[list[dict], int]:
    """Top `limit` entities by mortgage count, each with its verdict.

    Returns (candidates, remainder). The remainder is returned rather than
    discarded so the page can say "Top 6 of 13" -- a silently truncated list
    reads as the whole list, which is the failure this feature exists to
    avoid.

    Copies each entity rather than mutating it: the same normalized list is
    also rendered by the person page, and a verdict appearing there depending
    on whether this ran first is exactly the kind of order-dependent bug that
    is invisible in a test.
    """
    ranked = sorted(
        entities or [], key=lambda e: (e.get("mortgage_count") or 0), reverse=True
    )
    chosen = ranked[:limit]
    candidates = [
        {**e, "vesting_verdict": vesting_verdict(e)} for e in chosen
    ]
    return candidates, max(0, len(ranked) - len(chosen))
```

- [ ] **Step 4: Run the tests and watch them pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_vesting -v 2
```

Expected: PASS, 11 tests.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/elementix/vesting.py sales_app/tests/test_elementix_vesting.py
git commit -m "feat(322): vesting verdict for linked entities

A DSCR note is written to an entity, so rank by evidence of signing
authority (recorded signature count + SOS officer), not by entity size.
Pure function; returns the remainder so the page can say 'Top 6 of 13'."
```

---

### Task 4: Fix `users.zip_code` on production — GATED

> **STOP. Do not run any part of this task without Zaur saying so in this session.**
> This is DDL against the core table of the production database. It is listed as
> a task because promotion cannot be enabled until it is done, not because it is
> routine.

**Why:** `users.zip_code` is `NOT NULL DEFAULT nextval('users_zip_code_seq')`. An investor from the feed has no address, so promotion would either violate the constraint or have Postgres stamp a sequence integer as that person's ZIP. `users_zip_code_seq.last_value` is already **9**, and prod row `283262` ("Test Client") carries `zip_code = 2` — this has fired before. `isa_test_db` has the column nullable, so no test can catch it.

- [ ] **Step 1: Get explicit go-ahead**

Ask Zaur directly. Do not infer approval from this plan being approved.

- [ ] **Step 2: Snapshot the database and wait for it**

```bash
C:/Users/mamma/internal_sales_app/.venv/Scripts/python.exe - <<'EOF'
import boto3, time
rds = boto3.client("rds", region_name="us-east-1")
sid = "goodloan-db-prod-1-pre-zipfix-20260925"
rds.create_db_snapshot(DBSnapshotIdentifier=sid, DBInstanceIdentifier="goodloan-db-prod-1")
rds.get_waiter("db_snapshot_available").wait(DBSnapshotIdentifier=sid)
print("snapshot available:", sid)
EOF
```

Use boto3, not the AWS CLI — the CLI is broken on this machine.

Expected: `snapshot available: goodloan-db-prod-1-pre-zipfix-20260925`. **Do not proceed until this prints.**

- [ ] **Step 3: Record the before-state**

```bash
export PGPASSWORD="$(grep -E '^DB_PASSWORD=' /c/Users/mamma/internal_sales_app/.env | cut -d= -f2-)"
psql -h "$PROD_DB_HOST" -U postgres -d goodloan -p 5432 -c \
  "SELECT is_nullable, column_default FROM information_schema.columns
    WHERE table_name='users' AND column_name='zip_code';"
```

Expected: `NO | nextval('users_zip_code_seq'::regclass)`

- [ ] **Step 4: Apply the DDL**

Note there is no `PGOPTIONS` read-only guard here — this is the one intentionally writing command in this plan.

```bash
export PGPASSWORD="$(grep -E '^DB_PASSWORD=' /c/Users/mamma/internal_sales_app/.env | cut -d= -f2-)"
psql -h "$PROD_DB_HOST" -U postgres -d goodloan -p 5432 -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
ALTER TABLE users ALTER COLUMN zip_code DROP DEFAULT;
ALTER TABLE users ALTER COLUMN zip_code DROP NOT NULL;
COMMIT;
SQL
```

- [ ] **Step 5: Verify, and confirm no row changed**

```bash
psql -h "$PROD_DB_HOST" -U postgres -d goodloan -p 5432 -c \
  "SELECT is_nullable, coalesce(column_default,'(none)') FROM information_schema.columns
     WHERE table_name='users' AND column_name='zip_code';" -c \
  "SELECT count(*) AS total, count(zip_code) AS with_zip FROM users;"
```

Expected: `YES | (none)`, and `total = with_zip = 225471` — the DDL changes the constraint, never the data.

- [ ] **Step 6: Record it**

No commit — this is a database change, not a code change. Note the snapshot id and timestamp in the ticket.

---

### Task 5: Promotion columns on `ElementixProspect`

**Files:**
- Modify: `sales_app/models.py` — `ElementixProspect`
- Create: `sales_app/migrations/0043_elementix_prospect_promotion.py`
- Test: `sales_app/tests/test_elementix_promotion.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_elementix_promotion.py`:

```python
"""Promotion turns a captured investor into a real client record.

`promoted_by` is a username STRING, not a ForeignKey. internal_user lives in
the `django-internal-users` database and elementix_prospects lives in
`goodloan`; Postgres cannot enforce a foreign key across two databases, so a
FK here renders REFERENCES internal_user (...) and fails at migrate time
against prod with `relation "internal_user" does not exist`. Under TESTING
both aliases point at one database with no routers, so a FK passes this whole
suite and breaks only in production -- which is exactly what happened to
migration 0027 on 2026-08-20.
"""

from django.db import models
from django.test import TestCase

from sales_app.models import ElementixProspect


class PromotionColumnTests(TestCase):
    databases = ["default", "for_auth"]

    def test_the_three_promotion_columns_exist(self):
        names = {f.name for f in ElementixProspect._meta.get_fields()}
        self.assertIn("promoted_user_id", names)
        self.assertIn("promoted_at", names)
        self.assertIn("promoted_by", names)

    def test_promoted_by_is_a_plain_char_field_not_a_relation(self):
        field = ElementixProspect._meta.get_field("promoted_by")
        self.assertIsInstance(field, models.CharField)
        self.assertFalse(field.is_relation)

    def test_a_fresh_capture_is_not_promoted(self):
        prospect = ElementixProspect.objects.create(
            elementix_person_id="elx-unpromoted",
            name="GEORGE KARTOZIA",
            state="MD",
            created_by="rep",
        )
        self.assertIsNone(prospect.promoted_user_id)
        self.assertIsNone(prospect.promoted_at)
        self.assertEqual(prospect.promoted_by, "")
```

- [ ] **Step 2: Run it and watch it fail**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion -v 2
```

Expected: FAIL — `FieldDoesNotExist: ElementixProspect has no field named 'promoted_user_id'`.

- [ ] **Step 3: Add the fields**

In `sales_app/models.py`, add to `ElementixProspect` immediately after `created_at`:

```python
    promoted_user_id = models.IntegerField(
        blank=True,
        null=True,
        unique=True,
        help_text=(
            "users.user_id created by promotion. Also the idempotency key: "
            "a non-null value means this investor is already a client."
        ),
    )
    promoted_at = models.DateTimeField(blank=True, null=True)
    promoted_by = models.CharField(
        max_length=254,
        blank=True,
        default="",
        help_text=(
            "Username of the rep who promoted this investor. A STRING, not a "
            "ForeignKey -- internal_user lives in a different database, so a "
            "FK cannot be enforced and fails at migrate time against prod."
        ),
    )
```

`promoted_user_id` is a plain `IntegerField`, not a `ForeignKey` to `Users`. `users` is `managed=False` and owned by the calculations pipeline; a real FK would add a constraint Django does not manage there.

- [ ] **Step 4: Generate the migration**

```bash
$PY manage.py makemigrations sales_app --name elementix_prospect_promotion
```

Expected: creates `sales_app/migrations/0043_elementix_prospect_promotion.py` with three `AddField` operations, depending on `0042_financial_status_home_value_source`.

- [ ] **Step 5: Confirm the number and the single leaf**

```bash
$PY manage.py showmigrations sales_app | tail -5
```

Expected: `0043_elementix_prospect_promotion` listed last. If makemigrations produced a different number, `0042` was not the leaf — stop and re-check before going further; a second leaf breaks `migrate` and `showmigrations` outright.

- [ ] **Step 6: Run the tests and the cross-database guard**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion sales_app.tests.test_db_router -v 2
```

Expected: PASS. `NoCrossDatabaseRelationTests` must stay green — it is what catches a `promoted_by` FK.

- [ ] **Step 7: Commit**

```bash
git add sales_app/models.py sales_app/migrations/0043_elementix_prospect_promotion.py sales_app/tests/test_elementix_promotion.py
git commit -m "feat(322): promotion columns on ElementixProspect

promoted_by is a username string, not a FK -- internal_user is in another
database. promoted_user_id is a plain IntegerField because users is
managed=False and owned by the pipeline."
```

---

### Task 6: The promote view

**Files:**
- Modify: `sales_app/views.py`
- Modify: `sales_app/urls.py:163`
- Modify: `templates/elementix_prospects.html:78-99`
- Test: `sales_app/tests/test_elementix_promotion.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_promotion.py`:

```python
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, Users


class PromoteSetUpMixin:
    """Shared login + prospect setup.

    A MIXIN, not a base TestCase. Subclassing a concrete TestCase re-runs
    every one of its tests in each subclass, which silently triples the
    promotion tests and makes the counts in this plan meaningless.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = get_user_model().objects.create_user(
            username="manager", password="Str0ngPass!234"
        )
        self.staff.user_permissions.add(
            Permission.objects.get(codename="can_access_investor_search")
        )
        self.staff = get_user_model().objects.get(pk=self.staff.pk)
        self.client.force_login(self.staff)
        device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        otp = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp.start()
        self.addCleanup(otp.stop)

        self.prospect = ElementixProspect.objects.create(
            elementix_person_id="elx-george",
            name="GEORGE KARTOZIA",
            state="MD",
            created_by="manager",
        )

    def _promote(self, prospect=None):
        target = prospect or self.prospect
        return self.client.post(
            reverse("elementix_promote_prospect", args=(target.pk,))
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class PromoteViewTests(PromoteSetUpMixin, TestCase):
    def test_promotion_creates_one_users_row(self):
        self._promote()
        self.prospect.refresh_from_db()
        self.assertIsNotNone(self.prospect.promoted_user_id)
        client = Users.objects.get(user_id=self.prospect.promoted_user_id)
        self.assertEqual(client.first_name, "GEORGE")
        self.assertEqual(client.last_name, "KARTOZIA")
        self.assertEqual(client.state, "MD")

    def test_the_promoted_client_carries_no_invented_data(self):
        # AC 8: created but not enriched. The feed has no residence and no
        # credit picture, so these stay empty rather than being guessed.
        self._promote()
        self.prospect.refresh_from_db()
        client = Users.objects.get(user_id=self.prospect.promoted_user_id)
        self.assertIn(client.address, (None, ""))
        self.assertIn(client.city, (None, ""))
        self.assertIn(client.phone_number, (None, ""))
        self.assertIn(client.email, (None, ""))
        self.assertIsNone(client.fico)
        self.assertIsNone(client.zip_code)

    def test_no_financial_status_row_is_written(self):
        # This is what makes "unenriched" structural rather than a convention:
        # there are no balances to invent because the row that would hold them
        # does not exist.
        self._promote()
        self.prospect.refresh_from_db()
        self.assertFalse(
            FinancialStatus.objects.filter(
                user_id=self.prospect.promoted_user_id
            ).exists()
        )

    def test_promotion_is_idempotent(self):
        self._promote()
        self.prospect.refresh_from_db()
        first = self.prospect.promoted_user_id
        self._promote()
        self.prospect.refresh_from_db()
        self.assertEqual(self.prospect.promoted_user_id, first)
        self.assertEqual(Users.objects.filter(user_id=first).count(), 1)

    def test_it_records_who_promoted_and_when(self):
        self._promote()
        self.prospect.refresh_from_db()
        self.assertEqual(self.prospect.promoted_by, "manager")
        self.assertIsNotNone(self.prospect.promoted_at)

    def test_get_is_refused(self):
        response = self.client.get(
            reverse("elementix_promote_prospect", args=(self.prospect.pk,))
        )
        self.assertEqual(response.status_code, 405)

    def test_a_rep_without_the_permission_cannot_promote(self):
        rep = get_user_model().objects.create_user(
            username="rep2", password="Str0ngPass!234"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="d", confirmed=True)
        with mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        ):
            response = self._promote()
        self.assertEqual(response.status_code, 403)
        self.prospect.refresh_from_db()
        self.assertIsNone(self.prospect.promoted_user_id)
```

- [ ] **Step 2: Run them and watch them fail**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion.PromoteViewTests -v 2
```

Expected: FAIL — `NoReverseMatch: Reverse for 'elementix_promote_prospect' not found`.

- [ ] **Step 3: Write the name splitter and the view**

In `sales_app/views.py`, next to `_elementix_money`:

```python
def _split_vendor_name(full_name: str) -> tuple[str, str]:
    """Vendor names arrive as one upper-case string: "GEORGE KARTOZIA".

    users.first_name and users.last_name are both NOT NULL, so both need a
    value. A single-token name puts the token in last_name -- a surname is
    the field a rep searches on, and "(unknown)" is preferable to silently
    filing someone under a blank surname.
    """
    parts = (full_name or "").split()
    if not parts:
        return "(unknown)", "(unknown)"
    if len(parts) == 1:
        return "(unknown)", parts[0][:50]
    return parts[0][:50], " ".join(parts[1:])[:50]
```

Then the view, after `elementix_create_prospect`:

```python
@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
@require_http_methods(["POST"])
def elementix_promote_prospect(request, prospect_id):
    """Turn a captured investor into a real client record. Single click.

    Writes exactly one `users` row and NO `financial_status` row. That
    absence is the point: AC 8 requires a client created from a public record
    to read as unenriched, and the cleanest way to guarantee no invented FICO
    or balances is to not create the row that would hold them.

    zip_code is left NULL. This is only possible because the NOT NULL and the
    nextval() default were dropped from users.zip_code on 2026-09-25; before
    that, an insert without a ZIP had Postgres stamp a sequence integer as
    the person's ZIP (prod row 283262 carries zip_code = 2 from exactly
    that). isa_test_db has the column nullable, so no test guards this --
    only the migration note does.

    Idempotent on promoted_user_id: a rep who double-clicks is not making a
    mistake worth an error page.
    """
    prospect = get_object_or_404(ElementixProspect, pk=prospect_id)

    if prospect.promoted_user_id:
        messages.info(
            request, f"{prospect.name} is already on the client list."
        )
        return redirect("elementix_prospects")

    first_name, last_name = _split_vendor_name(prospect.name)

    with transaction.atomic():
        client = Users.objects.create(
            first_name=first_name,
            last_name=last_name,
            state=(prospect.state or None),
            # Everything below is absent from the feed. The vendor carries
            # the properties this investor LENT against, never a residence,
            # and contact sits behind the metered unlock.
            address=None,
            city=None,
            zip_code=None,
            phone_number=None,
            email=None,
            birth_date=None,
            fico=None,
        )
        prospect.promoted_user_id = client.user_id
        prospect.promoted_at = timezone.now()
        prospect.promoted_by = request.user.get_username()
        prospect.save(
            update_fields=["promoted_user_id", "promoted_at", "promoted_by"]
        )

    messages.success(
        request,
        f"{prospect.name} added \u2014 public record only, no soft pull run.",
    )
    return redirect("elementix_prospects")
```

Confirm `transaction`, `timezone`, `get_object_or_404` and `Users` are already imported in `views.py`; add any that are missing.

- [ ] **Step 4: Add the route**

In `sales_app/urls.py`, after the `elementix_create_prospect` path:

```python
    path(
        "elementix/captured/<int:prospect_id>/promote/",
        views.elementix_promote_prospect,
        name="elementix_promote_prospect",
    ),
```

- [ ] **Step 5: Run the tests and watch them pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion -v 2
```

Expected: PASS, 10 tests.

- [ ] **Step 6: Do NOT touch the template yet**

The Promote button belongs in `templates/elementix_prospects.html`, but the
"already promoted" branch links to `elementix_client_record`, which does not
exist until Task 7. Adding it now would raise `NoReverseMatch` the moment that
template renders — breaking `test_elementix_prospect_list`, which does render
it. The button is added in Task 7 Step 6, once the route exists.

- [ ] **Step 7: Commit**

```bash
git add sales_app/views.py sales_app/urls.py sales_app/tests/test_elementix_promotion.py
git commit -m "feat(322): single-click promotion into the client list

Writes one users row and deliberately no financial_status -- that absence is
what makes AC 8's 'unenriched' structural rather than a convention.
zip_code NULL depends on the 2026-09-25 DDL fix."
```

---

### Task 7: The investor record page

**Files:**
- Create: `templates/elementix_client_record.html`
- Modify: `sales_app/views.py`, `sales_app/urls.py`
- Test: `sales_app/tests/test_elementix_promotion.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_promotion.py`:

```python
from sales_app.utils.elementix.errors import ElementixError


@override_settings(SECURE_SSL_REDIRECT=False)
class InvestorRecordPageTests(PromoteSetUpMixin, TestCase):
    def test_the_page_states_what_the_feed_cannot_provide(self):
        self._promote()
        self.prospect.refresh_from_db()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail",
            return_value={
                "person": {"name": "GEORGE KARTOZIA"},
                "entities": [],
                "loans": [],
                "properties": [],
                "distress": [],
                "source": "live",
                "notice": None,
            },
        ):
            response = self.client.get(
                reverse(
                    "elementix_client_record",
                    args=(self.prospect.promoted_user_id,),
                )
            )
        self.assertEqual(response.status_code, 200)
        # The honest header: no DSCR ratio is derivable from this feed.
        self.assertContains(response, "Form 1007")

    def test_a_dead_vendor_renders_a_message_not_a_500(self):
        # This is the state it will actually ship in -- the subscription has
        # been 403 since 2026-08-21 -- so it is the one path worth proving.
        self._promote()
        self.prospect.refresh_from_db()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail",
            side_effect=ElementixError("Active subscription required."),
        ):
            response = self.client.get(
                reverse(
                    "elementix_client_record",
                    args=(self.prospect.promoted_user_id,),
                )
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Active subscription required.")

    def test_a_client_with_no_linked_prospect_is_404(self):
        orphan = Users.objects.create(first_name="JANE", last_name="DOE")
        response = self.client.get(
            reverse("elementix_client_record", args=(orphan.user_id,))
        )
        self.assertEqual(response.status_code, 404)
```

- [ ] **Step 2: Run them and watch them fail**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion.InvestorRecordPageTests -v 2
```

Expected: FAIL — `NoReverseMatch: Reverse for 'elementix_client_record' not found`.

- [ ] **Step 3: Write the view**

In `sales_app/views.py`, after `elementix_promote_prospect`:

```python
@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
def elementix_client_record(request, user_id):
    """The vendor's public record for a client promoted from the feed.

    A separate page rather than a section of user_detail.html, which has no
    tab structure and is already one of the largest templates in the repo.

    Deliberately shows NO DSCR ratio, no max-loan figure and no eligibility
    verdict. The feed carries no interest rate, therefore no payment,
    therefore no ratio -- and the prototype this was specced from generates
    those numbers from a hash of the person's name and hides them entirely
    before a soft pull. What is real is the recorded portfolio and which
    entity could take the note.

    Data is fetched live rather than snapshotted: the ticket's compliance
    section says "Nothing is stored on our side", and elementix_prospects
    holds only the capture-time summary. While the subscription is dead this
    renders the in-page ElementixError message, not a 500.
    """
    prospect = get_object_or_404(ElementixProspect, promoted_user_id=user_id)
    client = get_object_or_404(Users, user_id=user_id)

    context = {
        "client": client,
        "prospect": prospect,
        "error": None,
        "candidates": [],
        "candidates_remainder": 0,
        "loans": [],
        "properties": [],
        "distress": [],
    }

    try:
        result = elementix_source.person_detail(prospect.elementix_person_id)
    except ElementixError as exc:
        context["error"] = str(exc)
        return render(request, "elementix_client_record.html", context)

    if result is None:
        return render(request, "elementix_client_record.html", context)

    candidates, remainder = elementix_vesting.vesting_candidates(
        result.get("entities")
    )
    context.update(
        {
            "candidates": candidates,
            "candidates_remainder": remainder,
            "loans": sorted(
                result.get("loans") or [],
                key=lambda l: str(l.get("date") or ""),
                reverse=True,
            ),
            "properties": result.get("properties") or [],
            "distress": result.get("distress") or [],
            "source": result.get("source"),
        }
    )
    return render(request, "elementix_client_record.html", context)
```

Add the import beside the other elementix imports:

```python
from .utils.elementix import vesting as elementix_vesting
```

- [ ] **Step 4: Add the route**

In `sales_app/urls.py`, after the promote path:

```python
    path(
        "elementix/client/<int:user_id>/",
        views.elementix_client_record,
        name="elementix_client_record",
    ),
```

- [ ] **Step 5: Write the template**

Create `templates/elementix_client_record.html`. The repo has no base template — every page repeats its own head and navbar — so copy the head/navbar block from `templates/elementix_prospects.html:1-30` verbatim, change the `<title>` to `{{ client.first_name }} {{ client.last_name }} — public record`, then use this body:

```html
        <div class="container-fluid elx-wrap">
            <h1 class="elx-name">{{ client.first_name }} {{ client.last_name }}</h1>
            <p class="elx-sub">
                {{ prospect.state|default:"&mdash;" }} &middot;
                captured {{ prospect.created_at|date:"M j, Y" }} by {{ prospect.created_by }}
                &middot; public record only, no soft pull run
            </p>

            {% if error %}
                <div class="alert alert-warning">{{ error }}</div>
            {% endif %}

            {% comment %}
            The standing honesty line. A DSCR file needs value, rent and a
            ratio per door; this feed carries none of the three and never
            will. Stating it is the difference between a pre-qualification
            sheet and a priced file.
            {% endcomment %}
            <div class="ds-card-head">
                The lien and the property are public record. Where a DSCR file carries
                <b>value, rent and a ratio</b> per door, this feed carries none of the
                three &mdash; they arrive with the appraisal and the Form 1007.
            </div>

            <h2>Vesting candidates</h2>
            <p class="elx-sub">
                A DSCR note is written to an entity, so the question is which of these
                could go on one. Size is not the answer &mdash; the <b>signature count</b>
                is, because it is how many recorded instruments carry this person's
                signature for that entity.
                {% if candidates_remainder %}
                    <span class="elx-cap">Top {{ candidates|length }},
                        {{ candidates_remainder }} more not shown</span>
                {% endif %}
            </p>
            <table class="elx-table">
                <thead>
                    <tr><th>Entity</th><th>Mortgages</th><th>How we know</th><th>Vesting</th></tr>
                </thead>
                <tbody>
                    {% for e in candidates %}
                        <tr>
                            <td>{{ e.name }}<br><small>{{ e.entity_type }} &middot; {{ e.state }}</small></td>
                            <td class="text-right">{{ e.mortgage_count|default_if_none:"&mdash;" }}</td>
                            <td>{% for chip in e.provenance %}<span class="elx-chip">{{ chip.label }}</span>{% empty %}&mdash;{% endfor %}</td>
                            <td>{{ e.vesting_verdict }}</td>
                        </tr>
                    {% empty %}
                        <tr><td colspan="4">No linked entities returned.</td></tr>
                    {% endfor %}
                </tbody>
            </table>

            <h2>Recorded loans</h2>
            <table class="elx-table">
                <thead><tr><th>Property &amp; lender</th><th>Amount</th><th>Recorded</th></tr></thead>
                <tbody>
                    {% for loan in loans %}
                        <tr>
                            <td>{{ loan.lender_name|default:"&mdash;" }}</td>
                            <td class="text-right">
                                {% if loan.amount is None %}&mdash;
                                {% else %}${{ loan.amount|floatformat:0|intcomma }}{% endif %}
                            </td>
                            <td>{{ loan.date|default:"&mdash;" }}</td>
                        </tr>
                    {% empty %}
                        <tr><td colspan="3">No recorded loans returned.</td></tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
```

Use `{% comment %}`, never a multi-line `{# ... #}` — Django's `tag_re` is not DOTALL, so a two-line `{# #}` renders as visible text on the page. Two existing tests guard this.

- [ ] **Step 6: Now add the Promote button to the captured list**

The route exists as of Step 4, so this is safe now. In
`templates/elementix_prospects.html`, add an `<th>Action</th>` to the `<thead>`
row and this cell before `</tr>` in the body loop (line ~97):

```html
                                    <td>
                                        {% if p.promoted_user_id %}
                                            <a href="{% url 'elementix_client_record' p.promoted_user_id %}">On client list</a>
                                        {% else %}
                                            <form method="post"
                                                  action="{% url 'elementix_promote_prospect' p.pk %}">
                                                {% csrf_token %}
                                                <button type="submit" class="btn btn-sm btn-primary">
                                                    Create client record
                                                </button>
                                            </form>
                                        {% endif %}
                                    </td>
```

- [ ] **Step 7: Run the promotion and prospect-list suites**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion sales_app.tests.test_elementix_prospect_list -v 2
```

Expected: PASS. `test_elementix_prospect_list` renders this template, so a
`NoReverseMatch` here means Step 4's route is missing or misnamed.

- [ ] **Step 8: Commit**

```bash
git add sales_app/views.py sales_app/urls.py templates/elementix_client_record.html templates/elementix_prospects.html sales_app/tests/test_elementix_promotion.py
git commit -m "feat(322): investor record page with vesting candidates

Separate page, not a tab -- user_detail.html has no tab structure. Fetches
live rather than snapshotting, per the ticket's 'nothing is stored on our
side'; renders the ElementixError message while the subscription is dead."
```

---

### Task 8: The two ADAM PAIGEs, and the positional `data[]` contract

**Files:**
- Test: `sales_app/tests/test_elementix_promotion.py`

Two spec requirements with no home yet. Both are regression guards over work
already done in Tasks 5-7, so this task is tests only — if either fails, the
fix belongs in the earlier task.

- [ ] **Step 1: Write the ADAM PAIGE test**

AC 3: *"Detail lookup keys on name + state — verify with the two ADAM PAIGEs."*
We key on the vendor person UUID, which is strictly stronger than name + state,
so the criterion is met by proving the two never collapse into one another. The
figures come from `ELX_ROWS` in jane's Jira attachment 14149.

Append to `sales_app/tests/test_elementix_promotion.py`:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class TwoAdamPaigesTests(PromoteSetUpMixin, TestCase):
    """A name is not an identity.

    The vendor's own list carries two different people called ADAM PAIGE --
    one in FL (Bluegreen, 4,584 recorded loans, 13 entities) and one in AZ
    (523 loans). Serving one of them the other's borrowing history is the
    failure this guards. Figures are verbatim from ELX_ROWS in the ticket's
    prototype (Jira attachment 14149), so this runs with no vendor call.
    """

    def setUp(self):
        super().setUp()
        self.paige_fl = ElementixProspect.objects.create(
            elementix_person_id="elx-paige-fl",
            name="ADAM PAIGE",
            state="FL",
            mortgage_count=4584,
            created_by="manager",
        )
        self.paige_az = ElementixProspect.objects.create(
            elementix_person_id="elx-paige-az",
            name="ADAM PAIGE",
            state="AZ",
            mortgage_count=523,
            created_by="manager",
        )

    def test_the_same_name_in_two_states_stays_two_records(self):
        self._promote(self.paige_fl)
        self._promote(self.paige_az)
        self.paige_fl.refresh_from_db()
        self.paige_az.refresh_from_db()
        self.assertIsNotNone(self.paige_fl.promoted_user_id)
        self.assertIsNotNone(self.paige_az.promoted_user_id)
        self.assertNotEqual(
            self.paige_fl.promoted_user_id, self.paige_az.promoted_user_id
        )

    def test_each_promoted_client_keeps_its_own_state(self):
        self._promote(self.paige_fl)
        self._promote(self.paige_az)
        self.paige_fl.refresh_from_db()
        self.paige_az.refresh_from_db()
        self.assertEqual(
            Users.objects.get(user_id=self.paige_fl.promoted_user_id).state, "FL"
        )
        self.assertEqual(
            Users.objects.get(user_id=self.paige_az.promoted_user_id).state, "AZ"
        )

    def test_the_record_page_serves_each_its_own_file(self):
        # The page is reached by promoted_user_id and looks the vendor file up
        # by person UUID -- never by name -- so the FL page can never render
        # the AZ person's portfolio.
        self._promote(self.paige_fl)
        self.paige_fl.refresh_from_db()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail"
        ) as detail:
            detail.return_value = {
                "person": {"name": "ADAM PAIGE"},
                "entities": [],
                "loans": [],
                "properties": [],
                "distress": [],
                "source": "live",
                "notice": None,
            }
            self.client.get(
                reverse(
                    "elementix_client_record",
                    args=(self.paige_fl.promoted_user_id,),
                )
            )
        detail.assert_called_once_with("elx-paige-fl")
```

- [ ] **Step 2: Run it**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion.TwoAdamPaigesTests -v 2
```

Expected: PASS, 3 tests. These should pass against Tasks 5-7 as written — this
is a guard, not new behaviour. A failure means promotion or the record page is
keying on something weaker than the person UUID; fix it there.

- [ ] **Step 3: Write the positional-contract test**

`users` is `managed=False` and its rows are read through a positional `data[]`
contract. A promoted client has no `financial_status` row at all, which is a
shape the reader has never seen before.

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class PromotedClientIsReadableTests(PromoteSetUpMixin, TestCase):
    """A promoted client must survive the ordinary client-detail read path.

    users is managed=False and is read through a positional data[] contract;
    a promoted investor is the first row that has no financial_status at all.
    If that read path raises or fabricates a zero, the rep sees a 500 or a
    number nobody measured.
    """

    def test_the_client_detail_page_opens_without_a_financial_status(self):
        self._promote()
        self.prospect.refresh_from_db()
        response = self.client.get(
            reverse("user_detail", args=(self.prospect.promoted_user_id,))
        )
        self.assertIn(response.status_code, (200, 302))
        if response.status_code == 200:
            # A missing figure is a dash, never a fabricated zero, and never
            # the literal string None.
            self.assertNotContains(response, ">None<")
```

The route name is `user_detail`, confirmed at `sales_app/urls.py:34`
(`path("user/<int:user_id>/", views.user_detail, name="user_detail")`).

- [ ] **Step 4: Run it**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion.PromotedClientIsReadableTests -v 2
```

Expected: PASS. If it raises instead, the client-detail read path cannot handle
a missing `financial_status` — that is a real defect in promotion, and it is
better found here than by a rep. Fix it in Task 6 before continuing.

- [ ] **Step 5: Commit**

```bash
git add sales_app/tests/test_elementix_promotion.py
git commit -m "test(322): the two ADAM PAIGEs and the positional data[] contract

AC 3 verified offline from ELX_ROWS in the ticket's prototype -- no vendor
call. Plus the first users row that has no financial_status at all."
```

---

### Task 9: Mark promoted clients in the Clients list

**Files:**
- Modify: `sales_app/views.py` — the `user_list` view
- Modify: `templates/user_list.html`
- Test: `sales_app/tests/test_elementix_promotion.py`

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_elementix_promotion.py`:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class ClientListFlagTests(PromoteSetUpMixin, TestCase):
    def test_a_promoted_investor_reads_as_unenriched_in_the_list(self):
        # AC 8: visibly distinct from a client who has been pulled, so nobody
        # calls a record with no contact data and no credit picture.
        self._promote()
        response = self.client.get(reverse("user_list"))
        self.assertContains(response, "Investor feed")
        self.assertContains(response, "Unlock required")
```

- [ ] **Step 2: Run it and watch it fail**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion.ClientListFlagTests -v 2
```

Expected: FAIL — neither string is in the response.

- [ ] **Step 3: Pass the promoted ids into the list context**

In `sales_app/views.py`, in the `user_list` view, immediately before the `render(...)` call, add the promoted-id set to the context:

```python
    # One query, not one per row. Promoted investors are a tiny set (0 rows
    # today), so this stays cheap even as the page paginates.
    promoted_ids = set(
        ElementixProspect.objects.exclude(promoted_user_id=None).values_list(
            "promoted_user_id", flat=True
        )
    )
```

Add `"promoted_investor_ids": promoted_ids,` to the context dict passed to `render`.

- [ ] **Step 4: Render the flag**

In `templates/user_list.html`, in the row loop, next to the client's name:

```html
{% if user.user_id in promoted_investor_ids %}
    <span class="elx-flag" title="Created from the investor feed &mdash; public record only">Investor feed</span>
{% endif %}
```

and for the phone cell:

```html
{% if user.user_id in promoted_investor_ids and not user.phone_number %}
    <span class="elx-none">Unlock required</span>
{% else %}
    {{ user.phone_number|default:"&mdash;" }}
{% endif %}
```

And the address cell, in the same style:

```html
{% if user.user_id in promoted_investor_ids and not user.address %}
    <span class="elx-none">&mdash;</span>
{% else %}
    {{ user.address|default:"&mdash;" }}
{% endif %}
```

A missing figure is a dash, never a zero and never the literal `None` — a
fabricated `0` reads as "no debt" when it means "we were not told".

- [ ] **Step 5: Run the whole promotion module**

```bash
$PY manage.py test sales_app.tests.test_elementix_promotion -v 2
```

Expected: PASS, with `ClientListFlagTests` included. Do not assert a specific
total here — earlier tasks add to this module, so the count moves.

- [ ] **Step 6: Commit**

```bash
git add sales_app/views.py templates/user_list.html sales_app/tests/test_elementix_promotion.py
git commit -m "feat(322): flag promoted investors as unenriched in the client list"
```

---

### Task 10: Register the new test modules and verify the whole suite

**Files:**
- Modify: `.github/workflows/ci-cd.yml`

CI runs a hand-maintained list. A module missing from it never executes, the pipeline still goes green, and a reviewer cannot see the omission in a diff. `test_ci_test_registry` fails and names the module you forgot.

- [ ] **Step 1: Run the registry guard and watch it fail**

```bash
$PY manage.py test sales_app.tests.test_ci_test_registry -v 2
```

Expected: FAIL, naming `test_elementix_permissions`, `test_elementix_vesting` and `test_elementix_promotion`.

- [ ] **Step 2: Add the three modules**

In `.github/workflows/ci-cd.yml`, insert in alphabetical order within the existing list:

```yaml
            sales_app.tests.test_elementix_permissions \
            sales_app.tests.test_elementix_promotion \
            sales_app.tests.test_elementix_vesting \
```

- [ ] **Step 3: Run the guard and watch it pass**

```bash
$PY manage.py test sales_app.tests.test_ci_test_registry -v 2
```

Expected: PASS.

- [ ] **Step 4: Run the full suite and diff against the baseline**

```bash
$PY manage.py test sales_app 2>&1 | tail -20
```

Expected: the same 6 pre-existing failures captured in `/tmp/baseline.txt`, and no new ones. If a failure appears that is not in the baseline, it is yours — fix it before committing.

- [ ] **Step 5: Confirm the migration state is clean**

```bash
$PY manage.py makemigrations --check --dry-run
```

Expected: exits 0 for `sales_app` and `auth_app`. Pre-existing `FhaCalculation`/`baserate` drift may be reported — that is unrelated and must not be "fixed" here.

- [ ] **Step 6: Commit**

```bash
git add .github/workflows/ci-cd.yml
git commit -m "chore(322): register the three new test modules in CI

The list is hand-maintained; a module missing from it silently never runs."
```

---

## After the plan

**Do not merge to `beanstalk` directly — merging it IS a production deploy.**

1. Open a PR into `main`. Note that this repo runs no CI on PRs into `main`.
2. Apply the two migrations to production **by hand** — deploys run `eb deploy` and `collectstatic` only, never `migrate`:
   - `auth_app/0008` against `django-internal-users` (options only; creates the Permission row)
   - `sales_app/0043` against `goodloan` (three columns)
   Take an RDS snapshot first. `AuthRouter.allow_migrate` now returns `db == "default"` for sales_app, so a plain `manage.py migrate` is correct; the old `DATABASE_ROUTERS = []` throwaway-settings trick is obsolete.
3. Create the two Groups in the Django admin and grant them `can_access_investor_search`. **Nobody can reach Investor Search until this is done** — including Zaur.
4. Promote to `beanstalk` by cherry-picking onto a branch cut from `beanstalk`.
5. Leave the nav links off and `ELEMENTIX_API_KEY` unset until the subscription is restored.

## Still blocked, and not addressed here

- The vendor subscription (`403 ENTITLEMENT_REQUIRED`, re-verified 2026-09-25).
- Contact unlock — needs credit authorisation and TCPA consent (EXSTNGIMPL-209).
- What a rep actually quotes. The vesting card says which entity can sign; it does not say what product exists to sell.
