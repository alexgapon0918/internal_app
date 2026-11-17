# Elementix Portal UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the supplied `elementix_george.png` design as the portal's Investor Search pages, add name lookup, surface MLS-derived LTV and gross yield, and capture a prospect into a new portal-owned table.

**Architecture:** Three unchanged layers — `client.py` (transport), `mapping.py` (the only place vendor field names live), `source.py` (live-or-fixture switch) — plus one new `managed=True` model. Nothing writes to `users` or `financial_status`; those are pipeline-owned and `managed=False`.

**Tech Stack:** Django 5.1, PostgreSQL, Bootstrap 4.5, `requests`, `python-decouple`. Tests are `django.test.SimpleTestCase`/`TestCase` with `unittest.mock`; no test hits the network.

**Spec:** `docs/superpowers/specs/2026-08-18-elementix-portal-ui-design.md`

---

## Environment

This branch lives in a worktree with no `.venv` of its own. Use the main checkout's interpreter, with the worktree as the working directory:

```bash
PY="C:/Users/mamma/internal_sales_app/.venv/Scripts/python.exe"
```

Every test command below assumes `$PY` is set and the shell is at the worktree root. `.env` and `sales_app/local_settings.py` have already been copied in; `DB_*_FOR_TEST` in `.env` points the test runner at `isa_test_db` on port **5433**.

**Never run `black` in this repo** — it produces a 4,148-line phantom diff.

**Never run `manage.py test sales_app`** (the whole suite) — `test_database` hangs at 100% CPU on an unguarded amortization loop. Run modules individually.

The full baseline for this feature, green at 99 tests before any change:

```bash
$PY manage.py test sales_app.tests.test_elementix_client sales_app.tests.test_elementix_source \
  sales_app.tests.test_elementix_views sales_app.tests.test_elementix_mapping \
  sales_app.tests.test_elementix_cohort sales_app.tests.test_elementix_scoring \
  sales_app.tests.test_elementix_truth
```

---

## File Structure

| File | Responsibility | Change |
|---|---|---|
| `sales_app/utils/elementix/client.py` | HTTP transport, retries, fair-lending guard | Modify — add `post()`, extend guard to bodies |
| `sales_app/utils/elementix/mapping.py` | Vendor field names → plain dicts | Modify — search results, graduation, MLS, grantee rule |
| `sales_app/utils/elementix/source.py` | live-or-fixture switch | Modify — add `search_by_name()` |
| `sales_app/utils/elementix/fixtures.py` | synthetic RAW payloads | Modify — add search fixtures + MLS keys |
| `sales_app/models.py` | ORM | Modify — add `ElementixProspect` |
| `sales_app/migrations/0023_elementix_prospect.py` | schema | Create |
| `sales_app/views.py` | HTTP, auth, context | Modify — name search, create-record view |
| `sales_app/urls.py` | routes | Modify — one new route |
| `templates/elementix_search.html` | search page | Rewrite |
| `templates/elementix_person.html` | person page | Rewrite |
| `static/css/elementix.css` | scoped styling | Create |
| `sales_app/tests/test_elementix_client.py` | transport tests | Modify |
| `sales_app/tests/test_elementix_mapping.py` | mapping tests | Modify |
| `sales_app/tests/test_elementix_source.py` | source tests | Modify |
| `sales_app/tests/test_elementix_views.py` | view + template tests | Modify |
| `sales_app/tests/test_elementix_prospect.py` | model + capture tests | Create |

---

## Task 0: Bring the branch current with origin/main

The branch is based on main from 2026-08-13; main has since moved **342 commits** and now carries migrations `0018` through `0022`. Adding `0018_elementix_prospect` here would create two migration `0018`s in one lineage and Django would refuse with "Conflicting migrations detected". A dry-run merge is clean.

**Files:**
- Modify: whole tree (merge commit)

- [ ] **Step 1: Confirm the merge is still clean**

```bash
git fetch origin
git merge-tree --write-tree --name-only origin/main HEAD
```

Expected: a single 40-character tree OID and nothing else. If a conflict list appears instead, stop and report — do not resolve blind.

- [ ] **Step 2: Merge**

```bash
git merge origin/main -m "Merge origin/main into feat/elementix-portal-ui

The elementix branch is based on main from 08-13; main has advanced 342
commits and now carries migrations 0018-0022. Merging first so the new
prospect migration numbers from 0023 rather than colliding on 0018.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

- [ ] **Step 3: Confirm the migration head**

```bash
ls sales_app/migrations/ | grep "^00" | tail -3
```

Expected: `0020_reconcile_unmanaged_tables.py`, `0021_softpull_check_constraints.py`, `0022_heloc_balance.py`.

- [ ] **Step 4: Re-run the baseline**

Run the full baseline command from the Environment section.
Expected: `Ran 99 tests` … `OK`. If main broke something, fix or report before continuing — you cannot tell a new bug from an inherited one otherwise.

---

## Task 1: POST transport, with the fair-lending guard covering bodies

> **Amended 2026-08-18 after code review.** Step 3 below specified `post()` as a
> near-verbatim copy of `get()`. That was wrong: the two copies drifted inside
> the single commit that created them, and the duplicated block holds all three
> invariants this client exists to enforce — the fair-lending refusal, the
> never-retry-an-auth-failure rule, and the budget counter. Both verbs now share
> one `_send(sender, kwarg, verb, path, payload, where)` helper, with `requests.get`
> / `requests.post` passed in so the tests' patch targets still bind.
>
> Review also found two holes that the copy would have doubled:
> - `_reject_blocked` inspected **top-level keys only**. A query string is flat,
>   but a JSON body is not, so `{"query": "a", "filters": {"gender": "male"}}`
>   reached the vendor. The guard now walks nested containers.
> - `resp.raise_for_status()` raises `requests.HTTPError`, which is caught by
>   neither `except` clause, so a **4xx escaped the transport un-wrapped** and
>   `source.py` — which catches only `ElementixError` — turned it into a 500.
>   `/search` takes operator free text, where a 400 is routine and a 429 is a
>   live risk on a metered trial. Both verbs now raise `ElementixError` on 4xx,
>   after the 401/403 branch.
>
> Later tasks inherit the shared helper. Do not reintroduce a per-verb ladder.

Global name search is `POST /api/v1/search`. The vendor documents POST as the PII-safe variant; a borrower's name must not sit in a query string or an access log.

The existing guard blocks `hasHispanicName` and `gender` in query params only. A POST route around it would be a fair-lending hole, so the guard moves to cover both.

**Files:**
- Modify: `sales_app/utils/elementix/client.py`
- Test: `sales_app/tests/test_elementix_client.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_client.py`:

```python
class PostTransportTests(SimpleTestCase):
    """POST exists for one reason: names do not belong in query strings."""

    def _resp(self, status=200, body=None):
        resp = mock.Mock()
        resp.status_code = status
        resp.json.return_value = body if body is not None else {"results": []}
        resp.raise_for_status.return_value = None
        return resp

    def test_post_sends_body_as_json_and_returns_parsed(self):
        with mock.patch("sales_app.utils.elementix.client.requests.post") as post:
            post.return_value = self._resp(body={"results": [{"id": "x"}]})
            with mock.patch.object(client, "api_key", return_value="k"):
                out = client.post("/search", {"query": "George Kartozia"})
        self.assertEqual(out, {"results": [{"id": "x"}]})
        self.assertEqual(post.call_args.kwargs["json"], {"query": "George Kartozia"})

    def test_post_counts_against_the_request_budget(self):
        before = client.request_count()
        with mock.patch("sales_app.utils.elementix.client.requests.post") as post:
            post.return_value = self._resp()
            with mock.patch.object(client, "api_key", return_value="k"):
                client.post("/search", {"query": "a"})
        self.assertEqual(client.request_count(), before + 1)

    def test_post_raises_auth_error_on_401_and_never_retries(self):
        with mock.patch("sales_app.utils.elementix.client.requests.post") as post:
            post.return_value = self._resp(status=401)
            with mock.patch.object(client, "api_key", return_value="k"):
                with self.assertRaises(ElementixAuthError):
                    client.post("/search", {"query": "a"})
        self.assertEqual(post.call_count, 1)

    def test_post_body_cannot_carry_a_blocked_fair_lending_filter(self):
        with mock.patch("sales_app.utils.elementix.client.requests.post") as post:
            with self.assertRaises(ElementixBlockedFilterError):
                client.post("/search", {"query": "a", "hasHispanicName": True})
        post.assert_not_called()

    def test_post_body_cannot_carry_gender_either(self):
        with mock.patch("sales_app.utils.elementix.client.requests.post") as post:
            with self.assertRaises(ElementixBlockedFilterError):
                client.post("/search", {"query": "a", "gender": "male"})
        post.assert_not_called()
```

Check the imports at the top of that file already include `client`, `ElementixAuthError` and `ElementixBlockedFilterError`; add any that are missing.

- [ ] **Step 2: Run the tests to verify they fail**

```bash
$PY manage.py test sales_app.tests.test_elementix_client.PostTransportTests
```

Expected: FAIL — `AttributeError: module ... has no attribute 'post'`.

- [ ] **Step 3: Implement**

In `sales_app/utils/elementix/client.py`, replace `_reject_blocked` with a version that names what it inspects, and add `post()` after `get()`:

```python
def _reject_blocked(params: dict, where: str = "query") -> None:
    blocked = sorted(_BLOCKED_PARAMS & set(params or {}))
    if blocked:
        raise ElementixBlockedFilterError(
            "Refusing to send fair-lending-sensitive filter(s) to Elementix "
            f"({where}): {', '.join(blocked)}. Prospecting on inferred "
            "ethnicity or gender is ECOA/Reg B and Fair Housing exposure "
            "for a lender."
        )


