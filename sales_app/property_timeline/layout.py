"""Where every mark on the property rail goes.

Geometry here, SVG and HTML in the template. The split is deliberate: the
maths is the part that can be wrong in ways a screenshot will not reveal (a
label nudged off the canvas, two nodes on the same pixel), so it is pure
Python with tests. The drawing is the part a person will want to restyle, so
it stays as readable markup in the template.

The rail is PROPORTIONAL TO TIME, which is the whole point of it. An evenly
spaced list of events says a refinance in 2013 and one in 2014 are as far
apart as 1997 and 2003; the real spacing is what shows a rep that this
client refinanced four times in thirty months. The cost is that clustered
events would collide, so labels are nudged apart along their own side while
the NODE stays at its true date, with a stem joining the two. Nothing is
ever moved to make it fit -- only its label, and the stem admits it.

TWO AXES, TWO UNITS
-------------------
Horizontal is a PERCENTAGE, vertical is CSS PIXELS, and that split is what
keeps the typography honest.

The rail used to be one SVG with a `viewBox`, scaled to its container. That
meant a "12px" label was 12 viewBox units, which the browser then drew at
whatever the container width divided by the viewBox width happened to be --
roughly 14px on a wide monitor, far less on a laptop. Every size on the page
was therefore a size nobody had chosen, and none of them matched the HTML
around the rail.

So: no viewBox. Horizontal positions are emitted as percentages, which SVG
accepts natively on `line`, `rect` and `text`, so the rail still stretches to
any container. Vertical positions are plain pixels and do not scale at all.
Labels are HTML, positioned at the same percentages, so their type is real
CSS pixels on every screen.

Everything below is computed in pixels against DESIGN_W and converted to a
percentage on the way out. DESIGN_W is a floor, not a guess: the template
gives the rail `min-width: DESIGN_W`, so the real container is that wide or
wider. Wider only ever spreads the labels further apart, so a layout that
does not collide here cannot collide there.
"""

from datetime import date

DESIGN_W = 1160     # the narrowest the rail is ever drawn; see module docstring
PAD_L = 24
PAD_R = 72          # room for the TODAY flag
RAIL_Y = 176

LINE = 17           # one line of label text, in CSS px, matching the template
LABEL_GAP = 20      # node to the nearest edge of its label
TICK_DY = 16        # year ticks sit just under the rail
LANE_W = 150        # every label occupies one lane, this wide AT DESIGN_W
LANE_GAP = 14       # clear air between two neighbouring lanes
DETAIL_LINES = 2    # lender names wrap to at most this many lines (CSS clamps)
TIER_GAP = 10       # clear air between two stacked rows of labels
TOP_MARGIN = 26     # room above the topmost tier for the TODAY flag

# Where a stem's horizontal leg crosses. Above the rail it sits just clear of
# it; below, it must clear the YEAR TICK LABELS too, or it slices them.
JOG_ABOVE = 14
JOG_BELOW = 36

BAR_H = 9
BAR_GAP = 16
RAIL_BOTTOM_PAD = 14

# A gap this long between events starts a new era. Two years is what
# separates "this client refinanced repeatedly" from "nothing happened for a
# while", which is the distinction the pills are for.
ERA_GAP_DAYS = 730
MAX_ERAS = 4        # plus the always-present full-span pill

# kind -> (node class, English, does it get an open-lien bar)
KINDS = {
    "purchase":      ("n-purchase", "Bought the home", False),
    "purchase_loan": ("n-loan",     "Mortgage",        True),
    "refinance":     ("n-refi",     "Refinanced",      True),
    "second":        ("n-second",   "Second lien",     True),
    "transfer_in":   ("n-transfer", "Title transfer",  False),
    "sale_out":      ("n-transfer", "Sold the home",   False),
    "prior_owner":   ("n-pre",      "Previous owner",  False),
    "credit_claim":  ("n-claim",    "Original loan",   False),
}

LEGEND = (
    ("n-purchase", "Bought"),
    ("n-loan", "Mortgage"),
    ("n-refi", "Refinance"),
    ("n-second", "Second lien"),
    ("n-transfer", "Title transfer"),
    ("n-pre", "Before this client"),
    ("n-claim", "Credit file only"),
)


