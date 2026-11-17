"""Logging filters referenced from settings.LOGGING."""

import logging


class OneLineWarning(logging.Filter):
    """Rewrite a record as a single-line WARNING: same message, no traceback.

    Used on django.security.DisallowedHost (see settings.LOGGING). Django logs
    every rejected Host header at ERROR with a full traceback; the refusal is
    worth one line, not a crash report.
    """

    def filter(self, record):
        record.levelno = logging.WARNING
        record.levelname = "WARNING"
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True
