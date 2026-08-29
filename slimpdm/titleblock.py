"""
What gets written into a drawing's title block at PDF time.

One value object rather than three arguments threaded through four layers, so
adding a fourth field later does not mean editing every signature between the
command line and `export_pdf`.

Every field this tool controls is written on **every** render, to a definite
value, and cleared when there is nothing to say. That is the whole design, and
it is not tidiness: measured on SC-0250, leaving them alone printed the blank
drawing's own placeholders -- `AAA` in the DRAWN row and `DDMONYYYY` beside it
-- which read as a real signature to whoever holds the paper. A blank field
reads as unreleased. A placeholder reads as released by somebody.

Nothing here touches the file on disk. `export_pdf` sets these in memory and
closes the drawing without saving.
"""

from __future__ import annotations

import re
from datetime import date
from typing import NamedTuple, Optional

# The format the blank drawings carry: 01AUG2026.
DATE_FMT = "%d%b%Y"
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
          "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
DDMONYYYY = re.compile(r"^(\d{2})(" + "|".join(MONTHS) + r")(\d{4})$")


def today() -> str:
    return date.today().strftime(DATE_FMT).upper()


def parse_date(value: str) -> str:
    """
    Normalize a release date to `DDMONYYYY`, or raise.

    Accepts what the two front ends actually produce: `2026-08-01` from an
    `<input type=date>`, and `01AUG2026` typed at the command line. Raising on
    anything else is deliberate -- a date silently misparsed prints a wrong
    release date onto every drawing in the build, and nothing downstream would
    ever question it.
    """
    v = (value or "").strip().upper()
    if not v:
        return ""
    if DDMONYYYY.match(v):
        d, mon, y = DDMONYYYY.match(v).groups()
        if not 1 <= int(d) <= 31:
            raise ValueError(f"not a day of the month: {value!r}")
        return f"{d}{mon}{y}"
    try:
        return date.fromisoformat(v.lower()).strftime(DATE_FMT).upper()
    except ValueError:
        raise ValueError(
            f"release date {value!r} is neither YYYY-MM-DD nor DDMONYYYY (01AUG2026)"
        ) from None


class Stamp(NamedTuple):
    """
    `by` is initials, `on` a `DDMONYYYY` date, `watermark` the overlay text.

    An empty `watermark` is the released case -- the drawings ship carrying
    "NOT RELEASED - NOT FOR PRODUCTION" and clearing it is what makes a PDF a
    release. Setting it to anything else stamps that text instead, which is for
    the builds that are not releases: PRELIMINARY, FOR QUOTE, and so on.
    """

    by: str = ""
    on: str = ""
    watermark: str = ""

    @classmethod
    def build(cls, by: str = "", on: str = "", watermark: str = "") -> "Stamp":
        """
        Normalize once, at the edge, so neither front end has to.

        The date defaults to today only when initials are given: an unstamped
        render has nothing to date, and filling one field of a signature block
        is worse than filling none.
        """
        who = (by or "").strip().upper()[:8]
        when = parse_date(on) if (on or "").strip() else (today() if who else "")
        return cls(by=who, on=when, watermark=(watermark or "").strip())

    def fields(self) -> tuple:
        """(property, value) for every title-block field, in write order."""
        return (
            ("WATERMARK", self.watermark),
            # Checking is a review a build has no way to know happened, so this
            # prints blank for someone to sign rather than carrying the
            # releaser's initials -- which is what it did under the InvenTree
            # macro, and they are different claims.
            ("CHECKED BY", ""),
            ("CHECKED DATE", ""),
            # The engineer's sign-off is the same claim as CHECKED and gets the
            # same treatment. It is cleared rather than ignored because the
            # value sitting in it is `-` beside `0000-00-00`, and a zeroed date
            # printed in a signature row reads as a filled field, not an empty
            # one. Measured on 73 drawings, every one of them holding exactly
            # that pair.
            ("ENGINEER", ""),
            ("ENGINEER CHECKED DATE", ""),
            # Drafted, drawn and released all take the same values: the release
            # IS the drawing event for this tree, and the older drawings have
            # no separate draftsman to credit.
            #
            # Three name sets because the drawings carry three. Counted over
            # all 130 in cad/: DRAFTED on 95, RELEASED on 35, DRAWN on NONE.
            # The two spellings partition the set exactly -- no drawing has
            # both -- so leaving DRAFTED out meant the older format printed
            # whatever date was baked into the file (02SEP2025, 20JAN2026,
            # 00MON0000) on every release, which is the bug this fixes.
            #
            # DRAWN is kept despite matching nothing today: `Set2` creates a
            # property that is absent, so an unused name costs one write into a
            # document that is closed without saving, while a missing one costs
            # a wrong date on paper.
            ("RELEASED BY", self.by),
            ("RELEASED DATE", self.on),
            ("DRAFTED BY", self.by),
            ("DRAFTED DATE", self.on),
            ("DRAWN BY", self.by),
            ("DRAWN DATE", self.on),
        )

    def describe(self) -> str:
        if not self.by:
            base = "unstamped (title block prints blank)"
        else:
            base = f"released by {self.by} on {self.on}"
        return base + (f", watermarked {self.watermark!r}" if self.watermark else "")


def coerce(value) -> Optional[Stamp]:
    """
    Accept a `Stamp`, a bare initials string, or nothing.

    The string form is what `--stamp` meant before this module existed, and
    accepting it keeps every old call site and every saved command line working
    rather than failing on a type nobody thinks about until it raises.
    """
    if value is None or value == "":
        return None
    if isinstance(value, Stamp):
        return value
    return Stamp.build(by=str(value))
