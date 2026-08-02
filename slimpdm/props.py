"""
`slimpdm props` -- migrate metadata to configuration-specific properties.

Why: `HHCS.SLDPRT` is one file holding SC-0303/0304/0305/0308 as configurations.
Document-level custom properties can only describe the file, so those four part
numbers cannot carry independent metadata or `REV`. Moving metadata into
configuration-specific properties makes the versioning unit (file, config),
which is what V4 needs.

Also stamps `REV` (default 5) on every configuration, replacing the unusable
legacy values -- 303 files say `1`, 59 say `-`/`ANY`/blank, nothing says 5.

READ-ONLY unless `--apply` is passed. Run it without `--apply` first and read
the report; this rewrites CAD files in bulk.
"""

from __future__ import annotations

from pathlib import Path

from . import paths, solidworks
from .solidworks import _m, _ret

GEOM = (".sldprt", ".sldasm")

# swCustomInfoType_e.swCustomInfoText / swCustomPropertyAddOption_e.ReplaceValue
TEXT = 30
REPLACE = 2

# A configuration IS a part number in V4, and SolidWorks already records it --
# not as a custom property, but as the configuration's "part number displayed
# when used in a bill of materials". That is IConfiguration::AlternateName
# together with BOMPartNoSource. Reading only custom properties makes it look
# like the part number is missing when it is right there.
#
# swBOMPartNumberSource_e. The values are bit-flagged (1/2/4/8), NOT
# sequential -- user-specified is 8, and reading it as 4 silently
# misclassifies every explicitly numbered configuration.
BOM_PN_SOURCE = {
    1: "configuration name",
    2: "document name",
    4: "parent name",
    8: "user specified",
}
USER_SPECIFIED = 8
PARENT_NAME = 4


def _bom_pn(doc, cfg: str, stem: str):
    """
    The part number this configuration presents to a BOM.

    Returns (pn, how). `pn` is None when the configuration defers to its
    parent, or when it is set to user-specified but nobody filled it in.
    """
    try:
        c = _m(doc, "GetConfigurationByName", cfg)
    except Exception:
        return None, "no configuration object"
    if c is None:
        return None, "no configuration object"

    src = None
    for attr in ("BOMPartNoSource", "BOMPartNumberSource"):
        try:
            src = int(_m(c, attr))
            break
        except Exception:
            continue

    alt = ""
    try:
        alt = str(_m(c, "AlternateName") or "").strip()
    except Exception:
        pass

    how = BOM_PN_SOURCE.get(src, f"source={src}")
    if src == USER_SPECIFIED:
        return (alt or None), how
    if src == 1:
        return cfg, how
    if src == 2:
        return stem, how
    if src == PARENT_NAME:
        return None, how
    # Unknown enum value: an AlternateName is still the best evidence.
    return (alt or None), how


def _explicit(how: str) -> bool:
    """
    True when a human assigned this configuration a part number.

    Anything else means SolidWorks is falling back to the configuration or
    document name -- which reads as a part number in a BOM ('.3125 x .75')
    without being one.
    """
    return how == BOM_PN_SOURCE[USER_SPECIFIED]

# Values that mean "nobody filled this in". Copying them down would stamp 53
# empty fastener configs as GENERIC BOLT / FIXME / '-', which reads as real
# data in a BOM. Empty is honest; placeholder is not.
PLACEHOLDER = {"", "-", "--", "FIXME", "TBD", "N/A", "NA", "GENERIC BOLT", "?"}


def _is_link(v: str) -> bool:
    """
    SolidWorks link expressions like `"SW-Material@@Default"` and
    `"SW-Mass@@Default" "SW-MassUnit"` resolve against a NAMED configuration.

    Copied verbatim into another config they keep pointing at the original --
    so every config would report Default's material and mass. These are
    computed per configuration by SolidWorks anyway; migrating them is both
    wrong and unnecessary.
    """
    return v.lstrip('"').upper().startswith("SW-")


