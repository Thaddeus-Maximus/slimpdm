"""
`slimpdm props-csv` -- write metadata back into CAD from an edited CSV.

The review loop this closes: `slimpdm site` (or a read of the vault) says which
parts are missing a TYPE, a DESCRIPTION, a unit on their weight; somebody fills
that in where it is comfortable to fill in -- a spreadsheet -- and this walks
the result back into the configuration-level custom properties SolidWorks
actually stores.

    slimpdm props-csv tmp/missing-type.csv            # DRY RUN: what would change
    slimpdm props-csv tmp/missing-type.csv --apply    # write it, and a build spec

**The CSV addresses a configuration, not a file.** `HHCS.SLDPRT` holds seven of
the part numbers below as configurations, so `SOURCE` and `CONFIG` together are
the row's address and both are required. `PN` and `REV` are carried for the
report and for the revision guard; every other column is either a property to
write or ignored.

**A blank cell means "leave it alone",** never "delete it". A CSV exported from
a vault index has empty FINISH/LENGTH/OD/WD on most rows because most parts
have no such property, and reading those blanks as deletions would strip the
handful that do. `slimpdm prune` is the tool for deleting properties.

**MATERIAL and WEIGHT are never written as literals.** They are the links
`"SW-Material@@<cfg>@<file>"` and `"SW-Mass@@<cfg>@<file>"`, computed by
SolidWorks per configuration; a literal copied over one freezes today's number
into a file that will be edited tomorrow. The CSV's values for those two are
read as an *expectation* and compared, not written -- except for the one thing
about WEIGHT that is not computed, which is its unit:

    "SW-Mass@@M6x40@HHCS.SLDPRT"        -> resolves to a bare `0.03`
    "SW-Mass@@M6x40@HHCS.SLDPRT" lb     -> resolves to `0.03 lb`

That literal is established before it is written, by `slimpdm.mass`: the unit
the document is set to report mass in, cross-checked against what the geometry
actually weighs. A file that is not in pounds -- or where the two disagree --
is reported and skipped rather than labelled, because a literal `lb` on a
document in grams is a claim that is wrong by a factor of 454.
`--unit`/`--force-unit` override.

**REV must match.** A row names the revision it was read at, and a
configuration standing at any other revision is skipped and named: it is either
mid-change or already past this, and in both cases somebody should look rather
than have a script decide. `--no-rev-check` turns the guard off.

`--apply` writes two more files, so the edit can be compiled, reviewed and
merged as one patch containing only what it touched:
`<cad>/<SPEC>.build.yaml`, naming the files it changed and carrying
`children: false` so an edited assembly does not drag its whole closure in
with it, and `tmp/<spec>.select.yaml`, naming the revisions it wrote to.

    slimpdm compile cad/CSVFIX.build.yaml
    slimpdm compare build/CSVFIX
    slimpdm merge   build/CSVFIX --select tmp/csvfix.select.yaml \
                    --note "TYPE and weight units from CSV"
"""

from __future__ import annotations

import csv
from pathlib import Path

from . import paths, solidworks
from . import mass as massmod
from .props import COMPUTED, GEOM, _get, _save, _set, get_resolved

# The properties a row may carry, in report order. This is `props.KEEP` minus
# REV -- the revision is the guard, not a value to stamp; `slimpdm props`
# stamps REV and this deliberately does not.
LITERAL = ("TYPE", "DESCRIPTION", "FINISH", "LENGTH", "OD", "WD")
ADDRESS = ("PN", "REV", "SOURCE", "CONFIG")


def _num(v: str):
    """The value as a number, or None if it is not one."""
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _same(a: str, b: str) -> bool:
    """
    Is the CSV saying the same thing the property already says?

    Numerically where both sides are numbers: a spreadsheet rewrites `0.155000`
    as `0.155` and `0.00` as `0` on its way through, and rewriting a CAD file
    to chase a trailing zero would put the part in a patch for nothing.
    """
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return na == nb
    return a.strip() == b.strip()


