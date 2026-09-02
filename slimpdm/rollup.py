"""
Rolling a nested BOM up into a number: weight, cost, count.

One traversal, parameterized by what a single part is worth, because weight and
cost differ in exactly one respect and it is worth naming:

  - **Weight is measured, cost is accumulated.** SolidWorks computes an
    assembly's mass from its geometry and writes it into `WEIGHT`, so an
    assembly already knows what it weighs and its children are a *decomposition*
    of that figure. Nothing computes an assembly's cost, so there the children
    are the only source and the sum IS the answer.

**Time is a third case, and it ADDS.** An assembly's own time is real work on
top of its children's: the 22 minutes to bolt SC-A013 together is not a
decomposition of what its parts took and not a substitute for it -- the parts
were made, and *then* they were assembled. So for time the answer is `own +
rolled`, which is what `combine="additive"` selects. Getting this wrong is not
a rounding difference: on a deep tree it silently reports the top-level
assembly time as the whole build.

That difference is why `rollup` reports both `own` (what the record itself
claims) and `rolled` (what the children add up to) instead of picking one. When
they disagree on a weight the gap is the finding -- a part with no weight
property, a configuration whose material was never set -- and a function that
quietly returned one number would hide it.

**Missing is not zero.** A part with no weight and a part weighing nothing are
different facts, and a BOM total that silently treats the first as the second
is worse than no total: it looks complete. Every result carries `unknown`, the
quantity of line items it could not value, and a caller that ignores it is
reporting a lower bound as a total.
"""

from __future__ import annotations

from typing import Callable, NamedTuple, Optional

from . import partnum

# To pounds. The vault stores weights as SolidWorks emitted them plus a unit
# established by measurement (see export._mass_unit), so all four turn up.
LB_PER = {"lb": 1.0, "lbs": 1.0, "kg": 2.2046226218, "g": 0.0022046226218,
          "oz": 0.0625}


def weight_lb(rec: dict) -> Optional[float]:
    """
    A record's own weight in pounds, or None if it has none we can trust.

    None rather than 0.0 on an unrecognized unit: a number whose unit we cannot
    name is not a weight, and the whole point of carrying units through the
    index was to stop guessing that a bare figure means pounds.
    """
    parsed = partnum.parse_weight(rec.get("weight"))
    if not parsed:
        return None
    factor = LB_PER.get((parsed.get("unit") or "").lower())
    if factor is None:
        return None
    value = parsed.get("value")
    return None if value is None else value * factor


class Node(NamedTuple):
    pn: str
    rev: object
    qty: float          # how many of this, in this parent
    each: Optional[float]   # value of ONE, from the record itself
    own: Optional[float]    # each * qty -- what this line contributes
    rolled: Optional[float]  # what its children add up to, times qty
    children: list
    unknown: float      # line items below (and including) this with no value
    missing: bool       # the record itself was not found


def _lookup_default(pn, rev):
    return None


# How a parent's own figure combines with its children's.
#
#   "measured"  -- the parent's own wins where it has one, and the children are
#                  how it got there. Weight (SolidWorks weighed the assembly)
#                  and cost (a subassembly bought whole has one price and no
#                  separately purchased contents) are both this.
#   "additive"  -- the parent's own is work done ON TOP of the children's.
#                  Time, and nothing else so far.
#
# There is no third mode for cost, because cost really does behave like weight
# here; naming a mode that is identical to another would be a distinction the
# code does not make.
COMBINE = ("measured", "additive")


def rollup(
    pn: str,
    rev,
    lookup: Callable,
    value: Callable = weight_lb,
    qty: float = 1.0,
    combine: str = "measured",
    _seen: Optional[frozenset] = None,
) -> Node:
    """
    Walk a pinned BOM and value every line.

    `lookup(pn, rev) -> record or None` decides which revision each child is;
    passing the vault's resolver pins the tree to what was frozen, and passing a
    staging directory's records values what is about to be. `value(record) ->
    float or None` is the per-unit figure.

    Cycles are cut, not followed. A BOM that contains itself is a data error
    rather than an infinite assembly, and the alternative to cutting is a stack
    overflow that says nothing about which part did it.
    """
    seen = _seen or frozenset()
    rec = lookup(pn, rev)
    if rec is None:
        return Node(pn, rev, qty, None, None, None, [], qty, True)

    key = (pn, str(rev))
    each = value(rec)
    own = None if each is None else each * qty

    kids: list = []
    kid_total = 0.0
    kid_known = False
    unknown = 0.0
    if key not in seen:
        for line in rec.get("bom") or []:
            cq = line.get("qty")
            try:
                cq = float(cq)
            except (TypeError, ValueError):
                cq = 1.0
            child = rollup(line.get("pn"), line.get("rev"), lookup, value,
                           qty=cq * qty, combine=combine, _seen=seen | {key})
            kids.append(child)
            # A subassembly's own figure wins over its children's sum when it
            # has one -- SolidWorks measured it, and the children are how it
            # got there. Only when it has none do we fall back to the sum.
            # Under "additive" it is not a choice at all: both are real and the
            # child contributes the pair. See COMBINE.
            if combine == "additive":
                best = None if (child.own is None and child.rolled is None) else                     (child.own or 0.0) + (child.rolled or 0.0)
            else:
                best = child.own if child.own is not None else child.rolled
            if best is not None:
                kid_total += best
                kid_known = True
            unknown += child.unknown

    if not kids and each is None:
        unknown += qty

    return Node(pn, rev, qty, each, own,
                kid_total if kid_known else None, kids, unknown, False)


