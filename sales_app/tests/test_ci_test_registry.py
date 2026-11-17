"""Every test module is registered in ci-cd.yml, or this fails.

ci-cd.yml lists the test modules to run EXPLICITLY, one per line, so that
excluding one is a deliberate visible act. The cost is that adding a module is
a second, separate edit in an unrelated file -- and that edit keeps getting
lost.

Its own comment records the first time: "until 2026-08-06 only test_services
ran, and 34 household/Pre-Fi tests sat failing on a clean checkout because
nothing executed them." It then happened again. When this guard was written,
26 modules on disk were absent from the list -- 6,069 lines and roughly 494
tests that had never run in CI once, including six that shipped with
EXSTNGIMPL-325 and were reported live.

The failure is silent by construction: the suite passes locally, the pipeline
goes green, and the only symptom is tests that never execute. A reviewer
cannot see it in a diff, because the omission is the absence of a line in
another file.

So the registry checks itself. Add a module and forget the pipeline, and this
test names the module you forgot.
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# Documented exclusions. Each needs a reason here AND in ci-cd.yml's comment --
# a module silently dropped from the pipeline is exactly what this guards.
#
# Empty since ISA-03. The four test_elementix_client / _prospect /
# _prospect_list / _promotion modules sat here because they failed only against
# the STALE shared test database: migration 0027 was rewritten in place on
# 2026-08-20 (created_by went from a ForeignKey to a username string), a rewrite
# does not re-run where it is already recorded as applied, and that database
# kept the old column. CI now builds a fresh database from migrations on a
# throwaway Postgres for every run, and all four pass there.
EXCLUDED = set()


def _workflow_path():
    return Path(settings.BASE_DIR, ".github", "workflows", "ci-cd.yml")


def _listed_modules():
    """The module names ci-cd.yml actually runs."""
    lines = _workflow_path().read_text().splitlines()
    start = next(i for i, l in enumerate(lines) if "python manage.py test" in l)
    end = next(i for i in range(start, len(lines)) if "--noinput" in lines[i])
    listed = set()
    for line in lines[start + 1 : end]:
        match = re.match(r"\s*sales_app\.tests\.(\w+)\s*\\?\s*$", line)
        if match:
            listed.add(match.group(1))
    return listed


def _modules_on_disk():
    return {
        p.stem for p in Path(settings.BASE_DIR, "sales_app", "tests").glob("test_*.py")
    }


class EveryTestModuleRunsInCITests(SimpleTestCase):
    def test_no_module_is_missing_from_the_pipeline(self):
        missing = sorted(_modules_on_disk() - _listed_modules() - EXCLUDED)
        self.assertEqual(
            missing,
            [],
            "these test modules exist but ci-cd.yml never runs them -- add them "
            "to the list under 'Run tests', or add them to EXCLUDED here with a "
            f"reason: {missing}",
        )

    def test_the_list_names_no_module_that_is_gone(self):
        """A renamed or deleted module left in the list fails the whole
        pipeline with an import error, which is loud -- but it also means the
        list has drifted, so catch it here where the message is clear."""
        phantom = sorted(_listed_modules() - _modules_on_disk())
        self.assertEqual(
            phantom, [], f"ci-cd.yml lists modules that no longer exist: {phantom}"
        )

    def test_every_exclusion_is_justified_in_the_workflow(self):
        """An exclusion has to be visible where the list is, not only here."""
        comment = _workflow_path().read_text()
        for module in EXCLUDED:
            with self.subTest(module=module):
                self.assertIn(
                    module,
                    comment,
                    f"{module} is excluded but ci-cd.yml does not say why",
                )

    def test_no_module_is_listed_twice(self):
        """A merge can duplicate a line. Django then runs that module twice,
        which is only wasted minutes -- but it also means the list has been
        edited on two branches and nobody reconciled it, which is worth
        knowing. Caught for real merging beanstalk into the branch that first
        added these entries: test_review_queue landed on both sides."""
        lines = _workflow_path().read_text().splitlines()
        start = next(i for i, l in enumerate(lines) if "python manage.py test" in l)
        end = next(i for i in range(start, len(lines)) if "--noinput" in lines[i])
        named = [
            match.group(1)
            for line in lines[start + 1 : end]
            if (match := re.match(r"\s*sales_app\.tests\.(\w+)\s*\\?\s*$", line))
        ]
        duplicates = sorted({m for m in named if named.count(m) > 1})
        self.assertEqual(
            duplicates, [], f"ci-cd.yml lists these more than once: {duplicates}"
        )

    def test_auth_app_tests_run(self):
        """auth_app.tests covers login, 2FA and role permissions. Until ISA-03
        it was in no CI list at all, so a broken login could go green."""
        lines = _workflow_path().read_text().splitlines()
        start = next(i for i, l in enumerate(lines) if "python manage.py test" in l)
        end = next(i for i in range(start, len(lines)) if "--noinput" in lines[i])
        named = {line.strip().rstrip("\\").strip() for line in lines[start + 1 : end]}
        self.assertIn("auth_app.tests", named)

    def test_no_step_reads_a_database_secret(self):
        """CI tests against its own throwaway Postgres (ISA-03). A DB_* secret
        coming back would mean a step is talking to a shared or production
        database again -- the shared test database is what let two runs
        deadlock each other on 2026-10-06 and 2026-10-19."""
        text = _workflow_path().read_text()
        self.assertNotRegex(text, r"secrets\.DB_")

    def test_this_module_is_itself_registered(self):
        """A guard that does not run guards nothing."""
        self.assertIn("test_ci_test_registry", _listed_modules())

    def test_the_parser_reads_a_real_list(self):
        """If ci-cd.yml is restructured so the list no longer parses, every
        assertion above would pass against an empty set and this guard would
        quietly stop working."""
        listed = _listed_modules()
        self.assertGreater(
            len(listed), 50, "parsed too few modules -- has ci-cd.yml changed shape?"
        )
        self.assertIn("sales_app.tests.test_services".split(".")[-1], listed)


class IncludedTemplatesAreNotGitIgnoredTests(SimpleTestCase):
    """No template the Clients list includes may be hidden by a .gitignore rule.

    On 2026-10-01 `.gitignore`'s unanchored `client_*.html` -- there to stop
    rendered real-client pages being committed -- silently swallowed two new
    partials named `client_filter_drawer.html` and `client_saved_views.html`.
    `git status` listed neither, so the commit went in without them and the suite
    still passed, because the files existed on the machine that wrote them. A
    fresh checkout would have raised TemplateDoesNotExist on the Clients list.

    The test asks `git check-ignore`, not `git ls-files`: a brand-new template
    that simply has not been staged yet is fine -- `git status` shows it and the
    author will add it. An IGNORED one is the bug, because nothing will ever
    show it and no amount of care catches it.
    """

    def test_no_included_template_is_ignored_by_git(self):
        import subprocess

        root = Path(settings.BASE_DIR)
        source = (root / "templates" / "user_list.html").read_text(encoding="utf-8")
        includes = sorted(set(re.findall(r'{%\s*include\s+"([^"]+)"', source)))
        self.assertTrue(includes, "no includes found -- did user_list.html move?")

        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode != 0:
            self.skipTest("not a git work tree")

        ignored = []
        for name in includes:
            path = root / "templates" / name
            if not path.exists():
                continue
            result = subprocess.run(
                ["git", "check-ignore", "-q", f"templates/{name}"],
                cwd=root,
                capture_output=True,
                check=False,
            )
            if result.returncode == 0:
                ignored.append(f"templates/{name}")

        self.assertEqual(
            ignored,
            [],
            "a .gitignore rule hides these templates, so they can never be "
            "committed and a fresh checkout will raise TemplateDoesNotExist: "
            + ", ".join(ignored),
        )


# The legacy files CI's lint step skips, as introduced on 2026-10-20 (ISA-03):
# every .py file on main over 1,000 lines that failed black or ruff then.
# Frozen here so the list in pyproject.toml can only shrink.
LINT_EXCLUDED_AT_INTRODUCTION = frozenset(
    {
        "sales_app/views.py",
        "sales_app/services.py",
        "sales_app/models.py",
        "sales_app/client_filters.py",
        "sales_app/dscr_book.py",
        "sales_app/tests/test_services.py",
        "sales_app/tests/test_dscr_book.py",
        "sales_app/tests/test_household_soft_pull.py",
        "sales_app/tests/test_household_merge.py",
    }
)


def _lint_exclusions():
    import tomllib

    config = tomllib.loads(Path(settings.BASE_DIR, "pyproject.toml").read_text())
    ruff = set(config["tool"]["ruff"]["extend-exclude"])
    pattern = config["tool"]["black"]["force-exclude"]
    black = {alt.replace("\\.", ".") for alt in re.findall(r"[\w/]+\\\.py", pattern)}
    return ruff, black


class LintExclusionListOnlyShrinksTests(SimpleTestCase):
    """CI does not lint the files in pyproject.toml's exclusion lists. That is
    a temporary allowance for legacy files, so the lists may only lose
    entries: a file comes off once it has been cleaned, and none is added."""

    def test_no_file_is_added_to_the_ruff_list(self):
        ruff, _ = _lint_exclusions()
        self.assertEqual(
            sorted(ruff - LINT_EXCLUDED_AT_INTRODUCTION),
            [],
            "pyproject.toml's lint exclusion list only shrinks -- clean the "
            "file instead of excluding it",
        )

    def test_no_file_is_added_to_the_black_list(self):
        _, black = _lint_exclusions()
        self.assertEqual(sorted(black - LINT_EXCLUDED_AT_INTRODUCTION), [])

    def test_black_and_ruff_skip_the_same_files(self):
        ruff, black = _lint_exclusions()
        self.assertEqual(sorted(ruff), sorted(black))

    def test_every_excluded_file_still_exists(self):
        """A deleted or renamed file left on the list is dead weight; take it
        off rather than let the list look longer than the debt really is."""
        ruff, _ = _lint_exclusions()
        missing = sorted(f for f in ruff if not Path(settings.BASE_DIR, f).exists())
        self.assertEqual(missing, [])


class CodeOwnersTests(SimpleTestCase):
    """ISA-04. The main/beanstalk rulesets require a code-owner review, which
    is a no-op without a CODEOWNERS file -- the state until 2026-10. Losing
    a line here silently drops that review for the path, so pin them."""

    REQUIRED = (
        "/sales_app/services.py",
        "/sales_app/client_types.py",
        "/sales_app/settings.py",
        "/templates/",
        "/auth_app/",
        "/.github/",
    )

    def test_every_sensitive_path_has_an_owner(self):
        path = Path(settings.BASE_DIR, ".github", "CODEOWNERS")
        owned = {}
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pattern, *owners = line.split()
            owned[pattern] = owners
        for pattern in self.REQUIRED:
            with self.subTest(pattern=pattern):
                self.assertTrue(owned.get(pattern), f"{pattern} has no code owner")
