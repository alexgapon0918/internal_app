"""Rail geometry (EXSTNGIMPL-47).

The rail is proportional to time, which is the point of it -- and also the
thing a screenshot will not catch when it goes wrong. A label nudged off the
canvas, a node drawn at the wrong date, a bar that outlives today: all of
those still LOOK like a timeline. So the maths is pinned here.
"""

from datetime import date, timedelta

from django.test import SimpleTestCase

from sales_app.property_timeline import layout as L
from sales_app.property_timeline.build import EVENT_KEYS

TODAY = date(2026, 9, 18)


def event(**kw):
    base = {k: None for k in EVENT_KEYS}
    base["mine"] = True
    base.update(kw)
    return base


def timeline(events=None, **extra):
    base = {
        "owned_from": None, "properties_owned": 1, "linked_ids": [], "flags": [],
        "value_now": None, "balance_now": None, "events": events or [],
    }
    base.update(extra)
    return base


class ProportionTests(SimpleTestCase):
    def test_x_is_proportional_to_time_not_to_position_in_the_list(self):
        """Three events, the middle one three quarters of the way through.

        An evenly spaced rail would put it at the halfway mark and quietly
        misrepresent the client's history.
        """
        out = L.build_layout(
            timeline([
                event(date="2000-01-01", kind="purchase", amount=1),
                event(date="2015-01-01", kind="refinance", amount=2),
                event(date="2020-01-01", kind="refinance", amount=3),
            ]),
            today=date(2020, 1, 1),
        )
        first, middle, last = [e["node_x"] for e in out["events"]]
        share = (middle - first) / (last - first)
        self.assertAlmostEqual(share, 0.75, places=1)

    def test_events_alternate_above_and_below_the_rail(self):
        out = L.build_layout(
            timeline([event(date=f"20{n:02d}-01-01", kind="refinance", amount=n)
                      for n in range(10, 16)]),
            today=TODAY,
        )
        self.assertEqual(
            [e["side"] for e in out["events"]],
            ["above", "below", "above", "below", "above", "below"],
        )

    def test_an_undated_event_is_dropped_rather_than_placed_at_the_origin(self):
        out = L.build_layout(
            timeline([
                event(date="2010-01-01", kind="purchase", amount=1),
                event(date=None, kind="refinance", amount=2),
            ]),
            today=TODAY,
        )
        self.assertEqual(len(out["events"]), 1)

    def test_no_events_is_not_a_crash(self):
        out = L.build_layout(timeline(), today=TODAY)
        self.assertTrue(out["empty"])


class CrowdingTests(SimpleTestCase):
    """Clustered events must stay readable without lying about their dates."""

    def _crowded(self):
        return L.build_layout(
            timeline([
                event(date="2014-01-02", kind="refinance", amount=1),
                event(date="2014-01-09", kind="refinance", amount=2),
                event(date="2014-01-16", kind="refinance", amount=3),
                event(date="2014-01-23", kind="refinance", amount=4),
                event(date="2020-01-01", kind="refinance", amount=5),
            ]),
            today=date(2020, 6, 1),
        )

    def test_labels_in_one_ROW_never_overlap(self):
        """Per row, not per side. Two labels on different tiers are on
        different lines and cannot collide however close their dates are.

        Every label is one LANE_W lane, so the requirement is a constant
        rather than something measured off the text. That is the point of
        the fixed lane: there is no font in this assertion to get wrong."""
        out = self._crowded()
        rows = {}
        for e in out["events"]:
            rows.setdefault((e["side"], e["tier"]), []).append(e)
        for items in rows.values():
            for a, b in zip(items, items[1:]):
                self.assertGreaterEqual(b["x"] - a["x"], L.LANE_W - 0.01)

    def test_no_label_is_nudged_off_the_canvas(self):
        """The one-pass version walked the last label clean off the right."""
        out = self._crowded()
        for e in out["events"]:
            self.assertGreaterEqual(e["x"], 0)
            self.assertLessEqual(e["x"], out["width"])

    def test_the_node_stays_at_its_true_date_even_when_its_label_moves(self):
        """Moving the node would be a lie; moving the label is a layout."""
        out = self._crowded()
        moved = [e for e in out["events"] if abs(e["x"] - e["node_x"]) > 1]
        self.assertTrue(moved, "expected this fixture to crowd")
        nodes = [e["node_x"] for e in out["events"]]
        self.assertEqual(nodes, sorted(nodes))


