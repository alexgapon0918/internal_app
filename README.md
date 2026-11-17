# Sales App

An internal GoodLoan application designed to empower sales representatives with CRUD operations, generating emails and pdfs.

## Installation

### Prerequisites

- Python 3.11 (CI and Elastic Beanstalk run 3.11)
- pip (Python package installer)
- Git

### Steps

1. Clone the repository:
   ```
   git clone https://github.com/AlexBurski/internal_sales_app.git
   cd internal_sales_app
   ```

2. Set up a virtual environment (optional but recommended):
   ```
   python3 -m venv venv
   source venv/bin/activate  # On Windows use `venv\Scripts\activate`
   ```

3. Install dependencies:
   ```
   pip install -r requirements.txt
   pip install --no-deps -r requirements-internal.txt
   ```
   `requirements-internal.txt` pins GoodLoan's own packages (the pain-point
   engine, `goodloan-ai/painpoints`) as vendored wheels built from a tag;
   `scripts/rollout.sh <tag>` in the painpoints repo opens the update PR here
   and in calculations.
   `requirements.txt` is generated, with hashes, from `requirements.in` -- the
   only dependency manifest (the old `Pipfile` is gone). To add or bump a
   package, edit `requirements.in` and recompile with the command at the top of
   that file. CI runs `pip-audit` on the result and fails on a known advisory.

