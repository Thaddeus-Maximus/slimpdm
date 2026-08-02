"""
SolidWorks COM plumbing.

Ports the export behaviour proven in `hardware/inventree/sw-macro/InvenTree.bas`.
That VBA encodes several non-obvious traps found the hard way; each is called
out at the point it matters. Do not "simplify" them away without re-testing
against a real assembly.

**Uses comtypes, not pywin32, and that is load-bearing.** pywin32 always calls
through `IDispatch::Invoke` -- even its "early binding" `InvokeTypes` is still
Invoke with type info attached. comtypes calls through the COM **vtable**, which
is what VBA does with typed declarations. Some SolidWorks members have a broken
dispatch implementation and a working vtable entry: `GetPackAndGo` fails with
DISP_E_PARAMNOTOPTIONAL under pywin32 in every mode, and under VBA declared
`As Object`, but works under VBA with typed declarations and under comtypes.
Switching back to pywin32 would silently lose Pack and Go, and would reintroduce
the argument-marshalling guesswork this module used to carry.

Two consequences of the vtable path worth knowing:

  - **comtypes returns [out params..., retval]** -- out params FIRST, return
    value LAST. pywin32 returns the retval first. `_ret` and `_outs` exist so
    call sites do not have to remember which.
  - VBA's `Nothing` and `Null` are just `None`. The whole calling-convention
    retry apparatus this module used to need is gone.

Requires comtypes and a SolidWorks install to *do* anything, but importing it is
always safe: the comtypes import is guarded, so `export` can pull in `_cast` at
module scope on a machine with neither. `compare`, `merge` and `fetch` (without
`--open`) never reach this module at all.
"""

from pathlib import Path
from typing import Optional

try:
    import comtypes
    import comtypes.client as cc

    # comtypes cannot unpack a SAFEARRAY of interface pointers out of the box:
    # its _vartype_to_ctype table has no entry for VT_DISPATCH (9) or VT_UNKNOWN
    # (13), so `VARIANT.value` raises `KeyError: 9`. Every SolidWorks call that
    # returns a list of objects lands here -- GetComponents most importantly.
    # Registering the two element types is enough; the table is only consulted
    # to build the array, and comtypes handles the rest.
    from ctypes import POINTER as _POINTER

    import comtypes.automation as _automation

    _automation._vartype_to_ctype.setdefault(
        _automation.VT_DISPATCH, _POINTER(_automation.IDispatch)
    )
    _automation._vartype_to_ctype.setdefault(
        _automation.VT_UNKNOWN, _POINTER(comtypes.IUnknown)
    )

    HAVE_COM = True
except ImportError:  # pragma: no cover - depends on the machine
    HAVE_COM = False

# swUserPreferenceIntegerValue_e.swLoadExternalReferences and
# swLoadExternalReferences_e.swLoadExternalReferences_None. Taken from the
# SolidWorks constants typelib rather than guessed:
#   comtypes.client.GetModule(r"...\SOLIDWORKS\swconst.tlb")
# which is also where swFileWithSameTitleAlreadyOpen = 65536 is confirmed.
LOAD_EXTERNAL_REFS = 82
LOAD_EXTERNAL_REFS_NONE = 2

# swDocumentTypes_e
DOC_PART, DOC_ASSEMBLY, DOC_DRAWING = 1, 2, 3
# swOpenDocOptions_e / swSaveAsOptions_e
OPEN_SILENT, OPEN_READONLY = 1, 2
SAVE_SILENT = 1

EXT_TO_DOCTYPE = {
    ".sldprt": DOC_PART,
    ".sldasm": DOC_ASSEMBLY,
    ".slddrw": DOC_DRAWING,
}

SHEET_METAL_FEATURES = {
    "SheetMetal",
    "SMBaseFlange",
    "FlatPattern",
    "SolidToSheetMetal",
    "SM3dBend",
}


def _ret(result):
    """
    The return value of a comtypes call **that has [out] parameters**.

    Those come back as [out1, out2, ..., retval], so the return value is last.

    Do NOT use this on a method that returns an ARRAY and has no out params --
    GetConfigurationNames, GetComponents, GetDocumentDependencies2. Their result
    IS the array, and taking its last element silently yields one string, which
    then iterates as characters. That turned a 1-configuration part into
    "12 configurations" and collapsed the closure to a single file.
    """
    if isinstance(result, (list, tuple)):
        return result[-1] if result else None
    return result


