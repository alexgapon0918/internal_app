"""Convert the shipped Object Sans TTFs to woff2 for the web.

    python scripts/fonts/build_webfonts.py

Reads  static/fonts/ObjectSans-<Weight>.ttf
Writes static/fonts/ObjectSans-<Weight>.woff2

Byte-for-byte the same outlines, metrics and OpenType features as the TTF --
only the container changes. About a quarter of the size (40 KB against
160 KB), which matters because the property timeline's geometry assumes this
face and preloads it.

WHY THERE ARE NO TABULAR FIGURES HERE
-------------------------------------
There was a version of this script that added one, and it shipped, and it
was wrong. Recording that so nobody spends the day rediscovering it.

Object Sans has proportional figures only: ten different digit advances, no
`tnum`, and no tabular alternate set (`ss01`/`ss02` map digits to arrows;
`ss03` is Cyrillic). Design system §21.2 asks for tabular figures, so the
obvious move is to synthesise them -- re-space the digits onto one advance
and register a `tnum` feature. That works mechanically and it is what this
script used to do.

It is unusable in this typeface. The only sane common advance is the `0`
width, because `0` is the widest figure, and `1` is **419 against 733** --
so every `1` ends up floating in a 314/1000 em pocket of air:

    tabular            proportional
    $61 1,364          $611,364
    1 1 Sep 2003       11 Sep 2003
    $1,1 24,000        $1,124,000
    5.7 5%             5.75%

A reader sees that as a broken number, not an aligned column, and the
alignment it buys is marginal: the money columns are right-aligned, so their
right edges line up either way. Type designers solve this by REDRAWING the
`1` with a flag and foot serifs so it fills the tabular width. Re-spacing
cannot substitute for that, and nothing here should pretend otherwise.

Two further reasons not to leave the feature in the file even unused:
`static/css/elementix.css` and `static/css/household.css` already declare
`font-variant-numeric: tabular-nums`. Those declarations are no-ops against
the stock font -- and the moment a `tnum` exists they switch on by
themselves, putting the same gaps on pages nobody was looking at. A feature
present in the font is a feature any stylesheet can reach.

So: if tabular figures are wanted, the fix is a redrawn `1` from whoever
owns the typeface, not a re-spaced one from here. `check_webfonts.py`
asserts the feature is absent so it cannot come back by accident.
"""

import os
import sys

from fontTools.ttLib import TTFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(HERE, os.pardir, os.pardir, "static", "fonts")

WEIGHTS = ("Regular", "Medium", "Bold", "Heavy")


def build(weight):
    src = os.path.join(FONT_DIR, f"ObjectSans-{weight}.ttf")
    dst = os.path.join(FONT_DIR, f"ObjectSans-{weight}.woff2")

    font = TTFont(src)
    features = sorted(
        {r.FeatureTag for r in font["GSUB"].table.FeatureList.FeatureRecord}
    )
    assert "tnum" not in features, (
        f"{src} carries a tnum feature. The shipped font must not -- see this "
        f"script's docstring."
    )

    font.flavor = "woff2"
    font.save(dst)

    print(
        f"{weight:<8} {os.path.getsize(src) / 1024:>5.0f} KB ttf -> "
        f"{os.path.getsize(dst) / 1024:>4.0f} KB woff2 | features {features}"
    )
    return dst


def main():
    if not os.path.isdir(FONT_DIR):
        sys.exit(f"no font directory at {FONT_DIR}")
    for weight in WEIGHTS:
        build(weight)


if __name__ == "__main__":
    main()
