"""Drive the page's own Download PDF button and inspect what comes out.

The PDF is produced by html2pdf in the BROWSER, so nothing server side can
tell you whether it is right. It has to be clicked and read back.

That gap is how two defects reached a rep's desk: html2canvas rasterises the
DOM onto a canvas, and a canvas has no `font-variant-numeric`, so the
tabular figures the page asks for are measured WITH the feature and drawn
WITHOUT it. The positions drift, and the drift shows up as gaps inside money
("$227, 000", "8 Oct 201 6"). The same pass also clipped the left edge off
every page.

Usage, from the repo root with a client rendered by render_real.py:

    python -m http.server 8779
    python scripts/property_timeline/check_pdf.py 2

Writes pdf_<id>.pdf plus a PNG per page, and reports what it finds.
"""
import os
import sys

import fitz
from playwright.sync_api import sync_playwright

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))
BASE = os.environ.get("TIMELINE_BASE", "http://127.0.0.1:8779")

# Strings that must survive the round trip intact. A gap inside any of them
# means the canvas lost the font feature the layout was measured with.
GAP_MARKERS = (", 0", ", 1", ", 9", "1 6", "0 1", ". 7", "1 1", "7 5")


def grab(uid):
    url = f"{BASE}/client_{uid}.html"
    out = os.path.join(ROOT, f"pdf_{uid}.pdf")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1512, "height": 950})
        page.goto(url, wait_until="networkidle")
        page.wait_for_timeout(900)
        with page.expect_download(timeout=120_000) as dl:
            page.click("#downloadPdf")
        dl.value.save_as(out)
        browser.close()
    return out


def inspect(path, uid):
    """Blank pages are a defect and are mechanically detectable."""
    import numpy as np

    doc = fitz.open(path)
    problems = []
    print(f"{os.path.basename(path)}: {doc.page_count} pages")
    for i, page in enumerate(doc):
        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
        png = os.path.join(ROOT, f"pdf_{uid}_p{i+1}.png")
        pix.save(png)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
            pix.height, pix.width, pix.n)
        inked = (arr[:, :, :3].min(axis=2) < 245).mean()
        if inked == 0:
            problems.append(f"client {uid}: page {i+1} is blank")
        print(f"   page {i+1}: ink {inked * 100:5.2f}% -> {os.path.basename(png)}")
    doc.close()
    return problems


