"""
`slimpdm compare <dir>` -- diff a staged export against the vault.

The review gate. V3's only defence against shipping a wrong revision was a
check that ran *after* materializing files; here the diff is an explicit step
you read before anything is written.

The case this exists for is **content changed, REV didn't** -- you edited a
part and forgot to bump it. Merging that would either silently overwrite a
frozen revision or, worse, leave two different geometries both calling
themselves V5.
"""

from __future__ import annotations

from pathlib import Path

from . import paths, store, vault as vaultmod

# Outcomes, worst first. `merge` refuses on anything in BLOCKING.
NEEDS_BUMP = "content differs, REV not bumped"
BAD_REV = "REV is not a positive integer"
REV_SPLIT = "REV disagrees with the document-level property"
BEHIND = "vault already has a higher revision"
NO_FILES = "no files listed"
NO_DERIVATIVES = "no derivatives -- run `slimpdm compile` first"
NEW = "new revision"
UNCHANGED = "already in the vault, identical"

# NEEDS_BUMP is deliberately NOT here.
#
# It used to be, and `--redline` was the flag that waived it. That flag waived
# the whole set, so a note explaining a redline also bought you a revision
# frozen without its derivatives -- into a vault that is write-once, where it
# can never gain them. The waiver was one bit for five different problems.
#
# Re-staging a part whose content moved without a REV bump is now an ordinary
# merge: the patch layout keeps the revision it replaces in the patch that
# introduced it, so nothing is lost and `resolve` simply prefers the later one.
# Being told about it is a job for the page you tick the box on, not for a gate
# that stops the merge.
#
# What is left blocking is data that is WRONG, not data that is newer: a REV
# that is not a number, a REV the drawing contradicts, a record with no files,
# and a revision with no derivatives. None of those become acceptable because
# somebody typed a reason.
BLOCKING = {BAD_REV, REV_SPLIT, NO_FILES, NO_DERIVATIVES}

# Merging one of these replaces bytes already frozen. Nothing refuses -- the
# front end says so before you tick it, and the patch records it.
REPLACES_FROZEN = {NEEDS_BUMP}

# Bookkeeping the tools write INTO the staging directory. Everything else
# matching *.json is a part record. Kept in one place because `derive` reads
# the same directory and must agree about what is a part -- `derive-manifest`
# read as a record reports `REV=None`, which is blocking, so the whole merge
# refuses over a file the tool wrote itself.
NOT_A_PART = {"EXPORT", "derive-manifest", "MANIFEST"}  # matched on STEM, so format-agnostic

# The roles a human actually edits. Everything else in `files[]` -- step, pdf,
# dxf -- is regenerated output.
#
# Only these decide "content changed, REV not bumped", and that is load-bearing
# rather than tidiness: SolidWorks derivative export is NOT byte-reproducible.
# Measured, 24 STEPs regenerated twice from identical unchanged CAD came out 24
# different files (the STEP header carries an export timestamp). Hashing them
# into the bump decision made re-exporting an untouched tree report all 130
# parts as changed, which blocks every merge and drowns the one signal this
# command exists to carry. Derivative hashes stay in the index -- they are the
# integrity record for what was frozen -- they just do not vote here.
DESIGN_ROLES = {"source", "slddrw"}


def derived_roles() -> set:
    """The roles `derive` produces. Imported lazily -- derive owns the list."""
    from .derive import ROLE_EXT

    return set(ROLE_EXT)


def _design_files(files: list) -> dict:
    """{name: sha256} for the files that represent the design itself."""
    return {
        f["name"]: f.get("sha256")
        for f in files
        if f.get("role") in DESIGN_ROLES
    }


def frozen(pn: str, rev):
    """The frozen revision, or None. Located by walking the vault's patches."""
    return vaultmod.find(pn, int(rev))


def vault_file(patch: Path, pn: str, rev, name: str) -> Path:
    """
    <patch>/SC-0305.V5.SLDPRT -- the frozen copy, named for the part number
    rather than the source file. HHCS.SLDPRT backs three part numbers, so the
    source filename cannot identify a revision. `source` in the index records
    the original name so `fetch` can restore it.
    """
    return patch / f"{pn}.V{rev}{Path(name).suffix}"


def _revs_of(pn: str) -> list:
    return vaultmod.revs_of(pn)


