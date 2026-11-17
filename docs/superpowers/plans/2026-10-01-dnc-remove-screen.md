# DNC List Screen With Admin Removal — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give admins a portal screen that lists the internal Do-Not-Call blacklist, searches it, and removes or restores a person with a required reason and a durable audit trail — so taking someone off the list no longer needs a developer and raw SQL.

**Architecture:** One new Django permission declared on `InternalUser` in `auth_app` (not on `DncBlacklist` — `auth_permission` exists only in the `django-internal-users` database). Two new write helpers in `sales_app/dnc.py` beside the existing `add_to_blacklist`, both using conditional `.update()` so a double submit cannot overwrite the first removal's audit fields. Three thin views in `sales_app/views.py` and one Bootstrap 4 template. No schema change to `dnc_blacklist` and no change to the `calculations` repo.

**Tech Stack:** Django 5.1, PostgreSQL, Bootstrap 4, `django_otp` (2FA gates every request), Django `TestCase`.

**Spec:** `docs/superpowers/specs/2026-10-01-dnc-remove-screen-design.md`

---

## Environment

All commands run from the worktree root:

```
C:\Users\mamma\internal_sales_app\.claude\worktrees\EXSTNGIMPL-265-dnc-remove
```

Python is the shared venv. `.env` is already copied in and carries the
`DB_*_FOR_TEST` keys pointing at `isa_test_db` on port **5433**, so test
commands need no env prefix:

```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test <module>
```

**Never** run `manage.py test sales_app` (the whole suite): `test_database`
hangs forever on an unguarded amortization loop. Run named modules only.

**Never** pipe a test run through `head`, `tail` or `Select-Object` — they
buffer everything until exit and you see nothing at all.

Baseline before starting (already verified green, 44 tests):

```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test \
  sales_app.tests.test_dnc_blacklist sales_app.tests.test_dnc_capture \
  sales_app.tests.test_dnc_keys sales_app.tests.test_elementix_permissions \
  sales_app.tests.test_ci_test_registry
```

## File Structure

| File | Responsibility |
|---|---|
| `auth_app/models.py` | **Modify** — declare `can_manage_dnc` on `InternalUser.Meta.permissions` |
| `auth_app/migrations/0009_dnc_manage_permission.py` | **Create** — `AlterModelOptions` carrying the new permission tuple |
| `sales_app/dnc.py` | **Modify** — add `remove_from_blacklist`, `restore_to_blacklist` |
| `sales_app/views.py` | **Modify** — add `dnc_list_view`, `dnc_remove`, `dnc_restore` |
| `sales_app/urls.py` | **Modify** — three new paths |
| `templates/dnc_list.html` | **Create** — the screen |
| `templates/user_list.html` | **Modify** — permission-gated nav link |
| `sales_app/tests/test_dnc_admin.py` | **Create** — ten tests |
| `.github/workflows/ci-cd.yml` | **Modify** — register the new test module |

