"""
`slimpdm derive <staging-dir>` -- produce the STEP / PDF / DXF a part needs for
production, and attach them to the staged records.

Runs BEFORE check-in, never after: a frozen revision's file list is write-once,
so a derivative missing at check-in time can never be added (DECISIONS.md 2.1).
That is why this operates on a staging directory and edits the records in
place -- `merge` then freezes revisions that are already complete.

Two sources, in priority order:

  1. **recover** -- an artifact from the actual release, found in an export
     directory. Marked `origin: released`.
  2. **export**  -- generated from CAD via SolidWorks. Marked `origin:
     regenerated`.

Recovery is preferred because a released drawing PDF is the shop record, title
block and all. STEP and DXF are pure geometry, so a regenerated one is exactly
as good -- but the origin is recorded either way rather than assumed.

**The unit is the part number, not the file.** V3 derived per filename, which
cannot express `HHCS.SLDPRT` being SC-0304 in `M8x20` and SC-0305 in `M8x60`:
those three part numbers got no derivatives at all, because no file is named
`SC-0304`. Here every record carries its own `config`, and that configuration
is activated before the model is exported.
"""

import re
import shutil
from pathlib import Path
from typing import Optional

from . import paths, store

ROLE_EXT = {"step": ".step", "pdf": ".pdf", "dxf": ".dxf", "png": ".png"}
# Extensions in an export directory that can satisfy each role.
RECOVER_EXT = {
    "step": (".step", ".stp"),
    "pdf": (".pdf",),
    "dxf": (".dxf",),
    "png": (".png",),
}
# Roles rendered from the model itself, in one open. `pdf` is not here: it
# comes from the drawing, which is a different document.
MODEL_ROLES = ("step", "dxf", "png")

DEFAULT_RECOVER = [
    "cad_export/SC-A001-V5-full",
    "cad_export/SC-A001-V5-pared",
    "cad-v5/exported",
]

VERSION_TAIL = re.compile(r"[-.]V\d+$", re.IGNORECASE)


def load_staged(staging: Path) -> list:
    """
    The staged part records, as (json path, record). The staging directory IS
    the working set -- V4's first principle -- so nothing else decides scope.

    This replaces V3's part index, which knew about 150 of 420 parts and so
    could never say what a given assembly needed.
    """
    from .compare import NOT_A_PART

    out = []
    for p in store.iter_indexes(staging):
        if p.stem in NOT_A_PART:
            continue
        try:
            out.append((p, store.read_index(p)))
        except Exception as exc:
            print(f"  {p.name}: unreadable, skipping -- {exc}")
    return out


def drawing_of(rec: dict) -> Optional[str]:
    """The staged drawing filename backing this record, if it has one."""
    for f in rec.get("files", []):
        if f.get("role") == "slddrw":
            return f.get("name")
    return None


def roles_for(rec: dict) -> list:
    """
    Which derivatives this part number needs.

    DXF is requested for every part rather than gated on a `type` field the way
    V3 did it. `export_dxf` reports "skipped" when the model has no flat
    pattern, which is the model's own answer to "is this sheet metal" -- and a
    better one than an index that has to be kept in step with the CAD.
    """
    src = (rec.get("source") or "").lower()
    roles = []
    if src.endswith((".sldprt", ".sldasm")):
        roles.append("step")
        roles.append("png")
    if src.endswith(".sldprt"):
        roles.append("dxf")
    if drawing_of(rec):
        roles.append("pdf")
    return roles


def scan_recoverable(dirs: list) -> dict:
    """Map (pn, role) -> existing artifact, ignoring any -V5 / .V5 tail."""
    found: dict = {}
    for d in dirs:
        base = paths.repo_root() / d if not Path(d).is_absolute() else Path(d)
        if not base.is_dir():
            continue
        for f in sorted(base.iterdir()):
            if not f.is_file():
                continue
            stem = VERSION_TAIL.sub("", f.stem)
            ext = f.suffix.lower()
            for role, exts in RECOVER_EXT.items():
                if ext in exts:
                    found.setdefault((stem, role), f)
    return found