def _pct(x):
    """A pixel offset against DESIGN_W as a percentage, for the template.

    Rounded to three places: at a 2000px container that is a twentieth of a
    pixel, which is below anything a renderer or a reader can resolve, and it
    keeps the emitted markup readable.
    """
    return round(x / DESIGN_W * 100, 3)


def _lane():
    """The label lane, as a SHARE of the rail rather than a pixel count.

    This is the one measurement that has to be agreed on by two languages:
    `_tier` packs against it here, and the template gives the lane exactly
    that width in CSS. Derived once and published so the two cannot drift --
    a lane the stylesheet makes wider than the one Python packed against is
    the old width-table bug wearing new clothes.

    Publishing it as a percentage is also what lets the rail be narrower than
    DESIGN_W without colliding. Pixel lanes are why the template needs
    `min-width: DESIGN_W`: squeeze the rail and the gaps between lane centres
    shrink while the lanes themselves do not, so they overlap. In percent,
    every horizontal distance shrinks by the same factor, so a packing that
    clears at DESIGN_W clears at EVERY width -- which is what the PDF needs,
    because html2pdf lays its clone out at the PAGE's inner width and there
    is no scrollbar on paper to make up the difference.
    """
    lane = _pct(LANE_W)
    return {"lane_pct": lane, "lane_half_pct": round(lane / 2, 4)}


def _d(value):
    """A date from an event, or None."""
    from sales_app.property_timeline.reconcile import parse_date

    return parse_date(value)


def _money(value):
    from sales_app.property_timeline import display

    return display.money(value) if value else None


def _credit_claim(timeline, bureau):
    """The credit file's version of the original loan, as an event.

    The mock plots it on the rail beside the deed's own records, and that is
    the single most useful thing on the page when the two disagree: the rep
    SEES a $56,000 claim sitting next to a $400,000 purchase instead of
    reading it out of a table.

    Suppressed when a deed lien already carries the same date and amount --
    then it is not a claim, it is the same loan, and drawing it twice would
    invent a disagreement.
    """
    when, amount = bureau.get("original_loan_date"), bureau.get("original_loan_amount")
    if not (_d(when) and amount):
        return None
    for e in timeline.get("events") or []:
        same_day = _d(e["date"]) == _d(when)
        same_money = e["amount"] is not None and round(float(e["amount"]), 2) == round(
            float(amount), 2
        )
        if same_day and same_money:
            return None
    return {
        "date": _d(when).isoformat(),
        "kind": "credit_claim",
        "amount": amount,
        "label": "Credit file only",
        "counterparty": None,
        "term": None,
        "open": None,
        "mine": True,
        "interest_rate": None,
    }


def _eras(dates):
    """Clusters of activity, as pills. Oldest first, capped.

    Derived per client rather than fixed: a client who bought in 2003 and
    refinanced four times in 2014 has eras nothing generic would find.
    """
    if len(dates) < 2:
        return []
    clusters, current = [], [dates[0]]
    for prev, this in zip(dates, dates[1:]):
        if (this - prev).days > ERA_GAP_DAYS:
            clusters.append(current)
            current = []
        current.append(this)
    clusters.append(current)
    # A lone event is not an era -- it is a point, and a pill spanning one
    # day would rescale the rail to nothing.
    eras = [c for c in clusters if len(c) > 1]
    # Widest first so the most useful pills survive the cap, then back into
    # chronological order for display.
    eras.sort(key=lambda c: (c[-1] - c[0]).days, reverse=True)
    eras = sorted(eras[:MAX_ERAS], key=lambda c: c[0])
    return [
        {
            "key": f"{c[0].isoformat()}_{c[-1].isoformat()}",
            "label": f"{c[0].year}–{c[-1].year}",
            "start": c[0].isoformat(),
            "end": c[-1].isoformat(),
        }
        for c in eras
    ]


def _ticks(start, end):
    """Year labels under the rail, at a spacing that will not collide."""
    span_years = max((end - start).days / 365.25, 1)
    step = next(s for s in (1, 2, 5, 10, 20, 25, 50) if span_years / s <= 9)
    first = start.year + (-start.year % step)
    return [date(y, 1, 1) for y in range(first, end.year + 1, step)]