def post(path: str, body: dict | None = None) -> dict:
    """POST an Elementix endpoint and return the parsed body.

    Exists for /search, which the vendor documents as the PII-safe variant of
    its GET twin: a person's name travels in the body rather than in a query
    string that would be logged by every proxy on the way. Same retry ladder,
    same budget counter, same never-retry-an-auth-failure rule as get().
    """
    global _request_count

    body = dict(body or {})
    _reject_blocked(body, where="body")

    url = f"{_base_url()}{path}"
    last_error = None

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            _request_count += 1
            resp = requests.post(
                url, json=body, headers=_headers(), timeout=_TIMEOUT
            )

            if resp.status_code in (401, 403):
                raise ElementixAuthError(
                    f"Elementix rejected the API key (HTTP {resp.status_code}). "
                    "The trial may have lapsed or the key may have been rotated."
                )

            if 500 <= resp.status_code < 600:
                last_error = f"Elementix returned HTTP {resp.status_code}."
                logger.error(
                    "Elementix 5xx on POST %s, attempt %s/%s",
                    path,
                    attempt,
                    _MAX_RETRIES,
                )
                if attempt < _MAX_RETRIES:
                    time.sleep(2**attempt)
                    continue
                raise ElementixError(last_error)

            resp.raise_for_status()
            # The path is logged; the body is not. It contains a person's name.
            logger.info(
                "Elementix POST %s -> %s (request %s this process)",
                path,
                resp.status_code,
                _request_count,
            )
            return resp.json()

        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = f"Could not reach Elementix: {exc}"
            logger.warning(
                "Elementix network error on POST %s, attempt %s/%s",
                path,
                attempt,
                _MAX_RETRIES,
            )
            if attempt < _MAX_RETRIES:
                time.sleep(2**attempt)
                continue
            raise ElementixError(last_error)

        except ValueError as exc:
            raise ElementixError(
                f"Elementix returned a non-JSON body for POST {path}: {exc}"
            )

    raise ElementixError(last_error or f"The Elementix request to {path} failed.")
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_client
```

Expected: all pass, including the pre-existing GET guard tests (the `where=` parameter defaults, so they are unaffected).

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/elementix/client.py sales_app/tests/test_elementix_client.py
git commit -m "feat(elementix): POST transport, with the fair-lending guard on bodies

Global name search is POST /search -- the vendor's PII-safe variant, so a
borrower's name never reaches a query string or an access log. The guard on
hasHispanicName/gender now inspects request bodies too, so the new route
cannot be used to walk around it.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 2: Normalize search results

`POST /search` returns people, companies and addresses in one list. A company has no `/person/{id}` detail page, so an unfiltered result set produces links that 404. `highlightedName` contains vendor-supplied `<mark>` markup and must never be rendered unescaped.

**Files:**
- Modify: `sales_app/utils/elementix/mapping.py`
- Test: `sales_app/tests/test_elementix_mapping.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_mapping.py`:

```python
class SearchResultTests(SimpleTestCase):
    """Shaped from the live 200 for "George Kartozia" on 2026-08-18."""

    GEORGE = {
        "id": "288bc70d-99a2-5634-a21e-5bb0fd136fbd",
        "name": "GEORGE KARTOZIA",
        "entityType": "person",
        "highlightedName": "<mark>GEORGE KARTOZIA</mark>",
        "ownershipCount": 10,
        "personCurrentExposure": 2000125,
        "mortgageCount": 16,
        "deedCount": 5,
        "state": "MD",
    }

    def test_reads_the_confirmed_field_names(self):
        row = mapping.normalize_search_result(self.GEORGE)
        self.assertEqual(row["id"], "288bc70d-99a2-5634-a21e-5bb0fd136fbd")
        self.assertEqual(row["name"], "GEORGE KARTOZIA")
        self.assertEqual(row["state"], "MD")
        self.assertEqual(row["current_exposure"], 2000125)
        self.assertEqual(row["mortgage_count"], 16)
        self.assertEqual(row["ownership_count"], 10)

    def test_vendor_markup_never_survives_into_the_page(self):
        row = mapping.normalize_search_result(self.GEORGE)
        self.assertNotIn("<mark>", str(row.values()))

    def test_companies_are_dropped_and_counted(self):
        rows = [self.GEORGE, dict(self.GEORGE, id="c1", entityType="company")]
        people, hidden = mapping.normalize_search_results(rows)
        self.assertEqual([p["id"] for p in people], [self.GEORGE["id"]])
        self.assertEqual(hidden, 1)

    def test_exposure_arriving_as_a_string_is_coerced(self):
        row = mapping.normalize_search_result(
            dict(self.GEORGE, personCurrentExposure="2000125.00")
        )
        self.assertEqual(row["current_exposure"], 2000125.0)

    def test_a_row_missing_every_optional_key_does_not_raise(self):
        row = mapping.normalize_search_result({"id": "x", "entityType": "person"})
        self.assertEqual(row["name"], "(unnamed)")
        self.assertEqual(row["current_exposure"], 0)
```

- [ ] **Step 2: Run to verify failure**

```bash
$PY manage.py test sales_app.tests.test_elementix_mapping.SearchResultTests
```

Expected: FAIL — `module 'mapping' has no attribute 'normalize_search_result'`.

- [ ] **Step 3: Implement**

Add the constants next to the other groups in `mapping.py`:

```python
# --- Global search (POST /search) --------------------------------------------
# CONFIRMED live 2026-08-18. This endpoint returns people, companies AND
# addresses in one list, so entityType is not decoration -- a company row has
# no /person/{id} page and linking to one 404s.
SEARCH_ID = "id"
SEARCH_NAME = "name"
SEARCH_ENTITY_TYPE = "entityType"
SEARCH_STATE = "state"
SEARCH_CURRENT_EXPOSURE = "personCurrentExposure"
SEARCH_MORTGAGE_COUNT = "mortgageCount"
SEARCH_OWNERSHIP_COUNT = "ownershipCount"
SEARCH_DEED_COUNT = "deedCount"
SEARCH_TYPE_PERSON = "person"
```

And the functions, next to `normalize_people`:

```python
def normalize_search_result(row: dict) -> dict:
    """One row of POST /search.

    highlightedName is deliberately NOT read. It carries vendor-supplied
    <mark> markup, and the only safe thing to do with third-party HTML is not
    to render it.
    """
    return {
        "id": _get(row, SEARCH_ID),
        "name": _get(row, SEARCH_NAME) or "(unnamed)",
        "state": _get(row, SEARCH_STATE) or "",
        "current_exposure": _num(row, SEARCH_CURRENT_EXPOSURE) or 0,
        "mortgage_count": _num(row, SEARCH_MORTGAGE_COUNT) or 0,
        "ownership_count": _num(row, SEARCH_OWNERSHIP_COUNT) or 0,
        "deed_count": _num(row, SEARCH_DEED_COUNT) or 0,
    }


def normalize_search_results(rows) -> tuple[list[dict], int]:
    """Returns (people, hidden_count).

    Non-person rows are reported rather than silently dropped: "3 company
    matches hidden" is information, an unexplained short list is not.
    """
    people, hidden = [], 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if _get(row, SEARCH_ENTITY_TYPE) != SEARCH_TYPE_PERSON:
            hidden += 1
            continue
        people.append(normalize_search_result(row))
    return people, hidden
```

- [ ] **Step 4: Run to verify pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_mapping
```

Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/elementix/mapping.py sales_app/tests/test_elementix_mapping.py
git commit -m "feat(elementix): normalize global search results

POST /search mixes people, companies and addresses; a company row has no
person page, so it is filtered and counted rather than linked. The vendor's
highlightedName markup is never read -- third-party HTML does not get
rendered.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 3: `source.search_by_name`, live and fixture

**Files:**
- Modify: `sales_app/utils/elementix/source.py`, `sales_app/utils/elementix/fixtures.py`
- Test: `sales_app/tests/test_elementix_source.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_source.py`:

```python
class SearchByNameTests(SimpleTestCase):
    LIVE_BODY = {
        "results": [
            {
                "id": "288bc70d",
                "name": "GEORGE KARTOZIA",
                "entityType": "person",
                "state": "MD",
                "personCurrentExposure": 2000125,
                "mortgageCount": 16,
                "ownershipCount": 10,
            }
        ],
        "totalResults": 1,
    }

    def test_live_mode_posts_the_query_and_normalizes(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="live"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source._post",
                    return_value=self.LIVE_BODY,
                ) as post:
                    result = source.search_by_name("George Kartozia")
        post.assert_called_once_with("/search", {"query": "George Kartozia"})
        self.assertEqual(result["source"], source.LIVE)
        self.assertEqual(result["people"][0]["name"], "GEORGE KARTOZIA")
        self.assertEqual(result["hidden"], 0)

    def test_blank_query_sends_no_request(self):
        with mock.patch("sales_app.utils.elementix.source._post") as post:
            result = source.search_by_name("   ")
        post.assert_not_called()
        self.assertEqual(result["people"], [])

    def test_fixture_mode_sends_no_request_and_is_labelled(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="fixture"):
            with mock.patch("sales_app.utils.elementix.source._post") as post:
                result = source.search_by_name("Marisol")
        post.assert_not_called()
        self.assertEqual(result["source"], source.FIXTURE)
        self.assertTrue(result["notice"], "fixture data must never be unlabelled")

    def test_auth_failure_falls_back_to_fixture_in_auto_mode(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="auto"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source._post",
                    side_effect=ElementixAuthError("key rejected"),
                ):
                    result = source.search_by_name("Marisol")
        self.assertEqual(result["source"], source.FIXTURE)
        self.assertIn("key rejected", result["notice"])

    def test_a_timeout_is_not_disguised_as_an_empty_result(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="auto"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source._post",
                    side_effect=ElementixError("timeout"),
                ):
                    with self.assertRaises(ElementixError):
                        source.search_by_name("Marisol")
```

- [ ] **Step 2: Run to verify failure**

```bash
$PY manage.py test sales_app.tests.test_elementix_source.SearchByNameTests
```

Expected: FAIL — `module 'source' has no attribute 'search_by_name'`.

- [ ] **Step 3: Implement the fixture side**

In `sales_app/utils/elementix/fixtures.py`, append:

```python
def search_by_name(query: str) -> list[dict]:
    """Fixture rows shaped like POST /search results, not like /people rows.

    The two endpoints return different shapes; a fixture that returned the
    /people shape here would hide exactly the bug this layer exists to catch.
    """
    needle = (query or "").strip().lower()
    if not needle:
        return []
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "entityType": "person",
            "state": p.get("personState") or "",
            "personCurrentExposure": p.get("totalVolume") or 0,
            "mortgageCount": p.get("mortgageCount") or 0,
            "ownershipCount": p.get("ownershipCount") or 0,
            "deedCount": 0,
        }
        for p in _PEOPLE
        if needle in (p.get("name") or "").lower()
    ]
```

- [ ] **Step 4: Implement the source side**

In `sales_app/utils/elementix/source.py`, extend the import line that currently reads `from .client import get as _get` so the module also has POST:

```python
from .client import get as _get
from .client import post as _post
```

