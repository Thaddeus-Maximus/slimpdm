"""
KiCAD projects as vault parts.

A board is not a SOLIDWORKS document and nothing here opens KiCAD. The whole
project directory is zipped and that zip is the part: schematic, layout,
netlist, footprints, fab outputs, whatever the project holds.

**The zip is the design, not a derivative.** That is why its role is `source`
and why its hash votes in the REV-bump check exactly like an `.SLDPRT` does --
edit the board, and `compare` says the content moved. Treating it as an
artifact would have meant a revision could be frozen without the only file that
defines it.

Because there is no SolidWorks to read properties from, the part's identity
comes from a sidecar in the project directory:

```yaml
# slimpdm.yaml, beside the .kicad_pro
pn: SC-E001
rev: 3
description: Main controller board
material: FR4
```

`pn` and `rev` are required; everything else is carried into the record as
metadata, the same as a custom property would be.

**Determinism, and its limit.** The zip is written with fixed member order and
a fixed timestamp, so re-zipping an unchanged project produces identical bytes
and `compare` reports it as unchanged. It cannot make KiCAD itself
reproducible: opening a board and saving it rewrites files, and that shows up
here as a content change, correctly.

Excluded by default: backups, autosaves, caches, and the `-backups` directory,
because they change without the design changing and would make every re-zip a
false positive.
"""

from __future__ import annotations

import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import paths, store

SIDECAR = ("slimpdm.yaml", "slimpdm.yml", "pdm.yaml")
PROJECT_GLOB = "*.kicad_pro"

# Fixed timestamp for every member, so the zip is byte-identical when the
# project is. 1980-01-01 is the zip epoch -- the earliest a member can claim.
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)

SKIP_DIRS = {"-backups", "__pycache__", ".git"}
SKIP_SUFFIXES = {".bak", ".kicad_prl", ".lck", ".tmp", "~"}
SKIP_NAMES = {"fp-info-cache"}


def find_sidecar(project: Path) -> Path:
    for name in SIDECAR:
        p = project / name
        if p.is_file():
            return p
    raise FileNotFoundError(
        f"{project.name}: no {SIDECAR[0]} -- a KiCAD part needs one naming its "
        f"`pn:` and `rev:`, because there are no SolidWorks properties to read"
    )


def _included(project: Path) -> list:
    """Every file that is part of the design, sorted, relative to the project."""
    out = []
    for p in sorted(project.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(project)
        if any(part in SKIP_DIRS or part.endswith("-backups") for part in rel.parts[:-1]):
            continue
        if p.suffix.lower() in SKIP_SUFFIXES or p.name in SKIP_NAMES:
            continue
        if p.name in SIDECAR:
            continue           # our bookkeeping, not the design
        out.append(rel)
    return out


def write_zip(project: Path, dest: Path) -> int:
    """Zip the project deterministically. Returns the member count."""
    members = _included(project)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in members:
            info = zipfile.ZipInfo(rel.as_posix(), date_time=ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, (project / rel).read_bytes())
    return len(members)


def run(project: str, out: str = "", name: str = "") -> int:
    """
    Zip a KiCAD project into a staging directory as a part.

    Writes into an EXISTING staging directory when pointed at one, so a board
    and the mechanical assembly around it can be compiled into the same release
    and merged as one patch.
    """
    import yaml

    root = paths.repo_root()
    proj = Path(project)
    if not proj.is_absolute():
        proj = root / proj
    if proj.is_file() and proj.suffix == ".kicad_pro":
        proj = proj.parent
    if not proj.is_dir():
        print(f"no such project directory: {proj}")
        return 2
    if not list(proj.glob(PROJECT_GLOB)):
        print(f"{proj.name}: no {PROJECT_GLOB} here -- is this a KiCAD project?")
        return 2

    try:
        side = find_sidecar(proj)
    except FileNotFoundError as exc:
        print(exc)
        return 2
    meta = yaml.safe_load(side.read_text(encoding="utf-8")) or {}
    if not isinstance(meta, dict):
        print(f"{side.name}: must be a mapping")
        return 2
    pn = str(meta.get("pn") or "").strip()
    rev = str(meta.get("rev") or "").strip()
    if not pn or not rev:
        print(f"{side.name}: needs both `pn:` and `rev:`")
        return 2
    if not rev.isdigit() or int(rev) <= 0:
        # The same rule `compare` enforces, applied here so it fails at the
        # point you can fix it rather than two commands later.
        print(f"{side.name}: rev must be a positive integer, got {rev!r}")
        return 2

    outdir = Path(out or (paths.build_dir() / (name or pn)))
    if not outdir.is_absolute():
        outdir = root / outdir
    outdir.mkdir(parents=True, exist_ok=True)

    dest = outdir / f"{pn}.zip"
    n = write_zip(proj, dest)
    digest = store.sha256_file(dest)

    record = {
        **{k: v for k, v in meta.items() if k not in ("pn", "rev")},
        "pn": pn,
        "rev": rev,
        # Read by `compare`: a KiCAD part is complete with its zip and has no
        # STEP/PDF/DXF to be missing, so the derivative gate does not apply.
        "kind": "kicad",
        "source": dest.name,
        "config": "",
        "files": [{"name": dest.name, "role": "source", "sha256": digest,
                   "bytes": dest.stat().st_size}],
        "bom": [],
        "compiled_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    store.write_index(outdir / f"{pn}.yaml", record)

    print(f"{pn}.V{rev}: {n} files -> {dest.name} "
          f"({dest.stat().st_size / 1024:.0f} kB, {digest[:12]})")
    print(f"wrote {outdir}")
    return 0