class OpenLienTests(SimpleTestCase):
    def test_an_open_lien_gets_a_bar_that_runs_to_today(self):
        out = L.build_layout(
            timeline([event(date="2019-06-10", kind="second", amount=156000, open=True)]),
            today=TODAY,
        )
        self.assertEqual(len(out["bars"]), 1)
        bar = out["bars"][0]
        # x and width are percentages of the rail, so the bar's right edge
        # lands on the same percentage the TODAY flag does.
        right = L._pct(L.DESIGN_W - L.PAD_R)
        self.assertAlmostEqual(bar["x"] + bar["w"], right, places=1)

    def test_a_closed_lien_gets_no_bar(self):
        out = L.build_layout(
            timeline([event(date="2019-06-10", kind="refinance", amount=1, open=False)]),
            today=TODAY,
        )
        self.assertEqual(out["bars"], [])

    def test_a_sale_is_never_given_a_lien_bar_however_it_is_flagged(self):
        """`open` is a mortgage field; a deed sale carrying it is noise."""
        out = L.build_layout(
            timeline([event(date="2003-09-11", kind="purchase", amount=1, open=True)]),
            today=TODAY,
        )
        self.assertEqual(out["bars"], [])

    def test_two_open_liens_are_stacked_not_drawn_on_one_line(self):
        out = L.build_layout(
            timeline([
                event(date="2019-06-10", kind="second", amount=1, open=True),
                event(date="2020-09-26", kind="refinance", amount=2, open=True),
            ]),
            today=TODAY,
        )
        self.assertEqual(len({b["y"] for b in out["bars"]}), 2)

    def test_the_canvas_grows_to_contain_the_bars(self):
        out = L.build_layout(
            timeline([
                event(date="2019-06-10", kind="second", amount=1, open=True),
                event(date="2020-09-26", kind="refinance", amount=2, open=True),
            ]),
            today=TODAY,
        )
        for bar in out["bars"]:
            self.assertLess(bar["y"] + bar["h"], out["height"])


class CreditClaimTests(SimpleTestCase):
    """The credit file's own version of the loan, plotted beside the deed's."""

    def test_a_loan_only_the_credit_file_knows_about_appears_on_the_rail(self):
        out = L.build_layout(
            timeline([event(date="2003-09-11", kind="purchase", amount=400000)]),
            {"original_loan_date": "20031003", "original_loan_amount": 56000},
            today=TODAY,
        )
        kinds = [e["node_class"] for e in out["events"]]
        self.assertIn("n-claim", kinds)

    def test_the_same_loan_is_not_drawn_twice(self):
        """Same day, same amount is one loan. Drawing it again would invent
        a disagreement out of agreement."""
        out = L.build_layout(
            timeline([event(date="2003-10-03", kind="purchase_loan", amount=56000)]),
            {"original_loan_date": "20031003", "original_loan_amount": 56000},
            today=TODAY,
        )
        self.assertNotIn("n-claim", [e["node_class"] for e in out["events"]])

    def test_no_bureau_loan_means_no_claim_node(self):
        out = L.build_layout(
            timeline([event(date="2003-09-11", kind="purchase", amount=400000)]),
            {},
            today=TODAY,
        )
        self.assertNotIn("n-claim", [e["node_class"] for e in out["events"]])


class EraTests(SimpleTestCase):
    def test_a_quiet_stretch_splits_two_eras(self):
        eras = L._eras([
            date(2002, 1, 1), date(2003, 1, 1),
            date(2014, 1, 1), date(2014, 6, 1),
        ])
        self.assertEqual([e["label"] for e in eras], ["2002–2003", "2014–2014"])

    def test_a_lone_event_is_not_an_era(self):
        """A pill spanning one day would rescale the rail to nothing."""
        eras = L._eras([date(1997, 1, 1), date(2014, 1, 1), date(2014, 6, 1)])
        self.assertEqual([e["label"] for e in eras], ["2014–2014"])

    def test_the_number_of_pills_is_capped(self):
        dates = []
        for year in range(1960, 2020, 5):
            dates += [date(year, 1, 1), date(year, 6, 1)]
        self.assertLessEqual(len(L._eras(dates)), L.MAX_ERAS)

    def test_selecting_an_era_narrows_the_rail_to_it(self):
        events = [
            event(date="2002-01-01", kind="purchase", amount=1),
            event(date="2003-01-01", kind="refinance", amount=2),
            event(date="2014-01-01", kind="refinance", amount=3),
            event(date="2014-06-01", kind="refinance", amount=4),
        ]
        full = L.build_layout(timeline(events), today=TODAY)
        era = next(e for e in full["eras"] if e["label"] == "2014–2014")
        narrowed = L.build_layout(timeline(events), today=TODAY, era=era["key"])
        self.assertEqual(len(narrowed["events"]), 2)

    def test_an_unknown_era_key_falls_back_to_the_whole_rail(self):
        """A stale bookmark is not an error; the full rail is the answer."""
        events = [
            event(date="2002-01-01", kind="purchase", amount=1),
            event(date="2014-01-01", kind="refinance", amount=2),
        ]
        out = L.build_layout(timeline(events), today=TODAY, era="not-a-key")
        self.assertEqual(len(out["events"]), 2)


