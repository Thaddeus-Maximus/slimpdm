"""
`slimpdm publish <dir>` -- the site as a directory you can serve.

`site` writes pages meant to be read beside the vault, so an artifact link is a
relative path back into it: `../../vault/2026AUG28-0847-full/SC-0002.V6.step`.
Copy those pages somewhere on their own and every download breaks, the drawing
iframes included. `publish` writes the same pages with the links resolved
against where the files will actually be.

    slimpdm publish vault -o public \
        --link-base https://git.example.com/owner/repo/media/branch/main/vault

**The split is by weight, and it is the point.** What you need to READ a page
-- the renders, the drawing PDFs, the flat-pattern DXFs -- is copied in, and
comes to about a tenth of the vault. The STEP and the SolidWorks files, which
are the other nine tenths, are linked to wherever they are already served
from. For a project whose vault is in a git repository behind a login, that is
the repository: the bytes are already there, already authenticated, and a
second copy of them is a second thing to keep in step.

`--link-base` is the URL of the DIRECTORY being published -- the vault -- and a
blob's path within it is appended. Nothing is rewritten or guessed; the link is
built from the same two facts the local path is.

**Without a `--link-base`, uncopied artifacts are not linked at all**, and the
run says how many links it dropped. A published page that offers a STEP and
404s is worse than one that offers nothing: the reader cannot tell a broken
site from a part that never had one.

`--copy` moves the line, in both directions.

`--copy png,pdf,dxf,step,source,slddrw` publishes everything and needs no link
base; the copies are hardlinks where the filesystem allows, so on one volume
that costs no disk.

`--copy none` copies nothing, which is the right answer when the site is served
from the SAME ORIGIN as the link base -- a path on the Gitea host rather than a
separate name. Every blob is then served by the thing that already stores it,
the site is its generated pages and their thumbnails and nothing else, and the
drawing iframes still render because same-origin framing is allowed. Across
origins keep `pdf` in the copied set: a drawing framed from another host is
refused by the frame headers of anything worth putting a login in front of.
"""

from __future__ import annotations

from pathlib import Path

import html

from . import artifacts, paths, site as sitemod


def _esc(v) -> str:
    return html.escape(str(v), quote=True)

ALL_ROLES = artifacts.LIGHT + artifacts.HEAVY


def run(directory: str, out: str = "", link_base: str = "",
        copy: str = "", thumb: int = 400, start: str = "",
        rethumb: bool = False) -> int:
    root = paths.repo_root()
    d = Path(directory)
    if not d.is_absolute():
        d = root / d
    if not d.is_dir():
        print(f"no such directory: {d}")
        return 2

    # `--copy none` is not the same as leaving it out. Where the site is served
    # from the SAME ORIGIN as the link base -- a path on the Gitea host rather
    # than a separate name -- nothing has to be copied at all: the blobs are
    # already on that server, already behind that login, and served by the thing
    # that stores them. The published directory is then the generated pages and
    # their thumbnails, and nothing else.
    if copy.strip().lower() in ("none", "-"):
        roles = ()
    elif copy:
        roles = tuple(r.strip().lower() for r in copy.split(",") if r.strip())
    else:
        roles = artifacts.LIGHT
    unknown = [r for r in roles if r not in ALL_ROLES]
    if unknown:
        # Refuse rather than ignore: a typo in `--copy` would otherwise publish
        # a site missing exactly the artifact somebody asked to include.
        print(f"unknown role(s) in --copy: {', '.join(unknown)}")
        print(f"  known roles: {', '.join(ALL_ROLES)}")
        return 2
    if "pdf" not in roles and link_base:
        # Only a problem ACROSS origins. A drawing shown in an <iframe> from
        # another host is refused by the frame headers of anything worth
        # putting a login in front of; from the same host it renders.
        print("note: pdf is linked out, not copied -- the drawing iframes only "
              "render if the site is served from the same origin as the link "
              "base")

    outdir = Path(out) if out else paths.build_dir() / f"{d.name}-public"
    if not outdir.is_absolute():
        outdir = root / outdir
    if outdir.resolve() == d.resolve():
        print("refusing to publish into the directory being published; pass -o <dir>")
        return 2
    outdir.mkdir(parents=True, exist_ok=True)

    print(f"publishing {d.name} -> {outdir}")
    print(f"  copying in: {', '.join(roles)}")
    print(f"  linking out: {', '.join(r for r in ALL_ROLES if r not in roles) or 'nothing'}"
          + (f" -> {link_base}" if link_base else " (NOT LINKED -- no --link-base)"))

    split = artifacts.Split(outdir, d, roles, link_base)
    # Restored no matter what: `server` calls `api.site` in the same process,
    # and a resolver left pointing at somebody's publish would rewrite the
    # links on every page it served afterwards.
    was = sitemod._ARTIFACTS[0]
    try:
        sitemod._ARTIFACTS[0] = split
        # A published directory is the one that leaves the building, so it
        # is always a full run off the disk: `site.run` drops every in-memory
        # cache before it starts. `rethumb` additionally re-encodes the
        # thumbnails, which the mtime check would otherwise reuse.
        rc = sitemod.run(str(d), out=str(outdir), thumb=thumb, rethumb=rethumb)
    finally:
        sitemod._ARTIFACTS[0] = was
    if rc:
        return rc

    # A front door, for a directory somebody is going to open rather than
    # browse to. `index.html` is the parts index and stays that way; this is a
    # second entry that lands on one page in one view, which is what you want
    # when you are handing the whole thing to somebody and there is exactly one
    # thing you want them to look at first.
    if start:
        target = start if ".html" in start else f"{start}.html?m=c&v=map&q=100"
        (outdir / "START-HERE.html").write_text(
            "<!doctype html><meta charset=utf-8>"
            f'<meta http-equiv="refresh" content="0;url={target}">'
            f'<title>Start here</title>'
            # A visible link too: a meta refresh is ignored by some readers and
            # by anything that opens the file without rendering it, and a blank
            # page is a worse answer than a link somebody has to click.
            f'<p style="font:16px/1.5 system-ui;padding:2rem">'
            f'<a href="{target}">{_esc(target.split(".html")[0])}</a></p>',
            encoding="utf-8", newline="\n")
        print(f"  START-HERE.html -> {target}")

    # Harmless here -- the vault's pages are flat -- and necessary if a RELEASE
    # build is ever published, because those go in `_site/` and a Jekyll-based
    # host drops directories that start with an underscore.
    (outdir / ".nojekyll").write_text("", encoding="utf-8")

    for line in split.report():
        print(f"  {line}")
    print(f"\nserve {outdir} as a static site.")
    return 0
