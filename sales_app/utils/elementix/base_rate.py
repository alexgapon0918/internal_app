"""The indicative base rate a rep quotes an investor found in the feed.

EXSTNGIMPL-322 opened in August with one unanswered question: these investors
borrow business-purpose through an LLC, and we originate consumer refis, so
what does a rep actually sell them? The answer, settled on 2026-09-28, is that
we BROKER it -- both sheets below are headed "FOR WHOLESALE AND LOAN BROKER
USE ONLY".

The method is George's, relayed by Salvador in comment 17410: **take the rate
whose base price is nearest 100, and ignore the loan-level adjustments.** With
two sheets, the quoted figure is the mean of the two par rates.

WHAT THIS NUMBER IS NOT
-----------------------
It is not a quote and it is not what any particular borrower gets. Each sheet
carries roughly forty loan-level price adjustments -- FICO, LTV, DSCR band,
purpose, loan size, prepay term, state tier -- and none of them are applied
here. Because a strong file earns positive adjustments, it prices BELOW this
headline; a weak file prices above it. Label it on screen as a base rate, with
its date, and never as a borrower's rate.

It is also not derived from Elementix data. The vendor feed carries no
interest rate at all, which is why this package produces no DSCR ratio (see
`vesting.py`). This figure comes from our own lenders' sheets, so the package's
FCRA restriction -- nothing from the vendor may factor into a pricing decision
-- is not in play: there is no vendor input to it.

KEEPING IT CURRENT
------------------
Both sheets are reissued continuously; HomeXpress stamps an effective time to
the minute. The ladders are hand-entered from the files Salvador shared rather
than fetched, because no lender here offers a feed. When new sheets arrive,
replace the two ladders and `AS_OF` and every derived figure follows. The page
shows `AS_OF` precisely so a stale number is visibly stale.

Sources, both dated 2026-09-28:
  * `HomeXpress_Rate_Sheets_09.28.2026.pdf` p.4, "Business Purpose --
    Loan To Value Non-Owner Occupied ONLY", 30-day lock column.
  * `NonQM-WS-Ratesheet-09.28.2026-V1.0.xlsm`, `DSCR` tab, 30-day lock,
    "DSCR LoanStream" column. Carries a "September Special -- 25 Bps"
    banner, so this ladder includes a promotional improvement.

Pure: no I/O, no vendor call, no credit spent.
"""

from datetime import date
from decimal import Decimal

# The price a rung must sit nearest to. 100.000 is par: no points charged to
# the borrower and no credit paid to us.
PAR = Decimal("100")

AS_OF = date(2026, 9, 28)

# Named so nobody applies it to the consumer refi book, which is ~215k of the
# ~225k clients and is priced from an entirely different sheet.
PRODUCT = "DSCR / business purpose, non-owner occupied"

# (rate, base price at a 30-day lock). Transcribed from the sheets named
# above; the two rungs either side of par were additionally confirmed against
# the screenshots Salvador attached to EXSTNGIMPL-322 (attachments 14187/14188),
# which highlight the winning row on each sheet.
_HOMEXPRESS_LADDER = (
    (Decimal("6.750"), Decimal("97.113")),
    (Decimal("6.875"), Decimal("97.613")),
    (Decimal("6.990"), Decimal("98.113")),
    (Decimal("7.125"), Decimal("98.613")),
    (Decimal("7.250"), Decimal("99.113")),
    (Decimal("7.375"), Decimal("99.538")),
    (Decimal("7.500"), Decimal("99.913")),
    (Decimal("7.625"), Decimal("100.288")),
    (Decimal("7.750"), Decimal("100.663")),
    (Decimal("7.875"), Decimal("100.913")),
    (Decimal("7.990"), Decimal("101.163")),
    (Decimal("8.125"), Decimal("101.413")),
    (Decimal("8.250"), Decimal("101.663")),
    (Decimal("8.375"), Decimal("101.913")),
    (Decimal("8.500"), Decimal("102.163")),
    (Decimal("8.625"), Decimal("102.413")),
    (Decimal("8.750"), Decimal("102.538")),
    (Decimal("8.875"), Decimal("102.663")),
    (Decimal("8.990"), Decimal("102.788")),
    (Decimal("9.125"), Decimal("102.913")),
    (Decimal("9.250"), Decimal("103.038")),
    (Decimal("9.375"), Decimal("103.163")),
)

