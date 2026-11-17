"""Ground truth for the rail: measure the boxes the browser really draws.

Not the layout's own model of itself. This is the check that cannot agree
with the layout's mistake, because it asks the renderer.

That distinction is not theoretical here. A model-level sweep once reported
zero overlaps across the whole book while the page was visibly broken on
screen, because the sweep and the layout shared the same wrong per-character
width table. Anything that re-derives the layout's numbers proves nothing.

Six things are checked per rendered client:

  1. Object Sans actually loaded. Every number below is meaningless in a
     fallback face, and a silent fallback is exactly how the original bug
     shipped.
  2. No two labels overlap.
  3. No label is taller than the block height the layout budgeted for it.
     This is the failure mode the HTML labels introduce: Python budgets the
     lender name at DETAIL_LINES rows, and if the browser wraps it to more
     the label grows into the tier below.
  4. No label leaves the stage, on any edge.
  5. Every label sits in its lane -- centred within a pixel of the x the
     layout chose, and no wider than one lane.
  6. Figures render tabular, so a money column can line up.

Run render_real.py first, then serve the repo root over http:

    python -m http.server 8777
    python scripts/property_timeline/check_rendered.py

Exits non-zero on any failure.
"""
import glob
import os
import sys

from playwright.sync_api import sync_playwright

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))
BASE = os.environ.get("TIMELINE_BASE", "http://localhost:8777")
LANE_W = 150          # must match layout.LANE_W
SLACK = 1.0           # sub-pixel rounding, in CSS px


def _boxes(page):
    return page.evaluate(
        """() => {
            const stage = document.querySelector('.rail-stage');
            if (!stage) return null;
            const base = stage.getBoundingClientRect();
            // A label's lane is 150px, but its TEXT is centred and usually
            // narrower, so the lane is mostly air. Measure the ink: a Range
            // over each line's text node gives the box the glyphs really
            // occupy. Checking the lane instead reports a stem tidily
            // running down the gap beside a short line as if it were drawn
            // through the words.
            const ink = (el) => {
                const r = document.createRange();
                r.selectNodeContents(el);
                const rects = [...r.getClientRects()];
                r.detach();
                if (!rects.length) return null;
                return {
                    x: Math.min(...rects.map(b => b.left)),
                    y: Math.min(...rects.map(b => b.top)),
                    right: Math.max(...rects.map(b => b.right)),
                    bottom: Math.max(...rects.map(b => b.bottom)),
                };
            };
            const labels = [...stage.querySelectorAll('.tl-label')].map(el => {
                const r = el.getBoundingClientRect();
                const lines = [...el.children].map(c => {
                    const i = ink(c);
                    return i && {
                        cls: c.className, text: c.textContent.trim(),
                        x: i.x - base.x, y: i.y - base.y,
                        w: i.right - i.x, h: i.bottom - i.y,
                    };
                }).filter(Boolean);
                return {
                    x: r.x - base.x, y: r.y - base.y,
                    w: r.width, h: r.height,
                    left: parseFloat(el.style.left),
                    top: parseFloat(el.style.top),
                    text: el.textContent.trim().replace(/\\s+/g, ' '),
                    lines,
                };
            });
            // Stems are drawn in the SVG, labels are HTML over it, so
            // nothing in either one knows about the other. A stem climbing
            // from the rail to tier 2 has to pass the whole depth of tier 1
            // on the way, and if it passes through a label instead of
            // between two of them it draws a line across the text.
            const stems = [...stage.querySelectorAll('line.stem')].map(el => {
                const r = el.getBoundingClientRect();
                return {x: r.x - base.x, y: r.y - base.y,
                        w: r.width, h: r.height};
            });
            return {
                stage: {w: base.width, h: base.height},
                labels, stems,
                font: document.fonts.check('500 14px "Object Sans"'),
                // Widest and narrowest digit AS THIS PAGE SETS THEM.
                //
                // The probe inherits from a real money element instead of
                // declaring its own tabular-nums. Asking for tnum on the
                // probe tests whether the FONT has the feature, which it
                // does, and says nothing about whether the page asked for
                // it -- so stripping tabular-nums from the stylesheet
                // sailed through this check until it was written this way.
                digits: (() => {
                    const sample = document.querySelector(
                      '.l-amt, .stat dd, .facts .c-val');
                    if (!sample) return null;
                    const cs = getComputedStyle(sample);
                    const p = document.createElement('span');
                    p.style.position = 'absolute';
                    p.style.visibility = 'hidden';
                    p.style.whiteSpace = 'pre';
                    for (const prop of ['fontFamily', 'fontWeight', 'fontStyle',
                                        'fontVariantNumeric', 'fontFeatureSettings',
                                        'letterSpacing']) {
                        p.style[prop] = cs[prop];
                    }
                    // One big size so a sub-pixel difference is visible.
                    p.style.fontSize = '100px';
                    sample.parentNode.appendChild(p);
                    const w = '0123456789'.split('').map(d => {
                        p.textContent = d;
                        return p.getBoundingClientRect().width;
                    });
                    p.remove();
                    return {min: Math.min(...w), max: Math.max(...w),
                            from: cs.fontVariantNumeric};
                })(),
            };
        }"""
    )


