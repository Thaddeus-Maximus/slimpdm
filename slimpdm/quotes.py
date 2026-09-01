"""
Who quoted a part, when, for how long, and for how much at what quantity.

**The unit is a QUOTE.** A quote is one priced document from one vendor on one
day, for particular revisions of particular parts. **Every file in `quotes/` is
a LIST of them** -- YAML or JSON, nothing above the list, each item a whole
quote:

```yaml
# quotes/oshcut.yaml
- vendor: OSHCUT
  kind: custom                # standard | custom | manual
  issued: 2026-07-14
  valid_through: 2026-10-12
  reference: Q-88213          # the vendor's own number
  currency: USD
  leadtime: 2 weeks           # what the document says, for every part on it
  parts:
    SC-0155:
      rev: 5                  # which revision of SC-0155 this prices
      sku: LASER-0155
      moq: 1
      leadtime: 7-10 days     # this part is quicker than the rest of the quote
      breaks:
        - {qty: 1,  price: 3.39}
        - {qty: 25, price: 2.85}
    SC-0160:
      rev: [4, 5]             # unchanged between them, so it prices both
      breaks: [{qty: 1, price: 8.00}]

- vendor: OSHCUT              # the same vendor, quoting again in August
  kind: standard
  issued: 2026-08-04
  parts:
    SC-0155:
      rev: 6
      breaks: [{qty: 1, price: 3.55}]
```

**A file is a container, not a claim.** One per vendor is a good habit and
nothing depends on it: a file can hold one email's worth of quotes across four
vendors, or a project's, or a year's. What it cannot do is add anything to what
its quotes say, because there is nowhere left for it to say it. `vendor`,
`kind`, `issued`, `currency` and `leadtime` are all aspects of a
QUOTE -- a document has a vendor and a date, a folder does not, and every
version of this shape that let a file carry defaults ended up with quotes whose
provenance depended on which file somebody filed them in.

That also settles what used to be the awkward case. One vendor quoting the same
part twice is two items in the list, and two prices for one part number never
have to pretend to be anything else. `parts:` stays a mapping, one part once,
so a repeated key inside a single quote is a genuine mistake -- YAML keeps the
last of two identical keys and silently drops the first, so it is reported here
rather than obeyed. A price that vanishes on load is worse than a file that
will not load.

**`rev:` belongs to the PART, and it is required on every one.** One number
or a list of them -- `rev: 5`, `rev: [4, 5]`. A part number is not something
you can buy; a revision of one is, and a vendor tooled for V4 and V5 has
nothing to sell you when the drawing moves to V6.

It sits on the part rather than on the quote because that is what it is about.
One email quotes SC-0007 at V5 and SC-0012 at V3 -- the vendor priced the
drawings you sent, and which drawing each line was for is a fact about that
line, not about the document that carried it. A quote-level `rev` would be a
default, and a default is how a part ends up priced at a revision nobody ever
wrote down for it.

There is deliberately **no "any revision"**. A revision was bumped for a
reason, so a price from before it wants confirming, and a line that quietly
kept applying across the bump is the expensive kind of wrong: it prices a build
against a drawing nobody is making. A part with no `rev:` is refused and prices
nothing until it says.

**`terms` is what the vendor wants paid, and when** -- `Net 30`, `2/10 net 30`,
`50% deposit, balance on shipment`, `prepaid`, `COD`. It belongs to the QUOTE
and not to a line: a vendor offers terms on a document, not on the third bolt
down. It is free text, kept in the vendor's own words, and it changes no
arithmetic here -- `cost` answers "what does this build cost", not "when does
the money leave", and a discount for paying early is a decision rather than a
price. Recording it means the answer is on file when somebody asks, and it is
the sort of thing you only find out you needed after the quote has expired.

(If a total ever wants to net a `2/10` discount or a schedule ever wants to
know when payment falls due, `leadtime_days` is the pattern to copy: parse the
words, keep the words.)

`kind` says what it would cost to get the number again -- `standard` is a list
price anyone can look up, `custom` is work made to our drawing, `manual` is a
number somebody gave you over the phone. It changes no arithmetic, and it is
the first thing you want to know when a figure surprises you.

**A part cut from stock is priced by the foot, once.** `SC-0298-18FT` is
eighteen feet of `SC-0298`, and the part number already says so -- that is what
the `-{n}{IN|MM|CM|FT}` convention is for. A vendor will sometimes quote the cut
piece, and then it is an ordinary quote like any other; far more often they
quote the raw stock per foot, and every length you cut out of it is priced from
that one number.

So a part in a quote may say `unit: ft` instead of a `rev:`. That marks the line
as a price for MATERIAL BY THE LENGTH, and `SC-0298-18FT`, `SC-0298-4FT` and
`SC-0298-30IN` all derive an offer from it: the breaks converted from per-foot
to per-piece, the minimum converted the same way, the lead time and the vendor
carried across unchanged. A quote written for the cut piece itself still wins if
it is cheaper -- both are offers, and `best` ranks them together.

Two consequences worth stating, because they are what makes this safe:

  - **A stock line names no revision, and needs none.** `rev:` is refused on a
    `unit:` line rather than made optional. A revision of `SC-0298-18FT`
    describes the cut -- the drawing, the finish, the ends -- and the metal on
    the vendor's rack is the same metal whatever we did to the drawing. So a
    stock offer supplies every revision of every variant cut from it, which is
    the one place the "no any revision" rule does not apply and the reason it
    does not is that the price was never about our drawing.
  - **A derived offer says it is derived.** It carries where it came from and
    how many feet went into it, and every page that shows an offer shows that,
    because a price nobody typed is exactly the price you want to be able to
    trace.

**A minimum on stock stays a minimum on stock.** A 100 ft minimum against an 18
ft piece is 5.56 pieces' worth of material, and that is what you pay for --
rounding it up to six whole pieces would invent a length nobody is buying, and
rounding it down would price a build below what the vendor will sell.

**Some prices are for a LOT rather than for a part.** A vendor quotes a set --
two of SC-0155, three of SC-0160 and one of SC-0161, 120.00 the set and 99.00
apiece if you take five. There is no per-part price anywhere in that document,
and manufacturing one by splitting the 120 across the three would be inventing
three numbers the vendor never gave and then costing a build out of them. So a
lot is recorded as the thing it is: `lots:` beside `parts:`, and its `breaks`
are counted in SETS.

```yaml
- vendor: OSHCUT
  kind: custom
  issued: 2026-07-14
  lots:
    - name: bracket set
      contents:
        SC-0155: {rev: 5,      qty: 2}
        SC-0160: {rev: [4, 5], qty: 3}
        SC-0161: {rev: 1,      qty: 1}
      breaks:
        - {qty: 1, price: 120.00}   # one set
        - {qty: 5, price: 99.00}    # five sets or more, each
```

Everything a part line says, a lot line says the same way and means the same
thing: `rev:` per part inside `contents:`, because the vendor priced particular
drawings; `moq:` in sets; `leadtime:` falling back to the quote's; `breaks:` a
floor and not a bracket. What differs is only what the price is FOR.

**A lot prices a build only when the build wants all of it.** Every part in the
set has to be one the BOM needs, at a revision the set covers -- a lot with one
part in it this build has no use for is not a price for this build, and buying
a set for the two thirds of it you want is a decision rather than something to
infer from a file. Such a lot is reported as available, not used.

**You buy whole sets, and how many is decided by trying them.** A build needing
4/3/1 out of a 2/3/1 set can take one set and buy the two extra SC-0155 loose,
or take two sets and have three SC-0160 and one SC-0161 left over -- and which
is cheaper depends on the numbers rather than on a principle. So every whole
count from one set up to the count that covers the build is costed, the
remainder of each priced from the ordinary per-part quotes, and the cheapest
wins. The costing says which count it chose, what the sets covered and what was
left over, because a figure that came out of a search is exactly the one that
has to show its working.

**A lot competes on OUTLAY, like a vendor.** It is used only if buying the set
really is cheaper than buying the parts, against the same quotes `best` would
have picked -- with one thing ranked ahead of the money: a lot that prices a
part nothing else prices closes a gap, and closing a gap beats saving money on
a build that could not be bought at all. Where several lots overlap they are
taken one at a time, biggest saving first, each decided against what the build
still needs after the ones before it. That is a stated rule rather than a
search over combinations, and it is exact whenever the lots do not overlap.

**A lot of ONE part is a pack price**, and it needs nothing special to work:
`contents: {SC-0410: {rev: 2, qty: 100}}` is a box of a hundred priced as a
box, which is a different fact from a hundred-piece minimum on a per-piece
price and was not sayable before.

Four things this deliberately is not:

  - **Not in the vault.** A price is not a revision. It changes without the
    part changing, it is renegotiated, it goes stale -- freezing it write-once
    would mean a new revision of a bolt every time a quote expired. Quote
    files are ordinary editable files, read at the moment you ask.
  - **Not one quote per part.** Several may cover the same part number, from
    one vendor or many; that is the point. `best` picks the cheapest at the
    quantity you asked for and says which quote it came from, so a surprising
    answer is traceable.
  - **Not a stock system.** There is no on-hand, no reservation, and no
    lead-time arithmetic beyond reporting the longest one. It answers "what
    would this assembly cost to buy, and how long before the last of it turns
    up" and stops there.
  - **Not a purchase record.** A quote is what you were offered, not what you
    paid or from whom. "Who did we actually buy from last time" is a different
    question and this does not answer it.

**A price break is a floor, not a bracket.** `qty: 50, price: 0.31` means "50
or more, each at 0.31". The applicable break is the highest one at or below the
quantity, and a quantity below the lowest break is never extrapolated down to
it -- vendors do not sell one of something at the hundred-off price, and a
total built on pretending they do is wrong in the expensive direction.

**The lowest break is therefore a minimum, and is costed as one.** A part
needed once whose cheapest line starts at 100 is not an unpriced part: it is a
part you buy 100 of. Refusing to price it said "nobody has quoted this" about
something a vendor has quoted, and sent somebody chasing a quote already on
file -- while the real fact, that this build has to buy 99 more than it uses,
went unsaid. So a lowest break of 100 is read exactly as `moq: 100` would be:
`bought` is 100, `outlay` is the hundred, `amortized` is the one, and
`Costing.overbuy` counts the rest. See `_extend`.

That leaves `moq:` worth writing only where the vendor's minimum DIFFERS from
their lowest break -- a 250-piece minimum on a line that breaks at 100. Where
they are the same number, writing it changes nothing and omitting it no longer
costs you the price.

**A minimum is recorded, and the cost is amortized.** `moq:` is a fact about
the vendor and it is kept: you cannot buy three of something sold in
hundreds. But charging the whole hundred to a build that uses three makes a BOM
look wildly expensive, makes the same part get cheaper as the build gets
bigger, and reports a pack size as though it were a design decision. So every
priced line carries BOTH figures and each is labelled -- see `Priced`:

  - **amortized** -- what this build uses, at the price you get for buying the
    minimum. It is what a BOM is worth, and the number to compare two designs
    on. This is `Costing.total`.
  - **outlay** -- the whole minimum, because that is what the vendor will
    sell. It is what a purchase order says, and what leaves the bank. This is
    `Costing.outlay`, and `Costing.overbuy` is the difference.

`each` is taken at the quantity actually BOUGHT. A minimum that pushes you onto
a better break really does buy the material more cheaply, and amortizing at a
price you did not pay would be wrong in the other direction.

**Which vendor is cheapest is still decided by outlay**, not by the amortized
share: a vendor with a hundred-piece minimum can quote the lowest each -- and
so the lowest amortized cost -- and still be the wrong place to buy three from,
because buying three there means buying a hundred.

**`leadtime:` is what the vendor said, in their words.** `6 weeks`, `60-90
days ARO`, `in stock`, `2-3 weeks, longer if they have to pour`. It is a string
because that is what the fact is: a vendor does not tell you 42, they tell you
something hedged, and a field that only took a number forced the hedge into a
comment beside it -- which is where every real file put it, so the file already
knew this before the code did.

The words are never rewritten. What is derived from them, for ordering and for
schedules, is a number of calendar days, by rules that are stated rather than
clever:

  - **A range means its slow end.** `60-90 days` is 90. A schedule built on the
    optimistic end of a range the vendor hedged is wrong in the expensive
    direction, which is the same reason a price break is a floor.
  - **`in stock`, `same day`, `on hand` mean zero**, which is a real answer and
    a different one from saying nothing -- but only when the string names no
    number at all. "60-90 days, but they often have stock" is ninety days with
    a hope attached, and scheduling the hope is how a build waits on stock
    nobody promised.
  - **Weeks are 7 days and months are 30**, calendar, because a vendor saying
    "three weeks" means three weeks and applying our holidays to their factory
    would be inventing detail. **Business days are converted at 7/5** and
    rounded up, which is the one guess here and is made explicitly rather than
    by pretending ten working days is ten days.
  - **Anything with no number in it is unknown**, and unknown is reported, not
    treated as instant. The string is still displayed -- "call for
    availability" is worth reading even though nothing can schedule it.

**The schedule takes the longest lead.** Ten parts arriving in a week and one
arriving in ten weeks is a ten-week build, so a costing reports the longest
among the offers it actually priced from, quotes that offer's own words, and
names the part that sets it -- an average would describe a delivery nobody is
waiting for. A part whose quote says nothing is reported as unknown rather than
counted as instant, because a schedule silently built on the parts that
happened to mention a number is a schedule that is wrong in the same expensive
direction.

**Cheapest and soonest are different questions**, and `best` answers the first.
The lead time a costing reports is the lead of the quotes the total was built
from, not the shortest available -- so a part page lists every offer's lead
beside its price, because the decision to pay more to wait less is yours and
this cannot make it for you.

**A quote that ran out is not a cheap quote.** It is excluded from the total
and reported as expired -- not dropped, because the vendor is right there and
the number was real last month, and not counted, because it is not a price.
The same goes for a quote a later one from that vendor replaced: `sort_offers`
is where all of that is decided, once, so a page and a report cannot disagree
about why a part has no price.
"""

