# CallTools Screen Pop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a parallel-dialed CallTools call connects, the agent's browser automatically opens that client's deal page in our portal.

**Architecture:** CallTools **Connectors** — not webhooks — are the trigger. A Connector is a button on the agent dashboard that fires a **client-side** HTTP request from the agent's own browser, and can be set to fire automatically when a call starts. Its URL templates fields from the contact record, so we point it at `https://<portal>/screen-pop/?user_id={goodloan_user_id}&phone={phone_number}`. Because the request comes from the agent's browser, it rides their existing `login_required` + 2FA portal session — no new API key, no unauthenticated endpoint exposing client financials, no webhook receiver to secure. The portal resolves the identifiers to one client and redirects to the existing `user_detail` page, so no deal-rendering logic is duplicated.

**Why not webhooks:** CallTools Automations and REST hooks fire on object *creation*, and a `Call` object is created ~30 seconds *after hangup*. They are structurally post-call and cannot drive a screen pop.

**Tech Stack:** Django 5.1 (no DRF in this project), PostgreSQL, `unittest`-style Django `TestCase`, CallTools REST API on silo `east-3.calltools.io`.

---

## Key Facts (verified live 2026-08-20, do not re-derive)

- **Silo is `east-3.calltools.io`.** The key in `.env` (`api_key=`) returns 401 on all six other silos including `app.calltools.io`.
- Auth header: `Authorization: Token <key>`. Rate limit **1000 requests/hour**. Trailing slash required.
- **202,577 contacts are already uploaded.** Phone format on both sides is identical E.164 `+1XXXXXXXXXX`; a 250-number sample matched prod 250/250.
- **CallTools contacts carry no link to our `user_id`.** 45 contact fields exist; the only custom ones are `spouse_name` and `monthly_saving`.
- In CallTools, "User" means **agent**. Naming our field `user_id` would be genuinely confusing — this plan uses **`goodloan_user_id`**.
- Connector URL templating is confirmed working on the existing Zillow button: `https://www.zillow.com/homes/{address},{city},{state},{zip_code}_rb/`.
- `/api/contacts/` supports `bulk_partial_update`, but it sets **one value across all selected contacts** — it cannot write a distinct id per row. The backfill therefore goes through CSV upload, not the API (202,577 individual PATCHes at 1000/hour would take 8.4 days).

## Landmines

- **`Users` is `managed = False`** and its field order is a **positional contract** (`_user_positional_data`). Do **not** add `primary_user_id` to the model to filter merged duplicates — that breaks the contract. Use `.extra(where=["primary_user_id IS NULL"])`, which is already the idiom in `views.py`.
- **Migration `0027` is taken** by the open Elementix branch (`0027_elementix_prospect.py`). This plan uses **`0028`**.
- **Prod migrations are applied by hand here** — deploys do not run them.
- `.env` `DB_*` points at the **production RDS**. Every test command below must run against the local test DB on **port 5433**.
- `settings.SECURE_SSL_REDIRECT` is True, so every authenticated HTTP test class needs `@override_settings(SECURE_SSL_REDIRECT=False)` or the middleware 301s the request before the view runs.

---

## File Structure

| File | Responsibility |
|---|---|
| `sales_app/screen_pop.py` (create) | Pure resolution logic: identifiers → one client, many, or none. No HTTP, no rendering. Independently testable. |
| `sales_app/views.py` (modify) | Thin view: parse query params, call the resolver, redirect or render. |
| `sales_app/urls.py` (modify) | Route `/screen-pop/`. |
| `templates/screen_pop_choose.html` (create) | Disambiguation + unknown-number screen. |
| `sales_app/migrations/0029_users_phone_index.py` (create) | Index on `users.phone_number` for the fallback path. |
| `sales_app/management/commands/export_calltools_backfill.py` (create) | Generates the CSV that carries `goodloan_user_id` into CallTools. |
| `sales_app/tests/test_screen_pop.py` (create) | Resolver unit tests + view integration tests. |

---

## Task 1: Screen-pop resolver

**Files:**
- Create: `sales_app/screen_pop.py`
- Test: `sales_app/tests/test_screen_pop.py`

- [ ] **Step 1: Write the failing tests**

Create `sales_app/tests/test_screen_pop.py`:

```python
"""Resolver tests for the CallTools screen pop.

Needs a database: it creates rows in the unmanaged `users` table. Confirm
DB_HOST_FOR_TEST/DB_PORT_FOR_TEST point at the LOCAL test DB (port 5433) --
this repo's checked-in .env points DB_HOST at the production RDS.
"""

from django.db import connection
from django.test import TestCase

from sales_app.models import Users
from sales_app.screen_pop import resolve_screen_pop


def _make(first, last, phone, primary_user_id=None):
    """Create a Users row, optionally marked as a merged duplicate.

    `primary_user_id` is a real column on the `users` table but is
    deliberately NOT on the model -- adding it would break the positional
    data[] contract -- so it is set with raw SQL.
    """
    u = Users.objects.create(first_name=first, last_name=last, phone_number=phone)
    if primary_user_id is not None:
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE users SET primary_user_id = %s WHERE user_id = %s",
                [primary_user_id, u.user_id],
            )
    return u


class TestResolveScreenPop(TestCase):
    databases = ["default", "for_auth"]

    def test_user_id_wins_over_phone(self):
        target = _make("Ada", "Byron", "+12025550111")
        _make("Someone", "Else", "+12025550999")

        result = resolve_screen_pop(user_id=target.user_id, phone="+12025550999")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_blank_user_id_falls_back_to_phone(self):
        target = _make("Grace", "Hopper", "+12025550222")

        result = resolve_screen_pop(user_id="", phone="+12025550222")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_unresolvable_user_id_falls_back_to_phone(self):
        """A stale or mistyped id must not dead-end the agent mid-call."""
        target = _make("Alan", "Turing", "+12025550333")

        result = resolve_screen_pop(user_id=99999999, phone="+12025550333")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_phone_is_normalised_before_lookup(self):
        target = _make("Katherine", "Johnson", "+12025550444")

        result = resolve_screen_pop(user_id=None, phone="(202) 555-0444")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_two_people_on_one_number_is_ambiguous(self):
        a = _make("John", "Smith", "+12025550555")
        b = _make("Jane", "Smith", "+12025550555")

        result = resolve_screen_pop(user_id=None, phone="+12025550555")

        self.assertEqual(result.kind, "ambiguous")
        self.assertEqual(
            sorted(c.user_id for c in result.candidates), sorted([a.user_id, b.user_id])
        )

    def test_merged_duplicates_are_excluded(self):
        """The stale half of a merged pair often shows HIGHER savings, so it
        must never be what the agent sees."""
        live = _make("Joanna", "Felt", "+12025550666")
        _make("Joanna", "Felt", "+12025550666", primary_user_id=live.user_id)

        result = resolve_screen_pop(user_id=None, phone="+12025550666")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, live.user_id)

    def test_unknown_number(self):
        result = resolve_screen_pop(user_id=None, phone="+12025550777")

        self.assertEqual(result.kind, "unknown")
        self.assertEqual(result.phone, "+12025550777")

    def test_no_identifiers_at_all(self):
        result = resolve_screen_pop(user_id=None, phone=None)

        self.assertEqual(result.kind, "unknown")
        self.assertIsNone(result.phone)

    def test_unparseable_phone_is_unknown_not_a_crash(self):
        result = resolve_screen_pop(user_id=None, phone="anonymous")

        self.assertEqual(result.kind, "unknown")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```bash
DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433 python manage.py test sales_app.tests.test_screen_pop -v 2
```
Expected: FAIL with `ModuleNotFoundError: No module named 'sales_app.screen_pop'`

- [ ] **Step 3: Write the implementation**

Create `sales_app/screen_pop.py`:

```python
"""Resolve a CallTools screen pop to exactly one client.

CallTools fires a Connector from the agent's browser when a call starts,
passing whatever identifiers the contact record carries. `goodloan_user_id`
is exact; `phone_number` is the fallback for contacts uploaded before the
backfill and for inbound calls from numbers we have never dialled.

Kept free of HTTP and templates so the matching rules -- which is the part
that can silently show the wrong person's finances -- are directly testable.
"""

from dataclasses import dataclass, field

from sales_app.models import Users
from sales_app.utils.phone_utils import format_phone_for_storage


@dataclass
class PopResult:
    kind: str  # "match" | "ambiguous" | "unknown"
    user_id: int | None = None
    candidates: list = field(default_factory=list)
    phone: str | None = None


def _live_users():
    """Users excluding merged duplicates.

    `primary_user_id` is a real column but is deliberately absent from the
    Users model -- adding it would break the positional data[] contract that
    _user_positional_data depends on -- so it is filtered in SQL. Without
    this the agent can be shown the stale half of a merged pair, which in
    442 of 664 comparable pairs displays HIGHER savings than the live row.
    """
    return Users.objects.extra(where=["primary_user_id IS NULL"])


def resolve_screen_pop(user_id=None, phone=None):
    """Return a PopResult for the identifiers CallTools supplied.

    user_id is authoritative when it resolves. It may arrive blank (contact
    not yet backfilled) or stale, and neither must dead-end an agent who is
    already talking to someone, so both fall through to the phone match.
    """
    if user_id not in (None, ""):
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            uid = None
        if uid is not None:
            match = _live_users().filter(pk=uid).first()
            if match is not None:
                return PopResult(kind="match", user_id=match.user_id)

    if not phone:
        return PopResult(kind="unknown")

    normalised = format_phone_for_storage(phone)
    # format_phone_for_storage returns its input unchanged when it is not a
    # 10-digit US number, so verify rather than trust it.
    if not normalised.startswith("+1") or len(normalised) != 12:
        return PopResult(kind="unknown")

    candidates = list(_live_users().filter(phone_number=normalised)[:10])

    if len(candidates) == 1:
        return PopResult(kind="match", user_id=candidates[0].user_id, phone=normalised)
    if len(candidates) > 1:
        return PopResult(kind="ambiguous", candidates=candidates, phone=normalised)
    return PopResult(kind="unknown", phone=normalised)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run:
```bash
DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433 python manage.py test sales_app.tests.test_screen_pop -v 2
```
Expected: `OK` — 9 tests pass.

- [ ] **Step 5: Commit**

```bash
git add sales_app/screen_pop.py sales_app/tests/test_screen_pop.py
git commit -m "feat(calltools): resolve a screen pop to one client"
```

---

## Task 2: The screen-pop view and route

**Files:**
- Modify: `sales_app/views.py` (append near `user_detail`)
- Modify: `sales_app/urls.py`
- Test: `sales_app/tests/test_screen_pop.py` (append)

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_screen_pop.py`:

```python
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

User = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False)
class TestScreenPopView(TestCase):
    """SECURE_SSL_REDIRECT is True in settings, so without the override
    SecurityMiddleware 301s every test-client request before the view runs."""

    databases = ["default", "for_auth"]

    def setUp(self):
        # auth_app.signals.log_user_login writes a NOT-NULL ip_address on every
        # login, and force_login builds a request with no REMOTE_ADDR.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = User.objects.create_user(
            username="agent", password="TestPass123!@#", email="agent@example.com"
        )
        self.client.force_login(self.staff)
        # Enforce2FAMiddleware redirects any authenticated user with no
        # confirmed OTP device to two_factor:setup.
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

        self.url = reverse("screen_pop")

    def test_requires_login(self):
        self.client.logout()
        resp = self.client.get(self.url, {"user_id": 1})
        self.assertIn(resp.status_code, (302, 403))
        if resp.status_code == 302:
            # Redirected to login, not bounced back to the pop itself.
            self.assertNotIn("/screen-pop/?", resp["Location"])

    def test_match_redirects_to_the_deal_page(self):
        target = _make("Ada", "Byron", "+12025551011")

        resp = self.client.get(self.url, {"user_id": target.user_id, "phone": ""})

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], reverse("user_detail", args=[target.user_id])
        )

    def test_phone_fallback_redirects(self):
        target = _make("Grace", "Hopper", "+12025551022")

        resp = self.client.get(self.url, {"user_id": "", "phone": "+12025551022"})

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], reverse("user_detail", args=[target.user_id])
        )

    def test_ambiguous_renders_a_chooser_listing_both(self):
        a = _make("John", "Smith", "+12025551033")
        b = _make("Jane", "Smith", "+12025551033")

        resp = self.client.get(self.url, {"phone": "+12025551033"})

        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "screen_pop_choose.html")
        body = resp.content.decode()
        self.assertIn(reverse("user_detail", args=[a.user_id]), body)
        self.assertIn(reverse("user_detail", args=[b.user_id]), body)

    def test_unknown_number_renders_the_chooser_with_no_candidates(self):
        resp = self.client.get(self.url, {"phone": "+12025551044"})

        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "screen_pop_choose.html")
        self.assertEqual(list(resp.context["candidates"]), [])
        self.assertIn("+1 (202) 555-1044", resp.content.decode())
```

- [ ] **Step 2: Run the tests to verify they fail**

Run:
```bash
DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433 python manage.py test sales_app.tests.test_screen_pop.TestScreenPopView -v 2
```
Expected: FAIL with `django.urls.exceptions.NoReverseMatch: Reverse for 'screen_pop' not found`

- [ ] **Step 3: Add the view**

Append to `sales_app/views.py`:

```python
@login_required
def screen_pop(request):
    """Land an agent on the right client when a CallTools call connects.

    CallTools fires this from the agent's own browser via a Connector, so the
    request carries their existing portal session -- there is no API key and
    no unauthenticated entry point to this data.

    A single match redirects to user_detail rather than rendering anything of
    its own: that page is already the deal view, and duplicating it would give
    the sales floor two versions of the same numbers.
    """
    result = resolve_screen_pop(
        user_id=request.GET.get("user_id"),
        phone=request.GET.get("phone"),
    )

    if result.kind == "match":
        return redirect("user_detail", user_id=result.user_id)

    return render(
        request,
        "screen_pop_choose.html",
        {
            "candidates": result.candidates,
            "phone_display": format_phone_for_display(result.phone),
            "is_ambiguous": result.kind == "ambiguous",
        },
    )
```

Add the imports at the top of `sales_app/views.py`, alongside the existing imports:

```python
from sales_app.screen_pop import resolve_screen_pop
from sales_app.utils.phone_utils import format_phone_for_display
```

Note: `format_phone_for_display` may already be imported in this module. Check before adding a duplicate import — run `grep -n "format_phone_for_display" sales_app/views.py` and only add the import if there is no existing one.

- [ ] **Step 4: Add the route**

In `sales_app/urls.py`, add this line immediately after the `path("health", ...)` entry:

```python
    path("screen-pop/", views.screen_pop, name="screen_pop"),