class TickTests(SimpleTestCase):
    def test_tick_spacing_stays_legible_over_a_long_history(self):
        for span in (2, 5, 12, 30, 80):
            ticks = L._ticks(date(2026 - span, 1, 1), date(2026, 1, 1))
            self.assertLessEqual(len(ticks), 10, span)
            self.assertGreaterEqual(len(ticks), 2, span)

    def test_ticks_land_on_round_years(self):
        ticks = L._ticks(date(1997, 1, 1), date(2026, 9, 18))
        self.assertEqual([t.year for t in ticks], [2000, 2005, 2010, 2015, 2020, 2025])

    def test_every_tick_sits_inside_the_drawn_span(self):
        out = L.build_layout(
            timeline([
                event(date="1997-10-28", kind="purchase", amount=1),
                event(date="2024-12-05", kind="refinance", amount=2),
            ]),
            today=TODAY,
        )
        for tick in out["ticks"]:
            self.assertGreaterEqual(tick["x"], 0)
            self.assertLessEqual(tick["x"], out["width"])


class StatTests(SimpleTestCase):
    def test_equity_is_worth_minus_owed(self):
        stats = L.build_stats(
            timeline(value_now=1124000), {"mortgage_overall_balance": 454000}
        )
        self.assertEqual(
            next(s for s in stats if s["label"] == "Equity")["value"], "$670,000"
        )

    def test_equity_is_blank_when_the_balance_is_unknown(self):
        """Otherwise the whole home value renders as equity -- the most
        flattering possible lie this page could tell."""
        stats = L.build_stats(timeline(value_now=1124000), {})
        self.assertEqual(
            next(s for s in stats if s["label"] == "Equity")["value"], "—"
        )

    def test_negative_equity_is_shown_not_floored(self):
        """A client underwater is exactly who must not be told they have $0."""
        stats = L.build_stats(
            timeline(value_now=300000), {"mortgage_overall_balance": 400000}
        )
        self.assertEqual(
            next(s for s in stats if s["label"] == "Equity")["value"], "-$100,000"
        )

    def test_open_liens_counts_only_liens(self):
        stats = L.build_stats(
            timeline([
                event(date="2019-06-10", kind="second", amount=1, open=True),
                event(date="2003-09-11", kind="purchase", amount=2, open=True),
                event(date="2016-03-21", kind="refinance", amount=3, open=False),
            ]),
            {},
        )
        self.assertEqual(
            next(s for s in stats if s["label"] == "Open liens")["value"], "1"
        )

    def test_recorded_events_counts_the_property_not_just_the_client(self):
        stats = L.build_stats(
            timeline([
                event(date="1997-10-28", kind="prior_owner", mine=False),
                event(date="2003-09-11", kind="purchase", amount=1),
            ]),
            {},
        )
        self.assertEqual(
            next(s for s in stats if s["label"] == "Recorded events")["value"], "2"
        )