Add the parameter constant beside `PARAM_STATE`:

```python
# CONFIRMED 2026-08-18. The GET twin rejects `q` with a 400 naming path
# ["query"]; POST is the vendor's documented PII-safe variant and is what we
# use, because a person's name does not belong in a query string.
PARAM_QUERY = "query"
```

And the function, after `search_people`:

```python
def _fixture_name_search(query: str, notice: str | None) -> dict:
    people, hidden = mapping.normalize_search_results(fixtures.search_by_name(query))
    return {"people": people, "hidden": hidden, "source": FIXTURE, "notice": notice}


def search_by_name(query: str) -> dict:
    """Return {"people": [...], "hidden": N, "source": ..., "notice": ...}.

    `hidden` counts company and address matches, which the vendor returns from
    the same endpoint and which have no person page.
    """
    query = (query or "").strip()
    if not query:
        return {"people": [], "hidden": 0, "source": None, "notice": None}

    current = mode()

    if current == FIXTURE:
        return _fixture_name_search(query, "ELEMENTIX_MODE=fixture.")

    if not is_configured():
        if current == LIVE:
            raise ElementixAuthError("No Elementix API key is configured.")
        return _fixture_name_search(query, "No Elementix API key is configured.")

    try:
        body = _post("/search", {PARAM_QUERY: query})
        rows = body.get("results") if isinstance(body, dict) else []
        people, hidden = mapping.normalize_search_results(rows)
        return {"people": people, "hidden": hidden, "source": LIVE, "notice": None}
    except ElementixAuthError as exc:
        if current == LIVE:
            raise
        logger.warning("Elementix auth failed; serving fixtures. %s", exc)
        return _fixture_name_search(query, str(exc))
```

- [ ] **Step 5: Run to verify pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_source
```

Expected: OK.

- [ ] **Step 6: Commit**

```bash
git add sales_app/utils/elementix/source.py sales_app/utils/elementix/fixtures.py sales_app/tests/test_elementix_source.py
git commit -m "feat(elementix): name lookup through the source layer

Only an auth failure falls back to fixtures; a timeout still surfaces as an
error rather than becoming an empty result that reads as 'no such person'.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 4: Lender graduation, as four explicit branches

The supplied mockup shows "Status: Private money only" for a borrower whose `firstPrivateMoneyDate` is **null** — the exact inversion of the truth. This task makes the panel read off the data.

**Files:**
- Modify: `sales_app/utils/elementix/mapping.py`
- Test: `sales_app/tests/test_elementix_mapping.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_mapping.py`:

```python
class LenderGraduationTests(SimpleTestCase):
    def test_institutional_from_the_start(self):
        """George's real shape: mortgage banker since 2023-12, never private."""
        out = mapping.lender_graduation(
            {"firstPrivateMoneyDate": None, "firstMortgageBankerDate": "2023-12-14"}
        )
        self.assertEqual(out["status"], "institutional_from_start")
        self.assertEqual(out["first_institutional_date"], "2023-12-14")
        self.assertIsNone(out["first_private_money_date"])

    def test_graduated_when_private_came_first(self):
        out = mapping.lender_graduation(
            {"firstPrivateMoneyDate": "2019-04-02", "firstBankDate": "2022-06-01"}
        )
        self.assertEqual(out["status"], "graduated")

    def test_private_money_only(self):
        out = mapping.lender_graduation({"firstPrivateMoneyDate": "2019-04-02"})
        self.assertEqual(out["status"], "private_only")

    def test_no_history_at_all(self):
        out = mapping.lender_graduation({})
        self.assertEqual(out["status"], "no_history")

    def test_earliest_institutional_date_wins(self):
        out = mapping.lender_graduation(
            {
                "firstBankDate": "2024-01-01",
                "firstMortgageBankerDate": "2023-12-14",
                "firstDebtFundDate": "2025-05-05",
            }
        )
        self.assertEqual(out["first_institutional_date"], "2023-12-14")


class PrivateMoneyShareTests(SimpleTestCase):
    def test_share_of_the_last_three_recorded_loans(self):
        loans = [
            {"date": "2026-02-02", "lender_type": "Private Money"},
            {"date": "2025-11-12", "lender_type": "Mortgage Banker"},
            {"date": "2025-11-07", "lender_type": "Mortgage Banker"},
            {"date": "2024-01-01", "lender_type": "Private Money"},
        ]
        self.assertEqual(mapping.private_money_share(loans), 1 / 3)

    def test_fewer_than_three_loans_yields_none_not_zero(self):
        """A 0% that means 'we don't know' reads as 'no private money'."""
        loans = [{"date": "2026-02-02", "lender_type": "Private Money"}]
        self.assertIsNone(mapping.private_money_share(loans))

    def test_no_loans_yields_none(self):
        self.assertIsNone(mapping.private_money_share([]))


class PersonOwnershipCountTests(SimpleTestCase):
    """The stat row shows current ownerships; normalize_person never read it."""

    def test_ownership_counts_come_off_the_detail_object(self):
        person = mapping.normalize_person(
            {"id": "x", "ownershipCount": 10, "ownershipRecordCount": 13}
        )
        self.assertEqual(person["ownership_count"], 10)
        self.assertEqual(person["ownership_record_count"], 13)

    def test_absent_counts_are_zero_not_missing(self):
        person = mapping.normalize_person({"id": "x"})
        self.assertEqual(person["ownership_count"], 0)
```

- [ ] **Step 2: Run to verify failure**

```bash
$PY manage.py test sales_app.tests.test_elementix_mapping.LenderGraduationTests sales_app.tests.test_elementix_mapping.PrivateMoneyShareTests
```

Expected: FAIL — `has no attribute 'lender_graduation'`.

- [ ] **Step 3: Implement**

Add constants beside the other `PERSON_FIRST_*` names in `mapping.py`:

```python
# The full graduation family, CONFIRMED on the detail object 2026-08-18.
# "Institutional" means anything that is not private money -- a bank, a credit
# union, a mortgage banker, an agency, an insurer, a debt fund, a servicer or
# a government lender.
PERSON_FIRST_CREDIT_UNION = "firstCreditUnionDate"
PERSON_FIRST_MORTGAGE_BANKER = "firstMortgageBankerDate"
PERSON_FIRST_INSURANCE = "firstInsuranceCompanyDate"
PERSON_FIRST_SERVICER = "firstServicerDate"
PERSON_FIRST_GOVERNMENT = "firstGovernmentLenderDate"

_INSTITUTIONAL_DATE_FIELDS = (
    PERSON_FIRST_BANK,
    PERSON_FIRST_CREDIT_UNION,
    PERSON_FIRST_MORTGAGE_BANKER,
    PERSON_FIRST_AGENCY,
    PERSON_FIRST_INSURANCE,
    PERSON_FIRST_DEBT_FUND,
    PERSON_FIRST_SERVICER,
    PERSON_FIRST_GOVERNMENT,
)

LENDER_TYPE_PRIVATE_MONEY = "Private Money"

# CONFIRMED on the detail object 2026-08-18. ownershipCount is what the person
# holds; ownershipRecordCount includes records that have ended. George: 10 and
# 13. The stat row shows both, because the gap is the exit history.
PERSON_OWNERSHIP_COUNT = "ownershipCount"
PERSON_OWNERSHIP_RECORD_COUNT = "ownershipRecordCount"
```

Add the two keys to the dict returned by `normalize_person`:

```python
        "ownership_count": _num(row, PERSON_OWNERSHIP_COUNT) or 0,
        "ownership_record_count": _num(row, PERSON_OWNERSHIP_RECORD_COUNT) or 0,
```

And the functions:

```python
def lender_graduation(person: dict) -> dict:
    """Has this borrower moved off private money onto institutional debt?

    Four states, read off the first*Date family rather than guessed. The
    supplied design showed "Private money only" for a borrower who had never
    taken private money at all, which is what this function exists to prevent.
    """
    private = _get(person, PERSON_FIRST_PRIVATE_MONEY)
    institutional_dates = sorted(
        d for f in _INSTITUTIONAL_DATE_FIELDS if (d := _get(person, f))
    )
    first_institutional = institutional_dates[0] if institutional_dates else None

    if private and first_institutional:
        status = "graduated" if first_institutional > private else "institutional_from_start"
    elif private:
        status = "private_only"
    elif first_institutional:
        status = "institutional_from_start"
    else:
        status = "no_history"

    return {
        "status": status,
        "first_private_money_date": private,
        "first_institutional_date": first_institutional,
    }


def private_money_share(loans) -> float | None:
    """Share of the last three RECORDED loans taken from private money.

    None -- not 0.0 -- when there are fewer than three loans. A 0% that really
    means "not enough history" renders as "no private money", which is a
    different and more flattering claim than the data supports.
    """
    rows = [l for l in (loans or []) if isinstance(l, dict)]
    if len(rows) < 3:
        return None
    recent = sorted(rows, key=lambda l: l.get("date") or "", reverse=True)[:3]
    private = sum(
        1 for l in recent if (l.get("lender_type") or "") == LENDER_TYPE_PRIVATE_MONEY
    )
    return private / 3
```