4. Set up the .env file:
   - `.env` is gitignored, so a fresh clone has none and Django will not start
     without it (`settings.py` reads `DJANGO_SECRET_KEY` with no default).
   - Copy the template and edit it:
     ```
     cp .env.example .env
     ```
   - `.env.example` documents every key, which ones are required, and ships
     defaults for a **local** Postgres. For a local setup that is all you need —
     see [Running the project locally](#running-the-project-locally) below.
   - `.env` is for a **local** database only. Do not put production
     credentials in it: `manage.py` refuses any command whose database host is
     not local (`sales_app/prod_guard.py`, ISA-17). The rare production run has
     its own path: [docs/runbooks/prod-management-commands.md](docs/runbooks/prod-management-commands.md).


5. Run Tests (optional)

   Tests run against a local Postgres -- never a shared or remote one. See
   [Running tests](#running-tests) below for the full picture. In short:

   ```bash
   docker compose up -d db     # postgres:16 on 127.0.0.1:5432
   python manage.py test sales_app.tests.test_services auth_app.tests --noinput
   ```

   The test runner builds the test database itself on first use (including the
   five `managed = False` tables), so there is no separate bootstrap step.

   **Run Specific Test Class:**
   ```bash
   python manage.py test auth_app.tests.LoginLogoutFlowTests
   python manage.py test auth_app.tests.TwoFactorAuthenticationTests
   python manage.py test auth_app.tests.RoleBasedPermissionsTests
   ```

6. Run the development server:
   ```
   python manage.py runserver --settings=sales_app.settings_dev
   ```
   See the next section for why the `--settings` flag is needed.

## Running the project locally

`sales_app/settings.py` is the **production** configuration for Elastic
Beanstalk. Run it unchanged on a laptop and the app appears broken in ways that
give no useful error:

| Setting in `settings.py` | What you see locally |
| --- | --- |
| `SECURE_SSL_REDIRECT = True` | every `http://127.0.0.1:8000` request 301s to `https://` — the page never loads |
| `SESSION_COOKIE_SECURE` / `CSRF_COOKIE_SECURE` | cookies are dropped over http, so login bounces you back to the login page with no error |
| `SECURE_HSTS_SECONDS = 31536000` | your browser pins localhost to https for a year, so it keeps failing after you fix the rest |
| `STORAGES["staticfiles"]` (whitenoise) | static files expected from `collectstatic` rather than straight from `static/` |
| `ALLOWED_HOSTS` from env | `You must set settings.ALLOWED_HOSTS if DEBUG is False` |

**`sales_app/settings_dev.py` fixes exactly these and nothing else.** It does
`from .settings import *`, so it cannot drift out of sync the way the older
`sales_app/local_settings.py` (a full hand-copy, deleted in ISA-16) did. It also refuses to start
if `DB_HOST` is not a local address, so a stray `.env` cannot point your dev
server at production.

> `sales_app/local_settings.py` is gone (ISA-16) and stays gitignored. It was a
> stale copy that omitted the test-database branch, so `manage.py test` under it
> targeted whatever `DB_NAME` pointed at — which in the standard `.env` is
> production RDS. If you still have a local copy, delete it.

**Why local dev uses one database and no router.** In production
`routers/db_router.py` splits the schema across two databases: the auth apps
live in `for_auth`, everything else in `default`. Its `allow_migrate()` also
returns `False` for every non-auth app on `default`, because the sales_app
tables there are owned by the data pipeline rather than by Django. The
consequence is easy to miss: run `manage.py migrate` against a fresh database
with the router active and Django creates **one** table (`django_migrations`),
marks every other migration as applied, and reports success. `settings_dev`
therefore sets `DATABASE_ROUTERS = []` and points both aliases at the same
local database — the same thing `settings.py:198` already does for tests.

### One-time setup

The order below matters. Running `migrate` first fails with
`relation "financial_status" does not exist` — see step 3.

1. **Start PostgreSQL.** The repo ships a `docker-compose.yml` with the same
   `postgres:16` CI uses, already creating `isa_local`:
   ```
   docker compose up -d db
   ```
   With your own Postgres instead, create the database named in your `.env`
   (`isa_local` by default): `createdb -U postgres isa_local`.

2. **Copy the env template** and edit the `DB_*` values to match your Postgres
   (the port in particular — the defaults assume 5432):
   ```
   cp .env.example .env
   ```

3. **Create the unmanaged tables — before migrating.** Five sales_app models
   are `managed = False` (`users`, `financial_status`, `cpi_data`,
   `financial_metrics`, `fha_calculations`); in production those tables belong
   to the data pipeline, so Django never creates them. Several migrations are
   raw SQL against them (0005 does
   `ALTER TABLE financial_status ADD COLUMN IF NOT EXISTS campaign_date`), so
   `migrate` errors out if they are absent:
   ```
   python manage.py create_unmanaged_tables --settings=sales_app.settings_dev
   ```

4. **Run migrations:**
   ```
   python manage.py migrate --settings=sales_app.settings_dev
   ```
   There is no second `--database=for_auth` pass: `settings_dev` disables the
   auth router and uses a single local database (see the note below).

5. **Create a login:**
   ```
   python manage.py createsuperuser --settings=sales_app.settings_dev
   ```
   On first sign-in the app redirects to `/account/two_factor/setup/` and
   requires an authenticator app — 2FA is enforced for every user.

### Every time

```
python manage.py runserver --settings=sales_app.settings_dev
```

Or export it once so you can drop the flag:

```
export DJANGO_SETTINGS_MODULE=sales_app.settings_dev     # macOS/Linux
$env:DJANGO_SETTINGS_MODULE="sales_app.settings_dev"     # PowerShell
```

A fresh local database has no client data. Ask the team for a sanitised dump, or
work against the seeded test database.

### Troubleshooting

**`You're accessing the development server over HTTPS, but it only supports HTTP`**

Usually accompanied by:

```
code 400, message Bad request syntax ('\x16\x03\x03\x00\x9d\x01\x00\x00\x99...')
```

The server is running under plain `sales_app.settings` — you forgot
`--settings=sales_app.settings_dev`. `SECURE_SSL_REDIRECT` answers your request
with `301 Moved Permanently → https://127.0.0.1:8000/`, your browser follows it,
and `runserver` cannot speak TLS. Those `\x16\x03\x03` bytes are the browser's
TLS handshake arriving on a plain-HTTP socket.

Restart with the right settings module. To confirm which one is live, request
the site over http: `settings_dev` answers `302 → /account/login/`, plain
`settings` answers `301 → https://`.

**...and it still redirects to https after you fix that**

A `301 Moved Permanently` is cached by the browser *permanently*, so it keeps
redirecting on its own with the server no longer involved. Do one of:

* open the site in a private/incognito window,
* run on a different port (`runserver 127.0.0.1:8001`), or
* clear browsing data for that host.

Note this is a cached redirect, not HSTS: SecurityMiddleware only emits
`Strict-Transport-Security` on requests that are already secure, so the dev
server never sends it and nothing gets pinned.

**`ModuleNotFoundError` / `OSError` mentioning weasyprint, pango or gobject at startup**

`sales_app/views.py` imports `utils/pdf_utils.py` at module scope, which does
`from weasyprint import HTML` — so WeasyPrint's native libraries are required to
start the app at all, not just to render a PDF. On Elastic Beanstalk they are
installed by `.platform/hooks/prebuild/01_weasy_deps.sh`; locally you have to
install GTK/Pango yourself. Check with:

```
python -c "from weasyprint import HTML; print('ok')"
```

**`settings_dev refuses to start: DB_HOST is '...rds.amazonaws.com'`**

Working as intended — your `.env` points at a shared/production database.
Point `DB_HOST` at your own Postgres. See `.env.example`.

**`REFUSED by sales_app/prod_guard.py (ISA-17)`**

Same cause, caught for every management command, not only the dev server:
a database host in your environment is not local. Fix `.env` as above. If you
really meant production, see
[docs/runbooks/prod-management-commands.md](docs/runbooks/prod-management-commands.md).

**`relation "financial_status" does not exist` during `migrate`**

You ran `migrate` before `create_unmanaged_tables`. See step 3 of the one-time
setup above; the order matters.

### Running tests

Use plain `manage.py test` -- **not** `settings_dev`. `settings.py` already
swaps in the `DB_*_FOR_TEST` database when `test` is in the command line, and
overriding the settings module defeats that.

With `docker compose up -d db` running and the `.env.example` defaults, the
whole suite is the same command CI runs (the module list lives in
`.github/workflows/ci-cd.yml`):

```bash
python manage.py test sales_app.tests auth_app.tests --noinput
```

How the test database is built (`sales_app/test_runner.py`):

* On first use the runner creates `DB_NAME_FOR_TEST` (`isa_test_db` by
  default), creates the five `managed = False` tables, then runs every
  migration. You never run `create_unmanaged_tables` or `migrate` for tests.
* By default it **keeps** that database between runs (keepdb), so later runs
  start in seconds. Drop it (`dropdb -h 127.0.0.1 -U postgres isa_test_db`)
  whenever you want a clean one.
* `CI_FRESH_DB=1` builds it fresh and drops it afterwards -- what CI does,
  against a throwaway `postgres:16` service container. Nothing in CI talks to
  a shared database any more, so two runs can no longer deadlock each other.

Note that a `TestCase` calling `self.client.get()` needs
`@override_settings(SECURE_SSL_REDIRECT=False)`, or SecurityMiddleware 301s the
request before the view runs.

CI also lints the Python files your branch changes (not the whole repo, most
of which predates black) and fails on either tool. The first PR to touch a file
brings that whole file up to standard. Same check locally:

```bash
pip install black==26.10.1 ruff==0.17.1
files=$(git diff --name-only --diff-filter=ACMR origin/main...HEAD -- '*.py')
[ -n "$files" ] && black $files && ruff check --force-exclude --select F,E9 $files
```

**Excluded legacy files.** Nine files are skipped even when you change them:
the ones over 1,000 lines that already failed black or ruff on `main` when this
check was introduced. They're listed in `pyproject.toml` (black `force-exclude`,
ruff `extend-exclude`):

| File | Lines | black hunks | ruff findings |
| --- | ---: | ---: | ---: |
| `sales_app/views.py` | 13,569 | 141 | 43 |
| `sales_app/services.py` | 5,966 | 53 | 1 |
| `sales_app/tests/test_services.py` | 2,783 | 31 | 3 |
| `sales_app/models.py` | 2,362 | 17 | 0 |
| `sales_app/tests/test_dscr_book.py` | 2,289 | 11 | 0 |
| `sales_app/tests/test_household_soft_pull.py` | 1,300 | 31 | 0 |
| `sales_app/client_filters.py` | 1,215 | 11 | 0 |
| `sales_app/tests/test_household_merge.py` | 1,172 | 15 | 0 |
| `sales_app/dscr_book.py` | 1,075 | 2 | 0 |

**The list only shrinks.** Clean a file in its own PR (`black <file>` and
`ruff check --select F,E9 --fix <file>`, nothing else in the diff), then delete
it from both lists in `pyproject.toml`. Nothing is ever added:
`test_ci_test_registry` fails if the list grows.

## PDF Font Outlining & Illustrator Compatibility

To ensure that generated PDFs display correctly in vector editors like Adobe Illustrator (where missing fonts can cause text to appear broken), the application now automatically outlines all fonts in PDFs using Ghostscript. This converts all text to vector shapes, guaranteeing correct appearance regardless of installed fonts.

**How it works:**
- After generating PDFs with WeasyPrint, the app uses Ghostscript to convert all text to vector outlines before serving the file.
- This process is fully automated; no manual steps are required when downloading PDFs from the app.

**System Requirement:**
- You must have [Ghostscript](https://www.ghostscript.com/) installed on your system.
- On Ubuntu/Debian, install it with:
  ```
  sudo apt-get install ghostscript
  ```
- On macOS (with Homebrew):
  ```
  brew install ghostscript
  ```
- On Windows, download and install from the [official site](https://www.ghostscript.com/download/gsdnld.html).

**No additional Python packages are required for this feature.**

## Usage

After setting up and running the application, you can access it at `http://127.0.0.1:8000/`. Here's how to use the main features:

1. Client Management:
   - Upon opening the application, you'll see a list of all clients from the database.
   - Use the search bar to find clients by name.
   - Filter clients by states using the provided filtering options.

2. Detailed Client Information:
   - Click on a client's name to access their detailed financial information.

3. Email Generation:
   - In the client details view, you'll find an option to generate emails for the client.

4. PDF Generation and Editing:
   - Also in the client details view, you can preview a PDF of the client's information.
   - After generating the PDF preview, you have the option to edit the numbers as needed.
   - Once you're satisfied with the edits, click the "Download PDF" button to save the final version.

### Local Development
- The `main` branch is considered the locally stable release.
- Always fork from and create pull requests to the `main` branch for local development.

### Deployment
- The `heroku-deploy` branch is used specifically for deployment.
- This branch contains specific configurations for Heroku and cannot be run locally.

## Cached monthly savings (`precompute_savings`)

The `financial_status` table has a `cached_monthly_savings` column used for database-level sorting (for example, **HIGHEST SAVINGS** on the client list). Values are computed from the same financial logic as the detail view (`totalMonthlySavingsWithTaxes`).

**Automatic updates:** When a `FinancialStatus` row is saved through the Django ORM (normal forms/admin), a signal recomputes and writes `cached_monthly_savings`. Bulk updates, raw SQL, and changes that never touch `FinancialStatus` do not trigger this; use the command below when you need a full or targeted refresh.

**Product base-rate changes:** saving or deleting a `BaseRate` (Base Rates page or admin) sets `cached_monthly_savings` to NULL on the latest row of every client priced off that product, in the same transaction, then recomputes them in batches on a background thread in the web process (`sales_app/savings_refresh.py`). While a row is NULL the client list computes it live for the page on screen, so the column never shows a figure priced at the old rate. If the thread is cut short (deploy, worker restart), finish with `precompute_savings --only-null`. A rate changed by raw SQL or a data migration fires no signal: run a full `precompute_savings` afterwards, as after a deploy that changes pricing code. The engine's one-hour result cache needs none of this: its key includes `pricing_version()` (`sales_app/pricing_version.py`), a hash of every base rate, the CPI table, the conforming loan limit in force and the pricing code itself.

Run management commands from the project root with your environment activated (for example, `conda activate good` if you use that environment).

### Full refresh (all users)

Default behavior recomputes savings for **every** user’s latest `FinancialStatus` row:

```bash
python manage.py precompute_savings --batch-size 2000
```

### Only rows where the cache is empty (`NULL`)

Incremental backfill:

```bash
python manage.py precompute_savings --only-null --batch-size 2000
```

### Subset of users from a CSV

CSV must have a header row. By default the column name is `user_id`:

```csv
user_id
214429
133660
```

```bash
python manage.py precompute_savings --input-csv path/to/users.csv --batch-size 2000
```

Use a different column name:

```bash
python manage.py precompute_savings --input-csv path/to/users.csv --user-id-column client_id
```

Combine with `--only-null` to process only CSV ids whose **latest** `FinancialStatus` still has `cached_monthly_savings` NULL:

```bash
python manage.py precompute_savings --input-csv path/to/users.csv --only-null
```

### Single user (testing)

```bash
python manage.py precompute_savings --user-id 133660
```

`--user-id` cannot be used together with `--input-csv`.

### Other flags

- `--use-cache` — use cached financial computation results when available (default is to recompute).
- `--all` — kept for backward compatibility; full recompute is already the default.

After **BaseRate** changes or large bulk imports, run a full `precompute_savings` (or a CSV subset) so list sorting stays aligned with current calculations.

## Contributing

Here's a guide on how you can contribute:

### 1. Set Up Your Development Environment

- Ensure you have Python 3.11 installed on your machine.
- Install Git if you haven't already.

### 2. Fork and Clone the Repository

1. Fork the repository by clicking the "Fork" button at the top right of the repository page.
2. Clone your forked repository to your local machine:
   ```
   git clone https://github.com/your-username/internal_sales_app.git
   cd internal_sales_app
   ```

### 3. Create a New Branch

Create a new branch for your feature or bugfix:
```
git checkout -b feature/your-feature-name
```
Use a descriptive name for your branch, e.g., `feature/add-sales-dashboard` or `bugfix/fix-login-issue`.

### 4. Make Your Changes

- Implement your changes, following our coding standards and best practices.
- Write or update tests as necessary.
- Ensure your code is well-documented.

### 5. Commit Your Changes

Make meaningful commits as you work:
```
git add .
git commit -m "Add a concise, descriptive commit message"
```

### 6. Keep Your Fork Updated

Regularly sync your fork with the main repository:
```
git remote add upstream https://github.com/AlexBurski/internal_sales_app.git
git fetch upstream
git merge upstream/main
```

### 7. Push Your Changes

Push your changes to your fork:
```
git push origin feature/your-feature-name
```

### 8. Create a Pull Request

1. Go to the original repository on GitHub.
2. Click "Pull requests" and then "New pull request".
3. Select your fork and the branch you created.
4. Fill in the PR template with all relevant information.
5. Submit the pull request.

### 9. Code Review

- A team member will review your PR.
- Make any requested changes and push them to your branch.
- Engage in any discussion or clarification needed.

### 10. Merge

Once approved, a team member will merge your PR into the main branch.

### Additional Guidelines

- Follow the Python Style Guide (PEP 8).
- Write meaningful commit messages.
- Keep PRs focused - one feature or fix per PR.
- Update documentation as necessary.
- If you're unsure about anything, ask for help in the team chat or comment on the issue.

## Authors

👤 **Goodloan Software Developers Team**
