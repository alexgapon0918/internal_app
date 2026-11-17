"""Refuse management commands against a remote database unless told twice (ISA-17).

``manage.py`` calls :func:`guard_management_command` before Django runs the
command. If any configured database host is not this machine, the command is
refused unless ALL of these hold:

1. ``ALLOW_PROD=1`` is set in the environment for this one run;
2. the command is in :data:`ALLOWED_ON_PROD`;
3. someone at a terminal types the command name back to confirm.

An allowed run writes one line to ``logs/prod_commands.log`` (and stderr):
when, who, from which machine, the full command line, and the database host.

"Remote" is deliberately wider than "matches the production RDS hostname":
any host that is not localhost / a local container counts. A raw IP or a
CNAME for the same RDS instance would slip past a hostname pattern, and a
guard that fails open on a typo is not a guard.

Commands that never open a database connection (``collectstatic``, ``help``)
pass straight through: Elastic Beanstalk's predeploy hook runs
``collectstatic`` on the server with the production DB_HOST in its
environment, and that must keep working.

The safe path for running a command on production is in
docs/runbooks/prod-management-commands.md.
"""

import datetime
import getpass
import os
import re
import shlex
import socket
import sys
from pathlib import Path

LOCAL_HOSTS = {"", "127.0.0.1", "localhost", "::1", "0.0.0.0", "host.docker.internal"}

# Any Amazon RDS endpoint. Used only to word the refusal: every non-local
# host is refused, RDS or not.
RDS_HOST_PATTERN = re.compile(r"\.rds\.amazonaws\.com\.?$", re.IGNORECASE)

# Commands that never connect to a database, so the host does not matter.
NO_DATABASE_COMMANDS = {"collectstatic", "findstatic", "help", "version"}

# Commands that may run against production with ALLOW_PROD=1. Each one is a
# deliberate choice: add a command here in its own reviewed PR.
#
# Deliberately NOT here: shell, dbshell, flush, sqlflush, loaddata,
# createsuperuser, changepassword, runserver, test, testserver,
# create_unmanaged_tables (local databases only), seed_dscr_demo_clients
# (demo data) and export_user_credentials (writes client credentials to a CSV;
# ISA-10 deletes it).
ALLOWED_ON_PROD = {
    # Django
    "migrate",
    "showmigrations",
    "createcachetable",
    # auth_app
    "cleanup_useraccesslogs",
    # sales_app
    "align_household_property",
    "attach_collections_to_rows",
    "audit_cognito_coverage",
    "audit_date_formats",
    "audit_profile_completeness",
    "backfill_client_list_figures",
    "backfill_estimated_income",
    "backfill_financial_status_data_as_of",
    "backfill_float_dates",
    "backfill_fraction_mortgage_rate",
    "backfill_property_tax_readings",
    "backfill_provenance_row_scope",
    "backfill_truncated_zip_codes",
    "backfill_unknown_mortgage_rate",
    "check_surface_parity",
    "dedupe_soft_pull_entries",
    "export_calltools_backfill",
    "export_users_from_phones",
    "fetch_property_data",
    "fix_pdf_boxes",
    "ghl_dnd_backfill",
    "import_field_provenance",
    "link_households",
    "precompute_savings",
    "prep_bonzo",
    "run_calculations",
    "run_elementix_trial",
    "run_mailer_clients",
    "score_painpoints",
    "seed_dnc_blacklist",
    "set_campaign_dates_from_csv",
    "sync_title_spouses",
    "update_cpi_data",
}

LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "prod_commands.log"


class ProdGuardRefusal(SystemExit):
    """Raised to stop manage.py. A SystemExit, so the user sees the message
    and a non-zero exit status rather than a traceback."""


def is_local(host):
    return (host or "").strip().lower() in LOCAL_HOSTS


def remote_hosts(databases):
    """The distinct non-local HOST values across every database alias."""
    hosts = []
    for alias in databases.values():
        host = (alias.get("HOST") or "").strip()
        if not is_local(host) and host not in hosts:
            hosts.append(host)
    return hosts


def command_name(argv):
    """The subcommand, exactly as Django reads it: argv[1]."""
    if len(argv) < 2 or argv[1].startswith("-"):
        return "help"
    return argv[1]


def settings_module_from_argv(argv):
    """Honour --settings the way Django does, so the guard inspects the
    settings the command will actually run with."""
    for i, arg in enumerate(argv):
        if arg.startswith("--settings="):
            return arg.split("=", 1)[1]
        if arg == "--settings" and i + 1 < len(argv):
            return argv[i + 1]
    return None


def _refuse(message):
    raise ProdGuardRefusal(
        f"\nREFUSED by sales_app/prod_guard.py (ISA-17)\n\n{message}\n"
    )


def check(argv, databases, environ, confirm=None, log=None):
    """Decide whether this command may run. Returns None or raises.

    ``confirm(prompt) -> str`` reads the confirmation (None means no terminal
    is attached). ``log(line)`` records an allowed production run. Both are
    injectable so the decision can be unit-tested without a terminal.
    """
    command = command_name(argv)
    if command in NO_DATABASE_COMMANDS:
        return

    hosts = remote_hosts(databases)
    if not hosts:
        return

    what = ", ".join(
        f"{h} (Amazon RDS)" if RDS_HOST_PATTERN.search(h) else h for h in hosts
    )

    if environ.get("ALLOW_PROD") != "1":
        _refuse(
            f"`manage.py {command}` would connect to a remote database: {what}.\n\n"
            "Local work: point DB_HOST at your own Postgres "
            "(`docker compose up -d db`, then the .env.example defaults).\n"
            "A production run: follow docs/runbooks/prod-management-commands.md."
        )

    if command not in ALLOWED_ON_PROD:
        _refuse(
            f"`{command}` is not on the production allowlist (ALLOWED_ON_PROD in "
            "sales_app/prod_guard.py). Add it there in a reviewed PR if it "
            "genuinely has to run against production."
        )

    if confirm is None:
        _refuse(
            "ALLOW_PROD=1 needs someone at a terminal to confirm, and stdin is "
            "not a terminal."
        )
    answer = confirm(
        f"\n*** PRODUCTION *** `manage.py {command}` against {what}.\n"
        f"Type the command name ({command}) to continue: "
    )
    if (answer or "").strip() != command:
        _refuse("Confirmation did not match. Nothing was run.")

    if log is not None:
        log(
            "\t".join(
                [
                    datetime.datetime.now(datetime.timezone.utc).isoformat(
                        timespec="seconds"
                    ),
                    _whoami(),
                    socket.gethostname(),
                    ",".join(hosts),
                    shlex.join(argv),
                ]
            )
        )


def _whoami():
    try:
        return getpass.getuser()
    except Exception:  # no login name in some containers
        return "unknown"


def _confirm_from_tty():
    if not sys.stdin.isatty():
        return None
    return lambda prompt: input(prompt)


def _append_log(line):
    print(f"[prod_guard] {line}", file=sys.stderr)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def guard_management_command(argv):
    """Entry point for manage.py."""
    if command_name(argv) in NO_DATABASE_COMMANDS:
        return
    module = settings_module_from_argv(argv)
    if module:
        os.environ["DJANGO_SETTINGS_MODULE"] = module

    from django.conf import settings

    check(
        argv,
        settings.DATABASES,
        os.environ,
        confirm=_confirm_from_tty(),
        log=_append_log,
    )
