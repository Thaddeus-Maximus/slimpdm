"""
`slimpdm fetch SC-A019.V5 <dir>` -- materialize a frozen revision.

Walks the revision's pinned BOM, copies every file it needs out of the vault
under its **original** filename, and -- with `--open` -- asserts in SolidWorks
that every resolved reference lands inside the materialized set.

That last check is not optional in spirit. It is the only thing that caught
V3's vault being broken: `get SC-A019` produced a plausible-looking directory
of 146 files while 124 references silently resolved back to `cad/`, which is
how you ship a drawing package built from the wrong revisions.
"""

from __future__ import annotations

import os
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path

from . import paths, store, vault as vaultmod


def _freeze(path: Path) -> None:
    """
    Materialized files are a historical record; nothing should ever save over
    one. The read-only attribute makes an accidental edit fail loudly rather
    than silently producing a file that belongs to no revision (DECISIONS.md 5).

    `os.chmod(path, stat.S_IREAD)` maps to exactly the Windows read-only
    attribute -- no ctypes, no shelling out to `attrib` (DECISIONS.md 6.1).
    """
    try:
        os.chmod(path, stat.S_IREAD)
    except OSError:
        pass


def _unfreeze(path: Path) -> None:
    """Clear read-only so THIS tool can overwrite what a previous run froze."""
    if path.exists():
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass


def parse_target(target: str) -> tuple:
    """`SC-A019.V5` -> ('SC-A019', 5). `SC-A019` -> ('SC-A019', None) = latest."""
    if ".V" in target:
        stem, _, tail = target.rpartition(".V")
        if tail.isdigit():
            return stem, int(tail)
    return target, None


def latest_rev(pn: str):
    revs = vaultmod.revs_of(pn)
    return max(revs) if revs else None


def resolve(pn: str, rev: int, seen=None, problems=None) -> dict:
    """
    The transitive closure of a revision, as {(pn, rev): vault.Rev}.

    Children come from `bom[].rev`, which is what makes a fetch deterministic:
    the revision names the exact child revisions it was built from, so a
    mixed-revision set is the normal case rather than an accident.

    The vault.Rev is kept rather than just the record, because a revision's
    blobs live in the PATCH that introduced it -- and with redlines the same
    (pn, rev) can appear in more than one, so its location is not derivable
    from its name.
    """
    seen = {} if seen is None else seen
    problems = [] if problems is None else problems
    if (pn, rev) in seen:
        return seen
    found = vaultmod.find(pn, rev)
    if found is None:
        problems.append(f"not in vault: {pn}.V{rev}")
        return seen
    seen[(pn, rev)] = found
    rec = found.record
    # bom[] is the component tree; refs[] is everything else the file needs to
    # open -- mirror and derived sources, which are not components and so never
    # appear in a BOM. Both must be walked or the set materializes with a
    # reference dangling back to cad/.
    for line in list(rec.get("bom", [])) + list(rec.get("refs", [])):
        crev = line.get("rev")
        try:
            crev = int(crev)
        except (TypeError, ValueError):
            problems.append(f"{pn}.V{rev}: child {line.get('pn')} has rev={crev!r}")
            continue
        resolve(line["pn"], crev, seen, problems)
    return seen


