"""ISA-17: manage.py refuses a remote database unless told twice.

The guard is pure: it takes argv, DATABASES, the environment, a confirm
callable and a log callable, so every decision is tested here without a
terminal and without a database. The host below is a made-up RDS endpoint.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from sales_app import prod_guard
from sales_app.prod_guard import ProdGuardRefusal, check

RDS = "example-db.abc123xyz.us-east-1.rds.amazonaws.com"


def _dbs(default_host, auth_host=None):
    return {
        "default": {"HOST": default_host},
        "for_auth": {"HOST": auth_host if auth_host is not None else default_host},
    }


class LocalDatabaseTests(SimpleTestCase):
    def test_local_hosts_pass_without_any_flag(self):
        for host in ("127.0.0.1", "localhost", "::1", "", "host.docker.internal"):
            with self.subTest(host=host):
                check(["manage.py", "shell"], _dbs(host), {})

    def test_local_run_writes_no_log_and_asks_nothing(self):
        log, asked = [], []
        check(
            ["manage.py", "migrate"],
            _dbs("127.0.0.1"),
            {},
            confirm=lambda p: asked.append(p),
            log=log.append,
        )
        self.assertEqual((log, asked), ([], []))


class RemoteDatabaseRefusedTests(SimpleTestCase):
    def test_rds_host_is_refused_without_allow_prod(self):
        with self.assertRaises(ProdGuardRefusal) as ctx:
            check(["manage.py", "precompute_savings"], _dbs(RDS), {})
        self.assertIn("Amazon RDS", str(ctx.exception.code))
        self.assertIn("prod-management-commands.md", str(ctx.exception.code))

    def test_any_non_local_host_is_refused_not_only_rds(self):
        """An IP or CNAME for the same instance must not slip through."""
        for host in ("10.0.4.17", "db.internal.goodloan.ai"):
            with self.subTest(host=host), self.assertRaises(ProdGuardRefusal):
                check(["manage.py", "migrate"], _dbs(host), {})

    def test_one_remote_alias_is_enough(self):
        with self.assertRaises(ProdGuardRefusal):
            check(["manage.py", "migrate"], _dbs("127.0.0.1", RDS), {})

    def test_allow_prod_must_be_exactly_1(self):
        for value in ("", "0", "true", "yes"):
            with self.subTest(value=value), self.assertRaises(ProdGuardRefusal):
                check(
                    ["manage.py", "migrate"],
                    _dbs(RDS),
                    {"ALLOW_PROD": value},
                    confirm=lambda p: "migrate",
                )

    def test_command_off_the_allowlist_is_refused_even_with_allow_prod(self):
        for command in ("shell", "dbshell", "flush", "loaddata", "createsuperuser"):
            with self.subTest(command=command), self.assertRaises(ProdGuardRefusal):
                check(
                    ["manage.py", command],
                    _dbs(RDS),
                    {"ALLOW_PROD": "1"},
                    confirm=lambda p: command,
                )

    def test_no_terminal_means_no_production_run(self):
        with self.assertRaises(ProdGuardRefusal):
            check(
                ["manage.py", "migrate"], _dbs(RDS), {"ALLOW_PROD": "1"}, confirm=None
            )

    def test_wrong_confirmation_is_refused_and_not_logged(self):
        log = []
        with self.assertRaises(ProdGuardRefusal):
            check(
                ["manage.py", "migrate"],
                _dbs(RDS),
                {"ALLOW_PROD": "1"},
                confirm=lambda p: "yes",
                log=log.append,
            )
        self.assertEqual(log, [])


class AllowedProductionRunTests(SimpleTestCase):
    def test_allowlisted_confirmed_run_proceeds_and_logs_one_line(self):
        log, prompts = [], []

        def confirm(prompt):
            prompts.append(prompt)
            return "precompute_savings"

        check(
            ["manage.py", "precompute_savings", "--only-null"],
            _dbs(RDS),
            {"ALLOW_PROD": "1"},
            confirm=confirm,
            log=log.append,
        )
        self.assertEqual(len(prompts), 1)
        self.assertIn("PRODUCTION", prompts[0])
        self.assertEqual(len(log), 1)
        self.assertIn(RDS, log[0])
        self.assertIn("manage.py precompute_savings --only-null", log[0])


class NoDatabaseCommandTests(SimpleTestCase):
    def test_collectstatic_still_runs_on_the_server(self):
        """.platform/hooks/predeploy/01_collectstatic.sh runs this on EB with
        the production DB_HOST set. Blocking it would break every deploy."""
        check(["manage.py", "collectstatic", "--noinput"], _dbs(RDS), {})

    def test_bare_manage_py_is_help(self):
        check(["manage.py"], _dbs(RDS), {})


class AllowlistTests(SimpleTestCase):
    def test_dangerous_commands_are_never_allowlisted(self):
        for command in (
            "shell",
            "dbshell",
            "flush",
            "sqlflush",
            "loaddata",
            "createsuperuser",
            "changepassword",
            "runserver",
            "test",
            "create_unmanaged_tables",
            "export_user_credentials",
        ):
            with self.subTest(command=command):
                self.assertNotIn(command, prod_guard.ALLOWED_ON_PROD)

    def test_every_allowlisted_project_command_exists(self):
        """A renamed command left on the allowlist is harmless, but means the
        list has drifted from the code it governs."""
        builtin = {"migrate", "showmigrations", "createcachetable"}
        on_disk = {
            p.stem
            for app in ("sales_app", "auth_app")
            for p in Path(settings.BASE_DIR, app, "management", "commands").glob("*.py")
        }
        self.assertEqual(sorted(prod_guard.ALLOWED_ON_PROD - builtin - on_disk), [])


class ManagePyWiringTests(SimpleTestCase):
    def test_manage_py_refuses_a_remote_host_end_to_end(self):
        """Run the real manage.py in a subprocess with DB_HOST set to an RDS
        name. The guard must stop it before Django opens a connection --
        there is nothing listening at that name, so getting a connection
        error instead of the refusal would mean the guard never ran."""
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("DB_", "ALLOW_PROD"))
        }
        env.update(
            DJANGO_SECRET_KEY="x",
            DB_NAME="x",
            DB_USER="x",
            DB_PASSWORD="x",
            DB_HOST=RDS,
            DB_NAME_FOR_AUTH="x",
            DB_USER_FOR_AUTH="x",
            DB_PASSWORD_FOR_AUTH="x",
        )
        result = subprocess.run(
            [sys.executable, "manage.py", "showmigrations"],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            stdin=subprocess.DEVNULL,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("REFUSED by sales_app/prod_guard.py", result.stderr)


class NoProductionEndpointCommittedTests(SimpleTestCase):
    """ISA-17: the production RDS endpoint used to be written into docs, ready
    to paste into psql. An RDS endpoint has a fixed shape --
    <instance>.<12-char id>.<region>.rds.amazonaws.com -- so look for it."""

    ENDPOINT = re.compile(
        r"[a-z0-9-]+\.[a-z0-9]{12}\.[a-z]{2}-[a-z]+-\d\.rds\.amazonaws\.com",
        re.IGNORECASE,
    )
    SKIP_DIRS = {".git", "node_modules", "staticfiles", "static", "__pycache__", "logs"}
    SUFFIXES = {
        ".py",
        ".md",
        ".txt",
        ".yml",
        ".yaml",
        ".sh",
        ".cfg",
        ".config",
        ".html",
        ".json",
        ".example",
        ".toml",
        ".sql",
        ".env",
    }

    def test_no_rds_endpoint_in_the_repo(self):
        root = Path(settings.BASE_DIR)
        hits = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in self.SKIP_DIRS]
            for name in filenames:
                path = Path(dirpath, name)
                if path.suffix not in self.SUFFIXES and name != ".env.example":
                    continue
                if name == ".env":
                    continue  # a developer's own, gitignored
                text = path.read_text(encoding="utf-8", errors="ignore")
                for match in self.ENDPOINT.finditer(text):
                    hits.append(f"{path.relative_to(root)}: {match.group(0)}")
        self.assertEqual(hits, [], "an RDS endpoint is committed: " + "; ".join(hits))