def _skip_copy(v: str) -> bool:
    return v.strip().upper() in PLACEHOLDER or _is_link(v)


# Computed properties, and the link that makes them resolve per configuration.
# `"SW-Material@@Default"` is the legacy document-level spelling and always
# reports Default's value; `"SW-Material@@<config>@<file>"` resolves against
# the configuration it is written into, which is what per-config versioning
# needs. Deleting these would lose material and mass entirely, so rewrite
# rather than drop.
COMPUTED = {
    "MATERIAL": 'SW-Material@@{cfg}@{stem}',
    "WEIGHT": 'SW-Mass@@{cfg}@{stem}',
}


def _config_link(prop: str, cfg: str, stem: str) -> str:
    return '"' + COMPUTED[prop].format(cfg=cfg, stem=stem) + '"'


def _names(mgr) -> list:
    try:
        n = _m(mgr, "GetNames")
        return [str(x) for x in n] if n else []
    except Exception:
        return []


def _get2(mgr, name: str) -> tuple:
    """
    `(raw, resolved)` for one property, or `("", "")`.

    Get2 returns **void** -- ValOut and ResolvedValOut are its only outputs, so
    comtypes hands back exactly `(raw, resolved)` with nothing appended. Do NOT
    route this through `solidworks._outs`: that strips a trailing return value,
    and with none to strip it eats `resolved`, silently degrading MATERIAL and
    WEIGHT to their link text (`"SW-Mass@@Default@SC-0014.SLDPRT"`).

    Under pywin32 this call was not usable at all ("Parameter not optional"),
    which is what the old Get6/byref-VARIANT workaround existed to route around.
    """
    try:
        r = mgr.Get2(name)
    except Exception:
        return "", ""
    if not isinstance(r, (tuple, list)):
        return (str(r).strip() if r is not None else ""), ""
    raw = str(r[0]).strip() if len(r) > 0 and r[0] is not None else ""
    res = str(r[1]).strip() if len(r) > 1 and r[1] is not None else ""
    return raw, res


def _get(mgr, name: str) -> str:
    """The raw (unevaluated) value of a property."""
    return _get2(mgr, name)[0]


def get_resolved(mgr, name: str) -> str:
    """
    The *evaluated* value of a property.

    For MATERIAL and WEIGHT the raw value is a link
    (`"SW-Mass@@M6x40@HHCS.SLDPRT"`); only the resolved form is useful to a BOM
    or an index. Falls back to the raw value, which is correct for properties
    that are not links.
    """
    raw, res = _get2(mgr, name)
    return res or raw


def _set(mgr, name: str, value: str) -> bool:
    try:
        _m(mgr, "Add3", name, TEXT, value, REPLACE)
        return True
    except Exception:
        pass
    try:
        _m(mgr, "Set2", name, value)
        return True
    except Exception:
        return False


def _delete(mgr, name: str) -> bool:
    for meth in ("Delete2", "Delete"):
        try:
            _m(mgr, meth, name)
            return True
        except Exception:
            continue
    return False


def _save(doc) -> bool:
    """Save in place. Save3's Errors/Warnings are [out]; comtypes fills them."""
    try:
        return bool(_ret(doc.Save3(1, 0, 0)))
    except Exception:
        try:
            return bool(_ret(_m(doc, "Save")))
        except Exception:
            return False


