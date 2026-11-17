"""A missing birth date, filled from the age on Personal Records.

Data Validation runs this when the client page opens and the file has no
birth date. Personal Records (the enrichment lookup behind the client's
Personal Records tab, views.fetch_enriched_data_api) reports an age, not a
date, so the birth date is set to the current month of the year that makes
the client exactly that age today: age 57 in October 2026 is 10/1969, stored
as "196910" (the YYYYMM form summary_panel and the Edit page write).

Pure: nothing here calls the API or touches the database.
"""

import datetime

# Ages outside this range are a bad record, not a client.
MIN_AGE = 18
MAX_AGE = 110


def age_from_person(person, first_name, last_name):
    """The age Personal Records reports for this client, or None.

    None when the lookup returned someone else (a parent or child with the
    same surname at the same address), or no usable age.
    """
    from sales_app.property_sold import person_is_named_in

    if not isinstance(person, dict):
        return None
    name = person.get("name") or {}
    full_name = " ".join(
        str(name.get(part) or "").strip()
        for part in ("firstName", "middleName", "lastName")
    ).strip()
    if not person_is_named_in(first_name, last_name, full_name):
        return None
    try:
        age = int(str(person.get("age") or "").strip())
    except ValueError:
        return None
    return age if MIN_AGE <= age <= MAX_AGE else None


def birth_date_for_age(age, today=None):
    """YYYYMM: this month, in the year that makes the client `age` today."""
    today = today or datetime.date.today()
    return f"{today.year - age}{today.month:02d}"


def display(stored):
    """'196910' -> '10/1969', the form a rep reads and types."""
    return f"{stored[4:6]}/{stored[:4]}"
