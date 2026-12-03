"""
slimpdm command line entry point. Argument parsing and dispatch, nothing else --
every command is one call into `api`, which is the same thing the web front end
calls. See docs/DESIGN.md.

Only `compile`, `props`, `props-csv`, `prune` and `sw-probe` need a SolidWorks seat; `compare`,
`merge`, `fetch`, `site` and `server` are pure file operations, and `fetch`
needs one only for `--open`, where it verifies the set it just materialized.
"""

import argparse
import sys

DESCRIPTION = """File-based PDM. The directory you run this from IS the project: its cad/,
build/ and vault/ are what every command reads and writes.

  cd /d/sc/hardware && slimpdm server

`server` is the way in. It runs every command below from a browser, with the
diff on screen before you merge, a job log while a compile runs, and the vault
browsable by part and by patch. The command line does exactly the same things
through exactly the same code, and is the right tool for a script, for a
resume-after-a-crash, and for the flags a form has no room for.
"""

EPILOG = """the usual cycle:
  slimpdm compile cad/V6.build.yaml      CAD -> a staging directory in build/
  slimpdm compare build/V6               the review gate: what would change
  slimpdm merge   build/V6 --note "why"  freeze it into the vault as a patch
  slimpdm fetch   SC-A013 build/view     an assembly and everything it pins

reading, no SolidWorks needed:
  slimpdm site vault                     browsable pages for the whole vault
  slimpdm fetch-patch <patch>            everything one merge froze

`slimpdm <command> --help` for the flags of any one of them.
"""


