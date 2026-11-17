"""ISA-16: secrets and client data stay out of the repo.

Unit tests for the pre-commit client-data check, plus the files this ticket
removed. The secret scanner itself (gitleaks) runs in the Hygiene workflow.
"""

import importlib.util
import os
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

ROOT = Path(settings.BASE_DIR)


def _tracked(*patterns):
    """Tracked files only: a developer's gitignored local exports must not
    fail the suite. Skips where git is unavailable."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "--", *patterns],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return [line for line in out.splitlines() if line]


def _checker():
    spec = importlib.util.spec_from_file_location(
        "check_pii_files", ROOT / "scripts" / "precommit" / "check_pii_files.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ClientDataCheckTests(SimpleTestCase):
    def setUp(self):
        self.check = _checker()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _file(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", newline="") as f:
            f.write(text)
        return path

    def test_blocks_the_soft_pull_detail_shape(self):
        path = self._file(
            "detail.csv",
            "user_id,batch,stratum,category,side,soft_value\n356150,b1,s,mortgage,soft,1000\n",
        )
        self.assertEqual(self.check.main([path]), 1)

    def test_blocks_identifying_columns_however_spelled(self):
        for header in (
            "First Name,Balance",
            "PHONE-NUMBER,x",
            "email\tfico",
            "Password",
        ):
            with self.subTest(header=header):
                suffix = ".tsv" if "\t" in header else ".csv"
                path = self._file("x" + suffix, header + "\n")
                self.assertEqual(self.check.main([path]), 1)

    def test_blocks_spreadsheets_outright(self):
        path = self._file("book.xlsx", "")
        self.assertEqual(self.check.main([path]), 1)

    def test_allows_reference_data(self):
        path = self._file(
            "rates.csv", "state,policy_form,avg_annual_premium_usd\nCA,HO-3,1500\n"
        )
        self.assertEqual(self.check.main([path]), 0)

    def test_ignores_non_tabular_files(self):
        path = self._file("notes.md", "user_id,first_name\n")
        self.assertEqual(self.check.main([path]), 0)

    def test_every_tracked_tabular_file_passes(self):
        files = _tracked("*.csv", "*.tsv", "*.xlsx", "*.xls")
        if files is None:
            self.skipTest("git not available")
        cwd = os.getcwd()
        os.chdir(ROOT)
        try:
            self.assertEqual(self.check.main(files), 0, files)
        finally:
            os.chdir(cwd)


class RemovedFilesTests(SimpleTestCase):
    def test_removed_files_are_untracked_and_ignored(self):
        ignore = (ROOT / ".gitignore").read_text()
        self.assertIn("docs/superpowers/reports/*.csv", ignore)
        self.assertIn("sales_app/local_settings.py", ignore)
        tracked = _tracked(
            "docs/superpowers/reports/softpull_vs_calc_detail.csv",
            "sales_app/local_settings.py",
        )
        if tracked is None:
            self.skipTest("git not available")
        self.assertEqual(tracked, [])

    def test_pre_commit_runs_the_scanner_and_the_data_check(self):
        config = (ROOT / ".pre-commit-config.yaml").read_text()
        self.assertIn("id: gitleaks", config)
        self.assertIn("check_pii_files.py", config)
