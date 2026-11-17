# DNC list screen with admin removal — design

**Ticket:** EXSTNGIMPL-265, item 3 of the three left open after the list shipped
2026-09-21.
**Date:** 2026-10-01
**Status:** approved, ready to plan

## Why

`dnc_blacklist` has two rows and no screen. The only way onto it is a rep
ticking "Do Not Call" in the delete-client dialog, or `seed_dnc_blacklist` run
by a developer. The only way off it is raw SQL.

Salvador asked for the way off (comment `17405`, 2026-09-30) and settled the
open questions in `17421`:

- **Admins only**, reason required, with a log entry.
- One direction for the eventual GHL sync; not this ticket.

Removing a person is a compliance action in the dangerous direction: it reopens
a TCPA-protected human to calling. So the audit matters more than the
convenience, and the screen is built around not losing the record of who did it
and why.

## Scope

In:

- A permission-gated page listing the blacklist, with search.
- Remove, with a required reason.
- Put back, for a row removed in error.

Out, each already its own tracked item:

- GHL DND tag sync (item 1).
- Slack alert on a high-drop batch (item 2).
- Any change to the pipeline filter. None is needed — see "No pipeline change".

## What already exists

Three facts that shape the design, all verified against `origin/beanstalk`
rather than assumed:

1. `DncBlacklist` already carries `removed_at`, `removed_by` and
   `removal_reason` (`sales_app/models.py`). The model docstring says why
   removal is a soft delete: *"The ticket asks for manual removal 'with
   audit', and a DELETE leaves no audit."* No schema change to `dnc_blacklist`.
2. `b1_export_list.py` in the `calculations` repo selects
   `WHERE removed_at IS NULL`. A removal therefore takes effect on the next
   batch by itself.
3. The portal gates features with Django permissions declared on
   `InternalUser` — `can_delete_client`, `can_access_investor_search` — applied
   with `@permission_required(..., raise_exception=True)` and mirrored in
   templates as `{% if perms.auth_app.x %}`.

## Architecture

### Permission

Add to `InternalUser.Meta.permissions`:

```python
("can_manage_dnc", "Can view the Do Not Call list and remove people from it")
```

It is declared on `InternalUser` in `auth_app`, not on `DncBlacklist`, and that
is load-bearing rather than stylistic. The comment already in that Meta block
explains it: `auth_permission` exists only in the `django-internal-users`
database. `sales_app` migrates against `goodloan`, where that table is absent,
so `create_permissions` would have nowhere to write the row and the permission
would simply never exist in production.

A new permission rather than reusing `can_delete_client`: deleting a client and
un-blacklisting a person are not equivalent risks, and should not share one
switch.

### Write operations

Both go in `sales_app/dnc.py`, beside `add_to_blacklist`. That module already
owns every DNC rule — the three match keys, the normalizers, and the
"a re-request reinstates" behaviour of `add_to_blacklist`. Putting removal in
the view would scatter those rules across two files and make them untestable
without an HTTP client; `models.py` is 1,800 lines and is not where this
behaviour is discoverable.

```python
def remove_from_blacklist(row_id, *, removed_by, removal_reason):
    """Deactivate one row. Returns True if this call did it.

    Conditional on removed_at IS NULL, so a double submit cannot overwrite the
    first removal's reason and remover -- those two fields ARE the audit trail
    this ticket asked for.
    """

def restore_to_blacklist(row_id, *, restored_by):
    """Reactivate a row removed in error. Returns True if this call did it.

    No reason required. Putting someone back on a do-not-call list is the safe
    direction; demanding paperwork for it would discourage fixing a mistake.
    """
```

Both use a conditional update rather than fetch-modify-save:

```python
updated = DncBlacklist.objects.filter(
    id=row_id, removed_at__isnull=True
).update(
    removed_at=timezone.now(),
    removed_by=removed_by,
    removal_reason=removal_reason,
)
return bool(updated)
```

`0` means somebody else got there first. The view reports that and writes
nothing.

A conditional update cannot tell "no such row" from "already removed" — both
return `0`. So the view resolves the row first with
`get_object_or_404(DncBlacklist, id=row_id)` and only then calls the helper.
The 404 comes from the lookup; a `False` from the helper therefore means
unambiguously "already in that state", and the two cases get different
messages.

`restore_to_blacklist` takes `restored_by` but has nowhere to store it — the
model has no `restored_by` column. It is accepted and used for the log line
only. Adding a column for it is deliberately not in scope.