def _label_lines(event):
    """The text block under or over one node, as lines the template emits.

    `rows` is what the line costs vertically. Every line is one row except
    the lender name, which the template wraps and clamps to DETAIL_LINES, so
    it is budgeted for the worst case. Budgeting it at one row is what would
    let a two-line lender name push into the tier below.
    """
    _, english, _ = KINDS.get(event["kind"], ("n-pre", event["kind"], False))
    lines = [{"text": _pretty(event["date"]), "cls": "l-date", "rows": 1}]
    lines.append({
        "text": english,
        "cls": "l-kind k-" + event["kind"].replace("_", "-"),
        "rows": 1,
    })
    if event.get("amount"):
        lines.append({"text": _money(event["amount"]), "cls": "l-amt", "rows": 1})
    detail = event.get("label") or event.get("counterparty")
    if detail:
        lines.append({
            "text": str(detail).strip(),
            "cls": "l-det",
            "rows": DETAIL_LINES,
        })
    return lines


def _pretty(value):
    from sales_app.property_timeline import display

    return display.pretty_date(value)


def _block_h(item):
    """How tall one label block is, in CSS pixels."""
    return sum(line["rows"] for line in item["lines"]) * LINE


def _tier(items, left=PAD_L, right=DESIGN_W - PAD_R):
    """Pack labels into rows, left to right, and place them as it goes.

    Every label is one LANE_W lane, so this is pure interval packing against
    a running "next free edge" per row. Each label goes as near its own date
    as the row allows; if that would push it off the right edge it is pulled
    back inside instead, and the row only fails when pulling it in would put
    it back on top of its neighbour.

    A fixed lane is the whole reason this is simple now. It used to measure
    each label from a per-character width table, which meant the packing was
    only ever as right as the table -- and the table had been measured
    against Segoe UI while the page rendered in Object Sans, so labels that
    packed cleanly here overlapped on screen. Nothing measures text any more:
    the lane is a constant, the template gives it that exact width in CSS,
    and the text wraps inside it.

    Stamps each item with its `tier` and its final `x`.
    """
    if not items:
        return []

    pitch = LANE_W + LANE_GAP

    def pack(count):
        """Deal the labels round robin into `count` rows and place them.

        Round robin, not first fit. First fit filled row one across the whole
        rail and then had nothing but the far right left over, so every
        remaining label started a row of its own -- eleven labels came out as
        7 + 2 + 1 + 1 with the left half of three rows empty. Dealing
        alternately gives each row labels spaced `count` times further apart,
        which is exactly the room they were short of.

        Returns the rows, or None if even this many cannot hold them.
        """
        rows = [{"items": [], "free": left} for _ in range(count)]
        for n, item in enumerate(items):
            # Always re-anchor to the node's TRUE position rather than to any
            # x a previous attempt stamped on, or the shift compounds.
            row = rows[n % count]
            x = max(item["node_x"], row["free"] + pitch / 2)
            x = min(x, right - LANE_W / 2)
            if x < row["free"] + pitch / 2 - 0.01:
                return None
            item["x"], item["tier"] = x, n % count
            row["items"].append(item)
            row["free"] = x + pitch / 2
        return [r["items"] for r in rows if r["items"]]

    for count in range(1, len(items) + 1):
        rows = pack(count)
        if rows is not None:
            return rows

    # Unreachable while a lane is narrower than the rail, but a layout that
    # silently drops labels is worse than one that stacks them, so give each
    # its own row rather than returning nothing.
    for n, item in enumerate(items):
        item["x"] = min(max(item["node_x"], left + LANE_W / 2), right - LANE_W / 2)
        item["tier"] = n
    return [[item] for item in items]


