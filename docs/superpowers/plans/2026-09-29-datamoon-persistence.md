# DataMoon Persistence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep every DataMoon lookup as a snapshot on the client record, show the newest one free on page load, and make the button the only thing that spends a vendor call.

**Architecture:** One new `managed=True` table, `datamoon_enrichments`, holding one row per vendor call. Allowlisted fields go into a JSON column so `mapping.py` stays the single source of truth for what we are willing to keep. `views.datamoon_enrich` writes a row; `views.user_detail` reads the newest one and renders it server-side. Nothing here touches the calculations pipeline, `financial_status`, or `users.fico`.

**Tech Stack:** Django 5.1, PostgreSQL, `django.test.TestCase`, existing `sales_app/utils/datamoon/` modules.

**Spec:** `docs/superpowers/specs/2026-09-29-datamoon-persistence-design.md`

---

## Before You Start

**Worktree:** `C:\Users\mamma\isa-datamoon-persist`, branch `feat/datamoon-persistence`.

**This branch is based on `fix/datamoon-port-to-main` (PR #431), not plain `main`.** `main` was missing the two DataMoon fixes that are live in production. If #431 is merged before you finish, rebase onto the new `main`. Do not rebase onto a `main` that lacks commits `6ce7cab9` and `3babef53` — you would silently reintroduce a template comment that renders onto every client detail page.

**The worktree has no `.env`.** It is gitignored and lives only in the main checkout. Copy it once:

```bash
cp /c/Users/mamma/internal_sales_app/.env /c/Users/mamma/isa-datamoon-persist/.env
```

⚠️ **That `.env` points `DB_HOST` at the live production RDS.** Only ever run `manage.py test` in this worktree. `manage.py migrate`, `shell`, `dbshell` and `runserver` all hit production. Tests are safe because `settings.py` points `TEST.NAME` at `DB_NAME_FOR_TEST` (`isa_test_db` on port 5433).

**Run tests with:**

```bash
cd /c/Users/mamma/isa-datamoon-persist && python manage.py test <module> --noinput -v 2
```

**`makemigrations --check` is already dirty on this repo.** There is pre-existing state drift for `FhaCalculation` that migration `0043` deliberately refused to carry. Do not "fix" it here.

---

## File Structure

| file | responsibility |
|---|---|
| `sales_app/models.py` | Add `DataMoonEnrichment`. One snapshot row per vendor call. |
| `sales_app/migrations/0044_datamoon_enrichment.py` | Create the table. Hand-checked, applied to prod and CI by hand. |
| `sales_app/utils/datamoon/mapping.py` | Add `classify()` — decides which of the three outcomes a payload is. Keeps the identity guard in the one module that owns it. |
| `sales_app/views.py` | `datamoon_enrich` writes the row; `user_detail` reads the newest and builds display rows. |
| `templates/user_detail.html` | Render the stored snapshot on load; button reads as a refresh. |
| `sales_app/tests/test_datamoon_persistence.py` | New module. Everything about storing and reading snapshots. |
| `sales_app/tests/test_datamoon_mapping.py` | Extend with `classify()` cases (no DB). |
| `.github/workflows/ci-cd.yml` | Register the new test module. |

---

### Task 1: The `classify()` outcome helper

`match_identity()` returns `None` both when the vendor found nobody and when it found somebody who is not our client. Those are different events and the table records them differently, so the distinction has to be made somewhere. It belongs in `mapping.py`, which the module docstring already calls "the only door into our database".

**Files:**
- Modify: `sales_app/utils/datamoon/mapping.py`
- Test: `sales_app/tests/test_datamoon_mapping.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_datamoon_mapping.py`:

```python
class ClassifyTests(SimpleTestCase):
    """Three outcomes, because 'we found nothing' is not 'we refused it'."""

    def test_no_identities_is_no_match(self):
        outcome, identity, vendor_first = mapping.classify(
            {"data": {"identities": []}}, "DAWN"
        )
        self.assertEqual(outcome, mapping.NO_MATCH)
        self.assertIsNone(identity)
        self.assertEqual(vendor_first, "")

    def test_a_matching_first_name_is_matched(self):
        payload = {"data": {"identities": [{"firstName": "Dawn", "data": {}}]}}
        outcome, identity, vendor_first = mapping.classify(payload, "DAWN")
        self.assertEqual(outcome, mapping.MATCHED)
        self.assertIsNotNone(identity)
        self.assertEqual(vendor_first, "Dawn")

    def test_a_different_person_at_the_address_is_rejected_not_absent(self):
        """The Lawson case. The vendor DID return a household."""
        payload = {"data": {"identities": [{"firstName": "Ronald", "data": {}}]}}
        outcome, identity, vendor_first = mapping.classify(payload, "VICTORIA")
        self.assertEqual(outcome, mapping.IDENTITY_REJECTED)
        self.assertIsNone(identity)
        self.assertEqual(vendor_first, "Ronald")

    def test_a_client_with_no_first_name_is_rejected_not_absent(self):
        payload = {"data": {"identities": [{"firstName": "Ronald", "data": {}}]}}
        outcome, _, _ = mapping.classify(payload, "")
        self.assertEqual(outcome, mapping.IDENTITY_REJECTED)
```

Check the top of the file: if it imports names directly rather than the module, add `from sales_app.utils.datamoon import mapping` and `from django.test import SimpleTestCase` as needed.

- [ ] **Step 2: Run the tests to verify they fail**

```bash
python manage.py test sales_app.tests.test_datamoon_mapping.ClassifyTests --noinput -v 2
```

Expected: FAIL — `AttributeError: module 'sales_app.utils.datamoon.mapping' has no attribute 'classify'`

- [ ] **Step 3: Implement `classify()`**

Add to `sales_app/utils/datamoon/mapping.py`, directly below `match_identity`:

```python
#: The three things a lookup can turn out to be. Stored verbatim on
#: DataMoonEnrichment.outcome.
MATCHED = "matched"
NO_MATCH = "no_match"
IDENTITY_REJECTED = "identity_rejected"


def classify(payload: dict, first_name: str | None) -> tuple[str, dict | None, str]:
    """What this lookup was: ``(outcome, identity, vendor_first_name)``.

    ``match_identity`` returns None for two different events and a snapshot
    must not conflate them. NO_MATCH means the vendor has no record of this
    household. IDENTITY_REJECTED means it returned one and the guard refused
    it -- the Lawson case, 1 of 5 real matches on 2026-09-28. Collapsing the
    second into the first would destroy the only evidence that the guard fired.

    ``vendor_first_name`` is what the vendor called the person. It is recorded
    for auditing the guard and is never sent to the rep: which other human
    lives at that address is a third-party disclosure.
    """
    identities = ((payload or {}).get("data") or {}).get("identities") or []
    if not identities:
        return NO_MATCH, None, ""

    identity = match_identity(payload, first_name)
    if identity is None:
        return IDENTITY_REJECTED, None, str(identities[0].get("firstName") or "")

    return MATCHED, identity, str(identity.get("firstName") or "")
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_datamoon_mapping --noinput -v 2
```

Expected: PASS, and the pre-existing tests in that module still pass.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/datamoon/mapping.py sales_app/tests/test_datamoon_mapping.py
git commit -m "feat(datamoon): classify a lookup as matched, absent or refused"
```

---

### Task 2: The model and its migration

**Files:**
- Modify: `sales_app/models.py`
- Create: `sales_app/migrations/0044_datamoon_enrichment.py`
- Create: `sales_app/tests/test_datamoon_persistence.py`

- [ ] **Step 1: Write the failing test**

Create `sales_app/tests/test_datamoon_persistence.py`:

```python
"""Storing DataMoon lookups as snapshots on the client record.

What matters here is what the table REFUSES to hold: no ECOA-sensitive field
ever reaches a stored row, and no row is written for a call we never made.

The vendor is never contacted -- transport is patched at the client boundary.
"""

from django.test import TestCase

from sales_app.models import DataMoonEnrichment


class ModelTests(TestCase):
    def test_a_snapshot_round_trips(self):
        row = DataMoonEnrichment.objects.create(
            user_id=900101,
            looked_up_by="dm-rep",
            outcome=DataMoonEnrichment.Outcome.MATCHED,
            fields={"homeValue": 281200, "veteranHh": 0},
            dnc=["2298544348"],
            matched_first_name="Dawn",
        )
        stored = DataMoonEnrichment.objects.get(pk=row.pk)
        self.assertEqual(stored.fields["homeValue"], 281200)
        self.assertEqual(stored.dnc, ["2298544348"])
        self.assertIsNotNone(stored.looked_up_at)

    def test_two_lookups_of_one_client_are_two_rows(self):
        for value in (281200, 295000):
            DataMoonEnrichment.objects.create(
                user_id=900102,
                looked_up_by="dm-rep",
                outcome=DataMoonEnrichment.Outcome.MATCHED,
                fields={"homeValue": value},
            )
        self.assertEqual(
            DataMoonEnrichment.objects.filter(user_id=900102).count(), 2
        )

    def test_the_table_holds_no_foreign_keys(self):
        """users lives in an unmanaged table and auth lives in another
        database. Both relations have to be plain columns."""
        relations = [
            f.name
            for f in DataMoonEnrichment._meta.get_fields()
            if f.is_relation
        ]
        self.assertEqual(relations, [])
```

- [ ] **Step 2: Run it to verify it fails**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence --noinput -v 2
```

Expected: FAIL — `ImportError: cannot import name 'DataMoonEnrichment' from 'sales_app.models'`

- [ ] **Step 3: Add the model**

Append to `sales_app/models.py`:

```python
class DataMoonEnrichment(models.Model):
    """One DataMoon lookup of one client, kept as a snapshot.

    A snapshot per call rather than a row per client: the vendor overwrites
    its own view of a household, so a figure we do not store is a figure lost
    for good. That is the EXSTNGIMPL-312 lesson, where the property vendor
    keeps only the current value.

    NOTHING HERE FEEDS THE CALCULATIONS PIPELINE. These are marketing
    estimates -- the credit figure was wrong by 88 points on one of the five
    real clients checked on 2026-09-28 -- and they sit beside the client's
    real figures, never in them. In particular nothing here goes near
    users.fico.

    managed=True on purpose: the unmanaged tables in this app drift from
    Django's view of them silently, and that drift once failed five straight
    CI runs with nothing wrong in the feature under test.

    `user_id` is a plain integer, not a ForeignKey. `users` is managed=False
    and belongs to the calculations pipeline; thirteen existing tables in this
    app reference a client this way.

    `looked_up_by` is a username STRING, not a ForeignKey to AUTH_USER_MODEL.
    The auth tables live in `django-internal-users`, a separate database, so
    the generated `REFERENCES internal_user (...)` fails on production with
    `relation "internal_user" does not exist`. Under TESTING both aliases
    point at one database with no routers, so a FK here passes the whole suite
    and CI and only breaks at `migrate` time against prod. See
    `ApiCallLedger.created_by`. Guarded by
    `test_db_router.NoCrossDatabaseRelationTests`.

    The raw vendor payload is deliberately NOT stored. It carries the
    ECOA-sensitive fields `mapping.ALLOWED_DATA_FIELDS` strips on purpose, and
    persisting it would be a backdoor around our own allowlist.
    """

    class Outcome(models.TextChoices):
        MATCHED = "matched", "Matched"
        NO_MATCH = "no_match", "No match"
        IDENTITY_REJECTED = "identity_rejected", "Identity rejected"

    id = models.BigAutoField(primary_key=True)
    user_id = models.IntegerField(db_index=True, help_text="FK to users.user_id")
    looked_up_at = models.DateTimeField(auto_now_add=True, db_index=True)
    looked_up_by = models.CharField(
        max_length=254,
        help_text=(
            "Username of the rep who ran the lookup. A STRING, not a "
            "ForeignKey -- internal_user lives in the django-internal-users "
            "database, so Postgres cannot enforce a FK to it from goodloan."
        ),
    )
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    fields = models.JSONField(
        default=dict,
        blank=True,
        help_text="Exactly what mapping.enrichment_fields() returned. Allowlisted only.",
    )
    dnc = models.JSONField(
        default=list,
        blank=True,
        help_text="Numbers the vendor flags Do-Not-Call.",
    )
    matched_first_name = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text=(
            "The first name the vendor returned. Recorded to audit the "
            "identity guard; never shown to a rep."
        ),
    )

    class Meta:
        managed = True
        db_table = "datamoon_enrichments"
        indexes = [
            models.Index(
                fields=["user_id", "-looked_up_at"],
                name="idx_datamoon_user_recent",
            )
        ]
```

- [ ] **Step 4: Write the migration by hand**

Create `sales_app/migrations/0044_datamoon_enrichment.py`:

```python
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0043_elementix_prospect_promotion"),
    ]

    # Hand-written. `makemigrations` also wants a state-only
    # CreateModel(FhaCalculation, managed=False) for pre-existing drift
    # unrelated to this work -- 0043 refused to carry it for the same reason
    # and that refusal is why `makemigrations --check` is already dirty here.
    # This migration is applied to production BY HAND, so it must describe
    # only what it actually does.

    operations = [
        migrations.CreateModel(
            name="DataMoonEnrichment",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "user_id",
                    models.IntegerField(
                        db_index=True, help_text="FK to users.user_id"
                    ),
                ),
                ("looked_up_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("looked_up_by", models.CharField(max_length=254)),
                ("outcome", models.CharField(max_length=20)),
                ("fields", models.JSONField(blank=True, default=dict)),
                ("dnc", models.JSONField(blank=True, default=list)),
                (
                    "matched_first_name",
                    models.CharField(blank=True, default="", max_length=100),
                ),
            ],
            options={
                "db_table": "datamoon_enrichments",
                "managed": True,
            },
        ),
        migrations.AddIndex(
            model_name="datamoonenrichment",
            index=models.Index(
                fields=["user_id", "-looked_up_at"], name="idx_datamoon_user_recent"
            ),
        ),
    ]
```

- [ ] **Step 5: Verify the migration matches the model**

```bash
python manage.py makemigrations sales_app --check --dry-run
```

Expected: it still reports the pre-existing `FhaCalculation` state drift, and **nothing about `DataMoonEnrichment`**. If it wants to change `DataMoonEnrichment`, the hand-written migration disagrees with the model — fix the migration, not the model.

- [ ] **Step 6: Create the table in the local test database**

⚠️ **Do NOT run `python manage.py migrate`.** `DB_NAME`/`DB_HOST` in this `.env` are the live production RDS, so `migrate` would alter production. The test runner is `PreserveDBTestRunner`, which forces `keepdb=True` against the long-lived `isa_test_db`, so a new table has to be put there directly — and only there.

Get the SQL:

```bash
python manage.py sqlmigrate sales_app 0044
```

Apply it with an explicit guard on which database you are connected to:

```python
# scratchpad/apply_0044_to_test_db.py
import os, psycopg2
from decouple import config

name = config("DB_NAME_FOR_TEST")
assert name != config("DB_NAME"), "refusing to touch the production database"
assert "test" in name, f"unexpected target {name!r}"

conn = psycopg2.connect(
    dbname=name,
    user=config("DB_USER_FOR_TEST"),
    password=config("DB_PASSWORD_FOR_TEST"),
    host=config("DB_HOST_FOR_TEST"),
    port=config("DB_PORT", default="5432"),
)
conn.autocommit = True
with conn.cursor() as cur:
    cur.execute(open("scratchpad/0044.sql").read())
    cur.execute("SELECT to_regclass('public.datamoon_enrichments')")
    print("table:", cur.fetchone()[0])
```

Save the `sqlmigrate` output to `scratchpad/0044.sql` first. Expected final line: `table: datamoon_enrichments`. If it prints `None`, the SQL did not apply and every test in this plan will fail on a missing relation.

Never run `manage.py migrate` against the shared test database either — that is a separate recurring trap with its own history in this repo.

- [ ] **Step 7: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence --noinput -v 2
```

Expected: PASS, 3 tests.

- [ ] **Step 8: Commit**

```bash
git add sales_app/models.py sales_app/migrations/0044_datamoon_enrichment.py sales_app/tests/test_datamoon_persistence.py
git commit -m "feat(datamoon): a table for enrichment snapshots"
```

---

### Task 3: Write a row on every vendor call

**Files:**
- Modify: `sales_app/views.py` (`datamoon_enrich`, currently at `sales_app/views.py:10861`)
- Test: `sales_app/tests/test_datamoon_persistence.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_datamoon_persistence.py`. The `setUp` and helpers are copied from `test_datamoon_view.py` deliberately — read that file's versions and keep them identical rather than importing, so a change there cannot silently alter what this module proves.

```python
import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import Users

WIKLE_PAYLOAD = {
    "success": True,
    "data": {
        "identities": [
            {
                "firstName": "Dawn",
                "lastName": "Wikle",
                "data": {
                    "homeValue": 281200,
                    "veteranHh": 0,
                    "creditMidpoints": 675,
                    "gender": "Female",
                    "maritalStatus": "Married",
                    "age": 61,
                },
                "phones": [{"phone": "2298544348", "dnc": True}],
            }
        ]
    },
}

LAWSON_PAYLOAD = {
    "success": True,
    "data": {
        "identities": [
            {
                "firstName": "Ronald",
                "lastName": "Lawson",
                "data": {"homeValue": 725800},
                "phones": [],
            }
        ]
    },
}

EMPTY_PAYLOAD = {"success": True, "data": {"identities": []}}


@override_settings(SECURE_SSL_REDIRECT=False)
class WriteTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        rep = get_user_model().objects.create_user(
            username="dm-rep", password="Str0ngPass!234"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        patch = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        patch.start()
        self.addCleanup(patch.stop)

    def _client_row(self, user_id, first, last, phone="+12298544348"):
        Users.objects.create(
            user_id=user_id,
            first_name=first,
            last_name=last,
            phone_number=phone,
            email=f"{first}.{last}@example.com".lower(),
            address="106 SHERRY LN",
            city="NASHVILLE",
            state="GA",
            zip_code=31639,
        )

    def _post(self, user_id, payload):
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            return_value=payload,
        ):
            return self.client.post(reverse("datamoon_enrich", args=(user_id,)))

    def test_a_match_is_stored_with_the_rep_who_ran_it(self):
        self._client_row(900201, "DAWN", "WIKLE")
        self._post(900201, WIKLE_PAYLOAD)

        row = DataMoonEnrichment.objects.get(user_id=900201)
        self.assertEqual(row.outcome, DataMoonEnrichment.Outcome.MATCHED)
        self.assertEqual(row.fields["homeValue"], 281200)
        self.assertEqual(row.dnc, ["2298544348"])
        self.assertEqual(row.matched_first_name, "Dawn")
        self.assertEqual(row.looked_up_by, "dm-rep")

    def test_a_stored_row_never_holds_an_ecoa_field(self):
        """Persistence must not become a way around the allowlist.

        The payload above deliberately carries gender, maritalStatus and age.
        """
        self._client_row(900202, "DAWN", "WIKLE")
        self._post(900202, WIKLE_PAYLOAD)

        stored = DataMoonEnrichment.objects.get(user_id=900202).fields
        for banned in ("gender", "maritalStatus", "age", "birthYear", "education"):
            self.assertNotIn(banned, stored)

    def test_a_miss_is_stored_so_we_do_not_pay_twice_to_learn_it(self):
        self._client_row(900203, "DAWN", "WIKLE")
        self._post(900203, EMPTY_PAYLOAD)

        row = DataMoonEnrichment.objects.get(user_id=900203)
        self.assertEqual(row.outcome, DataMoonEnrichment.Outcome.NO_MATCH)
        self.assertEqual(row.fields, {})
        self.assertEqual(row.matched_first_name, "")

    def test_a_refused_identity_is_stored_as_refused_not_as_absent(self):
        self._client_row(900204, "VICTORIA", "LAWSON")
        response = self._post(900204, LAWSON_PAYLOAD)

        row = DataMoonEnrichment.objects.get(user_id=900204)
        self.assertEqual(row.outcome, DataMoonEnrichment.Outcome.IDENTITY_REJECTED)
        self.assertEqual(row.matched_first_name, "Ronald")
        self.assertEqual(row.fields, {})
        # The rep is still told nothing about who else lives there.
        self.assertFalse(json.loads(response.content)["matched"])
        self.assertNotIn("Ronald", response.content.decode())

    def test_two_lookups_leave_the_first_snapshot_alone(self):
        self._client_row(900205, "DAWN", "WIKLE")
        self._post(900205, WIKLE_PAYLOAD)
        moved = json.loads(json.dumps(WIKLE_PAYLOAD))
        moved["data"]["identities"][0]["data"]["homeValue"] = 295000
        self._post(900205, moved)

        values = list(
            DataMoonEnrichment.objects.filter(user_id=900205)
            .order_by("id")
            .values_list("fields", flat=True)
        )
        self.assertEqual([v["homeValue"] for v in values], [281200, 295000])
```

- [ ] **Step 2: Run them to verify they fail**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence.WriteTests --noinput -v 2
```

Expected: FAIL — `DataMoonEnrichment.DoesNotExist: DataMoonEnrichment matching query does not exist.`

- [ ] **Step 3: Rewrite the tail of `datamoon_enrich`**

In `sales_app/views.py`, replace everything from `identity = datamoon_mapping.match_identity(...)` to the end of the function with:

```python
    outcome, identity, vendor_first_name = datamoon_mapping.classify(
        payload, client_row.first_name
    )
    fields = datamoon_mapping.enrichment_fields(identity) if identity else {}
    dnc = datamoon_mapping.dnc_numbers(identity) if identity else []

    # One row per vendor call, misses included. A miss is information: without
    # it we would pay again to rediscover the same nothing.
    DataMoonEnrichment.objects.create(
        user_id=user_id,
        looked_up_by=request.user.username,
        outcome=outcome,
        fields=fields,
        dnc=dnc,
        matched_first_name=vendor_first_name,
    )

    if outcome != datamoon_mapping.MATCHED:
        # Deliberately does not say "we found someone else at this address" --
        # that is a disclosure about a third party the rep has no business
        # with. The stored row keeps the distinction; the response does not.
        return JsonResponse({"matched": False})

    return JsonResponse(
        {
            "matched": True,
            "fields": fields,
            # Labels and Yes/No come from the server: templates/ is policed for
            # hardcoded program words and "Veteran in household" is one.
            "rows": datamoon_mapping.display_rows(fields),
            "dnc": dnc,
        }
    )
```

Update the function's docstring: the line "nothing stored -- the result is rendered and discarded" is now false. Replace that sentence with:

```
    Every call writes one DataMoonEnrichment snapshot, misses included. The
    rows sit beside the client's figures and never enter the calculations
    pipeline.
```

Add the import at the top of `views.py` alongside the other model imports:

```python
from sales_app.models import DataMoonEnrichment
```

Check how models are already imported in that file and follow it — if there is a single grouped `from sales_app.models import (...)`, add the name to that tuple instead of writing a second import.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence --noinput -v 2
```

Expected: PASS, 8 tests.

- [ ] **Step 5: Run the existing view tests — nothing may regress**

```bash
python manage.py test sales_app.tests.test_datamoon_view sales_app.tests.test_datamoon_mapping sales_app.tests.test_datamoon_client --noinput -v 2
```

Expected: PASS. `test_datamoon_view` asserts the old response shape; if it fails, the response contract changed and that is a bug in Step 3, not a stale test.

- [ ] **Step 6: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_datamoon_persistence.py
git commit -m "feat(datamoon): store every lookup as a snapshot"
```

---

### Task 4: No call means no row

The three paths that return before the vendor is reached must leave the table untouched. A row for a call we never made would misrepresent a non-event as a result.

**Files:**
- Test only: `sales_app/tests/test_datamoon_persistence.py`

- [ ] **Step 1: Write the failing tests**

Append to `WriteTests`:

```python
    def test_no_phone_on_file_writes_nothing(self):
        self._client_row(900301, "DAWN", "WIKLE", phone="")
        response = self.client.post(reverse("datamoon_enrich", args=(900301,)))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(DataMoonEnrichment.objects.filter(user_id=900301).exists())

    def test_a_spent_quota_writes_nothing(self):
        self._client_row(900302, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            side_effect=DataMoonQuotaError(),
        ):
            response = self.client.post(reverse("datamoon_enrich", args=(900302,)))
        self.assertEqual(response.status_code, 429)
        self.assertFalse(DataMoonEnrichment.objects.filter(user_id=900302).exists())

    def test_a_vendor_failure_writes_nothing(self):
        self._client_row(900303, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone",
            side_effect=DataMoonError("boom"),
        ):
            response = self.client.post(reverse("datamoon_enrich", args=(900303,)))
        self.assertEqual(response.status_code, 502)
        self.assertFalse(DataMoonEnrichment.objects.filter(user_id=900303).exists())
```

Add to the module imports:

```python
from sales_app.utils.datamoon.errors import DataMoonError, DataMoonQuotaError
```

- [ ] **Step 2: Run them**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence.WriteTests --noinput -v 2
```

Expected: **PASS immediately.** Task 3 put the `create()` after all three early returns, so these already hold. They are here because that ordering is the behaviour, and without a test the next edit can quietly move the write above a return. If any of the three FAILS, move the `create()` call below every early return.

- [ ] **Step 3: Commit**

```bash
git add sales_app/tests/test_datamoon_persistence.py
git commit -m "test(datamoon): a call we never made leaves no row"
```

---

### Task 5: Show the newest snapshot on page load

**Files:**
- Modify: `sales_app/views.py` (`user_detail`, render at `sales_app/views.py:2898`)
- Test: `sales_app/tests/test_datamoon_persistence.py`

- [ ] **Step 1: Write the failing tests**

Append a new class to `sales_app/tests/test_datamoon_persistence.py`:

```python
@override_settings(SECURE_SSL_REDIRECT=False)
class ReadTests(TestCase):
    databases = ["default", "for_auth"]

    setUp = WriteTests.setUp
    _client_row = WriteTests._client_row

    def test_the_newest_snapshot_reaches_the_page(self):
        self._client_row(900401, "DAWN", "WIKLE")
        for value in (281200, 295000):
            DataMoonEnrichment.objects.create(
                user_id=900401,
                looked_up_by="dm-rep",
                outcome=DataMoonEnrichment.Outcome.MATCHED,
                fields={"homeValue": value},
            )
        response = self.client.get(reverse("user_detail", args=(900401,)))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["datamoon_snapshot"].fields["homeValue"], 295000
        )

    def test_rows_are_built_on_the_server_with_their_labels(self):
        self._client_row(900402, "DAWN", "WIKLE")
        DataMoonEnrichment.objects.create(
            user_id=900402,
            looked_up_by="dm-rep",
            outcome=DataMoonEnrichment.Outcome.MATCHED,
            fields={"homeValue": 281200, "veteranHh": 1},
        )
        response = self.client.get(reverse("user_detail", args=(900402,)))
        by_label = {r["label"]: r["value"] for r in response.context["datamoon_rows"]}
        self.assertEqual(by_label["Est. home value"], 281200)
        self.assertEqual(by_label["Veteran in household"], "Yes")

    def test_a_client_never_looked_up_gets_no_snapshot(self):
        self._client_row(900403, "DAWN", "WIKLE")
        response = self.client.get(reverse("user_detail", args=(900403,)))
        self.assertIsNone(response.context["datamoon_snapshot"])
        self.assertEqual(response.context["datamoon_rows"], [])

    def test_a_refused_snapshot_shows_no_figures(self):
        self._client_row(900404, "VICTORIA", "LAWSON")
        DataMoonEnrichment.objects.create(
            user_id=900404,
            looked_up_by="dm-rep",
            outcome=DataMoonEnrichment.Outcome.IDENTITY_REJECTED,
            matched_first_name="Ronald",
        )
        response = self.client.get(reverse("user_detail", args=(900404,)))
        self.assertEqual(response.context["datamoon_rows"], [])
        self.assertNotIn("Ronald", response.content.decode())

    def test_opening_a_client_page_never_calls_the_vendor(self):
        self._client_row(900405, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.datamoon_client.get_data_by_phone"
        ) as called:
            self.client.get(reverse("user_detail", args=(900405,)))
        called.assert_not_called()
