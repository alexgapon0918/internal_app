"""None-safe person name formatting for UI labels and browser tabs."""

import logging
import re
import unicodedata

logger = logging.getLogger(__name__)


def display_name(person, *, fallback=None):
    """Join first/last for a Users row or dict-like stub.

    Production name columns are NOT NULL but are often blank strings; a raw
    template "{{ first }} {{ last }}" then renders as a truthy " ", and a
    Python None in either field stringifies as the literal text "None".
    Strip and drop empty parts before joining.

    When the joined name is empty:
    - if fallback is passed (including ""), return it
    - else return "Co-borrower #<user_id>" when an id is available
    - else return ""
    """
    if person is None:
        return "" if fallback is None else fallback

    if isinstance(person, dict):
        first = person.get("first_name")
        last = person.get("last_name")
        user_id = person.get("user_id")
    else:
        first = getattr(person, "first_name", None)
        last = getattr(person, "last_name", None)
        user_id = getattr(person, "user_id", None)

    name = " ".join(
        part
        for part in ((first or "").strip(), (last or "").strip())
        if part
    )
    if name:
        return name
    if fallback is not None:
        return fallback
    if user_id is not None:
        return f"Co-borrower #{user_id}"
    return ""


# --- Names the soft-pull vendor will accept ---------------------------------
#
# EXSTNGIMPL-376. Pre-Fi validates names against [a-zA-Z '\-] and answers a
# violation with "First name contains illegal characters. Requires regex ...",
# which client.py surfaces to the rep verbatim. Reps reported the error on
# names that look entirely valid, and the stored data shows why:
#
#     'Cecelie\u2060'  a WORD JOINER -- invisible on screen
#     'PORFIRIO/TUBENS'    two people in one field (345 rows)
#     'alex_test2'         test accounts (6 rows)
#
# The first kind is the reported bug: nothing is visibly wrong, so the rep
# reads the message as nonsense. Those characters are normalised away here,
# silently, because "Cecelie" IS the name -- there is nothing for a rep to
# correct. The second kind is genuinely not a single name and still fails, but
# with words instead of a regex.


#: What the vendor accepts. Kept as the literal class from the ticket.
#: Anchored with \Z, not $: $ also matches just before a trailing newline,
#: so "Ann\n" satisfied the pattern. The normaliser strips newlines before
#: this is reached, but the constant is importable and should not hand a
#: caller that surprise.
VENDOR_NAME_RE = re.compile(r"^[a-zA-Z '\-]+\Z")

#: Characters that LOOK like the permitted ones. A smart apostrophe arrives
#: whenever a name is pasted from Word, Outlook or a phone keyboard, and the
#: dashes from the same places; none survives an ASCII-only regex.
_LOOKALIKES = {
    "’": "'", "‘": "'", "ʼ": "'", "´": "'", "`": "'",
    "′": "'", "＇": "'",
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
    "―": "-", "−": "-", "－": "-",
    # Written as escapes on purpose: these are invisible in an editor and
    # in review, which is exactly the bug this module exists for.
    "\u00a0": " ", "\u2007": " ", "\u202f": " ", "\u3000": " ",
}

#: Variation selectors. Category Mn, but combining class 0, so the accent pass
#: below does not remove them and an emoji-style selector would ride along on
#: an otherwise clean name.
#: Unicode's Default_Ignorable_Code_Point property, written out as ranges.
#: This is the property that actually names "renders as nothing": it is what
#: covers COMBINING GRAPHEME JOINER, the Mongolian free variation selectors,
#: the Hangul fillers, the Khmer inherent vowels and the variation selectors,
#: none of which are Cf and all of which rode through an earlier version of
#: this module that tested the category instead. Python exposes no API for the
#: property, so the ranges are transcribed from UCD DerivedCoreProperties.
_DEFAULT_IGNORABLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C),
    (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F),
    (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F),
    (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)

