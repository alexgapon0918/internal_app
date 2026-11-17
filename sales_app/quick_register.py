"""Quick Register (Epic 1): a rep creates a client from seven fields.

The rep types first name, last name, street address, ZIP, mobile phone and
email; city and state come from the ZIP. With QUICK_REGISTER_ATTESTED_CONSENT
on, the rep may also attest that the borrower authorized a soft pull
off-platform (signed form, recorded call or e-sign), attach or link the
evidence and tick a sworn attestation; that attestation is filed as one
append-only lead_consent_records row and the Pre-Fi pull runs against it.

DOB, SSN, income and FICO are deliberately not asked: the vendors fill what
they can and the profile lists the rest as blockers.

This module holds the parts that are not HTTP: form cleaning, ZIP -> city /
state, evidence storage, the consent record, the default loan level and the
blocker list. The view (views.quick_register) orchestrates them.
"""

import dataclasses
import hashlib
import logging
import os
import re
import uuid
from collections import Counter

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.utils import timezone
from django.utils.module_loading import import_string

from sales_app.client_types import LEVEL_FHA, LEVEL_VA_CASHOUT
from sales_app.models import (
    BorrowerAuthorizationMethod,
    ConsentKind,
    ConsentMethod,
    ConsentSource,
    LeadConsentRecord,
    LeadConsentText,
    SoftPullEntry,
    Users,
)
from sales_app.utils.person_name import describe_name_problem, vendor_safe_name
from sales_app.utils.phone_utils import format_phone_for_storage, validate_phone_number
from sales_app.utils.zip_code import (
    InvalidZipCode,
    parse_zip_for_storage,
    zip_dedup_keys,
)

logger = logging.getLogger(__name__)

#: The attestation the form renders and the record cites: the counsel-cleared
#: version (migration 0062). New wording is a new version in consent_texts.py.
ATTESTATION_TEXT_VERSION = "rep-attest-v1"

#: Where ownership and ledger rows say a client came from.
SOURCE = "quick_register"

EVIDENCE_MAX_BYTES = 20 * 1024 * 1024
EVIDENCE_EXTENSIONS = (
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".heic",
    ".tif",
    ".tiff",
    ".mp3",
    ".m4a",
    ".wav",
    ".mp4",
)
EVIDENCE_URL_MAX = 500

FIELDS = (
    "first_name",
    "last_name",
    "address",
    "zip",
    "phone",
    "email",
    "city",
    "state",
)
ATTESTATION_FIELDS = (
    "authorization_method",
    "evidence_url",
    "attest",
    "authorized_date",
    "authorized_time",
)

#: An authorization older than this is stale: get a fresh one.
AUTHORIZATION_MAX_AGE_DAYS = 30

_https_url = URLValidator(schemes=["https"])


def attested_consent_enabled():
    return bool(getattr(settings, "QUICK_REGISTER_ATTESTED_CONSENT", True))


def attestation_text():
    """The LeadConsentText the form renders, or None if it isn't seeded."""
    return LeadConsentText.objects.filter(pk=ATTESTATION_TEXT_VERSION).first()


def attestation_text_usable(text):
    """Counsel-approved (rep-attest-v1 is), or a test environment that allows
    placeholders."""
    from sales_app.consent_ledger import allow_unapproved_texts

    return text is not None and (text.approved or allow_unapproved_texts())


# --------------------------------------------------------------------------- #
# Form
# --------------------------------------------------------------------------- #
@dataclasses.dataclass
class CleanForm:
    first_name: str
    last_name: str
    address: str
    zip5: str  # the ZIP as stored, 5 digits
    phone: str  # +1XXXXXXXXXX
    email: str
    city: str
    state: str
    # Attestation; `attested` is True only when every piece is present.
    attestation_started: bool = False
    attested: bool = False
    authorization_method: str = ""
    evidence_url: str = ""
    evidence_file: object = None
    # When the borrower authorized (aware, America/New_York). Pre-Fi's
    # ConsentDate.
    authorized_at: object = None