```

- [ ] **Step 5: Create the template**

Create `templates/screen_pop_choose.html`.

**This project has no template inheritance.** Verified 2026-08-21: there is not a single
`{% extends %}` in any of the 42 files under `templates/`, and no `base.html` or layout file
exists. Every page is a standalone document that repeats its own `<head>` and navbar — which is
why removing the Elementix nav link took edits to 8 separate navbars. Do **not** write
`{% extends "base.html" %}{% block content %}`; it raises `TemplateDoesNotExist`.

The convention to match is `templates/error.html` (the closest analogue — a small standalone page
whose only job is to route the user onward to `user_detail` or `user_list`): `{% load static %}`,
full `<!DOCTYPE html>`, **Bootstrap 4.5.0** from the CDN, then `{% static 'css/styles.css' %}`.

**Bootstrap 4, not 5.** The classes below are all BS4-valid. Do not reach for BS5 markup or the
BS5 JS API — mixing BS5 API into a BS4 page has already silently killed a Save button page-wide
in this repo once.

```html
{% load static %}
<!DOCTYPE html>
<html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Incoming call - GoodLoan Sales Portal</title>
        <link rel="stylesheet"
              href="https://stackpath.bootstrapcdn.com/bootstrap/4.5.0/css/bootstrap.min.css">
        <link rel="stylesheet" href="{% static 'css/styles.css' %}">
        <link rel="icon" type="image/x-icon" href="{% static 'favicon.ico' %}">
    </head>
    <body>
        <nav class="navbar navbar-expand-md navbar-light bg-light">
            <a class="navbar-brand" href="/">GoodLoan Sales Portal</a>
        </nav>

        <div class="container py-4" style="max-width: 640px;">
            {% if is_ambiguous %}
                <h4 class="mb-1">Two people share this number</h4>
                <p class="text-muted mb-4">{{ phone_display }} — pick whoever answered.</p>
                <div class="list-group">
                    {% for c in candidates %}
                        <a class="list-group-item list-group-item-action d-flex justify-content-between align-items-center"
                           href="{% url 'user_detail' c.user_id %}">
                            <span>
                                <strong>{{ c.first_name }} {{ c.last_name }}</strong><br>
                                <small class="text-muted">{{ c.city }}{% if c.city and c.state %}, {% endif %}{{ c.state }}</small>
                            </span>
                            <span class="text-muted">#{{ c.user_id }}</span>
                        </a>
                    {% endfor %}
                </div>
            {% else %}
                <h4 class="mb-1">No client on file for this number</h4>
                <p class="text-muted mb-4">
                    {% if phone_display %}{{ phone_display }}{% else %}No number was supplied by the dialer.{% endif %}
                </p>
                <a class="btn btn-primary" href="{% url 'add_new_client' %}">Add as a new client</a>
                <a class="btn btn-link" href="{% url 'user_list' %}">Search the portal</a>
            {% endif %}
        </div>
    </body>