def run(target: str, into: str, open_sw: bool = False) -> int:
    root = paths.repo_root()
    pn, rev = parse_target(target)
    if rev is None:
        rev = latest_rev(pn)
        if rev is None:
            print(f"no revisions of {pn} in the vault")
            return 2

    out = Path(into)
    if not out.is_absolute():
        out = root / out

    problems: list = []
    closure = resolve(pn, rev, problems=problems)
    if not closure:
        print(f"{pn}.V{rev}: nothing resolved")
        for p in problems:
            print(f"  {p}")
        return 2

    # Several part numbers can share one source file -- SC-0304/0305/0308 are
    # all HHCS.SLDPRT. The materialized set can hold exactly one file of that
    # name, so those revisions MUST have frozen identical content. If they did
    # not, the assembly is asking for two different versions of one file at
    # once and no directory can satisfy it.
    by_source: dict = {}
    for (cpn, crev), r in closure.items():
        for f in r.record.get("files", []):
            by_source.setdefault(f["name"], {}).setdefault(
                f.get("sha256"), []
            ).append(f"{cpn}.V{crev}")
    for name, hashes in sorted(by_source.items()):
        if len(hashes) > 1:
            detail = "; ".join(
                f"{h[:8] if h else '?'} <- {', '.join(sorted(v))}" for h, v in hashes.items()
            )
            problems.append(
                f"IRRECONCILABLE {name}: {len(hashes)} different versions needed at once -- {detail}"
            )

    print(f"{pn}.V{rev}: {len(closure)} parts, {len(by_source)} files")
    if problems:
        print(f"\nproblems ({len(problems)}):")
        for p in problems[:20]:
            print(f"  {p}")
        if any(p.startswith("IRRECONCILABLE") for p in problems):
            print("\nrefusing to materialize an inconsistent set.")
            return 1

    out.mkdir(parents=True, exist_ok=True)
    written = 0
    placed: list = []
    seen_names: set = set()
    for (cpn, crev), r in sorted(closure.items()):
        for f in r.record.get("files", []):
            # The blob lives in the patch that introduced this revision.
            src = vaultmod.blob(r, f["name"])
            if not src.exists():
                problems.append(f"missing from vault: {src.name} (for {cpn}.V{crev})")
                continue
            # Restore the ORIGINAL filename. The vault names blobs by part
            # number, but SolidWorks resolves references by the name recorded
            # inside the parent assembly -- HHCS.SLDPRT, not SC-0305.V5.SLDPRT.
            dst = out / f["name"]
            # Skip only what THIS run already placed -- several part numbers
            # share one source file, and the irreconcilable check above has
            # already proven they agree on its content. Testing dst.exists()
            # instead would make a re-fetch keep whatever happened to be in the
            # directory, which since these are written read-only would mean a
            # stale set silently surviving a materialization that reported
            # success.
            if dst.name in seen_names:
                continue
            _unfreeze(dst)
            shutil.copy2(src, dst)
            seen_names.add(dst.name)
            placed.append(dst)
            written += 1

    manifest = {
        "root": f"{pn}.V{rev}",
        "materialized": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "parts": sorted(f"{c}.V{r}" for c, r in closure),
        "files": sorted(by_source),
        "problems": problems,
    }
    _unfreeze(out / "MANIFEST.yaml")
    store.write_index(out / "MANIFEST.yaml", manifest)

    # Read-only LAST, once every file is in place. The manifest is deliberately
    # left writable: it is this tool's own bookkeeping, and freezing it would
    # make re-materializing into the same directory fail on the write above
    # rather than on anything a user did.
    for p in placed:
        _freeze(p)
    print(f"\nwrote {written} files to {out} (read-only)")

    if not open_sw:
        print("\nNOT verified. Pass --open to confirm SolidWorks resolves every")
        print("reference inside this directory rather than back to cad/.")
        return 1 if problems else 0

    return _verify(out, closure, pn, rev, problems)


def _verify(out: Path, closure: dict, pn: str, rev: int, problems: list) -> int:
    """Open the root and assert every reference resolves inside `out`."""
    found = closure.get((pn, rev))
    src_name = found.record.get("source") if found else None
    if not src_name:
        print("cannot verify: root revision records no source file")
        return 1
    target = out / src_name
    if not target.exists():
        print(f"cannot verify: {src_name} was not materialized")
        return 1

    from .solidworks import SolidWorks

    with SolidWorks(visible=True) as sw:
        # Load order decides resolution: a copy of the same filename already
        # open wins over the one on disk (DECISIONS.md 5.1). Everything must be
        # closed before opening the materialized root.
        sw.close_all()
        doc = sw.open(target, read_only=True)
        try:
            comps = sw.component_paths(doc)
            if not comps:
                # "Zero outside the set" is vacuously true of an empty list, so
                # an empty one must fail loudly rather than print all-clear.
                print(f"\n  *** FAILED: {target.name} resolved no components at all")
                print("      Cannot verify containment against an empty set.")
                return 1
            outside = [c for c in comps if out.resolve() not in c.resolve().parents]
            print(f"\n  opened {target.name}: {len(comps)} components resolved")
            if outside:
                print(f"  *** FAILED: {len(outside)} resolved OUTSIDE the set")
                for c in outside[:15]:
                    print(f"      {c}")
                if len(outside) > 15:
                    print(f"      ... {len(outside) - 15} more")
                return 1
            print("  all references resolved inside the materialized set")
        finally:
            try:
                sw.close(doc)
            except Exception:
                pass
    return 1 if problems else 0


# -- a snapshot at a patch -------------------------------------------------

def patch_dest(name: str) -> Path:
    """Where a patch snapshot lands by default: `tmp/<patch name>`."""
    return paths.repo_root() / "tmp" / name


SUPERSEDED = "superseded"