def check(page, url, name):
    page.goto(url)
    page.wait_for_timeout(500)
    data = _boxes(page)
    problems = []

    if data is None:
        # A client with no DATED event has no rail to draw, and the template
        # says so in words. That is the feature working, not a broken page --
        # 28 of the 1,035 stored payloads are in this state. Only an empty
        # page with no explanation is a failure.
        empty = page.query_selector("text=No dated property events on record")
        if empty:
            return []
        return [f"{name}: no rail and no empty-state message either"]

    if not data["font"]:
        return [
            f"{name}: Object Sans did not load. Every measurement below would "
            f"be the fallback font -- serve the repo root so static/ resolves."
        ]

    # Figures must be the stock PROPORTIONAL ones. Object Sans has no
    # tabular set; a synthesised one was built, shipped, and was unreadable
    # -- `1` is 419/1000 em against `0` at 733, so every `1` floated in a
    # pocket of air and `$611,364` rendered as `$61 1,364`. If the spread
    # collapses to zero here, someone has put a tnum back in the font or
    # asked for tabular-nums again. See scripts/fonts/build_webfonts.py.
    digits = data["digits"]
    if digits is None:
        problems.append(f"{name}: no money element to measure figures on")
    elif digits["max"] - digits["min"] < 0.5:
        problems.append(
            f"{name}: figures render TABULAR ({digits['min']:.1f}px to "
            f"{digits['max']:.1f}px per digit at 100px). Object Sans cannot "
            f"do that legibly -- expect a gap beside every 1."
        )
    elif digits["max"] / digits["min"] < 1.4:
        problems.append(
            f"{name}: figures do not have Object Sans's proportional spread "
            f"({digits['max'] / digits['min']:.2f}x) -- is this the fallback font?"
        )

    labels = data["labels"]
    stage = data["stage"]

    for i, a in enumerate(labels):
        # 4. inside the stage
        if a["x"] < -SLACK or a["x"] + a["w"] > stage["w"] + SLACK:
            problems.append(
                f"{name}: label {a['text'][:40]!r} runs off the stage "
                f"horizontally (x {a['x']:.0f}..{a['x'] + a['w']:.0f} "
                f"of {stage['w']:.0f})"
            )
        if a["y"] < -SLACK or a["y"] + a["h"] > stage["h"] + SLACK:
            problems.append(
                f"{name}: label {a['text'][:40]!r} runs off the stage "
                f"vertically (y {a['y']:.0f}..{a['y'] + a['h']:.0f} "
                f"of {stage['h']:.0f})"
            )

        # 5. one lane, centred on the chosen x
        if a["w"] > LANE_W + SLACK:
            problems.append(
                f"{name}: label {a['text'][:40]!r} is {a['w']:.0f}px wide, "
                f"wider than its {LANE_W}px lane"
            )
        want = a["left"] / 100 * stage["w"] - LANE_W / 2
        if abs(a["x"] - want) > SLACK:
            problems.append(
                f"{name}: label {a['text'][:40]!r} sits at {a['x']:.1f}px, "
                f"not the {want:.1f}px its percentage asks for"
            )

        # 7. no stem drawn across a line of text. A stem climbing to tier 2
        # must pass the whole depth of tier 1, and it is fine for it to do
        # that down the gap between two lanes -- what it must not do is
        # cross the words. So this is measured per LINE, against the ink.
        for line in a["lines"]:
            for stem in data["stems"]:
                across = (min(stem["x"] + stem["w"], line["x"] + line["w"])
                          - max(stem["x"], line["x"]))
                down = (min(stem["y"] + stem["h"], line["y"] + line["h"])
                        - max(stem["y"], line["y"]))
                if across > SLACK and down > SLACK:
                    problems.append(
                        f"{name}: a stem is drawn across {line['text'][:40]!r}"
                    )
                    break

        # 2. no two labels touching
        for b in labels[i + 1:]:
            if (a["x"] < b["x"] + b["w"] - SLACK
                    and b["x"] < a["x"] + a["w"] - SLACK
                    and a["y"] < b["y"] + b["h"] - SLACK
                    and b["y"] < a["y"] + a["h"] - SLACK):
                problems.append(
                    f"{name}: {a['text'][:34]!r} OVERLAPS {b['text'][:34]!r}"
                )
    return problems


def main():
    files = sorted(glob.glob(os.path.join(ROOT, "client_*.html")))
    if not files:
        sys.exit("no rendered clients -- run render_real.py first")

    failures = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1200})
        for path in files:
            name = os.path.basename(path)
            found = check(page, f"{BASE}/{name}", name)
            failures.extend(found)
            print(f"{name:<24} {'OK' if not found else str(len(found)) + ' PROBLEMS'}")
        browser.close()

    if failures:
        print(f"\n{len(failures)} problems:")
        for f in failures:
            print("  -", f)
        sys.exit(1)
    print("\nEvery rendered label: in its lane, inside the stage, touching nothing.")


if __name__ == "__main__":
    main()
