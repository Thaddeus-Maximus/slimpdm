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

`kind` says what it would cost to get the number again -- `standard` is a list
price anyone can look up, `custom` is work made to our drawing, `manual` is a
number somebody gave you over the phone. It changes no arithmetic, and it is
the first thing you want to know when a figure surprises you.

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
quantity, and a quantity below the lowest break is not priced at all rather
than extrapolated -- vendors do not sell one of something at the hundred-off
price, and a total built on pretending they do is wrong in the expensive
direction.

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

from . import paths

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
        """
        if not self.revisions:
            return False
        try:
            return int(str(rev).strip().lstrip("vV")) in self.revisions
        except (TypeError, ValueError):
            return False

    @property
    def supplies(self) -> str:
        """"V4 V5" -- one phrasing, used by every front end."""
        return " ".join(f"V{v}" for v in sorted(self.revisions or ()))

    def unit_price(self, qty: float) -> Optional[float]:
        """
        Price each at `qty`, or None if this vendor will not sell that few.

        None rather than the qty-1 price: falling back would quietly answer a
        question the file does not answer.
        """
        best = None
        for q, p in self.breaks:
            if qty >= q:
                best = p
        return best

    def extended(self, qty: float) -> Optional[tuple]:
        """
        (quantity actually bought, total) at `qty`, honouring the minimum.

        You cannot buy 3 of something with an MOQ of 25; you buy 25. Returning
        the bought quantity as well as the total is what makes that visible
        instead of a total that looks 8x too big for no stated reason.
        """
        buy = max(float(qty), float(self.moq or 0) or float(qty))
        each = self.unit_price(buy)
        if each is None:
            return None
        return buy, buy * each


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


def load(directory: Optional[Path] = None) -> tuple:
    """
    ({pn: [Offer, ...]}, [problem, ...]).

    Problems are returned rather than raised so one bad file does not hide
    every good one -- but they are returned, not swallowed: every caller prints
    them, because a costing run that quietly ignored a quote file is a costing
    run you cannot trust.
    """
    d = directory or quotes_dir()
    offers: dict = {}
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
        return offers, problems

    for f in quote_files(d):
        found, probs = read_quotes(f.read_text(encoding="utf-8"), f.name)
        problems.extend(probs)
        for o in found:
            offers.setdefault(o.pn, []).append(o)
    return offers, problems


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
        pos=pos,
        of=of,
    )


def read_quotes(text: str, name: str) -> tuple:
    """
    ([Offer, ...], [problem, ...]) for one FILE of quotes, from its text.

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
        return [], [bad]
    if isinstance(data, dict):
        return [], [f"{name}: a quote file is a LIST of quotes now, not one "
                    "quote with a header. Put `- ` in front of the first key "
                    "and indent the rest of the quote under it; a vendor, a "
                    "date and a currency belong to a quote, not to a file. "
                    "Several quotes are several items in that list."]
    if not isinstance(data, list) or not data:
        return [], [f"{name}: needs a non-empty list of quotes, each with a "
                    "`parts:` mapping keyed by part number"]

    found, problems = [], []
    for pos, doc in enumerate(data, 1):
        seat = name if len(data) < 2 else f"{name} #{pos}"
        if not isinstance(doc, dict) or not isinstance(doc.get("parts"), dict):
            problems.append(f"{seat}: every item is a quote and needs its own "
                            "`parts:` mapping keyed by part number")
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
        for pn, spec in doc["parts"].items():
            where = f"{label}:{pn}"
            if not isinstance(spec, dict):
                problems.append(f"{where}: must be a mapping")
                continue
            try:
                breaks = _norm_breaks(spec.get("breaks"), where)
                # The revision is the part's own and only the part's: a
                # quote-level default is how a line gets priced at a revision
                # nobody wrote down for it. The lead time still falls back to
                # the quote's, because that one really is a property of the
                # document -- it is how long THEY take.
                revisions = _norm_revisions(spec, where)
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
            ))
    return found, problems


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


def sort_offers(offers: dict, pn: str, rev=None, as_of: Optional[date] = None) -> Sorted:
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
    """
    day = as_of or date.today()
    live, other_rev, expired, future = [], [], [], []
    for o in offers.get(pn, []):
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
    newest: dict = {}
    for o in live:
        key = (o.vendor, o.sku)
        cur = newest.get(key)
        if cur is None or _issued_key(o) > _issued_key(cur):
            newest[key] = o
    # By identity, not equality: two offers with every field equal are still
    # two rows in two files, and `in` would keep or drop both together.
    wins = {id(o) for o in newest.values()}
    kept = [o for o in live if id(o) in wins]
    superseded = [o for o in live if id(o) not in wins]
    return Sorted(kept, other_rev, expired, superseded, future)


def _issued_key(o: Offer) -> tuple:
    """
    Sort key for "which quote is newer".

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


def supplying(offers: dict, pn: str, rev=None, as_of: Optional[date] = None) -> list:
    """The offers that are actually a price: `sort_offers(...).live`."""
    return sort_offers(offers, pn, rev, as_of).live