def raw_form(post):
    data = {
        name: (post.get(name) or "").strip() for name in FIELDS + ATTESTATION_FIELDS
    }
    data["state"] = data["state"].upper()
    return data


def clean(post, files, *, attested_enabled, now=None):
    """(CleanForm or None, {field: message}). Creates nothing, calls nothing."""
    from sales_app.models import US_STATES

    form = raw_form(post)
    errors = {}

    for name, label in (("first_name", "First name"), ("last_name", "Last name")):
        problem = describe_name_problem(vendor_safe_name(form[name]), label=label)
        if problem:
            errors[name] = problem
        elif len(form[name]) > 50:
            errors[name] = f"{label} is too long (50 characters at most)."

    if not form["address"]:
        errors["address"] = "Street address is required."
    elif len(form["address"]) > 100:
        errors["address"] = "Street address is too long (100 characters at most)."

    zip_code = None
    if not form["zip"]:
        errors["zip"] = "ZIP is required."
    else:
        try:
            zip_code = parse_zip_for_storage(form["zip"])
        except InvalidZipCode:
            errors["zip"] = "ZIP code must be exactly 5 digits."

    if not form["phone"]:
        errors["phone"] = "Mobile phone is required."
    else:
        ok, message = validate_phone_number(form["phone"])
        if not ok:
            errors["phone"] = message

    if not form["email"]:
        errors["email"] = "Email is required."
    else:
        try:
            validate_email(form["email"])
        except ValidationError:
            errors["email"] = "Enter a valid email address."
        if len(form["email"]) > 50:
            errors["email"] = "Email is too long (50 characters at most)."

    if form["state"] and form["state"] not in {code for code, _ in US_STATES}:
        errors["state"] = "Pick a state from the list."
    if len(form["city"]) > 50:
        errors["city"] = "City is too long (50 characters at most)."

    evidence_file = files.get("evidence_file") if files is not None else None
    cleaned = CleanForm(
        first_name=form["first_name"],
        last_name=form["last_name"],
        address=form["address"],
        zip5=zip_code or "",
        phone=format_phone_for_storage(form["phone"]) if form["phone"] else "",
        email=form["email"],
        city=form["city"],
        state=form["state"],
    )

    # With the setting off the attestation is not part of the form: anything
    # posted for it is ignored, never stored, never acted on.
    if attested_enabled:
        started = bool(
            form["authorization_method"]
            or form["evidence_url"]
            or form["attest"]
            or form["authorized_date"]
            or form["authorized_time"]
            or evidence_file
        )
        cleaned.attestation_started = started
        if started:
            errors.update(_attestation_errors(form, evidence_file))
            authorized_at, problem = _authorized_at(form, now=now)
            if problem:
                errors["authorized_at"] = problem
            cleaned.authorization_method = form["authorization_method"]
            cleaned.evidence_url = form["evidence_url"]
            cleaned.evidence_file = evidence_file
            cleaned.authorized_at = authorized_at
            cleaned.attested = not any(
                key in errors
                for key in (
                    "authorization_method",
                    "evidence",
                    "attest",
                    "authorized_at",
                )
            )

    return (None if errors else cleaned), errors


def _attestation_errors(form, evidence_file):
    errors = {}
    if form["authorization_method"] not in BorrowerAuthorizationMethod.values:
        errors["authorization_method"] = "Choose how the borrower authorized the pull."
    if not evidence_file and not form["evidence_url"]:
        errors["evidence"] = (
            "Upload the signed form or recording, or paste the link to it."
        )
    if form["evidence_url"]:
        if len(form["evidence_url"]) > EVIDENCE_URL_MAX:
            errors["evidence"] = "The link is too long."
        else:
            try:
                _https_url(form["evidence_url"])
            except ValidationError:
                errors["evidence"] = "The link must be a full https:// address."
    if evidence_file:
        ext = os.path.splitext(evidence_file.name or "")[1].lower()
        if ext not in EVIDENCE_EXTENSIONS:
            errors["evidence"] = (
                "Upload a PDF, image or audio/video file "
                f"({', '.join(e.lstrip('.') for e in EVIDENCE_EXTENSIONS)})."
            )
        elif evidence_file.size > EVIDENCE_MAX_BYTES:
            errors["evidence"] = "The file is larger than 20 MB. Paste a link instead."
        elif evidence_file.size == 0:
            errors["evidence"] = "The file is empty."
    # Only the literal value 1 is a tick: "on" from a stale form is not.
    if form["attest"] != "1":
        errors["attest"] = "Tick the attestation to run the soft pull."
    return errors