The conditional update above clears only `removed_at`; `removed_by` and
`removal_reason` are deliberately left alone. Suppression keys on `removed_at`
alone — both `DncBlacklist.objects.active()` and the pipeline's
`b1_export_list.py` filter on it exclusively — so keeping the other two
columns changes nothing about whether the row suppresses. What it changes is
the audit: a restore no longer erases the record that a removal happened, who
did it, and why, which means that record survives to be read later (the admin
screen renders it on the row, see "Template" below) instead of being
indistinguishable from a row that was never touched.

### Views

Three, in `sales_app/views.py`, all `@login_required` plus
`@permission_required("auth_app.can_manage_dnc", raise_exception=True)`:

| View | Method | URL |
|---|---|---|
| `dnc_list_view` | GET | `dnc/` |
| `dnc_remove` | POST | `dnc/<int:row_id>/remove/` |
| `dnc_restore` | POST | `dnc/<int:row_id>/restore/` |

The two writes also carry `@require_http_methods(["POST"])`, matching
`elementix_create_prospect`. Both redirect back to `dnc_list` and report through
`messages`.

### Search

One box, matching the three things a row can be keyed on, because those are the
three things an admin will have to hand:

- name — tokenized on whitespace, each token checked against `first_name` OR
  `last_name`, and the tokens ANDed together, so "Joshua Barrington" and
  "Barrington Joshua" both match while "Joshua Rodier" matches nobody
- email — `email__icontains`, untokenized
- phone — digits of the input, compared against `phone_normalized__contains`

The phone case is the one with a trap. The box receives `614-306-2213` but the
column holds `6143062213`, so the input has its non-digits stripped first.
Reusing `dnc.normalize_phone` for this would be wrong: it returns `None` for
anything that is not exactly 10 digits, so a partial like `614` would silently
become a no-op search rather than a prefix match. The view strips with
`re.sub(r"\D", "", term)`, and drops a leading `1` off an 11-digit result,
same rule as `dnc.normalize_phone`.