Why the helpers go in `dnc.py` rather than `views.py` or `models.py`: that
module already owns every DNC rule (the three match keys, the normalizers, and
`add_to_blacklist`'s reinstate-on-re-request behaviour). `models.py` is 1,800
lines and is not where this behaviour is discoverable.

---

## Task 1: The `can_manage_dnc` permission

**Files:**
- Modify: `auth_app/models.py:14-26`
- Create: `auth_app/migrations/0009_dnc_manage_permission.py`

- [ ] **Step 1: Add the permission to the model**

In `auth_app/models.py`, inside `InternalUser.Meta.permissions`, add a fourth
entry after `can_access_investor_search`. Keep the existing comment above
`can_access_investor_search` exactly where it is — it explains why these live
here and is load-bearing.

```python
        permissions = (
            ("can_access_bulk_pdf_generation", "Can access bulk PDF generation interface"),
            ("can_delete_client", "Can delete client records from the user detail page"),
            # Investor Search (EXSTNGIMPL-322 AC 1). Declared HERE and not on
            # ElementixProspect because auth_permission lives only in the
            # `django-internal-users` database; sales_app migrates against
            # `goodloan`, where that table does not exist, so
            # create_permissions would have nowhere to write the row and the
            # permission would simply never exist in production. Under TESTING
            # both aliases point at one database with routers disabled, so the
            # mistake passes the whole suite -- see test_elementix_permissions.
            ("can_access_investor_search", "Can use Investor Search and see captured investors"),
            # DNC removal (EXSTNGIMPL-265 item 3). Here for the same reason as
            # the line above. Deliberately NOT can_delete_client: deleting a
            # client and un-blacklisting a person are not equivalent risks --
            # the second reopens a TCPA-protected human to calling -- and they
            # must not share one switch.
            ("can_manage_dnc", "Can view the Do Not Call list and remove people from it"),
        )
```

- [ ] **Step 2: Write the migration**

Create `auth_app/migrations/0009_dnc_manage_permission.py`. This mirrors
`0008_investor_search_permission.py` exactly; `AlterModelOptions` must repeat
the **whole** tuple, not just the new entry.

```python
# EXSTNGIMPL-265 item 3. AlterModelOptions is a state-only operation -- it
# emits no DDL. The auth_permission row for can_manage_dnc is created by the
# post_migrate -> create_permissions signal, and it must land in the
# `django-internal-users` database, not `goodloan`. See the comment in
# auth_app/models.py.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("auth_app", "0008_investor_search_permission"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="internaluser",
            options={
                "permissions": (
                    (
                        "can_access_bulk_pdf_generation",
                        "Can access bulk PDF generation interface",
                    ),
                    (
                        "can_delete_client",
                        "Can delete client records from the user detail page",
                    ),
                    (
                        "can_access_investor_search",
                        "Can use Investor Search and see captured investors",
                    ),
                    (
                        "can_manage_dnc",
                        "Can view the Do Not Call list and remove people from it",
                    ),
                )
            },
        ),
    ]
```

- [ ] **Step 3: Verify no other migration is implied**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py makemigrations auth_app --check --dry-run
```
Expected: `No changes detected in app 'auth_app'`.

If it instead reports changes, the tuple in the migration does not match the
tuple in the model — diff them character by character.

- [ ] **Step 4: Verify the permission row gets created**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_keys
```
Expected: `OK`. This runs `migrate` against the kept test database as a side
effect, which applies `0009` and fires `post_migrate`.

Then confirm the row exists:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe -c "
import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sales_app.settings')
import sys; sys.argv = ['x', 'test']
django.setup()
from django.contrib.auth.models import Permission
print(Permission.objects.using('for_auth').filter(codename='can_manage_dnc').values_list('codename', 'name'))
"
```
Expected: a one-row queryset naming `can_manage_dnc`. An empty result means
`post_migrate` did not run — re-check Step 2's dependency line.

- [ ] **Step 5: Commit**

```bash
git add auth_app/models.py auth_app/migrations/0009_dnc_manage_permission.py
git commit -m "feat(265): add the can_manage_dnc permission

Declared on InternalUser rather than DncBlacklist because auth_permission
exists only in the django-internal-users database. Deliberately separate
from can_delete_client: un-blacklisting reopens a TCPA-protected person to
calling, which is not the same risk as deleting a client record.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>"
```

---

## Task 2: `remove_from_blacklist` helper

**Files:**
- Modify: `sales_app/dnc.py` (append at end of file)
- Test: `sales_app/tests/test_dnc_admin.py` (create)

- [ ] **Step 1: Write the failing tests**

Create `sales_app/tests/test_dnc_admin.py` with the module docstring and the
helper-level tests. The HTTP tests come in later tasks and append to this file.

```python
"""The DNC admin screen: list, search, remove, restore (EXSTNGIMPL-265 item 3).

Removal is the dangerous direction. Putting someone on this list protects them;
taking them off reopens a TCPA-protected human to being called again. So the
tests that matter most here are not the happy paths -- they are:

  * a blank reason writes nothing (the audit is the point of the feature),
  * a second remove cannot overwrite the first remover and reason,
  * restore really does put the row back into active(), because a silent
    failure there leaves someone exposed while the screen says protected,
  * and a user WITHOUT the permission gets 403.

That last one is the one that fake-passes. Superusers bypass permission checks
entirely, so clicking through as a superuser proves the page renders and
proves nothing about the gate. EXSTNGIMPL-322's gate has still never been
exercised by a non-superuser, and this project's notes once recorded "403s for
everyone" about it, which was wrong for exactly that reason. Every gate test
here therefore builds a plain InternalUser holding no permissions.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from sales_app.dnc import remove_from_blacklist
from sales_app.models import DncBlacklist

AuthUser = get_user_model()


def make_row(**overrides):
    """A blacklist row that satisfies dnc_blacklist_has_a_usable_key."""
    fields = {
        "first_name": "Joshua",
        "last_name": "Barrington",
        "phone_normalized": "6143062213",
        "phone_raw": "614-306-2213",
        "reason": DncBlacklist.Reason.BULK_IMPORT,
        "added_by": "zaur",
    }
    fields.update(overrides)
    return DncBlacklist.objects.create(**fields)


class RemoveFromBlacklistTests(TestCase):
    databases = ["default", "for_auth"]

    def test_remove_writes_the_audit_fields(self):
        row = make_row()
        self.assertTrue(
            remove_from_blacklist(
                row.id, removed_by="zaur", removal_reason="wrong number"
            )
        )

        row.refresh_from_db()
        self.assertIsNotNone(row.removed_at)
        self.assertEqual(row.removed_by, "zaur")
        self.assertEqual(row.removal_reason, "wrong number")

    def test_a_removed_row_leaves_active(self):
        """active() is what the pipeline's b1 export selects on."""
        row = make_row()
        remove_from_blacklist(row.id, removed_by="zaur", removal_reason="x")
        self.assertFalse(DncBlacklist.objects.active().filter(id=row.id).exists())

    def test_a_second_remove_preserves_the_first_audit_record(self):
        """The first remover and reason ARE the audit trail. Never overwrite.

        This is the double-submit case: two clicks, or a click and a reload.
        A fetch-modify-save would silently replace who did it and why.
        """
        row = make_row()
        remove_from_blacklist(row.id, removed_by="jane", removal_reason="first")
        first_at = DncBlacklist.objects.get(id=row.id).removed_at

        self.assertFalse(
            remove_from_blacklist(
                row.id, removed_by="salvador", removal_reason="second"
            )
        )

        row.refresh_from_db()
        self.assertEqual(row.removed_by, "jane")
        self.assertEqual(row.removal_reason, "first")
        self.assertEqual(row.removed_at, first_at)

    def test_remove_returns_false_for_an_unknown_id(self):
        """A conditional update cannot tell "no row" from "already removed".

        Both return 0. The VIEW is what distinguishes them, via
        get_object_or_404 before calling this helper -- see Task 5.
        """
        self.assertFalse(
            remove_from_blacklist(99999999, removed_by="zaur", removal_reason="x")
        )
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: FAIL at import — `ImportError: cannot import name 'remove_from_blacklist' from 'sales_app.dnc'`.

- [ ] **Step 3: Write the implementation**

Append to the end of `sales_app/dnc.py`:

```python
def remove_from_blacklist(row_id, *, removed_by, removal_reason):
    """Deactivate one row. Returns True when this call is what did it.

    A soft delete, not a DELETE: the ticket asks for manual removal "with
    audit", and a DELETE leaves no audit.

    Conditional on `removed_at IS NULL`, and that condition is the whole
    design. `removed_by` and `removal_reason` ARE the audit trail this feature
    exists to produce, so a double submit must not overwrite the first
    remover's name and reason with the second's. A fetch-modify-save would,
    silently.

    False means "nothing to do" -- either no such row, or already removed. The
    two are indistinguishable from here by construction; the caller resolves
    the row first when it needs to tell them apart.
    """
    from django.utils import timezone

    from sales_app.models import DncBlacklist

    updated = DncBlacklist.objects.filter(
        id=row_id, removed_at__isnull=True
    ).update(
        removed_at=timezone.now(),
        removed_by=removed_by,
        removal_reason=removal_reason,
    )
    return bool(updated)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: `Ran 4 tests` ... `OK`.

- [ ] **Step 5: Commit**

```bash
git add sales_app/dnc.py sales_app/tests/test_dnc_admin.py
git commit -m "feat(265): remove_from_blacklist, conditional on removed_at

The conditional update is the design, not an optimisation: removed_by and
removal_reason are the audit trail, so a double submit must not replace the
first remover and reason with the second's.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>"
```

---

## Task 3: `restore_to_blacklist` helper

**Files:**
- Modify: `sales_app/dnc.py` (append)
- Test: `sales_app/tests/test_dnc_admin.py` (append)

- [ ] **Step 1: Write the failing tests**

Change the import line at the top of `sales_app/tests/test_dnc_admin.py`:

```python
from sales_app.dnc import remove_from_blacklist, restore_to_blacklist
```

Append this class to the file:

```python
class RestoreToBlacklistTests(TestCase):
    databases = ["default", "for_auth"]

    def test_restore_clears_the_audit_fields_and_reactivates(self):
        """Spec test 9. A silent failure here is the dangerous one.

        If restore appeared to work but did not, the screen would show the
        person as protected while the pipeline kept importing them -- the exact
        failure this ticket exists to prevent, with a green checkmark on top.
        """
        row = make_row()
        remove_from_blacklist(row.id, removed_by="zaur", removal_reason="oops")

        self.assertTrue(restore_to_blacklist(row.id, restored_by="salvador"))

        row.refresh_from_db()
        self.assertIsNone(row.removed_at)
        self.assertEqual(row.removed_by, "")
        self.assertEqual(row.removal_reason, "")
        self.assertTrue(DncBlacklist.objects.active().filter(id=row.id).exists())

    def test_restoring_an_active_row_does_nothing(self):
        row = make_row()
        self.assertFalse(restore_to_blacklist(row.id, restored_by="zaur"))
        row.refresh_from_db()
        self.assertIsNone(row.removed_at)

    def test_restore_returns_false_for_an_unknown_id(self):
        self.assertFalse(restore_to_blacklist(99999999, restored_by="zaur"))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: FAIL at import — `cannot import name 'restore_to_blacklist'`.

- [ ] **Step 3: Write the implementation**

Append to the end of `sales_app/dnc.py`:

```python
def restore_to_blacklist(row_id, *, restored_by):
    """Reactivate a row removed in error. Returns True when this call did it.

    No reason is required, and that asymmetry is deliberate: putting somebody
    back on a do-not-call list is the safe direction, and demanding paperwork
    for it would discourage fixing a mistake.

    `restored_by` is logged, not stored -- there is no `restored_by` column,
    and adding one to a table the pipeline reads deserves its own decision.
    The reactivation is still visible in the data as `removed_at IS NULL`
    standing next to a row that was once removed.

    Clearing all three fields rather than only `removed_at` keeps this
    consistent with `add_to_blacklist`, which clears the same three on a
    re-request. A row whose removal_reason survived its restoration would read
    on a report as though it were still removed.
    """
    import logging

    from sales_app.models import DncBlacklist

    updated = DncBlacklist.objects.filter(
        id=row_id, removed_at__isnull=False
    ).update(removed_at=None, removed_by="", removal_reason="")

    if updated:
        logging.getLogger(__name__).info(
            "DNC row %s put back on the list by %s", row_id, restored_by
        )
    return bool(updated)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: `Ran 7 tests` ... `OK`.

- [ ] **Step 5: Commit**

```bash
git add sales_app/dnc.py sales_app/tests/test_dnc_admin.py
git commit -m "feat(265): restore_to_blacklist for a row removed in error

Clears all three audit fields, matching add_to_blacklist's reinstate
behaviour -- a removal_reason surviving its restoration would read on a
report as though the person were still removed.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>"
```

---

## Task 4: The list view, URL and template

**Files:**
- Modify: `sales_app/views.py` (append at end of file)
- Modify: `sales_app/urls.py:177-179` (before the closing `]`)
- Create: `templates/dnc_list.html`
- Test: `sales_app/tests/test_dnc_admin.py` (append)

Every import this task needs already exists in `views.py`: `render`,
`get_object_or_404` (line 61), `redirect` (62), `Q` (67), `messages` (72),
`require_http_methods` (76), `timezone` (79), and `DncBlacklist` (137). Add no
imports.

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_dnc_admin.py`. Note the two-factor
scaffolding — it is not optional. `Enforce2FAMiddleware` gates every request,
and `settings.py` sets `SECURE_SSL_REDIRECT = True` unconditionally, so without
the override `SecurityMiddleware` 301s the request before the view runs and
every status assertion fails with `301 != 200`. The recipe is lifted from
`test_dnc_capture.py`.

