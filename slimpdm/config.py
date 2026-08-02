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


# The page background in each scheme, kept in step with the `--bg` the base
# stylesheet sets. A favicon that does not match the page it labels is worse
# than none: it reads as a different site's tab.
BG_LIGHT = "#ffffff"
BG_DARK = "#15171a"
DEFAULT_ACCENT = "#0a7"


def favicon_svg(cfg: Optional[dict] = None) -> str:
    """
    A tab icon in the project's own color: an `s` on a background that follows
    the theme.

    Generated rather than shipped, because the whole point of the config is
    that two trees open side by side look different, and a static .ico is the
    one part of the page that would stay identical -- which is exactly the part
    you look at when picking between two tabs.

    **The media query lives INSIDE the SVG.** A favicon is not styled by the
    page that links it; it is rendered on its own, so `prefers-color-scheme`
    has to be answered by the image. When the config pins a scheme the query is
    dropped entirely -- a page forced light should not get a dark icon because
    the operating system is.

    The accent is used exactly as given, as everywhere else. On a dark
    background a very dark accent will be hard to see; that is the color that
    was asked for, and quietly brightening it here would be the same mistake
    `css` used to make.
    """
    c = cfg if cfg is not None else load()
    accent = c.get("color") or DEFAULT_ACCENT
    scheme = c.get("color-scheme") or "auto"

    # The background is a plain `fill` ATTRIBUTE, and CSS is used only for the
    # dark override. A presentation attribute loses to a stylesheet rule, so
    # the media query still wins where it is honored -- but a renderer that
    # ignores <style> entirely now falls back to the right light background
    # instead of to black. Measured: PyMuPDF does exactly that, and a favicon
    # renderer that behaves the same way would have shipped a black square.
    if scheme == "dark":
        bg, style = BG_DARK, ""
    elif scheme == "light":
        bg, style = BG_LIGHT, ""
    else:
        bg = BG_LIGHT
        style = f"@media(prefers-color-scheme:dark){{.bg{{fill:{BG_DARK}}}}}"

    # Positioned on the BASELINE, not with `dominant-baseline`. Support for
    # that property in the renderers that draw favicons is inconsistent, and
    # the failure is silent -- the glyph just sits somewhere else. An `s` is an
    # x-height glyph, so centering it means putting the baseline half an
    # x-height below the middle: 16 + (0.52em * 24)/2 is about 22.3.
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        + (f"<style>{style}</style>" if style else "")
        + f'<rect class="bg" width="32" height="32" rx="7" fill="{bg}"/>'
        + f'<text x="16" y="22.3" text-anchor="middle" fill="{accent}" '
        + 'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" '
        + 'font-size="24" font-weight="700">s</text>'
        + "</svg>"
    )


def favicon_href(cfg: Optional[dict] = None) -> str:
    """
    The SVG as a `data:` URI, ready for `<link rel="icon">`.

    A data URI rather than a served route because the generated pages have to
    survive being zipped and mailed -- a `/favicon.svg` link would be dead
    everywhere except this server, which is the same reason the merge and fetch
    actions are markers rather than links.

    URL-encoded, not base64: it stays legible in View Source, and it is
    shorter. `#` MUST be escaped -- unescaped it starts a fragment and the
    browser silently fetches an icon with no colors in it at all.
    """
    from urllib.parse import quote

    return "data:image/svg+xml," + quote(favicon_svg(cfg), safe="/:=,")


def favicon_link(cfg: Optional[dict] = None) -> str:
    return f'<link rel="icon" type="image/svg+xml" href="{favicon_href(cfg)}">'
