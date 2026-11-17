"""Render the real timeline page for named clients, from stored payloads.

Read-only against prod: reads property_records + financial_status and runs
the same pure functions the view runs, then writes the page to the repo root
so that the template's RELATIVE `static/...` urls resolve. Serve the repo
root over http and point a browser at `client_<id>.html`; that is what
check_rendered.py does.

Serving matters. The page's geometry assumes Object Sans, and Object Sans
arrives from static/fonts. A render opened without the stylesheet resolving
is a render measured in a fallback font, which is the exact mistake that put
overlapping labels into production: the width table had been measured
against Segoe UI while the page shipped in Object Sans.

    python scripts/property_timeline/render_real.py 203954 13 371759
    python -m http.server 8777          # from the repo root
    python scripts/property_timeline/check_rendered.py

With no ids it renders a spread chosen to exercise the crowded cases.
"""
import datetime
import os
import sys
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))
sys.path.insert(0, ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sales_app.settings")

import django  # noqa: E402

django.setup()

import psycopg  # noqa: E402
from django.template.loader import render_to_string  # noqa: E402

from sales_app.property_timeline import (  # noqa: E402
    build_facts, build_layout, build_stats, build_timeline, reconcile,
)
from sales_app.views import BUREAU_FIELDS  # noqa: E402

DEFAULT_IDS = [203954, 13, 371759, 133660, 360793]


def _connection():
    env = {}
    with open(os.path.join(ROOT, ".env"), encoding="utf-8") as fh:
        for line in fh:
            if "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    conn = psycopg.connect(
        host=env["DB_HOST"], port=env["DB_PORT"], dbname=env["DB_NAME"],
        user=env["DB_USER"], password=env["DB_PASSWORD"],
    )
    conn.read_only = True
    return conn


def render(conn, uid):
    cols = ", ".join("f." + c for c in BUREAU_FIELDS if c != "heloc_balance")
    row = conn.execute(
        f"""SELECT DISTINCT ON (p.user_id) p.payload, u.first_name, u.last_name,
                   u.address, u.city, u.state, u.zip_code, p.fetched_at, {cols}
            FROM property_records p
            JOIN users u ON u.user_id = p.user_id
            LEFT JOIN financial_status f ON f.user_id = p.user_id
            WHERE p.user_id = %s AND p.payload IS NOT NULL
            ORDER BY p.user_id, f.created_at DESC NULLS LAST""",
        (uid,),
    ).fetchone()
    if not row:
        print(f"client {uid}: no stored payload")
        return None

    payload, first, last, address, city, state, zip_code, fetched = row[:8]
    bureau = dict(zip([c for c in BUREAU_FIELDS if c != "heloc_balance"], row[8:]))
    extra = conn.execute(
        "SELECT home_market_value, mortgage_monthly_payment FROM financial_status "
        "WHERE user_id=%s ORDER BY created_at DESC NULLS LAST LIMIT 1",
        (uid,),
    ).fetchone()
    if extra:
        bureau["home_market_value"], bureau["mortgage_monthly_payment"] = extra

    tl = build_timeline(payload, first, last)
    findings = reconcile(tl, bureau)
    layout = build_layout(tl, bureau)

    names = [
        line["text"]
        for e in layout.get("events", [])
        for line in e["lines"]
        if line["cls"] == "l-det"
    ]
    print(
        f"client {uid}: {len(layout.get('events', []))} events, "
        f"{max((len(n) for n in names), default=0)} chars in the longest name, "
        f"{layout.get('height', 0)}px tall"
    )

    html = render_to_string(
        "property_timeline.html",
        {
            "user": types.SimpleNamespace(
                user_id=uid, first_name=first, last_name=last,
                address=address, city=city, state=state, zip_code=zip_code,
            ),
            "record": types.SimpleNamespace(
                fetched_at=fetched or datetime.date.today(),
                name_confirmed=True, payload=payload,
            ),
            "timeline": tl,
            "findings": findings,
            "facts": build_facts(tl, bureau, findings),
            "layout": layout,
            "stats": build_stats(tl, bureau, findings),
            "budget_left": 400,
            "messages": [],
        },
    )
    out = os.path.join(ROOT, f"client_{uid}.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(html)
    print(f"   wrote {os.path.relpath(out, ROOT)}")
    return out


def main():
    ids = [int(a) for a in sys.argv[1:]] or DEFAULT_IDS
    conn = _connection()
    try:
        for uid in ids:
            render(conn, uid)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
