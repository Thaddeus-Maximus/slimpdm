"""
slimpdm command line entry point. Argument parsing and dispatch, nothing else --
every command is one call into `api`, which is the same thing the web front end
calls. See docs/DESIGN.md.

Only `compile`, `props` and `sw-probe` need a SolidWorks seat; `compare`,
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
        help="releaser's initials -- fills RELEASED BY / DRAWN BY in the "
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
    st.add_argument("--open", dest="open_browser", action="store_true",
                    help="open the page when it is written")

    kc = sub.add_parser(
        "kicad", help="zip a KiCAD project into a staging directory as a part"
    )
    kc.add_argument("project", help="the project directory, or its .kicad_pro")
    kc.add_argument("-o", "--out", default="",
                    help="staging directory (default: build/<pn>); point it at an "
                         "existing one to release a board alongside an assembly")

    wt = sub.add_parser(
        "weight", help="roll a nested BOM up into a weight, and say where it comes from"
    )
    wt.add_argument("pn", help="part number, e.g. SC-A013")
    wt.add_argument("--rev", type=int, default=None, help="default: the latest in the vault")
    wt.add_argument("-n", "--top", type=int, default=15, help="how many contributors to list")

    ct = sub.add_parser(
        "cost", help="what an assembly costs to buy, from vendors/"
    )
    ct.add_argument("pn", help="part number, e.g. SC-A013")
    ct.add_argument("--rev", type=int, default=None, help="default: the latest in the vault")
    ct.add_argument("--qty", type=float, default=1.0, help="how many to build (default 1)")

    sv = sub.add_parser(
        "server", help="RECOMMENDED. Everything above, from a browser on 127.0.0.1"
    )
    sv.add_argument("--port", type=int, default=8713)
    sv.add_argument("--host", default="127.0.0.1",
                    help="default 127.0.0.1 -- anything else exposes actions with no auth")
    sv.add_argument("--no-open", dest="open_browser", action="store_false",
                    help="do not open a browser; just listen")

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
            )
        except api.Refused as exc:
            print(exc)
            return 2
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

    if args.cmd == "kicad":
        from . import api

        return api.kicad(args.project, args.out)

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
        from . import api, vendors

        node, lines, total, unpriced, offers, problems = api.price(
            args.pn, args.rev, args.qty)
        for prob in problems:
            print(f"  vendors: {prob}")
        cur = vendors.currency_of(offers)
        tag = f" {cur}" if cur else ""
        print(f"{args.pn}.V{node.rev}  x{args.qty:g}")
        priced = [ln for ln in lines if ln.total is not None]
        print(f"  {len(priced)} of {len(lines)} distinct parts priced"
              f"  ->  {total:,.2f}{tag}")
        if unpriced:
            # Said before the total is read, not after: a total over a
            # partially-priced BOM is a lower bound wearing a total's clothes.
            print(f"  NOT PRICED ({len(unpriced)}): " + ", ".join(unpriced[:12])
                  + (f" +{len(unpriced) - 12} more" if len(unpriced) > 12 else ""))
        if priced:
            print()
            print("  most expensive first:")
            for ln in priced[:args_top(args)]:
                buy = f"buy {ln.bought:g}" if ln.bought != ln.qty else ""
                print(f"    {ln.pn:<18} need {ln.qty:<7g} {buy:<10}"
                      f"{ln.total:9,.2f}  {ln.offer.vendor}")
        return 0

    if args.cmd == "fetch-patch":
        from . import api

        return api.fetch_patch(args.name, args.into, all_revs=args.all_revs)

    if args.cmd == "site":
        from . import api

        return api.site(args.dir, out=args.out, thumb=args.thumb,
                        open_browser=args.open_browser)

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
