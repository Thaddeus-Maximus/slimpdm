"""
An assembly broken down by whatever you are asking about: weight, or money.

A roll-up answers "how much" and a contributors table answers "which parts",
and between them they still leave the question you actually have in front of a
BOM -- **which BRANCH of this thing is the problem**. Thirty rows reading
`SC-0421  0.83 lb` do not tell you that the whole cable tray is a quarter of the
machine. So this is the same tree seen four ways -- a map, a tree, its own BOM
lines, every part below it -- and **one button decides what all four are about**.

**Weight and cost are the same question asked twice.** Both are a number per
line, rolled up the same tree, and every view worth having for one is worth
having for the other: heaviest branch and dearest branch are the same table
sorted on a different column. Building the weight views in Python and the cost
views again beside them is how the two end up disagreeing about what is in the
assembly, so there is one structure here and the measure is a switch over it.

**A tile, a row and a line are all the same thing: a place in the tree.** The
same part number used in three subassemblies is three of them, because the
question is where the weight *sits*, and a part that is heavy in one branch and
trivial in another answers it wrongly folded into one rectangle. The `every
part` view is the one that folds by part number, and it says so.

**Area is a share of the parent, so a parent's area is the sum of its
children's.** That is what a treemap means, and it has one consequence worth
stating: an assembly's MEASURED weight is not what draws its tile. SolidWorks
weighs an assembly from its geometry and the BOM decomposes that figure, so the
two disagree whenever something is modelled but not listed, or listed but
unweighed. The picture is drawn from the decomposition -- it has to be, or the
children would not fill the parent -- and the measured figure travels beside it,
where the gap is a finding rather than a rounding artifact. `rollup.discrepancy`
is the same fact, said in a number.

**Money is spread evenly over the pieces of a row.** A costing prices a whole
row at once, because breaks and minimums depend on the total quantity: five of
SC-0155 is one purchase whether the tree reaches it in one place or four. A
breakdown has to put that money somewhere, and the only division that invents
nothing is per piece -- so a row's total is divided by the number of pieces in
it and each place in the tree carries its own share. Every one of them names the
row it came out of, so a figure here traces back to the one number that was
quoted.

**A set is a purchase, not a part, and gets its own row.** A lot prices several
parts with one figure and that figure does not divide -- see `quotes.Lot` -- so
smearing it across the parts it holds is exactly the invention the lot shape
exists to refuse. The sets sit beside the assembly, the parts they cover carry
no money of their own and say so, and the total still reconciles with `slimpdm
cost` to the penny. In weight mode they are not there at all, which is correct:
a purchase does not weigh anything, the parts do.

**The quantity is a LADDER of real costings, not arithmetic in the browser.**
Cost does not scale -- that is the whole point of a price break and a minimum --
so a page that multiplied a one-off total by ten would be lying in exactly the
place this tool exists to be right about. Every rung of `LADDER` is a full
`quotes.cost` run done here, in Python, by the same code `slimpdm cost` calls,
and the browser only chooses between the answers. That is why the rungs are a
short fixed ladder rather than a box you type into: a generated page cannot run
the pricer, and reimplementing breaks, minimums and lot selection in JavaScript
would be a second reading of the rules that can disagree with the first. The
server's `/cost/<pn>` takes any number, and bakes that number in as an extra
rung.

**Every figure is per unit built, and the build quantity is a COST control.**
One machine's weight is not a different fact because you are making a hundred,
so the weight views ignore the rung entirely. Money cannot: a price break and a
minimum are decided on the whole build, so the rung changes what one unit costs
even though the number shown is per unit. That is the asymmetry, and it is the
right way round -- the quantity bar earns its place on the money half and is
inert on the weight half.

**Nothing missing is drawn as small.** A part with no weight and a part weighing
nothing produce the same rectangle -- none -- so what could not be valued is
counted under the views rather than left to be inferred from an absence. It is
the rule `rollup` follows with `unknown` and `quotes` with its three kinds of
gap: a picture that is 60% of the answer is misleading until it says so.

The map's layout is squarified (Bruls, Huizing, van Wijk): rows are laid against
the shorter side of what is left, which keeps tiles near square and comparable
by eye. Colour is by BRANCH -- each direct child of whatever you are looking at
gets its own hue, and everything under it is a shade of that hue, so "this
region is all enclosure" reads before you have read a single label.
"""

from __future__ import annotations

import html
import json
from typing import Callable, Optional

# The build quantities a generated page carries. A ladder rather than a slider
# because every rung is a real costing computed here -- see the docstring --
# and decades apart because that is the shape of the question: one, a small
# run, a production run, a year of them. Anything between is a number you type,
# and where there is a server to answer it that types a real costing.
LADDER = (1, 10, 100, 250, 1000)

# What a page opens on when nobody said. One is the honest answer to "what
# does this cost" and the useless one to "what does it cost to BUILD":
# at one, every minimum is in force and every per-unit price is the pack
# price, so the picture is about the vendors' pack sizes rather than about
# the design. A hundred is where the numbers start being about the machine.
DEFAULT_QTY = 100

# Tiles smaller than this stop being subdivided: below it the children are
# unreadable slivers and the parent's own label has nowhere to go. The branch
# is still there -- clicking it zooms in and the layout runs again with the
# whole canvas to spend.
MIN_SPLIT_W = 90
MIN_SPLIT_H = 46


def _esc(s) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def ladder(node, offers: Optional[dict] = None, lots=None,
           configs: Optional[dict] = None, quantities=LADDER, as_of=None) -> list:
    """
    [(qty, Costing)] -- one real costing per rung, in ascending order.

    Every rung goes through `quotes.cost`, which is the same function
    `slimpdm cost` calls: the rungs differ by price break, by minimum and by
    which sets are worth buying, and those are exactly the differences a page
    that multiplied one answer by ten would erase.

    Empty when there is nothing to price from, which is what makes the cost
    half of the views disappear rather than show a column of zeros.
    """
    from . import quotes as quotesmod

    if not offers and not lots:
        return []
    out = []
    for q in sorted({float(x) for x in quantities if float(x) > 0}):
        out.append((q, quotesmod.cost(node, q, offers or {}, as_of=as_of,
                                      configs=configs, lots=lots)))
    return out


