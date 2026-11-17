from django_otp import devices_for_user
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.deprecation import MiddlewareMixin
from django.http import HttpResponse


class HealthCheckMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == "/health/":
            return HttpResponse("ok")
        return self.get_response(request)


def is_2fa_setup_path(request_path):
    return (
        request_path.startswith(reverse("two_factor:setup"))
        or request_path.startswith("/account/two_factor")
        or request_path.startswith("/account/login")
        or request_path.startswith(reverse("two_factor:login"))
    )


class Enforce2FAMiddleware(MiddlewareMixin):
    def process_request(self, request):
        user = request.user
        if user.is_authenticated:
            # devices_for_user() returns a generator of OTP devices for this user
            devices = list(devices_for_user(user))
            if not devices and not is_2fa_setup_path(request.path):
                # Means no OTP device is set up
                return redirect(reverse("two_factor:setup"))
        return None


class IrrrlNotOfferedMiddleware:
    """Turn IrrrlNotOffered into a page that says why (ISA-07).

    Raised by the document builders when an IRRRL client's quote fails VA's
    net tangible benefit test (38 U.S.C. 3709). A 409, not a 500: nothing is
    broken, the IRRRL simply is not an offer VA would guarantee, and the page
    names the test that fails with its figures -- the same notice the rep sees
    on the client's profile.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        from sales_app.services import IrrrlNotOffered

        if not isinstance(exception, IrrrlNotOffered):
            return None
        return render(
            request,
            "irrrl_not_offered.html",
            {"irrrl_ntb": exception.ntb, "user_id": exception.user_id},
            status=409,
        )


class QuoteUnavailableMiddleware:
    """Turn QuoteUnavailable into a page that lists what to fix (CALC-09).

    Raised by the documents, emails and the customer PDF when a client is
    missing an input that surface needs (sales_app/input_requirements.py:
    InputsMissing carries the list; a bare QuoteUnavailable carries the quote
    inputs only). A 409, not a 500: nothing is broken, the client file is
    incomplete. The page lists the same blockers as Data Validation on the
    client page, each with its fix, and links there.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        from sales_app.input_requirements import SURFACES, InputsMissing, Item
        from sales_app.services import QuoteUnavailable

        if not isinstance(exception, QuoteUnavailable):
            return None
        if isinstance(exception, InputsMissing):
            items = exception.items
            surface = SURFACES.get(exception.surface, "This document")
        else:
            items = [
                Item(reason, reason, "missing", "Needed to price the GoodLoan quote.")
                for reason in exception.reasons
            ]
            surface = "This document"
        return render(
            request,
            "inputs_missing.html",
            {"items": items, "surface": surface, "user_id": exception.user_id},
            status=409,
        )
