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

The root is **the working directory itself**. Not the nearest ancestor holding
a `vault/`, which is what this used to do: that made the answer depend on what
happened to exist above you, so the same command run from two places could
disagree about which project it was in and neither invocation showed why. `cd`
is the whole interface, and it should mean what it says.

No environment variables, no config file. The answer is cached: a long-running
server must not change its mind about where the vault is because something left
the process in another directory.
"""

from pathlib import Path
from typing import Optional

_root: Optional[Path] = None


def repo_root() -> Path:
    """The working directory, resolved once per process."""
    global _root
    if _root is None:
        _root = Path.cwd().resolve()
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