```

- [ ] **Step 2: Run them to verify they fail**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence.ReadTests --noinput -v 2
```

Expected: FAIL — `KeyError: 'datamoon_snapshot'`

- [ ] **Step 3: Add the read to `user_detail`**

In `sales_app/views.py`, immediately before `return render(request, template_name="user_detail.html", context=context)` at line 2898:

```python
        # The newest DataMoon snapshot, rendered free. Opening a client page
        # must never spend a vendor call -- the button is the only thing that
        # does. Ordered by id as well as time because auto_now_add gives two
        # rows written in the same second an identical timestamp.
        snapshot = (
            DataMoonEnrichment.objects.filter(user_id=user_id)
            .order_by("-looked_up_at", "-id")
            .first()
        )
        context["datamoon_snapshot"] = snapshot
        context["datamoon_rows"] = (
            datamoon_mapping.display_rows(snapshot.fields)
            if snapshot and snapshot.outcome == DataMoonEnrichment.Outcome.MATCHED
            else []
        )
        # These are marketing estimates. The dot says so without naming the
        # source -- see sales_app/provenance.py.
        context["datamoon_dot"] = provenance.ESTIMATED
```

Confirm `provenance` and `datamoon_mapping` are imported in `views.py`; `datamoon_mapping` already is. Add `from sales_app import provenance` if absent, matching the file's existing import style.

