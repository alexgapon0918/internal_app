#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""

import os
import sys


def main():
    """Run administrative tasks."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sales_app.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc

    # ISA-17: refuse to touch a remote (production) database unless
    # ALLOW_PROD=1, the command is allowlisted, and a person confirms.
    # See sales_app/prod_guard.py and docs/runbooks/prod-management-commands.md.
    from sales_app.prod_guard import guard_management_command

    guard_management_command(sys.argv)
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