- [ ] **Step 4: Run to verify pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_mapping
```

Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/elementix/mapping.py sales_app/tests/test_elementix_mapping.py
git commit -m "feat(elementix): lender graduation as four explicit branches

The supplied design showed 'Private money only' for a borrower who has never
taken private money. Read the status off the first*Date family instead, and
return None rather than 0% when there is too little history to say.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 5: MLS block, LTV and gross yield

`mlsSalePrice` / `mlsRentPrice` are present on both loan and property rows. **DSCR is not computable** — the feed carries no interest rate, so there is no payment. Do not add one.

**Files:**
- Modify: `sales_app/utils/elementix/mapping.py`
- Test: `sales_app/tests/test_elementix_mapping.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_mapping.py`:

```python
class MlsDerivedTests(SimpleTestCase):
    """George's Bowie loan, from the live payload on 2026-08-18."""

    BOWIE = {
        "id": "6508835f",
        "mortgageAmount": "280000.00",
        "recordingDate": "2025-11-12",
        "lenderName": "NQM Funding",
        "lenderType": "Mortgage Banker",
        "loanPurpose": "refinance",
        "isBusinessPurpose": True,
        "mlsSalePrice": 350000,
        "mlsSaleStatus": "sold",
        "mlsRentPrice": 4650,
        "mlsRentStatus": "off_market",
        "propertyAddresses": [
            {"id": "bef56a62", "addressFull": "4912 ROCKY SPRING LN, BOWIE, MD 20715"}
        ],
    }

    def test_ltv_is_loan_over_mls_sale_price(self):
        loan = mapping.normalize_loan(self.BOWIE)
        self.assertAlmostEqual(loan["ltv"], 0.8)

    def test_gross_yield_is_annualised_rent_over_price(self):
        loan = mapping.normalize_loan(self.BOWIE)
        self.assertAlmostEqual(loan["gross_yield"], 4650 * 12 / 350000)

    def test_missing_sale_price_yields_none_never_zero(self):
        """A 0% LTV reads as good news. It must never be fabricated."""
        loan = mapping.normalize_loan(dict(self.BOWIE, mlsSalePrice=None))
        self.assertIsNone(loan["ltv"])
        self.assertIsNone(loan["gross_yield"])

    def test_zero_sale_price_does_not_divide_by_zero(self):
        loan = mapping.normalize_loan(dict(self.BOWIE, mlsSalePrice=0))
        self.assertIsNone(loan["ltv"])

    def test_missing_rent_leaves_yield_none_but_keeps_ltv(self):
        loan = mapping.normalize_loan(dict(self.BOWIE, mlsRentPrice=None))
        self.assertIsNone(loan["gross_yield"])
        self.assertAlmostEqual(loan["ltv"], 0.8)

    def test_mls_raw_values_are_carried_through(self):
        loan = mapping.normalize_loan(self.BOWIE)
        self.assertEqual(loan["mls_sale_price"], 350000)
        self.assertEqual(loan["mls_rent_price"], 4650)
        self.assertEqual(loan["mls_sale_status"], "sold")

    def test_no_dscr_key_is_produced(self):
        """The feed has no interest rate, so a payment cannot be derived."""
        loan = mapping.normalize_loan(self.BOWIE)
        self.assertNotIn("dscr", loan)

    def test_satisfaction_date_is_read(self):
        loan = mapping.normalize_loan(dict(self.BOWIE, satisfactionDate="2025-10-17"))
        self.assertEqual(loan["satisfaction_date"], "2025-10-17")
        self.assertFalse(loan["is_open"])

    def test_a_loan_with_no_satisfaction_is_open(self):
        self.assertTrue(mapping.normalize_loan(self.BOWIE)["is_open"])
```

- [ ] **Step 2: Run to verify failure**

```bash
$PY manage.py test sales_app.tests.test_elementix_mapping.MlsDerivedTests
```

Expected: FAIL — `KeyError: 'ltv'`.

- [ ] **Step 3: Implement**

Add constants beside the other `LOAN_*` names:

```python
# MLS block, CONFIRMED live 2026-08-18 on both mortgage and property rows.
# This is the only value proxy in the whole feed -- Elementix returns no
# assessed and no market value.
LOAN_SATISFACTION_DATE = "satisfactionDate"
MLS_SALE_PRICE = "mlsSalePrice"
MLS_SALE_STATUS = "mlsSaleStatus"
MLS_SALE_DOM = "mlsSaleDom"
MLS_RENT_PRICE = "mlsRentPrice"
MLS_RENT_STATUS = "mlsRentStatus"
```

Add the helper above `normalize_loan`:

```python
def _ratio(numerator, denominator):
    """None unless both sides are real and the denominator is non-zero.

    Deliberately not `or 0`. A missing denominator producing 0% would render
    as a 0% LTV, which reads as good news rather than as missing data.
    """
    if not numerator or not denominator:
        return None
    try:
        return numerator / denominator
    except ZeroDivisionError:
        return None


def _mls_block(row: dict) -> dict:
    sale_price = _num(row, MLS_SALE_PRICE)
    rent_price = _num(row, MLS_RENT_PRICE)
    return {
        "mls_sale_price": sale_price,
        "mls_sale_status": _get(row, MLS_SALE_STATUS) or "",
        "mls_sale_dom": _num(row, MLS_SALE_DOM),
        "mls_rent_price": rent_price,
        "mls_rent_status": _get(row, MLS_RENT_STATUS) or "",
        # Annualised gross rent over sale price. A cap-rate proxy, not a cap
        # rate: there are no expenses in this feed.
        "gross_yield": _ratio(
            rent_price * 12 if rent_price else None, sale_price
        ),
    }
```

Then extend `normalize_loan`'s returned dict — keep every existing key and add:

```python
        "satisfaction_date": _get(row, LOAN_SATISFACTION_DATE),
        "is_open": not _get(row, LOAN_SATISFACTION_DATE),
        # LTV against the MLS sale price. There is no DSCR here and there must
        # not be: the feed carries no interest rate, so no payment can be
        # derived without inventing one.
        "ltv": _ratio(_num(row, LOAN_AMOUNT), _num(row, MLS_SALE_PRICE)),
        **_mls_block(row),
```

Extend `normalize_property`'s returned dict the same way by adding `**_mls_block(row),` as its final entry.

- [ ] **Step 4: Run to verify pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_mapping
```

Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add sales_app/utils/elementix/mapping.py sales_app/tests/test_elementix_mapping.py
git commit -m "feat(elementix): MLS block with LTV and gross yield

The only value proxy in this feed -- there is no assessed or market value.
A missing denominator yields None, never 0%: a fabricated 0% LTV reads as
good news. No DSCR: the feed has no interest rate, so no payment exists.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 6: The grantee rule

`/person/{id}/properties` returns ownership records linked to this person's *transactions*, not properties they own. George's 13 rows include 1316 Pleasant Valley Rd twice — once as his holding, once as the buyers' ownership that succeeded it.

**Files:**
- Modify: `sales_app/utils/elementix/mapping.py`
- Test: `sales_app/tests/test_elementix_mapping.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_mapping.py`:

```python
class GranteeRuleTests(SimpleTestCase):
    """Both rows are real: George's holding, and the onward sale that
    succeeded it. Rendering the second as "his property" is wrong."""

    HIS = {
        "addressFull": "1316 PLEASANT VALLEY RD, WESTMINSTER, MD 21158",
        "grantees": ["VICEROY CAPITAL PARTNERS INC"],
        "startDate": "2024-03-21",
        "endDate": "2024-10-27",
        "soldConsideration": 395000,
    }
    THEIRS = {
        "addressFull": "1316 PLEASANT VALLEY RD, WESTMINSTER, MD 21158",
        "grantees": ["HANNAH NARCROSS", "COREY RICE"],
        "startDate": "2024-10-28",
        "endDate": None,
        "totalConsideration": 395000,
    }
    OWNER_NAMES = ["GEORGE KARTOZIA", "VICEROY CAPITAL PARTNERS INC", "BSI HOLDINGS LLC"]

    def test_entity_grantee_marks_the_row_as_his_holding(self):
        rows = mapping.normalize_properties([self.HIS], owner_names=self.OWNER_NAMES)
        self.assertTrue(rows[0]["is_own_holding"])

    def test_a_third_party_grantee_is_an_onward_sale(self):
        rows = mapping.normalize_properties([self.THEIRS], owner_names=self.OWNER_NAMES)
        self.assertFalse(rows[0]["is_own_holding"])

    def test_matching_is_case_and_whitespace_insensitive(self):
        row = dict(self.HIS, grantees=["  viceroy capital partners inc  "])
        rows = mapping.normalize_properties([row], owner_names=self.OWNER_NAMES)
        self.assertTrue(rows[0]["is_own_holding"])

    def test_entity_grantees_are_matched_too(self):
        row = {
            "addressFull": "X",
            "grantees": [],
            "entityGrantees": ["VICEROY CAPITAL PARTNERS INC"],
        }
        rows = mapping.normalize_properties([row], owner_names=self.OWNER_NAMES)
        self.assertTrue(rows[0]["is_own_holding"])

    def test_without_owner_names_nothing_is_claimed_either_way(self):
        """Absent the person's own names we cannot tell, and must not guess."""
        rows = mapping.normalize_properties([self.THEIRS])
        self.assertIsNone(rows[0]["is_own_holding"])

    def test_both_rows_survive_normalization(self):
        rows = mapping.normalize_properties(
            [self.HIS, self.THEIRS], owner_names=self.OWNER_NAMES
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["is_own_holding"] for r in rows], [True, False])
```

- [ ] **Step 2: Run to verify failure**

```bash
$PY manage.py test sales_app.tests.test_elementix_mapping.GranteeRuleTests
```

Expected: FAIL — `normalize_properties() got an unexpected keyword argument 'owner_names'`.

- [ ] **Step 3: Implement**

Replace `normalize_property` and `normalize_properties` in `mapping.py`:

```python
def _name_key(value) -> str:
    return " ".join(str(value or "").split()).upper()


def normalize_property(row: dict, owner_names: set[str] | None = None) -> dict:
    owners = _get(row, PROPERTY_GRANTEES, []) or []
    entity_owners = _get(row, PROPERTY_ENTITY_GRANTEES, []) or []
    names = [n for n in list(owners) + list(entity_owners) if isinstance(n, str)]

    # /person/{id}/properties returns ownership records linked to this person's
    # TRANSACTIONS, not properties they own -- the row created by the buyer who
    # purchased from them appears here too. None when we have no names to
    # compare against: "we cannot tell" is not the same claim as "not theirs".
    if owner_names:
        is_own_holding = any(_name_key(n) in owner_names for n in names)
    else:
        is_own_holding = None

    return {
        "address": _get(row, PROPERTY_ADDRESS) or "",
        "owner": ", ".join(names),
        "start_date": _get(row, PROPERTY_START),
        "end_date": _get(row, PROPERTY_END),
        "use_category": _get(row, PROPERTY_USE_CATEGORY) or "",
        "financing_status": _get(row, PROPERTY_FINANCING_STATUS) or "",
        "is_own_holding": is_own_holding,
        # Recorded consideration, not an appraisal. Labelled as such on the
        # page so nobody reads it as market value.
        "consideration": (
            _num(row, PROPERTY_TOTAL_CONSIDERATION)
            or _num(row, PROPERTY_SOLD_CONSIDERATION)
        ),
        **_mls_block(row),
    }


def normalize_properties(rows, owner_names=None) -> list[dict]:
    keys = {_name_key(n) for n in (owner_names or []) if n}
    return [
        normalize_property(r, keys or None) for r in (rows or []) if isinstance(r, dict)
    ]
```