from __future__ import annotations

import math
import re
from datetime import date
from pathlib import Path
from typing import NamedTuple, Optional

from . import partnum, paths

DIRNAME = "quotes"
SUFFIXES = (".yaml", ".yml", ".json")

# What this directory used to be called, back when a file was one vendor. Kept
# only to say so: a project that still has one is a project whose prices have
# silently stopped being read, and an empty `quotes/` looks identical to a
# project that never had any.
LEGACY_DIRNAME = "vendors"

# What kind of price this is. Not arithmetic -- every kind prices the same way
# -- but it is the first thing you want to know when a number surprises you,
# because it says what it would cost to get the number again.
STANDARD = "standard"    # list price: a web order, re-checkable in a minute
CUSTOM = "custom"        # priced for work made to our drawing
MANUAL = "manual"        # somebody quoted it: an email, a phone call
KINDS = (STANDARD, CUSTOM, MANUAL)


class Quote(NamedTuple):
    """
    One priced document: one item in one file's list.

    Everything that identifies the document is here, because a document is
    what it is -- the file it happens to sit in adds nothing. A price had
    nowhere to record when it was given, so nothing could tell a figure from
    last week from one from three years ago. It had nowhere to record when it
    stops being true, so an expired quote kept pricing builds. It had nowhere
    to record which revision it was a price for, so a quote for the old
    drawing went on pricing the new one.
    """

    vendor: str
    kind: str                       # one of KINDS
    issued: Optional[date]          # when the vendor gave it
    valid_through: Optional[date]   # after which it is not a price
    reference: str                  # the vendor's own quote number
    currency: str
    source: str                     # the file it came from
    leadtime: str = ""              # the document's own lead time, in its words
    terms: str = ""                 # payment terms, in the vendor's words
    pos: int = 1                    # which quote in that file, 1-based
    of: int = 1                     # how many quotes that file holds

    @property
    def lead_days(self) -> Optional[int]:
        """`leadtime` in calendar days, or None if it does not say a number."""
        return leadtime_days(self.leadtime)

    @property
    def where(self) -> str:
        """
        Which quote this is, in the form you would go and look at.

        A file is a list, so the filename alone does not identify a quote, and
        `source` is what every link and every editor addresses -- so the
        position rides alongside it rather than being baked into it. A file
        holding one quote says nothing extra, because `serpac.yaml #1` on a
        file with a single quote is noise.
        """
        return self.source if self.of < 2 else f"{self.source} #{self.pos}"

    def live_on(self, day: date) -> bool:
        """
        Was this a price on `day`?

        **An absent `valid_through` does not expire**, and that is the honest
        reading rather than a lenient one: a web list price has no expiry
        date, it just changes, and inventing a window would refuse to price a
        catalog bolt because nobody wrote down a date that does not exist. An
        absent `issued` is not in the future either -- an undated quote is
        treated as having always applied, because the alternative is
        discarding every file written before quotes had dates.
        """
        if self.issued and day < self.issued:
            return False
        return not (self.valid_through and day > self.valid_through)

    def expired_on(self, day: date) -> bool:
        """Specifically expired, as opposed to not yet issued."""
        return bool(self.valid_through and day > self.valid_through)

    def describe(self) -> str:
        bits = [self.kind]
        if self.issued:
            bits.append(self.issued.isoformat())
        if self.valid_through:
            bits.append(f"through {self.valid_through.isoformat()}")
        if self.reference:
            bits.append(self.reference)
        if self.terms:
            bits.append(self.terms)
        return " · ".join(bits)


# Words that mean "you are not waiting for this". A vendor writing them is
# making a statement, and it is a different statement from writing nothing.
IN_STOCK = ("in stock", "on hand", "same day", "immediate", "off the shelf",
            "stocked")

# Unit -> calendar days. Calendar, deliberately: a vendor saying "three weeks"
# means three weeks, and converting to working days would apply our holidays to
# their factory.
_LEAD_UNITS = (
    (r"\b(?:months?|mos?)\b", 30),
    (r"\b(?:weeks?|wks?)\b", 7),
    (r"\b(?:days?|d)\b", 1),
)

