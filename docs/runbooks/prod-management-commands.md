# Running a management command against production

ISA-17. Short version: **your laptop's default setup cannot reach production
any more.** `manage.py` refuses every command whose database host is not local
(`sales_app/prod_guard.py`) unless you go through the steps below on purpose.

This is the interim safe path. The target state (infra, cross-repo) is that
production commands run from an SSM Session Manager shell or a bastion with
SSO, and later as a logged job, never from a laptop. Until then:

## Before you start

- Is this command really needed on production? Most work, including every
  migration you are writing, should be tested first against your local
  Postgres (`docker compose up -d db`, then the `.env.example` defaults).
- Is the command on the allowlist (`ALLOWED_ON_PROD` in
  `sales_app/prod_guard.py`)? If not, add it in a reviewed PR first.
  `shell`, `dbshell`, `flush`, `loaddata` and `createsuperuser` are never
  allowed.
- Anything that writes: take an RDS snapshot first (console or
  `aws rds create-db-snapshot`), and run the command's `--dry-run` if it has one.

## Steps

1. Keep production credentials **out of `.env`**. `.env` stays pointed at your
   local Postgres. Put the production values in a separate file outside the
   repo, readable only by you, for example `~/.goodloan/prod.env`
   (`chmod 600`). Get the values from AWS (Secrets Manager / the EB
   environment), never from chat or a doc.
2. Open a fresh terminal, load them for this shell only, and run the command
   with `ALLOW_PROD=1` on the same line:
   ```bash
   set -a; source ~/.goodloan/prod.env; set +a
   ALLOW_PROD=1 python manage.py precompute_savings --only-null
   ```
   Environment variables override `.env` (python-decouple), so nothing in the
   repo changes.
3. The guard prints the database host and asks you to type the command name.
   It refuses when there is no terminal (so it cannot be scripted by accident),
   when `ALLOW_PROD` is anything other than `1`, or when the command is not
   allowlisted.
4. Close that terminal when you are done, so the production variables do not
   linger in a shell you later use for local work.

## What gets recorded

Every confirmed production run appends one tab-separated line to
`logs/prod_commands.log` (gitignored) and prints it to stderr: UTC time, your
OS user, your machine's hostname, the database host, and the full command
line. Keep the file; it is the audit trail until commands run as a logged job.

## What still works without any of this

- Everything against a local database.
- `collectstatic`, `findstatic`, `help`, `version` (they never open a database
  connection). Elastic Beanstalk's predeploy hook runs `collectstatic` on the
  server with the production `DB_HOST` set, and that is unaffected.
- The web app itself: gunicorn does not go through `manage.py`.
