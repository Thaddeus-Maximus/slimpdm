"""
`slimpdm export <file> <dir>` -- stage an assembly (or part) for review.

The first half of V4's export / compare / merge / fetch cycle. It walks what
an assembly actually references, reads each referenced configuration's
metadata straight out of SolidWorks, copies the files, and writes an index.

Two properties of this design are the point, and both are reactions to how V3
failed (docs/DECISIONS.md 14.3):

  - **The working set is the reference closure, not a catalog.** V3 seeded the
    vault from the InvenTree index, which knew about 150 of 420 parts, so
    `get` could never produce a self-contained set. Here nothing decides what
    is in scope except the assembly itself.

  - **Only referenced configurations are exported.** `HHCS.SLDPRT` holds 30-odd
    configurations and an assembly uses a handful. Exporting the file exports
    the geometry once; the index describes only the configurations actually
    used, so unused library variants never become part numbers.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from typing import Optional

from . import partnum, paths, props, store
from .solidworks import _cast, _m

GEOM = (".sldprt", ".sldasm")
# ONLY the drawing travels with the source file, because it is authored input
# -- its hash votes in the REV-bump check (compare.DESIGN_ROLES) and it is what
# a PDF is rendered from.
#
# Derivatives deliberately do NOT travel. Scavenging whatever `.step`/`.pdf`/
# `.dxf` happened to sit beside a model in the CAD tree picked up artifacts of
# unknown vintage next to parts that had since changed -- 10 STEPs and a DXF on
# one SC-A001 export. Everything derived is produced by `derive`, which records
# its `origin`. It also removes a collision: a scavenged `X.step` and a derived
# `<pn>.step` both map to `vault/<pn>.V<n>.step`, so one would quietly
# overwrite the other.
COMPANIONS = (".slddrw",)

# Read our revision from REV, and from nothing else. There are three
# revision-shaped property names in play: ours (`REV`), a `REVISION` sitting on
# wire configurations, and a vendor's `Revision` arriving with downloaded CAD
# (SC-0402). Matching loosely would stamp somebody else's revision on our part.
REV_PROP = "REV"
# Resolves to a bare number; see _mass_unit for how its unit is established.
WEIGHT_PROP = "WEIGHT"

# Everything else is taken as-is rather than from a fixed list. SolidWorks is
# the source of truth, so a property we did not anticipate -- `OD` and `WD` on
# the wire configurations, say -- is data we should carry, not silently drop.
# Junk is excluded by value (placeholders, links, "not specified"), not by name.
SKIP_NAMES = {"REV", "REVISION"}

# Index keys that carry structure rather than metadata. A custom property with
# one of these names must not be able to take the slot -- see the `prop_`
# rename where the record is built. `rev` is here for completeness even though
# SKIP_NAMES already keeps it out of meta.
RESERVED = {
    "pn",
    "rev",
    "source",
    "config",
    "files",
    "bom",
    "refs",
    "geometric_rep",
    "frozen_at",
    "redline",
}


def _names_the_part(cfg: str, stem: str) -> bool:
    """
    Does this configuration name actually name the part?

    `SC-0402` in SC-0402.SLDPRT names itself; `SC-0215-12IN` in SC-0215.SLDPRT
    is a length variant of it. `Default`, `Mirror` and `.3125 Plain` name a
    configuration that nobody ever numbered, and taking one as a part number is
    how index entries called `Default` got into the vault.
    """
    return cfg.upper() == stem.upper() or cfg.upper().startswith(stem.upper() + "-")


def _real_configs(doc, configs: list, stem: str) -> int:
    """
    How many of these configurations are independent PARTS.

    A configuration whose BOM part number defers to its parent is a mirrored or
    derived instance, not a part in its own right -- so it must not make the
    file look multi-part. SC-A011.SLDASM has `Default` and `Mirror`, and only
    the first is a part; counting both sent it down the multi-configuration
    path, where its name is `Default`, and it entered the vault under that.
    """
    n = 0
    for c in configs:
        _, how = props._bom_pn(doc, c, stem)
        if how != props.BOM_PN_SOURCE[props.PARENT_NAME]:
            n += 1
    return n


def _pn(doc, path: Path, cfg: str, n_configs: int):
    """
    The part number for one configuration.

    Order matters. An explicitly assigned BOM part number always wins -- a
    single-configuration assembly like SC-0036 can still be numbered
    `SC-0036-30IN`, and falling back to the filename would silently rename it.
    Only when nobody assigned one does the filename apply, and then only for a
    single-config file, where the file IS the part.
    """
    pn, how = props._bom_pn(doc, cfg, path.stem)
    if props._explicit(how):
        return pn, how
    if n_configs == 1:
        return path.stem, "filename"

    # A configuration name only serves as a part number when it NAMES the part.
    # `SC-0215-12IN` in SC-0215.SLDPRT does; `Default` does not, whichever
    # BOMPartNoSource proposed it. SC-A011.SLDASM is set to "configuration
    # name" on a configuration called Default, and without this it entered the
    # vault as a part number literally called `Default`.
    if how == props.BOM_PN_SOURCE[1] and not _names_the_part(cfg, path.stem):
        return None, f"configuration [{cfg}] is not a part number ({how})"

    # Multi-config file. A BOM part number sourced from the DOCUMENT name gives
    # every configuration the same number -- SC-0215's three length variants
    # all collapsed to `SC-0215` and overwrote each other's index entry. The
    # document name cannot distinguish configurations, so it is never right
    # here; the configuration name is what identifies the part, and for length
    # variants (`SC-0215-12IN`) it is already a well-formed part number.
    if how == props.BOM_PN_SOURCE[2]:
        # ...but only when the configuration name is a VARIANT of the document
        # name. `SC-0215-12IN` in `SC-0215.SLDPRT` is a part number. `Default`
        # or `.3125 Plain` in `NUT.SLDPRT` is a configuration nobody ever
        # numbered, and taking it wrote index entries literally called
        # `Default.json` -- a name every unnumbered multi-config file in the
        # closure would then collide on. Better to have no part number and say
        # so: props._explicit makes the same argument from the other end.
        # Equality counts: `SC-0402.SLDPRT` with a configuration named
        # `SC-0402` has named itself, and rejecting that dropped a real part
        # out of the index entirely.
        if _names_the_part(cfg, path.stem):
            return cfg, "configuration name (document name collides)"
        return None, f"configuration [{cfg}] is not a part number and the document name collides"
    return pn, how


def _model_artifacts(sw, doc, pn, cfg, outdir, only, problems) -> list:
    """
    Render every artifact that comes from the MODEL, in the open we already
    have: STEP, the flat-pattern DXF, and a shaded isometric PNG.

    The configuration is activated per role, which is what makes one file yield
    a distinct artifact per part number -- HHCS.SLDPRT is SC-0304 in `M8x20`
    and SC-0305 in `M8x60`, and they must not share a solid or a picture.

    PDFs are not here: they come from the drawing, which is a separate
    document, so it is opened separately once per drawing rather than once per
    part number that shares it.

    "skipped" is not a failure -- for DXF it is SolidWorks saying the model has
    no flat pattern, i.e. it is not sheet metal, which is the model's own
    answer and better than an index that can fall out of step with it.
    """
    from .derive import ROLE_EXT

    out = []
    for role, fn in (
        ("step", sw.export_step),
        ("dxf", sw.export_dxf),
        ("png", sw.export_image),
    ):
        if only and role not in only:
            continue
        dest = outdir / f"{pn}{ROLE_EXT[role]}"
        try:
            status = fn(doc, dest, config=cfg)
        except Exception as exc:
            problems.append(f"{pn} [{cfg}] {role}: {type(exc).__name__}: {exc}")
            continue
        if status == "ok":
            out.append((dest.name, role))
        elif status != "skipped":
            problems.append(f"{pn} [{cfg}]: {role} failed")
    return out


# swComponentSuppressionState_e.swComponentSuppressed. The enum is sequential
# and starts at the suppressed state, so 0 is the one value that means "not
# in the product" -- 2 (fully resolved) and 3 (resolved lightweight) are both
# present, and testing truthiness of the raw state would invert the answer.
SUPPRESSED_STATE = 0


def _is_suppressed(c, problems: list, where: str) -> bool:
    """
    Whether a component is suppressed, asked two ways.

    `IsSuppressed` is the direct question and works on this install.
    `GetSuppression2` is the fallback: it returns the state enum, and only
    `swComponentSuppressed` (0) means absent from the product.

    On failure the component is treated as PRESENT and a problem is recorded.
    That is the safe direction -- dropping a live part loses geometry, while
    keeping a suppressed one only adds a record -- but it is never silent,
    because a suppression check that quietly fails on every component is
    indistinguishable from an assembly that suppresses nothing.
    """
    try:
        return bool(props._m(c, "IsSuppressed"))
    except Exception:
        pass
    try:
        return int(props._m(c, "GetSuppression2")) == SUPPRESSED_STATE
    except Exception as exc:
        problems.append(f"{where}: suppression unreadable ({exc}); treated as present")
        return False


def _components(sw, doc, problems: list, where: str = ""):
    """
    Direct children of an assembly as (path, configuration) pairs, plus the
    paths of the children that are SUPPRESSED.

    GetComponents(True) is top-level only -- children recurse through their own
    exported index, which is what makes `bom[].rev` pin the tree.

    The suppressed set is returned rather than discarded because the dependency
    scan needs it: `GetDocumentDependencies2` answers "what does this file
    point at", not "what is in the product", and so reports suppressed
    components like any other reference. Without the set to check against,
    every component refused here is admitted there instead -- which is how 20
    suppressed files (SC-0078, SC-0154, SC-0182 among them) reached a build
    whose BOMs correctly excluded them.

    Raises rather than returning [] on failure. An empty list here is not a
    harmless nothing: it writes an index entry with no `bom`, which is a
    perfectly well-formed record of an assembly that contains nothing, and
    `fetch` would then materialize the root alone and call it complete.
    """
    out, dead = [], set()
    # GetComponents is IAssemblyDoc and the elements arrive as bare IDispatch;
    # neither has the members used below until narrowed. See solidworks._cast.
    comps = _cast(doc, "IAssemblyDoc").GetComponents(True)
    for c in comps or []:
        c = _cast(c, "IComponent2")
        p = props._m(c, "GetPathName")
        if not p:
            continue
        if _is_suppressed(c, problems, f"{where}{Path(str(p)).name}"):
            dead.add(Path(str(p)))
            continue
        cfg = props._m(c, "ReferencedConfiguration")
        out.append((Path(str(p)), str(cfg or "Default")))
    return out, dead


# SolidWorks' own "nothing set here" answers. They resolve to real-looking
# strings, so without this they land in the index as if they were data.
NOT_SET = ("material <not specified>", "<not specified>", "not specified")


# Ratio of (value in this unit) to (mass in kg). SolidWorks reports SI through
# the API no matter what the document displays, so the ratio between the two
# names the display unit.
MASS_UNITS = (("kg", 1.0), ("lb", 2.2046226), ("g", 1000.0), ("oz", 35.273962))


def _mass_unit(doc) -> Optional[str]:
    """
    Which unit this document's WEIGHT property is written in -- measured, not
    assumed.

    `WEIGHT` is the link `"SW-Mass@@<cfg>@<file>"`, which resolves to a bare
    number: `2.29`, with nothing to say whether that is pounds or kilograms.
    SolidWorks can emit the unit through the two-part `"SW-Mass@@..."
    "SW-MassUnit"` form, but these models do not use it, and changing that
    would mean rewriting every file.

    So compare the resolved value against `GetMassProperties2`, which reports
    in system units (kg) regardless of what the document shows. The ratio is
    the unit. Measured on SC-0002: property 2.29, API 1.038971 kg, ratio
    2.2041 -- pounds.

    Returns None when it cannot tell, and the caller then leaves the value
    unlabelled rather than guessing. A wrong unit on a shipping weight is worse
    than an absent one.

    The unit is a property of the DOCUMENT, not of a configuration, so this is
    called once per file and applied to every configuration read from it --
    which also avoids activating each configuration just to weigh it.
    """
    try:
        active = _m(_m(doc, "GetActiveConfiguration"), "Name")
        mgr = doc.Extension.CustomPropertyManager(active)
        value = float(props.get_resolved(mgr, WEIGHT_PROP))
    except Exception:
        return None
    try:
        res = doc.Extension.GetMassProperties2(1, 0)
        arr = res[-1] if isinstance(res, (list, tuple)) else res
        si = float(list(arr)[5])
    except Exception:
        return None
    if si <= 0 or value <= 0:
        return None
    ratio = value / si
    for unit, factor in MASS_UNITS:
        if abs(ratio - factor) <= factor * 0.03:  # the property is rounded to 2dp
            return unit
    return None


def _read_config(doc, cfg: str, mass_unit: Optional[str] = None) -> dict:
    mgr = doc.Extension.CustomPropertyManager(cfg)
    meta = {}
    for k in props._names(mgr):
        if k.upper() in SKIP_NAMES:
            continue
        v = props.get_resolved(mgr, k)
        if not v or props._skip_copy(v) or v.strip().lower() in NOT_SET:
            continue
        meta[k.lower().replace(" ", "_")] = v

    # A weight with no unit is not a weight. SolidWorks resolves WEIGHT to a
    # bare `2.29`, which is pounds here but says so nowhere -- and a number
    # that could be either pounds or kilograms is worse than useless on a
    # shipping document. Label it when _mass_unit could establish the unit by
    # measurement, and leave it alone when it could not, rather than assuming.
    w = meta.get("weight")
    if mass_unit and isinstance(w, str) and w.strip() and not any(c.isalpha() for c in w):
        meta["weight"] = f"{w.strip()} {mass_unit}"
    rev = props._get(mgr, REV_PROP).strip()

    # The document-level REV too, purely to catch it disagreeing. The index
    # versions (file, configuration) and so reads the configuration's value,
    # but a drawing's title block resolves `$PRPSHEET:"REV"` against the
    # document -- measured on SC-0250, whose configuration said 5 while the
    # document said 6, so the PDF printed a revision the record denied. Both
    # values look authoritative and neither knows about the other.
    doc_rev = props._get(doc.Extension.CustomPropertyManager(""), REV_PROP).strip()
    return meta, rev, doc_rev


def run(
    target,
    out: str,
    dry_run: bool = False,
    derive: bool = True,
    recover_dirs: list | None = None,
    only: set | None = None,
    stamp=None,   # titleblock.Stamp -- see that module
    build_site: bool = True,
    children: bool = True,
) -> int:
    root = paths.repo_root()
    recover_dirs = recover_dirs or []
    released: set = set()
    unitless: set = set()  # files whose WEIGHT unit could not be established
    # One target or several. Several are walked into ONE closure, so a part
    # shared by two assemblies is opened, indexed and rendered once -- which
    # matters when SC-A001 alone takes an hour.
    targets = [target] if isinstance(target, (str, Path)) else list(target)
    srcs = []
    for t in targets:
        s = Path(t)
        if not s.is_absolute():
            s = root / s
        if not s.exists():
            print(f"no such file: {s}")
            return 2
        if s.suffix.lower() not in GEOM:
            print(f"not a SolidWorks part or assembly: {s.name}")
            return 2
        if s not in srcs:
            srcs.append(s)

    outdir = Path(out)
    if not outdir.is_absolute():
        outdir = root / outdir

    from .solidworks import SolidWorks

    files: dict = {}      # Path -> set of configurations used
    boms: dict = {}       # (Path, cfg) -> [(child Path, child cfg, qty)]
    problems: list = []

    with SolidWorks(visible=True) as sw:
        # Reference resolution depends on no stale copies being open
        # (DECISIONS.md 5.1). Same rule applies when reading.
        sw.close_all()

        # Two kinds of work, run to a FIXED POINT rather than once each.
        #
        # `_walk` follows assembly components. `_scan` finds everything else a
        # file needs in order to open -- mirror, derived and in-context sources,
        # which are not components and so are invisible to GetComponents. On
        # SC-A019 that gap was 12 files (SC-PADDING, SC-STRUT, SC-BUFFERPLATE
        # and friends): the component walk found 107 documents where
        # GetDocumentDependencies2 sees 118. A missing parent is worse than it
        # looks, because SolidWorks then loads it from cad/ and resolves ITS
        # children there too, so a handful of gaps pulled 25 references out of
        # the materialized set.
        #
        # Neither pass subsumes the other, and each discovers work for the
        # other: an assembly reached only through an in-context reference still
        # has a BOM to walk. Running them once each indexed SC-A029 --
        # reached only via in-context references from SC-0277 and SC-0296 --
        # with no `bom` at all, and reported no problem while doing it. Its
        # geometry still travelled, because `_scan` recurses, so that was not a
        # containment failure but a quiet data one: a real subassembly recorded
        # as containing nothing, which is a perfectly well-formed lie.
        # Everything `_walk` fills in, now that it is the only pass. The
        # directory has to exist before the walk starts, because artifacts are
        # written into it as each document is opened.
        outdir.mkdir(parents=True, exist_ok=True)
        index: dict = {}         # (path, cfg) -> the record being built
        made: dict = {}          # pn -> [(filename, role)] rendered from the model
        units: dict = {}         # path -> mass unit, established once per file
        pending = [(s, None) for s in srcs]  # (file, configuration) still to walk
        refs: dict = {}
        scanned: set = set()     # files whose dependencies have been scanned
        outside: dict = {}       # file -> in-context parents deliberately not followed
        live_kids: dict = {}     # assembly -> component paths present in it
        supp_kids: dict = {}     # assembly -> component paths suppressed in it
        dropped: dict = {}       # assembly -> suppressed components _scan refused

        def _walk(path: Path, cfg) -> None:
            """
            Everything one open of one (file, configuration) can give: its
            components, its metadata, its part number, and its artifacts.

            ONE open per (file, configuration), and none at all for a pair
            already done. It used to take two -- this walk, then a second pass
            over the same documents for metadata and artifacts -- plus one more
            for every repeat reference, because the "already seen" test ran
            AFTER the open rather than before it. An assembly referencing one
            part in one configuration twenty times paid for twenty opens that
            each returned immediately.
            """
            # Cheapest check first: nothing to do for a pair already indexed.
            if cfg is not None and cfg in files.get(path, set()):
                return
            if not path.exists():
                problems.append(f"missing: {path}")
                return
            try:
                doc = sw.open(path, read_only=True)
            except Exception as exc:
                problems.append(f"{path.name}: {exc}")
                return
            try:
                configs = [c for c in sw.config_names(doc)
                           if "flat-pattern" not in c.lower()]
                use = cfg if cfg else (configs[0] if len(configs) == 1 else None)
                # A root assembly with several configurations needs to be told
                # which one; a child always arrives with its parent's choice. A
                # file reached only through a reference has nobody to ask, so it
                # lands here too -- and the guess is recorded as a problem
                # rather than made silently.
                if use is None:
                    use = props._m(doc, "GetConfigurationNames")[0]
                    problems.append(
                        f"{path.name}: {len(configs)} configurations, exported [{use}]"
                    )

                seen_cfgs = files.setdefault(path, set())
                if use in seen_cfgs:
                    return
                seen_cfgs.add(use)

                # The mass unit is a DOCUMENT setting, not a per-configuration
                # one, so it is established once per file and reused.
                if path not in units:
                    units[path] = _mass_unit(doc)
                    if units[path] is None:
                        unitless.add(path.name)

                # ACTIVATE before reading. `WEIGHT` and `MATERIAL` are the
                # links `"SW-Mass@@<cfg>@<file>"` and `"SW-Material@@..."`, and
                # SolidWorks only re-evaluates them for the configuration that
                # is ACTIVE -- reading another one hands back whatever text was
                # cached the last time it was. Measured on SC-A001.SLDASM,
                # whose [Default] read `0.00 lb` from cache and `78.64 lb` the
                # moment it was activated, with the geometry weighing 78.64 lb
                # in both configurations all along. Without this the compile
                # freezes a stale mass into a write-once vault and nothing
                # downstream can tell.
                try:
                    props._m(doc, "ShowConfiguration2", use)
                except Exception as exc:
                    problems.append(f"{path.name} [{use}]: could not activate "
                                    f"({exc}); its metadata may be stale")

                n = _real_configs(doc, configs, path.stem)
                pn, how = _pn(doc, path, use, n)
                if not pn:
                    problems.append(f"{path.name} [{use}]: no part number ({how})")
                else:
                    meta, rev, doc_rev = _read_config(doc, use, units[path])
                    if doc_rev and rev and doc_rev != rev:
                        problems.append(
                            f"{pn} [{use}]: REV is {rev} in the configuration but "
                            f"{doc_rev} at document level -- the drawing prints "
                            f"{doc_rev}, this record says {rev}"
                        )
                    index[(path, use)] = {
                        "pn": pn,
                        "rev": rev,
                        # Only when they disagree, so the field's presence IS
                        # the problem and `compare` needs no second opinion.
                        **({"rev_doclevel": doc_rev} if doc_rev and rev and doc_rev != rev else {}),
                        "how": how,
                        "meta": meta,
                        "src": path,
                        # An underscore name is a modelling helper, not a
                        # catalog part (partnum.py). It still has to be
                        # exported -- the assembly will not open without the
                        # geometry -- but it must not enter a BOM as a line
                        # item or acquire a part number downstream.
                        "geometric_rep": partnum.is_geometric_rep(pn),
                    }
                    # Rendered from the file in place. The CAD is copied out
                    # afterwards with shutil, never SolidWorks Save As: a save
                    # rewrites the file and `compare` hashes those bytes.
                    if derive and not dry_run:
                        made[pn] = _model_artifacts(
                            sw, doc, pn, use, outdir, only, problems
                        )

                if path.suffix.lower() == ".sldasm":
                    agg: dict = {}
                    kids, dead = _components(
                        sw, doc, problems, where=f"{path.name} [{use}] "
                    )
                    for kp, kc in kids:
                        agg[(kp, kc)] = agg.get((kp, kc), 0) + 1
                    boms[(path, use)] = [(kp, kc, q) for (kp, kc), q in agg.items()]
                    if children:
                        pending.extend(agg)
                    # Unions across every configuration walked, not per-config.
                    # Suppression is a property of (assembly, configuration),
                    # so a part live in one configuration and suppressed in
                    # another is live -- and `_scan` is per FILE, with no
                    # configuration to ask about. Keeping both sides lets it
                    # drop only what is suppressed in every configuration this
                    # release actually uses.
                    #
                    # Held as STEMS, not paths. `_scan` resolves a dependency
                    # either out of `files` (absolute, as GetPathName gave it)
                    # or from `path.parent.glob`, which is relative whenever
                    # the target came from the command line as
                    # `cad/SC-A013.SLDASM` -- and `Path("cad/SC-0154.SLDPRT")`
                    # never equals `Path("D:/sc/hardware/cad/SC-0154.SLDPRT")`.
                    # Comparing on the stem is what the `files` lookup in
                    # `_scan` already does, so this matches the identity the
                    # rest of the walk uses.
                    live_kids.setdefault(path, set()).update(
                        kp.stem.upper() for kp, _ in kids)
                    supp_kids.setdefault(path, set()).update(
                        kp.stem.upper() for kp in dead)
            finally:
                try:
                    sw.close(doc)
                except Exception:
                    pass

        def _scan(path: Path) -> None:
            """Record what `path` references, queueing anything new for _walk."""
            deps = sw.dependencies(path)
            deps.discard(path.stem.upper())
            here = set()
            for stem in deps:
                match = next(
                    (p for p in files if p.stem.upper() == stem),
                    None,
                ) or next(
                    (q for q in path.parent.glob(f"{stem}.*")
                     if q.suffix.lower() in GEOM),
                    None,
                )
                if match is None:
                    problems.append(f"{path.name}: dependency {stem} not found on disk")
                    continue
                # A component that is suppressed everywhere it appears is not
                # in the product. `_components` already refused it; without
                # this it comes straight back in through the dependency scan,
                # because GetDocumentDependencies2 reports every referenced
                # document regardless of suppression.
                #
                # The test is GLOBAL, not against this file's own components.
                # SC-0182 is suppressed in SC-A019 and merely REFERENCED by
                # SC-A017 and SC-A001, which were designed around it -- so a
                # per-assembly test passes it straight through on the scan of
                # a file that never had it as a component at all. Asking
                # "suppressed somewhere, live nowhere" instead is what makes
                # the answer independent of which file we happen to be
                # scanning.
                #
                # Safe at this point in the loop: `pending` drains completely
                # before any `_scan` runs, so every assembly reachable through
                # components has already been walked and both sets are filled.
                # A part live in even one of them keeps it.
                if (any(stem in s for s in supp_kids.values())
                        and not any(stem in s for s in live_kids.values())):
                    dropped.setdefault(path.name, set()).add(stem)
                    continue
                if match not in files and match.suffix.lower() == ".sldasm":
                    # An ASSEMBLY that nothing in this release uses as a
                    # component is an in-context PARENT: `path` was modelled
                    # inside it, so it references the assembly upward. That is
                    # provenance, not product structure.
                    #
                    # Following it is how a 7-item release turned into most of
                    # SC-A001 -- SC-0019.SLDPRT references SC-A002, and walking
                    # that expanded a whole assembly nobody asked for. The
                    # geometry does not need it either: an in-context feature is
                    # already baked, so the part opens fine without its parent.
                    #
                    # A dependency that is a PART is the opposite case -- a
                    # mirror or derived source, which the geometry genuinely
                    # needs, and which the component walk cannot see. Those
                    # still travel.
                    outside.setdefault(path.name, set()).add(match.stem)
                    continue
                here.add(match)
                if match not in files and children:
                    # Hand it to _walk rather than recording it here. _walk is
                    # the only thing that reads an assembly's components, and it
                    # already knows how to choose a configuration and admit it.
                    pending.append((match, None))
            refs[path] = here

        while True:
            while pending:
                _walk(*pending.pop())
            todo = [p for p in files if p not in scanned]
            if not todo:
                break
            for path in todo:
                scanned.add(path)
                _scan(path)

    # Two (file, configuration) pairs claiming one part number would silently
    # overwrite each other's index entry -- one part number, two different
    # geometries, last writer wins. Never let that pass quietly.
    by_pn: dict = {}
    for (path, cfg), rec in index.items():
        by_pn.setdefault(rec["pn"], []).append(f"{path.name} [{cfg}]")
    for pn, where in sorted(by_pn.items()):
        if len(where) > 1:
            problems.append(f"DUPLICATE part number {pn}: {', '.join(where)}")

    label = ", ".join(s.name for s in srcs)
    print(f"{label}: {len(files)} files, {len(index)} (file, configuration) pairs")

    # Only the ones that really did not make it. A part suppressed in one
    # assembly and live in another is refused here and admitted by the
    # component walk that finds it live -- reporting that as "not in the
    # release" names a part which is sitting in the index two lines below.
    # Measured on SC-A013, which suppresses SC-0269 while SC-A028 uses it.
    indexed = {p.stem.upper() for p in files}
    gone = {f: {k for k in kids if k not in indexed} for f, kids in dropped.items()}
    gone = {f: kids for f, kids in gone.items() if kids}
    if gone:
        n = len({a for v in gone.values() for a in v})
        print(f"\nsuppressed, so not in the release -- {n} component(s) "
              f"across {len(gone)} assembl{'y' if len(gone) == 1 else 'ies'}:")
        for f, kids in sorted(gone.items())[:10]:
            print(f"  {f:<26} suppresses {', '.join(sorted(kids))}")
        if len(gone) > 10:
            print(f"  ... {len(gone) - 10} more")

    if outside:
        n = len({a for v in outside.values() for a in v})
        # The file named on each line IS in the release; the assembly it was
        # designed inside is the thing not walked. Saying "not followed" with
        # the included file in subject position read as though the part had
        # been dropped, which is the opposite of what happened.
        print(f"\nin-context parents not walked -- {n} assembl"
              f"{'y' if n == 1 else 'ies'} referenced by {len(outside)} file(s) "
              f"in the release (provenance, not product structure):")
        for f, parents in sorted(outside.items())[:10]:
            print(f"  {f:<26} was designed inside {', '.join(sorted(parents))}")
        if len(outside) > 10:
            print(f"  ... {len(outside) - 10} more")
    if problems:
        print(f"\nproblems ({len(problems)}):")
        for p in problems[:25]:
            print(f"  {p}")

    if dry_run:
        for (path, cfg), rec in sorted(index.items(), key=lambda x: x[1]["pn"]):
            print(f"  {rec['pn']:<18} rev={rec['rev'] or '?':<4} {path.name} [{cfg}]")
        print("\ndry run -- nothing written")
        return 1 if problems else 0

    # The CAD is copied with shutil, NEVER through SolidWorks Save As. A save
    # rewrites the document and changes its bytes, and `compare` decides
    # "content changed, REV not bumped" by sha256 -- an export that re-saved
    # would report the whole tree as edited every time (DECISIONS.md 14.6).
    outdir.mkdir(parents=True, exist_ok=True)
    written = 0
    companions: dict = {}  # source Path -> [{name, role, sha256}]
    for path in files:
        entries = []
        for f in [path] + [path.with_suffix(e) for e in COMPANIONS]:
            if not (f.exists() and f.is_file()):
                continue
            shutil.copy2(f, outdir / f.name)
            written += 1
            entries.append(
                {
                    "name": f.name,
                    "role": "source" if f == path else f.suffix.lstrip(".").lower(),
                    "sha256": store.sha256_file(f),
                }
            )
        companions[path] = entries

    # PDFs come from the DRAWING, a separate document, so they are the one
    # artifact that cannot ride along with the model's open. Rendered once per
    # drawing and copied for the other part numbers backing it -- SC-0304 and
    # SC-0305 share HHCS.SLDDRW if it exists, and re-rendering identical output
    # per part number would just be slower.
    #
    # The drawing is opened from the STAGING copy: `export_pdf` writes
    # properties into the document before printing (clearing WATERMARK, filling
    # CHECKED BY), and although it closes without saving, doing that to a copy
    # rather than to cad/ means a stray write cannot reach the source.
    if derive and (not only or "pdf" in only):
        from .derive import ROLE_EXT

        want_pdf = [
            (rec["pn"], drawing)
            for (path, cfg), rec in index.items()
            for drawing in [next(
                (e["name"] for e in companions.get(path, []) if e["role"] == "slddrw"),
                None,
            )]
            if drawing
        ]
        if want_pdf:
            from .solidworks import SolidWorks as _SW

            rendered: dict = {}
            with _SW(visible=True) as sw2:
                for pn, drawing in want_pdf:
                    dest = outdir / f"{pn}{ROLE_EXT['pdf']}"
                    if drawing in rendered:
                        shutil.copy2(outdir / rendered[drawing], dest)
                        made.setdefault(pn, []).append((dest.name, "pdf"))
                        continue
                    try:
                        status = sw2.export_pdf(outdir / drawing, dest, stamp=stamp)
                    except Exception as exc:
                        problems.append(f"{pn} pdf: {type(exc).__name__}: {exc}")
                        continue
                    if status == "ok":
                        rendered[drawing] = dest.name
                        made.setdefault(pn, []).append((dest.name, "pdf"))
                    elif status != "skipped":
                        problems.append(f"{pn}: pdf failed")

    # A RELEASED artifact, where one was asked for, replaces the regenerated
    # one -- a released drawing PDF is the shop record, title block and all.
    if derive and recover_dirs:
        from .derive import ROLE_EXT, scan_recoverable

        recoverable = scan_recoverable(recover_dirs)
        for (path, cfg), rec in index.items():
            for role in ("step", "pdf", "dxf", "png"):
                got = recoverable.get((rec["pn"], role))
                if not got:
                    continue
                dest = outdir / f"{rec['pn']}{ROLE_EXT[role]}"
                shutil.copy2(got, dest)
                entries = [e for e in made.get(rec["pn"], []) if e[0] != dest.name]
                entries.append((dest.name, role))
                made[rec["pn"]] = entries
                released.add(f"{rec['pn']}.{role}")

    # Children that were not walked -- `children: false` in the spec -- are
    # pinned to what the vault already holds for them. The record then says
    # exactly what a full build would have said, and the only thing missing is
    # the hour of SolidWorks it would have taken to say it. Keyed by (file,
    # configuration), which is what a component resolves to and what a vault
    # record names in `source`/`config`; the newest revision of a part wins,
    # because that is the one a fresh build would have produced.
    pins: dict = {}
    by_file: dict = {}
    pins_by_file: dict = {}
    if not children:
        from . import vault as vaultmod

        def _remember(pn, rev, rec, src, cfg):
            key = (src, cfg)
            held = pins.get(key)
            if held is None or rev >= held[0]:
                pins[key] = (rev, rec)
            slot = by_file.setdefault(src, {})
            if pn not in slot or rev >= slot[pn][0]:
                slot[pn] = (rev, rec)
            fkey = (src, pn)
            held = pins_by_file.get(fkey)
            if held is None or rev >= held[0]:
                pins_by_file[fkey] = (rev, rec)

        for (vpn, vrev), r in vaultmod.resolve().items():
            _remember(vpn, int(vrev), r.record,
                      str(r.record.get("source") or "").upper(),
                      str(r.record.get("config") or "").upper())
        # The staging directory SECOND, so it wins. Compiling four assemblies
        # into a directory that already holds their closure is the whole point
        # of writing into an existing one -- those records are this release's
        # answer for those parts, and preferring a vault revision over them
        # would pin the new assembly to the old children.
        for q in store.iter_indexes(outdir):
            try:
                rec = store.read_index(q)
            except Exception:
                continue
            if not isinstance(rec, dict) or not rec.get("pn"):
                continue
            try:
                rv = int(rec.get("rev"))
            except (TypeError, ValueError):
                continue
            _remember(rec["pn"], rv, rec,
                      str(rec.get("source") or "").upper(),
                      str(rec.get("config") or "").upper())

    def _pin(kp: Path, kc) -> Optional[dict]:
        """
        The record to pin a child to: its own (file, configuration), or the
        file's single part number when that configuration has never been
        frozen.

        The fallback is what makes a configuration nobody has built yet
        pinnable. `SC-A001.SLDASM [Packaged]` is the same part as
        `SC-A001.SLDASM [Default]` -- one file, one part number, which is a
        fact the file states through its BOM part number and `slimpdm bom-pn`
        is how it gets said. Where the file backs SEVERAL part numbers it says
        no such thing: `HHCS.SLDPRT` is seven of them, and picking one because
        it is the newest would put an arbitrary bolt in a BOM. Ambiguous stays
        refused.
        """
        src = kp.name.upper()
        hit = pins.get((src, str(kc or "").upper()))
        if hit:
            return hit[1]
        backed = by_file.get(src) or {}
        if len(backed) == 1:
            return next(iter(backed.values()))[1]
        return None

    clashes: list = []
    unpinned: list = []
    pinned_lines = 0
    for (path, cfg), rec in index.items():
        kids = []
        for kp, kc, qty in boms.get((path, cfg), []):
            krec = index.get((kp, kc))
            if krec is None and not children:
                krec = _pin(kp, kc)
                if krec is None:
                    # Refused, not dropped. A BOM short of a line is a
                    # well-formed lie about what the assembly contains, and it
                    # would merge without anything noticing.
                    unpinned.append(f"{rec['pn']} [{cfg}] needs "
                                    f"{kp.name} [{kc}], which is not in this "
                                    "build and not in the vault")
                    continue
                pinned_lines += 1
            if not krec:
                continue
            # Geometric representations stay IN the tree, flagged. They are not
            # catalog lines -- costing and purchasing must skip them -- but the
            # assembly cannot open without the geometry, and `fetch` builds its
            # materialized set by walking exactly this list. Omitting them here
            # means SolidWorks resolves them out of cad/ instead: V3's
            # wrong-revision failure, reached by a different road.
            line = {"pn": krec["pn"], "rev": krec["rev"], "qty": qty}
            if krec.get("geometric_rep"):
                line["geometric_rep"] = True
            kids.append(line)
        # Metadata goes in FIRST so a custom property can never displace a
        # structural field. It did: these models carry a make/buy property
        # named SOURCE, and spreading meta last overwrote the source FILENAME
        # with "MADE" / "NOT_KNOWN" on 14 part numbers -- `fetch` reads
        # `source` to find the root file, so it would have gone looking for a
        # document called MADE. Colliding properties are kept under a `prop_`
        # name rather than dropped, because the make/buy answer is real data.
        meta = dict(rec["meta"])
        for k in sorted(set(meta) & RESERVED):
            meta[f"prop_{k}"] = meta.pop(k)
            clashes.append(f"{rec['pn']}.{k}")
        doc_json = {
            **meta,
            "pn": rec["pn"],
            "rev": rec["rev"],
            # Present only when the document-level REV disagrees; `compare`
            # blocks on it, so a drawing printing one revision and its record
            # asserting another cannot reach the vault.
            **({"rev_doclevel": rec["rev_doclevel"]} if rec.get("rev_doclevel") else {}),
            "source": path.name,
            "config": cfg,
            # Every part number backed by this file carries the same file list.
            # HHCS.SLDPRT backs SC-0303/0305/0308, so each of those revisions
            # freezes its own copy -- LFS dedupes the identical blobs, and
            # write-once means editing one configuration cannot disturb a
            # revision another part number already froze.
            #
            # The CAD travels per FILE; the artifacts are per PART NUMBER,
            # because a configuration is what a part number is.
            "files": companions.get(path, [])
            + [
                {
                    "name": name,
                    "role": role,
                    "sha256": store.sha256_file(outdir / name),
                    **({"origin": "released"} if f"{rec['pn']}.{role}" in released
                       else {"origin": "regenerated"}),
                }
                for name, role in made.get(rec["pn"], [])
            ],
            **({"geometric_rep": True} if rec["geometric_rep"] else {}),
        }
        if kids:
            doc_json["bom"] = sorted(kids, key=lambda k: k["pn"])

        # Files this one needs that are NOT assembly components -- mirror and
        # derived sources. `fetch` walks bom[] AND refs[] to build its set;
        # a file reachable through neither would be materialized as a broken
        # reference pointing back at cad/.
        seen_in_bom = {k["pn"] for k in kids}
        needed = []
        for dep in sorted(refs.get(path, []), key=lambda p: p.name):
            hit = False
            for (dp, dcfg), drec in index.items():
                if dp == dep and drec["pn"] not in seen_in_bom and drec["pn"] != rec["pn"]:
                    needed.append({"pn": drec["pn"], "rev": drec["rev"]})
                    hit = True
                    break
            if hit or children:
                continue
            # Not built, so pin it the same way the BOM lines are pinned. A
            # mirror or derived source reached through neither the BOM nor
            # `refs` is what `fetch` would materialize as a reference pointing
            # back at cad/ -- the wrong-revision failure this index exists to
            # prevent.
            for (fname, dpn), (_rev, drec) in sorted(pins_by_file.items()):
                if fname == dep.name.upper() and dpn not in seen_in_bom                         and dpn != rec["pn"]:
                    needed.append({"pn": dpn, "rev": drec["rev"]})
        if needed:
            doc_json["refs"] = needed
        store.write_index(outdir / f"{rec['pn']}.yaml", doc_json)

    if not children:
        print(f"\nchildren: false -- built {len(files)} named source(s); "
              f"{pinned_lines} BOM line(s) pinned to the vault")
    for why in unpinned:
        problems.append(f"not in this build and not in the vault: {why}")
    if unpinned:
        print(f"\n{len(unpinned)} BOM line(s) could not be pinned:")
        for why in unpinned[:10]:
            print(f"  {why}")

    if clashes:
        shown = ", ".join(clashes[:8]) + (" ..." if len(clashes) > 8 else "")
        problems.append(
            f"{len(clashes)} custom properties renamed to prop_* "
            f"(the name is reserved by the index): {shown}"
        )
        print(f"\nrenamed {len(clashes)} reserved-name properties: {shown}")

    # `roots` is a list because one staging directory can be compiled from
    # several assemblies at once, merging their closures so a part shared by
    # SC-A001 and SC-A011 is compiled and stored once rather than three times.
    # Each root records its own base hash -- that is the per-item merge base.
    roots = [
        {
            "pn": index.get((s, next(iter(files[s]))), {}).get("pn", s.stem),
            "source": str(s.relative_to(root)),
            "base": store.sha256_file(s) if s.exists() else None,
        }
        for s in srcs
        if s in files
    ]
    store.write_index(
        outdir / "EXPORT.yaml",
        {
            "roots": roots,
            "compiled": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": sorted(f.name for f in files),
            "parts": sorted(r["pn"] for r in index.values()),
            "problems": problems,
        },
    )

    n_art = sum(len(v) for v in made.values())
    print(f"\nwrote {written} CAD + {n_art} artifacts + {len(index)} index entries")
    print(f"to {outdir}")
    if released:
        print(f"  {len(released)} recovered from a release, {n_art - len(released)} regenerated")

    if not derive:
        print("\n--no-derive: indexed only, no artifacts generated. `merge` will")
        print("refuse this directory until `compile --derive-only` has run over it.")

    # The page is part of the output, not a follow-up. It costs seconds against
    # a compile measured in hours, and a staging directory nobody can look at
    # is one nobody reviews.
    if build_site:
        print()
        from . import site as _site

        try:
            _site.run(str(outdir))
        except Exception as exc:
            # Never fail a compile over the report -- the artifacts are the
            # deliverable and they are already on disk.
            problems.append(f"site: {type(exc).__name__}: {exc}")
            print(f"site generation failed: {type(exc).__name__}: {exc}")

    return 1 if problems else 0