# Counted in words rather than digits. `couple` and `few` are read at their
# slow end for the same reason a range is: nobody is disappointed by early.
_WORD_NUMBERS = {"a": 1, "an": 1, "one": 1, "couple": 2, "two": 2, "few": 3,
                 "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                 "eight": 8, "nine": 9, "ten": 10, "twelve": 12}


def leadtime_days(text) -> Optional[int]:
    """
    What `leadtime:` means in calendar days, or None if nothing can be read.

    The string is the fact and this is a reading of it -- so it is generous
    about wording and specific about the two things that change an answer: a
    range resolves to its **slow end**, and business days are converted at 7/5
    and rounded up. Both are stated in the module docstring because a schedule
    is only as good as the rule that produced it.

    None rather than a guess when there is no number in it: "call for
    availability" is a real thing for a vendor to say and there is no honest
    number in it. The words are displayed either way.
    """
    if text is None:
        return None
    s = str(text).strip().lower()
    if not s:
        return None
    # **A stated number beats the words around it.** "60-90 days from the
    # vendor, but they often have stock" is a lead time of 90 days with a hope
    # attached, and reading the hope would schedule a build around stock nobody
    # has promised. So the stock words only decide it when nothing else does.
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", s)]
    if not nums:
        if any(w in s for w in IN_STOCK):
            return 0
        # "a week", "a couple of weeks", "a few days" -- quotes are written by
        # people, and a phrase this cannot count is reported as unknown, which
        # would make half the ordinary ways of saying "soon" unschedulable.
        nums = [v for w, v in _WORD_NUMBERS.items()
                if re.search(rf"\b{w}\b", s)]
        if not nums:
            return None
    # The slow end of anything that looks like a range.
    n = max(nums)
    per = 1
    for pattern, days in _LEAD_UNITS:
        if re.search(pattern, s):
            per = days
            break
    total = n * per
    if per == 1 and re.search(r"\b(?:business|working|work|biz)\b", s):
        # Ten working days is a fortnight. The one conversion here that is a
        # guess, made in the open rather than by counting them as calendar
        # days and quietly promising a week and a half.
        total = total * 7 / 5
    return int(math.ceil(total))


class Priced(NamedTuple):
    """
    What one line costs, once the vendor's minimum has had its say.

    **Two figures, because a minimum makes "what does it cost" two questions.**
    A build needing 30 flails out of a 292-piece coil consumes thirty flails'
    worth of material and writes a cheque for the coil. Reporting only the
    cheque makes a BOM look wildly expensive and makes the same part look
    cheaper in a bigger build, which is an artifact of the pack size rather
    than anything about the design; reporting only the consumption hides that
    you cannot actually spend that. So both travel together and each is
    labelled.

      - `amortized` is **this build's share**: what it uses, at the price you
        get for buying the minimum. It is what a BOM costs and what belongs in
        a comparison between two designs.
      - `outlay` is **what leaves the bank**: the whole minimum, because that
        is what the vendor will sell. It is what a purchase order says.

    `each` is taken at the quantity actually BOUGHT, not at the quantity
    needed. A minimum that pushes you up onto a better break really does buy
    the material more cheaply, and amortizing at the price you did not pay
    would be the wrong number in the other direction.
    """

    need: float        # what the build wants
    bought: float      # what the vendor makes you buy -- `need` or the MOQ
    each: float        # unit price at `bought`
    amortized: float   # need * each -- this build's share
    outlay: float      # bought * each -- what you actually spend

    @property
    def leftover(self) -> float:
        """Material bought and not used by this build. Zero when none is."""
        return max(0.0, self.bought - self.need)

    @property
    def forced(self) -> bool:
        """Did the minimum decide the purchase, rather than the need?"""
        return self.bought > self.need


class FromStock(NamedTuple):
    """
    How a cut-to-length offer was worked out from a per-length stock quote.

    Carried on the derived offer rather than written into its notes, because
    every front end wants to say this differently and none of them should be
    parsing a sentence back apart to do it. `describe` is the sentence.
    """

    stem: str        # the stock part number that was quoted -- SC-0298
    unit: str        # the length its breaks are priced in -- 'ft', 'in', ...
    per_piece: float  # how much of that unit goes into one piece of the variant

    def describe(self) -> str:
        return (f"derived from {self.stem} at {self.per_piece:g} "
                f"{self.unit}/piece")


def _at_break(breaks: list, qty: float) -> Optional[float]:
    """
    Price each at `qty`: the highest break at or below it, or None below all.

    **A break is a floor, not a bracket**, and a quantity under the lowest one
    is not priced rather than priced at the qty-1 figure -- see the module
    docstring. One function, because a LOT is priced off its breaks in exactly
    the way a part is priced off its own, and a second copy of this rule is a
    second place for the floor to quietly turn into a bracket.
    """
    found = None
    for q, p in breaks:
        if qty >= q:
            found = p
    return found


def _extend(breaks: list, moq: float, qty: float) -> Optional[Priced]:
    """
    `Priced` for `qty` off these breaks with this minimum, or None.

    You cannot buy 3 of something with an MOQ of 25; you buy 25. Both figures
    that follow from that come back, because they answer different questions
    and neither is "the" cost -- see `Priced`.

    **The lowest break is a minimum too, whether or not `moq:` says so.** A
    line that starts at 100 is a line the vendor will not sell you 3 off, which
    is the whole content of a minimum -- so it floors `bought` exactly as `moq`
    does, and the two compose: the buy is whichever of the need, the stated
    minimum and the lowest break is largest.

    This is NOT the extrapolation the module docstring refuses. Extrapolating
    would charge one piece at the hundred-off price and understate the build.
    This charges the hundred, reports it as `outlay`, and amortizes only the
    piece -- the same shape as an explicit `moq`, and the reason `Costing`
    carries `overbuy` at all.

    None only when there are no breaks, which is a line with no price on it.
    """
    floor = breaks[0][0] if breaks else 0.0
    buy = max(float(qty), float(moq or 0), float(floor))
    each = _at_break(breaks, buy)
    if each is None:
        return None
    return Priced(float(qty), buy, each, float(qty) * each, buy * each)


def _as_rev(rev) -> Optional[int]:
    """
    `5`, `"V5"`, `" v5 "` -> 5. None for anything that will not read as one.

    None rather than a guess: what this decides is whether a price applies to
    the drawing you are about to buy, and guessing there is guessing about
    money.
    """
    try:
        return int(str(rev).strip().lstrip("vV"))
    except (TypeError, ValueError):
        return None


class Offer(NamedTuple):
    """One part on one quote. `vendor`, `currency` and `source` come from it."""

    pn: str
    sku: str
    url: str
    breaks: list          # [(qty, price)] ascending by qty
    moq: float
    leadtime: str         # the vendor's words; the quote's own if the part omits one
    quote: Quote
    revisions: Optional[frozenset] = None  # `rev:` -- what this line prices
    # What the number does not say. "Without mods -- pricing is for no holes"
    # is the difference between two quotes for one part number, and it was
    # being read off the file and thrown away: the loader accepted the key and
    # nothing displayed it, which is the worst of both -- written down, and
    # invisible at the moment it decides which price applies.
    notes: str = ""
    # `unit: ft` -- this line prices MATERIAL BY THE LENGTH, and the lengths cut
    # from it derive their own offers. Empty on an ordinary line, which is
    # every line that prices a thing you can count.
    unit: str = ""
    # Set only on an offer nothing wrote down: one `derive` computed from a
    # stock line above. Never both -- a stock line has `unit` and no `stock`, a
    # length cut from it has `stock` and no `unit`.
    stock: Optional[FromStock] = None

    @property
    def derived(self) -> bool:
        """Was this offer computed rather than typed? See `FromStock`."""
        return self.stock is not None

    # Read straight through to the quote. Every caller that said `o.vendor`
    # before this existed still says it, and there is still exactly one place
    # the answer is stored.
    @property
    def vendor(self) -> str:
        return self.quote.vendor

    @property
    def currency(self) -> str:
        return self.quote.currency

    @property
    def source(self) -> str:
        return self.quote.source

    @property
    def lead(self) -> str:
        """What the vendor said, verbatim -- "6 weeks", or "" if they did not."""
        return self.leadtime

    @property
    def lead_days(self) -> Optional[int]:
        """
        `leadtime` read as calendar days, or None when it says no number.

        Derived rather than stored, so there is one string on disk and no
        second field that can disagree with it. Every comparison, sort and
        schedule goes through here; every display goes through `lead`.
        """
        return leadtime_days(self.leadtime)

    def ready_by(self, ordered: Optional[date] = None) -> Optional[date]:
        """
        The day this would turn up if ordered on `ordered`, or None if unknown.

        None rather than `ordered` for a quote with no readable lead time -- a
        part that has never been scheduled must not look like a part that
        arrives today.
        """
        days = self.lead_days
        if days is None:
            return None
        from datetime import timedelta

        return (ordered or date.today()) + timedelta(days=days)

    def covers(self, rev) -> bool:
        """
        Does this offer supply revision `rev`?

        A part number is not a thing you can buy; a *revision* of one is. A
        vendor tooled for V4 and V5 has nothing to sell you when the drawing
        moves to V6, and an offer that keeps applying after the part changed
        prices a build out of parts that cannot be bought.

        Every offer names its revisions -- the loader refuses a part that does
        not -- so this is always a real check. A revision that will not parse
        is not one this offer claims: guessing would be guessing about money.

        **Material priced by the length is the one exception, and it is not a
        loophole.** A `unit:` line quotes raw stock by the foot, which was
        never a price for one of our drawings: the revision of `SC-0298-18FT`
        describes the cut, and the metal on the vendor's rack is the same metal
        whichever revision of the cut we are on. So it supplies every revision
        -- of the stock itself, and of every length cut from it -- and both
        kinds of offer say on their face what they are, so this is visible
        wherever the price is rather than being a quiet yes.
        """
        if self.stock is not None or self.unit:
            return True
        if not self.revisions:
            return False
        got = _as_rev(rev)
        return got is not None and got in self.revisions

    @property
    def supplies(self) -> str:
        """
        "V4 V5" -- one phrasing, used by every front end.

        A stock line supplies lengths rather than revisions, and a length cut
        from one supplies all of them; both say so here rather than showing the
        blank an empty revision set would render as. See `covers`.
        """
        if self.stock is not None:
            return "any revision"
        if self.unit:
            return f"by the {self.unit}"
        return " ".join(f"V{v}" for v in sorted(self.revisions or ()))

    def unit_price(self, qty: float) -> Optional[float]:
        """
        Price each at `qty`, or None if this vendor will not sell that few.

        None rather than the qty-1 price: falling back would quietly answer a
        question the file does not answer.
        """
        return _at_break(self.breaks, qty)

    def extended(self, qty: float) -> Optional["Priced"]:
        """
        What `qty` of this costs, as a `Priced`. None only if it has no breaks.

        You cannot buy 3 of something with an MOQ of 25; you buy 25 -- and a
        line whose lowest break is 25 says the same thing without the `moq:`,
        so it is read the same way. Both numbers that follow from that are
        returned, because they answer different questions and neither is "the"
        cost -- see `Priced` and `_extend`.
        """
        return _extend(self.breaks, self.moq, qty)


class LotItem(NamedTuple):
    """
    One part inside a lot: how many of it per set, and which revisions it is.

    `rev` is here rather than on the lot for the same reason it is on the part
    rather than on the quote: the vendor priced the drawings you sent, and
    which drawing each line was for is a fact about that line. A set quoted
    against V5 of one part and V3 of another is an ordinary thing for a set to
    be.
    """

    pn: str
    qty: float               # how many of `pn` in ONE set
    revisions: frozenset     # what this line is a price for

    def covers(self, rev) -> bool:
        """
        Does this line supply revision `rev`?

        `rev=None` is covered, matching `sort_offers`: an unknown revision is
        not grounds for throwing a price away, and a BOM line that never
        pinned one is asking about the part rather than about a drawing.
        """
        if rev is None:
            return True
        got = _as_rev(rev)
        return got is not None and got in (self.revisions or ())

    @property
    def supplies(self) -> str:
        """"V4 V5" -- one phrasing, as on `Offer`."""
        return " ".join(f"V{v}" for v in sorted(self.revisions or ()))

    @property
    def label(self) -> str:
        revs = sorted(self.revisions or ())
        return f"{self.pn}.V{revs[0]}" if len(revs) == 1 else self.pn


class Lot(NamedTuple):
    """
    One price for SEVERAL parts at once: a set, a kit, a box, a panel.

    **The price is for the set and cannot be taken apart.** A vendor who says
    "two of these, three of those and one of the other, 120.00" has given you
    one number, and splitting it into three per-part numbers -- by weight, by
    piece count, by any rule at all -- would put three figures nobody quoted
    into a costing and let them go on to price builds that never buy the set.
    So a lot is stored as what it is, and `choose_lots` decides whole sets
    against the ordinary per-part quotes.

    `breaks` and `moq` are counted in SETS. Everything else reads through to
    the quote, exactly as on `Offer`, so there is still one place a vendor, a
    currency or a date is stored.
    """

    name: str                # what the vendor calls it, or ""
    sku: str
    items: tuple             # (LotItem, ...) -- what one set contains
    breaks: list             # [(sets, price-per-set)] ascending
    moq: float               # in SETS
    leadtime: str            # the lot's own words, or the quote's
    quote: Quote
    notes: str = ""
    url: str = ""

    # Read straight through to the quote, as `Offer` does: one document, one
    # place each of its facts is stored.
    @property
    def vendor(self) -> str:
        return self.quote.vendor

    @property
    def currency(self) -> str:
        return self.quote.currency

    @property
    def source(self) -> str:
        return self.quote.source

    @property
    def lead(self) -> str:
        """What the vendor said, verbatim -- "3 weeks", or ""."""
        return self.leadtime

    @property
    def lead_days(self) -> Optional[int]:
        """`leadtime` read as calendar days, or None. See `Offer.lead_days`."""
        return leadtime_days(self.leadtime)

    @property
    def pns(self) -> frozenset:
        return frozenset(i.pn for i in self.items)

    @property
    def label(self) -> str:
        """
        What a report calls this set.

        The vendor's name for it when they gave one, because that is what you
        will say on the phone. Otherwise the parts themselves, which is the
        only other honest identifier a set has -- inventing "lot #2" would
        name it after its position in a file, and that moves.
        """
        if self.name:
            return self.name
        pns = [i.pn for i in self.items]
        shown = " + ".join(pns[:3])
        return shown if len(pns) < 4 else f"{shown} +{len(pns) - 3}"

    @property
    def identity(self) -> tuple:
        """
        What makes two lots the SAME set, for deciding which quote superseded
        which.

        The vendor's own name or SKU where there is one -- a requote of "panel
        kit" is a requote of the panel kit. Failing that, the contents: two
        undescribed sets holding the same parts in the same numbers are the
        same offer priced twice, and two holding different parts are two
        different things however similar the vendors' emails looked.
        """
        named = (self.sku or self.name).strip().lower()
        if named:
            return (self.vendor, named)
        return (self.vendor, frozenset((i.pn, i.qty) for i in self.items))

    def qty_of(self, pn: str) -> float:
        """How many of `pn` in one set. Zero if the set does not hold it."""
        return sum(i.qty for i in self.items if i.pn == pn)

    def item(self, pn: str) -> Optional[LotItem]:
        return next((i for i in self.items if i.pn == pn), None)

    def covers(self, pn: str, rev=None) -> bool:
        """Does this set supply that revision of that part?"""
        return any(i.pn == pn and i.covers(rev) for i in self.items)

    def unit_price(self, sets: float) -> Optional[float]:
        """Price per SET at `sets` sets, or None below the lowest break."""
        return _at_break(self.breaks, sets)

    def extended(self, sets: float) -> Optional[Priced]:
        """
        What `sets` sets cost, as a `Priced` counted in SETS.

        **A set is consumed as a set.** `need` is the number of sets the build
        needs and `amortized` is that many at the price paid -- the pieces
        inside a set the build does not use are reported as leftover pieces by
        `LotLine` rather than amortized away, because there is no honest
        fraction of a set to charge a build for. `bought` and `outlay` still
        answer the other question, as everywhere else here.
        """
        return _extend(self.breaks, self.moq, sets)

    def describe(self) -> str:
        """"2x SC-0155.V5 + 3x SC-0160 + 1x SC-0161.V1" -- what is in a set."""
        return " + ".join(f"{i.qty:g}x {i.label}" for i in self.items)


def quotes_dir() -> Path:
    return paths.repo_root() / DIRNAME


def _norm_breaks(raw, where: str) -> list:
    """
    [(qty, price)] ascending, or raise with a message naming the file.

    Refusing beats skipping: a quote file with one malformed entry that is
    silently dropped produces a cost report that is quietly missing a part,
    and nothing about the output would tell you.
    """
    out = []
    if isinstance(raw, dict):          # {1: 0.42, 50: 0.31} is a natural way to type it
        raw = [{"qty": k, "price": v} for k, v in raw.items()]
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{where}: `breaks` must be a non-empty list")
    for entry in raw:
        if not isinstance(entry, dict) or "qty" not in entry or "price" not in entry:
            raise ValueError(f"{where}: each break needs `qty` and `price`, got {entry!r}")
        try:
            q, p = float(entry["qty"]), float(entry["price"])
        except (TypeError, ValueError):
            raise ValueError(f"{where}: qty and price must be numbers, got {entry!r}") from None
        if q <= 0 or p < 0:
            raise ValueError(f"{where}: qty must be positive and price non-negative, got {entry!r}")
        out.append((q, p))
    out.sort()
    return out


def _norm_unit(raw, where: str) -> str:
    """
    `unit: ft` -> "ft". Absent means "", which is an ordinary counted part.

    The units are exactly the ones a part number can end in -- IN, MM, CM, FT
    -- because the whole point is that `SC-0298-18FT` and a `unit:` line for
    `SC-0298` have to be talking about the same measurement. `partnum.FEET_PER`
    is the authority for both, so there is no second table to disagree with it.

    Anything else is refused rather than ignored: a quote that says `unit:
    each` looks like it has been thought about, and a line whose unit the
    loader drops would go on quietly pricing per piece while reading as per
    length.
    """
    if raw in (None, ""):
        return ""
    u = str(raw).strip().lower().rstrip(".")
    # `feet`, `inches` -- the plural is what a person types, and refusing it
    # would be the format scoring a point off the reader.
    u = {"feet": "ft", "foot": "ft", "inch": "in", "inches": "in",
         "centimeter": "cm", "centimetre": "cm", "millimeter": "mm",
         "millimetre": "mm", "meter": "m", "metre": "m", "meters": "m",
         "metres": "m"}.get(u, u)
    if u.upper() not in partnum.FEET_PER:
        known = ", ".join(sorted(k.lower() for k in partnum.FEET_PER))
        raise ValueError(
            f"{where}: `unit` is {raw!r}; it must be one of {known} -- a length, "
            "because `unit:` means this line prices raw stock BY THE LENGTH and "
            "the lengths cut from it are named `-18FT`, `-30IN` and so on. Leave "
            "it out for a part you buy by the piece.")
    return u


def _norm_revisions(spec: dict, where: str):
    """
    `rev: 5` or `rev: [4, 5]` -> frozenset. Required; there is no default.

    **One or many, written the way you mean it.** Most lines price one
    revision and `rev: 5` is what a person writes; a line that covers two is
    `rev: [4, 5]`. Requiring the brackets for the common case would be the file
    format making the reader pay for the rare one.

    **Every part names the revision it is a price for. There is no "any".**
    A revision got bumped for a reason -- the drawing changed -- and a price
    that keeps applying across that change is a price for a part nobody is
    making any more. So a part with no `rev:` is refused rather than read as
    covering everything: the cost of being wrong here is a build quoted against
    a drawing that no longer exists, and it is wrong silently.

    `V5` is accepted alongside `5` because that is how the vault names things
    and nobody should have to remember which of the two this field wanted.

    Earlier spellings of this key are refused rather than read, for the same
    reason `lead_days` is: a line whose revision the loader ignores is a line
    that silently prices drawings it was never a price for.
    """
    for old in ("versions", "revisions"):
        if spec.get(old) is not None:
            raise ValueError(
                f"{where}: `{old}` is now `rev` -- the revision this line is a "
                "price for, as one number or a list of them: `rev: 5`, "
                "`rev: [4, 5]`, `V5`.")
    raw = spec.get("rev")
    if raw is None or raw == "":
        raise ValueError(
            f"{where}: no `rev`. Every part in a quote says which revision it "
            "is a price for -- `rev: 5`, or `rev: [4, 5]` for a line that "
            "covers both. There is no 'any revision': a revision was bumped "
            "for a reason, and a price from before it is not a price for what "
            "you would order now.")
    if isinstance(raw, (int, str)):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{where}: `rev` must be a revision number or a "
                         "non-empty list of them -- what this line is a price "
                         "for")
    out = set()
    for v in raw:
        try:
            out.add(int(str(v).strip().lstrip("vV")))
        except (TypeError, ValueError):
            raise ValueError(
                f"{where}: {v!r} is not a revision number. `rev` says what "
                "this line is a price for -- 5, [4, 5], or V5") from None
    return frozenset(out)