def attach(rec: dict, staging: Path, name: str, role: str) -> None:
    """
    Record a derivative in the staged record's `files[]`.

    Replaces an entry of the same name rather than appending, so re-running
    `derive` over a staging directory is idempotent instead of accumulating
    duplicates that `merge` would then copy into the vault twice.
    """
    entry = {"name": name, "role": role, "sha256": store.sha256_file(staging / name)}
    files = rec.setdefault("files", [])
    for i, f in enumerate(files):
        if f.get("name") == name:
            files[i] = entry
            return
    files.append(entry)


def save_record(path: Path, rec: dict) -> None:
    store.write_index(path, rec)


def run(
    staging: str,
    recover_dirs: list,
    only: Optional[set] = None,
    stamp=None,   # titleblock.Stamp -- see that module
    dry_run: bool = False,
    limit: Optional[int] = None,
) -> int:
    root = paths.repo_root()
    d = Path(staging)
    if not d.is_absolute():
        d = root / d
    if not d.is_dir():
        print(f"no such directory: {d}")
        return 2

    staged = load_staged(d)
    if not staged:
        print(f"nothing staged in {d}")
        return 2

    recoverable = scan_recoverable(recover_dirs)

    plan = []
    for jp, rec in staged:
        for role in roles_for(rec):
            if only and role not in only:
                continue
            got = recoverable.get((rec.get("pn"), role))
            plan.append(
                {
                    "pn": rec.get("pn"),
                    "role": role,
                    "json": jp,
                    "rec": rec,
                    "source": rec.get("source"),
                    "config": rec.get("config"),
                    "drawing": drawing_of(rec),
                    "origin": "released" if got else "regenerated",
                    "recover_from": got,
                }
            )
    if limit:
        plan = plan[:limit]

    recover = [p for p in plan if p["origin"] == "released"]
    export = [p for p in plan if p["origin"] == "regenerated"]

    def by_role(items, r):
        return sum(1 for i in items if i["role"] == r)

    print(f"{d.name}: {len(staged)} staged parts, {len(plan)} artifacts planned")
    for role in sorted(ROLE_EXT):
        print(f"  {role:<5} recover {by_role(recover, role):>4}   export {by_role(export, role):>4}")

    if dry_run:
        print("\ndry run -- nothing written")
        return 0

    manifest_path = d / "derive-manifest.yaml"
    manifest = {}
    if manifest_path.exists():
        try:
            manifest = store.read_index(manifest_path)
        except Exception:
            manifest = {}

    done = failed = 0
    skipped: list = []
    touched: dict = {}  # json path -> record, rewritten once its source is finished

    for item in recover:
        dest = d / f"{item['pn']}{ROLE_EXT[item['role']]}"
        shutil.copy2(item["recover_from"], dest)
        manifest[f"{item['pn']}.{item['role']}"] = {
            "pn": item["pn"],
            "role": item["role"],
            "origin": "released",
            "file": dest.name,
            "recovered_from": str(item["recover_from"].relative_to(paths.repo_root())),
            "sha256": store.sha256_file(dest),
        }
        attach(item["rec"], d, dest.name, item["role"])
        touched[item["json"]] = item["rec"]
        done += 1
    if recover:
        print(f"\nrecovered {len(recover)} released artifacts")
    for jp, rec in touched.items():
        save_record(jp, rec)

    if not export:
        _write_manifest(manifest_path, manifest)
        print(f"\nmanifest: {manifest_path}")
        return 0

    from .solidworks import SolidWorks

    notes: list = []

    # One open per source FILE, not per part number -- HHCS.SLDPRT is opened
    # once and yields SC-0304, SC-0305 and SC-0308 from three configurations.
    by_source: dict = {}
    for item in export:
        by_source.setdefault(item["source"], []).append(item)

    with SolidWorks(visible=True) as sw:
        sw.close_all()
        # A drawing can back several part numbers. Render it once and copy,
        # rather than reopening it per part number for identical output.
        pdf_cache: dict = {}

        for n, (srcname, items) in enumerate(sorted(by_source.items()), 1):
            srcpath = d / srcname
            pns = sorted({i["pn"] for i in items})
            print(f"[{n}/{len(by_source)}] {srcname:<26} {', '.join(pns)}")
            if not srcpath.exists():
                print(f"      MISSING from staging: {srcname}")
                failed += len(items)
                continue

            model_items = [i for i in items if i["role"] in MODEL_ROLES]
            pdf_items = [i for i in items if i["role"] == "pdf"]
            dirty: dict = {}

            doc = None
            try:
                if model_items:
                    doc = sw.open(srcpath, read_only=True)
                for item in model_items:
                    dest = d / f"{item['pn']}{ROLE_EXT[item['role']]}"
                    if item["role"] == "step":
                        status = sw.export_step(doc, dest, config=item["config"])
                    elif item["role"] == "dxf":
                        status = sw.export_dxf(doc, dest, config=item["config"])
                    else:
                        status = sw.export_image(doc, dest, config=item["config"])
                    done, failed = _record(status, item, dest, manifest, skipped, done, failed)
                    if status == "ok":
                        attach(item["rec"], d, dest.name, item["role"])
                        dirty[item["json"]] = item["rec"]

                for item in pdf_items:
                    dest = d / f"{item['pn']}.pdf"
                    dw = item["drawing"]
                    if dw in pdf_cache:
                        shutil.copy2(d / pdf_cache[dw], dest)
                        status = "ok"
                    else:
                        status = sw.export_pdf(d / dw, dest, stamp=stamp)
                        if status == "ok":
                            pdf_cache[dw] = dest.name
                    done, failed = _record(status, item, dest, manifest, skipped, done, failed)
                    if status == "ok":
                        attach(item["rec"], d, dest.name, item["role"])
                        dirty[item["json"]] = item["rec"]
            except Exception as exc:
                failed += 1
                print(f"      ERROR {type(exc).__name__}: {exc}")
            finally:
                if doc is not None:
                    sw.close(doc)
                # Persist after every source file. This machine has lost a run
                # to a bluescreen; an interrupted derive should keep what it
                # finished rather than start over.
                for jp, rec in dirty.items():
                    save_record(jp, rec)
                _write_manifest(manifest_path, manifest)
        notes = list(sw.notes)

    print(f"\n{done} artifacts written, {failed} failed -> {d}")

    if skipped:
        print(f"\n{len(skipped)} skipped -- no flat pattern in that configuration:")
        for pn, role in skipped[:20]:
            print(f"  {pn:<18} {role}")
        if len(skipped) > 20:
            print(f"  ... {len(skipped) - 20} more")
        print("  Expected for anything that is not sheet metal.")

    if notes:
        print(f"\n{len(notes)} advisory:")
        for note in notes:
            print(f"  {note}")

    print(f"\nmanifest: {manifest_path}")
    return 1 if failed else 0


def _record(status, item, dest, manifest, skipped, done, failed):
    """Fold one export result into the manifest and the running counts."""
    key = f"{item['pn']}.{item['role']}"
    if status == "ok":
        manifest[key] = {
            "pn": item["pn"],
            "role": item["role"],
            "origin": "regenerated",
            "config": item["config"],
            "file": dest.name,
            "sha256": store.sha256_file(dest),
        }
        return done + 1, failed
    if status == "skipped":
        # Not a failure: the model has no flat pattern in this configuration,
        # so it is simply not sheet metal.
        skipped.append((item["pn"], item["role"]))
        return done, failed
    print(f"      FAILED {item['role']} {item['pn']}")
    return done, failed + 1


def _write_manifest(path: Path, manifest: dict) -> None:
    """Rewritten after every part so an interrupted run keeps its progress."""
    store.write_index(path, {k: manifest[k] for k in sorted(manifest)})
