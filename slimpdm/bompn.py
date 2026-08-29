"""
`slimpdm bom-pn` -- read and set the part number a configuration shows in a BOM.

SolidWorks already records a part number, and not as a custom property: it is
the configuration's "part number displayed when used in a bill of materials" --
`IConfiguration::AlternateName`, together with `BOMPartNoSource`, which says
whether that name, the configuration name, the document name or the parent is
what gets shown. `props._bom_pn` reads it; every index slimpdm writes depends
on it; and until now nothing could write it, so a file set to the wrong source
had to be fixed by hand in six dialogs.

    slimpdm bom-pn SC-A001.SLDASM                 # what does it say today?
    slimpdm bom-pn SC-A001.SLDASM --set SC-A001 --apply

**One file, one part number, however many configurations.** That is the case
this exists for. `SC-A001.SLDASM` holds `Default` and `Packaged` -- the same
machine, the same components, arranged differently -- and both are SC-A001. Set
to "configuration name", which is the SolidWorks default, they come out as part
numbers literally called `Default` and `Packaged`, and `export` refuses them
rather than write those into an index.

**`--set` writes USER SPECIFIED, not the document name.** Both would resolve to
the same string here, and they fail differently. The document name is a rule
SolidWorks applies to every configuration alike, so `export._pn` refuses it on
a multi-config file: it is exactly how `SC-0215`'s three length variants
collapsed into one number and overwrote each other. User-specified is a
statement about THIS configuration, which is what "these two configurations are
both SC-A001" actually is -- and a file whose configurations are genuinely
different parts still cannot be numbered this way by accident, because you have
to type the number for each one.

Nothing is written without `--apply`.
"""

from __future__ import annotations

from pathlib import Path

from . import paths, solidworks
from .solidworks import _cast
from .props import _m, _save, _bom_pn, BOM_PN_SOURCE, USER_SPECIFIED

GEOM = (".sldprt", ".sldasm")


def _set_bom_pn(doc, cfg: str, pn: str) -> str:
    """
    Make `cfg` show `pn` in a BOM. Returns "" on success, else why not.

    Two things here are not incidental.

    **The configuration is narrowed to IConfiguration first.** What
    `GetConfigurationByName` hands back is a bare pointer, and assigning to an
    attribute of one sets a PYTHON attribute on the wrapper: it succeeds, it
    reports success, and the file is unchanged. That is `solidworks._cast`'s
    whole reason for existing, and the cast is deliberately not wrapped in a
    try -- a failure there is a bug in this code, not a fact about the model.

    **The value is read back before success is claimed.** A COM property put
    can be accepted and ignored, and this writes the number that every index
    downstream depends on, so "I set it" is not something to take on trust.

    **`BOMPartNoSource` is not what you write.** Measured on a scratch copy:
    the property accepts 1 (configuration name) and 2 (document name) and
    silently ignores anything else -- 3, 4 and 8 all leave it reading 2. User
    specified is reached only through `UseAlternateNameInBOM`, and setting that
    True is what makes `BOMPartNoSource` read 8. So the flag is the switch, the
    source is its result, and writing the source afterwards turns the flag back
    off. `props.BOM_PN_SOURCE` maps 8 correctly on the way in; this is the way
    out.

    The name goes in before the flag: the other order leaves a window where the
    configuration is user-specified with nothing specified, which reads in a
    BOM as a blank part number.
    """
    try:
        c = _m(doc, "GetConfigurationByName", cfg)
    except Exception as exc:
        return f"no configuration object ({exc})"
    if c is None:
        return "no configuration object"
    c = _cast(c, "IConfiguration")
    try:
        c.AlternateName = pn
        c.UseAlternateNameInBOM = True
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    got, how = _bom_pn(doc, cfg, "")
    if got != pn or how != BOM_PN_SOURCE[USER_SPECIFIED]:
        return f"the write did not take -- reads back {got!r} ({how})"
    return ""


def run(files: list, set_to: str = "", only: set | None = None,
        apply: bool = False, cad_dir: str | None = None) -> int:
    root = paths.repo_root()
    cad = Path(cad_dir) if cad_dir else root / "cad"
    if not cad.is_absolute():
        cad = root / cad

    targets = []
    for name in files:
        p = Path(name)
        if not p.is_absolute():
            p = p if p.is_file() else cad / p.name
        if not p.is_file():
            print(f"no such file: {name}")
            return 2
        if p.suffix.lower() not in GEOM:
            print(f"not a SolidWorks part or assembly: {p.name}")
            return 2
        targets.append(p)

    print(f"{'APPLYING to' if apply else 'READING'} {len(targets)} file(s) in {cad.name}/")
    if set_to:
        print(f"  setting the BOM part number to {set_to!r} (user specified)")
        if not apply:
            print("  nothing will be saved -- pass --apply to write")
    print()

    changed, failed = 0, []
    with solidworks.SolidWorks(visible=True) as sw:
        for f in targets:
            try:
                doc = sw.open(f, read_only=not apply)
            except Exception as exc:
                failed.append((f.name, f"open: {exc}"))
                continue
            if doc is None:
                failed.append((f.name, "open returned nothing"))
                continue
            try:
                cfgs = [c for c in sw.config_names(doc)
                        if "flat-pattern" not in c.lower()]
                print(f"{f.name}  ({len(cfgs)} configuration(s))")
                touched = False
                for c in cfgs:
                    pn, how = _bom_pn(doc, c, f.stem)
                    print(f"   [{c}] {pn!r} -- {how}")
                    if not set_to or (only and c.lower() not in
                                      {o.lower() for o in only}):
                        continue
                    if pn == set_to and how == BOM_PN_SOURCE[USER_SPECIFIED]:
                        print("       already set; leaving it")
                        continue
                    if not apply:
                        print(f"       would set -> {set_to!r} (user specified)")
                        changed += 1
                        continue
                    why = _set_bom_pn(doc, c, set_to)
                    if why:
                        failed.append((f"{f.name} [{c}]", why))
                        continue
                    got, gothow = _bom_pn(doc, c, f.stem)
                    print(f"       set -> {got!r} ({gothow})")
                    changed, touched = changed + 1, True
                if touched and not _save(doc):
                    failed.append((f.name, "save failed"))
            finally:
                sw.close(doc)

    print(f"\n{changed} configuration(s) " + ("changed" if apply else "would change"))
    for what, why in failed:
        print(f"  FAILED  {what} -- {why}")
    if not apply and changed:
        print("re-run with --apply to write")
    return 1 if failed else 0
