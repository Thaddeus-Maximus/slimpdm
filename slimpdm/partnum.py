"""
Part-number parsing.

Three conventions from the DECISIONS.md live here, and nowhere else:

  - version suffix is `.V5.`, parsed by splitting on the last `.` before the
    extension (hyphen is already meaningful inside part numbers, so `-V5` is
    ambiguous against a real PN like `SC-0036-30IN`)
  - underscore means "geometric representation" -- a modelling helper that is
    not a real part
  - a `-{n}{IN|MM|CM|FT}` tail means a length variant cut from raw stock
"""

import re
from typing import NamedTuple, Optional

VERSIONED_RE = re.compile(r"^(?P<pn>.+)\.V(?P<rev>\d+)$", re.IGNORECASE)
LENGTH_RE = re.compile(r"^(?P<stem>.+)-(?P<n>\d+(?:\.\d+)?)(?P<unit>IN|MM|CM|FT)$", re.IGNORECASE)
CUT_RE = re.compile(r"^(?P<stem>.+)-CUT(?P<n>\d+(?:\.\d+)?)(?P<unit>IN|MM|CM|FT)$", re.IGNORECASE)

# Feet per unit. Duplicated in schema.json for documentation; this is the
# authority at runtime.
#
# `M` is here for QUOTES and not for part numbers. A vendor sells an 89 m coil
# and that is what their invoice says, so `unit: m` has to be writable or the
# file records a conversion somebody did in their head; but `LENGTH_RE` keeps
# its own `IN|MM|CM|FT` alternation, so no part number ends in `-9M` and the
# ambiguity against `MM` never arises. The two sets are deliberately not the
# same set -- converting between them is the whole job.
FEET_PER = {"FT": 1.0, "IN": 1.0 / 12.0, "CM": 1.0 / 30.48, "MM": 1.0 / 304.8,
            "M": 1.0 / 0.3048}


class VersionedName(NamedTuple):
    pn: str
    rev: Optional[int]
    ext: str


def parse_versioned_filename(filename: str) -> VersionedName:
    """
    'SC-0036-30IN.V5.SLDPRT' -> ('SC-0036-30IN', 5, 'SLDPRT')
    'SC-0036-30IN.SLDPRT'    -> ('SC-0036-30IN', None, 'SLDPRT')

    Returns rev=None for a bare (working) filename.
    """
    stem, _, ext = filename.rpartition(".")
    if not stem:
        return VersionedName(filename, None, "")
    m = VERSIONED_RE.match(stem)
    if m:
        return VersionedName(m.group("pn"), int(m.group("rev")), ext)
    return VersionedName(stem, None, ext)


def is_geometric_rep(pn: str) -> bool:
    """Underscore is reserved for modelling helpers (SC-0036_INNER)."""
    return "_" in pn


def is_deprecated_cut(pn: str) -> bool:
    """`-CUT{n}{unit}` was dropped outright; check errors on it."""
    return CUT_RE.match(pn) is not None


class StockOf(NamedTuple):
    pn: str
    qty: float
    unit: str


def parse_length_variant(pn: str) -> Optional[StockOf]:
    """
    'SC-0036-30IN' -> StockOf('SC-0036', 2.5, 'ft')

    Length variants consume raw stock by the foot. Returns None for anything
    that isn't a length variant, including the deprecated -CUT form.
    """
    if is_deprecated_cut(pn):
        return None
    m = LENGTH_RE.match(pn)
    if not m:
        return None
    unit = m.group("unit").upper()
    qty = float(m.group("n")) * FEET_PER[unit]
    return StockOf(m.group("stem"), round(qty, 6), "ft")


def length_of(pn: str, config=None) -> Optional[StockOf]:
    """
    The stock and length a part is cut from, from its number or its CONFIG.

    `parse_length_variant` reads the part number and nothing else, which is
    right: the `-{n}{unit}` suffix is the convention and a number that says
    `-18FT` means it. But SolidWorks also records the cut in the configuration
    name, and three parts in the real vault carry it only there --
    `SC-0245` with `config: SC-0245-12FT`, and `finish: CUT TO LENGTH` beside
    it. The part IS twelve feet of wire rope; the number simply does not say
    so, and pricing it as one foot because of that is wrong by twelve times.

    **The config only speaks when it names a length variant of THIS part
    number.** `SC-0245` / `SC-0245-12FT` is the part telling us its own cut;
    `SC-0245` / `Default`, or a config naming some other part, says nothing and
    is ignored. That check is what keeps this from turning every configuration
    name in the tree into a claim about length.

    The part number still wins where it has one. A number that says `-18FT`
    and a config that says something else is a disagreement, and the
    convention is the documented authority.
    """
    direct = parse_length_variant(pn)
    if direct is not None:
        return direct
    if not config:
        return None
    cut = parse_length_variant(str(config))
    return cut if cut is not None and cut.pn == pn else None


WEIGHT_RE = re.compile(r"^\s*(?P<v>-?\d+(?:\.\d+)?)\s*(?P<u>[A-Za-z]+)?\s*$")


def parse_weight(raw) -> Optional[dict]:
    """
    '0.036 lb' -> {'value': 0.036, 'unit': 'lb'}

    SolidWorks emits weights as a string with a trailing unit. Unit is
    lowercased; a bare number is assumed to be pounds.
    """
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return {"value": float(raw), "unit": "lb"}
    m = WEIGHT_RE.match(str(raw))
    if not m:
        return None
    return {"value": float(m.group("v")), "unit": (m.group("u") or "lb").lower()}
