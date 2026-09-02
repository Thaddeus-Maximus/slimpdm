"""
Operations: what the shop does to a part, and what each of those costs.

**The unit is an OPERATION.** A part number does not have "a time" or "a
tooling requirement"; the shop does things to it, and those things have
properties. `SC-0155` is laser-cut, deburred and bent; `SC-A013` is assembled
and tested; a part that acquired a hole late is reworked. Each is a line, and
each is something somebody could stand next to and describe.

**Time is the first property this reads, and deliberately not the only one it
could.** An operation is the right place to hang the tooling it needs, the
consumables it eats, the station it happens at, the qualification the operator
needs. None of that is implemented -- but the shape is an operation with
attributes rather than a bag of durations, so adding `tools:` or `consumes:`
later is a new attribute on an existing thing rather than a second file format
that has to be kept in step with this one.

To that end **an attribute this version does not know is carried, not
refused.** It lands in `Op.extra` and survives a read. Writing `tools: [press
brake]` today records the fact and changes no arithmetic; when something
consumes it, the data is already there. What IS validated strictly is the
attributes that are known, because a typo in `time` is a wrong number rather
than an ignored one.

```yaml
# ops/bench.yaml
- source: Thad
  kind: measured            # estimate | measured | actual
  taken: 2026-08-29
  notes: one operator, parts kitted, no fixture
  parts:
    SC-A013:
      rev: 5
      ops:
        - {op: assemble, time: 22 min}
        - {op: test, time: 5 min, role: electrical}
    SC-0155:
      rev: 5
      ops:
        - {op: bend, setup: 12 min, time: 45 s, tools: [press brake]}
```

**Every file in `ops/` is a LIST of STUDIES.** A study is one occasion of
observing -- who, when, and how they got the numbers. `kind` changes no
arithmetic and is the first thing you want to know when a figure surprises you:
`estimate` is somebody's judgement, `measured` is a stopwatch on a real one,
`actual` is what a whole job took divided by what came out of it.

**Several studies may cover one part, and the newest wins** -- on the same date,
a `measured` beats an `estimate`. That is the point, the same way several quotes
may price one part: you re-time a job and the new number takes over without
anybody deleting the old one.

**`rev:` belongs to the part and is required.** A part number is not something
you can build; a revision of one is. A time for V5 says nothing about a V6 that
added a weld, and a study that quietly kept applying across the bump is the
expensive kind of wrong.

**`setup` is once per BATCH, `time` is once per PIECE.** That split is what a
shop-time basis is for. Twelve brackets is one press-brake setup and twelve
bends, and a model that knows only minutes-per-part is wrong in whichever
direction you are asking about. It is also why time has a real quantity ladder
rather than multiplication: run time scales, setup does not.

**Not in the vault, deliberately.** An operation is not a revision. It changes
when a fixture arrives or an operator gets quicker, and freezing it write-once
would mean a new revision of a bracket every time the shop got better at making
it. These are ordinary editable files, read at the moment you ask -- the same
argument `quotes` makes about prices.

**A duration CARRIES ITS UNIT, which is why the attribute is `time` and not
`minutes`.** `time: 90 s` is ninety seconds; under a key called `minutes` that
same fact had to be written as `minutes: 90 s`, which reads like a typo, or
rounded to `1.5`, which throws away the granularity somebody actually measured
at. Naming the attribute after one of its units also invites `seconds: 90`,
which is not an attribute, lands in `Op.extra`, and leaves the operation
looking like it takes no time at all. `time` is the quantity; `s`, `min` and
`h` are how you say it.

Durations parse as `22`, `1.5 min`, `90 s`, `2 h`, `1h30m`. A BARE NUMBER IS
MINUTES, for the bench times already written that way. Minutes are canonical
internally; `hhmm` prints them back.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import NamedTuple, Optional

from . import paths

SUFFIXES = (".yaml", ".yml", ".json")
KINDS = ("estimate", "measured", "actual")
# `measured` and `actual` both come off a real job; an estimate is somebody's
# judgement. On the same date the real one wins, which is the only tie this
# has to break.
RANK = {"estimate": 0, "measured": 1, "actual": 1}

# Every unit that can appear in a duration, in minutes.
_UNITS = {"h": 60.0, "hr": 60.0, "hrs": 60.0, "hour": 60.0, "hours": 60.0,
          "m": 1.0, "min": 1.0, "mins": 1.0, "minute": 1.0, "minutes": 1.0,
          "s": 1 / 60.0, "sec": 1 / 60.0, "secs": 1 / 60.0,
          "second": 1 / 60.0, "seconds": 1 / 60.0}
_PART = re.compile(r"([\d.]+)\s*([a-z]*)", re.I)


def duration(raw, where: str = "") -> float:
    """
    A duration, in minutes. `22`, `1.5 min`, `90 s`, `2 h`, `1h30m`.

    Returns minutes because minutes are canonical internally; the ATTRIBUTE
    that holds one of these is `time`, so that the unit lives in the value
    where it belongs. See the module docstring.

    A bare number is MINUTES, because that is what somebody writing down a bench
    time means by `22`. Refuses rather than guesses on anything else: a unit
    this does not know is a typo, and reading `2 hrs` as two minutes would be
    wrong by a factor of sixty in the direction nobody checks.
    """
    if raw is None or raw == "":
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip().lower()
    if not text:
        return 0.0
    total, seen = 0.0, False
    for value, unit in _PART.findall(text):
        try:
            n = float(value)
        except ValueError:
            raise ValueError(f"{where}: {raw!r} is not a duration")
        if unit == "":
            total += n            # bare number: minutes
        elif unit in _UNITS:
            total += n * _UNITS[unit]
        else:
            raise ValueError(
                f"{where}: {raw!r} -- {unit!r} is not a unit of time. Use h, "
                "min or s, or a bare number for minutes.")
        seen = True
    if not seen:
        raise ValueError(f"{where}: {raw!r} is not a duration")
    return total


def hhmm(mins: Optional[float]) -> str:
    """`H:MM` for anything over an hour, `N min` under it. None -> '--'."""
    if mins is None:
        return "--"
    if mins < 60:
        return f"{mins:.4g} min"
    h, m = divmod(int(round(mins)), 60)
    return f"{h}:{m:02d}"


# The attributes this version reads. Everything else on an operation is kept in
# `Op.extra` -- see the module docstring: an unknown attribute is a fact nobody
# consumes yet, not a mistake.
KNOWN = {"op", "setup", "time", "role", "notes"}


class Op(NamedTuple):
    """
    One operation on one part.

    `setup` is per batch and `each` per piece -- the two halves of what it costs
    in time. `extra` is every other attribute as written: tooling, consumables,
    a station, whatever somebody recorded. Nothing reads it yet and it is not
    lost.
    """

    op: str
    setup: float      # minutes, once per batch
    each: float       # minutes, per piece
    role: str
    notes: str
    extra: dict       # attributes this version does not consume

    def total(self, qty: float) -> float:
        """What this operation costs a build of `qty`, setup included."""
        return self.setup + self.each * qty


class Study(NamedTuple):
    source: str       # who says so
    kind: str
    taken: Optional[date]
    notes: str
    file: str

    def describe(self) -> str:
        when = self.taken.isoformat() if self.taken else "undated"
        return f"{self.source or self.file} ({self.kind} · {when})"

    def rank(self) -> tuple:
        """Newest wins; a real timing beats an estimate on the same day."""
        return (self.taken or date.min, RANK.get(self.kind, 0))


class Applied(NamedTuple):
    """The operations that apply to one (part, revision), and where from."""

    pn: str
    rev: int
    ops: list
    study: Study

    def setup(self) -> float:
        return sum(o.setup for o in self.ops)

    def each(self) -> float:
        return sum(o.each for o in self.ops)

    def total(self, qty: float) -> float:
        return sum(o.total(qty) for o in self.ops)


def ops_dir(directory: Optional[Path] = None) -> Path:
    return Path(directory) if directory else paths.repo_root() / "ops"


def ops_files(directory: Optional[Path] = None) -> list:
    """
    Every operations file in `ops/`, in a stable order.

    Beside `quotes.quote_files` and for the same reason: something outside this
    module has to know which files a page was built from, or editing one is a
    change you watch the browser ignore. See `server.PAGE_INPUTS`.
    """
    d = ops_dir(directory)
    if not d.is_dir():
        return []
    return [f for f in sorted(d.iterdir())
            if f.is_file() and f.suffix.lower() in SUFFIXES
            and not f.name.startswith(".")]


def _norm_date(raw, where: str) -> Optional[date]:
    if raw in (None, ""):
        return None
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError:
        raise ValueError(f"{where}: `taken` is {raw!r}; use YYYY-MM-DD")


def _norm_revs(spec: dict, where: str) -> frozenset:
    """
    `rev: 5` or `rev: [4, 5]` -> a frozenset. Required; there is no default.

    Same rule as a quote, for the same reason: a revision was bumped because
    something changed, and a study that goes on applying across the bump is
    timing a part nobody is making.
    """
    raw = spec.get("rev")
    if raw in (None, ""):
        raise ValueError(
            f"{where}: no `rev`. A part number is not something you can build; "
            "a revision of one is. Say which this was timed against.")
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out = set()
    for r in items:
        try:
            n = int(str(r).strip())
        except (TypeError, ValueError):
            raise ValueError(f"{where}: rev {r!r} is not a number")
        if n <= 0:
            raise ValueError(f"{where}: rev {r!r} is not a revision")
        out.add(n)
    return frozenset(out)


def _norm_ops(spec: dict, where: str) -> list:
    raw = spec.get("ops")
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{where}: `ops` must be a non-empty list -- a part "
                         "with no operations has no time, which is different "
                         "from a time of zero")
    out = []
    for i, item in enumerate(raw, 1):
        seat = f"{where} op[{i}]"
        if not isinstance(item, dict):
            raise ValueError(f"{seat}: each operation is a mapping")
        name = str(item.get("op") or "").strip()
        if not name:
            raise ValueError(f"{seat}: needs an `op` -- what was done")
        for dead in ("minutes", "seconds", "hours", "mins", "secs"):
            if dead in item:
                raise ValueError(
                    f"{seat}: `{dead}` is not an attribute. The per-piece "
                    f"duration is `time`, and it carries its own unit -- "
                    f"`time: {item[dead]} "
                    f"{'min' if dead.startswith('m') else dead[0]}`. See ops.py.")
        setup = duration(item.get("setup"), seat + " setup")
        each = duration(item.get("time"), seat + " time")
        if setup == 0 and each == 0:
            raise ValueError(f"{seat}: no `time` and no `setup`; an "
                             "operation that takes no time is not one")
        out.append(Op(name, setup, each, str(item.get("role") or ""),
                      str(item.get("notes") or ""),
                      {k: v for k, v in item.items() if k not in KNOWN}))
    return out


def _loader():
    """
    A SafeLoader that REFUSES a repeated key instead of keeping the last.

    YAML's own rule is that the last one wins, silently, and that is the one
    mistake in this file format that costs you a number rather than an error:

        SC-A033:
          rev: 1
          ops:            # <- this one is thrown away without a word
          ops:
            - {op: assemble, time: 3 m}

    An editor who meant to add an operation and left the old block above it
    gets a study with half the work in it and nothing to read that says so.
    Every other typo here already refuses -- an unknown duration unit, a
    missing `rev`, an operation with no time -- so this one does too.
    """
    import yaml

    class Strict(yaml.SafeLoader):
        pass

    def mapping(loader, node, deep=False):
        seen = set()
        for k, _v in node.value:
            key = loader.construct_object(k, deep=deep)
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None,
                    f"`{key}` is set twice in the same block; YAML keeps the "
                    "last one and throws the first away silently",
                    k.start_mark)
            seen.add(key)
        return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)

    Strict.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, 
        lambda l, n: mapping(l, n))
    return Strict


def read(text: str, name: str) -> tuple:
    """([(pn, revs, ops, Study)], [problem, ...]) for one FILE of studies."""
    import yaml

    problems = []
    try:
        doc = yaml.load(text, _loader())
    except Exception as exc:
        return [], [f"{name}: will not parse ({exc})"]
    if doc is None:
        return [], []
    if not isinstance(doc, list):
        return [], [f"{name}: a times file is a LIST of studies -- see times.py"]

    out = []
    for pos, item in enumerate(doc, 1):
        seat = name if len(doc) < 2 else f"{name} #{pos}"
        if not isinstance(item, dict):
            problems.append(f"{seat}: each study is a mapping")
            continue
        kind = str(item.get("kind") or "estimate").strip().lower()
        if kind not in KINDS:
            problems.append(f"{seat}: `kind` is {kind!r}; one of "
                            + ", ".join(KINDS))
            continue
        try:
            when = _norm_date(item.get("taken"), seat)
        except ValueError as exc:
            problems.append(str(exc))
            continue
        study = Study(str(item.get("source") or ""), kind, when,
                      str(item.get("notes") or ""), name)

        parts = item.get("parts")
        if not isinstance(parts, dict) or not parts:
            problems.append(f"{seat}: no `parts` -- a study with nothing in it "
                            "records nothing")
            continue
        for pn, spec in parts.items():
            where = f"{seat}:{pn}"
            if not isinstance(spec, dict):
                problems.append(f"{where}: expected a mapping with `rev` and `ops`")
                continue
            try:
                revs = _norm_revs(spec, where)
                ops = _norm_ops(spec, where)
            except ValueError as exc:
                problems.append(str(exc))
                continue
            out.append((str(pn).strip(), revs, ops, study))
    return out, problems


def load(directory: Optional[Path] = None) -> tuple:
    """
    `({(pn, rev): [Applied, ...]}, [problem, ...])` for every file in `ops/`.

    Every study that covers a (part, revision) is kept, newest first -- `for`
    picks, and the pages that want to say "re-timed in August, was an estimate
    in June" have the older one to say it with.
    """
    d = ops_dir(directory)
    index: dict = {}
    problems: list = []
    if not d.is_dir():
        return index, problems
    for f in sorted(d.iterdir()):
        if f.suffix.lower() not in SUFFIXES or f.name.startswith("."):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"{f.name}: unreadable ({exc})")
            continue
        rows, probs = read(text, f.name)
        problems.extend(probs)
        for pn, revs, ops, study in rows:
            for rev in revs:
                index.setdefault((pn, rev), []).append(Applied(pn, rev, ops, study))
    for key in index:
        index[key].sort(key=lambda t: t.study.rank(), reverse=True)
    return index, problems


def for_part(index: dict, pn: str, rev) -> Optional[Applied]:
    """The study that applies, or None. Newest wins; see `Study.rank`."""
    try:
        r = int(str(rev).strip())
    except (TypeError, ValueError):
        return None
    got = index.get((pn, r))
    return got[0] if got else None


def each_minutes(index: dict):
    """
    A `rollup` value function: per-piece minutes for one record, or None.

    Setup is deliberately NOT in here. A rollup multiplies a per-unit figure by
    the quantity, and setup does not scale with quantity -- it is once per batch
    however many you make. `setup_minutes` totals it separately, once per part
    number, which is what "per batch" means for a build.
    """
    def value(rec: dict):
        t = for_part(index, rec.get("pn"), rec.get("rev"))
        return None if t is None else t.each()
    return value


def fold(node) -> dict:
    """
    `{pn: (pieces, own minutes)}` over EVERY node, the root included.

    Not `rollup.flatten`: that folds leaf part numbers, which is the right
    question for weight and the wrong one here. An assembly's own time is work
    it does itself -- for SC-A013 at a build of ten it was 270 of the 277.5
    minutes -- and a contributors table built from leaves omits exactly the
    line that dominates. Own only, never rolled, or a parent would be counted
    once for itself and again inside its ancestors.
    """
    out: dict = {}
    def walk(n):
        pieces, mins = out.get(n.pn, (0.0, None))
        pieces += n.qty
        if n.own is not None:
            mins = (mins or 0.0) + n.own
        out[n.pn] = (pieces, mins)
        for c in n.children:
            walk(c)
    walk(node)
    return out


def setup_minutes(index: dict, folded: dict) -> tuple:
    """
    `(total, [(pn, minutes), ...])` of setup over the distinct parts of a build.

    `folded` is `rollup.flatten(node)` -- part number to (qty, value). Setup is
    counted ONCE per part number no matter how many places the tree reaches it
    or how many pieces are wanted, because one press-brake setup makes all of
    them. That is the whole difference between setup and run time.
    """
    rows = []
    for pn in folded:
        for (p, _rev), got in index.items():
            if p == pn and got and got[0].setup():
                rows.append((pn, got[0].setup()))
                break
    rows.sort(key=lambda r: r[1], reverse=True)
    return sum(m for _pn, m in rows), rows


def by_op(index: dict, folded: dict) -> list:
    """
    `[(op, minutes)]` biggest first -- where the time goes, by kind of work.

    Setup once per part number, run time times the pieces. `folded` already
    counts pieces for the WHOLE BUILD, so the build quantity must not be
    applied again here -- doing so reported shares of 760%, which is the useful
    kind of wrong because it cannot be mistaken for a plausible number.
    """
    tally: dict = {}
    for pn, (q, _v) in folded.items():
        t = None
        for (p, _rev), got in index.items():
            if p == pn and got:
                t = got[0]
                break
        if t is None:
            continue
        for o in t.ops:
            tally[o.op] = tally.get(o.op, 0.0) + o.setup + o.each * q
    return sorted(tally.items(), key=lambda kv: kv[1], reverse=True)