⚠️ `user_detail` has more than one `return render(...)`. Put this on the path that renders `user_detail.html` at line 2898 only. The Elementix branch returns a `redirect()` earlier and must not be touched.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence --noinput -v 2
```

Expected: PASS, 16 tests.

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_datamoon_persistence.py
git commit -m "feat(datamoon): show the newest snapshot on the client page"
```

---

### Task 6: Render it, and make the button a refresh

**Files:**
- Modify: `templates/user_detail.html` (button at line ~695, result div at ~701)
- Test: `sales_app/tests/test_datamoon_persistence.py`

- [ ] **Step 1: Write the failing tests**

Append to `ReadTests`:

```python
    def test_the_page_shows_the_stored_figures(self):
        self._client_row(900501, "DAWN", "WIKLE")
        DataMoonEnrichment.objects.create(
            user_id=900501,
            looked_up_by="dm-rep",
            outcome=DataMoonEnrichment.Outcome.MATCHED,
            fields={"homeValue": 281200},
            dnc=["2298544348"],
        )
        body = self.client.get(reverse("user_detail", args=(900501,))).content.decode()
        self.assertIn("Est. home value", body)
        self.assertIn("281200", body)
        self.assertIn("2298544348", body)
        self.assertIn("Marketing estimates", body)

    def test_the_button_offers_a_refresh_once_a_snapshot_exists(self):
        self._client_row(900502, "DAWN", "WIKLE")
        before = self.client.get(reverse("user_detail", args=(900502,))).content.decode()
        self.assertIn("Look up household data", before)

        DataMoonEnrichment.objects.create(
            user_id=900502,
            looked_up_by="dm-rep",
            outcome=DataMoonEnrichment.Outcome.MATCHED,
            fields={"homeValue": 281200},
        )
        after = self.client.get(reverse("user_detail", args=(900502,))).content.decode()
        self.assertIn("Refresh household data", after)
```

