"""
`slimpdm merge <dir>` -- apply a staged export to the vault.

Runs `compare` first and refuses on any blocking problem, so the only way into
the vault is through a diff somebody could have read.

**Write-once at the FILE level, not the revision level.** No patch is ever
edited, and re-merging an identical export is a no-op. Re-staging a revision
whose content moved does not rewrite anything either: the new bytes land in a
new patch, the old ones stay in the patch that introduced them, and `resolve`
prefers the later patch. That is the whole reason the vault is a stack of
patches rather than a directory of current files.

So replacing a frozen revision needs no flag. It used to need `--redline`,
which waived every blocking problem at once -- including "no derivatives",
which freezes an incomplete revision into a vault that can never complete it.
The fact is still recorded (`redline` in the revision index, `redline: true` in
PATCH.yaml). Saying so beforehand is the front end's job; refusing is nobody's.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import compare, paths, store, vault as vaultmod


def _read_selection(path: str) -> set:
    """
    {(pn, rev)} from a selection saved by the site's Merge view.

    Refuses an empty or malformed selection rather than merging everything --
    a file that failed to parse must not read as "no filter".
    """
    import yaml

    p = Path(path)
    if not p.is_absolute():
        p = paths.repo_root() / p
    if not p.exists():
        raise FileNotFoundError("no such selection file")
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "select" not in data:
        raise ValueError("not a selection file (expected a `select:` list)")
    rows = data.get("select") or []
    if not isinstance(rows, list) or not rows:
        raise ValueError("the selection is empty -- nothing would be merged")
    out = set()
    for r in rows:
        if not isinstance(r, dict) or "pn" not in r or "rev" not in r:
            raise ValueError(f"bad entry in `select`: {r!r}")
        out.add((str(r["pn"]), str(r["rev"]).strip()))
    return out


def run(
    directory: str,
    dry_run: bool = False,
    note: str = "",
    patch_name: str = "",
    select: str = "",
) -> int:
    root = paths.repo_root()
    d = Path(directory)
    if not d.is_absolute():
        d = root / d
    if not d.is_dir():
        print(f"no such directory: {d}")
        return 2

    rc = compare.run(str(d))
    if rc == 2:
        return 2
    if rc:
        # Only genuinely bad data blocks now, and no flag waives it -- a REV
        # the drawing contradicts does not become right because somebody typed
        # a reason. compare has already printed the remedy for each kind.
        print("\nrefusing to merge. fix the blocking problems above.")
        return 1

    # A selection saved from the site's Merge view: only these (pn, rev) are
    # frozen. The page builds it in the browser; this is the other end.
    chosen = None
    if select:
        try:
            chosen = _read_selection(select)
        except Exception as exc:
            print(f"{select}: {exc}")
            return 2
        print(f"selection: {len(chosen)} revision(s) from {Path(select).name}")

    added = skipped = overwritten = 0
    passed_over: list = []
    plan: list = []       # (source path or record, filename within the patch)
    entries: list = []    # (pn, rev, source filename) for PATCH.yaml

    for path, rec in compare.load(d):
        if "_error" in rec:
            continue
        outcome, _ = compare.classify(d, rec)
        if outcome == compare.UNCHANGED:
            skipped += 1
            continue
        if outcome in compare.BLOCKING:
            continue

        pn, rev = rec["pn"], int(rec["rev"])
        if chosen is not None and (pn, str(rev)) not in chosen:
            passed_over.append(f"{pn}.V{rev}")
            continue
        frozen = dict(rec)
        frozen["frozen_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        was = vaultmod.find(pn, rev)
        if outcome in compare.REPLACES_FROZEN:
            # The revision this replaces is NOT deleted -- it stays in the patch
            # that introduced it, and `resolve` simply prefers the later one.
            # That is the point of the patch layout: a redline used to be
            # recoverable only from git, which this system does not depend on.
            # Recorded, not refused: the page that offered the tick box said so.
            frozen["redline"] = {
                "at": frozen["frozen_at"],
                "note": note,
                "replaces": f"{was.patch.name}/{was.stem}" if was else None,
            }
            overwritten += 1
        else:
            added += 1

        for f in rec.get("files", []):
            src = d / f["name"]
            if not src.exists():
                print(f"  MISSING from staging: {f['name']} (for {pn})")
                return 1
            plan.append((src, f"{pn}.V{rev}{Path(f['name']).suffix}"))
        plan.append((frozen, f"{pn}.V{rev}.yaml"))
        entries.append((pn, rev, rec.get("source", "")))

    if not plan:
        print(f"\nnothing to merge: {skipped} already in the vault, unchanged")
        return 0

    name = patch_name or Path(d).name
    if dry_run:
        print(f"\ndry run: would add {added}, overwrite {overwritten}, skip {skipped}")
        print(f"  as patch {vaultmod.stamp()}-{vaultmod.slug(name)}")
        for src, dst in plan[:15]:
            label = src.name if isinstance(src, Path) else "(index)"
            print(f"  {label} -> {dst}")
        if len(plan) > 15:
            print(f"  ... {len(plan) - 15} more")
        return 0

    # One directory per merge. Everything this run freezes lands together, so
    # `ls` on it answers "what changed, and to what revision" without reading
    # anything -- which is the reason for the layout.
    patch = vaultmod.new_patch(name)
    for src, dst in plan:
        if isinstance(src, Path):
            shutil.copy2(src, patch / dst)
        else:
            store.write_index(patch / dst, src)
    vaultmod.write_meta(patch, name, note, entries, redline=bool(overwritten))

    print(f"\nmerged: {added} added, {overwritten} overwritten, {skipped} unchanged")
    print(f"patch {patch.name}  ({len(entries)} revisions)")
    print(f"vault now holds {len(vaultmod.resolve())} revisions "
          f"across {len(vaultmod.patch_dirs())} patches")
    return 0