Add these imports to the top of the file:

```python
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice
```

Append:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class DncScreenTestCase(TestCase):
    """Shared scaffolding: an admin holding can_manage_dnc, logged in past 2FA."""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        cls.admin = AuthUser.objects.create_user(
            username="dncadmin",
            password="TestPass123!@#",
            email="dncadmin@example.com",
        )
        cls.admin.user_permissions.add(
            Permission.objects.get(codename="can_manage_dnc")
        )

    def setUp(self):
        self.client = Client()

    def _login(self, user):
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=user, name="default", confirmed=True
            )
            self.client.force_login(user)
        return device

    def _get(self, user=None, **params):
        user = user or self.admin
        device = self._login(user)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.get(reverse("dnc_list"), params)


class DncListViewTests(DncScreenTestCase):
    def test_the_list_shows_an_active_row(self):
        """Spec test 1."""
        make_row(first_name="Joshua", last_name="Barrington")
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Barrington")

    def test_a_removed_row_is_not_in_the_active_section(self):
        """Spec test 2. Separated by context key, not by reading the HTML."""
        active = make_row(first_name="John", last_name="Rodier")
        removed = make_row(
            first_name="Joshua", last_name="Barrington", phone_normalized="6143062213"
        )
        remove_from_blacklist(removed.id, removed_by="zaur", removal_reason="oops")

        response = self._get()
        active_ids = [r.id for r in response.context["active_rows"]]
        removed_ids = [r.id for r in response.context["removed_rows"]]
        self.assertEqual(active_ids, [active.id])
        self.assertEqual(removed_ids, [removed.id])
