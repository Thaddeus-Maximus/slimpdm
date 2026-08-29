"""
What a WEIGHT property says, and which unit it is really in.

`WEIGHT` is not a number in these models -- it is the link
`"SW-Mass@@<config>@<file>"`, which SolidWorks evaluates per configuration and
resolves to a bare `2.29` with nothing to say whether that is pounds or
kilograms. The unit has to come from a literal beside the link:

    "SW-Mass@@Default@SC-0007.SLDPRT" lb

A literal is a claim, and a literal `lb` on a document whose mass properties
are in grams is a claim that is wrong by a factor of 454. So the unit is
*measured* before it is written: the geometry's mass comes back from the API in
kilograms, the property's resolved text says what SolidWorks displays, and the
ratio between them names the unit.

This module is the one place that decision lives; `scripts/fix-mass-units.py`
in the hardware repo and `slimpdm props-csv` both read it from here.
"""

from __future__ import annotations

import re

from . import solidworks
from .export import MASS_UNITS
from .props import get_resolved

WEIGHT = "WEIGHT"

# swUserPreferenceIntegerValue_e.swUnitsMassPropMass, and what its values mean.
#
# Measured, not looked up: the documented enum names are easy to find and the
# numbers behind them are not, so this was calibrated against the files
# themselves. Every document in cad/ whose mass unit could be established by
# measurement reports 3 where it weighs pounds and 1 where it weighs grams, and
# no other preference id agrees with the measurement on all of them (544 comes
# close and disagrees on SC-0002). mg/kg/oz are filled in from the enum's
# order; nothing in this repo exercises them.
UNIT_PREF = 333
PREF_UNITS = {0: "mg", 1: "g", 2: "kg", 3: "lb", 4: "oz"}

# The unresolved half, as it stands in the file: file-scoped, one `@`.
BROKEN = re.compile(r'\s*"SW-MassUnit@(?!@)[^"]*"')
# Anything still looking like a link afterwards means something did not resolve.
UNRESOLVED = re.compile(r'"?SW-[A-Za-z]+@')
# A quoted link, whatever it points at. What is left after removing every one
# of them is the literal text of the property -- the unit, where there is one.
LINK = re.compile(r'"[^"]*"')
MASS = re.compile(r'"SW-Mass@')


def needs_unit(raw: str) -> str:
    """
    How this value is wrong, or "" if it is not.

    Two shapes, because the working copies disagree. `cad-v5/`, which is what
    the vault froze, carries the mass link and a unit link that does not
    resolve. `cad/` carries the mass link and no unit at all, which resolves to
    a bare number -- slimpdm labels those by measuring, so they read correctly
    in the index while the property itself still says nothing.

    Both end up as `"SW-Mass@@..." lb`. A value that already carries a literal
    unit is left alone, which is what makes this safe to run twice.
    """
    if BROKEN.search(raw):
        return "unit link does not resolve"
    if MASS.search(raw) and not LINK.sub("", raw).strip():
        return "no unit at all"
    return ""


def measured_unit(doc) -> str | None:
    """
    Which unit this document's mass is really in -- "lb", "g", None.

    `export._mass_unit` does exactly this and cannot be reused here: it parses
    the resolved WEIGHT with `float()`, and on precisely these files that
    string is `7.33 "SW-MassUnit@..."` and will not parse. Same method, same
    table of ratios; only the number is dug out differently.
    """
    try:
        active = solidworks._m(solidworks._m(doc, "GetActiveConfiguration"), "Name")
        mgr = doc.Extension.CustomPropertyManager(active)
        shown = re.match(r"\s*([\d.]+)", get_resolved(mgr, WEIGHT))
        text = shown.group(1) if shown else ""
        value = float(text) if text else 0.0
    except Exception:
        return None
    si = _si_mass(doc)
    if si is None or si <= 0 or value <= 0:
        return None

    # Match to the precision the property is DISPLAYED at, not to a percentage
    # of the ratio. `0.11` against 0.052 kg is a ratio of 2.115 where pounds
    # are 2.2046 -- 4% out, and rejected by a 3% band -- but 0.052 kg IS
    # 0.11466 lb, which displays as `0.11`. The error is the rounding, and at
    # small masses the rounding is most of the number. Half of the last shown
    # digit is exactly how much slack that rounding can account for.
    decimals = len(text.partition(".")[2])
    slack = 0.5 * (10 ** -decimals)
    hits = [u for u, factor in MASS_UNITS if abs(si * factor - value) <= slack]
    # More than one unit fits, so the display does not say which. `0.01`
    # against 0.006545 kg is 0.0065 as kilograms and 0.0144 as pounds, and
    # both round to 0.01 -- naming either would be picking, not measuring.
    return hits[0] if len(hits) == 1 else None


def document_unit(doc) -> str | None:
    """
    The unit this document is *set* to report mass in.

    Faster and steadier than measuring, and it answers where measuring cannot:
    a part that displays `0.00` says nothing about its own unit no matter how
    carefully the number is read, but the document still knows.
    """
    try:
        return PREF_UNITS.get(int(doc.Extension.GetUserPreferenceInteger(UNIT_PREF, 0)))
    except Exception:
        return None


def unit_of(doc) -> tuple:
    """
    `(unit, how)` -- the unit to write beside a mass link, and on what grounds.

    The setting is the answer and the measurement is the check on it. They
    agree on every file in this repo that can be measured; if they ever stop
    agreeing, that is not a tie to break silently, because one of them is
    describing a document that no longer matches its own geometry. `(None,
    why)` in that case, and the caller reports it rather than labelling.
    """
    stated, measured = document_unit(doc), measured_unit(doc)
    if stated and measured and stated != measured:
        return None, f"the document is set to {stated}, the geometry measures {measured}"
    if stated:
        return stated, ("document setting, confirmed by measurement" if measured
                        else "document setting; the value displays too coarsely to measure")
    if measured:
        return measured, "measured against the geometry"
    return None, "no unit setting, and the mass cannot be measured"


def _si_mass(doc):
    try:
        res = doc.Extension.GetMassProperties2(1, 0)
        arr = res[-1] if isinstance(res, (list, tuple)) else res
        return float(list(arr)[5])
    except Exception:
        return None


def evidence(doc) -> str:
    """
    What the property shows against what the geometry weighs, in every unit.

    A verdict of "could not measure" is not actionable on its own; the numbers
    behind it are. `shows 0.01, weighs 0.006545 kg = 0.0144 lb / 6.55 g` is a
    decision somebody can make in one look.
    """
    try:
        active = solidworks._m(solidworks._m(doc, "GetActiveConfiguration"), "Name")
        mgr = doc.Extension.CustomPropertyManager(active)
        shown = get_resolved(mgr, WEIGHT).strip()
    except Exception:
        return "no mass properties to compare against"
    stated = document_unit(doc)
    said = f"the document is set to {stated}" if stated else "the document states no unit"
    si = _si_mass(doc)
    if si is None:
        return f"property shows {shown!r}; {said}; the geometry reports no mass"
    parts = " / ".join(f"{si * f:.4g} {u}" for u, f in MASS_UNITS)
    return f"property shows {shown!r}; {said}; the geometry weighs {parts}"


def with_unit(raw: str, unit: str) -> str:
    """
    The same value carrying a literal unit.

    The mass link is left exactly as it is -- it already resolves, and it is
    config-qualified, so it answers per configuration rather than reporting
    Default's mass for all of them. Only the broken half is replaced.
    """
    if BROKEN.search(raw):
        return BROKEN.sub(f" {unit}", raw).strip()
    return f"{raw.strip()} {unit}"