def flatten(node: Node, leaves_only: bool = True) -> dict:
    """
    pn -> (total qty, total value) across the whole tree.

    The tree says how a part is reached; this says how much of it there is
    altogether, which is the question a purchase order asks. A part used in
    three subassemblies appears once here with its quantities added.

    **`leaves_only` by default, and it matters.** Counting subassemblies as
    well as their contents double-counts every pound and every dollar: on
    SC-A013 that listed SC-A029 at 4.23 lb and SC-0161 at 3.21 lb as though
    they were separate mass, when the second is inside the first. Leaves are
    the parts that actually exist; pass False when you want the subassemblies
    themselves, and do not add the two together.
    """
    out: dict = {}

    def walk(n: Node):
        if not (leaves_only and n.children):
            q, v = out.get(n.pn, (0.0, None))
            q += n.qty
            if n.own is not None:
                v = (v or 0.0) + n.own
            out[n.pn] = (q, v)
        for c in n.children:
            walk(c)

    for c in node.children:
        walk(c)
    return out


def flatten_by_rev(node: Node, leaves_only: bool = True) -> dict:
    """
    (pn, rev) -> (total qty, total value). `flatten`, keeping the revision.

    Buying is the reason this exists. A part number is not something you can
    order -- a revision of one is, and a vendor may supply V4 and V5 and not
    V6. A tree that reaches the same part number at two revisions therefore
    has two things to buy, and adding them into one line asserts they are
    interchangeable, which is exactly the question the revision was recorded
    to answer.

    `flatten` stays keyed by part number alone, deliberately: for a WEIGHT the
    revision does not change "how much of this is in here", and splitting the
    rows there would only make the heaviest-parts table longer.
    """
    out: dict = {}

    def walk(n: Node):
        if not (leaves_only and n.children):
            key = (n.pn, n.rev)
            q, v = out.get(key, (0.0, None))
            q += n.qty
            if n.own is not None:
                v = (v or 0.0) + n.own
            out[key] = (q, v)
        for c in n.children:
            walk(c)

    for c in node.children:
        walk(c)
    return out


def flatten_to_buy(node: Node, bought: Callable) -> dict:
    """
    (pn, rev) -> (total qty, total value) for what you would actually ORDER.

    `flatten_by_rev` answers "what is in here", and for buying that is the
    wrong question by one step: **a subassembly you BUY is a line, not a
    branch.** Its contents are somebody else's problem -- they are how the
    vendor makes it, not things you order -- and pricing them as well as it
    would count the same money twice, while pricing them INSTEAD of it prices a
    build out of parts nobody is buying.

    `bought(pn, rev)` decides, and it is asked only about nodes that have a BOM;
    a leaf is a line either way. Where it says yes the node is emitted and the
    walk stops there. Where it says no the walk carries on, which is the case
    every purchased part is already in and the case an assembly you make is in.

    The root is never a line, for the same reason `flatten_by_rev` skips it:
    you are costing what it takes to build one, not buying one ready-made.
    """
    out: dict = {}

    def add(n: Node):
        key = (n.pn, n.rev)
        q, v = out.get(key, (0.0, None))
        q += n.qty
        if n.own is not None:
            v = (v or 0.0) + n.own
        out[key] = (q, v)

    def walk(n: Node):
        if not n.children:
            add(n)
            return
        if bought(n.pn, n.rev):
            add(n)
            return                      # a purchase, not a branch
        for c in n.children:
            walk(c)

    for c in node.children:
        walk(c)
    return out


def contributors(node: Node, limit: int = 12) -> list:
    """
    The leaf parts that account for the most, biggest first.

    Rolled up per part number rather than per position in the tree: twenty M8
    bolts spread over four subassemblies are one row of twenty, because that is
    how you would act on the information.
    """
    rows = [(pn, q, v) for pn, (q, v) in flatten(node).items() if v is not None]
    rows.sort(key=lambda r: r[2], reverse=True)
    return rows[:limit]


def direct(node: Node, combine: str = "measured") -> list:
    """
    The node's own BOM lines with what each contributes, biggest first.

    A different question from `contributors`: this is "which subassembly is the
    heavy one", where that is "which part is". Both are wanted and neither
    substitutes for the other.

    `combine` must be the one the walk used, for the reason `total` gives: on
    an additive tree a line's figure is its own work PLUS its children's, and
    totalling it the measured way reports a subassembly's bench time as though
    the parts inside it took none.
    """
    rows = []
    for c in node.children:
        v = total(c, combine)
        rows.append((c.pn, c.rev, c.qty, v, bool(c.children), c.missing))
    rows.sort(key=lambda r: (r[3] is None, -(r[3] or 0.0)))
    return rows


def total(node: Node, combine: str = "measured") -> Optional[float]:
    """
    The figure to show for this node.

    `measured`: its own if it has one, else its children's. Preferring `own` is
    the measured-versus-accumulated rule -- see the module docstring, and
    `discrepancy` for how you find out when preferring it was wrong.

    `additive`: both, because for time they are different work. Pass the same
    `combine` the walk used; a total computed the other way disagrees with the
    tree it came from.
    """
    if combine == "additive":
        if node.own is None and node.rolled is None:
            return None
        return (node.own or 0.0) + (node.rolled or 0.0)
    return node.own if node.own is not None else node.rolled


def discrepancy(node: Node) -> Optional[float]:
    """
    `own - rolled`, when both exist. None when there is nothing to compare.

    On a weight this is the useful number: SolidWorks weighed the assembly, the
    BOM says what is in it, and a gap means the two disagree about the contents
    -- most often a child with no weight property at all, sometimes a part
    modelled but not listed.
    """
    if node.own is None or node.rolled is None:
        return None
    return node.own - node.rolled
