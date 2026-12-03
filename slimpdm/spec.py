"""
The build spec -- a small YAML file naming what a release is made of.

```yaml
# cad/V6TEST.build.yaml
sources:
  - SC-W004.SLDASM
  - SC-W005.SLDASM
  - SC-0019.SLDPRT
```

```
slimpdm compile cad/V6TEST.build.yaml      ->  build/V6TEST/
```

**`children: false` builds the sources and nothing else.** By default a source
is a root and its whole reference closure is compiled with it -- which is what
a release wants, and is wrong for the other kind of build: a metadata fix
touching ten files, three of which happen to be assemblies, drags two hundred
untouched parts into the staging directory and then into the merge selection.

```yaml
# cad/CSVFIX.build.yaml
children: false
sources:
  - SC-A013.SLDASM
  - SC-0155.SLDPRT
```

The assemblies still get their BOMs; every child that was not built is
**pinned to the revision the vault already holds** for it, by the file and
configuration the component resolves to. So the record says the same thing it
would have said, without opening the document to find it out. A child the
vault has never frozen cannot be pinned, and is reported as a problem rather
than dropped from the BOM -- a build that quietly shortened an assembly's
contents would be the one failure this must not have.

**`drawing-package: true` also writes one PDF of every drawing** --
`build/V6TEST/V6TEST.drawings.pdf`, ordered root-first down the BOM and
bookmarked by part number. See `drawings.py`.

Three conventions, so the file says as little as possible:

  - **The spec names the release.** `V6TEST.build.yaml` compiles to
    `build/V6TEST`. No `output:` line to keep in step with the filename, and no
    way for the two to disagree. `output:` may still be given to override it,
    and `-o` overrides both.
  - **Sources are relative to the spec.** The spec lives beside the CAD it
    names, so `SC-W004.SLDASM` in `cad/V6TEST.build.yaml` means
    `cad/SC-W004.SLDASM`. Moving a generation to a new directory moves its
    specs with it and nothing needs rewriting.
  - **Everything is compiled into ONE directory, sharing a closure.** A part
    used by two of the sources is opened, indexed and rendered once. That is
    the whole point when a single assembly can take an hour.

Deliberately not a general build system. It records what a release contains and
nothing else; the rest are command-line flags, which can vary per run without
editing a file that is supposed to describe the product.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from . import paths

SUFFIXES = (".yaml", ".yml")


class Spec(NamedTuple):
    sources: list  # absolute paths
    output: str
    path: Path
    name: str
    children: bool = True   # walk the reference closure, or build only `sources`
    drawing_package: bool = False  # also write <name>.drawings.pdf, every drawing in one


def looks_like_spec(arg: str) -> bool:
    """A spec is named by extension; CAD is .SLDASM/.SLDPRT, so no ambiguity."""
    return Path(arg).suffix.lower() in SUFFIXES


def find(path: str) -> Path:
    """
    Resolve a spec path as typed, then relative to the project, then anywhere.

    So all of these work, and none is a guess about what was meant -- the first
    hit wins and the order is shortest-surprise:

        slimpdm compile cad/V6TEST.build.yaml     (a path, from anywhere)
        slimpdm compile V6TEST.build.yaml         (from the directory holding it)
        slimpdm compile V6TEST.build.yaml         (from the project root)

    The last resort is a search of the project for a spec of that NAME. Which
    directories hold CAD is the project's business -- it is not this module's
    place to know two of them by heart, and a bare filename failing because the
    spec lives in a third is a rule nobody can see.
    """
    p = Path(path)
    if p.is_absolute():
        if p.is_file():
            return p.resolve()
        raise FileNotFoundError(f"no such build spec: {path}")

    for c in (Path.cwd() / p, paths.repo_root() / p):
        if c.is_file():
            return c.resolve()

    from . import api

    matches = [q for q in api.specs() if q.name == p.name]
    if len(matches) == 1:
        return matches[0].resolve()
    if len(matches) > 1:
        # Ambiguous, so say which ones rather than picking. Two generations
        # each holding a `V6.build.yaml` is a normal thing to have.
        where = ", ".join(q.relative_to(paths.repo_root()).as_posix() for q in matches)
        raise FileNotFoundError(
            f"{p.name} is ambiguous -- {len(matches)} of them: {where}. Give a path."
        )
    raise FileNotFoundError(
        f"no such build spec: {path} (looked here, at the project root, and "
        f"anywhere in {paths.repo_root().name} for a file of that name)"
    )


def release_name(p: Path) -> str:
    """`V6TEST.build.yaml` -> `V6TEST`. A bare `V6TEST.yaml` works too."""
    stem = p.stem
    return stem[: -len(".build")] if stem.lower().endswith(".build") else stem


def load(path: str) -> Spec:
    """
    Read a build spec. Raises with a readable message rather than returning a
    half-formed spec -- a typo here would otherwise compile the wrong set.
    """
    import yaml

    p = find(path)
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("a build spec must be a mapping with a `sources:` list")

    sources = data.get("sources")
    if isinstance(sources, str):
        sources = [sources]
    if not sources or not isinstance(sources, list):
        raise ValueError("`sources:` must be a non-empty list of CAD files")
    bad = [s for s in sources if not isinstance(s, str)]
    if bad:
        raise ValueError(f"`sources:` entries must be paths, got {bad[:3]!r}")

    # Relative to the spec, not to the repo root or the caller's cwd.
    resolved = []
    for s in sources:
        q = Path(s)
        resolved.append(q if q.is_absolute() else (p.parent / q))

    name = release_name(p)
    output = data.get("output")
    if output is not None and not isinstance(output, str):
        raise ValueError("`output:` must be a directory path")

    children = data.get("children", True)
    if not isinstance(children, bool):
        raise ValueError("`children:` must be true or false")

    drawing_package = data.get("drawing-package", False)
    if not isinstance(drawing_package, bool):
        raise ValueError("`drawing-package:` must be true or false")

    unknown = set(data) - {"sources", "output", "children", "drawing-package"}
    if unknown:
        # Refuse rather than ignore. A misspelled key in the file that decides
        # what gets built should not fail silently.
        raise ValueError(f"unknown key(s) in build spec: {', '.join(sorted(unknown))}")

    return Spec(
        sources=resolved,
        output=output or str(paths.build_dir() / name),
        path=p,
        name=name,
        children=children,
        drawing_package=drawing_package,
    )