def build(node, costings=(), describe: Optional[Callable] = None,
          href: str = "", currency: str = "", default_qty=None,
          times: Optional[dict] = None) -> dict:
    """
    Everything the four views draw, as one structure.

    The tree is baked ONCE, for one build, and carries what does not change
    with quantity: what is in it, how many of each, and what they weigh.
    Everything that does change -- the price each piece works out to, which
    quote it came from, which sets are worth buying, what is unpriced at this
    quantity -- is a per-rung overlay keyed by ROW, because a row is what a
    costing prices and every place in the tree that reaches a part takes its
    share of that row.

    That split is what keeps a page small and honest at the same time: no
    figure here was computed anywhere but `quotes.cost`, and the same 200-node
    tree is not written out six times to say so.

    **Time is baked as `setup` and `each`, not as a rung, and that is not an
    inconsistency with cost.** A price at a quantity is a LOOKUP -- breaks,
    minimums, which sets are worth buying -- and reimplementing that lookup in
    JavaScript would be a second reading of the rules that can disagree with
    the first, which is why the rungs exist. Time at a quantity is
    `each + setup/qty`: a formula with nothing behind it, exact at every
    quantity, including the ones nobody baked. So the browser does that
    division and the quantity bar answers for time on a page that has no
    quotes at all.

    `describe(pn, rev) -> str` supplies descriptions; `href` is a link template
    like `"%s.html"`, or "" where the pages being written have nowhere to link.
    """
    from . import ops as opsmod

    rows: dict = {}          # (pn, rev) -> index in the overlay arrays
    gaps = {"weight": 0, "time": 0, "timed": 0}

    # **Setup is once per PART NUMBER, and no place in the tree is where it
    # sits.** One press-brake setup makes every bracket in the build, however
    # many branches reach them. A breakdown still has to put those minutes
    # somewhere, and the only division that invents nothing is the one money
    # already uses for a quoted row: evenly over the pieces. So count the
    # pieces before the walk -- a share needs its denominator first -- and each
    # place carries setup times its fraction of them. They add back up to the
    # one setup, which is what makes the map's total the same number
    # `slimpdm time` prints.
    pieces: dict = {}

    def count(n):
        k = (n.pn, n.rev)
        pieces[k] = pieces.get(k, 0.0) + n.qty
        for c in n.children:
            count(c)
    count(node)

    def timing(pn, rev):
        """`(each, setup)` in minutes for one part, or None if untimed."""
        if times is None:
            return None
        got = opsmod.for_part(times, pn, rev)
        return None if got is None else (got.each(), got.setup())
    # What the costing decided to BUY. A subassembly in here is one a vendor
    # sells whole -- see `rollup.flatten_to_buy` -- so for money it is a line
    # and not a branch, and the things inside it are not separately bought.
    # Which rows exist does not change with quantity, so the first rung answers
    # for all of them.
    priced = ({(ln.pn, ln.rev) for ln in costings[0][1].lines}
              if costings else set())

    def walk(n, inside="") -> dict:
        key = (n.pn, n.rev)
        # `inside` is the assembly a vendor sells this as part of, if any.
        whole = bool(n.children) and not inside and key in priced
        mine = f"{n.pn}.V{n.rev}" if n.rev not in (None, "") else n.pn
        kids = [walk(c, inside or (mine if whole else "")) for c in n.children]
        d = {
            "pn": n.pn,
            "rev": None if n.rev in (None, "") else str(n.rev),
            "desc": (describe(n.pn, n.rev) if describe else "") or "",
            "qty": n.qty,                     # for ONE build
            "kids": kids,
        }
        own = None if n.each is None else n.each * n.qty
        if kids:
            d["w"] = sum(k["w"] for k in kids)
            # What it says it weighs, against what its BOM adds up to. Carried
            # only where there is something to carry -- see the docstring.
            if own is not None:
                d["mw"] = own
        else:
            d["w"] = own or 0.0
            if n.missing:
                d["miss"] = 1
            elif own is None:
                d["nw"] = 1
                gaps["weight"] += 1
        # **Only a node's OWN work, never its subtree's.** Time is additive --
        # an assembly's minutes are work on top of its children's, not a
        # decomposition of them -- so a branch that carried a subtree total
        # here would be counted once for itself and again inside every
        # ancestor. The views draw an assembly's own labour as a tile of its
        # own beside its children, which is the only way the picture adds up to
        # the total and the only way the line that usually dominates is
        # visible at all. See `ops.fold`.
        t = timing(n.pn, n.rev)
        if t is None:
            d["nt"] = 1
            gaps["time"] += 1
        else:
            each_min, setup_min = t
            if each_min:
                d["te"] = each_min * n.qty       # per ONE build; scales
            if setup_min:
                tot = pieces.get(key) or n.qty or 1.0
                d["tsu"] = setup_min * (n.qty / tot)   # once per batch
            if each_min or setup_min:
                gaps["timed"] += 1
        # A row of the costing, and so a share of its money: every leaf that is
        # bought on its own, plus every subassembly bought whole. Nothing
        # inside one of those has money of its own at all -- it says which
        # assembly has it instead.
        if inside:
            d["in"] = inside
        elif whole or not kids:
            d["r"] = rows.setdefault(key, len(rows))
        return d

    tree = walk(node)
    order = [k for k, _i in sorted(rows.items(), key=lambda kv: kv[1])]

    # One table of strings for the whole blob. A vendor line repeats on every
    # rung and on every row it prices, and six rungs of a two-hundred-row
    # assembly is the difference between a page you can mail and one you
    # cannot. Index 0 is the empty string, so an absent field costs one byte.
    pool: dict = {}

    def S(text: str) -> int:
        if not text:
            return 0
        got = pool.get(text)
        if got is None:
            got = pool[text] = len(pool) + 1
        return got

    at = []
    for qty, c in costings:
        lines = {(ln.pn, ln.rev): ln for ln in c.lines}
        each, note, frm, row = [], [], [], []
        for pn, rev in order:
            ln = lines.get((pn, rev))
            e = 0.0
            nt = ft = rw = ""
            if ln is None:
                # In the tree, not in the costing: a subassembly's own line, or
                # a part the roll-up reached and the flattener did not. Nothing
                # to say about it, and nothing to charge for it.
                nt = "not priced as a line of this build"
            elif ln.total is not None and ln.qty > 0:
                e = ln.total / ln.qty
            if ln is not None:
                if ln.from_lot > 1e-9 and ln.lot is not None:
                    nt = f"bought inside {ln.lot.label}"
                elif ln.total is None:
                    nt = "no price on file"
                if ln.offer is not None:
                    ft = f"{ln.offer.vendor} · {ln.offer.quote.describe()}"
                    if ln.offer.lead:
                        ft += f" · {ln.offer.lead}"
                    rw = (f"{ln.qty:g} needed, {ln.bought:g} bought at "
                          f"{ln.each:,.4g} each")
            each.append(round(e, 10))
            note.append(S(nt))
            frm.append(S(ft))
            row.append(S(rw))
        at.append({
            "q": qty,
            "each": each, "note": note, "from": frm, "row": row,
            "lots": [{
                "pn": ll.label,
                "desc": ("holds " + ", ".join(f"{q:g}x {p}"
                                              for p, _r, q in ll.supplied)),
                "qty": ll.count,
                "c": ll.total,
                "from": f"{ll.vendor} · {ll.lot.quote.describe()}"
                        + (f" · {ll.lot.lead}" if ll.lot.lead else ""),
                "row": (f"{ll.count:g} set(s)"
                        + (f", {ll.bought:g} bought at the minimum"
                           if ll.forced else "")
                        + f" at {ll.each:,.4g} each"),
                "note": "a set: one price for several parts, and it does not divide",
            } for ll in c.lots],
            "total": c.total,
            "outlay": c.outlay,
            "gaps": c.gaps,
            "lead": c.lead,
            "leaddays": c.lead_days,
            "paced": list(c.paced_by[:4]),
        })

    out = {
        "strs": [""] + [t for t, _i in sorted(pool.items(), key=lambda kv: kv[1])],
        "tree": tree,
        "rows": [{"pn": p, "rev": None if r in (None, "") else str(r)}
                 for p, r in order],
        "at": at,
        "cur": currency,
        "href": href,
        "wgaps": gaps["weight"],
        "tgaps": gaps["time"],
        # Whether this TREE has a time in it, not whether a file was read. An
        # assembly nobody has timed offers no time button, for the same reason
        # a part nobody has quoted offers no cost one: a measure that can only
        # answer "nothing on file" is a button that wastes a click.
        "timed": 1 if gaps["timed"] else 0,
        "asof": str(costings[0][1].as_of) if costings else "",
    }
    # The quantities the bar offers. Costed rungs where there are any -- they
    # are the ones cost can answer for -- and otherwise the plain ladder, so a
    # page with no quotes in it still has a quantity bar for time to respond
    # to. Time has an exact answer at every rung either way.
    rungs = [q for q, _c in costings]
    if not rungs and gaps["timed"]:
        rungs = sorted({float(x) for x in LADDER if float(x) > 0})
    out["rungs"] = rungs
    # The rung to open on. A page written for a build of seven opens on seven;
    # without it the views would be about a quantity the rest of the page is
    # not, which is the kind of disagreement this whole module exists to avoid.
    want = DEFAULT_QTY if default_qty is None else float(default_qty)
    for q in rungs:
        if abs(q - want) < 1e-9:
            out["q0"] = q
    return out