def _norm_lead(spec: dict, where: str, default: str = "") -> str:
    """
    `leadtime: 6 weeks` -> "6 weeks". Absent falls back to `default`.

    Kept as typed, including the hedges: what a vendor tells you is "60-90
    days, sooner if they have stock", and a field that only took a number
    pushed that into a comment beside it where nothing could read it. Days are
    derived from the words by `leadtime_days` when something needs to sort or
    schedule; the words themselves are never rewritten.

    A plain number still means days, so `leadtime: 14` reads the way anyone
    would expect it to.

    **The old `lead_days:` key is refused rather than accepted quietly.** A
    file still using it would price and schedule as though it had said nothing
    about lead time at all, and a key the tool ignores is a key you believe is
    doing something -- the same rule `slimpdm.config.json` follows.
    """
    if spec.get("lead_days") not in (None, ""):
        raise ValueError(
            f"{where}: `lead_days` is no longer a key -- it is `leadtime`, and "
            "it takes the vendor's own words: `leadtime: 6 weeks`, "
            "`leadtime: 60-90 days`, `leadtime: in stock`. A bare number still "
            "means days.")
    raw = spec.get("leadtime")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if isinstance(raw, date):
        # `leadtime: 2026-09-01` -- a date is when it arrives, not how long it
        # takes, and which of those a file means changes with the day you read
        # it. Refused rather than converted against today.
        raise ValueError(
            f"{where}: `leadtime` is {raw}, which is a date. Lead time is how "
            "long it takes, not the day it lands -- the day depends on when "
            "you order. Write `6 weeks`, or quote it as a string if the vendor "
            "really named a date.")
    return " ".join(str(raw).split())


def _norm_date(raw, where: str, field: str) -> Optional[date]:
    """
    A `date`, or None when the key is absent. Refuses anything else.

    YAML parses an unquoted `2026-07-14` into a `date` on its own, so most of
    this is for the JSON files and for anyone who quoted it. What it will not
    do is accept a string it cannot read: a date this misparsed would decide
    whether a price is live, and being wrong about that is worse than saying
    so.
    """
    if raw is None or raw == "":
        return None
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{where}: `{field}` must be a date as YYYY-MM-DD, "
                         f"got {raw!r}") from None


def _norm_kind(raw, where: str) -> str:
    """
    `standard`, `custom` or `manual`. Absent means `standard`.

    An unknown kind is reported rather than passed through, for the same
    reason `slimpdm.config.json` reports an unknown key: a value the tool
    quietly ignores is a value you believe is doing something.

    Defaulting to `standard` is the safe end of the guess. A list price is the
    kind you can re-check in a minute, so mistaking a quote for one costs a
    look at a website; mistaking a list price for a negotiated quote would
    have you ringing a salesperson about a number anyone can read.
    """
    if raw in (None, ""):
        return STANDARD
    k = str(raw).strip().lower()
    if k not in KINDS:
        raise ValueError(f"{where}: `kind` is {raw!r}; it must be one of "
                         f"{', '.join(KINDS)} -- standard is a list price you "
                         "can look up, custom is work made to our drawing, "
                         "manual is a number somebody gave you")
    return k


def _norm_lot(spec, where: str, quote: Quote, base_url: str) -> Lot:
    """
    One entry under `lots:` -> a `Lot`. Raises with a message naming the quote.

    The keys are the ones a part line already uses and they mean the same
    things, counted in SETS: `breaks`, `moq`, `leadtime`, `notes`, `sku`. What
    is new is `contents:`, a mapping of part number to `{rev, qty}` -- the
    same `rev` a part line carries, because the vendor priced particular
    drawings, and a `qty` because that is what makes a set a set.

    `parts:` inside a lot is refused rather than read as `contents:`. The two
    would be one key with two spellings, and the whole file format is built on
    a key meaning one thing.
    """
    if not isinstance(spec, dict):
        raise ValueError(f"{where}: a lot is a mapping with `contents` and "
                         "`breaks` -- what is in one set, and what a set costs")
    if spec.get("parts") is not None and spec.get("contents") is None:
        raise ValueError(
            f"{where}: a lot lists its `contents`, not its `parts` -- the key "
            "differs from the quote's own `parts:` because these are not "
            "separately priced lines, they are what one set holds: "
            "`contents: {SC-0155: {rev: 5, qty: 2}}`")
    contents = spec.get("contents")
    if not isinstance(contents, dict) or not contents:
        raise ValueError(
            f"{where}: `contents` must be a mapping of part number to "
            "`{rev, qty}` -- what one set holds. A lot exists to price several "
            "parts with one number, so it has to say which and how many.")
    items = []
    for pn, entry in contents.items():
        seat = f"{where}:{pn}"
        if not isinstance(entry, dict):
            raise ValueError(
                f"{seat}: must be a mapping with `qty` and `rev` -- how many of "
                "this part are in one set, and which revision the set is a "
                "price for")
        if entry.get("unit") not in (None, ""):
            raise ValueError(
                f"{seat}: `unit` in a lot. A lot is a fixed set of countable "
                "pieces; material by the length is priced by the length, as "
                "its own `parts:` line with `unit:` on it.")
        if entry.get("breaks") is not None or entry.get("price") is not None:
            raise ValueError(
                f"{seat}: a price inside a lot. The lot's `breaks` are the "
                "price and they are for the whole set -- that is what makes it "
                "a lot rather than several ordinary lines. Quote this part "
                "separately under `parts:` if the vendor priced it on its own "
                "as well.")
        try:
            qty = float(entry.get("qty"))
        except (TypeError, ValueError):
            raise ValueError(f"{seat}: needs a `qty` -- how many of it are in "
                             f"one set, got {entry.get('qty')!r}") from None
        if qty <= 0:
            raise ValueError(f"{seat}: `qty` must be positive, got {qty:g}")
        items.append(LotItem(str(pn), qty, _norm_revisions(entry, seat)))
    return Lot(
        name=" ".join(str(spec.get("name") or "").split()),
        sku=str(spec.get("sku") or ""),
        items=tuple(items),
        breaks=_norm_breaks(spec.get("breaks"), where),
        moq=float(spec.get("moq") or 0),
        leadtime=_norm_lead(spec, where, quote.leadtime),
        quote=quote,
        notes=str(spec.get("notes") or ""),
        url=str(spec.get("url") or base_url),
    )