def run(
    cad_dir: str | None = None,
    apply: bool = False,
    rev: int = 5,
    limit: int | None = None,
    only: set | None = None,
    delete_doc: bool = False,
) -> int:
    root = paths.repo_root()
    cad = Path(cad_dir) if cad_dir else root / "cad-v5"
    # SolidWorks resolves nothing relative to our cwd -- OpenDoc6 on a relative
    # path returns swFileNotFound. Anchor to the repo root before handing paths
    # over.
    if not cad.is_absolute():
        cad = root / cad
    if not cad.is_dir():
        print(f"no such directory: {cad}")
        return 2

    files = sorted(p for p in cad.iterdir() if p.suffix.lower() in GEOM)
    if only:
        files = [p for p in files if p.stem.upper() in {o.upper() for o in only}]
    if limit:
        files = files[:limit]

    print(f"{'APPLYING to' if apply else 'DRY RUN over'} {len(files)} files in {cad.name}/")
    if not apply:
        print("no files will be modified -- pass --apply to write\n")

    multi, docnames, cfgnames, differs, filled, failed, changed = [], {}, {}, [], [], [], 0
    no_pn, skipped, relinked, pns = [], [], [], []

    with solidworks.SolidWorks(visible=True) as sw:
        for i, f in enumerate(files, 1):
            try:
                doc = sw.open(f, read_only=not apply)
            except Exception as exc:
                # Keep the message, not just the type: sw.open() puts the
                # SolidWorks error code in it, and that code is the whole
                # diagnosis. A modal dialog left open in SolidWorks fails
                # every OpenDoc6 in the run and looks identical to a bad file
                # without it.
                failed.append((f.name, f"open: {exc}"))
                continue
            if doc is None:
                failed.append((f.name, "open returned nothing"))
                continue
            try:
                configs = [c for c in sw.config_names(doc) if "flat-pattern" not in c.lower()]
                if not configs:
                    failed.append((f.name, "no configurations"))
                    continue
                if len(configs) > 1:
                    multi.append((f.name, configs))

                docmgr = doc.Extension.CustomPropertyManager("")
                doclevel = {n: _get(docmgr, n) for n in _names(docmgr)}
                for n in doclevel:
                    docnames[n] = docnames.get(n, 0) + 1

                touched = False
                for cfg in configs:
                    cmgr = doc.Extension.CustomPropertyManager(cfg)
                    existing = {n: _get(cmgr, n) for n in _names(cmgr)}
                    for n in existing:
                        cfgnames[n] = cfgnames.get(n, 0) + 1
                    pn, how = _bom_pn(doc, cfg, f.stem)
                    if pn:
                        pns.append((f.name, cfg, pn, how))
                    else:
                        no_pn.append((f.name, cfg, how))

                    for n, v in doclevel.items():
                        cur = existing.get(n, "")
                        # CONFIG WINS. On multi-config parts the config-level
                        # values are the real ones and the document-level ones
                        # are placeholders (`GENERIC BOLT`, `FIXME`, `-`).
                        # Copying down would destroy the good data. Doc-level
                        # values only fill a config value that is absent or
                        # empty -- which is the normal case on single-config
                        # parts, where doc level is all there is.
                        if cur:
                            if cur != v:
                                differs.append((f.name, cfg, n, v, cur))
                            continue
                        # On a multi-config part the document-level values are
                        # vestigial placeholders -- the per-config values are
                        # the real ones. Copying down invents data for the
                        # configs nobody filled in. Only single-config parts,
                        # where doc level IS the data, get the copy.
                        if len(configs) > 1:
                            skipped.append((f.name, cfg, n, v, "multi-config"))
                            continue
                        if _skip_copy(v):
                            skipped.append((f.name, cfg, n, v, "placeholder/link"))
                            continue
                        filled.append((f.name, cfg, n, v))
                        if apply and _set(cmgr, n, v):
                            touched = True
                    # Rebind the computed properties to THIS configuration.
                    for prop in COMPUTED:
                        if prop not in doclevel and prop not in existing:
                            continue
                        link = _config_link(prop, cfg, f.name)
                        if existing.get(prop) == link:
                            continue
                        relinked.append((f.name, cfg, prop, existing.get(prop) or doclevel.get(prop, ""), link))
                        if apply and _set(cmgr, prop, link):
                            touched = True

                    if apply and _set(cmgr, "REV", str(rev)):
                        touched = True

                if apply:
                    # Deleting document-level properties is the only step that
                    # can break drawings: a note written `$PRP:"DESCRIPTION"`
                    # reads document level and goes blank when it disappears
                    # (`$PRPSHEET:` reads the model's and is unaffected).
                    # Everything else here is additive, so the deletion gets
                    # its own flag rather than holding the migration hostage.
                    if delete_doc:
                        for n in doclevel:
                            if _delete(docmgr, n):
                                touched = True
                    if touched:
                        if _save(doc):
                            changed += 1
                        else:
                            failed.append((f.name, "save failed"))
            finally:
                try:
                    sw.close(doc)
                except Exception:
                    pass
            if i % 25 == 0:
                print(f"  ...{i}/{len(files)}")

    print(f"\nfiles with >1 configuration: {len(multi)}")
    for name, cfgs in multi[:20]:
        print(f"  {name}: {', '.join(cfgs[:6])}{' ...' if len(cfgs) > 6 else ''}")

    verb = "get DELETED" if delete_doc else "are LEFT IN PLACE (--delete-doc-props to remove)"
    print(f"\ndocument-level property names (name: file count) -- these {verb}:")
    for n, c in sorted(docnames.items(), key=lambda x: -x[1]):
        print(f"  {n:<28} {c}")

    print(f"\nconfig-level property names (name: config count) -- these are kept:")
    for n, c in sorted(cfgnames.items(), key=lambda x: -x[1]):
        print(f"  {n:<28} {c}")

    real = [p for p in pns if _explicit(p[3])]
    defaulted = [p for p in pns if not _explicit(p[3])]

    if real:
        print(f"\nconfigs with an assigned part number ({len(real)}):")
        for name, cfg, pn, _ in sorted(real, key=lambda x: x[2]):
            print(f"  {name} [{cfg}] -> {pn}")

    if defaulted:
        print(f"\nconfigs with NO assigned part number ({len(defaulted)}):")
        print("  these fall back to the configuration name, so a BOM shows")
        print("  '.3125 x .75' as the part number. Not orderable. Either they")
        print("  are unused library variants (delete or ignore), or they need")
        print("  a number. `slimpdm usage` cannot tell you which -- it walks")
        print("  files, not configurations.")
        for name, cfg, pn, how in defaulted[:30]:
            print(f"  {name} [{cfg}] -> {pn}   ({how})")
        if len(defaulted) > 30:
            print(f"  ... {len(defaulted) - 30} more")

    if no_pn:
        print(f"\nconfigs with NO usable BOM part number at all ({len(no_pn)}):")
        for name, cfg, how in no_pn[:20]:
            print(f"  {name} [{cfg}]  ({how})")

    if filled:
        print(f"\nwould copy doc -> config, where config has no value ({len(filled)}):")
        for name, cfg, n, v in filled[:20]:
            print(f"  {name} [{cfg}] {n} = {v!r}")

    if skipped:
        why = {}
        for _, _, _, _, reason in skipped:
            why[reason] = why.get(reason, 0) + 1
        print(f"\nNOT copied ({len(skipped)}): " + ", ".join(f"{k}={v}" for k, v in why.items()))
        print("  multi-config: doc values are placeholders; per-config values are the truth")
        print("  placeholder/link: '-'/'FIXME', or a SW-Material/SW-Mass link that")
        print("    would resolve against the wrong configuration if copied")

    if differs:
        print(f"\nconfig differs from doc -- CONFIG WINS, doc value discarded ({len(differs)}):")
        for name, cfg, n, docv, cfgv in differs[:20]:
            print(f"  {name} [{cfg}] {n}: keep {cfgv!r}  (drop doc {docv!r})")

    if failed:
        print(f"\nfailed ({len(failed)}):")
        for name, why in failed[:25]:
            print(f"  {name}: {why}")

    if apply:
        print(f"\nsaved: {changed}")
    else:
        print(f"\nnothing written. review the above, then re-run with --apply")
    return 1 if failed else 0
