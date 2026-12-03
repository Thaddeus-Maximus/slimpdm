"""
One PDF of every drawing in a build -- the packet you print or send.

Turned on per spec, because it is a property of what the release is FOR (a
drawing package goes to a shop; a metadata fix does not):

```yaml
# cad/V6.build.yaml
drawing-package: true
sources:
  - SC-A001.SLDASM
```

writes `build/V6/V6.drawings.pdf` after the compile. `slimpdm drawings
build/V6` makes it for a build that already exists, spec or no spec.

**Ordered as the product is, not as the alphabet is.** Each root first, then
its BOM depth-first in BOM order, so an assembly's drawing comes right before
the drawings of what it is made of -- the order a reader works through a
package. Drawings the walk does not reach (pinned children, a part compiled
on its own) follow in part-number order, so nothing in the build is left out.

**A drawing appears once.** HHCS.SLDDRW backing SC-0303/0304/0305 is copied to
three PDFs with identical bytes; the packet holds it once, at the first part
number that reached it, and its bookmark names all of them.

It is built from the PDFs already in the directory -- never re-rendered -- so
it says exactly what the per-part drawings say, title blocks included. It is
a convenience copy: no record names it, so `merge` does not carry it into the
vault and nothing downstream depends on it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from . import paths, store

SUFFIX = ".drawings.pdf"


def output_name(name: str) -> str:
    return f"{name}{SUFFIX}"


def _pdf_of(rec: dict, d: Path) -> Optional[Path]:
    for f in rec.get("files") or []:
        if f.get("role") == "pdf" and f.get("name"):
            p = d / f["name"]
            if p.is_file():
                return p
    # Records written before the PDF was attached still have it on disk by
    # the naming convention every artifact follows.
    p = d / f"{rec.get('pn')}.pdf"
    return p if p.is_file() else None


def order(d: Path) -> list:
    """[(pn, pdf path)] for every part with a drawing, in packet order."""
    recs: dict = {}
    for q in store.iter_indexes(d):
        if q.stem.upper() in ("EXPORT", "DERIVE-MANIFEST"):
            continue
        try:
            rec = store.read_index(q)
        except Exception:
            continue
        if isinstance(rec, dict) and rec.get("pn"):
            recs[str(rec["pn"])] = rec

    roots: list = []
    exp = d / "EXPORT.yaml"
    if exp.is_file():
        try:
            roots = [str(r.get("pn")) for r in (store.read_index(exp).get("roots") or [])]
        except Exception:
            roots = []

    out: list = []
    seen: set = set()

    def visit(pn: str) -> None:
        # Iterative would be safer against a cycle, but `seen` already breaks
        # one, and BOM depth in practice is single digits.
        if pn in seen or pn not in recs:
            return
        seen.add(pn)
        pdf = _pdf_of(recs[pn], d)
        if pdf is not None:
            out.append((pn, pdf))
        for line in recs[pn].get("bom") or []:
            visit(str(line.get("pn")))

    for pn in roots:
        visit(pn)
    for pn in sorted(recs):
        visit(pn)
    return out


def combine(directory, name: Optional[str] = None) -> Optional[Path]:
    """
    Write `<name>.drawings.pdf` into the build directory. Returns its path, or
    None when the build has no drawings. `name` defaults to the directory's,
    which is the release name for anything compiled from a spec.
    """
    from pypdf import PdfReader, PdfWriter

    d = Path(directory)
    if not d.is_absolute():
        d = paths.repo_root() / d
    if not d.is_dir():
        raise FileNotFoundError(f"no such directory: {d}")
    name = name or d.name
    dest = d / output_name(name)

    items = order(d)
    if not items:
        print(f"{d.name}: no drawing PDFs -- no {dest.name} written")
        return None

    # Group part numbers by identical drawing, keeping first-reached order.
    groups: dict = {}  # sha256 -> (pdf path, [pn, ...])
    for pn, pdf in items:
        h = store.sha256_file(pdf)
        if h in groups:
            groups[h][1].append(pn)
        else:
            groups[h] = (pdf, [pn])

    w = PdfWriter()
    pages = 0
    for pdf, pns in groups.values():
        label = pns[0] if len(pns) == 1 else f"{pns[0]} ({', '.join(pns[1:])})"
        reader = PdfReader(str(pdf))
        w.append(reader, outline_item=label)
        pages += len(reader.pages)

    # Written beside, then moved over, so a viewer holding the old packet open
    # (Windows refuses the replace) fails here with nothing half-written.
    tmp = dest.with_suffix(".tmp")
    with open(tmp, "wb") as fh:
        w.write(fh)
    tmp.replace(dest)

    print(f"{dest.name}: {len(groups)} drawing(s), {pages} page(s) "
          f"for {len(items)} part number(s)")
    return dest