def load(directory: Optional[Path] = None) -> tuple:
    """
    ({pn: [Offer, ...]}, [Lot, ...], [problem, ...]).

    Problems are returned rather than raised so one bad file does not hide
    every good one -- but they are returned, not swallowed: every caller prints
    them, because a costing run that quietly ignored a quote file is a costing
    run you cannot trust.

    **The lots come back beside the offers rather than inside them**, because
    they are not offers: an offer is a price for a part and the dict is keyed
    by part number, while a lot is one price for several parts and belongs
    under no single key. Widening the return value breaks every caller loudly,
    which is the point -- a front end that silently went on unpacking two
    values would be one that silently stopped pricing sets.
    """
    d = directory or quotes_dir()
    offers: dict = {}
    lots: list = []
    problems: list = []
    if not d.is_dir():
        # An empty `quotes/` and a project whose prices are all sitting in a
        # `vendors/` nothing reads any more look identical from here, and one
        # of them is a bug you would find out about from a suspiciously cheap
        # build. Say it rather than report nothing.
        if directory is None and (paths.repo_root() / LEGACY_DIRNAME).is_dir():
            problems.append(
                f"{LEGACY_DIRNAME}/ is not read any more -- the directory is "
                f"`{DIRNAME}/` and each file in it is a LIST of quotes. Nothing "
                "in it is being priced until it moves.")
        return offers, lots, problems

    for f in quote_files(d):
        found, sets, probs = read_quotes(f.read_text(encoding="utf-8"), f.name)
        problems.extend(probs)
        lots.extend(sets)
        for o in found:
            offers.setdefault(o.pn, []).append(o)
    return offers, lots, problems


def quote_files(directory: Optional[Path] = None) -> list:
    """Every quote file in `quotes/`, in a stable order."""
    d = directory or quotes_dir()
    if not d.is_dir():
        return []
    return [f for f in sorted(d.iterdir())
            if f.is_file() and f.suffix.lower() in SUFFIXES]


def _parse(text: str, name: str):
    """
    The file, as data, refusing a key that appears twice.

    **A repeated key is silently obeyed by every parser there is**, and both
    YAML and JSON keep the last one. In a `parts:` mapping that means a price
    disappears at load: the file plainly says the part costs 23.60 and 41.21,
    the loader sees 41.21, and nothing anywhere says the other one was
    dropped. It is the one class of error a costing run cannot survive
    honestly, because the number it gets is not wrong in a way anything can
    detect -- so it is caught in the parser, where the two keys are still both
    visible, and turned into a problem that names the part.
    """
    import json

    import yaml

    class _Strict(yaml.SafeLoader):
        pass

    def _mapping(loader, node, deep=False):
        seen = set()
        for k, _v in node.value:
            key = loader.construct_object(k, deep=deep)
            if key in seen:
                raise _Duplicate(key)
            seen.add(key)
        return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)

    def _pairs(items):
        seen = set()
        for k, _v in items:
            if k in seen:
                raise _Duplicate(k)
            seen.add(k)
        return dict(items)

    _Strict.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)
    try:
        if name.lower().endswith(".json"):
            return json.loads(text, object_pairs_hook=_pairs), None
        return yaml.load(text, Loader=_Strict), None
    except _Duplicate as dup:
        return None, (
            f"{name}: {dup.key!r} appears twice. A part has one price within "
            "one quote, and YAML keeps only the last of two identical keys -- "
            "so the first one was being thrown away silently. Two prices for a "
            "part are two quotes: add another item to the list.")
    except Exception as exc:
        return None, f"{name}: unreadable -- {exc}"


class _Duplicate(Exception):
    """A key written twice, carried out of the parser with its name."""

    def __init__(self, key):
        super().__init__(str(key))
        self.key = key


def _quote_of(doc: dict, name: str, pos: int, of: int) -> Quote:
    """
    The document fields of one quote.

    **From the quote and nowhere else.** There used to be a file-level header
    to fall back on, and it was a quiet way of making a price mean different
    things depending on which file it was filed in. A quote that does not name
    its vendor gets the filename, which is the one concession -- and it is the
    file saying nothing about the quote, only about where you would go and
    look.
    """
    # Problems name the quote, not just the file: "oshcut.yaml #2: `kind` is
    # ..." is a place you can go and look, where the filename alone leaves you
    # counting list items.
    seat = name if of < 2 else f"{name} #{pos}"
    for key in ("rev", "revisions", "versions"):
        if doc.get(key) is not None:
            raise ValueError(
                f"{seat}: `{key}` on the quote. A revision belongs to the PART "
                "-- one email prices SC-0007 at V5 and SC-0012 at V3, and which "
                "drawing each line was for is a fact about that line. Put "
                "`rev:` on each part instead.")
    return Quote(
        vendor=str(doc.get("vendor") or name.rsplit(".", 1)[0]),
        kind=_norm_kind(doc.get("kind"), seat),
        issued=_norm_date(doc.get("issued"), seat, "issued"),
        valid_through=_norm_date(doc.get("valid_through"), seat, "valid_through"),
        reference=str(doc.get("reference") or ""),
        currency=str(doc.get("currency") or "USD"),
        source=name,
        leadtime=_norm_lead(doc, seat),
        terms=str(doc.get("terms") or "").strip(),
        pos=pos,
        of=of,
    )


def read_quotes(text: str, name: str) -> tuple:
    """
    ([Offer, ...], [Lot, ...], [problem, ...]) for one FILE of quotes.

    Split out of `load` so that **an editor validates quotes with the code
    that prices from them**, not with a second reading of the same rules. A
    form that accepts a file the loader will later reject is a form that
    quietly stops the part being priced, and the person who typed it is the
    last to find out.

    A file is a LIST and nothing else. A mapping at the top level is the old
    shape, where the file carried a header and the quotes inherited from it,
    and it is refused with instructions rather than read: half-migrated files
    would price from a vendor and a date the quote never claimed.

    `name` is what problems are reported against -- a filename usually, but
    unsaved text has no filename yet and this must work before there is one.
    """
    data, bad = _parse(text, name)
    if bad:
        return [], [], [bad]
    if isinstance(data, dict):
        return [], [], [f"{name}: a quote file is a LIST of quotes now, not one "
                    "quote with a header. Put `- ` in front of the first key "
                    "and indent the rest of the quote under it; a vendor, a "
                    "date and a currency belong to a quote, not to a file. "
                    "Several quotes are several items in that list."]
    if not isinstance(data, list) or not data:
        return [], [], [f"{name}: needs a non-empty list of quotes, each with a "
                        "`parts:` mapping keyed by part number"]

    found, lots, problems = [], [], []
    for pos, doc in enumerate(data, 1):
        seat = name if len(data) < 2 else f"{name} #{pos}"
        # `parts:` OR `lots:`. A quote that is nothing but a set price is a
        # real document -- a vendor quoting a kit and nothing else -- and
        # demanding an empty `parts:` beside it would be the format asking for
        # a lie to satisfy a check.
        if not isinstance(doc, dict) or not (
                isinstance(doc.get("parts"), dict)
                or doc.get("lots") is not None):
            problems.append(f"{seat}: every item is a quote and needs its own "
                            "`parts:` mapping keyed by part number, or a "
                            "`lots:` list of sets priced as sets")
            continue
        try:
            quote = _quote_of(doc, name, pos, len(data))
        except ValueError as exc:
            # This quote, not the file: these keys describe one document, so a
            # quote whose dates cannot be read is one nothing should price
            # from. The others in the file are unaffected and still load.
            problems.append(str(exc))
            continue
        label = quote.where
        if (quote.issued and quote.valid_through
                and quote.valid_through < quote.issued):
            problems.append(f"{label}: valid_through {quote.valid_through} is "
                            f"before issued {quote.issued} -- one of them is a "
                            "typo, and this quote prices nothing until it is "
                            "settled")
            continue
        base_url = str(doc.get("url") or "")
        for pn, spec in (doc.get("parts") or {}).items():
            where = f"{label}:{pn}"
            if not isinstance(spec, dict):
                problems.append(f"{where}: must be a mapping")
                continue
            try:
                breaks = _norm_breaks(spec.get("breaks"), where)
                # `unit:` and `rev:` are the two ways a line says what it is a
                # price FOR, and they are alternatives rather than a pair. One
                # names our drawing; the other says the line is not about our
                # drawing at all, it is about material by the length. A line
                # carrying both would be claiming both, and which one won would
                # decide whether a cut length gets priced.
                unit = _norm_unit(spec.get("unit"), where)
                if unit and spec.get("rev") not in (None, ""):
                    raise ValueError(
                        f"{where}: both `unit: {unit}` and `rev`. A `unit:` line "
                        "prices raw stock by the length, and the lengths cut "
                        "from it derive their price from it whatever revision "
                        "the cut is on -- the metal is the same metal. Drop the "
                        "`rev` here, or drop the `unit` and quote this as an "
                        "ordinary part you buy by the piece.")
                # The revision is the part's own and only the part's: a
                # quote-level default is how a line gets priced at a revision
                # nobody wrote down for it. The lead time still falls back to
                # the quote's, because that one really is a property of the
                # document -- it is how long THEY take.
                revisions = None if unit else _norm_revisions(spec, where)
                lead = _norm_lead(spec, where, quote.leadtime)
            except ValueError as exc:
                problems.append(str(exc))
                continue
            found.append(Offer(
                pn=str(pn),
                sku=str(spec.get("sku") or ""),
                url=str(spec.get("url") or base_url),
                breaks=breaks,
                moq=float(spec.get("moq") or 0),
                leadtime=lead,
                quote=quote,
                revisions=revisions,
                notes=str(spec.get("notes") or ""),
                unit=unit,
            ))

        # Sets, after the parts, and each refused on its own: a lot whose
        # contents will not read must not take the quote's ordinary lines down
        # with it.
        raw_lots = doc.get("lots")
        if isinstance(raw_lots, dict):
            problems.append(
                f"{label}: `lots:` is a LIST of sets, not a mapping. A set is "
                "not identified by a key -- it is identified by what is in it, "
                "and a `name:` is optional. Put `- ` in front of each one.")
            raw_lots = None
        elif raw_lots is not None and not isinstance(raw_lots, list):
            problems.append(f"{label}: `lots:` must be a list of sets, each "
                            "with `contents` and `breaks`")
            raw_lots = None
        for i, spec in enumerate(raw_lots or [], 1):
            # Named where you would go and look: the quote, then the vendor's
            # own name for the set if it has one, and its position only when it
            # does not.
            given = isinstance(spec, dict) and str(spec.get("name") or "").strip()
            where = f"{label}:lot {given or i}"
            try:
                lots.append(_norm_lot(spec, where, quote, base_url))
            except ValueError as exc:
                problems.append(str(exc))
    return found, lots, problems