def load(directory: Path) -> list:
    """Read the staged part records, newest-looking first for stable output."""
    recs = []
    for p in store.iter_indexes(directory):
        if p.stem in NOT_A_PART:
            continue
        try:
            recs.append((p, store.read_index(p)))
        except Exception as exc:
            recs.append((p, {"_error": str(exc)}))
    return recs


def classify(directory: Path, rec: dict) -> tuple:
    """(outcome, detail) for one staged part."""
    if "_error" in rec:
        return BAD_REV, rec["_error"]

    pn, rev = rec.get("pn"), rec.get("rev")
    if not (isinstance(rev, (int, str)) and str(rev).strip().isdigit() and int(rev) > 0):
        return BAD_REV, f"REV={rev!r}"
    rev = int(rev)

    # The record versions (file, configuration) and reads the configuration's
    # REV. A drawing's title block resolves against the document, so when the
    # two disagree the PDF in this very directory prints a different revision
    # from the record beside it -- and both are shipped together. Which one is
    # right is a question for whoever owns the part, so refuse rather than pick.
    split = rec.get("rev_doclevel")
    if split:
        return REV_SPLIT, f"config says V{rev}, document says V{split}"

    files = rec.get("files") or []
    if not files:
        return NO_FILES, "index lists no files"

    fr = frozen(pn, rev)
    if fr is None:
        existing = _revs_of(pn)
        if existing and max(existing) > rev:
            return BEHIND, f"vault has V{max(existing)}, staged is V{rev}"
        # The vault is WRITE-ONCE, so a revision frozen without its STEP / PDF
        # / DXF can never be given them -- the only remedy is a redline, which
        # breaks the guarantee everything else leans on. Refusing here is the
        # one check that makes the "derive before check-in" ordering real
        # rather than a thing you have to remember: it holds no matter which
        # commands were run, in which order.
        #
        # Only NEW revisions are held to it. A revision already in the vault is
        # already frozen, and re-staging it is not the moment to relitigate.
        # A KiCAD part IS its zip and a kit IS its definition file -- there
        # is no STEP or drawing PDF that could be missing, so the gate that
        # exists to stop an incomplete SolidWorks revision being frozen does
        # not apply to either.
        if rec.get("kind") not in ("kicad", "kit") and not any(
            f.get("role") in derived_roles() for f in files
        ):
            return NO_DERIVATIVES, f"V{rev} has only {', '.join(sorted({f.get('role','?') for f in files}))}"
        return NEW, f"V{rev}" + (f" (vault has V{max(existing)})" if existing else "")

    # A revision with this number is already frozen. Identical content means
    # this was merged before and is a no-op; different content is the error the
    # whole command exists to catch.
    fz = _design_files(fr.record.get("files", []))
    st = _design_files(files)
    if fz == st:
        return UNCHANGED, f"V{rev}"

    diff = [n for n in sorted(set(fz) | set(st)) if fz.get(n) != st.get(n)]
    return NEEDS_BUMP, f"V{rev} differs in: {', '.join(diff[:4])}"


def stranded_parents(recs: dict) -> list:
    """
    Staged revisions that the vault's assemblies will not reach.

    `(child, staged_rev, parent, parent_rev, pinned_rev)` for every case where
    a staged part gets a NEW revision while the newest frozen revision of an
    assembly using it still pins an older one -- and that assembly is not
    itself in this staging directory.

    A frozen BOM names the exact child revisions it was built from, which is
    what makes `fetch` deterministic. The cost is that revising a part in
    isolation does not propagate: `SC-0019.V6` can be frozen while every
    assembly containing it still resolves `SC-0019.V5`, so the new revision
    exists and nothing reaches it. Compiling only the parts you edited is
    exactly when this happens.

    A WARNING, not a blocker. Releasing a part on its own -- for a vendor, for
    manufacture -- is legitimate, and so is revising parents in a later patch.
    What is not legitimate is not being told.
    """
    from . import vault as vaultmod

    staged = {pn: _int(r.get("rev")) for pn, r in recs.items()}
    resolved = vaultmod.resolve()
    latest: dict = {}
    for (pn, rev), r in resolved.items():
        if pn not in latest or rev > latest[pn][0]:
            latest[pn] = (rev, r.record)

    out = []
    for parent, (prev, prec) in sorted(latest.items()):
        if parent in staged:
            continue                      # this release updates it too
        for line in prec.get("bom", []) or []:
            child = str(line.get("pn"))
            want = staged.get(child)
            if want is None:
                continue
            pinned = _int(line.get("rev"))
            if pinned is not None and want is not None and want > pinned:
                out.append((child, want, parent, prev, pinned))
    return out


