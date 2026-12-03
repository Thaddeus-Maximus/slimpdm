"""
The operations, as functions. The ONLY place they are orchestrated.

`cli.py` parses arguments and calls in here. `server.py` handles requests and
calls in here. Neither contains logic the other lacks, so neither can become
the untested path -- which is the whole reason this module exists rather than
the web shelling out to the command line, or duplicating what `cli` decides.

What lives here is the deciding: resolving a build spec to its sources and
output, working out whether recovery is on, choosing the index-and-artifacts
path or the artifacts-only one. What lives in `export` / `derive` / `compare` /
`merge` / `fetch` / `site` is the doing.

Every function returns an exit code with the same meaning the CLI has always
given it: 0 fine, 1 finished with problems, 2 refused to start.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

from . import paths


class Refused(Exception):
    """The request was not actionable. Carries the message a user should see."""


def resolve_targets(
    targets: Optional[Iterable[str]] = None,
    out: Optional[str] = None,
) -> tuple:
    """
    (sources, output, spec) from what was asked for.

    A build spec is recognized by extension -- CAD is `.SLDASM`/`.SLDPRT`, so
    there is nothing to disambiguate. Raises `Refused` rather than printing,
    because one caller wants a message on stdout and the other wants it in a
    response body.
    """
    from . import spec as specmod

    targets = [str(t) for t in (targets or [])]
    found = [t for t in targets if specmod.looks_like_spec(t)]
    s = None
    if found:
        if len(found) > 1 or len(targets) > 1:
            raise Refused("give ONE build spec, or a list of CAD files -- not both")
        s = specmod.load(found[0])       # raises with a readable message
        targets = [str(p) for p in s.sources]
        out = out or s.output            # an explicit -o still wins
    if not targets:
        raise Refused("nothing to compile: name a build spec or one or more CAD files")
    if not out:
        raise Refused("no output directory: pass -o <dir>, or compile a build spec")
    return targets, out, s


def recovery_dirs(recover: Optional[str] = None, recover_released: bool = False) -> list:
    """
    Where to look for already-released artifacts.

    Regeneration is the default. Reusing a RELEASED artifact is correct only
    when the CAD being compiled is the generation that was released -- a
    once-ever job -- so it is opt-in.
    """
    from . import derive

    if recover:
        return recover.split(",")
    return derive.DEFAULT_RECOVER if recover_released else []


def compile(
    targets: Optional[Iterable[str]] = None,
    out: Optional[str] = None,
    derive_only: bool = False,
    no_derive: bool = False,
    recover: Optional[str] = None,
    recover_released: bool = False,
    only: Optional[str] = None,
    stamp: Optional[str] = None,
    released_date: Optional[str] = None,
    watermark: Optional[str] = None,
    limit: Optional[int] = None,
    dry_run: bool = False,
    build_site: bool = True,
    children: Optional[bool] = None,
    drawing_package: Optional[bool] = None,
) -> int:
    """
    CAD -> a staging directory: index, BOM, and STEP/PDF/DXF/PNG.

    `children` overrides the spec's `children:` key; None leaves it alone.
    `drawing_package` likewise overrides `drawing-package:` -- write <name>.drawings.pdf.
    """
    from . import titleblock

    # Normalized here, at the one point both front ends pass through, so a bad
    # date fails before SolidWorks opens rather than an hour in. Refused rather
    # than guessed: a misparsed date prints a wrong release date onto every
    # drawing in the build and nothing downstream would question it.
    try:
        marks = titleblock.Stamp.build(by=stamp or "", on=released_date or "",
                                       watermark=watermark or "")
    except ValueError as exc:
        raise Refused(str(exc)) from None
    print(f"title block: {marks.describe()}")

    sources, outdir, s = resolve_targets(targets, out)
    if s is not None:
        print(f"{s.path.name}: {s.name} <- {len(sources)} sources")
    if children is None:
        children = s.children if s is not None else True
    if drawing_package is None:
        drawing_package = s.drawing_package if s is not None else False
    packet_name = s.name if s is not None else None

    roles = set(only.split(",")) if only else None
    recover_dirs = recovery_dirs(recover, recover_released)

    packet = drawing_package and not dry_run and not no_derive
    # The site is held back when a packet is wanted, so the page it writes can
    # link a file that exists rather than one that is about to.
    rc = _compile(sources, outdir, derive_only=derive_only, no_derive=no_derive,
                  recover_dirs=recover_dirs, roles=roles, marks=marks,
                  dry_run=dry_run, limit=limit,
                  build_site=build_site and not packet, children=children)
    if rc == 2 or not packet:
        return rc

    # After the artifacts, from the artifacts: the packet is the PDFs already
    # on disk, concatenated. Made even when the compile reported problems -- a
    # build with one failed drawing still has seventy good ones to read -- but
    # a failure here never changes the compile's exit code, since every file
    # it is made from is already written.
    from . import drawings as drawingsmod

    print()
    try:
        drawingsmod.combine(outdir, packet_name)
    except Exception as exc:
        print(f"drawings pdf failed: {type(exc).__name__}: {exc}")
    if build_site and not derive_only:
        from . import site as _site

        print()
        try:
            _site.run(str(outdir))
        except Exception as exc:
            print(f"site generation failed: {type(exc).__name__}: {exc}")
    return rc


def _compile(sources, outdir, *, derive_only, no_derive, recover_dirs, roles,
             marks, dry_run, limit, build_site, children) -> int:
    from . import derive as derivemod, export

    if derive_only:
        # Resume: the index is already there, only the artifacts are missing.
        # This is the one path that still works over the staging copies,
        # because the originals may no longer be at hand.
        return derivemod.run(
            outdir,
            recover_dirs=recover_dirs,
            only=roles,
            stamp=marks,
            dry_run=dry_run,
            limit=limit,
        )
    return export.run(
        sources,
        outdir,
        dry_run=dry_run,
        derive=not no_derive,
        recover_dirs=recover_dirs,
        only=roles,
        stamp=marks,
        build_site=build_site,
        children=children,
    )


def drawings(directory: str, name: Optional[str] = None) -> int:
    """Every drawing PDF in a build directory, in one file. See drawings.py."""
    from . import drawings as drawingsmod

    return 0 if drawingsmod.combine(directory, name) else 1


def compare(directory: str) -> int:
    from . import compare as cmp

    return cmp.run(directory)


def merge(
    directory: str,
    dry_run: bool = False,
    note: str = "",
    patch_name: str = "",
    select: str = "",
) -> int:
    from . import merge as mergemod

    return mergemod.run(
        directory,
        dry_run=dry_run,
        note=note,
        patch_name=patch_name,
        select=select,
    )


def fetch(target: str, into: str, open_sw: bool = False) -> int:
    from . import fetch as fetchmod

    return fetchmod.run(target, into, open_sw=open_sw)


def fetch_patch(name: str, into: str = "", all_revs: bool = False) -> int:
    """The working state as of a patch -- it and all its priors. tmp/<name>."""
    from . import fetch as fetchmod

    return fetchmod.run_patch(name, into, all_revs=all_revs)


def kicad(project: str, out: str = "", name: str = "") -> int:
    """Zip a KiCAD project into a staging directory as a part."""
    from . import kicad as kicadmod

    return kicadmod.run(project, out, name)


def bom_pn(files, set_to: str = "", only=None, apply: bool = False,
           cad_dir=None) -> int:
    from . import bompn

    return bompn.run(list(files), set_to=set_to, only=only, apply=apply,
                     cad_dir=cad_dir)


def kit(definition: str, out: str = "", name: str = "") -> int:
    from . import kit as kitmod

    return kitmod.run(definition, out, name)


def vault_lookup():
    """
    `(pn, rev) -> record` over the resolved vault, falling back to the latest.

    One place, because every roll-up needs it and each one writing its own
    would mean each one deciding differently what an unpinned reference means.
    """
    from . import vault as vaultmod

    byname: dict = {}
    for (pn, rev), r in vaultmod.resolve().items():
        byname[(pn, str(rev))] = r.record
        cur = byname.get((pn, None))
        if cur is None or (rev or 0) >= (_int(cur.get("rev")) or 0):
            byname[(pn, None)] = r.record

    def lookup(pn, rev):
        return byname.get((pn, str(rev))) or byname.get((pn, None))

    return lookup


def _int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def vault_parts() -> dict:
    """
    {pn: (latest rev, is an assembly)} for the whole vault, newest revision won.

    What the quote pages need to know about the vault and nothing more: which
    part numbers exist, so a part number can be a link rather than text, and
    which of them are assemblies, so "nobody has quoted this" is not said about
    something you make rather than buy.
    """
    from . import vault as vaultmod

    out: dict = {}
    for (pn, rev), r in vaultmod.resolve().items():
        best, _asm = out.get(pn, (None, False))
        if best is None or (_int(rev) or 0) >= (_int(best) or 0):
            out[pn] = (rev, bool(r.record.get("bom")))
    return out


def part_descriptions() -> dict:
    """
    {pn: description} for the whole vault, newest revision won.

    A part number is a handle, not a name. `SC-0298` and `SC-0928` are one
    keystroke apart and a page listing thirty of them asks you to know all
    thirty by heart -- so every table that lists parts carries the description
    beside the number, and this is where all of them get it.

    Separate from `vault_parts` rather than a third element in its tuple:
    callers unpack that one as `(rev, is_asm)`, and a description is wanted by
    pages that do not care which revision is current. `resolve` is cached, so
    asking for both costs one scan.

    A part with no DESCRIPTION property gets "" rather than being left out --
    the caller wants a cell either way, and the empty one is the honest answer.
    """
    from . import vault as vaultmod

    best: dict = {}
    out: dict = {}
    for (pn, rev), r in vaultmod.resolve().items():
        n = _int(rev) or 0
        if pn not in out or n >= best[pn]:
            best[pn] = n
            out[pn] = str(r.record.get("description") or "")
    return out


def part_configs() -> dict:
    """
    {pn: SolidWorks configuration} for the whole vault, newest revision won.

    Pricing needs it for one reason: a part cut to length usually says so in
    its number (`SC-0298-18FT`), but a few say it only in the configuration --
    `SC-0245` with `config: SC-0245-12FT`, which is twelve feet of wire rope
    however little its part number admits. `partnum.length_of` is where that
    is read; this is where the configurations come from.

    Cheap, and cached underneath: `resolve` has already been walked by
    anything that got far enough to ask about a price.
    """
    best: dict = {}
    out: dict = {}
    from . import vault as vaultmod

    for (pn, rev), r in vaultmod.resolve().items():
        n = _int(rev) or 0
        if pn not in out or n >= best[pn]:
            best[pn] = n
            out[pn] = str(r.record.get("config") or "")
    return out


def weigh(pn: str, rev=None):
    """A rolled-up weight tree for one part number, out of the vault."""
    from . import rollup as rollupmod

    lookup = vault_lookup()
    rec = lookup(pn, rev)
    if rec is None:
        raise Refused(f"{pn}: not in the vault")
    return rollupmod.rollup(pn, rev if rev is not None else rec.get("rev"), lookup)


def price(pn: str, rev=None, qty: float = 1.0, as_of=None):
    """
    (node, costing, offers, lots, problems) for a build of `qty`.

    `costing` is a `quotes.Costing`: the lines, the total, the sets bought
    whole, and the three kinds of gap that make it a lower bound. `as_of`
    prices against the quotes that were live on a given day rather than
    today's.

    `lots` is every set on file, not just the ones this build buys -- those are
    `costing.lots`. A front end wants both: what was bought, and what was
    available and passed over.
    """
    from datetime import date as _date

    from . import quotes as quotesmod

    # Normalized HERE, at the one point both front ends pass through, so a bad
    # date fails the same way in a form and on a command line -- and refused
    # rather than ignored, because silently pricing against today when you
    # asked for June is a wrong answer that looks like a right one.
    if isinstance(as_of, str):
        as_of = as_of.strip()
        if as_of:
            try:
                as_of = _date.fromisoformat(as_of)
            except ValueError:
                raise Refused(f"as-of date {as_of!r} is not YYYY-MM-DD") from None
        else:
            as_of = None

    node = weigh(pn, rev)
    offers, lots, problems = quotesmod.load()
    costing = quotesmod.cost(node, qty, offers, as_of=as_of,
                             configs=part_configs(), lots=lots)
    return node, costing, offers, lots, problems


def time_for(pn: str, rev=None, qty: float = 1.0):
    """
    `(node, index, problems, folded)` for a shop-time breakdown.

    `folded` is `ops.fold` -- every node including the root, own time
    only. See there for why it is not `rollup.flatten`.

    The node is walked ADDITIVELY -- an assembly's own time is work on top of
    its children's, not a decomposition of it. See rollup.COMBINE.
    """
    from . import rollup as rollupmod, ops as opsmod

    lookup = vault_lookup()
    rec = lookup(pn, rev)
    if rec is None:
        raise Refused(f"{pn}: not in the vault"
                      + (f" at V{rev}" if rev is not None else ""))
    index, problems = opsmod.load()
    node = rollupmod.rollup(pn, rev if rev is not None else rec.get("rev"),
                            lookup, value=opsmod.each_minutes(index),
                            qty=qty, combine="additive")
    return node, index, problems, opsmod.fold(node)


def patches() -> list:
    """Patch names, newest last -- what the front ends offer to fetch."""
    from . import vault as vaultmod

    return [p.name for p in vaultmod.patch_dirs(paths.vault_dir())]


def site(directory: str, out: Optional[str] = None, thumb: int = 400,
         open_browser: bool = False, rethumb: bool = False) -> int:
    from . import site as sitemod

    return sitemod.run(directory, out=out, thumb=thumb,
                       open_browser=open_browser, rethumb=rethumb)


def publish(directory: str, out: str = "", link_base: str = "",
            copy: str = "", thumb: int = 400, start: str = "",
            rethumb: bool = False) -> int:
    from . import publish as publishmod

    return publishmod.run(directory, out=out, link_base=link_base,
                          copy=copy, thumb=thumb, start=start,
                          rethumb=rethumb)


# -- opening the working copy ----------------------------------------------

# Extensions a front end may ask to open. This hands a path to whatever the
# shell has registered for it, so it is a whitelist and not a filter: the tree
# also holds YAML, zips and PDFs, and "open anything in the project" is a far
# larger thing to offer than "open the CAD this record came from".
OPENABLE = {".sldprt", ".sldasm", ".slddrw"}


class Ambiguous(Refused):
    """
    That filename names more than one file in the working set.

    A `Refused` that carries the candidates, because this one is a QUESTION
    rather than a failure: two generations each holding `SC-0250.SLDPRT` is
    the ordinary shape of a tree that has shipped once, and a front end with a
    screen should ask rather than report. The message is still a complete
    answer on its own, for a caller that has nowhere to ask.
    """

    def __init__(self, name: str, candidates: list):
        self.name = name
        self.candidates = list(candidates)
        where = ", ".join(rel(p) for p in self.candidates)
        super().__init__(f"{len(self.candidates)} files called {name}: {where}. "
                         "Say which one; a record names a file, not which "
                         "generation of it")


def rel(p: Path) -> str:
    """A path as the project names it, for anything a person reads."""
    try:
        return p.relative_to(paths.repo_root()).as_posix()
    except ValueError:
        return p.as_posix()


def working_copies(name: str) -> list:
    """
    Every file in the working tree called `name`, wherever it lives.

    A record names its source by FILENAME -- `HHCS.SLDPRT`, not a path --
    because one file backs several part numbers and the vault stores it under
    none of its own names. Which directory holds the CAD is the project's
    business and changes as generations come and go, the same reason build
    specs are found by content rather than in a list of blessed folders, so
    this searches everything except the tool's own output.

    Skipping `build/` and `vault/` is the point rather than an optimization.
    Both hold a copy of this exact filename, and an editor pointed at either
    one is an afternoon of work that nothing will ever compile: the staging
    copy is overwritten by the next compile, and the vault's is write-once.
    """
    root = paths.repo_root()
    want = name.casefold()
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in OUTPUT_DIRS and not d.startswith(".")]
        for f in filenames:
            if f.casefold() == want:
                out.append(Path(dirpath) / f)
    return sorted(out)


def open_working(name: str, choose: str = "") -> Path:
    """
    Open the editable copy of a document in whatever opens it, and say which.

    Deliberately the shell association -- what a double-click does -- and not
    COM. `solidworks.SolidWorks` is a batch session: it closes what it opened,
    suppresses dialogs, and turns external-reference loading off for the
    duration. Every one of those is right for a compile and wrong for a person
    about to edit the file, and the session ending would take their document
    with it. The association also lands in the seat that is already running,
    which is the one they are looking at.

    Two files of that name raises `Ambiguous`, which carries them. It is never
    guessed: picking one means opening the wrong generation, and the whole
    point of a key on the part page is that you get the file you are reading
    about. `choose` answers it, and is checked AGAINST THE SEARCH RESULT
    rather than joined onto the root -- the only paths this can ever open are
    ones it found itself, so a `choose` from a form is a selection and not an
    instruction.
    """
    name = (name or "").strip()
    if not name or Path(name).name != name:
        raise Refused("a filename is what a record carries, not a path")
    if Path(name).suffix.lower() not in OPENABLE:
        raise Refused(f"{name}: only {', '.join(sorted(OPENABLE))} are opened this "
                      "way -- everything else in the tree is data, not a document")
    found = working_copies(name)
    if not found:
        raise Refused(
            f"no {name} in the working set of {paths.label()}. This opens the file "
            "you edit; the vault's copy is frozen, and named after the revision "
            "rather than after the document")
    choose = (choose or "").strip().replace("\\", "/")
    if choose:
        target = next((p for p in found if rel(p) == choose), None)
        if target is None:
            raise Refused(f"{choose} is not one of the files called {name}. It may "
                          "have been renamed since you were asked")
    elif len(found) > 1:
        raise Ambiguous(name, found)
    else:
        target = found[0]
    # os.startfile is Windows-only and absent elsewhere -- so is SolidWorks.
    starter = getattr(os, "startfile", None)
    if starter is None:
        raise Refused("opening a document in its application needs Windows")
    starter(str(target))
    return target


# -- discovery, for a UI that has to offer choices --------------------------

def builds() -> list:
    """Staging directories under build/ that look compiled."""
    b = paths.build_dir()
    if not b.is_dir():
        return []
    from . import store

    out = []
    for d in sorted(b.iterdir()):
        if not d.is_dir():
            continue
        if store.find_index(d, "EXPORT"):
            out.append(d)
    return out


# Directories that hold the tool's OWN output. A staging directory is full of
# `<pn>.yaml` records and `EXPORT.yaml`, and walking into it would list a
# hundred and seventy files that are not build specs. The same set is what
# separates the working copy of a document from the staged and frozen ones --
# every walk over "the project's own files" skips exactly these.
OUTPUT_DIRS = {"build", "vault", "tmp", "quotes", "kits", "vendors",
               "__pycache__", ".git"}
NOT_SPEC_NAMES = {"export.yaml", "patch.yaml", "manifest.yaml",
                  "derive-manifest.yaml", "slimpdm.config.yaml",
                  "slimpdm.config.yml", "slimpdm.yaml"}


def is_spec(p: Path) -> bool:
    """
    Does this YAML file declare a build?

    By CONTENT -- a `sources:` list -- not by where it lives or what it is
    called. Naming it `*.build.yaml` is the convention and reads well, but a
    spec is a spec because of what is in it, and a rule that says otherwise
    means a file that works from the command line is invisible in the browser.
    """
    import yaml

    if p.suffix.lower() not in (".yaml", ".yml") or p.name.lower() in NOT_SPEC_NAMES:
        return False
    try:
        if p.stat().st_size > 64 * 1024:
            return False        # a spec is a short list; anything huge is not one
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(data, dict) and bool(data.get("sources"))


def specs() -> list:
    """
    Every build spec in the project, wherever it lives.

    Walks the whole tree rather than a list of blessed directories. Which
    folders hold CAD is the project's business and changes as generations come
    and go; a front end that only shows specs from the two names someone
    hardcoded is a front end that quietly hides your work.

    The tool's own output directories are skipped -- see OUTPUT_DIRS -- and
    everything else is decided by reading the file.
    """
    root = paths.repo_root()
    out = []
    for p in root.rglob("*.y*ml"):
        rel = p.relative_to(root)
        if any(part in OUTPUT_DIRS or part.startswith(".") for part in rel.parts[:-1]):
            continue
        if is_spec(p):
            out.append(p)
    return sorted(out, key=lambda q: (q.parent.as_posix(), q.name))


def vault_ready() -> bool:
    from . import vault

    return bool(vault.patch_dirs())