- [ ] **Step 2: Run them to verify they fail**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence.ReadTests --noinput -v 2
```

Expected: FAIL — `'Est. home value' not found in ...`

- [ ] **Step 3: Update the template**

In `templates/user_detail.html`, replace the button's label line and the empty result div.

The button becomes:

```html
                                    <button type="button"
                                            class="btn btn-outline-secondary btn-modern btn-block mt-2"
                                            id="datamoon-enrich-btn"
                                            data-url="{% url 'datamoon_enrich' user.user_id %}">
                                        {% if datamoon_snapshot %}Refresh household data{% else %}Look up household data{% endif %}
                                    </button>
```

The result div becomes:

```html
                                    <div id="datamoon-result" class="mt-2 small">
                                        {% if datamoon_rows %}
                                            {% for row in datamoon_rows %}
                                                <div>{{ row.label }}: <strong>{{ row.value }}</strong>{% include "_provenance_dot.html" with dot=datamoon_dot %}</div>
                                            {% endfor %}
                                            {% if datamoon_snapshot.dnc %}
                                                <div class="text-danger mt-1">On Do-Not-Call: {{ datamoon_snapshot.dnc|join:", " }}</div>
                                            {% endif %}
                                            <div class="text-muted mt-1">Marketing estimates, not verified or bureau data. Looked up {{ datamoon_snapshot.looked_up_at|date:"M j, Y" }}.</div>
                                        {% elif datamoon_snapshot %}
                                            <div class="text-muted">No matching record for this client. Checked {{ datamoon_snapshot.looked_up_at|date:"M j, Y" }}.</div>
                                        {% endif %}
                                    </div>