Deciding whether a term is a phone search at all started as a digit-ratio
check (digits must be at least 70% of the term's characters), to keep a stray
digit in an email or a house-number name from also matching every row whose
phone happens to contain that digit. That ratio turned out to be the wrong
guard: it compares post-strip digits against the *whole* term including
separators, so values this same screen displays and must accept pasted back —
`"+1 614 306 2213"`, `"+1 (614) 306-2213"` — sank below 70% and were silently
not treated as phone searches. The guard is now simpler and strictly better:
a term containing any letter is never a phone search, full stop, because a
phone number never contains one and an email or name always does. The minimum
digit count of 3 still applies on top of that, so `"614"` keeps matching as a
partial phone search.

The search filters **both** sections, active and removed. An admin looking for
a name wants to know whether it is on the list, and "it was removed last
Tuesday by Salvador" is the answer in half the cases — hiding removed rows from
the search would make the audit trail unsearchable.

An empty search returns everything. There is no pagination — the table holds 2
rows, and adding paging before there is anything to page is cost without a
reader. If the GHL sync later feeds this table at volume, paging is a small,
obvious follow-up.

### Template

`templates/dnc_list.html`, modelled on `elementix_prospects.html`.

Two sections: active rows newest-first, then removed rows, sorted by
`removed_at` descending since that is the date column that section itself
displays, in a collapsed block showing `removed_at`, `removed_by` and
`removal_reason` — the audit has to be readable or it is not an audit. Each
active row has a Remove button opening a confirm dialog with a required
reason textarea; each removed row has Put back. An active row that carries a
non-empty `removal_reason` — meaning it was removed at some point and later
restored — gets a small muted badge naming that history, with who removed it
and why in the badge's `title`; otherwise a restored row would render
identically to one that was never touched, which is the exact gap "the
reactivation is visible" was glossing over above.

**Bootstrap 4, not 5.** These templates use `data-toggle` / `data-target` and
`ml-auto`. Reaching for the Bootstrap 5 API on a Bootstrap 4 page has already
broken this portal once — it killed the soft-pull Save button page-wide — so the
dialog markup follows the existing `user_action_buttons.html` delete dialog.

`templates/user_list.html` gets a nav link wrapped in
`{% if perms.auth_app.can_manage_dnc %}`, beside the existing
`can_access_bulk_pdf_generation` link.

## Data flow

```
rep deletes client + ticks box ──> dnc.add_to_blacklist ──┐
seed_dnc_blacklist ──────────────────────────────────────>├─> dnc_blacklist
                                                          │   (removed_at NULL)
admin clicks Remove ──> dnc.remove_from_blacklist ────────┘        │
admin clicks Put back ──> dnc.restore_to_blacklist                 │
                                                                   v
                                      calculations: b1_export_list.py
                                      SELECT ... WHERE removed_at IS NULL
                                                                   │
                                                                   v
                                      b3_remove drops matching batch rows
```

### No pipeline change

`b1_export_list.py` already filters on `removed_at IS NULL`, so a removal is
picked up by the next batch with no deploy to the `calculations` repo. This was
checked, not assumed — and it matters, because a change there would be a
production deploy on merge to `main` in that repo.

One interaction worth stating because it is easy to misread as a bug:
`add_to_blacklist` is idempotent on `source_user_id` and *clears* a previous
removal. So if an admin removes a former client and a rep later re-blacklists
that same client through the delete dialog, the row comes back active with a
blank `removal_reason`. That is correct and deliberate — the module docstring
says "a re-request reinstates", and someone asking a second time is asking a
second time.

## Error handling

| Case | Behaviour |
|---|---|
| Row id not found | 404 |
| Reason blank or whitespace-only | re-render with an error, nothing written |
| Already removed | message, no write, first removal's audit untouched |
| Already active on restore | message, no write |
| Reason very long | stored in full; `removal_reason` is a `TextField` |

The blank-reason check is server-side. The HTML `required` attribute is a
convenience for the admin, not the guard — a POST that skips the form must be
refused too.

## Testing

`sales_app/tests/test_dnc_admin.py`, ten tests:

1. The list shows an active row.
2. The list does not show a removed row in the active section.
3. Search finds a row by surname.
4. Search finds a row by a formatted phone (`614-306-2213` finds `6143062213`).
5. Search finds a row by email.
6. Remove writes `removed_at`, `removed_by` and `removal_reason`.
7. Remove with a blank reason writes nothing.
8. A second remove leaves the first removal's reason and remover intact.
9. Restore clears `removed_at` — keeping `removed_by` and `removal_reason` —
   putting the row back into `active()` and therefore back into the
   pipeline's export.
10. A logged-in user without `can_manage_dnc` gets 403 from the list view.

The suite has grown past these ten since. The extra tests cover full-name
search (both word orders, plus a negative control that the tokens AND rather
than OR), the E.164 formats the digit-ratio guard used to miss, the search
reaching the removed section, the log entries `remove_from_blacklist` and
`restore_to_blacklist` write, and the preserved audit — that a restored row
still shows its removal history on the active table rather than rendering
identically to a row that was never touched.

Test 10 is the one that is easy to get fake-green, and it is the reason this
section exists. **Superusers bypass permission checks entirely**, so clicking
through the page as the developer's own superuser account proves the page
renders and proves nothing about the gate. The same blind spot is live on
EXSTNGIMPL-322 today: that gate has never been exercised by a non-superuser,
and this project's own notes once recorded "403s for everyone" about it, which
was wrong for exactly this reason. Test 10 must therefore build a plain
`InternalUser` with no permissions and assert the 403.

Tests 7 and 8 are the other two worth defending: they are the audit-integrity
cases, and both are invisible in a click-through. Test 9 matters for a
different reason — restore is the operation that puts a person back under
suppression, so a restore that silently failed would leave a TCPA-protected
person exposed while the screen showed them as protected.

`@override_settings(SECURE_SSL_REDIRECT=False)` on the test class.
`settings.py` sets it unconditionally, so `SecurityMiddleware` 301s every
`self.client.get()` before the view runs, and every status assertion fails with
`301 != 200`.

### CI registration

`.github/workflows/ci-cd.yml` lists test modules explicitly, one per line, and
the new module must be added there (near the existing `test_dnc_*` entries at
~line 167). Forgetting it is the documented failure mode of this repo:
`test_ci_test_registry.py` exists because 26 modules and roughly 494 tests had
never once run in CI. That guard will fail the build if this step is missed,
which is the intended safety net rather than a reason to rely on memory.

## Deploy sequencing

1. Merge to `main` first. `main` is not a deploy branch in this repo; promote to
   `beanstalk` afterwards by cherry-picking onto a branch cut from
   `origin/beanstalk`. Never branch straight from `beanstalk` for development —
   a push there goes to production.
2. Apply `auth_app/0009` by hand. Deploys do not run migrations here.
   `AlterModelOptions` is a state-only operation; the actual `auth_permission`
   row is created by the `post_migrate` → `create_permissions` signal, and it
   must land in the **`django-internal-users`** database, not `goodloan`.
3. Verify by read-only SQL that the `can_manage_dnc` row exists in
   `auth_permission`. If it does not, the permission cannot be granted to
   anyone and the feature is inert.
4. Grant the permission to a group. Until somebody holds it, the page exists and
   only superusers can reach it — which is the loose end that left the Investor
   Search nav link hidden after EXSTNGIMPL-322 shipped.
5. Tell Salvador it is live, and who can use it.

Step 4 is not optional polish. Shipping steps 1–3 and stopping would mean
reporting the ticket done while the developer dependency Salvador asked to
remove is still there.
