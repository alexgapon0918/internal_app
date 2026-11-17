"""Render EVERY client with a stored payload and measure the real page.

check_rendered.py proves a handful of clients are sound. This proves the
book is, and the difference has mattered before: a previous pass was shown
two broken clients by hand, fixed them, and a sweep then found ninety-three
more with labels off the canvas that nobody would ever have opened.

Same ground truth as check_rendered.py -- the browser's own boxes, not the
layout's opinion of itself -- run over all of them, and then a second time
over html2pdf's own clone, which is a DIFFERENT LAYOUT at a width this page
is never drawn at on screen.

    python -m http.server 8777          # from the repo root, in another shell
    python scripts/property_timeline/sweep_all.py

Writes sweep_<id>.html per client and removes each one after measuring, so
the working tree is left as it was found. Exits non-zero if any client has a
problem, and prints the worst offenders.
"""
import os
import sys
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sales_app.settings")

import django  # noqa: E402

django.setup()

from django.template.loader import render_to_string  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from check_pdf import INVARIANT  # noqa: E402
from check_rendered import check  # noqa: E402
from render_real import _connection  # noqa: E402

from sales_app.property_timeline import (  # noqa: E402
    build_facts, build_layout, build_stats, build_timeline, reconcile,
)
from sales_app.views import BUREAU_FIELDS  # noqa: E402

BASE = os.environ.get("TIMELINE_BASE", "http://127.0.0.1:8777")
LIMIT = int(os.environ.get("SWEEP_LIMIT", "0"))  # 0 = every client


def _page_html(row, cols):
    payload, first, last, address, city, state, zip_code, fetched = row[1:9]
    uid = row[0]
    bureau = dict(zip(cols, row[9:]))
    tl = build_timeline(payload, first, last)
    findings = reconcile(tl, bureau)
    layout = build_layout(tl, bureau)
    html = render_to_string(
        "property_timeline.html",
        {
            "user": types.SimpleNamespace(
                user_id=uid, first_name=first, last_name=last, address=address,
                city=city, state=state, zip_code=zip_code,
            ),
            "record": types.SimpleNamespace(
                fetched_at=fetched, name_confirmed=True, payload=payload),
            "timeline": tl,
            "findings": findings,
            "facts": build_facts(tl, bureau, findings),
            "layout": layout,
            "stats": build_stats(tl, bureau, findings),
            "budget_left": 400,
            "messages": [],
        },
    )
    return html, layout


def main():
    conn = _connection()
    cols = [c for c in BUREAU_FIELDS if c != "heloc_balance"]
    select = ", ".join("f." + c for c in cols)
    rows = conn.execute(
        f"""SELECT DISTINCT ON (p.user_id) p.user_id, p.payload,
                   u.first_name, u.last_name, u.address, u.city, u.state,
                   u.zip_code, p.fetched_at, {select}
            FROM property_records p
            JOIN users u ON u.user_id = p.user_id
            LEFT JOIN financial_status f ON f.user_id = p.user_id
            WHERE p.payload IS NOT NULL
            ORDER BY p.user_id, f.created_at DESC NULLS LAST
            {'LIMIT ' + str(LIMIT) if LIMIT else ''}"""
    ).fetchall()
    conn.close()
    print(f"{len(rows)} clients with a stored payload")

    failures, checked, tallest, busiest = {}, 0, (0, None), (0, None)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1200})
        for n, row in enumerate(rows, 1):
            uid = row[0]
            try:
                html, layout = _page_html(row, cols)
            except Exception as exc:                      # noqa: BLE001
                failures[uid] = [f"client {uid}: build failed -- {exc!r}"]
                continue

            events = len(layout.get("events") or [])
            height = layout.get("height") or 0
            tallest = max(tallest, (height, uid))
            busiest = max(busiest, (events, uid))

            name = f"sweep_{uid}.html"
            path = os.path.join(ROOT, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(html)
            try:
                problems = check(page, f"{BASE}/{name}", f"client {uid}")
                # And again as html2pdf will see it. The screen and the
                # capture are DIFFERENT LAYOUTS -- the clone is laid out at
                # the page's inner width, about 270px narrower -- so a sweep
                # of the screen says nothing about the PDF. It said nothing
                # about 215px of every rail being painted off the canvas,
                # which is how that shipped.
                problems += [
                    f"client {uid}: [pdf] {b}" for b in page.evaluate(INVARIANT)
                ]
            finally:
                os.remove(path)
            checked += 1
            if problems:
                failures[uid] = problems
            if n % 100 == 0:
                print(f"  {n}/{len(rows)} ... {len(failures)} with problems")
        browser.close()

    print(f"\nchecked {checked} rendered pages in the browser")
    print(f"busiest client {busiest[1]} with {busiest[0]} events")
    print(f"tallest rail   {tallest[1]} at {tallest[0]}px")

    if failures:
        print(f"\n{len(failures)} clients with problems:")
        for uid, problems in list(failures.items())[:25]:
            for problem in problems[:3]:
                print("  -", problem)
        sys.exit(1)
    print("\nEvery client in the book renders with no overlap and nothing off "
          "canvas,\non screen AND on html2pdf's own clone.")


if __name__ == "__main__":
    main()
