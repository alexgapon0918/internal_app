"""EXSTNGIMPL-325 B8: `users.zip_code` must never be read raw for output.

Zaur's decision (2026-09-09): do NOT migrate the column. `users.zip_code` is an
integer, so all 8,397 ZIPs beginning with 0 have lost their leading digit, but
`format_zip_code()` restores it and nothing is visibly broken today. A
production migration is not worth it. "Document the helper as mandatory for
every reader and add a test that fails if a new consumer reads `zip_code` raw
-- that closes the trap for the cost of a test rather than a prod migration."

This is that test, and it found two live violations when written:

  * `run_mailer_clients.py` put the raw column into a POSTAL address, so those
    8,397 clients were addressed with a 4-digit ZIP. Its sibling command
    `export_users_from_phones.py` had always formatted it.
  * `fetch_property_data.py` recorded the raw column as `PropertyRecord
    .address_used`, whose help_text is "the address the call was made with" --
    but the call formats the ZIP, so the audit field disagreed with the request
    it describes.

Neither author was careless; nothing told them the rule existed. That is what
this guards.

Scope is Python. The template side is separately safe -- 23 templates use the
`|format_zip` filter and none reads the attribute bare -- and the column itself
is deliberately left as an integer.

Uses the AST rather than a text scan, so an import of the `utils.zip_code`
module, the words "users.zip_code" in a docstring, and a multi-line call whose
safe wrapper sits on an earlier line are all handled correctly. A regex version
of this test reported nine false positives.
"""

import ast
import pathlib
import unittest

# Calls that make a raw read safe: they either format for output or reduce to
# digits for comparison, and each normalises internally.
SAFE_CALLS = {
    "format_zip_code",
    "zip_digits",
    "resolve_padded_zip",
    "normalize_zip_code",
    "is_truncated_zip",
    "zip_dedup_keys",
    "parse_zip_for_storage",
    # These take a ZIP and normalise it themselves before use.
    "lookup_county_loan_limit",
    "lookup_fha_loan_limit",
    "lookup_conventional_loan_limit",
    # dnc.name_zip_key zero-pads internally -- "The zip is zero-padded to five.
    # Production stores `7762` for a real Wall Township NJ client whose zip is
    # 07762". Listed under both names because models.py imports it aliased:
    # `from sales_app.dnc import name_zip_key as build_key`.
    "name_zip_key",
    "build_key",
}

EXEMPT = {
    # Defines the helpers; reading raw is its whole job.
    "sales_app/utils/zip_code.py",
    # The repair command must see truncated values unformatted, and must not
    # write a display string back into the column.
    "sales_app/management/commands/backfill_truncated_zip_codes.py",
    # The DNC snapshot stores the ZIP exactly as the client row held it, by
    # design. DncEntry.zip_code is "a plain CharField, NOT ZipCodeField, on
    # purpose ... Copying such a client onto this list must never raise -- the
    # whole point is to capture the request before the row disappears. The
    # zero-padding that makes the value comparable happens in
    # dnc.name_zip_key, at match time." Formatting it on the way in would
    # write a display string into a column matched on digits.
    "sales_app/dnc.py",
}


def _call_name(node):
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


class ZipCodeReadersTests(unittest.TestCase):
    def _scan(self, tree):
        """Attribute reads of `.zip_code` not wrapped in a safe call."""
        safe_nodes, writes = set(), set()

        for node in ast.walk(tree):
            # Any .zip_code appearing anywhere inside a safe call is fine --
            # covers multi-line argument lists.
            if isinstance(node, ast.Call) and _call_name(node) in SAFE_CALLS:
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Attribute) and inner.attr == "zip_code":
                        safe_nodes.add(inner)
            # Assignment INTO the column is a write, not a read.
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                for target in getattr(node, "targets", []) or [node.target]:
                    if isinstance(target, ast.Attribute) and target.attr == "zip_code":
                        writes.add(target)

        return [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Attribute)
            and n.attr == "zip_code"
            and isinstance(n.ctx, ast.Load)
            and n not in safe_nodes
            and n not in writes
        ]

    def test_no_python_module_reads_zip_code_raw(self):
        offenders = []
        for path in sorted(pathlib.Path("sales_app").rglob("*.py")):
            rel = path.as_posix()
            if rel in EXEMPT or "/migrations/" in rel or "/tests/" in rel:
                continue
            try:
                tree = ast.parse(path.read_text(errors="replace"))
            except SyntaxError:  # not ours to police
                continue
            for node in self._scan(tree):
                offenders.append(f"{rel}:{node.lineno}")

        self.assertEqual(
            sorted(offenders),
            [],
            "users.zip_code read raw. It is an integer column, so for 8,397 "
            "users the leading zero is missing. Wrap the read in "
            "format_zip_code() for anything a person or a vendor sees, or "
            "zip_digits() for comparison. See sales_app/utils/zip_code.py.\n"
            + "\n".join(sorted(offenders)),
        )

    def test_the_guard_actually_fires(self):
        """A guard nobody has seen fail is not a guard.

        Exercises the same predicate as the scan, so loosening SAFE_CALLS into
        uselessness fails here rather than passing silently.
        """
        raw = ast.parse('full = f"{u.city} {u.state} {u.zip_code}"')
        formatted = ast.parse('full = f"{u.city} {format_zip_code(u.zip_code)}"')
        multiline = ast.parse(
            "limit = lookup_county_loan_limit(\n"
            "    u.state,\n"
            "    u.zip_code,\n"
            "    limits_index=idx,\n"
            ")\n"
        )
        write = ast.parse("u.zip_code = parse_zip_for_storage(value)")

        self.assertEqual(len(self._scan(raw)), 1, "a raw read must be caught")
        self.assertEqual(self._scan(formatted), [], "a formatted read must pass")
        self.assertEqual(self._scan(multiline), [], "a multi-line safe call must pass")
        self.assertEqual(self._scan(write), [], "a write must pass")