def derive(offers: dict, pn: str, config=None) -> list:
    """
    The offers `pn` gets from a per-length quote on the stock it is cut from.

    `SC-0298-18FT` is eighteen feet of `SC-0298` -- the part number says so,
    and `partnum.length_of` is the one place that convention is read. If
    `SC-0298` has been quoted with `unit: ft`, every length cut from it has a
    price, and this is where it comes from.

    `config` is the part's SolidWorks configuration, for the parts that carry
    their cut only there -- `SC-0245` with `config: SC-0245-12FT`. Then the
    stock and the cut share one part number, and the per-length line under it
    is a price for the material rather than for the piece; `offers_for` is
    where that distinction is kept.

    **The conversion is from per-length to per-piece, and it keeps the shape of
    the quote.** A break of `100 ft @ 3.55` against an 18 ft piece becomes
    `5.56 pieces @ 63.90` -- the same deal, counted in the thing the BOM
    counts. That fractional quantity is not a rounding error waiting to happen:
    `unit_price` takes the highest break at or below the quantity, so six
    pieces is 108 ft, which really does clear a 100 ft break, and five pieces
    is 90 ft, which really does not.

    The minimum converts the same way and is deliberately not rounded up to a
    whole piece. A 100 ft minimum is 100 ft of material whatever you cut out of
    it; charging for six 18 ft pieces would invent nine feet nobody is buying.

    Empty for anything that is not a length variant, and for a length variant
    whose stock nobody quoted by the length. A stock quote that prices the stem
    by the PIECE is not a source here -- it is an ordinary offer for an
    ordinary part, and cutting it up is not something a price can be assumed to
    survive.
    """
    cut = partnum.length_of(pn, config)
    if cut is None:
        return []
    out = []
    for o in offers.get(cut.pn, []):
        if not o.unit:
            continue
        # `cut.qty` is feet, always -- that is what `parse_length_variant`
        # normalizes to. Back into whatever the quote priced in, so a per-inch
        # quote and a per-foot quote both come out right.
        per_piece = cut.qty / partnum.FEET_PER[o.unit.upper()]
        if per_piece <= 0:
            continue
        out.append(o._replace(
            pn=pn,
            breaks=[(q / per_piece, p * per_piece) for q, p in o.breaks],
            moq=(o.moq or 0) / per_piece,
            revisions=None,
            unit="",
            stock=FromStock(cut.pn, o.unit, per_piece),
        ))
    return out


def offers_for(offers: dict, pn: str, config=None) -> list:
    """
    Every offer that is a candidate price for `pn`, written down or derived.

    The one place the two kinds are put together, so nothing downstream has to
    remember that cut-to-length exists. A vendor who quoted the cut piece and a
    vendor who quoted the stock it comes from are both offering to sell you the
    part, and `sort_offers` and `best` rank them against each other on the
    ordinary rules.

    A quote for the cut piece does not suppress the derived one. Which is
    cheaper is a real question -- pre-cut costs money and so does the offcut --
    and answering it is what `best` is for.

    **The one thing that IS suppressed** is a per-length line on a part whose
    own config says it is a cut length. `SC-0245` is both the stock number and
    the number of the twelve-foot rope cut from it, so the `unit: ft` line
    under it prices a foot of material, not the rope -- and returning it
    alongside the derived offer would put two prices with different units on
    one part and let `best` pick the smaller. It is the same fact twice, and
    the derived one is the one measured in what a BOM counts.
    """
    direct = list(offers.get(pn, []))
    cut = partnum.length_of(pn, config)
    if cut is not None and cut.pn == pn:
        direct = [o for o in direct if not o.unit]
    return direct + derive(offers, pn, config)


def derivable(offers: dict, pns, configs=None) -> set:
    """
    Which of `pns` are cut-to-length parts a stock quote already prices.

    `offers` is keyed by what somebody typed, so a length variant priced
    entirely out of its stock is not a key in it -- which is right for "what
    quotes have we got" and wrong for "what can we buy". A page answering the
    second question has to ask this rather than testing `pn in offers`:
    reporting `SC-0298-18FT` as unquoted when the metal it is cut from has a
    price on file sends somebody chasing a quote that is already there.

    The part numbers come from the caller because they are not in the quotes.
    Nothing on file lists which lengths exist -- the vault does, and `configs`
    is `{pn: configuration}` for the parts whose cut is recorded only there.
    """
    cfg = configs or {}
    return {pn for pn in pns
            if pn not in offers and derive(offers, pn, cfg.get(pn))}


class Sorted(NamedTuple):
    """Every offer for one part, and why each one is or is not a price."""

    live: list          # usable: right revision, in date, newest from its vendor
    other_rev: list     # the quote names revisions, and not this one
    expired: list       # valid_through has passed
    superseded: list    # the same vendor quoted this part again, later
    future: list        # issued after the day being priced -- see below

    def __bool__(self) -> bool:
        return bool(self.live or self.other_rev or self.expired
                    or self.superseded or self.future)


def sort_offers(offers: dict, pn: str, rev=None, as_of: Optional[date] = None,
                config=None) -> Sorted:
    """
    Every offer for `pn`, split by whether it is a price today and why not.

    Three filters, in the order the questions get asked:

      **Does it supply this revision?** A part number is not a thing you can
      buy; a revision of one is.

      **Was it a price on the day?** A quote that ran out is not a cheap
      quote, it is not a quote. Reporting it as unpriced would be a lie in the
      other direction, though -- the vendor is right there and the number was
      real last month -- so it comes back in its own bucket rather than
      vanishing.

      **Has the same vendor quoted the same THING since?** The newest quote
      for it is that vendor's price and an older one is history. Without this
      an old cheap quote wins for ever, because `best` takes the lowest total
      and a January number that a July quote replaced is still the lowest
      number in the directory. Undated quotes lose to dated ones: a file that
      does not say when it was written cannot be the newer of two.

      **The same thing means the same SKU**, where the quotes name one. A
      vendor quoting `RB66P06B16B` in August and `RB66P06B16B WITH MODS` in
      February has not requoted anything -- those are two things you can buy,
      one of them with our holes in it, and superseding the second by the
      first would price a modified part at the catalog price and say nothing.
      Quotes that name no SKU fall back to one price per vendor, which is what
      every file written before this did and what a pull out of a supplier
      system still does.

    `rev=None` skips the first filter -- an unknown revision is not grounds
    for discarding every quote on file.

    **Cut-to-length parts get their derived offers here**, through
    `offers_for`, so a length cut from quoted stock is priced, classified and
    explained by exactly the same rules as everything else. Putting it at this
    one choke point is what keeps `best`, `cost` and every page from each
    needing to know that stock exists.
    """
    day = as_of or date.today()
    live, other_rev, expired, future = [], [], [], []
    for o in offers_for(offers, pn, config):
        if rev is not None and not o.covers(rev):
            other_rev.append(o)
        elif o.quote.expired_on(day):
            expired.append(o)
        elif not o.quote.live_on(day):
            # Issued after the day being priced. Only reachable through
            # `as_of`, and it must not be called expired: pricing last
            # January against a quote written in August should say the quote
            # did not exist yet, not that it ran out. Both leave the part
            # unpriced and they are opposite facts.
            future.append(o)
        else:
            live.append(o)

    # Newest quote per thing-you-can-buy wins; the rest are history, not
    # competition. Keyed by vendor AND sku, so a vendor selling two variants of
    # one part number offers two prices rather than one price and one ghost.
    # Buying the piece cut and buying the stock to cut it are two things even
    # from one vendor at one SKU, so the derivation is part of the key -- a
    # newer stock price must not supersede a quote for the finished length,
    # which is a different transaction with a different amount of work in it.
    newest: dict = {}
    for o in live:
        key = (o.vendor, o.sku, o.stock is not None)
        cur = newest.get(key)
        if cur is None or _issued_key(o) > _issued_key(cur):
            newest[key] = o
    # By identity, not equality: two offers with every field equal are still
    # two rows in two files, and `in` would keep or drop both together.
    wins = {id(o) for o in newest.values()}
    kept = [o for o in live if id(o) in wins]
    superseded = [o for o in live if id(o) not in wins]
    return Sorted(kept, other_rev, expired, superseded, future)


def _issued_key(o) -> tuple:
    """
    Sort key for "which quote is newer" -- for an `Offer` or a `Lot`.

    An undated quote sorts oldest -- `(0, ...)` against `(1, date)` -- so a
    dated quote always supersedes one that does not say. Between two undated
    quotes the file and the position within it break the tie, because
    something has to and a stable answer beats one that moves with directory
    order.
    """
    seat = (o.source, o.quote.pos)
    if o.quote.issued is None:
        return (0, date.min, seat)
    return (1, o.quote.issued, seat)


def soonest(offers: list) -> Optional[Offer]:
    """
    The offer that arrives first, among those that say. None if none does.

    The OFFER rather than a number, so a caller can print the vendor's own
    words for it. Nothing here ever renders a lead time itself: "60-90 days"
    carries a hedge that "90 d" quietly drops, and the phrase you want on the
    screen is the one you can repeat to whoever asks.
    """
    said = [o for o in offers if o.lead_days is not None]
    return min(said, key=_lead_key) if said else None


def slowest(offers: list) -> Optional[Offer]:
    """The offer that arrives last -- what a build waits for. See `soonest`."""
    said = [o for o in offers if o.lead_days is not None]
    return max(said, key=_lead_key) if said else None


def _lead_key(o: Offer) -> tuple:
    # The days decide it; the rest only makes a tie land the same way twice.
    return (o.lead_days, o.pn, o.source, o.quote.pos)


def supplying(offers: dict, pn: str, rev=None, as_of: Optional[date] = None,
              config=None) -> list:
    """The offers that are actually a price: `sort_offers(...).live`."""
    return sort_offers(offers, pn, rev, as_of, config).live


def best(offers: dict, pn: str, qty: float, rev=None, as_of: Optional[date] = None,
         config=None):
    """
    (Offer, Priced) for the cheapest vendor at `qty`, or None.

    **Cheapest by OUTLAY, not by amortized share and not by unit price.** This
    is the "who do we buy from" question, and the answer is decided by what you
    would actually spend: a vendor with a 100-piece minimum can quote the
    lowest each -- and the lowest amortized cost with it -- and still be the
    wrong place to buy three from, because buying three means buying a hundred.
    Ranking on the amortized figure would pick them every time and never
    mention the hundred.

    Only among quotes that are a price -- right revision, in date, and not
    replaced by a later quote from the same vendor. Cheapest is a meaningless
    ranking over a set that includes numbers nobody will honour.
    """
    found = None
    for o in supplying(offers, pn, rev, as_of, config):
        ext = o.extended(qty)
        if ext is None:
            continue
        if found is None or ext.outlay < found[1].outlay:
            found = (o, ext)
    return found


def sort_lots(lots, pn: Optional[str] = None, rev=None,
              as_of: Optional[date] = None) -> Sorted:
    """
    Every lot, split by whether it is a price today and why not -- as
    `sort_offers` does for parts, by the same rules and in the same order.

    `pn` narrows it to the sets that hold that part, which is what a part page
    asks; without it, every set on file, which is what a quote page asks.

    **Superseding keys on what the vendor calls the set** -- its `sku`, or its
    `name` -- and on its contents when they called it nothing. A vendor
    requoting "panel kit" in August has replaced their July price for the panel
    kit; a second set holding different parts is a different thing to buy,
    however similar the two emails looked. See `Lot.identity`.
    """
    day = as_of or date.today()
    live, other_rev, expired, future = [], [], [], []
    for lot in lots or ():
        if pn is not None and pn not in lot.pns:
            continue
        if pn is not None and rev is not None and not lot.covers(pn, rev):
            other_rev.append(lot)
        elif lot.quote.expired_on(day):
            expired.append(lot)
        elif not lot.quote.live_on(day):
            future.append(lot)
        else:
            live.append(lot)
    newest: dict = {}
    for lot in live:
        cur = newest.get(lot.identity)
        if cur is None or _issued_key(lot) > _issued_key(cur):
            newest[lot.identity] = lot
    wins = {id(lot) for lot in newest.values()}
    return Sorted([x for x in live if id(x) in wins], other_rev, expired,
                  [x for x in live if id(x) not in wins], future)