def _outs(result):
    """
    The [out] parameters of a comtypes call **that returns a value**.

    Only valid when the member actually has a return value, because the last
    element is dropped as that retval. On a **void** member comtypes appends
    nothing, so the last element is a real [out] and this silently eats it --
    which is exactly how ICustomPropertyManager::Get2 lost its ResolvedValOut
    and reported MATERIAL as `"SW-Material@@Default@SC-0014.SLDPRT"` instead of
    `A1008 STEEL`. See props._get2 for how a void member should be unpacked.
    """
    if isinstance(result, (list, tuple)):
        return list(result[:-1])
    return []


def _cast(obj, iface: str):
    """
    Narrow a document pointer to the interface that actually declares a member.

    OpenDoc6 hands back an `IModelDoc2`, and vtable calls can only reach what
    that interface declares. A member living on `IAssemblyDoc` or `IPartDoc` is
    therefore simply ABSENT -- an AttributeError, not a COM error. pywin32 never
    hit this because IDispatch::Invoke resolves by name across everything the
    coclass implements, so the same code worked untouched there.

    Two shapes of this, both live:

      - a document to the doc type that declares the member -- GetComponents on
        IAssemblyDoc, ExportToDWG2 on IPartDoc.
      - an element out of a returned SAFEARRAY to IComponent2. The array
        carries no interface identity, so components arrive as bare IDispatch
        with no GetPathName on them at all.

    Every one of these used to sit inside `except Exception: pass`, which turned
    "wrong interface" into "assembly has zero components" and "part exported no
    DXF" -- silently, and in the case of the empty component list, into an index
    entry recording an assembly that contains nothing. Do not reintroduce a
    blanket except around a _cast call: a failure here is a bug in this code,
    not a fact about the model.

    export.py imports this for the same reason, on the same two shapes.

    Import is deferred because comtypes.gen.SldWorks is generated on first
    connection to SolidWorks, not at module import.
    """
    from comtypes.gen import SldWorks

    return obj.QueryInterface(getattr(SldWorks, iface))


def _m(obj, name, *args):
    """
    Read a COM member that may be exposed as either a method or a property.

    Far less necessary under comtypes than it was under pywin32 -- the vtable
    makes the distinction real rather than a guess -- but kept because call
    sites across the package use it and it costs nothing.
    """
    attr = getattr(obj, name)
    return attr(*args) if callable(attr) else attr


def _save_as(doc, out: Path, version: int, options: int) -> bool:
    """
    ModelDocExtension::SaveAs, whose 4th argument is an ExportData the VBA
    passes as `Nothing`. Under comtypes that is simply None.
    """
    return bool(_ret(doc.Extension.SaveAs(str(out), version, options, None, 0, 0)))


