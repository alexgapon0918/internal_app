"""
Signals function to capture login and logout events,
Works when DEBUG is False, a.k.a. in production.
to clean:
    python manage.py cleanup_useraccesslogs --days 21

"""
import logging

from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.dispatch import receiver

from .models import UserAccessLog
from sales_app.settings import DEBUG

user_access_logger = logging.getLogger("user_access")


def get_client_ip(request):
    """
    Retrieves the client's IP address from the request.
    """
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        ip = x_forwarded_for.split(",")[0]
    else:
        ip = request.META.get("REMOTE_ADDR")
    return ip


@receiver(user_logged_in)
def log_user_login(sender, request, user, **kwargs):
    if not DEBUG:  # Debug is false in production. Don't want to log while developing
        ip = get_client_ip(request)
        user_agent = request.META.get("HTTP_USER_AGENT", "Unknown")
        UserAccessLog.objects.create(
            event="LOGIN",
            user=user,
            path=request.path,
            ip_address=ip,
            user_agent=user_agent,
        )
        user_access_logger.info(
            f"LOGIN | User ID: {user.id}, Username: {user.username}, IP: {ip}, User-Agent: {user_agent}"
        )


@receiver(user_logged_out)
def log_user_logout(sender, request, user, **kwargs):
    if user is None:
        # Django fires user_logged_out even when nobody was logged in --
        # /logout/ pressed twice, a stale bookmark, an expired session -- and
        # passes user=None. UserAccessLog.user is a non-nullable FK, so
        # writing anyway raised IntegrityError and 500'd the request.
        #
        # Returning beats making the column nullable: a row with no user means
        # "somebody logged out, we don't know who", which is noise in a
        # security audit log, and a real logout always has a user. There is
        # genuinely nothing to record here.
        return
    if not DEBUG:  # Debug is false in production. Don't want to log while developing
        ip = get_client_ip(request)
        user_agent = request.META.get("HTTP_USER_AGENT", "Unknown")
        UserAccessLog.objects.create(
            event="LOGOUT",
            user=user,
            path=request.path,
            ip_address=ip,
            user_agent=user_agent,
        )
        user_access_logger.info(
            f"LOGOUT | User ID: {user.id}, Username: {user.username}, IP: {ip}, User-Agent: {user_agent}"
        )
