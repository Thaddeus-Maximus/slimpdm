"""
The only code that writes index files.

Formatting is a contract, not a style preference (DECISIONS.md 3.4): 2-space
indent, fixed key order from schema.json, LF endings, trailing newline, numbers
as numbers. If anything else writes these files, extraction runs start producing
whole-file diffs and the git-tracked index stops being readable.
"""

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from . import paths

_schema_cache: Optional[dict] = None


def schema() -> dict:
    """
    V3's pdm/schema.json was removed with the V3 index (docs/DESIGN.md).
    The canonical-JSON writer below survives and is worth keeping -- stable
    key ordering is what makes index files diff cleanly -- but it needs a V4
    schema before it can validate anything.
    """
    raise SystemExit(
        "pdm/schema.json was removed with the V3 index; V4 has no schema yet."
    )


# Maps a list-valued key to the kind of its items. Shared by _order and
# _render -- if these two disagree, keys silently fall back to alphabetical.
ITEM_KIND = {
    "bom": "bom_line",
    "files": "file",
    "suppliers": "supplier",
    "price_breaks": "price_break",
}


def _order(obj: Any, key_order: dict, kind: str) -> Any:
    """Recursively rebuild dicts in the declared key order, dropping None."""
    if isinstance(obj, list):
        return [_order(x, key_order, ITEM_KIND.get(kind, kind)) for x in obj]
    if not isinstance(obj, dict):
        return obj

    order = key_order.get(kind, [])
    out = {}
    for key in order:
        if key in obj and obj[key] is not None:
            out[key] = _order(obj[key], key_order, key)
    # Anything not declared in the schema still gets written, alphabetically,
    # so a field added upstream is never silently dropped.
    for key in sorted(obj):
        if key not in out and obj[key] is not None:
            out[key] = _order(obj[key], key_order, key)
    return out


def _render(obj: Any, kind: str, level: int, compact: set) -> str:
    """Hand-rolled so that leaf records (BOM lines, weights) stay on one line."""
    pad = "  " * level
    if isinstance(obj, dict):
        if kind in compact:
            return json.dumps(obj, ensure_ascii=False, separators=(", ", ": "))
        if not obj:
            return "{}"
        items = list(obj.items())
        lines = ["{"]
        for i, (k, v) in enumerate(items):
            body = _render(v, k, level + 1, compact)
            comma = "," if i < len(items) - 1 else ""
            lines.append(f"{pad}  {json.dumps(k, ensure_ascii=False)}: {body}{comma}")
        lines.append(pad + "}")
        return "\n".join(lines)
    if isinstance(obj, list):
        if not obj:
            return "[]"
        item_kind = ITEM_KIND.get(kind, kind)
        lines = ["["]
        for i, v in enumerate(obj):
            comma = "," if i < len(obj) - 1 else ""
            lines.append(f"{pad}  {_render(v, item_kind, level + 1, compact)}{comma}")
        lines.append(pad + "]")
        return "\n".join(lines)
    return json.dumps(obj, ensure_ascii=False)


def canonical(part: dict, kind: str = "part") -> str:
    """Render a part dict as the exact bytes that belong on disk."""
    sch = schema()
    ordered = _order(part, sch["key_order"], kind)
    return _render(ordered, kind, 0, set(sch.get("compact", []))) + "\n"


def _get_dotted(obj: dict, dotted: str):
    for key in dotted.split("."):
        if not isinstance(obj, dict) or key not in obj:
            return None
        obj = obj[key]
    return obj


def _set_dotted(obj: dict, dotted: str, value) -> None:
    keys = dotted.split(".")
    for key in keys[:-1]:
        if not isinstance(obj.get(key), dict):
            return
        obj = obj[key]
    obj[keys[-1]] = value


def write_part(part: dict, path: Path, kind: str = "part", volatile=()) -> bool:
    """
    Write a part file. Returns True if the file changed.

    `volatile` names dotted paths ('imported.at') that carry a timestamp. If
    everything *else* matches what is already on disk, the old timestamp is
    kept -- otherwise a re-run with no real changes would rewrite every file
    and bury the actual diff. The timestamp still moves whenever content does,
    so it stays meaningful for staleness checks.

    Writes with newline='\\n' so Windows doesn't turn the file into CRLF and
    make every line of every part file show up in the next diff.
    """
    if volatile and path.exists():
        try:
            old = read_part(path)
        except Exception:
            old = None
        if old is not None:
            probe = json.loads(json.dumps(part))
            for dotted in volatile:
                prior = _get_dotted(old, dotted)
                if prior is not None:
                    _set_dotted(probe, dotted, prior)
            if canonical(probe, kind) == path.read_text(encoding="utf-8"):
                return False

    text = canonical(part, kind)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return True


def working(part: dict) -> dict:
    """
    The `working` block of a part file: the uncommitted preview of what the
    next revision would contain, extracted from whatever CAD is on disk now.

    Kept nested rather than flattened into the part so that per-revision data
    (description, weight, BOM) is never confused with part-level data that
    outlives revisions (sourcing, released).
    """
    return part.get("working") or {}


def read_part(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# -- index serialization ---------------------------------------------------
#
# YAML on the way out, either on the way in. Everything that reads or writes an
# index record goes through these two functions, so the format lives in exactly
# one place.
#
# **Always emit with the YAML library, never by hand.** A round-trip of all 361
# existing records changed no value and no type, and the reason is that
# `safe_dump` quotes precisely the scalars that would come back as something
# else: `rev: '5'`, `weight: '0.07'`, `config: 'NO'`. Hand-rolled emission would
# lose that, and `NO` -> False is a silent corruption of a configuration name.
#
# `sort_keys=False` matters: the writers order keys deliberately -- metadata
# first, then the structural fields that must not be displaceable by a custom
# property (export.RESERVED).

INDEX_SUFFIXES = (".yaml", ".json")


def read_index(path: Path) -> dict:
    """Load an index record. Accepts YAML or JSON, decided by suffix."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    import yaml

    return yaml.safe_load(text)


def write_index(path: Path, obj: dict) -> Path:
    """
    Write an index record as YAML, returning the path actually written.

    Given a `.json` path it writes the `.yaml` sibling and removes the old
    file, so converting in place is the default rather than a separate step.
    """
    import yaml

    out = path.with_suffix(".yaml")
    out.write_text(
        yaml.safe_dump(obj, default_flow_style=False, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
        newline="\n",
    )
    if path.suffix.lower() == ".json" and path.exists():
        path.unlink()
    return out


def find_index(directory: Path, stem: str) -> Optional[Path]:
    """The index file for `stem`, preferring YAML over a leftover JSON."""
    for suf in INDEX_SUFFIXES:
        p = directory / f"{stem}{suf}"
        if p.exists():
            return p
    return None


def iter_indexes(directory: Path):
    """
    Every index record in a directory, YAML first, never both for one stem.

    A half-converted directory must not yield a part twice -- `compare` would
    report it once from each format.
    """
    seen = set()
    for suf in INDEX_SUFFIXES:
        for p in sorted(directory.glob(f"*{suf}")):
            if p.stem in seen:
                continue
            seen.add(p.stem)
            yield p


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