def run_patch(name: str, into: str = "", all_revs: bool = False) -> int:
    """
    Write out the working state **as of** a patch: it and every patch before it.

    Not the patch's own contents. A patch is a delta -- merging one revised
    bracket produces a patch holding one bracket, and a directory containing
    one bracket is not something anyone can open. What you want when you point
    at a moment in the vault's history is the tree as it stood at that moment,
    which is that patch stacked on all its priors.

    **Files are de-versioned.** The vault names blobs `SC-0250.V6.SLDPRT`
    because a part number, not a filename, identifies a revision; but
    SolidWorks resolves references by the name recorded inside the parent
    assembly, so a directory of `.V6.SLDPRT` files opens as a pile of broken
    references. `files[].name` carries the original, and that is what lands.

    Only the newest revision of each part, because two revisions of one part
    cannot both be called `SC-0250.SLDPRT`. `all_revs` additionally writes the
    superseded ones into `superseded/`, keeping their versioned names -- they
    are there to be read, not opened, and putting them beside the working set
    would break the very thing de-versioning is for.
    """
    vault = paths.vault_dir()
    known = [p.name for p in vaultmod.patch_dirs(vault)]
    if name not in known:
        print(f"no such patch: {name}")
        if known:
            print("  the vault holds: " + ", ".join(known[-5:]))
        return 2

    out = Path(into) if into else patch_dest(name)
    if not out.is_absolute():
        out = paths.repo_root() / out

    snap = vaultmod.snapshot(name, vault)
    older = {}
    if all_revs:
        every = vaultmod.snapshot(name, vault, all_revs=True)
        older = {k: v for k, v in every.items() if k not in snap}

    problems: list = []

    # One filename can back several part numbers -- HHCS.SLDPRT is SC-0303,
    # SC-0304 and SC-0305 -- so the set can hold exactly one copy of it and
    # those revisions must have frozen identical bytes. If they did not, no
    # directory can satisfy the assembly and saying so beats writing one of
    # them and hoping. Same check `fetch` makes, for the same reason.
    by_source: dict = {}
    for (pn, rev), r in snap.items():
        for f in r.record.get("files", []):
            by_source.setdefault(f["name"], {}).setdefault(
                f.get("sha256"), []).append(f"{pn}.V{rev}")
    for fname, hashes in sorted(by_source.items()):
        if len(hashes) > 1:
            detail = "; ".join(
                f"{h[:8] if h else '?'} <- {', '.join(sorted(v))}"
                for h, v in hashes.items())
            problems.append(
                f"IRRECONCILABLE {fname}: {len(hashes)} different versions at once -- {detail}")

    meta = vaultmod.patch_meta(vault / name)
    print(f"{name}: snapshot of {len(snap)} part(s)"
          + (f" + {len(older)} superseded" if older else ""))
    if meta.get("note"):
        print(f"  note: {meta['note']}")
    print(f"  {len(known[:known.index(name) + 1])} patch(es) applied, "
          f"{len(by_source)} distinct files")
    if problems:
        for prob in problems[:20]:
            print(f"  {prob}")
        print()
        print("refusing to write an inconsistent set.")
        return 1

    out.mkdir(parents=True, exist_ok=True)
    placed: list = []
    seen: set = set()
    for (pn, rev), r in sorted(snap.items()):
        for f in r.record.get("files", []):
            src = vaultmod.blob(r, f["name"])
            if not src.exists():
                problems.append(f"missing from vault: {src.name} (for {pn}.V{rev})")
                continue
            dst = out / f["name"]          # the ORIGINAL name -- de-versioned
            if dst.name in seen:
                continue                   # shared source, proven identical above
            _unfreeze(dst)
            shutil.copy2(src, dst)
            seen.add(dst.name)
            placed.append(dst)

    if older:
        sdir = out / SUPERSEDED
        sdir.mkdir(exist_ok=True)
        for (pn, rev), r in sorted(older.items()):
            for f in r.record.get("files", []):
                src = vaultmod.blob(r, f["name"])
                if not src.exists():
                    continue
                dst = sdir / f"{pn}.V{rev}{Path(f['name']).suffix}"
                _unfreeze(dst)
                shutil.copy2(src, dst)
                placed.append(dst)

    manifest = {
        "snapshot_at": name,
        "patches_applied": known[:known.index(name) + 1],
        "materialized": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "parts": sorted(f"{pn}.V{rev}" for pn, rev in snap),
        "superseded": sorted(f"{pn}.V{rev}" for pn, rev in older),
        "problems": problems,
    }
    _unfreeze(out / "MANIFEST.yaml")
    store.write_index(out / "MANIFEST.yaml", manifest)

    # Read-only last, once everything is in place. What comes out of a
    # write-once vault is a historical record; saving over one produces a file
    # belonging to no revision. The manifest stays writable so re-materializing
    # into the same directory does not fail on this tool's own bookkeeping.
    for q in placed:
        _freeze(q)

    if problems:
        print(f"  {len(problems)} problem(s):")
        for prob in problems[:10]:
            print(f"    {prob}")
    print()
    print(f"wrote {len(placed)} files to {out} (read-only)")
    print("  filenames are the ORIGINALS, so SolidWorks can open them")
    return 1 if problems else 0