```

`make_row` sets the same `phone_normalized` by default, so pass a distinct one
where two rows coexist.

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: FAIL — `NoReverseMatch: Reverse for 'dnc_list' not found`.

- [ ] **Step 3: Write the view**

Append to the end of `sales_app/views.py`:

```python
# ---------------------------------------------------------------------------
# EXSTNGIMPL-265 item 3 -- the DNC blacklist screen.
#
# The list shipped 2026-09-21 with no screen at all: a rep could put someone on
# it via the delete dialog, and nothing could take them off without a developer
# running raw SQL. Salvador asked for the way off (comment 17405) and settled
# the shape in 17421: admins only, reason required, logged.
#
# Removal is the dangerous direction -- it reopens a TCPA-protected person to
# calling -- so these views favour the audit over the convenience.
# ---------------------------------------------------------------------------


@login_required
@permission_required("auth_app.can_manage_dnc", raise_exception=True)
def dnc_list_view(request):
    """The blacklist, split into active and removed, with one search box.

    The search covers BOTH sections. An admin typing a name wants to know
    whether that person is suppressed, and "removed last Tuesday by Salvador"
    is the answer half the time -- hiding removed rows from the search would
    make the audit trail unsearchable.

    No pagination: the table holds two rows. If the GHL sync (item 1) ever
    feeds it at volume, paging is an obvious follow-up.
    """
    term = (request.GET.get("q") or "").strip()
    rows = DncBlacklist.objects.all()

    if term:
        matches = (
            Q(first_name__icontains=term)
            | Q(last_name__icontains=term)
            | Q(email__icontains=term)
        )
        # The box receives "614-306-2213"; the column holds "6143062213".
        # dnc.normalize_phone is deliberately NOT used here -- it returns None
        # for anything that is not exactly ten digits, so a partial like "614"
        # would silently become a no-op search instead of a prefix match.
        digits = re.sub(r"\D", "", term)
        if digits:
            matches |= Q(phone_normalized__contains=digits)
        rows = rows.filter(matches)

    rows = list(rows.order_by("-added_at", "-id"))
    return render(
        request,
        "dnc_list.html",
        {
            "active_rows": [r for r in rows if r.removed_at is None],
            "removed_rows": [r for r in rows if r.removed_at is not None],
            "search_term": term,
        },
    )
```

`re` is already imported at `sales_app/views.py:12` (verified). Add no import.

- [ ] **Step 4: Add the URL**

In `sales_app/urls.py`, insert immediately before the closing `]` of
`urlpatterns` (after the `elementix_client_record` entry at line ~177):

```python
    # EXSTNGIMPL-265 item 3 -- the DNC blacklist screen. Gated on
    # auth_app.can_manage_dnc, not on can_delete_client.
    path("dnc/", views.dnc_list_view, name="dnc_list"),
