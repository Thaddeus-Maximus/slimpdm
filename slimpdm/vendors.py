"""
Who sells a part, and for how much at what quantity.

One file per vendor in `vendors/`, YAML or JSON, keyed by OUR part number:

```yaml
# vendors/mcmaster.yaml
vendor: McMaster-Carr
url: https://www.mcmaster.com
currency: USD
parts:
  SC-0303:
    sku: 91290A115
    url: https://www.mcmaster.com/91290A115/
    moq: 1
    lead_days: 3
    breaks:
      - {qty: 1,   price: 0.42}
      - {qty: 50,  price: 0.31}
      - {qty: 100, price: 0.24}
```

Three things this deliberately is not:

  - **Not in the vault.** A price is not a revision. It changes without the
    part changing, it is renegotiated, it goes stale -- freezing it write-once
    would mean a new revision of a bolt every time a quote expired. Vendor
    files are ordinary editable files that live in the project and are read at
    the moment you ask.
  - **Not one vendor per part.** Several files may offer the same part number;
    that is the point. `best` picks the cheapest at the quantity you asked for,
    and says which file it came from so a surprising answer is traceable.
  - **Not a stock system.** There is no on-hand, no reservation, no lead-time
    arithmetic beyond reporting the longest one. It answers "what would this
    assembly cost to buy" and stops there.

**A price break is a floor, not a bracket.** `qty: 50, price: 0.31` means "50
or more, each at 0.31". The applicable break is the highest one at or below the
quantity, and a quantity below the lowest break is not priced at all rather
than extrapolated -- vendors do not sell one of something at the hundred-off
price, and a total built on pretending they do is wrong in the expensive
direction.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple, Optional

from . import paths

DIRNAME = "vendors"
SUFFIXES = (".yaml", ".yml", ".json")


class Offer(NamedTuple):
    pn: str
    vendor: str
    sku: str
    url: str
    breaks: list          # [(qty, price)] ascending by qty
    moq: float
    lead_days: Optional[int]
    currency: str
    source: str           # the file it came from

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


def vendors_dir() -> Path:
    return paths.repo_root() / DIRNAME


def _norm_breaks(raw, where: str) -> list:
    """
    [(qty, price)] ascending, or raise with a message naming the file.

    Refusing beats skipping: a vendor file with one malformed entry that is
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


def load(directory: Optional[Path] = None) -> tuple:
    """
    ({pn: [Offer, ...]}, [problem, ...]).

    Problems are returned rather than raised so one bad file does not hide
    every good one -- but they are returned, not swallowed: every caller prints
    them, because a costing run that quietly ignored a vendor file is a costing
    run you cannot trust.
    """
    import json

    import yaml

    d = directory or vendors_dir()
    offers: dict = {}
    problems: list = []
    if not d.is_dir():
        return offers, problems

    for f in sorted(d.iterdir()):
        if f.suffix.lower() not in SUFFIXES or not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8")
            data = json.loads(text) if f.suffix.lower() == ".json" else yaml.safe_load(text)
        except Exception as exc:
            problems.append(f"{f.name}: unreadable -- {exc}")
            continue
        if not isinstance(data, dict) or not isinstance(data.get("parts"), dict):
            problems.append(f"{f.name}: needs a `parts:` mapping keyed by part number")
            continue

        vendor = str(data.get("vendor") or f.stem)
        currency = str(data.get("currency") or "USD")
        base_url = str(data.get("url") or "")
        for pn, spec in data["parts"].items():
            where = f"{f.name}:{pn}"
            if not isinstance(spec, dict):
                problems.append(f"{where}: must be a mapping")
                continue
            try:
                breaks = _norm_breaks(spec.get("breaks"), where)
            except ValueError as exc:
                problems.append(str(exc))
                continue
            offers.setdefault(str(pn), []).append(Offer(
                pn=str(pn),
                vendor=vendor,
                sku=str(spec.get("sku") or ""),
                url=str(spec.get("url") or base_url),
                breaks=breaks,
                moq=float(spec.get("moq") or 0),
                lead_days=spec.get("lead_days"),
                currency=currency,
                source=f.name,
            ))
    return offers, problems


def best(offers: dict, pn: str, qty: float):
    """
    (Offer, bought qty, total) for the cheapest vendor at `qty`, or None.

    Cheapest by TOTAL, not by unit price: a vendor with a 100-piece minimum can
    quote the lowest each and still be the wrong answer for a build of three.
    """
    found = None
    for o in offers.get(pn, []):
        ext = o.extended(qty)
        if ext is None:
            continue
        if found is None or ext[1] < found[2]:
            found = (o, ext[0], ext[1])
    return found


class Line(NamedTuple):
    pn: str
    qty: float            # what the build needs
    bought: Optional[float]   # what you would have to buy (MOQ)
    each: Optional[float]
    total: Optional[float]
    offer: Optional[Offer]


def cost(node, build_qty: float = 1.0, offers: Optional[dict] = None) -> tuple:
    """
    (lines, total, unpriced) for a rolled-up BOM.

    `node` is a `rollup.Node`. Only LEAVES are priced -- a subassembly is made,
    not bought, and pricing it as well as its contents would double every
    figure. A subassembly you actually buy has no BOM in the index, so it is a
    leaf here and prices correctly without a special case.

    `unpriced` is the list of part numbers no vendor file covers. It is the
    first thing a caller should show: a total over a BOM that is 60% priced is
    not 60% of the answer, it is a number with no meaning until you know what
    is missing.
    """
    from . import rollup as rollupmod

    if offers is None:
        offers, _ = load()
    lines, unpriced = [], []
    grand = 0.0
    for pn, (qty, _v) in sorted(rollupmod.flatten(node).items()):
        need = qty * build_qty
        got = best(offers, pn, need)
        if got is None:
            lines.append(Line(pn, need, None, None, None, None))
            unpriced.append(pn)
            continue
        offer, bought, ext = got
        grand += ext
        lines.append(Line(pn, need, bought, ext / bought if bought else None, ext, offer))
    lines.sort(key=lambda ln: (ln.total is None, -(ln.total or 0.0)))
    return lines, grand, unpriced


def currency_of(offers: dict) -> str:
    """
    The one currency in play, or "" when the files disagree.

    Adding two currencies is a mistake this cannot make silently: an empty
    answer makes the caller print bare numbers rather than label a mixed total
    with a symbol that is wrong for part of it.
    """
    seen = {o.currency for lst in offers.values() for o in lst}
    return seen.pop() if len(seen) == 1 else ""