def lots_for(lots, pn: str, rev=None, as_of: Optional[date] = None) -> list:
    """The sets that are actually a price for `pn`: `sort_lots(...).live`."""
    return sort_lots(lots, pn, rev, as_of).live


class LotLine(NamedTuple):
    """
    One set, bought a whole number of times, and what that covered.

    The counterpart of `Line`, and deliberately not a `Line`: a line is one
    part at one price, and the whole point of a lot is that neither of those is
    what happened. What it does share is the pair of figures -- `total`
    amortizes and `outlay` does not -- because a minimum on a set means exactly
    what a minimum on a part means. See `Priced`.

    **A set is consumed as a set**, so `total` is the sets the build needs at
    the price paid rather than some fraction of them. The pieces inside those
    sets that the build does not use are `spare`, reported as the pieces they
    are: there is no honest way to charge a build for two thirds of a kit.
    """

    lot: Lot
    count: float      # sets this build needs
    bought: float     # sets you have to buy -- `count` or the lot's minimum
    each: float       # price per set, at `bought`
    total: float      # count * each -- this build's share
    outlay: float     # bought * each -- what leaves the bank
    supplied: tuple   # ((pn, rev, qty), ...) -- the rows this covered
    spare: tuple = ()     # ((pn, qty), ...) -- pieces in the sets nothing uses
    saved: float = 0.0    # outlay it took off the build, against buying loose
    closed: tuple = ()    # rows it prices that nothing else priced at all

    @property
    def label(self) -> str:
        return self.lot.label

    @property
    def vendor(self) -> str:
        return self.lot.vendor

    @property
    def forced(self) -> bool:
        """Did the lot's minimum decide how many sets, rather than the need?"""
        return self.bought > self.count

    @property
    def leftover(self) -> float:
        """Whole sets bought and not needed, when a minimum forced them."""
        return max(0.0, self.bought - self.count)

    def describe(self) -> str:
        """"2 x bracket set -- 4x SC-0155, 6x SC-0160, 2x SC-0161"."""
        got = ", ".join(f"{q:g}x {pn}" for pn, _rev, q in self.supplied)
        return f"{self.count:g} x {self.label} -- {got}"


# How many whole-set counts get costed before the search stops being exhaustive
# and looks only at the boundaries and the price breaks. A build wanting four
# hundred of one set is not a build whose answer turns on the four hundred and
# first, and the cap is here so a big BOM cannot quietly become slow.
_LOT_SCAN = 400


def _loose(key: tuple, qty: float, offers: dict, day: date,
           configs: Optional[dict]):
    """
    (outlay, amortized) for buying `qty` of one BOM row the ordinary way.

    None when nothing prices it, which is a real answer here rather than a
    failure: it is how a set gets told that it is the only thing on file that
    can supply a part.
    """
    pn, rev = key
    got = best(offers, pn, qty, rev, day, (configs or {}).get(pn))
    return None if got is None else (got[1].outlay, got[1].amortized)


def _plan_lot(lot: Lot, needs: dict, offers: dict, day: date,
              configs: Optional[dict]) -> Optional[LotLine]:
    """
    The best whole number of `lot` to buy against `needs`, or None for none.

    None means the set is not a price for this build, and it means that for
    exactly the two reasons the module docstring gives: the build does not want
    everything in the set, or buying sets is not cheaper than buying the parts.

    **Every whole count is costed, not a formula.** One set with the shortfall
    bought loose, two sets with the surplus left over, and each count in
    between -- because which is cheaper depends on the vendor's breaks and on
    the loose prices, and a rule that picked without looking would be deciding
    by principle a question that is arithmetic. `_LOT_SCAN` caps the scan at
    the boundaries and the breaks for a build big enough that it cannot matter.

    Ranked by (gaps, outlay), in that order. Money decides it, as it does in
    `best` -- except that a set which prices a part nothing else prices is not
    competing on money at all: without it the build cannot be bought.
    """
    # Which BOM rows each part of the set could supply. A part of the set that
    # this build does not want, at a revision the set covers, means the set is
    # not a price for this build -- see the module docstring.
    rows: dict = {}
    for item in lot.items:
        matched = [(k, q) for k, q in sorted(needs.items(), key=lambda kv: str(kv[0]))
                   if k[0] == item.pn and q > 1e-9 and item.covers(k[1])]
        if not matched:
            return None
        rows.setdefault(item.pn, []).extend(matched)
    per = {pn: lot.qty_of(pn) for pn in rows}
    want = {pn: sum(q for _k, q in rs) for pn, rs in rows.items()}
    cover = max(int(math.ceil(want[pn] / per[pn])) for pn in rows)
    if cover < 1:
        return None

    # What you can BUY, in sets: never fewer than the vendor's minimum, and
    # never more than covers the build -- past that another set adds money and
    # no parts. The minimum wins where it is the larger, and then the sets it
    # forces past `cover` are leftover, which is what a minimum always is.
    low = max(1, int(math.ceil(lot.moq or 0)) or 1)
    high = max(cover, low)
    if high - low < _LOT_SCAN:
        counts = range(low, high + 1)
    else:
        counts = sorted({low, high}
                        | {int(math.ceil(q)) for q, _p in lot.breaks
                           if low <= q <= high})

    # What these rows cost with no set at all: the bar it has to beat, and the
    # list of rows nothing else on file can supply.
    keys = _rows_keys(rows)
    base = {k: _loose(k, needs[k], offers, day, configs) for k in keys}
    base_gaps = sum(1 for v in base.values() if v is None)
    base_outlay = sum(v[0] for v in base.values() if v is not None)

    plan = None
    winning = (base_gaps, base_outlay)
    for n in counts:
        each = lot.unit_price(n)
        if each is None:        # under the lowest break -- they will not sell it
            continue
        # `n` is what you buy; what the build CONSUMES is capped at the count
        # that covers it, so a minimum that forces a sixth set does not make
        # the build's share pretend to be six. See `Priced`.
        count = min(n, cover)
        have = {pn: n * per[pn] for pn in rows}
        supplied, gaps, extra, closed = [], 0, 0.0, []
        for pn, rs in rows.items():
            left = have[pn]
            for key, qty in rs:
                take = min(qty, left)
                left -= take
                if take > 1e-9:
                    supplied.append((key[0], key[1], take))
                short = qty - take
                if short > 1e-9:
                    # The shortfall is priced at ITS quantity, not at the row's:
                    # two left over after a set may fall under a break the
                    # whole row cleared, and pretending otherwise would cost
                    # the build at a price the vendor is not offering.
                    loose = _loose(key, short, offers, day, configs)
                    if loose is None:
                        gaps += 1
                    else:
                        extra += loose[0]
                elif base[key] is None:
                    closed.append(key)
        spare = tuple((pn, have[pn] - want[pn]) for pn in rows
                      if have[pn] - want[pn] > 1e-9)
        rank = (gaps, n * each + extra)
        if rank < winning:
            winning = rank
            plan = LotLine(
                lot=lot, count=float(count), bought=float(n), each=each,
                total=count * each, outlay=n * each,
                supplied=tuple(supplied), spare=spare,
                saved=base_outlay - (n * each + extra), closed=tuple(closed))
    return plan


def _rows_keys(rows: dict) -> list:
    """Every BOM row a set touches, once, in a stable order."""
    seen = set()
    for rs in rows.values():
        for key, _q in rs:
            seen.add(key)
    return sorted(seen, key=str)


def choose_lots(lots, needs: dict, offers: dict, as_of: Optional[date] = None,
                configs: Optional[dict] = None) -> tuple:
    """
    ([LotLine, ...], what is still needed) -- which sets to buy for this build.

    `needs` is `{(pn, rev): qty}`: a rolled-up BOM with the build quantity
    already in it. What comes back beside the sets is the same mapping with
    what they supply taken out of it, which is what the per-part pricing then
    runs on -- so a part covered by a set is not also bought loose, and a part
    half covered is bought loose for the half that is left.

    **One set at a time, biggest saving first.** Where two sets share a part,
    which to buy is a question about both at once, and searching every
    combination of every set at every count is a different program from this
    one. So the rule is stated instead: the set that takes the most off the
    build is taken, what it supplies comes out of the need, and the rest are
    asked again against what is left. That is exact whenever the sets do not
    overlap -- which is nearly always -- and honest about itself when they do.

    A set that closes a gap outranks one that merely saves money. See
    `_plan_lot`.
    """
    day = as_of or date.today()
    remaining = {k: float(v) for k, v in needs.items()}
    pool = list(sort_lots(lots, as_of=day).live)
    chosen: list = []
    while pool:
        pick = None
        for lot in pool:
            plan = _plan_lot(lot, remaining, offers, day, configs)
            if plan is None:
                continue
            # The label and the file only break a tie, so two sets that save
            # exactly the same amount are chosen the same way twice.
            rank = (-len(plan.closed), -plan.saved, lot.label, lot.source)
            if pick is None or rank < pick[0]:
                pick = (rank, lot, plan)
        if pick is None:
            break
        _rank, lot, plan = pick
        chosen.append(plan)
        pool.remove(lot)
        for pn, rev, qty in plan.supplied:
            remaining[(pn, rev)] = max(0.0, remaining[(pn, rev)] - qty)
    return chosen, remaining


class Line(NamedTuple):
    """
    One part in a costing. `total` is this build's share -- see `Priced`.

    `total` amortizes and `outlay` does not, and the names are chosen so that
    the figure a caller reaches for by default is the one that describes the
    design rather than the one that describes the pack size.

    **`qty` is the whole need; everything priced here is about the part of it
    bought LOOSE.** A row a lot supplies is still a row of the build and still
    has a line, because "what does this BOM contain" and "what did we buy it
    from" are different questions and dropping the line would answer neither.
    What a set covered is `from_lot`, what it came out of is `lot`, and the
    money for it is on the `LotLine` rather than counted twice here -- so
    `total` is `loose * each` and is None when a set covered the row entirely.
    """

    pn: str
    rev: object           # the revision the BOM pinned -- what you would buy
    qty: float            # what the build needs
    bought: Optional[float]   # what you would have to buy (MOQ)
    each: Optional[float]
    total: Optional[float]    # loose * each -- this build's share
    offer: Optional[Offer]
    outlay: Optional[float] = None   # bought * each -- what you actually spend
    from_lot: float = 0.0     # how much of `qty` came out of a set
    lot: object = None        # the `LotLine` it came out of, if any

    @property
    def label(self) -> str:
        return f"{self.pn}.V{self.rev}" if self.rev not in (None, "") else self.pn

    @property
    def loose(self) -> float:
        """What is bought as this part rather than inside a set."""
        return max(0.0, self.qty - self.from_lot)

    @property
    def priced(self) -> bool:
        """
        Is this row paid for -- by a quote, by a set, or by both?

        The one test a front end should use for "did this get a price". `total
        is not None` was that test before sets existed and is now the wrong
        half of the answer: a row a set covers has no per-part total and is not
        a gap.
        """
        return self.total is not None or self.from_lot > 1e-9

    @property
    def leftover(self) -> Optional[float]:
        """How much of the minimum this build does not use."""
        if self.bought is None:
            return None
        return max(0.0, self.bought - self.loose)

    @property
    def forced(self) -> bool:
        """Did a minimum decide the purchase rather than the need?"""
        return self.bought is not None and self.bought > self.loose