- [ ] **Step 4: Run to verify pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_mapping sales_app.tests.test_elementix_source
```

Expected: OK. `source.person_detail` still calls `normalize_properties(rows)` with one argument, which stays valid.

- [ ] **Step 5: Pass the owner names through `source.person_detail`**

In `sales_app/utils/elementix/source.py`, inside `person_detail`, replace the `properties` line of the returned dict:

```python
            "properties": mapping.normalize_properties(
                properties,
                owner_names=[mapping._get(person, mapping.PERSON_NAME)]
                + [mapping._get(e, mapping.ENTITY_NAME) for e in (entities or [])],
            ),
```

Do the same in `_fixture_detail`, using `fixtures.get_entities(person_id)` for the entity names.

- [ ] **Step 6: Run the full feature suite**

```bash
$PY manage.py test sales_app.tests.test_elementix_client sales_app.tests.test_elementix_source \
  sales_app.tests.test_elementix_views sales_app.tests.test_elementix_mapping \
  sales_app.tests.test_elementix_cohort sales_app.tests.test_elementix_scoring \
  sales_app.tests.test_elementix_truth
```

Expected: OK.

- [ ] **Step 7: Commit**

```bash
git add sales_app/utils/elementix/mapping.py sales_app/utils/elementix/source.py sales_app/tests/test_elementix_mapping.py
git commit -m "feat(elementix): tell a holding apart from an onward sale

/person/{id}/properties returns records linked to the person's transactions,
so the buyer's ownership appears alongside the seller's. Match grantees
against the person's own and entity names; return None, not False, when we
have no names to compare against.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 7: `ElementixProspect` model and migration

**Files:**
- Modify: `sales_app/models.py`
- Create: `sales_app/migrations/0023_elementix_prospect.py`
- Create: `sales_app/tests/test_elementix_prospect.py`

- [ ] **Step 1: Write the failing tests**

Create `sales_app/tests/test_elementix_prospect.py`:

```python
"""The prospect table is a CAPTURE record, not a client.

`users` and `financial_status` are managed=False -- they belong to the
calculations pipeline. Nothing in this feature writes to them, and the test
at the bottom of this module is what keeps that true.
"""

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase

from sales_app.models import ElementixProspect


class ElementixProspectModelTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username="rep", password="x" * 12
        )

    def test_a_prospect_can_be_captured(self):
        p = ElementixProspect.objects.create(
            elementix_person_id="288bc70d",
            name="GEORGE KARTOZIA",
            state="MD",
            current_exposure="2000125.00",
            mortgage_count=16,
            ownership_count=10,
            entity_names=["VICEROY CAPITAL PARTNERS INC", "BSI HOLDINGS LLC"],
            created_by=self.staff,
        )
        self.assertEqual(p.entity_names[0], "VICEROY CAPITAL PARTNERS INC")

    def test_the_elementix_id_is_unique(self):
        ElementixProspect.objects.create(
            elementix_person_id="288bc70d", name="A", created_by=self.staff
        )
        with self.assertRaises(IntegrityError):
            ElementixProspect.objects.create(
                elementix_person_id="288bc70d", name="B", created_by=self.staff
            )

    def test_contact_stays_locked_by_default(self):
        p = ElementixProspect.objects.create(
            elementix_person_id="x", name="A", created_by=self.staff
        )
        self.assertFalse(p.contact_unlocked)

    def test_the_table_is_django_managed(self):
        """managed=False tables drift silently and cost five CI runs once."""
        self.assertTrue(ElementixProspect._meta.managed)
        self.assertEqual(ElementixProspect._meta.db_table, "elementix_prospects")
```

- [ ] **Step 2: Run to verify failure**

```bash
$PY manage.py test sales_app.tests.test_elementix_prospect
```

Expected: FAIL — `ImportError: cannot import name 'ElementixProspect'`.

- [ ] **Step 3: Add the model**

Append to `sales_app/models.py`:

```python
class ElementixProspect(models.Model):
    """One investor captured from Elementix into our own records.

    This is a CAPTURE record, not a client. `users` and `financial_status` are
    managed=False and belong to the calculations pipeline; writing an investor
    into them would expose it to the pipeline's loaders and to the positional
    data[] contract the portal reads. Promotion into `users` is a separate,
    later, deliberate act -- deliberately not built here.

    managed=True on purpose: the unmanaged tables in this app drift from
    Django's view of them silently, and that drift once failed five straight
    CI runs with nothing wrong in the feature under test.
    """

    id = models.BigAutoField(primary_key=True)
    elementix_person_id = models.CharField(
        max_length=64,
        unique=True,
        help_text="Elementix person UUID. The idempotency key for capture.",
    )
    name = models.CharField(max_length=200)
    state = models.CharField(max_length=2, blank=True, null=True)
    current_exposure = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Unsatisfied loan total at capture time, per Elementix.",
    )
    mortgage_count = models.IntegerField(blank=True, null=True)
    ownership_count = models.IntegerField(blank=True, null=True)
    entity_names = models.JSONField(
        default=list, help_text="Linked entity names as at capture time."
    )
    contact_unlocked = models.BooleanField(
        default=False,
        help_text=(
            "Stays False. Unlocking costs a credit and this vendor supplies no "
            "DNC, TCPA or line-type data, so it is a compliance decision "
            "rather than a button. No code here sets this True."
        ),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "elementix_prospects"
        managed = True
        app_label = "sales_app"
        indexes = [
            models.Index(fields=["created_at"], name="idx_elx_prospect_created"),
        ]

    def __str__(self):
        return f"{self.name} ({self.state or '??'}) from Elementix"
```

Confirm `from django.conf import settings` is already imported at the top of `models.py`; add it if not.

- [ ] **Step 4: Generate the migration**

```bash
$PY manage.py makemigrations sales_app --name elementix_prospect
```

Expected: `Migrations for 'sales_app': sales_app/migrations/0023_elementix_prospect.py - Create model ElementixProspect`.

If the number is not `0023`, Task 0 was skipped — stop and do it first.

- [ ] **Step 5: Verify no other model was swept in**

```bash
$PY manage.py makemigrations --check --dry-run
```

> **Corrected 2026-08-18 during execution.** Two claims in this task were wrong.
>
> **1. The precedent models don't exist here.** This task cited `PropertyRecord`
> and `ApiCallLedger` as the house style. **Neither is on this branch** — they live
> only on `feat/EXSTNGIMPL-315-completeness-audit`, and the claim came from reading
> `models.py` in the main checkout, which sits on that branch. Use **`Household`
> and `HouseholdMember`**, which follow the same portal-owned `managed = True`
> pattern.
>
> **2. `makemigrations --check` is NOT clean on this branch, and never was.** It
> proposes `CreateModel(FhaCalculation)` (a `managed = False` table that never got a
> state-only migration) and `AlterField(baserate.client_type)` (choices that drifted
> because migrations 0008–0011 seeded data via `RunPython` without updating field
> state). Confirmed by stashing the new model and re-running against the untouched
> branch: the same pair appears. This is the [[unmanaged-table-schema-drift]]
> condition, pre-existing and out of scope here.

Expected: the run proposes the two pre-existing drift operations above **plus** your model. **Read the generated file and strip every operation that is not `elementix_prospects`** before committing — do not let an incidental schema change to a pipeline-owned table ride along. If anything *other* than those two known operations appears, stop and investigate.

- [ ] **Step 6: Run to verify pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_prospect
```

Expected: OK.

- [ ] **Step 7: Commit**

```bash
git add sales_app/models.py sales_app/migrations/0023_elementix_prospect.py sales_app/tests/test_elementix_prospect.py
git commit -m "feat(elementix): ElementixProspect capture table

Portal-owned and managed=True. Nothing writes to users or financial_status,
which are pipeline-owned; promoting a prospect into a real client stays a
separate, deliberate act.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 8: The capture view

**Files:**
- Modify: `sales_app/views.py`, `sales_app/urls.py`
- Test: `sales_app/tests/test_elementix_prospect.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_prospect.py`:

```python
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from sales_app.models import Users


# settings.py sets SECURE_SSL_REDIRECT unconditionally, so without this every
# self.client.get() 301s before the view ever runs.
@override_settings(SECURE_SSL_REDIRECT=False)
class CaptureViewTests(TestCase):
    DETAIL = {
        "person": {
            "id": "288bc70d",
            "name": "GEORGE KARTOZIA",
            "state": "MD",
            "current_exposure": 2000125,
            "mortgage_count": 16,
            "entity_names": ["VICEROY CAPITAL PARTNERS INC"],
        },
        "entities": [],
        "loans": [],
        "properties": [],
        "distress": [],
        "source": "live",
        "notice": None,
    }

    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username="rep", password="Str0ngPass!234"
        )
        self.url = reverse("elementix_create_prospect", args=["288bc70d"])

    def test_login_is_required(self):
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(ElementixProspect.objects.count(), 0)

    def test_get_is_not_allowed(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_capture_creates_one_row(self):
        self.client.force_login(self.staff)
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=self.DETAIL
        ):
            self.client.post(self.url)
        p = ElementixProspect.objects.get()
        self.assertEqual(p.name, "GEORGE KARTOZIA")
        self.assertEqual(p.state, "MD")
        self.assertEqual(p.created_by, self.staff)

    def test_capture_is_idempotent(self):
        self.client.force_login(self.staff)
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=self.DETAIL
        ):
            self.client.post(self.url)
            self.client.post(self.url)
        self.assertEqual(ElementixProspect.objects.count(), 1)

    def test_capture_writes_nothing_to_the_pipeline_owned_users_table(self):
        """The whole point of the separate table. If this ever fails, an
        investor has been injected into the calculations pipeline's data."""
        self.client.force_login(self.staff)
        before = Users.objects.count()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=self.DETAIL
        ):
            self.client.post(self.url)
        self.assertEqual(Users.objects.count(), before)

    def test_an_unknown_person_is_not_captured(self):
        self.client.force_login(self.staff)
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=None
        ):
            resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(ElementixProspect.objects.count(), 0)
```

- [ ] **Step 2: Run to verify failure**

```bash
$PY manage.py test sales_app.tests.test_elementix_prospect.CaptureViewTests
```

Expected: FAIL — `NoReverseMatch: 'elementix_create_prospect' is not a valid view function or pattern name`.

- [ ] **Step 3: Add the view**

In `sales_app/views.py`, after `elementix_person_view`, add:

```python
@login_required
@require_http_methods(["POST"])
def elementix_create_prospect(request, person_id):
    """Capture one Elementix investor into our own records.

    Writes ONLY elementix_prospects. `users` and `financial_status` belong to
    the calculations pipeline and are managed=False; an investor injected into
    them would be picked up by loaders that know nothing about where the row
    came from.

    Idempotent on the Elementix person id: capturing twice is a no-op, not a
    duplicate and not an error. A rep who double-clicks is not making a
    mistake worth an error page.
    """
    try:
        result = elementix_source.person_detail(person_id)
    except ElementixError as exc:
        messages.error(request, f"Could not reach Elementix: {exc}")
        return redirect("elementix_person", person_id=person_id)

    if result is None:
        raise Http404("Elementix has no person with that id.")

    person = result["person"]
    prospect, created = ElementixProspect.objects.get_or_create(
        elementix_person_id=person_id,
        defaults={
            "name": person.get("name") or "(unnamed)",
            "state": (person.get("state") or "")[:2] or None,
            "current_exposure": person.get("current_exposure") or None,
            "mortgage_count": person.get("mortgage_count") or None,
            "ownership_count": person.get("ownership_count") or None,
            "entity_names": person.get("entity_names") or [],
            "created_by": request.user,
        },
    )

    if created:
        messages.success(request, f"{prospect.name} captured as a prospect.")
    else:
        messages.info(
            request,
            f"{prospect.name} was already captured on "
            f"{prospect.created_at:%d %b %Y}.",
        )
    return redirect("elementix_person", person_id=person_id)
```

Add `ElementixProspect` to the `sales_app.models` import list in `views.py`, and confirm `messages`, `redirect`, `require_http_methods` and `Http404` are already imported there (they are used elsewhere in the file).

- [ ] **Step 4: Add the route**

In `sales_app/urls.py`, after the `elementix_person` route:

```python
    path(
        "elementix/person/<str:person_id>/create-record/",
        views.elementix_create_prospect,
        name="elementix_create_prospect",
    ),
```

- [ ] **Step 5: Run to verify pass**

```bash
$PY manage.py test sales_app.tests.test_elementix_prospect
```

Expected: OK.

- [ ] **Step 6: Commit**

```bash
git add sales_app/views.py sales_app/urls.py sales_app/tests/test_elementix_prospect.py
git commit -m "feat(elementix): capture an investor as a prospect

POST-only, login required, idempotent on the Elementix person id. A test
asserts the users table row count is unchanged -- that is the guard that
keeps an investor out of the calculations pipeline's data.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 9: Name search in the search view

**Files:**
- Modify: `sales_app/views.py`
- Test: `sales_app/tests/test_elementix_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `sales_app/tests/test_elementix_views.py`, following the login and `@override_settings(SECURE_SSL_REDIRECT=False)` pattern already used in that file:

```python
class NameSearchViewTests(TestCase):
    NAME_RESULT = {
        "people": [
            {
                "id": "288bc70d",
                "name": "GEORGE KARTOZIA",
                "state": "MD",
                "current_exposure": 2000125,
                "mortgage_count": 16,
                "ownership_count": 10,
                "deed_count": 5,
            }
        ],
        "hidden": 0,
        "source": "live",
        "notice": None,
    }

    def test_a_name_query_calls_the_name_search(self):
        with mock.patch(
            "sales_app.views.elementix_source.search_by_name",
            return_value=self.NAME_RESULT,
        ) as by_name:
            with mock.patch(
                "sales_app.views.elementix_source.search_people"
            ) as by_filter:
                resp = self.client.get(reverse("elementix_search"), {"q": "George Kartozia"})
        by_name.assert_called_once_with("George Kartozia")
        by_filter.assert_not_called()
        self.assertContains(resp, "GEORGE KARTOZIA")

    def test_a_state_query_still_uses_the_people_filter(self):
        with mock.patch(
            "sales_app.views.elementix_source.search_people",
            return_value={"people": [], "source": "live", "notice": None},
        ) as by_filter:
            with mock.patch(
                "sales_app.views.elementix_source.segment_size", return_value=0
            ):
                self.client.get(reverse("elementix_search"), {"state": "MD"})
        by_filter.assert_called_once()

    def test_hidden_company_matches_are_reported_not_swallowed(self):
        result = dict(self.NAME_RESULT, hidden=3)
        with mock.patch(
            "sales_app.views.elementix_source.search_by_name", return_value=result
        ):
            resp = self.client.get(reverse("elementix_search"), {"q": "acme"})
        self.assertContains(resp, "3")

    def test_zero_name_matches_says_so(self):
        empty = {"people": [], "hidden": 0, "source": "live", "notice": None}
        with mock.patch(
            "sales_app.views.elementix_source.search_by_name", return_value=empty
        ):
            resp = self.client.get(reverse("elementix_search"), {"q": "nobody"})
        self.assertContains(resp, "No person matched")
```

- [ ] **Step 2: Run to verify failure**

```bash
$PY manage.py test sales_app.tests.test_elementix_views.NameSearchViewTests
```

Expected: FAIL — `search_by_name` never called.

- [ ] **Step 3: Implement**

Replace the body of `elementix_search_view` in `sales_app/views.py`:

```python
@login_required
def elementix_search_view(request):
    """Investor search. Free calls only -- no credits, no writes.

    Two searches on one page. A name goes to POST /search (global, no state
    needed); a state filter goes to GET /people. They are different endpoints
    returning different shapes, so they never run together -- a name query
    wins, because it is the more specific request.
    """
    query = (request.GET.get("q") or "").strip()
    filters = _elementix_filters(request)
    submitted = bool(request.GET)

    context = {
        "query": query,
        "filters": filters,
        "submitted": submitted,
        "people": [],
        "name_results": [],
        "hidden_matches": 0,
        "segment_size": None,
        "source": None,
        "notice": None,
        "error": None,
    }

    if query:
        try:
            result = elementix_source.search_by_name(query)
            context.update(
                name_results=result["people"],
                hidden_matches=result["hidden"],
                source=result["source"],
                notice=result["notice"],
            )
        except ElementixBlockedFilterError as exc:
            context["error"] = str(exc)
        except ElementixError as exc:
            context["error"] = str(exc)
    elif submitted:
        try:
            result = elementix_source.search_people(filters)
            context.update(
                people=result["people"],
                source=result["source"],
                notice=result["notice"],
                segment_size=elementix_source.segment_size(filters),
            )
        except ElementixBlockedFilterError as exc:
            context["error"] = str(exc)
        except ElementixError as exc:
            context["error"] = str(exc)

    return render(request, "elementix_search.html", context)
```

- [ ] **Step 4: Run to verify pass** (this will still fail on the two template assertions until Task 10; that is expected and noted in the next step)

```bash
$PY manage.py test sales_app.tests.test_elementix_views.NameSearchViewTests
```

Expected: `test_a_name_query_calls_the_name_search` and `test_a_state_query_still_uses_the_people_filter` PASS. The two assertions that inspect rendered text will pass once Task 10 lands the markup — run them again at the end of Task 10.

- [ ] **Step 5: Commit**