# Whether a section is sliced across a page boundary cannot be read back out
# of a rasterised PDF -- a sliced card and a card that simply ends at the
# boundary put ink in exactly the same place. So this is checked where it is
# decidable: on html2pdf's own clone, which is the thing that gets sliced.
#
# The horizontal half is decidable there too, and has to be checked there,
# because the clone is laid out at the PAGE's inner width -- about 270px
# narrower than this page. Anything wider than the canvas is not clipped or
# scaled on the way into the PDF, it is simply absent: for a while that was
# 215px of EVERY rail, which cost the tail of the spine, the last year tick
# and the TODAY flag on every client, and sliced a whole label in half on
# any client whose last event landed late.
INVARIANT = """async () => {
    const el = document.getElementById('timeline-page');
    el.classList.add('pdf-capture');
    const worker = html2pdf().set({
        margin: 10, html2canvas: {scale: 1}, pagebreak: {mode: []},
        jsPDF: {unit: 'mm', format: 'letter', orientation: 'landscape'}
    }).from(el);
    await worker.toContainer();
    const container = worker.prop.container;
    const clone = container.querySelector('#timeline-page');
    const pageH = worker.prop.pageSize.inner.px.height;
    const cbox = container.getBoundingClientRect();
    const W = cbox.width;
    const top = clone.getBoundingClientRect().top;
    // Same preparation the download handler performs: pin the svg's width
    // from the CLONE (html2canvas serialises the svg rather than laying it
    // out, so the percentages inside need a viewport), then paginate.
    const svg = clone.querySelector('svg.rail');
    if (svg) svg.setAttribute('width', Math.round(svg.getBoundingClientRect().width));
    clone.querySelectorAll('.block').forEach(function (b) {
        const bb = b.getBoundingClientRect();
        const start = bb.top - top;
        const pageEnd = (Math.floor(start / pageH) + 1) * pageH;
        if (start + bb.height <= pageEnd || bb.height > pageH) return;
        const sp = document.createElement('div');
        sp.style.height = (pageEnd - start) + 'px';
        b.parentNode.insertBefore(sp, b);
    });
    // Now assert it held.
    const bad = [];
    clone.querySelectorAll('.block').forEach(function (b) {
        const bb = b.getBoundingClientRect();
        const start = bb.top - top, end = start + bb.height;
        if (bb.height > pageH) { bad.push('a section is taller than a page'); return; }
        if (Math.floor(start / pageH) !== Math.floor((end - 1) / pageH)) {
            bad.push('a section straddles a page boundary (' +
                     Math.round(start) + '..' + Math.round(end) + ')');
        }
    });
    // The header is one flex row, not two. Two items on the same flex line
    // always overlap vertically; on separate lines they cannot. Wrapped,
    // the stamp drops below the name and, as the only item on that line,
    // goes hard left while still right-aligning its own text -- a ragged
    // indented block where a dateline should be. It takes a long name AND a
    // long address, so it misses most clients and lands on some.
    const head = clone.querySelector('.record-head');
    if (head && head.children.length > 1) {
        const a = head.children[0].getBoundingClientRect();
        const b = head.children[head.children.length - 1].getBoundingClientRect();
        if (Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) <= 0.5) {
            bad.push('the record header wrapped onto two lines');
        }
    }
    // Nothing may reach past either edge of the canvas.
    clone.querySelectorAll('.record-head, .rail-stage, .tl-label, table.facts').forEach(function (n) {
        const b = n.getBoundingClientRect();
        const l = b.left - cbox.left, r = b.right - cbox.left;
        if (l < -0.5 || r > W + 0.5) {
            bad.push('off the canvas (' + Math.round(l) + '..' + Math.round(r) +
                     ' of ' + Math.round(W) + '): ' +
                     (n.innerText || n.className).replace(/\\s+/g, ' ').slice(0, 40));
        }
    });
    // No two rail labels may share a pixel. This is what the lane width is
    // FOR, and narrowing the rail is exactly what could break it.
    const labels = [].slice.call(clone.querySelectorAll('.tl-label')).map(function (n) {
        const b = n.getBoundingClientRect();
        return {t: (n.innerText || '').replace(/\\s+/g, ' ').slice(0, 30), b: b};
    });
    for (let i = 0; i < labels.length; i++) {
        for (let j = i + 1; j < labels.length; j++) {
            const a = labels[i].b, c = labels[j].b;
            if (Math.min(a.right, c.right) - Math.max(a.left, c.left) > 0.5 &&
                Math.min(a.bottom, c.bottom) - Math.max(a.top, c.top) > 0.5) {
                bad.push('two rail labels overlap: ' + labels[i].t + ' / ' + labels[j].t);
            }
        }
    }
    // Same for the facts table, where a long lender name held to one line in
    // a fixed column paints over the source beside it and the verdict after
    // it -- 123px of it on a real client, on a page whose rail was perfect.
    const rng = document.createRange();
    clone.querySelectorAll('table.facts tr').forEach(function (tr) {
        let prev = null;
        tr.querySelectorAll('td, th').forEach(function (td) {
            if (!td.firstChild) { prev = null; return; }
            rng.selectNodeContents(td);
            const r = rng.getBoundingClientRect();
            if (!r.width) { prev = null; return; }
            if (prev && prev.right > r.left + 0.5) {
                bad.push('facts cells overlap by ' + Math.round(prev.right - r.left) +
                         'px: ' + prev.txt + ' / ' + td.innerText.trim());
            }
            prev = {right: r.right, txt: td.innerText.trim()};
        });
    });
    container.remove();
    el.classList.remove('pdf-capture');
    return bad;
}"""


def check_invariant(page, url, uid):
    page.goto(url, wait_until="networkidle")
    page.wait_for_timeout(700)
    return [f"client {uid}: {b}" for b in page.evaluate(INVARIANT)]


def main():
    uids = sys.argv[1:] or ["2"]
    problems = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1512, "height": 950})
        for uid in uids:
            problems += check_invariant(page, f"{BASE}/client_{uid}.html", uid)
        browser.close()
    for uid in uids:
        problems += inspect(grab(uid), uid)

    if problems:
        print(f"\n{len(problems)} problems:")
        for prob in problems:
            print("  -", prob)
        sys.exit(1)
    print("\nNo blank pages, and no section split across a page boundary.")
    print("Still worth an eye on the PNGs: clipped edges, gaps inside figures,")
    print("and whether the on-screen-only controls leaked in.")


if __name__ == "__main__":
    main()