def render(node, costings=(), describe: Optional[Callable] = None,
           href: str = "", currency: str = "", heading: str = "",
           default_qty=None, reload: str = "", times: Optional[dict] = None) -> str:
    """
    The whole block: the two switches, the four views, and the data beside them.

    Returns "" for a tree with nothing under it -- a leaf part is its own
    breakdown and one rectangle answers no question. The caller supplies `JS`
    once per page; the markup is inert without it, deliberately: a generated
    page that lands somewhere with scripting off shows the tables that are
    still rendered in HTML and no broken picture.
    """
    if not node.children:
        return ""
    data = build(node, costings, describe, href, currency, default_qty, times)
    # Where a quantity off the ladder can be answered properly: a URL that
    # costs the number you type, server-side, by the same pricer. Without one
    # -- a generated page, opened from a zip -- weight is unaffected by the
    # quantity at all, and cost says it has no answer for that one rather than
    # inventing one.
    data["reload"] = reload
    if not data["tree"]["kids"]:
        return ""
    priced = bool(data["at"])
    timed = bool(data["timed"])
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    # Nothing here says which button is on. That is the script's answer,
    # painted from the state it read out of the URL -- see `paint`. A default
    # baked in here as well would be a second opinion about it, and the two
    # disagree the moment you arrive with `?v=tree` in hand.
    measures = ('<button data-m="w">weight</button>'
                + ('<button data-m="c">cost</button>' if priced else "")
                + ('<button data-m="t">time</button>' if timed else "")
                ) if (priced or timed) else ""
    # The button carries the QUANTITY, not its position in the ladder: it is
    # what the URL says and what the state holds, so there is one spelling of
    # "twenty-five" rather than three that have to be kept in step.
    rungs = ""
    for q in data["rungs"]:
        rungs += f'<button data-q="{q:g}">{q:g}</button>'
    qty_bar = (f'<div class="bd-qty"><span class="note">build</span>'
               f'<div class="tabs">{rungs}</div>'
               '<input class="bd-q" type="number" min="1" step="1" '
               'placeholder="or type one" '
               'title="any quantity: it changes what one unit costs, through '
               'breaks and minimums, where a server is answering, and what one '
               'unit takes to build, by spreading each setup over more pieces. '
               'Weight is per unit either way"></div>'
               if (priced or timed) else "")
    return f"""<h4>{_esc(heading) or "Breakdown"}</h4>
<p class="note">One tree, four ways to look at it, and <b>one switch decides
what they are about</b> &mdash; weight, money or hours. Zooming in the map
narrows the other three to the same branch. Every build quantity on the bar is a
real costing, run here by the same code <code>slimpdm cost</code> uses: cost does
not scale, because that is what a price break and a minimum mean, so nothing
here multiplies one answer to make another. <b>Every number is per unit
built</b>: weight ignores the quantity, money divides this build's amortized
cost by what it makes, and time spreads each setup over the pieces it makes
&mdash; so the quantity moves the price and the hours, and leaves the weight
alone, which is the only thing that should happen to each.</p>
<p class="note"><b>Time is the one that adds.</b> SolidWorks weighs an assembly
whole and its BOM decomposes that figure, and a subassembly bought whole has one
price and no separately bought contents &mdash; but the minutes to bolt an
assembly together are work <i>on top of</i> what its parts took. So in the time
view every assembly carries a hatched tile of its own bench labour beside its
children, and that tile is usually the big one. Setup is once per batch and is
shared over the pieces it makes, the same way a quoted row's money is.</p>
<div class="bd" data-cur="{_esc(currency)}">
  <div class="bd-bar">
    <div class="tabs bd-measure">{measures}</div>
    <div class="tabs bd-view">
      <button data-v="map">map</button>
      <button data-v="tree">tree</button>
      <button data-v="lines">its BOM lines</button>
      <button data-v="parts">every part below</button>
    </div>
    {qty_bar}
  </div>
  <ul class="stats bd-stats"></ul>
  <div class="bd-crumbs"></div>
  <div class="bd-canvas" tabindex="0" role="figure"
       aria-label="a map of this assembly"></div>
  <div class="bd-table wrap" hidden></div>
  <div class="bd-tip" hidden></div>
  <p class="note bd-gaps"></p>
  <script type="application/json" class="bd-data">{blob}</script>
</div>"""


