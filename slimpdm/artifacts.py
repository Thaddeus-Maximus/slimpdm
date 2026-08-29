"""
Where a page points for a downloadable artifact.

`site` writes a link per artifact -- the STEP, the drawing PDF, the SLDPRT --
and until now there was only one answer: a relative path to the blob where it
already lies, `../../vault/<patch>/SC-0002.V6.step`. That is right for a page
you open beside the vault and wrong for one you publish, because the link
escapes the directory you copied.

A resolver is the choice, made once per run and asked once per blob:

  - `Local` is that same relative path, and is the default, so `slimpdm site`
    behaves exactly as it did.
  - `Split` publishes. The light artifacts -- what you need to BROWSE, the
    renders and the drawings -- are materialized into the output tree; the
    heavy ones are linked to wherever they are already served from, which for
    this project is the Gitea repository that already holds them behind a
    login. 150 MB of pages and pictures, and no second copy of 1.4 GB of STEP.

**`None` means "say nothing".** A resolver that cannot answer for a blob --
`Split` with no `link_base` for a role it does not copy -- returns None, and
the caller omits the link rather than writing one that goes nowhere. A dead
link on a published page is worse than a missing one: it looks like the file
should be there.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

# What a page can offer for download, and which of those you need in order to
# read the page rather than to machine from it. `pdf` is in the light set for a
# reason beyond its size: the drawing is rendered in an <iframe>, and a
# cross-origin one is refused by the frame headers of anything worth putting a
# login in front of.
LIGHT = ("png", "pdf", "dxf")
HEAVY = ("source", "slddrw", "step")


def _rel(target: Path, page: Path) -> str:
    """A link from the page being written to a file, as a URL."""
    return os.path.relpath(target, page.parent).replace(os.sep, "/")


class Local:
    """The blob where it lies, relative to the page. What `site` always did."""

    def url(self, blob: Path, page: Path, role: str = "") -> str | None:
        return _rel(blob, page)

    def report(self) -> list:
        return []


class Split:
    """
    Light artifacts copied into the output tree, heavy ones linked out.

    `link_base` is the URL of the directory the blobs live in -- the vault --
    and a blob's path relative to that directory is appended to it. So the link
    is built from the same two facts the local path is, and a blob that moves
    patches follows automatically.
    """

    def __init__(self, outdir: Path, base: Path, copy_roles=LIGHT, link_base: str = ""):
        self.outdir = Path(outdir)
        self.base = Path(base)
        self.copy_roles = tuple(copy_roles)
        self.link_base = link_base.rstrip("/")
        self.copied: dict = {}       # blob -> bytes, deduped by source path
        self.linked = 0
        self.dropped: dict = {}      # role -> count

    def url(self, blob: Path, page: Path, role: str = "") -> str | None:
        if role in self.copy_roles:
            local = self._materialize(blob)
            return _rel(local, page) if local else None
        if self.link_base:
            self.linked += 1
            return f"{self.link_base}/{self._within(blob)}"
        self.dropped[role] = self.dropped.get(role, 0) + 1
        return None

    def _within(self, blob: Path) -> str:
        """The blob's path relative to the directory being published."""
        try:
            return blob.relative_to(self.base).as_posix()
        except ValueError:
            # Outside the tree entirely -- a release build's artifacts sit
            # beside its pages. Its own name is the best that can be said.
            return blob.name

    def _materialize(self, blob: Path):
        """
        The blob's copy inside the output tree, or None if it is not there.

        Hardlinked, so publishing the whole vault costs no disk on the same
        volume. Copied when the link cannot be made -- a different device, a
        filesystem that has no hardlinks -- because the point is a directory
        somebody can rsync, not a clever one.
        """
        if not blob.exists():
            return None
        dest = self.outdir / "files" / self._within(blob)
        if blob in self.copied:
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            try:
                os.link(blob, dest)
            except OSError:
                shutil.copyfile(blob, dest)
        self.copied[blob] = dest.stat().st_size
        return dest

    def report(self) -> list:
        mb = sum(self.copied.values()) / 1048576
        out = [f"{len(self.copied)} artifact(s) copied in, {mb:.0f} MB"]
        if self.linked:
            out.append(f"{self.linked} link(s) out to {self.link_base}")
        for role, n in sorted(self.dropped.items()):
            out.append(f"{n} {role} link(s) DROPPED -- not copied, and no --link-base")
        return out