def _authorized_at(form, now=None):
    """(aware datetime, None) or (None, message) for when the borrower authorized.

    A date is required; a recorded call also needs the time of the call. A
    date alone means the start of that day, America/New_York. Not in the
    future, and not more than AUTHORIZATION_MAX_AGE_DAYS days old.
    """
    import datetime

    tz = timezone.get_current_timezone()
    now = timezone.localtime(now or timezone.now(), tz)
    raw_date, raw_time = form["authorized_date"], form["authorized_time"]
    if not raw_date:
        return None, "Enter the date the borrower authorized the pull."
    try:
        day = datetime.date.fromisoformat(raw_date)
    except ValueError:
        return None, "Enter the authorization date as a date (YYYY-MM-DD)."

    if form["authorization_method"] == BorrowerAuthorizationMethod.RECORDED_CALL:
        if not raw_time:
            return None, "Enter the time of the recorded call."
    at_time = datetime.time(0, 0)
    if raw_time:
        try:
            at_time = datetime.time.fromisoformat(raw_time)
        except ValueError:
            return None, "Enter the time as HH:MM."
    when = timezone.make_aware(datetime.datetime.combine(day, at_time), tz)

    if day > now.date() or when > now:
        return None, "The authorization can't be in the future."
    oldest = now.date() - datetime.timedelta(days=AUTHORIZATION_MAX_AGE_DAYS)
    if day < oldest:
        return None, (
            f"This authorization is dated {day:%m/%d/%Y}, more than "
            f"{AUTHORIZATION_MAX_AGE_DAYS} days ago. Get a fresh authorization "
            "from the borrower before running the soft pull."
        )
    return when, None


# --------------------------------------------------------------------------- #
# ZIP -> city / state
# --------------------------------------------------------------------------- #
def city_state_from_clients(zip_code):
    """The (city, state) our own clients most often have at this ZIP, or None.

    No vendor call: the users table already covers most residential ZIPs.
    Ties go to the alphabetically first city so the answer is stable.
    """
    keys = zip_dedup_keys(zip_code)
    if not keys:
        return None
    rows = (
        Users.objects.filter(zip_code__in=keys)
        .exclude(city__isnull=True)
        .exclude(city="")
        .exclude(state__isnull=True)
        .exclude(state="")
        .values_list("city", "state")[:500]
    )
    counts = Counter((c.strip().upper(), s.strip().upper()) for c, s in rows if c and s)
    if not counts:
        return None
    (city, state), _n = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    return city, state


_AUTOCOMPLETE_ADDRESS = re.compile(
    r"^(?P<street>.+?),\s*(?P<city>[^,]+?),\s*(?P<state>[A-Za-z]{2}),?\s*(?P<zip>\d{5})"
)


def city_state_from_autocomplete(payload, zip_code):
    """(city, state) from a RealEstateAPI AutoComplete response, or None.

    Prefers the row's own city/state fields; falls back to parsing its
    one-line "street, city, ST, zip" address. Only a row at the same ZIP is
    believed.
    """
    rows = (payload or {}).get("data")
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        city = (row.get("city") or "").strip()
        state = (row.get("state") or "").strip()
        row_zip = str(row.get("zip") or "").strip()
        if not (city and state):
            match = _AUTOCOMPLETE_ADDRESS.match(str(row.get("address") or ""))
            if not match:
                continue
            city, state, row_zip = match["city"], match["state"], match["zip"]
        if row_zip and row_zip[:5] != zip_code:
            continue
        if len(state) == 2:
            return city.upper(), state.upper()
    return None