class LaneTests(SimpleTestCase):
    """Labels occupy a fixed lane, and NOTHING here measures text.

    This replaced a per-character width table. The table was the second
    attempt at a problem whose first attempt was a flat "average characters
    wide" -- and both failed the same way, because both were predicting what
    a browser would draw. The table had been measured against Segoe UI while
    the page rendered in Object Sans, so it was wrong per glyph, and
    `textLength` then stretched or squeezed every label to match the wrong
    answer. That is where the uneven letter spacing came from.

    A constant lane cannot be wrong about a font, because it does not have
    an opinion about one. The template gives the lane exactly LANE_W in CSS
    and lets the browser wrap inside it.
    """

    def test_the_layout_never_looks_at_the_text(self):
        """Two labels whose text differs wildly still claim the same width.

        34 Ws against 34 i's is a 3.9x spread in any proportional face. If
        the packing ever starts caring again, this is what catches it."""
        wide = L.build_layout(
            timeline([event(date="2019-06-10", kind="refinance", amount=1,
                            label="W" * 34)]), today=TODAY)
        narrow = L.build_layout(
            timeline([event(date="2019-06-10", kind="refinance", amount=1,
                            label="i" * 34)]), today=TODAY)
        self.assertEqual(wide["events"][0]["x"], narrow["events"][0]["x"])
        self.assertEqual(wide["height"], narrow["height"])

    def test_no_line_carries_a_width(self):
        """textLength is gone, so nothing should be reserving pixels."""
        out = L.build_layout(
            timeline([event(date="2019-06-10", kind="refinance", amount=1,
                            label="Third Federal Savings And Loan")]),
            today=TODAY,
        )
        for line in out["events"][0]["lines"]:
            self.assertNotIn("w", line)

    def test_a_lender_name_is_budgeted_for_the_lines_it_may_wrap_to(self):
        """CSS clamps the name to DETAIL_LINES, so the block must pay for
        all of them. Budgeting one row is what would let a wrapped name push
        into the tier below it."""
        out = L.build_layout(
            timeline([event(date="2019-06-10", kind="refinance", amount=1,
                            label="Third Federal Savings And Loan")]),
            today=TODAY,
        )
        lines = out["events"][0]["lines"]
        detail = next(l for l in lines if l["cls"] == "l-det")
        self.assertEqual(detail["rows"], L.DETAIL_LINES)
        self.assertEqual(
            out["events"][0]["block_h"],
            sum(l["rows"] for l in lines) * L.LINE,
        )

    def test_a_lender_name_is_never_truncated_by_python(self):
        """The browser places the ellipsis now, on the real rendered text."""
        name = "Community Powered Federal Credit Union Of Delaware"
        out = L.build_layout(
            timeline([event(date="2019-06-10", kind="refinance", amount=1,
                            label=name)]),
            today=TODAY,
        )
        detail = next(l for l in out["events"][0]["lines"] if l["cls"] == "l-det")
        self.assertEqual(detail["text"], name)

    def test_horizontal_is_a_percentage_and_vertical_is_pixels(self):
        """The split that stops the type scaling with the container."""
        out = L.build_layout(
            timeline([event(date="2019-06-10", kind="refinance", amount=1)]),
            today=TODAY,
        )
        e = out["events"][0]
        self.assertLessEqual(e["x_pct"], 100)
        self.assertLessEqual(e["node_x_pct"], 100)
        self.assertAlmostEqual(e["x_pct"], e["x"] / L.DESIGN_W * 100, places=2)
        # y is a pixel offset into a stage whose height is also pixels.
        self.assertLessEqual(e["y"] + e["block_h"], out["height"])