#: Not default-ignorable -- it is a printing character -- but what it prints is
#: nothing. A braille cell with no dots raised is a blank the size of a letter.
_BLANK_BUT_PRINTING = frozenset({0x2800})


def _is_invisible(ch):
    """True for characters that carry no glyph and no meaning in a name.

    Two earlier versions of this got the boundary wrong in the same way, by
    naming members instead of the set. First a hand-written list of nine code
    points; then General_Category Cf, which is better but still not the
    property being reached for -- U+034F, U+180B..180D, U+115F, U+1160,
    U+3164, U+FFA0 and U+17B4..17B5 are Mn or Lo, carry no glyph, and sailed
    through it.

    Default_Ignorable_Code_Point IS that property, so it is what is tested
    here. Cf stays as well: it is not a subset (U+0600 ARABIC NUMBER SIGN is
    Cf and not ignorable) and a formatting character has no place in a name
    either way.

    Control characters go too, EXCEPT the whitespace ones: a tab between
    forenames is a separator, and dropping it outright would weld "Ann\tMarie"
    into "AnnMarie". Those are left for the whitespace collapse.
    """
    code_point = ord(ch)
    category = unicodedata.category(ch)
    if category == "Cf":
        return True
    if category == "Cc" and not ch.isspace():
        return True
    if code_point in _BLANK_BUT_PRINTING:
        return True
    return any(low <= code_point <= high for low, high in _DEFAULT_IGNORABLE)


#: Latin letters whose Unicode name does not carry the base letter, so the
#: rule below cannot derive it. Small and closed: these are the letters that
#: are not "X with something", they are their own thing.
#: Latin letters whose Unicode name does not carry the base letter, so the
#: rule below cannot derive it. Each gives (lower, upper); which one is used
#: depends on the word, not on the letter -- ÞÓR is THOR, not ThOR.
_LATIN_SPECIALS = {
    "\u00df": ("ss", "SS"), "\u1e9e": ("ss", "SS"),   # sharp s
    "\u00fe": ("th", "TH"), "\u00de": ("th", "TH"),   # thorn
    "\u00f0": ("d", "D"), "\u00d0": ("d", "D"),       # eth
    "\u0131": ("i", "I"), "\u0130": ("i", "I"),       # dotless i / dotted I
    "\u014b": ("n", "N"), "\u014a": ("n", "N"),       # eng
    "\u0259": ("e", "E"), "\u018f": ("e", "E"),       # schwa
    "\u0127": ("h", "H"), "\u0126": ("h", "H"),       # h with stroke
    "\u0111": ("d", "D"), "\u0110": ("d", "D"),       # d with stroke
}

#: How a word is cased, which is what decides a multi-letter expansion.
UPPER, TITLE, LOWER = "UPPER", "TITLE", "LOWER"

#: "LATIN SMALL LETTER O WITH STROKE" -> o. The base letter is in the name, so
#: it can be read off rather than tabulated. Requiring the name to be exactly
#: "LATIN <case> LETTER|LIGATURE <letters>" with an optional " WITH ..." keeps
#: this from firing on names like "LATIN SMALL LETTER TURNED A", where the
#: word after LETTER is not the base letter at all.
_LATIN_NAME_RE = re.compile(
    r"LATIN (CAPITAL|SMALL) (?:LETTER|LIGATURE) ([A-Z]{1,2})(?: WITH .*)?\Z"
)


def _word_case(characters, index):
    """How the word around characters[index] is cased.

    Looking only at the NEXT character got this wrong twice over: \u00c6 at the end
    of BJ\u00c6 had no next character and was title-cased to BJAe, and \u00de in \u00de\u00d3R was
    hard-coded to "Th" and gave ThOR. The word is what decides.
    """
    start = index
    while start > 0 and characters[start - 1] not in " -'":
        start -= 1
    stop = index
    while stop + 1 < len(characters) and characters[stop + 1] not in " -'":
        stop += 1

    others = [
        ch
        for position, ch in enumerate(characters[start : stop + 1], start=start)
        if position != index and ch.isalpha() and ch.lower() != ch.upper()
    ]
    if others and all(ch.isupper() for ch in others):
        return UPPER
    if not others:
        # A word of one letter: follow the letter's own case.
        return UPPER if characters[index].isupper() else LOWER
    return TITLE if characters[index].isupper() else LOWER