class Costing(NamedTuple):
    """
    What a build costs, and every reason the answer is not the whole answer.

    A record rather than a tuple that grows: this started as
    `(lines, total, unpriced)`, gained revisions, then gained expiry, and each
    time every caller had to be edited to unpack a wider tuple. The gaps are
    the point of the type -- a total over a BOM that is 60% priced is a number
    with no meaning until you know what is missing, so the reasons travel
    beside the figure rather than being something a caller may forget to ask
    for.
    """

    lines: list
    total: float        # amortized: what this build's material is worth
    as_of: date
    unpriced: list      # nobody quoted this part at all
    wrong_rev: list     # sold, but the quote names other revisions
    expired: list       # quoted, but the quote ran out
    not_yet: list       # quoted, but not until after the day being priced
    lead_days: Optional[int] = None   # longest lead among the priced offers
    leadtime: str = ""                # that offer's own words for it
    paced_by: tuple = ()              # the part(s) sitting at that lead
    unknown_lead: tuple = ()          # priced, but the quote says no lead time
    # What you would actually spend, minimums and all. `total` is what this
    # build consumes; this is what the vendors will sell you. See `Priced`.
    outlay: float = 0.0
    # The sets this build buys whole -- see `LotLine`. Their money is already
    # in `total` and `outlay`; the rows they cover carry `from_lot` on their
    # own `Line` and are not charged twice.
    lots: tuple = ()

    @property
    def minimums(self) -> tuple:
        """The lines a vendor minimum forced you to overbuy, biggest gap first."""
        forced = [ln for ln in self.lines if ln.forced and ln.outlay is not None]
        forced.sort(key=lambda ln: -(ln.outlay - (ln.total or 0.0)))
        return tuple(forced)

    @property
    def overbuy(self) -> float:
        """`outlay - total`: money spent on material this build does not use."""
        return self.outlay - self.total

    @property
    def gaps(self) -> int:
        return (len(self.unpriced) + len(self.wrong_rev) + len(self.expired)
                + len(self.not_yet))

    @property
    def priced_lines(self) -> tuple:
        """The rows that got a price, from a quote or from a set."""
        return tuple(ln for ln in self.lines if ln.priced)

    @property
    def lot_saving(self) -> float:
        """What buying sets took off the outlay, against buying loose."""
        return sum(ll.saved for ll in self.lots)

    @property
    def lead(self) -> str:
        """
        The pacing quote's own words -- "6 weeks" -- or "" if none says.

        The vendor's phrasing rather than a tidied number, because it is the
        phrase you will repeat to whoever asks when the build lands, and
        "60-90 days" carries a warning that "90 d" does not.
        """
        return self.leadtime

    def ready_by(self, ordered: Optional[date] = None) -> Optional[date]:
        """The day the LAST of it turns up, if it were all ordered at once."""
        if self.lead_days is None:
            return None
        from datetime import timedelta

        return (ordered or self.as_of) + timedelta(days=self.lead_days)

    @property
    def lead_is_lower_bound(self) -> bool:
        """
        Is the reported lead time missing parts it would have to cover?

        True when something is unpriced, or priced from a quote that says
        nothing about lead time. Either way the longest lead on file is not
        the longest lead of the build, and a schedule that does not say so is
        the same lie as a total over a BOM that is 60% priced.
        """
        return bool(self.unknown_lead) or self.gaps > 0


def cost(node, build_qty: float = 1.0, offers: Optional[dict] = None,
         as_of: Optional[date] = None, configs: Optional[dict] = None,
         lots=None) -> Costing:
    """
    What a rolled-up BOM costs, as a `Costing`.

    **A subassembly with a live quote is BOUGHT, and its contents are not
    priced.** It used to be that only leaves were priced, which was right for
    every assembly you make and quietly wrong for one you buy: a bought
    subassembly priced correctly only as long as nobody had put its BOM in the
    index, and the day somebody did, the build silently switched to costing the
    parts a vendor assembles rather than the thing you order. So the question
    asked of every branch is now "can this be bought" -- a live quote for that
    revision, or a set that holds it -- and where the answer is yes the walk
    stops there and the quote is the price. Where there is no quote it is made,
    and its contents are what you buy. See `rollup.flatten_to_buy`.

    Nothing has to say "this one is made": having no quote IS saying it, and it
    is the one form of that statement which cannot go stale, because a quote
    that expires stops being an answer on its own.

    **The gaps are reported in three kinds, because they are three jobs.**
    Nobody quoted it: ask for a quote. Sold, but the quote is for another
    revision: find out whether the change mattered. Quoted, but the quote ran
    out: ask the same vendor again. Rolled into one list, the only thing that
    tells you which is lost.

    `as_of` prices the build against the quotes that were live on a given day
    rather than today's, which is the question "what did this cost in June"
    and the only reason a date on a quote is worth recording if you cannot use
    it.

    **Sets are decided first**, because a set is a purchase and the parts in it
    are not. `choose_lots` says which sets this build buys and what they cover,
    the rows are reduced by that, and the per-part pass runs on what is left --
    so a part inside a set is not also bought loose, and a part half covered is
    bought loose for the half that is left. `lots` defaults to whatever `load`
    read alongside the offers; passing offers without lots prices no sets,
    which is what a caller that has not heard of them means.

    **The lead time comes out of the same pass**, as the longest one among the
    offers the total was built from, plus the parts sitting at it. Money and
    time are answered together because they are decided together -- the
    cheapest vendor for a part is often the slow one, and a total that arrives
    without a duration invites choosing it without knowing that.
    """
    from . import rollup as rollupmod

    if offers is None:
        offers, found, _ = load()
        if lots is None:
            lots = found
    day = as_of or date.today()
    lines, unpriced, wrong_rev, expired, not_yet = [], [], [], [], []
    grand = spend = 0.0
    def buyable(pn, rev) -> bool:
        """Is there a live price for this assembly, as a thing to order?"""
        cfg = (configs or {}).get(pn)
        return bool(sort_offers(offers, pn, rev, day, cfg).live
                    or lots_for(lots or [], pn, rev, day))

    rows = rollupmod.flatten_to_buy(node, buyable)
    needs = {key: qty * build_qty for key, (qty, _v) in rows.items()}

    # Sets first. Their money goes in here; the rows they cover are marked and
    # priced for whatever the sets did not supply.
    lot_lines, remaining = choose_lots(lots or [], needs, offers, day, configs)
    came_from: dict = {}
    for ll in lot_lines:
        grand += ll.total
        spend += ll.outlay
        for pn, rev, _q in ll.supplied:
            came_from.setdefault((pn, rev), ll)

    # `rev` is an int for a pinned line and None for an unpinned one, and
    # sorting a mixed tuple raises. Compare on the string form.
    for key in sorted(needs, key=lambda k: (k[0], str(k[1]))):
        pn, rev = key
        need = needs[key]
        left = remaining.get(key, need)
        covered = max(0.0, need - left)
        from_set = came_from.get(key)
        cfg = (configs or {}).get(pn)
        if left <= 1e-9:
            # Bought entirely inside a set: a row of the build with no price of
            # its own and no gap either. See `Line.priced`.
            lines.append(Line(pn, rev, need, None, None, None, None, None,
                              covered, from_set))
            continue
        got = best(offers, pn, left, rev, day, cfg)
        if got is None:
            lines.append(Line(pn, rev, need, None, None, None, None, None,
                              covered, from_set))
            # Which gap this is, decided from the same classification the page
            # shows, so a report and a part page cannot disagree about why a
            # part has no price.
            bucket = sort_offers(offers, pn, rev, day, cfg)
            if not bucket:
                unpriced.append(pn)
            elif bucket.expired:
                expired.append(f"{pn}.V{rev}")
            elif bucket.future:
                not_yet.append(f"{pn}.V{rev}")
            elif bucket.other_rev:
                wrong_rev.append(f"{pn}.V{rev}")
            else:
                # Quoted, in date, right revision -- and still no price, which
                # means the quantity is below the vendor's lowest break.
                unpriced.append(pn)
            continue
        offer, priced = got
        # The amortized figure is the total; the outlay travels beside it. A
        # build that uses thirty of a 292-piece coil is worth thirty flails,
        # and the coil is what you have to buy -- see `Priced`.
        grand += priced.amortized
        spend += priced.outlay
        lines.append(Line(pn, rev, need, priced.bought, priced.each,
                          priced.amortized, offer, priced.outlay, covered,
                          from_set))
    # Rows a set paid for sort with the priced ones, not with the gaps: they
    # have no total of their own and they are not missing a price.
    lines.sort(key=lambda ln: (not ln.priced, -(ln.total or 0.0)))

    # The schedule, from the offers the total was actually built from. The
    # longest one, because everything arriving in a week is still a ten-week
    # build if one thing takes ten weeks -- and the part that sets it, because
    # a duration you cannot act on is trivia. A priced part whose quote is
    # silent about lead time is listed rather than counted as zero: it is the
    # one most likely to be the real pacing item, precisely because nobody
    # asked.
    # A set waits like a part waits, so it is in here on the same terms: what
    # paces a build is the last thing to turn up, and a kit is a thing that
    # turns up.
    leads = [(ln.offer.lead_days, ln.label, ln.offer.leadtime) for ln in lines
             if ln.offer is not None and ln.offer.lead_days is not None]
    leads += [(ll.lot.lead_days, ll.label, ll.lot.leadtime) for ll in lot_lines
              if ll.lot.lead_days is not None]
    unknown_lead = tuple(ln.label for ln in lines
                         if ln.offer is not None and ln.offer.lead_days is None)
    unknown_lead += tuple(ll.label for ll in lot_lines
                          if ll.lot.lead_days is None)
    longest = max((d for d, _lbl, _t in leads), default=None)
    paced_by = tuple(sorted(lbl for d, lbl, _t in leads if d == longest))
    # The pacing offer's own words, not a rendering of `longest`. Where two
    # parts tie, the first alphabetically speaks for them -- they are the same
    # number of days by definition, and one phrase beside the figure beats a
    # list of synonyms for it.
    said = next((t for d, lbl, t in sorted(leads, key=lambda x: x[1])
                 if d == longest), "")

    return Costing(lines, grand, day, unpriced, wrong_rev, expired, not_yet,
                   longest, said, paced_by, unknown_lead, spend,
                   tuple(lot_lines))


def currency_of(offers: dict, lots=None) -> str:
    """
    The one currency in play, or "" when the files disagree.

    Adding two currencies is a mistake this cannot make silently: an empty
    answer makes the caller print bare numbers rather than label a mixed total
    with a symbol that is wrong for part of it.

    Sets count towards it for the same reason parts do -- a total with a lot in
    it is as mixed as any other -- and they are optional here only so that a
    caller holding nothing but offers can still ask.
    """
    seen = {o.currency for lst in offers.values() for o in lst}
    seen |= {lot.currency for lot in (lots or ())}
    return seen.pop() if len(seen) == 1 else ""