class TierTests(SimpleTestCase):
    def _busy(self, n=22, span_days=9000):
        """n events spread evenly over ~25 years, all distinct dates."""
        start = date(2001, 1, 1)
        return timeline([
            event(date=(start + timedelta(days=i * span_days // max(n - 1, 1))).isoformat(),
                  kind="refinance", amount=100000 + i,
                  label="Freedom Mortgage Corporation")
            for i in range(n)
        ])

    def test_a_busy_client_stacks_into_more_than_one_row(self):
        out = L.build_layout(self._busy(), today=TODAY)
        self.assertGreater(max(e["tier"] for e in out["events"]), 0)

    def test_a_realistic_history_stays_shallow(self):
        """Tall is honest but hard to read, so a real client should not need
        many rows. The busiest client in the book has 21 events."""
        for n in (12, 21, 30):
            out = L.build_layout(self._busy(n), today=TODAY)
            self.assertLessEqual(max(e["tier"] for e in out["events"]) + 1, 3, n)

    def test_events_on_one_day_are_separated_rather_than_drawn_on_top(self):
        """Six loans recorded the same day is real. They share one node
        position, so their LABELS must fan out -- along the row where there
        is room, onto another row where there is not -- and never sit on
        top of each other."""
        same = timeline([
            event(date="2014-03-01", kind="refinance", amount=i, label="X")
            for i in range(6)
        ])
        out = L.build_layout(same, today=TODAY)
        rows = {}
        for e in out["events"]:
            rows.setdefault((e["side"], e["tier"]), []).append(e)
        for items in rows.values():
            for a, b in zip(items, items[1:]):
                self.assertGreaterEqual(b["x"] - a["x"], L.LANE_W - 0.01)

    def test_no_label_runs_off_the_canvas_however_busy(self):
        """93 labels across the book did exactly this before tiering."""
        for n in (4, 12, 22, 40):
            out = L.build_layout(self._busy(n), today=TODAY)
            for e in out["events"]:
                self.assertGreaterEqual(e["x"] - L.LANE_W / 2, -1, n)
                self.assertLessEqual(e["x"] + L.LANE_W / 2, out["width"] + 1, n)

    def test_the_rail_sinks_to_make_room_for_the_tiers_above_it(self):
        """Pinned at a constant, the top tier fell off the canvas."""
        roomy = L.build_layout(self._busy(4), today=TODAY)
        busy = L.build_layout(self._busy(40), today=TODAY)
        self.assertGreater(busy["rail_y"], roomy["rail_y"])
        for e in busy["events"]:
            self.assertGreaterEqual(e["y"], 0)

    def test_lender_names_survive_however_busy_the_client(self):
        """Names used to be cut to a character count derived from the width
        table, so a crowded client silently lost the lender. Nothing clips
        them now -- the lane wraps and CSS places any ellipsis on the text
        the browser actually drew."""
        out = L.build_layout(self._busy(40), today=TODAY)
        details = [l["text"] for e in out["events"] for l in e["lines"]
                   if l["cls"] == "l-det"]
        self.assertEqual(len(details), 40)
        self.assertTrue(all(d == "Freedom Mortgage Corporation" for d in details))

    def test_a_roomy_client_keeps_its_names_too(self):
        out = L.build_layout(
            timeline([
                event(date="2004-01-01", kind="refinance", amount=1,
                      label="Freedom Mortgage Corporation"),
                event(date="2016-01-01", kind="refinance", amount=2,
                      label="Guild Mortgage Company"),
            ]),
            today=TODAY,
        )
        details = [l["text"] for e in out["events"] for l in e["lines"]
                   if l["cls"] == "l-det"]
        self.assertIn("Freedom Mortgage Corporation", details)
        self.assertIn("Guild Mortgage Company", details)


class LaneWidthTests(SimpleTestCase):
    """The lane is a SHARE of the rail, not a fixed number of pixels.

    `min-width: DESIGN_W` exists only because the lane was 150 hard pixels:
    narrow the rail and the lanes keep their width while the gaps between
    their centres shrink, so they collide. That minimum is affordable on
    screen, where `.rail-scroll` can scroll -- and fatal in a PDF, where
    html2pdf lays its clone out at the PAGE's inner width and there is
    nowhere to scroll to. 215px of every rail fell outside the canvas.

    Publishing the lane as a percentage of DESIGN_W closes that: the
    horizontal axis is then proportional end to end, so a packing that
    clears at DESIGN_W clears at EVERY width, and the minimum can be
    dropped for the capture without inventing a new collision.
    """

    def _busy(self, n=22, span_days=9000):
        start = date(2001, 1, 1)
        return timeline([
            event(date=(start + timedelta(days=i * span_days // max(n - 1, 1))).isoformat(),
                  kind="refinance", amount=100000 + i,
                  label="Freedom Mortgage Corporation")
            for i in range(n)
        ])

    def test_the_lane_is_published_as_a_share_of_the_design_width(self):
        """One number, derived once, so the template cannot drift from the
        packer. A lane the CSS makes wider than the one Python packed
        against is the old width-table bug in a new costume."""
        out = L.build_layout(
            timeline([event(date="2019-06-10", kind="refinance", amount=1)]),
            today=TODAY,
        )
        self.assertAlmostEqual(out["lane_pct"], L.LANE_W / L.DESIGN_W * 100, places=3)
        self.assertAlmostEqual(out["lane_half_pct"], out["lane_pct"] / 2, places=3)

    def test_a_lane_stays_on_the_stage_at_every_container_width(self):
        """In percentages, so this one assertion covers 910px and 1512px
        alike. The pixel version of it could only ever speak for 1160."""
        for n in (4, 12, 22, 40):
            out = L.build_layout(self._busy(n), today=TODAY)
            half = out["lane_half_pct"]
            for e in out["events"]:
                self.assertGreaterEqual(e["x_pct"] - half, -0.1, n)
                self.assertLessEqual(e["x_pct"] + half, 100.1, n)

    def test_two_lanes_sharing_a_row_never_overlap_at_any_width(self):
        """Same side, same tier, so nothing but the x separates them."""
        for n in (6, 22, 40):
            out = L.build_layout(self._busy(n), today=TODAY)
            rows = {}
            for e in out["events"]:
                rows.setdefault((e["side"], e["tier"]), []).append(e)
            for items in rows.values():
                items.sort(key=lambda i: i["x_pct"])
                for a, b in zip(items, items[1:]):
                    self.assertGreaterEqual(
                        b["x_pct"] - a["x_pct"], out["lane_pct"] - 0.01, n)
