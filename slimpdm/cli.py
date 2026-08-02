"""
slimpdm command line entry point.

V3 (part-number-keyed index + vault, seeded from InvenTree) was removed --
see docs/DESIGN.md. What survives is the SolidWorks COM layer and the
tooling built on it, now carrying the V4 cycle: export / compare / merge /
fetch. Only `export`, `derive`, `props` and `sw-probe` need a SolidWorks seat;
`compare` and `merge` are pure file operations, and `fetch` needs one only for
`--open`, which is where it verifies the set it just materialized.
"""

import argparse
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="slimpdm", description="SC file-based PDM")
    sub = ap.add_subparsers(dest="cmd", required=True)

    ex = sub.add_parser(
        "compile",
        help="build a staging directory from CAD: index, BOM, STEP/PDF/DXF/PNG",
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

    cp = sub.add_parser("compare", help="diff a staged export against the vault")
    cp.add_argument("dir", nargs="?", default="build/export")

    mg = sub.add_parser("merge", help="apply a staged export to the vault")
    mg.add_argument("dir", nargs="?", default="build/export")
    mg.add_argument("--dry-run", action="store_true")
    mg.add_argument("--redline", action="store_true",
                    help="overwrite an already-frozen revision (requires --note)")
    mg.add_argument("--note", default="", help="what this patch is for; recorded in PATCH.yaml")
    mg.add_argument("--select", default="",
                    help="a selection file saved from the site's Merge view; "
                         "only the revisions it lists are frozen")
    mg.add_argument("--name", dest="patch_name", default="",
                    help="patch name (default: the staging directory's name)")

    ft = sub.add_parser("fetch", help="materialize a frozen revision")
    ft.add_argument("target", help="e.g. SC-A019.V5, or SC-A019 for latest")
    ft.add_argument("into", nargs="?", default="build/fetch", help="output directory")
    ft.add_argument("--open", dest="open_sw", action="store_true",
                    help="open in SolidWorks and verify every reference resolves inside")

    st = sub.add_parser(
        "site", help="write a browsable index.html for a compiled release"
    )
    st.add_argument("dir", nargs="?", default="build/export",
                    help="staging directory, or the vault")
    st.add_argument("-o", "--out", default=None,
                    help="where to write (vault mode defaults to build/vault-site; "
                         "the vault itself is never written into)")
    st.add_argument("--thumb", type=int, default=400, help="thumbnail size in px (default 400)")
    st.add_argument("--open", dest="open_browser", action="store_true",
                    help="open the page when it is written")

    sv = sub.add_parser(
        "server", help="browse and drive the same operations from a browser"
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

        return api.merge(args.dir, dry_run=args.dry_run, redline=args.redline,
                         note=args.note, patch_name=args.patch_name,
                         select=args.select)

    if args.cmd == "fetch":
        from . import api

        return api.fetch(args.target, args.into, open_sw=args.open_sw)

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
