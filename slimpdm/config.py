"""
`slimpdm.config.json` -- per-project appearance, read from the project root.

```json
{
  "color": "#123456",
  "color-scheme": "light"
}
```

Both keys are optional. `color` is the accent: links, the header bar, the
primary buttons. `color-scheme` is `light`, `dark`, or `auto` (the default,
which follows the browser).

**Why this exists at all.** One installation serves several trees, and every
page in every one of them looks identical. Two browser windows open on two
projects is the normal case, and telling them apart by reading the breadcrumb
is exactly the kind of attention this is supposed to save. A color per project
is the cheapest possible answer.

Scope is deliberately tiny. This is not a theme system and not a settings file
that grows into one: an unknown key is reported, not ignored, so a typo says so
instead of silently doing nothing. Anything that changes *behavior* belongs on
the command line or in a build spec, where it is visible at the moment it
matters rather than three directories up.

JSON because that is what the key is named, but a `.yaml` sibling is read too --
the rest of the project is YAML and having exactly one file that cannot be is a
worse surprise than supporting both.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from . import paths

NAMES = ("slimpdm.config.json", "slimpdm.config.yaml", "slimpdm.config.yml")
KNOWN = {"color", "color-scheme"}
SCHEMES = ("auto", "light", "dark")
# The `#` is optional. "0000A0" is how anyone who has typed a color anywhere
# else writes one, and rejecting it to insist on a character that carries no
# information is a config file being pedantic at the user.
HEX = re.compile(r"^#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

_cache: Optional[dict] = None


def path() -> Optional[Path]:
    """The config file, or None. First of NAMES that exists wins."""
    for p in present():
        return p
    return None


def present() -> list:
    """Every config file in the root, in precedence order. Usually 0 or 1."""
    return [paths.repo_root() / n for n in NAMES if (paths.repo_root() / n).is_file()]


def load(force: bool = False) -> dict:
    """
    {"color": ..., "color-scheme": ..., "_problems": [...]}

    Never raises and never returns None. A project whose config file is broken
    still has a vault worth browsing, so problems ride along in the result and
    the caller decides how loudly to say so -- but they are always *in* the
    result, because a config that silently did nothing is the thing this is
    trying not to be.

    Cached per process. `force` re-reads, which the server does so that editing
    the file does not mean restarting it.
    """
    global _cache
    if _cache is not None and not force:
        return _cache

    out: dict = {"color": None, "color-scheme": "auto", "_problems": []}
    here = present()
    if not here:
        _cache = out
        return out
    p = here[0]
    if len(here) > 1:
        # Silently picking one is how you spend twenty minutes editing a file
        # nothing reads.
        out["_problems"].append(
            f"{len(here)} config files in the root; using {p.name}, ignoring "
            + ", ".join(q.name for q in here[1:]))

    try:
        text = p.read_text(encoding="utf-8")
        if p.suffix == ".json":
            import json

            data = json.loads(text)
        else:
            import yaml

            data = yaml.safe_load(text)
    except Exception as exc:
        out["_problems"].append(f"{p.name}: unreadable -- {exc}")
        _cache = out
        return out

    if not isinstance(data, dict):
        out["_problems"].append(f"{p.name}: must be an object")
        _cache = out
        return out

    for key in sorted(set(data) - KNOWN):
        out["_problems"].append(
            f"{p.name}: unknown key {key!r} (known: {', '.join(sorted(KNOWN))})")

    color = data.get("color")
    if color is not None:
        # A bare 6-digit number in YAML is a STRING only if quoted; unquoted,
        # `color: 0000A0` is... also a string, but `color: 123456` is an int.
        # Coercing means the unquoted form works instead of failing with a
        # message about types that explains nothing.
        if isinstance(color, int):
            color = f"{color:06d}"
        if isinstance(color, str) and HEX.match(color.strip()):
            out["color"] = "#" + color.strip().lstrip("#")
        else:
            # Not passed through unvalidated: this string is interpolated into
            # a stylesheet, and "anything the user typed" reaching a <style>
            # block is how a config file becomes an injection point.
            out["_problems"].append(
                f"{p.name}: color must be a hex color like \"#123456\", got {color!r}")

    scheme = data.get("color-scheme")
    if scheme is not None:
        if isinstance(scheme, str) and scheme.strip().lower() in SCHEMES:
            out["color-scheme"] = scheme.strip().lower()
        else:
            out["_problems"].append(
                f"{p.name}: color-scheme must be one of {', '.join(SCHEMES)}, got {scheme!r}")

    _cache = out
    return out


def css(cfg: Optional[dict] = None) -> str:
    """
    The overrides to append AFTER the base stylesheet. Empty when unconfigured.

    Appended rather than substituted so the base sheet stays a constant that
    reads the same in every project, and so an unset key falls through to it
    with no branch anywhere.

    **The color is used exactly as given, in both schemes.** This used to
    lighten it for dark mode on the theory that a hex which reads well on white
    is too dark on near-black -- which is often true, and beside the point:
    `0000A0` came back as `#5959c1` and the setting looked broken. A config
    value that the tool improves on is a config value you cannot use. If a
    project wants a different color in the dark, that is a second key, not a
    guess.

    The `!important` is not decoration. The base sheet sets `--accent` inside a
    `prefers-color-scheme: dark` block, and while these rules come later and
    would win on order, a media-query rule is exactly the kind of thing that
    starts winning again the moment someone adds another one above. Being loud
    here costs nothing and there is nothing downstream to override it.
    """
    c = cfg if cfg is not None else load()
    parts = []

    scheme = c.get("color-scheme") or "auto"
    if scheme in ("light", "dark"):
        # Pinning `color-scheme` also settles the form controls and scrollbars,
        # which is most of what makes a half-themed page look wrong.
        parts.append(f":root {{ color-scheme: {scheme}; }}")
        if scheme == "light":
            parts.append(
                ":root { --bg:#fff; --fg:#111; --muted:#666; --line:#dcdcdc; "
                "--card:#fafafa; --warn:#c3320f; }")
        else:
            parts.append(
                ":root { --bg:#15171a; --fg:#e6e6e6; --muted:#9aa0a6; --line:#2c3036; "
                "--card:#1c1f23; --warn:#f96; }")

    color = c.get("color")
    if color:
        parts.append(f":root {{ --accent:{color} !important; }}")
    return "\n".join(parts)