</html>
```

No JS bundle: nothing on this page uses a Bootstrap JS component, so `error.html`'s
jQuery/Popper/Bootstrap `<script>` tags are deliberately omitted rather than copied.

`first_name`, `last_name`, `city`, `state` and `user_id` are all real fields on the `Users`
model (`sales_app/models.py:435-465`), so every variable above resolves.

- [ ] **Step 6: Run the tests to verify they pass**

Run:
```bash
DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433 python manage.py test sales_app.tests.test_screen_pop -v 2
```
Expected: `OK` — 14 tests pass.

- [ ] **Step 7: Commit**

```bash
git add sales_app/views.py sales_app/urls.py templates/screen_pop_choose.html sales_app/tests/test_screen_pop.py
git commit -m "feat(calltools): screen-pop endpoint for the dialer"
```

---

## Task 3: Index `users.phone_number`

The fallback path filters on `phone_number`, which has no index. Measured on production: a parallel sequential scan, **42ms**, spawning two extra workers per lookup. At 5–7 dialing lines per agent that is a lot of wasted database work for something that should be a single index probe.

**Re-measured read-only on production 2026-08-24** (`EXPLAIN ANALYZE`, 225,472 rows): **83.7ms
cold, 40–60ms warm**, still `Parallel Seq Scan`, `Workers Launched: 2`, ~75,157 rows discarded per
worker. Prod indexes on `users` are `users_pkey`, `users__first_name__last_name`, `idx_users_dedup`
— **no phone index**, so the original 42ms figure holds as the warm case and is the floor, not the
ceiling.

**Files:**
- Create: `sales_app/migrations/0029_users_phone_index.py`

- [ ] **Step 1: Write the migration**

Create `sales_app/migrations/0029_users_phone_index.py`:

```python
# CallTools screen pop: the phone fallback filters users.phone_number, which
# had no index -- a 42ms parallel seq scan on production, per pop.
#
# RunSQL, not AddIndex: Users is managed = False, so Django's schema editor
# no-ops index operations on it. Idempotent so it is safe to re-run, matching
# the pattern in 0022.
#
# NOT written CONCURRENTLY: migrations run inside a transaction here, and
# CREATE INDEX CONCURRENTLY cannot. See the deployment note below for the
# by-hand concurrent build to use against production.

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0028_users_zipcodefield"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                CREATE INDEX IF NOT EXISTS idx_users_phone_number
                ON users (phone_number);
            """,
            reverse_sql="""
                DROP INDEX IF EXISTS idx_users_phone_number;
            """,
        ),
    ]
```

**Dependency note — CORRECTED TWICE. Read the rule at the bottom, not the history.**

1. *As drafted:* depended on `0026_field_provenance_row_scope`, with a note to rename to `0029` if
   Elementix had merged. Wrong — that leaves `0027` and `0028` both descending from `0026`.
2. *Corrected 2026-08-24:* `0028_users_phone_index` depending on `0027_elementix_prospect`. Correct
   at the time, then **invalidated the same day** when PR #292 landed
   `0028_users_zipcodefield` on `beanstalk` — also off `0027`. Two `0028`s, two leaf nodes.
3. *Corrected 2026-08-25 (current):* **`0029_users_phone_index` depending on
   `0028_users_zipcodefield`.**

Two leaf nodes is not merely untidy, it **breaks the build**: `migrate` aborts with *"Conflicting
migrations detected; multiple leaf nodes in the migration graph"* before running anything, so
`build_and_test` fails on `beanstalk`, the `deploy` job is skipped, and **nobody can deploy
anything**. This has now cost blocked prod deploys once already (EXSTNGIMPL-323, ~4 hours).

**The rule for whoever picks this up:** the number is just the next free integer; what matters is
that `dependencies` names the **current single leaf on `beanstalk`** — not on your branch, and not
whatever this file says, since the leaf moves whenever someone else merges. Re-check it immediately
before opening the PR:

```bash
git fetch origin
git ls-tree --name-only origin/beanstalk sales_app/migrations/
```

Then confirm the merged graph has exactly one leaf:

```python
from django.db.migrations.loader import MigrationLoader
from django.db import connections
[n for n in MigrationLoader(connections["default"]).graph.leaf_nodes() if n[0] == "sales_app"]
# must be exactly one node
```

**A green PR check will NOT catch a collision** — PR CI tests the branch, not the merge result.
After merging, watch `gh run list --branch beanstalk`.

- [ ] **Step 2: Apply it to the local test database and confirm the index exists**

Run:
```bash
DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433 python manage.py test sales_app.tests.test_screen_pop -v 2
```
Expected: `OK`. The test runner applies migrations to the test DB, so a passing run means the SQL is valid.

- [ ] **Step 3: Commit**

```bash
git add sales_app/migrations/0029_users_phone_index.py
git commit -m "perf(calltools): index users.phone_number for the screen-pop fallback"
```

- [ ] **Step 4: Apply to production by hand — do NOT let a deploy do this**

Deploys here do not run migrations. Build the index concurrently so it does not lock the table against the live portal. Note this is deliberately **not** wrapped in the read-only guard used for investigation — it is a write:

```bash
export PGPASSWORD="$(grep -E '^DB_PASSWORD=' .env | cut -d= -f2-)"
psql -h "$(grep -E '^DB_HOST=' .env | cut -d= -f2-)" -U postgres -d goodloan -p 5432 \
  -c "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_users_phone_number ON users (phone_number);"
```

Then record it as applied so a later `migrate` does not try again:

```bash
psql -h "$(grep -E '^DB_HOST=' .env | cut -d= -f2-)" -U postgres -d goodloan -p 5432 \
  -c "INSERT INTO django_migrations (app, name, applied) VALUES ('sales_app', '0029_users_phone_index', NOW()) ON CONFLICT DO NOTHING;"
```

Verify the planner now uses it:

```bash
psql -h "$(grep -E '^DB_HOST=' .env | cut -d= -f2-)" -U postgres -d goodloan -p 5432 \
  -c "EXPLAIN ANALYZE SELECT user_id FROM users WHERE phone_number='+18137853999';"
```
Expected: an `Index Scan using idx_users_phone_number`, execution time under 1ms (was 42ms).

---

## Task 4: Generate the backfill CSV

> ### ✅ DONE 2026-08-26 — the shipped code differs from the snippet below in two ways
>
> `sales_app/management/commands/export_calltools_backfill.py` **is authoritative**; the code in
> Step 3 below is the original draft and was wrong twice:
>
> 1. **The phone guard.** The draft used `not normalised.startswith("+1") or len(normalised) != 12`
>    — the exact weak check the resolver already had to replace. `format_phone_for_storage` returns
>    its input **unchanged** when it cannot find 10 digits, so `"+1abcde12345"` (12 chars, starts
>    `+1`) passes and would ride into CallTools as a real number. The shipped command imports the
>    resolver's own `_PHONE_RE` and `_live_users` so the CSV and the pop cannot drift.
> 2. **`> calltools_backfill.csv` is unsafe on Windows.** PowerShell 5.1 redirection writes UTF-8
>    **with a BOM**, making the first header `﻿phone` so CallTools never matches that column.
>    Use the `--out` flag, which writes UTF-8 with no BOM and Unix line endings.
>
> **Output, generated against prod read-only:** 213,250 numbers — 207,489 with an id, **5,761 left
> blank as shared**. Verified: no BOM, no CRLF, 0 duplicate phones, 0 malformed, 0 non-numeric ids;
> and 500 sampled rows replayed through `resolve_screen_pop` against prod all resolved exactly as
> the file claims. **See Task 5's status note before uploading it — the account now has 0 contacts,
> which changes what an upload does.**

CallTools has no per-row bulk write — `bulk_partial_update` sets one value across every selected contact, and 202,577 individual PATCHes at 1000 requests/hour would take 8.4 days. The backfill therefore goes in as a CSV upload through the web interface, matching on phone.

Contacts whose number is shared by two live clients are deliberately left **blank**, so those calls fall through to the disambiguation screen instead of silently picking the wrong spouse.

**Files:**
- Create: `sales_app/management/commands/export_calltools_backfill.py`
- Test: `sales_app/tests/test_screen_pop.py` (append)

- [ ] **Step 1: Write the failing test**

Append to `sales_app/tests/test_screen_pop.py`:

```python
import csv
import io

from django.core.management import call_command


class TestExportCallToolsBackfill(TestCase):
    databases = ["default", "for_auth"]

    def _run(self):
        out = io.StringIO()
        call_command("export_calltools_backfill", stdout=out)
        out.seek(0)
        return list(csv.DictReader(out))

    def test_unique_number_gets_its_user_id(self):
        target = _make("Ada", "Byron", "+12025552011")

        rows = {r["phone"]: r for r in self._run()}

        self.assertEqual(rows["+12025552011"]["goodloan_user_id"], str(target.user_id))
        self.assertEqual(rows["+12025552011"]["first_name"], "Ada")

    def test_shared_number_is_emitted_blank(self):
        """Two live clients on one line: leave it unmapped so the pop asks
        the agent rather than guessing."""
        _make("John", "Smith", "+12025552022")
        _make("Jane", "Smith", "+12025552022")

        rows = [r for r in self._run() if r["phone"] == "+12025552022"]

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["goodloan_user_id"], "")

    def test_merged_duplicate_does_not_make_a_number_ambiguous(self):
        live = _make("Joanna", "Felt", "+12025552033")
        _make("Joanna", "Felt", "+12025552033", primary_user_id=live.user_id)

        rows = {r["phone"]: r for r in self._run()}

        self.assertEqual(rows["+12025552033"]["goodloan_user_id"], str(live.user_id))

    def test_rows_without_a_usable_phone_are_skipped(self):
        _make("No", "Phone", "")
        _make("Bad", "Phone", "12")

        phones = [r["phone"] for r in self._run()]

        self.assertNotIn("", phones)
        self.assertNotIn("12", phones)
```

- [ ] **Step 2: Run the test to verify it fails**

Run:
```bash
DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433 python manage.py test sales_app.tests.test_screen_pop.TestExportCallToolsBackfill -v 2
```
Expected: FAIL with `CommandError: Unknown command: 'export_calltools_backfill'`

- [ ] **Step 3: Write the command**

Create `sales_app/management/commands/export_calltools_backfill.py`:

```python
"""Emit the CSV that carries goodloan_user_id into CallTools contacts.

