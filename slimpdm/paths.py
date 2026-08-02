"""
Where the project is. The only place paths are built.

**The working directory is the project.** slimpdm is installed once and run
against whatever tree you are standing in:

    cd /d/sc/hardware   && slimpdm server
    cd /d/thf/thf-ssact && slimpdm server

so nothing here may be resolved relative to this file. It used to be -- the
package lived inside the one repo it served and walked up four parents to find
it -- and that is exactly the assumption that made the tool unusable anywhere
else. Installed standalone, `parents[3]` points into site-packages.

No environment variables, no config file. A marker directory is searched for
upward from the working directory so that running from `cad/` still works, and
the answer is cached: a long-running server must not change its mind about
where the vault is because something left the process in another directory.
"""

from pathlib import Path
from typing import Optional

# Any one of these makes a directory the project root. `vault` first because it
# is the thing that cannot be recreated: a tree holding one is the project,
# whatever else it is missing.
MARKERS = ("vault", "cad", "build")

_root: Optional[Path] = None


def find_root(start: Optional[Path] = None) -> Path:
    """
    The nearest directory at or above `start` holding a marker, else `start`.

    Falling back to the working directory rather than raising is deliberate:
    the first run in a new tree has no vault, no cad and no build, and it
    should work where you are standing rather than refuse to start.
    """
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        if any((d / m).is_dir() for m in MARKERS):
            return d
    return here


def repo_root() -> Path:
    """The project root, resolved once per process."""
    global _root
    if _root is None:
        _root = find_root()
    return _root


def set_root(path) -> Path:
    """Point every path at `path` instead. For tests, and for `--root`."""
    global _root
    _root = Path(path).resolve()
    return _root


def label() -> str:
    """
    How the project names itself in a UI: the working directory, as a path.

    Not a product name. One installation serves several trees, and a page
    headed with the tool's name tells you nothing about which one you are
    looking at.
    """
    return repo_root().as_posix()


def cad_dir() -> Path:
    return repo_root() / "cad"


def build_dir() -> Path:
    return repo_root() / "build"


def vault_dir() -> Path:
    return repo_root() / "vault"
