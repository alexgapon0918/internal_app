"""Run a SimpleTestCase / mocked test class WITHOUT provisioning a test database.

`manage.py test` requires a live Postgres test DB (DB_*_FOR_TEST) that is not
configured in every dev environment. This bootstrap calls django.setup() so the
sales_app modules import, then runs the named test via unittest. It is ONLY for
tests that make no real DB queries (pure functions, or DB access fully mocked) —
it boots the normal (non-test) settings, so a test that issues a real query would
hit the configured DB. Keep DB access mocked.

Usage:
    python scripts/run_simple_test.py sales_app.tests.test_services.TestFhaNewMonthlyPayment
"""

import os
import sys
import unittest

# Ensure the repo root (parent of this scripts/ dir) is importable, regardless of
# cwd or PYTHONPATH — python puts the script's own dir on sys.path, not the root.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sales_app.settings")
django.setup()


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python scripts/run_simple_test.py <dotted.TestClassOrModule>")
        return 2
    suite = unittest.defaultTestLoader.loadTestsFromName(sys.argv[1])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