CSS = """
/* -- breakdown: the map, the tree, the tables ---------------------------- */
.bd { margin:.5rem 0 1rem; }
.bd-bar { display:flex; gap:1.5rem; align-items:center; flex-wrap:wrap; margin:0 0 .5rem; }
.bd-bar .tabs { margin:0; }
.bd-qty { display:flex; gap:.5rem; align-items:center; }
.bd-qty .note { margin:0; }
.bd-qty input { font:inherit; font-size:.85rem; width:7.5em; padding:.25rem .5rem;
  background:var(--card); color:var(--fg); border:1px solid var(--line); border-radius:5px; }
.bd-qty input:focus { border-color:var(--accent); outline:none; }
.bd-crumbs { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:.8rem;
  color:var(--muted); display:flex; gap:.25rem; flex-wrap:wrap; align-items:center;
  min-height:1.4em; margin:0 0 .35rem; }
.bd-crumbs button { font:inherit; background:none; border:0; padding:0 .1rem; cursor:pointer;
  color:var(--accent); }
.bd-crumbs .here { color:var(--fg); font-weight:700; }
.bd-stats { margin:.5rem 0 .5rem; gap:1.5rem; }
.bd-stats b { font-size:1.25rem; }
.bd-canvas { position:relative; width:100%; height:460px; border:1px solid var(--line);
  border-radius:6px; overflow:hidden; background:var(--card); }
.bd-canvas:focus { outline:2px solid var(--accent); outline-offset:2px; }
.bd-tile { position:absolute; overflow:hidden; border-radius:3px;
  border:1px solid rgba(0,0,0,.28); transition:filter .08s; }
.bd-tile.zoomable { cursor:pointer; }
/* An assembly's own bench work is not a part, and a tile that looked like one
   would be read as a component nobody can find in the BOM. Hatching says
   "this is the work itself" without spending a hue on it -- the hues are
   carrying branch identity and have none to spare. */
.bd-tile.bd-own { background-image:repeating-linear-gradient(45deg,
  rgba(255,255,255,.20) 0 5px, rgba(0,0,0,0) 5px 10px); }
.bd-tile b { display:block; font:600 11px/1.25 ui-monospace,SFMono-Regular,Menlo,monospace;
  padding:2px 4px 0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.bd-tile s { display:block; text-decoration:none; font-size:10px; opacity:.85;
  padding:0 4px 2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
/* A branch you can open reads as a container: its own label sits in a strip at
   the top and its children are drawn inside it. */
.bd-tile.branch > b { background:rgba(0,0,0,.16); }
.bd-tip { position:fixed; z-index:200; pointer-events:none; max-width:34ch;
  background:var(--bg); color:var(--fg); border:1px solid var(--line); border-radius:6px;
  box-shadow:0 6px 24px rgba(0,0,0,.25); padding:.5rem .6rem; font-size:.8rem; line-height:1.4; }
.bd-tip b { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:.85rem; }
.bd-tip .k { color:var(--muted); }
.bd-tip .n { color:var(--warn); }
.bd-table table { width:100%; border-collapse:collapse; font-size:.85rem; }
.bd-table th, .bd-table td { text-align:left; padding:.35rem .6rem; border-bottom:1px solid var(--line); }
.bd-table th { font-weight:600; font-size:.75rem; text-transform:uppercase; letter-spacing:.05em;
  color:var(--muted); cursor:pointer; white-space:nowrap; }
.bd-table th:hover { color:var(--accent); }
.bd-table td.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
.bd-table td.pn { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; white-space:nowrap; }
.bd-table tbody tr:hover { background:var(--card); }
.bd-table .fold { cursor:pointer; display:inline-block; width:1.1em; color:var(--muted); }
.bd-table .swatch { display:inline-block; width:.6em; height:.6em; border-radius:2px;
  margin-right:.45rem; vertical-align:baseline; }
.bd-table .none { color:var(--warn); }
.bd-gaps { margin:.4rem 0 0; }
"""