def build_layout(timeline, bureau=None, today=None, era=None):
    """Everything the template needs to draw the rail. Pure geometry."""
    bureau = bureau or {}
    today = today or date.today()

    events = [e for e in (timeline.get("events") or []) if _d(e["date"])]
    claim = _credit_claim(timeline, bureau)
    if claim:
        events = sorted(events + [claim], key=lambda e: _d(e["date"]))

    all_dates = [_d(e["date"]) for e in events]
    eras = _eras(all_dates)

    # An era pill narrows the window; the nodes outside it are dropped, not
    # squashed, so the remaining ones get the full width.
    window = next((x for x in eras if x["key"] == era), None)
    if window:
        lo, hi = _d(window["start"]), _d(window["end"])
        events = [e for e in events if lo <= _d(e["date"]) <= hi]

    if not events:
        # The lane goes out even with nothing to put in it: the template's
        # stylesheet is not inside the `{% if %}` that guards the rail, so a
        # layout that cannot describe its own lane emits `width: %`.
        return {"events": [], "eras": eras, "era": era, "empty": True, **_lane()}

    start = _d(events[0]["date"])
    end = today if today > _d(events[-1]["date"]) else _d(events[-1]["date"])
    span = max((end - start).days, 1)
    plot_w = DESIGN_W - PAD_L - PAD_R

    def x_of(when):
        return PAD_L + (when - start).days / span * plot_w

    placed, above, below = [], [], []
    for i, event in enumerate(events):
        node_class, _, can_be_open = KINDS.get(event["kind"], ("n-pre", "", False))
        side = "above" if i % 2 == 0 else "below"
        item = {
            "node_x": x_of(_d(event["date"])),
            "x": x_of(_d(event["date"])),
            "side": side,
            "node_class": node_class,
            "faded": not event.get("mine"),
            "lines": _label_lines(event),
            "open": bool(event.get("open")) and can_be_open,
            "date": event["date"],
            # The two events a rep is looking for are larger than the rest.
            "r": 5.5 if event["kind"] in ("purchase", "purchase_loan") else 4.4,
        }
        item["block_h"] = _block_h(item)
        placed.append(item)
        (above if side == "above" else below).append(item)

    # Two rows are not always enough. A client with twenty events demands
    # more width per side than the rail has, and the spread then pushed
    # labels clean off the left edge -- 93 of them across the book, which no
    # amount of looking at one client at a time would have found. Stacking
    # into tiers gives every label somewhere real to go. Each side is fitted
    # independently, so a crowded run of refinances above does not cost the
    # roomier side below.
    above_tiers = _tier(above)
    below_tiers = _tier(below)

    band_above = max((i["block_h"] for i in above), default=0) + TIER_GAP
    band_below = max((i["block_h"] for i in below), default=0) + TIER_GAP

    # The rail sinks to make room for however many tiers ended up above it.
    # Pinning it at a constant is what would push the top tier off the canvas
    # the moment a third row was needed.
    rail_y = max(RAIL_Y, TOP_MARGIN + len(above_tiers) * band_above + LABEL_GAP)

    for item in placed:
        tier = item["tier"]
        if item["side"] == "above":
            bottom = rail_y - LABEL_GAP - tier * band_above
            item["y"] = bottom - item["block_h"]
            # The stem leaves the rail at the true date, travels across in
            # the GAP BELOW ITS OWN TIER, then steps up to the label. Jogging
            # near the rail instead would drag the horizontal through every
            # lower tier's text on the way.
            stem_from, stem_to = rail_y - 7, bottom + 2
            jog = bottom + 6 if tier else rail_y - JOG_ABOVE
        else:
            top = rail_y + LABEL_GAP + TICK_DY + tier * band_below
            item["y"] = top
            stem_from, stem_to = rail_y + 7, top - 2
            jog = top - 6 if tier else rail_y + JOG_BELOW

        # The stem is three straight segments rather than one path, because
        # `d` will not take a percentage and `line` will. Same drawing, and
        # it is the percentage that keeps the stem welded to its node at any
        # container width.
        item["stem"] = [
            {"x1": _pct(item["node_x"]), "x2": _pct(item["node_x"]),
             "y1": round(stem_from, 1), "y2": round(jog, 1)},
            {"x1": _pct(item["node_x"]), "x2": _pct(item["x"]),
             "y1": round(jog, 1), "y2": round(jog, 1)},
            {"x1": _pct(item["x"]), "x2": _pct(item["x"]),
             "y1": round(jog, 1), "y2": round(stem_to, 1)},
        ]
        item["node_x_pct"] = _pct(item["node_x"])
        # The label is an HTML block centred on its lane, so the template
        # positions its LEFT EDGE and lets CSS do the centring.
        item["x_pct"] = _pct(item["x"])

    # Open liens run from their own date to today, stacked so two never sit
    # on one line. A bar is the only mark here with WIDTH, and that is the
    # point: it shows how long the client has been carrying the lien.
    # Below EVERY tier, not just the first -- otherwise the bars are drawn
    # straight through the labels of tier 1 and down.
    label_bottom = rail_y + LABEL_GAP + TICK_DY + len(below_tiers) * band_below
    bars, deepest = [], label_bottom
    right_edge = DESIGN_W - PAD_R
    for n, item in enumerate(b for b in placed if b["open"]):
        y = label_bottom + BAR_GAP * (n + 1)
        bars.append({
            "x": _pct(item["node_x"]),
            "w": _pct(max(right_edge - item["node_x"], 2)),
            "label_x": _pct(item["node_x"]),
            "y": round(y, 1),
            "label_y": round(y + BAR_H - 1, 1),
            "klass": item["node_class"],
            "h": BAR_H,
            "rx": BAR_H / 2,
            # Drops from the node itself, not from the label, so the bar is
            # anchored to the true date the lien was recorded.
            "drop_y1": rail_y,
            "drop_y2": round(y, 1),
        })
        deepest = max(deepest, y + BAR_H)

    height = deepest + RAIL_BOTTOM_PAD

    return {
        "empty": False,
        "width": DESIGN_W,
        "height": round(height, 1),
        "rail_y": rail_y,
        "line": LINE,
        "lane_w": LANE_W,
        **_lane(),
        "events": placed,
        "bars": bars,
        "legend": [{"klass": k, "text": t} for k, t in LEGEND],
        "nowline_bottom": round(deepest, 1),
        "ticks": [
            {"x": _pct(x_of(t)), "label": t.year}
            for t in _ticks(start, end)
            if start <= t <= end
        ],
        "tick_y": rail_y + TICK_DY,
        "tick_label_y": rail_y + TICK_DY + 12,
        "today_x": _pct(x_of(today) if start <= today <= end else right_edge),
        "owned_from_x": (
            _pct(x_of(_d(timeline["owned_from"])))
            if timeline.get("owned_from") and _d(timeline["owned_from"])
            and start <= _d(timeline["owned_from"]) <= end
            else None
        ),
        "eras": eras,
        "era": era,
        "span_label": f"{start.year}–today" if end >= today else f"{start.year}–{end.year}",
    }