def derive_city_state(cleaned, *, autocomplete):
    """Fill cleaned.city / cleaned.state from the ZIP when the rep left them blank.

    `autocomplete(search) -> payload or None` is the vendor fallback (the
    caller passes views._fetch_autocomplete so the call is ledgered and
    attributed). Returns where the answer came from: "rep", "clients",
    "autocomplete" or "" when nothing was found.
    """
    if cleaned.city and cleaned.state:
        return "rep"
    found = city_state_from_clients(cleaned.zip5)
    source = "clients"
    if found is None:
        found = city_state_from_autocomplete(
            autocomplete(f"{cleaned.address} {cleaned.zip5}"), cleaned.zip5
        )
        source = "autocomplete"
    if found is None:
        return ""
    cleaned.city = cleaned.city or found[0]
    cleaned.state = cleaned.state or found[1]
    return source


# --------------------------------------------------------------------------- #
# Consent evidence and record
# --------------------------------------------------------------------------- #
def evidence_storage():
    backend = import_string(settings.QUICK_REGISTER_EVIDENCE_STORAGE)
    options = getattr(settings, "QUICK_REGISTER_EVIDENCE_STORAGE_OPTIONS", None) or {}
    return backend(**options)


def _safe_filename(name):
    base = os.path.basename(name or "evidence")
    stem, ext = os.path.splitext(base)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-.")[:80] or "evidence"
    return f"{stem}{ext.lower()}"


def store_evidence(user_id, upload):
    """Save the uploaded evidence privately. Returns (key, original name, sha256).

    The key is unique per upload and never reused (file_overwrite=False); the
    hash is of the bytes as received, so the record can prove later that the
    object in storage is the one the rep attached.
    """
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    key = f"{user_id}/{timezone.now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:12]}-{_safe_filename(upload.name)}"
    stored_key = evidence_storage().save(key, upload)
    return stored_key, os.path.basename(upload.name or "")[:255], digest.hexdigest()


def record_attestation(
    user, text, cleaned, rep, *, rep_ip, evidence=None, request_id=""
):
    """Append the rep's attestation to lead_consent_records. Returns the row.

    The text is the one the server rendered, so its version and hash are the
    server's, not the browser's. ip_address (the consumer's) stays NULL: the
    borrower authorized off-platform. The rep's request IP goes in
    attesting_rep_ip. client_timestamp / received_at are the attestation;
    borrower_authorized_at is when the borrower authorized.
    """
    key, name, sha = evidence or ("", "", "")
    now = timezone.now()
    return LeadConsentRecord.objects.create(
        text=text,
        kind=ConsentKind.REP_ATTESTATION,
        text_hash=text.sha256,
        checked=True,
        client_timestamp=now,
        received_at=now,
        ip_address=None,
        user_agent="",
        user_id=user.user_id,
        phone_e164=cleaned.phone or "",
        email=(cleaned.email or "")[:254],
        source=ConsentSource.QUICK_REGISTER,
        request_id=str(request_id or "")[:64],
        consent_method=ConsentMethod.REP_ATTESTED,
        authorization_method=cleaned.authorization_method,
        evidence_file_key=key,
        evidence_file_name=name,
        evidence_file_sha256=sha,
        evidence_url=cleaned.evidence_url,
        rep_user_id=rep.pk,
        rep_username=(rep.get_username() or "")[:150],
        attesting_rep_ip=rep_ip,
        borrower_authorized_at=cleaned.authorized_at,
    )