# Written without arrow functions or template literals: this script is embedded
# in a page by two different front ends, and a backslash that survives one round
# of escaping and not the other is a syntax error that takes every other script
# on the page down with it.
JS = r"""
(function(){
  var GOLD = 137.508;          // the golden angle: adjacent hues stay distinct
  function fmt(v, dp){ return (v||0).toLocaleString(undefined,
      {minimumFractionDigits:dp, maximumFractionDigits:dp}); }
  // Counts are whole where the BOM says whole; a cut length is not, and
  // rounding 5.56 pieces to 6 would invent material nobody is buying.
  function num(v){ return fmt(v, v === Math.round(v) ? 0 : 2); }
  function esc(s){
    return String(s).replace(/[&<>"]/g, function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; });
  }

  // -- squarified layout (Bruls, Huizing, van Wijk) ------------------------
  // Rows are laid against the SHORTER side of what is left, which is what
  // keeps tiles near square -- and tiles you can compare by eye is the whole
  // reason to draw this rather than print the table again.
  function squarify(items, x, y, w, h){
    var out = [], total = 0, i;
    for(i=0;i<items.length;i++) total += items[i].v;
    if(total <= 0 || w <= 0 || h <= 0) return out;
    var scale = (w*h)/total, idx = 0;
    while(idx < items.length){
      var horiz = w <= h, side = horiz ? w : h;
      var sum = 0, best = Infinity, mx = 0, mn = Infinity, j = idx;
      while(j < items.length){
        var a = items[j].v*scale;
        if(a <= 0){ j++; continue; }
        var s2 = sum + a, x2 = Math.max(mx, a), n2 = Math.min(mn, a);
        var worst = Math.max((side*side*x2)/(s2*s2), (s2*s2)/(side*side*n2));
        if(worst > best) break;
        best = worst; sum = s2; mx = x2; mn = n2; j++;
      }
      if(j === idx){ j = idx+1; sum = items[idx].v*scale; }   // a zero-area run
      var thick = sum/side, pos = horiz ? x : y;
      for(var k=idx;k<j;k++){
        var len = (items[k].v*scale)/thick;
        if(horiz) out.push({it:items[k], x:pos, y:y, w:len, h:thick});
        else      out.push({it:items[k], x:x, y:pos, w:thick, h:len});
        pos += len;
      }
      if(horiz){ y += thick; h -= thick; } else { x += thick; w -= thick; }
      idx = j;
    }
    return out;
  }

  function make(box){
    var canvas = box.querySelector('.bd-canvas'),
        table  = box.querySelector('.bd-table'),
        tip    = box.querySelector('.bd-tip'),
        crumbs = box.querySelector('.bd-crumbs'),
        stats  = box.querySelector('.bd-stats'),
        gapsEl = box.querySelector('.bd-gaps'),
        D      = JSON.parse(box.querySelector('.bd-data').textContent),
        cur    = D.cur || '',
        path   = [D.tree],
        folded = {}, sortBy = null, sortDir = -1;

    // **One object says what you are looking at, and one function paints it.**
    // Every switch used to remember its own on/off by writing an attribute on
    // itself at click time, which meant the buttons were the state -- three
    // places to keep in step, nothing to restore them from, and no answer at
    // all to "what is showing" other than reading the DOM back. Now a click
    // only changes S; `paint` puts S on the buttons and `writeURL` puts it in
    // the address bar, so refreshing the page lands you where you were.
    var RUNGS = D.rungs || [];
    var S = {m:'w', v:'map', z:'',
             q:(D.q0 !== undefined ? D.q0 : (RUNGS.length ? RUNGS[0] : 0))};
    var VIEWS = ['map','tree','lines','parts'];

    // The rung for the quantity in force, or null when it is one somebody
    // typed and nothing was costed for it.
    function at(){
      for(var i=0;i<D.at.length;i++) if(D.at[i].q === S.q) return D.at[i];
      return null;
    }
    // Weight scales, so the quantity itself is what multiplies it, rung or no
    // rung. Money is `at()`'s business and has no opinion between rungs.
    function Q(){ return S.q || 1; }
    function noCost(){ return S.m === 'c' && !at(); }
    function unit(){ return S.m === 'w' ? ' lb'
                          : S.m === 't' ? '' : (cur ? ' '+cur : ''); }
    // Minutes are canonical everywhere underneath; `H:MM` past the hour is how
    // a shop says a build time out loud, and `ops.hhmm` prints the same figure
    // the same way on the command line.
    function hhmm(v){
      if(!isFinite(v)) return '--';
      if(v < 60) return fmt(v, v < 10 ? 2 : 1) + ' min';
      var h = Math.floor(v/60), m = Math.round(v - h*60);
      if(m === 60){ h++; m = 0; }
      return h + ':' + (m < 10 ? '0' : '') + m;
    }
    // **Everything on screen is PER UNIT BUILT.** A build total is the wrong
    // number to look at a design with: it moves when you change the quantity
    // for reasons that are about pack sizes rather than about the machine, and
    // one machine's weight does not become a different fact because you are
    // making a hundred of them.
    //
    // For money that division is not just arithmetic. The figure divided is the
    // AMORTIZED cost, so where a minimum forced you to buy 292 and use 30, the
    // 30 carry their share at the price the 292 bought (see quotes.Priced) --
    // which is why the build quantity still changes the per-unit price even
    // though the number is per unit. What leaves the bank is a separate figure
    // and says so. For weight the division exactly undoes the multiplication in
    // `calc`, so the rung has no effect on the weight views at all.
    function per(v){ return v / Q(); }
    // A quantity is per unit in weight and time mode for the same reason the
    // figure is. In cost mode it stays the build's, because that is the number
    // the price break and the minimum were decided on and the one a purchase
    // order says.
    function perQty(q){ return S.m === 'c' ? q : q / Q(); }
    // Per-unit prices go small -- a washer at a build of 1000 is fractions of a
    // cent -- and 0.00 is not a price. Widen the decimals rather than round a
    // real number away to nothing.
    function dp(v){ return S.m === 'w' ? 3 : (Math.abs(v) < 1 ? 4 : 2); }
    function money(v){
      var x = per(v);
      if(S.m === 't') return hhmm(x);
      return fmt(x, dp(x)) + unit();
    }
    function label(n){
      var b = n.rev ? n.pn+'.V'+n.rev : n.pn;
      // An assembly's own labour is a place in the tree like any other and
      // needs a name of its own, or the `every part` view folds it into the
      // part number it belongs to and the two become one unreadable row.
      return n.own ? b + ' · assembly labour' : b;
    }
    function key(n){ return label(n) + '@' + (n.path||''); }

    // A row's overlay, by the index baked onto the leaf. Everything that
    // changes with quantity lives here and nowhere else.
    function ov(n, field){
      var a = at();
      if(n.lot) return n[field] || '';
      if(!a || n.r === undefined) return '';
      return D.strs[a[field][n.r]] || '';
    }

    // The sets are children of the root in cost mode and absent in weight
    // mode, because a purchase does not weigh anything. See the module
    // docstring: they are the one thing here that is not a place in the tree.
    // Built once per rung and kept: `calc` writes values onto these objects
    // and every view reads them back, so handing out a fresh copy each time
    // would compute a total nothing could see.
    var lotCache = {};
    function lotRows(){
      // Keyed by the QUANTITY, which is what the state holds: which sets are
      // worth buying is a different answer on every rung, and handing back the
      // ones computed for a different rung would put the wrong purchase on
      // screen beside the right parts.
      var k = 'q' + S.q;
      if(lotCache[k]) return lotCache[k];
      var a = at(), made = [];
      if(a) made = a.lots.map(function(l, i){
        var c = {}; for(var p in l) c[p] = l[p];
        c.lot = true; c.kids = []; c.rev = null; c.path = 'lot' + i;
        return c;
      });
      lotCache[k] = made;
      return made;
    }
    // **An assembly's own bench work is drawn as a child of itself.** A
    // treemap means a parent's area is the sum of its children's, and time is
    // the one measure where the parent has work of its own that is NOT a
    // decomposition of what is below it -- see the module docstring. Without a
    // tile the assembly labour would be invisible in exactly the picture it
    // usually dominates; with one the areas still add up. Cached on the node
    // for the same reason the lots are: `calc` writes values onto these and
    // every view reads them back.
    function own(n){
      if(!n._own) n._own = {pn:n.pn, rev:n.rev, own:true, kids:[],
                            desc:'bench work to assemble it, given its parts',
                            qty:n.qty, te:n.te, tsu:n.tsu};
      return [n._own];
    }
    function kidsOf(n){
      // **A subassembly a vendor sells whole is a leaf for money and a branch
      // for weight.** It has one price and no separately bought contents, so in
      // cost mode the walk stops at it -- which is the same thing `cost` did
      // when it priced the build. Its parts are still in there, and switching
      // to weight opens it back up.
      if(S.m === 'c' && n.r !== undefined && n.kids && n.kids.length) return [];
      var k = n.kids || [];
      if(n === D.tree && S.m === 'c') return k.concat(lotRows());
      if(S.m === 't' && k.length && (n.te || n.tsu)) return k.concat(own(n));
      return k;
    }

    // Value in the ACTIVE measure. Weight scales with the build; money does
    // not, so money comes out of the rung's own costing -- see the docstring.
    function calc(n, prefix){
      n.path = prefix;
      var kids = kidsOf(n), v = 0, su = 0;
      if(kids.length){
        for(var i=0;i<kids.length;i++){
          v += calc(kids[i], prefix+'/'+i);
          su += kids[i]._s || 0;
        }
      } else if(n.lot){
        v = S.m === 'c' ? (n.c||0) : 0;
      } else if(S.m === 'w'){
        v = (n.w||0) * Q();
      } else if(S.m === 't'){
        // **Run time scales with the pieces and setup does not.** That split
        // is the whole reason a shop time has two halves, and it is why the
        // per-unit figure falls as the build grows without anything being
        // quoted or looked up: `each + setup/qty`, exact at every quantity.
        su = n.tsu || 0;
        v = (n.te||0) * Q() + su;
      } else {
        var a = at();
        v = (a && n.r !== undefined) ? (n.qty * Q() * a.each[n.r]) : 0;
      }
      n._v = v;
      n._s = su;
      n._q = n.lot ? n.qty : n.qty * Q();
      return v;
    }

    function leaves(n, out){
      var kids = kidsOf(n);
      if(!kids.length){ out.push(n); return out; }
      for(var i=0;i<kids.length;i++) leaves(kids[i], out);
      return out;
    }

    // -- the four views ----------------------------------------------------
    function draw(){
      calc(D.tree, '');
      var root = path[path.length-1];
      canvas.hidden = S.v !== 'map';
      table.hidden = S.v === 'map';
      drawStats(root);
      drawCrumbs();
      drawGaps();
      if(noCost()){
        // A quantity nobody costed. Cost does not scale, so there is no
        // honest figure to show here -- see the module docstring -- and the
        // rungs that were costed are one click away.
        var rungs = [];
        for(var i=0;i<D.at.length;i++) rungs.push(D.at[i].q);
        var say = '<p class="changed" style="padding:1rem">Nothing was costed '
          + 'for a build of ' + num(S.q) + '. Cost does not scale &mdash; price '
          + 'breaks and minimums are the whole point &mdash; so this page will '
          + 'not multiply one of the answers it has into one it does not. It '
          + 'carries ' + rungs.join(', ') + '.'
          + (D.reload ? ' <a href="' + esc(D.reload.replace('%s', S.q))
                        + '">Cost ' + num(S.q) + ' properly</a>.'
                      : ' <code>slimpdm cost --qty ' + num(S.q) + '</code>, or '
                        + 'the server, will price it.')
          + ' Weight is per unit and unaffected by any of this.</p>';
        canvas.innerHTML = say;
        table.innerHTML = say;
        return;
      }
      if(S.v === 'map') drawMap(root);
      else if(S.v === 'tree') drawTree(root);
      else if(S.v === 'lines') drawFlat(root, kidsOf(root), false);
      else drawFlat(root, foldByPn(root), true);
    }

    function drawStats(root){
      // The unit lives in the caption, not twice. `money()` carries it for a
      // tile, where there is no caption to carry it.
      var out = [], a = at();
      out.push(['<b>' + money(root._v) + '</b>',
                S.m === 'w' ? 'each, from the BOM'
              : S.m === 't' ? 'each, at a build of ' + num(Q())
                            : 'each, amortized over ' + num(Q())]);
      if(S.m === 'w' && root.mw !== undefined)
        out.push(['<b>' + money(root.mw*Q()) + '</b>', 'each, measured itself']);
      if(S.m === 't'){
        // The whole build, because a shop schedules the batch and not the
        // unit -- and the setup inside it, because that is the half of the
        // figure that does NOT come down when you make more.
        out.push(['<b>' + hhmm(root._v) + '</b>', 'this build']);
        if(root._s)
          out.push(['<b>' + hhmm(root._s) + '</b>', 'of it setup, once']);
      }
      if(S.m === 'c' && a && root === D.tree){
        // The whole-build figures stay, because per-unit answers "what does one
        // cost" and neither of these does: one is the cheque, the other is what
        // the build consumes. All three are wanted and none substitutes.
        out.push(['<b>' + fmt(root._v, 2) + unit() + '</b>', 'this build']);
        out.push(['<b>' + fmt(a.outlay, 2) + unit() + '</b>',
                  'to buy, minimums and all']);
      }
      var below = leaves(root, []), names = {}, distinct = 0;
      for(var i=0;i<below.length;i++){
        var k = label(below[i]);
        if(!names[k]){ names[k] = 1; distinct++; }
      }
      out.push(['<b>' + below.length + '</b>', 'line items below']);
      // Positions and part numbers are different counts and the gap between
      // them is worth seeing: forty lines made of twelve part numbers is a
      // different machine from forty made of forty.
      out.push(['<b>' + distinct + '</b>', 'distinct part numbers']);
      if(S.m === 'c' && a && a.leaddays !== null && root === D.tree)
        out.push(['<b>' + esc(a.lead) + '</b>', 'longest lead']);
      if(root !== D.tree)
        out.push(['<b>' + (100*root._v/(D.tree._v||1)).toFixed(1) + '%</b>',
                  'of the whole']);
      stats.innerHTML = out.map(function(r){
        return '<li>' + r[0] + '<span>' + r[1] + '</span></li>'; }).join('');
    }

    function drawGaps(){
      var bits = [], a = at();
      if(S.m === 'w' && D.wgaps)
        bits.push(D.wgaps + ' line item(s) carry no weight at all, so they have '
          + 'no area here — an absence, not a small tile');
      if(S.m === 'c' && a && a.gaps)
        bits.push(a.gaps + ' line item(s) have no price at this quantity, so '
          + 'the total is a lower bound. A part a set covers is not one of '
          + 'them: its money is on the set.');
      if(S.m === 't' && D.tgaps)
        bits.push(D.tgaps + ' line item(s) have no operations on file, so they '
          + 'have no area here and the total is a lower bound — an '
          + 'absence, not a tile too small to see');
      if(S.m === 'c' && D.asof) bits.push('quotes live on ' + D.asof);
      gapsEl.innerHTML = bits.map(esc).join(' · ');
    }

    function drawCrumbs(){
      crumbs.innerHTML = '';
      for(var i=0;i<path.length;i++) (function(i){
        if(i){ var sep = document.createElement('span');
               sep.textContent = '/'; crumbs.appendChild(sep); }
        var b = document.createElement('button');
        b.textContent = label(path[i]);
        if(i === path.length-1) b.className = 'here';
        b.addEventListener('click', function(){
          path = path.slice(0, i+1); hide(); go();
        });
        crumbs.appendChild(b);
      })(i);
      if(path.length > 1){
        var up = document.createElement('span');
        up.className = 'k';
        up.innerHTML = '&nbsp;&mdash; every view below is this branch only; '
                     + 'Esc goes back out';
        crumbs.appendChild(up);
      }
    }

    // -- map ---------------------------------------------------------------
    function drawMap(root){
      canvas.innerHTML = '';
      var W = canvas.clientWidth, H = canvas.clientHeight;
      if(!root._v){
        canvas.innerHTML = '<p class="note" style="padding:1rem">Nothing here '
          + 'has ' + (S.m === 'w' ? 'a weight'
                     : S.m === 't' ? 'an operation' : 'a price') + ' on file, so '
          + 'there is nothing to draw. The other views say which.</p>';
        return;
      }
      place(kidsOf(root), 0, 0, W, H, 0, null);

      function place(kids, x, y, w, h, depth, hue){
        var items = [], i;
        for(i=0;i<kids.length;i++)
          if(kids[i]._v > 0) items.push({v:kids[i]._v, n:kids[i], i:i});
        items.sort(function(a,b){ return b.v - a.v; });
        var laid = squarify(items, x, y, w, h);
        for(i=0;i<laid.length;i++){
          var r = laid[i];
          // One hue per direct child of what you are looking at; everything
          // below it is a shade of that hue, so a branch reads as a region
          // before you have read a label.
          var myHue = hue === null ? (r.it.i*GOLD) % 360 : hue;
          // Siblings deeper down are told apart by a few degrees each, never
          // more than ten: past that a branch stops reading as one colour,
          // which is the only thing the colour is for.
          var spread = (hue === null || laid.length < 2) ? 0
                     : (i/(laid.length-1) - 0.5) * 20;
          tile(r.it.n, r, depth, (myHue + spread + 360) % 360);
        }
      }

      function tile(n, r, depth, hue){
        var kids = kidsOf(n).length,
            open = kids && r.w > MINW && r.h > MINH && depth < 3;
        n._hue = hue;
        var light = Math.max(24, 62 - depth*9), el = document.createElement('div');
        el.className = 'bd-tile' + (open ? ' branch' : '')
                     + (kids ? ' zoomable' : '') + (n.own ? ' bd-own' : '');
        el.style.cssText = 'left:'+r.x+'px;top:'+r.y+'px;width:'+Math.max(0,r.w-1)
          + 'px;height:'+Math.max(0,r.h-1)+'px;background:'+hsl(hue, n, light)
          + ';color:' + (light < 52 ? '#fff' : '#111');
        if(r.w > 34 && r.h > 15){
          var b = document.createElement('b');
          // **An open branch has one line to say everything in.** Its children
          // are drawn over the rest of it, so a figure on a second line is a
          // figure nobody sees -- which is how every nested assembly ended up
          // labelled but unmeasured.
          b.textContent = open ? label(n) + '   ' + money(n._v) : label(n);
          el.appendChild(b);
          if(!open && r.h > 30){
            var s = document.createElement('s');
            s.textContent = money(n._v)
              + (perQty(n._q) ? '  x'+num(perQty(n._q)) : '');
            el.appendChild(s);
          }
        }
        el.addEventListener('mousemove', function(e){ show(n, e); });
        el.addEventListener('mouseleave', hide);
        // Every tile swallows its own click, zoomable or not. Without that a
        // click on a leaf reaches the canvas and zooms OUT, which is the
        // opposite of what clicking a part looks like it should do.
        el.addEventListener('click', function(e){
          e.stopPropagation();
          if(kids){ path.push(n); hide(); go(); }
        });
        canvas.appendChild(el);
        if(open) place(kidsOf(n), r.x+2, r.y+16, r.w-5, r.h-19, depth+1, hue);
      }
    }

    function hsl(hue, n, light){
      return 'hsl(' + hue.toFixed(1) + ',' + (n.lot ? 18 : 52) + '%,'
           + light + '%)';
    }

    // -- tree --------------------------------------------------------------
    function drawTree(root){
      var out = [], total = root._v || 1;
      function walk(n, depth){
        var kids = kidsOf(n), k = n.path, shut = folded[k];
        out.push(row(n, depth, kids.length ? (shut ? '+' : '−') : '', total));
        if(shut) return;
        kids.slice().sort(function(a,b){ return b._v - a._v; })
            .forEach(function(c){ walk(c, depth+1); });
      }
      kidsOf(root).slice().sort(function(a,b){ return b._v - a._v; })
                  .forEach(function(c){ walk(c, 0); });
      table.innerHTML = '<table><thead><tr><th>part</th><th>description</th>'
        + '<th class="num">qty</th><th class="num">' + head() + '</th>'
        + '<th class="num">share</th><th>from</th></tr></thead><tbody>'
        + out.join('') + '</tbody></table>';
      wire();

      function row(n, depth, mark, total){
        var pad = 'padding-left:' + (depth*1.2 + 0.6) + 'rem';
        var fold = mark ? '<span class="fold" data-fold="' + esc(n.path) + '">'
                        + mark + '</span>' : '<span class="fold"></span>';
        return '<tr' + (kidsOf(n).length ? ' data-zoom="'+esc(n.path)+'"' : '')
          + '><td class="pn" style="' + pad + '">' + fold + link(n) + '</td>'
          + '<td>' + esc(n.desc || '') + '</td>'
          + '<td class="num">' + num(perQty(n._q)) + '</td>'
          + '<td class="num">' + cell(n) + '</td>'
          + '<td class="num">' + (100*n._v/total).toFixed(1) + '%</td>'
          + '<td class="note">' + esc(why(n)) + '</td></tr>';
      }
    }

    // What the `from` column says: the quote it came from, or why there is no
    // money on this line.
    function why(n){
      if(n.own) return 'this assembly’s own bench work, on top of its parts';
      if(S.m === 't' && n.nt) return 'no operations on file for it';
      return ov(n, 'from') || ov(n, 'note')
          || (n['in'] ? n['in'] + ' is bought whole' : '');
    }

    // -- flat tables: direct lines, or every part folded by number ---------
    function drawFlat(root, items, folded_by_pn){
      var total = root._v || 1, sorted = items.slice();
      sorted.sort(function(a,b){
        if(sortBy === 'pn') return sortDir * label(a).localeCompare(label(b));
        if(sortBy === 'qty') return sortDir * (a._q - b._q);
        return sortDir * (a._v - b._v);
      });
      var body = sorted.map(function(n){
        return '<tr><td class="pn">' + link(n) + '</td>'
          + '<td>' + esc(n.desc || '') + '</td>'
          + '<td class="num">' + num(perQty(n._q)) + '</td>'
          + '<td class="num">' + cell(n) + '</td>'
          + '<td class="num">' + (100*n._v/total).toFixed(1) + '%</td>'
          + '<td class="note">' + esc(why(n)) + '</td></tr>';
      }).join('');
      var what = folded_by_pn
        ? '<p class="note">Every line item below this branch, <b>folded by part '
          + 'number</b> &mdash; the same part reached from three places is one '
          + 'row here and three tiles on the map. Subassemblies are not listed: '
          + 'they are made, and what they cost is their contents.</p>'
        : '<p class="note">The lines of this branch’s own BOM, biggest '
          + 'first. A subassembly’s figure is everything under it.</p>';
      table.innerHTML = what + '<table><thead><tr><th data-s="pn">part</th>'
        + '<th>description</th><th class="num" data-s="qty">qty</th>'
        + '<th class="num" data-s="v">' + head() + '</th>'
        + '<th class="num">share</th><th>from</th></tr></thead><tbody>'
        + body + '</tbody></table>';
      wire();
    }

    function foldByPn(root){
      var by = {}, all = leaves(root, []);
      all.forEach(function(n){
        var k = label(n), e = by[k];
        if(!e){ e = by[k] = {pn:n.pn, rev:n.rev, desc:n.desc, r:n.r, lot:n.lot,
                             note:n.note, from:n['from'], row:n.row,
                             _v:0, _q:0, kids:[], path:n.path}; }
        e._v += n._v; e._q += n._q;
      });
      return Object.keys(by).map(function(k){ return by[k]; });
    }

    function head(){ return S.m === 'w' ? 'lb'
      : S.m === 't' ? 'time each'
      : ('each' + (cur ? ' ('+cur+')' : '')); }
    function cell(n){
      if(n._v) return S.m === 't' ? hhmm(per(n._v))
                                  : fmt(per(n._v), dp(per(n._v)));
      return '<span class="none" title="' + esc(why(n)) + '">&mdash;</span>';
    }
    function link(n){
      var sw = n._hue !== undefined
        ? '<span class="swatch" style="background:' + hsl(n._hue, n, 55) + '"></span>' : '';
      if(!D.href || n.lot || n.own) return sw + esc(label(n));
      return sw + '<a href="' + esc(D.href.replace('%s', encodeURIComponent(n.pn)))
           + '">' + esc(label(n)) + '</a>';
    }

    // Sorting and folding are bound after every render, because the tables are
    // built fresh each time and a handler on a table that no longer exists is
    // a click that does nothing.
    function wire(){
      table.querySelectorAll('th[data-s]').forEach(function(th){
        th.addEventListener('click', function(){
          var s = th.getAttribute('data-s');
          sortDir = (sortBy === s) ? -sortDir : (s === 'pn' ? 1 : -1);
          sortBy = s; draw();
        });
      });
      table.querySelectorAll('[data-fold]').forEach(function(f){
        f.addEventListener('click', function(e){
          e.stopPropagation();
          var k = f.getAttribute('data-fold');
          folded[k] = !folded[k]; draw();
        });
      });
      table.querySelectorAll('tr[data-zoom]').forEach(function(tr){
        tr.addEventListener('dblclick', function(){
          var n = find(D.tree, tr.getAttribute('data-zoom'));
          if(n){ path.push(n); go(); }
        });
      });
    }

    function find(n, p){
      if(n.path === p) return n;
      var kids = kidsOf(n);
      for(var i=0;i<kids.length;i++){
        var got = find(kids[i], p);
        if(got) return got;
      }
      return null;
    }

    // -- the tooltip -------------------------------------------------------
    function show(n, e){
      var total = D.tree._v || 1;
      var rows = [
        ['description', n.desc],
        ['quantity', num(perQty(n._q))],
        [S.m === 'w' ? 'weight' : S.m === 't' ? 'time'
                                : ('cost' + (cur ? ' ('+cur+')' : '')),
         n._v ? money(n._v) : ''],
        ['share of the whole', (100*n._v/total).toFixed(1) + '%'],
        // Setup earns its own line wherever there is any: it is the part of
        // the figure that does not come down when you build more, and a
        // per-unit number with it silently folded in invites exactly the
        // wrong conclusion about batching.
        ['of it setup, once per batch',
         S.m === 't' && n._s ? hhmm(n._s) + ' over the build' : ''],
        ['measured itself', n.mw === undefined || S.m !== 'w' ? '' :
            fmt(n.mw,3) + ' lb' + (Math.abs(n.mw-n.w) > 0.05
              ? '  (its BOM adds up to ' + fmt(n.w,3) + ')' : '')],
        ['from', ov(n, 'from')],
        ['its row', ov(n, 'row')]
      ];
      var out = '<b>' + esc(label(n)) + '</b>';
      for(var i=0;i<rows.length;i++) if(rows[i][1])
        out += '<div><span class="k">' + rows[i][0] + '</span> '
             + esc(rows[i][1]) + '</div>';
      var note = ov(n, 'note') || (n.miss ? 'not in the vault' : '')
               || (n.nw && S.m === 'w' ? 'no weight recorded' : '')
               || (n.nt && S.m === 't' ? 'no operations on file' : '')
               || (n['in'] ? 'no price of its own: ' + n['in']
                             + ' is bought whole' : '');
      if(note) out += '<div class="n">' + esc(note) + '</div>';
      if(kidsOf(n).length)
        out += '<div class="k">' + kidsOf(n).length + ' line(s) below &mdash; '
             + 'click to zoom in</div>';
      tip.innerHTML = out;
      tip.hidden = false;
      var pad = 14, tw = tip.offsetWidth, th = tip.offsetHeight;
      tip.style.left = Math.min(e.clientX + pad, window.innerWidth - tw - 8) + 'px';
      tip.style.top  = Math.max(8, Math.min(e.clientY + pad,
                                window.innerHeight - th - 8)) + 'px';
    }
    function hide(){ tip.hidden = true; }

    // -- the switches ------------------------------------------------------
    // The zoom travels as part numbers rather than child indexes, so the
    // address bar says where you are in words -- `z=SC-A101.V3/SC-A199.V1`.
    // A stale one (a BOM that changed under a bookmark) resolves as far as it
    // can and stops, which lands you above the branch you meant instead of
    // nowhere.
    function zpath(){
      var out = [];
      for(var i=1;i<path.length;i++) out.push(label(path[i]));
      return out.join('/');
    }
    function resolve(z){
      var out = [D.tree], n = D.tree;
      if(!z) return out;
      var want = z.split('/');
      for(var i=0;i<want.length;i++){
        var kids = kidsOf(n), hit = null;
        for(var k=0;k<kids.length;k++)
          if(label(kids[k]) === want[i]){ hit = kids[k]; break; }
        if(!hit) break;
        n = hit; out.push(n);
      }
      return out;
    }

    function readURL(){
      var p;
      try { p = new URLSearchParams(location.search); } catch(e) { return; }
      var m = p.get('m');
      if(m === 'w' || (m === 'c' && D.at.length) || (m === 't' && D.timed)) S.m = m;
      var v = p.get('v');
      if(VIEWS.indexOf(v) >= 0) S.v = v;
      var q = parseFloat(p.get('q'));
      if(q > 0) S.q = q;         // a rung, or one somebody typed
      S.z = p.get('z') || '';
    }

    function writeURL(){
      var p;
      try { p = new URLSearchParams(location.search); } catch(e) { return; }
      p.set('m', S.m);
      p.set('v', S.v);
      if(RUNGS.length) p.set('q', S.q); else p.delete('q');
      if(S.z) p.set('z', S.z); else p.delete('z');
      var qs = p.toString();
      try {
        // Fails on a page opened from the filesystem, where there is no origin
        // to write history against. The view still works; it just cannot be
        // linked to, which is the right way round -- a generated page that has
        // been zipped and mailed has no server to come back to anyway.
        //
        // `replaceState`, not `pushState`: ten clicks around a breakdown should
        // not be ten presses of the back button to get out of the page.
        history.replaceState(null, '', location.pathname
          + (qs ? '?' + qs : '') + location.hash);
      } catch(e) {}
    }

    // The buttons are painted FROM the state, never the other way round.
    function paint(){
      var groups = [['.bd-measure', 'data-m', S.m],
                    ['.bd-view', 'data-v', S.v],
                    ['.bd-qty', 'data-q', String(S.q)]];
      groups.forEach(function(g){
        box.querySelectorAll(g[0] + ' button').forEach(function(b){
          b.setAttribute('aria-selected', b.getAttribute(g[1]) === g[2]);
        });
      });
      // A quantity nobody costed is not on any button, so the box it was typed
      // into is where it shows.
      if(typed && !at()) typed.value = S.q;
    }

    // The one way anything changes: set S, then everything follows from it.
    function go(){
      S.z = zpath();
      paint(); writeURL(); draw();
    }

    [['.bd-measure', 'data-m', 'm'], ['.bd-view', 'data-v', 'v'],
     ['.bd-qty', 'data-q', 'q']].forEach(function(g){
      box.querySelectorAll(g[0] + ' button').forEach(function(b){
        b.addEventListener('click', function(){
          var val = b.getAttribute(g[1]);
          S[g[2]] = (g[2] === 'q') ? parseFloat(val) : val;
          // A branch that only exists in one measure -- a set -- cannot be
          // where you are standing in the other. Fall back to the root rather
          // than to a tile that is not there.
          path = resolve(S.z);
          hide(); go();
        });
      });
    });

    // A quantity off the ladder. Where the page knows a URL that can cost it,
    // that is where it goes -- the answer comes back from the pricer rather
    // than from arithmetic in here. Otherwise it stands, and cost says why it
    // has nothing to show for it.
    var typed = box.querySelector('.bd-q');
    if(typed) typed.addEventListener('change', function(){
      var v = parseFloat(typed.value);
      if(!(v > 0)) return;
      for(var i=0;i<RUNGS.length;i++) if(RUNGS[i] === v){
        S.q = v; typed.value = ''; go(); return;
      }
      // Only cost has to go and ask. Time is `each + setup/qty` and is exact
      // at a quantity nobody baked, so a number typed here is answered where
      // it stands rather than by a round trip.
      if(D.reload && S.m === 'c'){ location.href = D.reload.replace('%s', v); return; }
      S.q = v; go();
    });

    function out(){
      if(path.length > 1){ path.pop(); hide(); go(); }
    }
    canvas.addEventListener('click', out);
    canvas.addEventListener('keydown', function(e){
      if(e.key === 'Escape') out();
    });
    var t; window.addEventListener('resize', function(){
      clearTimeout(t); t = setTimeout(function(){ if(S.v === 'map') draw(); }, 120);
    });
    // Something else moving the address bar -- a link into this page, the
    // back button arriving from somewhere -- is the URL telling the view what
    // to be, which is the whole point of putting it there.
    window.addEventListener('popstate', function(){
      readURL(); path = resolve(S.z); paint(); draw();
    });

    // Read, do not write. Arriving at a page should not rewrite its address
    // before you have touched anything; the first click is what puts the view
    // in the URL, and from then on a refresh brings it back.
    readURL();
    if(!D.at.length && S.m === 'c') S.m = 'w';
    if(!D.timed && S.m === 't') S.m = 'w';
    path = resolve(S.z);
    // What the URL asked for may not exist any more; what it resolved to is
    // what is actually on screen, so the state says that rather than the wish.
    S.z = zpath();
    paint(); draw();
  }

  var MINW = %MINW%, MINH = %MINH%;
  document.querySelectorAll('.bd').forEach(make);
})();
""".replace("%MINW%", str(MIN_SPLIT_W)).replace("%MINH%", str(MIN_SPLIT_H))