def build_stats(timeline, bureau=None, findings=None):
    """The six tiles across the top of the mock.

    Every tile is a fact one of the two sources actually stated. Equity is
    the single derived figure, and it is only shown when BOTH halves are
    known -- a "home worth" with no balance would render the whole value as
    equity, which is the most flattering possible lie this page could tell.
    """
    from sales_app.property_timeline import display

    bureau = bureau or {}
    findings = findings or {}
    events = timeline.get("events") or []
    mine = [e for e in events if e.get("mine")]

    worth = timeline.get("value_now") or bureau.get("home_market_value")
    owed = bureau.get("mortgage_overall_balance")
    if owed is None:
        owed = timeline.get("balance_now")

    equity = None
    if worth is not None and owed is not None:
        try:
            equity = float(worth) - float(owed)
        except (TypeError, ValueError):
            equity = None

    bought = next((e for e in mine if e["kind"] == "purchase"), None)
    bought_on = _d(bought["date"]) if bought and _d(bought["date"]) else None

    open_liens = [e for e in mine if e.get("open") and KINDS.get(e["kind"], (0, 0, False))[2]]

    return [
        {"label": "Home worth", "value": display.money(worth) if worth else display.BLANK},
        # Negative equity is shown as it is. A client underwater is exactly
        # who a rep must not be told has "$0" of anything.
        {"label": "Equity", "value": display.money(equity) if equity is not None else display.BLANK},
        {"label": "Bought", "value": bought_on.strftime("%b %Y") if bought_on else display.BLANK},
        {"label": "Refinances", "value": str(sum(1 for e in mine if e["kind"] == "refinance"))},
        {"label": "Open liens", "value": str(len(open_liens))},
        {"label": "Recorded events", "value": str(len(events))},
    ]
