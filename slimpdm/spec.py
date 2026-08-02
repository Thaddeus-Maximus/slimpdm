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


def looks_like_spec(arg: str) -> bool:
    """A spec is named by extension; CAD is .SLDASM/.SLDPRT, so no ambiguity."""
    return Path(arg).suffix.lower() in SUFFIXES


def find(path: str) -> Path:
    """
    Resolve a spec path as typed, then relative to the repo, then in `cad/`.

    So all three of these work, and none of them is a guess about what the user
    meant -- the first hit wins and the search order is shortest-surprise:

        slimpdm compile cad/V6TEST.build.yaml     (from anywhere)
        slimpdm compile V6TEST.build.yaml         (from cad/)
        slimpdm compile V6TEST.build.yaml         (from hardware/)
    """
    p = Path(path)
    candidates = [p] if p.is_absolute() else [
        Path.cwd() / p,
        paths.repo_root() / p,
        paths.repo_root() / "cad" / p,
        paths.repo_root() / "cad-v5" / p,
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()
    raise FileNotFoundError(
        f"no such build spec: {path} (looked in ., the repo root, cad/ and cad-v5/)"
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

    unknown = set(data) - {"sources", "output"}
    if unknown:
        # Refuse rather than ignore. A misspelled key in the file that decides
        # what gets built should not fail silently.
        raise ValueError(f"unknown key(s) in build spec: {', '.join(sorted(unknown))}")

    return Spec(
        sources=resolved,
        output=output or str(paths.build_dir() / name),
        path=p,
        name=name,
    )
