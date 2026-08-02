"""
The vault, as an ordered series of PATCHES.

```
vault/
  2026AUG01-0912-v5-seed/
    PATCH.yaml
    SC-0002.V5.yaml      SC-0002.V5.SLDPRT   SC-0002.V5.step ...
  2026SEP14-1030-drive-cluster/
    PATCH.yaml
    SC-0014.V6.yaml      SC-0014.V6.SLDPRT   ...
```

A patch is what one `merge` froze: the revisions that changed, together, with a
note saying why. Nothing else moves. Directories are TIMESTAMPED rather than
numbered -- parts carry revisions, the vault does not, and `0001/0002` would
imply the vault itself was versioned. `resolve()` walks the patches in order and
reports where each `(pn, rev)` lives, which is how `fetch` and `compare` find a
blob.

**Why patches rather than one flat directory.**

  - A flat vault records revisions but not *events*. 175 revisions frozen in one
    act left no trace of that act -- no description, no grouping, nothing to say
    "V6 was these twelve changes". `ls` on a patch answers that directly, which
    is the point: this is meant to be diagnosable by hand.
  - **Redlines survive.** A redline overwrites a frozen revision, and in a flat
    vault the previous content is gone -- recoverable only from git. As a patch
    it is a later directory carrying the same `(pn, rev)`, and the one it
    replaced is still sitting there. `resolve()` takes the last writer;
    `superseded()` lists what was displaced. That is the difference between a
    guarantee that "breaks" on redline and one that simply records it.
  - **git is redundancy, not machinery.** Nothing here reads git, and this must
    work without it. "git already stores history" is a reason to keep history
    in the vault, not a reason to skip it.

**Files keep their `<pn>.V<n>` name inside a patch**, even though the patch
could carry the revision. A patch directory that needs a manifest read before
you can tell what its files are is not hand-diagnosable, which was the whole
motivation; and it keeps `resolve()` able to locate a blob without parsing
anything. The cost is a redundant suffix, which is cheap.

**Only real changes belong in a patch.** SolidWorks rewrites a document
completely on every save, so byte equality cannot decide that -- the human's
`REV` bump is the signal of intent, and `compare` already refuses to merge
changed content that did not get one.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple, Optional

from . import paths, store

# `2026AUG01-1355` or `2026AUG01-1355-drive-cluster`.
#
# Timestamped, not numbered: a patch is when something was frozen, not a
# release number. PARTS carry revisions; the vault does not, and a sequence
# like 0001/0002 quietly implies otherwise.
PATCH_DIR = re.compile(r"^(?P<ts>\d{4}[A-Za-z]{3}\d{2}-\d{4})(?:-(?P<name>.+))?$")
PATCH_TS = "%Y%b%d-%H%M"
VERSIONED = re.compile(r"^(?P<pn>.+)\.V(?P<rev>\d+)$", re.IGNORECASE)
PATCH_FILE = "PATCH"


def patch_time(name: str):
    """
    The datetime a patch directory names, or None.

    **Never sort these as strings.** `YYYYMONDD` puts AUG before DEC before
    FEB, so a lexical sort silently reorders patches the first time the vault
    crosses a month -- and patch order is what decides which revision of a
    redlined part wins. Parse, then sort.
    """
    m = PATCH_DIR.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group("ts").upper(), PATCH_TS.upper().replace("%B", "%b"))
    except ValueError:
        try:
            return datetime.strptime(m.group("ts"), PATCH_TS)
        except ValueError:
            return None


class Rev(NamedTuple):
    pn: str
    rev: int
    patch: Path       # the patch directory it lives in
    stem: str         # "SC-0002.V5"
    record: dict


def patch_dirs(vault: Optional[Path] = None) -> list:
    """Every patch, oldest first -- ordered by the timestamp it names."""
    v = vault or paths.vault_dir()
    if not v.is_dir():
        return []
    out = []
    for p in v.iterdir():
        if not p.is_dir():
            continue
        t = patch_time(p.name)
        if t is not None:
            out.append((t, p.name, p))
    return [p for _, _, p in sorted(out)]


def patch_meta(patch: Path) -> dict:
    p = store.find_index(patch, PATCH_FILE)
    if p is None:
        return {}
    try:
        return store.read_index(p)
    except Exception:
        return {}


def _scan(patch: Path):
    for p in store.iter_indexes(patch):
        if p.stem == PATCH_FILE:
            continue
        m = VERSIONED.match(p.stem)
        if not m:
            continue
        try:
            rec = store.read_index(p)
        except Exception:
            continue
        if isinstance(rec, dict) and rec.get("pn"):
            yield Rev(rec["pn"], int(m.group("rev")), patch, p.stem, rec)


_CACHE: dict = {}


def _fingerprint(vault: Path) -> tuple:
    """Patch names and mtimes -- cheap to compute, changes when a patch lands."""
    return tuple(
        (p.name, p.stat().st_mtime_ns) for p in patch_dirs(vault)
    )


def resolve(vault: Optional[Path] = None) -> dict:
    """
    {(pn, rev): Rev} for the whole vault, later patches winning.

    A redline is exactly the case where two patches carry one `(pn, rev)`; the
    winner is the later, and `superseded` reports the loser rather than losing
    it.

    **Cached**, because callers ask per part. `compare.classify` looks up one
    revision at a time, so an uncached scan makes comparing 174 staged parts
    against a 174-revision vault read 30,000 files -- measured at 62 seconds,
    against about one for the flat layout it replaced. The key is the patch
    names and their mtimes, so a merge writing a new patch invalidates it
    without anything having to remember to.
    """
    v = vault or paths.vault_dir()
    key = str(v)
    fp = _fingerprint(v)
    hit = _CACHE.get(key)
    if hit and hit[0] == fp:
        return hit[1]
    out: dict = {}
    for patch in patch_dirs(v):
        for r in _scan(patch):
            out[(r.pn, r.rev)] = r
    _CACHE[key] = (fp, out)
    return out


def snapshot(upto: str, vault: Optional[Path] = None, all_revs: bool = False) -> dict:
    """
    The vault as it stood the moment `upto` was merged.

    {(pn, rev): Rev} over the patches up to AND INCLUDING `upto`, later patches
    winning the same key exactly as `resolve` does -- and then, unless
    `all_revs`, only the highest revision of each part number survives.

    This is what "write a patch out" has to mean. A patch on its own is the
    delta: merging one revised bracket produces a patch holding one bracket,
    and a directory containing one bracket is not something you can open. The
    useful artifact is the working state at that moment, which is this patch
    stacked on every patch before it.

    Ordered by patch TIME, not by name -- see patch_time. AUG sorts before DEC
    which sorts before FEB, so a lexical cut would take a snapshot of the wrong
    set of patches and look entirely plausible doing it.
    """
    v = vault or paths.vault_dir()
    ordered = patch_dirs(v)
    names = [p.name for p in ordered]
    if upto not in names:
        raise KeyError(upto)
    cut = names.index(upto) + 1

    out: dict = {}
    for patch in ordered[:cut]:
        for r in _scan(patch):
            out[(r.pn, r.rev)] = r
    if all_revs:
        return out

    latest: dict = {}
    for (pn, rev), r in out.items():
        if pn not in latest or (rev or 0) > (latest[pn][0] or 0):
            latest[pn] = (rev, r)
    return {(pn, rev): r for pn, (rev, r) in latest.items()}


def superseded(vault: Optional[Path] = None) -> list:
    """Revisions displaced by a later patch -- i.e. what redlines replaced."""
    seen: dict = {}
    out = []
    for patch in patch_dirs(vault):
        for r in _scan(patch):
            if (r.pn, r.rev) in seen:
                out.append((seen[(r.pn, r.rev)], r))
            seen[(r.pn, r.rev)] = r
    return out


def find(pn: str, rev: int, vault: Optional[Path] = None) -> Optional[Rev]:
    return resolve(vault).get((pn, int(rev)))


def revs_of(pn: str, vault: Optional[Path] = None) -> list:
    return sorted(r for p, r in resolve(vault) if p == pn)


def blob(r: Rev, name: str) -> Path:
    """
    The frozen file for one of a revision's entries.

    Named for the part number and revision, not the source filename: HHCS.SLDPRT
    backs three part numbers, so the original name cannot identify a revision.
    `files[].name` keeps the original for `fetch` to restore.
    """
    return r.patch / f"{r.stem}{Path(name).suffix}"


def stamp(when=None) -> str:
    """`2026AUG01-1355`. Uppercased to match the CHECKED DATE convention."""
    return (when or datetime.now()).strftime(PATCH_TS).upper()


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:48] or "patch"


def new_patch(name: str = "", vault: Optional[Path] = None, when=None) -> Path:
    """
    Create the next patch directory, `<timestamp>[-<name>]`.

    Two merges inside one minute would collide, so the minute is nudged
    forward until the name is free rather than failing or, worse, merging into
    somebody else's patch.
    """
    v = vault or paths.vault_dir()
    t = when or datetime.now()
    while True:
        base = stamp(t)
        d = v / (f"{base}-{slug(name)}" if name else base)
        if not d.exists():
            d.mkdir(parents=True)
            return d
        t += timedelta(minutes=1)


def write_meta(patch: Path, name: str, note: str, entries: list, redline: bool = False) -> None:
    """
    PATCH.yaml -- what this patch is, in the form a person would want to read
    before deciding whether it is the one they are looking for.
    """
    store.write_index(
        patch / f"{PATCH_FILE}.yaml",
        {
            "patch": patch.name,
            "name": name,
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "note": note or "",
            **({"redline": True} if redline else {}),
            "revisions": [
                {"pn": pn, "rev": rev, "source": src} for pn, rev, src in sorted(entries)
            ],
        },
    )