# --------------------------------------------------------------------------- #
# Default loan level (ISA-19 / PR #534)
# --------------------------------------------------------------------------- #
def default_level(user_id, va_loan_date=None):
    """VA cash-out when there is VA evidence, otherwise FHA cash-out.

    THE ONE PLACE Quick Register chooses a level. It follows PR #534 (ISA-19,
    signed off by Salvador 2026-10-20). When #534 merges, replace the body
    with:

        from sales_app.default_level import default_level as isa19_default
        return isa19_default(va_loan_date=va_loan_date, user_id=user_id).level

    Until then this is a deliberately small copy of its rule, on the same
    evidence: a plausible VA loan date, a VA lien anywhere on the title
    payload, or a VA mortgage tradeline on the soft pull.
    """
    from sales_app.completeness.deed import _mortgage_entries, _root_data, read_path
    from sales_app.models import PropertyRecord
    from sales_app.title_check import _loan_type

    va_date = _parse_va_date(va_loan_date)
    if va_date is not None:
        return LEVEL_VA_CASHOUT

    record = (
        PropertyRecord.objects.filter(
            user_id=user_id, outcome=PropertyRecord.Outcome.HIT
        )
        .only("payload")
        .first()
    )
    if record is not None and record.payload:
        history = read_path(_root_data(record.payload), "mortgageHistory")
        entries = list(_mortgage_entries(record.payload)) + [
            e
            for e in (history if isinstance(history, list) else [])
            if isinstance(e, dict)
        ]
        if any(_loan_type(entry) == "VA" for entry in entries):
            return LEVEL_VA_CASHOUT

    if SoftPullEntry.objects.filter(
        user_id=user_id,
        category=SoftPullEntry.Category.MORTGAGE,
        subcategory__istartswith="va_",
    ).exists():
        return LEVEL_VA_CASHOUT
    return LEVEL_FHA


def _parse_va_date(value):
    import datetime

    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        if "/" in raw:
            parsed = datetime.datetime.strptime(raw, "%m/%d/%Y").date()
        else:
            digits = raw.split(".")[0].replace("-", "")
            if not re.fullmatch(r"\d{8}", digits):
                return None
            parsed = datetime.date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return None
    if not datetime.date(1944, 6, 22) <= parsed <= datetime.date.today():
        return None
    return parsed


# --------------------------------------------------------------------------- #
# Result shown on the profile
# --------------------------------------------------------------------------- #
SESSION_KEY = "quick_register_results"


@dataclasses.dataclass
class Step:
    name: str
    status: str  # ok | skipped | failed
    detail: str = ""


@dataclasses.dataclass
class Result:
    user_id: int
    steps: list = dataclasses.field(default_factory=list)
    blockers: list = dataclasses.field(default_factory=list)
    seconds: float = 0.0

    def add(self, name, status, detail=""):
        self.steps.append(Step(name, status, detail))

    def as_dict(self):
        return dataclasses.asdict(self)


def remember(session, result):
    """Keep this run's outcome for the profile page to show once."""
    results = dict(session.get(SESSION_KEY) or {})
    results[str(result.user_id)] = result.as_dict()
    # Never let a long session accumulate: the last five runs are enough.
    session[SESSION_KEY] = dict(list(results.items())[-5:])


def pop_result(session, user_id):
    results = dict(session.get(SESSION_KEY) or {})
    found = results.pop(str(user_id), None)
    if found is not None:
        session[SESSION_KEY] = results
    return found


#: Fields whose absence stops a quote, in the order a rep should chase them.
QUOTE_FIELDS = (
    ("home_market_value", "Home value"),
    ("mortgage_overall_balance", "Current mortgage balance"),
    ("mortgage_current_rate", "Current mortgage rate"),
    ("monthly_payment", "Current monthly payment"),
    ("property_taxes", "Property taxes"),
)


def blockers(user, financial_status):
    """What is still missing for a quote, as rep-facing lines."""
    lines = []
    if financial_status is None:
        return ["The client has no financial record."]
    for column, label in QUOTE_FIELDS:
        value = getattr(financial_status, column, None)
        if value is None or (isinstance(value, str) and not value.strip()):
            lines.append(f"{label} is blank.")
    if user.fico is None:
        lines.append("No FICO score yet (soft pull not run or no score returned).")
    if not user.birth_date:
        lines.append("Date of birth is blank (not asked by Quick Register).")
    return lines