```bash
git add sales_app/views.py sales_app/tests/test_elementix_views.py
git commit -m "feat(elementix): name search on the search view

A name query goes to POST /search and wins over the state filter; the two
endpoints return different shapes and never run together.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 10: The design — stylesheet and both templates

> **Carried over from the Task 2 review.** The search page renders **two lists with
> different row shapes**, and they must keep **distinct context names** —
> `name_results` for the name matches, `people` for the state-filtered list. A
> name-search row has `ownership_count` / `deed_count` and has **no** `loan_count`
> and **no** `is_attorney_or_title`; a `/people` row is the reverse. Django renders
> a missing key as an empty string silently, so sharing a row partial between them
> would produce blank columns nobody notices. **Do not share a partial.**
>
> A consequence worth putting on the page: `/search` does not return the
> attorney/title-agent or support-staff flags, so **name-search results cannot carry
> the data-quality warning the `/people` list does**. An attorney or title agent
> looks like a prolific investor and is not one. Give the name-results table a short
> footnote saying that flag is unavailable on this endpoint, rather than letting a
> row read as clean when it was never checked.

**Files:**
- Create: `static/css/elementix.css`
- Rewrite: `templates/elementix_search.html`, `templates/elementix_person.html`

**Django comment trap:** `{# ... #}` spanning multiple lines **renders as visible text on the page**. Only single-line `{#` works. Use `{% comment %}...{% endcomment %}` for anything longer. Two existing tests guard this.

- [ ] **Step 1: Create the stylesheet**

Create `static/css/elementix.css`:

```css
/* Scoped to the two Elementix pages. Loaded after Bootstrap 4.5, which is
   what the rest of this portal runs on -- there is no base template here, so
   every page carries its own head and this file is included by exactly two. */

.elx { --elx-ink: #0b1220; --elx-muted: #6b7280; --elx-line: #e5e7eb;
       --elx-bg: #f4f7fb; --elx-accent: #1d4ed8; --elx-warn: #b45309; }
.elx { background: var(--elx-bg); color: var(--elx-ink); }
.elx-page { max-width: 1280px; margin: 0 auto; padding: 1.5rem 1rem 4rem; }

.elx-name { font-size: 2.25rem; font-weight: 800; letter-spacing: -.02em;
            margin: .25rem 0 .25rem; }
.elx-sub { color: var(--elx-muted); margin-bottom: 1.5rem; }

.elx-chip { display: inline-block; font-size: .75rem; font-weight: 600;
            padding: .2rem .55rem; border-radius: 999px; background: #fff;
            border: 1px solid var(--elx-line); color: var(--elx-muted); }
.elx-chip-state { color: var(--elx-accent); }

.elx-stats { display: grid; gap: .75rem; margin-bottom: 1.5rem;
             grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); }
.elx-stat { background: #fff; border: 1px solid var(--elx-line);
            border-radius: .75rem; padding: 1rem; }
.elx-stat-value { font-size: 1.5rem; font-weight: 700; line-height: 1.1; }
.elx-stat-label { font-size: .7rem; letter-spacing: .04em; text-transform: uppercase;
                  color: var(--elx-muted); margin-top: .35rem; }

.elx-card { background: #fff; border: 1px solid var(--elx-line);
            border-radius: .75rem; margin-bottom: 1.25rem; overflow: hidden; }
.elx-card > h2 { font-size: 1.1rem; font-weight: 700; margin: 0;
                 padding: 1rem 1.25rem .75rem; }
.elx-card-body { padding: 0 1.25rem 1.25rem; }

/* Wide tables scroll inside the card rather than the page. */
.elx-scroll { overflow-x: auto; }
.elx-table { width: 100%; border-collapse: collapse; font-size: .9rem; }
.elx-table th { font-size: .7rem; letter-spacing: .04em; text-transform: uppercase;
                color: var(--elx-muted); text-align: left; font-weight: 600;
                background: #f8fafc; padding: .6rem .75rem; white-space: nowrap; }
.elx-table td { padding: .65rem .75rem; border-top: 1px solid var(--elx-line);
                vertical-align: top; }
.elx-num { text-align: right; font-variant-numeric: tabular-nums; }

.elx-row-satisfied td { color: var(--elx-muted); }
.elx-row-onward { background: #fffbeb; }

.elx-prov { font-size: .7rem; font-weight: 600; padding: .15rem .5rem;
            border-radius: .3rem; white-space: nowrap; }
.elx-prov-signature { background: #dcfce7; color: #166534; }
.elx-prov-sos { background: #dbeafe; color: #1e40af; }
.elx-prov-research { background: #f3f4f6; color: #4b5563; }
.elx-prov-none { background: #fef3c7; color: var(--elx-warn); }

.elx-est { font-size: .65rem; color: var(--elx-muted); text-transform: uppercase;
           letter-spacing: .04em; }
.elx-none { color: var(--elx-muted); }

.elx-locked { background: #f8fafc; border: 1px solid var(--elx-line);
              border-radius: .75rem; padding: 1.25rem; }

@media (max-width: 640px) {
  .elx-name { font-size: 1.6rem; }
}
```

- [ ] **Step 2: Rewrite the search template**

Rewrite `templates/elementix_search.html`. Keep the existing `{% load %}` lines, the existing navbar block, the fixture-source banner and the existing state-filter form and results table; wrap the page in `<body class="elx">` / `<div class="elx-page">`, add `<link rel="stylesheet" href="{% static 'css/elementix.css' %}">` after the Bootstrap link, and insert this above the existing state form:

```html
<div class="elx-card">
    <h2>Find an investor by name</h2>
    <div class="elx-card-body">
        <form method="get" class="form-inline">
            <input type="text" name="q" value="{{ query }}" class="form-control mr-2"
                   style="min-width: 320px" placeholder="e.g. George Kartozia"
                   aria-label="Investor name">
            <button type="submit" class="btn btn-primary">Search</button>
        </form>
        {# No state is needed: this endpoint is national. #}
        <p class="elx-est mt-2">Searches every state. Costs one request, no credits.</p>
    </div>
</div>

{% if query %}
    <div class="elx-card">
        <h2>
            Name matches
            {% if name_results|length == 1 %}
                <span class="elx-chip">one match only</span>
            {% endif %}
        </h2>
        <div class="elx-card-body">
            {% if name_results %}
                <div class="elx-scroll">
                    <table class="elx-table">
                        <thead>
                            <tr>
                                <th>Name</th><th>State</th>
                                <th class="elx-num">Current exposure</th>
                                <th class="elx-num">Loans</th>
                                <th class="elx-num">Ownerships</th>
                            </tr>
                        </thead>
                        <tbody>
                            {% for p in name_results %}
                                <tr>
                                    <td>
                                        <a href="{% url 'elementix_person' p.id %}">{{ p.name }}</a>
                                    </td>
                                    <td>{{ p.state|default:"—" }}</td>
                                    <td class="elx-num">${{ p.current_exposure|floatformat:0|intcomma }}</td>
                                    <td class="elx-num">{{ p.mortgage_count|floatformat:0 }}</td>
                                    <td class="elx-num">{{ p.ownership_count|floatformat:0 }}</td>
                                </tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            {% else %}
                <p class="elx-none">No person matched that name.</p>
            {% endif %}

            {% if hidden_matches %}
                {% comment %}
                Companies and addresses come back from the same endpoint and
                have no person page. Saying how many were hidden is honest;
                a silently shorter list is not.
                {% endcomment %}
                <p class="elx-est mt-2">
                    {{ hidden_matches }} company or address match{{ hidden_matches|pluralize:"es" }} hidden —
                    only people have profiles.
                </p>
            {% endif %}
        </div>
    </div>
{% endif %}
```

- [ ] **Step 3: Rewrite the person template**

Rewrite `templates/elementix_person.html` to the mockup's order, keeping the existing head, navbar, fixture banner, error block and data-quality flag block. The sections, in order:

```html
<div class="d-flex justify-content-between align-items-start">
    <div>
        <a href="{% url 'elementix_search' %}">&larr; Back to search</a>
        <span class="elx-chip elx-chip-state ml-2">{{ person.state|default:"—" }}</span>
        <h1 class="elx-name">{{ person.name }}</h1>
        <p class="elx-sub">
            {{ person.entity_count }} linked entit{{ person.entity_count|pluralize:"y,ies" }}
            · {{ loans|length }} recorded loan{{ loans|length|pluralize }}
            {% if loans %}· most recent lender {{ loans.0.lender_name }}{% endif %}
        </p>
    </div>
    <div>
        <form method="post" action="{% url 'elementix_create_prospect' person_id %}">
            {% csrf_token %}
            <button type="submit" class="btn btn-primary">+ Create client record</button>
        </form>
    </div>
</div>

<div class="elx-stats">
    <div class="elx-stat">
        <div class="elx-stat-value">${{ person.current_exposure|floatformat:0|intcomma }}</div>
        <div class="elx-stat-label">Current exposure</div>
    </div>
    <div class="elx-stat">
        <div class="elx-stat-value">{{ person.recent_12mo|floatformat:0 }}</div>
        <div class="elx-stat-label">Loans, last 12 mo</div>
    </div>
    <div class="elx-stat">
        <div class="elx-stat-value">
            {% if average_loan %}${{ average_loan|floatformat:0|intcomma }}{% else %}<span class="elx-none">—</span>{% endif %}
        </div>
        <div class="elx-stat-label">Average loan</div>
    </div>
    <div class="elx-stat">
        <div class="elx-stat-value">
            {% if private_share is None %}<span class="elx-none">—</span>{% else %}{{ private_share|floatformat:0 }}%{% endif %}
        </div>
        <div class="elx-stat-label">Private money · last 3</div>
    </div>
    <div class="elx-stat">
        <div class="elx-stat-value">{{ person.ownership_count|floatformat:0 }}</div>
        <div class="elx-stat-label">Current ownerships</div>
    </div>
    <div class="elx-stat">
        <div class="elx-stat-value">{{ person.entity_count }}</div>
        <div class="elx-stat-label">Linked entities</div>
    </div>
    <div class="elx-stat">
        <div class="elx-stat-value">{{ person.preforeclosure_count|floatformat:0 }}</div>
        <div class="elx-stat-label">Preforeclosures</div>
    </div>
</div>
```

Then the Lender graduation card, driven by `graduation.status`:

```html
<div class="elx-card">
    <h2>Lender graduation</h2>
    <div class="elx-card-body">
        <table class="elx-table">
            <tr>
                <td>First private money</td>
                <td class="elx-num">
                    {% if graduation.first_private_money_date %}{{ graduation.first_private_money_date }}
                    {% else %}<span class="elx-none">Never used</span>{% endif %}
                </td>
            </tr>
            <tr>
                <td>First institutional debt</td>
                <td class="elx-num">
                    {{ graduation.first_institutional_date|default:"—" }}
                </td>
            </tr>
            <tr>
                <td>Status</td>
                <td class="elx-num">
                    {% if graduation.status == "graduated" %}Graduated to institutional
                    {% elif graduation.status == "institutional_from_start" %}Institutional from the start
                    {% elif graduation.status == "private_only" %}Private money only
                    {% else %}No lender history{% endif %}
                </td>
            </tr>
        </table>
    </div>
</div>
```

Then Linked entities. `normalize_entity` already returns a `provenance` list of `{kind, label, count, strength}` chips, so the template only maps `kind` onto a CSS class:

```html
<div class="elx-card">
    <h2>Linked entities</h2>
    <div class="elx-card-body elx-scroll">
        <table class="elx-table">
            <thead>
                <tr><th>Entity</th><th class="elx-num">Mortgages</th>
                    <th>Latest txn</th><th>How we know</th></tr>
            </thead>
            <tbody>
                {% for e in entities %}
                    <tr>
                        <td>
                            <strong>{{ e.name }}</strong><br>
                            <span class="elx-est">
                                {{ e.entity_type }} · {{ e.state }}{% if e.is_principal %} · principal{% endif %}
                            </span>
                        </td>
                        <td class="elx-num">
                            {% if e.mortgage_count %}{{ e.mortgage_count|floatformat:0 }}
                            {% else %}<span class="elx-none">—</span>{% endif %}
                        </td>
                        <td>{{ e.latest_transaction|default:"—" }}</td>
                        <td>
                            {% for chip in e.provenance %}
                                <span class="elx-prov elx-prov-{{ chip.kind }}">{{ chip.label }}</span>
                            {% empty %}
                                {% comment %}
                                An entity with no stated mechanism means we are
                                being asked to trust an unexplained edge. That
                                gets the warning chip, never a green one.
                                {% endcomment %}
                                <span class="elx-prov elx-prov-none">No stated link</span>
                            {% endfor %}
                        </td>
                    </tr>
                {% empty %}
                    <tr><td colspan="4" class="elx-none">No linked entities returned.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>
```

Then Recorded loans — **every** loan, not a truncated three:

```html
<div class="elx-card">
    <h2>Recorded loans</h2>
    <div class="elx-card-body elx-scroll">
        <table class="elx-table">
            <thead>
                <tr>
                    <th>Date</th><th class="elx-num">Amount</th><th>Lender</th>
                    <th>Lender type</th><th>Purpose</th><th>Status</th>
                    <th class="elx-num">LTV <span class="elx-est">MLS est</span></th>
                    <th class="elx-num">Yield <span class="elx-est">MLS est</span></th>
                    <th>Property</th>
                </tr>
            </thead>
            <tbody>
                {% for loan in loans %}
                    <tr class="{% if not loan.is_open %}elx-row-satisfied{% endif %}">
                        <td>{{ loan.date|default:"—" }}</td>
                        <td class="elx-num">${{ loan.amount|floatformat:0|intcomma }}</td>
                        <td>{{ loan.lender_name|default:"—" }}</td>
                        <td>{{ loan.lender_type|default:"—" }}</td>
                        <td>
                            {{ loan.purpose|default:"—"|capfirst }}
                            {% if loan.is_business_purpose %}<span class="elx-chip">biz</span>{% endif %}
                        </td>
                        <td>
                            {% if loan.is_open %}Open
                            {% else %}Satisfied {{ loan.satisfaction_date }}{% endif %}
                        </td>
                        <td class="elx-num">
                            {% if loan.ltv %}{{ loan.ltv|floatformat:0 }}%{% else %}<span class="elx-none">—</span>{% endif %}
                        </td>
                        <td class="elx-num">
                            {% if loan.gross_yield %}{{ loan.gross_yield|floatformat:1 }}%{% else %}<span class="elx-none">—</span>{% endif %}
                        </td>
                        <td>{{ loan.addresses|join:"; "|default:"—" }}</td>
                    </tr>
                {% empty %}
                    <tr><td colspan="9" class="elx-none">No loans returned.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>
```

Note: `loan.ltv` and `loan.gross_yield` are fractions; multiply in the view context (Task 10 Step 4) rather than in the template, which has no arithmetic.

Then Properties — every row, with onward sales marked:

```html
<div class="elx-card">
    <h2>Properties</h2>
    <div class="elx-card-body elx-scroll">
        <table class="elx-table">
            <thead>
                <tr><th>Address</th><th>Deeded owner</th><th>Since</th>
                    <th class="elx-num">Consideration</th><th>Held</th></tr>
            </thead>
            <tbody>
                {% for prop in properties %}
                    <tr class="{% if prop.is_own_holding is False %}elx-row-onward{% endif %}">
                        <td>{{ prop.address }}</td>
                        <td>{{ prop.owner|default:"—" }}</td>
                        <td>{{ prop.start_date|default:"—" }}</td>
                        <td class="elx-num">
                            {% if prop.consideration %}${{ prop.consideration|floatformat:0|intcomma }}
                            {% else %}<span class="elx-none">—</span>{% endif %}
                        </td>
                        <td>
                            {% if prop.is_own_holding is False %}Onward sale
                            {% elif prop.is_own_holding %}{% if prop.end_date %}Sold {{ prop.end_date }}{% else %}Held{% endif %}
                            {% else %}<span class="elx-none">Unknown</span>{% endif %}
                        </td>
                    </tr>
                {% empty %}
                    <tr><td colspan="5" class="elx-none">No properties returned.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>
```

Then Distress. Its empty state must say **"None returned"**, not "none exist" — that endpoint has come back empty for every person tried and its four field names are still transcription rather than observation:

```html
<div class="elx-card">
    <h2>Distress</h2>
    <div class="elx-card-body elx-scroll">
        <table class="elx-table">
            <thead>
                <tr><th>Date</th><th>Filing</th><th class="elx-num">Amount</th><th>Lender</th></tr>
            </thead>
            <tbody>
                {% for d in distress %}
                    <tr>
                        <td>{{ d.date|default:"—" }}</td>
                        <td>{{ d.filing_type|default:"—" }}</td>
                        <td class="elx-num">
                            {% if d.amount %}${{ d.amount|floatformat:0|intcomma }}
                            {% else %}<span class="elx-none">—</span>{% endif %}
                        </td>
                        <td>{{ d.lender|default:"—" }}</td>
                    </tr>
                {% empty %}
                    {% comment %}
                    "None returned" and not "none exist": this endpoint has
                    answered empty for every person tried, so an empty table
                    is as likely to mean the feed is silent as that the
                    borrower is clean.
                    {% endcomment %}
                    <tr><td colspan="4" class="elx-none">None returned.</td></tr>
                {% endfor %}
            </tbody>
        </table>
    </div>
</div>
```

Then the Contact block:

```html
<div class="elx-card">
    <h2>Contact</h2>
    <div class="elx-card-body">
        <div class="elx-locked">
            <strong>Contact unlock — not wired up</strong>
            <p class="mb-0 mt-2">
                Revealing phone, email and LinkedIn costs <strong>1 credit per person</strong>
                and is the only metered action on the platform. It stays shut until the spend
                is authorised and a DNC/TCPA scrub exists on our side — the vendor supplies no
                DNC, litigator or line-type data.
            </p>
            <button type="button" class="btn btn-secondary mt-3" disabled>
                Unlock contact · 1 credit
            </button>
        </div>
    </div>
</div>
```

- [ ] **Step 4: Add the derived context the templates need**

In `elementix_person_view` in `sales_app/views.py`, before `render`, add:

```python
    loans = result.get("loans") or []
    # Percentages, not fractions -- Django templates cannot do arithmetic.
    for loan in loans:
        loan["ltv"] = loan["ltv"] * 100 if loan.get("ltv") else None
        loan["gross_yield"] = (
            loan["gross_yield"] * 100 if loan.get("gross_yield") else None
        )

    amounts = [l["amount"] for l in loans if l.get("amount")]
    share = elementix_mapping.private_money_share(result.get("loans"))

    result["average_loan"] = sum(amounts) / len(amounts) if amounts else None
    result["private_share"] = share * 100 if share is not None else None
```

`private_money_share` must be called **before** the loop rescales the values — it reads `lender_type` and `date` only, so order is safe either way, but keep the call where shown.

Add `from sales_app.utils.elementix import mapping as elementix_mapping` to the imports in `views.py`.

> **Revised 2026-08-18 during execution — graduation is NOT threaded through the view.**
> An earlier draft had `source.person_detail` return an extra `person_raw` key so the
> view could call `lender_graduation` on it. That would put a **raw vendor dict in
> `views.py`**, which is precisely what the mapping boundary exists to prevent — and
> `person_detail` was since refactored onto a shared `_serve()` helper, so adding a
> key means editing two call sites for no gain.
>
> Instead, **`normalize_person` returns the graduation itself**. Add to its returned
> dict, in `mapping.py`:
>
> ```python
>         "graduation": lender_graduation(row),
> ```
>
> The template then reads `person.graduation.status` with no raw vendor data
> anywhere near a view, and it works identically on the live and fixture paths
> because both already go through `normalize_person`. Add a test asserting a person
> normalized from the real detail shape carries
> `graduation.status == "institutional_from_start"`.

- [ ] **Step 5: Run the view and template tests**

```bash
$PY manage.py test sales_app.tests.test_elementix_views
```

Expected: OK, including the two pre-existing `test_no_template_comment_leaks_into_the_page` guards and the four `NameSearchViewTests`.

- [ ] **Step 6: Collect static and eyeball the pages**

```bash
DB_NAME=isa_test_db DB_USER=postgres DB_PASSWORD='<test-db-password>' DB_HOST=127.0.0.1 DB_PORT=5433 \
DB_NAME_FOR_AUTH=isa_test_db DB_USER_FOR_AUTH=postgres DB_PASSWORD_FOR_AUTH='<test-db-password>' \
$PY manage.py runserver 127.0.0.1:8000 --noreload --settings=sales_app.local_settings
```

Visit `http://127.0.0.1:8000/elementix/`, search "George Kartozia", open the profile. Confirm against the live data recorded in the spec: current exposure **$2,000,125**, **16** loans, **13** properties, status **"Institutional from the start"**, private money **—** (not 0%), and the Bowie row showing **80%** LTV.

`DEBUG=False` caches templates — restart the server after editing one. 2FA blocks a normal login; mint a session server-side and set `document.cookie = "sessionid=<key>; path=/"`.

- [ ] **Step 7: Commit**

```bash
git add static/css/elementix.css templates/elementix_search.html templates/elementix_person.html sales_app/views.py sales_app/utils/elementix/source.py
git commit -m "feat(elementix): the supplied design, wired to verified fields

Layout from elementix_george.png; numbers from the live API. Lender type,
loan purpose, the 12-month count and the property count all differ from the
mockup, which was rendered before the mapping was verified. Full loan and
property tables rather than the mockup's truncated three and four.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Task 11: Final verification

- [ ] **Step 1: Run the whole feature suite**

```bash
$PY manage.py test sales_app.tests.test_elementix_client sales_app.tests.test_elementix_source \
  sales_app.tests.test_elementix_views sales_app.tests.test_elementix_mapping \
  sales_app.tests.test_elementix_cohort sales_app.tests.test_elementix_scoring \
  sales_app.tests.test_elementix_truth sales_app.tests.test_elementix_prospect
```

Expected: OK, with a count meaningfully above the 99 baseline.

- [ ] **Step 2: Run the neighbouring suites the merge could have disturbed**

```bash
$PY manage.py test sales_app.tests.test_services sales_app.tests.test_student_loan_consolidation \
  sales_app.tests.test_prefi_endpoint sales_app.tests.test_soft_pull_update
```

Expected: 248 tests, OK. These are unrelated to the feature; a failure here means Task 0's merge disturbed something.

- [ ] **Step 3: Confirm no stray migration**

```bash
$PY manage.py makemigrations --check --dry-run
```

Expected: **not** "No changes detected" — this branch carries pre-existing drift (see the Task 7 correction). The run must propose exactly two operations, `CreateModel(FhaCalculation)` and `AlterField(baserate.client_type)`, and **nothing touching `elementix_prospects`**. If `elementix_prospects` appears, migration `0023` does not match the model and must be fixed. If a third unrelated operation appears, something in this branch's models changed unintentionally — investigate before merging.

- [ ] **Step 4: Confirm the request budget was not burned**

```bash
git grep -n "requests.get\|requests.post" sales_app/tests/ | grep -v mock
```

Expected: no output — no test may reach the network.

- [ ] **Step 5: Push and open the PR**

```bash
git push -u origin feat/elementix-portal-ui
```

Then open a PR into `main` — **not** into `feat/elementix-investor-search`, which is 342 commits behind and would produce a misleading diff. Note in the body that this stacks on PR #268 and that **no CI runs on PRs into main in this repo**, so the test evidence is local.

---

## Out of scope, deliberately

The seven-role access model and the Clients / Processing / Team Management / Audit / Approvals nav from the mockup. Contact unlock and any credit spend. Promotion of a prospect into `users`. Phase 2 sync commands and the GHL push.

## Still blocking

The closing product. Every one of George's 16 loans is `isBusinessPurpose: true`, borrowed by an LLC from non-QM lenders, and GoodLoan originates no business-purpose loans. This plan builds the capture; it does not answer what we close these leads into. The signed Pilot / Cloud Service Agreement is likewise outstanding.
