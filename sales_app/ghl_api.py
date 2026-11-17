"""Read-only GoHighLevel (LeadConnector v2) API client.

Only what the DND catch-up needs: page through one sub-account's contacts.
It can send GET requests and nothing else -- there is no method here that can
change anything in GHL, by design. Salvador's rule (EXSTNGIMPL-265 comment
17421) is one direction only, GHL into us.

Auth is a Private Integration Token (PIT) with the `contacts.readonly` scope,
sent as a Bearer token. A PIT is scoped to one sub-account but will not name
it: every location-discovery endpoint answers 401 for a PIT (probed
2026-10-06, docs/superpowers/specs/2026-10-06-ghl-dnd-sync-design.md), so the
locationId has to be supplied (settings.GHL_LOCATION_ID or --location-id).

Never log or raise with the token in the message.
"""

import logging
import time

import requests

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://services.leadconnectorhq.com"
API_VERSION = "2021-07-28"
# GET /contacts/ refuses a limit above 100.
MAX_PAGE_SIZE = 100
_RETRY_STATUSES = {429, 500, 502, 503, 504}


class GhlApiError(RuntimeError):
    """GHL refused or failed a request. The message never carries the token."""

    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


class GhlReadOnlyClient:
    def __init__(
        self,
        token,
        location_id,
        *,
        base_url=DEFAULT_BASE_URL,
        session=None,
        timeout=30,
        max_retries=5,
        sleep=time.sleep,
    ):
        if not token:
            raise GhlApiError("no GHL API token configured")
        if not location_id:
            raise GhlApiError("no GHL locationId configured")
        self.location_id = location_id
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self._sleep = sleep
        self._session = session or requests.Session()
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Version": API_VERSION,
            "Accept": "application/json",
        }
        self.requests_made = 0

    def _get(self, path, params):
        url = f"{self.base_url}{path}"
        for attempt in range(self.max_retries + 1):
            self.requests_made += 1
            try:
                response = self._session.get(
                    url, params=params, headers=self._headers, timeout=self.timeout
                )
            except requests.RequestException as exc:
                if attempt == self.max_retries:
                    raise GhlApiError(f"GET {path} failed: {type(exc).__name__}")
                self._sleep(2**attempt)
                continue

            if response.status_code in _RETRY_STATUSES and attempt < self.max_retries:
                retry_after = response.headers.get("Retry-After")
                try:
                    wait = float(retry_after) if retry_after else 2**attempt
                except ValueError:
                    wait = 2**attempt
                log.info(
                    "GHL GET %s -> %s; retrying in %ss",
                    path,
                    response.status_code,
                    wait,
                )
                self._sleep(wait)
                continue

            if response.status_code != 200:
                # GHL's error body is a short JSON message (e.g. "The token is
                # not authorized for this scope"); it never echoes the token.
                detail = ""
                try:
                    body = response.json()
                    detail = body.get("message") or body.get("error") or ""
                    if isinstance(detail, list):
                        detail = "; ".join(str(d) for d in detail)
                except ValueError:
                    pass
                raise GhlApiError(
                    f"GET {path} -> HTTP {response.status_code} {str(detail)[:200]}".strip(),
                    status=response.status_code,
                )
            try:
                return response.json()
            except ValueError:
                raise GhlApiError(f"GET {path} returned a body that is not JSON")
        raise GhlApiError(f"GET {path} kept failing after {self.max_retries} retries")

    def iter_contacts(self, *, page_size=MAX_PAGE_SIZE, max_pages=None):
        """Every contact in the sub-account, oldest cursor first.

        GET /contacts/ pages with the `startAfterId` / `startAfter` pair GHL
        returns in `meta`. Deliberately the plain listing, not the advanced
        search: it needs no filter syntax, so it cannot silently match nothing
        the way a mistyped search filter would. DND filtering happens on our
        side (ghl.dnd_sources).
        """
        page_size = max(1, min(int(page_size), MAX_PAGE_SIZE))
        params = {"locationId": self.location_id, "limit": page_size}
        pages = 0
        seen_cursors = set()
        while True:
            body = self._get("/contacts/", params)
            pages += 1
            contacts = body.get("contacts") or []
            yield from contacts

            meta = body.get("meta") or {}
            after_id = meta.get("startAfterId")
            after = meta.get("startAfter")
            if not contacts or len(contacts) < page_size or not after_id:
                return
            if max_pages is not None and pages >= max_pages:
                return
            cursor = (after_id, after)
            if cursor in seen_cursors:
                raise GhlApiError("GHL returned the same page cursor twice; stopping")
            seen_cursors.add(cursor)
            params = dict(params, startAfterId=after_id)
            if after is not None:
                params["startAfter"] = after
