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


# -- a whole patch ---------------------------------------------------------

def patch_dest(name: str) -> Path:
    """Where a patch fetch lands by default: `tmp/<patch name>`."""
    return paths.repo_root() / "tmp" / name


def run_patch(name: str, into: str = "") -> int:
    """
    Copy out everything ONE patch froze.

    Deliberately not `fetch`. `fetch` answers "give me this assembly and
    everything it pins", walking revisions across the whole vault; this answers
    "what did that merge actually put in", which is a different question and
    usually the one you have when reading the patches page.

    Blobs keep their VAULT names (`SC-0250.V6.SLDPRT`), not the original
    filenames `fetch` restores. A patch is a record of an act, not a working
    set: the revisions in it may not even form a complete assembly, and two
    part numbers backed by one source file would collide on the original name
    with nothing to arbitrate. `<pn>.V<rev>` is unambiguous by construction.
    """
    vault = paths.vault_dir()
    match = [p for p in vaultmod.patch_dirs(vault) if p.name == name]
    if not match:
        print(f"no such patch: {name}")
        known = [p.name for p in vaultmod.patch_dirs(vault)]
        if known:
            print("  the vault holds: " + ", ".join(known[-5:]))
        return 2
    patch = match[0]

    out = Path(into) if into else patch_dest(name)
    if not out.is_absolute():
        out = paths.repo_root() / out
    out.mkdir(parents=True, exist_ok=True)

    meta = vaultmod.patch_meta(patch)
    revs = meta.get("revisions") or []
    written, placed = 0, []
    for src in sorted(patch.iterdir()):
        if not src.is_file():
            continue
        dst = out / src.name
        _unfreeze(dst)
        shutil.copy2(src, dst)
        placed.append(dst)
        written += 1

    # Same rule as `fetch`: what comes out of a write-once vault is a
    # historical record, and saving over one produces a file belonging to no
    # revision. PATCH.yaml is the patch's own bookkeeping and is left writable
    # so a re-fetch into the same directory does not fail on it.
    for p in placed:
        if p.name.lower().startswith(vaultmod.PATCH_FILE.lower()):
            continue
        _freeze(p)

    print(f"{patch.name}: {len(revs)} revision(s), {written} files")
    if meta.get("note"):
        print(f"  note: {meta['note']}")
    if meta.get("redline"):
        print("  this patch REPLACED bytes frozen by an earlier one")
    print(f"\nwrote {written} files to {out} (read-only)")
    return 0