def _latin_to_ascii(ch, case=TITLE):
    """Best-effort ASCII for a Latin letter NFKD could not decompose.

    NFKD only splits a letter that is *composed* of a base and a combining
    mark, so it handles Jos\u00e9 and Mu\u00f1oz but not \u0141ukasz, S\u00f8ren, Strau\u00df,
    \u00c6gir or \u0110or\u0111e -- those are single code points with no decomposition,
    and they were reaching the vendor unchanged and being refused.

    `case` says how the surrounding word is written, because a two-letter
    expansion has to agree with it: \u00c6gir is Aegir, \u00c6GIR is AEGIR, and Strau\u00df
    is Strauss while STRAU\u00df is STRAUSS.

    Anything this cannot resolve is returned untouched and is then refused by
    describe_name_problem with a message naming the character, which is the
    honest outcome: better to say so than to invent a letter.
    """
    special = _LATIN_SPECIALS.get(ch)
    if special is not None:
        lower, upper = special
        if case == UPPER:
            return upper
        if case == LOWER:
            return lower
        return lower.capitalize()

    match = _LATIN_NAME_RE.fullmatch(unicodedata.name(ch, ""))
    if not match:
        return ch
    base = match.group(2)
    if case == UPPER:
        return base
    if case == LOWER:
        return base.lower()
    return base if len(base) == 1 else base.capitalize()


def _decompose_letters(text):
    """NFKD, but only where the character is a letter.

    Compatibility decomposition is what turns fullwidth \uff21 into A and the \ufb01
    ligature into "fi", both of which a name wants. Applied to everything it
    also turns \u2122 into TM, \u2120 into SM and \u2121 into TEL -- so "Ann\u2122" reached
    the vendor as "AnnTM" and was accepted. That is the module inventing
    letters out of a symbol, which is the one thing vendor_safe_name says it
    will not do: anything it cannot resolve is meant to be refused by name.

    Letters decompose; everything else is left exactly as it arrived, to be
    judged by describe_name_problem.
    """
    out = []
    for ch in text:
        if unicodedata.category(ch).startswith(("L", "M")):
            out.append(unicodedata.normalize("NFKD", ch))
        else:
            out.append(ch)
    return "".join(out)


def vendor_safe_name(value):
    """A name the soft-pull vendor will accept, or as close as is honest.

    Three passes, in order:

    1. Strip invisibles by Unicode category, not by a list. A WORD JOINER
       is not part of anybody's name, and neither is any of its siblings.
    2. Fold look-alike punctuation to ASCII, so O'Brien survives a paste from
       Word and Mary-Anne survives an en dash.
    3. Decompose accents and drop the combining marks: José -> Jose. This
       is a transliteration, not a correction -- the vendor's rule has no room
       for accented letters, and dropping the accent keeps the match usable
       where refusing the name outright would lose the client entirely.

    Whitespace is collapsed and trimmed last, because steps 1 and 2 can leave
    doubled or edge spaces behind.

    Returns "" for empty input. Characters with no ASCII equivalent survive
    this untouched and are caught by describe_name_problem().
    """
    if not value:
        return ""
    text = "".join(ch for ch in str(value) if not _is_invisible(ch))
    text = "".join(_LOOKALIKES.get(ch, ch) for ch in text)
    text = "".join(
        ch
        for ch in _decompose_letters(text)
        if not unicodedata.combining(ch)
    )
    characters = list(text)
    folded = []
    for index, ch in enumerate(characters):
        if ord(ch) <= 127:
            folded.append(ch)
            continue
        folded.append(_latin_to_ascii(ch, _word_case(characters, index)))
    text = "".join(folded)
    return re.sub(r"\s+", " ", text).strip()


