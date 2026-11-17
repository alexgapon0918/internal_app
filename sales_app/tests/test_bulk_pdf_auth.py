"""The bulk-PDF endpoints are gated, bounded and private (ISA-01).

handle_bulk_pdf_generation_s3 had no decorators at all: anyone holding a CSRF
cookie (the login page hands one out) could POST a CSV of user ids and start
background threads that render client books to S3, with a pool size of their
choosing. Its sibling, bulk_pdf_generation_view, already required
can_access_bulk_pdf_generation. And bulk_pdf_generation_status returned any
job to any logged-in user who had its id, including a ZIP's base64 payload and
the client list inside it.

Nothing here renders a PDF: threading.Thread is patched, so each test reads
the arguments a job would have started with instead of starting it.

SUPERUSERS BYPASS PERMISSION CHECKS, so every gate test uses a plain user
(see DncPermissionGateTests for the same warning).
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.views import BULK_PDF_MAX_WORKERS, _bulk_pdf_worker_count

AuthUser = get_user_model()

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def ids_csv():
    return SimpleUploadedFile(
        "ids.csv", b"user_id\n101\n102\n", content_type="text/csv"
    )


@override_settings(
    SECURE_SSL_REDIRECT=False,
    AWS_STORAGE_BUCKET_NAME="isa-01-test-bucket",
    CACHES=LOCMEM,
)
class BulkPdfTestCase(TestCase):
    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        perm = Permission.objects.get(codename="can_access_bulk_pdf_generation")
        cls.nobody = AuthUser.objects.create_user(
            username="bulknobody", password="TestPass123!@#"
        )
        cls.rep_a = AuthUser.objects.create_user(
            username="bulkrepa", password="TestPass123!@#"
        )
        cls.rep_b = AuthUser.objects.create_user(
            username="bulkrepb", password="TestPass123!@#"
        )
        cls.rep_a.user_permissions.add(perm)
        cls.rep_b.user_permissions.add(perm)
        cls.superuser = AuthUser.objects.create_superuser(
            username="bulksuper", password="TestPass123!@#"
        )

    def setUp(self):
        self.client = Client()
        thread_patch = patch("threading.Thread")
        self.Thread = thread_patch.start()
        self.addCleanup(thread_patch.stop)

    def sign_in(self, user):
        """Log in past Enforce2FAMiddleware, the way test_dnc_admin does."""
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=user, name="default", confirmed=True
            )
            self.client.force_login(user)
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

    def post_s3(self, **extra):
        return self.client.post(
            reverse("bulk_pdf_generation_s3"),
            {"csv_file": ids_csv(), "pdf_type": "book", **extra},
        )

    def started_max_workers(self):
        """max_workers the job would have run with (last positional arg)."""
        self.Thread.assert_called_once()
        return self.Thread.call_args.kwargs["args"][-1]


class TheS3EndpointIsGated(BulkPdfTestCase):
    def test_an_anonymous_post_is_sent_to_login_and_starts_nothing(self):
        response = self.post_s3()

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("two_factor:login"), response["Location"])
        self.Thread.assert_not_called()

    def test_a_user_without_the_permission_is_refused(self):
        self.assertFalse(
            self.nobody.has_perm("auth_app.can_access_bulk_pdf_generation")
        )
        self.sign_in(self.nobody)

        response = self.post_s3()

        self.assertEqual(response.status_code, 403)
        self.Thread.assert_not_called()

    def test_a_permitted_user_starts_a_job(self):
        self.sign_in(self.rep_a)

        response = self.post_s3()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.Thread.return_value.start.assert_called_once()

    def test_get_is_not_allowed(self):
        self.sign_in(self.rep_a)

        response = self.client.get(reverse("bulk_pdf_generation_s3"))

        self.assertEqual(response.status_code, 405)
        self.Thread.assert_not_called()


class ThePoolSizeIsBounded(BulkPdfTestCase):
    def test_a_huge_request_is_capped(self):
        self.sign_in(self.rep_a)
        self.post_s3(max_workers="500")
        self.assertEqual(self.started_max_workers(), BULK_PDF_MAX_WORKERS)

    def test_garbage_falls_back_to_the_cap_instead_of_a_500(self):
        self.sign_in(self.rep_a)
        response = self.post_s3(max_workers="abc")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.started_max_workers(), BULK_PDF_MAX_WORKERS)

    def test_a_smaller_request_is_honoured(self):
        self.sign_in(self.rep_a)
        self.post_s3(max_workers="2")
        self.assertEqual(self.started_max_workers(), 2)

    def test_the_zip_path_is_capped_too(self):
        self.sign_in(self.rep_a)
        self.client.post(
            reverse("bulk_pdf_generation"),
            {"csv_file": ids_csv(), "pdf_type": "book", "max_workers": "99"},
        )
        self.assertEqual(self.started_max_workers(), BULK_PDF_MAX_WORKERS)

    def test_the_clamp_itself(self):
        self.assertEqual(_bulk_pdf_worker_count(None), BULK_PDF_MAX_WORKERS)
        self.assertEqual(_bulk_pdf_worker_count("0"), 1)
        self.assertEqual(_bulk_pdf_worker_count("-3"), 1)
        self.assertEqual(_bulk_pdf_worker_count("3"), 3)
        self.assertEqual(_bulk_pdf_worker_count(10**6), BULK_PDF_MAX_WORKERS)


class AJobIsVisibleOnlyToItsOwner(BulkPdfTestCase):
    def start_job_as(self, user):
        self.sign_in(user)
        return self.post_s3().json()["job_id"]

    def status_as(self, user, job_id):
        # A fresh client rather than logout(): logout fires user_logged_out,
        # whose access-log row needs a client IP the test client doesn't set.
        self.client = Client()
        self.sign_in(user)
        return self.client.get(reverse("bulk_pdf_generation_status", args=[job_id]))

    def test_the_owner_sees_their_job(self):
        job_id = self.start_job_as(self.rep_a)

        response = self.status_as(self.rep_a, job_id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "queued")

    def test_another_permitted_user_gets_not_found(self):
        job_id = self.start_job_as(self.rep_a)

        response = self.status_as(self.rep_b, job_id)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["status"], "not_found")

    def test_a_superuser_sees_any_job(self):
        job_id = self.start_job_as(self.rep_a)

        response = self.status_as(self.superuser, job_id)

        self.assertEqual(response.status_code, 200)

    def test_an_unknown_job_is_still_not_found(self):
        response = self.status_as(self.rep_a, "no-such-job")
        self.assertEqual(response.status_code, 404)
