"""Ground truth for the shipped webfonts: measure them in a real browser.

`build_webfonts.py` asserting something about a table it just wrote proves
nothing about what a browser does with the file. This loads the actual
woff2 over http and measures what renders.

Two things are checked per weight:

  1. The face loads and is the real Object Sans, not a fallback.
  2. `font-variant-numeric: tabular-nums` does NOTHING.

The second one is the point. Object Sans has proportional figures only, and
a previous pass synthesised a `tnum` for it to satisfy design system §21.2.
The result was unreadable -- `1` is 419/1000 em against `0` at 733, so every
`1` floated in a pocket of air and `$611,364` rendered as `$61 1,364`. It was
also reachable by stylesheets nobody had touched: `elementix.css` and
`household.css` both declare `tabular-nums` already, and those declarations
switched themselves on the moment the feature existed.

So the absence of that feature is now a property worth defending, and this
is what defends it. If someone re-adds a synthesised `tnum`, this fails.

Requires a static server rooted at the repo:

    python -m http.server 8781
    python scripts/fonts/check_webfonts.py

Exits non-zero on any failure.
"""

import os
import pathlib
import sys

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir))
FONT_DIR = os.path.join(ROOT, "static", "fonts")

WEIGHTS = {"Regular": 400, "Medium": 500, "Bold": 700, "Heavy": 800}
EM = 400  # measure big; rounding error divides away

PAGE = """
<meta charset="utf-8">
<style>
  {faces}
  body {{ margin: 0 }}
  span {{ font-family: "Object Sans"; font-size: {em}px; white-space: pre }}
  .tab {{ font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1 }}
</style>
<div id="out"></div>
"""


def main():
    faces = "\n".join(
        '@font-face{{font-family:"Object Sans";'
        'src:url("ObjectSans-{name}.woff2") format("woff2");'
        "font-weight:{w};font-style:normal;font-display:block}}".format(
            name=name, w=weight
        )
        for name, weight in WEIGHTS.items()
    )

    # A real file over http. `set_content` leaves the document on an opaque
    # about:blank origin, which silently refuses every font and measures the
    # FALLBACK instead -- and a fallback measures perfectly tabular, so the
    # check would pass while testing nothing.
    probe = os.path.join(FONT_DIR, "_probe.html")
    with open(probe, "w", encoding="utf-8") as fh:
        fh.write(PAGE.format(faces=faces, em=EM))

    base = os.environ.get("FONT_BASE", "http://127.0.0.1:8781")
    failures = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.goto(f"{base}/static/fonts/_probe.html")
            missing = page.evaluate(
                """async (weights) => {
                    await Promise.all(weights.map(
                      w => document.fonts.load(`${w} 400px "Object Sans"`)));
                    await document.fonts.ready;
                    return weights.filter(
                      w => !document.fonts.check(`${w} 400px "Object Sans"`));
                }""",
                list(WEIGHTS.values()),
            )
            if missing:
                sys.exit(f"Object Sans weights {missing} did not load")

            for name, weight in WEIGHTS.items():
                measured = page.evaluate(
                    """([weight, em]) => {
                        const out = document.getElementById('out');
                        const read = (cls) => '0123456789'.split('').map(d => {
                            out.innerHTML = `<span class="${cls}" ` +
                              `style="font-weight:${weight}">${d}</span>`;
                            return out.firstChild.getBoundingClientRect().width / em;
                        });
                        return {asked: read('tab'), plain: read('')};
                    }""",
                    [weight, EM],
                )
                asked, plain = measured["asked"], measured["plain"]
                spread = max(plain) / min(plain)

                if max(abs(a - b) for a, b in zip(asked, plain)) > 0.002:
                    failures.append(
                        f"{name}: asking for tabular-nums CHANGED the figures. "
                        f"A synthesised tnum is back in the font; see "
                        f"build_webfonts.py for why it must not be."
                    )
                if spread < 1.4:
                    failures.append(
                        f"{name}: figures are not proportional ({spread:.2f}x "
                        f"spread) -- this is not the stock Object Sans"
                    )
                print(
                    f"{name:<8} figures {min(plain):.4f}-{max(plain):.4f} em "
                    f"({spread:.2f}x), and tabular-nums is correctly inert"
                )
            browser.close()
    finally:
        os.remove(probe)

    if failures:
        print("\nFAILED:")
        for f in failures:
            print("  -", f)
        sys.exit(1)
    print("\nShipped webfonts are the stock Object Sans, with no tabular figures.")


if __name__ == "__main__":
    main()
