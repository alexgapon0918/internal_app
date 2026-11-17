"""Storing DataMoon lookups as snapshots on the client record.

What matters here is what the table REFUSES to hold: no ECOA-sensitive field
ever reaches a stored row, and no row is written for a call we never made.

The vendor is never contacted -- transport is patched at the client boundary.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import DataMoonEnrichment, FinancialStatus, Users
from sales_app.utils.datamoon import mapping as datamoon_mapping
from sales_app.utils.datamoon.errors import DataMoonError, DataMoonQuotaError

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

    # The three tests below pin the ORDER of the write relative to the three
    # early returns -- no phone on file, quota spent, vendor error. The view
    # already places the create() below all three, so these pass today by
    # construction. They exist so that a future edit which moves the write
    # above one of those returns turns a test red instead of quietly letting
    # a row get stored for a call we never made.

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

    def test_a_failed_write_still_hands_the_rep_the_answer_we_paid_for(self):
        """The vendor has already been billed by the time we insert.

        If the insert raises, the answer is sitting in local variables three
        lines above it. Letting that become a 500 would spend the money and
        then tell the rep the lookup failed.
        """
        self._client_row(900306, "DAWN", "WIKLE")
        with mock.patch(
            "sales_app.views.DataMoonEnrichment.objects.create",
            side_effect=Exception("jsonb said no"),
        ):
            response = self._post(900306, WIKLE_PAYLOAD)

        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertTrue(body["matched"])
        self.assertEqual(body["fields"]["homeValue"], 281200)
        self.assertTrue(body["rows"])
        # The write really did fail -- this is not a test that passes because
        # the row got written after all.
        self.assertFalse(DataMoonEnrichment.objects.filter(user_id=900306).exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class ReadTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        WriteTests.setUp(self)
        # Opening a profile pulls the title record from the paid vendor.
        pull_patch = mock.patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

    def _client_row(self, user_id, first, last, phone="+12298544348"):
        """A client the detail page can actually render.

        WriteTests only needs a `users` row -- its endpoint reads a phone
        number and nothing else. This page needs a financial_status row as
        well: without one `calculated_data` comes back None and
        user_detail.html dereferences it inside filter arguments, where
        Django does NOT swallow VariableDoesNotExist, so the page 500s. That
        is the pre-existing fault documented on the Elementix redirect above
        this view's render, not anything to do with DataMoon.

        created_at, new_term_with_goodloan and level are NOT NULL with no
        default. home_market_value and purchase_price are set because
        calculate_ltv() divides by the latter. Same fixture as
        test_household_linking.make_client, for the same reasons.
        """
        WriteTests._client_row(self, user_id, first, last, phone=phone)
        FinancialStatus.objects.create(
            user_id=user_id,
            created_at=date.today(),
            new_term_with_goodloan=180,
            level=1,
            home_market_value=Decimal("300000.00"),
            purchase_price=Decimal("300000.00"),
        )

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
        # Read through datamoon_rows: the snapshot row itself is not in the
        # context on purpose -- see
        # test_the_refused_third_party_name_is_not_reachable_from_the_page.
        by_key = {r["key"]: r["value"] for r in response.context["datamoon_rows"]}
        self.assertEqual(by_key["homeValue"], 295000)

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
        self.assertIsNone(response.context["datamoon_looked_up_at"])
        self.assertFalse(response.context["datamoon_matched"])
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

    @staticmethod
    def _result_block(html):
        """The server-rendered #datamoon-result div, brace-matched.

        Scoped on purpose. The page's click handler carries the literal
        'No matching record for this client.' for the fetch path, so that
        string is in every response whatever the snapshot says -- a page-wide
        search for it can only ever pass or fail for the wrong reason.
        """
        start = html.index('<div id="datamoon-result"')
        depth = 0
        for j in range(start, len(html)):
            if html.startswith("<div", j):
                depth += 1
            elif html.startswith("</div>", j):
                depth -= 1
                if depth == 0:
                    return html[start : j + 6]
        raise AssertionError("#datamoon-result is never closed")

    def test_a_match_with_no_surviving_fields_is_not_reported_as_a_miss(self):
        """A MATCHED snapshot whose fields dict is empty is still a match.

        `fields` and `dnc` come from independent halves of the vendor response
        (data vs phones), so empty-fields-with-DNC is reachable today. The
        expensive case is a vendor rename: if homeValue were spelled
        differently tomorrow the allowlist would drop every field for every
        client, and a page that branches on "are there rows" would tell every
        rep "No matching record" while the vendor kept billing us.
        """
        self._client_row(900601, "DAWN", "WIKLE")
        DataMoonEnrichment.objects.create(
            user_id=900601,
            looked_up_by="dm-rep",
            outcome=DataMoonEnrichment.Outcome.MATCHED,
            fields={},
            dnc=["2298544348"],
        )
        body = self.client.get(reverse("user_detail", args=(900601,))).content.decode()
        block = self._result_block(body)
        self.assertNotIn("No matching record", block)
        self.assertIn("2298544348", block)

    def test_the_refused_third_party_name_is_not_reachable_from_the_page(self):
        """matched_first_name is a different human's first name.

        It is stored to audit the identity guard and must never be displayed.
        Handing the template the whole model instance left it one
        {{ datamoon_snapshot.matched_first_name }} away from the page, with
        "nobody types it" as the only guard. The context carries the three
        values the page needs and nothing else.
        """
        self._client_row(900602, "DAWN", "WIKLE")
        DataMoonEnrichment.objects.create(
            user_id=900602,
            looked_up_by="dm-rep",
            outcome=DataMoonEnrichment.Outcome.MATCHED,
            fields={"homeValue": 281200},
            matched_first_name="Ronald",
        )
        response = self.client.get(reverse("user_detail", args=(900602,)))
        # The figures really did render -- this is not passing because the
        # block is missing altogether.
        self.assertIn("281200", response.content.decode())
        self.assertNotIn("Ronald", response.content.decode())
        self.assertNotIn("datamoon_snapshot", response.context)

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

class OutcomeConstantsAgreeTests(SimpleTestCase):
    """The three outcome strings are spelled out twice.

    mapping.py keeps bare literals so the shape layer does not import models,
    and the model keeps TextChoices so the column is self-describing. They
    agree today; a rename on one side alone would silently stop every
    `outcome == Outcome.MATCHED` comparison in views.py from ever being true,
    which reads on the page as "no client ever matched".
    """

    def test_matched_agrees(self):
        self.assertEqual(
            datamoon_mapping.MATCHED, DataMoonEnrichment.Outcome.MATCHED.value
        )

    def test_no_match_agrees(self):
        self.assertEqual(
            datamoon_mapping.NO_MATCH, DataMoonEnrichment.Outcome.NO_MATCH.value
        )

    def test_identity_rejected_agrees(self):
        self.assertEqual(
            datamoon_mapping.IDENTITY_REJECTED,
            DataMoonEnrichment.Outcome.IDENTITY_REJECTED.value,
        )


class TheRefreshedViewMatchesTheReloadedViewTests(SimpleTestCase):
    """What a click leaves on screen must match what a reload would show.

    The button's label is decided server-side, so after a click -- which does
    not reload -- it kept offering to "look up" a client it had just looked up.
    Zaur hit this within minutes of the deploy: a stale label after a
    successful action reads as "nothing happened", which is worse than
    cosmetic on a button that spends money.

    Source scans rather than rendered assertions, because the behaviour lives
    in the page's JavaScript and no server-side test executes it. Same shape as
    test_print_copy and the multi-line-comment guard: they exist to catch a
    regression in markup nobody re-reads.
    """

    @staticmethod
    def _handler_source():
        """Just the DataMoon click handler, not the whole page."""
        page = (
            Path(settings.BASE_DIR) / "templates" / "user_detail.html"
        ).read_text(encoding="utf-8")
        start = page.index("getElementById('datamoon-enrich-btn')")
        return page[start : start + 4000]

    def test_the_button_carries_the_label_it_becomes_after_a_click(self):
        page = (
            Path(settings.BASE_DIR) / "templates" / "user_detail.html"
        ).read_text(encoding="utf-8")
        self.assertIn('data-refresh-label="Refresh household data"', page)

    def test_the_handler_sets_the_label_after_a_lookup(self):
        self.assertIn("btn.textContent = refreshLabel", self._handler_source())

    def test_the_handler_never_builds_a_row_from_an_html_string(self):
        """The values are the vendor's.

        Concatenating them into innerHTML would run whatever the vendor sent
        in the rep's browser. Django auto-escapes the server-rendered half;
        this is the other half of the same guarantee.
        """
        source = self._handler_source()
        self.assertNotIn("out.innerHTML", source)
        self.assertIn("div.textContent = text", source)

    def test_the_container_carries_the_dot_so_both_halves_agree(self):
        """The click-built rows must carry the same dot as the rendered ones.

        The hex stays in provenance.py; the template passes it through a data
        attribute rather than the handler hardcoding a colour.
        """
        page = (
            Path(settings.BASE_DIR) / "templates" / "user_detail.html"
        ).read_text(encoding="utf-8")
        self.assertIn('data-dot-colour="{{ datamoon_dot.colour }}"', page)
        self.assertIn("span.style.color = colour", self._handler_source())


class NoDataMoonValueIsClientFacingTests(SimpleTestCase):
    """Vendor figures are REFERENCE ONLY, and this makes that permanent.

    Everything DataMoon returns is a marketing estimate: measured against our
    stored FICO on 2026-09-28 the credit midpoint was wrong by 88 points on
    one of five clients. None of it may reach a savings figure, a rate, or a
    document we hand a borrower. Until now that was true only because nobody
    had typed it into one of these files.

    A source scan on purpose, and the same shape as
    test_no_client_passwords.SourceBackstopTests: the point is to catch a
    template nobody listed, which a rendered test of known surfaces cannot do.
    Files are discovered by glob so the list cannot rot as pages are added.
    """

    #: The client's own documents, plus every shared partial they include.
    NAMED = (
        "pdf.component.html",
        "pdf_book.html",
        "pdf_short_book.html",
        "pdf_irrrl.html",
    )
    GLOBS = ("pdf_spread_*.html",)

    @staticmethod
    def _root():
        return Path(settings.BASE_DIR) / "templates"

    @classmethod
    def _client_facing(cls):
        root = cls._root()
        paths = {root / name for name in cls.NAMED}
        for pattern in cls.GLOBS:
            paths.update(root.glob(pattern))
        paths.update((root / "partials").rglob("*.html"))
        return sorted(p for p in paths if p.is_file())

    def test_the_glob_found_the_surfaces_it_claims_to_police(self):
        """Without this the assertions below would pass against an empty list
        if templates/ were ever restructured -- a guard that checks nothing."""
        found = {p.name for p in self._client_facing()}
        for name in self.NAMED:
            self.assertIn(name, found)
        self.assertIn("pdf_spread_big.html", found)
        self.assertGreater(len(found), 20, "found too few templates to police")

    def test_no_client_facing_template_reads_a_datamoon_value(self):
        offenders = []
        root = self._root()
        for path in self._client_facing():
            # utf-8 explicitly: the default encoding is cp1252 on Windows and
            # these files carry non-ASCII copy, which would make this ERROR
            # rather than assert. test_no_client_passwords has that bug.
            text = path.read_text(encoding="utf-8", errors="replace")
            if "datamoon" in text.lower():
                offenders.append(str(path.relative_to(root)))
        self.assertEqual(
            offenders,
            [],
            "DataMoon values are marketing estimates and are reference-only -- "
            "they must never reach a client-facing document. These templates "
            "refer to one:\n" + "\n".join(offenders),
        )