def args_top(args) -> int:
    """`--top` where the subcommand has one; a sane default where it does not."""
    return getattr(args, "top", 20)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="slimpdm",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="<command>")

    ex = sub.add_parser(
        "compile",
        help="CAD -> a staging directory: index, BOM, STEP/PDF/DXF/PNG. The only command that needs SolidWorks",
    )
    ex.add_argument(
        "target",
        nargs="*",
        help="a build spec (cad/V6TEST.build.yaml) or one or more CAD files. "
        "Several CAD files are compiled into ONE directory, sharing a closure",
    )
    ex.add_argument(
        "-o",
        "--out",
        default=None,
        help="output directory; overrides the one a build spec implies",
    )
    ex.add_argument("--dry-run", action="store_true", help="report without writing")
    # Three-state on purpose: unset leaves the spec's `children:` alone, and
    # either flag overrides it for this run without editing the file.
    ex.add_argument("--children", dest="children", action="store_true", default=None,
                    help="walk the reference closure of every source (the default)")
    ex.add_argument("--no-children", dest="children", action="store_false",
                    help="build only the named sources; pin every child to the "
                         "revision the vault already holds")
    ex.add_argument(
        "--no-derive",
        dest="derive",
        action="store_false",
        help="index only, generate no artifacts (merge will then refuse the result)",
    )
    ex.add_argument(
        "--derive-only",
        action="store_true",
        help="skip the indexing pass and generate artifacts into an existing "
        "staging directory -- same command line as a full run plus this flag, "
        "for resuming after SolidWorks dies partway through",
    )
    ex.add_argument(
        "--recover-released",
        dest="recover_released",
        action="store_true",
        help="reuse released artifacts from cad_export/ where they exist. Only "
        "correct when compiling the generation that was actually released",
    )
    ex.add_argument(
        "--recover",
        default=None,
        help="comma-separated dirs to recover released artifacts from",
    )
    ex.add_argument("--only", default=None, help="limit to roles: step,pdf,dxf,png")
    ex.add_argument(
        "--released-by",
        "--stamp",
        dest="stamp",
        default=None,
        help="releaser's initials -- fills RELEASED BY / DRAFTED BY / DRAWN BY in the "
        "drawing's title block; omit for historical revisions",
    )
    ex.add_argument(
        "--release-date",
        dest="released_date",
        default=None,
        help="release date as YYYY-MM-DD or DDMONYYYY (default: today)",
    )
    ex.add_argument(
        "--watermark",
        default=None,
        help="watermark text; default is none, which is what makes a PDF a "
        "release. Use it for builds that are not: PRELIMINARY, FOR QUOTE",
    )
    ex.add_argument(
        "--limit", type=int, default=None, help="stop after N artifacts (for a trial run)"
    )
    ex.add_argument(
        "--no-site",
        dest="build_site",
        action="store_false",
        help="skip generating index.html for the staging directory",
    )
    ex.add_argument(
        "--drawing-package",
        dest="drawing_package",
        action="store_true",
        default=None,
        help="also write <name>.drawings.pdf, every drawing in one file "
        "(a spec turns this on with `drawing-package: true`)",
    )

    dw = sub.add_parser(
        "drawings",
        help="concatenate a build's drawing PDFs into <name>.drawings.pdf, "
        "root-first down the BOM, bookmarked by part number",
    )
    dw.add_argument("dir", help="a build directory, e.g. build/V6")
    dw.add_argument("--name", default=None,
                    help="file name stem; default is the directory's name")

    cp = sub.add_parser("compare", help="the review gate: what a merge would change, and what is wrong")
    cp.add_argument("dir", nargs="?", default="build/export")

    mg = sub.add_parser("merge", help="freeze a staging directory into the vault as a patch")
    mg.add_argument("dir", nargs="?", default="build/export")
    mg.add_argument("--dry-run", action="store_true")
    mg.add_argument("--note", default="", help="what this patch is for; recorded in PATCH.yaml")
    mg.add_argument("--select", default="",
                    help="a selection file saved from the site's Merge view; "
                         "only the revisions it lists are frozen")
    mg.add_argument("--name", dest="patch_name", default="",
                    help="patch name (default: the staging directory's name)")

    ft = sub.add_parser("fetch", help="materialize a revision and everything it pins, read-only")
    ft.add_argument("target", help="e.g. SC-A019.V5, or SC-A019 for latest")
    ft.add_argument("into", nargs="?", default="build/fetch", help="output directory")
    ft.add_argument("--open", dest="open_sw", action="store_true",
                    help="open in SolidWorks and verify every reference resolves inside")

    fp = sub.add_parser(
        "fetch-patch",
        help="the working state AS OF a patch -- it and all its priors "
             "(default: tmp/<patch>)",
    )
    fp.add_argument("name", help="patch directory name, e.g. 2026AUG01-1040-v5-seed")
    fp.add_argument("into", nargs="?", default="",
                    help="output directory (default: tmp/<patch name>)")
    fp.add_argument("--all-revs", dest="all_revs", action="store_true",
                    help="also write superseded revisions into superseded/, "
                         "keeping their versioned names")

    st = sub.add_parser(
        "site", help="write browsable pages for a staging directory or the vault"
    )
    st.add_argument("dir", nargs="?", default="build/export",
                    help="staging directory, or the vault")
    st.add_argument("-o", "--out", default=None,
                    help="where to write (vault mode defaults to build/vault-site; "
                         "the vault itself is never written into)")
    st.add_argument("--thumb", type=int, default=400, help="thumbnail size in px (default 400)")
    st.add_argument("--rethumb", action="store_true",
                    help="re-encode every thumbnail. Both commands already rebuild every page from the files on disk; the thumbnail skip is keyed on the source image mtime, so this is only for when the encoder or --thumb changed")
    st.add_argument("--open", dest="open_browser", action="store_true",
                    help="open the page when it is written")

    pb = sub.add_parser(
        "publish",
        help="the site as a directory you can serve, links resolved for it",
        description=(
            "Writes the pages `site` writes, with every artifact link resolved "
            "against where the file will actually be: the light artifacts "
            "(PNG/PDF/DXF by default) copied into the output directory, the "
            "heavy ones (STEP, SLDPRT/SLDASM, SLDDRW) linked to --link-base. "
            "Without a --link-base the uncopied links are omitted rather than "
            "written broken."
        ),
    )
    pb.add_argument("dir", nargs="?", default="vault",
                    help="staging directory, or the vault (default: vault)")
    pb.add_argument("-o", "--out", default="",
                    help="where to write (default: build/<dir>-public)")
    pb.add_argument("--link-base", dest="link_base", default="",
                    help="URL of the directory being published, e.g. the vault "
                         "in a Gitea repo; a blob's path within it is appended")
    pb.add_argument("--copy", default="",
                    help="comma-separated roles to copy in (default: png,pdf,dxf; "
                         "keep pdf here or the drawing iframes will not render)")
    pb.add_argument("--thumb", type=int, default=400,
                    help="thumbnail size in px (default 400)")
    pb.add_argument("--rethumb", action="store_true",
                    help="re-encode every thumbnail. Both commands already rebuild every page from the files on disk; the thumbnail skip is keyed on the source image mtime, so this is only for when the encoder or --thumb changed")
    pb.add_argument("--start", default="",
                    help="write START-HERE.html pointing at this part, e.g. "
                         "SC-FULLKIT -- a front door for a directory somebody "
                         "opens rather than browses to")

    kc = sub.add_parser(
        "kicad", help="zip a KiCAD project into a staging directory as a part"
    )
    kc.add_argument("project", help="the project directory, or its .kicad_pro")
    kc.add_argument("-o", "--out", default="",
                    help="staging directory (default: build/<pn>); point it at an "
                         "existing one to release a board alongside an assembly")

    bp = sub.add_parser(
        "bom-pn",
        help="read or set the part number a configuration shows in a BOM",
        description=(
            "SolidWorks records a part number as the configuration's "
            "AlternateName plus BOMPartNoSource, not as a custom property, and "
            "every index slimpdm writes reads it. With no --set this reports "
            "what each configuration says and where that comes from. With "
            "--set it writes the value as USER SPECIFIED on every "
            "configuration of the file -- one file, one part number, however "
            "many configurations. Read-only until --apply."
        ),
    )
    bp.add_argument("files", nargs="+", help="SLDPRT/SLDASM files, or bare names in cad/")
    bp.add_argument("--set", dest="set_to", default="",
                    help="the part number to write (default: report only)")
    bp.add_argument("--only", default=None,
                    help="comma-separated configuration names; default is all of them")
    bp.add_argument("--cad-dir", default=None, help="default: cad/")
    bp.add_argument("--apply", action="store_true", help="write (default: dry run)")

    kt = sub.add_parser(
        "kit",
        help="stage a kit -- a part that is nothing but a bill of materials",
        description=(
            "A kit has no CAD: it is a `pn`, a `rev` and a list of parts, and "
            "once merged it weighs, costs and fetches like anything else. A "
            "bom line with no `rev:` is pinned to the newest revision in the "
            "vault, and the pinned number is what the record carries."
        ),
    )
    kt.add_argument("definition", help="the .kit.yaml, e.g. kits/SC-FULLKIT.kit.yaml")
    kt.add_argument("-o", "--out", default="",
                    help="staging directory (default: build/<pn>); point it at an "
                         "existing one to release a kit alongside its assemblies")

    wt = sub.add_parser(
        "weight", help="roll a nested BOM up into a weight, and say where it comes from"
    )
    wt.add_argument("pn", help="part number, e.g. SC-A013")
    wt.add_argument("--rev", type=int, default=None, help="default: the latest in the vault")
    wt.add_argument("-n", "--top", type=int, default=15, help="how many contributors to list")

    tm = sub.add_parser(
        "time",
        help="how long an assembly takes to build, from ops/",
        description=(
            "Rolls shop time up a nested BOM. An assembly's own time ADDS to "
            "its children's -- the parts were made, and then they were "
            "assembled -- which is why this cannot be read off the weight "
            "roll-up. Setup is counted once per part number however many you "
            "build; run time scales with the pieces."
        ),
    )
    tm.add_argument("pn", help="part number, e.g. SC-A013")
    tm.add_argument("--rev", type=int, default=None, help="default: the latest in the vault")
    tm.add_argument("--qty", type=float, default=1.0, help="how many to build (default 1)")
    tm.add_argument("-n", "--top", type=int, default=15,
                    help="how many contributors to list")

    ct = sub.add_parser(
        "cost", help="what an assembly costs to buy, from quotes/"
    )
    ct.add_argument("pn", help="part number, e.g. SC-A013")
    ct.add_argument("--rev", type=int, default=None, help="default: the latest in the vault")
    ct.add_argument("--qty", type=float, default=1.0, help="how many to build (default 1)")
    ct.add_argument("--as-of", dest="as_of", default=None, metavar="YYYY-MM-DD",
                    help="price against the quotes that were live on this day "
                         "(default today) -- what did this cost in June")

    sv = sub.add_parser(
        "server", help="RECOMMENDED. Everything above, from a browser on 127.0.0.1"
    )
    sv.add_argument("--port", type=int, default=8713)
    sv.add_argument("--host", default="127.0.0.1",
                    help="default 127.0.0.1 -- anything else exposes actions with no auth")
    # Three spellings, one flag. `--no-open` was the only one for a while and
    # is what any existing script says, so it keeps working rather than being
    # renamed out from under it.
    sv.add_argument("--nolaunch", "--no-launch", "--no-open",
                    dest="open_browser", action="store_false",
                    help="do not open a browser on start; just listen")

    sp = sub.add_parser(
        "sw-probe", help="report what the SolidWorks COM surface actually returns"
    )
    sp.add_argument("path", nargs="*", help="documents to open and inspect")

    us = sub.add_parser(
        "usage", help="which geometry is actually referenced by an assembly?"
    )
    us.add_argument("--cad-dir", default=None, help="default: cad-v5/")
    us.add_argument("-v", "--verbose", action="store_true", help="per-assembly counts")

    pr = sub.add_parser(
        "props", help="migrate metadata to config-specific properties; stamp REV"
    )
    pr.add_argument("--cad-dir", default=None, help="default: cad-v5/")
    pr.add_argument("--apply", action="store_true", help="write (default: dry run)")
    pr.add_argument("--rev", type=int, default=5, help="REV to stamp (default 5)")
    pr.add_argument("--limit", type=int, default=None, help="first N files only")
    pr.add_argument("--only", default=None, help="comma-separated part stems")
    pr.add_argument(
        "--delete-doc-props",
        dest="delete_doc",
        action="store_true",
        help="also remove document-level properties (breaks $PRP: drawing notes)",
    )

    pc = sub.add_parser(
        "props-csv",
        help="write metadata back into CAD from an edited CSV",
        description=(
            "Writes TYPE/DESCRIPTION/FINISH/LENGTH/OD/WD from a CSV into the "
            "configuration named by each row, and gives WEIGHT the literal "
            "unit its SW-Mass link does not carry. A blank cell leaves the "
            "property alone; MATERIAL and WEIGHT values are compared against "
            "what the document resolves, never written as literals. "
            "Read-only until --apply."
        ),
    )
    pc.add_argument("csv", help="the edited CSV; needs SOURCE and CONFIG columns")
    pc.add_argument("--cad-dir", default=None, help="default: cad/")
    pc.add_argument("--apply", action="store_true", help="write (default: dry run)")
    pc.add_argument("--unit", default="lb",
                    help="the literal mass unit to write (default lb)")
    pc.add_argument("--force-unit", action="store_true",
                    help="write the unit even where the geometry does not "
                         "measure as that unit")
    pc.add_argument("--no-rev-check", dest="rev_check", action="store_false",
                    help="write rows whose configuration is not at the REV the "
                         "CSV was read at")
    pc.add_argument("--only", default=None, help="comma-separated part numbers")
    pc.add_argument("--limit", type=int, default=None, help="first N files only")
    pc.add_argument("--spec", default="CSVFIX",
                    help="build spec to write beside the CAD (default CSVFIX)")

    pn = sub.add_parser(
        "prune",
        help="delete document-level properties; cut config properties back to the keep list",
        description=(
            "Deletes every document-level custom property and every "
            "config-level property outside "
            "TYPE/WEIGHT/MATERIAL/REV/DESCRIPTION/FINISH/LENGTH/OD/WD. "
            "Never writes a value -- REV is reported but never stamped, so "
            "configuration revisions survive untouched. Read-only until "
            "--apply."
        ),
    )
    pn.add_argument("--cad-dir", default=None, help="default: cad/")
    pn.add_argument("--apply", action="store_true", help="write (default: dry run)")
    pn.add_argument("--limit", type=int, default=None, help="first N files only")
    pn.add_argument("--only", default=None, help="comma-separated part stems")
    pn.add_argument(
        "--from-build",
        default=None,
        metavar="DIR",
        help="only files listed in DIR/EXPORT.yaml, e.g. build/FULL",
    )
    pn.add_argument(
        "--keep-doc-props",
        dest="keep_doc",
        action="store_true",
        help="leave document-level properties alone (config prune only)",
    )
    pn.add_argument(
        "--rescue",
        action="store_true",
        help="copy a keep-list value held only at document level down to the "
             "configurations before deleting it",
    )

    args = ap.parse_args(argv)

    if args.cmd == "usage":
        from . import usage

        return usage.run(cad_dir=args.cad_dir, verbose=args.verbose)

    if args.cmd == "props":
        from . import props

        return props.run(
            cad_dir=args.cad_dir,
            apply=args.apply,
            rev=args.rev,
            limit=args.limit,
            only=set(args.only.split(",")) if args.only else None,
            delete_doc=args.delete_doc,
        )

    if args.cmd == "props-csv":
        from . import fromcsv

        return fromcsv.run(
            csv_path=args.csv,
            cad_dir=args.cad_dir,
            apply=args.apply,
            unit=args.unit,
            force_unit=args.force_unit,
            rev_check=args.rev_check,
            only=set(args.only.split(",")) if args.only else None,
            limit=args.limit,
            spec=args.spec,
        )

    if args.cmd == "prune":
        from . import props

        return props.prune(
            cad_dir=args.cad_dir,
            apply=args.apply,
            limit=args.limit,
            only=set(args.only.split(",")) if args.only else None,
            from_build=args.from_build,
            keep_doc=args.keep_doc,
            rescue=args.rescue,
        )

    if args.cmd == "compile":
        from . import api

        try:
            return api.compile(
                targets=args.target,
                out=args.out,
                derive_only=args.derive_only,
                no_derive=not args.derive,
                recover=args.recover,
                recover_released=args.recover_released,
                only=args.only,
                stamp=args.stamp,
                released_date=args.released_date,
                watermark=args.watermark,
                limit=args.limit,
                dry_run=args.dry_run,
                build_site=args.build_site,
                children=args.children,
                drawing_package=args.drawing_package,
            )
        except api.Refused as exc:
            print(exc)
            return 2
        except Exception as exc:
            print(f"{exc}")
            return 2

    if args.cmd == "drawings":
        from . import api

        try:
            return api.drawings(args.dir, name=args.name)
        except Exception as exc:
            print(f"{exc}")
            return 2

    if args.cmd == "compare":
        from . import api

        return api.compare(args.dir)

    if args.cmd == "merge":
        from . import api

        return api.merge(args.dir, dry_run=args.dry_run,
                         note=args.note, patch_name=args.patch_name,
                         select=args.select)

    if args.cmd == "fetch":
        from . import api

        return api.fetch(args.target, args.into, open_sw=args.open_sw)

    if args.cmd == "publish":
        from . import api

        return api.publish(args.dir, out=args.out, link_base=args.link_base,
                           copy=args.copy, thumb=args.thumb,
                           start=args.start, rethumb=args.rethumb)

    if args.cmd == "kicad":
        from . import api

        return api.kicad(args.project, args.out)

    if args.cmd == "bom-pn":
        from . import api

        return api.bom_pn(args.files, set_to=args.set_to,
                          only=set(args.only.split(",")) if args.only else None,
                          apply=args.apply, cad_dir=args.cad_dir)

    if args.cmd == "kit":
        from . import api

        return api.kit(args.definition, args.out)

    if args.cmd == "weight":
        from . import api, rollup

        node = api.weigh(args.pn, args.rev)
        own, rolled = node.own, node.rolled
        print(f"{args.pn}.V{node.rev}")
        print(f"  own (SolidWorks) : {'--' if own is None else format(own, '.3f') + ' lb'}")
        print(f"  BOM rolls up to  : {'--' if rolled is None else format(rolled, '.3f') + ' lb'}")
        d = rollup.discrepancy(node)
        if d is not None:
            print(f"  difference       : {d:+.3f} lb"
                  + ("   <- the assembly weighs more than its BOM accounts for"
                     if d > 0.05 else ""))
        if node.unknown:
            print(f"  UNWEIGHED        : {node.unknown:g} line item(s) carry no weight")
        rows = rollup.direct(node)
        if rows:
            print()
            print("  its own BOM lines, heaviest first:")
            for cpn, crev, q, v, is_asm, miss in rows:
                mark = " (assembly)" if is_asm else (" (MISSING)" if miss else "")
                print(f"    {cpn:<18} x{q:<7g} "
                      f"{'--' if v is None else format(v, '8.3f') + ' lb'}{mark}")
        top = rollup.contributors(node, args.top)
        if top:
            print()
            print("  heaviest PARTS anywhere below it:")
            for cpn, q, v in top:
                print(f"    {cpn:<18} x{q:<7g} {v:8.3f} lb")
        return 0

    if args.cmd == "cost":
        from . import api, quotes

        node, c, offers, lots, problems = api.price(
            args.pn, args.rev, args.qty, as_of=args.as_of)
        for prob in problems:
            print(f"  quotes: {prob}")
        cur = quotes.currency_of(offers, lots)
        tag = f" {cur}" if cur else ""
        print(f"{args.pn}.V{node.rev}  x{args.qty:g}   quotes live on {c.as_of}")
        # A part a set covers is priced -- it just has no price of its own. See
        # quotes.Line.priced.
        priced = [ln for ln in c.lines if ln.total is not None]
        print(f"  {len(c.priced_lines)} of {len(c.lines)} distinct parts priced"
              f"  ->  {c.total:,.2f}{tag}")
        # The two figures, never merged. The first is what the build's material
        # is worth, the second is what the vendors will actually sell you --
        # see quotes.Priced. Only said when they differ, because on a BOM with
        # no minimum in it they are the same number and a second line saying so
        # is noise.
        if c.overbuy > 0.005:
            # Sets counted beside parts, because a minimum on a kit overbuys
            # exactly the way a minimum on a part does and this line is the
            # only place the difference is explained.
            n = len(c.minimums)
            k = sum(1 for ll in c.lots if ll.forced)
            forced = f"{n} part(s)" + (f" and {k} set(s)" if k else "")
            print(f"  TO BUY: {c.outlay:,.2f}{tag} -- {c.overbuy:,.2f} of that is "
                  f"material this build does not use, forced by the minimum on "
                  f"{forced}")

        # Every gap is stated BEFORE the total is read, and each kind
        # separately: they are three different jobs. A total over a partly
        # priced BOM is a lower bound wearing a total's clothes.
        def gap(label, items):
            if items:
                print(f"  {label} ({len(items)}): " + ", ".join(items[:12])
                      + (f" +{len(items) - 12} more" if len(items) > 12 else ""))

        # The sets, before the per-part lines, because a set is a purchase
        # and the parts inside it are not -- reading the lines first and
        # meeting the sets afterwards would be reading the bill backwards.
        if c.lots:
            spent = sum(ll.outlay for ll in c.lots)
            saved = c.lot_saving
            how = (f", {saved:,.2f} less than buying those parts loose"
                   if saved > 0.005 else
                   (f", {-saved:,.2f} MORE than the parts would cost loose -- "
                    "taken because nothing else prices all of them"
                    if saved < -0.005 else ""))
            print(f"  BOUGHT AS SETS ({len(c.lots)}): {spent:,.2f}{tag}{how}")
            for ll in c.lots:
                lead = f" [{ll.lot.lead}]" if ll.lot.lead else ""
                buy = (f" (buy {ll.bought:g}, minimum)" if ll.forced else "")
                print(f"    {ll.count:g} x {ll.label:<22} {ll.outlay:9,.2f}"
                      f"{buy}  {ll.vendor} ({ll.lot.quote.describe()}){lead}")
                got = ", ".join(
                    f"{q:g}x {pn}" + (f".V{rev}" if rev not in (None, "") else "")
                    for pn, rev, q in ll.supplied)
                print(f"        holds {got}")
                if ll.spare:
                    # Pieces inside the sets nothing in this build uses. The
                    # same fact a minimum reports, in the shape a set has it.
                    over = ", ".join(f"{q:g}x {pn}" for pn, q in ll.spare)
                    print(f"        SPARE {over} -- bought inside the sets and "
                          "not used here")

        gap("NOT PRICED", c.unpriced)
        gap("SOLD, BUT NOT THIS REVISION", c.wrong_rev)
        gap("QUOTE EXPIRED", c.expired)
        gap("NOT QUOTED YET ON THIS DATE", c.not_yet)

        # The schedule beside the money, because they are chosen together: the
        # cheapest vendor for a part is often the slow one. Silent when nothing
        # quoted a lead at all -- there is no schedule to report and listing
        # every part as missing one would bury the gaps that matter.
        if c.lead_days is not None:
            paced = ", ".join(c.paced_by[:4]) + (
                f" +{len(c.paced_by) - 4} more" if len(c.paced_by) > 4 else "")
            # The vendor's own phrasing, then the date it works out to: the
            # phrase is what you repeat to whoever asks, and "60-90 days"
            # carries a hedge that a date on its own drops.
            print(f'  LONGEST LEAD: "{c.lead}" ({c.lead_days} d), set by {paced}'
                  f"  ->  all in by {c.ready_by()} if ordered {c.as_of}")
            gap("NO LEAD TIME QUOTED", list(c.unknown_lead))
            if c.lead_is_lower_bound:
                print("    (a lower bound: parts above are unpriced or carry no "
                      "quoted lead time)")
        if priced:
            print()
            print("  most expensive first:")
            for ln in priced[:args_top(args)]:
                # Two places when it is not a whole number of pieces -- a
                # length cut from stock buys by the foot, so a 100 ft minimum
                # against an 18 ft cut really is 5.56 pieces' worth of metal,
                # and `%g` prints that as 5.55556.
                shown = (f"{ln.bought:g}" if float(ln.bought).is_integer()
                         else f"{ln.bought:,.2f}")
                buy = f"buy {shown}" if ln.forced else ""
                # The quote, not just the vendor: two numbers from one vendor
                # are two quotes, and which one this came from is the whole
                # reason a surprising figure is traceable. A price nobody typed
                # says where it came from, for the same reason and more so.
                lead = f" [{ln.offer.lead}]" if ln.offer.lead else ""
                src = (f" <- {ln.offer.stock.describe()}"
                       if ln.offer.stock else "")
                # A row a set covered only part of says so, or the line reads
                # as though the build needed fewer than it does.
                if ln.from_lot > 1e-9:
                    src += f" (+{ln.from_lot:g} from {ln.lot.label})"
                # `buy` and the outlay beside the amortized figure, so a
                # line whose price came from a minimum says so on its face.
                spend = (f" (buy {ln.outlay:,.2f})"
                         if ln.forced and ln.outlay is not None else "")
                print(f"    {ln.label:<18} need {ln.qty:<7g} {buy:<10}"
                      f"{ln.total:9,.2f}{spend}  {ln.offer.vendor} "
                      f"({ln.offer.quote.describe()}){lead}{src}")
        return 0

    if args.cmd == "fetch-patch":
        from . import api

        return api.fetch_patch(args.name, args.into, all_revs=args.all_revs)

    if args.cmd == "site":
        from . import api

        return api.site(args.dir, out=args.out, thumb=args.thumb,
                        open_browser=args.open_browser, rethumb=args.rethumb)

    if args.cmd == "time":
        from . import api, ops as opsmod, rollup as rollupmod

        try:
            node, index, problems, folded = api.time_for(args.pn, args.rev, args.qty)
        except api.Refused as exc:
            print(exc)
            return 2
        for prob in problems:
            print(f"  ops: {prob}")
        run = rollupmod.total(node, combine="additive") or 0.0
        setup, setup_rows = opsmod.setup_minutes(index, folded)
        total = run + setup
        rec = api.vault_lookup()(args.pn, args.rev)
        print(f"\n{args.pn}.V{rec.get('rev')} x{args.qty:g}"
              + (f"  {rec.get('description')}" if rec.get("description") else ""))
        if not total:
            print("\nnothing here has a time on file. `ops/` is where they go;"
                  " slimpdm/ops.py says how.")
            return 0
        print(f"\ntotal          {opsmod.hhmm(total):>10}"
              f"   (setup {opsmod.hhmm(setup)} once, run {opsmod.hhmm(run)})")
        if args.qty > 1:
            print(f"  per unit       {opsmod.hhmm(total/args.qty):>10}")

        # The same question the breakdown's `its BOM lines` view answers, and
        # for the same reason it is not `contributors`: this is "which
        # subassembly is the long one", where that is "which part is".
        #
        # **The assembly's OWN work is a line here.** Time is additive -- see
        # rollup.COMBINE -- so an assembly's minutes are work on top of its
        # children's rather than a share of them, and a table of BOM lines
        # with no line for the bench work is missing the one that usually
        # dominates. The web breakdown draws that figure as a tile of its own.
        lines = rollupmod.direct(node, combine="additive")
        if lines:
            print("\nits own BOM lines, longest first:")
            mine = opsmod.for_part(index, args.pn, rec.get("rev"))
            own_label = "(its own bench work)"
            if mine is not None and mine.each():
                print(f"    {own_label:<16} "
                      f"{opsmod.hhmm(mine.each() * args.qty):>9}"
                      "   <- work on top of its parts")
            for cpn, _crev, q, v, is_asm, miss in lines:
                mark = " (assembly)" if is_asm else (" (MISSING)" if miss else "")
                # `q` already counts the whole build: the walk was
                # rolled at --qty, so multiplying again would report a
                # build of ten as a build of a hundred.
                print(f"    {cpn:<16} x{q:<7g} "
                      f"{opsmod.hhmm(v) if v else '--':>9}{mark}")

        rows = [(pn, q, v) for pn, (q, v) in folded.items() if v]
        rows.sort(key=lambda r: r[2], reverse=True)
        if rows:
            print("\nevery part below it, longest first:")
            for pn, q, v in rows[:args.top]:
                print(f"    {pn:<16} x{q:<7g} {opsmod.hhmm(v):>9}")
        if setup_rows:
            print("\nsetup, once each however many you build:")
            for pn, m in setup_rows[:args.top]:
                print(f"    {pn:<16} {opsmod.hhmm(m):>9}")
        ops = opsmod.by_op(index, folded)
        if ops:
            print("\nby operation:  " + "  ".join(
                f"{op} {100*m/total:.0f}%" for op, m in ops[:6]))
        # Missing is not zero -- the same rule `rollup` follows with `unknown`
        # and `quotes` with its gaps. A total that quietly treated untimed
        # parts as free would look complete and be a lower bound.
        untimed = [pn for pn, (q, v) in folded.items() if v is None]
        print(f"\n{len(folded) - len(untimed)} of {len(folded)} part number(s) timed")
        if untimed:
            shown = ", ".join(sorted(untimed)[:8])
            print(f"  UNTIMED, so this is a lower bound: {shown}"
                  + (f" +{len(untimed) - 8} more" if len(untimed) > 8 else ""))
        return 0

    if args.cmd == "server":
        from . import server

        return server.run(host=args.host, port=args.port,
                          open_browser=args.open_browser)

    if args.cmd == "sw-probe":
        from . import solidworks

        return solidworks.probe(args.path)

    return 2


if __name__ == "__main__":
    sys.exit(main())