class SolidWorks:
    """Thin wrapper over ISldWorks. Use as a context manager."""

    def __init__(self, visible: bool = True):
        if not HAVE_COM:
            raise SystemExit("comtypes is not installed. Run: pip install comtypes")
        self.visible = visible
        self.app = None
        self.attached = False
        self._opened: list = []
        self.notes: list = []
        self._ext_refs = None  # previous swLoadExternalReferences, restored on exit

    def _verdict(self, what: str, out: Path, reported_ok: bool) -> str:
        """
        Decide success from the file on disk, not the API's return value.

        SolidWorks routinely reports failure while writing a perfectly good
        file -- confirmed on ExportToDWG2 (flat patterns) and on SaveAs for
        large assembly drawings, where warnings appear to sink the return
        value. The file either exists with content or it doesn't; that is the
        only signal worth acting on. This survives the move to comtypes: it is
        SolidWorks behaviour, not a marshalling artefact.
        """
        produced = out.exists() and out.stat().st_size > 0
        if produced and not reported_ok:
            self.notes.append(f"{what} {out.name}: API reported failure, file written OK")
        return "ok" if produced else "failed"

    def __enter__(self):
        try:
            self.app = cc.GetActiveObject("SldWorks.Application")
            self.attached = True
        except (OSError, WindowsError):
            self.app = cc.CreateObject("SldWorks.Application")
            self.attached = False
        for prop, value in (("Visible", self.visible), ("CommandInProgress", True)):
            # CommandInProgress suppresses modal dialogs that would otherwise
            # stall a batch run. Neither is essential; don't fail the run if
            # this SolidWorks build won't let us set them.
            try:
                setattr(self.app, prop, value)
            except Exception:
                pass
        self._ext_refs = self._set_external_refs(LOAD_EXTERNAL_REFS_NONE)
        return self

    def __exit__(self, *exc):
        self.close_all_opened()
        if self._ext_refs is not None:
            self._set_external_refs(self._ext_refs)
        try:
            self.app.CommandInProgress = False
        except Exception:
            pass
        return False

    def _set_external_refs(self, value: int):
        """
        Stop SolidWorks loading a part's IN-CONTEXT PARENT when the part opens.

        Measured: opening one `SC-0015.SLDPRT` brought 27 documents into memory,
        because the part carries an in-context reference to SC-A002 and
        SolidWorks helpfully loaded that assembly and all its components. Two
        consequences, both bad:

          - `CloseDoc` on the part does not unload them, so a batch accumulates
            documents until an open fails with swFileWithSameTitleAlreadyOpen
            (65536) -- which is exactly how compiling two parts from one
            assembly died on the second one.
          - Worse when it does NOT fail: an already-open document wins over
            anything on disk (DECISIONS.md 5.1), so a `cad/` copy loaded behind
            our back silently supplies geometry in place of the file we asked
            for.

        With this set, the same open brings in 1 document and closing returns
        to 0. Assembly components are unaffected -- they are components, not
        external references.

        Returns the previous value so __exit__ can restore it: this is a
        persisted global preference, not a per-session one, so leaving it
        changed would alter how SolidWorks behaves for the user afterwards.
        """
        try:
            previous = int(self.app.GetUserPreferenceIntegerValue(LOAD_EXTERNAL_REFS))
            self.app.SetUserPreferenceIntegerValue(LOAD_EXTERNAL_REFS, value)
            return previous
        except Exception:
            self.notes.append("could not set swLoadExternalReferences")
            return None

    # -- document lifecycle ------------------------------------------------

    def open_doc_count(self) -> int:
        try:
            return int(_m(self.app, "GetDocumentCount"))
        except Exception:
            return 0

    def close_all(self) -> None:
        """
        Close every open document.

        This is the load-bearing half of reference resolution (DECISIONS.md 5.1):
        an already-open document with a given filename wins over anything on
        disk, so a stale copy left open silently supplies the wrong geometry.
        """
        try:
            self.app.CloseAllDocuments(True)
        except Exception:
            pass

    def open(self, path: Path, read_only: bool = True):
        doctype = EXT_TO_DOCTYPE.get(path.suffix.lower())
        if doctype is None:
            raise ValueError(f"not a SolidWorks document: {path}")
        opts = OPEN_SILENT | (OPEN_READONLY if read_only else 0)
        # comtypes fills the [out] Errors/Warnings itself and returns
        # [errors, warnings, doc]. No VARIANT byref dance, and no convention
        # guessing -- that whole apparatus was a pywin32 workaround.
        result = self.app.OpenDoc6(str(path), doctype, opts, "", 0, 0)
        doc = _ret(result)
        errs = _outs(result)
        if doc is None:
            raise RuntimeError(
                f"could not open {path.name} (err={errs[0] if errs else '?'})"
            )
        self._opened.append(_m(doc, "GetTitle"))
        return doc

    def activate(self, doc) -> None:
        """Make a document the active one."""
        try:
            self.app.ActivateDoc3(_m(doc, "GetTitle"), False, 0, 0)
        except Exception:
            try:
                self.app.ActivateDoc2(_m(doc, "GetTitle"), False, 0)
            except Exception:
                pass

    def close(self, doc) -> None:
        try:
            title = _m(doc, "GetTitle")
        except Exception:
            return
        try:
            self.app.CloseDoc(title)
        except Exception:
            pass
        if title in self._opened:
            self._opened.remove(title)

    def close_all_opened(self) -> None:
        for title in list(self._opened):
            try:
                self.app.CloseDoc(title)
            except Exception:
                pass
        self._opened.clear()

    # -- inspection --------------------------------------------------------

    def has_sheet_metal(self, doc) -> bool:
        """
        True if the part has a sheet-metal feature.

        Detection is by *feature type*, not configuration name. SolidWorks does
        not auto-create a "flat-pattern" configuration, so the config-name
        heuristic misses virtually every real sheet-metal part -- which silently
        skips DXF export for exactly the parts that need it. Config name is kept
        only as a fallback for parts set up with a derived flat-pattern config.
        """
        if any(t in SHEET_METAL_FEATURES for _, t in self.feature_types(doc)):
            return True
        for cfg in self.config_names(doc):
            if "flat-pattern" in cfg.lower():
                return True
        return False

    def feature_types(self, doc) -> list:
        """
        [(feature name, type name)] for the whole tree, one sub-level deep.

        Each feature is read defensively: a single accessor that misbehaves
        must not abort the walk, or a sheet-metal part silently looks like it
        has no features at all and its DXF is quietly skipped.
        """
        out = []
        try:
            feat = _m(doc, "FirstFeature")
        except Exception:
            return out
        seen = 0
        while feat is not None and seen < 5000:  # cycle guard
            seen += 1
            try:
                out.append((_m(feat, "Name"), _m(feat, "GetTypeName2")))
            except Exception:
                pass
            try:
                sub = _m(feat, "GetFirstSubFeature")
                while sub is not None:
                    try:
                        out.append((_m(sub, "Name"), _m(sub, "GetTypeName2")))
                    except Exception:
                        pass
                    sub = _m(sub, "GetNextSubFeature")
            except Exception:
                pass
            try:
                feat = _m(feat, "GetNextFeature")
            except Exception:
                break
        return out

    def config_names(self, doc) -> list:
        try:
            names = _m(doc, "GetConfigurationNames")  # array, not [out] -- no _ret
            return [str(n) for n in names] if names else []
        except Exception:
            return []

    def bent_config(self, doc) -> Optional[str]:
        """The first configuration that is not a flat pattern."""
        for cfg in self.config_names(doc):
            if "flat-pattern" not in cfg.lower():
                return cfg
        return None

    def component_paths(self, doc) -> list:
        """
        Resolved on-disk paths of an assembly's components, recursively.

        Raises rather than returning [] on failure. `fetch --open` treats "no
        component resolved outside the set" as proof the set is self-contained,
        so an empty list from a *broken* call reads as a clean bill of health on
        the one check that exists to catch a broken vault. Nothing legitimately
        returns zero here: an assembly with no components is not an assembly.
        """
        out = []
        # GetComponents is IAssemblyDoc, not IModelDoc2 -- see _cast.
        comps = _cast(doc, "IAssemblyDoc").GetComponents(False)  # array, all levels
        for c in comps or []:
            # Elements arrive as bare IDispatch: the SAFEARRAY carries no
            # interface identity, so each one needs narrowing before it has a
            # GetPathName at all.
            p = _m(_cast(c, "IComponent2"), "GetPathName")
            if p:
                out.append(Path(str(p)))
        return out

    def dependencies(self, path: Path) -> set:
        """
        Referenced documents of a file, all levels, WITHOUT opening it.

        Catches part-to-part references -- mirror, derived, in-context -- that
        GetComponents cannot see because they are not assembly components.
        """
        out = set()
        for args in ((str(path), True, True, False), (str(path), True, True)):
            try:
                res = self.app.GetDocumentDependencies2(*args)  # array, not [out]
            except Exception:
                continue
            for v in res or []:
                s = str(v)
                if s.lower().endswith((".sldprt", ".sldasm")):
                    out.add(Path(s).stem.upper())
            if out:
                break
        return out

    # -- exports -----------------------------------------------------------

    def export_step(self, doc, out: Path, config: Optional[str] = None) -> str:
        """
        STEP export. Sheet metal is exported in its BENT configuration --
        otherwise the STEP is a flat pattern, which is not the part.

        `config` names the configuration to export, and is what makes one file
        yield several part numbers: HHCS.SLDPRT is SC-0304 in M8x20 and SC-0305
        in M8x60, and the STEP has to be the geometry of THAT configuration.
        Without it the active configuration is whatever was last shown, so
        three part numbers would quietly receive the same solid.

        An explicit `config` wins over the bent-configuration fallback --
        callers pass one only from the export closure, which has already
        excluded flat patterns.

        Note the STEP is written in INCHES for these models
        (CONVERSION_BASED_UNIT('INCH')); a bounding-box check that assumes
        millimetres will conclude a 2 lb bracket is 2.5 mm long.
        """
        self.activate(doc)
        restore = None
        try:
            current = str(_m(_m(doc, "GetActiveConfiguration"), "Name") or "")
            want = config
            if want is None and _m(doc, "GetType") == DOC_PART and self.has_sheet_metal(doc):
                want = self.bent_config(doc)
            if want and want.upper() != current.upper():
                restore = current
                doc.ShowConfiguration2(want)
                doc.ForceRebuild3(False)
        except Exception:
            pass

        _clear_readonly(out)
        ok = _save_as(doc, out, 0, SAVE_SILENT)
        if restore:
            try:
                doc.ShowConfiguration2(restore)
            except Exception:
                pass
        return self._verdict("STEP", out, ok)

    def export_image(self, doc, out: Path, config: Optional[str] = None) -> str:
        """
        A shaded isometric PNG of the model -- what the part looks like.

        `config` selects the configuration, same as export_step: three
        HHCS.SLDPRT configurations are three different bolts and must not share
        one picture.

        Measured on this install (build/imgprobe.py, build/imgprobe2.py):

          - `.png` and `.jpg` both work through ModelDocExtension::SaveAs.
            `.bmp` returns False and writes nothing; `.tif` writes 100 MB for
            the same view. PNG it is.
          - **Do not call ViewDisplayShaded().** It sets DisplayMode to 4
            (Shaded), dropping the edges -- these documents are already saved
            at 5 (Shaded With Edges), so calling it makes the picture worse.
            Setting DisplayMode explicitly is what holds.
          - Output is 6600x5100 -- SolidWorks is using PRINT capture, 22x17in
            at 300dpi, and it does not follow the viewport. That is bigger than
            anyone needs, but the files land around 60 kB because the image is
            mostly flat colour, and the governing preferences live in a
            constants typelib that is not generated here. Not worth guessing
            integer preference IDs to fix; revisit if the size ever matters.

        Costs about 2.8s per part.
        """
        self.activate(doc)
        restore = None
        try:
            current = str(_m(_m(doc, "GetActiveConfiguration"), "Name") or "")
            if config and config.upper() != current.upper():
                restore = current
                doc.ShowConfiguration2(config)
                doc.ForceRebuild3(False)
        except Exception:
            pass

        try:
            # 7 = swStandardViews_e.swIsometricView
            doc.ShowNamedView2("*Isometric", 7)
            doc.ViewZoomtofit2()
        except Exception:
            pass
        try:
            view = _m(doc, "ActiveView")
            if view is not None:
                view.DisplayMode = 5  # swViewDisplayMode_ShadedWithEdges
        except Exception:
            pass

        _clear_readonly(out)
        if out.exists():
            # Clear first so _verdict reflects THIS run rather than letting a
            # stale image pass as success.
            out.unlink()
        ok = _save_as(doc, out, 0, SAVE_SILENT)
        if restore:
            try:
                doc.ShowConfiguration2(restore)
            except Exception:
                pass
        return self._verdict("image", out, ok)

    def export_dxf(self, doc, out: Path, config: Optional[str] = None) -> str:
        """
        Sheet-metal flat pattern to DXF, straight off the model -- no drawing
        needed. This is the artifact the laser needs.

        `config` selects the configuration, for the same reason as export_step:
        a length variant cut from one file is a different flat pattern per
        configuration, and exporting whichever was last active would hand the
        laser the wrong part.

        Returns "ok", "failed", or "skipped" -- the last meaning the model has
        no flat pattern to export. That is a different thing from a broken
        export: it means the index and the model disagree about whether this
        part is sheet metal, which is a data question, not a tooling one.
        """
        if _m(doc, "GetType") != DOC_PART or not self.has_sheet_metal(doc):
            return "skipped"

        # Activate AND rebuild: a stale flat pattern on a component loaded as
        # part of an assembly won't resolve otherwise.
        self.activate(doc)
        try:
            if config:
                current = str(_m(_m(doc, "GetActiveConfiguration"), "Name") or "")
                if config.upper() != current.upper():
                    doc.ShowConfiguration2(config)
        except Exception:
            pass
        try:
            doc.ForceRebuild3(False)
        except Exception:
            pass

        align = [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
        EXPORT_SHEETMETAL = 1
        SM_GEOMETRY, SM_BENDLINES = 1, 4

        _clear_readonly(out)
        if out.exists():
            # Clear first so the on-disk check below reflects THIS run and a
            # stale DXF can't masquerade as success.
            out.unlink()

        src = _m(doc, "GetPathName")
        try:
            # ExportToDWG2 is IPartDoc, not IModelDoc2 -- see _cast.
            _cast(doc, "IPartDoc").ExportToDWG2(
                str(out),
                src,
                EXPORT_SHEETMETAL,
                True,
                align,
                False,
                False,
                SM_GEOMETRY | SM_BENDLINES,
                None,  # VBA passes Null here
            )
        except Exception:
            pass

        # Trust the file, not the boolean. ExportToDWG2 routinely writes a
        # perfectly good flat pattern and still returns False -- which is why
        # this cannot use the return value even now that marshalling is sane.
        return "ok" if (out.exists() and out.stat().st_size > 0) else "failed"

    def export_pdf(self, drawing_path: Path, out: Path, stamp=None) -> str:
        """
        PDF from a drawing.

        `stamp` is a `titleblock.Stamp` -- or bare initials, or None, both of
        which it coerces. Every field it names is written **in memory** before
        printing, on every render, to a definite value; see that module for why
        clearing beats leaving alone.

        `Set2` creates a property that is not there, so a drawing whose title
        block predates one of these names gains it in memory and is unaffected
        on disk.

        The drawing is closed without saving, so the on-disk SLDDRW keeps its
        original property values.
        """
        from . import titleblock

        marks = titleblock.coerce(stamp) or titleblock.Stamp()
        doc = self.open(drawing_path, read_only=True)
        try:
            self.activate(doc)
            # NOT wrapped in a blanket except. A failure here yields a PDF
            # carrying "NOT RELEASED - NOT FOR PRODUCTION" across a released
            # drawing, or an unstamped title block, and both look like ordinary
            # output. The caller records it as a problem against the part.
            mgr = doc.Extension.CustomPropertyManager("")
            for prop, value in marks.fields():
                mgr.Set2(prop, value)
            doc.ForceRebuild3(False)

            _clear_readonly(out)
            ok = _save_as(doc, out, 0, 0)
            return self._verdict("PDF", out, ok)
        finally:
            self.close(doc)

    # -- pack and go -------------------------------------------------------

    def pack_and_go(self, doc, out: Path, include_drawings: bool = True) -> list:
        """
        Copy a document and everything it references into `out`, **rewriting
        the references** to point at the copies.

        This is the only mechanism that makes a materialized set genuinely
        self-contained. Plain file copying is not enough: in-context and
        derived part references store absolute paths, so a local copy of the
        same name does not win and SolidWorks silently resolves back to cad/.
        On SC-A019 that left 25 of 287 references outside the set.

        Only reachable via comtypes -- see the module docstring.

        Returns the names GetDocumentNames reported. **Do not trust them as a
        manifest:** measured, it said 2 documents for a pack that wrote 4 files.
        It is read before SetSaveToName and evidently does not describe the
        final set.

        **Nothing in slimpdm calls this, and `export` must not.** Pack and Go is
        not byte-reproducible -- packing one assembly twice to the SAME
        destination yields different bytes each time, because SolidWorks stamps
        every document it rewrites. The vault is write-once and keyed on
        sha256, so packed bytes as frozen content would make `compare` report
        the whole tree as changed on every re-export. Measured in
        build/pgstable.py; DECISIONS.md 14.6.

        That leaves it usable only where nothing is being frozen -- rewriting a
        materialized set after `fetch` -- and even there
        ReplaceReferencedDocument is better targeted, because Pack and Go copies
        from wherever a reference currently RESOLVES, which for the references
        that need fixing is the wrong directory by definition.

        **It writes to the SOURCE document.** Measured: packing
        cad-v5/SC-0036.SLDASM left that file modified in the working tree, even
        though it was opened with read_only=True. `export` opens 122 files per
        run and dirties none of them, so this is Pack and Go specifically, not
        opening. Anything that calls this is editing the tree it packs from --
        check `git status` after.

        Kept because proving GetPackAndGo reachable at all is what forced the
        move off pywin32, and that finding must not be lost.
        """
        ext = doc.Extension
        pg = ext.GetPackAndGo()
        if pg is None:
            raise RuntimeError("GetPackAndGo returned nothing")

        # Defaults are wrong for this job in two ways, and both fail by
        # OMITTING files rather than erroring, which is the worst shape a
        # failure can take here -- the set looks fine until SolidWorks quietly
        # resolves the gap back to cad/.
        #
        #   IncludeToolboxComponents: Toolbox parts are excluded by default.
        #     HHCS, SHCS and NUT are precisely the parts SC-A019 reaches for.
        #   IncludeSuppressed: a suppressed component is still a stored
        #     reference. `export` drops it from the BOM deliberately, but the
        #     file must travel or the assembly opens with it dangling.
        for prop, value in (
            ("IncludeDrawings", include_drawings),
            ("IncludeToolboxComponents", True),
            ("IncludeSuppressed", True),
            ("IncludeSimulationResults", False),
            ("FlattenToSingleFolder", True),
        ):
            try:
                setattr(pg, prop, value)
            except Exception:
                self.notes.append(f"pack and go: could not set {prop}")

        names = list(_m(pg, "GetDocumentNames") or [])

        out.mkdir(parents=True, exist_ok=True)
        # SetSaveToName(True, dir): True = save to this folder rather than
        # alongside the originals. Returns False if it will not take the path.
        if not pg.SetSaveToName(True, str(out)):
            raise RuntimeError(f"Pack and Go refused the destination: {out}")
        ext.SavePackAndGo(pg)
        return [str(n) for n in names]

    def pack_and_go_count(self, doc) -> int:
        try:
            return int(doc.Extension.GetPackAndGo().GetDocumentNamesCount())
        except Exception:
            return 0


def _clear_readonly(path: Path) -> None:
    import os
    import stat

    if path.exists():
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass


def probe(paths_to_open: list) -> int:
    """
    `slimpdm sw-probe` -- report what the SolidWorks COM surface actually
    returns for this install. Exports nothing. Safe to run repeatedly.
    """
    from . import paths as P

    with SolidWorks(visible=True) as sw:
        print(f"attached to running SolidWorks: {sw.attached}")
        print(f"open documents: {sw.open_doc_count()}")
        root = P.repo_root()
        for raw in paths_to_open:
            p = Path(raw)
            if not p.is_absolute():
                p = root / p
            if not p.exists():
                print(f"  {p}: not found")
                continue
            try:
                doc = sw.open(p, read_only=True)
            except Exception as exc:
                print(f"  {p.name}: open failed -- {exc}")
                continue
            try:
                print(f"  {p.name}")
                print(f"    GetTitle        -> {_m(doc, 'GetTitle')!r}")
                print(f"    GetType         -> {_m(doc, 'GetType')!r}")
                print(f"    configurations  -> {sw.config_names(doc)}")
                print(f"    sheet metal     -> {sw.has_sheet_metal(doc)}")
                if p.suffix.lower() == ".sldasm":
                    try:
                        print(f"    components      -> {len(sw.component_paths(doc))}")
                    except Exception as exc:
                        print(f"    components      -> FAILED {type(exc).__name__}: {exc}")
                    print(f"    pack-and-go set -> {sw.pack_and_go_count(doc)}")
                print(f"    dependencies    -> {len(sw.dependencies(p))}")
            finally:
                sw.close(doc)
    return 0
