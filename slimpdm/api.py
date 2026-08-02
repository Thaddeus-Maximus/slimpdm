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
) -> int:
    """CAD -> a staging directory: index, BOM, and STEP/PDF/DXF/PNG."""
    from . import derive as derivemod, export, titleblock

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

    roles = set(only.split(",")) if only else None
    recover_dirs = recovery_dirs(recover, recover_released)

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
    )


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


def weigh(pn: str, rev=None):
    """A rolled-up weight tree for one part number, out of the vault."""
    from . import rollup as rollupmod

    lookup = vault_lookup()
    rec = lookup(pn, rev)
    if rec is None:
        raise Refused(f"{pn}: not in the vault")
    return rollupmod.rollup(pn, rev if rev is not None else rec.get("rev"), lookup)


def price(pn: str, rev=None, qty: float = 1.0):
    """(node, lines, total, unpriced, offers, problems) for a build of `qty`."""
    from . import vendors as vendorsmod

    node = weigh(pn, rev)
    offers, problems = vendorsmod.load()
    lines, total, unpriced = vendorsmod.cost(node, qty, offers)
    return node, lines, total, unpriced, offers, problems


def patches() -> list:
    """Patch names, newest last -- what the front ends offer to fetch."""
    from . import vault as vaultmod

    return [p.name for p in vaultmod.patch_dirs(paths.vault_dir())]


def site(directory: str, out: Optional[str] = None, thumb: int = 400,
         open_browser: bool = False) -> int:
    from . import site as sitemod

    return sitemod.run(directory, out=out, thumb=thumb, open_browser=open_browser)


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
# hundred and seventy files that are not build specs.
NOT_SPEC_DIRS = {"build", "vault", "tmp", "vendors", "__pycache__", ".git"}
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

    The tool's own output directories are skipped -- see NOT_SPEC_DIRS -- and
    everything else is decided by reading the file.
    """
    root = paths.repo_root()
    out = []
    for p in root.rglob("*.y*ml"):
        rel = p.relative_to(root)
        if any(part in NOT_SPEC_DIRS or part.startswith(".") for part in rel.parts[:-1]):
            continue
        if is_spec(p):
            out.append(p)
    return sorted(out, key=lambda q: (q.parent.as_posix(), q.name))


def vault_ready() -> bool:
    from . import vault

    return bool(vault.patch_dirs())
