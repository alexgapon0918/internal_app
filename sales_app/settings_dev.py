"""Local development settings.

Thin overlay on top of ``sales_app.settings`` — it imports the real settings
and changes only what stops the project running on a laptop over plain HTTP.
It is deliberately NOT a copy of settings.py: ``sales_app/local_settings.py``
was such a copy, drifted out of sync, and silently omitted the
production/test database split (deleted in ISA-16).

Usage::

    python manage.py runserver --settings=sales_app.settings_dev

or set it once for the shell::

    export DJANGO_SETTINGS_MODULE=sales_app.settings_dev   # PowerShell: $env:DJANGO_SETTINGS_MODULE="..."

Do NOT use this module for tests. Plain ``manage.py test`` already swaps in the
``DB_*_FOR_TEST`` database (settings.py:174); this overlay would keep whatever
``DB_NAME`` points at, which is exactly how a test run ends up writing to a
real database.
"""

from .settings import *  # noqa: F401,F403

# --------------------------------------------------------------------------
# Guard: never let the dev server come up against a remote/managed database.
#
# .env in this repo has historically pointed at production RDS, and every
# management command inherits it. Failing loudly here is cheaper than noticing
# afterwards. Set ISA_ALLOW_REMOTE_DB=1 if you genuinely mean to.
# --------------------------------------------------------------------------
import os as _os

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "host.docker.internal"}
_db_host = (DATABASES["default"].get("HOST") or "").strip()  # noqa: F405
_allow_remote = str(
    _os.environ.get("ISA_ALLOW_REMOTE_DB")
    or config("ISA_ALLOW_REMOTE_DB", default="0")  # noqa: F405
).strip().lower()
_using_remote_db = _db_host not in _LOCAL_HOSTS

if _using_remote_db and _allow_remote not in {"1", "true", "yes"}:
    raise RuntimeError(
        f"settings_dev refuses to start: DB_HOST is {_db_host!r}, which is not a "
        f"local address. Point DB_HOST at your own Postgres in .env (see "
        f".env.example). If you really intend to connect to a remote database, "
        f"set ISA_ALLOW_REMOTE_DB=1 in .env - but note that writes, migrations "
        f"and any management command will land there."
    )


# --------------------------------------------------------------------------
# Database routing.
#
# routers.db_router.AuthRouter splits the schema across two physical databases:
# the auth apps live in "for_auth", everything else in "default". Its
# allow_migrate() also returns False for every non-auth app on "default",
# because in production the sales_app tables are owned by the data pipeline,
# not by Django. The practical effect is that `manage.py migrate` against a
# fresh database creates exactly ONE table (django_migrations) and silently
# records every other migration as applied.
#
# So a *local* Postgres uses a single database with no router - exactly what
# settings.py:198 already does for the test configuration.
#
# Remote RDS (ISA_ALLOW_REMOTE_DB=1) keeps the production split: default =
# sales data, for_auth = django-internal-users. Collapsing those aliases would
# make login look in the wrong database.
# --------------------------------------------------------------------------
if not _using_remote_db:
    DATABASE_ROUTERS = []
    DATABASES["for_auth"] = dict(DATABASES["default"])  # noqa: F405


# --------------------------------------------------------------------------
# HTTPS-only settings. settings.py turns these on unconditionally for the
# Elastic Beanstalk deployment; each one breaks plain http://127.0.0.1:8000.
# --------------------------------------------------------------------------
DEBUG = True

# SECURE_SSL_REDIRECT 301s every request to https:// before the view runs —
# the usual "the site just doesn't load locally" symptom.
SECURE_SSL_REDIRECT = False

# Secure cookies are never sent over http, so the 2FA login silently fails:
# you log in, get bounced back to the login page, and see no error.
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False

# HSTS pins the browser to https for a year — including for localhost, which
# then keeps failing long after you have switched settings modules.
SECURE_HSTS_SECONDS = 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False

# There is no TLS-terminating proxy in front of runserver, so trusting this
# header would let Django believe a plain request was secure.
SECURE_PROXY_SSL_HEADER = None

ALLOWED_HOSTS = ["127.0.0.1", "localhost", "[::1]", "testserver"]

CSRF_TRUSTED_ORIGINS = [
    "http://127.0.0.1:8000",
    "http://localhost:8000",
]


# --------------------------------------------------------------------------
# Static files. Serve straight from static/ with no collectstatic step (and,
# should production ever turn on manifest hashing, no "Missing staticfiles
# manifest entry" 500s).
# --------------------------------------------------------------------------
STORAGES = {
    **STORAGES,  # noqa: F405
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
WHITENOISE_AUTOREFRESH = True


# --------------------------------------------------------------------------
# Logging: settings.py fixed the handler levels from the .env DEBUG value
# before this module forced DEBUG on. Re-derive them so local runs are verbose.
# --------------------------------------------------------------------------
LOGGING["handlers"]["console"]["level"] = "DEBUG"  # noqa: F405
LOGGING["loggers"]["sales_app"]["level"] = "DEBUG"  # noqa: F405