CallTools has no per-row bulk write -- bulk_partial_update sets one value
across every selected contact -- and 202,577 single PATCHes against a
1000/hour rate limit would take 8.4 days. So the link is established by
re-uploading a CSV and letting CallTools match on phone.

One row per distinct phone number. Numbers shared by two live clients are
emitted with a BLANK goodloan_user_id on purpose: the screen pop then falls
back to asking the agent which of the two answered, instead of silently
opening the wrong spouse's finances.

    python manage.py export_calltools_backfill > calltools_backfill.csv
"""

import csv
from collections import defaultdict

from django.core.management.base import BaseCommand

from sales_app.models import Users
from sales_app.utils.phone_utils import format_phone_for_storage

COLUMNS = ["phone", "first_name", "last_name", "goodloan_user_id"]


class Command(BaseCommand):
    help = "Export phone -> goodloan_user_id mapping for a CallTools CSV upload."

    def handle(self, *args, **options):
        # Django's OutputWrapper appends a newline to every write. csv already
        # terminates each row, so leave the ending empty or the file comes out
        # double-spaced.
        self.stdout.ending = ""

        by_phone = defaultdict(list)

        # primary_user_id is filtered in SQL, not on the model: adding the
        # field would break the positional data[] contract.
        rows = (
            Users.objects.extra(where=["primary_user_id IS NULL"])
            .exclude(phone_number__isnull=True)
            .exclude(phone_number="")
            .values_list("user_id", "first_name", "last_name", "phone_number")
            .iterator(chunk_size=2000)
        )

        for user_id, first, last, phone in rows:
            normalised = format_phone_for_storage(phone)
            if not normalised.startswith("+1") or len(normalised) != 12:
                continue
            by_phone[normalised].append((user_id, first, last))

        writer = csv.DictWriter(self.stdout, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()

        ambiguous = 0
        for phone, people in by_phone.items():
            user_id, first, last = people[0]
            shared = len(people) > 1
            if shared:
                ambiguous += 1
            writer.writerow(
                {
                    "phone": phone,
                    "first_name": first,
                    "last_name": last,
                    "goodloan_user_id": "" if shared else user_id,
                }
            )

        self.stderr.write(
            f"{len(by_phone)} numbers, {ambiguous} left blank as shared."
        )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run:
```bash
DB_HOST_FOR_TEST=127.0.0.1 DB_PORT_FOR_TEST=5433 python manage.py test sales_app.tests.test_screen_pop -v 2
```
Expected: `OK` — 18 tests pass.

- [ ] **Step 5: Commit**

```bash
git add sales_app/management/commands/export_calltools_backfill.py sales_app/tests/test_screen_pop.py
git commit -m "feat(calltools): export the goodloan_user_id backfill CSV"
```

- [ ] **Step 6: Generate the real file against production (read-only)**

```bash
# --out, NOT `>` -- PowerShell 5.1 redirection adds a BOM that breaks the header match.
python manage.py export_calltools_backfill --out calltools_backfill.csv
```
Actual, 2026-08-26: **`213250 numbers, 5761 left blank as shared.`** (The "roughly 207,000" figure
this step used to quote was the unique-id count, not the row count — every distinct number gets a
row, blank ones included.) The command only reads, but note it does hit the production RDS. Do **not** commit the CSV — it is client PII. Add it to `.gitignore` if it is not already covered.

---

## Task 5: Configure CallTools (manual, in the web interface)

None of this is code; it is account configuration that the code above depends on. Do it in this order.

> ### ⚠️ STATUS 2026-08-26 — THE ACCOUNT WAS REBUILT; RE-READ BEFORE STARTING
>
> Salvador (manager) rebuilt the CallTools account. Verified read-only against the API:
>
> - **Contacts are `0`** (were 202,577). **Steps 2 and 6 cannot run until contacts are re-loaded** —
>   there is nothing to match on and nothing to dial.
> - **The CSV is no longer an overlay.** It was written to match on phone and add an id to
>   *existing* contacts. Against an empty account an upload **creates** all 213,250 rows and becomes
>   the contact base — and it carries only phone/first/last/id, so address, city, state,
>   `spouse_name` and `monthly_saving` would be lost, with no age segmentation. **Do not upload it
>   until the contact source and segmentation are settled with Salvador.**
> - **A connector already exists**: `TEST TEAM>GOODLOAN` → `https://team.goodloan.ai/` (portal root,
>   `use_popup: False`, no auto-trigger). It is a shortcut button, not a screen pop. Step 3 below is
>   really "fix this one", not "create a new one".
> - `goodloan_user_id` still does **not** exist, so Step 1 is genuinely outstanding.
> - Campaigns are now **"Working Age Campaign 1"** and **"Retired Age Campaign 1"** — he is
>   segmenting by age, which the CSV does not encode.
>
> **The screen pop does not need any of this to work.** Phone alone resolves 206,724 numbers to
> exactly one live client; shared numbers get the chooser. Step 3's URL is the whole feature.
> The `goodloan_user_id` backfill is an accuracy upgrade for the ~6,700 shared lines, not a gate.
>
> **Re-verify phone formatting after any re-import.** The "250/250 sampled numbers matched our
> E.164" result was measured against the contact set that has since been deleted.

- [ ] **Step 1: Create the custom contact field**

In CallTools: **Data → Contacts → contact fields**, create:
- Name: `goodloan_user_id` (lowercase with underscores — CallTools requires this for field names)
- Data type: **Text** (not Integer — a blank must be allowed for shared numbers)
- **Filterable: enabled**

Verify it registered:
```bash
KEY=$(grep -E '^api_key' .env | sed -E 's/^api_key=//; s/^"//; s/"$//')
curl -s -H "Authorization: Token $KEY" \
  "https://east-3.calltools.io/api/contactfields/?page_size=max" \
  | python -c "import sys,json;print([f['name'] for f in json.load(sys.stdin)['results'] if 'goodloan' in f['name']])"
```
Expected: `['goodloan_user_id']`

- [ ] **Step 2: Upload the backfill CSV**

**Data → Contacts → Upload Contacts.** Map `phone` to the existing phone field and `goodloan_user_id` to the new field. Set duplicate detection to **by phone number**.

**Verify on a small slice first.** Cut the first 200 rows into their own file and upload that alone:

```bash
head -201 calltools_backfill.csv > calltools_backfill_sample.csv
```

Then confirm the field actually landed on existing contacts rather than creating duplicates:

```bash
KEY=$(grep -E '^api_key' .env | sed -E 's/^api_key=//; s/^"//; s/"$//')
curl -s -H "Authorization: Token $KEY" \
  "https://east-3.calltools.io/api/contacts/?page_size=1" \
  | python -c "import sys,json;r=json.load(sys.stdin);print('total contacts:',r['count']);print('sample field:',r['results'][0].get('goodloan_user_id'))"
```
Expected: **total contacts still 202,577** (not ~202,777 — a jump means it created new contacts instead of updating, so stop and switch duplicate handling to update-on-match before proceeding). Only upload the full file once the sample behaves.

- [ ] **Step 3: Create the Connector**

**The hostname is `team.goodloan.ai` — resolved 2026-08-26, do not re-derive.** It is **not in the repo** (`ALLOWED_HOSTS` comes from an EB environment variable); this is the command that produced it:

```bash
aws elasticbeanstalk describe-configuration-settings \
  --application-name goodloan-admin --environment-name goodloan-env5 \
  --query "ConfigurationSettings[0].OptionSettings[?OptionName=='ALLOWED_HOSTS'].Value" --output text
# team.goodloan.ai,goodloan-env5.eba-muumbdmu.us-east-1.elasticbeanstalk.com,goodloan.ai,www.goodloan.ai,www.team.goodloan.ai
```

**Integrations → Connectors**, new connector:
- Name: `GoodLoan Deal`
- URL: `https://team.goodloan.ai/screen-pop/?phone={phone}`
- Request type: **Get**
- Use popup: **enabled**, width 1200, height 900

> ⚠️ **CORRECTED 2026-08-26 — this step previously said `{phone_number}`, which is NOT A FIELD.**
> Verified against `/api/contactfields/` (45 fields): the real ones are **`phone`**, `phone2`,
> `phone_number_1`…`phone_number_5`, `home_phone_number` — there is no bare `phone_number`, so the
> old URL would have sent an unsubstituted literal and every pop would have missed.
>
> ⚠️ **`user_id={goodloan_user_id}` is also dropped from the URL above**, because that field does
> not exist on the account yet (Step 1). **Add it back only once Step 1 is actually done** —
> `?user_id={goodloan_user_id}&phone={phone}`. Leaving an undefined field in the URL risks a literal
> `{goodloan_user_id}` reaching the view, and the phone half resolves 206,724 numbers on its own.

Both identifiers are passed deliberately: `goodloan_user_id` is blank on shared numbers and on any contact not yet backfilled, and the view falls through to the phone match in both cases.

**Verify the template variables resolve.** Custom fields are flattened onto the contact record in the API, so `{goodloan_user_id}` is expected to substitute the same way `{address}` does on the existing Zillow button — but this is the one assumption in this plan that is not directly confirmed by the vendor docs. Test it before relying on it: temporarily point the connector URL at `https://httpbin.org/get?user_id={goodloan_user_id}&phone={phone_number}`, click the button on a contact, and read the echoed query string. If `{goodloan_user_id}` comes back literal rather than substituted, fall back to a phone-only URL (`?phone={phone_number}`) — the resolver already handles that path fully — and raise it with CallTools support.

- [ ] **Step 4: Set it to fire on call start**

Per the vendor docs, auto-triggering lives on the **user settings form**, not the connector itself. Edit each agent (`Vanessa.Cortes`, `Salvador`) and set the `GoodLoan Deal` connector to trigger automatically **when a call starts**.

- [ ] **Step 5: Assign it**

Under connector assignments, scope the button to the agent pool / campaign that will be dialing.

- [ ] **Step 6: Live smoke test**

Put one agent on a preview-mode campaign, dial one contact that has a `goodloan_user_id`, and confirm the popup lands on that client's deal page. Then dial one whose number is shared and confirm the chooser appears.

---

## Deployment

- [ ] **Step 1: Open a PR into `beanstalk`**

`beanstalk` is the branch that deploys; `main` does not. Note that a `main` PR runs no CI here.

- [ ] **Step 2: Apply the index to production by hand** (Task 3, Step 4) **before** the deploy, so the first pop is not a seq scan.

- [ ] **Step 3: After deploy, confirm the route is live**

```bash
curl -s -o /dev/null -w "%{http_code}\n" "https://PORTAL_HOST/screen-pop/?phone=+12025550000"
```
Expected: `302` to the login page — proof the route exists and is **not** publicly readable.

---

## Out of Scope

Deliberately not built here, and worth separate decisions:

- **A compact call-card view.** The pop lands on the full `user_detail` page. That is the right first move — it reuses the deal view the floor already knows and duplicates nothing — but a page built for a live call at 5–7 lines might want a stripped-down layout. Watch an agent use it before designing one.
- **Post-call disposition write-back** into our database. This is where webhooks *are* the correct tool (`/api/resthooksubscriptions/`, currently 0 configured), since the `Call` object is created after hangup.
- **Caller-ID capacity.** One caller ID is provisioned against 202,577 contacts; the vendor's own guidance is under 75 calls per number per day. Dialing this list at volume needs roughly 2,700 DIDs. This is a purchasing decision and blocks the dialing campaign, not this integration.
- **`channels_per_agent`.** Both campaigns are set to 3 and inactive. The 5–7 target interacts with the 3% abandonment rule; the vendor's guidance is to let the predictive dialer auto-adjust rather than pin it high. Confirm a safe ceiling with CallTools.