_LOANSTREAM_LADDER = (
    (Decimal("6.375"), Decimal("96.351")),
    (Decimal("6.499"), Decimal("96.913")),
    (Decimal("6.625"), Decimal("97.413")),
    (Decimal("6.750"), Decimal("97.913")),
    (Decimal("6.875"), Decimal("98.413")),
    (Decimal("6.999"), Decimal("98.913")),
    (Decimal("7.125"), Decimal("99.413")),
    (Decimal("7.250"), Decimal("99.913")),
    (Decimal("7.375"), Decimal("100.288")),
    (Decimal("7.499"), Decimal("100.663")),
    (Decimal("7.625"), Decimal("101.038")),
    (Decimal("7.750"), Decimal("101.413")),
    (Decimal("7.875"), Decimal("101.726")),
    (Decimal("7.999"), Decimal("102.038")),
    (Decimal("8.125"), Decimal("102.351")),
    (Decimal("8.250"), Decimal("102.663")),
    (Decimal("8.375"), Decimal("102.976")),
    (Decimal("8.499"), Decimal("103.226")),
    (Decimal("8.625"), Decimal("103.476")),
    (Decimal("8.750"), Decimal("103.726")),
    (Decimal("8.875"), Decimal("103.976")),
    (Decimal("8.999"), Decimal("104.226")),
    (Decimal("9.125"), Decimal("104.476")),
    (Decimal("9.250"), Decimal("104.726")),
    (Decimal("9.375"), Decimal("104.976")),
    (Decimal("9.499"), Decimal("105.101")),
    (Decimal("9.625"), Decimal("105.226")),
    (Decimal("9.750"), Decimal("105.351")),
    (Decimal("9.875"), Decimal("105.476")),
)

SHEETS = (
    {
        "lender": "HomeXpress Mortgage",
        "sheet": "HomeXpress_Rate_Sheets_09.28.2026.pdf",
        "ladder": _HOMEXPRESS_LADDER,
        "note": "",
    },
    {
        "lender": "LoanStream Mortgage",
        "sheet": "NonQM-WS-Ratesheet-09.28.2026-V1.0.xlsm",
        "ladder": _LOANSTREAM_LADDER,
        "note": "includes a September special of 25bps",
    },
)


def sheet(lender: str) -> dict:
    """One lender's entry, by name. Raises KeyError rather than returning None:
    a caller asking for a lender we do not carry has a bug, and a silent None
    would surface as a blank rate on the page."""
    for entry in SHEETS:
        if entry["lender"] == lender:
            return entry
    raise KeyError(lender)


def par_rate(ladder):
    """The rate on `ladder` whose base price sits nearest par.

    Nearest in absolute terms, so a rung above par can win -- "the last rung
    priced under 100" is a different rule that happens to agree on both live
    sheets, and would be wrong on a sheet priced slightly differently.

    Ties go to the HIGHER rate: an indicative figure quoted a little high
    disappoints nobody, one quoted a little low does.
    """
    if not ladder:
        return None
    return max(ladder, key=lambda rung: (-abs(rung[1] - PAR), rung[0]))[0]


def blended_base_rate():
    """The mean of every sheet's par rate, to three decimals.

    A plain mean, because Salvador's instruction was to average them and we
    have no volume split between the two lenders to weight by.
    """
    pars = [par_rate(entry["ladder"]) for entry in SHEETS]
    pars = [p for p in pars if p is not None]
    if not pars:
        return None
    return (sum(pars) / len(pars)).quantize(Decimal("0.001"))


def base_rate_context() -> dict:
    """Everything a template needs to render the figure honestly.

    The per-sheet breakdown travels with the rate deliberately: a single
    blended number with no lenders and no date behind it is the kind of figure
    that ends up in a client's inbox six months stale.
    """
    return {
        "rate": blended_base_rate(),
        "as_of": AS_OF,
        "product": PRODUCT,
        "sheets": [
            {
                "lender": entry["lender"],
                "par_rate": par_rate(entry["ladder"]),
                "note": entry["note"],
            }
            for entry in SHEETS
        ],
    }
