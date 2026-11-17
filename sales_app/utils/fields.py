"""Custom model field: ZIP as varchar, never numeric (EXSTNGIMPL-323)."""

from django.core.exceptions import ValidationError
from django.db import models

from sales_app.utils.zip_code import InvalidZipCode, parse_zip_for_storage, zip_digits


class ZipCodeField(models.CharField):
    """CharField that always materializes ZIP as a digit string.

    Some prod rows have been observed as ints (pipeline / spreadsheet
    coercion). Coerce on read so callers can ``.strip()`` safely. Writes go
    through ``parse_zip_for_storage``: truncated 1–4 digit values are
    rejected (not blind-padded). Display padding and ZCTA×state repair live
    elsewhere (``format_zip_code``, ``backfill_truncated_zip_codes``).
    """

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("max_length", 5)
        super().__init__(*args, **kwargs)

    def from_db_value(self, value, expression, connection):
        if value is None:
            return None
        digits = zip_digits(value)
        return digits or None

    def to_python(self, value):
        if value is None or value == "":
            return None
        digits = zip_digits(value)
        return digits or None

    def validate(self, value, model_instance):
        super().validate(value, model_instance)
        if value is None or value == "":
            return
        try:
            parse_zip_for_storage(value)
        except InvalidZipCode as exc:
            raise ValidationError(str(exc), code="invalid_zip") from exc

    def get_prep_value(self, value):
        """Normalize to digits. Deliberately does NOT reject truncated values.

        Lookups route their right-hand side through here as well as writes, and
        ``zip_dedup_keys`` asks for the 1–4 digit legacy alias of a leading-zero
        ZIP **on purpose** — ``users.zip_code`` is an integer column in prod, so
        08234 is stored as 8234 on 8,396 rows and the alias is the only way to
        find them. Raising here made ``_check_name_address_zip_duplicates``
        throw on its own query, so every Northeast / PR client's edit failed to
        save with "ZIP code must be exactly 5 digits" no matter what the rep
        typed. The write boundary below is what ingest cannot bypass.
        """
        if value is None or value == "":
            return None
        digits = zip_digits(value)
        if not digits:
            return None
        # ZIP+4 still narrows to the 5-digit key it would be stored as; only the
        # short end is tolerated, because only the short end exists in the data.
        return digits[:5] if len(digits) > 5 else digits

    def get_db_prep_save(self, value, connection):
        # The real write boundary: .save(), .update() and bulk_create() all land
        # here, so truncated / float-dump ZIPs still cannot be stored.
        if value is None or value == "":
            return None
        return super().get_db_prep_save(parse_zip_for_storage(value), connection)