```

**This path only.** `dnc_remove` and `dnc_restore` do not exist yet, and naming
a missing view in `urlpatterns` makes Django fail to load the whole URLconf —
which would take every test in the suite down, not just this module's. Tasks 5
and 6 each add their own path alongside their own view, so every task ends
green.

For the same reason the template in Step 5 contains **no** `{% url 'dnc_remove' %}`
or `{% url 'dnc_restore' %}` tag yet: those are resolved at render time, so one
would raise `NoReverseMatch` inside this task's own test. The Remove button and
the Put-back form are added in Tasks 5 and 6, next to the views they call.

- [ ] **Step 5: Write the template**

Create `templates/dnc_list.html`. **Bootstrap 4** — `data-toggle`,
`data-dismiss`, `ml-auto`. Reaching for the Bootstrap 5 API on these pages has
already broken this portal once, killing the soft-pull Save button page-wide.

```html
{% load static %}
<!DOCTYPE html>
<html>
    <head>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>Do Not Call List</title>
        <link rel="stylesheet"
              href="https://stackpath.bootstrapcdn.com/bootstrap/4.5.0/css/bootstrap.min.css">
        <link rel="stylesheet" href="{% static 'css/styles.css' %}">
        <link rel="icon" type="image/x-icon" href="{% static 'favicon.ico' %}">
    </head>
    <body>
        <nav class="navbar navbar-expand-md navbar-light bg-light">
            <a class="navbar-brand" href="{% url 'user_list' %}">GoodLoan Sales Portal</a>
            <div class="collapse navbar-collapse">
                <ul class="navbar-nav ml-auto">
                    <li class="nav-item">
                        <a class="nav-link" href="{% url 'user_list' %}">User List</a>
                    </li>
                    <li class="nav-item">
                        <a class="nav-link active" href="{% url 'dnc_list' %}">Do Not Call List</a>
                    </li>
                    <li class="nav-item">
                        <a class="nav-link" href="{% url 'logout' %}">Logout</a>
                    </li>
                </ul>
            </div>
        </nav>

        <div class="container">
            {% if messages %}
                <div class="mt-3">
                    {% for message in messages %}
                        {% if message.tags == "error" %}
                            <div class="alert alert-danger">{{ message }}</div>
                        {% elif message.tags == "success" %}
                            <div class="alert alert-success">{{ message }}</div>
                        {% else %}
                            <div class="alert alert-secondary">{{ message }}</div>
                        {% endif %}
                    {% endfor %}
                </div>
            {% endif %}

            <h1 class="my-4">Do Not Call list</h1>
            <p class="text-muted">
                People who asked not to be contacted. Every new data batch is
                checked against this list and anyone on it is dropped before we
                pay to enrich their data. Taking someone off means future
                batches can import them again.
            </p>

            <form method="get" class="form-inline mb-4">
                <input class="form-control mr-2" type="search" name="q"
                       value="{{ search_term }}" style="min-width: 18rem;"
                       placeholder="Name, phone or email">
                <button class="btn btn-outline-primary" type="submit">Search</button>
                {% if search_term %}
                    <a class="btn btn-link" href="{% url 'dnc_list' %}">Clear</a>
                {% endif %}
            </form>

            <h2 class="h5">On the list ({{ active_rows|length }})</h2>
            {% if active_rows %}
                <div class="table-responsive">
                    <table class="table table-sm">
                        <thead>
                            <tr>
                                <th>Name</th>
                                <th>Phone</th>
                                <th>Email</th>
                                <th>ZIP</th>
                                <th>Added</th>
                                <th>By</th>
                                <th>Reason</th>
                                <th></th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for row in active_rows %}
                                <tr>
                                    <td>{{ row.first_name }} {{ row.last_name }}</td>
                                    <td>{{ row.phone_raw|default:row.phone_normalized|default:"&mdash;" }}</td>
                                    <td>{{ row.email|default:"&mdash;" }}</td>
                                    <td>{{ row.zip_code|default:"&mdash;" }}</td>
                                    <td>{{ row.added_at|date:"M j, Y" }}</td>
                                    <td>{{ row.added_by }}</td>
                                    <td>{{ row.get_reason_display }}</td>
                                    {# Remove button added in Task 5, with the view it posts to. #}
                                    <td class="text-right"></td>
                                </tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            {% else %}
                <div class="alert alert-secondary">
                    {% if search_term %}
                        Nobody on the list matches &ldquo;{{ search_term }}&rdquo;.
                    {% else %}
                        Nobody is on the list.
                    {% endif %}
                </div>
            {% endif %}

            <h2 class="h5 mt-5">Taken off the list ({{ removed_rows|length }})</h2>
            {% if removed_rows %}
                <div class="table-responsive">
                    <table class="table table-sm">
                        <thead>
                            <tr>
                                <th>Name</th>
                                <th>Phone</th>
                                <th>Removed</th>
                                <th>By</th>
                                <th>Reason given</th>
                                <th></th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for row in removed_rows %}
                                <tr class="text-muted">
                                    <td>{{ row.first_name }} {{ row.last_name }}</td>
                                    <td>{{ row.phone_raw|default:row.phone_normalized|default:"&mdash;" }}</td>
                                    <td>{{ row.removed_at|date:"M j, Y" }}</td>
                                    <td>{{ row.removed_by }}</td>
                                    <td>{{ row.removal_reason }}</td>
                                    {# Put-back form added in Task 6, with the view it posts to. #}
                                    <td class="text-right"></td>
                                </tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            {% else %}
                <p class="text-muted">Nobody has been taken off the list.</p>
            {% endif %}
        </div>

        {# Remove modals added in Task 5. #}

        <script src="https://code.jquery.com/jquery-3.5.1.slim.min.js"></script>
        <script src="https://cdn.jsdelivr.net/npm/bootstrap@4.5.0/dist/js/bootstrap.bundle.min.js"></script>
    </body>
</html>
```

- [ ] **Step 6: Run the tests to verify they pass**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: `Ran 9 tests` ... `OK`.

- [ ] **Step 7: Commit**

```bash
git add sales_app/views.py sales_app/urls.py templates/dnc_list.html sales_app/tests/test_dnc_admin.py
git commit -m "feat(265): the DNC list screen with search

Search covers both the active and removed sections -- an admin asking
whether someone is suppressed is often answered by 'removed last Tuesday',
and hiding removed rows would make the audit trail unsearchable.

Phone search strips non-digits rather than reusing dnc.normalize_phone,
which returns None for anything but exactly ten digits and would turn a
partial like '614' into a no-op search.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>"
```

---

## Task 5: The remove view

**Files:**
- Modify: `sales_app/views.py` (append)
- Test: `sales_app/tests/test_dnc_admin.py` (append)

- [ ] **Step 1: Write the failing tests**

Append a `_post` helper to `DncScreenTestCase` (insert after `_get`):

```python
    def _post(self, url_name, row_id, data=None, user=None):
        user = user or self.admin
        device = self._login(user)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.post(reverse(url_name, args=[row_id]), data or {})
```

Append:

```python
class DncSearchTests(DncScreenTestCase):
    def setUp(self):
        super().setUp()
        self.barrington = make_row(
            first_name="Joshua",
            last_name="Barrington",
            phone_normalized="6143062213",
            phone_raw="614-306-2213",
        )
        self.rodier = make_row(
            first_name="John",
            last_name="Rodier",
            phone_normalized="4075927660",
            phone_raw="+14075927660",
            email="rodierjc@nrtc.net",
            zip_code="32757",
        )

    def _ids(self, **params):
        response = self._get(**params)
        self.assertEqual(response.status_code, 200)
        return {r.id for r in response.context["active_rows"]}

    def test_search_by_surname(self):
        """Spec test 3."""
        self.assertEqual(self._ids(q="barring"), {self.barrington.id})

    def test_search_by_a_formatted_phone(self):
        """Spec test 4. The box gets 614-306-2213; the column holds 6143062213."""
        self.assertEqual(self._ids(q="614-306-2213"), {self.barrington.id})

    def test_search_by_email(self):
        """Spec test 5."""
        self.assertEqual(self._ids(q="rodierjc@nrtc.net"), {self.rodier.id})

    def test_an_empty_search_returns_everything(self):
        self.assertEqual(self._ids(), {self.barrington.id, self.rodier.id})

    def test_a_partial_phone_still_matches(self):
        """normalize_phone would return None for this and match nothing."""
        self.assertEqual(self._ids(q="614"), {self.barrington.id})


class DncRemoveViewTests(DncScreenTestCase):
    def test_remove_writes_the_audit_fields(self):
        """Spec test 6."""
        row = make_row()
        response = self._post("dnc_remove", row.id, {"reason": "wrong number"})
        self.assertEqual(response.status_code, 302)

        row.refresh_from_db()
        self.assertIsNotNone(row.removed_at)
        self.assertEqual(row.removed_by, "dncadmin")
        self.assertEqual(row.removal_reason, "wrong number")

    def test_a_blank_reason_writes_nothing(self):
        """Spec test 7. Server-side; the HTML `required` is not the guard.

        A POST that skips the form -- curl, a stale tab, a script -- must be
        refused too, or the audit column is blank for exactly the removals
        nobody watched happen.
        """
        row = make_row()
        response = self._post("dnc_remove", row.id, {"reason": "   "})
        self.assertEqual(response.status_code, 302)

        row.refresh_from_db()
        self.assertIsNone(row.removed_at)
        self.assertEqual(row.removal_reason, "")

    def test_a_missing_reason_field_writes_nothing(self):
        row = make_row()
        self._post("dnc_remove", row.id, {})
        row.refresh_from_db()
        self.assertIsNone(row.removed_at)

    def test_a_second_remove_preserves_the_first_audit_record(self):
        """Spec test 8, through the view this time."""
        row = make_row()
        self._post("dnc_remove", row.id, {"reason": "first"})
        first_at = DncBlacklist.objects.get(id=row.id).removed_at

        self._post("dnc_remove", row.id, {"reason": "second"})

        row.refresh_from_db()
        self.assertEqual(row.removal_reason, "first")
        self.assertEqual(row.removed_at, first_at)

    def test_an_unknown_row_is_a_404(self):
        response = self._post("dnc_remove", 99999999, {"reason": "x"})
        self.assertEqual(response.status_code, 404)

    def test_get_is_not_allowed(self):
        row = make_row()
        device = self._login(self.admin)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.get(reverse("dnc_remove", args=[row.id]))
        self.assertEqual(response.status_code, 405)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: FAIL — `AttributeError: module 'sales_app.views' has no attribute 'dnc_remove'`.

- [ ] **Step 3: Write the implementation**

Append to the end of `sales_app/views.py`:

```python
@login_required
@permission_required("auth_app.can_manage_dnc", raise_exception=True)
@require_http_methods(["POST"])
def dnc_remove(request, row_id):
    """Take one person off the list, with a reason that is kept.

    get_object_or_404 runs BEFORE the helper on purpose. The helper's
    conditional update returns 0 both for "no such row" and for "already
    removed", so resolving the row first is what lets those two produce
    different answers -- a 404 and a message respectively.
    """
    row = get_object_or_404(DncBlacklist, id=row_id)

    reason = (request.POST.get("reason") or "").strip()
    if not reason:
        # Server-side, because the HTML `required` attribute is a convenience
        # for the admin and not a guard. Removing somebody with no recorded
        # reason defeats the only thing this screen exists to produce.
        messages.error(
            request, "A reason is required to take someone off the Do Not Call list."
        )
        return redirect("dnc_list")

    who = f"{row.first_name} {row.last_name}".strip() or row.phone_raw or "That person"

    if remove_from_blacklist(
        row_id, removed_by=request.user.get_username(), removal_reason=reason
    ):
        messages.success(
            request,
            f"{who} was taken off the Do Not Call list. Future data batches can "
            "import them again.",
        )
    else:
        messages.info(request, f"{who} was already off the list.")

    return redirect("dnc_list")
```

Note the import is **inside** the function, not at the top of `views.py`. That
matches `delete_client`, which does `from sales_app.dnc import add_to_blacklist`
at its own call site. `sales_app.dnc` defers its `sales_app.models` import
inside each function for the same reason — `views.py` is imported at startup by
`urls.py`, and keeping these edges lazy is what keeps the module graph
cycle-free.

- [ ] **Step 4: Add the URL**

In `sales_app/urls.py`, immediately after the `dnc_list` path added in Task 4:

```python
    path("dnc/<int:row_id>/remove/", views.dnc_remove, name="dnc_remove"),
```

- [ ] **Step 5: Add the Remove button and its modal to the template**

In `templates/dnc_list.html`, replace the active-table placeholder cell

```html
                                    {# Remove button added in Task 5, with the view it posts to. #}
                                    <td class="text-right"></td>
```

with

```html
                                    <td class="text-right">
                                        <button type="button" class="btn btn-sm btn-outline-danger"
                                                data-toggle="modal"
                                                data-target="#removeModal{{ row.id }}">
                                            Remove
                                        </button>
                                    </td>
```

and replace the line `{# Remove modals added in Task 5. #}` with:

```html
        {% comment %}
        One modal per active row, each wrapping its own POST form. The reason
        textarea has to be INSIDE the form -- a field outside its form submits
        nothing, and the failure is silent and exactly wrong: the admin types a
        reason, the row is removed, and the audit column is blank. That is the
        same mistake the delete dialog in this ticket was fixed for.
        {% endcomment %}
        {% for row in active_rows %}
            <div class="modal fade" id="removeModal{{ row.id }}" tabindex="-1"
                 role="dialog" aria-hidden="true">
                <div class="modal-dialog" role="document">
                    <div class="modal-content">
                        <form method="post" action="{% url 'dnc_remove' row.id %}">
                            {% csrf_token %}
                            <div class="modal-header">
                                <h5 class="modal-title">
                                    Take {{ row.first_name }} {{ row.last_name }} off the list?
                                </h5>
                                <button type="button" class="close" data-dismiss="modal"
                                        aria-label="Close">
                                    <span aria-hidden="true">&times;</span>
                                </button>
                            </div>
                            <div class="modal-body">
                                <div class="alert alert-warning" role="alert">
                                    Future data batches will be able to import this
                                    person again, and they can be called.
                                </div>
                                <label for="reason{{ row.id }}">
                                    Why are they coming off the list? (required)
                                </label>
                                <textarea class="form-control" id="reason{{ row.id }}"
                                          name="reason" rows="3" required
                                          placeholder="e.g. wrong number reported, added in error"></textarea>
                            </div>
                            <div class="modal-footer">
                                <button type="button" class="btn btn-secondary"
                                        data-dismiss="modal">Cancel</button>
                                <button type="submit" class="btn btn-danger">
                                    Take off the list
                                </button>
                            </div>
                        </form>
                    </div>
                </div>
            </div>
        {% endfor %}
```

- [ ] **Step 6: Run the tests to verify they pass**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: `Ran 20 tests` ... `OK`.

- [ ] **Step 7: Commit**

```bash
git add sales_app/views.py sales_app/urls.py templates/dnc_list.html sales_app/tests/test_dnc_admin.py
git commit -m "feat(265): the DNC remove view, reason enforced server-side

get_object_or_404 before the helper, because a conditional update cannot
tell 'no such row' from 'already removed' -- both return 0.

The reason textarea sits inside the modal's form. A field outside its form
submits nothing, and the failure would be silent and exactly wrong: the
admin types a reason, the row is removed, the audit column is blank.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>"
```

---

## Task 6: The restore view

**Files:**
- Modify: `sales_app/views.py` (append)
- Test: `sales_app/tests/test_dnc_admin.py` (append)

- [ ] **Step 1: Write the failing tests**

Append:

```python
class DncRestoreViewTests(DncScreenTestCase):
    def test_restore_puts_the_row_back(self):
        """Spec test 9, through the view."""
        row = make_row()
        self._post("dnc_remove", row.id, {"reason": "added in error"})

        response = self._post("dnc_restore", row.id)
        self.assertEqual(response.status_code, 302)

        row.refresh_from_db()
        self.assertIsNone(row.removed_at)
        self.assertEqual(row.removed_by, "")
        self.assertEqual(row.removal_reason, "")
        self.assertTrue(DncBlacklist.objects.active().filter(id=row.id).exists())

    def test_restoring_an_active_row_changes_nothing(self):
        row = make_row()
        self._post("dnc_restore", row.id)
        row.refresh_from_db()
        self.assertIsNone(row.removed_at)

    def test_an_unknown_row_is_a_404(self):
        response = self._post("dnc_restore", 99999999)
        self.assertEqual(response.status_code, 404)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: FAIL — `module 'sales_app.views' has no attribute 'dnc_restore'`.

- [ ] **Step 3: Write the implementation**

Append to the end of `sales_app/views.py`:

```python
@login_required
@permission_required("auth_app.can_manage_dnc", raise_exception=True)
@require_http_methods(["POST"])
def dnc_restore(request, row_id):
    """Put somebody back on the list after a mistaken removal.

    No reason required -- see restore_to_blacklist for why that asymmetry is
    deliberate.
    """
    row = get_object_or_404(DncBlacklist, id=row_id)
    who = f"{row.first_name} {row.last_name}".strip() or row.phone_raw or "That person"

    if restore_to_blacklist(row_id, restored_by=request.user.get_username()):
        messages.success(
            request,
            f"{who} is back on the Do Not Call list. Future data batches will "
            "exclude them again.",
        )
    else:
        messages.info(request, f"{who} was already on the list.")

    return redirect("dnc_list")
```

- [ ] **Step 4: Add the URL**

In `sales_app/urls.py`, immediately after the `dnc_remove` path:

```python
    path("dnc/<int:row_id>/restore/", views.dnc_restore, name="dnc_restore"),
```

- [ ] **Step 5: Add the Put-back form to the template**

In `templates/dnc_list.html`, replace the removed-table placeholder cell

```html
                                    {# Put-back form added in Task 6, with the view it posts to. #}
                                    <td class="text-right"></td>
```

with

```html
                                    <td class="text-right">
                                        <form method="post"
                                              action="{% url 'dnc_restore' row.id %}">
                                            {% csrf_token %}
                                            <button type="submit"
                                                    class="btn btn-sm btn-outline-secondary">
                                                Put back
                                            </button>
                                        </form>
                                    </td>
```

No confirm dialog, unlike Remove. Putting somebody back onto a do-not-call
list is the safe direction, and the operation is idempotent.

- [ ] **Step 6: Run the tests to verify they pass**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: `Ran 23 tests` ... `OK`.

If `reverse('dnc_restore')` raises, re-check Step 4 landed in
`sales_app/urls.py`.

- [ ] **Step 7: Commit**

```bash
git add sales_app/views.py sales_app/urls.py templates/dnc_list.html sales_app/tests/test_dnc_admin.py
git commit -m "feat(265): the DNC restore view

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>"
```

---

## Task 7: The permission gate

**Files:**
- Test: `sales_app/tests/test_dnc_admin.py` (append)

This task adds no production code — the decorators are already on all three
views. It exists because the gate is the single easiest thing here to ship
fake-green, and an untested gate is how EXSTNGIMPL-322 ended up with a
permission nobody has ever verified.

- [ ] **Step 1: Write the tests**

Append:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class DncPermissionGateTests(TestCase):
    """Spec test 10. A plain user, holding nothing, must be refused.

    SUPERUSERS BYPASS PERMISSION CHECKS ENTIRELY. Clicking through this screen
    as a superuser -- which is what the developer's own account is -- proves the
    page renders and proves nothing whatsoever about the gate. So this class
    deliberately does NOT reuse DncScreenTestCase: it builds a user with no
    permissions at all, and a second one who IS a superuser, to show the two
    answers differ.
    """

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        cls.nobody = AuthUser.objects.create_user(
            username="dncnobody",
            password="TestPass123!@#",
            email="dncnobody@example.com",
        )
        cls.superuser = AuthUser.objects.create_superuser(
            username="dncsuper",
            password="TestPass123!@#",
            email="dncsuper@example.com",
        )

    def setUp(self):
        self.client = Client()

    def _get_as(self, user):
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=user, name="default", confirmed=True
            )
            self.client.force_login(user)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.get(reverse("dnc_list"))

    def test_a_user_without_the_permission_is_refused(self):
        self.assertFalse(self.nobody.has_perm("auth_app.can_manage_dnc"))
        self.assertEqual(self._get_as(self.nobody).status_code, 403)

    def test_the_remove_endpoint_is_gated_too(self):
        """The page link being hidden is not a gate. The endpoint is."""
        row = make_row()
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=self.nobody, name="default", confirmed=True
            )
            self.client.force_login(self.nobody)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.post(
                reverse("dnc_remove", args=[row.id]), {"reason": "sneaking in"}
            )
        self.assertEqual(response.status_code, 403)
        row.refresh_from_db()
        self.assertIsNone(row.removed_at)

    def test_a_superuser_gets_in_without_the_permission_granted(self):
        """Not a feature request -- a warning, pinned so nobody is misled.

        This is exactly why test_a_user_without_the_permission_is_refused
        cannot be replaced by a click-through.
        """
        self.assertEqual(self._get_as(self.superuser).status_code, 200)
```

- [ ] **Step 2: Run the tests to verify they pass**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_dnc_admin
```
Expected: `Ran 26 tests` ... `OK`. Expect `WARNING django.request Forbidden
(Permission denied)` tracebacks in the output — those are the 403 assertions
working, exactly as in `test_elementix_permissions`.

- [ ] **Step 3: Commit**

```bash
git add sales_app/tests/test_dnc_admin.py
git commit -m "test(265): pin the can_manage_dnc gate against a non-superuser

Superusers bypass permission checks, so a click-through by the developer
proves nothing about the gate. EXSTNGIMPL-322's equivalent gate has still
never been exercised by a non-superuser; this one is, in both directions.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>"
```

---

## Task 8: Nav link and CI registration

**Files:**
- Modify: `templates/user_list.html:40-45`
- Modify: `.github/workflows/ci-cd.yml:167`

- [ ] **Step 1: Add the nav link**

In `templates/user_list.html`, inside `<ul class="navbar-nav ml-auto">`, after
the `can_access_bulk_pdf_generation` block and before the Review Queue item:

```html
                    {% if perms.auth_app.can_manage_dnc %}
                    <li class="nav-item">
                        <a class="nav-link" href="{% url 'dnc_list' %}">Do Not Call List</a>
                    </li>
                    {% endif %}
```

Unlike the Investor Search link, this one is **not** deliberately hidden — the
`perms` guard is the only thing concealing it, so granting the permission makes
it appear.

- [ ] **Step 2: Register the test module in CI**

In `.github/workflows/ci-cd.yml`, the module list is alphabetical.
`test_dnc_admin` sorts before `test_dnc_blacklist`, so insert it after
`test_disallowed_host_logging`:

```yaml
            sales_app.tests.test_disallowed_host_logging \
            sales_app.tests.test_dnc_admin \
            sales_app.tests.test_dnc_blacklist \
            sales_app.tests.test_dnc_capture \
            sales_app.tests.test_dnc_keys \
```

This is not bookkeeping. That list is hand-maintained and the omission is
invisible in a diff; `test_ci_test_registry.py` exists because 26 modules and
roughly 494 tests had never once run in CI.

- [ ] **Step 3: Verify the registry guard is satisfied**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test sales_app.tests.test_ci_test_registry
```
Expected: `OK`. A failure here names the module you forgot — that is the guard
doing its job, not a flake.

- [ ] **Step 4: Run the whole affected set**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py test \
  sales_app.tests.test_dnc_admin sales_app.tests.test_dnc_blacklist \
  sales_app.tests.test_dnc_capture sales_app.tests.test_dnc_keys \
  sales_app.tests.test_delete_client_cleanup \
  sales_app.tests.test_elementix_permissions \
  sales_app.tests.test_ci_test_registry
```
Expected: `OK`, with the 26 new tests included. Compare against the 44-test
baseline at the top of this plan: the count should rise to roughly 70, and
nothing that passed before may fail. A test that passed at baseline and fails
now is a regression caused by this branch, not a pre-existing Windows
encoding failure — those 14 live in other modules and are not in this set.

- [ ] **Step 5: Confirm no stray migration or template error**

Run:
```bash
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py check
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py makemigrations --check --dry-run
```
Expected: `System check identified no issues` and `No changes detected`.

- [ ] **Step 6: Commit**

```bash
git add templates/user_list.html .github/workflows/ci-cd.yml
git commit -m "feat(265): nav link for the DNC list, and register its tests in CI

The ci-cd.yml module list is hand-maintained and an omission is invisible
in a diff -- test_ci_test_registry exists because 494 tests once never ran.

Co-Authored-By: Claude Opus 5 (1M context) <noreply@anthropic.com>"
```

---

## Task 9: Manual verification in the browser

Two of this project's last three real defects were found by clicking, not by a
test — the page JavaScript has no coverage at all. The Bootstrap 4 modal is
exactly the kind of thing a `TestCase` cannot exercise: `assertContains` proves
the markup is on the page, not that the dialog opens or that the textarea
submits with the form.

- [ ] **Step 1: Start the server against the test database**

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' \
DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres \
DB_PASSWORD_FOR_AUTH='<test-db-password>' \
/c/Users/mamma/internal_sales_app/.venv/Scripts/python.exe manage.py runserver \
  127.0.0.1:8012 --noreload --insecure --settings=sales_app.local_settings
```

`--insecure` is required. Without it `runserver` with `DEBUG=False` serves no
static files and fails silently — Bootstrap still loads from the CDN, so the
page looks plausible while `styles.css` 404s. Four consecutive measurement
passes were once taken against a page in that state and every number was wrong.

Confirm before trusting anything you see:
```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8012/static/css/styles.css
```
Expected: `200`. Treat anything else as a hard stop.

- [ ] **Step 2: Check the five things only a browser can tell you**

1. The Remove modal **opens** (Bootstrap 4 JS is wired, `data-toggle` works).
2. Submitting it with the textarea empty is refused by the browser, and
   submitting whitespace is refused by the server with the error message.
3. A real removal moves the row from the upper table to the lower one and shows
   the reason in the "Reason given" column.
4. "Put back" moves it back up.
5. Searching `614-306-2213` finds the row whose stored phone is `6143062213`.

- [ ] **Step 3: Confirm the gate as a NON-superuser**

This is the step that cannot be skipped, and it is the reason this task exists
as well as Task 7. Create a plain user, do **not** grant the permission, log in
as them, and confirm `/dnc/` returns 403 and the nav link is absent. Then grant
`can_manage_dnc` and confirm both appear.

Your own account is a superuser and will see the page either way.

---

## Deploy (after review, not part of the plan's green state)

1. PR into `main`. `main` is not a deploy branch here.
2. Promote by cherry-picking onto a branch cut from `origin/beanstalk` — never
   develop on a branch cut from `beanstalk`, because a push there goes straight
   to production. Re-fetch immediately before pushing and again before merging:
   `main` moved three times during one previous session on this ticket.
3. Apply `auth_app/0009` **by hand** to the `django-internal-users` database.
   Deploys do not run migrations in this repo.
4. Verify by read-only SQL that `auth_permission` holds a `can_manage_dnc` row.
   If it does not, nobody can be granted it and the feature is inert.
5. Grant the permission to a group, and put somebody in that group.
6. Tell Salvador it is live and who can use it.

Steps 4–6 are the ones that get dropped. Shipping 1–3 and stopping means
reporting the ticket done while the developer dependency Salvador asked to
remove is still there.
