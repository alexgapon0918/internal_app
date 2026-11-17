import contextlib
import copy
import dataclasses
import datetime
import os
import requests
import qrcode
import base64
import io
from decimal import Decimal, InvalidOperation
from io import BytesIO
from decouple import config
from django.conf import settings
from dateutil.relativedelta import relativedelta
import re
import json
from pdf2image import convert_from_bytes
import zipfile
from types import SimpleNamespace
import hmac
from functools import wraps

from .utils.pdf_utils import (
    sanitize_filename, outline_pdf_bytes, generate_pdf_from_html,
    create_zip_response, generate_user_filename, prepare_book_context,
    process_clickable_links, fix_pdf_boxes,
    generate_download_pdf_filename,
    PDF_FILENAME_SUFFIX_BOOK, PDF_FILENAME_SUFFIX_SHORT_BOOK, PDF_FILENAME_SUFFIX_PREVIEW,
    PDF_FILENAME_SUFFIX_DSCR_BOOK,
)
from sales_app import dscr
from sales_app import loan_limits
from sales_app.dscr import is_business_debt
from sales_app.property_sold import (
    client_has_sold,
    person_is_named_in,
    sale_summary,
)
from sales_app.property_tax import tax_for_client
from sales_app.insurance_trend import TREND_BASIS_NOTE, insurance_increase
from sales_app.property_parcel import (
    autocomplete_property_ids,
    parcel_is_a_dwelling,
)
from sales_app.client_types import (
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    is_dscr_level,
    posted_type_to_level,
)
from sales_app.completeness.selection import latest_financial_status
from sales_app.completeness import spouse_sync
from sales_app.completeness import autofill as title_autofill
from sales_app import title_spouse
from sales_app.completeness.budget import remaining_for_live
from sales_app import title_check
from sales_app import lien_property
from sales_app import personal_records_age
from sales_app.title_second_mortgage import title_junior_line, title_second_mortgage
from sales_app.completeness.deed import extract_deed, name_matches, pinned_first_mortgage
from sales_app.completeness.fetch import COOLDOWN_DAYS
from sales_app.property_timeline import (
    build_facts,
    build_layout,
    build_stats,
    build_timeline,
    reconcile,
)
from sales_app.property_timeline.reconcile import parse_date as parse_deed_date
from sales_app.completeness.status import RATE_MAX, RATE_MIN
from sales_app.print_copy import build_print_copy_context
from sales_app import figures
from sales_app import provenance
from sales_app import show_the_math
from sales_app.pricing_version import forget_pricing_version, pricing_version
from sales_app import input_requirements
from sales_app import fico_sync
from sales_app import household_sync
from sales_app import dscr_book
from sales_app.utils.hud_fha_limits import (
    attach_loan_limit_badges_to_users,
    lookup_conventional_loan_limit,
    lookup_fha_loan_limit,
)
from sales_app.utils.person_name import display_name as _display_name
from sales_app.utils.debt_sanity import (
    PHANTOM_PAYMENT,
    gate_payment_against_balance,
)

from django.shortcuts import render, get_object_or_404
from django.shortcuts import redirect
from django.db import DatabaseError, connection, transaction
from django.core.serializers.json import DjangoJSONEncoder
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.forms import inlineformset_factory
from django.forms.models import model_to_dict
from decimal import Decimal
from django.db.models import Value, Q, Case, When, IntegerField, F, FloatField, Func, OuterRef, Subquery, DecimalField
from django import forms
from django.template.loader import render_to_string
from django.http import Http404, HttpResponse, JsonResponse, QueryDict
from django.contrib.auth import logout
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.db.models.functions import Concat
from django.contrib.postgres.search import TrigramSimilarity
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.http import url_has_allowed_host_and_scheme
from django.test import RequestFactory
from django.core.cache import cache
import logging

from sales_app.utils.prefi import client as prefi_client
from sales_app.utils.prefi.properties import (
    RENT_SOURCES,
    compose_client_address,
    persist_property_entries,
)
from sales_app.utils.elementix import source as elementix_source
from sales_app.utils.elementix import mapping as elementix_mapping
from sales_app.utils.elementix import vesting as elementix_vesting
from sales_app.utils.elementix import base_rate as elementix_base_rate
from sales_app.utils.elementix.errors import (
    ElementixBlockedFilterError,
    ElementixError,
)
from sales_app.utils.datamoon import client as datamoon_client
from sales_app.utils.datamoon import mapping as datamoon_mapping
from sales_app.utils.datamoon.errors import DataMoonError, DataMoonQuotaError

from .client_types import (
    LEVEL_TO_DISPLAY,
    current_loan_type_display,
    is_purchase_level,
)
from .default_level import default_level
from .date_formats import (
    age_from_birth_month as calculate_age_from_birth_date,
    parse_date as parse_stored_date,
    parse_purchase_date,
    parse_year_month,
)
from .services import (
    irrrl_ntb_failure,
    raise_if_irrrl_not_offered,
    raise_if_quote_unavailable,
    UserFinancialStatus,
    LEVEL_IRRRL,
    LEVEL_MAPPING,
    LEVEL_VA_CASHOUT,
    get_base_rate_override,
    estimated_annual_income,
    new_debt_to_income,
    get_client_base_rate,
    MANUAL_SOURCE,
    determine_possible_disability,
    build_cash_available_block,
    format_loan_date,
    heloc_edit_estimate,
    installment_debt_excluding_student,
)
from .screen_pop import resolve_screen_pop
from .utils.dedupe import live_users
from .utils.json_utils import process_data
from .utils import spouse as spouse_match
from .utils.phone_utils import (
    extract_phone_digits,
    format_phone_for_display,
    format_phone_for_storage,
    validate_phone_number,
)
from .utils.zip_code import (
    InvalidZipCode,
    format_zip_code,
    parse_zip_for_storage,
    zip_dedup_keys,
    zip_digits,
)
from .models import (
    ApiCallLedger,
    BaseRate,
    ClientBaseRateOverride,
    ClientFieldEdit,
    ConformingLoanLimit,
    DataMoonEnrichment,
    DncBlacklist,
    ElementixProspect,
    FieldProvenance,
    FinancialMetrics,
    FinancialStatus,
    PropertyEntry,
    PropertyRecord,
    SoftPullBenefitOverride,
    SoftPullEntry,
    TitleCheckResolution,
    US_STATES,
    Users,
    today_us_eastern,
)
from . import household_property, summary_panel
from auth_app.models import UserFavoriteClient
from auth_app.favorite_cache import get_user_favorites, get_user_favorites_fresh, invalidate_user_favorites_cache
from .forms import ChangeBaseRateForm, ConformingLoanLimitForm, FileBaseRateForm, FinancialMetricsForm, FinancialStatusForm, SoftPullEntryForm

logger = logging.getLogger(__name__)

def _rate_reduction_pct_from_context(context):
    """Blended less effective rate, in percentage points, as printed (3 dp).

    The display layer's effectiveRateReduction (figures.py): both rates
    rounded to 3 decimals first, so the reduction is the difference of the two
    printed rates. None when either rate is unknown.
    """
    value = _display_of(context).get("effectiveRateReduction")
    return None if value in (None, "") else float(value)


def _display_of(context):
    """calculated_data["display"], built on the spot for a context without it."""
    calculated = context.get("calculated_data") or {}
    return calculated.get("display") or figures.build_display(calculated)

@require_GET
def health_check(request):
    """
    Health check endpoint to verify the application is running.
    Returns a JSON response with status 'ok'.
    """
    return JsonResponse({"status": "ok"})


def fetch_enriched_data_api(user, max_retries=3, timeout=(5, 10)):
    """
    Fetch enriched data from the API using user details.
    Includes timeout, retry logic, and proper error logging.

    The defaults suit the Personal Records page, where the rep asked for it.
    A caller on another page's load passes one attempt and a short timeout.
    """
    import time
    
    url = config("ENRICH_API_URL")
    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "galaxy-ap-name": config("ENRICH_API_NAME"),
        "galaxy-ap-password": config("ENRICH_API_PASSWORD"),
        "galaxy-search-type": config("ENRICH_SEARCH_TYPE"),
    }
    # Build payload based on user model fields
    payload = {
        "FirstName": user.first_name.strip(),
        "LastName": user.last_name.strip(),
        "MiddleName": user.middle_name.strip() if user.middle_name else "",
        "Address": {
            "addressLine1": user.address.strip(),
            "addressLine2": f"{user.city}, {user.state} {format_zip_code(user.zip_code)}",
        },
    }
    
    # Retry configuration: 3 attempts with exponential backoff (2s, 4s, 8s)
    # Note: Client errors (4xx) are NOT retried as they indicate invalid requests
    # Only server errors (5xx), timeouts, and network issues are retried
    
    for attempt in range(1, max_retries + 1):
        try:
            logger.info(f"Fetching enriched data for user {user.user_id} (attempt {attempt}/{max_retries})")
            response = requests.post(url, json=payload, headers=headers, timeout=timeout)
            response.raise_for_status()
            data = response.json()
            
            # Check for statusCode in the JSON response body
            # The API may return HTTP 200 but with statusCode in the body indicating errors
            if "statusCode" in data:
                status_code = data.get("statusCode")
                
                # If 404, return immediately with error indicator (don't retry)
                if status_code == 404:
                    logger.error(
                        f"Enriched data not found (statusCode 404) for user {user.user_id}: "
                        f"{data.get('statusMessage', 'Not Found')}"
                    )
                    return {"_error": "not_found", "statusCode": 404, "statusMessage": data.get("statusMessage", "Not Found")}
                
                # If 5xx, trigger retry logic
                if 500 <= status_code < 600:
                    is_last_attempt = (attempt == max_retries)
                    logger.error(
                        f"Server error (statusCode {status_code}) in enriched data API response for user {user.user_id} "
                        f"on attempt {attempt}/{max_retries}: {data.get('statusMessage', 'Server Error')}"
                    )
                    if not is_last_attempt:
                        sleep_time = 2 ** attempt
                        logger.info(f"Will retry in {sleep_time} seconds (attempt {attempt + 1}/{max_retries})...")
                        time.sleep(sleep_time)
                        continue  # Retry the request
                    else:
                        logger.error(
                            f"Failed to fetch enriched data for user {user.user_id} - "
                            f"All {max_retries} attempts exhausted due to server errors (statusCode {status_code})"
                        )
                        return None
            
            logger.info(f"Successfully fetched enriched data for user {user.user_id}")
            return data
            
        except requests.exceptions.Timeout as e:
            is_last_attempt = (attempt == max_retries)
            logger.warning(
                f"Timeout fetching enriched data for user {user.user_id} on attempt {attempt}/{max_retries}: {str(e)}"
            )
            if not is_last_attempt:
                sleep_time = 2 ** attempt
                logger.info(f"Will retry in {sleep_time} seconds (attempt {attempt + 1}/{max_retries})...")
                time.sleep(sleep_time)
            else:
                logger.error(
                    f"Failed to fetch enriched data for user {user.user_id} - "
                    f"All {max_retries} attempts exhausted due to timeout"
                )
                return None
                
        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code
            is_client_error = status_code < 500
            is_last_attempt = (attempt == max_retries)
            
            if is_client_error:
                logger.error(
                    f"Client error (HTTP {status_code}) fetching enriched data for user {user.user_id} "
                    f"on attempt {attempt}: {str(e)} - Not retrying (client errors are not retriable)"
                )
                return None
            else:
                logger.error(
                    f"Server error (HTTP {status_code}) fetching enriched data for user {user.user_id} "
                    f"on attempt {attempt}/{max_retries}: {str(e)}"
                )
                if not is_last_attempt:
                    sleep_time = 2 ** attempt
                    logger.info(f"Will retry in {sleep_time} seconds (attempt {attempt + 1}/{max_retries})...")
                    time.sleep(sleep_time)
                else:
                    logger.error(
                        f"Failed to fetch enriched data for user {user.user_id} - "
                        f"All {max_retries} attempts exhausted due to server errors"
                    )
                    return None
                
        except requests.exceptions.RequestException as e:
            is_last_attempt = (attempt == max_retries)
            logger.error(
                f"Request error fetching enriched data for user {user.user_id} on attempt {attempt}/{max_retries}: {str(e)}"
            )
            if not is_last_attempt:
                sleep_time = 2 ** attempt
                logger.info(f"Will retry in {sleep_time} seconds (attempt {attempt + 1}/{max_retries})...")
                time.sleep(sleep_time)
            else:
                logger.error(
                    f"Failed to fetch enriched data for user {user.user_id} - "
                    f"All {max_retries} attempts exhausted due to request errors"
                )
                return None
                
        except Exception as e:
            logger.error(
                f"Unexpected error fetching enriched data for user {user.user_id} on attempt {attempt}: "
                f"{type(e).__name__} - {str(e)} - Not retrying (unexpected errors are not retriable)"
            )
            return None
    
    return None


def search_users(query: str):
    """
    Enhanced search: match by name, phone, email, or address.
    - If query looks like an email, search by email (exact if fully matches, else fuzzy)
    - If query looks like a phone number (mostly digits), search by phone_number (exact if fully matches, else fuzzy)
    - For multi-word queries, prioritize name search over address search
    - Otherwise, search by name (with fuzzy support)
    Returns: (exact_matches, fuzzy_matches)
    """
    if not query:
        return Users.objects.none(), Users.objects.none()

    q_norm = " ".join(query.split()).strip()  # trim & squeeze spaces

    # Email search
    if "@" in q_norm:
        exact_email_matches = live_users().filter(email__iexact=q_norm)
        if exact_email_matches.exists():
            return exact_email_matches, Users.objects.none()
        email_matches = live_users().filter(email__icontains=q_norm)
        return Users.objects.none(), email_matches

    # Phone search (digits only, at least 4 digits)
    # Only do phone search if the query is mostly digits or looks like a phone number
    phone_digits = "".join(filter(str.isdigit, q_norm))
    if len(phone_digits) >= 4 and len(phone_digits) >= len(q_norm) * 0.7:  # At least 70% digits
        # Try exact match (ignoring formatting)
        exact_phone_matches = live_users().annotate(
            phone_digits_db=Func(F('phone_number'), function='regexp_replace', template="regexp_replace(%(expressions)s, '[^0-9]', '', 'g')")
        ).filter(phone_digits_db=phone_digits)
        if exact_phone_matches.exists():
            return exact_phone_matches, Users.objects.none()
        phone_matches = live_users().filter(phone_number__icontains=phone_digits)
        return Users.objects.none(), phone_matches

    tokens = q_norm.split()

    # Annotate full_name
    base_qs = live_users().annotate(
        full_name=Concat("first_name", Value(" "), "last_name"),
        rev_name=Concat("last_name", Value(" "), "first_name"),
    )

    # 1. Exact full name match (either order) - PRIORITIZE NAME SEARCH
    exact_matches = base_qs.filter(
        Q(full_name__iexact=q_norm) | Q(rev_name__iexact=q_norm)
    )
    
    # 2. Close matches with exclamation mark variations
    close_matches = Users.objects.none()
    
    # If query doesn't end with "!", look for matches with "!" added
    if not q_norm.endswith("!"):
        close_matches = base_qs.filter(
            Q(full_name__iexact=q_norm + "!") | Q(rev_name__iexact=q_norm + "!")
        )
    # If query ends with "!", look for matches without "!"
    else:
        q_without_exclamation = q_norm[:-1].rstrip()
        close_matches = base_qs.filter(
            Q(full_name__iexact=q_without_exclamation) | Q(rev_name__iexact=q_without_exclamation)
        )
    
    # If we have exact matches, return them with close matches
    if exact_matches.exists():
        return exact_matches, close_matches
    
    # If we have close matches but no exact matches, return close matches as exact
    if close_matches.exists():
        return close_matches, Users.objects.none()

    # 3. Fuzzy fallback: Trigram similarity on full_name
    fuzzy_fullname_qs = base_qs.annotate(
        similarity=TrigramSimilarity("full_name", q_norm)
    ).filter(similarity__gt=0.6).order_by("-similarity", "last_name", "first_name")

    # 4. If query is a single word or no fuzzy full name matches, search first/last name
    fuzzy_name_qs = Users.objects.none()
    if len(tokens) == 1 or not fuzzy_fullname_qs.exists():
        fuzzy_name_qs = base_qs.annotate(
            sim_first=TrigramSimilarity("first_name", q_norm),
            sim_last=TrigramSimilarity("last_name", q_norm),
        ).filter(
            Q(first_name__icontains=q_norm) |
            Q(last_name__icontains=q_norm) |
            Q(sim_first__gt=0.6) |
            Q(sim_last__gt=0.6)
        ).order_by(
            F("sim_first").desc(nulls_last=True),
            F("sim_last").desc(nulls_last=True),
            "last_name", "first_name"
        )

    # Combine all fuzzy results, avoiding duplicates
    fuzzy_ids = set()
    combined_fuzzy = []
    
    # Add full name matches
    for user in fuzzy_fullname_qs:
        if user.pk not in fuzzy_ids:
            fuzzy_ids.add(user.pk)
            combined_fuzzy.append(user)
    
    # Add name matches
    for user in fuzzy_name_qs:
        if user.pk not in fuzzy_ids:
            fuzzy_ids.add(user.pk)
            combined_fuzzy.append(user)

    # 5. If no name matches found and query has multiple words, try address search as fallback
    if not combined_fuzzy and len(tokens) >= 2:
        address_matches = live_users().filter(address__icontains=q_norm)
        if address_matches.exists():
            return address_matches, Users.objects.none()

    # Return as a queryset (if needed for pagination, etc.)
    from django.db.models import Q as _Q
    if combined_fuzzy:
        fuzzy_matches = base_qs.filter(_Q(pk__in=[u.pk for u in combined_fuzzy]))
    else:
        fuzzy_matches = Users.objects.none()

    return Users.objects.none(), fuzzy_matches


def _build_token_q(tokens):
    """
    Create a Q object that allows "jo d" → John Doe / Josh Davis:
    every token must match first_name *or* last_name prefix.
    """
    q_obj = Q()
    for tok in tokens:
        q_obj &= Q(first_name__istartswith=tok) | Q(last_name__istartswith=tok)
    return q_obj


@login_required
def enriched_data_view(request, user_id):
    try:
        user = get_object_or_404(Users, pk=user_id)
        raw_json = fetch_enriched_data_api(user)

        # Check for 404 error from API (enriched data not found)
        if raw_json and raw_json.get("_error") == "not_found":
            status_message = raw_json.get("statusMessage", "Enriched data not found")
            return render(
                request,
                "error.html",
                {
                    "message": f"Enriched data not found. {status_message}",
                    "user_id": user_id,
                },
                status=404,
            )

        if not raw_json:
            return render(
                request,
                "error.html",
                {
                    "message": "Unable to retrieve enriched data. Please try again later.",
                    "user_id": user_id,
                },
                status=500,
            )
        if raw_json.get("isError", False):
            error_message = raw_json.get("error", {}).get(
                "inputErrors", []
            ) or raw_json.get("error", {}).get("warnings", [])
            return render(
                request,
                "error.html",
                {"message": f"API error: {error_message}", "user_id": user_id},
                status=400,
            )
        person_data = raw_json.get("person", {})
        if not person_data:
            return render(
                request,
                "error.html",
                {
                    "message": "No enriched data found for this user.",
                    "user_id": user_id,
                },
                status=404,
            )

        context = {
            "user": user,
            "person_data": person_data,
        }
        return render(request, "enriched_data.html", context)
    except Exception as e:
        # Catch unexpected errors (e.g., invalid API URL causing fetch_enriched_data_api to fail)
        return render(
            request,
            "error.html",
            {"message": f"An unexpected error occurred: {str(e)}", "user_id": user_id},
            status=500,
        )


def logout_view(request):
    logout(request)
    messages.info(request, "You have been logged out.")
    return redirect("two_factor:login")


def ordinal(n):
    if 11 <= (n % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def generate_payment_date_options():
    today = datetime.date.today()
    options = []
    # Start with two months from now, but always on the 1st of the month.
    for i in range(12):
        option_date = (today + relativedelta(months=2 + i)).replace(day=1)
        display_text = option_date.strftime("%B ") + ordinal(
            option_date.day
        )  # e.g., "July 1st"
        options.append(
            {
                "value": option_date.isoformat(),  # e.g., "2025-07-01"
                "display": display_text,
            }
        )
    return options


# Company NMLS on the license-verification link (compliance bullet URL).
COMPANY_NMLS = "1972491"
# Fixed compliance-bullet NMLS (always George Kartozia). Signature name is
# the logged-in rep's full name (loan_officer_display_name).
NMLS_OFFICER_NAME = "George Kartozia"
LOAN_OFFICER_NMLS = "1472265"


def greeting_for_send_time(when=None):
    """Good Morning / Afternoon / Evening from local send time (EXSTNGIMPL-328)."""
    when = timezone.localtime(when) if when is not None else timezone.localtime()
    hour = when.hour
    if hour < 12:
        return "Good Morning"
    if hour < 17:
        return "Good Afternoon"
    return "Good Evening"


def payoff_timeline_label(term_months):
    """Human payoff range from termGoodLoanSavingsApplied (months)."""
    try:
        months = float(term_months)
    except (TypeError, ValueError):
        return "—"
    if months <= 0:
        return "—"
    years = months / 12.0
    if years <= 5:
        return "1-5 Years"
    if years <= 10:
        return "5-10 Years"
    if years <= 15:
        return "10-15 Years"
    if years <= 20:
        return "15-20 Years"
    return f"{int(round(years))} Years"


def loan_officer_display_name(user):
    if user is None:
        return ""
    full = (user.get_full_name() or "").strip()
    if full:
        return full
    return (user.get_username() or "").strip()


def generate_credentials(user_data, user_id=None):
    """
    The client's portal username. Never a password (ISA-11): clients sign in
    with a one-time code sent to the phone on file, and the address-derived
    password this used to return was a live credential anyone with the
    mailing address could reproduce.

    - If user_id is provided and the user has cognito_username set in DB, use it.
    - Otherwise render the bare firstnamelastname form. EXSTNGIMPL-201: do NOT
      fabricate a ".{user_id}" suffix and do NOT write back to the DB — that
      lazy-update was the root cause of ~11K broken logins in the Apr 2026
      batch (it persisted a naming-formula guess that did not match Cognito).

    The bare fallback is a guess at the naming formula, not a login Cognito ever
    issued. ``has_cognito_account`` tells callers which of the two they got, so a
    surface that must not hand a rep a login that fails at the door can say "no
    account" instead of printing the guess (EXSTNGIMPL-316).

    Args:
        user_data (dict): Dictionary with keys 'firstName' and 'lastName'.
        user_id (int, optional): The ID of the user. Pass when available so we
            read cognito_username.

    Returns:
        dict: Keys 'username_database' and 'has_cognito_account' (True only
            when username_database is the stored cognito_username).
    """
    column_state = None
    if user_id is not None:
        try:
            user = Users.objects.get(pk=user_id)
            if user.cognito_username is not None and user.cognito_username != "":
                return {
                    "username_database": user.cognito_username,
                    "has_cognito_account": True,
                }
            column_state = "empty string" if user.cognito_username == "" else "NULL"
        except Users.DoesNotExist:
            pass

    # Fallback: NULL/empty column or no user_id. Render bare form, never write.
    first_name = (user_data.get("firstName", "") or "").strip()
    last_name = (user_data.get("lastName", "") or "").strip()

    username = (first_name + last_name).lower()
    username = username.replace(" ", ".")

    if user_id is not None and column_state is not None:
        logger.warning(
            "cognito_username is %s for user_id=%s — rendering bare fallback; "
            "check pipeline UPDATE or run EXSTNGIMPL-201 backfill",
            column_state,
            user_id,
        )

    return {
        "username_database": username,
        "has_cognito_account": False,
    }


def _latest_client_level(user_id: int):
    financial_status = (
        FinancialStatus.objects.filter(user_id=user_id)
        .order_by("-created_at", "-financial_status_id")
        .first()
    )
    return financial_status.level if financial_status else None


def _purchase_only_response(feature_name: str):
    return HttpResponse(
        f"Purchase clients are portal-only. {feature_name} is not available for "
        "this client type.",
        status=403,
    )


def require_not_purchase_client(feature_name: str):
    """Block book/dashboard/rebuttal views for purchase (level 7) clients."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, user_id, *args, **kwargs):
            if is_purchase_level(_latest_client_level(user_id)):
                return _purchase_only_response(feature_name)
            return view_func(request, user_id, *args, **kwargs)

        return wrapper

    return decorator


def _as_float(value):
    """A calculatedData number as a float, or 0.0. Values arrive as strings."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _monthly_non_mortgage_payment(context):
    """What the client pays monthly on the debts the plan pays off.

    The figure the email body prints as planPayoffPayment (the engine's, over
    the ticked debts: non-mortgage payments plus junior liens, not the first
    mortgage or insurance outside escrow), lifted out because the DSCR
    portfolio figures need it in Python before the template runs. Falls back
    to the old subtraction on a context built without that key.
    """
    calc = (context.get("calculated_data") or {}).get("calculatedData") or {}
    fin = (context.get("calculated_data") or {}).get("financialData") or {}
    if calc.get("planPayoffPayment") is not None:
        return _as_float(calc.get("planPayoffPayment"))
    return _as_float(calc.get("totalMonthlyPayment")) - _as_float(
        fin.get("mortgageMonthlyPayment")
    )


def _total_non_mortgage_payment(context):
    """calculatedData.totalNonMortgagePayment: every debt payment today (the debt
    rule, feat/one-quote-debt-rule). None when the engine did not produce it."""
    calc = (context.get("calculated_data") or {}).get("calculatedData") or {}
    return calc.get("totalNonMortgagePayment")


@login_required
def generate_email_view(request, user_id):
    from .benefit_narrative import show_effective_rate_benefit_from_totals

    context = get_user_financial_data(user_id)
    # ISA-07: no client email presents an IRRRL that fails VA's test.
    raise_if_irrrl_not_offered(context.get("calculated_data"), user_id)
    # CALC-09: no client email built on an unavailable quote.
    input_requirements.require(context, "email", user_id)
    raise_if_quote_unavailable(context.get("calculated_data"), user_id)
    context["payment_date_options"] = generate_payment_date_options()

    financial_status = context["financial_status"]
    client_level = financial_status.level if financial_status else None
    context["client_level"] = client_level
    context["email_greeting"] = greeting_for_send_time()
    context["loan_officer_name"] = loan_officer_display_name(request.user)
    context["nmls_officer_name"] = NMLS_OFFICER_NAME
    context["loan_officer_nmls"] = LOAN_OFFICER_NMLS
    calc = (context.get("calculated_data") or {}).get("calculatedData") or {}
    context["payoff_timeline"] = payoff_timeline_label(
        calc.get("termGoodLoanSavingsApplied")
    )
    # Same cash-available vs effective-rate rotation as the PDF book.
    rate_diff = _rate_reduction_pct_from_context(context)
    context["show_effective_rate_benefit"] = show_effective_rate_benefit_from_totals(
        calc, 0.0 if rate_diff is None else rate_diff
    )

    # EXSTNGIMPL-337: the email is the last document that resolved its copy by
    # falling back to VA. One call is all it needs -- print_variant picks the
    # body, print_copy supplies the two sentences that differ in the tail.
    context.update(build_print_copy_context(client_level))

    if context["print_variant"] == "dscr":
        from sales_app.dscr_email import portfolio_summary

        # jane's DSCR copy quotes the doors and what they clear. Only the
        # DSCR body reads these, so they are not computed for anyone else.
        monthly_non_mortgage = _monthly_non_mortgage_payment(context)
        context["dscr_portfolio"] = portfolio_summary(user_id, monthly_non_mortgage)
        context["yearly_non_deductible_interest"] = sum(
            _as_float(calc.get(key))
            for key in (
                "interestYearlyCreditCards",
                "interestYearlyCarLoan",
                "interestYearlyInstallment",
            )
        ) or None

    if context.get("calculated_data") and context["calculated_data"].get("userData"):
        context.update(
            generate_credentials(
                context["calculated_data"]["userData"],
                user_id=user_id,
            )
        )
    else:
        # No userData -> generate_credentials never ran, so there is no login to
        # name in the email (EXSTNGIMPL-316).
        context["has_cognito_account"] = False

    html_content = render_to_string(
        template_name="email_template.html", context=context
    )
    return HttpResponse(html_content)

@login_required
@require_not_purchase_client("Book email")
def generate_book_email_view(request, user_id):
    context = get_user_financial_data(user_id)
    # ISA-07: no client email presents an IRRRL that fails VA's test.
    raise_if_irrrl_not_offered(context.get("calculated_data"), user_id)
    # CALC-09: no client email built on an unavailable quote.
    input_requirements.require(context, "book_email", user_id)
    raise_if_quote_unavailable(context.get("calculated_data"), user_id)

    purchase_date_str = (
        (context.get("calculated_data") or {})
        .get("financialData", {})
        .get("purchaseDate", "")
    )

    purchase_date = parse_purchase_date(purchase_date_str)
    if purchase_date:
        context["purchase_date_year"] = purchase_date.year

    if request.user.phone_number:
        context["user_phone_number"] = format_phone_for_display(request.user.phone_number)
    else:
        context["user_phone_number"] = "+1 (202) 902‑7824"

    context["render_name"] = request.user.first_name

    # EXSTNGIMPL-337: the template guards its "VA Credit Analysts" line on
    # print_variant, and without this the variable is simply undefined --
    # falsy for everyone, so VA clients lost the VA wording too. jane,
    # 2026-09-10: "VA should see VA version, non-VA should see non-VA
    # version." A guard on an unset variable is not a guard.
    financial_status = context.get("financial_status")
    context.update(
        build_print_copy_context(
            financial_status.level if financial_status else None
        )
    )

    html_content = render_to_string(
        template_name="book_email_template.html", context=context
    )
    return HttpResponse(html_content)


def _record_api_call(user, outcome, caller, endpoint="PropertyDetail"):
    """Record one vendor call against the monthly allowance.

    Wrapped in a bare except on purpose: a rep opening a client profile must
    not see a 500 because bookkeeping failed. An unrecorded call under-counts
    the month, which the budget guard's reserve absorbs.
    """
    from sales_app.ledger_attribution import ledger_rep_fields

    try:
        ApiCallLedger.objects.create(
            called_at=timezone.now(),
            endpoint=endpoint,
            caller=caller,
            user_id=getattr(user, "user_id", None),
            outcome=outcome,
            # Quick Register: the rep whose request spent this call, or NULL.
            **ledger_rep_fields(),
        )
    except Exception:
        logger.exception("failed to record an %s call in the ledger", endpoint)


def _fetch_autocomplete(user, address_str, caller="page_view"):
    """Ask the vendor which parcels sit at this address. None on any failure.

    EXSTNGIMPL-325 A7. Recorded in the ledger under its own endpoint name so
    the spend is visible, but NOT as "PropertyDetail": completeness/budget.py
    counts that string to decide what a backfill may spend, and folding a
    different endpoint into it would silently shrink the backfill's budget.

    Every failure returns None rather than raising. This runs only when the
    parcel we already hold looks wrong, and a page that renders the wrong
    parcel is still better than a page that 500s.
    """
    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "x-user-id": "UniqueUserIdentifier",
        "x-api-key": config("REAL_ESTATE_API_KEY"),
    }
    try:
        response = requests.post(
            "https://api.realestateapi.com/v2/AutoComplete",
            json={"search": address_str},
            headers=headers,
            timeout=(5, 10),
        )
        response.raise_for_status()
        data = response.json()
        _record_api_call(user, outcome="hit", caller=caller, endpoint="AutoComplete")
        return data
    except Exception as exc:  # noqa: BLE001 - logged, never fatal
        _record_api_call(user, outcome="error", caller=caller, endpoint="AutoComplete")
        logger.warning(
            "AutoComplete failed for user %s at '%s': %s",
            getattr(user, "user_id", None),
            address_str,
            exc,
        )
        return None


def _parcel_by_search(user, data, address_str, comps, caller):
    """Replace a non-dwelling parcel with the best real one at the same address.

    EXSTNGIMPL-325 A7. PropertyDetail by address returns ONE parcel, and where
    two APNs share a situs address it is not reliably the house. On 178465 it
    returns the Saddle Rock subdivision tract -- propertyType OTHER, $135, no
    living area -- and the client's actual home is a second parcel at the same
    address. Everything downstream then reads the tract, which is why A2's
    sold-property test cannot be trusted until this runs first.

    Returns the original payload unchanged whenever it already looks like a
    dwelling, whenever the search finds nothing better, and whenever anything
    fails. A candidate is only accepted if it passes the same test the
    original failed, so this can substitute a better record or none at all --
    never a worse one.
    """
    parcel = (data or {}).get("data") or {}
    if parcel_is_a_dwelling(parcel):
        return data

    original_id = parcel.get("id")
    logger.info(
        "Parcel %s at '%s' does not look like a dwelling "
        "(type=%r value=%r livingArea=%r); searching for a better one",
        original_id,
        address_str,
        parcel.get("propertyType"),
        parcel.get("estimatedValue"),
        (parcel.get("propertyInfo") or {}).get("livingSquareFeet"),
    )

    suggestions = _fetch_autocomplete(user, address_str, caller=caller)
    for candidate_id in autocomplete_property_ids(suggestions, exclude_id=original_id):
        replacement = fetch_property_detail_api(
            user,
            comps=comps,
            caller=caller,
            property_id=candidate_id,
            disambiguate=False,
        )
        if not replacement or replacement.get("_error"):
            continue
        if parcel_is_a_dwelling((replacement.get("data") or {})):
            logger.info(
                "Using parcel %s instead of %s for user %s at '%s'",
                candidate_id,
                original_id,
                getattr(user, "user_id", None),
                address_str,
            )
            return replacement

    logger.info(
        "No better parcel than %s found for user %s at '%s'; keeping it",
        original_id,
        getattr(user, "user_id", None),
        address_str,
    )
    return data


def fetch_property_detail_api(
    user, comps=False, caller="page_view", property_id=None, disambiguate=True
):
    """
    Calls the RealEstateAPI Property Detail endpoint using the user's address.
    Includes timeout, retry logic, and proper error logging.
    Returns a dict (JSON) or None if an error occurs.

    EXSTNGIMPL-325 A7. `property_id` looks a parcel up by id instead of by
    address, which is how a duplicate address is resolved -- see
    _parcel_by_search below. It reuses this function so a by-id fetch inherits
    the same retry, error handling and ledger accounting; the vendor charges
    for it either way, and an unrecorded call under-counts the month.

    `disambiguate=False` turns off that repair for one call. It is not a
    preference: the by-id fetch is itself the repair, and letting it recurse
    would loop.
    """
    import time

    address_str = f"{user.address}, {user.city} {user.state} {format_zip_code(user.zip_code)}"

    # The POST payload for the RealEstateAPI
    if property_id is not None:
        payload = {"id": str(property_id), "comps": comps}
    else:
        payload = {
            "address": address_str,
            "comps": comps,  # toggle comps on/off
        }

    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "x-user-id": "UniqueUserIdentifier",
        "x-api-key": config("REAL_ESTATE_API_KEY"),
    }

    url = "https://api.realestateapi.com/v2/PropertyDetail"
    
    # Retry configuration: 3 attempts with exponential backoff (2s, 4s, 8s)
    # Note: Client errors (4xx) are NOT retried as they indicate invalid requests
    # Only server errors (5xx), timeouts, and network issues are retried
    max_retries = 3
    timeout = (5, 10)

    for attempt in range(1, max_retries + 1):
        try:
            logger.info(
                f"Fetching property detail for user {user.user_id} "
                f"at address '{address_str}' (attempt {attempt}/{max_retries})"
            )
            response = requests.post(url, json=payload, headers=headers, timeout=timeout)
            response.raise_for_status()
            data = response.json()

            body_status_code = data.get("statusCode")
            if body_status_code == 404:
                body_outcome = "not_found"
            elif body_status_code is not None and 500 <= body_status_code < 600:
                body_outcome = "error"
            else:
                body_outcome = "hit"
            _record_api_call(user, outcome=body_outcome, caller=caller)

            # Check for statusCode in the JSON response body
            # The API may return HTTP 200 but with statusCode in the body indicating errors
            if "statusCode" in data:
                status_code = data.get("statusCode")

                # If 404, return immediately with error indicator (don't retry)
                if status_code == 404:
                    logger.error(
                        f"Property not found (statusCode 404) for user {user.user_id} "
                        f"at address '{address_str}': {data.get('statusMessage', 'Not Found')}"
                    )
                    return {"_error": "not_found", "statusCode": 404, "statusMessage": data.get("statusMessage", "Not Found")}
                
                # If 5xx, trigger retry logic
                if 500 <= status_code < 600:
                    is_last_attempt = (attempt == max_retries)
                    logger.error(
                        f"Server error (statusCode {status_code}) in property detail API response for user {user.user_id} "
                        f"on attempt {attempt}/{max_retries}: {data.get('statusMessage', 'Server Error')}"
                    )
                    if not is_last_attempt:
                        sleep_time = 2 ** attempt
                        logger.info(f"Will retry in {sleep_time} seconds (attempt {attempt + 1}/{max_retries})...")
                        time.sleep(sleep_time)
                        continue  # Retry the request
                    else:
                        logger.error(
                            f"Failed to fetch property detail for user {user.user_id} - "
                            f"All {max_retries} attempts exhausted due to server errors (statusCode {status_code})"
                        )
                        return None
            
            logger.info(f"Successfully fetched property detail for user {user.user_id}")
            if property_id is None and disambiguate:
                data = _parcel_by_search(user, data, address_str, comps, caller)
            return data
            
        except requests.exceptions.Timeout as e:
            _record_api_call(user, outcome="error", caller=caller)
            is_last_attempt = (attempt == max_retries)
            logger.warning(
                f"Timeout fetching property detail for user {user.user_id} on attempt {attempt}/{max_retries}: {str(e)}"
            )
            if not is_last_attempt:
                sleep_time = 2 ** attempt
                logger.info(f"Will retry in {sleep_time} seconds (attempt {attempt + 1}/{max_retries})...")
                time.sleep(sleep_time)
            else:
                logger.error(
                    f"Failed to fetch property detail for user {user.user_id} - "
                    f"All {max_retries} attempts exhausted due to timeout"
                )
                return None
                
        except requests.exceptions.HTTPError as e:
            _record_api_call(user, outcome="error", caller=caller)
            status_code = e.response.status_code
            is_client_error = status_code < 500
            is_last_attempt = (attempt == max_retries)

            if is_client_error:
                logger.error(
                    f"Client error (HTTP {status_code}) fetching property detail for user {user.user_id} "
                    f"on attempt {attempt}: {str(e)} - Not retrying (client errors are not retriable)"
                )
                return None
            else:
                logger.error(
                    f"Server error (HTTP {status_code}) fetching property detail for user {user.user_id} "
                    f"on attempt {attempt}/{max_retries}: {str(e)}"
                )
                if not is_last_attempt:
                    sleep_time = 2 ** attempt
                    logger.info(f"Will retry in {sleep_time} seconds (attempt {attempt + 1}/{max_retries})...")
                    time.sleep(sleep_time)
                else:
                    logger.error(
                        f"Failed to fetch property detail for user {user.user_id} - "
                        f"All {max_retries} attempts exhausted due to server errors"
                    )
                    return None
                
        except requests.exceptions.RequestException as e:
            _record_api_call(user, outcome="error", caller=caller)
            is_last_attempt = (attempt == max_retries)
            logger.error(
                f"Request error fetching property detail for user {user.user_id} on attempt {attempt}/{max_retries}: {str(e)}"
            )
            if not is_last_attempt:
                sleep_time = 2 ** attempt
                logger.info(f"Will retry in {sleep_time} seconds (attempt {attempt + 1}/{max_retries})...")
                time.sleep(sleep_time)
            else:
                logger.error(
                    f"Failed to fetch property detail for user {user.user_id} - "
                    f"All {max_retries} attempts exhausted due to request errors"
                )
                return None
                
        except Exception as e:
            _record_api_call(user, outcome="error", caller=caller)
            logger.error(
                f"Unexpected error fetching property detail for user {user.user_id} on attempt {attempt}: "
                f"{type(e).__name__} - {str(e)} - Not retrying (unexpected errors are not retriable)"
            )
            return None
    
    return None


def _needs_fetch(record):
    """A missing row and a failed call are the same thing: no answer yet.

    An ERROR row means the vendor never told us anything -- retrying is
    correct. Without this, one transient timeout pins a client to a dead page
    forever, because `record is not None` silently disables every later fetch.
    """
    return record is None or record.outcome == PropertyRecord.Outcome.ERROR


def _needs_refresh(record, now=None):
    """_needs_fetch, or a record older than the cooldown.

    A title record that old can miss a refinance or a new HELOC recorded since
    (a credit-union line recorded in 2025 on a 2021 pull, for one), and Data
    Validation then checks the file against a stale title. The backfill uses
    the same 180 days (completeness.fetch.COOLDOWN_DAYS).
    """
    from sales_app.completeness.fetch import COOLDOWN_DAYS

    if _needs_fetch(record):
        return True
    fetched_at = getattr(record, "fetched_at", None)
    now = now or timezone.now()
    return fetched_at is not None and fetched_at < now - datetime.timedelta(days=COOLDOWN_DAYS)


def _pull_title_record(user):
    """Pull the client's title record when opening their profile, if we have none.

    The profile is where a rep starts on a client, so pulling here means the
    record is already on file for everything that reads it -- the profile's
    own display-gap filling, the Edit page's "Fill blanks from title" button,
    Property Data -- instead of waiting for someone to open Property Data.
    Spends a call only when _needs_refresh says we have no answer yet or the
    one we have is past the cooldown, so a client is billed once per 180 days,
    not once per open.

    Returns the stored row, or None. Never raises: a vendor failure must not
    take the profile down with it.
    """
    from sales_app.completeness.store import fetch_and_store

    record = PropertyRecord.objects.filter(user_id=user.user_id).first()
    # No address means nothing to call the vendor with -- the fetch would go
    # out as ", None None " and be billed for a guaranteed miss.
    if _needs_refresh(record) and remaining_for_live() > 0 and user.address:
        try:
            record = fetch_and_store(user, caller=ApiCallLedger.Caller.PAGE_VIEW)
        except Exception:
            logger.exception("profile: title pull failed for %s", user.user_id)
    return record


@login_required
def property_detail_view(request, user_id):
    """The raw vendor payload for a client's address.

    Read-only: serves the row _pull_title_record() stored when the client's
    profile was opened, and never calls the vendor itself. Reps who need
    fresher data use the Refresh button on the Property Timeline page, which
    writes the same row.
    """
    user = get_object_or_404(Users, pk=user_id)
    record = PropertyRecord.objects.filter(user_id=user_id).first()

    if record is None:
        return render(
            request,
            "error.html",
            {
                "message": "No title record has been pulled for this client yet.",
                "user_id": user_id,
            },
            status=404,
        )

    if record.outcome == PropertyRecord.Outcome.NOT_FOUND:
        message = "Property not found for this address."
        vendor_message = (
            record.payload.get("statusMessage")
            if isinstance(record.payload, dict)
            else None
        )
        if vendor_message:
            message = f"{message} ({vendor_message})"
        return render(
            request,
            "error.html",
            {
                "message": message,
                "user_id": user_id,
            },
            status=404,
        )

    if record.outcome == PropertyRecord.Outcome.ERROR:
        return render(
            request,
            "error.html",
            {
                "message": (
                    "We could not reach the public records provider for this "
                    "address. Please try again in a few minutes."
                ),
                "user_id": user_id,
            },
            status=500,
        )

    raw_json = record.payload
    if not raw_json or "data" not in raw_json:
        return render(
            request,
            "error.html",
            {
                "message": "The property details appear to be missing. Please contact support.",
                "user_id": user_id,
            },
            status=500,
        )

    processed = process_data(raw_json.get("data"))

    # EXSTNGIMPL-325 A2. Zaur's Bucket A test: a client named among the sellers
    # on the last sale, and not among the current owners, has sold. The page
    # then reports the sale instead of quoting a mortgage -- the lien still
    # attached to the record is their own discharged loan, and rendering it
    # puts a live balance on a house they do not own (178465, sold 2026-06-16,
    # still quoted at $336,203 / 2.75% / $1,678.15 a month).
    #
    # Only meaningful on the right parcel, which is why A7 runs first inside
    # fetch_property_detail_api: against the subdivision tract at the same
    # address the sellers are "D R Horton Inc" and this returns a confident
    # negative.
    parcel = raw_json.get("data") or {}
    property_sold = dict(
        sale_summary(parcel),
        sold=client_has_sold(parcel, user.first_name, user.last_name),
    )

    return render(
        request,
        "property_detail.html",
        {
            "processed_data": processed,
            "user": user,
            "raw_json": raw_json,
            "property_sold": property_sold,
        },
    )


# Bureau fields the timeline page reconciles against. Kept as an explicit
# tuple rather than reading the whole model, so reconcile() receives a plain
# dict and stays a pure function testable without a database.
BUREAU_FIELDS = (
    "original_loan_amount",
    "original_loan_date",
    "mortgage_overall_balance",
    "mortgage_current_rate",
    "mortgage_term_length",
    "lender",
    "purchase_price",
    "purchase_date",
    "heloc_balance",
    "second_mortgage_balance",
)


def _bureau_snapshot(user):
    """The client's current FinancialStatus as a plain dict, or empty.

    Reuses latest_financial_status() rather than hand-rolling the query:
    it is the canonical "which financial_status row is this client" answer
    (see sales_app/completeness/selection.py), already used elsewhere in
    this module, and matches exactly the semantics needed here -- the
    client's current row, newest first. ~3,271 clients have more than one
    financial_status row, so this is a real choice, not a formality.
    """
    status = latest_financial_status(user)
    if status is None:
        return {}
    return {field: getattr(status, field, None) for field in BUREAU_FIELDS}


@login_required
def property_timeline_view(request, user_id):
    """A client's whole property history, deed vs bureau, from stored data.

    Reads PropertyRecord directly rather than going through
    _property_record_for(), which filters to outcome=HIT and
    name_confirmed=True because it feeds display-gap filling. This page must
    show a not_found row too -- otherwise a rep stares at a blank screen
    instead of learning the vendor has nothing for this address.
    """
    from sales_app.completeness.store import fetch_and_store

    user = get_object_or_404(Users, pk=user_id)
    record = PropertyRecord.objects.filter(user_id=user_id).first()

    budget_left = remaining_for_live()
    # No address means nothing to call the vendor with. Without this guard the
    # fetch goes out as ", None None " and is billed for a guaranteed miss.
    # _needs_fetch also retries an ERROR row: a failed call is not an answer,
    # so it must not permanently disable every later fetch (see _needs_fetch).
    if _needs_fetch(record) and budget_left > 0 and user.address:
        try:
            record = fetch_and_store(user, caller=ApiCallLedger.Caller.REP_TIMELINE)
        except Exception:
            logger.exception("property timeline: first fetch failed for %s", user_id)
            record = None

    timeline = build_timeline(
        record.payload if record else None, user.first_name, user.last_name
    )
    bureau = _bureau_snapshot(user)
    findings = reconcile(timeline, bureau)

    # ?era= narrows the rail to one cluster of activity. An unknown key is
    # ignored rather than 400ing: it is a bookmark to a client whose records
    # have since been refreshed, not an attack, and the full rail is the
    # right answer.
    return render(
        request,
        "property_timeline.html",
        {
            "user": user,
            "record": record,
            "timeline": timeline,
            "findings": findings,
            "facts": build_facts(timeline, bureau, findings),
            "layout": build_layout(timeline, bureau, era=request.GET.get("era")),
            "stats": build_stats(timeline, bureau, findings),
            "budget_left": budget_left,
        },
    )


@login_required
@require_POST
def property_timeline_refresh(request, user_id):
    """Spend one vendor call because a rep asked for fresher records.

    POST only, so a refresh cannot be triggered by a browser prefetch or by
    someone pasting a URL into chat.
    """
    from sales_app.completeness.store import fetch_and_store

    user = get_object_or_404(Users, pk=user_id)
    if remaining_for_live() > 0 and user.address:
        try:
            fetch_and_store(user, caller=ApiCallLedger.Caller.REP_TIMELINE)
        except Exception:
            logger.exception("property timeline: refresh failed for %s", user_id)
            messages.error(
                request,
                "Refresh failed -- the public records vendor could not be reached. "
                "Anything already on file is still shown below.",
            )
    return redirect("property_timeline_view", user_id=user_id)


def _detect_search_type(query):
    """
    Detect the type of search based on the query string.
    Returns a tuple of (is_email_search, is_phone_search, is_address_search).
    """
    if not query:
        return False, False, False
    
    is_email_search = "@" in query
    is_phone_search = bool(re.fullmatch(r"[\d\s]{4,}", query.strip()))
    
    # Address search detection - look for common address patterns
    # Check if query contains common address words or looks like a street address
    address_indicators = [
        'street', 'st', 'road', 'rd', 'avenue', 'ave', 'boulevard', 'blvd',
        'lane', 'ln', 'drive', 'dr', 'court', 'ct', 'parkway', 'pkwy',
        'circle', 'cir', 'place', 'pl', 'terrace', 'ter', 'way', 'wy',
        'highway', 'hwy', 'loop', 'lp', 'cove', 'cv', 'square', 'sq',
        'north', 'south', 'east', 'west', 'n', 's', 'e', 'w', 'nw', 'ne', 'sw', 'se'
    ]
    
    # Check if query contains address indicators or looks like an address
    query_lower = query.lower()
    has_address_indicators = any(indicator in query_lower for indicator in address_indicators)
    
    # Check if query looks like it could be an address (contains numbers and letters)
    has_numbers = any(char.isdigit() for char in query)
    has_letters = any(char.isalpha() for char in query)
    looks_like_address = has_numbers and has_letters and len(query.split()) >= 2
    
    # Prioritize name detection - if query looks like a name, don't mark as address search
    # Names typically don't contain numbers and are 2-3 words
    looks_like_name = (
        not has_numbers and 
        len(query.split()) >= 2 and 
        len(query.split()) <= 3 and
        all(word.isalpha() for word in query.split())
    )
    
    is_address_search = (has_address_indicators or looks_like_address) and not looks_like_name
    
    return is_email_search, is_phone_search, is_address_search


def _get_latest_campaign_map():
    """Return {user_id: campaign} from each user's latest FinancialStatus row."""
    latest_fs_subq = Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("user_id"))
        .order_by("-created_at", "financial_status_id")
        .values("financial_status_id")[:1]
    )
    rows = (
        FinancialStatus.objects.filter(financial_status_id=latest_fs_subq)
        .exclude(campaign__isnull=True)
        .exclude(campaign="")
        .values_list("user_id", "campaign")
    )
    return dict(rows)


def _apply_user_campaign_flags(user, campaign_map):
    from .campaigns import is_checksnap_campaign

    campaign = campaign_map.get(user.user_id)
    user.campaign = campaign
    user.has_campaign = bool(campaign)
    user.is_checksnap_campaign = is_checksnap_campaign(campaign)


def latest_fs_id_subquery():
    """The financial_status_id of the row that IS the client, per user.

    `financial_status` holds more than one row for 3,271 clients, so anything
    filtering on it has to say WHICH row. This picks the same one the client's
    own page shows -- `completeness.selection.latest_financial_status` -- so a
    rep who filters Type = FHA and opens a result sees an FHA client.

    That agreement is not free. There are three disagreeing definitions of
    "latest" in this module alone:

      * `latest_financial_status`  created_at DESC, then financial_status_id
                                   DESC. What the client page renders.
      * `_sort_nmb_subquery` and `_sort_cached_savings_subquery`
                                   created_at DESC, then financial_status_id
                                   ASC -- the opposite tiebreak.
      * `latest_fs` in `_annotate_users_for_sort_display`
                                   created_at DESC with no tiebreak at all,
                                   so it is nondeterministic.

    `selection.py` quantifies the gap: the first two rules disagree for 37
    clients. New code uses this helper; reconciling the sort subqueries moves
    the live list's ORDER for those clients and belongs to its own ticket.

    `created_at` is a DateField, so no date truncation is needed -- which is
    the one simplification `_recency_key`'s datetime-defensive branch hides.
    `nulls_last` is untested defence: a NULL created_at cannot be inserted
    under the test schema, but Postgres sorts NULLs FIRST on a DESC order and
    `_recency_key` makes a NULL lose, and these tables are `managed = False`
    and known to drift between prod and test.
    """
    from .models import FinancialStatus

    return Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("pk"))
        .order_by(F("created_at").desc(nulls_last=True), "-financial_status_id")
        .values("financial_status_id")[:1]
    )


def _apply_filters_to_queryset(queryset, request):
    """Apply the Clients-list filters to `queryset`.

    EXSTNGIMPL-321. `state` and `level` used to be handled here by hand; both are
    now entries in the `client_filters` registry alongside the other 55, so there
    is one description of a filter rather than one per surface. The GET parameter
    names are unchanged, so existing links and bookmarks keep working.

    `level` reads as a multi-select: the toolbar's Type dropdown writes a single
    `level`, and the drawer's Product level chips can write several. `getlist`
    serves both, so the two controls are the same filter at different fidelity
    rather than two controls fighting over one parameter.

    Every `financial_status` condition is pinned to the row the client's own page
    shows and accumulated into ONE `.filter()` call -- see `client_filters` for
    why both halves matter, and why `.distinct()` is no longer needed.
    """
    from .client_filters import apply_client_filters

    username = (
        request.user.get_username()
        if getattr(request, "user", None) and request.user.is_authenticated
        else None
    )
    queryset, _active = apply_client_filters(queryset, request.GET, username=username)
    return queryset


def _compute_calculated_fields_for_users(user_ids):
    """
    Compute savings and non-mortgage balance for a list of user IDs.
    Returns dict: user_id -> {"savings": value, "non_mortgage": value}.
    Only call for current page (e.g. 12 users) to keep it fast.
    """
    if not user_ids:
        return {}
    result_map = {}
    for user_id in user_ids:
        try:
            result = get_user_financial_data(user_id)
            if result and result.get("calculated_data"):
                calc = result["calculated_data"].get("calculatedData", {})
                result_map[user_id] = {
                    "savings": calc.get("totalMonthlySavingsWithTaxes"),
                    "non_mortgage": calc.get("nonMortgageBalance"),
                }
            else:
                result_map[user_id] = {"savings": None, "non_mortgage": None}
        except Exception:
            result_map[user_id] = {"savings": None, "non_mortgage": None}
    return result_map


def _ensure_page_sort_annotated(page_obj, request):
    """
    When sort is active, re-annotate the current page with all display fields
    for the sort-table. Preserves is_favorited and has_campaign. Computes savings and non-mortgage for display.
    """
    if not page_obj or not _get_active_sorts(request):
        return
    current_list = list(page_obj.object_list)
    if not current_list:
        return
    ids = [u.user_id for u in current_list]
    favorited_map = {u.user_id: getattr(u, "is_favorited", False) for u in current_list}
    campaign_map = {u.user_id: getattr(u, "campaign", None) for u in current_list}
    annotated = _annotate_users_for_sort_display(ids)
    # Compute savings and non-mortgage for display (only for current page)
    calc_map = _compute_calculated_fields_for_users(ids)
    for u in annotated:
        u.is_favorited = favorited_map.get(u.user_id, False)
        _apply_user_campaign_flags(u, campaign_map)
        user_calc = calc_map.get(u.user_id, {})
        db_savings = getattr(u, "sort_savings", None)
        if db_savings is not None:
            u.sort_savings = float(db_savings)
        else:
            u.sort_savings = user_calc.get("savings")
        if getattr(u, "sort_nmb", None) is not None:
            u.sort_non_mortgage = float(u.sort_nmb)
        else:
            u.sort_non_mortgage = user_calc.get("non_mortgage")
    page_obj.object_list = annotated


def _attach_page_loan_limit_badges(page_obj):
    """Attach HUD loan-limit badge data for FHA and Conventional clients on a list page."""
    if not page_obj:
        return
    attach_loan_limit_badges_to_users(page_obj.object_list)


def _attach_page_revealed_columns(page_obj, request):
    """EXSTNGIMPL-321: give the rows on screen their revealed-column values.

    Page-only, like `_ensure_page_sort_annotated` -- twelve rows, one query. The
    filtering path deliberately does not carry these: filtering wants something
    to compare, a column wants the value.
    """
    if page_obj is None:
        return page_obj
    from .client_filters import (
        SORT_EQUIVALENCE,
        attach_revealed_values,
        read_value,
        revealed_columns,
        CLIENT_FILTERS,
    )

    active = []
    for fd in CLIENT_FILTERS:
        if fd.enabled and read_value(request.GET, fd) is not None:
            active.append((fd, True))
    sort_keys = list(SORT_EQUIVALENCE) if _get_active_sorts(request) else []
    shown, _dropped = revealed_columns(active, sort_keys)
    attach_revealed_values(page_obj.object_list, shown)
    return page_obj


def _attach_page_fha_loan_limits(page_obj):
    """Backward-compatible alias."""
    _attach_page_loan_limit_badges(page_obj)


def _process_regular_listing(request, state_filter, level_filter):
    """
    Process regular user listing (no search). Paginates at DB level (no full list).
    """
    users = live_users()
    users = _apply_filters_to_queryset(users, request)
    users = _apply_sort_and_filter(users, request)

    from django.core.paginator import Paginator
    paginator = Paginator(users, 12)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    if request.user.is_authenticated:
        favorite_client_ids = get_user_favorites_fresh(request.user)
    else:
        favorite_client_ids = set()
    campaign_map = _get_latest_campaign_map()
    for user in page_obj.object_list:
        user.is_favorited = user.user_id in favorite_client_ids
        _apply_user_campaign_flags(user, campaign_map)

    _ensure_page_sort_annotated(page_obj, request)
    _attach_page_fha_loan_limits(page_obj)
    _attach_page_revealed_columns(page_obj, request)
    return page_obj


def _process_favorite_listing(request, state_filter, level_filter):
    """
    Process favorite clients listing for the current user and return paginated results.
    """
    if not request.user.is_authenticated:
        return None
    
    favorite_client_ids = list(get_user_favorites_fresh(request.user))
    
    if not favorite_client_ids:
        from django.db.models import Q
        users = Users.objects.filter(Q(pk__in=[]))  # Empty queryset
    else:
        users = live_users().filter(user_id__in=favorite_client_ids)

    users = _apply_filters_to_queryset(users, request)
    users = _apply_sort_and_filter(users, request)

    users = users.extra(
        select={
            'is_favorited': '1'
        }
    )

    paginator = Paginator(users, 12)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    campaign_map = _get_latest_campaign_map()
    for user in page_obj.object_list:
        _apply_user_campaign_flags(user, campaign_map)

    _ensure_page_sort_annotated(page_obj, request)
    _attach_page_fha_loan_limits(page_obj)
    _attach_page_revealed_columns(page_obj, request)
    return page_obj


def _process_favorite_search_results(request, query, state_filter, level_filter):
    """
    Process search results within favorite clients only and return separate paginated results for each match type.
    """
    if not request.user.is_authenticated:
        return None, None, None, None
    
    favorite_client_ids = list(get_user_favorites_fresh(request.user))
    
    if not favorite_client_ids:
        # No favorites, return empty results
        return None, None, None, None
    
    # Get the base queryset of favorite clients
    favorite_users = live_users().filter(user_id__in=favorite_client_ids)
    
    # Apply the same search logic but only within favorites
    exact_matches, close_matches = search_users(query)
    
    # Filter search results to only include favorite clients
    exact_matches = exact_matches.filter(user_id__in=favorite_client_ids)
    close_matches = close_matches.filter(user_id__in=favorite_client_ids)

    # Apply filters then sort/ranking to each match type
    exact_matches = _apply_filters_to_queryset(exact_matches, request)
    exact_matches = _apply_sort_and_filter(exact_matches, request)
    close_matches = _apply_filters_to_queryset(close_matches, request)
    close_matches = _apply_sort_and_filter(close_matches, request)

    exact_page_obj = None
    close_page_obj = None
    campaign_map = _get_latest_campaign_map()

    if exact_matches.exists():
        exact_paginator = Paginator(exact_matches, 12)
        exact_page_number = request.GET.get("exact_page", 1)
        exact_page_obj = exact_paginator.get_page(exact_page_number)
        for user in exact_page_obj.object_list:
            user.is_favorited = True
            _apply_user_campaign_flags(user, campaign_map)
        _ensure_page_sort_annotated(exact_page_obj, request)
        _attach_page_fha_loan_limits(exact_page_obj)
        _attach_page_revealed_columns(exact_page_obj, request)

    if close_matches.exists():
        close_paginator = Paginator(close_matches, 12)
        close_page_number = request.GET.get("close_page", 1)
        close_page_obj = close_paginator.get_page(close_page_number)
        for user in close_page_obj.object_list:
            user.is_favorited = True
            _apply_user_campaign_flags(user, campaign_map)
        _ensure_page_sort_annotated(close_page_obj, request)
        _attach_page_fha_loan_limits(close_page_obj)
        _attach_page_revealed_columns(close_page_obj, request)

    fuzzy_matches = Users.objects.none()
    fuzzy_page_obj = None

    if not exact_matches.exists() and not close_matches.exists():
        fuzzy_matches = _get_fuzzy_matches(query, favorite_client_ids)
        fuzzy_matches = _apply_filters_to_queryset(fuzzy_matches, request)
        fuzzy_matches = _apply_sort_and_filter(fuzzy_matches, request)

        if fuzzy_matches.exists():
            fuzzy_paginator = Paginator(fuzzy_matches, 12)
            fuzzy_page_number = request.GET.get("page", 1)
            fuzzy_page_obj = fuzzy_paginator.get_page(fuzzy_page_number)
            for user in fuzzy_page_obj.object_list:
                user.is_favorited = True
                _apply_user_campaign_flags(user, campaign_map)
            _ensure_page_sort_annotated(fuzzy_page_obj, request)
            _attach_page_fha_loan_limits(fuzzy_page_obj)
        _attach_page_revealed_columns(fuzzy_page_obj, request)
    
    # Determine match type for display
    match_type = None
    if exact_matches.exists():
        match_type = "exact"
    elif close_matches.exists():
        match_type = "close"
    elif fuzzy_matches.exists():
        match_type = "fuzzy"
    
    return exact_page_obj, close_page_obj, fuzzy_page_obj, match_type


def _get_fuzzy_matches(query, favorite_client_ids):
    """
    Get fuzzy matches for search within favorite clients only.
    """
    if not query or not favorite_client_ids:
        return Users.objects.none()
    
    # Use the same fuzzy logic as the main search but limit to favorites
    q_norm = query.strip()
    tokens = q_norm.split()
    
    # Base queryset limited to favorites
    base_qs = live_users().filter(user_id__in=favorite_client_ids).annotate(
        full_name=Concat("first_name", Value(" "), "last_name"),
        rev_name=Concat("last_name", Value(" "), "first_name"),
    )
    
    # Fuzzy fallback: Trigram similarity on full_name
    fuzzy_fullname_qs = base_qs.annotate(
        similarity=TrigramSimilarity("full_name", q_norm)
    ).filter(similarity__gt=0.6).order_by("-similarity", "last_name", "first_name")
    
    # If query is a single word or no fuzzy full name matches, search first/last name
    fuzzy_name_qs = Users.objects.none()
    if len(tokens) == 1 or not fuzzy_fullname_qs.exists():
        if len(tokens) == 1:
            # Single word: search first_name or last_name
            fuzzy_name_qs = base_qs.annotate(
                first_similarity=TrigramSimilarity("first_name", q_norm),
                last_similarity=TrigramSimilarity("last_name", q_norm)
            ).filter(
                Q(first_similarity__gt=0.6) | Q(last_similarity__gt=0.6)
            ).order_by("-first_similarity", "-last_similarity", "last_name", "first_name")
    
    # Combine results
    if fuzzy_fullname_qs.exists():
        return fuzzy_fullname_qs
    elif fuzzy_name_qs.exists():
        return fuzzy_name_qs
    else:
        return Users.objects.none()


def _process_search_results(request, query, state_filter, level_filter):
    """
    Process search results and return separate paginated results for each match type.
    """
    exact_matches, close_matches = search_users(query)

    # Apply filters then sort/ranking to each match type
    exact_matches = _apply_filters_to_queryset(exact_matches, request)
    exact_matches = _apply_sort_and_filter(exact_matches, request)
    close_matches = _apply_filters_to_queryset(close_matches, request)
    close_matches = _apply_sort_and_filter(close_matches, request)

    # Paginate at DB level (no full list); set is_favorited, has_campaign and sort annotations on current page only
    exact_page_obj = None
    close_page_obj = None
    favorite_client_ids = get_user_favorites_fresh(request.user) if request.user.is_authenticated else set()
    campaign_map = _get_latest_campaign_map()

    if exact_matches.exists():
        exact_paginator = Paginator(exact_matches, 12)
        exact_page_number = request.GET.get("exact_page", 1)
        exact_page_obj = exact_paginator.get_page(exact_page_number)
        for user in exact_page_obj.object_list:
            user.is_favorited = user.user_id in favorite_client_ids
            _apply_user_campaign_flags(user, campaign_map)
        _ensure_page_sort_annotated(exact_page_obj, request)
        _attach_page_fha_loan_limits(exact_page_obj)
        _attach_page_revealed_columns(exact_page_obj, request)

    if close_matches.exists():
        close_paginator = Paginator(close_matches, 12)
        close_page_number = request.GET.get("close_page", 1)
        close_page_obj = close_paginator.get_page(close_page_number)
        for user in close_page_obj.object_list:
            user.is_favorited = user.user_id in favorite_client_ids
            _apply_user_campaign_flags(user, campaign_map)
        _ensure_page_sort_annotated(close_page_obj, request)
        _attach_page_fha_loan_limits(close_page_obj)
        _attach_page_revealed_columns(close_page_obj, request)
    
    # Handle fuzzy matches (when no exact or close matches exist)
    fuzzy_matches = Users.objects.none()
    fuzzy_page_obj = None
    
    # If we have no exact or close matches, we might need to show fuzzy results
    if not exact_matches.exists() and not close_matches.exists():
        # In this case, we could implement additional fuzzy search logic here
        # For now, we'll leave fuzzy_matches as empty
        pass
    
    match_type = "exact" if exact_matches.exists() else "close" if close_matches.exists() else "fuzzy"
    
    return exact_page_obj, close_page_obj, fuzzy_page_obj, match_type


# Sort-by chip keys and labels for the user list (ranking/sort feature).
SORT_CHOICES = [
    ("highest_savings", "HIGHEST SAVINGS"),
    ("number_of_accounts", "NUMBER OF ACCOUNTS"),
    ("high_cc_debt", "HIGH CC DEBT"),
    ("high_non_mortgage", "HIGH NON-MORTGAGE"),
    ("utilization", "UTILIZATION"),
    ("fico_620_plus", "FICO 620+"),
    ("fico_500_620", "FICO 500-620"),
    ("campaign_date", "CAMPAIGN"),
]


def _get_sort_options(request):
    """
    Build sort chip options for the user list: each chip gets a toggle URL
    and selected state from request.GET 'sort' (comma-separated keys).
    Preserves order of sort keys in URL (no alphabetical reordering).
    """
    sort_param = request.GET.get("sort", "") or ""
    active_ordered = [s.strip() for s in sort_param.split(",") if s.strip()]
    active_set = set(active_ordered)
    qd = request.GET.copy()
    qd.pop("sort", None)
    qd.pop("page", None)
    qd.pop("exact_page", None)
    qd.pop("close_page", None)
    base_qs = qd.urlencode()
    base_url = request.path + ("?" + base_qs if base_qs else "")

    options = []
    for key, label in SORT_CHOICES:
        if key in active_set:
            toggled = [k for k in active_ordered if k != key]
        else:
            toggled = active_ordered + [key]
        sort_param_toggled = ",".join(toggled) if toggled else ""
        if sort_param_toggled:
            url = base_url + ("&" if base_qs else "?") + "sort=" + sort_param_toggled
        else:
            url = base_url if base_url != request.path else request.path + "?"
        options.append({
            "key": key,
            "label": label,
            "selected": key in active_set,
            "url": url,
        })
    return options


def _get_active_sorts(request):
    """Return set of active sort keys from request GET param 'sort' (comma-separated)."""
    sort_param = request.GET.get("sort", "") or ""
    return {s.strip() for s in sort_param.split(",") if s.strip()}


def _get_active_sorts_ordered(request):
    """Return list of active sort keys in URL order (for consistent order_by priority)."""
    sort_param = request.GET.get("sort", "") or ""
    return [s.strip() for s in sort_param.split(",") if s.strip()]


# Sort keys that require metric annotations for ordering (financial_metrics / financial_status).
SORT_NEEDS_METRIC_ANNOTATION = {"number_of_accounts", "high_cc_debt", "utilization"}


def _sort_needs_metric_annotation(active):
    """True if we need to annotate the queryset for ordering (not just FICO filter)."""
    return bool(active & SORT_NEEDS_METRIC_ANNOTATION)


def _sort_nmb_subquery():
    """The client's non-mortgage balance as the engine computes it (all debts,
    under the one-quote debt rule), stored on every financial_status save in
    ClientListFigures. NULL until a client is computed -- the list then shows
    the live figure for the page (_ensure_page_sort_annotated) and sorts it
    last.

    This used to be a SQL copy of services.total_non_mortgage. It drifted from
    the engine twice (49e230fc, 006643b9), and it could not see the unticked
    accounts the client page counts; see ClientListFigures.
    """
    from .models import ClientListFigures

    return Subquery(
        ClientListFigures.objects.filter(user_id=OuterRef("pk")).values(
            "non_mortgage_balance"
        )[:1],
        output_field=DecimalField(max_digits=15, decimal_places=2),
    )


def _sort_cached_savings_subquery():
    """
    Latest financial_status.cached_monthly_savings per user (by created_at DESC).
    Used for database-level savings sorting (matches backfill / index).
    """
    from .models import FinancialStatus

    return Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("pk"))
        .order_by("-created_at", "financial_status_id")
        .values("cached_monthly_savings")[:1],
        output_field=DecimalField(max_digits=15, decimal_places=2),
    )


def _annotate_users_for_sort_display(user_ids):
    """
    Fetch sort-display fields for the given user IDs. Returns list of User instances
    in the same order as user_ids. Use only for the current page (e.g. 12 ids).
    Includes: sort_open_accounts, sort_utilization, sort_resolving_debt, sort_campaign,
    sort_savings (cached column on latest financial_status), sort_nmb.
    Note: sort_savings display falls back to live calc in _ensure_page_sort_annotated when cache is NULL.
    """
    if not user_ids:
        return []
    from .models import FinancialStatus

    latest_fs = FinancialStatus.objects.filter(
        user_id=OuterRef("pk")
    ).order_by("-created_at")
    resolving_debt_subq = Subquery(latest_fs.values("resolving_debt")[:1])
    campaign_subq = Subquery(
        FinancialStatus.objects.filter(user_id=OuterRef("pk"))
        .exclude(campaign__isnull=True)
        .exclude(campaign="")
        .order_by("-created_at", "financial_status_id")
        .values("campaign")[:1]
    )
    fm_open = Subquery(
        FinancialMetrics.objects.filter(user_id=OuterRef("pk")).values("open_accounts_count")[:1]
    )
    fm_util = Subquery(
        FinancialMetrics.objects.filter(user_id=OuterRef("pk")).values("credit_card_utilization")[:1]
    )
    order_preserve = Case(
        *[When(pk=uid, then=pos) for pos, uid in enumerate(user_ids)],
        output_field=IntegerField(),
    )
    return list(
        Users.objects.filter(pk__in=user_ids)
        .annotate(
            sort_open_accounts=fm_open,
            sort_utilization=fm_util,
            sort_resolving_debt=resolving_debt_subq,
            sort_campaign=campaign_subq,
            sort_nmb=_sort_nmb_subquery(),
            sort_savings=_sort_cached_savings_subquery(),
        )
        .order_by(order_preserve)
    )


def _apply_sort_and_filter(queryset, request):
    """
    Apply sort and FICO filter criteria from request.GET 'sort' to a Users queryset.
    Only annotates the fields actually needed for sorting (not all 3).
    Display annotations for the page are added later by _ensure_page_sort_annotated().
    """
    from .models import FinancialStatus

    active = _get_active_sorts(request)
    if not active:
        return queryset

    has_620_plus = "fico_620_plus" in active
    has_500_620 = "fico_500_620" in active
    has_campaign = "campaign_date" in active
    if has_620_plus and has_500_620:
        queryset = queryset.filter(fico__gte=500)
    elif has_620_plus:
        queryset = queryset.filter(fico__gte=620)
    elif has_500_620:
        queryset = queryset.filter(fico__gte=500, fico__lt=620)

    # Campaign: filter to users that have campaign set on latest financial_status row
    if has_campaign:
        latest_campaign = FinancialStatus.objects.filter(
            user_id=OuterRef("pk")
        ).exclude(campaign__isnull=True).exclude(campaign="").order_by(
            "-created_at", "financial_status_id"
        )
        campaign_subq = Subquery(latest_campaign.values("campaign")[:1])
        queryset = queryset.annotate(sort_campaign=campaign_subq)
        queryset = queryset.filter(sort_campaign__isnull=False)

    # Only annotate the fields actually needed for sorting (avoid expensive subqueries)
    needs_accounts = "number_of_accounts" in active
    needs_cc_debt = "high_cc_debt" in active
    needs_util = "utilization" in active

    if needs_accounts or needs_util:
        fm_subq = FinancialMetrics.objects.filter(user_id=OuterRef("pk"))
        if needs_accounts:
            queryset = queryset.annotate(
                sort_open_accounts=Subquery(fm_subq.values("open_accounts_count")[:1])
            )
        if needs_util:
            queryset = queryset.annotate(
                sort_utilization=Subquery(fm_subq.values("credit_card_utilization")[:1])
            )

    if needs_cc_debt:
        # This is the slow one: needs ORDER BY created_at DESC per user.
        # An index on financial_status(user_id, created_at DESC) helps significantly.
        latest_fs = FinancialStatus.objects.filter(
            user_id=OuterRef("pk")
        ).order_by("-created_at")
        queryset = queryset.annotate(
            sort_resolving_debt=Subquery(latest_fs.values("resolving_debt")[:1])
        )

    if "high_non_mortgage" in active:
        queryset = queryset.annotate(sort_nmb=_sort_nmb_subquery())

    if "highest_savings" in active:
        queryset = queryset.annotate(sort_savings=_sort_cached_savings_subquery())

    # Apply order_by in URL order so sort priority matches user selection
    SORT_KEY_TO_ORDER = {
        "highest_savings": F("sort_savings").desc(nulls_last=True),
        "number_of_accounts": F("sort_open_accounts").desc(nulls_last=True),
        "high_cc_debt": F("sort_resolving_debt").desc(nulls_last=True),
        "utilization": F("sort_utilization").desc(nulls_last=True),
        "high_non_mortgage": F("sort_nmb").desc(nulls_last=True),
        "campaign_date": F("sort_campaign").desc(nulls_last=True),
    }
    order_fields = []
    for key in _get_active_sorts_ordered(request):
        if key in SORT_KEY_TO_ORDER:
            order_fields.append(SORT_KEY_TO_ORDER[key])
    if has_620_plus or has_500_620:
        order_fields.append(F("fico").desc(nulls_last=True))
    order_fields.extend(["-last_name", "first_name"])
    return queryset.order_by(*order_fields)


def _drawer_context(request):
    """Everything the filter drawer, the chip bar and the revealed columns need.

    EXSTNGIMPL-321. Built from the registry so the three surfaces cannot drift:
    the fields drawn, the comparison each chip states, and which columns the
    table reveals all come from the same `FilterDef`.
    """
    from .client_filters import (
        CLIENT_FILTERS,
        FILTERS_BY_KEY,
        SORT_EQUIVALENCE,
        describe,
        group_summaries,
        options_for,
        read_value,
        revealed_columns,
    )

    params = request.GET
    active = []
    for fd in CLIENT_FILTERS:
        if not fd.enabled:
            continue
        value = read_value(params, fd)
        if value is not None:
            active.append((fd, value))

    # A sort shows the ranking metrics as columns already -- and not just the
    # sorted one: `user_list.html` renders a fixed ten-column table whose six
    # metric columns are exactly SORT_EQUIVALENCE's values. Revealing those again
    # would print one number twice, and a thirteen-column table defeats the cap's
    # whole purpose.
    sort_keys = list(SORT_EQUIVALENCE) if _get_active_sorts(request) else []
    shown, dropped = revealed_columns(active, sort_keys)

    # One querystring per chip, carrying every OTHER active value, so removing a
    # chip drops exactly one field.
    chips = []
    for fd, value in active:
        remaining = request.GET.copy()
        for name in (f"{fd.key}_from", f"{fd.key}_to", fd.key):
            remaining.pop(name, None)
        remaining.pop("page", None)
        chips.append(
            {
                "key": fd.key,
                "text": describe(fd, value),
                "remove_query": remaining.urlencode(),
            }
        )

    cleared = request.GET.copy()
    for fd in CLIENT_FILTERS:
        for name in (f"{fd.key}_from", f"{fd.key}_to", fd.key):
            cleared.pop(name, None)
    cleared.pop("page", None)

    groups = []
    for summary in group_summaries(active):
        fields = []
        for fd in summary.fields:
            fields.append(
                {
                    "f": fd,
                    "value": read_value(params, fd) or {},
                    "raw_from": params.get(f"{fd.key}_from", ""),
                    "raw_to": params.get(f"{fd.key}_to", ""),
                    "raw": params.get(fd.key, ""),
                    "selected": params.getlist(fd.key),
                    "options": options_for(fd) if fd.type in ("select", "chips") else [],
                }
            )
        groups.append({"summary": summary, "fields": fields})

    # Values that must survive an Apply: the search text, the tab, and the sort.
    carry = []
    for name in ("q", "favorites", "sort"):
        value = request.GET.get(name)
        if value:
            carry.append((name, value))

    # The query a Save would store: the filters actually APPLIED, plus the sort.
    # Not the whole querystring -- page numbers and search text are not part of
    # the question a view asks.
    saveable = request.GET.copy()
    saveable.pop("page", None)
    saveable.pop("q", None)
    saveable.pop("favorites", None)

    return {
        "saved_view_query": saveable.urlencode(),
        "filter_groups": groups,
        "filter_chips": chips,
        "filter_active_count": len(active),
        "filter_clear_query": cleared.urlencode(),
        "filter_carry": carry,
        "revealed_columns": shown,
        "revealed_dropped": dropped,
        "drawer_open": bool(active),
    }


def _get_common_context(state_filter, level_filter):
    """
    Get common context data for the user list view.
    """
    return {
        "state_filter": state_filter,
        "level_filter": level_filter,
        "states": Users.objects.exclude(state__isnull=True).values_list("state", flat=True).distinct().order_by("state"),
        "levels": [
            {"value": level, "display": label}
            for level, label in sorted(LEVEL_TO_DISPLAY.items())
        ],
    }


@login_required
def user_list(request):
    query = request.GET.get("q")
    state_filter = request.GET.get("state")
    level_filter = request.GET.get("level")
    show_favorites = request.GET.get("favorites") == "true"

    # Determine search type
    is_email_search, is_phone_search, is_address_search = _detect_search_type(query)

    if show_favorites:
        if query:
            # Search within favorites only
            exact_page_obj, close_page_obj, fuzzy_page_obj, match_type = _process_favorite_search_results(request, query, state_filter, level_filter)
            page_obj = None  # No regular page_obj when searching
        else:
            # No search query - show all favorite users with regular pagination
            page_obj = _process_favorite_listing(request, state_filter, level_filter)
            match_type = None
            exact_page_obj = None
            close_page_obj = None
            fuzzy_page_obj = None
    elif query:
        # Get search results (global search)
        exact_page_obj, close_page_obj, fuzzy_page_obj, match_type = _process_search_results(request, query, state_filter, level_filter)
        page_obj = None  # No regular page_obj when searching
    else:
        # No search query - show all users with regular pagination
        page_obj = _process_regular_listing(request, state_filter, level_filter)
        match_type = None
        exact_page_obj = None
        close_page_obj = None
        fuzzy_page_obj = None

    # Build context
    context = {
        "page_obj": page_obj,  # Regular pagination (only when not searching)
        "exact_page_obj": exact_page_obj,
        "close_page_obj": close_page_obj,
        "fuzzy_page_obj": fuzzy_page_obj,
        "q": query,
        "match_type": match_type,
        "exact_count": exact_page_obj.paginator.count if exact_page_obj else 0,
        "close_count": close_page_obj.paginator.count if close_page_obj else 0,
        "is_email_search": is_email_search,
        "is_phone_search": is_phone_search,
        "is_address_search": is_address_search,
        "show_favorites": show_favorites,
    }
    
    # Add common context
    context.update(_get_common_context(state_filter, level_filter))
    # Sort-by chip options (for ranking/sort UI)
    context["sort_options"] = _get_sort_options(request)
    context["has_active_sort"] = bool(_get_active_sorts(request))
    # EXSTNGIMPL-321: the drawer, the applied-filter chips and the revealed columns.
    context.update(_drawer_context(request))
    # EXSTNGIMPL-321 PR3: the saved-view chip row and the library.
    context.update(_saved_views_context(request))

    # EXSTNGIMPL-322 AC 8: a client created from the investor feed must read
    # as visibly unenriched, so nobody calls a record with no contact data and
    # no credit picture. One query for the whole page, not one per row -- the
    # promoted set is tiny (0 rows today) so this stays cheap as it grows.
    context["promoted_investor_ids"] = set(
        ElementixProspect.objects.exclude(promoted_user_id=None).values_list(
            "promoted_user_id", flat=True
        )
    )

    return render(
        request,
        template_name="user_list.html",
        context=context,
    )


def merge_disability_into_calculated_data(calculated_data, financial_status):
    """
    Set possibleDisability for display: Yes/No only when disability_verified is set
    (confirmed with client). Otherwise keep calculated Possible / Not Identified from
    purchase price vs original loan (determine_possible_disability).
    """
    if not calculated_data or not financial_status:
        return
    calc = determine_possible_disability(
        financial_status.purchase_price,
        financial_status.original_loan_amount,
    )
    cd = calculated_data.setdefault("calculatedData", {})
    cd["possibleDisabilityCalculated"] = calc
    verified = (getattr(financial_status, "disability_verified", None) or "").strip().lower()
    if verified == "yes":
        cd["possibleDisability"] = "Yes"
        cd["disabilityProvenance"] = "verified"
    elif verified == "no":
        cd["possibleDisability"] = "No"
        cd["disabilityProvenance"] = "verified"
    else:
        cd["possibleDisability"] = calc
        cd["disabilityProvenance"] = "calculated"


_LOOK_UP = object()


def _user_financial_status_named_fields(financial_status, base_rate_override=_LOOK_UP):
    """Named FinancialStatus columns not read reliably from positional data[].

    Plus the client's own base rate, which lives in its own table. Pass it in
    when the caller has already read it, to save the second query.
    """
    if base_rate_override is _LOOK_UP:
        base_rate_override = get_base_rate_override(
            getattr(financial_status, "user_id", None)
        )
    return {
        "base_rate_override": base_rate_override,
        "bankcard_balance": getattr(financial_status, "bankcard_balance", None),
        "second_mortgage_balance": getattr(financial_status, "second_mortgage_balance", None),
        "second_mortgage_monthly_payment": getattr(
            financial_status, "second_mortgage_monthly_payment", None
        ),
        "second_mortgage_current_rate": getattr(
            financial_status, "second_mortgage_current_rate", None
        ),
        "second_mortgage_term_length": getattr(
            financial_status, "second_mortgage_term_length", None
        ),
        "consolidate_student_loans": getattr(
            financial_status, "consolidate_student_loans", False
        ),
        "heloc_balance": getattr(financial_status, "heloc_balance", None),
        "heloc_payment": getattr(financial_status, "heloc_payment", None),
        # By name: the recovered bureau HELOC needs NULL kept distinct from 0.
        "all_balances": getattr(financial_status, "all_balances", None),
        # From the title record: the HELOC line (a line the bureau files as
        # revolving), the improvement value (the insurance model) and a
        # second mortgage the file doesn't carry.
        **_title_inputs(
            getattr(financial_status, "user_id", None),
            # The credit file's date: its last soft-pull refresh, else the bureau import.
            getattr(financial_status, "data_as_of", None) or getattr(financial_status, "created_at", None),
        ),
        # A bureau count of second liens means the file already carries one.
        "mortgage_secondary_number": getattr(financial_status, "mortgage_secondary_number", None),
        "non_mortgage_heloc_balances": getattr(
            financial_status, "non_mortgage_heloc_balances", None
        ),
        "quoted_loan_amount": getattr(financial_status, "quoted_loan_amount", None),
        "quoted_rate": getattr(financial_status, "quoted_rate", None),
        "requested_cash_out": getattr(financial_status, "requested_cash_out", None),
        "home_market_value_source": getattr(
            financial_status, "home_market_value_source", None
        ),
        # EXSTNGIMPL-293 follow-up. The VA funding fee waiver read
        # financial_data["possibleDisability"], which is never there:
        # merge_disability_into_calculated_data writes that key into
        # calculated_data["calculatedData"], and it does so AFTER
        # UserFinancialStatus has finished computing. The waiver was therefore
        # dead code -- every exempt veteran was quoted the full 3.4%.
        # The column is the only thing that means "a rep confirmed it".
        "disability_verified": getattr(
            financial_status, "disability_verified", None
        ),
        # EXSTNGIMPL-384. Passed by name for exactly the reason above: these
        # are appended columns, and a positional read would either miss them
        # or pick up whatever sits at that index on a shorter row. A fee rule
        # that silently never fires is the specific failure 293 shipped.
        "va_benefit_used_before_value": getattr(
            financial_status, "va_benefit_used_before", None
        ),
        "property_tax_exempt": getattr(financial_status, "property_tax_exempt", None),
        "insurance_escrowed": getattr(financial_status, "insurance_escrowed", None),
        "va_funding_fee_exempt": getattr(
            financial_status, "va_funding_fee_exempt", None
        ),
        # ISA-07. The IRRRL net tangible benefit test says when the rate or
        # the loan date it tested is a pipeline median rather than a fact.
        "mortgage_current_rate_imputed": getattr(
            financial_status, "mortgage_current_rate_imputed", None
        ),
        "original_loan_date_imputed": getattr(
            financial_status, "original_loan_date_imputed", None
        ),
    }


# UserFinancialStatus reads its input by POSITION, not by name: services.py
# indexes financial_status columns from data[13] onward. Everything below 13 is
# the user half, which must therefore be exactly this long or every financial
# field silently shifts.
#
# The count is 13 and not 12 because Django's prefetch_related() attaches a
# _prefetched_objects_cache entry to user.__dict__, and that entry occupies
# data[12] -- the slot left empty by financial_status_data[1:] dropping
# financial_status_id. The alignment is therefore load-bearing on a Django
# internal. That is a design flaw, not an intent; it is scheduled to be replaced
# with name-based access. Until then this guard makes a violation loud instead
# of silent.
_EXPECTED_USER_POSITIONAL_LEN = 13


# Text columns cannot survive the positional list. combined_data_list coerces
# every None to 0 so ~40 numeric fields survive float(), and that same blanket
# turns a NULL text column into the integer 0 -- so a client with no lender on
# record renders as the digit "0" under "Lender Name", and the book email reads
# "we work on a mutual database with 0". EXSTNGIMPL-315.
#
# Restore them by name after the dict is built, the way campaign already is.
# Empty string rather than None: Django renders None as the literal "None", so
# handing back the raw NULL would trade "0" for "None" on the page.
#
# original_loan_date joined the list in EXSTNGIMPL-69: it is a CharField too,
# and a NULL one was rendering as "Recording Date: 0" for 11,118 clients.
_TEXT_DISPLAY_FIELDS = (
    ("lender", "lender"),
    ("spouseName", "wife_husband_names"),
    ("originalLoanDate", "original_loan_date"),
)


# Restoring the raw column would undo the reformatting services.py does on the
# way through, so the fields that have one carry their formatter here.
_TEXT_DISPLAY_FORMATTERS = {
    "originalLoanDate": format_loan_date,
}


# A lender that is present but means nothing. "0" is what the NULL->0 coercion
# produced for tens of thousands of clients before PR #260 blanked it.
_LENDER_PLACEHOLDERS = {"0", "-1", "None", "N/A"}


def _restore_text_display_fields(calculated_data, financial_status, property_record=None):
    """Undo the NULL->0 coercion for text columns (EXSTNGIMPL-315).

    Only fields the templates render as words. Numeric fields keep the 0
    default, which the calculation engine depends on.

    When the bureau has no lender and a NAME-CONFIRMED public deed record does,
    the deed name is shown and flagged as such. The two are different facts --
    the bureau names the current servicer, the deed names who wrote the loan --
    so the flag is required, not cosmetic. Nothing here reaches a calculation:
    this runs after financialData is built, and lender feeds no arithmetic.
    """
    if not financial_status or not calculated_data:
        return
    financial_data = calculated_data.get("financialData")
    if not financial_data:
        return
    for out_key, column in _TEXT_DISPLAY_FIELDS:
        value = getattr(financial_status, column, None)
        if value is None:
            financial_data[out_key] = ""
            continue
        formatter = _TEXT_DISPLAY_FORMATTERS.get(out_key)
        financial_data[out_key] = formatter(value) if formatter else value

    if not property_record or not property_record.name_confirmed:
        return

    if property_record.loan_type:
        financial_data["deedLoanType"] = property_record.loan_type

    current = str(financial_data.get("lender") or "").strip()
    if current and current not in _LENDER_PLACEHOLDERS:
        return
    if property_record.lender_name:
        financial_data["lender"] = property_record.lender_name
        financial_data["lenderSource"] = "deed"


def _title_inputs(user_id, as_of=None):
    """What the engine reads from the client's title record, by name.

    title_heloc_line          the credit line the title records (HELOC split)
    title_junior_line         the open second liens recorded by `as_of` (the
                              credit file's date), of any kind: the gap split
    title_on_file             whether there is such a record at all (title first)
    title_improvement_value   the assessor's improvement value (insurance model)
    title_second_mortgage     a closed-end second the title records by `as_of`
                              (the credit file's date), priced from the deed
                              (title_second_mortgage.py)

    Only from a record a rep could rely on: a HIT with the client named on it
    (_property_record_for), pulled for the address on file now. A record for a
    previous address describes another house.
    """
    empty = {"title_heloc_line": None, "title_junior_line": None, "title_on_file": False,
             "title_improvement_value": None, "title_second_mortgage": None}
    if user_id is None:
        return empty
    record = _property_record_for(user_id)
    if record is None:
        return empty
    address = Users.objects.filter(pk=user_id).values_list("address", flat=True).first()
    if title_check._street_key(record.address_used) != title_check._street_key(address):
        return empty
    data = (record.payload or {}).get("data") if isinstance(record.payload, dict) else None
    improvement = ((data or {}).get("taxInfo") or {}).get("marketImprovementValue")
    try:
        improvement = float(improvement) if improvement not in (None, "") else None
    except (TypeError, ValueError):
        improvement = None
    return {
        "title_heloc_line": float(record.heloc_amount) if record.heloc_amount else None,
        "title_junior_line": title_junior_line(record.payload, as_of),
        # A title to check against: without one, a derived HELOC is shown as today.
        "title_on_file": True,
        "title_improvement_value": improvement if improvement and improvement > 0 else None,
        "title_second_mortgage": title_second_mortgage(record.payload, file_date=as_of),
    }


# EXSTNGIMPL-312. Outcomes whose payload describes the client's actual parcel.
#
# Deliberately WIDER than _property_record_for's HIT-only filter, and the
# difference is the point: NO_MORTGAGE means the vendor answered and the
# property carries no lien. A client who owns their home outright still pays
# property tax, and there are 97 such rows on file. Excluding them would hide
# a real county figure from the clients whose only monthly housing cost IS
# that tax bill.
#
# ERROR is excluded because a failed call is not an answer, and NOT_FOUND
# because there is no parcel to read a tax figure off.
TAXABLE_OUTCOMES = (
    PropertyRecord.Outcome.HIT,
    PropertyRecord.Outcome.NO_MORTGAGE,
)


def property_tax_panel(user_id):
    """The county property-tax block for a client's page, or an empty one.

    Gated on name_confirmed, the same gate that stops one household's deed
    data being written onto another household's profile. A tax figure is an
    attribute of a PARCEL, and an unconfirmed name means we are not sure the
    parcel is this client's -- so the honest answer is to show nothing rather
    than a confident number off a neighbour's or a prior owner's record.

    Returns a dict with ``available`` False rather than None, so the template
    asks one question and a missing gate cannot raise. AC: "when
    upcoming-increase data isn't available for a client, the section degrades
    gracefully (no broken/blank state)".
    """
    empty = {"available": False, "snapshot": None, "increase": None}

    confirmed = PropertyRecord.objects.filter(
        user_id=user_id,
        name_confirmed=True,
        outcome__in=TAXABLE_OUTCOMES,
    ).exists()
    if not confirmed:
        return empty

    # Narrow, and deliberate. Production migrations here are applied BY HAND,
    # so between a deploy and someone running migrate, property_tax_readings
    # does not exist -- and user_detail turns any exception into a full error
    # page. A missing tax row must not cost a client their whole profile.
    # django.db.Error only: a mistake in the calculation above should still
    # surface loudly rather than render as "no data".
    try:
        result = tax_for_client(user_id)
    except DatabaseError:
        logger.exception("property tax: readings unavailable for %s", user_id)
        return empty

    snapshot = result["snapshot"]
    return {
        "available": snapshot.available,
        "snapshot": snapshot,
        # RECORD, not FILE: this figure is the county's, not the credit
        # file's. The dot's COLOUR carries that; its label says only
        # "Sourced", because provenance.py's labels must not name the source
        # (EXSTNGIMPL-315 comment 17035).
        "provenance": provenance.RECORD,
        # None for every client today: an increase needs two readings in two
        # different tax years and we hold one. The template must render that
        # as "we do not know", never as "it did not go up".
        "increase": result["increase"],
    }


def insurance_increase_panel(calculated_data):
    """The estimated rise in this client's insurance since their closing.

    EXSTNGIMPL-358. Sits beside the verified county tax figure from 312, which
    is Salvador's condition for showing it at all (2026-10-23): "Wire it up
    next to 312's verified tax figure. What I didn't want was the estimate on
    the screen with nothing verified beside it."

    INFERRED, NOT VERIFIED, and the difference has to survive contact with a
    rep who may repeat the number to a client. We hold a real premium for 37
    of 229,089 rows, and no client has two, so there is nothing to measure.
    This is a state-and-coverage market trend applied to the premium we
    already show -- personalised by state and coverage band, never by the
    client's own policy. The template carries that sentence as a tooltip and
    puts "Estimated" in the label, per Salvador's answer to the ticket's
    question 3.

    THE PREMIUM TRENDED IS THE ONE ON SCREEN. The row above shows
    homeownersInsuranceUsed; carrying a different premium back would print an
    increase that does not reconcile with the figure beside it. The flat $125
    default is excluded -- it is a placeholder, not an estimate of this
    client's premium, and trending it would dress a constant up as a finding.

    Returns ``available`` False rather than None, so the template asks one
    question. AC: "degrades gracefully (no broken/blank state)".
    """
    empty = {"available": False, "increase": None, "basis_note": TREND_BASIS_NOTE}
    financial = (calculated_data or {}).get("financialData") or {}
    if not financial:
        return empty

    model = financial.get("homeownersInsuranceModel") or {}
    source = financial.get("homeownersInsuranceSource")

    # "file" and "modeled" are both estimates OF THIS CLIENT; "default" is not.
    if source not in ("file", "modeled"):
        return empty
    # The model supplies the state and the coverage band the trend is read
    # on. Without it there is no band, and no honest way to pick one.
    if not model:
        return empty

    closing = parse_stored_date(financial.get("originalLoanDate"))
    if closing is None:
        # 4.4% of rows carry no closing date. "Since last closing" has no
        # meaning without one, so the section is simply absent.
        return empty

    change = insurance_increase(
        state=model.get("state"),
        coverage=model.get("coverage"),
        closing_year=closing.year,
        premium_now=financial.get("homeownersInsuranceUsed"),
    )
    if change is None:
        # Closing before 2018, an unstable coverage band, or a state the NAIC
        # table does not carry. None, never zero -- "we cannot say" and "it
        # did not rise" are different claims.
        return empty
    return {"available": True, "increase": change, "basis_note": change.basis_note}


def _property_record_for(user_id):
    """The displayable deed record for a client, or None.

    Unconfirmed and non-hit records are excluded here so no caller has to
    remember the rule.
    """
    return PropertyRecord.objects.filter(
        user_id=user_id,
        outcome=PropertyRecord.Outcome.HIT,
        name_confirmed=True,
    ).first()


def _plain_number(value):
    """A positive Decimal as the plain text a rep would type, else None.

    normalize() drops the trailing zeros ("425000.00" -> "425000") and the
    'f' format keeps it out of exponent notation ("4.25E+5").
    """
    if value is None or value <= 0:
        return None
    return format(Decimal(value).normalize(), "f")


# A title record older than this does not fill the Edit page. Same window the
# fetcher waits before re-pulling a record (completeness/fetch.py): past it,
# the system itself treats the record as due for a refresh.
TITLE_FILL_MAX_AGE_DAYS = COOLDOWN_DAYS

# The deed columns that describe the first mortgage, as opposed to the
# property. Blanked when the payload does not pin down which loan it holds.
_TITLE_FILL_LOAN_COLUMNS = (
    "lender_name",
    "interest_rate",
    "loan_amount",
    "term_months",
    "document_date",
    "recording_date",
    "loan_type",
)

# Edit form input -> (financial_status column, financialData key that
# FieldProvenance and provenance.resolve() use).
TITLE_FILL_FIELDS = {
    "lender": ("lender", "lender"),
    "mortgage_current_rate": ("mortgage_current_rate", "mortgageCurrentRate"),
    "original_loan_amount": ("original_loan_amount", "originalLoanAmount"),
    "original_loan_date": ("original_loan_date", "originalLoanDate"),
    "mortgage_current_term_length": ("mortgage_term_length", "mortgageTermLength"),
    "home_market_value": ("home_market_value", "homeMarketValue"),
}

# Marks the FieldProvenance rows this feature writes, so a later hand edit
# removes only these and never an exception written for another reason.
TITLE_FILL_NOTE = "Filled from the title record on the Edit page"


def _title_prefill(columns):
    """Edit-page values a rep can pull in from deed columns.

    `columns` is extract_deed()'s output. Returns the values keyed by the
    Edit form's input names, holding only what the deed actually has, already
    in the format save_user_edit_view parses. The button copies them into
    blank fields only, and nothing is written until the rep presses Save.
    """
    lender = (columns.get("lender_name") or "").strip()
    if lender in _LENDER_PLACEHOLDERS:
        lender = ""

    # Deed rates carry eighths (6.375). Out-of-bounds values are dropped here
    # rather than handed to the rep, because the save would reject them.
    rate = columns.get("interest_rate")
    if rate is not None and not (RATE_MIN <= rate <= RATE_MAX):
        rate = None

    # document_date is when the loan was signed -- what original_loan_date
    # holds. recording_date is days later and must not stand in for it.
    loan_date = parse_deed_date(columns.get("document_date"))
    term = columns.get("term_months")

    values = {
        "lender": lender,
        "mortgage_current_rate": _plain_number(rate),
        "original_loan_amount": _plain_number(columns.get("loan_amount")),
        "original_loan_date": loan_date.strftime("%m/%d/%Y") if loan_date else None,
        "mortgage_current_term_length": str(term) if term and term > 0 else None,
        "home_market_value": _plain_number(columns.get("estimated_value")),
    }
    return {name: value for name, value in values.items() if value}


def _client_is_current_owner(data, user):
    """Is the client named as a current owner on the title? Fails closed.

    Positive proof, not the absence of a sale. client_has_sold() answers
    False whenever the record cannot answer (no owner block, no last sale),
    which is right for not hiding a live lead and wrong for writing a
    stranger's loan into a client's file. name_confirmed is not enough on
    its own either: it also accepts the last sale's buyers and the
    mortgage's grantee, either of which can name a client who has since sold.
    """
    owner_info = (data or {}).get("ownerInfo") or {}
    return any(
        person_is_named_in(user.first_name, user.last_name, owner_info.get(field))
        for field in ("owner1FullName", "owner2FullName")
    )


def _title_fill_for(user, now=None):
    """What the Edit page's "Fill blanks from title" button offers, or None.

    The fill half of _title_fill_status(); see there for the rules.
    """
    return _title_fill_status(user, now)[0]


def _title_owner_names(data):
    """The owner names on the title, joined for display, or ''."""
    owner_info = (data or {}).get("ownerInfo") or {}
    names = [
        str(owner_info.get(field)).strip()
        for field in ("owner1FullName", "owner2FullName")
        if owner_info.get(field) and str(owner_info.get(field)).strip()
    ]
    return "; ".join(names)


def _title_fill_status(user, now=None):
    """(fill, reason): what the button offers, or why it cannot offer anything.

    Exactly one of the two is set. The button is always shown; when `fill` is
    None it is disabled and `reason` tells the rep why. `fill` is None unless
    all of these hold:

    * a name-confirmed hit (_property_record_for),
    * pulled within TITLE_FILL_MAX_AGE_DAYS,
    * the client is a current owner on it (_client_is_current_owner), which
      also rules out a client who has sold.

    The loan fields additionally need pinned_first_mortgage(): exactly one
    entry marked as the first mortgage. Without it only the home value,
    which belongs to the property rather than a loan, is offered.

    Values are re-read from the stored payload with today's extraction rather
    than taken from the record's columns, which may have been written by an
    older version of it.
    """
    record, payload, data, reason = _title_fill_source(user, now)
    if record is None:
        return None, reason

    columns = extract_deed(payload)
    loan = pinned_first_mortgage(payload)
    if loan is None:
        columns.update(dict.fromkeys(_TITLE_FILL_LOAN_COLUMNS))

    values = _title_prefill(columns)
    if not values:
        return None, "The title record has no values for these fields."

    signed = parse_deed_date(columns.get("document_date"))
    return {
        "values": values,
        "fetched_on": record.fetched_at,
        "loan": (
            {
                "lender": values.get("lender"),
                "loan_type": columns.get("loan_type"),
                "signed": signed.strftime("%m/%d/%Y") if signed else None,
            }
            if loan is not None
            else None
        ),
    }, None


def _title_fill_source(user, now=None):
    """(record, payload, data, reason): the title record a fill may read, or why not.

    The guards shared by the Edit page's "Fill blanks from title" button and
    the create-time auto-fill (completeness/autofill.py), so the two can never
    disagree about which records are safe to copy from: a name-confirmed hit
    (re-checked with today's matcher), pulled within TITLE_FILL_MAX_AGE_DAYS,
    naming the client as a current owner. `reason` is set exactly when
    `record` is None.
    """
    any_record = None
    record = _property_record_for(user.user_id)
    if record is None:
        any_record = PropertyRecord.objects.filter(user_id=user.user_id).first()
        # name_confirmed is decided when the record is fetched. Re-check it
        # with today's matcher, so a record stored before the matcher learned
        # a name form (a compound surname written as one word) still fills.
        if (
            any_record is not None
            and any_record.outcome == PropertyRecord.Outcome.HIT
            and name_matches(any_record.payload, user.first_name, user.last_name)
        ):
            record = any_record
    if record is None:
        if any_record is None:
            return None, None, None, "No title record has been pulled for this client yet."
        if any_record.outcome == PropertyRecord.Outcome.NOT_FOUND:
            return None, None, None, "The title search found no record for this client's address."
        if any_record.outcome == PropertyRecord.Outcome.NO_MORTGAGE:
            return None, None, None, "The title record shows no mortgage on this property."
        if any_record.outcome == PropertyRecord.Outcome.ERROR:
            return None, None, None, "The title search for this client failed."
        return None, None, None, "The owner names on the title record don't match this client."

    now = now or timezone.now()
    if record.fetched_at < now - datetime.timedelta(days=TITLE_FILL_MAX_AGE_DAYS):
        return None, None, None, (
            f"The title record was pulled {timezone.localtime(record.fetched_at):%m/%d/%Y}, "
            f"more than {TITLE_FILL_MAX_AGE_DAYS} days ago."
        )

    payload = record.payload if isinstance(record.payload, dict) else None
    data = (payload or {}).get("data")
    if not _client_is_current_owner(data, user):
        owners = _title_owner_names(data)
        return None, None, None, (
            "This client isn't named as a current owner on the title"
            + (f" (title owners: {owners})." if owners else ".")
        )
    return record, payload, data, None


def _confirmed_title_fill(user, post_data):
    """The Edit inputs whose posted value is the title record's own value.

    The page posts `title_filled`, the inputs its button filled and the rep
    has not typed in since. That is only a claim from the browser, so each
    one is checked here against the record: compared after the save's own
    parsing, so a formatter's cosmetic change ("6.375" vs "6.3750") still
    counts and a real change does not.
    """
    claimed = {
        name.strip() for name in post_data.get("title_filled", "").split(",") if name.strip()
    }
    claimed &= set(TITLE_FILL_FIELDS)
    if not claimed:
        return set()

    fill = _title_fill_for(user)
    if fill is None:
        return set()

    confirmed = set()
    for name in claimed:
        title_value = fill["values"].get(name)
        if title_value is None:
            continue
        column = TITLE_FILL_FIELDS[name][0]
        posted = extract_financial_status_data({name: post_data.get(name, "")}).get(column)
        offered = extract_financial_status_data({name: title_value}).get(column)
        if posted is not None and posted == offered:
            confirmed.add(name)
    return confirmed


def _record_title_fill_provenance(user, financial_status, confirmed, before):
    """Write down which saved values came from the title record.

    A confirmed input gets a FieldProvenance row with source RECORD on this
    financial_status row. An input whose stored value changed this save
    without coming from the title loses any row this feature wrote: the
    value is now the rep's, not the deed's.
    """
    for name, (column, key) in TITLE_FILL_FIELDS.items():
        if name in confirmed:
            FieldProvenance.objects.update_or_create(
                user_id=user.user_id,
                field_key=key,
                defaults={
                    "financial_status_id": financial_status.pk,
                    "source": provenance.RECORD.key,
                    "note": TITLE_FILL_NOTE,
                    "recorded_at": timezone.now(),
                },
            )
        elif getattr(financial_status, column) != before.get(column):
            FieldProvenance.objects.filter(
                user_id=user.user_id, field_key=key, note=TITLE_FILL_NOTE
            ).delete()


# What the client page says when there is no usable record to check against.
_TITLE_CHECK_UNUSABLE = {
    PropertyRecord.Outcome.NOT_FOUND: "The title search found no record for this address.",
    PropertyRecord.Outcome.NO_MORTGAGE: None,  # a hit without liens: still checked
    PropertyRecord.Outcome.ERROR: "The last title search failed, so there is nothing to check against.",
}


def _title_check_for(user, financial_status):
    """Run the title-vs-file checks for the client page (sales_app/title_check.py)."""
    can_resolve, notice = True, ""
    try:
        with transaction.atomic():
            resolutions = list(TitleCheckResolution.objects.filter(user_id=user.user_id))
    except DatabaseError:
        # Deploys don't run migrate; until 0052 is applied the answers have
        # nowhere to go. Show the findings anyway, read-only.
        logger.exception("Title check: resolutions unavailable for user_id=%s", user.user_id)
        resolutions, can_resolve = [], False
        notice = (
            "Answers can't be saved yet: the title_check_resolutions table is missing "
            "(run migrate on this server). The findings below are read-only."
        )

    record = PropertyRecord.objects.filter(user_id=user.user_id).first()
    unusable = record is not None and _TITLE_CHECK_UNUSABLE.get(record.outcome)
    if record is None or unusable:
        return title_check.TitleCheck(
            status="unusable" if unusable else "no_record",
            summary=unusable or _no_title_record_reason(user),
            loan=title_check.loan_facts(user, financial_status, None),
            # Nothing to compare, but a birth date Data Validation filled
            # from Personal Records is still a change made to the file.
            applied=title_check.applied_title_values([], resolutions),
        )

    findings = title_check.run_checks(
        user,
        financial_status,
        record,
        level=getattr(financial_status, "level", None),
        prefi=_primary_prefi_property(user),
    )
    open_, resolved = title_check.split_resolved(findings, resolutions)
    return title_check.TitleCheck(
        status="checked",
        fetched_on=record.fetched_at,
        open=open_,
        resolved=resolved,
        applied=title_check.applied_title_values(findings, resolutions),
        can_resolve=can_resolve,
        notice=notice,
        loan=title_check.loan_facts(user, financial_status, record),
    )


def _primary_prefi_property(user):
    """The client's own home as Pre-Fi sent it: the title check's third source."""
    return PropertyEntry.objects.filter(
        user_id=user.user_id, is_primary=True, source=PropertyEntry.SOURCE_PREFI
    ).first()


def _no_title_record_reason(user):
    """Why a client has no title record, in words a rep (or an admin) can act on."""
    if not config("REAL_ESTATE_API_KEY", default=""):
        return (
            "No title record yet: the title search isn't set up on this server "
            "(REAL_ESTATE_API_KEY is not set)."
        )
    if not user.address:
        return "No title record yet: the client has no address on file to search."
    if remaining_for_live() <= 0:
        return "No title record yet: this month's title-search budget is used up."
    return "No title record has been pulled for this client yet."


def _title_check_safely(user, financial_status):
    """_title_check_for(), or an "unusable" check if it fails. It must never break the page.

    The likeliest failure is the resolutions table not existing yet (deploy
    does not run migrate). The savepoint keeps a failed query from poisoning
    the rest of the request's transaction.
    """
    try:
        with transaction.atomic():
            return _title_check_for(user, financial_status)
    except Exception as exc:
        logger.exception("Title check failed for user_id=%s", user.user_id)
        # A chip that says it couldn't run, not a page with no validation at
        # all: the silent None hid every failure from reps and admins alike.
        return title_check.TitleCheck(
            status="unusable",
            summary=f"Data validation couldn't run on this file ({type(exc).__name__}). It has been logged.",
        )


def _input_report_safely(context):
    """Data Validation's input checklist (input_requirements), or None on failure.

    Read-only, in a savepoint, and fail-open like _title_check_safely: a
    checklist that cannot be built must not take the client page with it.
    """
    user = context.get("user")
    try:
        with transaction.atomic():
            title_fill = _title_fill_for(user) if user is not None else None
            return input_requirements.build_report(
                user,
                context.get("financial_status"),
                context.get("calculated_data"),
                title_fill=title_fill,
                provenance_map=context.get("provenance"),
            )
    except Exception:
        logger.exception(
            "Input checklist failed for user_id=%s", getattr(user, "user_id", None)
        )
        return None


def _log_rep_fico(user, old, new, request, screen):
    """client_field_edits row for a FICO a rep typed. Never fails the save."""
    try:
        with transaction.atomic():
            ClientFieldEdit.objects.create(
                user_id=user.user_id,
                field_key=fico_sync.FICO_FIELD,
                old_value="" if old is None else str(old),
                new_value=str(new),
                screen=screen,
                edited_by=request.user.get_username()[:150],
            )
    except Exception:
        logger.exception("Could not log the FICO edit for user %s", user.user_id)


def _fico_source_safely(user, financial_status):
    """Where the profile's FICO came from (fico_sync.fico_source), or None."""
    try:
        with transaction.atomic():
            return fico_sync.fico_source(user, financial_status)
    except Exception:
        logger.exception("FICO source failed for user_id=%s", user.user_id)
        return None


@login_required
@require_POST
def resolve_title_check(request, user_id):
    """Record a rep's answer to one title-check finding, applying it if asked.

    The page posts the finding's key and fingerprint. The checks are re-run
    here and the answer is only accepted if that exact finding still exists:
    the browser's copy may be stale, and "use the title value" must write
    the value the server compared, never one the page sends.
    """
    user = get_object_or_404(Users, pk=user_id)
    financial_status = latest_financial_status(user)
    check = _title_check_for(user, financial_status)

    key = request.POST.get("check_key", "")
    fingerprint = request.POST.get("fingerprint", "")
    action = request.POST.get("action", "")
    note = request.POST.get("note", "").strip()
    choice = request.POST.get("choice", "").strip()

    finding = next(
        (f for f in check.open if f.key == key and f.fingerprint == fingerprint), None
    )
    if finding is None:
        return JsonResponse(
            {"success": False, "message": "This check has changed since the page loaded. Reload and try again."},
            status=409,
        )
    if action not in finding.actions:
        return JsonResponse({"success": False, "message": "That option isn't available for this check."}, status=400)
    # The note is the reason for KEEPING what the file says; taking the
    # title's value is its own answer.
    if finding.note_required and action == title_check.ACKNOWLEDGE and not note:
        return JsonResponse({"success": False, "message": "Add a note saying why this is OK."}, status=400)
    title_value = (
        finding.prefi_display if action == title_check.USE_PREFI else finding.title_display
    )
    if action == title_check.USE_TITLE and finding.options:
        # The rep's pick, but only one the server offered for this finding.
        choice = choice or finding.title_input
        title_value = finding.option_label(choice)
        if title_value is None:
            return JsonResponse({"success": False, "message": "That type isn't one the title supports."}, status=400)

    # Household-dominant (2026-10-21): "use the title value" may write a
    # shared field, and the answer itself holds for the shared property --
    # both reach the household partner below. House figures go through
    # household_property, everything else through household_sync.
    household_before = household_sync.shared_snapshot(user.user_id)
    property_before = household_property.snapshot(financial_status)
    with transaction.atomic():
        if action in (title_check.USE_TITLE, title_check.USE_PREFI):
            if financial_status is None:
                return JsonResponse({"success": False, "message": "This client has no financial record to update."}, status=400)
            if not _write_title_value(
                user, financial_status, finding, choice, use_prefi=action == title_check.USE_PREFI
            ):
                return JsonResponse({"success": False, "message": "The title value couldn't be read."}, status=400)
            _copy_property_to_partner(
                user,
                household_property.changes_between(
                    property_before,
                    household_property.snapshot(
                        FinancialStatus.objects.get(pk=financial_status.pk)
                    ),
                ),
                edited_by=request.user.username,
                screen="title_check",
            )

        TitleCheckResolution.objects.create(
            user_id=user.user_id,
            financial_status_id=getattr(financial_status, "pk", None),
            check_key=finding.key,
            fingerprint=finding.fingerprint,
            action=action,
            title_value=title_value,
            file_value=finding.file_display,
            note=note,
            resolved_by=request.user.username,
        )
        household_sync.sync_after_save(
            user.user_id,
            household_before,
            request.user.username,
            "title_check",
            extra_fields=(household_sync.SIDECAR_TITLE_CHECK,),
        )
    return JsonResponse({"success": True})


def _write_title_value(user, financial_status, finding, choice=None, use_prefi=False):
    """Write a finding's title value to the file. False when it can't be read.

    Shared by a rep's "Use title" and Data Validation's automatic writes, so
    both go through the Edit form's parsing and record title provenance.
    `use_prefi` writes the finding's Pre-Fi value instead, which is not the
    title's: it records no title provenance (and drops any it replaces).
    """
    if use_prefi:
        inputs = {finding.input_name: finding.prefi_input}
        changes = extract_financial_status_data(inputs)
        if not finding.prefi_input or not changes:
            return False
        before = {column: getattr(financial_status, column) for column, _ in TITLE_FILL_FIELDS.values()}
        for column, value in changes.items():
            setattr(financial_status, column, value)
        financial_status.save(update_fields=list(changes))
        _record_title_fill_provenance(user, financial_status, set(), before)
        return True
    if finding.input_name == title_check.TYPE_INPUT:
        # The file type, as the Edit page's Type picker writes it. The
        # post_save signal refreshes the cached savings on the new product.
        financial_status.level = posted_type_to_level(choice or finding.title_input)
        financial_status.save(update_fields=["level"])
        return True
    # Every input the finding covers: a new loan writes its amount and date.
    inputs = finding.title_inputs
    changes = extract_financial_status_data(inputs)
    if not changes:
        return False
    before = {column: getattr(financial_status, column) for column, _ in TITLE_FILL_FIELDS.values()}
    for column, value in changes.items():
        setattr(financial_status, column, value)
    financial_status.save(update_fields=list(changes))
    filled = set(inputs) & set(TITLE_FILL_FIELDS)
    if filled:
        _record_title_fill_provenance(user, financial_status, filled, before)
    return True


# Who an automatic write is recorded against (TitleCheckResolution.resolved_by,
# ClientFieldEdit.edited_by).
AUTO_VALIDATION_ACTOR = "Data Validation (auto)"

# A Personal Records lookup that found no usable age is not repeated for this
# long; one that failed (timeout, server error) is retried sooner.
AGE_LOOKUP_MISS_DAYS = 30
AGE_LOOKUP_ERROR_HOURS = 24


def _auto_validate(user):
    """Data Validation's automatic writes on opening the client page.

    1. Title values that match the file at AUTO_APPLY_MATCH or closer are
       written (title_check.to_auto_apply), each recorded as a resolution.
    2. A blank birth date is filled from the age on Personal Records.

    Never raises, and each step has its own savepoint: neither may take the
    page down or undo the other.
    """
    for step in (_auto_apply_title_matches, _fill_birth_date_from_personal_records):
        try:
            with transaction.atomic():
                step(user)
        except Exception:
            logger.exception("Data Validation: %s failed for user_id=%s", step.__name__, user.user_id)


def _auto_apply_title_matches(user):
    """Write every title value close enough to the file's (title_check bands)."""
    record = PropertyRecord.objects.filter(user_id=user.user_id).first()
    if record is None or _TITLE_CHECK_UNUSABLE.get(record.outcome):
        return
    financial_status = latest_financial_status(user)
    if financial_status is None:
        return
    findings = title_check.run_checks(
        user, financial_status, record, level=financial_status.level, prefi=_primary_prefi_property(user)
    )
    resolutions = list(TitleCheckResolution.objects.filter(user_id=user.user_id))
    for finding in title_check.to_auto_apply(findings, resolutions):
        if not _write_title_value(user, financial_status, finding):
            continue
        TitleCheckResolution.objects.create(
            user_id=user.user_id,
            financial_status_id=financial_status.pk,
            check_key=finding.key,
            fingerprint=finding.fingerprint,
            action=title_check.AUTO_APPLIED,
            title_value=finding.title_display,
            file_value=finding.file_display,
            note=f"{finding.match_display} with the title",
            resolved_by=AUTO_VALIDATION_ACTOR,
        )


def _fill_birth_date_from_personal_records(user):
    """Set a blank birth date from the age Personal Records reports.

    One lookup per client: a miss is remembered for AGE_LOOKUP_MISS_DAYS, a
    failure for AGE_LOOKUP_ERROR_HOURS, and a hit fills the blank so there is
    nothing to look up next time. One attempt with a short timeout, because a
    rep is waiting on the page.
    """
    if user.birth_date or not config("ENRICH_API_URL", default=""):
        return
    cache_key = f"personal_records_age:{user.user_id}"
    if cache.get(cache_key):
        return
    raw = fetch_enriched_data_api(user, max_retries=1, timeout=(3, 5))
    if not raw or raw.get("isError"):
        cache.set(cache_key, "error", timeout=AGE_LOOKUP_ERROR_HOURS * 3600)
        return
    age = personal_records_age.age_from_person(raw.get("person"), user.first_name, user.last_name)
    if age is None:
        cache.set(cache_key, "miss", timeout=AGE_LOOKUP_MISS_DAYS * 86400)
        return
    birth_date = personal_records_age.birth_date_for_age(age)
    Users.objects.filter(pk=user.pk).update(birth_date=birth_date)
    user.birth_date = birth_date
    shown = personal_records_age.display(birth_date)
    ClientFieldEdit.objects.create(
        user_id=user.user_id,
        field_key="birth_date",
        old_value="",
        new_value=shown,
        note=f"Age {age} on Personal Records",
        screen="data_validation",
        edited_by=AUTO_VALIDATION_ACTOR,
    )
    # Listed with Data Validation's other changes on the client page.
    TitleCheckResolution.objects.create(
        user_id=user.user_id,
        check_key="birth_date",
        fingerprint="",
        action=title_check.AUTO_APPLIED,
        title_value=f"{shown} (age {age})",
        file_value="blank",
        note=f"Age {age} on Personal Records",
        resolved_by=AUTO_VALIDATION_ACTOR,
    )


def _user_positional_data(user):
    """Build the user half of the positional list fed to UserFinancialStatus.

    Callers MUST load ``user`` via ``prefetch_related("financialstatus_set")``.
    Without it the list is one entry short and every financial_status field read
    by services.py comes back shifted by one -- silently wrong where the types
    happen to line up, and a crash where they do not.

    Raises:
        ValueError: if the positional contract is violated.
    """
    # The exclusion list is what lets a Users field be added at all. Every name
    # here is a real column that is deliberately kept OUT of the positional
    # list, because appending to `user.__dict__` shifts every financial_status
    # index services.py reads -- silently wrong wherever the types happen to
    # line up. `do_not_call` joins cognito_sub/cognito_username for that
    # reason: it is a display flag the savings engine has no use for.
    # Anything added here must also be absent from UserFinancialStatus's index
    # map. See test_positional_contract.py.
    user_data = [
        float(value) if isinstance(value, Decimal) else value
        for key, value in user.__dict__.items()
        if key
        not in ("_state", "cognito_sub", "cognito_username", "do_not_call")
    ]

    if len(user_data) != _EXPECTED_USER_POSITIONAL_LEN:
        if "_prefetched_objects_cache" not in user.__dict__:
            raise ValueError(
                "Users object was not loaded with "
                'prefetch_related("financialstatus_set"); the positional data '
                "list would be short by one and every financial_status field "
                "would be read shifted. Fix the caller's queryset. "
                "(got %d user entries, expected %d)"
                % (len(user_data), _EXPECTED_USER_POSITIONAL_LEN)
            )
        raise ValueError(
            "Users model field count changed, which moves every positional "
            "index services.py depends on. Update UserFinancialStatus's index "
            "map (or finish the move to name-based access) before adding or "
            "removing a Users field. (got %d user entries, expected %d)"
            % (len(user_data), _EXPECTED_USER_POSITIONAL_LEN)
        )

    return user_data


# ---------------------------------------------------------------------------
# One result for every surface (Salvador, 2026-10-21):
#
#   "THE TICKED DEBTS ARE DEBTS TO BE PAID OFF, THE UNTICKED IS LEFT OVER DEBT
#    TO BE INCLUDED IN THE DTI."
#
# financial_status stores only the TICKED soft-pull totals, so the engine runs
# twice when the rep left accounts unticked:
#
#   ticked run    the GoodLoan plan: the loan, the new payment, the saving.
#   all-debts run ticked + unticked (get_soft_pull_unchecked_totals added on
#                 top): what the client owes and pays TODAY.
#
# get_user_financial_data merges them: CURRENT_STATE_CALCULATED_KEYS and
# financialData from the all-debts run, everything else from the ticked run,
# plus the unticked accounts as an explicit leftover line. Every surface --
# client page, book, short book, PDF preview, letters, one-pagers, rebuttals,
# envelopes, emails, mailers, the client list -- reads this one result, so
# none can print a different current payment, new payment, leftover or saving.
#
# Until this change only the book (EXSTNGIMPL-396) read the merge; the other
# surfaces read the ticked run alone and showed the unticked debt nowhere.
# The saving does not move: the unticked payments are in the current total
# and in the new total alike, so they cancel.
# ---------------------------------------------------------------------------

# calculatedData keys that describe the client's CURRENT state (all debts,
# ticked + unticked). Everything else describes the GoodLoan plan and comes
# from the ticked run.
CURRENT_STATE_CALCULATED_KEYS = frozenset(
    [
        "totalMonthlyPayment",
        "totalCurrentBalance",
        "remainingTermCurrentMortgage",
        "nonMortgageBalance",
        "currentBlendedRate",
        "monthlyHomeEquityCurrently",
        "ageWhenCurrentDebtPaid",
        "totalAvailableEquity",
        "openAccountsCount",
        "inflationRateForHousing",
        "inflationRateForAuto",
        "inflationRateForFood",
        "inflationRateForEnergy",
    ]
)
# The book's name for the same set (EXSTNGIMPL-396).
BOOK_CURRENT_STATE_CALCULATED_KEYS = CURRENT_STATE_CALCULATED_KEYS

# The unticked accounts: their payment is in the current total AND the new
# total (they are still paid after closing), their balance is still owed.
UNTICKED_DEBT_PAYMENT = "untickedDebtPayment"
UNTICKED_DEBT_BALANCE = "untickedDebtBalance"
# Everything still paid / owed outside the new loan: the debt the loan was
# too small to absorb (leftoverPayment / leftoverBalance) plus the unticked
# accounts.
TOTAL_LEFTOVER_PAYMENT = "totalLeftoverPayment"
TOTAL_LEFTOVER_BALANCE = "totalLeftoverBalance"
# What the client pays monthly after closing: the new loan's payment plus
# every leftover payment above. totalMonthlyPayment - this = paymentReduction.
NEW_TOTAL_MONTHLY_PAYMENT = "newTotalMonthlyPayment"
# The ticked non-mortgage debt: balance for copy that says "you are paying off
# $X", payment for the IRRRL sheet's other-debts row. nonMortgageBalance and
# totalNonMortgagePayment are the all-debts figures. (The email's "$Y a month"
# is the engine's planPayoffPayment, which also counts ticked junior liens.)
PLAN_NON_MORTGAGE_BALANCE = "planNonMortgageBalance"
PLAN_NON_MORTGAGE_PAYMENT = "planNonMortgagePayment"


def _has_unticked(totals):
    """True when any unticked-accounts total is non-zero."""
    for value in (totals or {}).values():
        try:
            if value and Decimal(str(value)) != 0:
                return True
        except (InvalidOperation, ValueError, TypeError):
            continue
    return False


# ---------------------------------------------------------------------------
# Other-property liens (Salvador, 2026-10-26)
#
# A refinance of the subject home does not pay off the mortgages on the
# client's other properties; on DSCR it pays off those and not the home's.
# lien_property.place() says which property each mortgage-type trade is on.
# A lien the plan leaves out is treated exactly like an unticked row: out of
# the ticked run (payoff, new loan, CLTV), in the all-debts run, so it is
# leftover debt with its payment in the DTI. A row the rep typed in
# (source "manual") or chose to pay off anyway (force_payoff, the soft-pull
# page's "Pay off this one too") is never moved, and an authorized-user trade
# is left as it is.
# ---------------------------------------------------------------------------
LIEN_CATEGORIES = ("mortgage", "second_mortgage", "heloc")
OTHER_PROPERTY_LIEN_BALANCE = "otherPropertyLienBalance"
OTHER_PROPERTY_LIEN_PAYMENT = "otherPropertyLienPayment"
UNVERIFIED_PROPERTY_LIENS = "unverifiedPropertyLiens"
TITLE_MAY_BE_STALE_LIENS = "titleMayBeStaleLiens"
# The financial_status columns an unticked lien row leaves out of the saved
# totals (calculate_soft_pull_totals); highest balance/payment are re-taken.
_LIEN_SUM_FIELDS = (
    "all_balances",
    "monthly_payment",
    "current_balances",
    "non_mortgage_heloc_balances",
    "mortgage_overall_balance",
    "mortgage_monthly_payment",
    "second_mortgage_balance",
    "second_mortgage_monthly_payment",
)


def _as_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    return value if isinstance(value, datetime.date) else None


def _lien_rows(financial_status, **filters):
    """This file's soft-pull rows, scoped the way the saved totals are."""
    fin_id = getattr(financial_status, "financial_status_id", None)
    qs = SoftPullEntry.objects.filter(
        user_id=getattr(financial_status, "user_id", None), **filters
    )
    return qs.filter(user_fin_id__isnull=True) if fin_id is None else qs.filter(user_fin_id=fin_id)


def _lien_rule_applies(row):
    """Whether the property rule may place this soft-pull row at all."""
    return (
        not is_business_debt(row)
        and bool(row.balance_amount or row.payment_amount)
        # Authorized-user trades are out of this rule and keep today's
        # treatment (Salvador, 2026-10-26).
        and (row.account_responsibility or "").upper() != "A"
    )


def place_lien_rows(financial_status, rows):
    """[(row, Placement, left_out)] for these mortgage-type rows of this file.

    left_out: the plan does not pay the row off -- an other-property lien, or
    on DSCR a lien on the home. Never for a row the rep typed in (source
    "manual") or one the rep chose to pay off anyway (force_payoff).
    """
    rows = list(rows)
    if not rows:
        return []
    user_id = getattr(financial_status, "user_id", None)
    title_liens, title_balance = lien_property.subject_title(user_id)
    others = lien_property.other_properties(user_id)
    credit_date = _as_date(getattr(financial_status, "data_as_of", None)) or _as_date(
        getattr(financial_status, "created_at", None)
    )
    dscr_file = is_dscr_level(getattr(financial_status, "level", None))
    out = []
    for row in rows:
        placed = lien_property.place(
            row.lender,
            row.balance_amount,
            title_liens=title_liens,
            title_balance=title_balance,
            credit_date=credit_date,
            other_properties=others,
        )
        if row.source == "manual" or getattr(row, "force_payoff", False):
            left_out = False
        elif dscr_file:
            # The DSCR loan is on the other property: only a lien positively
            # on the home stays. Everything else keeps today's payoff.
            left_out = placed.branch == lien_property.BRANCH_TITLE
        else:
            left_out = placed.on == lien_property.OTHER
        out.append((row, placed, left_out))
    return out


def other_property_liens(financial_status):
    """(moved, placements) for this file under the property rule.

    placements: [(row, Placement)] for every ticked mortgage-type debt -- the
    soft-pull rows, or one stand-in per bureau aggregate (mortgage, second
    mortgage) for a category with no rows. moved: the rows the plan leaves out.
    """
    if not getattr(settings, "OTHER_PROPERTY_LIEN_RULE", True):
        return [], []
    rows = list(_lien_rows(financial_status, category__in=LIEN_CATEGORIES))
    present = {row.category for row in rows}
    candidates = [row for row in rows if row.flag_for_including and _lien_rule_applies(row)]
    for category, bal_field, pay_field in (
        ("mortgage", "mortgage_overall_balance", "mortgage_monthly_payment"),
        ("second_mortgage", "second_mortgage_balance", "second_mortgage_monthly_payment"),
    ):
        balance = getattr(financial_status, bal_field, None) or 0
        payment = getattr(financial_status, pay_field, None) or 0
        if category not in present and (balance or payment):
            candidates.append(
                SimpleNamespace(
                    id=None, category=category, lender=None, source="bureau",
                    balance_amount=balance, payment_amount=payment,
                    flag_for_including=True, ownership="personal",
                    account_responsibility=None, force_payoff=False,
                )
            )
    placed = place_lien_rows(financial_status, candidates)
    moved = [row for row, _, left_out in placed if left_out]
    return moved, [(row, placement) for row, placement, _ in placed]


def annotate_lien_rows(entries, financial_status):
    """Mark the soft-pull page's rows the property rule leaves out.

    Sets entry.left_out_other_property (a ticked row the plan does not pay
    off: shown unticked, "other property: not paid off", with the "Pay off
    this one too" button) and entry.lien_placement (the Placement, for the
    title-may-be-stale note). Same rule and inputs as the engine.
    """
    for entry in entries:
        entry.left_out_other_property = False
        entry.lien_placement = None
    if financial_status is None or not getattr(settings, "OTHER_PROPERTY_LIEN_RULE", True):
        return
    rows = [
        entry
        for entry in entries
        if entry.category in LIEN_CATEGORIES and not entry.omitted and _lien_rule_applies(entry)
    ]
    for row, placed, left_out in place_lien_rows(financial_status, rows):
        row.left_out_other_property = left_out and row.flag_for_including
        row.lien_placement = placed


def _plan_file(financial_status, moved):
    """An unsaved copy of the file with the `moved` liens unticked.

    The totals a soft-pull save would have written had the rep unticked them.
    Only existing columns are set: the engine reads __dict__ positionally.
    """
    plan = copy.copy(financial_status)
    out = calculate_soft_pull_totals(moved)
    for field in _LIEN_SUM_FIELDS:
        value = getattr(plan, field, None)
        if value is None or not out[field]:
            continue
        setattr(
            plan, field,
            max(Decimal(str(value)) - Decimal(str(out[field])), Decimal("0")),
        )
    if any(row.category == "mortgage" for row in moved):
        kept = [
            row
            for row in _lien_rows(plan, category="mortgage", flag_for_including=True)
            .exclude(id__in=[row.id for row in moved if row.id])
            if not is_business_debt(row)
        ]
        plan.mortgage_highest_balance = max((row.balance_amount or 0 for row in kept), default=0)
        plan.mortgage_highest_payment = max((row.payment_amount or 0 for row in kept), default=0)
    return plan


def _engine_calculated_data(
    user,
    financial_status,
    *,
    unticked_totals=None,
    base_rate_override=_LOOK_UP,
    metrics_list=None,
):
    """One engine run over this financial_status, as UserFinancialStatus.to_dict().

    unticked_totals, when given, are ADDED to the matching financial_status
    columns first: that is the all-debts run. Without them it is the ticked
    run, which also leaves out the liens the property rule moves
    (other_property_liens). metrics_list is the caller's prefetched
    FinancialMetrics rows (get_user_financial_data_from_objects).
    Raw: no rate formatting, no display fields.
    """
    moved, placements = (
        other_property_liens(financial_status) if unticked_totals is None else ([], [])
    )
    if moved:
        financial_status = _plan_file(financial_status, moved)
    values = dict(financial_status.__dict__)
    for key, add_val in (unticked_totals or {}).items():
        if key not in values:
            continue
        val = values[key]
        if val is None:
            val = Decimal("0")
        elif not isinstance(val, Decimal):
            try:
                val = Decimal(str(val))
            except (InvalidOperation, ValueError, TypeError):
                continue
        values[key] = val + add_val

    user_data = _user_positional_data(user)
    financial_status_data = [
        float(values[key]) if isinstance(values[key], Decimal) else values[key]
        for key in financial_status.__dict__
        if key not in ("_state", "campaign")
    ]
    combined_data_list = user_data[:] + financial_status_data[1:]
    combined_data_list = [
        value if value is not None else 0 for value in combined_data_list
    ]

    user_financial_status = UserFinancialStatus(
        combined_data_list,
        **_user_financial_status_named_fields(financial_status, base_rate_override),
        heloc_exclude_ids=frozenset(
            row.id for row in moved if row.category == "heloc" and row.id
        ),
    )

    if metrics_list is not None:
        fm_rows = [
            (m.metrics_id, m.open_accounts_count, m.credit_card_utilization, m.debt_to_income,
             m.public_records_collections, m.refinance_count)
            for m in sorted(metrics_list, key=lambda x: x.metrics_id)
        ]

        user_financial_status.financial_metrics_rows = [
            {"metricsId": mid, "openAccountsCount": open_accts}
            for (mid, open_accts, cc_util, dti, pub_rec, refi) in fm_rows
        ]
        user_financial_status.open_accounts_counts = [
            open_accts for (_, open_accts, _, _, _, _) in fm_rows
        ]
        user_financial_status.financial_metrics_dupes = len(fm_rows) > 1
        user_financial_status.open_accounts_count = next(
            (row[1] for row in reversed(fm_rows) if row[1] is not None),
            None,
        )
        user_financial_status.credit_card_utilization = next(
            (row[2] for row in reversed(fm_rows) if row[2] is not None),
            None,
        )
        user_financial_status.debt_to_income = next(
            (row[3] for row in reversed(fm_rows) if row[3] is not None),
            None,
        )
        user_financial_status.public_records_collections = next(
            (row[4] for row in reversed(fm_rows) if row[4] is not None),
            None,
        )
        user_financial_status.refinance_count = next(
            (row[5] for row in reversed(fm_rows) if row[5] is not None),
            None,
        )

    result = user_financial_status.to_dict()
    if placements:
        calc = result["calculatedData"]
        calc[OTHER_PROPERTY_LIEN_BALANCE] = sum(float(r.balance_amount or 0) for r in moved)
        calc[OTHER_PROPERTY_LIEN_PAYMENT] = sum(float(r.payment_amount or 0) for r in moved)
        calc[UNVERIFIED_PROPERTY_LIENS] = sum(
            1 for _, placed in placements if placed.unverified_property
        )
        calc[TITLE_MAY_BE_STALE_LIENS] = sum(
            1 for _, placed in placements if placed.title_may_be_stale
        )
    return result


def _ticked_financial_result(user_id):
    """Load the client and run the engine over the ticked debts only.

    The engine runs on household_sync.calculation_inputs: the household's
    values while the client is in an active household with a
    household_profiles row, else the client's own rows, unchanged. "user" and
    "financial_status" are always the client's own, unmodified rows; the
    engine's inputs come back under "calc_inputs" for the all-debts run.

    The NEWEST row by created_at, not `.first()`. FinancialStatus declares
    no Meta ordering, so `.first()` on the unordered related set fell back
    to pk ASC and rendered the client's OLDEST record -- while the dashboard
    ranked by -created_at, so the same client's savings figure and profile
    page were built from different rows. latest_financial_status() reads the
    prefetched set in Python, so the prefetch cache the positional contract
    depends on stays intact.
    """
    user = get_object_or_404(
        Users.objects.prefetch_related("financialstatus_set"), pk=user_id
    )
    financial_status = latest_financial_status(user)
    if not financial_status:
        return {
            "user": user,
            "financial_status": None,
            "calculated_data": None,
            "error": "No financial data available for this user.",
        }
    calc_user, calc_financial_status = household_sync.calculation_inputs(
        user, financial_status
    )
    return {
        "user": user,
        "financial_status": financial_status,
        "calculated_data": _engine_calculated_data(calc_user, calc_financial_status),
        "calc_inputs": (calc_user, calc_financial_status),
    }


def _build_full_financial_result(
    user_id,
    included_result,
    *,
    unticked_totals=None,
    base_rate_override=_LOOK_UP,
    metrics_list=None,
):
    """The all-debts engine run (ticked + unticked), or None.

    None when the client has no unticked account and the ticked run left no
    other-property lien out: the all-debts run would equal the ticked run, so
    it is not run. unticked_totals may be passed in
    (the client list batches them); otherwise they are read here.
    """
    if (
        included_result.get("calculated_data") is None
        or included_result.get("financial_status") is None
    ):
        return None
    financial_status = included_result["financial_status"]
    if unticked_totals is None:
        unticked_totals = get_soft_pull_unchecked_totals(
            user_id, getattr(financial_status, "financial_status_id", None)
        )
    calc = included_result["calculated_data"].get("calculatedData") or {}
    lien_moved = calc.get(OTHER_PROPERTY_LIEN_BALANCE) or calc.get(OTHER_PROPERTY_LIEN_PAYMENT)
    if not _has_unticked(unticked_totals) and not lien_moved:
        return None
    return _engine_calculated_data(
        included_result["user"],
        financial_status,
        unticked_totals=unticked_totals,
        base_rate_override=base_rate_override,
        metrics_list=metrics_list,
    )


def _float_or_zero(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _book_excluded_debt(included_calc, full_calc):
    """Payments and balances of the accounts left unticked.

    The difference between the ticked-plus-unticked and the ticked-only runs of
    the same engine. Floored at 0: a negative would mean the full run lost a
    debt, which is not something to print. Returned under the neutral keys and
    the book's original ones (ssp_figures reads either).
    """
    from .ssp_figures import BOOK_EXCLUDED_DEBT_BALANCE, BOOK_EXCLUDED_DEBT_PAYMENT

    def gap(key):
        return max(
            _float_or_zero(full_calc.get(key)) - _float_or_zero(included_calc.get(key)),
            0.0,
        )

    payment = gap("totalMonthlyPayment")
    balance = gap("totalCurrentBalance")
    return {
        UNTICKED_DEBT_PAYMENT: payment,
        UNTICKED_DEBT_BALANCE: balance,
        BOOK_EXCLUDED_DEBT_PAYMENT: payment,
        BOOK_EXCLUDED_DEBT_BALANCE: balance,
    }


def _merge_current_state(included, full):
    """The canonical calculated_data: plan from `included`, today from `full`.

    included  the ticked run's to_dict().
    full      the all-debts run's to_dict(), or None when nothing is unticked.

    Adds the leftover and new-total keys and recomputes the DTI pair over all
    debts. With nothing unticked every figure the ticked run produced is
    returned unchanged.
    """
    has_unticked_run = full is not None
    full = full or included
    incl_calc = included["calculatedData"]
    full_calc = full["calculatedData"]
    calc = dict(incl_calc)

    # Read the ticked figures before the overwrite below.
    calc[PLAN_NON_MORTGAGE_BALANCE] = incl_calc.get("nonMortgageBalance")
    calc[PLAN_NON_MORTGAGE_PAYMENT] = incl_calc.get("totalNonMortgagePayment")
    unticked = _book_excluded_debt(incl_calc, full_calc)
    calc.update(unticked)

    for key in CURRENT_STATE_CALCULATED_KEYS:
        if key in full_calc:
            calc[key] = full_calc[key]

    unticked_payment = unticked[UNTICKED_DEBT_PAYMENT]
    unticked_balance = unticked[UNTICKED_DEBT_BALANCE]
    if has_unticked_run:
        # Today's totals as the ticked figures plus the unticked line, so the
        # printed terms always add up. Equal to the all-debts run's own totals
        # whenever those came out higher, the normal case. The engine
        # re-derives some payments from balances, and the soft-pull backtest
        # (revolving debt unticked) found 7 of 1,444 files where the all-debts
        # total came out LOWER; taken as-is, current - new would no longer have
        # equalled paymentReduction.
        calc["totalMonthlyPayment"] = (
            _float_or_zero(incl_calc.get("totalMonthlyPayment")) + unticked_payment
        )
        calc["totalCurrentBalance"] = (
            _float_or_zero(incl_calc.get("totalCurrentBalance")) + unticked_balance
        )
        # Today's non-mortgage payment, built the same way. The engine puts
        # unticked mortgage, second-mortgage and HELOC rows on the mortgage
        # side, so this gap is the unticked NON-mortgage payments only.
        ticked_non_mortgage = _float_or_zero(incl_calc.get("totalNonMortgagePayment"))
        calc["totalNonMortgagePayment"] = ticked_non_mortgage + max(
            _float_or_zero(full_calc.get("totalNonMortgagePayment"))
            - ticked_non_mortgage,
            0.0,
        )
        # Income backed out of the bureau DTI, whose debts are ALL the
        # client's debts (services.estimated_annual_income).
        calc["estimatedAnnualSalary"] = estimated_annual_income(
            incl_calc.get("debtToIncome"), calc["totalMonthlyPayment"]
        )
    calc[TOTAL_LEFTOVER_PAYMENT] = (
        max(_float_or_zero(incl_calc.get("leftoverPayment")), 0.0) + unticked_payment
    )
    calc[TOTAL_LEFTOVER_BALANCE] = (
        max(_float_or_zero(incl_calc.get("leftoverBalance")), 0.0) + unticked_balance
    )
    new_total = incl_calc.get("newTotalPaymentGoodLoan")
    calc[NEW_TOTAL_MONTHLY_PAYMENT] = (
        None if new_total is None else _float_or_zero(new_total) + unticked_payment
    )

    # DTI over all debts: income from the all-debts total above, and every
    # payment still made after closing. Unavailable quote ->
    # newTotalMonthlyPayment is None -> so is the new DTI.
    calc["goodloanDebtToIncome"] = new_debt_to_income(
        calc.get("estimatedAnnualSalary"), calc[NEW_TOTAL_MONTHLY_PAYMENT]
    )

    return {
        "userData": included["userData"],
        "financialData": full["financialData"],
        "calculatedData": calc,
    }


def _finish_financial_result(
    calculated_data, user, financial_status, *, format_rates=True
):
    """Display touches every surface's result gets, after the merge."""
    calc = calculated_data["calculatedData"]
    # The figures every surface used to compute for itself, raw (figures.py).
    calc.update(
        figures.engine_figures(calc, calculated_data.get("financialData") or {})
    )
    if format_rates and "effectiveRateWithGoodLoan" in calc:
        _eff_rate = calc["effectiveRateWithGoodLoan"]
        if not isinstance(_eff_rate, str):
            # 3 decimals, half up, as the display layer prints it.
            calc["effectiveRateWithGoodLoan"] = figures.effective_rate_label(
                _eff_rate
            )

    # Inject campaign from financial_status (excluded from UserFinancialStatus positional list)
    if "financialData" in calculated_data and financial_status:
        calculated_data["financialData"]["campaign"] = getattr(
            financial_status, "campaign", None
        )

    _restore_text_display_fields(
        calculated_data, financial_status, _property_record_for(user.user_id)
    )

    merge_disability_into_calculated_data(calculated_data, financial_status)
    # Every printed figure, rounded once: templates read calculated_data.display.
    calculated_data["display"] = figures.build_display(calculated_data)
    return calculated_data


def get_user_financial_data(user_id, format_rates=True):
    """THE client result every surface renders. See the block comment above.

    format_rates=False leaves effectiveRateWithGoodLoan the engine's fraction
    instead of the page's "5.62%".

    While the client is in an active household with a household_profiles
    row, both engine runs use the HOUSEHOLD's values
    (household_sync.calculation_inputs) and the household's merged unticked
    rows, so the portal matches the client Dashboard. The returned ``user``
    and ``financial_status`` are always the client's own, unmodified rows --
    callers display and save those. A client in no household gets exactly
    what this returned before.
    """
    ticked = _ticked_financial_result(user_id)
    if ticked.get("calculated_data") is None:
        return ticked
    user = ticked["user"]
    financial_status = ticked["financial_status"]
    # The household's values when there are any; otherwise these ARE `user`
    # and `financial_status`. Clones keep their __dict__ keys and order, so the
    # positional contract is unchanged (test_household_dominant).
    calc_user, calc_financial_status = ticked.pop(
        "calc_inputs", (user, financial_status)
    )
    # Read once for both runs.
    base_rate_override = get_base_rate_override(
        getattr(financial_status, "user_id", None)
    )
    full = _build_full_financial_result(
        user_id,
        {**ticked, "user": calc_user, "financial_status": calc_financial_status},
        base_rate_override=base_rate_override,
        # None outside a household with a profile: the client's own rows.
        unticked_totals=(
            household_sync.household_unchecked_totals(user_id)
            if calc_financial_status is not financial_status
            else None
        ),
    )
    calculated_data = _finish_financial_result(
        _merge_current_state(ticked["calculated_data"], full),
        user,
        financial_status,
        format_rates=format_rates,
    )

    # How much to trust each figure (EXSTNGIMPL-315). Built last, from the
    # finished financialData, so it reflects what the page will actually
    # render -- including a lender the deed supplied. Read-only and
    # fail-open: no dot is better than a broken profile.
    #
    # financial_status_id scopes the exceptions to the row above. A client can
    # have several rows and this page shows only the newest; an exception
    # recorded against an older one must not colour the row on screen. Without
    # it, 168 clients were shown a yellow "Estimated" rate their file really
    # reported.
    return {
        "user": user,
        "financial_status": financial_status,
        "calculated_data": calculated_data,
        "provenance": provenance.map_for(
            calculated_data.get("financialData"),
            calculated_data.get("calculatedData"),
            user_id=user_id,
            financial_status_id=getattr(
                financial_status, "financial_status_id", None
            ),
        ),
    }


def get_user_financial_data_for_pdf(user_id):
    """Alias of get_user_financial_data, kept for its callers."""
    return get_user_financial_data(user_id)


def get_user_financial_data_for_book(user_id):
    """Alias of get_user_financial_data, kept for its callers.

    The book read this hybrid first (EXSTNGIMPL-396); every surface reads it now.
    """
    return get_user_financial_data(user_id)


def _unticked_cache_tag(unticked_totals):
    """A short, stable digest of the unticked totals, for the cache key."""
    import hashlib

    if not _has_unticked(unticked_totals):
        return "0"
    parts = sorted(
        f"{key}={Decimal(str(value or 0)).normalize()}"
        for key, value in unticked_totals.items()
    )
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]


def get_user_financial_data_from_objects(
    user,
    financial_status,
    financial_metrics_dict=None,
    use_cache=True,
    *,
    unticked_totals=None,
    include_unticked=True,
):
    """
    get_user_financial_data's result from pre-fetched objects.

    Same canonical result -- current state over all debts, the plan over the
    ticked ones -- so the client list, the cached savings figure and the bulk
    generators agree with the client page.

    Args:
        user: Pre-fetched Users object
        financial_status: Pre-fetched FinancialStatus object (or None)
        financial_metrics_dict: Optional dict mapping user_id -> list of FinancialMetrics objects
        use_cache: Whether to use caching for financial calculations (default: True)
        unticked_totals: the client's unticked-accounts totals, when the caller
            batched them (get_soft_pull_unchecked_totals_bulk); read here
            otherwise.
        include_unticked: False skips the unticked accounts entirely, for a
            caller that only reads the saving (identical either way: the
            unticked payments cancel). Its result is the ticked run.

    Returns:
        Same format as get_user_financial_data(), without provenance.
    """
    if not financial_status:
        return {
            "user": user,
            "financial_status": None,
            "calculated_data": None,
            "error": "No financial data available for this user.",
        }

    if not include_unticked:
        unticked_totals = {}
    elif unticked_totals is None:
        unticked_totals = get_soft_pull_unchecked_totals(
            user.user_id, getattr(financial_status, "financial_status_id", None)
        )

    metrics_list = None
    if financial_metrics_dict and user.user_id in financial_metrics_dict:
        metrics_list = financial_metrics_dict[user.user_id]

    cache_key = None
    base_rate_override = _LOOK_UP
    if use_cache:
        fs_modified = getattr(financial_status, 'updated_at', None) or getattr(financial_status, 'created_at', None)
        metrics_hash = ""
        if metrics_list:
            metrics_ids = sorted([m.metrics_id for m in metrics_list])
            metrics_hash = f"_{hash(tuple(metrics_ids))}"
        # A per-file base rate changes the figures without touching
        # financial_status, so it has to be part of the key. So do the
        # unticked accounts (ticking one changes the current state) and every
        # global pricing input (product base rates, loan limits, LLPA and MIP
        # tables): sales_app/pricing_version.py.
        base_rate_override = get_base_rate_override(user.user_id)
        cache_key = (
            f"financial_data_v3_{user.user_id}_{fs_modified}{metrics_hash}"
            f"_br{base_rate_override}_u{_unticked_cache_tag(unticked_totals)}"
            f"_pv{pricing_version()}"
        )
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            cached_result["user"] = user
            cached_result["financial_status"] = financial_status
            if cached_result.get("calculated_data") and financial_status:
                merge_disability_into_calculated_data(
                    cached_result["calculated_data"], financial_status
                )
            return cached_result
    else:
        base_rate_override = get_base_rate_override(
            getattr(financial_status, "user_id", None)
        )

    ticked = {
        "user": user,
        "financial_status": financial_status,
        "calculated_data": _engine_calculated_data(
            user,
            financial_status,
            base_rate_override=base_rate_override,
            metrics_list=metrics_list,
        ),
    }
    full = _build_full_financial_result(
        user.user_id,
        ticked,
        unticked_totals=unticked_totals,
        base_rate_override=base_rate_override,
        metrics_list=metrics_list,
    ) if include_unticked else None
    calculated_data = _finish_financial_result(
        _merge_current_state(ticked["calculated_data"], full),
        user,
        financial_status,
    )

    result = {
        "user": user,
        "financial_status": financial_status,
        "calculated_data": calculated_data,
    }

    if use_cache and cache_key:
        cache.set(cache_key, result, timeout=3600)

    return result


def compute_cached_monthly_savings_decimal(
    user, financial_status, financial_metrics_dict=None, use_cache=False
):
    """
    Compute totalMonthlySavingsWithTaxes as Decimal for FinancialStatus.cached_monthly_savings.
    Matches precompute_savings command logic (including get_user_financial_data fallback).
    """
    if not financial_status:
        return None
    fm_dict = financial_metrics_dict if financial_metrics_dict is not None else {}
    try:
        # include_unticked=False: the saving is the same with or without the
        # unticked accounts (their payments are in the current and the new
        # total alike), and this runs on every financial_status save and over
        # the whole book in precompute_savings -- so no soft-pull query and no
        # second engine run. test_one_quote_debt_rule pins the equality.
        result = get_user_financial_data_from_objects(
            user=user,
            financial_status=financial_status,
            financial_metrics_dict=fm_dict,
            use_cache=use_cache,
            include_unticked=False,
        )
        if result and result.get("calculated_data"):
            savings = (
                result["calculated_data"]
                .get("calculatedData", {})
                .get("totalMonthlySavingsWithTaxes")
            )
            if savings is not None:
                try:
                    return Decimal(str(savings))
                except (ValueError, TypeError, InvalidOperation):
                    return None
        return None
    except Exception:
        try:
            fallback_result = get_user_financial_data(user.user_id)
            if fallback_result and fallback_result.get("calculated_data"):
                savings = (
                    fallback_result["calculated_data"]
                    .get("calculatedData", {})
                    .get("totalMonthlySavingsWithTaxes")
                )
                if savings is not None:
                    try:
                        return Decimal(str(savings))
                    except (ValueError, TypeError, InvalidOperation):
                        return None
        except Exception as exc:
            logger.warning(
                "cached_monthly_savings fallback failed for user %s: %s",
                getattr(user, "user_id", None),
                exc,
            )
        return None


def client_calculated_data(user, financial_status, financial_metrics_dict=None, use_cache=False):
    """The calculatedData the client's page renders (all debts), or None.

    One engine result for every figure stored off it on a save -- estimated
    income (ClientEstimatedIncome) and the list's non-mortgage balance
    (ClientListFigures) -- so a financial_status save runs the engine once
    for both. None when it cannot be computed; never raises.
    """
    if not financial_status:
        return None
    fm_dict = financial_metrics_dict if financial_metrics_dict is not None else {}
    try:
        result = get_user_financial_data_from_objects(
            user=user,
            financial_status=financial_status,
            financial_metrics_dict=fm_dict,
            use_cache=use_cache,
        )
    except Exception as exc:
        logger.warning(
            "client figures could not be computed for user %s: %s",
            getattr(user, "user_id", None),
            exc,
        )
        return None
    if not result or not result.get("calculated_data"):
        return None
    return result["calculated_data"].get("calculatedData") or {}


def figure_decimal(calculated, key):
    """calculatedData[key] as a Decimal, None when absent or not a number."""
    value = (calculated or {}).get(key)
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation):
        return None


def compute_estimated_annual_income_decimal(
    user, financial_status, financial_metrics_dict=None, use_cache=False
):
    """`estimatedAnnualSalary` as a Decimal, for ClientEstimatedIncome.

    EXSTNGIMPL-321. Deliberately reads the figure out of the SAME calculation the
    client's page renders rather than recomputing it: the derivation branches on
    client level, calls an amortisation formula, and consults soft-pull HELOC
    provenance, so a second implementation would be a second thing to keep in
    step. See `ClientEstimatedIncome` for why it is materialised at all.

    Returns None when the figure is undefined -- `services.py` yields None if
    debt-to-income or the payment total is zero. None is not zero here: a stored
    zero would answer every "income >=" filter at the bottom of the range.
    """
    return figure_decimal(
        client_calculated_data(user, financial_status, financial_metrics_dict, use_cache),
        "estimatedAnnualSalary",
    )


def _base_rate_box_context(user_id, client_level):
    """What the base-rate box on a client page shows and edits.

    The box reprices THIS client (ClientBaseRateOverride). The product's rate
    in base_rates is shown beside it for reference and is changed only on the
    Base Rates page.
    """
    client_type = LEVEL_MAPPING.get(client_level, "cashout")
    product = BaseRate.objects.filter(client_type=client_type).first()
    if product is not None:
        product_pct = product.base_rate * 100
        client_type_display = product.get_client_type_display()
        base_rate_error = None
    else:
        # No row: there is no product rate, and the quote is unavailable until
        # one is set (Salvador, 2026-10-19; it used to price at
        # DEFAULT_BASE_RATE). The box still works -- a rate set for this file
        # prices it, and it never needed this row.
        product_pct = None
        client_type_display = dict(BaseRate.LEVEL_CHOICES).get(client_type, client_type)
        base_rate_error = (
            f"No base rate for product {client_type_display}: this client's quote "
            "is unavailable until one is set on the Base Rates page or for this file."
        )

    override = get_base_rate_override(user_id)
    file_pct = None if override is None else Decimal(str(override)) * 100
    shown = file_pct if file_pct is not None else product_pct
    return {
        "form": FileBaseRateForm(
            initial={
                "base_rate_percentage": (
                    format(shown.normalize(), "f") if shown is not None else ""
                )
            }
        ),
        "base_rate_percentage": shown,
        "product_base_rate_percentage": product_pct,
        "file_base_rate_set": file_pct is not None,
        "client_type_display": client_type_display,
        "base_rate_error": base_rate_error,
    }


def _rate_text(fraction):
    """A stored base rate as the rep reads it, for ClientFieldEdit."""
    if fraction is None:
        return None
    return f"{format((Decimal(str(fraction)) * 100).normalize(), 'f')}%"


def _set_file_base_rate(user_id, fraction, username):
    """Set (or, with None, clear) one client's own base rate, and log it."""
    with transaction.atomic(using=ClientBaseRateOverride.objects.db):
        existing = (
            ClientBaseRateOverride.objects.select_for_update()
            .filter(user_id=user_id)
            .first()
        )
        old = existing.base_rate if existing else None
        if fraction is None:
            if existing is None:
                return
            existing.delete()
        else:
            ClientBaseRateOverride.objects.update_or_create(
                user_id=user_id,
                defaults={
                    "base_rate": fraction,
                    "set_by": username,
                    "set_at": timezone.now(),
                },
            )
        _record_field_edits(
            user_id,
            [{
                "field_key": "base_rate",
                "old": _rate_text(old),
                "new": _rate_text(fraction),
                "note": "This client's own base rate. Blank = the product's rate.",
            }],
            username,
            screen="client_page",
        )


def _base_rate_redirect(request, user_id):
    """Back to the page the box was on (the DSCR dashboard posts here too)."""
    target = request.POST.get("next")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect("user_detail", user_id=user_id)


def _scenario_15yr_setting(name, default):
    from sales_app import scenario_15yr

    value = scenario_15yr.to_decimal(getattr(settings, name, None))
    return default if value is None else value


def fifteen_year_engine_data(user, financial_status, offer_rate, rate_adjustment_pct):
    """The canonical engine run on this client's file as a 15-year loan.

    The same UserFinancialStatus the page runs, on the same file, with two
    inputs changed on an unsaved copy: the term (180 months) and the rate --
    the offer's rate plus `rate_adjustment_pct` points, passed as the engine's
    quoted rate (a percent, financial_status.quoted_rate's convention), which
    is the engine's input for "price this file at this rate". Everything else
    -- loan sizing, VA funding fee, FHA premiums and HUD's short-term MIP
    table, escrow, leftover debt, APR -- is the engine's, so the 15-year
    figures follow the 30-year quote's rules by construction.

    `user` must be loaded with prefetch_related("financialstatus_set"), as
    get_user_financial_data_from_objects requires. Never saved.
    """
    from sales_app import scenario_15yr

    scenario = copy.copy(financial_status)
    scenario.new_term_with_goodloan = scenario_15yr.FIFTEEN_YEAR_MONTHS
    scenario.quoted_rate = scenario_15yr.fifteen_year_quoted_rate_pct(
        offer_rate, rate_adjustment_pct
    )
    return get_user_financial_data_from_objects(user, scenario, use_cache=False)[
        "calculated_data"
    ]


def fifteen_year_panel(user, financial_status, calculated_data, client_level, today):
    """The 15-year panel for one client: the page's engine run beside the
    engine run at 180 months (sales_app/scenario_15yr.py lays them out).

    Runs the second engine only when the page's offer can have a 15-year
    option. Raises on failure; _fifteen_year_option is the page's guard.
    """
    from sales_app import scenario_15yr

    reason = scenario_15yr.unavailable_reason(calculated_data)
    if reason:
        return {"available": False, "reason": reason}
    rate_adjustment_pct = _scenario_15yr_setting(
        "SCENARIO_15YR_RATE_ADJUSTMENT_PCT",
        scenario_15yr.FIFTEEN_YEAR_RATE_ADJUSTMENT_PCT,
    )
    fifteen_year_data = fifteen_year_engine_data(
        user,
        financial_status,
        calculated_data["calculatedData"]["newRateGoodLoan"],
        rate_adjustment_pct,
    )
    return scenario_15yr.panel_for_client(
        calculated_data,
        fifteen_year_data,
        client_level=client_level,
        today=today,
        rate_adjustment_pct=rate_adjustment_pct,
        dti_limit_pct=_scenario_15yr_setting(
            "SCENARIO_15YR_DTI_LIMIT_PCT", scenario_15yr.DEFAULT_DTI_LIMIT_PCT
        ),
    )


def _fifteen_year_option(user_id, calculated_data, client_level):
    """The client page's "15-year option" panel (sales_app/scenario_15yr.py).

    Loads the client afresh for the 15-year engine run: the page decorates
    its own Users object with display attributes, which would break the
    engine's positional contract.

    Fails closed to an unavailable panel rather than a 500: the comparison is
    an aid to the conversation, and the rest of the page must render without
    it.
    """
    from sales_app import scenario_15yr

    try:
        user = Users.objects.prefetch_related("financialstatus_set").get(pk=user_id)
        return fifteen_year_panel(
            user,
            latest_financial_status(user),
            calculated_data,
            client_level,
            timezone.localdate(),
        )
    except Exception:
        logger.exception("15-year option could not be computed")
        return {"available": False, "reason": scenario_15yr.NOT_PRICED_MESSAGE}


@login_required
def user_detail(request, user_id):
    try:
        # Before get_user_financial_data, which fills display gaps from the
        # stored title record: a first open should show what the pull found.
        # GET only -- a POST here is the base-rate form, not a rep opening
        # the client.
        if request.method == "GET":
            client = Users.objects.filter(pk=user_id).first()
            if client is not None:
                _pull_title_record(client)
                # Also before get_user_financial_data, so values Data
                # Validation writes show (and price) on this same open.
                _auto_validate(client)

        context = get_user_financial_data(user_id)

        financial_status = context["financial_status"]

        # A client promoted from the Elementix investor feed has NO
        # financial_status by design (EXSTNGIMPL-322 AC 8: created from a
        # public record must read as unenriched, so the row that would hold
        # invented balances is never written). This page cannot render that
        # state: calculated_data comes back None and user_detail.html
        # dereferences it inside filter arguments, where Django does NOT
        # swallow VariableDoesNotExist -- the whole page 500s.
        #
        # Send those clients to the page that can show what we actually hold.
        # Conditioned on the missing financial_status rather than on being
        # promoted, so the moment a soft pull runs this page takes over again.
        #
        # NOTE this state is not unique to promotion: 10 production users
        # already have no financial_status (all junk/test rows created
        # 2026-05-21) and 500 here today. This redirect does not fix those --
        # they have no linked prospect -- it only stops promotion creating a
        # real client whose record cannot be opened.
        if financial_status is None:
            promoted = ElementixProspect.objects.filter(
                promoted_user_id=user_id
            ).first()
            if promoted is not None:
                return redirect("elementix_client_record", user_id=user_id)

        client_level = financial_status.level if financial_status else None

        # The box reprices this client only. It used to write
        # base_rates, which repriced every client of the product -- and had
        # no form at all for a product with no row (heloc, until 0053).
        rate_box = _base_rate_box_context(user_id, client_level)

        if request.method == "POST":
            username = request.user.get_username()
            if request.POST.get("action") == "clear_file_base_rate":
                _set_file_base_rate(user_id, None, username)
                household_sync.write_through(
                    user_id, (household_sync.SIDECAR_BASE_RATE,), username, "client_page"
                )
                messages.success(
                    request,
                    f"This client is back on the {rate_box['client_type_display']} base rate.",
                )
                return _base_rate_redirect(request, user_id)
            form = FileBaseRateForm(request.POST)
            if form.is_valid():
                pct = form.cleaned_data["base_rate_percentage"]
                _set_file_base_rate(user_id, pct / 100, username)
                # One rate for the household: the partner's file prices at
                # it too (household-dominant design, 2026-10-21).
                household_sync.write_through(
                    user_id, (household_sync.SIDECAR_BASE_RATE,), username, "client_page"
                )
                messages.success(
                    request,
                    f"Base rate for this client set to {format(pct.normalize(), 'f')}%. "
                    f"Other {rate_box['client_type_display']} clients are unchanged.",
                )
                return _base_rate_redirect(request, user_id)
            messages.error(request, "Please correct the errors below.")
            rate_box["form"] = form

        # Only update credentials if calculated_data and userData exist
        if context["calculated_data"] and context["calculated_data"].get("userData"):
            context.update(
                generate_credentials(
                    context["calculated_data"]["userData"],
                    user_id=user_id,
                )
            )
        else:
            # No userData -> generate_credentials never ran, so there is nothing
            # to show. Say so explicitly rather than leaning on an undefined
            # template variable (EXSTNGIMPL-316).
            context["has_cognito_account"] = False

        # Calculate user age from birth date
        user_age = calculate_age_from_birth_date(context["user"].birth_date)

        # Calculate effective/blended rate difference
        rate_difference = _rate_reduction_pct_from_context(context)

        purchase_date_str = (
            (context.get("calculated_data") or {})
            .get("financialData", {})
            .get("purchaseDate", "")
        )

        purchase_date = parse_purchase_date(purchase_date_str)
        purchase_date_us = purchase_date.strftime("%b %d %Y") if purchase_date else None

        # Check if this client is favorited by the current user
        is_favorited = False
        if request.user.is_authenticated:
            favorite_client_ids = get_user_favorites_fresh(request.user)
            is_favorited = user_id in favorite_client_ids

        from .campaigns import is_checksnap_campaign

        campaign = (
            (context.get("calculated_data") or {})
            .get("financialData", {})
            .get("campaign")
        )
        context["user"].has_campaign = bool(campaign)
        context["user"].is_checksnap_campaign = is_checksnap_campaign(campaign)

        household_membership, _ = _household_partner(user_id)

        from sales_app.pain_points import pain_point_impact, student_loan_pain_payload

        # Live from financial_status (recomputed when soft-pull totals save).
        student_loan_balance = (
            ((context.get("calculated_data") or {}).get("financialData") or {})
            .get("studentLoanBalance")
        )
        student_loan_pain = student_loan_pain_payload(student_loan_balance)
        painpoint_profile = _painpoint_profile(user_id)

        context.update(
            {
                "household_id": household_membership,
                "household_banner": _household_banner(household_membership),
                "household_from": "client",
                # EXSTNGIMPL-385: the stored engine profile, ranked, with evidence.
                "pain_point_impact": pain_point_impact(painpoint_profile),
                # Engine flags (rules v13: don't suppress but flag), each with its reason.
                "pain_point_flags": painpoint_profile.flags if painpoint_profile else [],
                "fifteen_year": _fifteen_year_option(
                    user_id, context.get("calculated_data"), client_level
                ),
                **rate_box,
                "client_level": client_level,
                # Mortgage History "Loan Type" row. Blank when the level implies
                # no existing first mortgage -- see client_types for why.
                "current_loan_type": current_loan_type_display(client_level),
                "user_age": user_age,
                "rate_difference": rate_difference,
                "purchase_date_us": purchase_date_us,
                "is_favorited": is_favorited,
                "campaign": campaign,
                "student_loan_pain": student_loan_pain,
                # Title record vs file. Open errors lock Email/Generate/Marketing.
                "title_check": _title_check_safely(context["user"], financial_status),
                # Every input the quote, the dashboard and each document needs
                # that this client is missing or assuming (Data Validation).
                "input_report": _input_report_safely(context),
                "fico_source": _fico_source_safely(context["user"], financial_status),
                # EXSTNGIMPL-340 follow-up: the Financial Details table gains a
                # Collections row, matching the soft-pull page. The two figures
                # sum back to installmentDebtWoStudentDebt, so the rows still
                # reach Total Non-Mortgage -- see the helper.
                **dict(zip(
                    ("installment_balance_display", "collections_balance_display",
                     "installment_payment_display", "collections_payment_display"),
                    collections_split_for_detail_page(
                        financial_status,
                        (context.get("calculated_data") or {})
                        .get("financialData", {})
                        .get("installmentDebtWoStudentDebt"),
                        (context.get("calculated_data") or {})
                        .get("financialData", {})
                        .get("installmentTotalMonthlyPayment"),
                    ),
                )),
                "fha_loan_limit": (
                    lookup_fha_loan_limit(context["user"].state, context["user"].zip_code)
                    if client_level == LEVEL_FHA
                    else None
                ),
                "conventional_loan_limit": (
                    lookup_conventional_loan_limit(
                        context["user"].state, context["user"].zip_code
                    )
                    if client_level in (LEVEL_FHA, LEVEL_CONVENTIONAL)
                    else None
                ),
                # EXSTNGIMPL-312. The county's own tax figure, beside -- never
                # instead of -- the modelled property_taxes the page already
                # shows. They are different facts: property_taxes is
                # "Estimated annual property taxes (calculation based on the
                # region/state)" and is read positionally by the financial
                # engine as data[17], so nothing here may replace it.
                #
                # Costs no vendor call: reads PropertyTaxReading, which is
                # filled from payloads already bought and stored.
                "property_tax": property_tax_panel(user_id),
                # EXSTNGIMPL-358. The INFERRED insurance rise, placed beside
                # the verified county tax figure above -- Salvador's condition
                # for showing it at all. It reads only calculated_data, so it
                # costs no query and no vendor call.
                "insurance_increase": insurance_increase_panel(
                    context.get("calculated_data")
                ),
            }
        )

        # The newest DataMoon snapshot, rendered free. Opening a client page
        # must never spend a vendor call -- the button is the only thing that
        # does. Ordered by id as well as time purely as a deterministic
        # tiebreak, so "newest" can never be ambiguous: looked_up_at carries
        # microseconds on both the Python and the Postgres side and two rows
        # sharing one is vanishingly unlikely, but without a second key the
        # database would be free to return either order.
        snapshot = (
            DataMoonEnrichment.objects.filter(user_id=user_id)
            .order_by("-looked_up_at", "-id")
            .first()
        )
        # Only the three values the page may show. The instance itself is
        # deliberately NOT in the context: it carries matched_first_name,
        # which is a THIRD PARTY's first name -- the household member the
        # identity guard refused -- kept to audit the guard and never to be
        # displayed. Passing the row put that one {{ ... }} away from the
        # page, guarded by nothing but nobody typing it.
        #
        # datamoon_matched is computed here because a template cannot compare
        # against the model enum. It is not "are there rows": a MATCHED
        # snapshot whose fields the allowlist emptied is still a match, and
        # branching on the rows would print "No matching record" for a lookup
        # we paid for and did get an answer to.
        matched = bool(
            snapshot and snapshot.outcome == DataMoonEnrichment.Outcome.MATCHED
        )
        context["datamoon_matched"] = matched
        context["datamoon_dnc"] = (snapshot.dnc or []) if matched else []
        context["datamoon_looked_up_at"] = snapshot.looked_up_at if snapshot else None
        context["datamoon_rows"] = (
            datamoon_mapping.display_rows(snapshot.fields) if matched else []
        )
        # These are marketing estimates. The dot says so without naming the
        # source -- see sales_app/provenance.py.
        context["datamoon_dot"] = provenance.ESTIMATED

        # EXSTNGIMPL-303. A DSCR file is underwritten on the doors' cash flow,
        # which this record otherwise has nowhere to show. Behind the level
        # check because it reads property_entries: no other client type pays
        # for the query, and none of them has a portfolio to describe.
        #
        # Same derivation the DSCR dashboard reads, so a rep moving between
        # the two pages cannot be shown two different blended DSCRs.
        if is_dscr_level(client_level):
            context["dscr_record"] = dscr.client_record_context(
                user_id,
                context.get("calculated_data", {}).get("financialData"),
                # For the second track: the county limits are looked up by
                # state and ZIP, and va_loan_date is the only thing on file
                # that says the existing lien is a VA loan.
                state=context["user"].state,
                zip_code=zip_digits(context["user"].zip_code),
                has_va_lien=bool(
                    getattr(financial_status, "va_loan_date", None)
                ),
            )
            # The record's property figures (portfolio value, the primary /
            # investment mortgage split) come from county property records,
            # not the credit report, so they carry the ESTIMATED dot. Handed
            # over by name like datamoon_dot: `provenance` in the template is
            # a {field: dot} map, and provenance.ESTIMATED there resolves to
            # nothing, so the dot silently never rendered.
            context["dscr_record_dot"] = provenance.ESTIMATED
            # The before/after panel needs the priced routes, which only the
            # projection holds -- same call the DSCR dashboard makes, so the
            # two pages show one set of terms for one client.
            dashboard = dscr.dashboard_context(
                user_id,
                monthly_non_mortgage_payment=_monthly_non_mortgage_payment(context),
                total_non_mortgage_payment=_total_non_mortgage_payment(context),
            )
            context["dscr_benefits"] = dscr.benefits_overview(
                dashboard.get("projection"), dashboard.get("coverage"),
                dashboard.get("verdict"),
            )
            # The per-property plan and the FICO prompt read it directly.
            context["dscr_projection"] = dashboard.get("projection")
            context["dscr_scenarios"] = dscr.scenarios_context(
                dashboard.get("projection"), dashboard.get("verdict")
            )
            context["dscr_eligibility"] = dscr.eligibility_context(
                dashboard.get("verdict"),
                dashboard.get("projection"),
                getattr(context["user"], "fico", None),
            )
        else:
            context["dscr_record"] = None
            context["dscr_benefits"] = None
            context["dscr_scenarios"] = None
            context["dscr_eligibility"] = None
            context["dscr_projection"] = None

        # Quick Register: show what ran at registration, once.
        if request.method == "GET":
            from sales_app.quick_register import pop_result

            context["quick_register_result"] = pop_result(request.session, user_id)
        # The Dev group's "See the math" toggles, on this page only.
        context["show_math"] = show_the_math.allowed(request.user)
        return render(request, template_name="user_detail.html", context=context)
    except Exception as e:
        logger.error(f"Error loading user detail for user_id={user_id}: {e}", exc_info=True)
        return render(
            request,
            "error.html",
            {
                "message": "We're sorry, but we could not retrieve the user details at this time. Please try again later.",
                "user_id": user_id,
            },
            status=500,
        )


@login_required
@permission_required('auth_app.can_delete_client', raise_exception=True)
def delete_client(request, user_id):
    """
    Delete a client and all associated records with proper cascade deletion.
    This will delete:
    - User record (main record)
    - FinancialStatus record (cascade from user)
    - FinancialMetrics record (cascade from user)
    - SoftPullEntry records (manual deletion since it's not a proper FK)
    - PropertyRecord row (manual deletion, same reason -- user_id is not a
      real FK there either). This one holds a raw vendor payload with owner
      names, deed records, and a property valuation for a real person, so
      leaving it behind on delete is the one orphan in this set that is
      genuinely harmful.
    - HouseholdMember row unlinked (manual, same reason -- user_id is not a
      real FK there either). Without this, a surviving spouse's household
      page keeps rendering a member row for a deleted client, and
      link_households would consider this user_id permanently "already
      linked" and never revisit it.

    - ClientOwner row (Quick Register's owner sidecar; ownership of a client
      that no longer exists means nothing).

    ApiCallLedger rows are deliberately NOT touched here: the vendor spend
    already happened whether or not the client still exists, and deleting
    those rows would corrupt the monthly allowance count the ledger exists
    to produce.
    """
    if request.method == "POST":
        try:
            from sales_app.models import ClientOwner, HouseholdMember

            user = Users.objects.get(user_id=user_id)
            user_name = f"{user.first_name} {user.last_name}"

            SoftPullEntry.objects.filter(user_id=user_id).delete()
            # all_records: the client's other properties' titles too.
            PropertyRecord.all_records.filter(user_id=user_id).delete()
            ClientOwner.objects.filter(user_id=user_id).delete()

            household_ids = list(
                HouseholdMember.objects.filter(
                    user_id=user_id, unlinked_at__isnull=True
                ).values_list("household_id", flat=True)
            )
            HouseholdMember.objects.filter(
                user_id=user_id, unlinked_at__isnull=True
            ).update(
                unlinked_at=timezone.now(),
                unlinked_by=f"client-deleted:{request.user.get_username()}",
            )
            # The pair is gone, so is the household's profile row: the
            # surviving spouse's Dashboard returns to their own numbers.
            for household_id in household_ids:
                household_sync.delete_household_profile(household_id)

            # EXSTNGIMPL-265. The blacklist row is written BEFORE the delete,
            # and only when the rep says this is a do-not-contact request.
            # Reps also delete test records and merged duplicates, and
            # blacklisting those would suppress live leads for no reason.
            #
            # Ordering is load-bearing, not stylistic. This row is the ONLY
            # thing that will remember this person once the delete lands -- the
            # entire ticket exists because nothing currently does. If the copy
            # raises we must NOT go on to delete: the surrounding except turns
            # it into an error message and the client stays put, so the rep can
            # try again rather than losing both the client and the request.
            dnc_requested = bool(request.POST.get("dnc"))
            if dnc_requested:
                from sales_app.dnc import add_to_blacklist

                add_to_blacklist(
                    user,
                    reason=DncBlacklist.Reason.PORTAL_REQUEST,
                    added_by=request.user.get_username(),
                    notes=request.POST.get("dnc_notes", ""),
                )

            user.delete()

            if dnc_requested:
                messages.success(
                    request,
                    f"Client '{user_name}' was deleted and added to the Do Not Call "
                    "list. Future data batches will not re-import them."
                )
            else:
                messages.success(
                    request,
                    f"Client '{user_name}' and all associated records have been successfully deleted."
                )
            return redirect("user_list")
            
        except Users.DoesNotExist:
            messages.error(request, "Client not found.")
            return redirect("user_list")
        except Exception as e:
            messages.error(request, f"An error occurred while deleting the client: {str(e)}")
            return redirect("user_detail", user_id=user_id)
    else:
        return redirect("user_detail", user_id=user_id)


SITE_URL = "https://www.goodloan.ai"
# Where a client who HAS a Cognito account goes to sign in with the printed
# username and a one-time code: goodloan.ai routes /register straight to /login.
REGISTER_URL = f"{SITE_URL}/register"


def qr_target_url(has_cognito_account):
    """Where a printed QR code should send this client.

    EXSTNGIMPL-318 gated the printed login on whether Cognito ever issued one,
    but the QR beside it stayed hardcoded to /register for everyone. Since that
    path redirects to /login, scanning it without an account lands the client at
    exactly the door the withheld credentials could not open — contradicting the
    "not set up yet, call us" copy printed underneath. Those scans go to the
    public site instead, which is where pdf.component.html's no-account arm
    already points them.

    Keep this the only place a QR URL is chosen: the code and the copy beside it
    have to be gated by the same condition or the artifact contradicts itself.
    """
    return REGISTER_URL if has_cognito_account else SITE_URL


def generate_qr_code(full_url):
    """Generates a QR code from the provided URL and returns it as a Base64 string."""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=4,
    )
    qr.add_data(full_url)
    qr.make(fit=True)

    # Create an image from the QR Code instance
    img = qr.make_image(fill_color="black", back_color="white")

    # Save to BytesIO buffer
    buffer = BytesIO()
    img.save(buffer, format="PNG")
    qr_image_base64 = base64.b64encode(buffer.getvalue()).decode()

    return qr_image_base64


def calculate_rates(context):
    """The PDF preview's rate figures, from the display layer (3 decimals)."""
    calculated_data = context["calculated_data"]["calculatedData"]
    display = _display_of(context)
    current_rate = display.get("currentBlendedRate")
    current_rate = Decimal(0) if current_rate in (None, "") else current_rate
    new_rate = display.get("effectiveRateWithGoodLoanRaw")
    new_rate = Decimal(0) if new_rate in (None, "") else new_rate
    rate_difference = new_rate - current_rate

    calculated_data.update(
        {
            "current_rate_display": f"{current_rate}%",
            "new_rate_display": f"{new_rate}%",
            "rate_difference_display": f"{rate_difference}%",
            "rate_difference_value": float(rate_difference),
        }
    )


@login_required
@require_not_purchase_client("Customer dashboard PDF")
def generate_pdf(request, user_id):
    # Use PDF-specific data that subtracts unchecked soft_pull_entries so the PDF shows only "included" amounts
    context = get_user_financial_data(user_id)

    if context["financial_status"] is None:
        return HttpResponse("No financial data available for this user.", status=404)

    # ISA-07: for an IRRRL client this is pdf_irrrl.html, the IRRRL savings
    # sheet. It is not an offer when VA's net tangible benefit test fails.
    raise_if_irrrl_not_offered(context.get("calculated_data"), user_id)
    # CALC-09: no customer PDF built on an unavailable quote.
    input_requirements.require(context, "customer_pdf", user_id)
    raise_if_quote_unavailable(context.get("calculated_data"), user_id)

    # EXSTNGIMPL-359. The Cash Available block the rep configures on the soft
    # pull page reaches this document too. Built from the SAME function that
    # fills the portal block, so the two cannot drift: the original defect was
    # not a wrong formula but a second one.
    #
    # This view never called prepare_book_context, so `cash_available` was
    # absent from its context entirely -- a template include here would have
    # rendered nothing at all.
    context["cash_available"] = build_cash_available_block(
        context.get("calculated_data"),
        requested_cash_out=getattr(
            context.get("financial_status"), "requested_cash_out", None
        ),
    )

    user = context["user"]
    user.address = user.address.title()

    context.update(
        generate_credentials(
            context["calculated_data"]["userData"],
            user_id=user_id,
        )
    )

    base_url = qr_target_url(context["has_cognito_account"])

    # Add the full_url to the context
    context["full_url"] = SITE_URL

    # Generate the QR code
    qr_image_base64 = generate_qr_code(base_url)
    context["qr_image_base64"] = qr_image_base64

    # Calculate rates and update context
    calculate_rates(context)

    # Set validity date
    today = datetime.date.today()
    two_months_from_now = today + datetime.timedelta(days=60)
    context["valid_through_date"] = two_months_from_now
    context["pdf_download_filename"] = generate_download_pdf_filename(
        user, PDF_FILENAME_SUFFIX_PREVIEW
    )

    # Determine the template based on client level
    financial_status = context["financial_status"]
    client_level = financial_status.level if financial_status else None

    # Make sure it's passed to the template
    context["client_level"] = client_level

    if client_level == 1:
        template_name = "pdf.component.html"
    elif client_level == 2:
        template_name = "pdf_irrrl.html"
    else:
        template_name = "pdf.component.html"

    return render(request, template_name=template_name, context=context)


@login_required
@require_not_purchase_client("Book PDF")
def generate_pdf_book(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data_for_book, for_pdf_book=True, surface="book")
    context["pdf_download_filename"] = generate_download_pdf_filename(
        context["user"], PDF_FILENAME_SUFFIX_BOOK
    )
    return render(request, template_name="pdf_book.html", context=context)

@login_required
@require_not_purchase_client("Book PDF download")
def download_pdf_book(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data_for_book, for_pdf_book=True, surface="book")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate A4 PDF (main book)
    a4_pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/pdf.book.css'], 
        request, 
        'pdf-container',
    )

    # Prepare filenames
    user = context["user"]
    book_filename = generate_download_pdf_filename(user, PDF_FILENAME_SUFFIX_BOOK)

    # Outline fonts
    a4_pdf_bytes = outline_pdf_bytes(a4_pdf_bytes)
    a4_pdf_bytes = fix_pdf_boxes(a4_pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(a4_pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{book_filename}"'
    return response

@login_required
@require_not_purchase_client("Short Book PDF")
def generate_pdf_short_book(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data_for_book, for_pdf_book=True, surface="short_book")
    context["pdf_download_filename"] = generate_download_pdf_filename(
        context["user"], PDF_FILENAME_SUFFIX_SHORT_BOOK
    )
    return render(request, template_name="pdf_short_book.html", context=context)

@login_required
@require_not_purchase_client("Short Book PDF download")
def download_pdf_short_book(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data_for_book, for_pdf_book=True, surface="short_book")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    html_string = process_clickable_links(html_string, clickable)

    a4_pdf_bytes = generate_pdf_from_html(
        html_string,
        ['pdf.component.css', 'book-generation/pdf.book.css', 'book-generation/pdf.short.book.css'],
        request,
        'pdf-container',
    )

    user = context["user"]
    book_filename = generate_download_pdf_filename(user, PDF_FILENAME_SUFFIX_SHORT_BOOK)

    a4_pdf_bytes = outline_pdf_bytes(a4_pdf_bytes)
    a4_pdf_bytes = fix_pdf_boxes(a4_pdf_bytes)

    response = HttpResponse(a4_pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{book_filename}"'
    return response

def _dscr_book_context(user_id):
    """Book context plus the portfolio aggregates pages 1 and 3 need.

    EXSTNGIMPL-288. prepare_book_context already resolves the DSCR copy pack
    (level 5 -> print_copy._dscr_copy, so is_dscr_print is True); this adds the
    PropertyEntry rollup, which no other book reads.
    """
    context = prepare_book_context(
        user_id, get_user_financial_data_for_book, for_pdf_book=True, surface="dscr_book"
    )
    # The portfolio rollup, and the new loans from the DSCR dashboard's own
    # plan (dscr_book.plan_context -> dscr_projection -> dscr_pricing), so the
    # book, the dashboard and the portal print one set of figures.
    context.update(dscr_book.plan_context(user_id, context.get("calculated_data")))
    calculated = context.get("calculated_data", {}).get("calculatedData")
    financial = context.get("calculated_data", {}).get("financialData")
    context["dscr_expansion"] = dscr_book.expansion_summary(
        context["dscr_portfolio"], context["dscr_cash"]
    )
    context["dscr_tax"] = dscr_book.tax_deduction_summary(calculated, financial)

    # EXSTNGIMPL-288 review, item 5. dscr_years_saved, dscr_years_saved_exact
    # and dscr_extra_deduction used to be derived here, and clamped at zero --
    # so page 2 showed "0 years cut" while page 6, reading dscr_cashflow,
    # showed -6 for the same client. Both now read dscr_cashflow.years_off and
    # dscr_tax.more_deducted, which are the same figures without the clamp:
    # a negative is gated by the template, not flattened into a zero that
    # reads as "no change" when it means "worse".

    return context


@login_required
@require_not_purchase_client("DSCR Book PDF")
def generate_pdf_dscr_book(request, user_id):
    context = _dscr_book_context(user_id)
    context["pdf_download_filename"] = generate_download_pdf_filename(
        context["user"], PDF_FILENAME_SUFFIX_DSCR_BOOK
    )
    return render(request, template_name="pdf_dscr_book.html", context=context)


@login_required
@require_not_purchase_client("DSCR Book PDF download")
def download_pdf_dscr_book(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = _dscr_book_context(user_id)
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    html_string = process_clickable_links(html_string, clickable)

    # pdf.dscr.book.css last: it overrides both pdf.book.css and the short-book
    # sheet, and the preview loads them in this same order.
    a4_pdf_bytes = generate_pdf_from_html(
        html_string,
        [
            'pdf.component.css',
            'book-generation/pdf.book.css',
            'book-generation/pdf.short.book.css',
            'book-generation/pdf.dscr.book.css',
        ],
        request,
        'pdf-container',
    )

    user = context["user"]
    book_filename = generate_download_pdf_filename(user, PDF_FILENAME_SUFFIX_DSCR_BOOK)

    a4_pdf_bytes = outline_pdf_bytes(a4_pdf_bytes)
    a4_pdf_bytes = fix_pdf_boxes(a4_pdf_bytes)

    response = HttpResponse(a4_pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{book_filename}"'
    return response


@login_required
def generate_pdf_spread_big(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="spread")
    return render(request, template_name="pdf_spread_big.html", context=context)

@login_required
def download_pdf_spread_big(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="spread")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate A3 PDF (spread)
    a3_pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/pdf.spread.book.css'], 
        request, 
        'pdf-container-a3',
    )

    # Prepare filename
    user = context["user"]
    pdf_filename = f"gl_spread_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    a3_pdf_bytes = outline_pdf_bytes(a3_pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(a3_pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{pdf_filename}"'
    return response

@login_required
def generate_pdf_spread_small(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="spread")
    return render(request, template_name="pdf_spread_small.html", context=context)

@login_required
def download_pdf_spread_small(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="spread")

    # Generate A3 PDF (spread)
    summary_pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/pdf.spread.small.css'], 
        request, 
        'rebuttals-letter-container',
    )

    # Prepare filename
    user = context["user"]
    pdf_filename = f"gl_summary_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    summary_pdf_bytes = outline_pdf_bytes(summary_pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(summary_pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{pdf_filename}"'
    return response


@login_required
@require_not_purchase_client("Customer dashboard QR PDF")
def generate_simple_qr_pdf(request, user_id):
    context = get_user_financial_data(user_id)

    if context["financial_status"] is None:
        return HttpResponse("No financial data available for this user.", status=404)

    # ISA-07: the QR points the client at their offer; there is none.
    raise_if_irrrl_not_offered(context.get("calculated_data"), user_id)
    # A blank address crashed .title() below (a 500); now the 409 lists it.
    input_requirements.require(context, "qr_pdf", user_id)

    user = context["user"]
    user.address = user.address.title()

    creds = generate_credentials(
        context["calculated_data"]["userData"],
        user_id=user_id,
    )
    context.update(creds)

    base_url = qr_target_url(creds["has_cognito_account"])

    # Add the full_url to the context
    context["full_url"] = SITE_URL

    # Generate the QR code
    qr_image_base64 = generate_qr_code(base_url)
    context["qr_image_base64"] = qr_image_base64

    # Determine the template based on client level
    financial_status = context["financial_status"]
    client_level = financial_status.level if financial_status else None

    # Make sure it's passed to the template
    context["client_level"] = client_level

    template_name = "simple_qr_pdf.html"

    return render(request, template_name=template_name, context=context)


@login_required
@require_not_purchase_client("One pagers")
def generate_one_pagers(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="one_pagers")
    return render(request, template_name="one_pagers.html", context=context)


@login_required
@require_not_purchase_client("Rebuttals PDF")
def generate_rebuttals(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="rebuttals")
    
    return render(request, template_name="rebuttals.html", context=context)


@login_required
def generate_second_letter(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="letters")
    
    return render(request, template_name="second_letter.html", context=context)


@login_required
def download_second_letter(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="letters")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/second-letter.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    second_letter_filename = f"gl_second_letter_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{second_letter_filename}"'
    return response


@login_required
def generate_third_letter(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="letters")
    
    return render(request, template_name="third_letter.html", context=context)


@login_required
def download_third_letter(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="letters")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/third-letter.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    third_letter_filename = f"gl_third_letter_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{third_letter_filename}"'
    return response


@login_required
def generate_fourth_letter(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="letters_age")
    
    return render(request, template_name="fourth_letter.html", context=context)


@login_required
def download_fourth_letter(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="letters_age")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/fourth-letter.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    fourth_letter_filename = f"gl_fourth_letter_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{fourth_letter_filename}"'
    return response


@login_required
def generate_fifth_letter(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="letters_age")
    
    return render(request, template_name="fifth_letter.html", context=context)


@login_required
def download_fifth_letter(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="letters_age")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/fifth-letter.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    fifth_letter_filename = f"gl_fifth_letter_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{fifth_letter_filename}"'
    return response

@login_required
def generate_first_envelope(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    
    return render(request, template_name="first_envelope.html", context=context)


@login_required
def download_first_envelope(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/first-envelope.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    first_envelope_filename = f"gl_first_envelope_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{first_envelope_filename}"'
    return response


@login_required
def generate_second_envelope(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    
    return render(request, template_name="second_envelope.html", context=context)


@login_required
def download_second_envelope(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/second-envelope.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    second_envelope_filename = f"gl_second_envelope_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{second_envelope_filename}"'
    return response


@login_required
def generate_third_envelope(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    
    return render(request, template_name="third_envelope.html", context=context)


@login_required
def download_third_envelope(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/third-envelope.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    third_envelope_filename = f"gl_third_envelope_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{third_envelope_filename}"'
    return response

@login_required
def generate_fourth_envelope(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    
    return render(request, template_name="fourth_envelope.html", context=context)


@login_required
def download_fourth_envelope(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/fourth-envelope.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    fourth_envelope_filename = f"gl_fourth_envelope_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{fourth_envelope_filename}"'
    return response


@login_required
def generate_fifth_envelope(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    
    return render(request, template_name="fifth_envelope.html", context=context)


@login_required
def download_fifth_envelope(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="envelopes")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Process clickable links
    html_string = process_clickable_links(html_string, clickable)

    # Generate PDF
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/fifth-envelope.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    fifth_envelope_filename = f"gl_fifth_envelope_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"

    # Outline fonts
    pdf_bytes = outline_pdf_bytes(pdf_bytes)

    # Return PDF response directly
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{fifth_envelope_filename}"'
    return response


@login_required
def download_one_pagers(request, user_id):
    data = json.loads(request.body)
    
    # Check if this is the new multi-day format
    if 'days' in data:
        return download_one_pagers_zip(request, user_id, data)
    
    # Fallback to original single PDF format
    html_string = data.get('html')
    context = get_user_financial_data(user_id)
    raise_if_irrrl_not_offered(context.get("calculated_data"), user_id)  # ISA-07
    input_requirements.require(context, "one_pagers", user_id)

    # Generate PDF using centralized utility
    pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/one-page.book.css'], 
        request, 
        'letter-container',
    )

    # Prepare filename
    user = context["user"]
    pdf_filename = generate_user_filename(user, "gl_one_pager")

    # Outline fonts
    outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)

    response = HttpResponse(outlined_pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{pdf_filename}"'
    return response


def download_one_pagers_zip(request, user_id, data):
    """Generate multiple PDFs (one for each day) and package them in a zip file."""
    days_data = data.get('days', [])
    zip_filename = data.get('zip_filename', 'one_pagers.zip')
    
    context = get_user_financial_data(user_id)
    raise_if_irrrl_not_offered(context.get("calculated_data"), user_id)  # ISA-07
    user = context["user"]
    
    # Prepare files data for ZIP creation
    files_data = []
    
    for day_data in days_data:
        day = day_data.get('day')
        html_string = day_data.get('html')
        filename = day_data.get('filename')
        
        if not html_string or not filename:
            continue
            
        try:
            # Generate PDF using centralized utility
            pdf_bytes = generate_pdf_from_html(
                html_string, 
                ['pdf.component.css', 'book-generation/one-page.book.css'], 
                request, 
                'letter-container',
            )
            
            # Outline fonts
            outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
            
            files_data.append({
                'filename': filename,
                'content': outlined_pdf_bytes
            })
        except Exception as e:
            continue
    
    return create_zip_response(files_data, zip_filename)

@login_required
def generate_image_spread(request, user_id):
    context = prepare_book_context(user_id, get_user_financial_data, surface="spread")
    return render(request, template_name="image_spread.html", context=context)

@login_required
def download_image_spread(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="spread")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Generate PDF using centralized utility
    a3_pdf_bytes = generate_pdf_from_html(
        html_string, 
        ['pdf.component.css', 'book-generation/pdf.spread.book.css'], 
        request, 
        'image-container-a3',
    )

    # Prepare filename
    user = context["user"]
    image_filename = f"gl_spread_for_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.png"

    # Outline fonts
    a3_pdf_bytes = outline_pdf_bytes(a3_pdf_bytes)

    # Convert PDF to image (PNG)
    images = convert_from_bytes(a3_pdf_bytes)
    img_buffer = BytesIO()
    images[0].save(img_buffer, format='PNG')
    img_buffer.seek(0)

    # Return the image as a response
    response = HttpResponse(img_buffer, content_type='image/png')
    response['Content-Disposition'] = f'attachment; filename="{image_filename}"'
    return response


@login_required
@require_not_purchase_client("Rebuttals PDF download")
def download_rebuttals_pdf(request, user_id):
    data = json.loads(request.body)
    html_string = data.get('html')

    context = prepare_book_context(user_id, get_user_financial_data, surface="rebuttals")
    clickable = request.GET.get('clickable', '1') != '0'
    context['clickable'] = clickable

    # Prepare filename
    user = context["user"]
    
    # Generate first PDF with filled come-down-page
    filled_html = html_string.replace('class="come-down-page blank-page"', 'class="come-down-page blank-page" style="display: none;"')
    filled_pdf_bytes = generate_pdf_from_html(
        filled_html, 
        ['pdf.component.css', 'book-generation/rebuttals.book.css'], 
        request, 
        'rebuttals-letter-container',
    )
    filled_pdf_bytes = outline_pdf_bytes(filled_pdf_bytes)
    filled_pdf_bytes = fix_pdf_boxes(filled_pdf_bytes)
    
    # Generate second PDF with blank come-down-page
    blank_html = html_string.replace('class="come-down-page filled-page"', 'class="come-down-page filled-page" style="display: none;"')
    blank_pdf_bytes = generate_pdf_from_html(
        blank_html, 
        ['pdf.component.css', 'book-generation/rebuttals.book.css'], 
        request, 
        'rebuttals-letter-container',
    )
    blank_pdf_bytes = outline_pdf_bytes(blank_pdf_bytes)
    blank_pdf_bytes = fix_pdf_boxes(blank_pdf_bytes)
    
    # Create a zip file containing both PDFs
    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w') as zip_file:
        # Add filled version
        filled_filename = f"gl_rebuttals_filled_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"
        zip_file.writestr(filled_filename, filled_pdf_bytes)
        
        # Add blank version
        blank_filename = f"gl_rebuttals_blank_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.pdf"
        zip_file.writestr(blank_filename, blank_pdf_bytes)
    
    zip_buffer.seek(0)

    # Return the zip file as a response
    response = HttpResponse(zip_buffer, content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="gl_rebuttals_{sanitize_filename(user.first_name)}_{sanitize_filename(user.last_name)}.zip"'
    return response

def _phones_match(stored_phone, compact_phone):
    """True when stored and submitted values represent the same phone number."""
    if not compact_phone:
        return not stored_phone
    if not stored_phone:
        return False
    if format_phone_for_storage(stored_phone) == compact_phone:
        return True
    stored_digits = extract_phone_digits(stored_phone)
    compact_digits = extract_phone_digits(compact_phone)
    return bool(stored_digits) and stored_digits == compact_digits


def _emails_match(stored_email, new_email):
    if not (stored_email or "").strip() and not (new_email or "").strip():
        return True
    return (stored_email or "").strip().lower() == (new_email or "").strip().lower()


def _check_email_phone_duplicates(email, phone_number, exclude_user_id=None):
    """EXSTNGIMPL-143: shared dedup logic for email + phone_number.

    Called by both ``UserForm.clean()`` (form-based paths) and the raw-POST
    views ``save_new_client_view`` / ``save_user_edit_view`` so that every
    write path enforces the same pre-INSERT uniqueness check.

    On EDIT, dedup runs only when email or phone is being changed. Re-saving
    an unchanged phone (even if another client shares it) is allowed so reps
    can update other fields such as client type.

    Args:
        email: Stripped email string, or empty/None to skip.
        phone_number: Compact ``+1XXXXXXXXXX`` storage form, or empty/None
            to skip.  Callers are responsible for normalising via
            ``format_phone_for_storage`` before passing here.
        exclude_user_id: ``pk`` of the record being edited (EDIT path) so a
            re-save of an unchanged record is not flagged as a self-collision.

    Returns:
        List of ``(field_name, message_str)`` tuples — one per collision.
        Empty list means no duplicates found.
    """
    errors = []

    if exclude_user_id is not None:
        row = (
            Users.objects.filter(pk=exclude_user_id)
            .values_list("email", "phone_number")
            .first()
        )
        if row:
            stored_email, stored_phone = row
            if _emails_match(stored_email, email):
                email = None
            if _phones_match(stored_phone, phone_number):
                phone_number = None

    if email:
        qs = Users.objects.filter(email__iexact=email)
        if exclude_user_id is not None:
            qs = qs.exclude(pk=exclude_user_id)
        if qs.exists():
            errors.append((
                "email",
                "A client with this email already exists. "
                "Search for the existing record before creating a new one.",
            ))

    if phone_number:
        qs = Users.objects.filter(phone_number=phone_number)
        if exclude_user_id is not None:
            qs = qs.exclude(pk=exclude_user_id)
        if qs.exists():
            errors.append((
                "phone_number",
                "A client with this phone number already exists. "
                "Search for the existing record before creating a new one.",
            ))

    return errors


def _check_name_address_zip_duplicates(
    first_name, last_name, address, zip_code, exclude_user_id=None
):
    """Match name+address+ZIP including truncated vs padded ZIP aliases.

    ``idx_users_dedup_name_addr_zip`` compares raw ``zip_code`` text, so
    ``1720`` (legacy, leading zero stripped) and ``01720`` (new ingest) do
    not collide in Postgres until ``backfill_truncated_zip_codes --apply``.
    This lookup covers that hole in the application layer.
    """
    if not (first_name and last_name and address and zip_code):
        return []
    keys = zip_dedup_keys(zip_code)
    if not keys:
        return []
    qs = Users.objects.filter(
        first_name__iexact=str(first_name).strip(),
        last_name__iexact=str(last_name).strip(),
        address__iexact=str(address).strip(),
        zip_code__in=keys,
    )
    if exclude_user_id is not None:
        qs = qs.exclude(pk=exclude_user_id)
    if not qs.exists():
        return []
    return [(
        "zip_code",
        "A client with this name, address, and ZIP already exists. "
        "Search for the existing record before creating a new one.",
    )]


# EXSTNGIMPL-143: HTML input name differs from model/form field name for phone.
# Raw-POST views must map before emitting the JSON ``field`` key so that
# frontend input-highlighting wired to ``data.field`` targets the right element.
HTML_FIELD_NAMES = {"phone_number": "phone", "email": "email", "zip_code": "zip"}


class UserForm(forms.ModelForm):
    class Meta:
        model = Users
        fields = "__all__"
        widgets = {
            'fico': forms.NumberInput(attrs={'class': 'numeric-field', 'placeholder': '300-850'}),
            'zip_code': forms.TextInput(attrs={'class': 'numeric-field', 'placeholder': '12345'}),
            'birth_date': forms.TextInput(attrs={'class': 'birth-date-input', 'placeholder': 'MM/YYYY (e.g., 12/1990)'}),
            'phone_number': forms.TextInput(attrs={'class': 'phone-field', 'placeholder': '+1 (XXX) XXX-XXXX'}),
        }
        exclude = ["financial_status_id", "user_id"]  # ToDo test

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def clean_birth_date(self):
        data = self.cleaned_data.get('birth_date')
        if data:
            # If it's already a date object, return it as is
            if isinstance(data, (datetime.date, datetime.datetime)):
                return data
            
            # If it's a string, validate the format
            if isinstance(data, str):
                try:
                    # Expecting format: "MM/YYYY"
                    datetime.datetime.strptime(data, "%m/%Y")
                except ValueError:
                    raise forms.ValidationError("Birth date must be in MM/YYYY format (e.g., 12/1990).")
            else:
                raise forms.ValidationError("Invalid date format.")
        return data

    def clean_phone_number(self):
        data = self.cleaned_data.get('phone_number')
        if data:
            # Validate phone number
            is_valid, error_message = validate_phone_number(data)
            if not is_valid:
                raise forms.ValidationError(error_message)
            
            # Return the formatted display version for the form
            return format_phone_for_display(data)
        
        return data

    def clean_zip_code(self):
        """EXSTNGIMPL-323: reject truncated / non-5-digit ZIPs at the form boundary."""
        data = self.cleaned_data.get("zip_code")
        try:
            return parse_zip_for_storage(data)
        except InvalidZipCode as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean(self):
        """
        EXSTNGIMPL-143 / EXSTNGIMPL-323: pre-INSERT dedup on email, phone,
        and name+address+ZIP.

        Background — three-layer dedup:
          1. Pipeline batch import — Step 0 keys on (lname, fname, addr1, zip).
          2. Database — partial UNIQUE index ``idx_users_dedup_name_addr_zip``
             on (UPPER(first_name), UPPER(last_name), UPPER(address), zip_code)
             WHERE address IS NOT NULL AND zip_code IS NOT NULL.
          3. Application — email/phone (EXSTNGIMPL-143) plus name+address+ZIP
             aliases (EXSTNGIMPL-323).

        The unique index compares raw ``zip_code`` text. Until
        ``backfill_truncated_zip_codes --apply`` rewrites legacy rows, a
        stored ``1720`` will not match a newly ingested ``01720`` in
        Postgres, so the pipeline and the index can still insert a duplicate
        of the Northeast/PR population this change is meant to fix. The
        application lookup uses ``zip_dedup_keys`` so those two strings
        collide here even before backfill.

        The DB index is also silent when addresses differ (typo, formatting)
        or one address is NULL — which is the shape Add Client produces when
        reps fill name/email/phone but skip address. Two browser tabs racing
        the same client also slip past ``transaction.atomic`` (EXSTNGIMPL-216)
        because that wrapper enforces atomicity, not uniqueness.

        This ``clean()`` issues normalized lookups BEFORE the formset save
        block, attaching field-level ``ValidationError``s so the rep sees the
        conflict in-form and the atomic block never opens.

          * email — case-insensitive (``__iexact``), whitespace-stripped.
          * phone_number — compact ``+1XXXXXXXXXX`` via
            ``format_phone_for_storage``.
          * zip_code — ``zip_dedup_keys`` (padded and truncated forms).

        On EDIT, the current row is excluded by ``user_id``.

        This is a TOCTOU mitigation, not a guarantee. Partial UNIQUE indexes
        on ``LOWER(email)`` and ``phone_number`` still need a normalize+merge
        migration (follow-up). The name+addr+zip index becomes sufficient for
        ZIP only after truncated rows are backfilled.
        """
        cleaned = super().clean()

        email = (cleaned.get("email") or "").strip()
        phone_display = cleaned.get("phone_number")
        phone_compact = format_phone_for_storage(phone_display) if phone_display else None

        existing_user_id = self.instance.pk if self.instance and self.instance.pk else None

        for field, message in _check_email_phone_duplicates(email, phone_compact, existing_user_id):
            self.add_error(field, forms.ValidationError(message))

        for field, message in _check_name_address_zip_duplicates(
            cleaned.get("first_name"),
            cleaned.get("last_name"),
            cleaned.get("address"),
            cleaned.get("zip_code"),
            existing_user_id,
        ):
            self.add_error(field, forms.ValidationError(message))

        return cleaned

    def save(self, commit=True):
        instance = super().save(commit=False)
        
        # Transform birth date format before saving
        if self.cleaned_data.get('birth_date'):
            # Convert MM/YYYY to YYYYMM for storage
            date_obj = datetime.datetime.strptime(self.cleaned_data['birth_date'], "%m/%Y")
            instance.birth_date = date_obj.strftime("%Y%m")
        
        # Transform phone number format before saving
        if self.cleaned_data.get('phone_number'):
            # Convert from display format to compact format for storage
            instance.phone_number = format_phone_for_storage(self.cleaned_data['phone_number'])
        
        if commit:
            instance.save()
        return instance

@login_required
def user_edit(request, user_id):
    user = get_object_or_404(Users, pk=user_id)
    
    # Create a custom formset with date conversion
    class CustomFinancialStatusFormSet(inlineformset_factory(
        Users,
        FinancialStatus,
        form=FinancialStatusForm,
        fields="__all__",
        extra=0,
        can_delete=False,
    )):
        def get_form_kwargs(self, index):
            kwargs = super().get_form_kwargs(index)
            if self.instance and hasattr(self.instance, 'financialstatus_set'):
                financial_status = latest_financial_status(self.instance)
                if financial_status:
                    # Convert dates to MM/DD/YYYY format for display
                    initial = {}
                    
                    # Convert created_at from YYYY-MM-DD to MM/DD/YYYY
                    if financial_status.created_at:
                        try:
                            if isinstance(financial_status.created_at, str):
                                date_obj = datetime.datetime.strptime(financial_status.created_at, "%Y-%m-%d")
                            else:
                                date_obj = financial_status.created_at
                            initial['created_at'] = date_obj.strftime("%m/%d/%Y")
                        except (ValueError, AttributeError):
                            pass
                    
                    # Convert purchase_date from DD/MM/YYYY to MM/DD/YYYY
                    purchase_date = parse_purchase_date(financial_status.purchase_date)
                    if purchase_date:
                        initial['purchase_date'] = purchase_date.strftime("%m/%d/%Y")
                    
                    # Convert original_loan_date from YYYYMMDD or YYYYMMDD.0 to MM/DD/YYYY
                    if financial_status.original_loan_date:
                        try:
                            raw = str(financial_status.original_loan_date).strip()
                            date_str = raw.split(".", 1)[0] if "." in raw else raw
                            if len(date_str) == 8 and date_str.isdigit():
                                date_obj = datetime.datetime.strptime(date_str, "%Y%m%d")
                                initial['original_loan_date'] = date_obj.strftime("%m/%d/%Y")
                        except (ValueError, AttributeError):
                            pass
                    
                    # Convert va_loan_date from YYYYMMDD or YYYYMMDD.0 to MM/DD/YYYY
                    if financial_status.va_loan_date:
                        try:
                            raw = str(financial_status.va_loan_date).strip()
                            date_str = raw.split(".", 1)[0] if "." in raw else raw
                            if len(date_str) == 8 and date_str.isdigit():
                                date_obj = datetime.datetime.strptime(date_str, "%Y%m%d")
                                initial['va_loan_date'] = date_obj.strftime("%m/%d/%Y")
                        except (ValueError, AttributeError):
                            pass
                    
                    kwargs['initial'] = initial
            
            return kwargs
    
    FinancialStatusFormSet = CustomFinancialStatusFormSet

    # Create a custom formset for FinancialMetrics with date conversion
    class CustomFinancialMetricsFormSet(inlineformset_factory(
        Users,
        FinancialMetrics,
        form=FinancialMetricsForm,
        fields="__all__",
        extra=0,
        can_delete=False,
    )):
        def get_form_kwargs(self, index):
            kwargs = super().get_form_kwargs(index)
            if self.instance and hasattr(self.instance, 'financialmetrics_set'):
                financial_metrics = self.instance.financialmetrics_set.first()
                if financial_metrics:
                    # Convert dates to MM/DD/YYYY format for display
                    initial = {}
                    
                    # Convert created_date from YYYY-MM-DD to MM/DD/YYYY
                    if financial_metrics.created_date:
                        try:
                            if isinstance(financial_metrics.created_date, str):
                                date_obj = datetime.datetime.strptime(financial_metrics.created_date, "%Y-%m-%d")
                            else:
                                date_obj = financial_metrics.created_date
                            initial['created_date'] = date_obj.strftime("%m/%d/%Y")
                        except (ValueError, AttributeError):
                            pass
                    
                    kwargs['initial'] = initial
            
            return kwargs
    
    FinancialMetricsFormSet = CustomFinancialMetricsFormSet

    if request.method == "POST":
        user_form = UserForm(request.POST, instance=user)
        financial_status_formset = FinancialStatusFormSet(request.POST, instance=user)
        financial_metrics_formset = FinancialMetricsFormSet(request.POST, instance=user)

        if user_form.is_valid() and financial_status_formset.is_valid() and financial_metrics_formset.is_valid():
            household_before = household_sync.shared_snapshot(user.user_id)
            property_before = household_property.snapshot(latest_financial_status(user))
            user_form.save()
            financial_status_formset.save()
            financial_metrics_formset.save()
            # The house figures go onto the linked co-borrower's file through
            # household_property, the one writer of those columns; as on the
            # Edit page, a failure there does not undo this client's save.
            try:
                with transaction.atomic():
                    copied_message = _copy_property_to_partner(
                        user,
                        household_property.changes_between(
                            property_before,
                            household_property.snapshot(
                                latest_financial_status(Users.objects.get(pk=user.pk))
                            ),
                        ),
                        edited_by=request.user.username,
                        screen="edit",
                    )
            except Exception:
                logger.exception("Edit form: copying house figures from user %s failed", user_id)
                copied_message = (
                    "The co-borrower's file could not be updated with the same "
                    "house figures. Edit their file to match."
                )
            if copied_message:
                messages.info(request, copied_message)
            household_sync.sync_after_save(
                user.user_id, household_before, request.user.get_username(), "client_edit"
            )
            return redirect(to="user_detail", user_id=user.user_id)
    else:
        # Convert birth date from YYYYMM to MM/YYYY for display
        initial_data = {}
        birth = parse_year_month(user.birth_date)
        if birth:
            initial_data['birth_date'] = f"{birth[1]:02d}/{birth[0]}"
        
        # Convert phone number from compact format to display format
        if user.phone_number:
            try:
                formatted_phone = format_phone_for_display(user.phone_number)
                if formatted_phone != user.phone_number:
                    initial_data['phone_number'] = formatted_phone
            except (ValueError, AttributeError):
                pass
        
        user_form = UserForm(instance=user, initial=initial_data)
        financial_status_formset = FinancialStatusFormSet(instance=user)
        financial_metrics_formset = FinancialMetricsFormSet(instance=user)

    title_fill, title_fill_unavailable = _title_fill_status(user)
    edit_financial_status = latest_financial_status(user)

    return render(
        request,
        template_name="user_edit.html",
        context={
            "user_form": user_form,
            "financial_status_formset": financial_status_formset,
            "financial_metrics_formset": financial_metrics_formset,
            "user": user,
            # The row every field on this form reads FROM, and the row
            # save_user_edit_view writes back TO. They have to be the same
            # object or a rep edits one row and saves another: the template
            # used to read user.financialstatus_set.first (lowest id, the
            # OLDEST row) across 39 fields while the save resolves the newest.
            "financial_status": edit_financial_status,
            # What the HELOC boxes replace, shown as their placeholders.
            "heloc_estimate": (
                heloc_edit_estimate(edit_financial_status)
                if edit_financial_status is not None
                else None
            ),
            "title_fill": title_fill,
            "title_fill_unavailable": title_fill_unavailable,
            # The co-borrower whose file takes this file's house figures on
            # save (_copy_property_to_partner), so the rep is told before
            # pressing Save rather than after.
            "property_shared_with": _property_partner(user),
        },
    )


# Rep-facing names for the fields completeness/autofill.py may fill.
_AUTOFILL_LABELS = {
    "home_market_value": "home value",
    "property_taxes": "property taxes",
    "purchase_price": "purchase price",
    "purchase_date": "purchase date",
    "original_loan_amount": "original loan amount",
    "original_loan_date": "original loan date",
    "lender": "lender",
    "va_loan_date": "VA loan date",
}


def _autofill_message(result):
    """One line telling the rep which blanks the title filled."""
    names = [_AUTOFILL_LABELS.get(column, column) for column in result.filled]
    return (
        "Filled from the public title record (check them in Data Validation): "
        + ", ".join(names)
        + "."
    )


@login_required
def add_new_client_view(request):
    # Create formset for FinancialStatus with extra=1 to allow creating one new record
    FinancialStatusFormSet = inlineformset_factory(
        Users,
        FinancialStatus,
        form=FinancialStatusForm,
        fields="__all__",
        extra=1,  # allows creating one new financial status record
        can_delete=False,
    )

    FinancialMetricsFormSet = inlineformset_factory(
        Users,
        FinancialMetrics,
        form=FinancialMetricsForm,
        fields="__all__",
        extra=1,
        can_delete=False,
    )
    
    try:
        if request.method == 'POST':
            user_form = UserForm(request.POST)
            financial_status_formset = FinancialStatusFormSet(request.POST)
            financial_metrics_formset = FinancialMetricsFormSet(request.POST)
            
            forms_valid = (
                user_form.is_valid()
                and financial_status_formset.is_valid()
                and financial_metrics_formset.is_valid()
            )
            # ISA-12: refuse a person on the DNC list. is_valid() has already
            # built user_form.instance from the posted fields.
            dnc_blocked, dnc_message = False, ""
            if forms_valid:
                from sales_app.suppression import gate_new_client

                dnc_blocked, dnc_message = gate_new_client(
                    request, user_form.instance, path="add_new_client"
                )
                if dnc_blocked:
                    messages.error(request, dnc_message)
            if forms_valid and not dnc_blocked:
                try:
                    with transaction.atomic():
                        if dnc_message:
                            user_form.instance.do_not_call = True
                        user = user_form.save()

                        financial_status_formset.instance = user
                        financial_status_instances = financial_status_formset.save(
                            commit=False
                        )
                        if not financial_status_instances:
                            raise ValidationError(
                                "Financial information is required. Complete at least "
                                "one financial status row before saving."
                            )

                        for financial_status in financial_status_instances:
                            if not financial_status.new_term_with_goodloan:
                                financial_status.new_term_with_goodloan = 360
                            if not financial_status.level:
                                # ISA-19: VA cash-out when the client has VA
                                # evidence, FHA cash-out when not. Was
                                # Conventional (EXSTNGIMPL-337), and before
                                # that a bare 1 that asserted a VA loan nobody
                                # had checked. See sales_app/default_level.py.
                                financial_status.level = default_level(
                                    financial_status.va_loan_date, user.user_id
                                ).level

                            financial_status.user = user
                            financial_status.save()

                        financial_metrics_formset.instance = user
                        for financial_metrics in financial_metrics_formset.save(
                            commit=False
                        ):
                            financial_metrics.user = user
                            financial_metrics.save()

                    _assign_client_owner(user, request.user, "add_client")
                    _title_record, title_fill = title_autofill.fetch_and_autofill(
                        user, caller=ApiCallLedger.Caller.CLIENT_CREATE
                    )
                    messages.success(
                        request,
                        "User, financial status, and financial metrics created successfully.",
                    )
                    if title_fill.count:
                        messages.info(request, _autofill_message(title_fill))
                    if dnc_message:
                        messages.warning(request, dnc_message)
                    return redirect("user_detail", user_id=user.user_id)
                except ValidationError as e:
                    messages.error(
                        request,
                        "; ".join(str(m) for m in getattr(e, "messages", []) or [str(e)]),
                    )
                    user_form = UserForm(request.POST)
                    financial_status_formset = FinancialStatusFormSet(request.POST)
                    financial_metrics_formset = FinancialMetricsFormSet(request.POST)
        else:
            user_form = UserForm()
            financial_status_formset = FinancialStatusFormSet()
            financial_metrics_formset = FinancialMetricsFormSet()
            
    except Exception as e:
        messages.error(request, f"An unexpected error occurred: {str(e)}")
        user_form = UserForm(request.POST) if request.method == 'POST' else UserForm()
        financial_status_formset = FinancialStatusFormSet(request.POST) if request.method == 'POST' else FinancialStatusFormSet()
        financial_metrics_formset = FinancialMetricsFormSet(request.POST) if request.method == 'POST' else FinancialMetricsFormSet()

    return render(
        request,
        "add_new_client.html",
        {
            "user_form": user_form,
            "financial_status_formset": financial_status_formset,
            "financial_metrics_formset": financial_metrics_formset,
        },
    )


def mortgage_rate_error(financial_status_data):
    """EXSTNGIMPL-160: reject an impossible rate typed on the edit screen.

    ``extract_financial_status_data`` converts and returns without validating,
    and it -- not ``FinancialStatusForm`` -- is the path the edit screen uses,
    so the bounds have to be applied here too. Returns the message to show the
    rep, or None when there is nothing wrong.

    A missing key or a None means the rep did not touch the field. That is the
    common case and must stay allowed; the column is nullable.
    """
    rate = financial_status_data.get('mortgage_current_rate')
    if rate is None:
        return None
    if RATE_MIN <= rate <= RATE_MAX:
        return None
    return (
        f"Mortgage rate must be between {RATE_MIN}% and {RATE_MAX}%. "
        "Enter it as a percent, so 5.75 for 5.75%. Leave it blank if it is "
        "not known."
    )


def extract_financial_status_data(post_data):
    """Extract and convert financial status data from form POST data"""
    financial_data = {}
    
    # Field mapping: form_field_name -> database_field_name
    field_mapping = {
        'home_market_value': 'home_market_value',
        'created_at': 'created_at',  # This will be set separately
        'purchase_price': 'purchase_price',
        'purchase_date': 'purchase_date',
        'original_loan_amount': 'original_loan_amount',
        'original_loan_date': 'original_loan_date',
        'va_loan_date': 'va_loan_date',
        'property_taxes': 'property_taxes',
        'homeowners_insurance_annual': 'homeowners_insurance_annual',
        'lender': 'lender',
        'secondary_mortgages_count': 'mortgage_secondary_number',
        'mortgage_total_balance': 'mortgage_overall_balance',
        'mortgage_monthly_payment': 'mortgage_monthly_payment',
        'mortgage_current_rate': 'mortgage_current_rate',
        'second_mortgage_balance': 'second_mortgage_balance',
        'second_mortgage_monthly_payment': 'second_mortgage_monthly_payment',
        'second_mortgage_current_rate': 'second_mortgage_current_rate',
        'second_mortgage_term_length': 'second_mortgage_term_length',
        'heloc_balance': 'heloc_balance',
        'heloc_payment': 'heloc_payment',
        'mortgage_highest_balance': 'mortgage_highest_balance',
        'mortgage_highest_payment': 'mortgage_highest_payment',
        'total_revolving_debt': 'resolving_debt',
        'total_revolving_monthly_payments': 'resolving_debt_monthly_payment',
        'total_installment_debt': 'installment_debt',
        'total_installment_debt_without_student_loans': 'installment_debt_wo_student_loan',
        'total_est_installment_monthly_payments': 'installment_estimated_monthly_payment',
        'total_auto_loan_debt': 'auto_loan_total_balance',
        'total_auto_loan_max_payment': 'auto_loan_max_payment',
        'total_auto_loan_max_payment_2': 'auto_loan_max_payment_2',
        'total_student_loan_debt': 'student_loan_balance',
        'total_student_loan_monthly_payment': 'student_loan_payment',
        'total_non_mortgage_balances': 'non_mortgage_heloc_balances',
        'total_balances_with_mortgage': 'all_balances',
        'total_of_all_monthly_payments': 'monthly_payment',
        'mortgage_current_term_length': 'mortgage_term_length',
        'new_term_with_goodloan': 'new_term_with_goodloan',
        'spouse_name': 'wife_husband_names'
    }
    
    # Nullable optional fields: empty in form means set DB to NULL (so user can clear and revert to default)
    # heloc_balance is here because NULL is what makes resolve_heloc_totals fall
    # back to the residual estimate -- without it a mistyped balance would be
    # permanent, since "leave alone on empty" gives a rep no way to unsay it.
    # heloc_payment is its companion and clears the same way.
    clearable_nullable_fields = {
        'homeowners_insurance_annual', 'heloc_balance', 'heloc_payment',
    }

    for form_field, db_field in field_mapping.items():
        value = post_data.get(form_field, '').strip()

        if not value:
            if db_field in clearable_nullable_fields:
                financial_data[db_field] = None
            continue

        # Handle different data types
        if db_field in ['home_market_value', 'purchase_price', 'property_taxes',
                       'homeowners_insurance_annual',
                       'original_loan_amount', 'mortgage_overall_balance', 
                       'mortgage_monthly_payment', 'mortgage_current_rate',
                       'second_mortgage_balance', 'second_mortgage_monthly_payment',
                       'second_mortgage_current_rate', 'heloc_balance',
                       'heloc_payment',
                       'mortgage_highest_balance', 'mortgage_highest_payment',
                       'resolving_debt', 'resolving_debt_monthly_payment',
                       'installment_debt', 'installment_debt_wo_student_loan',
                       'installment_estimated_monthly_payment', 'auto_loan_total_balance',
                       'auto_loan_max_payment', 'auto_loan_max_payment_2',
                       'student_loan_balance', 'student_loan_payment',
                       'homeowners_insurance_annual',
                       'non_mortgage_heloc_balances', 'all_balances', 'monthly_payment']:
            # Decimal fields
            try:
                # Remove any non-numeric characters except decimal point and minus
                clean_value = ''.join(c for c in value if c.isdigit() or c in '.-')
                if clean_value:
                    financial_data[db_field] = Decimal(clean_value)
            except (ValueError, InvalidOperation):
                continue
                
        elif db_field in ['mortgage_secondary_number', 'mortgage_term_length',
                          'second_mortgage_term_length', 'new_term_with_goodloan']:
            # Integer fields
            try:
                clean_value = ''.join(c for c in value if c.isdigit())
                if clean_value:
                    financial_data[db_field] = int(clean_value)
            except ValueError:
                continue
                
        elif db_field in ['purchase_date', 'original_loan_date', 'va_loan_date']:
            # Date fields with specific format conversions
            if value:
                try:
                    if db_field == 'purchase_date':
                        # Convert MM/DD/YYYY to DD/MM/YYYY format
                        date_obj = datetime.datetime.strptime(value, "%m/%d/%Y")
                        financial_data[db_field] = date_obj.strftime("%d/%m/%Y")
                    elif db_field == 'original_loan_date':
                        # Convert MM/DD/YYYY to YYYYMMDD format
                        date_obj = datetime.datetime.strptime(value, "%m/%d/%Y")
                        financial_data[db_field] = date_obj.strftime("%Y%m%d")
                    elif db_field == 'va_loan_date':
                        # Convert MM/DD/YYYY to YYYYMMDD format
                        date_obj = datetime.datetime.strptime(value, "%m/%d/%Y")
                        financial_data[db_field] = date_obj.strftime("%Y%m%d")
                except ValueError:
                    # If date parsing fails, store as is
                    financial_data[db_field] = value
                
        elif db_field in ['lender', 'wife_husband_names']:
            # Text fields
            if value:
                financial_data[db_field] = value
    
    total_balances_with_mortgage = post_data.get('total_balances_with_mortgage', '').strip()
    if total_balances_with_mortgage:
        try:
            clean_value = ''.join(c for c in total_balances_with_mortgage if c.isdigit() or c in '.-')
            if clean_value:
                decimal_value = Decimal(clean_value)
                financial_data['all_balances'] = decimal_value
                financial_data['current_balances'] = decimal_value
        except (ValueError, InvalidOperation):
            pass

    # Checkboxes post nothing when unchecked, so the hidden marker tells us the
    # form actually rendered this field. Without it a partial post would silently
    # clear a rep's opt-in.
    if post_data.get('consolidate_student_loans_present'):
        financial_data['consolidate_student_loans'] = (
            post_data.get('consolidate_student_loans') is not None
        )

    return financial_data


@login_required
def save_new_client_view(request):
    """Handle form submission from the new version of add_new_client"""
    if request.method == 'POST':
        try:
            # Extract form data
            first_name = request.POST.get('first_name', '').strip()
            middle_name = request.POST.get('middle_name', '').strip()
            last_name = request.POST.get('last_name', '').strip()
            phone_raw = request.POST.get('phone', '').strip()
            email = request.POST.get('email', '').strip()
            address = request.POST.get('address', '').strip()
            state = request.POST.get('state', '').strip()
            city = request.POST.get('city', '').strip()
            zip_code = request.POST.get('zip', '').strip()
            birth_date = request.POST.get('birth_date', '').strip()
            fico = request.POST.get('fico', '').strip()
            
            phone = format_phone_for_storage(phone_raw) if phone_raw else None
            
            # Validate required fields
            if not first_name or not last_name:
                messages.error(request, "First name and last name are required.")
                return JsonResponse({'success': False, 'message': 'First name and last name are required.'})

            try:
                zip_code = parse_zip_for_storage(zip_code)
            except InvalidZipCode:
                messages.error(request, "ZIP code must be exactly 5 digits.")
                return JsonResponse({
                    'success': False,
                    'message': 'ZIP code must be exactly 5 digits.',
                    'field': 'zip',
                })
            
            birth_date_formatted = None
            if birth_date:
                try:
                    date_obj = datetime.datetime.strptime(birth_date, "%m/%Y")
                    birth_date_formatted = date_obj.strftime("%Y%m")
                except ValueError:
                    messages.error(request, "Invalid birth date format. Please use MM/YYYY format.")
                    return JsonResponse({'success': False, 'message': 'Invalid birth date format.'})
            
            fico_int = None
            if fico:
                try:
                    fico_int = int(fico)
                    if fico_int < 300 or fico_int > 850:
                        messages.error(request, "FICO score must be between 300 and 850.")
                        return JsonResponse({'success': False, 'message': 'FICO score must be between 300 and 850.'})
                except ValueError:
                    messages.error(request, "Invalid FICO score format.")
                    return JsonResponse({'success': False, 'message': 'Invalid FICO score format.'})
            
            open_accounts_count = request.POST.get('open_accounts_count', '').strip()
            credit_card_utilization = request.POST.get('credit_card_utilization', '').strip()
            debt_to_income = request.POST.get('debt_to_income', '').strip()
            created_date = request.POST.get('created_date', '').strip()
            
            open_accounts_count_int = None
            if open_accounts_count:
                try:
                    open_accounts_count_int = int(float(open_accounts_count))
                    if open_accounts_count_int < 0:
                        messages.error(request, "Open accounts count cannot be negative.")
                        return JsonResponse({'success': False, 'message': 'Open accounts count cannot be negative.'})
                except (ValueError, TypeError):
                    pass
            
            credit_card_utilization_int = None
            if credit_card_utilization:
                try:
                    credit_card_utilization_int = int(float(credit_card_utilization))
                except (ValueError, TypeError):
                    pass
            
            debt_to_income_int = None
            if debt_to_income:
                try:
                    debt_to_income_int = int(float(debt_to_income))
                except (ValueError, TypeError):
                    pass
            
            created_date_obj = None
            if created_date:
                try:
                    created_date_obj = datetime.datetime.strptime(created_date, "%m/%d/%Y").date()
                except ValueError:
                    messages.error(request, "Invalid created date format. Please use MM/DD/YYYY format.")
                    return JsonResponse({'success': False, 'message': 'Invalid created date format.'})
            
            # EXSTNGIMPL-143: pre-INSERT dedup check — reject before opening
            # the atomic block so no orphan rows can be created.
            phone_for_dedup = format_phone_for_storage(phone_raw) if phone_raw else None
            dedup_errors = _check_email_phone_duplicates(email, phone_for_dedup)
            if dedup_errors:
                field, message = dedup_errors[0]
                return JsonResponse({'success': False, 'message': message, 'field': HTML_FIELD_NAMES.get(field, field)})

            zip_dedup_errors = _check_name_address_zip_duplicates(
                first_name, last_name, address, zip_code
            )
            if zip_dedup_errors:
                field, message = zip_dedup_errors[0]
                return JsonResponse({
                    'success': False,
                    'message': message,
                    'field': HTML_FIELD_NAMES.get(field, field),
                })

            financial_status_data = extract_financial_status_data(request.POST)

            rate_error = mortgage_rate_error(financial_status_data)
            if rate_error:
                return JsonResponse({
                    'success': False,
                    'message': rate_error,
                    'field': HTML_FIELD_NAMES.get(
                        'mortgage_current_rate', 'mortgage_current_rate'
                    ),
                })

            type_field = request.POST.get('type', '').strip()
            # ISA-19: the rep's Type when they chose one; otherwise VA cash-out
            # with a VA loan date on the form, FHA cash-out without. A client
            # being created has no title or soft pull yet to say more.
            level = posted_type_to_level(type_field)
            if level is None:
                level = default_level(financial_status_data.get("va_loan_date")).level

            # ISA-12: refuse a person on the DNC list, before any row exists.
            from sales_app.suppression import gate_new_client

            dnc_blocked, dnc_message = gate_new_client(
                request,
                Users(
                    first_name=first_name,
                    last_name=last_name,
                    phone_number=phone,
                    email=email or None,
                    zip_code=zip_code,
                ),
                path="save_new_client",
            )
            if dnc_blocked:
                return JsonResponse({'success': False, 'message': dnc_message})

            with transaction.atomic():
                user = Users.objects.create(
                    first_name=first_name,
                    middle_name=middle_name if middle_name else None,
                    last_name=last_name,
                    phone_number=phone if phone else None,
                    email=email if email else None,
                    address=address if address else None,
                    state=state if state else None,
                    city=city if city else None,
                    zip_code=zip_code,
                    birth_date=birth_date_formatted,
                    fico=fico_int,
                    do_not_call=bool(dnc_message),
                )
                if fico_int is not None:
                    _log_rep_fico(user, None, fico_int, request, screen="create")
                FinancialMetrics.objects.create(
                    user=user,
                    created_date=created_date_obj,
                    open_accounts_count=open_accounts_count_int,
                    credit_card_utilization=credit_card_utilization_int,
                    debt_to_income=debt_to_income_int
                )
                # A home value typed at intake is a person's, same as one typed
                # on the edit page, and must outrank the Pre-Fi AVM. A new
                # client has no property record yet, so this looks like it does
                # not matter -- it starts mattering the moment a soft pull runs
                # for them, and then it is silently too late.
                if financial_status_data.get("home_market_value") is not None:
                    financial_status_data["home_market_value_source"] = MANUAL_SOURCE

                FinancialStatus.objects.create(
                    user=user,
                    created_at=created_date_obj or datetime.date.today(),
                    level=level,
                    **financial_status_data
                )

            # After the commit, never inside it: the client exists whatever
            # the vendor does. One budgeted title pull (the same call the
            # profile open would make), then blanks only are filled from it.
            _assign_client_owner(user, request.user, "add_client")
            _title_record, title_fill = title_autofill.fetch_and_autofill(
                user, caller=ApiCallLedger.Caller.CLIENT_CREATE
            )
            
            messages.success(request, f"User {first_name} {last_name}, financial metrics, and financial status created successfully!")
            if title_fill.count:
                messages.info(request, _autofill_message(title_fill))
            if dnc_message:
                messages.warning(request, dnc_message)
            return JsonResponse({
                'success': True, 
                'message': (
                    'User, financial metrics, and financial status created successfully!'
                    + (f' {dnc_message}' if dnc_message else '')
                ),
                'user_id': user.user_id,
                'redirect_url': f'/user/{user.user_id}/'
            })
            
        except Exception as e:
            messages.error(request, f"An error occurred while saving the user: {str(e)}")
            return JsonResponse({'success': False, 'message': f'An error occurred: {str(e)}'})
    
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})


# ---------------------------------------------------------------------------
# Quick Register (Epic 1; replaces feat/reapi-capture-quick-create's Quick
# create, which was never released)
#
# Seven fields: first name, last name, street address, ZIP (city and state come
# from it), mobile phone, email -- plus, only with QUICK_REGISTER_ATTESTED_
# CONSENT on, the rep's attestation that the borrower authorized a soft pull
# off-platform. One submit: dedup -> create (owned by the rep) -> RealEstateAPI
# PropertyDetail -> Pre-Fi against the attestation's consent record -> fill
# blanks from both -> default level -> the profile, with what ran and what is
# still missing listed at the top.
#
# Every vendor call is synchronous (target: full profile ~30 s after submit),
# attributed to the rep in api_call_ledger, and non-fatal: the client exists
# whatever a vendor does, and each step's outcome is shown, not swallowed.
#
# Consent IP: the borrower authorized off-platform, so there is no consumer IP.
# Pre-Fi accepts the attesting rep's IP as ConsentIP (relayed by Salvador,
# 2026-10-20); it is stored on the consent record as attesting_rep_ip, never
# as the consumer's ip_address, and ConsentDate is the date the borrower
# authorized, not the attestation time. See quick_register.py.
# ---------------------------------------------------------------------------


def _assign_client_owner(user, rep, source):
    """Record the rep who created this client (client_owners). Never fatal:
    the client already exists, and a missing owner row reads as unowned."""
    from sales_app.models import ClientOwner

    try:
        ClientOwner.objects.get_or_create(
            user_id=user.user_id,
            defaults={
                "owner_rep_id": rep.pk,
                "owner_username": (rep.get_username() or "")[:150],
                "source": source,
            },
        )
    except Exception:
        logger.exception("could not record the owner of client %s", user.user_id)


def _quick_register_page(request, *, form=None, errors=None, status=200):
    from sales_app import quick_register as qr
    from sales_app.models import BorrowerAuthorizationMethod

    enabled = qr.attested_consent_enabled()
    text = qr.attestation_text() if enabled else None
    return render(
        request,
        "quick_register.html",
        {
            "form": form or dict.fromkeys(qr.FIELDS + qr.ATTESTATION_FIELDS, ""),
            "errors": errors or {},
            "states": US_STATES,
            "attested_enabled": enabled,
            "attestation_text": text,
            "attestation_usable": qr.attestation_text_usable(text),
            "authorization_methods": BorrowerAuthorizationMethod.choices,
        },
        status=status,
    )


@login_required
@require_http_methods(["GET"])
def quick_register_zip_lookup(request):
    """City and state for a ZIP from our own clients. Never calls a vendor:
    it runs as the rep types. Submit falls back to AutoComplete."""
    from sales_app import quick_register as qr

    try:
        zip_code = parse_zip_for_storage(request.GET.get("zip", "").strip())
    except InvalidZipCode:
        zip_code = None
    found = qr.city_state_from_clients(zip_code) if zip_code else None
    if not found:
        return JsonResponse({"found": False})
    return JsonResponse({"found": True, "city": found[0], "state": found[1]})


@login_required
@require_http_methods(["GET", "POST"])
def quick_register(request):
    """Create a client from seven fields, then fill them from the vendors."""
    import time

    from django.urls import reverse

    from sales_app import quick_register as qr
    from sales_app.completeness.autofill import autofill_from_title
    from sales_app.completeness.budget import remaining_for_live
    from sales_app.completeness.selection import latest_financial_status
    from sales_app.completeness.store import fetch_and_store
    from sales_app.ledger_attribution import attributed_to
    from sales_app.models import ClientOwner
    from sales_app.utils.prefi.mapping import extract_fico

    if request.method == "GET":
        return _quick_register_page(request)

    started = time.monotonic()
    caller = ApiCallLedger.Caller.QUICK_REGISTER
    enabled = qr.attested_consent_enabled()
    raw = qr.raw_form(request.POST)
    cleaned, errors = qr.clean(request.POST, request.FILES, attested_enabled=enabled)

    text = None
    if cleaned is not None and cleaned.attested:
        text = qr.attestation_text()
        if not qr.attestation_text_usable(text):
            errors["attest"] = (
                "The attestation wording is not counsel-approved yet, so no soft "
                "pull can run. Clear the attestation to create the client without one."
            )

    # Dedup before anything is created or spent. Same checks as Add Client.
    if not errors:
        for field_name, message in _check_email_phone_duplicates(cleaned.email, cleaned.phone):
            errors[HTML_FIELD_NAMES.get(field_name, field_name)] = message
        for field_name, message in _check_name_address_zip_duplicates(
            cleaned.first_name, cleaned.last_name, cleaned.address, cleaned.zip5
        ):
            errors[HTML_FIELD_NAMES.get(field_name, field_name)] = message

    # City and state from the ZIP: our own clients first, then AutoComplete
    # (one ledgered call, attributed to the rep).
    if not errors:
        with attributed_to(request.user):
            where = qr.derive_city_state(
                cleaned,
                autocomplete=lambda search: _fetch_autocomplete(None, search, caller=caller),
            )
        if not where:
            errors["city"] = (
                "We could not find the city and state for this ZIP. Enter them below."
            )
        raw["city"], raw["state"] = cleaned.city, cleaned.state

    if errors:
        return _quick_register_page(request, form=raw, errors=errors, status=400)

    rep = request.user
    with transaction.atomic():
        user = Users.objects.create(
            first_name=cleaned.first_name,
            last_name=cleaned.last_name,
            phone_number=cleaned.phone,
            email=cleaned.email,
            address=cleaned.address,
            city=cleaned.city,
            state=cleaned.state,
            zip_code=cleaned.zip5,
        )
        FinancialMetrics.objects.create(user=user, created_date=today_us_eastern())
        FinancialStatus.objects.create(
            user=user,
            created_at=today_us_eastern(),
            # No evidence yet, so FHA cash-out; re-decided after the vendors.
            level=qr.default_level(user.user_id),
            new_term_with_goodloan=360,
        )
        ClientOwner.objects.create(
            user_id=user.user_id,
            owner_rep_id=rep.pk,
            owner_username=rep.get_username()[:150],
            source=qr.SOURCE,
        )

    result = qr.Result(user_id=user.user_id)
    result.add("Client created", "ok", f"Owned by {rep.get_username()}.")

    with attributed_to(rep):
        # 1. Title record (public record, no consent needed).
        try:
            if remaining_for_live() <= 0:
                result.add(
                    "Title record (RealEstateAPI)",
                    "skipped",
                    "This month's RealEstateAPI allowance is spent. The profile will "
                    "pull it when the allowance resets.",
                )
            else:
                record = fetch_and_store(user, caller=caller)
                if record is not None and record.outcome == PropertyRecord.Outcome.HIT:
                    result.add("Title record (RealEstateAPI)", "ok", "Found.")
                elif record is not None and record.outcome == PropertyRecord.Outcome.ERROR:
                    result.add(
                        "Title record (RealEstateAPI)", "failed",
                        "The title search failed. Open Property Data to retry.",
                    )
                else:
                    result.add(
                        "Title record (RealEstateAPI)", "skipped",
                        "No title record found at this address.",
                    )
        except Exception:
            logger.exception("quick register: title pull failed for %s", user.user_id)
            result.add(
                "Title record (RealEstateAPI)", "failed",
                "The title search failed. Open Property Data to retry.",
            )

        # 2. Soft pull, only against a complete rep attestation.
        if not enabled:
            result.add(
                "Soft pull (Pre-Fi)", "skipped",
                "Rep-attested soft pulls are turned off in this environment. Run the "
                "soft pull from the Soft Pull page.",
            )
        elif not cleaned.attested:
            result.add(
                "Soft pull (Pre-Fi)", "skipped",
                "No attestation, so no credit inquiry was made.",
            )
        else:
            _quick_register_soft_pull(request, user, cleaned, text, result, caller, extract_fico)

        # 3. Fill blanks from the title (after the soft pull, so the bureau's
        #    figures are in place first). Blanks only, never a balance/rate/term.
        try:
            fill = autofill_from_title(user)
            if fill.count:
                result.add("Filled from title", "ok", _autofill_message(fill))
            else:
                result.add("Filled from title", "skipped", fill.skipped_reason or "Nothing to fill.")
        except Exception:
            logger.exception("quick register: auto-fill failed for %s", user.user_id)
            result.add("Filled from title", "failed", "The title auto-fill failed.")

    # 4. Default level from the evidence the vendors returned (ISA-19 rule).
    financial_status = latest_financial_status(user)
    try:
        level = qr.default_level(user.user_id, getattr(financial_status, "va_loan_date", None))
        if financial_status is not None and financial_status.level != level:
            financial_status.level = level
            financial_status.save(update_fields=["level"])
        result.add(
            "Loan program", "ok",
            "VA cash-out (VA evidence found)." if level == qr.LEVEL_VA_CASHOUT
            else "FHA cash-out (no VA evidence yet).",
        )
    except Exception:
        logger.exception("quick register: default level failed for %s", user.user_id)
        result.add("Loan program", "failed", "Could not choose a default program.")

    user.refresh_from_db()
    result.blockers = qr.blockers(user, latest_financial_status(user))
    result.seconds = round(time.monotonic() - started, 1)
    qr.remember(request.session, result)
    return redirect(reverse("user_detail", args=[user.user_id]) + "#quickRegisterResult")


def _quick_register_soft_pull(request, user, cleaned, text, result, caller, extract_fico):
    """Store the evidence and the consent record, then run Pre-Fi against it.

    No record, no pull: if the evidence or the record cannot be stored, the
    inquiry is not made.
    """
    import uuid

    from sales_app import quick_register as qr

    name = "Soft pull (Pre-Fi)"
    # The attesting rep's IP (Pre-Fi accepts it for a rep-attested pull). Read
    # once, so the record and the vendor call can never disagree.
    rep_ip = _prefi_client_ip(request)
    try:
        evidence = (
            qr.store_evidence(user.user_id, cleaned.evidence_file)
            if cleaned.evidence_file
            else None
        )
        consent = qr.record_attestation(
            user, text, cleaned, request.user, rep_ip=rep_ip, evidence=evidence,
            request_id=uuid.uuid4().hex,
        )
    except Exception:
        logger.exception("quick register: consent evidence not stored for %s", user.user_id)
        result.add(
            name, "failed",
            "The consent evidence could not be stored, so no credit inquiry was made. "
            "Run the soft pull from the Soft Pull page.",
        )
        return

    missing = _prefi_missing_fields(user)
    if missing:  # The form requires these; belt and braces.
        result.add(name, "failed", f"Missing {', '.join(missing)}; no inquiry was made.")
        return

    pull = _run_prefi_pull(
        user,
        requested_by=request.user.get_username(),
        # The rep's IP and the BORROWER's authorization time, not the
        # attestation time (that is consent.received_at).
        consent_ip=rep_ip,
        consent_dt=cleaned.authorized_at,
        disclaimer_version=text.version,
        consent_record=consent,
        ledger_caller=caller,
    )
    if pull.error is not None:
        result.add(name, "failed", pull.error)
        return
    try:
        written, _touched = _persist_client_rows(user.user_id, pull.rows)
        fico = extract_fico(pull.data or {})
        if fico and user.fico is None:
            user.fico = fico
            user.save(update_fields=["fico"])
        result.add(
            name, "ok",
            f"{written} account{'s' if written != 1 else ''} saved"
            + (f", FICO {fico}" if fico else "")
            + ". Review them on the Soft Pull page.",
        )
    except Exception:
        logger.exception("quick register: soft-pull rows not saved for %s", user.user_id)
        result.add(
            name, "failed",
            "The soft pull ran, but its accounts could not be saved. Enter them on "
            "the Soft Pull page; do not re-run the pull.",
        )


def _non_mortgage_parts(financial_status):
    """Revolving + installment (net of student loans) + auto, as the engine sums them."""
    fs = financial_status
    return (
        float(fs.resolving_debt or 0)
        + installment_debt_excluding_student(
            {
                "installmentDebtWoStudentDebt": fs.installment_debt_wo_student_loan,
                "installmentDebt": fs.installment_debt,
                "studentLoanBalance": fs.student_loan_balance,
            }
        )
        + float(fs.auto_loan_total_balance or 0)
    )


def moved_non_mortgage_total(total_before, total_posted, parts_before, parts_after):
    """The non-mortgage total after an Edit save: moved by what its parts moved.

    services.total_non_mortgage takes min(total, revolving + installment + auto),
    so a stored total silently caps a rep's raise to any part, and the HELOC
    residual (total less parts) shrinks instead. The total moves by the parts'
    change when it is on file and the rep left it as it was; a total the rep
    typed, or none on file, is kept as posted.
    """
    if total_before is None or float(total_before) <= 0:
        return total_posted
    if total_posted is None or Decimal(str(total_posted)) != Decimal(str(total_before)):
        return total_posted
    delta = Decimal(str(round(parts_after - parts_before, 2)))
    if not delta:
        return total_posted
    return max(Decimal(str(total_before)) + delta, Decimal("0"))


@login_required
def save_user_edit_view(request, user_id):
    """Handle form submission from the new version of user_edit"""
    if request.method == 'POST':
        try:
            user = get_object_or_404(Users, pk=user_id)
            # Household-dominant (2026-10-21): what the shared fields held
            # before this save, so the ones it changes reach the partner.
            household_before = household_sync.shared_snapshot(user_id)
            
            first_name = request.POST.get('first_name', '').strip()
            middle_name = request.POST.get('middle_name', '').strip()
            last_name = request.POST.get('last_name', '').strip()
            phone_raw = request.POST.get('phone', '').strip()
            email = request.POST.get('email', '').strip()
            address = request.POST.get('address', '').strip()
            state = request.POST.get('state', '').strip()
            city = request.POST.get('city', '').strip()
            zip_code = request.POST.get('zip', '').strip()
            birth_date = request.POST.get('birth_date', '').strip()
            fico = request.POST.get('fico', '').strip()
            spouse_name = request.POST.get('spouse_name', '').strip()
            
            phone = format_phone_for_storage(phone_raw) if phone_raw else None
            
            if not first_name or not last_name:
                messages.error(request, "First name and last name are required.")
                return JsonResponse({'success': False, 'message': 'First name and last name are required.'})

            try:
                zip_code = parse_zip_for_storage(zip_code)
            except InvalidZipCode:
                messages.error(request, "ZIP code must be exactly 5 digits.")
                return JsonResponse({
                    'success': False,
                    'message': 'ZIP code must be exactly 5 digits.',
                    'field': 'zip',
                })

            # EXSTNGIMPL-143: pre-UPDATE dedup check — exclude self so a
            # re-save of unchanged email/phone is never flagged as a collision.
            phone_for_dedup = format_phone_for_storage(phone_raw) if phone_raw else None
            dedup_errors = _check_email_phone_duplicates(email, phone_for_dedup, exclude_user_id=user_id)
            if dedup_errors:
                field, message = dedup_errors[0]
                return JsonResponse({'success': False, 'message': message, 'field': HTML_FIELD_NAMES.get(field, field)})

            zip_dedup_errors = _check_name_address_zip_duplicates(
                first_name, last_name, address, zip_code, exclude_user_id=user_id
            )
            if zip_dedup_errors:
                field, message = zip_dedup_errors[0]
                return JsonResponse({
                    'success': False,
                    'message': message,
                    'field': HTML_FIELD_NAMES.get(field, field),
                })

            # EXSTNGIMPL-160: checked here, with the other pre-write
            # validation, because this view saves FinancialMetrics before it
            # reaches the financial status block and is not wrapped in a
            # transaction -- rejecting later would leave the edit half applied.
            rate_error = mortgage_rate_error(
                extract_financial_status_data(request.POST)
            )
            if rate_error:
                return JsonResponse({
                    'success': False,
                    'message': rate_error,
                    'field': 'mortgage_current_rate',
                })

            birth_date_formatted = None
            if birth_date:
                try:
                    date_obj = datetime.datetime.strptime(birth_date, "%m/%Y")
                    birth_date_formatted = date_obj.strftime("%Y%m")
                except ValueError:
                    messages.error(request, "Invalid birth date format. Please use MM/YYYY format.")
                    return JsonResponse({'success': False, 'message': 'Invalid birth date format.'})

            fico_int = None
            if fico:
                try:
                    fico_int = int(fico)
                    if fico_int < 300 or fico_int > 850:
                        messages.error(request, "FICO score must be between 300 and 850.")
                        return JsonResponse({'success': False, 'message': 'FICO score must be between 300 and 850.'})
                except ValueError:
                    messages.error(request, "Invalid FICO score format.")
                    return JsonResponse({'success': False, 'message': 'Invalid FICO score format.'})

            user.first_name = first_name
            user.middle_name = middle_name if middle_name else None
            user.last_name = last_name
            user.phone_number = phone if phone else None
            user.email = email if email else None
            user.address = address if address else None
            user.state = state if state else None
            user.city = city if city else None
            user.zip_code = zip_code
            if birth_date_formatted:
                user.birth_date = birth_date_formatted
            old_fico = user.fico
            if fico_int is not None:
                user.fico = fico_int
            user.save()
            if fico_int is not None and fico_int != old_fico:
                # Dated, so a later soft pull knows this entry is the newer
                # score until it runs (fico_sync precedence).
                _log_rep_fico(user, old_fico, fico_int, request, screen="edit")
            
            open_accounts_count = request.POST.get('open_accounts_count', '').strip()
            credit_card_utilization = request.POST.get('credit_card_utilization', '').strip()
            debt_to_income = request.POST.get('debt_to_income', '').strip()
            
            open_accounts_count_int = None
            if open_accounts_count:
                try:
                    open_accounts_count_int = int(float(open_accounts_count))
                except (ValueError, TypeError):
                    pass
            
            credit_card_utilization_int = None
            if credit_card_utilization:
                try:
                    credit_card_utilization_int = int(float(credit_card_utilization))
                except (ValueError, TypeError):
                    pass
            
            debt_to_income_int = None
            if debt_to_income:
                try:
                    debt_to_income_int = int(float(debt_to_income))
                except (ValueError, TypeError):
                    pass
            
            financial_metrics, created = FinancialMetrics.objects.get_or_create(user=user)

            financial_metrics.open_accounts_count = open_accounts_count_int
            financial_metrics.credit_card_utilization = credit_card_utilization_int
            financial_metrics.debt_to_income = debt_to_income_int
            financial_metrics.save()

            financial_status_data = extract_financial_status_data(request.POST)

            type_field = request.POST.get('type', '').strip()
            # EXSTNGIMPL-325 item 6, Zaur: "In scope, fix it here."
            #
            # None when the rep did not choose a type -- which the edit form
            # posts routinely, because its Type selector opens on a blank
            # "Select Type" and marks nothing selected for a client whose
            # stored level has no portal type. Running that through
            # type_field_to_level rewrote the level to the default on EVERY
            # save, touched or not. See posted_type_to_level.
            posted_level = posted_type_to_level(type_field)

            # NOT get_or_create: 3,271 production clients carry more than
            # one financial_status row (6,874 rows, up to 5 on one client),
            # and get_or_create raises MultipleObjectsReturned for every one
            # of them. The except below swallows it into a generic "an error
            # occurred" and the rep's edit is lost.
            #
            # The newest row wins -- owner decision 2026-08-17, "it must show
            # new data" -- which is the row the edit page above now renders.
            # Read and write have to name the same row or a rep edits one and
            # saves another; for all 3,271 of those clients the newest row and
            # the lowest-id row .first() used to return are different rows.
            financial_status = latest_financial_status(user)
            if financial_status is None:
                financial_status = FinancialStatus(user=user)

            if posted_level is not None:
                financial_status.level = posted_level
            elif financial_status.level is None:
                # A brand-new row -- or one stored without a level -- still
                # needs one. Only here does the default apply on this path:
                # there is no stored level to preserve. ISA-19: from the VA
                # evidence (the date being saved, else the stored one, then
                # title and soft pull), never a fixed level.
                financial_status.level = default_level(
                    financial_status_data.get("va_loan_date") or financial_status.va_loan_date,
                    user.user_id,
                ).level
            
            # Read before the loop below overwrites it -- the comparison after
            # it needs the value as STORED, not the one just assigned.
            home_value_before = financial_status.home_market_value
            title_columns_before = {
                column: getattr(financial_status, column)
                for column, _key in TITLE_FILL_FIELDS.values()
            }
            title_filled = _confirmed_title_fill(user, request.POST)
            spouse_before = financial_status.wife_husband_names
            autofill_before = title_autofill.snapshot(financial_status)
            property_before = household_property.snapshot(financial_status)
            non_mortgage_total_before = financial_status.non_mortgage_heloc_balances
            non_mortgage_parts_before = _non_mortgage_parts(financial_status)

            for field_name, field_value in financial_status_data.items():
                if hasattr(financial_status, field_name):
                    setattr(financial_status, field_name, field_value)

            # The bureau's non-mortgage total caps revolving + installment +
            # auto (services.total_non_mortgage), so a rep's change to them
            # moved nothing. It moves with them, unless the rep set it too.
            financial_status.non_mortgage_heloc_balances = moved_non_mortgage_total(
                non_mortgage_total_before,
                financial_status.non_mortgage_heloc_balances,
                non_mortgage_parts_before,
                _non_mortgage_parts(financial_status),
            )

            # A home value posted from this form was typed by a person, and a
            # typed value beats the Pre-Fi AVM. Without the marker the write
            # lands in the column and every figure keeps using the vendor's
            # number -- the edit looks saved and changes nothing.
            #
            # EXSTNGIMPL-325: only when it actually CHANGED. The form re-posts
            # every field it rendered, so a rep who opens the page and presses
            # Save without touching anything posts the vendor's own AVM figure
            # straight back -- and stamping that marked it as hand-typed,
            # outranking the AVM from then on. The client's home value then
            # silently stopped tracking Pre-Fi refreshes, with nothing on the
            # page to show it. Same shape as the blank Type selector rewriting
            # the level on save: a field nobody touched, changed by saving.
            #
            # Nor when it came from the title record: that figure is a vendor
            # estimate too, not a person's, and must not outrank Pre-Fi.
            posted_home_value = financial_status_data.get("home_market_value")
            if (
                posted_home_value is not None
                and posted_home_value != home_value_before
                and "home_market_value" not in title_filled
            ):
                financial_status.home_market_value_source = MANUAL_SOURCE

            if not financial_status.new_term_with_goodloan:
                financial_status.new_term_with_goodloan = 360

            # created_at is NOT NULL with no database default and the form
            # only sometimes posts it, so a brand-new row needs one or the
            # save fails. Eastern, not date.today(): on a UTC server the plain
            # date rolls over at 7pm Eastern, in the middle of calling hours.
            if not financial_status.created_at:
                financial_status.created_at = today_us_eastern()

            financial_status.save()
            _record_title_fill_provenance(
                user, financial_status, title_filled, title_columns_before
            )
            # A value the create-time auto-fill took from the title is the
            # rep's once they change it; its "public record" dot must go.
            title_autofill.forget_changed(user, financial_status, autofill_before)
            # EXSTNGIMPL-395: a Spouse Name the rep changed by hand outranks
            # the title on its next fetch. Only a real change counts -- the
            # form re-posts every field, stripped, so an untouched save must
            # not take the value away from the title sync.
            if (financial_status.wife_husband_names or "").strip() != (
                spouse_before or ""
            ).strip():
                spouse_sync.mark_spouse_rep_edited(user, financial_status)

            # The linked co-borrower shares this house, so the
            # house figures changed here go onto their file too. This client's
            # save is already done: a failure here is reported as exactly that,
            # never as the edit failing.
            copied_message = ""
            try:
                with transaction.atomic():
                    copied_message = _copy_property_to_partner(
                        user,
                        household_property.changes_between(
                            property_before,
                            household_property.snapshot(financial_status),
                        ),
                        edited_by=request.user.username,
                        screen="edit",
                    )
            except Exception:
                logger.exception("Edit page: copying house figures from user %s failed", user_id)
                copied_message = (
                    "The co-borrower's file could not be updated with the same "
                    "house figures. Edit their file to match."
                )
            if copied_message:
                messages.info(request, copied_message)
            household_sync.sync_after_save(
                user.user_id, household_before, request.user.get_username(), "client_edit"
            )

            messages.success(request, f"User {first_name} {last_name} updated successfully!")
            return JsonResponse({
                'success': True, 
                'message': ' '.join(
                    part for part in ('User updated successfully!', copied_message) if part
                ),
                'user_id': user.user_id,
                'redirect_url': f'/user/{user.user_id}/'
            })
            
        except Exception as e:
            messages.error(request, f"An error occurred while updating the user: {str(e)}")
            return JsonResponse({'success': False, 'message': f'An error occurred: {str(e)}'})
    
    return JsonResponse({'success': False, 'message': 'Invalid request method.'})


# ISA-01. A bulk job renders inside the web worker that accepted it, and
# gunicorn serves this app with 3 workers x 2 threads (Procfile), so the pool
# size is not the caller's to choose. A larger pool starves page requests.
BULK_PDF_MAX_WORKERS = 4

# Job ownership lives under its own cache key: the background threads replace
# the job record wholesale on every progress write. It also outlives that
# record, whose one-hour timeout restarts with each write.
BULK_PDF_OWNER_TIMEOUT = 6 * 60 * 60


def _bulk_pdf_worker_count(raw):
    """Pool size for a bulk job: the requested size clamped to 1..BULK_PDF_MAX_WORKERS.

    A missing or non-numeric value gets the maximum, which is what the old
    default of 8 meant in practice.
    """
    try:
        requested = int(raw)
    except (TypeError, ValueError):
        return BULK_PDF_MAX_WORKERS
    return max(1, min(requested, BULK_PDF_MAX_WORKERS))


def _bulk_pdf_owner_key(job_id):
    return f"bulk_pdf_job_owner_{job_id}"


@login_required
@permission_required('auth_app.can_access_bulk_pdf_generation', raise_exception=True)
def bulk_pdf_generation_view(request):
    """View for bulk PDF generation interface."""
    
    if request.method == 'POST':
        # Handle file upload and PDF generation
        return handle_bulk_pdf_generation(request)
    
    return render(request, 'bulk_pdf_generation.html')


def _process_bulk_pdf_generation_zip_background(job_id, user_ids, pdf_type, batch_id, scheme, host, max_workers):
    """Background processing function for bulk PDF generation (ZIP download)."""
    import threading
    import csv
    import os
    import tempfile
    import zipfile
    import io
    import base64
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from datetime import datetime
    from .utils.pdf_utils import outline_pdf_bytes, prepare_book_context, sanitize_filename
    
    try:
        class MockRequest:
            def __init__(self, scheme, host):
                self.scheme = scheme
                self._host = host
            
            def get_host(self):
                return self._host
            
            def build_absolute_uri(self, path='/'):
                if not path.startswith('/'):
                    path = '/' + path
                return f"{self.scheme}://{self._host}{path}"
        
        mock_request = MockRequest(scheme, host)
        
        cache.set(f"bulk_pdf_job_{job_id}", {
            'status': 'processing',
            'progress': 0,
            'total': len(user_ids),
            'progress_percent': 0,
            'batch_id': batch_id
        }, timeout=3600)
        
        logger.info(f"Background ZIP processing started for job {job_id}, batch {batch_id}")
        
        logger.info("Batch fetching all users from database...")
        users_dict = {
            user.user_id: user 
            for user in Users.objects.filter(user_id__in=user_ids)
                .prefetch_related("financialstatus_set")
        }
        logger.info(f"Fetched {len(users_dict)} users from database")

        # ISA-12: nobody on the DNC list gets a mail piece. They are dropped
        # before any PDF is built and reported back in the result.
        from sales_app.suppression import MAIL, partition_contactable, suppressed_csv

        requested_count = len(user_ids)
        _, suppressed = partition_contactable(
            users_dict.values(), channel=MAIL, path="bulk_pdf_zip"
        )
        suppressed_ids = {u.user_id for u, _ in suppressed}
        for suppressed_id in suppressed_ids:
            del users_dict[suppressed_id]
        user_ids = [uid for uid in user_ids if uid not in suppressed_ids]
        
        logger.info("Batch fetching all FinancialMetrics from database...")
        financial_metrics_dict = {}
        financial_metrics_list = FinancialMetrics.objects.filter(user_id__in=user_ids).order_by('user_id', 'metrics_id')
        for metrics in financial_metrics_list:
            if metrics.user_id not in financial_metrics_dict:
                financial_metrics_dict[metrics.user_id] = []
            financial_metrics_dict[metrics.user_id].append(metrics)
        logger.info(f"Fetched FinancialMetrics for {len(financial_metrics_dict)} users")
        
        financial_status_dict = {}
        for user in users_dict.values():
            # Newest row, not lowest id. .first() on an unordered queryset
            # falls back to order_by('pk') and hands back the OLDEST row, and
            # it does so with a fresh query per user -- discarding the
            # prefetch above. latest_financial_status sorts the prefetched
            # rows in Python.
            financial_status = latest_financial_status(user)
            if financial_status:
                financial_status_dict[user.user_id] = financial_status
        # Every client's unticked accounts in one query, not one per worker.
        unticked_by_pair = get_soft_pull_unchecked_totals_bulk(
            (uid, fs.financial_status_id) for uid, fs in financial_status_dict.items()
        )
        
        successful_generations = []
        failed_generations = []
        user_data = {}
        lock = threading.Lock()
        
        logger.info(f"Using {max_workers} parallel workers for PDF generation")
        
        def process_user(user_id):
            """Process a single user - runs in parallel"""
            try:
                user = users_dict.get(user_id)
                if not user:
                    return (user_id, False, "User not found")
                
                financial_status = financial_status_dict.get(user_id)
                user_metrics = financial_metrics_dict.get(user_id, [])
                
                with lock:
                    user_data[user_id] = {
                        'first_name': user.first_name,
                        'last_name': user.last_name,
                        'address': user.address,
                        'city': user.city,
                        'state': user.state,
                        # EXSTNGIMPL-325 B8: store the display form, not the
                        # raw integer column. Both readers of this dict format
                        # it anyway and format_zip_code is idempotent, so this
                        # changes no output -- it stops the dict itself being a
                        # trap for the next person who reads it expecting a
                        # usable ZIP.
                        'zip_code': format_zip_code(user.zip_code)
                    }
                
                pdf_result = generate_pdf_for_user_web_optimized(
                    user, financial_status, user_metrics, pdf_type, mock_request,
                    unticked_totals=(
                        unticked_by_pair.get((user_id, financial_status.financial_status_id))
                        if financial_status else None
                    ),
                )
                
                if pdf_result and pdf_result[0]:
                    if isinstance(pdf_result, list):
                        pdf_files = pdf_result
                    else:
                        pdf_files = [pdf_result]
                    
                    processed_files = []
                    for pdf_file in pdf_files:
                        if pdf_file and len(pdf_file) == 2:
                            filename, pdf_bytes = pdf_file
                            processed_files.append({
                                'user_id': user_id,
                                'pdf_type': pdf_type,
                                'filename': filename,
                                'pdf_bytes': pdf_bytes,
                                'generated_at': datetime.now().isoformat()
                            })
                        else:
                            return (user_id, False, "Invalid PDF file format")
                    
                    return (user_id, True, processed_files)
                else:
                    return (user_id, False, "PDF generation failed")
                    
            except Exception as e:
                logger.error(f"Error processing user {user_id}: {str(e)}")
                return (user_id, False, str(e))
        
        logger.info(f"Starting parallel processing of {len(user_ids)} users...")
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_user = {
                executor.submit(process_user, user_id): user_id 
                for user_id in user_ids
            }
            
            completed = 0
            for future in as_completed(future_to_user):
                completed += 1
                
                progress_pct = int((completed / len(user_ids)) * 100)
                cache.set(f"bulk_pdf_job_{job_id}", {
                    'status': 'processing',
                    'progress': completed,
                    'total': len(user_ids),
                    'progress_percent': progress_pct,
                    'batch_id': batch_id
                }, timeout=3600)
                
                if completed % 100 == 0:
                    logger.info(f"Progress: {completed}/{len(user_ids)} users processed")
                
                user_id, success, data = future.result()
                if success:
                    with lock:
                        successful_generations.extend(data)
                else:
                    with lock:
                        failed_generations.append((user_id, data))
        
        logger.info(f"Parallel processing completed. Successful: {len(successful_generations)}, Failed: {len(failed_generations)}")
        
        logger.info(f"Creating ZIP file with {len(successful_generations)} successful PDFs")
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            for record in successful_generations:
                zip_file.writestr(record['filename'], record['pdf_bytes'])
            
            csv_buffer = io.StringIO()
            fieldnames = ['id', 'first_name', 'last_name', 'address', 'city', 'state', 'zip']
            writer = csv.DictWriter(csv_buffer, fieldnames=fieldnames)
            writer.writeheader()
            for user_id, data in user_data.items():
                writer.writerow({
                    'id': user_id,
                    'first_name': data.get('first_name', ''),
                    'last_name': data.get('last_name', ''),
                    'address': data.get('address', ''),
                    'city': data.get('city', ''),
                    'state': data.get('state', ''),
                    'zip': format_zip_code(data.get('zip_code', ''))
                })
            zip_file.writestr('clients_list.csv', csv_buffer.getvalue().encode('utf-8'))
            if suppressed:
                zip_file.writestr(
                    'suppressed_dnc.csv', suppressed_csv(suppressed).encode('utf-8')
                )
        
        zip_content = zip_buffer.getvalue()
        logger.info(f"ZIP file created, size: {len(zip_content)} bytes")
        
        grouped_generations = {}
        for record in successful_generations:
            user_id = record['user_id']
            if user_id not in grouped_generations:
                grouped_generations[user_id] = {
                    'user_id': user_id,
                    'pdf_type': record['pdf_type'],
                    'generated_at': record['generated_at']
                }
        
        unique_successful_users = len(grouped_generations)
        total_pdf_files = len(successful_generations)
        
        zip_base64 = base64.b64encode(zip_content).decode('utf-8')
        
        result = {
            'status': 'completed',
            'success': True,
            'batch_id': batch_id,
            'total_processed': requested_count,
            'suppressed_count': len(suppressed),
            'suppressed': [
                {'user_id': u.user_id, 'first_name': u.first_name,
                 'last_name': u.last_name, 'reason': reason}
                for u, reason in suppressed
            ],
            'successful_count': unique_successful_users,
            'total_pdf_files': total_pdf_files,
            'failed_count': len(failed_generations),
            'zip_filename': f"{batch_id}.zip",
            'zip_data': zip_base64,
            'message': f'Successfully processed {unique_successful_users} out of {requested_count} users ({total_pdf_files} PDF files). {len(suppressed)} skipped as Do Not Call. ZIP file ready for download.',
            'progress': len(user_ids),
            'total': len(user_ids),
            'progress_percent': 100
        }
        
        cache.set(f"bulk_pdf_job_{job_id}", result, timeout=3600)
        logger.info(f"ZIP generation completed. Job ID: {job_id}, Batch ID: {batch_id}, Users: {unique_successful_users}/{len(user_ids)}, PDF Files: {total_pdf_files}, Failed: {len(failed_generations)}")
        
    except Exception as e:
        logger.error(f"Error in background ZIP processing for job {job_id}: {str(e)}")
        cache.set(f"bulk_pdf_job_{job_id}", {
            'status': 'failed',
            'error': str(e),
            'batch_id': batch_id
        }, timeout=3600)


def handle_bulk_pdf_generation(request):
    """Handle the bulk PDF generation process (async with polling)."""
    import csv
    import threading
    import uuid
    from datetime import datetime
    from django.http import JsonResponse
    from .utils.s3_utils import generate_batch_id
    
    logger.info("Starting bulk PDF generation process (ZIP download)")
    
    try:
        csv_file = request.FILES.get('csv_file')
        pdf_type = request.POST.get('pdf_type', 'book')
        
        logger.info(f"Received CSV file: {csv_file}, PDF type: {pdf_type}")
        
        if not csv_file:
            return JsonResponse({'error': 'Please select a CSV file.'}, status=400)
        
        user_ids = []
        try:
            file_content = csv_file.read().decode('utf-8')
            csv_reader = csv.DictReader(file_content.splitlines())
            
            for row in csv_reader:
                user_id = row.get('user_id', '').strip()
                if user_id and user_id.isdigit():
                    user_ids.append(int(user_id))
        except Exception as e:
            return JsonResponse({'error': f'Error reading CSV file: {str(e)}'}, status=400)
        
        if not user_ids:
            return JsonResponse({'error': 'No valid user IDs found in CSV file.'}, status=400)
        
        logger.info(f"Found {len(user_ids)} user IDs")
        
        batch_id = generate_batch_id(pdf_type, len(user_ids))
        job_id = str(uuid.uuid4())
        
        scheme = request.scheme if hasattr(request, 'scheme') else 'https'
        host = request.get_host() if hasattr(request, 'get_host') else request.META.get('HTTP_HOST', 'localhost')
        max_workers = _bulk_pdf_worker_count(request.POST.get('max_workers'))
        
        cache.set(f"bulk_pdf_job_{job_id}", {
            'status': 'queued',
            'progress': 0,
            'total': len(user_ids),
            'progress_percent': 0,
            'batch_id': batch_id
        }, timeout=3600)
        cache.set(_bulk_pdf_owner_key(job_id), request.user.pk, timeout=BULK_PDF_OWNER_TIMEOUT)
        
        background_thread = threading.Thread(
            target=_process_bulk_pdf_generation_zip_background,
            args=(job_id, user_ids, pdf_type, batch_id, scheme, host, max_workers)
        )
        background_thread.start()
        
        result = {
            'success': True,
            'job_id': job_id,
            'batch_id': batch_id,
            'status': 'queued',
            'total_processed': len(user_ids),
            'message': f'Bulk PDF generation started. Processing {len(user_ids)} users. Use job_id to check status.'
        }
        
        logger.info(f"ZIP generation queued. Job ID: {job_id}, Batch ID: {batch_id}, Users: {len(user_ids)}")
        return JsonResponse(result)
        
    except Exception as e:
        logger.error(f"Unexpected error in ZIP bulk generation: {str(e)}")
        return JsonResponse({'error': f'An unexpected error occurred: {str(e)}'}, status=500)


def _process_bulk_pdf_generation_s3_background(job_id, user_ids, pdf_type, batch_id, scheme, host, max_workers):
    """Background processing function for bulk PDF generation."""
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from datetime import datetime
    from .utils.s3_utils import (
        s3_manager, generate_s3_key, generate_batch_folder_key, 
        create_batch_summary_csv
    )
    
    try:
        class MockRequest:
            def __init__(self, scheme, host):
                self.scheme = scheme
                self._host = host
            
            def get_host(self):
                return self._host
            
            def build_absolute_uri(self, path='/'):
                if not path.startswith('/'):
                    path = '/' + path
                return f"{self.scheme}://{self._host}{path}"
        
        mock_request = MockRequest(scheme, host)
        
        cache.set(f"bulk_pdf_job_{job_id}", {
            'status': 'processing',
            'progress': 0,
            'total': len(user_ids),
            'progress_percent': 0,
            'batch_id': batch_id
        }, timeout=3600)
        
        logger.info(f"Background processing started for job {job_id}, batch {batch_id}")
        
        logger.info("Batch fetching all users from database...")
        users_dict = {
            user.user_id: user 
            for user in Users.objects.filter(user_id__in=user_ids)
                .prefetch_related("financialstatus_set")
        }
        logger.info(f"Fetched {len(users_dict)} users from database")

        # ISA-12: nobody on the DNC list gets a mail piece. They are dropped
        # before any PDF is built and reported back in the result.
        from sales_app.suppression import MAIL, partition_contactable, suppressed_csv

        requested_count = len(user_ids)
        _, suppressed = partition_contactable(
            users_dict.values(), channel=MAIL, path="bulk_pdf_s3"
        )
        suppressed_ids = {u.user_id for u, _ in suppressed}
        for suppressed_id in suppressed_ids:
            del users_dict[suppressed_id]
        user_ids = [uid for uid in user_ids if uid not in suppressed_ids]
        
        logger.info("Batch fetching all FinancialMetrics from database...")
        financial_metrics_dict = {}
        financial_metrics_list = FinancialMetrics.objects.filter(user_id__in=user_ids).order_by('user_id', 'metrics_id')
        for metrics in financial_metrics_list:
            if metrics.user_id not in financial_metrics_dict:
                financial_metrics_dict[metrics.user_id] = []
            financial_metrics_dict[metrics.user_id].append(metrics)
        logger.info(f"Fetched FinancialMetrics for {len(financial_metrics_dict)} users")
        
        financial_status_dict = {}
        for user in users_dict.values():
            # Newest row, not lowest id. .first() on an unordered queryset
            # falls back to order_by('pk') and hands back the OLDEST row, and
            # it does so with a fresh query per user -- discarding the
            # prefetch above. latest_financial_status sorts the prefetched
            # rows in Python.
            financial_status = latest_financial_status(user)
            if financial_status:
                financial_status_dict[user.user_id] = financial_status
        # Every client's unticked accounts in one query, not one per worker.
        unticked_by_pair = get_soft_pull_unchecked_totals_bulk(
            (uid, fs.financial_status_id) for uid, fs in financial_status_dict.items()
        )
        
        successful_generations = []
        failed_generations = []
        user_data = {} 
        lock = threading.Lock() 
        
        logger.info(f"Using {max_workers} parallel workers for PDF generation")
        
        def process_user(user_id):
            """Process a single user - runs in parallel"""
            try:
                user = users_dict.get(user_id)
                if not user:
                    return (user_id, False, "User not found")
                
                financial_status = financial_status_dict.get(user_id)
                user_metrics = financial_metrics_dict.get(user_id, [])
                
                with lock:
                    user_data[user_id] = {
                        'first_name': user.first_name,
                        'last_name': user.last_name,
                        'address': user.address,
                        'city': user.city,
                        'state': user.state,
                        # EXSTNGIMPL-325 B8: store the display form, not the
                        # raw integer column. Both readers of this dict format
                        # it anyway and format_zip_code is idempotent, so this
                        # changes no output -- it stops the dict itself being a
                        # trap for the next person who reads it expecting a
                        # usable ZIP.
                        'zip_code': format_zip_code(user.zip_code)
                    }
                
                pdf_result = generate_pdf_for_user_web_optimized(
                    user, financial_status, user_metrics, pdf_type, mock_request,
                    unticked_totals=(
                        unticked_by_pair.get((user_id, financial_status.financial_status_id))
                        if financial_status else None
                    ),
                )
                
                if pdf_result and pdf_result[0]:
                    if isinstance(pdf_result, list):
                        pdf_files = pdf_result
                    else:
                        pdf_files = [pdf_result]
                    
                    processed_files = []
                    for pdf_file in pdf_files:
                        if pdf_file and len(pdf_file) == 2:
                            filename, pdf_bytes = pdf_file
                            
                            # Outline fonts (CPU-intensive, but parallelized now)
                            outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
                            
                            # Generate S3 key
                            s3_key = generate_s3_key(user_id, pdf_type, batch_id, filename)
                            
                            # Upload to S3
                            upload_success = s3_manager.upload_pdf_to_s3(outlined_pdf_bytes, s3_key)
                            
                            if upload_success:
                                processed_files.append({
                                    'user_id': user_id,
                                    'pdf_type': pdf_type,
                                    's3_key': s3_key,
                                    'filename': filename,
                                    'generated_at': datetime.now().isoformat()
                                })
                            else:
                                return (user_id, False, f"Failed to upload {filename} to S3")
                        else:
                            return (user_id, False, "Invalid PDF file format")
                    
                    return (user_id, True, processed_files)
                else:
                    return (user_id, False, "PDF generation failed")
                    
            except Exception as e:
                logger.error(f"Error processing user {user_id}: {str(e)}")
                return (user_id, False, str(e))
        
        logger.info(f"Starting parallel processing of {len(user_ids)} users...")
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_user = {
                executor.submit(process_user, user_id): user_id 
                for user_id in user_ids
            }
            
            completed = 0
            for future in as_completed(future_to_user):
                completed += 1
                
                progress_pct = int((completed / len(user_ids)) * 100)
                cache.set(f"bulk_pdf_job_{job_id}", {
                    'status': 'processing',
                    'progress': completed,
                    'total': len(user_ids),
                    'progress_percent': progress_pct,
                    'batch_id': batch_id
                }, timeout=3600)
                
                if completed % 100 == 0:
                    logger.info(f"Progress: {completed}/{len(user_ids)} users processed")
                
                user_id, success, data = future.result()
                if success:
                    with lock:
                        successful_generations.extend(data)
                else:
                    with lock:
                        failed_generations.append((user_id, data))
        
        logger.info(f"Parallel processing completed. Successful: {len(successful_generations)}, Failed: {len(failed_generations)}")
        
        grouped_generations = {}
        for record in successful_generations:
            user_id = record['user_id']
            if user_id not in grouped_generations:
                grouped_generations[user_id] = {
                    'user_id': user_id,
                    'pdf_type': record['pdf_type'],
                    's3_key': record['s3_key'],
                    'filename': record['filename'],
                    'generated_at': record['generated_at'],
                    'all_files': []
                }
            grouped_generations[user_id]['all_files'].append({
                's3_key': record['s3_key'],
                'filename': record['filename']
            })
        
        grouped_successful_generations = list(grouped_generations.values())
        
        summary_csv = create_batch_summary_csv(grouped_successful_generations, failed_generations, batch_id, user_data)
        summary_s3_key = f"{generate_batch_folder_key(batch_id)}clients_list.csv"
        
        if not s3_manager.upload_csv_to_s3(summary_csv, summary_s3_key):
            logger.error(f"Failed to upload batch summary to S3: {summary_s3_key}")
        
        suppressed_csv_url = None
        if suppressed:
            suppressed_s3_key = f"{generate_batch_folder_key(batch_id)}suppressed_dnc.csv"
            if s3_manager.upload_csv_to_s3(suppressed_csv(suppressed), suppressed_s3_key):
                suppressed_csv_url = s3_manager.generate_presigned_url(suppressed_s3_key)
            else:
                logger.error(f"Failed to upload DNC suppression list to S3: {suppressed_s3_key}")

        download_links = []
        for record in successful_generations:
            url = s3_manager.generate_presigned_url(record['s3_key'])
            if url:
                download_links.append({
                    'user_id': record['user_id'],
                    'filename': record['filename'],
                    'download_url': url
                })
        
        unique_successful_users = len(grouped_generations)
        total_pdf_files = len(successful_generations)
        
        result = {
            'status': 'completed',
            'success': True,
            'batch_id': batch_id,
            'total_processed': requested_count,
            'suppressed_count': len(suppressed),
            'suppressed': [
                {'user_id': u.user_id, 'first_name': u.first_name,
                 'last_name': u.last_name, 'reason': reason}
                for u, reason in suppressed
            ],
            'successful_count': unique_successful_users,
            'total_pdf_files': total_pdf_files,
            'failed_count': len(failed_generations),
            'download_links': download_links,
            'summary_csv_url': s3_manager.generate_presigned_url(summary_s3_key) if summary_s3_key else None,
            'suppressed_csv_url': suppressed_csv_url,
            'message': f'Successfully processed {unique_successful_users} out of {requested_count} users ({total_pdf_files} PDF files). {len(suppressed)} skipped as Do Not Call. Files uploaded to S3.',
            'progress': len(user_ids),
            'total': len(user_ids),
            'progress_percent': 100
        }
        
        cache.set(f"bulk_pdf_job_{job_id}", result, timeout=3600)
        logger.info(f"Bulk generation completed. Job ID: {job_id}, Batch ID: {batch_id}, Users: {unique_successful_users}/{len(user_ids)}, PDF Files: {total_pdf_files}, Failed: {len(failed_generations)}")
        
    except Exception as e:
        logger.error(f"Error in background processing for job {job_id}: {str(e)}")
        cache.set(f"bulk_pdf_job_{job_id}", {
            'status': 'failed',
            'error': str(e),
            'batch_id': batch_id
        }, timeout=3600)


@login_required
@permission_required('auth_app.can_access_bulk_pdf_generation', raise_exception=True)
@require_POST
def handle_bulk_pdf_generation_s3(request):
    """
    Handle the bulk PDF generation process with S3 upload (async).
    """
    import csv
    import threading
    import uuid
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from datetime import datetime
    from django.http import JsonResponse
    from django.conf import settings
    from .utils.s3_utils import (
        s3_manager, generate_s3_key, generate_batch_folder_key, 
        create_batch_summary_csv, generate_batch_id
    )
    from .utils.pdf_utils import outline_pdf_bytes
    
    logger.info("Starting S3-based bulk PDF generation process")
    
    if not settings.AWS_STORAGE_BUCKET_NAME:
        return JsonResponse({'error': 'S3 bucket not configured. Please set AWS_STORAGE_BUCKET_NAME in settings.'}, status=500)
    
    try:
        # Get uploaded file
        csv_file = request.FILES.get('csv_file')
        pdf_type = request.POST.get('pdf_type', 'book')
        
        logger.info(f"Received CSV file: {csv_file}, PDF type: {pdf_type}")
        
        if not csv_file:
            return JsonResponse({'error': 'Please select a CSV file.'}, status=400)
        
        # Read user IDs from CSV
        user_ids = []
        try:
            file_content = csv_file.read().decode('utf-8')
            csv_reader = csv.DictReader(file_content.splitlines())
            
            for row in csv_reader:
                user_id = row.get('user_id', '').strip()
                if user_id and user_id.isdigit():
                    user_ids.append(int(user_id))
        except Exception as e:
            return JsonResponse({'error': f'Error reading CSV file: {str(e)}'}, status=400)
        
        if not user_ids:
            return JsonResponse({'error': 'No valid user IDs found in CSV file.'}, status=400)
        
        logger.info(f"Found {len(user_ids)} user IDs")
        
        batch_id = generate_batch_id(pdf_type, len(user_ids))
        job_id = str(uuid.uuid4())
        
        scheme = request.scheme if hasattr(request, 'scheme') else 'https'
        host = request.get_host() if hasattr(request, 'get_host') else request.META.get('HTTP_HOST', 'localhost')
        max_workers = _bulk_pdf_worker_count(request.POST.get('max_workers'))
        
        cache.set(f"bulk_pdf_job_{job_id}", {
            'status': 'queued',
            'progress': 0,
            'total': len(user_ids),
            'progress_percent': 0,
            'batch_id': batch_id
        }, timeout=3600)
        cache.set(_bulk_pdf_owner_key(job_id), request.user.pk, timeout=BULK_PDF_OWNER_TIMEOUT)
        
        background_thread = threading.Thread(
            target=_process_bulk_pdf_generation_s3_background,
            args=(job_id, user_ids, pdf_type, batch_id, scheme, host, max_workers)
        )
        background_thread.start()
        
        result = {
            'success': True,
            'job_id': job_id,
            'batch_id': batch_id,
            'status': 'queued',
            'total_processed': len(user_ids),
            'message': f'Bulk PDF generation started. Processing {len(user_ids)} users. Use job_id to check status.'
        }
        
        logger.info(f"Bulk generation queued. Job ID: {job_id}, Batch ID: {batch_id}, Users: {len(user_ids)}")
        return JsonResponse(result)
        
    except Exception as e:
        logger.error(f"Unexpected error in S3 bulk generation: {str(e)}")
        return JsonResponse({'error': f'An unexpected error occurred: {str(e)}'}, status=500)


@login_required
def bulk_pdf_generation_status(request, job_id):
    """Check the status of a bulk PDF generation job."""
    from django.http import JsonResponse
    
    # A job is visible only to the user who started it (superusers see all).
    # Someone else's job answers exactly like a missing one, so a job_id
    # can't be used to probe for other users' batches.
    owner = cache.get(_bulk_pdf_owner_key(job_id))
    if request.user.is_superuser or owner == request.user.pk:
        job_data = cache.get(f"bulk_pdf_job_{job_id}")
    else:
        job_data = None
    
    if not job_data:
        return JsonResponse({
            'error': 'Job not found. It may have expired or never existed.',
            'status': 'not_found'
        }, status=404)
    
    return JsonResponse(job_data)


def generate_pdf_for_user_web_optimized(
    user, financial_status, financial_metrics_list, pdf_type, request, unticked_totals=None
):
    """
    Optimized version of generate_pdf_for_user_web that uses pre-fetched data.
    Avoids database queries by using already-loaded user, financial_status, and metrics.
    """
    try:
        if financial_status and is_purchase_level(financial_status.level):
            logger.info(
                "Skipping PDF generation for purchase client user_id=%s type=%s",
                user.user_id,
                pdf_type,
            )
            return None, None

        financial_metrics_dict = {user.user_id: financial_metrics_list} if financial_metrics_list else {}
        
        context = get_user_financial_data_from_objects(
            user, financial_status, financial_metrics_dict, unticked_totals=unticked_totals
        )
        
        if not context.get("calculated_data"):
            return None, None

        if irrrl_ntb_failure(context.get("calculated_data")):
            # ISA-07: an IRRRL that fails VA's net tangible benefit test is
            # not an offer; leave the client out of the batch.
            logger.info(
                "Skipping PDF generation: IRRRL fails VA's net tangible benefit "
                "test, user_id=%s type=%s",
                user.user_id,
                pdf_type,
            )
            return None, None

        first_name = sanitize_filename(user.first_name)
        last_name = sanitize_filename(user.last_name)
        address = sanitize_filename(user.address)

        if pdf_type == 'book':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_book_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'one-pager':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_one_pager_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'rebuttals':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_rebuttals_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'second_letter':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_second_letter_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'third_letter':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_third_letter_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'fourth_letter':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_fourth_letter_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'fifth_letter':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_fifth_letter_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'first_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_first_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'second_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_second_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'third_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_third_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'fourth_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_fourth_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'fifth_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_fifth_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'book+rebuttals':
            return generate_book_and_rebuttals_pdf_web(user, context, request, first_name, last_name, address)
        else:
            return None, None

    except Exception as e:
        logger.error(f"Error generating {pdf_type} PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_pdf_for_user_web(user, pdf_type, request):
    """Generate PDF for a specific user based on the PDF type (web version)."""
    try:
        # Get user financial data
        context = get_user_financial_data(user.user_id)
        
        if not context.get("calculated_data"):
            return None, None

        if irrrl_ntb_failure(context.get("calculated_data")):
            # ISA-07: an IRRRL that fails VA's net tangible benefit test is
            # not an offer; leave the client out of the batch.
            logger.info(
                "Skipping PDF generation: IRRRL fails VA's net tangible benefit "
                "test, user_id=%s type=%s",
                user.user_id,
                pdf_type,
            )
            return None, None

        financial_status = context.get("financial_status")
        if financial_status and is_purchase_level(financial_status.level):
            logger.info(
                "Skipping PDF generation for purchase client user_id=%s type=%s",
                user.user_id,
                pdf_type,
            )
            return None, None

        # Generate filename based on naming convention
        first_name = sanitize_filename(user.first_name)
        last_name = sanitize_filename(user.last_name)
        address = sanitize_filename(user.address)

        # Generate PDF based on type
        if pdf_type == 'book':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_book_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'one-pager':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_one_pager_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'rebuttals':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_rebuttals_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'second_letter':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_second_letter_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'third_letter':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_third_letter_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'fourth_letter':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_fourth_letter_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'fifth_letter':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_fifth_letter_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'first_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_first_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'second_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_second_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'third_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_third_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'fourth_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_fourth_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'fifth_envelope':
            pdf_filename = f"{first_name}_{last_name}_{address}_{pdf_type}.pdf"
            return generate_fifth_envelope_pdf_web(user, context, request, pdf_filename)
        elif pdf_type == 'book+rebuttals':
            return generate_book_and_rebuttals_pdf_web(user, context, request, first_name, last_name, address)
        else:
            return None, None

    except Exception as e:
        logger.error(f"Error generating {pdf_type} PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_book_pdf_web(user, context, request, pdf_filename):
    """Generate book PDF for user (web version)."""
    try:
        from django.conf import settings
        
        # Prepare book context
        book_context = prepare_book_context(user.user_id, get_user_financial_data_for_book, for_pdf_book=True, surface="book")
        
        # Add request to context so template variables like request.scheme and request.get_host work
        book_context['request'] = request
        
        # Render HTML template to get HTML content (not full HTML file)
        html_string = render_to_string('pdf_book.html', book_context)
        
        # Extract the main content section (same as individual PDF generation)
        import re
        section_class = 'pdf-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string  # fallback
        
        # Generate PDF using the same approach as individual PDF generation
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/pdf.book.css'],
            request,
            'pdf-container',
        )
        
        # Outline fonts
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating book PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_one_pager_pdf_web(user, context, request, pdf_filename):
    """Generate one-pager PDF for user (web version)."""
    try:
        from django.conf import settings
        
        # Prepare book context for one-pager
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="one_pagers")
        
        # Add request to context so template variables like request.scheme and request.get_host work
        book_context['request'] = request
        
        # Render HTML template to get HTML content
        html_string = render_to_string('one_pagers.html', book_context)
        
        # Extract the main content section (same as individual PDF generation)
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string  # fallback
        
        # Generate PDF using the same approach as individual PDF generation
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/one-page.book.css'],
            request,
            'letter-container',
        )
        
        # Outline fonts
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating one-pager PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_rebuttals_pdf_web(user, context, request, pdf_filename):
    """Generate rebuttals PDF for user (web version)."""
    try:
        from django.conf import settings
        
        # Prepare book context for rebuttals
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="rebuttals")
        
        # Add request to context so template variables like request.scheme and request.get_host work
        book_context['request'] = request
        
        # Render HTML template to get HTML content
        html_string = render_to_string('rebuttals.html', book_context)
        
        # Extract the main content section (same as individual PDF generation)
        import re
        section_class = 'rebuttals-letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string  # fallback
        
        # Generate PDF (using filled version)
        filled_html = inner_content.replace(
            'class="come-down-page blank-page"', 
            'class="come-down-page blank-page" style="display: none;"'
        )
        pdf_bytes = generate_pdf_from_html(
            filled_html,
            ['pdf.component.css', 'book-generation/rebuttals.book.css'],
            request,
            'rebuttals-letter-container',
        )
        
        # Outline fonts
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating rebuttals PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_second_letter_pdf_web(user, context, request, pdf_filename):
    """Generate second letter PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="letters")
        
        book_context['request'] = request
        
        html_string = render_to_string('second_letter.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string  
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/second-letter.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)

        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating second letter PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_third_letter_pdf_web(user, context, request, pdf_filename):
    """Generate third letter PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="letters")
        
        book_context['request'] = request
        
        html_string = render_to_string('third_letter.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/third-letter.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)

        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating third letter PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_fourth_letter_pdf_web(user, context, request, pdf_filename):
    """Generate fourth letter PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="letters_age")
        
        book_context['request'] = request
        
        html_string = render_to_string('fourth_letter.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/fourth-letter.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)

        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating fourth letter PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_fifth_letter_pdf_web(user, context, request, pdf_filename):
    """Generate fifth letter PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="letters_age")
        
        book_context['request'] = request
        
        html_string = render_to_string('fifth_letter.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/fifth-letter.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating fifth letter PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_first_envelope_pdf_web(user, context, request, pdf_filename):
    """Generate first envelope PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="envelopes")
        
        book_context['request'] = request
        
        html_string = render_to_string('first_envelope.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/first-envelope.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating first envelope PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_second_envelope_pdf_web(user, context, request, pdf_filename):
    """Generate second envelope PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="envelopes")
        
        book_context['request'] = request
        
        html_string = render_to_string('second_envelope.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/second-envelope.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating second envelope PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_third_envelope_pdf_web(user, context, request, pdf_filename):
    """Generate third envelope PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="envelopes")
        
        book_context['request'] = request
        
        html_string = render_to_string('third_envelope.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/third-envelope.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating third envelope PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_fourth_envelope_pdf_web(user, context, request, pdf_filename):
    """Generate fourth envelope PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="envelopes")
        
        book_context['request'] = request
        
        html_string = render_to_string('fourth_envelope.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/fourth-envelope.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating fourth envelope PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_fifth_envelope_pdf_web(user, context, request, pdf_filename):
    """Generate fifth envelope PDF for user (web version)."""
    try:
        from django.conf import settings
        
        book_context = prepare_book_context(user.user_id, get_user_financial_data, surface="envelopes")
        
        book_context['request'] = request
        
        html_string = render_to_string('fifth_envelope.html', book_context)
        
        import re
        section_class = 'letter-container'
        match = re.search(f'<section class="{section_class}"[\\s\\S]*?</section>', html_string)
        if match:
            section_html = match.group(0)
            inner_content = re.sub(f'^<section class="{section_class}"[^>]*>|</section>$', '', section_html, flags=re.DOTALL)
        else:
            inner_content = html_string
        
        pdf_bytes = generate_pdf_from_html(
            inner_content,
            ['pdf.component.css', 'book-generation/fifth-envelope.book.css'],
            request,
            'letter-container',
        )
        
        outlined_pdf_bytes = outline_pdf_bytes(pdf_bytes)
        outlined_pdf_bytes = fix_pdf_boxes(outlined_pdf_bytes)
        
        return pdf_filename, outlined_pdf_bytes
        
    except Exception as e:
        logger.error(f"Error generating fifth envelope PDF for user {user.user_id}: {str(e)}")
        return None, None


def generate_book_and_rebuttals_pdf_web(user, context, request, first_name, last_name, address):
    """Generate both book and rebuttals PDFs for user (web version)."""
    try:
        from django.conf import settings
        from django.template.loader import render_to_string
        from .utils.pdf_utils import generate_pdf_from_html
        
        # Generate book PDF
        book_context = prepare_book_context(user.user_id, get_user_financial_data_for_book, for_pdf_book=True, surface="book")
        book_context['request'] = request
        
        # Generate book PDF
        book_html_string = render_to_string('pdf_book.html', book_context)
        book_section_class = 'pdf-container'
        import re
        book_match = re.search(f'<section class="{book_section_class}"[\\s\\S]*?</section>', book_html_string)
        if book_match:
            book_section_html = book_match.group(0)
            book_inner_content = re.sub(f'^<section class="{book_section_class}"[^>]*>|</section>$', '', book_section_html, flags=re.DOTALL)
        else:
            book_inner_content = book_html_string
        
        book_pdf_bytes = generate_pdf_from_html(
            book_inner_content,
            ['pdf.component.css', 'book-generation/pdf.book.css'],
            request,
            'pdf-container',
        )
        book_outlined_pdf_bytes = outline_pdf_bytes(book_pdf_bytes)
        book_outlined_pdf_bytes = fix_pdf_boxes(book_outlined_pdf_bytes)
        
        # Generate rebuttals PDF
        rebuttals_context = prepare_book_context(user.user_id, get_user_financial_data, surface="rebuttals")
        rebuttals_context['request'] = request
        
        rebuttals_html_string = render_to_string('rebuttals.html', rebuttals_context)
        rebuttals_section_class = 'rebuttals-letter-container'
        rebuttals_match = re.search(f'<section class="{rebuttals_section_class}"[\\s\\S]*?</section>', rebuttals_html_string)
        if rebuttals_match:
            rebuttals_section_html = rebuttals_match.group(0)
            rebuttals_inner_content = re.sub(f'^<section class="{rebuttals_section_class}"[^>]*>|</section>$', '', rebuttals_section_html, flags=re.DOTALL)
        else:
            rebuttals_inner_content = rebuttals_html_string
        
        # Generate rebuttals PDF (filled version)
        rebuttals_filled_html = rebuttals_inner_content.replace(
            'class="come-down-page blank-page"', 
            'class="come-down-page blank-page" style="display: none;"'
        )
        rebuttals_pdf_bytes = generate_pdf_from_html(
            rebuttals_filled_html,
            ['pdf.component.css', 'book-generation/rebuttals.book.css'],
            request,
            'rebuttals-letter-container',
        )
        rebuttals_outlined_pdf_bytes = outline_pdf_bytes(rebuttals_pdf_bytes)
        rebuttals_outlined_pdf_bytes = fix_pdf_boxes(rebuttals_outlined_pdf_bytes)
        
        # Create filenames
        book_filename = f"{first_name}_{last_name}_{address}_book.pdf"
        rebuttals_filename = f"{first_name}_{last_name}_{address}_rebuttals.pdf"
        
        # Return both PDFs as a list of tuples
        return [
            (book_filename, book_outlined_pdf_bytes),
            (rebuttals_filename, rebuttals_outlined_pdf_bytes)
        ]
        
    except Exception as e:
        logger.error(f"Error generating book+rebuttals PDFs for user {user.user_id}: {str(e)}")
        return None

def collections_split_for_detail_page(financial_status, installment_wo_student,
                                      installment_payment):
    """Split the stored installment figure into installment and collections.

    EXSTNGIMPL-340 follow-up. The Financial Details table on the profile and
    the summary table on the soft-pull page show the same categories, fed from
    the same numbers -- that is what keeps the two pages agreeing. Collections
    got a row on the soft-pull page and needed one here too.

    It cannot come from financial_status. `installment_debt_wo_student_loan`
    (financialData.installmentDebtWoStudentDebt, data[39]) is installment PLUS
    collections -- calculate_soft_pull_totals folds them because
    financial_status is managed=False and cannot take a new column. So the
    only place the two are still distinguishable is the soft_pull_entries
    rows.

    TAKES THE ROW, NOT THE user_id, and this is the whole correctness
    argument. A stored installment figure is written by
    update_financial_status_from_soft_pull(user_id, user_fin_id) from exactly
    the entries whose user_fin_id is that row -- writer and figure are the
    same row on both sides. So the only entries that can legitimately be
    netted out of a figure are the ones carrying that row's id.

    The first version of this helper called _soft_pull_entries_for(user_id),
    which deliberately pins to the LOWEST financial_status_id because that is
    where the three writers put entries. But the figure being split comes from
    get_user_financial_data, which renders the NEWEST row. For the 3,271
    production clients with more than one financial_status row those are
    different rows, so it subtracted one revision's collections from another
    revision's installment debt. The pair still summed back, so Total
    Non-Mortgage stayed right and nothing looked broken -- the split itself
    was simply attributing money that row never held, and with the clamp the
    worst case printed Installment $0 against a Collections figure the row
    never contained.

    Consequence, accepted deliberately: when the rendered row carries no
    entries of its own -- the common shape for a multi-row client, whose
    entries hang off the oldest row -- there is no evidence for a split and
    the profile shows the installment figure whole, exactly as it did before
    this ticket. Showing no breakdown is the honest outcome; showing one
    derived from a different revision is not. Re-pointing that cluster of
    writers is a data migration, not a code change (see
    _soft_pull_entries_for).

    Returns (installment_balance, collections_balance, installment_payment,
    collections_payment). Each pair always SUMS BACK to the stored figure it
    came from. That is the point: nonMortgageBalance is built from the
    combined balance (services.py:2628 passes install_balance_without_edu)
    and totalNonMortgagePayment from the combined payment (both today's
    all-debts figures, like the financialData rows above them), so showing
    collections as an extra row without taking it out of the installment row
    would double-count it against the Total Non-Mortgage line directly
    beneath.

    The payment is split the same way, and safely: the profile's installment
    payment cell shows max(actual, estimated), and
    update_financial_status_from_soft_pull zeroes the estimate whenever an
    actual exists -- so the cell is really "the actual if we have one". Net
    the actual and that rule still holds.

    Degrades honestly. A client whose financial_status was set by hand with no
    soft-pull rows splits to (everything, 0) and the table reads exactly as it
    did before. A stored figure SMALLER than the collections rows -- possible
    if financial_status is stale -- clamps at 0 rather than printing a
    negative installment balance.
    """
    def _dec(value):
        # financialData numbers arrive as float or str; entry amounts as
        # Decimal. Everything is compared and subtracted as Decimal so a
        # float's binary error cannot make the two rows miss their total.
        if value in (None, ""):
            return Decimal("0")
        try:
            return Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return Decimal("0")

    stored_balance = _dec(installment_wo_student)
    stored_payment = _dec(installment_payment)
    if financial_status is None:
        return stored_balance, Decimal("0"), stored_payment, Decimal("0")

    rows = SoftPullEntry.objects.filter(
        user_id=financial_status.user_id,
        user_fin_id=financial_status.financial_status_id,
        category="collections",
        flag_for_including=True,
    )
    if not rows:
        return stored_balance, Decimal("0"), stored_payment, Decimal("0")

    balance = sum((_dec(r.balance_amount) for r in rows), Decimal("0"))
    payment = sum((_dec(r.payment_amount) for r in rows), Decimal("0"))
    return (
        max(stored_balance - balance, Decimal("0")),
        balance,
        max(stored_payment - payment, Decimal("0")),
        payment,
    )


def _soft_pull_entries_for(user_id):
    """Entries for one client, scoped exactly as soft_pull_view scopes them.

    Entries hang off a specific financial_status row. Selecting on user_id
    alone unions every row the client ever accumulated across every
    financial_status revision -- 3,271 production clients have more than
    one, so that reads as an inflated balance the client's own soft-pull
    page contradicts. save_soft_pull_entry and
    update_financial_status_from_soft_pull use this same scoping.

    This helper stays on the LOWEST financial_status_id even though
    get_user_financial_data() now renders the NEWEST row. That looks like
    drift and is not.

    Entries are not derived from a row -- they are WRITTEN against one, and
    three writers put them on the lowest id: _persist_partner_rows,
    _resolve_user_fin_id and save_soft_pull_entry. This reader is coupled to
    those writers, not to the profile's display row. Moving it alone hides
    every entry the writers have already stored; moving all four hides every
    entry ALREADY IN PRODUCTION for the 3,271 clients with more than one row,
    because those rows carry the old id. Re-pointing this cluster is a data
    migration, not a code change, and needs its own decision.
    """
    financial_status = (
        FinancialStatus.objects.filter(user_id=user_id)
        .order_by("financial_status_id")
        .first()
    )
    fin_id = financial_status.financial_status_id if financial_status else None
    entries = SoftPullEntry.objects.filter(user_id=user_id)
    if fin_id:
        entries = entries.filter(user_fin_id=fin_id)
    else:
        entries = entries.filter(user_fin_id__isnull=True)
    return entries.order_by("category", "id")


def _painpoint_profile(user_id):
    """This client's household PainPointProfile, or None when not scored yet.

    painpoint_profiles is hand-applied on production like household_members, so a
    missing table degrades to "not scored" rather than 500ing the page.
    """
    from sales_app.models import HouseholdMember, PainPointProfile

    try:
        household_id = (
            HouseholdMember.objects.filter(user_id=user_id, unlinked_at__isnull=True)
            .values_list("household_id", flat=True)
            .first()
        )
        owner = {"household_id": household_id} if household_id else {"user_id": user_id}
        return PainPointProfile.objects.filter(**owner).first()
    except Exception:
        logger.warning("painpoint_profiles unavailable", exc_info=True)
        return None


def _household_partner(user_id):
    """The other active member of this user's household.

    Returns (household_id, partner Users row) or (None, None).

    Never branches on HouseholdMember.role. role is assigned by user_id order
    (lower = primary) and carries no financial meaning, so keying off it would
    make the feature behave differently depending on which spouse's file was
    created first. The only distinction is the page you are on versus the other
    member.

    household_members was created by hand-applied SQL rather than manage.py
    migrate (AuthRouter.allow_migrate returns False for sales_app on the
    default database), so a missing table degrades to "no household" rather
    than 500ing the page.
    """
    from sales_app.models import HouseholdMember, Users

    # Only the household_members queries are wrapped: that table is the
    # hand-applied one that may not exist yet. Users is the long-established
    # managed=False table -- a genuine bug in that lookup should surface as
    # itself, not get swallowed and mislabelled as "household_members
    # unavailable".
    try:
        household_id = (
            HouseholdMember.objects.filter(
                user_id=user_id, unlinked_at__isnull=True
            )
            .values_list("household_id", flat=True)
            .first()
        )
    except Exception:
        logger.warning("household_members unavailable", exc_info=True)
        return (None, None)

    if not household_id:
        return (None, None)

    try:
        partner_ids = list(
            HouseholdMember.objects.filter(
                household_id=household_id, unlinked_at__isnull=True
            )
            .exclude(user_id=user_id)
            .values_list("user_id", flat=True)
        )
    except Exception:
        logger.warning("household_members unavailable", exc_info=True)
        return (None, None)

    # A household with anything other than exactly one other active member
    # is not a pair, and every downstream assumption here needs a pair.
    if len(partner_ids) != 1:
        return (None, None)

    partner = Users.objects.filter(user_id=partner_ids[0]).first()
    if partner is None:
        return (None, None)
    return (household_id, partner)


def _household_banner(household_id):
    """What the "Part of the <Last> household" line needs, or None.

    The household-dominant design (2026-10-21): a member's client and
    soft-pull pages say the file belongs to a household and link to it. The
    name is the Borrower's (household role primary) surname. has_profile says
    whether the figures on the page are already the household's -- a
    household linked before the rule has no profile until it is seeded.
    """
    if not household_id:
        return None
    pair = household_sync.household_pair(household_id)
    if pair is None:
        return None
    primary = Users.objects.filter(pk=pair[0]).only("last_name").first()
    last_name = (getattr(primary, "last_name", "") or "").strip().title()
    return {
        "household_id": household_id,
        "last_name": last_name,
        "has_profile": bool(household_sync.effective_financial_values(pair[0])),
    }
def _property_partner(user):
    """The co-borrower linked to this client, or None. Linking alone is what
    makes them one house -- see household_property's module docstring."""
    _household_id, partner = _household_partner(user.user_id)
    return partner


def _copy_property_to_partner(user, changes, *, edited_by, screen):
    """Put the co-borrower's file on the house figures this save changed.

    `changes` is household_property.changes_between() of the row just saved.
    Written to every row of the partner's that a page reads
    (household_property.rows_for): copying only onto the row the calling page
    writes left it invisible on the partner's own pages whenever they have
    more than one financial_status row.

    Does nothing unless the pair is linked. Returns "" or, when a figure on
    the partner's file changed, the sentence that tells the rep so.
    """
    if not changes:
        return ""
    partner = _property_partner(user)
    if partner is None:
        return ""
    note = f"Copied from household member {user.user_id}."
    edits = []
    for row in household_property.rows_for(partner):
        edits += household_property.copy_to(row, changes, note=note)
    if not edits:
        return ""
    _record_field_edits(partner.user_id, edits, edited_by, screen=screen)
    labels = household_property.labels_for({edit["field_key"] for edit in edits})
    name = partner.first_name or f"client {partner.user_id}"
    return f"Also updated {name}'s file (linked household): {', '.join(labels)}."


def _household_autosave_allowed(household_id, on_behalf_of, target_user_id):
    """True when household_id's active members are exactly the two ids given.

    prefi_household_pull writes soft-pull rows for a user other than the one
    whose page the rep is on. This is what stops that being
    a way to write into any client's file: the caller must name a household,
    and that household's active membership must be exactly the pair claimed.
    """
    from sales_app.models import HouseholdMember

    if not household_id or on_behalf_of in (None, ""):
        return False
    try:
        # household_id is coerced HERE, with the other two, on purpose. A
        # non-numeric one raises inside filter() below, where the broad except
        # would log "household_members unavailable" -- reporting a missing
        # table for what is only a bad request body.
        household_id = int(household_id)
        on_behalf_of = int(on_behalf_of)
        target_user_id = int(target_user_id)
    except (TypeError, ValueError):
        return False
    if on_behalf_of == target_user_id:
        return False

    try:
        members = set(
            HouseholdMember.objects.filter(
                household_id=household_id, unlinked_at__isnull=True
            ).values_list("user_id", flat=True)
        )
    except Exception:
        logger.warning("household_members unavailable", exc_info=True)
        return False
    return members == {on_behalf_of, target_user_id}


@login_required
def soft_pull_view(request, user_id):
    # The profile's title pull (_pull_title_record), for a rep who lands here
    # without opening the profile first: the Add co-borrower dialog takes its
    # names from the title, and with no record it opened blank. Before
    # get_user_financial_data, because storing a record can update Spouse
    # Name (EXSTNGIMPL-395) and this page should show the result.
    if request.method == "GET":
        client = Users.objects.filter(pk=user_id).first()
        if client is not None:
            _pull_title_record(client)

    context = get_user_financial_data(user_id)

    financial_status = context["financial_status"]
    client_level = financial_status.level if financial_status else None

    # Calculate user age from birth date
    user_age = calculate_age_from_birth_date(context["user"].birth_date)

    # Benefits panel needs blended-vs-effective rate reduction.
    context["rate_difference"] = _rate_reduction_pct_from_context(context)
    # EXSTNGIMPL-382: the left-hand panel is editable here, benefit cards
    # included. Overrides are read for this page only; see
    # SoftPullBenefitOverride for why nothing printed sees them.
    context["benefit_overrides"] = benefit_overrides_for(user_id)
    context["benefits_editable"] = True
    context["summary_panel"] = _summary_panel_values(context)
    context["us_states"] = US_STATES

    # Fetch saved soft pull entries for this user
    soft_pull_entries = _soft_pull_entries_for(user_id)
    annotate_lien_rows(soft_pull_entries, financial_status)

    # The same per-person adverse facts the household page renders. 194k of
    # 225k users are in no household, so until this landed the pull parsed
    # their delinquency, wrote it to soft_pull_adverse_items, and displayed it
    # nowhere. Annotated onto the entry objects here, before they are split
    # into category lists below -- those lists hold these same instances, so
    # every one of them carries its panel however the page groups it.
    adverse = _adverse_context_for(user_id)
    _attach_adverse_to_entries(
        soft_pull_entries, adverse["_late_pays"], adverse["_collections"]
    )

    # The consent modal renders its two-borrower branch on household_partner.
    # Names are resolved here rather than in the template: a blank Users name
    # pair renders as " " there, which is truthy, so no |default can catch it
    # and the checkbox label loses its subject. See _display_name.
    household_id, household_partner = _household_partner(user_id)
    context["household_id"] = household_id
    context["household_banner"] = _household_banner(household_id)
    context["household_from"] = "softpull"
    context["household_partner"] = household_partner
    context["client_display_name"] = _display_name(context["user"])
    context["household_partner_name"] = (
        _display_name(household_partner) if household_partner else None
    )
    if not household_id:
        context["spouse_prefill"] = _spouse_prefill(
            context["user"], context["financial_status"]
        )

    # EXSTNGIMPL-330. How old are the figures on this page? 34,931 clients are
    # quoted from data over a year old and nothing here said so. Read off the
    # row the profile renders, so the date describes the numbers on screen.
    _display_row = context.get("financial_status")
    context["data_as_of"] = getattr(_display_row, "data_as_of", None)
    context["fs_created_at"] = getattr(_display_row, "created_at", None)
    # Item 3: this client's saved rows attach to a financial_status row that is
    # not the one rendered here. The rep is the mitigation -- they can see the
    # banner and decide -- which is why this warns and the autosave path 409s.
    context["fs_row_ambiguous"] = _financial_status_is_ambiguous(context["user"])

    # EXSTNGIMPL-313: the client's portfolio, as Pre-Fi grouped it. Primary
    # residence first -- a rep reads the client's own home before the rentals,
    # and the rentals are what the DSCR product is about. Empty for the great
    # majority of clients, who own one property or none.
    context["property_entries"] = list(
        PropertyEntry.objects.filter(user_id=user_id).order_by(
            "-is_primary", "address_normalized"
        )
    )
    checks = _other_property_checks_safely(user_id)
    for prop in context["property_entries"]:
        prop.title_crosscheck = checks.get(prop.pk)
    context["rent_sources"] = RENT_SOURCES

    # Separate entries by category and by included/excluded (for Hide/Show Additional Debts)
    non_mortgage_entries = []
    mortgage_entries = []
    heloc_second_entries = []
    installment_entries = []
    collections_entries = []
    revolving_entries = []
    auto_entries = []
    student_entries = []

    mortgage_entries_included = []
    mortgage_entries_excluded = []
    heloc_second_entries_included = []
    heloc_second_entries_excluded = []
    installment_entries_included = []
    installment_entries_excluded = []
    collections_entries_included = []
    collections_entries_excluded = []
    revolving_entries_included = []
    revolving_entries_excluded = []
    auto_entries_included = []
    auto_entries_excluded = []
    student_entries_included = []
    student_entries_excluded = []

    for entry in soft_pull_entries:
        if entry.category == 'mortgage':
            mortgage_entries.append(entry)
            (mortgage_entries_included if entry.flag_for_including else mortgage_entries_excluded).append(entry)
        elif entry.category in ('second_mortgage', 'heloc'):
            heloc_second_entries.append(entry)
            (heloc_second_entries_included if entry.flag_for_including else heloc_second_entries_excluded).append(entry)
        elif entry.category == 'student_loan':
            student_entries.append(entry)
            non_mortgage_entries.append(entry)
            (student_entries_included if entry.flag_for_including else student_entries_excluded).append(entry)
        elif entry.category == 'installment':
            installment_entries.append(entry)
            non_mortgage_entries.append(entry)
            (installment_entries_included if entry.flag_for_including else installment_entries_excluded).append(entry)
        elif entry.category == 'collections':
            # EXSTNGIMPL-340. Its own accordion even though it shares the
            # installment FinancialStatus fields: the rep picked this type and
            # has to be able to see and edit it as that type. Without this
            # branch a collections row fell to the final `else`, counted in the
            # non-mortgage totals, and rendered nowhere -- money on the page
            # that no accordion accounted for.
            collections_entries.append(entry)
            non_mortgage_entries.append(entry)
            (collections_entries_included if entry.flag_for_including else collections_entries_excluded).append(entry)
        elif entry.category == 'revolving':
            revolving_entries.append(entry)
            non_mortgage_entries.append(entry)
            (revolving_entries_included if entry.flag_for_including else revolving_entries_excluded).append(entry)
        elif entry.category == 'auto_loan':
            auto_entries.append(entry)
            non_mortgage_entries.append(entry)
            (auto_entries_included if entry.flag_for_including else auto_entries_excluded).append(entry)
        else:
            non_mortgage_entries.append(entry)

    # Initialize all totals with default values
    non_mortgage_balance_total = 0
    non_mortgage_payment_total = 0
    mortgage_balance_total = 0
    mortgage_payment_total = 0
    total_balance = 0
    total_payment = 0
    installment_balance_total = 0
    installment_payment_total = 0
    collections_balance_total = 0
    collections_payment_total = 0
    revolving_balance_total = 0
    revolving_payment_total = 0
    auto_balance_total = 0
    auto_payment_total = 0

    heloc_second_balance_total = 0
    heloc_second_payment_total = 0
    student_balance_total = 0
    student_payment_total = 0

    # The accordion subtotals: today's debts, so every row, ticked or not
    # (Salvador, 2026-10-21: current = all debts; the plan pays the ticked
    # ones). The TOTAL rows print the engine's own figures
    # (calculated_data.display), which also carry IRRRL escrow and leave DSCR
    # business debt out, as every other surface does.
    # Omitted rows (2026-10-22) show on the page but count in no total.
    if soft_pull_entries:
        # DSCR business debts (rep-typed on the DSCR dashboard) are not consumer
        # debt: the engine's calculate_soft_pull_totals leaves them out, and so
        # do these totals. The DSCR dashboard and plan carry them.
        consumer_entries = [
            entry
            for entry in non_mortgage_entries
            if entry.category not in SoftPullEntry.BUSINESS_CATEGORIES
            and not entry.omitted
        ]
        non_mortgage_balance_total = sum(entry.balance_amount or 0 for entry in consumer_entries)
        non_mortgage_payment_total = sum(entry.payment_amount or 0 for entry in consumer_entries)
        
        mortgage_balance_total = sum(entry.balance_amount or 0 for entry in mortgage_entries if not entry.omitted)
        mortgage_payment_total = sum(entry.payment_amount or 0 for entry in mortgage_entries if not entry.omitted)

        heloc_second_balance_total = sum(entry.balance_amount or 0 for entry in heloc_second_entries if not entry.omitted)
        heloc_second_payment_total = sum(entry.payment_amount or 0 for entry in heloc_second_entries if not entry.omitted)
        
        total_balance = non_mortgage_balance_total + mortgage_balance_total + heloc_second_balance_total
        total_payment = non_mortgage_payment_total + mortgage_payment_total + heloc_second_payment_total
        
        # Calculate category-specific totals for the TOTAL table
        installment_balance_total = sum(entry.balance_amount or 0 for entry in soft_pull_entries if entry.category == 'installment' and not entry.omitted)
        installment_payment_total = sum(entry.payment_amount or 0 for entry in soft_pull_entries if entry.category == 'installment' and not entry.omitted)
        
        collections_balance_total = sum(entry.balance_amount or 0 for entry in soft_pull_entries if entry.category == 'collections' and not entry.omitted)
        collections_payment_total = sum(entry.payment_amount or 0 for entry in soft_pull_entries if entry.category == 'collections' and not entry.omitted)

        revolving_balance_total = sum(entry.balance_amount or 0 for entry in soft_pull_entries if entry.category == 'revolving' and not entry.omitted)
        revolving_payment_total = sum(entry.payment_amount or 0 for entry in soft_pull_entries if entry.category == 'revolving' and not entry.omitted)
        
        auto_balance_total = sum(entry.balance_amount or 0 for entry in soft_pull_entries if entry.category == 'auto_loan' and not entry.omitted)
        auto_payment_total = sum(entry.payment_amount or 0 for entry in soft_pull_entries if entry.category == 'auto_loan' and not entry.omitted)

        student_balance_total = sum(entry.balance_amount or 0 for entry in student_entries if not entry.omitted)
        student_payment_total = sum(entry.payment_amount or 0 for entry in student_entries if not entry.omitted)

    excluded_entries_count = (
        len(mortgage_entries_excluded)
        + len(heloc_second_entries_excluded)
        + len(installment_entries_excluded)
        + len(revolving_entries_excluded)
        + len(auto_entries_excluded)
        + len(student_entries_excluded)
    )

    context.update(
        {
            "client_level": client_level,
            "soft_pull_entries": soft_pull_entries,
            "non_mortgage_entries": non_mortgage_entries,
            "mortgage_entries": mortgage_entries,
            "heloc_second_entries": heloc_second_entries,
            "installment_entries": installment_entries,
            "collections_entries": collections_entries,
            "revolving_entries": revolving_entries,
            "auto_entries": auto_entries,
            "student_entries": student_entries,
            "mortgage_entries_included": mortgage_entries_included,
            "mortgage_entries_excluded": mortgage_entries_excluded,
            "heloc_second_entries_included": heloc_second_entries_included,
            "heloc_second_entries_excluded": heloc_second_entries_excluded,
            "installment_entries_included": installment_entries_included,
            "installment_entries_excluded": installment_entries_excluded,
            "collections_entries_included": collections_entries_included,
            "collections_entries_excluded": collections_entries_excluded,
            "revolving_entries_included": revolving_entries_included,
            "revolving_entries_excluded": revolving_entries_excluded,
            "auto_entries_included": auto_entries_included,
            "auto_entries_excluded": auto_entries_excluded,
            "student_entries_included": student_entries_included,
            "student_entries_excluded": student_entries_excluded,
            "excluded_entries_count": excluded_entries_count,
            "non_mortgage_balance_total": non_mortgage_balance_total,
            "non_mortgage_payment_total": non_mortgage_payment_total,
            "mortgage_balance_total": mortgage_balance_total,
            "mortgage_payment_total": mortgage_payment_total,
            "heloc_second_balance_total": heloc_second_balance_total,
            "heloc_second_payment_total": heloc_second_payment_total,
            "student_balance_total": student_balance_total,
            "student_payment_total": student_payment_total,
            "total_balance": total_balance,
            "total_payment": total_payment,
            "installment_balance_total": installment_balance_total,
            "installment_payment_total": installment_payment_total,
            "collections_balance_total": collections_balance_total,
            "collections_payment_total": collections_payment_total,
            "revolving_balance_total": revolving_balance_total,
            "revolving_payment_total": revolving_payment_total,
            "auto_balance_total": auto_balance_total,
            "auto_payment_total": auto_payment_total,
            "user_age": user_age,
            "adverse": adverse,
            # The page formats live totals by the display layer's rules.
            "display_rules": figures.DISPLAY_RULES,
            "cash_available": build_cash_available_block(
                context.get("calculated_data"),
                requested_cash_out=getattr(
                    context.get("financial_status"), "requested_cash_out", None
                ),
            ),
            # EXSTNGIMPL-384. "Is this a VA product", as one flag rather than a
            # level comparison in the template. The funding-fee controls are
            # the only VA copy on this page, and EXSTNGIMPL-337's guard needs a
            # program-specific block around a program name. Gating on
            # client_level directly would mean admitting bare client_level to
            # that guard, which would also admit level 3 and 5 blocks and
            # weaken it across a 5,000-line template -- the trade 293 refused
            # when it added vaFundingFee instead.
            "is_va_product": context.get("client_level") in (
                LEVEL_VA_CASHOUT,
                LEVEL_IRRRL,
            ),
            # The Data Validation badge beside the loan-type pill stays on
            # every page that shows the pill, not only the client page.
            "title_check": _title_check_safely(
                context["user"], context.get("financial_status")
            ),
        }
    )

    return render(request, "soft_pull.html", context=context)


def apply_home_market_value(user_id, user_fin_id, raw):
    """Write a home value a human typed, and record that a human typed it.

    The value alone is not enough: preferring the Pre-Fi AVM over this column
    means an un-marked value loses to the vendor, and a pipeline placeholder is
    indistinguishable from a considered entry. Setting the marker in the same
    write is what makes "what we type is what is used" true.

    `None` clears both, dropping the client back to the vendor value.
    """
    from decimal import Decimal, InvalidOperation

    from sales_app.services import MANUAL_SOURCE

    financial_status = (
        FinancialStatus.objects.filter(
            user_id=user_id, financial_status_id=user_fin_id
        ).first()
        if user_fin_id
        else FinancialStatus.objects.filter(user_id=user_id).first()
    )
    if not financial_status:
        return False, "FinancialStatus record not found"

    if raw is None or raw == "":
        financial_status.home_market_value_source = None
        financial_status.save(update_fields=["home_market_value_source"])
        return True, ""

    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return False, "Home value is not a number"
    if value <= 0:
        return False, "Home value must be positive"

    financial_status.home_market_value = value
    financial_status.home_market_value_source = MANUAL_SOURCE
    financial_status.save(
        update_fields=["home_market_value", "home_market_value_source"]
    )
    return True, ""


def apply_requested_cash_out(user_id, user_fin_id, raw):
    """Persist the cash-out the rep asked for with the Cash available block.

    EXSTNGIMPL-334's "Add Cash" button had nowhere to send its number and so
    changed nothing; this is where it lands. `None` clears the request, which is
    what unticking every cash row means.
    """
    from decimal import Decimal, InvalidOperation

    financial_status = (
        FinancialStatus.objects.filter(
            user_id=user_id, financial_status_id=user_fin_id
        ).first()
        if user_fin_id
        else FinancialStatus.objects.filter(user_id=user_id).first()
    )
    if not financial_status:
        return False, "FinancialStatus record not found"

    if raw is None or raw == "":
        financial_status.requested_cash_out = None
    else:
        try:
            value = Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError):
            return False, "Cash amount is not a number"
        if value < 0:
            return False, "Cash amount cannot be negative"
        financial_status.requested_cash_out = value

    financial_status.save(update_fields=["requested_cash_out"])
    return True, ""


def apply_soft_pull_affordability_updates(user_id, user_fin_id, payload):
    """
    Persist property taxes, homeowners insurance, phone-verified disability, and (via implied DTI)
    estimated annual income from the soft pull Inner Portal. DTI in FinancialMetrics is derived
    from total monthly debt payment on FinancialStatus and the submitted annual income:
    (monthly*12/annual)*100.
    """
    from decimal import Decimal, InvalidOperation

    if not payload:
        return True, ""

    financial_status = (
        FinancialStatus.objects.filter(
            user_id=user_id, financial_status_id=user_fin_id
        ).first()
        if user_fin_id
        else FinancialStatus.objects.filter(user_id=user_id).first()
    )
    if not financial_status:
        return False, "FinancialStatus record not found"

    fs_updated = False
    if "property_taxes" in payload:
        raw = payload.get("property_taxes")
        try:
            if raw is None or raw == "":
                financial_status.property_taxes = None
            else:
                financial_status.property_taxes = Decimal(str(raw))
            fs_updated = True
        except (InvalidOperation, TypeError, ValueError):
            pass

    if "homeowners_insurance_annual" in payload:
        raw = payload.get("homeowners_insurance_annual")
        try:
            if raw is None or raw == "":
                financial_status.homeowners_insurance_annual = None
            else:
                financial_status.homeowners_insurance_annual = Decimal(str(raw))
            fs_updated = True
        except (InvalidOperation, TypeError, ValueError):
            pass

    if "disability_verified" in payload:
        raw = payload.get("disability_verified")
        if raw is None or raw == "":
            financial_status.disability_verified = None
            fs_updated = True
        else:
            v = str(raw).strip().lower()
            if v in ("yes", "no"):
                financial_status.disability_verified = v
                fs_updated = True

    # EXSTNGIMPL-384. Both are three-state like disability_verified: absent
    # means the rep did not touch the control, "" clears it back to unknown,
    # and only "yes"/"no" are stored. Anything else is ignored rather than
    # written, because a stray value here changes what a veteran is charged.
    for key, attribute in (
        ("va_benefit_used_before", "va_benefit_used_before"),
        ("va_funding_fee_exempt", "va_funding_fee_exempt"),
        # The escrow check's answers, same three-state rule.
        ("property_tax_exempt", "property_tax_exempt"),
        ("insurance_escrowed", "insurance_escrowed"),
    ):
        if key not in payload:
            continue
        raw = payload.get(key)
        if raw is None or raw == "":
            setattr(financial_status, attribute, None)
            fs_updated = True
        else:
            value = str(raw).strip().lower()
            if value in ("yes", "no"):
                setattr(financial_status, attribute, value)
                fs_updated = True

    if fs_updated:
        financial_status.save()

    if "estimated_annual_income" in payload:
        total_entries_count = SoftPullEntry.objects.filter(user_id=user_id).count()
        metrics, created = FinancialMetrics.objects.get_or_create(
            user_id=user_id,
            defaults={"open_accounts_count": total_entries_count},
        )
        if created and total_entries_count:
            metrics.open_accounts_count = total_entries_count

        financial_status.refresh_from_db()
        monthly = float(financial_status.monthly_payment or 0)
        raw_income = payload.get("estimated_annual_income")
        try:
            if raw_income is None or raw_income == "":
                annual = None
            else:
                annual = float(raw_income)
        except (TypeError, ValueError):
            annual = None

        if annual is None or annual <= 0 or monthly <= 0:
            metrics.debt_to_income = None
        else:
            metrics.debt_to_income = int(
                round(min(max(monthly * 12.0 / annual * 100.0, 0.0), 999.0))
            )
        metrics.save()

    return True, ""


# EXSTNGIMPL-382. The affordability columns the soft pull panel writes, read
# before and after a save so the edit log records what actually changed. The
# page sends every one of them on every Save, edited or not, so only a real
# difference is an edit.
_AFFORDABILITY_AUDIT_COLUMNS = (
    "property_taxes",
    "homeowners_insurance_annual",
    "disability_verified",
    "va_benefit_used_before",
    "va_funding_fee_exempt",
    "property_tax_exempt",
    "insurance_escrowed",
)


def _affordability_snapshot(user_id, user_fin_id):
    financial_status = (
        FinancialStatus.objects.filter(
            user_id=user_id, financial_status_id=user_fin_id
        ).first()
        if user_fin_id
        else FinancialStatus.objects.filter(user_id=user_id).first()
    )
    snapshot = {
        column: getattr(financial_status, column, None) if financial_status else None
        for column in _AFFORDABILITY_AUDIT_COLUMNS
    }
    metrics = FinancialMetrics.objects.filter(user_id=user_id).first()
    snapshot["debt_to_income"] = metrics.debt_to_income if metrics else None
    return snapshot


def _affordability_edits(before, after, affordability, user_fin_id):
    """ClientFieldEdit rows for the affordability columns a save changed.

    Income is not stored: the panel turns it into a DTI (see
    apply_soft_pull_affordability_updates), so the DTI is what changes and
    the income it was worked out from goes in the note. The DTI also moves
    when the debts change in the same save, so the note says what it was
    calculated from rather than claiming the rep typed a new income.
    """
    edits = []
    for key, old in before.items():
        new = after.get(key)
        if old == new:
            continue
        note = ""
        if key == "debt_to_income":
            income = (affordability or {}).get("estimated_annual_income")
            note = (
                f"Recalculated from estimated annual income {income}."
                if income not in (None, "")
                else "Estimated annual income is blank."
            )
        edits.append(
            {
                "field_key": key,
                "old": old,
                "new": new,
                "note": note,
                "financial_status_id": None if key == "debt_to_income" else user_fin_id,
            }
        )
    return edits


def apply_soft_pull_user_details(user_id, payload):
    """Write the summary panel's client fields. EXSTNGIMPL-382.

    Returns (ok, message, field, edits). `field` names the input a rejection
    is about, so the page can open that row and show the message beside it.
    `edits` lists what changed, for ClientFieldEdit; nothing is logged here,
    because the preview endpoint runs this too and then rolls back.

    Writes only to this client. In a household the spouse has their own
    Users row and their own financial_status, and neither is touched: Spouse
    Name is a text column on this client's own row, the same one the Edit
    page writes (EXSTNGIMPL-356 / -324 rule 2).
    """
    try:
        cleaned = summary_panel.clean_user_details(payload)
    except summary_panel.SummaryEditError as e:
        return False, str(e), e.field, []
    if not cleaned:
        return True, "", "", []

    user = get_object_or_404(
        Users.objects.prefetch_related("financialstatus_set"), pk=user_id
    )
    user_changes = {
        field: value
        for field, value in cleaned.items()
        if field in summary_panel.USER_FIELDS and getattr(user, field) != value
    }

    # The same duplicate-client checks the Edit page runs, on the values the
    # client would have after this save. Each runs only when one of its own
    # fields changed: a client who already shares a phone with another must
    # still be able to fix their address.
    if "email" in user_changes or "phone_number" in user_changes:
        errors = _check_email_phone_duplicates(
            user_changes.get("email", user.email),
            user_changes.get("phone_number", user.phone_number),
            exclude_user_id=user_id,
        )
        if errors:
            field, message = errors[0]
            return False, message, field, []
    if user_changes.keys() & {"first_name", "last_name", "address", "zip_code"}:
        errors = _check_name_address_zip_duplicates(
            user_changes.get("first_name", user.first_name),
            user_changes.get("last_name", user.last_name),
            user_changes.get("address", user.address),
            user_changes.get("zip_code", format_zip_code(user.zip_code)),
            exclude_user_id=user_id,
        )
        if errors:
            field, message = errors[0]
            return False, message, field, []

    edits = []
    for field, value in user_changes.items():
        edits.append(
            {"field_key": field, "old": getattr(user, field), "new": value}
        )
        setattr(user, field, value)
    if user_changes:
        user.save(update_fields=list(user_changes))

    if summary_panel.SPOUSE_FIELD in cleaned:
        # The row the page shows Spouse Name from, which is also the row the
        # Edit page writes it to -- not the lowest-id row the debt rows use.
        financial_status = latest_financial_status(user)
        if financial_status is None:
            return False, "This client has no financial record to hold a co-borrower name.", summary_panel.SPOUSE_FIELD, []
        new_spouse = cleaned[summary_panel.SPOUSE_FIELD]
        old_spouse = financial_status.wife_husband_names
        if (old_spouse or "").strip() != (new_spouse or "").strip():
            financial_status.wife_husband_names = new_spouse
            financial_status.save(update_fields=["wife_husband_names"])
            # EXSTNGIMPL-395: a name the rep typed outranks the title's.
            spouse_sync.mark_spouse_rep_edited(user, financial_status)
            edits.append(
                {
                    "field_key": summary_panel.SPOUSE_FIELD,
                    "old": old_spouse,
                    "new": new_spouse,
                    "financial_status_id": financial_status.pk,
                }
            )

    return True, "", "", edits


def apply_soft_pull_benefit_overrides(user_id, payload, set_by):
    """Set or clear the rep's figure on benefit cards. EXSTNGIMPL-382.

    Returns (ok, message, field, edits) like apply_soft_pull_user_details.
    None for a card resets it to the calculated figure.
    """
    try:
        cleaned = summary_panel.clean_benefit_overrides(payload)
    except summary_panel.SummaryEditError as e:
        return False, str(e), e.field, []

    existing = {
        row.benefit_key: row
        for row in SoftPullBenefitOverride.objects.filter(user_id=user_id)
    }
    edits = []
    for key, value in cleaned.items():
        current = existing.get(key)
        old = current.value if current else None
        if old == value:
            continue
        if value is None:
            current.delete()
        else:
            SoftPullBenefitOverride.objects.update_or_create(
                user_id=user_id,
                benefit_key=key,
                defaults={"value": value, "set_by": set_by, "set_at": timezone.now()},
            )
        edits.append(
            {
                "field_key": f"benefit_override.{key}",
                "old": old,
                "new": value,
                "note": "" if value is not None else "Reset to the calculated figure.",
            }
        )
    return True, "", "", edits


def benefit_overrides_for(user_id):
    """{benefit_key: SoftPullBenefitOverride} for the cards' template."""
    return {
        row.benefit_key: row
        for row in SoftPullBenefitOverride.objects.filter(user_id=user_id)
    }


def _record_field_edits(user_id, edits, edited_by, screen="soft_pull"):
    if not edits:
        return
    now = timezone.now()
    ClientFieldEdit.objects.bulk_create(
        [
            ClientFieldEdit(
                user_id=user_id,
                financial_status_id=edit.get("financial_status_id"),
                field_key=edit["field_key"],
                old_value=summary_panel.audit_text(edit["field_key"], edit["old"]),
                new_value=summary_panel.audit_text(edit["field_key"], edit["new"]),
                note=edit.get("note", ""),
                screen=screen,
                edited_by=edited_by,
                edited_at=now,
            )
            for edit in edits
        ]
    )


def _soft_pull_benefits_html(request, user_id, refreshed):
    """The benefit cards, as the soft pull page shows them: rep overrides
    applied and the cards editable. The household view includes the same
    partial without either."""
    return render_to_string(
        "partials/soft_pull_benefits.html",
        {
            "calculated_data": refreshed.get("calculated_data"),
            "rate_difference": _rate_reduction_pct_from_context(refreshed),
            "benefit_overrides": benefit_overrides_for(user_id),
            "benefits_editable": True,
        },
        request=request,
    )


def _summary_panel_values(refreshed):
    user = refreshed["user"]
    spouse = (
        ((refreshed.get("calculated_data") or {}).get("financialData") or {}).get(
            "spouseName"
        )
    )
    return summary_panel.panel_values(
        user, spouse, calculate_age_from_birth_date(user.birth_date)
    )


class InvalidDebtField(ValueError):
    """Rejected debt input. The message is shown to the rep."""


def _clean_interest_rate(raw):
    """A Decimal percentage, or None. Blank means unknown, NOT 0%.

    EXSTNGIMPL-299. Refuses out-of-range values rather than clamping them: a
    rate of 725 is a fat finger for 7.25, and silently storing 100 would put a
    number on the dashboard the rep never typed and cannot see is wrong. The
    range matches the softpull_interest_rate_range CHECK constraint, so this
    fails with a readable message instead of a database error.
    """
    if raw is None:
        return None
    text = str(raw).strip().rstrip("%").strip()
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise InvalidDebtField(f"{raw!r} is not a valid interest rate.")
    if value < 0 or value > 100:
        raise InvalidDebtField("Interest rate must be between 0 and 100.")
    return value


def _clean_amount(raw):
    """A Decimal for a rep-typed dollar figure, passing numbers through as-is.

    EXSTNGIMPL-299. The DSCR dashboard posts every field as a STRING, so a
    cleared balance arrives as "" and would raise on save. Blank maps to None
    -- the column is nullable, and an amount nobody entered is not $0.

    Numbers pass through untouched so the Pre-Fi import and the soft-pull page,
    which both send real numerics, behave exactly as they did. A missing key
    still yields whatever the caller defaulted to, for the same reason.
    """
    if raw is None or not isinstance(raw, str):
        return raw
    text = raw.strip().replace(",", "").replace("$", "")
    if text == "":
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        raise InvalidDebtField(f"{raw!r} is not a valid amount.")


def _clean_ownership(raw):
    """personal | business. Anything unrecognised is refused, not defaulted.

    Defaulting a bad value to personal would fold entity debt into the consumer
    totals, which is precisely the leak this field exists to stop.
    """
    value = (str(raw or "").strip().lower()) or SoftPullEntry.Ownership.PERSONAL
    if value not in SoftPullEntry.Ownership.values:
        raise InvalidDebtField(f"{raw!r} is not a valid ownership.")
    return value


def _apply_debt_status(entry, entry_data):
    """Omitted (2026-10-22): unticked AND out of the DTI. A ticked row is paid
    off, so ticking clears it; callers that never send the key keep it."""
    if "omitted" in entry_data:
        entry.omitted = bool(entry_data["omitted"])
    if entry.flag_for_including:
        entry.omitted = False


def _clean_opened_year(value):
    """A four-digit year from the payload, or None: it is client input."""
    try:
        year = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return year if 1900 <= year <= timezone.now().year else None


def _apply_soft_pull_row(entry, entry_data, *, user_id, user_fin_id):
    """Assign one soft-pull row's fields onto a SoftPullEntry.

    Shared by save_soft_pull_entry and preview_soft_pull_benefits (and the
    planned household autosave) so they cannot drift.

    flag_for_including is the rep's include/exclude decision, not report data.
    It is defaulted only for a NEW row; an existing row keeps whatever the rep
    chose unless the payload explicitly carries a value. Assigning the default
    unconditionally -- which every call site used to do -- silently reset every
    exclusion on any re-pull that omitted the flag.

    Newness is derived from entry.pk rather than passed in: callers build the
    row as `existing or form.save(commit=False)`, so an unsaved instance has no
    pk. Deriving it means a caller cannot get it wrong and quietly reinstate
    that bug.

    Does NOT save, and does NOT touch FinancialStatus. Callers that need the
    recompute do it themselves.
    """
    is_new = entry.pk is None
    category = entry_data.get("category")
    entry.category = category
    entry.balance_amount = _clean_amount(entry_data.get("balance_amount", 0))
    entry.payment_amount = _clean_amount(entry_data.get("payment_amount", 0))
    entry.lender = entry_data.get("account_name", "")
    entry.user_id = user_id
    entry.user_fin_id = user_fin_id
    if "flag_for_including" in entry_data:
        entry.flag_for_including = bool(entry_data["flag_for_including"])
    elif is_new:
        entry.flag_for_including = (
            category != SoftPullEntry.Category.STUDENT_LOAN
        )
    _apply_debt_status(entry, entry_data)
    entry.subcategory = entry_data.get("subcategory")
    entry.credit_limit = entry_data.get("credit_limit")
    entry.account_responsibility = entry_data.get("account_responsibility")
    entry.account_mask = entry_data.get("account_mask")
    entry.source = entry_data.get("source") or "manual"
    entry.client_token = entry_data.get("client_token")
    # Only when the payload says: an edit that does not carry it keeps it.
    if "opened_year" in entry_data:
        entry.opened_year = _clean_opened_year(entry_data["opened_year"])
    entry.save_batch_id = None

    # EXSTNGIMPL-299. Both fields are assigned only when the payload carries
    # them, which is what lets the DSCR dashboard and the soft-pull page write
    # through the same function. The soft-pull page does not know about either
    # field and never sends them; if they were assigned unconditionally, every
    # save from that page would wipe a rate and an ownership the rep set on the
    # dashboard. This is the same trap flag_for_including documents above.
    if "interest_rate" in entry_data:
        entry.interest_rate = _clean_interest_rate(entry_data.get("interest_rate"))
    if "ownership" in entry_data:
        entry.ownership = _clean_ownership(entry_data.get("ownership"))
    elif is_new and category in SoftPullEntry.BUSINESS_CATEGORIES:
        # A business-only debt type implies business ownership. Making the rep
        # set both, and silently filing an equipment loan as personal when they
        # set only the type, would put entity debt into the consumer totals --
        # the one thing this split exists to prevent.
        entry.ownership = SoftPullEntry.Ownership.BUSINESS

    return entry


def _apply_soft_pull_batch(
    user_id, user_fin_id, *, new_entries, updated_entries, deleted_entries,
    synced_by=None,
):
    """Apply one add/edit/delete batch and recompute FinancialStatus.

    Returns (saved_new_entries, created_entry_ids): the number of genuinely
    NEW rows written (a token that matched an existing row counts as a
    refresh, not an addition), and one id per row of new_entries in payload
    order -- see the append site for why callers need the ids back.

    Extracted from save_soft_pull_entry by EXSTNGIMPL-299 so the DSCR dashboard
    writes debts through the same code rather than a parallel copy. Zaur's
    instruction for the dashboard was to "reuse the soft-pull save contract
    verbatim... inherit _preserve_absent", and the only way to inherit a
    safeguard verbatim is to call the code that has it.

    Raises InvalidDebtField when a rep-entered value is unusable; callers turn
    that into a message rather than a 500.
    """
    saved_new_entries = 0
    created_entry_ids = []
    # Categories this save acts on. Only these get recomputed in
    # FinancialStatus; untouched categories are preserved so a Pre-Fi/save
    # cannot silently wipe a debt that has no soft-pull row (2026-07-24
    # mortgage-wipe incident).
    touched_categories = set()

    if deleted_entries:
        del_qs = SoftPullEntry.objects.filter(
            id__in=deleted_entries, user_id=user_id
        )
        touched_categories.update(del_qs.values_list("category", flat=True))
        del_qs.delete()

    for entry_data in updated_entries:
        try:
            entry = SoftPullEntry.objects.get(
                id=entry_data["id"], user_id=user_id
            )
            entry.balance_amount = _clean_amount(
                entry_data.get("balance_amount", 0)
            )
            entry.payment_amount = _clean_amount(
                entry_data.get("payment_amount", 0)
            )
            # Preserve the saved choice if an older client omits the flag.
            if "flag_for_including" in entry_data:
                entry.flag_for_including = bool(entry_data["flag_for_including"])
            _apply_debt_status(entry, entry_data)
            if "category" in entry_data:
                entry.category = entry_data.get("category")
            # EXSTNGIMPL-299. Conditional for the same reason the assignments in
            # _apply_soft_pull_row are: the soft-pull page never sends these, and
            # assigning them unconditionally would clear on every save what the
            # dashboard set.
            if "interest_rate" in entry_data:
                entry.interest_rate = _clean_interest_rate(
                    entry_data.get("interest_rate")
                )
            if "ownership" in entry_data:
                entry.ownership = _clean_ownership(entry_data.get("ownership"))
            if "subcategory" in entry_data:
                entry.subcategory = entry_data.get("subcategory") or None
            if "account_name" in entry_data:
                entry.lender = entry_data.get("account_name") or ""
            entry.save()
            touched_categories.add(entry.category)
        except SoftPullEntry.DoesNotExist:
            logger.warning(
                f"Entry with id {entry_data['id']} not found for user {user_id}"
            )
            continue

    for entry_data in new_entries:
        form = SoftPullEntryForm(
            {
                "category": entry_data.get("category"),
                "balance_amount": entry_data.get("balance_amount", 0),
                "payment_amount": entry_data.get("payment_amount", 0),
                "lender": entry_data.get("account_name", ""),
            }
        )

        if not form.is_valid():
            # EXSTNGIMPL-341: hold the slot. created_entry_ids is paired back
            # up with the elements the page sent BY INDEX, so skipping a row
            # here does not merely lose one id -- it shifts every later id one
            # place left and stamps it onto the wrong element. That element
            # then carries another row's id and the next Save overwrites that
            # row with its figures, which is worse than the duplicate this
            # list exists to prevent. None is the "no id" the page already
            # skips on.
            logger.warning(
                f"Soft-pull row rejected for user {user_id}: {form.errors.as_json()}"
            )
            created_entry_ids.append(None)
            continue

        category = entry_data.get("category")
        token = entry_data.get("client_token")

        # A token identifies the same account across re-pulls, so a second
        # Pre-Fi pull refreshes the row instead of duplicating it. Manual
        # rows have no token and always create.
        existing = None
        if token:
            existing = SoftPullEntry.objects.filter(
                user_id=user_id, client_token=token
            ).first()

        entry = existing or form.save(commit=False)
        _apply_soft_pull_row(
            entry, entry_data, user_id=user_id, user_fin_id=user_fin_id
        )
        entry.save()
        touched_categories.add(category)
        if not existing:
            saved_new_entries += 1
        # EXSTNGIMPL-341: hand the row's id back so the page can stamp it on
        # the element it just sent. Without it the element stays id-less,
        # lands in new_entries again on the next Save and inserts a SECOND
        # copy -- which is how 53 clients accumulated 98 surplus rows and
        # $777,726 of double-counted balance.
        #
        # Appended for EVERY row in this loop, new or refreshed, and in
        # payload order -- see the rejected-row branch above for why the
        # alignment is load-bearing.
        created_entry_ids.append(entry.id)

    # Update financial status (preserve categories this save did not touch --
    # see the safeguard note there).
    update_financial_status_from_soft_pull(
        user_id, user_fin_id, touched_categories=touched_categories,
        synced_by=synced_by,
    )

    # Update open_accounts_count in FinancialMetrics
    total_entries_count = SoftPullEntry.objects.filter(user_id=user_id).count()
    financial_metrics, created = FinancialMetrics.objects.get_or_create(
        user_id=user_id, defaults={"open_accounts_count": total_entries_count}
    )
    if not created:
        financial_metrics.open_accounts_count = total_entries_count
        financial_metrics.save()

    return saved_new_entries, created_entry_ids


@login_required
def save_soft_pull_entry(request, user_id):
    """Handle saving soft pull entries via AJAX - supports both single and batch operations"""
    if request.method == "POST":
        try:
            # No order_by, so this leans on first() falling back to
            # order_by("pk") -- which resolves to the same lowest-id row that
            # _soft_pull_entries_for and _persist_partner_rows select via an
            # explicit .order_by("financial_status_id"). That equivalence is
            # load-bearing for the 3,271 clients with several rows: add
            # Meta.ordering to FinancialStatus and this path starts writing to
            # a row the household view does not read.
            financial_status = FinancialStatus.objects.filter(user_id=user_id).first()
            user_fin_id = financial_status.financial_status_id if financial_status else None

            content_type = request.content_type
            if 'application/json' in content_type:
                # Handle batch request with new format
                import json
                data = json.loads(request.body)
                
                # Check if this is the new format with separate arrays
                if (
                    'new_entries' in data
                    or 'updated_entries' in data
                    or 'deleted_entries' in data
                    or 'affordability' in data
                    or 'requested_cash_out' in data
                    or 'home_market_value' in data
                    or 'user_details' in data
                    or 'benefit_overrides' in data
                ):
                    new_entries = data.get('new_entries', [])
                    updated_entries = data.get('updated_entries', [])
                    deleted_entries = data.get('deleted_entries', [])
                    affordability = data.get('affordability')
                    requested_cash_out = data.get('requested_cash_out', '__absent__')
                    home_market_value = data.get('home_market_value', '__absent__')
                    # EXSTNGIMPL-382. Only the fields the rep changed are
                    # sent, so an empty dict is "nothing to do".
                    user_details = data.get('user_details') or {}
                    benefit_overrides = data.get('benefit_overrides') or {}

                    has_entry_ops = bool(
                        new_entries or updated_entries or deleted_entries
                    )
                    has_afford = affordability is not None
                    has_cash = requested_cash_out != '__absent__'
                    has_home_value = home_market_value != '__absent__'
                    has_details = bool(user_details)
                    has_overrides = bool(benefit_overrides)
                    edited_by = request.user.username

                    if not (
                        has_entry_ops or has_afford or has_cash or has_home_value
                        or has_details or has_overrides
                    ):
                        return JsonResponse({
                            'success': True,
                            'message': 'No changes to save.'
                        })
                    
                    # EXSTNGIMPL-366. Two separate things used to live in one
                    # try/except: the writes, and the re-render of the benefits
                    # panel that follows them. None of the apply_* helpers opens
                    # a transaction, so by the time the render ran every write
                    # was already committed -- and any error it raised came back
                    # to the rep as "Error saving entries", over data that was
                    # on disk.
                    #
                    # This is not what Vanessa hit; that was a ReferenceError on
                    # the page (see saveAllChanges in soft_pull.html), and
                    # re-rendering the panel for 300 sampled client files raised
                    # nothing. It is the same lie by a second route, reachable
                    # from any client file whose figures the panel cannot render,
                    # so it is closed here rather than left to be rediscovered.
                    #
                    # The writes now share one transaction, so a failure part
                    # way through leaves nothing behind and "failed" is true.
                    # The render happens after the commit and can no longer
                    # speak for the save.
                    try:
                        with transaction.atomic():
                            # Household-dominant (2026-10-21): the shared
                            # fields before this save, synced to the partner
                            # in this same transaction below.
                            household_before = household_sync.shared_snapshot(user_id)
                            saved_new_entries = 0
                            created_entry_ids = []
                            # EXSTNGIMPL-382: what this save changed, written
                            # to ClientFieldEdit in the same transaction.
                            field_edits = []
                            # The house figures as stored before this save, so
                            # the ones it changes can go onto the co-borrower's
                            # file below.
                            property_before = household_property.snapshot(financial_status)
                            if has_entry_ops:
                                saved_new_entries, created_entry_ids = _apply_soft_pull_batch(
                                    user_id,
                                    user_fin_id,
                                    new_entries=new_entries,
                                    updated_entries=updated_entries,
                                    deleted_entries=deleted_entries,
                                    synced_by=edited_by,
                                )

                            if has_afford:
                                afford_before = _affordability_snapshot(user_id, user_fin_id)
                                ok, err = apply_soft_pull_affordability_updates(
                                    user_id, user_fin_id, affordability
                                )
                                if not ok:
                                    transaction.set_rollback(True)
                                    return JsonResponse({
                                        'success': False,
                                        'message': err or 'Could not save affordability fields.',
                                    })
                                field_edits += _affordability_edits(
                                    afford_before,
                                    _affordability_snapshot(user_id, user_fin_id),
                                    affordability,
                                    user_fin_id,
                                )

                            if has_details:
                                ok, err, field, edits = apply_soft_pull_user_details(
                                    user_id, user_details
                                )
                                if not ok:
                                    transaction.set_rollback(True)
                                    return JsonResponse({
                                        'success': False,
                                        'message': err or 'Could not save the client details.',
                                        'field': field,
                                    })
                                field_edits += edits

                            if has_overrides:
                                ok, err, field, edits = apply_soft_pull_benefit_overrides(
                                    user_id, benefit_overrides, edited_by
                                )
                                if not ok:
                                    transaction.set_rollback(True)
                                    return JsonResponse({
                                        'success': False,
                                        'message': err or 'Could not save the benefit figures.',
                                        'field': field,
                                    })
                                field_edits += edits

                            if has_cash:
                                ok, err = apply_requested_cash_out(
                                    user_id, user_fin_id, requested_cash_out
                                )
                                if not ok:
                                    transaction.set_rollback(True)
                                    return JsonResponse({
                                        'success': False,
                                        'message': err or 'Could not save the cash request.',
                                    })

                            if has_home_value:
                                ok, err = apply_home_market_value(
                                    user_id, user_fin_id, home_market_value
                                )
                                if not ok:
                                    transaction.set_rollback(True)
                                    return JsonResponse({
                                        'success': False,
                                        'message': err or 'Could not save the home value.',
                                    })

                            copied_message = ""
                            if financial_status is not None and (has_afford or has_home_value):
                                financial_status.refresh_from_db()
                                copied_message = _copy_property_to_partner(
                                    financial_status.user,
                                    household_property.changes_between(
                                        property_before,
                                        household_property.snapshot(financial_status),
                                    ),
                                    edited_by=edited_by,
                                    screen="soft_pull",
                                )

                            message_parts = []
                            if has_entry_ops:
                                message_parts.append(
                                    f'Successfully saved {saved_new_entries} new entries, '
                                    f'updated {len(updated_entries)} entries, and deleted {len(deleted_entries)} entries.'
                                )
                            if has_afford:
                                message_parts.append(
                                    'Affordability / home-cost fields updated.'
                                )
                            if has_cash:
                                message_parts.append('Cash request updated.')
                            if has_home_value:
                                message_parts.append('Home value updated.')
                            if has_details:
                                message_parts.append('Client details updated.')
                            if has_overrides:
                                message_parts.append('Benefit figures updated.')
                            if copied_message:
                                message_parts.append(copied_message)
                            message = (
                                ' '.join(message_parts)
                                if message_parts
                                else 'Saved.'
                            )
                            _record_field_edits(user_id, field_edits, edited_by)
                            household_sync.sync_after_save(
                                user_id, household_before, edited_by, "soft_pull"
                            )
                    except Exception as e:
                        logger.error(f"Error saving soft pull entries: {str(e)}")
                        return JsonResponse({
                            'success': False,
                            'message': f'Error saving entries: {str(e)}'
                        })

                    # Committed. Everything below is presentation: if it fails
                    # the rep still gets a truthful success, and the panel is
                    # left alone.
                    #
                    # benefits_refreshed carries the difference. An empty
                    # benefits_html on its own is indistinguishable from
                    # "nothing to update", so the page kept showing the old
                    # figures beside a success message with nothing to say they
                    # were stale -- quietly wrong numbers, which is what this
                    # ticket is about in the first place.
                    benefits_html = ""
                    benefits_refreshed = True
                    panel_values = None
                    try:
                        refreshed = get_user_financial_data(user_id)
                        # The left-hand fields, as stored, so the page shows
                        # what a reload would (a phone typed with dashes
                        # comes back in its stored form).
                        panel_values = _summary_panel_values(refreshed)
                        benefits_html = _soft_pull_benefits_html(
                            request, user_id, refreshed
                        )
                    except Exception as e:
                        benefits_refreshed = False
                        logger.exception(
                            "Soft pull save for user %s succeeded, but the "
                            "benefits panel could not be re-rendered: %s",
                            user_id,
                            e,
                        )

                    return JsonResponse(
                        {
                            "success": True,
                            "message": message,
                            "benefits_html": benefits_html,
                            # False means the figures on screen are stale and
                            # the page must say so.
                            "benefits_refreshed": benefits_refreshed,
                            # EXSTNGIMPL-341. One id per row of
                            # new_entries, same order, so the page can
                            # stamp each element it just created. See the
                            # append site for why the order is load-bearing.
                            "created_entry_ids": created_entry_ids,
                            # EXSTNGIMPL-382. None when the re-read failed;
                            # the page then keeps what the rep typed.
                            "user_details": panel_values,
                            # "" unless the house figures were also copied to
                            # the co-borrower's file; the page says so.
                            "copied_to_partner": copied_message,
                        }
                    )

        except Exception as e:
            return JsonResponse({
                'success': False,
                'message': f'An error occurred: {str(e)}'
            })

    return JsonResponse({
        'success': False,
        'message': 'Invalid request method'
    })


@login_required
def preview_soft_pull_benefits(request, user_id):
    """Recalculate soft-pull benefits from the current UI payload without saving."""
    if request.method != "POST":
        return JsonResponse({"success": False, "message": "Invalid request method"})

    try:
        financial_status = FinancialStatus.objects.filter(user_id=user_id).first()
        user_fin_id = financial_status.financial_status_id if financial_status else None

        if "application/json" not in (request.content_type or ""):
            return JsonResponse({"success": False, "message": "Invalid content type"})

        import json

        data = json.loads(request.body)
        new_entries = data.get("new_entries", [])
        updated_entries = data.get("updated_entries", [])
        deleted_entries = data.get("deleted_entries", [])
        affordability = data.get("affordability")
        requested_cash_out = data.get("requested_cash_out", "__absent__")
        home_market_value = data.get("home_market_value", "__absent__")
        user_details = data.get("user_details") or {}
        benefit_overrides = data.get("benefit_overrides") or {}

        with transaction.atomic():
            # Household-dominant (2026-10-21): the preview is synced and the
            # household profile recomputed INSIDE this rolled-back block, so a
            # household member's preview shows the household figures the Save
            # would produce, and nothing of it survives.
            household_before = household_sync.shared_snapshot(user_id)
            touched_categories = set()

            if deleted_entries:
                del_qs = SoftPullEntry.objects.filter(id__in=deleted_entries, user_id=user_id)
                touched_categories.update(del_qs.values_list("category", flat=True))
                del_qs.delete()

            for entry_data in updated_entries:
                try:
                    entry = SoftPullEntry.objects.get(
                        id=entry_data["id"],
                        user_id=user_id,
                    )
                except SoftPullEntry.DoesNotExist:
                    continue

                entry.balance_amount = entry_data.get("balance_amount", 0)
                entry.payment_amount = entry_data.get("payment_amount", 0)
                if "flag_for_including" in entry_data:
                    entry.flag_for_including = bool(entry_data["flag_for_including"])
                _apply_debt_status(entry, entry_data)
                if "category" in entry_data:
                    entry.category = entry_data.get("category")
                entry.save()
                touched_categories.add(entry.category)

            for entry_data in new_entries:
                form = SoftPullEntryForm(
                    {
                        "category": entry_data.get("category"),
                        "balance_amount": entry_data.get("balance_amount", 0),
                        "payment_amount": entry_data.get("payment_amount", 0),
                        "lender": entry_data.get("account_name", ""),
                    }
                )
                if not form.is_valid():
                    continue

                category = entry_data.get("category")
                token = entry_data.get("client_token")
                existing = None
                if token:
                    existing = SoftPullEntry.objects.filter(
                        user_id=user_id, client_token=token
                    ).first()

                entry = existing or form.save(commit=False)
                _apply_soft_pull_row(
                    entry, entry_data,
                    user_id=user_id,
                    user_fin_id=user_fin_id,
                )
                entry.save()
                touched_categories.add(category)

            # Always recompute FinancialStatus from soft-pull rows (same as
            # save_soft_pull_entry). Do not gate on touched_categories: an
            # affordability-only preview still needs current debt totals on FS
            # before benefit numbers are calculated.
            update_financial_status_from_soft_pull(
                user_id, user_fin_id, touched_categories=touched_categories
            )

            if affordability is not None:
                ok, err = apply_soft_pull_affordability_updates(
                    user_id, user_fin_id, affordability
                )
                if not ok:
                    transaction.set_rollback(True)
                    return JsonResponse(
                        {
                            "success": False,
                            "message": err or "Could not calculate affordability fields.",
                        }
                    )

            # "__absent__" (not None) distinguishes "the page said nothing about
            # cash" from "the rep cleared it" -- the latter must write NULL.
            if requested_cash_out != "__absent__":
                ok, err = apply_requested_cash_out(
                    user_id, user_fin_id, requested_cash_out
                )
                if not ok:
                    transaction.set_rollback(True)
                    return JsonResponse({"success": False, "message": err})

            if home_market_value != "__absent__":
                ok, err = apply_home_market_value(
                    user_id, user_fin_id, home_market_value
                )
                if not ok:
                    transaction.set_rollback(True)
                    return JsonResponse({"success": False, "message": err})

            # EXSTNGIMPL-382. FICO and birth date move the figures, and a
            # pending override has to show on its card before the Save --
            # both are applied here and rolled back with everything else.
            # A detail the Save would refuse (say, an email another client
            # has) must not blank the figures while the rep is still on the
            # call: preview without it, and let the Save say what is wrong.
            # Every check runs before any write, and all of it rolls back.
            if user_details:
                apply_soft_pull_user_details(user_id, user_details)

            if benefit_overrides:
                ok, err, field, _edits = apply_soft_pull_benefit_overrides(
                    user_id, benefit_overrides, request.user.username
                )
                if not ok:
                    transaction.set_rollback(True)
                    return JsonResponse({"success": False, "message": err, "field": field})

            household_sync.sync_after_save(
                user_id, household_before, request.user.username, "soft_pull_preview"
            )
            refreshed = get_user_financial_data(user_id)
            benefits_html = _soft_pull_benefits_html(request, user_id, refreshed)
            # The engine's totals and DTI for the rows as the page has them
            # now, already rounded: the page prints these, never its own sums.
            engine_figures = figures.soft_pull_figures(
                (refreshed.get("calculated_data") or {}).get("display") or {}
            )
            transaction.set_rollback(True)

        return JsonResponse(
            {"success": True, "benefits_html": benefits_html, "figures": engine_figures}
        )

    except Exception as e:
        logger.error(f"Error previewing soft pull benefits: {str(e)}")
        return JsonResponse(
            {"success": False, "message": f"Error previewing benefits: {str(e)}"}
        )


PREFI_DISCLAIMER_VERSION = "v2"
# Two-borrower household copy is a different disclosure, so it carries its own
# version. The version is stored per PreFiPrequalification row; different text
# must never share a version.
PREFI_DISCLAIMER_VERSION_HOUSEHOLD = "v4"


def _prefi_client_ip(request):
    """The requester's IP from X-Forwarded-For, read the way only our own
    proxies can write it; REMOTE_ADDR when there is no header.

    The load balancer APPENDS the address it saw, and the Elastic Beanstalk
    nginx appends the balancer's, so the client is the entry
    settings.TRUSTED_PROXY_HOPS (2) places from the right. Everything left of
    that came from the client and can say anything -- the old first-hop read
    let any caller choose the consent IP recorded for an FCRA pull. With fewer
    entries than hops (no balancer, local), the leftmost is used, which a
    trusted proxy wrote. A value that is not an IP falls back to REMOTE_ADDR.

    GenericIPAddressField needs a valid literal, so 0.0.0.0 is the
    'unknown origin' sentinel -- it only fires for requests that bypass the
    HTTP stack (e.g. the Django test client with no REMOTE_ADDR).
    """
    from django.core.validators import validate_ipv46_address

    remote = request.META.get("REMOTE_ADDR") or "0.0.0.0"
    forwarded = [
        part.strip()
        for part in (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")
        if part.strip()
    ]
    if not forwarded:
        return remote
    hops = max(1, int(getattr(settings, "TRUSTED_PROXY_HOPS", 2)))
    candidate = forwarded[max(0, len(forwarded) - hops)]
    try:
        validate_ipv46_address(candidate)
    except ValidationError:
        return remote
    return candidate


def _financial_status_is_ambiguous(user):
    """True when this client's soft-pull write target is not their display row.

    EXSTNGIMPL-330. Soft-pull data is scoped to the LOWEST financial_status_id
    (_resolve_user_fin_id, _persist_partner_rows and _soft_pull_entries_for all
    agree, deliberately -- see _soft_pull_entries_for for why re-pointing them
    is a data migration rather than a code change). get_user_financial_data
    renders latest_financial_status, the NEWEST row by created_at. For a client
    with one row those are the same row; for the 3,271 production clients with
    more than one they are never the same row.

    So a write lands where the profile, the savings figure and the client's PDF
    do not read: fresh bureau data, invisible. Two callers act on this -- the
    household autosave refuses outright, because no rep is watching and the
    inquiry costs money; the client's own page renders a banner, because a rep
    is there and can decide.

    Takes a Users instance rather than an id because latest_financial_status
    reads user.financialstatus_set and both callers already hold the object.
    """
    if user is None:
        return False
    rows = list(user.financialstatus_set.all())
    if len(rows) < 2:
        return False
    display_row = latest_financial_status(user)
    write_target = min(row.financial_status_id for row in rows)
    return bool(display_row) and display_row.financial_status_id != write_target


class PartnerFinancialStatusMissing(Exception):
    """The partner has no FinancialStatus row to hang soft-pull rows off.

    Raised rather than returned so the condition cannot be mistaken for "the
    report contained no accounts". Both used to surface as 0, which is how a
    silent failure gets rendered to a rep as "saved 0 rows" -- a success
    message for a save that did not happen.
    """


def _persist_partner_rows(partner_user_id, rows):
    """Write a household partner's Pre-Fi rows to their own soft_pull_entries.

    Returns the number of rows written, which on any successful call is
    len(rows) -- there is no partial-success return value. Raises
    PartnerFinancialStatusMissing when the partner has no FinancialStatus row;
    callers must distinguish that from a zero-row report.

    The parameter is named partner_user_id, not user_id, because the caller
    runs inside prefi_prequalify(request, user_id) where two client ids are in
    scope. Passing the wrong one writes one spouse's debts into the other's
    file, and at the call site the correct call and the bug look identical.

    Deliberately narrow:

    - Scopes to the partner's LOWEST financial_status_id, the row
      _soft_pull_entries_for selects. Miss this and the rows save but the
      household view cannot see them.
    - Upserts by client_token, so a re-pull refreshes an account in place
      instead of duplicating it.
    - Never deletes. Manual rows carry no token, and an account that dropped
      off the report is a rep's call to remove, not ours.
    - Never overwrites an existing row's flag_for_including. That column is the
      rep's include/exclude decision, made on the partner's own page, and this
      path has no rep to re-make it. A new row still takes the vendor's flag.
    - Recomputes the partner's FinancialStatus, passing touched_categories and
      never None (EXSTNGIMPL-330). It used to skip the recompute entirely, on
      the grounds that the household view reads soft_pull_entries directly. But
      everything ELSE reads FinancialStatus, and the rep's own Save path does
      recompute -- so a one-click household pull moved the on-screen spouse's
      balance to today and left the partner's at its bulk-import figure,
      widening the two-spouse mortgage gap this ticket exists to close.
      touched_categories is what makes the recompute safe here: None triggers
      the legacy full recompute, which zeroes every category with no soft-pull
      rows (the 2026-07-24 mortgage-wipe incident). This path has no rep
      reviewing the result, so a debt absent from the report must keep its
      stored value rather than be deleted by a background write.
    - All-or-nothing. Without the atomic block each save is its own autocommit,
      so a failure partway through leaves the partner holding a PARTIAL debt
      list that the household view renders as complete -- an understated
      balance on a record nobody reviews, since this path has no rep sign-off.
      All-or-nothing also makes the caller's retry safe: a failed autosave
      leaves the file untouched and the next pull upserts cleanly.

    Known limits:

    - A row with no client_token always inserts, so re-pulling tokenless rows
      would duplicate them. Latent today: mapping.py sets a token on every row
      it emits, on both the loan and the tradeline path.
    - Rows sharing one token within a single call collapse to the last one.
    """
    financial_status = (
        FinancialStatus.objects.filter(user_id=partner_user_id)
        .order_by("financial_status_id")
        .first()
    )
    if financial_status is None:
        # Nothing to hang the rows off; the household view would not find them.
        # Raised, not returned as 0 -- see PartnerFinancialStatusMissing.
        logger.warning(
            "no financial_status for household partner %s", partner_user_id
        )
        raise PartnerFinancialStatusMissing(partner_user_id)
    user_fin_id = financial_status.financial_status_id

    written = 0
    touched_categories = set()
    with transaction.atomic():
        for entry_data in rows:
            token = entry_data.get("client_token")
            existing = None
            if token:
                # partner_user_id is half of this filter deliberately:
                # client_token is only unique within one report, so token alone
                # would let one client's pull overwrite another client's row.
                existing = SoftPullEntry.objects.filter(
                    user_id=partner_user_id, client_token=token
                ).first()
            # Strip the vendor's flag_for_including from an UPDATE. That key is
            # the rep's include/exclude decision, and _apply_soft_pull_row only
            # preserves it when it is absent -- but to_soft_pull_rows sets it on
            # every row it emits, so passing the payload through unchanged
            # overwrites the decision on every re-pull. The self path is safe
            # because the page re-sends each row's on-screen tick; this path has
            # no screen and no rep, so the stored value is the only record of
            # what was decided. A NEW row still takes the vendor's flag, which
            # is what excludes a zero-balance account up front.
            row = entry_data
            if existing is not None:
                row = {
                    key: value
                    for key, value in entry_data.items()
                    if key != "flag_for_including"
                }
            entry = _apply_soft_pull_row(
                existing or SoftPullEntry(), row,
                user_id=partner_user_id, user_fin_id=user_fin_id,
            )
            entry.save()
            touched_categories.add(entry.category)
            written += 1

        # Inside the atomic block, not after it: a partner left holding new
        # rows under old totals is an inconsistent file that the household
        # view renders as complete -- the same failure the block already
        # exists to prevent, one layer up.
        update_financial_status_from_soft_pull(
            partner_user_id, user_fin_id, touched_categories=touched_categories
        )
    return written


def _resolve_user_fin_id(user_id):
    """The financial_status row soft-pull data is scoped to, or None.

    Mirrors the lookup _persist_partner_rows performs: LOWEST
    financial_status_id, not the most recent. That helper's own docstring
    explains why -- it is the row _soft_pull_entries_for (the household view's
    reader) selects, so matching anything else would let adverse items and
    soft-pull entries land on different financial_status revisions for a
    client with more than one (3,271 of them, as of this writing).

    Returning None rather than raising is deliberate: the caller logs and
    skips, because a person with no financial_status row has no correct row to
    write against.
    """
    return (
        FinancialStatus.objects.filter(user_id=user_id)
        .order_by("financial_status_id")
        .values_list("financial_status_id", flat=True)
        .first()
    )


def _modeled_snapshot(lead):
    """The client's modeled figures as JSON: the financial_status row the
    profile renders (latest_financial_status, the newest) plus users.fico.

    Stored on the Success prefi row so each pull is an exact modeled-vs-credit
    pair for the soft-pull harness. Round-tripped through DjangoJSONEncoder
    here, so a Decimal or date can never make the row's INSERT raise.

    prior_soft_pull: the client already had soft-pull rows (any source, so
    hand-typed iSoftpull PDFs too) or an earlier successful Pre-Fi pull. The
    figures above may then come partly from that earlier credit report, so the
    harness should flag or skip the pair rather than grade it as a pure model.
    """
    from sales_app.models import PreFiPrequalification

    fs = latest_financial_status(lead)
    snap = model_to_dict(fs) if fs else {}
    snap["financial_status_id"] = fs.financial_status_id if fs else None
    snap["created_at"] = fs.created_at if fs else None
    snap["fico"] = lead.fico
    snap["prior_soft_pull"] = (
        SoftPullEntry.objects.filter(user_id=lead.user_id).exists()
        or PreFiPrequalification.objects.filter(
            user_id=lead.user_id, status="Success"
        ).exists()
    )
    return json.loads(json.dumps(snap, cls=DjangoJSONEncoder))


def _persist_adverse(user_id, user_fin_id, prequalification_id, report_text, rows):
    """Store the report's adverse sections for one person. Replaces on re-pull.

    Called at PULL time, not Save: these are bureau facts with nothing for a
    rep to review, and keeping them off the browser round-trip means a client
    cannot tamper with credit-report facts before they are stored.

    No financial_status row -> writes nothing. Adverse items are scoped by
    user_fin_id so they line up with soft_pull_entries; without one there is no
    correct row to write, and a retry would not help. Same reasoning as
    PartnerFinancialStatusMissing in _persist_partner_rows.
    """
    from sales_app.models import SoftPullAdverseItem, SoftPullCreditSummary
    from sales_app.utils.prefi.adverse import (
        attach_collections,
        attach_late_pays,
        parse_adverse,
    )

    if user_fin_id is None:
        logger.warning(
            "Skipping adverse credit for user %s: no financial_status row", user_id
        )
        return

    # parse_adverse takes only text, so its own failure log cannot name the
    # consumer. Log the ids here so the two lines can be joined in production.
    parsed = parse_adverse(report_text)
    if parsed["failed_sections"]:
        logger.warning(
            "Adverse parse incomplete for user %s (prequalification %s): %s",
            user_id,
            prequalification_id,
            ", ".join(parsed["failed_sections"]),
        )

    items = []

    for late_pay in attach_late_pays(parsed["late_pays"], rows or []):
        items.append(
            SoftPullAdverseItem(
                user_id=user_id,
                user_fin_id=user_fin_id,
                prequalification_id=prequalification_id,
                kind=SoftPullAdverseItem.Kind.LATE_PAY,
                lender=(late_pay.get("lender") or "")[:100] or None,
                matched_client_token=late_pay.get("matched_client_token"),
                account_status=late_pay.get("account_status"),
                account_closed_date=late_pay.get("account_closed_date"),
                history_shape=late_pay.get("history_shape"),
                detail=late_pay.get("detail"),
                worst_severity_days=late_pay.get("worst_severity_days"),
                latest_event_month=late_pay.get("latest_event_month"),
                event_count=late_pay.get("event_count"),
                events_truncated=late_pay.get("events_truncated", False),
            )
        )

    # Attached for the same reason late pays are: a charged-off account the
    # bureau still reports OPEN also appears in an open accounts section, and
    # a rep reading that row needs to see the charge-off ON it rather than
    # having to spot the lender again in the person-level list below. Most
    # rows still attach to nothing -- see attach_collections on why that is
    # the correct outcome and not a shortfall.
    for collection in attach_collections(parsed["collections"], rows or []):
        items.append(
            SoftPullAdverseItem(
                user_id=user_id,
                user_fin_id=user_fin_id,
                prequalification_id=prequalification_id,
                kind=SoftPullAdverseItem.Kind.COLLECTION,
                matched_client_token=collection.get("matched_client_token"),
                # lender is varchar(100) and the report prefix is untruncated.
                # An oversized value would abort the whole batch -- the exact
                # failure already open against _persist_partner_rows.
                lender=(collection.get("lender") or "")[:100] or None,
                remark=(collection.get("remark") or "")[:60] or None,
                opened_year=collection.get("opened_year"),
                account_status=collection.get("account_status"),
                balance_amount=collection.get("balance_amount"),
            )
        )

    for factor in parsed["credit_factors"]:
        items.append(
            SoftPullAdverseItem(
                user_id=user_id,
                user_fin_id=user_fin_id,
                prequalification_id=prequalification_id,
                kind=SoftPullAdverseItem.Kind.CREDIT_FACTOR,
                detail=factor,
            )
        )

    # ONLY delete the kinds we actually parsed. A section whose parser threw is
    # in failed_sections, and blanket-deleting it would erase a consumer's
    # previously-stored delinquency on a re-pull that hit a parser bug -- then
    # show the rep a zero. That is the same failure class that once wiped a
    # real client's mortgage here; see softpull-save-wipes-financialstatus.
    failed = set(parsed["failed_sections"])
    replaceable = [
        kind
        for section, kind in (
            ("late_pays", SoftPullAdverseItem.Kind.LATE_PAY),
            ("collections", SoftPullAdverseItem.Kind.COLLECTION),
            ("credit_factors", SoftPullAdverseItem.Kind.CREDIT_FACTOR),
        )
        if section not in failed
    ]
    # `items` only ever contains rows from sections that parsed, because a
    # failed section yields an empty list from parse_adverse -- so no extra
    # filtering is needed on the insert side. `replaceable` governs the
    # DELETE only.

    # The summary ROW is always written -- it carries parse_failed_sections,
    # which is how a rep-facing page knows to say "could not read" instead of
    # showing a zero. Only the COUNT columns are withheld when the summary
    # parser threw: a count we could not read is not a count of nothing.
    defaults = {
        "prequalification_id": prequalification_id,
        "parse_failed_sections": ",".join(parsed["failed_sections"]) or None,
    }
    if "summary" not in failed:
        defaults.update(parsed["summary"])

    with transaction.atomic():
        SoftPullAdverseItem.objects.filter(
            user_id=user_id, user_fin_id=user_fin_id, kind__in=replaceable
        ).delete()
        if items:
            SoftPullAdverseItem.objects.bulk_create(items)
        SoftPullCreditSummary.objects.update_or_create(
            user_id=user_id, user_fin_id=user_fin_id, defaults=defaults
        )


@dataclasses.dataclass
class PrefiPullResult:
    """What one Pre-Fi pull produced. `error` is set exactly when it failed."""

    error: "str | None" = None
    status: int = 200
    data: "dict | None" = None
    rows: list = dataclasses.field(default_factory=list)


def _prefi_clean(value):
    # Lead fields can come back as non-strings (e.g. a ZIP stored numerically
    # returns an int), so coerce before stripping. Returns None when empty.
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _prefi_missing_fields(lead):
    """What the vendor requires that this lead lacks, as rep-facing labels."""
    return [
        label
        for label, value in (
            ("first name", lead.first_name),
            ("last name", lead.last_name),
            ("email", lead.email),
            ("phone", lead.phone_number),
        )
        if not _prefi_clean(value)
    ]


def _run_prefi_pull(
    lead,
    *,
    requested_by,
    consent_ip,
    consent_dt,
    disclaimer_version,
    consent_record=None,
    ledger_caller=None,
):
    """Run one rep-initiated Pre-Fi pull for `lead` and file its consent record.

    Lifted out of prefi_prequalify, unchanged, so Quick Register
    (quick_register) runs the identical vendor call, writes the identical
    append-only PreFiPrequalification row on every attempt that reaches the
    vendor (and none for a local name refusal), and persists adverse credit
    and property entries the same way. The CALLER owns consent: it must have
    the borrower's affirmative FCRA consent, under `disclaimer_version`,
    before calling, and must have checked _prefi_missing_fields().

    `consent_record` (Quick Register) links the prefi row to the
    lead_consent_records row that authorized it. `ledger_caller`, when given,
    also writes one ApiCallLedger row (endpoint PreFiPrequalify) per attempt
    that reaches the vendor, attributed to the current rep; the soft-pull
    page passes neither, so its behaviour is unchanged.

    Never writes soft_pull_entries; the caller decides whether rows are
    reviewed (the soft-pull page) or persisted.
    """
    from sales_app.models import PreFiPrequalification
    from sales_app.utils.prefi.errors import PreFiAuthError, PreFiError, PreFiNameError
    from sales_app.utils.prefi.mapping import (
        extract_fico,
        extract_score_range,
        to_soft_pull_rows,
    )
    from sales_app.utils.prefi.report import _pdf_text

    user_id = lead.user_id
    _clean = _prefi_clean

    def _record(status, data=None, error_text=None, modeled_snapshot=None):
        return PreFiPrequalification.objects.create(
            user_id=user_id,
            requested_by=requested_by,
            consent_ip=consent_ip,
            consent_date=consent_dt,
            disclaimer_version=disclaimer_version,
            consent_record=consent_record,
            prequalification_id=(data or {}).get("PreQualificationID"),
            prequalification_url=(data or {}).get("PreQualificationURL"),
            credit_freeze=((data or {}).get("CreditFreeze") == "Yes"),
            fico_score=extract_fico(data or {}),
            fico_range=extract_score_range(data or {}),
            status=status,
            error_text=error_text,
            modeled_snapshot=modeled_snapshot,
        )

    def _ledger(outcome):
        if ledger_caller is not None:
            _record_api_call(
                lead, outcome=outcome, caller=ledger_caller, endpoint="PreFiPrequalify"
            )

    try:
        data = prefi_client.prequalify(
            first_name=_clean(lead.first_name),
            last_name=_clean(lead.last_name),
            email=_clean(lead.email),
            phone=_clean(lead.phone_number),
            consent_ip=consent_ip,
            consent_date=consent_dt.isoformat(timespec="seconds"),
            address=_clean(lead.address),
            city=_clean(lead.city),
            state=_clean(lead.state),
            zip_code=format_zip_code(lead.zip_code) or None,
        )
    except PreFiAuthError:
        logger.exception("Pre-Fi auth failure for user %s", user_id)
        _ledger("error")
        _record("Unauthorized", error_text="auth")
        return PrefiPullResult(
            error="The soft pull service is not accepting our credentials. Tell an admin, "
            "then enter the accounts manually.",
            status=502,
        )
    except PreFiNameError as exc:
        # EXSTNGIMPL-376 review. No request left this server, so there is no
        # vendor transaction to record. prefi_prequalifications is the audit
        # record proving permissible purpose and is append-only; filing a
        # local refusal there as a "Failure" makes a pull that never happened
        # indistinguishable from one the vendor rejected. The rep still gets
        # the message, fixes the name, and the retry writes a real row.
        logger.info(
            "Pre-Fi name refused locally for user %s, nothing sent: %s",
            user_id,
            exc,
        )
        return PrefiPullResult(error=str(exc), status=422)
    except PreFiError as exc:
        _ledger("error")
        _record("Failure", error_text=str(exc))
        return PrefiPullResult(error=str(exc), status=422)
    except Exception:
        logger.exception("Pre-Fi call blew up for user %s", user_id)
        _ledger("error")
        _record("Failure", error_text="unexpected")
        return PrefiPullResult(
            error="The soft pull lookup failed. Enter the accounts manually.",
            status=502,
        )

    # Before fico_sync and any Save or autosave move the modeled figures.
    # Wrapped: the inquiry is billed, and no snapshot justifies losing it.
    try:
        snapshot = _modeled_snapshot(lead)
    except Exception:
        logger.exception("Modeled snapshot capture failed for user %s", user_id)
        snapshot = None
    _ledger("hit")
    _record("Success", data=data, modeled_snapshot=snapshot)
    # The pull's FICO becomes the client's (fico_sync precedence: the newest
    # score wins). Never raises: the inquiry is already billed.
    fico_sync.sync_after_pull(user_id, edited_by=requested_by)
    # The household's FICO is the lower of the two (household-dominant).
    household_sync.recompute_for_user(user_id)
    report_text = _pdf_text(data.get("ViabilityReportPDF"))
    rows = to_soft_pull_rows(data, user_id=user_id, report_text=report_text)

    # Adverse credit is persisted HERE, not at Save. Wrapped because the
    # inquiry is already billed and the consent row already written -- losing
    # the report on top of that is the worst outcome available, and no adverse
    # write justifies it. Same reasoning as the autosave guard below.
    try:
        _persist_adverse(
            user_id=user_id,
            user_fin_id=_resolve_user_fin_id(user_id),
            prequalification_id=(data or {}).get("PreQualificationID"),
            report_text=report_text,
            rows=rows,
        )
    except Exception:
        logger.exception("Adverse credit write failed for user %s", user_id)

    # EXSTNGIMPL-313: keep the property grouping. Properties[] carries address,
    # value, equity and owner per property, and every one of those fields was
    # discarded on every pull -- to_soft_pull_rows reads the array only to
    # flatten OpenLoans out of it. Additive: mortgage precedence is untouched
    # and no displayed number moves. Wrapped for the same reason as the
    # adverse write above -- the inquiry is billed, the consent row written,
    # and no secondary store justifies losing the response.
    try:
        persist_property_entries(
            data,
            user_id=user_id,
            # All FOUR columns: lead.address is the street alone, and the
            # vendor sends street + city + state + ZIP in one field. Passing
            # the street on its own could never match, so is_primary was
            # false for every property of every client.
            client_address=compose_client_address(
                getattr(lead, "address", None),
                getattr(lead, "city", None),
                getattr(lead, "state", None),
                getattr(lead, "zip_code", None),
            ),
        )
    except Exception:
        logger.exception("Property entry write failed for user %s", user_id)

    return PrefiPullResult(data=data, rows=rows)


@login_required
@require_http_methods(["POST"])
def prefi_prequalify(request, user_id):
    """Run a Pre-Fi soft pull for this lead and return soft-pull rows.

    Never writes soft_pull_entries: the rep reviews the returned rows on
    screen and saves them through the existing save path. This is the
    single-borrower pull. A linked household's pull -- one spouse, the other,
    or both from one button -- is prefi_household_pull, which also enforces
    the household cooldown.

    Holds the soft-pull lock (household-keyed, see _soft_pull_lock) across the
    vendor call, so it cannot run alongside a household or client-triggered
    pull for either spouse: 409 {"error": ...} if one is in flight.

    DOES write a PreFiPrequalification row on every attempt that reaches the
    vendor, success or failure: the inquiry happened either way and the
    consent record is the FCRA audit trail (Pre-Fi makes Goodloan the
    originator of the inquiry). Its disclaimer_version comes from the body.
    """
    from sales_app.models import Users

    try:
        body = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "Malformed request."}, status=400)

    if not body.get("consent"):
        return JsonResponse(
            {"error": "The borrower must agree to the FCRA consent disclaimer first."},
            status=400,
        )

    try:
        lead = Users.objects.get(user_id=user_id)
    except Users.DoesNotExist:
        return JsonResponse({"error": "Client not found."}, status=404)

    # The self path is deliberately NOT gated on _financial_status_is_ambiguous
    # -- a rep is on the page, sees the fs_row_ambiguous banner and can act.
    missing = _prefi_missing_fields(lead)
    if missing:
        return JsonResponse(
            {"error": f"The soft pull needs a {', '.join(missing)} for this client."},
            status=400,
        )

    # The single-borrower modal chooses its copy client-side and the server
    # genuinely cannot know which it rendered, so this path takes the caller's
    # word. prefi_household_pull forces its own.
    disclaimer_version = body.get("disclaimer_version") or PREFI_DISCLAIMER_VERSION

    with _soft_pull_lock(user_id) as acquired:
        if not acquired:
            return JsonResponse({"error": SOFT_PULL_IN_PROGRESS}, status=409)
        pull = _run_prefi_pull(
            lead,
            requested_by=request.user.get_username(),
            consent_ip=_prefi_client_ip(request),
            consent_dt=timezone.localtime(),
            disclaimer_version=disclaimer_version,
        )
    if pull.error is not None:
        return JsonResponse({"error": pull.error}, status=pull.status)
    return JsonResponse(_prefi_payload(pull))


# Rep-facing.
SOFT_PULL_IN_PROGRESS = (
    "A soft pull for this household is already running. Wait for it to finish."
)


def _prefi_payload(pull):
    """The rows and summary a successful rep pull returns to the page."""
    from sales_app.utils.prefi.mapping import extract_fico

    data, rows = pull.data, pull.rows
    return {
        "rows": rows,
        "warnings": data.get("Errors") or [],
        "summary": {
            "total": len(rows),
            "with_balance": sum(1 for r in rows if r["flag_for_including"]),
            "fico": extract_fico(data),
            "credit_freeze": data.get("CreditFreeze") == "Yes",
            "prequalification_url": data.get("PreQualificationURL"),
        },
    }


def _autosave_partner(payload, partner_user_id):
    """Write the partner's rows to the partner's own file; record the outcome
    in payload. Never raises.

    The payload always carries "autosaved", the number of rows written, plus
    "autosave_error" when that number is 0 for a bad reason:
    "no_financial_status" (the partner has no row to attach debts to) or
    "write_failed" (the write raised; see the log). Callers branch on the
    error key, never on the count: "autosaved": 0 with no error key means the
    report genuinely had no accounts.

    Nothing here may raise. The inquiry is already billed and the consent row
    already written, so losing the response on top of that is the worst
    available outcome: the rep sees an error page, the report is gone, and
    retrying costs a second pull of a real person's credit. The rows stay in
    the payload too, but the browser deliberately drops them: this is the
    OTHER spouse's page, and rendering the partner's accounts into its table
    would file one spouse's debts under the other. _persist_partner_rows is
    all-or-nothing, so a failed save leaves their file untouched.
    """
    try:
        # By keyword on purpose: two client ids are in scope, and naming the
        # parameter is what distinguishes this from the bug that writes one
        # spouse's debts into the other's file.
        payload["autosaved"] = _persist_partner_rows(
            partner_user_id=partner_user_id, rows=payload["rows"]
        )
    except PartnerFinancialStatusMissing:
        # Already logged as a warning by the helper. Distinct from
        # write_failed because the fix is different: this partner needs a
        # financial_status row before any autosave can ever work, so a
        # retry alone will not help.
        payload["autosaved"] = 0
        payload["autosave_error"] = "no_financial_status"
    except Exception:
        # Deliberately broad. Anything reaching here -- constraint
        # violation, oversized lender name, dropped connection -- is a
        # write we could not complete, and none of it justifies discarding
        # a paid-for report.
        logger.exception("household autosave failed for partner %s", partner_user_id)
        payload["autosaved"] = 0
        payload["autosave_error"] = "write_failed"


@login_required
@require_http_methods(["POST"])
def prefi_household_pull(request, user_id):
    """The one-button household soft pull: this client, their spouse, or both.

    ONE admitted household operation (Salvador, 2026-10-26): one lock, the
    cooldown checked once for the household, then one billable Pre-Fi request
    per selected member, each filed under its own person. A pull of either
    member starts the cooldown for both.

    Request: {"consent": true, "household_id": <id>, "members": [<user_id>, ...]}
    where members is this client (the page's user_id), the partner, or both.

    Responses:
        200 {"members": {"<user_id>": <result>, ...}}
            This client's result is prefi_prequalify's payload (rows for the
            rep to review). The partner's is the same plus "autosaved" /
            "autosave_error" (see _autosave_partner): their rows are written
            to their own file, because this page is not theirs. A member whose
            pull failed gets {"error": ...}; members are pulled this client
            first and the operation stops at the first failure, so a member
            missing from the dict was not pulled.
        400 malformed, no consent, or a member is missing pull fields
        403 the members are not this client and their household partner
        409 {"error": "multiple_financial_status"} (partner) or another pull
            for this household is running
        429 {"error": ..., "cooldownSecondsRemaining", "lastPulledAt"}

    Every refusal happens before the vendor call: it costs no inquiry and
    files no consent record.
    """
    from sales_app.models import Users

    try:
        body = json.loads(request.body or "{}")
        members = [int(m) for m in body.get("members") or []]
    except (ValueError, TypeError):
        return JsonResponse({"error": "Malformed request."}, status=400)

    if not body.get("consent"):
        return JsonResponse(
            {"error": "The borrower must agree to the FCRA consent disclaimer first."},
            status=400,
        )

    others = [m for m in dict.fromkeys(members) if m != user_id]
    if not members or len(others) > 1:
        return JsonResponse({"error": "Malformed request."}, status=400)
    partner_id = others[0] if others else None
    # This is what stops the endpoint writing into any client's file: the
    # named household's active membership must be exactly this pair.
    if partner_id is not None and not _household_autosave_allowed(
        body.get("household_id"), user_id, partner_id
    ):
        return JsonResponse(
            {"error": "Not authorised to save this client's soft pull."},
            status=403,
        )

    # This client first: a failed self pull stops the operation, and a half
    # executed one is worse than a clean failure the rep can retry whole.
    order = ([user_id] if user_id in members else []) + others
    leads = {lead.user_id: lead for lead in Users.objects.filter(user_id__in=order)}
    if len(leads) != len(order):
        return JsonResponse({"error": "Client not found."}, status=404)

    # EXSTNGIMPL-330. The partner's rows are written with no rep reviewing
    # them, so if the write would land on a row the portal does not display it
    # is a silent no-op that still costs a real credit inquiry.
    if partner_id is not None and _financial_status_is_ambiguous(leads[partner_id]):
        logger.warning(
            "refusing household autosave for user %s: soft-pull writes the "
            "lowest financial_status row, the portal renders the newest",
            partner_id,
        )
        return JsonResponse({"error": "multiple_financial_status"}, status=409)

    for member_id in order:
        missing = _prefi_missing_fields(leads[member_id])
        if missing:
            name = leads[member_id].first_name or f"client {member_id}"
            return JsonResponse(
                {"error": f"The soft pull needs a {', '.join(missing)} for {name}."},
                status=400,
            )

    consent_ip = _prefi_client_ip(request)
    results = {}

    def pull_member(member_id, consent_dt):
        pull = _run_prefi_pull(
            leads[member_id],
            requested_by=request.user.get_username(),
            consent_ip=consent_ip,
            consent_dt=consent_dt,
            # Not the body's: this disclosure can only come from the
            # two-borrower modal, so the server knows which copy was shown,
            # and this row is the FCRA record of it.
            disclaimer_version=PREFI_DISCLAIMER_VERSION_HOUSEHOLD,
        )
        if pull.error is not None:
            results[str(member_id)] = {"error": pull.error}
            return pull
        payload = _prefi_payload(pull)
        if member_id == partner_id:
            _autosave_partner(payload, partner_id)
        results[str(member_id)] = payload
        return pull

    admission = _admit_household_pull(user_id, order, pull_member)
    if admission.status == "in_progress":
        return JsonResponse({"error": SOFT_PULL_IN_PROGRESS}, status=409)
    if admission.status == "cooldown":
        next_at = timezone.localtime(admission.last_pulled_at + CLIENT_SOFT_PULL_COOLDOWN)
        return JsonResponse(
            {
                "error": (
                    "This household was soft-pulled in the last 24 hours. Use "
                    f"that report, or pull again after {next_at:%b %-d, %-I:%M %p}."
                ),
                "cooldownSecondsRemaining": admission.cooldown_remaining,
                "lastPulledAt": admission.last_pulled_at.isoformat(),
            },
            status=429,
        )
    return JsonResponse({"members": results})



# ---------------------------------------------------------------------------
# EXSTNGIMPL-326 -- client-triggered soft pull, called by the dashboard's
# softPullRefresh lambda (see ~/lambdas/softPullRefresh/index.py).
#
# This lives here rather than in the lambda on purpose. Everything a
# client-triggered pull has to do already exists in this module and is load
# bearing:
#
#   - update_financial_status_from_soft_pull's touched_categories guard, which
#     exists because of the 2026-07-24 mortgage-wipe incident. A recompute
#     without it can zero a debt that lives in financial_status but has no
#     soft-pull row.
#   - _apply_soft_pull_row, which is the only writer that gets
#     flag_for_including's new-vs-existing rule right.
#   - the lowest-financial_status_id scoping that _persist_partner_rows,
#     _resolve_user_fin_id and save_soft_pull_entry all share, and that 3,271
#     multi-row clients depend on.
#   - the Pre-Fi credentials, mapping and adverse-credit writers.
#
# Re-implementing any of that in a lambda would make it a THIRD writer to
# financial_status, kept in parity with these two by hand. So the lambda
# authenticates the client (Cognito) and resolves the user_id; this endpoint
# owns the pull itself.
# ---------------------------------------------------------------------------

# LAM-06 (EXSTNGIMPL-427): a client-triggered pull is authorized by the
# consumer's OWN consent record -- the text version they saw at the dashboard
# button, its hash, the tick, their IP -- which the softPullRefresh Lambda
# forwards as `consent_record` and which is stored in lead_consent_records.
# The prefi row's disclaimer_version is that record's text version.
#
# This used to be a hard-coded "signup-v1" for every pull: the sign-up text,
# asserted by the Lambda on the client's behalf, including for mailer clients
# who never saw the sign-up form. Until REQUIRE_CONSENT_RECORD is on, a request
# without a record still runs (the pre-LAM-06 Lambda sends none), and its row
# says so plainly instead of naming a text nobody verified.
PREFI_DISCLAIMER_VERSION_CLIENT_UNRECORDED = "no-consent-record"

# Borrower-facing. Same words as the Lambda's CONSENT_REQUIRED_MESSAGE.
CLIENT_SOFT_PULL_CONSENT_REQUIRED = (
    "We need your authorization before we can check your balances. "
    "Please reload this page, tick the box and try again."
)

# Agreed interval between client-triggered pulls (EXSTNGIMPL-326). Enforced
# HERE and nowhere else that matters: the dashboard has a matching constant but
# it only decides what the button looks like, and a stale browser tab must not
# be able to spend a credit inquiry by disagreeing with us.
CLIENT_SOFT_PULL_COOLDOWN = datetime.timedelta(hours=24)

# Advisory-lock namespaces for soft pulls (see _soft_pull_lock). Two concurrent
# pulls for one household would both pass the cooldown check and both bill an
# inquiry; the lock makes the check-then-pull sequence exclusive. This class is
# for a client in no household, keyed by user id.
_CLIENT_SOFT_PULL_LOCK_CLASS = 8326
# A client in a household locks on this class, keyed by HOUSEHOLD id. A
# separate class so a household id can never collide with a user id.
_HOUSEHOLD_SOFT_PULL_LOCK_CLASS = 8327


@contextlib.contextmanager
def _soft_pull_lock(user_id):
    """Session-level advisory lock for one soft pull; yields whether it was got.

    Keyed to the household when the client is in one, else to the client.
    Keyed per person, two spouses' concurrent requests each took their own
    lock, each passed the household cooldown and each billed an inquiry.
    Keyed per household, either spouse's request excludes the other's.

    Try-lock, never wait: the second caller is told a pull is running.
    Session-level, not a transaction: the vendor call takes seconds, and the
    span that must be exclusive is cooldown check -> vendor call -> write,
    which crosses several short transactions.
    """
    from sales_app.models import HouseholdMember

    try:
        household_id = (
            HouseholdMember.objects.filter(user_id=user_id, unlinked_at__isnull=True)
            .values_list("household_id", flat=True)
            .first()
        )
    except Exception:
        # Same degradation as _household_partner, so the lock and the
        # household cooldown agree on who the household is.
        logger.warning("household_members unavailable", exc_info=True)
        household_id = None
    if household_id:
        key = [_HOUSEHOLD_SOFT_PULL_LOCK_CLASS, int(household_id)]
    else:
        key = [_CLIENT_SOFT_PULL_LOCK_CLASS, int(user_id)]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", key)
        acquired = bool(cursor.fetchone()[0])
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s, %s)", key)


@dataclasses.dataclass
class HouseholdAdmission:
    """What _admit_household_pull decided, and the pulls it ran if admitted."""

    status: str  # "admitted", "in_progress" or "cooldown"
    cooldown_remaining: int = 0
    last_pulled_at: "datetime.datetime | None" = None
    pulls: dict = dataclasses.field(default_factory=dict)


def _admit_household_pull(user_id, member_ids, pull_member):
    """Admit one household soft pull and run it.

    One lock for the household, the cooldown checked ONCE for the household,
    then pull_member(member_id, consent_dt) -- one billable request -- per
    member in order, stopping at the first whose PrefiPullResult has an error.
    pull_member also does any writes, so they happen under the lock.

    Each pull files its own PreFiPrequalification row under its member, and
    the cooldown reads every member's rows, so pulling either member starts
    the cooldown for both.
    """
    consent_dt = timezone.localtime()
    with _soft_pull_lock(user_id) as acquired:
        if not acquired:
            return HouseholdAdmission("in_progress")
        remaining, last_pulled_at = _client_soft_pull_cooldown_remaining(
            user_id, now=consent_dt
        )
        if remaining > 0:
            return HouseholdAdmission("cooldown", remaining, last_pulled_at)
        admission = HouseholdAdmission("admitted")
        for member_id in member_ids:
            pull = admission.pulls[member_id] = pull_member(member_id, consent_dt)
            if pull.error is not None:
                break
        return admission


def _client_soft_pull_authorized(request):
    """Shared-secret check for the dashboard lambda.

    Not @login_required: the caller is a lambda, not a rep with a session. The
    client themselves was already authenticated by Cognito on the lambda side,
    which is also where user_id is resolved from the JWT -- this endpoint
    trusts the path's user_id BECAUSE only the lambda can reach it.

    Constant-time compare, and a missing/blank expected secret denies rather
    than allows: a deployment that forgets the env var must not silently expose
    a paid credit-pull endpoint to the internet.
    """
    expected = config("CLIENT_SOFT_PULL_SECRET", default="")
    provided = request.META.get("HTTP_X_GOODLOAN_SERVICE_TOKEN", "")
    if not expected or not provided:
        return False
    return hmac.compare_digest(str(provided), str(expected))


def _client_soft_pull_cooldown_users(user_id):
    """The user_ids whose pulls count against this client's cooldown.

    The household, when there is one. A household pull overwrites the
    individual pulls of both members because the accounts are joint, so a pull
    either member ran is the pull this client would be paying to repeat. Left
    per-user, two spouses could spend two inquiries on one set of joint
    accounts, a day apart, forever.
    """
    _household_id, partner = _household_partner(user_id)
    if partner is None:
        return [user_id]
    return [user_id, partner.user_id]


def _client_soft_pull_cooldown_remaining(user_id, now=None):
    """Seconds until this client may trigger another pull, or 0 if allowed.

    Derived from the newest SUCCESSFUL consent row, never from a stored
    countdown: prefi_prequalifications is append-only ("never update or delete
    a consent record"), so the table is the clock.

    Failures deliberately do not start a cooldown. A vendor error the client
    could not have caused should not cost them a day of staleness -- and
    _record files those rows too, so keying off any status would lock them out
    on an outage.
    """
    # Local import: PreFiPrequalification is NOT imported at module scope in
    # this file -- prefi_prequalify imports it inside the function body, and a
    # local import there binds nothing for a sibling top-level function like
    # this one. Without this line every real request raises NameError right
    # after the advisory lock is taken.
    from sales_app.models import PreFiPrequalification

    now = now or timezone.localtime()
    latest = (
        PreFiPrequalification.objects.filter(
            user_id__in=_client_soft_pull_cooldown_users(user_id),
            status="Success",
        )
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if latest is None:
        return 0, None
    elapsed = now - latest
    if elapsed >= CLIENT_SOFT_PULL_COOLDOWN:
        return 0, latest
    return int((CLIENT_SOFT_PULL_COOLDOWN - elapsed).total_seconds()), latest


def _persist_client_rows(user_id, rows):
    """Write a client's own Pre-Fi rows and recompute their financial_status.

    Returns (written, touched_categories).

    This is _persist_partner_rows' sibling, and the ONE difference is the whole
    reason it exists: it DOES recompute financial_status. The partner helper
    deliberately does not, because the household view reads soft_pull_entries
    directly and a rep recomputes on the partner's own page later. Nobody
    recomputes for a client on the dashboard -- and the dashboard reads
    financial_status aggregates, not rows -- so a pull that stops at the rows
    changes nothing the client can see. That is the bug this endpoint exists to
    avoid.

    Deliberately narrow, for the same reasons as the partner helper:

    - Scopes to the LOWEST financial_status_id, the row _soft_pull_entries_for
      and _resolve_user_fin_id select.
    - Upserts by client_token, so a re-pull refreshes an account in place
      rather than duplicating it.
    - Never deletes. Manual rows carry no token, and an account that dropped
      off the report is a rep's call to remove, not ours.
    - Never overwrites an existing row's flag_for_including. That column is the
      rep's include/exclude decision and this path has no rep and no screen to
      re-make it on. "Household overwrites individual" is about joint BALANCES,
      which the upsert does overwrite; silently discarding a rep's exclusion is
      a different act and not one the client clicking a button should perform.
      A NEW row still takes the vendor's flag.
    - All-or-nothing, INCLUDING the recompute. Without that the client can end
      up with rows written and aggregates stale, which is precisely the
      dashboard-disagrees-with-portal defect in EXSTNGIMPL-325.
    """
    financial_status = (
        FinancialStatus.objects.filter(user_id=user_id)
        .order_by("financial_status_id")
        .first()
    )
    if financial_status is None:
        logger.warning("no financial_status for client %s", user_id)
        raise PartnerFinancialStatusMissing(user_id)
    user_fin_id = financial_status.financial_status_id

    written = 0
    touched_categories = set()
    with transaction.atomic():
        for entry_data in rows:
            token = entry_data.get("client_token")
            existing = None
            if token:
                # user_id is half of this filter deliberately: client_token is
                # only unique within one report, so token alone would let one
                # client's pull overwrite another client's row.
                existing = SoftPullEntry.objects.filter(
                    user_id=user_id, client_token=token
                ).first()
            row = entry_data
            if existing is not None:
                row = {
                    key: value
                    for key, value in entry_data.items()
                    if key != "flag_for_including"
                }
            entry = _apply_soft_pull_row(
                existing or SoftPullEntry(), row,
                user_id=user_id, user_fin_id=user_fin_id,
            )
            entry.save()
            written += 1
            if entry.category:
                touched_categories.add(entry.category)

        # Inside the same atomic block as the rows. touched_categories is
        # passed, never None: None means "full recompute", which is the
        # behaviour that zeroed a real mortgage on 2026-07-24. A category this
        # report did not mention and that has no rows keeps its existing value.
        ok, message = update_financial_status_from_soft_pull(
            user_id, user_fin_id, touched_categories=touched_categories
        )
        if not ok:
            # Raise, do not return: this is inside atomic() and the rows must
            # not survive a recompute that did not happen.
            raise RuntimeError(
                f"financial_status recompute failed for {user_id}: {message}"
            )

    return written, touched_categories


@csrf_exempt
@require_http_methods(["POST"])
def client_soft_pull_refresh(request, user_id):
    """Run a soft pull the CLIENT asked for, from their own dashboard.

    Unlike prefi_prequalify this path has no rep and no review screen, so it
    persists what it pulls and recomputes financial_status itself. That is what
    makes the dashboard, the portal client record and the portal soft-pull page
    agree afterwards.

    Request (from the softPullRefresh lambda only):
        X-Goodloan-Service-Token: <shared secret>
        {"consent": true, "disclaimer_version": "<text version>",
         "consent_ip": "...",
         "consent_record": {"source": "dashboard", "text_version", "text_hash",
                            "checked": true, "client_timestamp", "received_at",
                            "ip", "user_agent"}}

    consent_record (LAM-06) must name a counsel-approved
    soft_pull_authorization text with the matching hash; it is stored in
    lead_consent_records and linked from every prefi row this request writes.
    Required when settings.REQUIRE_CONSENT_RECORD is on; when it is off a
    request without one still runs (pre-LAM-06 Lambda), but a record that is
    present and invalid is always refused.

    Responses:
        200 {"status": "ok", "lastPulledAt": <iso>, "saved": <int>}
        409 {"status": "in_progress"}     -- a pull for this household is running
        429 {"status": "cooldown", "cooldownSecondsRemaining": <int>}
        400 {"error": ...}               -- consent record missing or invalid
        4xx/5xx {"error": "<client-safe message>"}

    Error copy here reaches a BORROWER, not a rep. It must never name the
    vendor and must never tell them to do something only a rep can do -- do not
    copy prefi_prequalify's "enter the accounts manually" strings.
    """
    from sales_app.consent_ledger import ConsentRecordError, store_consent_record
    from sales_app.models import (
        ConsentKind,
        ConsentSource,
        PreFiPrequalification,
        Users,
    )
    from sales_app.utils.prefi.errors import (
        PreFiAuthError,
        PreFiError,
        PreFiNameError,
    )
    from sales_app.utils.prefi.mapping import (
        extract_fico,
        extract_score_range,
        to_soft_pull_rows,
    )
    from sales_app.utils.prefi.report import _pdf_text

    if not _client_soft_pull_authorized(request):
        logger.warning(
            "unauthorised client soft pull attempt for user %s from %s",
            user_id, _prefi_client_ip(request),
        )
        return JsonResponse({"error": "Not authorised."}, status=403)

    try:
        body = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "Malformed request."}, status=400)

    # Kept for the pre-LAM-06 Lambda, which sends only this flag.
    if not body.get("consent"):
        return JsonResponse({"error": "Missing consent."}, status=400)

    raw_record = body.get("consent_record")
    if raw_record is None and settings.REQUIRE_CONSENT_RECORD:
        logger.warning("client soft pull refused for %s: no consent_record", user_id)
        return JsonResponse({"error": CLIENT_SOFT_PULL_CONSENT_REQUIRED}, status=400)

    try:
        lead = Users.objects.get(user_id=user_id)
    except Users.DoesNotExist:
        return JsonResponse({"error": "Client not found."}, status=404)

    def _clean(value):
        # Lead fields can come back as non-strings (e.g. a ZIP stored
        # numerically returns an int), so coerce before stripping.
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    missing = [
        label
        for label, value in (
            ("first name", lead.first_name),
            ("last name", lead.last_name),
            ("email", lead.email),
            ("phone", lead.phone_number),
        )
        if not _clean(value)
    ]
    if missing:
        # Client-facing: they cannot fix their own record from the dashboard,
        # so this points at a person rather than at a form.
        logger.warning(
            "client soft pull blocked for user %s, missing: %s",
            user_id, ", ".join(missing),
        )
        return JsonResponse(
            {
                "error": "We need a few more details on your file before we can "
                         "check your balances. Your loan officer can help with this."
            },
            status=422,
        )

    # LAM-06: validate and store the consumer's own authorization BEFORE the
    # lock, cooldown and vendor call, so a refused record costs nothing. Stored
    # even if the cooldown then refuses the pull: the consumer did authorize.
    consent_record = None
    if raw_record is not None:
        if not isinstance(raw_record, dict):
            return JsonResponse(
                {"error": CLIENT_SOFT_PULL_CONSENT_REQUIRED}, status=400
            )
        try:
            consent_record = store_consent_record(
                raw_record,
                kind=ConsentKind.SOFT_PULL_AUTHORIZATION,
                source=ConsentSource.DASHBOARD,
                require_approved=True,
                require_checked=True,
                # The Lambda's view of the consumer, from API Gateway.
                ip_address=raw_record.get("ip") or body.get("consent_ip"),
                user_agent=raw_record.get("user_agent") or "",
                user_id=user_id,
                email=_clean(lead.email) or "",
            )
        except ConsentRecordError as exc:
            logger.warning(
                "client soft pull refused for %s: consent record invalid: %s",
                user_id, exc,
            )
            return JsonResponse(
                {"error": CLIENT_SOFT_PULL_CONSENT_REQUIRED}, status=400
            )

    if consent_record is not None:
        consent_ip = consent_record.ip_address or _prefi_client_ip(request)
        disclaimer_version = consent_record.text_id
    else:
        consent_ip = _clean(body.get("consent_ip")) or _prefi_client_ip(request)
        disclaimer_version = PREFI_DISCLAIMER_VERSION_CLIENT_UNRECORDED
    consent_dt = timezone.localtime()

    def _record(status, data=None, error_text=None):
        return PreFiPrequalification.objects.create(
            user_id=user_id,
            # The column documents "the rep who ran the pull" and is NOT NULL.
            # There is no rep here, so the prefix keeps client-triggered pulls
            # distinguishable from rep-run ones in the audit trail instead of
            # forging a username. Truncated to the column's 254.
            requested_by=f"client:{lead.email or user_id}"[:254],
            consent_ip=consent_ip,
            consent_date=consent_dt,
            # Never the body's free-text disclaimer_version: either the text
            # version of a consent record that was checked against
            # lead_consent_texts above, or PREFI_DISCLAIMER_VERSION_CLIENT_
            # UNRECORDED. A version the caller can set to anything would make
            # this FCRA record useless for the one job it has.
            disclaimer_version=disclaimer_version,
            consent_record=consent_record,
            prequalification_id=(data or {}).get("PreQualificationID"),
            prequalification_url=(data or {}).get("PreQualificationURL"),
            credit_freeze=((data or {}).get("CreditFreeze") == "Yes"),
            fico_score=extract_fico(data or {}),
            fico_range=extract_score_range(data or {}),
            status=status,
            error_text=error_text,
        )

    # Household-keyed (_soft_pull_lock): a pull for either spouse excludes this
    # one, as the household cooldown below assumes.
    with _soft_pull_lock(user_id) as lock_acquired:
        if not lock_acquired:
            # A pull for this household is already in flight. Nothing was billed.
            return JsonResponse({"status": "in_progress"}, status=409)

        # Cooldown BEFORE the vendor call. That ordering is the spend control:
        # a refused pull must cost no inquiry.
        remaining, last_pulled_at = _client_soft_pull_cooldown_remaining(
            user_id, now=consent_dt
        )
        if remaining > 0:
            return JsonResponse(
                {
                    "status": "cooldown",
                    "cooldownSecondsRemaining": remaining,
                    "lastPulledAt": last_pulled_at.isoformat(),
                },
                status=429,
            )

        try:
            data = prefi_client.prequalify(
                first_name=_clean(lead.first_name),
                last_name=_clean(lead.last_name),
                email=_clean(lead.email),
                phone=_clean(lead.phone_number),
                consent_ip=consent_ip,
                consent_date=consent_dt.isoformat(timespec="seconds"),
                address=_clean(lead.address),
                city=_clean(lead.city),
                state=_clean(lead.state),
                zip_code=format_zip_code(lead.zip_code) or None,
            )
        except PreFiAuthError:
            logger.exception("Pre-Fi auth failure for client %s", user_id)
            _record("Unauthorized", error_text="auth")
            return JsonResponse(
                {"error": "We could not check your balances right now. "
                          "Please try again in a few minutes."},
                status=502,
            )
        except PreFiNameError as exc:
            # EXSTNGIMPL-376 review. Nothing was sent, so there is no vendor
            # transaction to file in the permissible-purpose record. Same
            # reasoning as prefi_prequalify above. The borrower still gets the
            # neutral copy -- a name on their own record is not something this
            # page can ask them to fix.
            logger.info(
                "Pre-Fi name refused locally for client %s, nothing sent: %s",
                user_id,
                exc,
            )
            return JsonResponse(
                {"error": "We could not check your balances right now. "
                          "Please try again in a few minutes."},
                status=422,
            )
        except PreFiError as exc:
            # Logged with the vendor text; the borrower gets none of it.
            logger.warning("Pre-Fi refused client pull for %s: %s", user_id, exc)
            _record("Failure", error_text=str(exc))
            return JsonResponse(
                {"error": "We could not check your balances right now. "
                          "Please try again in a few minutes."},
                status=422,
            )
        except Exception:
            logger.exception("Pre-Fi call blew up for client %s", user_id)
            _record("Failure", error_text="unexpected")
            return JsonResponse(
                {"error": "We could not check your balances right now. "
                          "Please try again in a few minutes."},
                status=502,
            )

        # Success row goes in before any write below. The inquiry is billed
        # from here on, so it is also what starts the cooldown -- and it must
        # exist even if the persistence below fails, or a retry would bill a
        # second inquiry immediately.
        _record("Success", data=data)
        # The client's own pull updates their FICO too (fico_sync). Never raises.
        fico_sync.sync_after_pull(user_id)
        household_sync.recompute_for_user(user_id)

        report_text = _pdf_text(data.get("ViabilityReportPDF"))
        rows = to_soft_pull_rows(data, user_id=user_id, report_text=report_text)

        # Adverse credit is persisted at PULL time, as on the rep path. Wrapped
        # because the inquiry is already billed and the consent row already
        # written -- losing those on top of an adverse-write failure is the
        # worst outcome available.
        try:
            _persist_adverse(
                user_id=user_id,
                user_fin_id=_resolve_user_fin_id(user_id),
                prequalification_id=(data or {}).get("PreQualificationID"),
                report_text=report_text,
                rows=rows,
            )
        except Exception:
            logger.exception("Adverse credit write failed for client %s", user_id)

        # EXSTNGIMPL-313: keep the property grouping, exactly as the rep path
        # does at pull time. Mirrored deliberately -- a client-triggered pull
        # that skipped this would silently discard address/value/equity/owner
        # data that a rep-triggered pull of the same report keeps, and the
        # difference would only show up as properties missing for clients who
        # happen to refresh their own numbers. Wrapped for the same reason as
        # the adverse write: the inquiry is billed and the consent row is
        # written, and no secondary store justifies losing that.
        try:
            persist_property_entries(
                data,
                user_id=user_id,
                # All FOUR columns -- see the rep path. lead.address is the
                # street alone while the vendor sends street + city + state +
                # ZIP in one field, so passing the street alone can never
                # match and is_primary would be false for every property.
                client_address=compose_client_address(
                    getattr(lead, "address", None),
                    getattr(lead, "city", None),
                    getattr(lead, "state", None),
                    getattr(lead, "zip_code", None),
                ),
            )
        except Exception:
            logger.exception("Property entry write failed for client %s", user_id)

        try:
            written, _touched = _persist_client_rows(user_id, rows)
        except PartnerFinancialStatusMissing:
            # No financial_status row to hang debts off. Not retryable -- a
            # second pull fails identically and costs another inquiry -- so the
            # client is told to stop trying, not to retry.
            logger.warning(
                "client soft pull: no financial_status for %s", user_id
            )
            return JsonResponse(
                {
                    "status": "ok_not_saved",
                    "lastPulledAt": consent_dt.isoformat(),
                    "error": "We checked your balances but could not update your "
                             "plan. Your loan officer has been notified.",
                },
                status=200,
            )
        except Exception:
            # All-or-nothing, so the client's file is untouched and a retry
            # after the cooldown is clean. Still a 200: the pull itself
            # happened and was billed, and reporting it as a failure would
            # invite a retry the cooldown is about to refuse anyway.
            logger.exception(
                "client soft pull persistence failed for %s", user_id
            )
            return JsonResponse(
                {
                    "status": "ok_not_saved",
                    "lastPulledAt": consent_dt.isoformat(),
                    "error": "We checked your balances but could not update your "
                             "plan. Please try again later.",
                },
                status=200,
            )

        return JsonResponse(
            {
                "status": "ok",
                "lastPulledAt": consent_dt.isoformat(),
                "saved": written,
            }
        )

def calculate_soft_pull_totals(soft_pull_entries):
    """
    Calculate totals from soft pull entries for updating FinancialStatus.
    Returns a dictionary with all calculated totals.
    """
    totals = {
        'all_balances': 0,
        'current_balances': 0,
        'non_mortgage_heloc_balances': 0,
        'mortgage_overall_balance': 0,
        'monthly_payment': 0,
        'resolving_debt': 0,
        'resolving_debt_monthly_payment': 0,
        'installment_debt': 0,
        'installment_total_monthly_payment': 0,
        'installment_max_payment': 0,
        'auto_loan_total_balance': 0,
        'auto_loan_max_payment': 0,
        'mortgage_highest_balance': 0,
        'mortgage_monthly_payment': 0,
        'mortgage_highest_payment': 0,
        'second_mortgage_balance': 0,
        'second_mortgage_monthly_payment': 0,
        'student_loan_balance': 0,
        'student_loan_payment': 0,
    }
    
    if not soft_pull_entries:
        return totals
    
    for entry in soft_pull_entries:
        balance = entry.balance_amount or 0
        payment = entry.payment_amount or 0

        # A student loan is recorded whether or not the rep ticked it: unticked
        # means "not consolidated", not "does not exist". Writing 0 here would
        # zero financial_status.student_loan_balance on the next save, which the
        # touched_categories guard does NOT catch -- the category has rows, they
        # are merely unticked. Every other category contributes only when ticked.
        if not entry.flag_for_including:
            if entry.category == 'student_loan' and not getattr(entry, 'omitted', False):
                totals['student_loan_balance'] += balance
                totals['student_loan_payment'] += payment
            continue

        # EXSTNGIMPL-299. Entity-held debt never reaches FinancialStatus.
        #
        # Without this, a business line of credit falls to the generic `else`
        # below and lands in all_balances, current_balances and
        # non_mortgage_heloc_balances -- the consumer aggregates that price
        # EVERY product, not just DSCR. A rep entering the client's business
        # debt so the DSCR picture is right would silently inflate the
        # consolidation figures quoted to that same client.
        #
        # Zaur's constraint on this work was "so nothing changes for levels
        # 1/2/3/4/6/7", and this line is where it holds. It changes nothing
        # today either: every row predating this ticket defaults to
        # ownership='personal', so the predicate is false for all of them.
        if is_business_debt(entry):
            continue

        totals['all_balances'] += balance
        totals['monthly_payment'] += payment

        if entry.category == 'mortgage':
            totals['mortgage_overall_balance'] += balance
            if balance > totals['mortgage_highest_balance']:
                totals['mortgage_highest_balance'] = balance
            totals['mortgage_monthly_payment'] += payment
            if payment > totals['mortgage_highest_payment']:
                totals['mortgage_highest_payment'] = payment
        elif entry.category == 'second_mortgage':
            totals['second_mortgage_balance'] += balance
            totals['second_mortgage_monthly_payment'] += payment
        elif entry.category == 'heloc':
            totals['current_balances'] += balance
            totals['non_mortgage_heloc_balances'] += balance
        elif entry.category == 'student_loan':
            totals['student_loan_balance'] += balance
            totals['student_loan_payment'] += payment
        else:
            totals['current_balances'] += balance
            totals['non_mortgage_heloc_balances'] += balance
            
            if entry.category == 'revolving':
                totals['resolving_debt'] += balance
                totals['resolving_debt_monthly_payment'] += payment
            elif entry.category in ('installment', 'collections'):
                # EXSTNGIMPL-340: collections/judgements/liens fold into the
                # installment fields rather than gaining their own.
                # financial_status is managed=False and read POSITIONALLY from
                # data[13] across 79 call sites, so a new column there shifts
                # every index after it (test_positional_contract).
                #
                # Folding is also what satisfies the ticket's "nothing
                # special-cases it out": every print surface reads
                # financialData.installmentDebt, so collections reaches the
                # book, the spreads and the one-pagers with no template change.
                #
                # The generic branch above already added this balance to
                # all_balances, current_balances and non_mortgage_heloc_balances
                # -- a collections row therefore counted toward the
                # consolidation total even before this branch existed. What it
                # could not do was appear under a debt type.
                totals['installment_debt'] += balance
                totals['installment_total_monthly_payment'] += payment
                if payment > totals['installment_max_payment']:
                    totals['installment_max_payment'] = payment
            elif entry.category == 'auto_loan':
                totals['auto_loan_total_balance'] += balance
                totals['auto_loan_max_payment'] += payment
    
    return totals


def get_soft_pull_unchecked_totals(user_id, user_fin_id):
    """
    Return excluded-only totals for soft pull entries with flag_for_including=False (unchecked).
    Used to build the all-debts run behind every surface's current-state
    figures (get_user_financial_data). Returns a dict keyed by FinancialStatus
    model field names (snake_case).
    """
    if user_fin_id is None:
        qs = SoftPullEntry.objects.filter(user_id=user_id, user_fin_id__isnull=True)
    else:
        qs = SoftPullEntry.objects.filter(user_id=user_id, user_fin_id=user_fin_id)
    return unchecked_totals_from_entries(qs.filter(flag_for_including=False))


def get_soft_pull_unchecked_totals_bulk(user_fin_pairs):
    """get_soft_pull_unchecked_totals for many clients in one query.

    user_fin_pairs: iterable of (user_id, user_fin_id). Returns
    {(user_id, user_fin_id): totals}, with an all-zero dict for a pair that
    has no unticked rows, so callers can pass each value straight through as
    get_user_financial_data_from_objects(unticked_totals=...).
    """
    pairs = {(uid, fid) for uid, fid in user_fin_pairs}
    by_pair = {pair: [] for pair in pairs}
    if pairs:
        rows = SoftPullEntry.objects.filter(
            user_id__in={uid for uid, _ in pairs}, flag_for_including=False
        )
        for entry in rows:
            key = (entry.user_id, entry.user_fin_id)
            if key in by_pair:
                by_pair[key].append(entry)
    return {pair: unchecked_totals_from_entries(rows) for pair, rows in by_pair.items()}


def unchecked_totals_from_entries(entries):
    """The unticked-accounts totals for any iterable of soft-pull rows.

    Rows with flag_for_including set are skipped, so a caller may pass every
    row a client has (the household page passes its merged, unsaved rows).
    """
    from decimal import Decimal
    totals = {
        'all_balances': Decimal('0'),
        'current_balances': Decimal('0'),
        'non_mortgage_heloc_balances': Decimal('0'),
        'mortgage_overall_balance': Decimal('0'),
        'monthly_payment': Decimal('0'),
        'resolving_debt': Decimal('0'),
        'resolving_debt_monthly_payment': Decimal('0'),
        'installment_debt': Decimal('0'),
        # The column the profile's "Total Installment (No Edu)" balance and
        # installment_debt_excluding_student read. Left out, an unticked
        # installment row reached the payment but not the balance: $4,908 a
        # month against $0 (user 371825, 2026-10-22).
        'installment_debt_wo_student_loan': Decimal('0'),
        'installment_total_monthly_payment': Decimal('0'),
        'installment_max_payment': Decimal('0'),
        'auto_loan_total_balance': Decimal('0'),
        'auto_loan_max_payment': Decimal('0'),
        'mortgage_highest_balance': Decimal('0'),
        'mortgage_monthly_payment': Decimal('0'),
        'mortgage_highest_payment': Decimal('0'),
        'second_mortgage_balance': Decimal('0'),
        'second_mortgage_monthly_payment': Decimal('0'),
        'student_loan_balance': Decimal('0'),
        'student_loan_payment': Decimal('0'),
    }
    for entry in entries:
        # Omitted rows are out of the DTI and every current-debt total.
        if entry.flag_for_including or getattr(entry, 'omitted', False):
            continue
        # EXSTNGIMPL-299: same exclusion as calculate_soft_pull_totals. These
        # totals feed the PDF book's current-state figures, so an entity-held
        # debt counted here would print on a client's book as their personal
        # debt. Zaur flagged this function as the matching block to check.
        if is_business_debt(entry):
            continue
        balance = entry.balance_amount or Decimal('0')
        payment = entry.payment_amount or Decimal('0')
        totals['all_balances'] += balance
        totals['monthly_payment'] += payment
        if entry.category == 'mortgage':
            totals['mortgage_overall_balance'] += balance
            if balance > totals['mortgage_highest_balance']:
                totals['mortgage_highest_balance'] = balance
            totals['mortgage_monthly_payment'] += payment
            if payment > totals['mortgage_highest_payment']:
                totals['mortgage_highest_payment'] = payment
        elif entry.category == 'second_mortgage':
            totals['second_mortgage_balance'] += balance
            totals['second_mortgage_monthly_payment'] += payment
        elif entry.category == 'heloc':
            totals['current_balances'] += balance
            totals['non_mortgage_heloc_balances'] += balance
        elif entry.category == 'student_loan':
            # calculate_soft_pull_totals now records unticked student loans onto
            # FinancialStatus directly, and _build_full_financial_result ADDS
            # this dict on top of FinancialStatus -- so contributing them here
            # too would double them in the book's current-state totals. They
            # still count toward all_balances/monthly_payment above, which
            # FinancialStatus genuinely excludes for unticked rows.
            pass
        else:
            totals['current_balances'] += balance
            totals['non_mortgage_heloc_balances'] += balance
            if entry.category == 'revolving':
                totals['resolving_debt'] += balance
                totals['resolving_debt_monthly_payment'] += payment
            elif entry.category in ('installment', 'collections'):
                # EXSTNGIMPL-340, mirroring calculate_soft_pull_totals above.
                # This function feeds the book's current-state (included +
                # excluded) figures, so an UNTICKED collections row has to land
                # in the same bucket or it vanishes from the book while showing
                # on the soft-pull page.
                totals['installment_debt'] += balance
                totals['installment_debt_wo_student_loan'] += balance
                totals['installment_total_monthly_payment'] += payment
                if payment > totals['installment_max_payment']:
                    totals['installment_max_payment'] = payment
            elif entry.category == 'auto_loan':
                totals['auto_loan_total_balance'] += balance
                totals['auto_loan_max_payment'] += payment
    return totals


def _apply_soft_pull_totals(financial_status, soft_pull_entries, touched_categories,
                            *, user_id, user_fin_id):
    """Write soft-pull totals onto ``financial_status`` in memory. Never saves.

    The body of update_financial_status_from_soft_pull, lifted out so the
    household page can run the SAME rules over both spouses' merged rows on an
    unsaved copy of the mortgage holder's file. ``soft_pull_entries`` is any
    iterable of objects with category, balance_amount, payment_amount,
    flag_for_including and ownership -- SoftPullEntry rows, or the household's
    merged rows. See update_financial_status_from_soft_pull for
    ``touched_categories``.
    """
    soft_pull_entries = list(soft_pull_entries)

    totals = calculate_soft_pull_totals(soft_pull_entries)

    # SAFEGUARD (2026-07-24 mortgage-wipe incident): the soft-pull page shows
    # accordions built from soft_pull_entries, so a debt that lives in
    # FinancialStatus but has NO soft-pull row shows as (0) and would be
    # ZEROED here on save -- silent data loss. If the caller told us which
    # categories this save actually touched, a category the rep did NOT touch
    # AND that has no rows keeps its existing FinancialStatus value (folded
    # back into the aggregates). A touched category is always recomputed, so a
    # rep can still zero one by removing its rows. When touched_categories is
    # None the original full recompute runs.
    #
    # HELOC is not in the preserve list, and needs no entry there. This save
    # never writes heloc_balance / heloc_payment, so a figure typed on Edit
    # Profile survives it untouched; HELOC rows, when present, win over that
    # figure in resolve_heloc_totals, so the two never add. A preserved
    # bureau revolving still carries the HELOC, which UserFinancialStatus
    # takes back out (peel_heloc_from_revolving). What IS lost is the
    # derived residual: non_mortgage_heloc_balances is rebuilt from rows
    # plus preserved categories, so a bureau HELOC that sat only in that
    # aggregate reads as $0 after a save. Under-counting, not double.
    present_categories = {entry.category for entry in soft_pull_entries}

    def _num(v):
        return v or 0

    def _preserve_absent(category, granular_fields, bal_field, pay_field,
                         in_current_balances, preserved_balance=None):
        # `category` may be a tuple when several soft-pull categories share
        # one set of FinancialStatus fields. EXSTNGIMPL-340 made that real:
        # collections folds into the installment fields, so preserving on
        # "installment" alone would overwrite totals['installment_debt']
        # -- and with it the collections sum -- whenever a rep touched only
        # collections on a client with no installment rows. Every category
        # in the group has to be absent before the stored value wins.
        categories = (category,) if isinstance(category, str) else tuple(category)
        if touched_categories is None:
            return  # legacy/direct callers: full recompute (old behavior)
        if any(c in touched_categories for c in categories):
            return  # rep acted on one of these -> honor the recompute
        if any(c in present_categories for c in categories):
            return  # has rows -> already counted in totals, don't double-add
        for field in granular_fields:
            totals[field] = _num(getattr(financial_status, field))
        if preserved_balance is not None:
            totals[bal_field] = preserved_balance
        bal = _num(totals[bal_field])
        pay = _num(getattr(financial_status, pay_field))
        totals["all_balances"] += bal
        totals["monthly_payment"] += pay
        if in_current_balances:
            totals["current_balances"] += bal
            totals["non_mortgage_heloc_balances"] += bal

    _preserve_absent(
        "mortgage",
        ["mortgage_overall_balance", "mortgage_highest_balance",
         "mortgage_monthly_payment", "mortgage_highest_payment"],
        "mortgage_overall_balance", "mortgage_monthly_payment", False)
    _preserve_absent(
        "second_mortgage",
        ["second_mortgage_balance", "second_mortgage_monthly_payment"],
        "second_mortgage_balance", "second_mortgage_monthly_payment", False)
    _preserve_absent(
        "student_loan",
        ["student_loan_balance", "student_loan_payment"],
        "student_loan_balance", "student_loan_payment", False)
    _preserve_absent(
        "revolving",
        ["resolving_debt", "resolving_debt_monthly_payment"],
        "resolving_debt", "resolving_debt_monthly_payment", True)
    _preserve_absent(
        # One group: collections shares these fields (EXSTNGIMPL-340).
        ("installment", "collections"),
        ["installment_debt", "installment_total_monthly_payment",
         "installment_max_payment"],
        "installment_debt", "installment_total_monthly_payment", True,
        # A bureau-loaded row stores installment_debt GROSS of student
        # loans (the net figure sits in installment_debt_wo_student_loan).
        # Preserving the gross figure here, then writing it into
        # installment_debt_wo_student_loan below, put every student loan
        # into the profile's "Total Installment (No Edu)" row and Total
        # Non-Mortgage -- user 370514 read $114,145 against $896 of real
        # installment debt. Keep the net figure, which is already the
        # stored value for a row a soft-pull save has written.
        preserved_balance=Decimal(str(installment_debt_excluding_student({
            "installmentDebt": financial_status.installment_debt,
            "installmentDebtWoStudentDebt":
                financial_status.installment_debt_wo_student_loan,
            "studentLoanBalance": financial_status.student_loan_balance,
        }))).quantize(Decimal("0.01")))
    _preserve_absent(
        "auto_loan",
        ["auto_loan_total_balance", "auto_loan_max_payment"],
        "auto_loan_total_balance", "auto_loan_max_payment", True)

    # EXSTNGIMPL-325 A11: refuse impossible (balance, payment) pairs before
    # they land. These totals are sums of vendor-reported rows, and the
    # vendor reports payments its own balances cannot support -- a payment
    # against a zero balance, or a monthly payment larger than the whole
    # debt. Both reach DTI and client-facing PDFs.
    #
    # A phantom payment is also removed from monthly_payment: with no
    # balance there is no obligation, so leaving it in would inflate DTI
    # with a debt we have just established does not exist. A real 0
    # survives being read back by _preserve_absent, so this is stable
    # however many times the rep saves.
    #
    # A payment above its balance is logged and otherwise left alone --
    # figure and aggregate both. gate_payment_against_balance explains why
    # nothing storable improves on that: NULL cannot survive _num(), and
    # the review queue that should hold these belongs to the calculations
    # pipeline.
    for _bal_field, _pay_field in (
            ('resolving_debt', 'resolving_debt_monthly_payment'),
            ('auto_loan_total_balance', 'auto_loan_max_payment')):
        _gated, _reason = gate_payment_against_balance(
            totals[_bal_field], totals[_pay_field])
        if _reason is None:
            continue
        logger.warning(
            "soft-pull save: %s for user %s fin %s (%s=%s, %s=%s) -- %s",
            _reason, user_id, user_fin_id,
            _bal_field, totals[_bal_field], _pay_field, totals[_pay_field],
            "payment zeroed" if _reason == PHANTOM_PAYMENT
            else "left as reported, needs review")
        if _reason == PHANTOM_PAYMENT:
            totals['monthly_payment'] -= totals[_pay_field]
        totals[_pay_field] = _gated

    financial_status.all_balances = totals['all_balances']

    financial_status.current_balances = totals['current_balances']
    financial_status.non_mortgage_heloc_balances = totals['non_mortgage_heloc_balances']
    financial_status.mortgage_overall_balance = totals['mortgage_overall_balance']
    financial_status.monthly_payment = totals['monthly_payment']
    financial_status.resolving_debt = totals['resolving_debt']
    financial_status.resolving_debt_monthly_payment = totals['resolving_debt_monthly_payment']
    financial_status.installment_debt = totals['installment_debt']
    financial_status.installment_debt_wo_student_loan = totals['installment_debt']
    financial_status.installment_total_monthly_payment = totals['installment_total_monthly_payment']
    financial_status.installment_max_payment = totals['installment_max_payment']
    if totals['installment_total_monthly_payment'] > 0:
        financial_status.installment_estimated_monthly_payment = 0
    financial_status.auto_loan_total_balance = totals['auto_loan_total_balance']
    financial_status.auto_loan_max_payment = totals['auto_loan_max_payment']
    # Soft-pull folds all auto payments into auto_loan_max_payment. Clear the
    # secondary slot so residual HELOC recovery (and any legacy readers) do not
    # double-subtract a stale payment2 against monthly_payment.
    if (touched_categories is None
            or 'auto_loan' in touched_categories
            or 'auto_loan' in present_categories):
        financial_status.auto_loan_max_payment_2 = 0
    financial_status.mortgage_highest_balance = totals['mortgage_highest_balance']
    financial_status.mortgage_monthly_payment = totals['mortgage_monthly_payment']
    financial_status.mortgage_highest_payment = totals['mortgage_highest_payment']
    financial_status.second_mortgage_balance = totals['second_mortgage_balance']
    financial_status.second_mortgage_monthly_payment = totals['second_mortgage_monthly_payment']
    financial_status.student_loan_balance = totals['student_loan_balance']
    financial_status.student_loan_payment = totals['student_loan_payment']

    # The rep's include/exclude decision, mirrored onto FinancialStatus so the
    # calculation can honor it for clients with no soft-pull rows at all.
    # Guarded the same way as _preserve_absent: a save that did not act on
    # student loans must not undo a decision the rep made earlier.
    if (touched_categories is None
            or 'student_loan' in touched_categories
            or 'student_loan' in present_categories):
        financial_status.consolidate_student_loans = any(
            entry.category == 'student_loan' and entry.flag_for_including
            for entry in soft_pull_entries
        )


def update_financial_status_from_soft_pull(
    user_id, user_fin_id, touched_categories=None, synced_by=None
):
    """
    Update FinancialStatus record with calculated totals from soft pull entries.

    touched_categories: the soft-pull categories this save actually acted on
    (added/updated/deleted). When provided, a category the rep did NOT touch and
    that has no soft-pull rows keeps its existing FinancialStatus value instead of
    being zeroed -- this prevents a Pre-Fi/save from silently wiping a debt (e.g.
    a mortgage) that lives in FinancialStatus but was never a soft-pull row. When
    None (direct callers / older code), the original full recompute is used so a
    rep can still zero a category by removing all its rows.
    """
    try:
        financial_status = FinancialStatus.objects.filter(
            user_id=user_id,
            financial_status_id=user_fin_id
        ).first()
        
        if not financial_status:
            return False, "FinancialStatus record not found"
        
        soft_pull_entries = SoftPullEntry.objects.filter(
            user_id=user_id,
            user_fin_id=user_fin_id
        )

        _apply_soft_pull_totals(
            financial_status, soft_pull_entries, touched_categories,
            user_id=user_id, user_fin_id=user_fin_id,
        )

        # EXSTNGIMPL-330. This function is the single point where stored
        # balances stop being the import's and start being the bureau's, so it
        # is the only correct place to date them. created_at is deliberately
        # left alone: it records the import vintage, a separate fact that both
        # the linker and the household comparison read.
        #
        # Stamped unconditionally, not only when a figure moved. The date
        # records that we looked, not that something changed -- a client who
        # genuinely carries no debt is a current answer, and gating on a delta
        # would make the cleanest files look like the stalest ones.
        financial_status.data_as_of = timezone.localdate()

        financial_status.save()

        # The Household is the dominant profile (2026-10-21). A save that
        # derived a shared lien from rows writes it through to the household
        # partner, and the household's figures are recomputed because this
        # person's debts moved. Only categories this save touched or holds
        # rows in are copied -- see household_sync.sync_after_soft_pull for
        # why a preserved category never is. A no-op outside a household.
        household_sync.sync_after_soft_pull(
            user_id,
            financial_status.financial_status_id,
            set(touched_categories or ())
            | set(soft_pull_entries.values_list("category", flat=True)),
            synced_by,
        )

        return True, "FinancialStatus updated successfully"
        
    except Exception as e:
        return False, f"Error updating FinancialStatus: {str(e)}"


@login_required
@require_http_methods(["POST"])
def toggle_favorite_client(request, user_id):
    """
    AJAX endpoint to toggle favorite status for a client.
    Returns JSON response with success status and current favorite state.
    """
    try:
        if not request.user.is_authenticated:
            return JsonResponse({'success': False, 'error': 'User not authenticated'}, status=401)
        
        # Check if the client exists
        try:
            client = Users.objects.get(user_id=user_id)
        except Users.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Client not found'}, status=404)
        
        # Check if already favorited
        favorite, created = UserFavoriteClient.objects.get_or_create(
            user=request.user,
            client_id=user_id
        )
        
        if not created:
            # Already exists, so remove it (unfavorite)
            favorite.delete()
            is_favorited = False
        else:
            # Created new favorite
            is_favorited = True
        
        # A household is one favorite: the partner's file follows this
        # rep's mark (household-dominant design, 2026-10-21).
        try:
            household_sync.sync_favorite(request.user, user_id, is_favorited)
        except Exception:
            logger.exception("Could not mirror favorite for client %s", user_id)

        # Invalidate the user's favorite cache since it changed
        invalidate_user_favorites_cache(request.user.id)
        
        from auth_app.favorite_cache import preload_user_favorites
        preload_user_favorites(request.user)
        
        return JsonResponse({
            'success': True,
            'is_favorited': is_favorited,
            'client_id': user_id
        })
        
    except Exception as e:
        logger.error(f"Error toggling favorite for client {user_id}: {str(e)}")
        return JsonResponse({
            'success': False,
            'error': 'Internal server error'
        }, status=500)


def _attach_adverse_to_entries(entries, late_pays, collections=()):
    """Hang each adverse item on the saved row it belongs to, by token.

    THE GUARD -- `if token` and `if item.matched_client_token` -- is
    load-bearing, not decoration. A SoftPullEntry's client_token is None for
    every hand-entered (non-Pre-Fi) row, and matched_client_token is None BY
    DESIGN for a closed account or an ambiguous lender match (see
    SoftPullAdverseItem.matched_client_token's help_text), so BOTH sides of
    this join are legitimately null. Drop either check and a None key matches
    a None key, stapling someone else's charge-off onto a debt the client
    typed in by hand. See
    TestSoftPullRowPanel.test_unmatched_items_do_not_staple_onto_a_hand_entered_row,
    which fails without it, and the household page's identical guard.

    Items that reach no row are not lost: they render in the person-level
    block, which is the only place a closed account can appear at all.

    Late pays and collections stay in SEPARATE attributes rather than one
    merged list. They are different facts for a rep -- a late payment on a
    live account is not a charge-off -- and the row renders them as different
    badges, so merging them would only force the template to sort them out
    again by kind.
    """
    def by_token(items):
        grouped = {}
        for item in items:
            if item.matched_client_token:
                grouped.setdefault(item.matched_client_token, []).append(item)
        return grouped

    late_by_token, collections_by_token = by_token(late_pays), by_token(collections)

    for entry in entries:
        token = getattr(entry, "client_token", None)
        entry.adverse_late_pays = late_by_token.get(token, []) if token else []
        entry.adverse_collections = (
            collections_by_token.get(token, []) if token else []
        )
        entry.missed_payments = missed_payment_summary(entry.adverse_late_pays)


def missed_payment_summary(late_pays):
    """The row badge's figures for one account's late pays, or None.

    EXSTNGIMPL-382 follow-up (partials/_missed_payment_badge.html). An
    account can carry more than one late-pay item; the badge adds their
    events and keeps the worst lateness. `more` carries the report's own
    truncation through, so a capped count reads "3+" rather than "3".
    """
    if not late_pays:
        return None
    worst = max((item.worst_severity_days or 0) for item in late_pays)
    return {
        "count": sum(item.event_count or 0 for item in late_pays),
        "more": any(item.events_truncated for item in late_pays),
        "worst": worst or None,
    }


def _adverse_context_for(user_id):
    """Every adverse-credit fact one person's page needs, household or not.

    Shared by household_view (called once per member) and soft_pull_view
    (called once). Adverse credit is written per USER by _persist_adverse and
    was only ever displayed per member, so the household page never had a
    claim on this logic -- it just happened to be the page the Figma mockup
    described. Extracted so the two pages cannot drift into disagreeing about
    the same person's delinquency.

    Items are scoped by user_id AND user_fin_id, exactly as
    _soft_pull_entries_for scopes soft_pull_entries -- 3,271 production
    clients carry more than one financial_status revision, and selecting on
    user_id alone would union a stale revision's items into these counts even
    though the page shows only the current revision's entries and totals.
    _resolve_user_fin_id replicates the SAME lowest-financial_status_id
    resolution _soft_pull_entries_for uses, so the two can never disagree on
    which revision is current.
    """
    from sales_app.models import SoftPullAdverseItem, SoftPullCreditSummary

    fin_id = _resolve_user_fin_id(user_id)
    scope = {"user_id": user_id}
    if fin_id is not None:
        scope["user_fin_id"] = fin_id
    else:
        scope["user_fin_id__isnull"] = True

    # Kind.CREDIT_FACTOR is deliberately not selected out. The bureau's reason
    # codes were dropped from both pages 2026-08-07 at Zaur's call, so nothing
    # reads them; _persist_adverse still parses and stores the rows, making a
    # restore a template + context change rather than a re-pull.
    items = list(SoftPullAdverseItem.objects.filter(**scope))
    late_pays = [i for i in items if i.kind == SoftPullAdverseItem.Kind.LATE_PAY]
    collections = [i for i in items if i.kind == SoftPullAdverseItem.Kind.COLLECTION]

    return {
        # Two counts, never summed into one. Each report row is one account,
        # so these are straight row counts -- three charge-offs at one lender
        # are three accounts, not one.
        "late_pay_count": len(late_pays),
        "collection_count": len(collections),
        # Null matched_client_token is the NORMAL state for a closed account
        # or an ambiguous lender match (see the model's help_text), not an
        # error -- these belong in the person-level list, never stapled onto
        # a row.
        "unattached_late_pays": [i for i in late_pays if not i.matched_client_token],
        # Every collection, attached or not. This is the person-level COUNT's
        # backing list and the household card's, so it must not be filtered:
        # a charge-off does not stop being one because the page also managed
        # to hang it off a row.
        "collections": collections,
        # The person-level BLOCK renders this one instead, so an attached
        # charge-off appears against its account and nowhere else. Anything
        # that reached no row is still here -- for a borrower whose adverse
        # accounts are all closed, this list is the only record they get.
        "unattached_collections": [
            i for i in collections if not i.matched_client_token
        ],
        "summary": SoftPullCreditSummary.objects.filter(**scope).first(),
        # Consumed by each page's row-annotation pass.
        "_late_pays": late_pays,
        "_collections": collections,
    }


def _latest_capture(entries):
    """When this member's saved soft-pull rows were captured, or None.

    A fallback for "Last Pull", which reads PreFiPrequalification and so shows
    nothing for the 15,580 of 15,584 linked households that were bulk-linked
    rather than pulled. A rep looking at two disagreeing mortgage balances
    needs the dates to make sense of them: the two spouses' files sit a median
    of 118 days apart, which is the whole reason the figures differ.

    Weaker evidence than a Pre-Fi row -- this is when a rep pressed Save, not
    when the inquiry ran -- so the caller only reaches here when there is no
    Pre-Fi row at all.
    """
    stamps = [e["created_at"] for e in entries if e.get("created_at")]
    return max(stamps) if stamps else None


def _household_benefits(members, profile):
    """The soft-pull benefits panel, for the household as one borrower.

    Owner decision 2026-10-14: one panel, the same four figures the soft-pull
    page shows, calculated on the mortgage holder's loan with BOTH spouses'
    included debts consolidated -- the "full picture" EXSTNGIMPL-295 asks for.

    It is the soft-pull calculation, not a second one. profile["rows"] are the
    household's merged rows (a joint account is one row, so it is counted
    once; a spouse with no pull contributes no rows, so their debts stay out
    per EXSTNGIMPL-324). _apply_soft_pull_totals turns them into the debt
    columns exactly as a soft-pull save would, on an unsaved COPY of the
    mortgage holder's file, and the engine prices that copy. A category the
    household has no rows for keeps the mortgage holder's own figure -- the
    same safeguard that stops a soft-pull save from zeroing a mortgage held
    only on the file.

    The household view is read-only, and so is this: the copy is never saved
    and nothing is cached.

    The mortgage holder is the member whose file carries the larger mortgage
    balance. household_members.role is assigned by user_id order and means
    nothing financial, so it only breaks a tie. Returns None when neither
    member has a file.

    Household-dominant design (2026-10-21): once the household has a
    household_profiles row, the panel shows THAT -- the same figures the
    members' client pages and the client Dashboard show -- priced on the
    Borrower's file. The projection below stays the fallback for a household
    with no profile yet (linked before the rule and not yet seeded).
    """
    from_profile = _household_benefits_from_profile(members, profile)
    if from_profile is not None:
        return from_profile

    users = {
        user.user_id: user
        for user in Users.objects.filter(
            user_id__in=[member.user_id for member in members]
        ).prefetch_related("financialstatus_set")
    }
    files = []
    for member in members:
        user = users.get(member.user_id)
        financial_status = latest_financial_status(user) if user else None
        if financial_status is not None:
            files.append((user, financial_status))
    if not files:
        return None

    anchor, anchor_file = max(
        files,
        key=lambda pair: (pair[1].mortgage_overall_balance or 0, -pair[0].user_id),
    )

    household_file = copy.copy(anchor_file)
    rows = [
        SimpleNamespace(
            category=row["category"],
            balance_amount=row["balance_amount"],
            payment_amount=row["payment_amount"],
            flag_for_including=row["flag_for_including"],
            omitted=row["omitted"],
            ownership=row["ownership"],
        )
        for row in profile["rows"]
    ]
    _apply_soft_pull_totals(
        household_file,
        rows,
        touched_categories=set(),
        user_id=anchor.user_id,
        user_fin_id=anchor_file.pk,
    )

    # The merged rows' unticked accounts, not the anchor's stored ones: the
    # household's current state counts both spouses' debts.
    result = get_user_financial_data_from_objects(
        anchor,
        household_file,
        use_cache=False,
        unticked_totals=unchecked_totals_from_entries(rows),
    )
    return {
        "anchor": anchor,
        "anchor_file": anchor_file,
        "anchor_name": _display_name(anchor),
        "calculated_data": result["calculated_data"],
        "rate_difference": _rate_reduction_pct_from_context(result),
        # The soft-pull page's Cash available total, on the household's figures.
        "cash_to_borrower": build_cash_available_block(
            result["calculated_data"],
            requested_cash_out=getattr(anchor_file, "requested_cash_out", None),
        )["total"],
        "both_pulled": profile["left_has_data"] and profile["right_has_data"],
    }


def _household_benefits_from_profile(members, profile):
    """_household_benefits from the household_profiles row, or None.

    Runs the ordinary calculation for the Borrower (role primary), which
    get_user_financial_data overlays with the household's values. Any failure
    falls back to the projection rather than costing the page.
    """
    from sales_app.models import HouseholdMember

    primary = next(
        (m for m in members if m.role == HouseholdMember.Role.PRIMARY), None
    )
    if primary is None or not household_sync.effective_financial_values(
        primary.user_id
    ):
        return None
    try:
        result = get_user_financial_data(primary.user_id)
    except Exception:
        logger.exception(
            "household benefits: profile figures for %s failed", primary.user_id
        )
        return None
    if not result.get("calculated_data"):
        return None
    anchor_file = result["financial_status"]
    return {
        "anchor": result["user"],
        # The household page's action bar (#591) acts on this file.
        "anchor_file": anchor_file,
        "anchor_name": _display_name(result["user"]),
        "calculated_data": result["calculated_data"],
        "rate_difference": _rate_reduction_pct_from_context(result),
        "cash_to_borrower": build_cash_available_block(
            result["calculated_data"],
            requested_cash_out=getattr(anchor_file, "requested_cash_out", None),
        )["total"],
        "both_pulled": profile["left_has_data"] and profile["right_has_data"],
        "from_profile": True,
    }


@login_required
def household_view(request, household_id):
    """Merged financial profile for two linked spouse files.

    READ ONLY. This view never writes to soft_pull_entries or
    financial_status. Each entry keeps its own owning user_id; the household
    profile is a projection computed on render. See the spec for why a
    materialised merge is unsafe here.
    """
    from sales_app.models import (
        Household,
        HouseholdMember,
        PreFiPrequalification,
        Users,
    )
    from django.urls import reverse
    from sales_app.utils.household import (
        BACK_ROUTES,
        build_profile,
        entry_as_dict,
        refresh_is_outstanding,
        resolve_back_target,
        responsibility_flags,
    )

    household = get_object_or_404(Household, pk=household_id)
    members = list(household.active_members)
    if len(members) != 2:
        raise Http404("Household has no active pair.")

    users_by_id = {
        u.user_id: u
        for u in Users.objects.filter(
            user_id__in=[m.user_id for m in members]
        )
    }

    entry_lists = []
    for member in members:
        entries = _soft_pull_entries_for(member.user_id)
        entry_lists.append([entry_as_dict(e) for e in entries])

    profile = build_profile(entry_lists[0], entry_lists[1])

    member_context = []
    for member, entries in zip(members, entry_lists):
        user = users_by_id.get(member.user_id)
        # One query per member (2 total for a household) -- cheap, and
        # PreFiPrequalification.Meta.ordering = ["-created_at"] already
        # gives us the most recent pull first.
        last_pull_at = (
            PreFiPrequalification.objects.filter(user_id=member.user_id)
            .values_list("created_at", flat=True)
            .first()
        ) or _latest_capture(entries)
        # Status-filtered, unlike last_pull_at above. prefi_prequalify's
        # _record() files a consent row for EVERY vendor outcome -- Failure
        # and Unauthorized included, because the audit record is the point --
        # so "a row exists" is not "we hold this person's credit". A failed
        # pull read as pulled-not-saved would tell the rep that re-running
        # costs a needless inquiry, when re-running is the only thing that
        # helps and there is nothing to open and save.
        last_success_at = (
            PreFiPrequalification.objects.filter(
                user_id=member.user_id, status="Success"
            )
            .values_list("created_at", flat=True)
            .first()
        )

        # EXSTNGIMPL-330. "Last Pull" dates soft_pull_entries, which 15,492 of
        # 15,584 households have on NEITHER side. The figures those households
        # actually carry live on financial_status, and nothing on this page
        # dated them -- which is what George asked for in comment 17079.
        #
        # Read from latest_financial_status, the row the client's own profile
        # renders, so the date describes the numbers a rep is actually looking
        # at. For the 3,271 clients whose newest row is not the row soft-pull
        # writes to, that is the ambiguity the fs_row_ambiguous banner reports;
        # dating the write target instead would date a row nobody displays.
        display_row = latest_financial_status(user) if user else None

        member_context.append(
            {
                "user_id": member.user_id,
                "role": member.role,
                "user": user,
                "has_data": bool(entries),
                "fico": user.fico if user else None,
                "last_pull_at": last_pull_at,
                "data_as_of": getattr(display_row, "data_as_of", None),
                "created_at": getattr(display_row, "created_at", None),
                "financial_status": display_row,
                # has_data means SAVED rows. A pull alone persists nothing to
                # soft_pull_entries -- prefi_prequalify deliberately never
                # writes tradelines -- so these two are genuinely different
                # states and the copy must not conflate them. Calling a
                # pulled-but-unsaved person "no soft-pull data" contradicts
                # the adverse counts rendered on the same card, and sends the
                # rep back to re-pull, buying a second credit inquiry that
                # still saves nothing.
                "pulled_not_saved": bool(last_success_at) and not entries,
                # EXSTNGIMPL-382: this person's details, editable on their
                # own card and saved to their own record only.
                "summary_panel": (
                    summary_panel.panel_values(
                        user,
                        getattr(display_row, "wife_husband_names", None),
                        calculate_age_from_birth_date(user.birth_date),
                    )
                    if user
                    else None
                ),
                # Adverse credit is a per-PERSON fact, so it comes from the
                # same helper soft_pull_view uses -- the counts, the
                # person-level lists, the summary row, and `_late_pays` for
                # the row-annotation loop below (which needs every member's
                # late pays, since a joint row can carry either spouse's
                # token, and so must not run until member_context is
                # complete). Scoping and the null-token rule are documented
                # on _adverse_context_for.
                **_adverse_context_for(member.user_id),
            }
        )

    # Every row names the spouse whose credit report it came from. Attribution
    # is how a rep reconciles this page against each spouse's own soft-pull
    # page, and it is the only way to resolve an account the merge rules
    # deliberately left alone -- the rep can just ask the couple.
    owner_names = {
        m["user_id"]: (m["user"].first_name if m["user"] else f"client {m['user_id']}")
        for m in member_context
    }
    # The chip a rep reads on each row. Roles, not names -- a name on every
    # row was noise and was removed 2026-07-29 -- but a rep still needs to
    # know whose account it is. Rows say BORROWER while the member cards say
    # PRIMARY; that is a deliberate choice, not an oversight.
    role_labels = {
        HouseholdMember.Role.PRIMARY: "BORROWER",
        HouseholdMember.Role.SPOUSE: "CO-BORROWER",
    }
    owner_roles = {
        m["user_id"]: role_labels.get(m["role"]) for m in member_context
    }
    for row in profile["rows"]:
        # Annotated here rather than in utils/household.py so that module stays
        # free of Django and of anything that needs a database to resolve.
        row["owner_label"] = " + ".join(
            owner_names.get(source["user_id"], str(source["user_id"]))
            for source in row["sources"]
        )
        # JOINT means only what the merge proved: seen on both reports. A row
        # whose user_id matches no member falls back to "" -- omitting a label
        # beats inventing one, and "" renders as nothing even if a template
        # forgets to guard, where None would print the word "None".
        row["owner_role"] = (
            "JOINT"
            if row["is_joint"]
            else owner_roles.get(row["sources"][0]["user_id"]) or ""
        )
        row["responsibility_flags"] = responsibility_flags(row)
        # Attach by token, per SOURCE -- a joint row has two sources with two
        # DISTINCT tokens (one per spouse's credit report), and each spouse's
        # late pays are only reachable through that spouse's own token.
        #
        # THE GUARD: `if source.get("client_token")` is load-bearing, not
        # decoration. A source's client_token is None for every hand-entered
        # (non-Pre-Fi) row, and matched_client_token is None BY DESIGN for a
        # closed account or an ambiguous lender match (see
        # SoftPullAdverseItem.matched_client_token's help_text) -- both sides
        # of this join are legitimately null. Drop the filter and
        # `None in row_tokens` becomes true for every hand-entered row, which
        # then matches every unattached item's matched_client_token=None,
        # stapling someone else's charge-off onto a debt the client typed in
        # by hand. See
        # TestHouseholdAdverseContext.test_unmatched_adverse_items_do_not_staple_onto_a_hand_entered_row
        # in test_household_adverse.py, which fails without this filter.
        row_tokens = {
            source.get("client_token")
            for source in row["sources"]
            if source.get("client_token")
        }
        row["adverse_late_pays"] = [
            item
            for member_ctx in member_context
            for item in member_ctx["_late_pays"]
            if item.matched_client_token in row_tokens
        ]
        # Same join, same guard, same reasons -- see above. Kept as its own
        # list because the row renders a late payment and a charge-off as
        # different badges.
        row["adverse_collections"] = [
            item
            for member_ctx in member_context
            for item in member_ctx["_collections"]
            if item.matched_client_token in row_tokens
        ]
        # The template renders each source as its own name+amount cell, so the
        # rep never has to map the Nth name onto the Nth amount positionally.
        # Attached here because the Django template language cannot look a
        # name up out of owner_names with a variable key.
        for source in row["sources"]:
            source["owner_name"] = owner_names.get(
                source["user_id"], str(source["user_id"])
            )

    emails = [
        (m["user"].email or "").strip().lower()
        for m in member_context
        if m["user"] and m["user"].email
    ]
    phones = [
        str(m["user"].phone_number or "").strip()
        for m in member_context
        if m["user"] and m["user"].phone_number
    ]
    shared_contact = (len(emails) == 2 and emails[0] == emails[1]) or (
        len(phones) == 2 and phones[0] == phones[1]
    )

    # Category choices live on SoftPullEntry (Django), not in the pure
    # utils/household.py module, so the label lookup is built here and the
    # rows are pre-paired with their label -- avoids a template needing to
    # do a variable-keyed dict lookup, which the Django template language
    # cannot express with plain dot syntax.
    category_labels = dict(SoftPullEntry.Category.choices)
    # Subtotals are READ from the household total's own per-category breakdown,
    # never re-summed here. Re-summing would be a second implementation of
    # "which rows count", and the day the two disagree is the day a rep quotes
    # a household total that its own subtotals contradict.
    category_totals = profile["totals"]["by_category"]
    category_groups = []
    for category, rows in profile["rows_by_category"].items():
        included_count = sum(1 for row in rows if not row["omitted"])
        # A category all of whose rows are excluded contributes no bucket, so
        # this falls back to zero rather than KeyError-ing.
        totals = category_totals.get(category, {})
        category_groups.append(
            {
                "category": category,
                "label": category_labels.get(category, category.replace("_", " ").title()),
                "rows": rows,
                "total_count": len(rows),
                "included_count": included_count,
                "total_balance": totals.get("balance", Decimal("0")),
                "total_payment": totals.get("payment", Decimal("0")),
            }
        )

    from sales_app.pain_points import (
        student_loan_balance_from_rows,
        student_loan_pain_payload,
    )

    # EXSTNGIMPL-302: household student-loan pain uses merged rows (joints once),
    # including unticked tradelines — recorded debt still drives cash-flow pressure.
    student_loan_pain = student_loan_pain_payload(
        student_loan_balance_from_rows(profile["rows"])
    )

    # EXSTNGIMPL-330 step 1. Linking recorded a standing request to put both
    # files on one date; this is whether that request is still outstanding.
    # Computed from the members' data_as_of rather than stored, so it clears
    # itself the moment both sides are genuinely current -- see
    # utils/household.refresh_is_outstanding. NULL requested_at (every
    # household linked before this existed) is never outstanding: their backlog
    # is the re-pull campaign, not a per-page call to action.
    refresh_outstanding = refresh_is_outstanding(
        household.refresh_requested_at,
        [member["data_as_of"] for member in member_context],
    )

    # EXSTNGIMPL-356 review finding (Salvador, 2026-09-25): this page had no
    # way back. Unlink and View Client File were the only controls, so a rep
    # who landed here after linking could only leave by destroying the link
    # or by walking into a client file.
    #
    # Each page that links here names itself in ?from=. resolve_back_target
    # refuses anything that is not a whitelisted route plus a user_id of THIS
    # household's own members, and the URL is then built by reverse() -- the
    # parameter is never treated as a URL, so a hand-edited or forwarded link
    # cannot point this control anywhere we did not choose.
    back_target = resolve_back_target(
        request.GET.get("from"), [m["user_id"] for m in member_context]
    )
    if back_target is None:
        back_url = reverse("user_list")
        back_label = "Back to clients"
    else:
        url_name, back_user_id = back_target
        back_url = reverse(url_name, args=[back_user_id])
        back_name = next(
            (
                m["user"].first_name
                for m in member_context
                if m["user_id"] == back_user_id and m["user"]
            ),
            None,
        )
        page = BACK_ROUTES[
            "softpull" if url_name == "soft_pull_view" else "client"
        ][1]
        # A member row with no Users record is possible (the household is the
        # join, the client file is not guaranteed), so the possessive is only
        # used when there is genuinely a name to put in front of it.
        back_label = (
            f"Back to {back_name}'s {page}" if back_name else f"Back to the {page}"
        )

    household_benefits = _household_benefits(members, profile)
    # Every client-file action, on the file the household benefits are priced
    # on (the mortgage holder), else the first member.
    action_user = (
        household_benefits["anchor"]
        if household_benefits
        else member_context[0]["user"]
    )
    action_file = (
        household_benefits["anchor_file"]
        if household_benefits
        else member_context[0]["financial_status"]
    )
    action_level = getattr(action_file, "level", None)
    actions = {}
    if action_user is not None:
        actions = {
            "action_user": action_user,
            "client_level": action_level,
            "title_check": _title_check_safely(action_user, action_file),
            **_base_rate_box_context(action_user.user_id, action_level),
            # Back here after a base-rate save, without echoing ?from=.
            "rate_next": reverse("household_view", args=[household.id]),
        }

    return render(
        request,
        "household.html",
        {
            **actions,
            "household": household,
            "property_card": _household_property_card(
                [m["user"] for m in member_context],
                [m["financial_status"] for m in member_context],
            ),
            "back_url": back_url,
            "back_label": back_label,
            "members": member_context,
            "profile": profile,
            "category_groups": category_groups,
            "shared_contact": shared_contact,
            "link_source": members[0].link_source,
            "owner_names": owner_names,
            "student_loan_pain": student_loan_pain,
            "refresh_outstanding": refresh_outstanding,
            "household_benefits": household_benefits,
            "us_states": US_STATES,
        },
    )


def _household_property_card(users, rows):
    """The household view's Home & mortgage card, for both members' rows.

    Editable whenever both members have a financial record to hold the
    figures; a linked pair is one house.
    """
    names = [
        (user.first_name if user else "") or "client" for user in users
    ]
    values = household_property.card_values(rows, names)
    editable = len(users) == 2 and all(row is not None for row in rows)
    return {
        "editable": editable,
        "differs": values["differs"],
        "values": values,
        "lines": [
            {
                "field": field,
                "label": spec.label,
                "placeholder": spec.placeholder,
                "value": values["inputs"][field],
                "display": values["displays"][field],
            }
            for field, spec in household_property.EDITABLE.items()
        ],
    }


def _household_benefits_for(household):
    """_household_benefits for a household, built the way household_view
    builds it, for a reply that has to redraw the panel."""
    from sales_app.utils.household import build_profile, entry_as_dict

    members = list(household.active_members)
    if len(members) != 2:
        return None
    entry_lists = [
        [entry_as_dict(e) for e in _soft_pull_entries_for(member.user_id)]
        for member in members
    ]
    return _household_benefits(members, build_profile(entry_lists[0], entry_lists[1]))


@login_required
@require_http_methods(["POST"])
def household_debt_save(request, household_id):
    """Edit one debt row on the Household view: balance, payment, counted.

    A joint row stands for one entry on each spouse's report, and both get the
    new figures so the two reports keep agreeing. Each owner's entries go
    through _apply_soft_pull_batch, the soft-pull page's writer, so that
    person's file recomputes exactly as a save on their soft-pull page would.
    Every entry must belong to an active member of THIS household.
    """
    from sales_app.models import Household

    household = get_object_or_404(Household, pk=household_id)
    member_ids = set(household.active_members.values_list("user_id", flat=True))
    try:
        data = json.loads(request.body or b"{}")
        entry_ids = {int(i) for i in data.get("entry_ids") or []}
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(
            {"success": False, "message": "The debt was not sent in a form the server reads."},
            status=400,
        )
    entries = list(
        SoftPullEntry.objects.filter(id__in=entry_ids, user_id__in=member_ids)
    )
    if not entries or len(entries) != len(entry_ids):
        raise Http404("Not a debt of this household.")

    change = {
        "balance_amount": data.get("balance_amount"),
        "payment_amount": data.get("payment_amount"),
    }
    for key in ("flag_for_including", "omitted"):
        if key in data:
            change[key] = bool(data[key])

    try:
        with transaction.atomic():
            for owner_id, user_fin_id in {(e.user_id, e.user_fin_id) for e in entries}:
                _apply_soft_pull_batch(
                    owner_id,
                    user_fin_id,
                    new_entries=[],
                    updated_entries=[
                        {"id": e.id, **change}
                        for e in entries
                        if e.user_id == owner_id and e.user_fin_id == user_fin_id
                    ],
                    deleted_entries=[],
                )
    except InvalidDebtField as e:
        return JsonResponse({"success": False, "message": str(e)})
    except Exception as e:
        logger.exception("Household %s: saving debt %s failed", household_id, sorted(entry_ids))
        return JsonResponse({"success": False, "message": f"Error saving the debt: {e}"})
    return JsonResponse({"success": True, "message": "Debt saved."})


@login_required
@require_http_methods(["POST"])
def household_member_details_save(request, household_id, user_id):
    """Save one person's details from their card on the Household view.

    EXSTNGIMPL-382, extended to the Household view (EXSTNGIMPL-383: "An edit
    to a person-specific field saves to that person's record only"). The
    same rules and writer as the soft pull panel, apply_soft_pull_user_details,
    so a value refused there is refused here.

    The person must be an active member of THIS household; the URL names
    both, and a user_id that is not in the pair is a 404 rather than a write
    to some other client. The household benefit cards stay calculated --
    there is nothing to override here -- and are re-rendered in the reply,
    because a FICO or birth date change can move them.
    """
    from sales_app.models import Household

    household = get_object_or_404(Household, pk=household_id)
    if not household.active_members.filter(user_id=user_id).exists():
        raise Http404("Not an active member of this household.")
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse(
            {"success": False, "message": "The details were not sent in a form the server reads."},
            status=400,
        )
    user_details = (data or {}).get("user_details") or {}
    if not user_details:
        return JsonResponse({"success": True, "message": "No changes to save."})

    try:
        with transaction.atomic():
            household_before = household_sync.shared_snapshot(user_id)
            ok, err, field, edits = apply_soft_pull_user_details(user_id, user_details)
            if not ok:
                transaction.set_rollback(True)
                return JsonResponse(
                    {
                        "success": False,
                        "message": err or "Could not save the client details.",
                        "field": field,
                    }
                )
            _record_field_edits(user_id, edits, request.user.username, screen="household")
            # Address, city, state and ZIP are the household's: an edit on
            # one person's card lands on both (household-dominant design).
            household_sync.sync_after_save(
                user_id, household_before, request.user.username, "household"
            )
    except Exception as e:
        logger.exception("Household %s: saving details for user %s failed", household_id, user_id)
        return JsonResponse({"success": False, "message": f"Error saving details: {e}"})

    # Committed. As on the soft pull save, what follows is presentation and
    # cannot turn the save into a failure.
    panel_values = None
    benefits_html = ""
    benefits_refreshed = True
    try:
        user = Users.objects.prefetch_related("financialstatus_set").get(pk=user_id)
        panel_values = summary_panel.panel_values(
            user,
            getattr(latest_financial_status(user), "wife_husband_names", None),
            calculate_age_from_birth_date(user.birth_date),
        )
        benefits = _household_benefits_for(household)
        if benefits:
            benefits_html = render_to_string(
                "partials/soft_pull_benefits.html",
                {
                    "calculated_data": benefits["calculated_data"],
                    "rate_difference": benefits["rate_difference"],
                    "cash_to_borrower": benefits["cash_to_borrower"],
                },
                request=request,
            )
    except Exception as e:
        benefits_refreshed = False
        logger.exception(
            "Household %s: details for user %s saved, but the page could not be refreshed: %s",
            household_id,
            user_id,
            e,
        )

    return JsonResponse(
        {
            "success": True,
            "message": "Client details updated.",
            "user_details": panel_values,
            "benefits_html": benefits_html,
            "benefits_refreshed": benefits_refreshed,
        }
    )


@login_required
@require_http_methods(["POST"])
def household_property_save(request, household_id):
    """Save the Home & mortgage card: one figure, written to BOTH files.

    The house is the household's, so an edit here goes onto each member's
    rows that pages read (household_property.rows_for) and is logged on each
    member's file.

    A home value typed here is marked hand-typed on both files, as the Edit
    page and the soft pull page mark theirs, or the Pre-Fi AVM would keep
    outranking it.
    """
    from sales_app.models import Household
    from sales_app.services import MANUAL_SOURCE

    household = get_object_or_404(Household, pk=household_id)
    members = list(household.active_members)
    if len(members) != 2:
        raise Http404("Household has no active pair.")
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse(
            {"success": False, "message": "The figures were not sent in a form the server reads."},
            status=400,
        )
    try:
        cleaned = household_property.clean_edits((data or {}).get("property") or {})
    except household_property.PropertyEditError as e:
        return JsonResponse({"success": False, "message": str(e), "field": e.field})
    if not cleaned:
        return JsonResponse({"success": True, "message": "No changes to save."})

    users = [
        Users.objects.prefetch_related("financialstatus_set").filter(pk=m.user_id).first()
        for m in members
    ]
    rows = [latest_financial_status(user) if user else None for user in users]
    if not _household_property_card(users, rows)["editable"]:
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "One of these files has no financial record to hold the house "
                    "figures yet. Open that client's file first."
                ),
            }
        )

    changes = dict(cleaned)
    if "home_market_value" in changes:
        changes["home_market_value_source"] = MANUAL_SOURCE
    try:
        with transaction.atomic():
            for user in users:
                edits = []
                for row in household_property.rows_for(user):
                    edits += household_property.copy_to(
                        row, changes, note="Set on the household view, for both members."
                    )
                _record_field_edits(
                    user.user_id, edits, request.user.username, screen="household"
                )
    except Exception as e:
        logger.exception("Household %s: saving the house figures failed", household_id)
        return JsonResponse({"success": False, "message": f"Error saving the house figures: {e}"})
    # The household's figures carry the house figures; fails open.
    household_sync.recompute_household_profile(household)

    # Committed. As on the details save, what follows is presentation.
    benefits_html = ""
    benefits_refreshed = True
    try:
        benefits = _household_benefits_for(household)
        if benefits:
            benefits_html = render_to_string(
                "partials/soft_pull_benefits.html",
                {
                    "calculated_data": benefits["calculated_data"],
                    "rate_difference": benefits["rate_difference"],
                    "cash_to_borrower": benefits["cash_to_borrower"],
                },
                request=request,
            )
    except Exception as e:
        benefits_refreshed = False
        logger.exception(
            "Household %s: house figures saved, but the benefits could not be refreshed: %s",
            household_id,
            e,
        )

    return JsonResponse(
        {
            "success": True,
            "message": "Saved to both files.",
            "property": _household_property_card(
                users, [latest_financial_status(Users.objects.get(pk=u.pk)) for u in users]
            )["values"],
            "benefits_html": benefits_html,
            "benefits_refreshed": benefits_refreshed,
        }
    )


@login_required
@require_http_methods(["POST"])
def household_unlink(request, household_id):
    """Mark every active member of this household unlinked.

    Rows are never deleted: the tombstone is what stops link_households from
    recreating the pair on its next run.
    """
    from sales_app.models import Household

    household = get_object_or_404(Household, pk=household_id)
    first_member = household.active_members.first()
    household.members.filter(unlinked_at__isnull=True).update(
        unlinked_at=timezone.now(), unlinked_by=request.user.get_username()
    )
    # Unlink stops the sync: both files keep what they hold now, nothing is
    # rolled back, and the household's figures go so the Dashboard returns
    # to each person's own (household-dominant design, 2026-10-21).
    household_sync.delete_household_profile(household)
    target = first_member.user_id if first_member else None
    if target:
        return redirect("user_detail", user_id=target)
    return redirect("user_list")


# ---------------------------------------------------------------------------
# Add spouse from the soft-pull page (EXSTNGIMPL-356)
#
# A rep on the soft-pull page is looking at one person's debts and discovers
# there is a second person on the file. This creates that person's client file
# and links the household, so a household soft pull (EXSTNGIMPL-341) and the
# household totals have something to work with.
#
# Three rules shape every line below, and each is there because breaking it
# recreates a bug we already have:
#
#   1. SEARCH BEFORE CREATE, AND NEVER ON A NAME ALONE. A human typing a name
#      is how duplicate people get made; two different ADAM PAIGEs already
#      exist (EXSTNGIMPL-322). Phone carries the match -- see utils/spouse.py.
#   2. NO BALANCE OR PAYMENT IS COPIED BETWEEN THE FILES. The property is
#      shared, the balances are not. EXSTNGIMPL-330 is open precisely because
#      spouses show different mortgage balances; copying would bury it. A
#      joint mortgage appears on BOTH bureau files at full value and is
#      counted once on the primary -- copying it doubles the largest number on
#      the screen. At link time the house figures and loan terms are aligned
#      by household_property.align_household, and the household's other
#      shared fields (loan program, quote, campaign, base rate, owner, title
#      answers, favorites) by household_sync.seed_household. The household's
#      own debt totals count the shared mortgage once (household_profiles).
#   3. CREATING A PROFILE IS NOT PERMISSION TO PULL. Consent is per person and
#      a co-borrower is a separate permissible purpose. Nothing here calls the
#      vendor; the spouse's figures arrive from their own consented pull.
# ---------------------------------------------------------------------------


def _spouse_prefill(user, financial_status):
    """What the Add spouse dialog opens with (EXSTNGIMPL-381).

    Each field comes from one source and is blank when that source has
    nothing -- never a placeholder or a guess, because the rep is meant to be
    able to confirm without reading closely:

      * first name -- the Spouse Name already on the client's file, or, when
        that gives no single first name ("John & Jane", blank, the client's
        own name), the co-owner's first name on the title;
      * last name  -- the co-owner on the title, when the client is on it too
        (title_spouse.read_title_household);
      * phone      -- the client's own number. Couples commonly share one, and
        _find_spouse_candidates already leaves the client out, so
        the shared number cannot come back as "this may be them";
      * email      -- the client's own email (owner decision 2026-10-14). The
        soft pull refuses to run without one, and we hold no other address
        for the spouse. A shared email is what the household page's
        shared-contact consent warning is for.
    """
    household = title_spouse.NOT_ON_TITLE
    record = PropertyRecord.objects.filter(user_id=user.user_id).first()
    if record is not None and record.outcome in spouse_sync.USABLE_OUTCOMES:
        household = spouse_sync.household_from_payload(record.payload, user)
    spouse = household.spouse

    phone = ""
    if user.phone_number and validate_phone_number(user.phone_number)[0]:
        phone = format_phone_for_display(user.phone_number) or ""

    email = (user.email or "").strip()
    try:
        validate_email(email)
    except ValidationError:
        email = ""

    first_name = title_spouse.stored_spouse_first_name(
        getattr(financial_status, "wife_husband_names", None),
        client_first_name=user.first_name,
        surnames=[user.last_name] + ([spouse.last_name] if spouse else []),
    )
    # The title's first name is '' for an initial-only owner, and a co-owner
    # with the client's own first name is the client again (decide_sync), so
    # neither is offered.
    if (
        not first_name
        and spouse
        and not title_spouse.is_own_first_name(spouse.first_name, user.first_name)
    ):
        first_name = spouse.first_name

    return {
        "first_name": first_name,
        "last_name": spouse.last_name if spouse else "",
        "phone": phone,
        "email": email,
    }


def _spouse_candidate_payload(user, reason, household_id, household_partner_name):
    """One existing client offered to the rep as "this may already be them".

    users.zip_code is an INTEGER column, so 8,397 clients have lost their
    leading zero. Every read here goes through format_zip_code (for the rep's
    eyes) or zip_digits (for comparison) -- never the bare attribute, which is
    what test_zip_code_readers exists to enforce.
    """
    zip_display = format_zip_code(user.zip_code)
    return {
        "user_id": user.user_id,
        "name": _display_name(user) or f"Client {user.user_id}",
        "phone": format_phone_for_display(user.phone_number) or "",
        "address": user.address or "",
        "city_state_zip": ", ".join(
            part for part in (user.city, user.state) if part
        )
        + (f" {zip_display}" if zip_display else ""),
        "match_reason": reason,
        "match_label": spouse_match.describe_reason(reason),
        "confident": spouse_match.is_strong(reason),
        "household_id": household_id,
        "household_partner_name": household_partner_name,
        "in_other_household": household_id is not None,
    }


def _find_spouse_candidates(*, primary, first_name, last_name, phone):
    """Existing clients who may be the spouse the rep just typed.

    Searched over live_users() -- the merged-duplicate filter -- so a stale
    half of a merged pair is never offered as a link target
    (EXSTNGIMPL-325 category 6).

    The candidate set is drawn two ways and then filtered by the pure rules in
    utils/spouse.py, which is what guarantees a surname on its own produces
    nothing:

      * everyone holding that phone number, in any stored format;
      * everyone at the primary's own address, whose surname is then checked.

    The primary themselves is excluded. Nobody is their own spouse, and a
    couple sharing one phone number is ordinary -- 13,469 clients share a
    phone with somebody.
    """
    digits = spouse_match.phone_digits(phone)
    candidates = {}

    if digits:
        # Stored formats vary (+1XXXXXXXXXX, display form, bare digits, older
        # rows with punctuation), so match on the digits rather than the text.
        for row in live_users().filter(phone_number__contains=digits[-7:])[:200]:
            if spouse_match.phone_digits(row.phone_number) == digits:
                candidates[row.user_id] = row

    address = spouse_match.norm_address(primary.address)
    primary_zip = zip_digits(primary.zip_code)
    if address and primary_zip:
        same_address = live_users().filter(
            address__iexact=(primary.address or "").strip(),
            zip_code__in=zip_dedup_keys(primary_zip) or [primary_zip],
        )[:200]
        for row in same_address:
            candidates.setdefault(row.user_id, row)

    results = []
    for row in candidates.values():
        if row.user_id == primary.user_id:
            continue
        reason = spouse_match.match_reason(
            typed_phone=phone,
            typed_last_name=last_name,
            candidate_phone=row.phone_number,
            candidate_last_name=row.last_name,
            candidate_address=row.address,
            candidate_zip=zip_digits(row.zip_code),
            primary_address=primary.address,
            primary_zip=primary_zip,
        )
        if reason is None:
            continue
        household_id, partner = _household_partner(row.user_id)
        results.append(
            _spouse_candidate_payload(
                row,
                reason,
                household_id,
                _display_name(partner) if partner else None,
            )
        )

    # Confident matches first, then by user_id so the order is stable for a
    # rep reading the same list twice.
    results.sort(key=lambda c: (not c["confident"], c["user_id"]))
    return results


def _create_spouse_record(primary, primary_fin, first_name, last_name, phone, email):
    """A client file for the spouse: identity and address, nothing financial.

    Inherited, because the spouse lives at the primary's property: address,
    city, state, ZIP, and the loan type (financial_status.level).

    NOT inherited here, and this is the whole point: every balance, payment,
    rate, term, value and FICO. Balances, payments and FICO stay NULL until the
    spouse's own soft pull runs. The HOUSE figures (home value, rate, term,
    taxes...) are filled straight after, by _link_household, once the two files
    are one household -- see household_property. Balances never are.
    `campaign` stays NULL too -- nobody mailed this person, so they carry no
    mailer, and there is no deal stage in this schema to carry either.

    `new_term_with_goodloan` is NOT NULL with no database default, so it has to
    be given something. The primary's term is a product parameter, not a fact
    about the spouse's credit, and it is the term of the loan this household
    would take -- so it is inherited rather than invented.

    No FinancialMetrics row is written. Open accounts, utilisation and DTI are
    credit facts, and an all-NULL row would assert we had looked.

    No SSN is asked for, stored or displayed -- there is no column for one and
    this does not add one.
    """
    from django.db.models.signals import post_save
    from sales_app.signals import financial_status_refresh_cached_savings

    spouse = Users.objects.create(
        first_name=first_name,
        last_name=last_name,
        phone_number=format_phone_for_storage(phone) if phone else None,
        # Required by the dialog: the soft pull refuses to run without one
        # (EXSTNGIMPL-381).
        email=email,
        birth_date=None,
        fico=None,
        address=primary.address,
        city=primary.city,
        state=primary.state,
        # format_zip_code, despite its "never use as a write path" warning,
        # and this is the one place that warning does not apply.
        #
        # The warning is about repairing an unknown truncated ZIP. This is not
        # a repair: the spouse lives at the primary's address, so it is the
        # same ZIP, and users.zip_code is an INTEGER column whose only way of
        # holding 4 digits is that the leading 0 was dropped. Restoring it is
        # exactly what this helper documents itself as doing for those 8,397
        # clients.
        #
        # zip_digits() would be the tidier-looking choice and is WRONG here:
        # ZipCodeField.get_db_prep_save runs parse_zip_for_storage, which
        # rejects anything under 5 digits -- so passing the truncated value
        # through would raise InvalidZipCode and 500 the whole action for
        # every one of those households.
        zip_code=format_zip_code(primary.zip_code) or None,
    )

    # The cached-savings receiver recomputes from a row that has no figures in
    # it yet; on an empty file it has nothing to do and on a bare database it
    # aborts the transaction. Disconnected around the insert only.
    post_save.disconnect(
        financial_status_refresh_cached_savings, sender=FinancialStatus
    )
    try:
        FinancialStatus.objects.create(
            user=spouse,
            created_at=today_us_eastern(),
            # The household's loan is the primary's, so is its program. ISA-19:
            # a primary with no level gets the evidence-based default, not 1.
            level=getattr(primary_fin, "level", None)
            or default_level(
                getattr(primary_fin, "va_loan_date", None), primary.user_id
            ).level,
            new_term_with_goodloan=(
                getattr(primary_fin, "new_term_with_goodloan", None) or 360
            ),
            # Names on the title, not a financial figure. Recording the primary
            # here is what makes the pair mutually named, the same shape
            # link_households reads.
            wife_husband_names=primary.first_name or None,
        )
    finally:
        post_save.connect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
    return spouse


def _link_household(primary_user_id, spouse_user_id, username):
    """Put two client files in one household, recording who did it.

    role is assigned by user_id order -- lower is `primary` -- because that is
    what every other household path already means by it. It carries no
    financial or business meaning; see _household_partner.

    link_source='manual' plus linked_by/linked_at is the audit trail for this
    action. There is no client-level activity log in this application
    (auth_app.UserAccessLog records logins only), and these three columns are
    the record the household view already surfaces, so the owning officer can
    see a spouse appeared and who put them there.
    """
    from sales_app.models import Household, HouseholdMember

    household = Household.objects.create()
    lower, higher = sorted((int(primary_user_id), int(spouse_user_id)))
    for user_id, role in (
        (lower, HouseholdMember.Role.PRIMARY),
        (higher, HouseholdMember.Role.SPOUSE),
    ):
        HouseholdMember.objects.create(
            household=household,
            user_id=user_id,
            role=role,
            link_source=HouseholdMember.LinkSource.MANUAL,
            linked_by=username,
        )
    # One house from here on: each file's blank house figures are filled from
    # the other's. A new co-borrower file starts with none (_create_spouse_record),
    # so this is what puts the home value, rate and taxes on it. A figure both
    # files already hold is never overwritten.
    first, second = (
        Users.objects.prefetch_related("financialstatus_set").get(pk=user_id)
        for user_id in (lower, higher)
    )
    household_property.align_household(
        first, second, edited_by=username, screen="household_link"
    )
    # The Household is the dominant profile (2026-10-21): the shared fields
    # household_property does not own are seeded now -- the primary's values
    # win, the spouse's fill only what the primary has empty -- and the
    # household's figures are computed. Runs inside the caller's transaction,
    # so a failed seed links nothing.
    household_sync.seed_household(household, username, screen="add_spouse")
    return household


def _spouse_email_conflict(primary, email, exclude_user_id=None):
    """A 409 when ``email`` belongs to another client, else None.

    One email per client (EXSTNGIMPL-143), with one exception: the primary's
    own, which the dialog pre-fills because a couple commonly shares one.
    Anyone else holding it is a different file -- possibly this very person.
    ``exclude_user_id`` is the client being linked, whose own email it may be.
    """
    if _emails_match(primary.email, email):
        return None
    holders = Users.objects.filter(email__iexact=email)
    if exclude_user_id is not None:
        holders = holders.exclude(pk=exclude_user_id)
    if not holders.exists():
        return None
    return JsonResponse(
        {
            "success": False,
            "message": (
                "Another client already uses this email. Search for them "
                "and link that record, or enter a different email."
            ),
            "field": "email",
        },
        status=409,
    )


@login_required
@require_POST
def add_spouse(request, user_id):
    """Search for, then create or link, the spouse of the client on this page.

    Any rep may call this, including on a client they did not open first.
    There is no per-client loan officer or ownership in this schema -- every
    rep can already open every client -- so "assigned to the primary's loan
    officer" is satisfied by there being nothing to assign, and the created
    record is reachable by exactly whoever can reach the primary.

    POST fields:
        first_name, last_name  -- required
        phone                  -- required; the match signal
        email                  -- required; the spouse's soft pull needs one
        action                 -- 'search' (default), 'create', or 'link'
        link_user_id           -- required for action='link'
        acknowledged           -- '1' to create despite candidates existing

    Always returns JSON. A create is refused with the candidate list until the
    rep has seen it, which is what makes "searches existing clients before
    creating anything" true of the endpoint and not only of the modal.
    """
    primary = get_object_or_404(Users, pk=user_id)
    action = (request.POST.get("action") or "search").strip().lower()
    first_name = (request.POST.get("first_name") or "").strip()
    last_name = (request.POST.get("last_name") or "").strip()
    phone_raw = (request.POST.get("phone") or "").strip()

    if not first_name or not last_name:
        return JsonResponse(
            {"success": False, "message": "First and last name are both required."},
            status=400,
        )
    if not phone_raw:
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "A phone number is required. It is what stops us creating a "
                    "second record for someone we already hold."
                ),
                "field": "phone",
            },
            status=400,
        )
    phone_ok, phone_error = validate_phone_number(phone_raw)
    if not phone_ok:
        return JsonResponse(
            {"success": False, "message": phone_error, "field": "phone"}, status=400
        )
    # EXSTNGIMPL-381. Required because the soft pull refuses to run without
    # one, so a spouse created without it could never be pulled.
    email = (request.POST.get("email") or "").strip()
    try:
        validate_email(email)
    except ValidationError:
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "An email is required -- the co-borrower's soft pull needs one."
                    if not email
                    else "Enter a valid email address."
                ),
                "field": "email",
            },
            status=400,
        )

    # The primary already being in a household is not an error to work around:
    # households are pairs here, and household_members has a unique index on
    # one active membership per user. Send the rep to the household instead.
    existing_household_id, existing_partner = _household_partner(user_id)
    if existing_household_id:
        return JsonResponse(
            {
                "success": False,
                "message": (
                    f"{_display_name(primary)} is already linked to "
                    f"{_display_name(existing_partner)}. Unlink that household "
                    "first if this is a different person."
                ),
                "household_id": existing_household_id,
            },
            status=409,
        )

    candidates = _find_spouse_candidates(
        primary=primary,
        first_name=first_name,
        last_name=last_name,
        phone=phone_raw,
    )

    if action == "search":
        return JsonResponse({"success": True, "candidates": candidates})

    if action == "link":
        return _link_existing_spouse(request, primary, candidates, email)

    if action != "create":
        return JsonResponse(
            {"success": False, "message": "Unknown action."}, status=400
        )

    if candidates and (request.POST.get("acknowledged") or "") != "1":
        return JsonResponse(
            {
                "success": False,
                "needs_review": True,
                "candidates": candidates,
                "message": (
                    "We may already hold this person. Link the existing record, "
                    "or confirm they are someone different."
                ),
            },
            status=409,
        )

    # The database carries a partial unique index on name + address + ZIP, so
    # this collision is an IntegrityError waiting to happen rather than a
    # judgement call. Phone is deliberately NOT rejected here: a couple
    # sharing one number is ordinary, and the candidate list above is the
    # stronger guard against the duplicate that actually matters.
    zip_conflicts = _check_name_address_zip_duplicates(
        first_name, last_name, primary.address, zip_digits(primary.zip_code)
    )
    if zip_conflicts:
        return JsonResponse(
            {"success": False, "message": zip_conflicts[0][1]}, status=409
        )

    email_conflict = _spouse_email_conflict(primary, email)
    if email_conflict:
        return email_conflict

    primary_fin = latest_financial_status(primary)
    try:
        with transaction.atomic():
            spouse = _create_spouse_record(
                primary, primary_fin, first_name, last_name, phone_raw, email
            )
            household = _link_household(
                primary.user_id, spouse.user_id, request.user.get_username()
            )
    except Exception:
        logger.exception(
            "add_spouse: failed to create and link a spouse for %s", user_id
        )
        return JsonResponse(
            {
                "success": False,
                "message": "Could not create the co-borrower record. Nothing was saved.",
            },
            status=500,
        )

    logger.info(
        "add_spouse: %s created client %s and linked household %s to %s",
        request.user.get_username(),
        spouse.user_id,
        household.id,
        primary.user_id,
    )
    return JsonResponse(
        {
            "success": True,
            "created": True,
            "spouse_user_id": spouse.user_id,
            "spouse_name": _display_name(spouse),
            "household_id": household.id,
            # ?from= so the household page can offer a way back to the
            # soft-pull page the rep was working on -- the "e.g. after
            # linking" case in the EXSTNGIMPL-356 review finding. A route
            # token plus a user_id, never a URL.
            "household_url": (
                f"/household/{household.id}/?from=softpull:{primary.user_id}"
            ),
            "message": (
                f"{_display_name(spouse)} was created and linked. No credit "
                "was pulled -- their figures stay empty until their own "
                "consented soft pull runs."
            ),
        }
    )


def _link_existing_spouse(request, primary, candidates, email):
    """Link a client we already hold, refusing anything unsafe.

    A link is only offered for someone the search actually surfaced. Accepting
    a bare user_id would make this "link any two clients", which is a
    different feature with a different risk profile, and would let a typo
    marry two strangers.
    """
    try:
        link_user_id = int(request.POST.get("link_user_id") or 0)
    except (TypeError, ValueError):
        link_user_id = 0
    if not link_user_id:
        return JsonResponse(
            {"success": False, "message": "No client chosen to link."}, status=400
        )

    chosen = next((c for c in candidates if c["user_id"] == link_user_id), None)
    if chosen is None:
        return JsonResponse(
            {
                "success": False,
                "message": (
                    "That client is no longer one of the matches. Search again "
                    "before linking."
                ),
            },
            status=409,
        )

    # Already in a household: flag it and stop. Moving someone between
    # households silently, or putting them in two, are both worse than asking.
    if chosen["in_other_household"]:
        partner = chosen["household_partner_name"] or "someone else"
        return JsonResponse(
            {
                "success": False,
                "needs_review": True,
                "candidates": candidates,
                "message": (
                    f"{chosen['name']} already belongs to a household with "
                    f"{partner}. A person cannot be in two households, and we "
                    "will not move them automatically -- check which household "
                    "is correct first."
                ),
                "household_id": chosen["household_id"],
            },
            status=409,
        )

    spouse = get_object_or_404(Users, pk=link_user_id)

    # EXSTNGIMPL-381. Their soft pull refuses to run without an email, so a
    # blank one takes the dialog's. One they already have is theirs and is
    # never overwritten.
    fill_email = not (spouse.email or "").strip()
    if fill_email:
        email_conflict = _spouse_email_conflict(
            primary, email, exclude_user_id=spouse.user_id
        )
        if email_conflict:
            return email_conflict

    try:
        with transaction.atomic():
            household = _link_household(
                primary.user_id, spouse.user_id, request.user.get_username()
            )
            if fill_email:
                Users.objects.filter(pk=spouse.pk).update(email=email)
    except Exception:
        logger.exception(
            "add_spouse: failed to link existing client %s to %s",
            link_user_id,
            primary.user_id,
        )
        return JsonResponse(
            {
                "success": False,
                "message": "Could not link that client. Nothing was saved.",
            },
            status=500,
        )

    logger.info(
        "add_spouse: %s linked existing client %s into household %s with %s",
        request.user.get_username(),
        spouse.user_id,
        household.id,
        primary.user_id,
    )
    return JsonResponse(
        {
            "success": True,
            "created": False,
            "linked": True,
            "spouse_user_id": spouse.user_id,
            "spouse_name": _display_name(spouse),
            "household_id": household.id,
            # ?from= so the household page can offer a way back to the
            # soft-pull page the rep was working on -- the "e.g. after
            # linking" case in the EXSTNGIMPL-356 review finding. A route
            # token plus a user_id, never a URL.
            "household_url": (
                f"/household/{household.id}/?from=softpull:{primary.user_id}"
            ),
            "message": (
                f"{_display_name(spouse)} was linked to this household"
                + (
                    f" and their blank email set to {email}. "
                    if fill_email
                    else ". Their own file is unchanged. "
                )
                + "No credit was pulled."
            ),
            "email_filled": fill_email,
        }
    )


# ---------------------------------------------------------------------------
# Elementix investor search (PROTOTYPE)
#
# Deliberately separate from every consumer-client view in this file. Elementix
# data is investor/ownership intelligence and their Terms forbid FCRA-regulated
# use -- it must never reach a qualification, pricing, or eligibility decision.
# Nothing here writes to the database, and nothing here spends an unlock credit.
# ---------------------------------------------------------------------------


def _elementix_filters(request):
    """Read the search form, clamping anything that reaches the vendor.

    Only `state` is offered, because it is the only /people filter proven to
    work -- Elementix ignores unrecognised query parameters silently, so an
    unproven control would look like a filter and do nothing. per_page is
    capped because a fat-fingered value would burn the trial's 10,000-request
    budget faster than the credits it is protecting.
    """
    raw_per_page = (request.GET.get("per_page") or "").strip()
    try:
        per_page = int(raw_per_page) if raw_per_page else 25
    except ValueError:
        per_page = 25

    return {
        "state": (request.GET.get("state") or "").strip().upper()[:2],
        "per_page": max(1, min(per_page, 100)),
    }


@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
def elementix_search_view(request):
    """Investor search. Free calls only -- no credits, no writes.

    Two searches on one page. A name goes to POST /search (global, no state
    needed); a state filter goes to GET /people. They are different endpoints
    returning different shapes, so they never run together -- a name query
    wins, because it is the more specific request.
    """
    query = (request.GET.get("q") or "").strip()
    filters = _elementix_filters(request)
    # False on a name query even though request.GET is non-empty: `submitted`
    # gates the state-filtered /people block in the template, and a name
    # search populates `name_results` instead. Without the `not query` guard,
    # a successful name search also rendered "Showing 0 investors" and the
    # zero-state's "3,226 counties" copy directly beneath its own results.
    submitted = bool(request.GET) and not query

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
                # scope=count is free and tells us how big the segment really
                # is, which the page length alone never does.
                segment_size=elementix_source.segment_size(filters),
            )
        except ElementixBlockedFilterError as exc:
            # Cannot happen from this form -- it exposes neither parameter --
            # but the guard is caught explicitly so that if someone ever wires
            # one up, the page says why rather than showing a 500.
            context["error"] = str(exc)
        except ElementixError as exc:
            context["error"] = str(exc)

    return render(request, "elementix_search.html", context)


@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
def elementix_person_view(request, person_id):
    """One investor, hydrated: entities with provenance, loans, properties,
    distress. Five free calls, no credits."""
    try:
        result = elementix_source.person_detail(person_id)
    except ElementixError as exc:
        return render(
            request,
            "elementix_person.html",
            {"error": str(exc), "person": None, "person_id": person_id},
        )

    if result is None:
        raise Http404("Elementix has no person with that id.")

    # Derived stats, computed here rather than mutating the normalized loan
    # rows in place -- ltv/gross_yield stay fractions all the way through, so
    # a second consumer of this same `loans` list (scoring, prospect capture)
    # never sees a value that means one thing before this view ran and
    # another after. Templates convert fractions to percent via the
    # `as_percent` filter.
    #
    # Sorted by date, most recent first -- Elementix does not document (and
    # the fixtures only accidentally match) a return order for /mortgages, so
    # "most recent lender" in the header must not just trust loans[0]. Same
    # sort key private_money_share uses for its own "last three" reading.
    loans = sorted(
        result.get("loans") or [], key=lambda l: str(l.get("date") or ""), reverse=True
    )
    result["loans"] = loans
    amounts = [l["amount"] for l in loans if l.get("amount")]
    result["average_loan"] = sum(amounts) / len(amounts) if amounts else None
    result["private_share"] = elementix_mapping.private_money_share(loans)

    result["person_id"] = person_id
    result["error"] = None
    # Not on the error path above: with no investor on the page there is
    # nothing to quote, and a lone rate over an error message reads as though
    # the rate is what failed.
    result["base_rate"] = elementix_base_rate.base_rate_context()
    return render(request, "elementix_person.html", result)


def _split_vendor_name(full_name: str) -> tuple[str, str]:
    """Vendor names arrive as one upper-case string: "GEORGE KARTOZIA".

    users.first_name and users.last_name are both NOT NULL, so both need a
    value. A single-token name puts the token in last_name -- a surname is
    what a rep searches on, and "(unknown)" is preferable to silently filing
    someone under a blank surname. Both fields are varchar(50).
    """
    parts = (full_name or "").split()
    if not parts:
        return "(unknown)", "(unknown)"
    if len(parts) == 1:
        return "(unknown)", parts[0][:50]
    return parts[0][:50], " ".join(parts[1:])[:50]


def _elementix_money(value):
    """Route a normalized Elementix money value through str() before Decimal().

    mapping.py's `_num` turns vendor strings ("2,000,125.00") into a plain
    int/float; a float fed straight into Decimal() carries its binary
    representation's extra digits (Decimal(2000125.33) != Decimal("2000125.33")).
    Going through str() first avoids that, and the DecimalField(14, 2) column
    is the source of truth for rounding to cents.
    """
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
def elementix_prospects_view(request):
    """Every investor captured from Elementix, newest first.

    The capture view had no counterpart: rows were written that nothing could
    display, so a rep had no way to confirm a capture landed or to find it
    again. Read-only, and deliberately not a client list -- these are
    prospects in our own table, not rows in `users`, which belongs to the
    calculations pipeline.

    created_by is a username string, not a relation -- the auth tables live
    in a different database (see the ElementixProspect docstring) -- so the
    "By" column costs no extra query and needs no select_related.
    """
    prospects = ElementixProspect.objects.order_by("-created_at", "-id")
    return render(
        request, "elementix_prospects.html", {"prospects": prospects}
    )


@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
@require_http_methods(["POST"])
def elementix_create_prospect(request, person_id):
    """Capture one Elementix investor into our own records.

    Writes ONLY elementix_prospects. `users` and `financial_status` belong to
    the calculations pipeline and are managed=False; an investor injected into
    them would be picked up by loaders that know nothing about where the row
    came from.

    Idempotent on the Elementix person id: capturing twice is a no-op, not a
    duplicate and not an error. A rep who double-clicks is not making a
    mistake worth an error page. get_or_create is also race-safe here: it
    wraps the create in a transaction and, on IntegrityError from the unique
    elementix_person_id constraint, re-fetches instead of raising -- two
    concurrent captures of the same person still produce exactly one row.

    Refuses the write outright when `result["source"]` is the fixture
    marker. An invented person -- Marcus Delgado, $3,100,000 exposure -- is
    not a prospect, and once written there is no column that tells the two
    kinds of row apart later. Fixing this at the schema would mean altering
    an already-committed, correctly-numbered migration; refusing the write
    needs no schema change at all.
    """
    try:
        result = elementix_source.person_detail(person_id)
    except ElementixError as exc:
        messages.error(request, f"Could not reach Elementix: {exc}")
        return redirect("elementix_person", person_id=person_id)

    if result is None:
        raise Http404("Elementix has no person with that id.")

    if result.get("source") == elementix_source.FIXTURE:
        messages.error(
            request,
            "This page is showing sample data, not a real Elementix "
            "investor -- it cannot be captured as a prospect.",
        )
        return redirect("elementix_person", person_id=person_id)

    person = result["person"]
    prospect, created = ElementixProspect.objects.get_or_create(
        elementix_person_id=person_id,
        defaults={
            "name": person.get("name") or "(unnamed)",
            "state": (person.get("state") or "")[:2] or None,
            "current_exposure": _elementix_money(person.get("current_exposure")),
            "mortgage_count": person.get("mortgage_count") or None,
            "ownership_count": person.get("ownership_count") or None,
            "entity_names": person.get("entity_names") or [],
            "created_by": request.user.get_username(),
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


@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
@require_http_methods(["POST"])
def elementix_promote_prospect(request, prospect_id):
    """Turn a captured investor into a real client record. Single click.

    Writes exactly one `users` row and NO `financial_status` row. That absence
    is the point: AC 8 requires a client created from a public record to read
    as unenriched, and the cleanest way to guarantee no invented FICO, savings
    or balances is not to create the row that would hold them.

    `zip_code` is left NULL. That is only possible because the NOT NULL and the
    nextval() default were dropped from users.zip_code on 2026-09-25; before
    that, an insert without a ZIP had Postgres stamp a sequence integer as the
    person's ZIP (prod row 283262 carries zip_code = 2 from exactly that).
    isa_test_db has the column nullable, so NO TEST GUARDS THIS -- only the
    migration note and this comment do.

    Idempotent on promoted_user_id: a rep who double-clicks is not making a
    mistake worth an error page.
    """
    prospect = get_object_or_404(ElementixProspect, pk=prospect_id)

    if prospect.promoted_user_id:
        messages.info(request, f"{prospect.name} is already on the client list.")
        return redirect("elementix_prospects")

    first_name, last_name = _split_vendor_name(prospect.name)

    # ISA-12: never turn somebody on the DNC list into a client. The vendor
    # record carries a name and a state only, so the looser name+state match
    # is what can fire here; a DNC manager may override a namesake.
    from sales_app.suppression import gate_new_client

    dnc_blocked, dnc_message = gate_new_client(
        request,
        Users(first_name=first_name, last_name=last_name, state=prospect.state),
        path="elementix_promote_prospect",
        name_state=True,
    )
    if dnc_blocked:
        messages.error(request, dnc_message)
        return redirect("elementix_prospects")

    with transaction.atomic():
        client = Users.objects.create(
            first_name=first_name,
            last_name=last_name,
            state=(prospect.state or None),
            do_not_call=bool(dnc_message),
            # Everything below is absent from the feed. The vendor carries the
            # properties this investor LENT against, never a residence, and
            # contact sits behind the metered unlock.
            address=None,
            city=None,
            zip_code=None,
            phone_number=None,
            email=None,
            birth_date=None,
            fico=None,
        )
        prospect.promoted_user_id = client.user_id
        prospect.promoted_at = timezone.now()
        prospect.promoted_by = request.user.get_username()
        prospect.save(
            update_fields=["promoted_user_id", "promoted_at", "promoted_by"]
        )

    messages.success(
        request,
        f"{prospect.name} added — public record only, no soft pull run.",
    )
    if dnc_message:
        messages.warning(request, dnc_message)
    return redirect("elementix_prospects")


@login_required
@permission_required("auth_app.can_access_investor_search", raise_exception=True)
def elementix_client_record(request, user_id):
    """The vendor's public record for a client promoted from the feed.

    A separate page rather than a section of user_detail.html, which has no
    tab structure and is already one of the largest templates in the repo.

    Deliberately shows NO DSCR ratio, no max-loan figure and no eligibility
    verdict. The feed carries no interest rate, therefore no payment,
    therefore no ratio -- and the prototype this was specced from generates
    those numbers from a hash of the person's name and hides them entirely
    before a soft pull. What is real is the recorded portfolio and which
    entity could take the note.

    Data is fetched live rather than snapshotted: the ticket's compliance
    section says "Nothing is stored on our side", and elementix_prospects
    holds only the capture-time summary (exposure, counts, entity names) --
    not the loan, property or provenance detail this page needs. While the
    subscription is dead this renders the in-page ElementixError message, not
    a 500.
    """
    prospect = get_object_or_404(ElementixProspect, promoted_user_id=user_id)
    client = get_object_or_404(Users, user_id=user_id)

    context = {
        "client": client,
        "prospect": prospect,
        "error": None,
        "candidates": [],
        "candidates_remainder": 0,
        "loans": [],
        "properties": [],
        "distress": [],
        "source": None,
        # Set before the vendor call, unlike the person page: this client is
        # already ours and their header renders either way, so the rate stays
        # correct company information even when the feed is unreachable.
        "base_rate": elementix_base_rate.base_rate_context(),
    }

    try:
        result = elementix_source.person_detail(prospect.elementix_person_id)
    except ElementixError as exc:
        context["error"] = str(exc)
        return render(request, "elementix_client_record.html", context)

    if result is None:
        context["error"] = "Elementix no longer returns a file for this person."
        return render(request, "elementix_client_record.html", context)

    candidates, remainder = elementix_vesting.vesting_candidates(
        result.get("entities")
    )
    context.update(
        {
            "candidates": candidates,
            "candidates_remainder": remainder,
            # Elementix does not document a return order for /mortgages, so
            # sort rather than trusting the vendor's sequence.
            "loans": sorted(
                result.get("loans") or [],
                key=lambda l: str(l.get("date") or ""),
                reverse=True,
            ),
            "properties": result.get("properties") or [],
            "distress": result.get("distress") or [],
            "source": result.get("source"),
        }
    )
    return render(request, "elementix_client_record.html", context)


@login_required
@require_GET
def screen_pop(request):
    """Land an agent on the right client when a CallTools call connects.

    Read-only lookup, so GET only. Ordered under login_required deliberately:
    an anonymous request is bounced to the login page rather than told which
    methods this route accepts.

    CallTools fires this from the agent's own browser via a Connector, so the
    request carries their existing portal session -- there is no API key and
    no unauthenticated entry point to this data.

    A single match redirects to user_detail rather than rendering anything of
    its own: that page is already the deal view, and duplicating it would give
    the sales floor two versions of the same numbers.
    """
    result = resolve_screen_pop(
        user_id=request.GET.get("user_id"),
        phone=request.GET.get("phone"),
    )

    if result.kind == "match":
        return redirect("user_detail", user_id=result.user_id)

    return render(
        request,
        "screen_pop_choose.html",
        {
            "candidates": result.candidates,
            "phone_display": format_phone_for_display(result.phone),
            "is_ambiguous": result.kind == "ambiguous",
        },
    )


@login_required
@require_POST
def force_soft_pull_payoff(request, user_id):
    """"Pay off this one too": the rep pays off a lien the property rule
    leaves out as another property's (Salvador, 2026-10-26), or undoes that.

    Body: {"entry_id": <soft-pull row id>, "force": true|false}. The row is
    looked up scoped to user_id from the URL, so a rep cannot reach another
    client's row through this client's page. Forcing also ticks the row;
    the change is logged to client_field_edits.
    """
    try:
        body = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"success": False, "message": "Malformed request."}, status=400)
    try:
        entry = SoftPullEntry.objects.get(
            pk=body.get("entry_id"), user_id=user_id, category__in=LIEN_CATEGORIES
        )
    except (SoftPullEntry.DoesNotExist, ValueError, TypeError):
        return JsonResponse({"success": False, "message": "Account not found."}, status=404)
    force = body.get("force") is True
    if entry.force_payoff != force:
        old = entry.force_payoff
        entry.force_payoff = force
        entry.force_payoff_by = request.user.get_username()
        entry.force_payoff_at = timezone.now()
        if force:
            entry.flag_for_including = True
            entry.omitted = False
        entry.save(
            update_fields=[
                "force_payoff", "force_payoff_by", "force_payoff_at",
                "flag_for_including", "omitted", "updated_at",
            ]
        )
        _record_field_edits(
            user_id,
            [
                {
                    "field_key": "force_payoff",
                    "old": old,
                    "new": force,
                    "financial_status_id": entry.user_fin_id,
                    "note": f"Soft-pull account {entry.id} ({entry.category}).",
                }
            ],
            request.user.get_username(),
        )
        # Re-saves the file, which also refreshes its cached figures.
        update_financial_status_from_soft_pull(
            user_id, entry.user_fin_id, touched_categories={entry.category}
        )
    return JsonResponse({"success": True, "force_payoff": entry.force_payoff})


@login_required
@require_POST
def save_property_rent(request, user_id):
    """Record a rep-entered rent against one PropertyEntry (EXSTNGIMPL-313).

    No vendor supplies rent. The book's disclosure #4 commits us to rents
    "verified by lease or Form 1007 rent schedule", so it is captured by hand
    here and stays NULL until someone enters it.

    The property is looked up scoped to user_id from the URL. The body carries
    the property id, and nothing stops the two disagreeing unless this checks
    -- without it a rep could write to any client's portfolio through their
    own client's URL.
    """
    from sales_app.models import PropertyEntry
    from sales_app.utils.prefi.properties import InvalidRent, clean_rent

    try:
        body = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "Malformed request."}, status=400)

    try:
        entry = PropertyEntry.objects.get(
            pk=body.get("property_id"), user_id=user_id
        )
    except (PropertyEntry.DoesNotExist, ValueError, TypeError):
        return JsonResponse({"error": "Property not found."}, status=404)

    try:
        rent, source = clean_rent(body.get("monthly_rent"), body.get("rent_source"))
    except InvalidRent as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    entry.monthly_rent = rent
    entry.rent_source = source
    # Cleared rent clears its timestamp too: a capture time with no figure
    # would read as "someone entered this", which is the opposite of true.
    entry.rent_captured_at = timezone.now() if rent is not None else None
    entry.save(
        update_fields=["monthly_rent", "rent_source", "rent_captured_at"]
    )

    return JsonResponse(
        {
            "success": True,
            "property_id": entry.pk,
            "monthly_rent": str(entry.monthly_rent) if entry.monthly_rent else "",
            "rent_source": entry.rent_source,
        }
    )


# --------------------------------------------------------------------------- #
# DSCR dashboard (EXSTNGIMPL-299)
#
# A DSCR borrower is an investor. The portal's standard view models one
# owner-occupied mortgage and one set of consumer debts, which does not
# describe their position at all -- and the debt that decides their
# qualification (business lines of credit, equipment loans, entity-held
# obligations) is debt a consumer credit pull never carries. This page exists
# so a rep can see the portfolio as a portfolio, and TYPE IN the debt we cannot
# pull.
#
# Internal portal only, per Zaur 2026-08-07: "internal portal page first,
# internal_sales_app route user/<id>/dscr_dashboard/ next to soft_pull_view,
# gated on is_dscr_level()". The borrower-facing version is a later phase and
# needs an architecture spike first.
# --------------------------------------------------------------------------- #


def dscr_figures(user_id, context=None):
    """dscr.dashboard_context exactly as the DSCR page computes it.

    The page and the borrower's DSCR endpoint (internal_api/dscr.py,
    EXSTNGIMPL-399) both call this, so the two cannot quote different figures
    for one client. ``context`` is get_user_financial_data's, when the caller
    already has it.
    """
    if context is None:
        context = get_user_financial_data(user_id)
    return dscr.dashboard_context(
        user_id,
        monthly_non_mortgage_payment=_monthly_non_mortgage_payment(context),
        total_non_mortgage_payment=_total_non_mortgage_payment(context),
    )


def _dscr_dashboard_context(request, user_id):
    """Shared context builder for the page and for its re-render after a save.

    One builder so a saved page and a freshly loaded one cannot disagree: the
    save endpoints return re-rendered partials, and any figure computed one way
    on load and another way on save is a bug the rep sees as a number that
    changes when they touch an unrelated field.
    """
    context = get_user_financial_data(user_id)
    # get_user_financial_data does NOT set client_level -- every view sets its
    # own. user_action_buttons.html needs it for the level pill and for the
    # DSCR Dashboard link itself, so omitting it silently loses both.
    financial_status = context.get("financial_status")
    context["client_level"] = (
        financial_status.level if financial_status else None
    )
    # EXSTNGIMPL-330: how old are the figures on this page? Read off the row
    # the profile renders, so the date describes what is on screen.
    context["data_as_of"] = getattr(financial_status, "data_as_of", None)
    context["dscr"] = dscr_figures(user_id, context)
    checks = _other_property_checks_safely(user_id)
    for row in (context["dscr"].get("portfolio") or {}).get("all") or []:
        row["title_crosscheck"] = checks.get(row["id"])
    context["debt_categories"] = SoftPullEntry.Category.choices
    context["business_categories"] = list(SoftPullEntry.BUSINESS_CATEGORIES)
    context["ownership_choices"] = SoftPullEntry.Ownership.choices
    context["rent_sources"] = RENT_SOURCES
    # The header's base-rate box. Posts to user_detail, which sends the rep
    # back here via `next`.
    context.update(_base_rate_box_context(user_id, context["client_level"]))
    # The Data Validation badge beside the loan-type pill (user_action_buttons).
    context["title_check"] = _title_check_safely(context["user"], financial_status)
    return context


def _other_property_checks_safely(user_id):
    """{entry id: PropertyCrossCheck} for the other properties, or {} on failure.

    Read-only, in a savepoint: until migration 0081 is applied the link column
    is missing, and a property table must still render.
    """
    from sales_app.other_property_title import cross_check_other_properties

    try:
        with transaction.atomic():
            return cross_check_other_properties(user_id)
    except Exception:
        logger.exception("other-property title check failed for user_id=%s", user_id)
        return {}


@login_required
@require_POST
def pull_other_property_titles(request, user_id):
    """A rep's "Pull titles": one title per other property of this client.

    Spends at most one PropertyDetail call per property that has none (or one
    past the cooldown), within the live budget (other_property_title.py).
    """
    from sales_app.other_property_title import pull_other_property_titles as pull

    user = get_object_or_404(Users, pk=user_id)
    if remaining_for_live() <= 0:
        messages.error(request, "This month's title-search budget is used up.")
    else:
        records = [r for r in pull(user) if r is not None]
        messages.success(request, f"Titles on file for {len(records)} other propert{'y' if len(records) == 1 else 'ies'}.")
    target = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect("soft_pull_view", user_id=user_id)


@login_required
def dscr_dashboard_view(request, user_id):
    """The DSCR portfolio dashboard, for DSCR clients only."""
    financial_status = FinancialStatus.objects.filter(user_id=user_id).first()
    level = financial_status.level if financial_status else None

    if not is_dscr_level(level):
        # Redirected rather than 404'd. A rep reaching this URL for a non-DSCR
        # client has almost always followed a stale tab or a pasted link, and
        # the soft-pull page is where the same debts live for every other
        # product -- a dead end would just make them go find it by hand.
        messages.info(
            request,
            "That client is not a DSCR client, so they have no DSCR dashboard.",
        )
        return redirect("soft_pull_view", user_id=user_id)

    return render(
        request, "dscr_dashboard.html", _dscr_dashboard_context(request, user_id)
    )


@login_required
@require_POST
def save_dscr_fico(request, user_id):
    """A FICO the rep enters from the DSCR prompt (dashboard or portal panel).

    dscr_pricing prices a missing FICO at 640 and flags it; this is where the
    rep replaces the stand-in. Same validation and write as the soft pull
    summary panel (apply_soft_pull_user_details), and the change is logged to
    client_field_edits with who and when (screen "dscr_fico"), which also
    makes it the rep's entry for fico_sync's precedence.
    """
    ok, message, _field, edits = apply_soft_pull_user_details(
        user_id, {"fico": request.POST.get("fico", "")}
    )
    if ok:
        _record_field_edits(
            user_id, edits, request.user.get_username()[:150], screen="dscr_fico"
        )
        messages.success(request, "FICO saved; the DSCR plan is priced on it.")
    else:
        messages.error(request, message)
    target = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect("dscr_dashboard_view", user_id=user_id)


def _dscr_partials(request, user_id):
    """Re-rendered dashboard fragments, for a save response to swap in."""
    context = _dscr_dashboard_context(request, user_id)
    return {
        "hero_html": render_to_string(
            "partials/dscr_hero.html", context, request=request
        ),
        "projection_html": render_to_string(
            "partials/dscr_projection.html", context, request=request
        ),
        "summary_html": render_to_string(
            "partials/dscr_summary_band.html", context, request=request
        ),
        "portfolio_html": render_to_string(
            "partials/dscr_portfolio_table.html", context, request=request
        ),
        "debts_html": render_to_string(
            "partials/dscr_debt_panels.html", context, request=request
        ),
    }


@login_required
@require_POST
def save_dscr_debts(request, user_id):
    """Add / edit / remove debts from the DSCR dashboard.

    Speaks the soft-pull save contract verbatim -- the same
    new_entries / updated_entries / deleted_entries payload, applied by the
    same _apply_soft_pull_batch -- so it inherits _preserve_absent and the
    2026-07-24 mortgage-wipe safeguard rather than reimplementing them.

    What differs is only the response: re-rendered DSCR partials instead of the
    soft-pull benefits panel.
    """
    try:
        data = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "Malformed request."}, status=400)

    financial_status = FinancialStatus.objects.filter(user_id=user_id).first()
    if not is_dscr_level(financial_status.level if financial_status else None):
        return JsonResponse({"error": "Not a DSCR client."}, status=403)
    user_fin_id = (
        financial_status.financial_status_id if financial_status else None
    )

    new_entries = data.get("new_entries", [])
    updated_entries = data.get("updated_entries", [])
    deleted_entries = data.get("deleted_entries", [])

    if not (new_entries or updated_entries or deleted_entries):
        return JsonResponse({"success": True, "message": "No changes to save."})

    try:
        saved, _created_ids = _apply_soft_pull_batch(
            user_id,
            user_fin_id,
            new_entries=new_entries,
            updated_entries=updated_entries,
            deleted_entries=deleted_entries,
        )
    except InvalidDebtField as exc:
        # The rep has to see WHY a row was refused. A silently dropped debt
        # reads as saved and quietly feeds nothing.
        return JsonResponse({"error": str(exc)}, status=400)
    except Exception as exc:  # noqa: BLE001 - surfaced, not swallowed
        logger.error(f"DSCR debt save failed for user {user_id}: {exc}")
        return JsonResponse({"error": f"Could not save: {exc}"}, status=500)

    payload = {
        "success": True,
        "message": (
            f"Saved {saved} new, updated {len(updated_entries)}, "
            f"removed {len(deleted_entries)}."
        ),
    }
    payload.update(_dscr_partials(request, user_id))
    return JsonResponse(payload)


@login_required
@require_POST
def save_dscr_property(request, user_id):
    """Add / edit / remove one property from the DSCR dashboard.

    The property is always looked up scoped to the user_id in the URL, the way
    save_property_rent is: the body carries a property id and nothing stops the
    two disagreeing unless this checks, and without it a rep could write to any
    client's portfolio through their own client's URL.
    """
    from sales_app.utils.prefi.properties import (
        InvalidRent,
        clean_money,
        clean_rent,
        normalize_address,
    )

    try:
        body = json.loads(request.body or "{}")
    except ValueError:
        return JsonResponse({"error": "Malformed request."}, status=400)

    financial_status = FinancialStatus.objects.filter(user_id=user_id).first()
    if not is_dscr_level(financial_status.level if financial_status else None):
        return JsonResponse({"error": "Not a DSCR client."}, status=403)

    action = (body.get("action") or "update").strip().lower()

    if action == "delete":
        deleted, _ = PropertyEntry.objects.filter(
            pk=body.get("property_id"), user_id=user_id
        ).delete()
        if not deleted:
            return JsonResponse({"error": "Property not found."}, status=404)
        payload = {"success": True, "message": "Property removed."}
        payload.update(_dscr_partials(request, user_id))
        return JsonResponse(payload)

    if action == "create":
        address = (body.get("address") or "").strip()
        if not address:
            return JsonResponse({"error": "Enter the property address."}, status=400)
        normalized = normalize_address(address)
        if PropertyEntry.objects.filter(
            user_id=user_id, address_normalized=normalized
        ).exists():
            # unique_together would raise anyway; this turns a 500 into the
            # sentence that tells the rep the door is already on the list.
            return JsonResponse(
                {"error": "That property is already in the portfolio."}, status=400
            )
        entry = PropertyEntry(
            user_id=user_id,
            address=address,
            address_normalized=normalized,
            # Rep-added, and it stays labelled that way. EXSTNGIMPL-299
            # requires user-entered rows stay "distinguishable from originally
            # pulled/imported values", and a re-pull must not overwrite one.
            source=PropertyEntry.SOURCE_MANUAL,
        )
    else:
        try:
            entry = PropertyEntry.objects.get(
                pk=body.get("property_id"), user_id=user_id
            )
        except (PropertyEntry.DoesNotExist, ValueError, TypeError):
            return JsonResponse({"error": "Property not found."}, status=404)

    try:
        if "monthly_rent" in body or "rent_source" in body:
            rent, rent_source = clean_rent(
                body.get("monthly_rent"), body.get("rent_source")
            )
            entry.monthly_rent = rent
            entry.rent_source = rent_source
            # Cleared rent clears its timestamp too: a capture time with no
            # figure would read as "someone entered this", the opposite of true.
            entry.rent_captured_at = timezone.now() if rent is not None else None

        escrow_fields = {
            "monthly_taxes": "the monthly taxes",
            "monthly_insurance": "the monthly insurance",
            "monthly_hoa": "the monthly HOA dues",
        }
        touched_escrow = False
        for field, label in escrow_fields.items():
            if field in body:
                setattr(entry, field, clean_money(body.get(field), label))
                touched_escrow = True
        if touched_escrow:
            has_any = any(
                getattr(entry, field) is not None for field in escrow_fields
            )
            entry.expenses_captured_at = timezone.now() if has_any else None

        for field, label in (
            ("estimated_value", "the property value"),
            ("estimated_equity", "the equity"),
            ("open_loan_balance", "the loan balance"),
            ("open_loan_payment", "the monthly payment"),
        ):
            if field in body:
                setattr(entry, field, clean_money(body.get(field), label))

        if "is_primary" in body:
            entry.is_primary = bool(body.get("is_primary"))
    except InvalidRent as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    entry.save()

    payload = {
        "success": True,
        "property_id": entry.pk,
        "message": "Property saved.",
    }
    payload.update(_dscr_partials(request, user_id))
    return JsonResponse(payload)


# --------------------------------------------------------------------------- #
# Review queue (EXSTNGIMPL-47)
# --------------------------------------------------------------------------- #

# Reason code -> what a rep should read. The codes are written by
# pipeline/common/review.py in the calculations repo; keep the two in sync.
REVIEW_REASON_LABELS = {
    "missing_purchase_date": "missing purchase date",
    "missing_original_loan_date": "missing original loan date",
    "missing_original_loan_amount": "missing original loan amount",
    "missing_mortgage_balance": "missing mortgage balance",
    "missing_mortgage_payment": "missing mortgage payment",
    "missing_mortgage_rate": "missing mortgage rate",
    "missing_home_market_value": "missing home market value",
    "invalid_mortgage_rate": "negative mortgage rate (vendor sentinel)",
    "invalid_home_market_value": "negative home market value (vendor sentinel)",
    "imputed_original_loan_date": "origination date was imputed, not measured",
    "imputed_mortgage_rate": "mortgage rate was imputed, not measured",
    "name_mismatch": "borrower is not on the deed",
}


def review_reason_codes(raw):
    """The reason codes in a stored cell, in order, blanks dropped."""
    return [code.strip() for code in (raw or "").split(",") if code.strip()]


def review_reason_labels(raw):
    """Readable labels for a stored reason cell.

    An unrecognised code is shown as itself rather than dropped. The pipeline
    can add a reason before this map catches up, and silently hiding it would
    leave a client on the queue with no visible cause.
    """
    return [REVIEW_REASON_LABELS.get(code, code) for code in review_reason_codes(raw)]


def _dashboard_served_rows():
    """One financial_status row per client -- the one the dashboard reads.

    The customer dashboard serves the LOWEST financial_status_id per client
    (``getgoodloanaiuser/index.py`` orders by ``fs.financial_status_id ASC``),
    so the queue has to judge that same row. Picking the newest instead would
    clear a client off this list while they are still locked out: the queue
    describes what the client experiences, not what our best row says.

    This is deliberately NOT the ``latest_financial_status`` rule used for the
    rep-facing profile. The two answer different questions.
    """
    return (
        FinancialStatus.objects.order_by("user_id", "financial_status_id")
        .distinct("user_id")
        .values_list("financial_status_id", flat=True)
    )


@login_required
def review_queue_view(request):
    """Clients the customer dashboard refuses, and why.

    Read-only. The flags belong to the calculations pipeline; nothing here
    writes them.
    """
    flagged = (
        FinancialStatus.objects.filter(
            financial_status_id__in=_dashboard_served_rows(),
            needs_review=True,
        )
        .select_related("user")
        .order_by("user_id")
    )

    wanted = (request.GET.get("reason") or "").strip()
    if wanted:
        flagged = flagged.filter(review_reasons__contains=wanted)

    rows = [
        {"status": status, "labels": review_reason_labels(status.review_reasons)}
        for status in flagged
    ]

    paginator = Paginator(rows, 50)
    page = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "review_queue.html",
        {
            "page": page,
            "total": len(rows),
            "reason": wanted,
            "reason_choices": sorted(REVIEW_REASON_LABELS.items()),
        },
    )


@login_required
@require_POST
def datamoon_enrich(request, user_id):
    """Look one client up in DataMoon's Enrichment API, on demand.

    Triggered by a button on the client detail page. One client, one vendor
    call, and every call writes one DataMoonEnrichment snapshot -- misses
    included, because a miss we did not record is a miss we pay to rediscover.
    Those rows sit beside the client's own figures and never enter the
    calculations pipeline.

    The identity guard is the reason this is a view and not a template filter.
    DataMoon matches a HOUSEHOLD, not a person: on 2026-09-28 the phone on
    Victoria Lawson's file returned *Ronald* Lawson, same street and zip. One
    of five real matches. Showing that on her page would put a different
    person's credit, income and veteran status under her name.
    """
    try:
        client_row = Users.objects.get(user_id=user_id)
    except (Users.DoesNotExist, ValueError, TypeError):
        return JsonResponse({"error": "Client not found."}, status=404)

    phone = (client_row.phone_number or "").strip()
    if not phone:
        # A lookup with no phone could only miss, and the vendor has not told
        # us whether a miss is billed. Do not spend on a certain failure.
        return JsonResponse(
            {"error": "This client has no phone number on file."}, status=400
        )

    try:
        payload = datamoon_client.get_data_by_phone(phone, user_id=user_id)
    except DataMoonQuotaError:
        # 429, not an empty result: a rep who reads "no data found" when we
        # never actually called would draw a false conclusion about the client.
        return JsonResponse(
            {
                "error": "The daily DataMoon lookup limit is spent. "
                "This is our own cap, not the vendor's."
            },
            status=429,
        )
    except DataMoonError:
        logger.exception("DataMoon lookup failed for user %s", user_id)
        return JsonResponse({"error": "DataMoon could not be reached."}, status=502)

    outcome, identity, vendor_first_name = datamoon_mapping.classify(
        payload, client_row.first_name
    )
    fields = datamoon_mapping.enrichment_fields(identity) if identity else {}
    dnc = datamoon_mapping.dnc_numbers(identity) if identity else []

    # One row per vendor call, misses included. A miss is information: without
    # it we would pay again to rediscover the same nothing.
    #
    # Guarded for the same reason datamoon.client._record() is: by the time we
    # get here the vendor has already answered and already been billed, and
    # the answer is sitting in `fields` a line above. A dropped connection or
    # a value jsonb refuses must not turn a paid, successful lookup into a 500
    # -- the page's fetch handler reads a 500 body as a failure and prints
    # "Lookup failed", so the rep would lose the answer AND the money.
    #
    # The trade is real and worth naming: a lost row means this lookup will
    # not be on the page when the client is next opened, so a rep may click
    # again and we may pay a second time. That is still strictly cheaper than
    # throwing away an answer already bought.
    try:
        DataMoonEnrichment.objects.create(
            user_id=user_id,
            looked_up_by=request.user.username,
            outcome=outcome,
            fields=fields,
            dnc=dnc,
            matched_first_name=vendor_first_name,
        )
    except Exception:
        logger.exception(
            "Could not store DataMoon snapshot for user %s; the lookup itself "
            "succeeded and is being returned",
            user_id,
        )

    if outcome != datamoon_mapping.MATCHED:
        # Deliberately does not say "we found someone else at this address" --
        # that is a disclosure about a third party the rep has no business
        # with. The stored row keeps the distinction; the response does not.
        return JsonResponse({"matched": False})

    return JsonResponse(
        {
            "matched": True,
            "fields": fields,
            # Labels and Yes/No come from the server: templates/ is policed for
            # hardcoded program words and "Veteran in household" is one.
            "rows": datamoon_mapping.display_rows(fields),
            "dnc": dnc,
        }
    )


# --------------------------------------------------------------------------
# Saved views -- EXSTNGIMPL-321 PR3
#
# Two verbs only, so this never becomes a permissions system: the owner SHARES
# a view into the library, each viewer PINS it onto their own chip row. There is
# no apply endpoint -- a view stores the drawer's querystring, so applying it is
# a link to `?<query>`.
# --------------------------------------------------------------------------
SAVED_VIEW_COUNT_CACHE_SECONDS = 300


def _saved_views_for(username):
    """My own views, plus anything anyone shared."""
    from .models import ClientSavedView

    return ClientSavedView.objects.filter(
        Q(owner_username=username) | Q(shared=True)
    ).prefetch_related("pins")


def _saved_view_count(view, request):
    """How many clients this view's question currently returns.

    Salvador's 2026-09-30 ruling: row counts on ALL views for now. That
    supersedes the ticket's "a shared chip shows no count because the number
    differs per viewer" -- which is still true, and is why this is computed per
    request rather than stored on the view.

    Cached briefly because this is a COUNT over the filtered queryset and the
    chip row renders one per view on every page load. Ten pinned views would
    otherwise be ten extra counts over 225,000 rows each time the list is
    opened.
    """
    from django.core.cache import cache

    from .client_filters import apply_client_filters
    from .utils.dedupe import live_users

    username = (
        request.user.get_username()
        if getattr(request, "user", None) and request.user.is_authenticated
        else ""
    )
    key = f"saved_view_count_{view.pk}_{hash(view.query)}_{username}"
    cached = cache.get(key)
    if cached is not None:
        return cached

    try:
        params = QueryDict(view.query or "")
        queryset, _active = apply_client_filters(
            live_users(), params, username=username or None
        )
        count = queryset.count()
    except Exception:
        logger.warning("could not count saved view %s", view.pk, exc_info=True)
        return None

    cache.set(key, count, SAVED_VIEW_COUNT_CACHE_SECONDS)
    return count


def _saved_views_context(request):
    """The pinned chip row and the library, for the Clients list."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {"saved_views_pinned": [], "saved_views_library": []}

    username = request.user.get_username()
    pinned, library = [], []
    for view in _saved_views_for(username).order_by("name"):
        entry = {
            "view": view,
            "is_owner": view.owner_username == username,
            "count": _saved_view_count(view, request),
        }
        if view.pins.filter(username=username).exists():
            pinned.append(entry)
        else:
            library.append(entry)
    return {"saved_views_pinned": pinned, "saved_views_library": library}


def _back_to_list(request):
    """Return to wherever the rep was, so a pin does not lose their filters."""
    referer = request.META.get("HTTP_REFERER")
    if referer:
        return redirect(referer)
    return redirect("user_list")


@login_required
@require_POST
def save_client_view(request):
    """Create or update one of my own saved views.

    Re-saving a name I already own UPDATES it rather than erroring: a rep
    adjusting a view and saving it under the same name means "replace", and a
    unique-constraint error would read as a bug.
    """
    from .models import ClientSavedView, ClientSavedViewPin

    name = (request.POST.get("name") or "").strip()
    if not name:
        messages.error(request, "Name the view before saving it.")
        return _back_to_list(request)

    username = request.user.get_username()
    view, _created = ClientSavedView.objects.update_or_create(
        owner_username=username,
        name=name,
        defaults={
            "query": request.POST.get("query") or "",
            "shared": bool(request.POST.get("shared")),
        },
    )
    # Pin it for the author, or saving a view you just composed appears to do
    # nothing at all.
    ClientSavedViewPin.objects.get_or_create(view=view, username=username)
    messages.success(request, f'Saved the view "{view.name}".')
    return _back_to_list(request)


@login_required
@require_POST
def share_client_view(request, view_id):
    """Publish a view into the library, or withdraw it. Owner only."""
    from .models import ClientSavedView

    username = request.user.get_username()
    view = get_object_or_404(ClientSavedView, pk=view_id)
    if view.owner_username != username:
        messages.error(request, "Only the person who made a view can share it.")
        return _back_to_list(request)

    view.shared = bool(request.POST.get("shared"))
    view.save(update_fields=["shared", "updated_at"])
    return _back_to_list(request)


@login_required
@require_POST
def pin_client_view(request, view_id):
    """Put a view on MY chip row. Anything I can see, I can pin."""
    from .models import ClientSavedView, ClientSavedViewPin

    username = request.user.get_username()
    view = get_object_or_404(ClientSavedView, pk=view_id)
    if not view.visible_to(username):
        messages.error(request, "That view is not shared with you.")
        return _back_to_list(request)

    ClientSavedViewPin.objects.get_or_create(view=view, username=username)
    return _back_to_list(request)


@login_required
@require_POST
def unpin_client_view(request, view_id):
    """Take a view off MY chip row.

    This is what "remove it from your own views" means for a non-owner: it must
    not destroy someone else's work. Deleting is a separate, owner-only verb.
    """
    from .models import ClientSavedView, ClientSavedViewPin

    username = request.user.get_username()
    view = get_object_or_404(ClientSavedView, pk=view_id)
    ClientSavedViewPin.objects.filter(view=view, username=username).delete()
    return _back_to_list(request)


@login_required
@require_POST
def delete_client_view(request, view_id):
    """Destroy a view. Owner only -- everyone else unpins instead."""
    from .models import ClientSavedView

    username = request.user.get_username()
    view = get_object_or_404(ClientSavedView, pk=view_id)
    if view.owner_username != username:
        messages.error(request, "Only the person who made a view can delete it.")
        return _back_to_list(request)

    name = view.name
    view.delete()
    messages.success(request, f'Deleted the view "{name}".')
    return _back_to_list(request)


# ---------------------------------------------------------------------------
# EXSTNGIMPL-265 item 3 -- the DNC blacklist screen.
#
# The list shipped 2026-09-21 with no screen at all: a rep could put someone on
# it via the delete dialog, and nothing could take them off without a developer
# running raw SQL. Salvador asked for the way off (comment 17405) and settled
# the shape in 17421: admins only, reason required, logged.
#
# Removal is the dangerous direction -- it reopens a TCPA-protected person to
# calling -- so these views favour the audit over the convenience.
# ---------------------------------------------------------------------------


def _dnc_search_q(term):
    """Build the one-box search filter for the DNC screen.

    Name: tokenize on whitespace and AND the tokens, each checked against
    first_name OR last_name. This is what makes "Joshua Barrington" and
    "Barrington Joshua" both match the Barrington row while "Joshua Rodier"
    matches nobody -- ORing the tokens instead would match any row holding
    either name, which is not a search, it is almost everyone.

    Email: the whole term, untokenized -- an email is one token with no
    spaces to split on.

    Phone: the box can echo back E.164, e.g. "+14075927660" or
    "+1 (614) 306-2213", because phone_raw in production is copied straight
    from user.phone_number. Strip to digits and drop a leading "1" off an
    11-digit run, same rule as dnc.normalize_phone -- but normalize_phone
    itself is still not called: it returns None for anything that is not
    exactly ten digits, so a partial like "614" would silently become a
    no-op search instead of a prefix match.

    Not every run of digits is a phone search, though -- an email like
    "john2@example.com" contains a "2". This used to be guarded with a
    digit-ratio check (digits must be >= 70% of the term's characters), the
    same approach search_users() uses at views.py ~line 349. That ratio
    compares post-strip digits against the WHOLE term, separators included,
    so "+1 614 306 2213" and "+1 (614) 306-2213" -- real values this screen
    itself displays and must accept pasted back -- sank below 70% and were
    silently treated as not-a-phone-search. A phone number never contains a
    letter, and an email or name always does, which makes "does the term
    contain a letter" a cleaner and strictly better signal than counting
    digits against punctuation. The minimum digit count of 3 still applies
    on top of it: test_a_partial_phone_still_matches (a pre-existing test on
    this screen) pins "614", a 3-digit area-code fragment, as a valid
    partial phone search, and 3 digits is too short to trust without also
    knowing the term holds no letters.
    """
    # dnc_list_view only calls this with a non-empty, already-stripped term,
    # so term.split() always yields at least one token.
    name_match = None
    for tok in term.split():
        tok_match = Q(first_name__icontains=tok) | Q(last_name__icontains=tok)
        name_match = tok_match if name_match is None else (name_match & tok_match)

    matches = name_match | Q(email__icontains=term)

    digits = re.sub(r"\D", "", term)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) >= 3 and not re.search(r"[A-Za-z]", term):
        matches |= Q(phone_normalized__contains=digits)

    return matches


@login_required
@permission_required("auth_app.can_manage_base_rates", raise_exception=True)
def base_rates_view(request):
    """Every product's base rate, editable. Reprices every client of a product.

    This is what the client page's rate box used to do from inside one file,
    with a warning a rep could click past. That box now reprices only its own
    client; changing a product's rate takes this permission.

    Lists every product in BaseRate.LEVEL_CHOICES, including ones with no row
    -- their clients' quotes are unavailable ("No base rate for product X")
    until a rate is set (they used to price at DEFAULT_BASE_RATE, as heloc did
    until 0053), and saving here creates the row. Clients with their own rate
    are unaffected by a change here, and the page says how many there are.

    The conforming loan limits (sales_app/loan_limits.py) are edited here too.
    """
    rows = {r.client_type: r for r in BaseRate.objects.all()}
    bound = None
    limit_form = None

    if request.method == "POST" and "effective" in request.POST:
        limit_form = _save_loan_limit(request)
        if limit_form is None:
            return redirect("base_rates")
    elif request.method == "POST":
        client_type = request.POST.get("client_type")
        if client_type not in dict(BaseRate.LEVEL_CHOICES):
            messages.error(request, "Unknown product.")
            return redirect("base_rates")
        instance = rows.get(client_type) or BaseRate(client_type=client_type)
        old = instance.base_rate
        bound = ChangeBaseRateForm(request.POST, instance=instance)
        if bound.is_valid():
            saved = bound.save()
            logger.info(
                "Base rate for %s changed from %s to %s by %s",
                client_type, old, saved.base_rate, request.user.get_username(),
            )
            messages.success(
                request,
                f"{saved.get_client_type_display()} base rate set to "
                f"{format(bound.cleaned_data['base_rate_percentage'].normalize(), 'f')}%.",
            )
            return redirect("base_rates")
        messages.error(request, "Please correct the errors below.")

    products = []
    for client_type, label in BaseRate.LEVEL_CHOICES:
        row = rows.get(client_type)
        if bound is not None and bound.instance.client_type == client_type:
            form = bound
        else:
            form = ChangeBaseRateForm(instance=row) if row else ChangeBaseRateForm()
        products.append({
            "client_type": client_type,
            "label": label,
            "rate_percentage": row.base_rate * 100 if row else None,
            "form": form,
        })

    missing = loan_limits.missing_row()
    if limit_form is None:
        newest = max(loan_limits.limit_rows())[0]
        limit_form = ConformingLoanLimitForm(
            initial={"effective": missing or newest.replace(year=newest.year + 1)}
        )
    return render(
        request,
        "base_rates.html",
        {
            "products": products,
            "file_rate_count": ClientBaseRateOverride.objects.count(),
            "loan_limits": [
                {
                    "effective": effective,
                    "year": effective.year + 1,
                    "baseline": baseline,
                    "high_baseline": high_baseline,
                }
                for effective, baseline, high_baseline in sorted(
                    loan_limits.limit_rows(), reverse=True
                )
            ],
            "limit_missing": missing,
            "limit_missing_for": missing and missing.year + 1,
            "limit_form": limit_form,
        },
    )


def _save_loan_limit(request):
    """Save or delete a conforming_loan_limits row from the Base Rates page.

    Returns None when done, or the bound form to show again with its errors.
    This process prices with the change at once, other workers within
    PRICING_VERSION_MAX_AGE_SECONDS. The cached Saving column is not
    recomputed, as at the October 1 switch: `precompute_savings` does that.
    """
    try:
        effective = parse_date(request.POST.get("effective") or "")
    except ValueError:  # well formed but not a date, e.g. 2026-02-30
        effective = None
    if request.POST.get("delete"):
        deleted, _ = ConformingLoanLimit.objects.filter(effective=effective).delete()
        if deleted:
            forget_pricing_version()
            logger.info(
                "Conforming loan limit effective %s deleted by %s",
                effective, request.user.get_username(),
            )
            messages.success(request, f"Loan limits effective {effective} deleted.")
        return None
    instance = ConformingLoanLimit.objects.filter(effective=effective).first()
    form = ConformingLoanLimitForm(request.POST, instance=instance)
    if not form.is_valid():
        messages.error(request, "Please correct the loan limit errors below.")
        return form
    saved = form.save()
    forget_pricing_version()
    logger.info(
        "Conforming loan limit effective %s set to %s / %s by %s",
        saved.effective, saved.baseline, saved.high_baseline,
        request.user.get_username(),
    )
    messages.success(
        request,
        f"Loan limits effective {saved.effective}: ${saved.baseline:,} "
        f"(${saved.high_baseline:,} in AK, HI, GU and VI).",
    )
    return None


@login_required
@permission_required("auth_app.can_manage_dnc", raise_exception=True)
def dnc_list_view(request):
    """The blacklist, split into active and removed, with one search box.

    The search covers BOTH sections. An admin typing a name wants to know
    whether that person is suppressed, and "removed last Tuesday by Salvador"
    is the answer half the time -- hiding removed rows from the search would
    make the audit trail unsearchable.

    No pagination: the table holds two rows. If the GHL sync (item 1) ever
    feeds it at volume, paging is an obvious follow-up.
    """
    term = (request.GET.get("q") or "").strip()
    rows = DncBlacklist.objects.all()

    if term:
        rows = rows.filter(_dnc_search_q(term))

    rows = list(rows.order_by("-added_at", "-id"))
    removed_rows = [r for r in rows if r.removed_at is not None]
    # The removed table's own date column is removed_at, not added_at, so it
    # needs its own sort -- otherwise a row removed today can sort below one
    # removed last week just because it was added earlier, and the audit list
    # ends up in an order its own dates contradict.
    removed_rows.sort(key=lambda r: r.removed_at, reverse=True)
    return render(
        request,
        "dnc_list.html",
        {
            "active_rows": [r for r in rows if r.removed_at is None],
            "removed_rows": removed_rows,
            "search_term": term,
        },
    )


@login_required
@permission_required("auth_app.can_manage_dnc", raise_exception=True)
@require_http_methods(["POST"])
def dnc_remove(request, row_id):
    """Take one person off the list, with a reason that is kept.

    get_object_or_404 runs BEFORE the helper on purpose. The helper's
    conditional update returns 0 both for "no such row" and for "already
    removed", so resolving the row first is what lets those two produce
    different answers -- a 404 and a message respectively.
    """
    from sales_app.dnc import remove_from_blacklist

    row = get_object_or_404(DncBlacklist, id=row_id)

    reason = (request.POST.get("reason") or "").strip()
    if not reason:
        # Server-side, because the HTML `required` attribute is a convenience
        # for the admin and not a guard. Removing somebody with no recorded
        # reason defeats the only thing this screen exists to produce.
        messages.error(
            request, "A reason is required to take someone off the Do Not Call list."
        )
        return redirect("dnc_list")

    who = f"{row.first_name} {row.last_name}".strip() or row.phone_raw or "That person"

    if remove_from_blacklist(
        row_id, removed_by=request.user.get_username(), removal_reason=reason
    ):
        messages.success(
            request,
            f"{who} was taken off the Do Not Call list. Future data batches can "
            "import them again.",
        )
    else:
        messages.info(request, f"{who} was already off the list.")

    return redirect("dnc_list")


@login_required
@permission_required("auth_app.can_manage_dnc", raise_exception=True)
@require_http_methods(["POST"])
def dnc_restore(request, row_id):
    """Put somebody back on the list after a mistaken removal.

    No reason required -- see restore_to_blacklist for why that asymmetry is
    deliberate.
    """
    from sales_app.dnc import restore_to_blacklist

    row = get_object_or_404(DncBlacklist, id=row_id)
    who = f"{row.first_name} {row.last_name}".strip() or row.phone_raw or "That person"

    if restore_to_blacklist(row_id, restored_by=request.user.get_username()):
        messages.success(
            request,
            f"{who} is back on the Do Not Call list. Future data batches will "
            "exclude them again.",
        )
    else:
        messages.info(request, f"{who} was already on the list.")

    return redirect("dnc_list")


@csrf_exempt
@require_http_methods(["POST"])
def ghl_dnd_webhook(request):
    """Take a GHL DND tag and suppress that person here. EXSTNGIMPL-265 item 1.

    One direction only, GHL into us: Salvador settled that in comment 17421. If
    we later take somebody off our list, the DND tag stays on in GHL.

    Two effects, both deliberate:

      * the person goes on `dnc_blacklist`, which keeps them out of every
        future purchased batch via the pipeline's step03_5 filter
      * if they are also a client here, `do_not_call` is set, which marks them
        loudly for reps. A FLAG, never a delete -- see the field comment.

    The status codes are chosen for GHL's retry behaviour, not for tidiness:
    200 on an event that will never qualify so GHL stops asking, 500 on a write
    failure so that it DOES ask again. A dropped DND is a compliance miss.

    Every outcome logs one line, refusals included: an unauthenticated endpoint
    that can suppress client records has to leave a trail of what it turned
    away as well as what it did.
    """
    from sales_app.dnc import (
        add_contact_to_blacklist,
        find_client_for_contact,
        normalize_email,
        normalize_phone,
    )
    from sales_app.ghl import parse_dnd_webhook

    expected = (getattr(settings, "GHL_DND_WEBHOOK_SECRET", "") or "").strip()
    if not expected:
        # Fail closed. A forgotten env var must not turn this into an open
        # endpoint anybody can use to suppress clients.
        logger.error(
            "GHL DND webhook called but GHL_DND_WEBHOOK_SECRET is not set -- "
            "refusing every request until it is configured."
        )
        return JsonResponse({"error": "webhook not configured"}, status=503)

    presented = request.headers.get("X-GoodLoan-Webhook-Secret", "")
    if not hmac.compare_digest(presented, expected):
        logger.warning(
            "GHL DND webhook refused: %s secret from %s",
            "wrong" if presented else "missing",
            request.META.get("REMOTE_ADDR", "unknown"),
        )
        return JsonResponse({"error": "unauthorized"}, status=401)

    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        logger.warning("GHL DND webhook got a body that is not JSON.")
        return JsonResponse({"error": "body must be JSON"}, status=400)

    contact = parse_dnd_webhook(body, dnd_tags=settings.GHL_DND_TAGS)
    if contact is None:
        # Normal: GHL calls us for tag changes we do not care about.
        logger.info("GHL DND webhook: no DND tag in payload, ignoring.")
        return JsonResponse({"status": "ignored", "reason": "no DND tag"})

    row, created = add_contact_to_blacklist(
        first_name=contact.first_name,
        last_name=contact.last_name,
        phone=contact.phone,
        email=contact.email,
        address=contact.address,
        city=contact.city,
        state=contact.state,
        zip_code=contact.postal_code,
        reason=DncBlacklist.Reason.GHL_TAG,
        added_by="ghl-webhook",
        notes=f"GHL contact {contact.contact_id}".strip(),
    )

    if row is None:
        # A name with no phone, email or zip. Not safe to match on, and the
        # table's own CHECK constraint refuses such a row anyway.
        logger.warning(
            "GHL DND webhook: contact %s has no usable key (no phone, email "
            "or zip), nothing written.",
            contact.contact_id or "(no id)",
        )
        return JsonResponse({"status": "ignored", "reason": "no usable key"})

    client = find_client_for_contact(
        phone=normalize_phone(contact.phone),
        email=normalize_email(contact.email),
        first_name=contact.first_name,
        last_name=contact.last_name,
        zip_code=contact.postal_code,
    )
    if client is not None and not client.do_not_call:
        client.do_not_call = True
        client.save(update_fields=["do_not_call"])

    logger.info(
        "GHL DND webhook: blacklist row %s (%s), client %s, location %s.",
        row.id,
        "created" if created else "updated",
        client.user_id if client is not None else "none matched",
        contact.location_id or "unknown",
    )
    return JsonResponse(
        {
            "status": "ok",
            "blacklist_id": row.id,
            "created": created,
            "client_flagged": client.user_id if client is not None else None,
        }
    )
