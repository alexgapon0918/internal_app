"""A client's property life, built from one vendor payload and reconciled
against the credit bureau, then laid out for the page.

Every half is a pure function: dict in, dict out, no Django, no database, no
HTTP. That is what lets them be tested against stored payloads for free, and
it keeps property_timeline_view down to reading a row and rendering.

  build   -- the vendor payload as this client's events
  reconcile -- which deed loan the bureau means, and do they agree
  facts   -- the eight-row two-source table, verdicts in English
  layout  -- where every mark on the rail goes
  display -- how a figure or a field name is printed
"""

from sales_app.property_timeline.build import build_timeline
from sales_app.property_timeline.reconcile import reconcile
from sales_app.property_timeline.facts import build_facts
from sales_app.property_timeline.layout import build_layout, build_stats
from sales_app.property_timeline import display

__all__ = [
    "build_timeline",
    "reconcile",
    "build_facts",
    "build_layout",
    "build_stats",
    "display",
]