#: Characters that read badly when simply quoted. repr() rendered a double
#: quote as '"""' and a backslash as '"\\\\"', which is noise to a rep.
_CHARACTER_NAMES = {
    '"': "a double quote",
    "\\": "a backslash",
    "'": "an apostrophe",
    "`": "a backtick",
}


def _name_character(ch):
    """One offending character, in something a rep can read out loud."""
    named = _CHARACTER_NAMES.get(ch)
    if named:
        return named
    if not ch.isprintable() or ch.isspace():
        # No glyph to show, so name it instead of printing a blank pair of
        # quotes.
        return unicodedata.name(ch, f"U+{ord(ch):04X}").lower()
    return f'"{ch}"'


def describe_name_problem(value, *, label="First name"):
    """Why the vendor will refuse this name, in words, or None if it will not.

    Call with the ALREADY-normalised name. The message names the characters
    rather than quoting the pattern: a rep cannot act on
    "Requires regex [a-zA-Z '\\-]+" but can act on "remove the / character".
    """
    if not value:
        return f"{label} is required."
    if VENDOR_NAME_RE.match(value):
        return None

    offenders = sorted({ch for ch in value if not re.match(r"[a-zA-Z '\-]", ch)})
    shown = ", ".join(_name_character(ch) for ch in offenders)
    if "/" in offenders and len(offenders) == 1:
        # 345 rows in production. Two people in one field is not a typo, so
        # say what to do about it.
        return (
            f"{label} looks like two names in one field ({value}). "
            f"Enter a single person's name."
        )
    return (
        f"{label} can only contain letters, spaces, apostrophes and hyphens. "
        f"Remove: {shown}."
    )


#: Vendor name complaints, matched loosely because the wording varies and the
#: pattern itself has arrived garbled (the ticket quotes "Requires regex ...").
#: The spans are [^;\n]* rather than .* so a match cannot run from one error
#: into the next: the vendor returns a LIST, and joining it before matching let
#: "First name is required; Last name contains illegal characters" match as a
#: complaint about the FIRST name.
_VENDOR_NAME_COMPLAINT = re.compile(
    r"(first|last)\s*name[^;\n]*(illegal|invalid)[^;\n]*character", re.I
)


def _rewrite_one_vendor_error(text):
    match = _VENDOR_NAME_COMPLAINT.search(text)
    if not match:
        return text
    which = match.group(1).capitalize()
    # The rep gets words, but the vendor's own text is what tells us their
    # rule has moved. Dropping it left nothing to debug the next change with,
    # so it goes to the log rather than into the message.
    logger.warning("Soft pull refused a name; vendor said: %s", text)
    return (
        f"{which} name was refused by the soft pull service: it accepts only "
        f"letters, spaces, apostrophes and hyphens. Check the name on the "
        f"client record for stray characters."
    )


def readable_vendor_error(message):
    """The soft-pull vendor's errors, in words a rep can act on.

    EXSTNGIMPL-376's last acceptance criterion. Only name complaints are
    rewritten; everything else the vendor says is passed through untouched,
    because a rep losing a real message is worse than reading an awkward one.

    Takes the vendor's Errors list, and rewrites each entry separately. It
    previously took the entries already joined with "; ", which lost every
    other error in the list -- a name complaint alongside "SSN is required"
    returned the name message alone, and the rep never learned about the SSN.
    A string is still accepted, and is treated as one error.
    """
    if not message:
        return message
    if isinstance(message, str):
        # A caller that joined the list before calling. Rewriting the string
        # whole replaced every other error in it with the name message -- a
        # name complaint alongside "SSN is required" returned the name message
        # alone. Split on the separator the client joins with and rewrite each
        # piece, so nothing is lost whichever way the errors arrive.
        return "; ".join(
            _rewrite_one_vendor_error(part) for part in message.split("; ")
        )
    items = [str(m) for m in message if m]
    if not items:
        return ""
    return "; ".join(_rewrite_one_vendor_error(item) for item in items)
