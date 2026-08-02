"""
`slimpdm merge <dir>` -- apply a staged export to the vault.

Runs `compare` first and refuses on any blocking problem, so the only way into
the vault is through a diff somebody could have read.

**Write-once.** A revision that exists is never rewritten; re-merging an
identical export is a no-op. `--redline` is the deliberate exception, and it
records who did it and why, because it breaks the guarantee every other part
of the system leans on.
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
    redline: bool = False,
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
    if rc and not redline:
        print("\nrefusing to merge. fix the blocking problems above, or pass")
        print("--redline to overwrite a frozen revision on purpose.")
        if select:
            print("\nA selection may include a redline -- the page lets you tick one --")
            print('but replacing a frozen revision stays an act the command makes you')
            print('state: add --redline --note "why".')
        return 1
    if rc and redline and not note:
        print("\n--redline requires --note explaining why a frozen revision is")
        print("being overwritten. It is recorded in the revision index.")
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
        if outcome in compare.BLOCKING and not redline:
            continue

        pn, rev = rec["pn"], int(rec["rev"])
        if chosen is not None and (pn, str(rev)) not in chosen:
            passed_over.append(f"{pn}.V{rev}")
            continue
        frozen = dict(rec)
        frozen["frozen_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        was = vaultmod.find(pn, rev)
        if outcome in compare.BLOCKING and redline:
            # The revision this replaces is NOT deleted -- it stays in the patch
            # that introduced it, and `resolve` simply prefers the later one.
            # That is the point of the patch layout: a redline used to be
            # recoverable only from git, which this system does not depend on.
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