def _int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def run(directory: str, quiet: bool = False) -> int:
    root = paths.repo_root()
    d = Path(directory)
    if not d.is_absolute():
        d = root / d
    if not d.is_dir():
        print(f"no such directory: {d}")
        return 2

    recs = load(d)
    if not recs:
        print(f"nothing staged in {d}")
        return 2

    buckets: dict = {}
    for path, rec in recs:
        outcome, detail = classify(d, rec)
        buckets.setdefault(outcome, []).append((rec.get("pn", path.name), detail))

    blocking = sum(len(v) for k, v in buckets.items() if k in BLOCKING)

    if not quiet:
        print(f"{d.name}: {len(recs)} staged parts")
        for outcome in (NEEDS_BUMP, BAD_REV, REV_SPLIT, NO_FILES, NO_DERIVATIVES,
                        BEHIND, NEW, UNCHANGED):
            rows = buckets.get(outcome)
            if not rows:
                continue
            mark = "!!" if outcome in BLOCKING else (
                "~~" if outcome in REPLACES_FROZEN else "  ")
            print(f"\n{mark} {outcome} ({len(rows)}):")
            for pn, detail in sorted(rows)[:25]:
                print(f"     {pn:<18} {detail}")
            if len(rows) > 25:
                print(f"     ... {len(rows) - 25} more")

        stranded = stranded_parents({r.get("pn"): r for _, r in recs if r.get("pn")})
        if stranded:
            kids = sorted({c for c, *_ in stranded})
            print(f"\n!! {len(stranded)} frozen assembly revision(s) will NOT reach "
                  f"{len(kids)} newly revised part(s):")
            for child, want, parent, prev, pinned in stranded[:15]:
                print(f"     {parent}.V{prev} still pins {child}.V{pinned}"
                      f"   (staging has V{want})")
            if len(stranded) > 15:
                print(f"     ... {len(stranded) - 15} more")
            print("   Not blocking -- releasing a part on its own is legitimate.")
            print("   But nothing in the vault reaches the new revision until the")
            print("   parent is revised too.")

        replacing = sum(len(v) for k, v in buckets.items() if k in REPLACES_FROZEN)
        if replacing:
            print(f"\n~~ {replacing} revision(s) would REPLACE bytes already frozen.")
            print("   Not blocking. SolidWorks rewrites a document completely on every")
            print("   save, so this is more often a re-save than a design change --")
            print("   opening a part and closing it is enough to cause it. If the")
            print("   design really moved, bump REV in SolidWorks (configuration-")
            print("   specific properties) and re-compile instead, so both revisions")
            print("   exist. Merging replaces the frozen copy with today's bytes; the")
            print("   copy it replaces stays in the patch that introduced it.")

        if blocking:
            print(f"\n{blocking} blocking problem(s) -- merge will refuse.")
            # One remedy per KIND of problem. A single "bump REV and re-export"
            # line is wrong advice for a staging directory that just needs
            # `derive` run over it.
            if buckets.get(BAD_REV):
                print("  REV: for CAD, set it in SolidWorks in the")
                print("       CONFIGURATION-specific properties and re-compile. For a")
                print("       KiCAD part, set `rev:` in the project's slimpdm.yaml.")
            if buckets.get(REV_SPLIT):
                print("  REV disagrees: the part carries a REV on the configuration")
                print("       AND one on the document, and they differ. The drawing")
                print("       prints the document's; this index reads the")
                print("       configuration's. Decide which is the real revision, set")
                print("       BOTH to it in SolidWorks, and re-compile. `props --apply")
                print("       --rev N` stamps the configuration level and leaves the")
                print("       document level alone, which is how they drift apart.")
            if buckets.get(NO_DERIVATIVES):
                print("  derivatives: re-run compile with --derive-only. The vault")
                print("       is write-once, so a revision cannot gain them later.")
            if buckets.get(NO_FILES):
                print("  no files: the export is incomplete -- re-export.")
        else:
            new = len(buckets.get(NEW, []))
            print(f"\nclean. {new} revision(s) would be added to the vault.")

    return 1 if blocking else 0