```

⚠️ **Use `{% comment %}` blocks, never `{# ... #}` spanning more than one line**, if you add any comment here. Django's `tag_re` is not DOTALL and a multi-line hash comment renders onto the page. That exact bug is what PR #431 exists to undo.

The click handler needs no change: it replaces `#datamoon-result`'s contents, so a refresh overwrites the server-rendered block.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
python manage.py test sales_app.tests.test_datamoon_persistence --noinput -v 2
```

Expected: PASS, 18 tests.

- [ ] **Step 5: Run the template guards**

```bash
python manage.py test sales_app.tests.test_print_copy sales_app.tests.test_heloc_row_display --noinput -v 2
```

Expected: PASS. `test_print_copy` polices hardcoded program words; `test_heloc_row_display` carries the multi-line-hash-comment guard.

- [ ] **Step 6: Commit**

```bash
git add templates/user_detail.html sales_app/tests/test_datamoon_persistence.py
git commit -m "feat(datamoon): render the stored snapshot and offer a refresh"
```

---

### Task 7: Register the new module in CI

**Files:**
- Modify: `.github/workflows/ci-cd.yml`

⚠️ **Do this only after the migration has been applied to the shared CI database** (Task 8). CI runs `keepdb=True` against a long-lived shared database; registering a module whose table does not exist there turns the pipeline red with `relation "datamoon_enrichments" does not exist`. That is exactly what cost five straight red runs on the Elementix work.

- [ ] **Step 1: Add the module to the test list**

In `.github/workflows/ci-cd.yml`, in the `Run tests` step, insert in alphabetical position among the existing `sales_app.tests.test_datamoon_*` entries:

```yaml
            sales_app.tests.test_datamoon_persistence \
```

- [ ] **Step 2: Verify the list is still valid YAML and the continuation is intact**

```bash
python -c "import yaml; yaml.safe_load(open('.github/workflows/ci-cd.yml')); print('ok')"
grep -n "test_datamoon" .github/workflows/ci-cd.yml
```

Expected: `ok`, and four `test_datamoon_*` lines each ending in ` \` except where the list ends.

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/ci-cd.yml
git commit -m "ci(datamoon): run the persistence tests"
```

---

### Task 8: The two manual database steps

These are hand work with an owner, not code. Both are in the spec; this task is where they get done and recorded.

- [ ] **Step 1: Apply the migration to the shared CI test database**

The SQL the migration generates:

```bash
python manage.py sqlmigrate sales_app 0044
```

Apply that against the CI database (`DB_NAME_FOR_TEST` / `DB_HOST_FOR_TEST` from the repository secrets), not production. Confirm afterwards:

```sql
SELECT to_regclass('public.datamoon_enrichments');
```

Expected: `datamoon_enrichments`, not `NULL`.

- [ ] **Step 2: Apply the migration to production BEFORE the code deploys**

Deploy runs `collectstatic` only — there is no `migrate` in `.platform/hooks/predeploy/`. If the code ships first, `user_detail` queries a table that does not exist and **every client page returns 500**.

Same `sqlmigrate` output, applied against the production database, with the same `to_regclass` check afterwards. Take a snapshot first.

- [ ] **Step 3: Record what was done**

Add a short note to `docs/superpowers/plans/2026-09-28-datamoon-integration.md` stating which databases got `0044`, when, and by whom, so the next promotion does not have to guess.

```bash
git add docs/superpowers/plans/2026-09-28-datamoon-integration.md
git commit -m "docs(datamoon): record where migration 0044 was applied"
```

---

### Task 9: Full-suite check before the PR

- [ ] **Step 1: Run the whole registered CI list locally**

Run the same module list `ci-cd.yml` runs. A pass/fail **count** is not the check — counts move for unrelated reasons. Compare failing test **names** against a clean base.

Extract the list rather than retyping it:

```bash
python - <<'PY' > scratchpad/ci_modules.txt
import re
body = open('.github/workflows/ci-cd.yml', encoding='utf-8').read()
print(' '.join(re.findall(r'(sales_app\.tests\.\w+)', body)))
PY
wc -w scratchpad/ci_modules.txt   # expect ~114 modules
```

Then run it on the branch and on the base, and diff the failing names:

```bash
python manage.py test $(cat scratchpad/ci_modules.txt) --noinput -v 2 2>&1 \
  | grep -E "^(FAIL|ERROR):" | sort > scratchpad/branch_fails.txt

git checkout fix/datamoon-port-to-main
python manage.py test $(cat scratchpad/ci_modules.txt) --noinput -v 2 2>&1 \
  | grep -E "^(FAIL|ERROR):" | sort > scratchpad/base_fails.txt
git checkout feat/datamoon-persistence

diff scratchpad/base_fails.txt scratchpad/branch_fails.txt && echo "ZERO NEW FAILURES"
```

⚠️ On the base checkout, `sales_app.tests.test_datamoon_persistence` does not exist — drop it from the base run or the command aborts before running anything.

Expected: `ZERO NEW FAILURES`. A non-empty diff with lines only on the `<` side means the branch *fixed* something; lines on the `>` side are yours to fix. A handful of failures appear on **both** sides — that is the known baseline, and three of them fail only locally on Windows encoding and pass in CI.

- [ ] **Step 2: Open the PR to `main`**

Base `main`, not `beanstalk`. Note in the body that it depends on PR #431 and that migration `0044` must be applied to production **before** this is promoted.

---

## Out of Scope

Named here so they are not quietly picked up:

- **Writing any vendor value onto `users`, `financial_status`, or into the calculations pipeline.** The whole safety argument is that these figures cannot reach a calculation or a client PDF.
- **A retention rule.** Snapshots hold estimated income, net worth and credit for real people and nothing here deletes them. That is a compliance decision.
- **Bulk enrichment.** 220,196 clients have a usable phone and the per-call price is still unknown.