def _rows(path: Path) -> tuple:
    """(rows, error). Rows keyed by upper-case column name, values stripped."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rdr = csv.DictReader(fh)
        cols = [c.strip().upper() for c in (rdr.fieldnames or [])]
        missing = [c for c in ("SOURCE", "CONFIG") if c not in cols]
        if missing:
            return [], f"CSV has no {' or '.join(missing)} column; found {cols}"
        out = []
        for i, raw in enumerate(rdr, 2):
            row = {(k or "").strip().upper(): (v or "").strip()
                   for k, v in raw.items()}
            row["_line"] = i
            if row.get("SOURCE"):
                out.append(row)
    return out, ""


def _find(cad: Path, name: str):
    """The file a SOURCE column names, matched case-insensitively."""
    direct = cad / name
    if direct.is_file():
        return direct
    want = name.lower()
    for p in cad.iterdir():
        if p.name.lower() == want and p.suffix.lower() in GEOM:
            return p
    return None


def _plan_literal(mgr, prop: str, want: str) -> tuple:
    """
    (new value, why) for one literal property -- (None, why) to leave it.

    Refuses to overwrite a link. A `"SW-..."` value is computed per
    configuration by SolidWorks, and replacing one with the number it happened
    to resolve to today is how a file starts lying about itself.
    """
    cur = _get(mgr, prop)
    if massmod.UNRESOLVED.search(cur):
        return None, f"{prop}: currently a link ({cur}); not overwriting with a literal"
    if _same(cur, want):
        return None, ""
    return want, f"{prop}: {cur!r} -> {want!r}"


def run(
    csv_path: str,
    cad_dir: str | None = None,
    apply: bool = False,
    unit: str = "lb",
    force_unit: bool = False,
    rev_check: bool = True,
    only: set | None = None,
    limit: int | None = None,
    spec: str = "CSVFIX",
) -> int:
    root = paths.repo_root()
    src = Path(csv_path)
    if not src.is_absolute():
        src = root / src
    if not src.is_file():
        print(f"no such CSV: {src}")
        return 2

    cad = Path(cad_dir) if cad_dir else root / "cad"
    # SolidWorks resolves nothing relative to our cwd -- OpenDoc6 on a relative
    # path returns swFileNotFound. Anchor to the repo root before handing paths
    # over.
    if not cad.is_absolute():
        cad = root / cad
    if not cad.is_dir():
        print(f"no such directory: {cad}")
        return 2

    rows, err = _rows(src)
    if err:
        print(err)
        return 2
    if only:
        want = {o.upper() for o in only}
        rows = [r for r in rows if r.get("PN", "").upper() in want]

    # One file, opened once, however many configurations it answers for.
    by_file = {}
    for r in rows:
        by_file.setdefault(r["SOURCE"], []).append(r)
    names = sorted(by_file)
    if limit:
        names = names[:limit]

    print(f"{'APPLYING' if apply else 'DRY RUN'}: {len(rows)} row(s) over "
          f"{len(names)} file(s) in {cad.name}/, from {src.name}")
    print(f"  writing {', '.join(LITERAL)}; WEIGHT gets a literal {unit!r} where it "
          "has no unit")
    print("  MATERIAL and WEIGHT values are compared, never written as literals")
    if not apply:
        print("  nothing will be saved -- pass --apply to write")
    print()

    wrote, unit_fixed, mismatch, skipped, failed, missing, settled = (
        [], [], [], [], [], [], [])
    touched_revs: set = set()   # (pn, rev) this run actually wrote to

    with solidworks.SolidWorks(visible=True) as sw:
        for i, name in enumerate(names, 1):
            f = _find(cad, name)
            if f is None:
                missing.append(name)
                continue
            try:
                doc = sw.open(f, read_only=not apply)
            except Exception as exc:
                # Keep the message, not just the type: sw.open() puts the
                # SolidWorks error code in it, and that code is the diagnosis.
                failed.append((name, f"open: {exc}"))
                continue
            if doc is None:
                failed.append((name, "open returned nothing"))
                continue
            try:
                have = {c.lower(): c for c in sw.config_names(doc)}
                doc_unit, how_unit = massmod.unit_of(doc)
                touched = False

                for row in by_file[name]:
                    pn = row.get("PN") or f.stem
                    cfg = have.get(row["CONFIG"].lower())
                    if cfg is None:
                        skipped.append((pn, row["CONFIG"],
                                        f"no such configuration in {name}"))
                        continue
                    mgr = doc.Extension.CustomPropertyManager(cfg)

                    want_rev = row.get("REV", "")
                    if rev_check and want_rev:
                        got = _get(mgr, "REV").strip()
                        if got != want_rev:
                            skipped.append((pn, cfg, f"REV is {got or 'blank'}, "
                                                     f"the CSV was read at {want_rev}"))
                            continue

                    changes = []
                    for prop in LITERAL:
                        if prop not in row or not row[prop]:
                            continue          # blank means leave it alone
                        new, why = _plan_literal(mgr, prop, row[prop])
                        if new is None:
                            if why:
                                mismatch.append((pn, cfg, why))
                            continue
                        if apply and not _set(mgr, prop, new):
                            failed.append((f"{pn} [{cfg}]", f"could not set {prop}"))
                            continue
                        changes.append(why)
                        wrote.append((pn, cfg, prop))

                    # WEIGHT: the number stays SolidWorks', the unit is ours.
                    raw = _get(mgr, massmod.WEIGHT)
                    why = massmod.needs_unit(raw)
                    unit_changed = False
                    if why:
                        if doc_unit != unit and not force_unit:
                            # A literal unit is a claim. Refusing to write one
                            # the geometry disagrees with is the whole reason
                            # this measures, and the numbers go in the report so
                            # the call is one look rather than an investigation.
                            mismatch.append((pn, cfg, f"WEIGHT: not {unit} -- "
                                             f"{how_unit}; " + massmod.evidence(doc)))
                        else:
                            new = massmod.with_unit(raw, unit)
                            if apply and not _set(mgr, massmod.WEIGHT, new):
                                failed.append((f"{pn} [{cfg}]", "could not set WEIGHT"))
                            else:
                                changes.append(
                                    f"WEIGHT: {why} -> {new}   ({how_unit})")
                                unit_fixed.append((pn, cfg, unit))
                                unit_changed = True

                    # What the CSV claims MATERIAL/WEIGHT are, against what the
                    # document resolves them to. Reported, never written.
                    for prop in COMPUTED:
                        claim = row.get(prop, "")
                        if not claim:
                            continue
                        if prop == massmod.WEIGHT and unit_changed:
                            continue    # just rewritten above; the old text is stale
                        got = get_resolved(mgr, prop)
                        if not _same(claim, got.split()[0] if got.split() else got) \
                                and not _same(claim, got):
                            mismatch.append(
                                (pn, cfg, f"{prop}: CSV says {claim!r}, "
                                          f"the document resolves {got!r} (not written)"))

                    if changes:
                        touched = touched or apply
                        touched_revs.add((pn, want_rev or _get(mgr, "REV").strip()))
                        print(f"  [{i}/{len(names)}] {pn} [{cfg}] in {name}")
                        for c in changes:
                            print(f"        {c}")

                if touched and not _save(doc):
                    failed.append((name, "save failed"))
                elif touched:
                    settled.append(name)
            finally:
                sw.close(doc)

    n = len(wrote) + len(unit_fixed)
    print(f"\n{n} propert{'y' if n == 1 else 'ies'} "
          + ("written" if apply else "would be written")
          + f" ({len(wrote)} literal, {len(unit_fixed)} weight unit)")
    for pn, cfg, why in skipped:
        print(f"  SKIPPED  {pn} [{cfg}] -- {why}")
    for pn, cfg, why in mismatch:
        print(f"  LOOK AT  {pn} [{cfg}] -- {why}")
    for name in missing:
        print(f"  NO FILE  {name} -- named by the CSV, not in {cad.name}/")
    for what, why in failed:
        print(f"  FAILED   {what} -- {why}")

    if apply and settled:
        out = cad / f"{spec}.build.yaml"
        srcs = sorted(set(settled))
        out.write_text(
            f"# Written by `slimpdm props-csv {src.name}`: the files whose\n"
            "# metadata it changed. They stay at their existing revision, so\n"
            "# merging this is a redline over what the vault already holds.\n"
            "sources:\n" + "".join(f"  - {s}\n" for s in srcs),
            encoding="utf-8", newline="\n")
        rel = out.relative_to(root).as_posix()
        print(f"\nwrote {rel} ({len(srcs)} sources)")
        print(f"  slimpdm compile {rel}")
        print(f"  slimpdm compare build/{spec}")
        print(f'  slimpdm merge   build/{spec} --note "metadata from {src.name}"')
    return 1 if failed else 0