def best(offers: dict, pn: str, qty: float, rev=None, as_of: Optional[date] = None):
    """
    (Offer, bought qty, total) for the cheapest vendor at `qty`, or None.

    Cheapest by TOTAL, not by unit price: a vendor with a 100-piece minimum can
    quote the lowest each and still be the wrong answer for a build of three.

    Only among quotes that are a price -- right revision, in date, and not
    replaced by a later quote from the same vendor. Cheapest is a meaningless
    ranking over a set that includes numbers nobody will honour.
    """
    found = None
    for o in supplying(offers, pn, rev, as_of):
        ext = o.extended(qty)
        if ext is None:
            continue
        if found is None or ext[1] < found[2]:
            found = (o, ext[0], ext[1])
    return found


class Line(NamedTuple):
    pn: str
    rev: object           # the revision the BOM pinned -- what you would buy
    qty: float            # what the build needs
    bought: Optional[float]   # what you would have to buy (MOQ)
    each: Optional[float]
    total: Optional[float]
    offer: Optional[Offer]

    @property
    def label(self) -> str:
        return f"{self.pn}.V{self.rev}" if self.rev not in (None, "") else self.pn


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
    total: float
    as_of: date
    unpriced: list      # nobody quoted this part at all
    wrong_rev: list     # sold, but the quote names other revisions
    expired: list       # quoted, but the quote ran out
    not_yet: list       # quoted, but not until after the day being priced
    lead_days: Optional[int] = None   # longest lead among the priced offers
    leadtime: str = ""                # that offer's own words for it
    paced_by: tuple = ()              # the part(s) sitting at that lead
    unknown_lead: tuple = ()          # priced, but the quote says no lead time

    @property
    def gaps(self) -> int:
        return (len(self.unpriced) + len(self.wrong_rev) + len(self.expired)
                + len(self.not_yet))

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
         as_of: Optional[date] = None) -> Costing:
    """
    What a rolled-up BOM costs, as a `Costing`.

    `node` is a `rollup.Node`. Only LEAVES are priced -- a subassembly is made,
    not bought, and pricing it as well as its contents would double every
    figure. A subassembly you actually buy has no BOM in the index, so it is a
    leaf here and prices correctly without a special case.

    **The gaps are reported in three kinds, because they are three jobs.**
    Nobody quoted it: ask for a quote. Sold, but the quote is for another
    revision: find out whether the change mattered. Quoted, but the quote ran
    out: ask the same vendor again. Rolled into one list, the only thing that
    tells you which is lost.

    `as_of` prices the build against the quotes that were live on a given day
    rather than today's, which is the question "what did this cost in June"
    and the only reason a date on a quote is worth recording if you cannot use
    it.

    **The lead time comes out of the same pass**, as the longest one among the
    offers the total was built from, plus the parts sitting at it. Money and
    time are answered together because they are decided together -- the
    cheapest vendor for a part is often the slow one, and a total that arrives
    without a duration invites choosing it without knowing that.
    """
    from . import rollup as rollupmod

    if offers is None:
        offers, _ = load()
    day = as_of or date.today()
    lines, unpriced, wrong_rev, expired, not_yet = [], [], [], [], []
    grand = 0.0
    rows = rollupmod.flatten_by_rev(node)
    # `rev` is an int for a pinned line and None for an unpinned one, and
    # sorting a mixed tuple raises. Compare on the string form.
    for (pn, rev), (qty, _v) in sorted(rows.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        need = qty * build_qty
        got = best(offers, pn, need, rev, day)
        if got is None:
            lines.append(Line(pn, rev, need, None, None, None, None))
            # Which gap this is, decided from the same classification the page
            # shows, so a report and a part page cannot disagree about why a
            # part has no price.
            bucket = sort_offers(offers, pn, rev, day)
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
        offer, bought, ext = got
        grand += ext
        lines.append(Line(pn, rev, need, bought,
                          ext / bought if bought else None, ext, offer))
    lines.sort(key=lambda ln: (ln.total is None, -(ln.total or 0.0)))

    # The schedule, from the offers the total was actually built from. The
    # longest one, because everything arriving in a week is still a ten-week
    # build if one thing takes ten weeks -- and the part that sets it, because
    # a duration you cannot act on is trivia. A priced part whose quote is
    # silent about lead time is listed rather than counted as zero: it is the
    # one most likely to be the real pacing item, precisely because nobody
    # asked.
    leads = [(ln.offer.lead_days, ln.label, ln.offer.leadtime) for ln in lines
             if ln.offer is not None and ln.offer.lead_days is not None]
    unknown_lead = tuple(ln.label for ln in lines
                         if ln.offer is not None and ln.offer.lead_days is None)
    longest = max((d for d, _lbl, _t in leads), default=None)
    paced_by = tuple(sorted(lbl for d, lbl, _t in leads if d == longest))
    # The pacing offer's own words, not a rendering of `longest`. Where two
    # parts tie, the first alphabetically speaks for them -- they are the same
    # number of days by definition, and one phrase beside the figure beats a
    # list of synonyms for it.
    said = next((t for d, lbl, t in sorted(leads, key=lambda x: x[1])
                 if d == longest), "")

    return Costing(lines, grand, day, unpriced, wrong_rev, expired, not_yet,
                   longest, said, paced_by, unknown_lead)


def currency_of(offers: dict) -> str:
    """
    The one currency in play, or "" when the files disagree.

    Adding two currencies is a mistake this cannot make silently: an empty
    answer makes the caller print bare numbers rather than label a mixed total
    with a symbol that is wrong for part of it.
    """
    seen = {o.currency for lst in offers.values() for o in lst}
    return seen.pop() if len(seen) == 1 else ""
