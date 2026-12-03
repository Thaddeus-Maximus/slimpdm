"""
`slimpdm site <dir>` -- a browsable page for a compiled release, or for the vault.

Two modes, chosen by what the directory holds:

  **release** -- a staging directory from `compile`. Index with a sortable
  table and a card view, plus a detail page per part number showing its drawing
  PDF in a frame.

  **vault** -- records named `<pn>.V<n>`, so the interesting axis is time. The
  index lists every part number with its revision history; the detail page is a
  timeline, saying for each revision when it was frozen and which design files
  changed since the one before.

Needs no SolidWorks, no server and no network. Open the file, or zip the
directory and hand it to a vendor.

**Nothing is ever written into the vault.** It is write-once, and a generated
page is not a revision; vault mode writes to `build/vault-site` unless told
otherwise, and links back to the blobs where they live.

**Thumbnails are generated here, not by `compile`.** The full-resolution PNG is
the artifact and belongs in the vault; a 400px JPEG is presentation. Generating
them at compile time would have put them in `files[]` and frozen them into
write-once revisions as though they were deliverables.
"""

from __future__ import annotations

import html
import json
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path

from . import (artifacts, breakdown, compare, partnum, paths, store,
               vault as vaultmod)

THUMBS = "thumbs"
PAGES = "_site"
# Column headings. `source` is .SLDPRT for a part and .SLDASM for an assembly,
# so its heading names both and the CELL says which -- see _ext_label, which
# takes every label from the actual filename rather than a lookup that could
# disagree with it.
ROLE_LABEL = {"step": "STEP", "pdf": "PDF", "dxf": "DXF", "png": "PNG",
              "source": "SLDPRT/SLDASM", "slddrw": "SLDDRW"}
DOWNLOADABLE = ("source", "slddrw", "step", "pdf", "dxf", "png")
# A COLUMN each in the table, rather than a run of links: a missing artifact is
# then a visible gap in a column instead of something you notice by counting.
FILE_COLUMNS = ("source", "slddrw", "step", "pdf", "dxf", "png")
VERSIONED = re.compile(r"^(?P<pn>.+)\.V(?P<rev>\d+)$", re.IGNORECASE)

# Markers the SERVER fills in. A generated page is meant to survive being zipped
# and mailed, so it must not carry links to a server that will not be there:
# `site` writes the marker, `server._with_nav` turns it into an action, and a
# copy on disk simply has one fewer button.
FETCH_SLOT = '<span class="fetch-slot" data-patch="%s"></span>'
COST_SLOT = '<span class="cost-slot" data-pn="%s"></span>'
# Separate from COST_SLOT because the two appear under opposite conditions: you
# can only cost a part something already prices, and the part you most want to
# quote is the one nothing prices at all.
QUOTE_SLOT = '<span class="quote-slot" data-pn="%s"></span>'
OPEN_SLOT = '<span class="open-slot" data-source="%s" data-drawing="%s"></span>'



# -- loading ---------------------------------------------------------------

def _read_all(d: Path) -> list:
    out = []
    for p in store.iter_indexes(d):
        if p.stem in compare.NOT_A_PART:
            continue
        try:
            r = store.read_index(p)
        except Exception as exc:
            print(f"  {p.name}: unreadable, skipping -- {exc}")
            continue
        if isinstance(r, dict) and r.get("pn"):
            out.append((p, r))
    return out


def is_vault(d: Path) -> bool:
    """A vault is a directory of numbered patches."""
    return bool(vaultmod.patch_dirs(d))


def load_release(d: Path) -> tuple:
    recs, export = {}, None
    for p in store.iter_indexes(d):
        if p.stem == "EXPORT":
            export = store.read_index(p)
            break
    for _, r in _read_all(d):
        recs[r["pn"]] = r
    return recs, export


def load_vault(d: Path) -> dict:
    """
    pn -> [record, ...] newest revision first, resolved across all patches.

    Carries `_patch` so a page can say WHICH patch introduced a revision, which
    is the question the flat layout could not answer at all.
    """
    hist: dict = {}
    for (pn, rev), r in vaultmod.resolve(d).items():
        hist.setdefault(pn, []).append(
            dict(r.record, _rev=rev, _stem=r.stem, _patch=r.patch.name)
        )
    for pn in hist:
        hist[pn].sort(key=lambda x: x["_rev"] or 0, reverse=True)
    return hist


def _int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


# -- thumbnails ------------------------------------------------------------

def thumbnails(sources: dict, outdir: Path, size: int, force: bool = False) -> dict:
    """
    key -> relative path of a small JPEG, given key -> full-size PNG path.

    Skips work already done: the PNGs are 6600x5100, so re-encoding them on
    every run would dominate this command for no reason. Returns an empty
    mapping if Pillow is missing rather than failing -- a page without pictures
    is still a useful page.

    `force` re-encodes regardless. The skip is keyed on the SOURCE's mtime, so
    it cannot serve a thumbnail of an image that has changed -- this is for the
    case where the encoder itself, or the size, is what moved.
    """
    out: dict = {}
    if not sources:
        return out
    try:
        from PIL import Image
    except ImportError:
        print("  Pillow not installed; pages will link full-size images")
        return out

    tdir = outdir / THUMBS
    tdir.mkdir(parents=True, exist_ok=True)
    for key, src in sorted(sources.items()):
        if src is None or not src.exists():
            continue
        dest = tdir / f"{key}.jpg"
        if force or not dest.exists() or dest.stat().st_mtime < src.stat().st_mtime:
            try:
                with Image.open(src) as im:
                    im = im.convert("RGB")   # the PNGs may carry alpha
                    im.thumbnail((size, size))
                    im.save(dest, "JPEG", quality=82, optimize=True)
            except Exception as exc:
                print(f"  {key}: thumbnail failed -- {exc}")
                continue
        out[key] = dest
    return out


# -- html helpers ----------------------------------------------------------

def _esc(v) -> str:
    return html.escape("" if v is None else str(v))


def _rel(target: Path, page: Path) -> str:
    """A link from the page being written to a file, as a URL."""
    return os.path.relpath(target, page.parent).replace(os.sep, "/")


# Where a DOWNLOADABLE artifact is linked -- see `artifacts.py`. Set once per
# run like _OFFERS/_LOTS/_CONFIGS below, and `Local` is what `site` has always
# done, so nothing changes unless `publish` puts something else here. Page-to-
# page links and thumbnails never go through it: those are inside the output
# directory already and are relative by construction.
_ARTIFACTS = [artifacts.Local()]

# Callbacks that throw away anything held in memory about a site. The server
# puts its live-page cache here; nothing else has one. A written site calls
# them before it starts, so `site` and `publish` cannot pick up a stale
# anything -- the file you hand to a vendor is built from the disk, every time.
_DROP_CACHES: list = []


def _drop_live() -> None:
    for fn in list(_DROP_CACHES):
        try:
            fn()
        except Exception:
            continue


def _art(blob: Path, page: Path, role: str):
    """The URL for one artifact, or None when there is nothing to link to."""
    return _ARTIFACTS[0].url(blob, page, role)


def _ext_label(name: str) -> str:
    """
    The label for a file is its EXTENSION: SLDPRT, SLDASM, SLDDRW, STEP...

    Taken from the filename rather than from the role, so a part and an
    assembly are distinguishable at a glance and no label can ever disagree
    with what it links to.
    """
    return Path(name).suffix.lstrip(".").upper()


def _files_of(rec: dict, base: Path) -> list:
    """(role, label, path) for the artifacts that exist on disk."""
    out = []
    for f in rec.get("files", []):
        role = f.get("role")
        p = base / f["name"]
        if role in DOWNLOADABLE and p.exists():
            out.append((role, _ext_label(f["name"]), p))
    return sorted(out, key=lambda t: DOWNLOADABLE.index(t[0]))


def _file_cells(rec: dict, base: Path, page: Path, prefix: str = "") -> str:
    """
    One cell per role: a link where the artifact exists, a dash where it does not.

    `data-sort` is 1/0 so clicking the header groups the parts that are MISSING
    one, which is the question this view exists to answer.
    """
    have = {f.get("role"): f for f in rec.get("files", [])}
    out = []
    for role in FILE_COLUMNS:
        f = have.get(role)
        target = base / (prefix + Path(f["name"]).suffix) if (f and prefix) else (
            base / f["name"] if f else None)
        href = _art(target, page, role) if (f and target and target.exists()) else None
        if href:
            out.append(f'<td class="num" data-sort="1">'
                       f'<a href="{href}">{_esc(_ext_label(f["name"]))}</a></td>')
        else:
            out.append('<td class="num miss" data-sort="0">&mdash;</td>')
    return "".join(out)


def _open_slot(rec: dict) -> str:
    """
    The marker for "open the file this record came from", filled by the server.

    It names the WORKING file, never the copy beside this page. A page shows a
    staged or a frozen revision, and neither is the file you edit -- the
    staging copy is overwritten by the next compile and the vault's is
    write-once. Where that working file is today is the server's question to
    answer, not this page's: pages outlive the tree they were generated from,
    and one opened from disk has nobody to ask, so there the marker stays a
    marker and the page simply has one fewer action.

    Nothing is emitted for a source no application opens -- a KiCAD part's
    source is a zip -- so the offer appears only where it means something.
    """
    from . import api

    src = rec.get("source") or ""
    if Path(src).suffix.lower() not in api.OPENABLE:
        return ""
    drw = next((f.get("name") for f in rec.get("files") or []
                if f.get("role") == "slddrw"), "")
    return OPEN_SLOT % (_esc(src), _esc(drw or ""))


def _pick(rec: dict, base: Path, role: str):
    for f in rec.get("files", []):
        if f.get("role") == role:
            p = base / f["name"]
            return p if p.exists() else None
    return None


META_FIELDS = ("rev", "config", "material", "finish", "weight", "source")


def _rec_desc(recs: dict):
    """`get` for `_desc_of`, over a staging directory's records."""
    return lambda pn: (recs.get(pn) or {}).get("description", "")


def _hist_desc(hist: dict):
    """
    `get` for `_desc_of`, over the vault's history.

    The newest revision speaks for the part number: a description is what the
    thing IS, and the current answer is the one a list of parts wants.
    """
    def get(pn):
        revs = (hist or {}).get(pn) or []
        return next((x.get("description", "") for x in revs
                     if x.get("description")), "")

    return get


def _desc_of(pn, get) -> str:
    """
    A part's description, with a cut length inheriting the stock it comes from.

    `SC-0298-18FT` is eighteen feet of `SC-0298`, and it usually carries no
    DESCRIPTION of its own: the length is already in the part number and nobody
    types the material twice. Leaving the cell blank there is the page
    declining to say the one thing it knows, so the stock's description stands
    in with the length appended -- `1.5in 6061-T6 extrusion &middot; 18 ft`,
    which is what the part actually is.

    `get(pn) -> description` is however the caller reaches a record: a staging
    directory's `recs`, the vault's `hist`, a roll-up's `lookup`. The rule
    lives here rather than at each of the ten places a part gets listed,
    because ten copies of it is nine chances for a table to disagree with the
    one beside it.
    """
    own = (get(pn) or "").strip()
    if own:
        return own
    cut = partnum.parse_length_variant(str(pn))
    if cut is None:
        return ""
    stock = (get(cut.pn) or "").strip()
    return f"{stock} · {cut.qty:g} ft" if stock else ""


def _meta_rows(rec: dict) -> str:
    skip = {"pn", "files", "bom", "refs", "_rev", "_stem"}
    rows = []
    for k in META_FIELDS:
        if rec.get(k) not in (None, ""):
            rows.append((k, rec[k]))
    for k in sorted(rec):
        if k in skip or k in META_FIELDS or k == "description":
            continue
        v = rec[k]
        if isinstance(v, (str, int, float)) and str(v) != "":
            rows.append((k, v))
    return "".join(
        f"<tr><th>{_esc(k.replace('_',' '))}</th><td>{_esc(v)}</td></tr>" for k, v in rows
    )


CSS = """
:root { color-scheme: light dark;
  --bg:#fff; --fg:#111; --muted:#666; --line:#dcdcdc; --card:#fafafa; --accent:#0a7; --warn:#c3320f; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#15171a; --fg:#e6e6e6; --muted:#9aa0a6; --line:#2c3036; --card:#1c1f23; --accent:#3d9; --warn:#f96) } }
@media (prefers-color-scheme: dark) { :root { --warn:#f96; } }
* { box-sizing:border-box; }
/* `.grid{display:grid}` outranks the UA's `[hidden]{display:none}`, so the
   cards panel stayed visible with the attribute set. Make hidden win. */
[hidden] { display:none !important; }
body { margin:0; padding:2rem; background:var(--bg); color:var(--fg); max-width:1500px;
  font:15px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif; }
a { color:var(--accent); }
h1 { margin:0 0 .25rem; font-size:1.6rem; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; }
h2 { margin:2.5rem 0 .75rem; font-size:.95rem; text-transform:uppercase; letter-spacing:.08em;
  color:var(--muted); border-bottom:1px solid var(--line); padding-bottom:.35rem; }
.sub { color:var(--muted); margin:0 0 1rem; font-size:.9rem; }
.back { display:inline-block; margin-bottom:1rem; font-size:.85rem; text-decoration:none; }
.stats { display:flex; gap:2rem; flex-wrap:wrap; margin:1rem 0 0; padding:0; list-style:none; }
.stats b { display:block; font-size:1.5rem; font-variant-numeric:tabular-nums; }
.stats span { color:var(--muted); font-size:.75rem; text-transform:uppercase; letter-spacing:.06em; }
.tabs { display:flex; gap:.5rem; margin:1rem 0; }
.tabs button { font:inherit; font-size:.85rem; padding:.3rem .9rem; cursor:pointer;
  background:var(--card); color:var(--fg); border:1px solid var(--line); border-radius:5px; }
.tabs button[aria-selected=true] { border-color:var(--accent); color:var(--accent); }
.wrap { overflow-x:auto; }
table.grid-t { width:100%; border-collapse:collapse; font-size:.85rem; }
table.grid-t th, table.grid-t td { text-align:left; padding:.4rem .6rem; border-bottom:1px solid var(--line); }
table.grid-t th { line-height:1.15; position:sticky; top:0; background:var(--bg); cursor:pointer; white-space:nowrap;
  font-weight:600; font-size:.75rem; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); }
table.grid-t th:hover { color:var(--accent); }
table.grid-t td.num { text-align:right; font-variant-numeric:tabular-nums; }
table.grid-t tbody tr:hover { background:var(--card); }
table.grid-t td.pn { font-family:ui-monospace,monospace; white-space:nowrap; }
table.grid-t td.miss { color:var(--warn); opacity:.9; font-weight:600; }
table.grid-t td.warn-t { color:var(--accent); font-weight:600; }
table.grid-t td.num a { font-size:.72rem; text-decoration:none; }
.mini { width:44px; height:34px; object-fit:contain; background:#fff; border-radius:3px; }
.grid { display:grid; gap:1rem; grid-template-columns:repeat(auto-fill,minmax(240px,1fr)); }
.card { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:1rem; }
.card h3 { margin:.5rem 0 .25rem; font-size:.95rem; font-family:ui-monospace,monospace; }
.card h3 a { text-decoration:none; color:inherit; }
.card h3 a:hover { color:var(--accent); }
.thumb { aspect-ratio:4/3; display:flex; align-items:center; justify-content:center;
  background:#fff; border-radius:4px; overflow:hidden; }
.thumb img { max-width:100%; max-height:100%; object-fit:contain; }
.noimg { color:var(--muted); font-size:.8rem; }
.desc { margin:.25rem 0 .5rem; color:var(--muted); font-size:.85rem; min-height:1.2em; }
.kv { width:100%; border-collapse:collapse; font-size:.82rem; }
.kv th { text-align:left; font-weight:400; color:var(--muted); padding:.15rem .6rem .15rem 0;
  white-space:nowrap; vertical-align:top; }
.kv td { text-align:left; word-break:break-word; }
.links { margin:.6rem 0 0; display:flex; gap:.4rem; flex-wrap:wrap; }
.links a { font-size:.75rem; padding:.15rem .5rem; border:1px solid var(--line);
  border-radius:4px; text-decoration:none; color:var(--fg); }
.links a:hover { border-color:var(--accent); color:var(--accent); }
.flag.warn { background:var(--warn); color:#fff; }
.flag { font-size:.65rem; padding:.1rem .35rem; border-radius:3px; background:var(--line);
  color:var(--muted); text-transform:uppercase; letter-spacing:.05em; }
.tree { font-family:ui-monospace,monospace; font-size:13px; overflow-x:auto; background:var(--card);
  border:1px solid var(--line); border-radius:6px; padding:1rem; }
.tree div { white-space:pre; }
.tree a { color:inherit; text-decoration:none; border-bottom:1px dotted var(--muted); }
.tree a:hover { color:var(--accent); border-color:var(--accent); }
.tree .qty, .tree .note { color:var(--muted); }
.tree .missing { color:var(--warn); }
.two { display:grid; gap:1.5rem; grid-template-columns:minmax(280px,360px) 1fr; align-items:start; }
@media (max-width:900px) { .two { grid-template-columns:1fr; } }
.hero { background:#fff; border:1px solid var(--line); border-radius:6px; padding:.5rem; }
.hero img { width:100%; object-fit:contain; }
iframe.pdf { width:100%; height:820px; border:1px solid var(--line); border-radius:6px; background:#fff; }
.picker { margin:1rem 0; display:flex; gap:.5rem; align-items:center; flex-wrap:wrap; }
.picker button { font:inherit; font-size:.85rem; padding:.3rem .9rem; cursor:pointer;
  background:var(--card); color:var(--fg); border:1px solid var(--line); border-radius:5px; }
.picker button:hover { border-color:var(--accent); color:var(--accent); }
.picker button.primary { border-color:var(--accent); color:var(--accent); font-weight:600; }
.picker details { flex-basis:100%; margin-top:.5rem; }
.picker summary { cursor:pointer; font-size:.85rem; color:var(--muted); }
.picker textarea { width:100%; font-family:ui-monospace,monospace; font-size:.78rem;
  background:var(--card); color:var(--fg); border:1px solid var(--line); border-radius:5px; padding:.5rem; }
input.pick { cursor:pointer; }
.problems { background:#c3320f14; border:1px solid #c3320f55; border-radius:6px; padding:.5rem 1rem; }
.problems li { font-family:ui-monospace,monospace; font-size:.8rem; }
/* Replacing frozen bytes is not a problem -- nothing refuses over it -- so it
   must not look like one. Amber against the error red. */
.replacing { background:#b8860b14; border:1px solid #b8860b66; border-radius:6px;
  padding:.5rem 1rem; margin:.6rem 0; font-size:.88rem; }
/* Helper text sits BESIDE the control it explains, so it competes with it for
   attention unless it is deliberately quieter. Small, muted, normal weight --
   readable when looked for, invisible when not.
   `.note` had NO rule at all, so every one of these rendered at full body
   weight and the forms read as walls of prose. */
.note, .hint { color:var(--muted); font-size:.8rem; font-weight:400; line-height:1.45; }
p.note, p.hint { margin:.2rem 0 .8rem; max-width:70ch; }
.bar .note, .bar .hint { flex:1 1 22ch; }
/* Status is not helper text -- it says something is happening now. */
.running { color:var(--accent); font-weight:600; }
.warn { color:var(--warn); font-size:.9rem; }
/* The header. Lives here because BOTH page families use this stylesheet --
   the generated pages and the server's own -- so there is one definition of
   what a page looks like rather than two that drift. */
#pdmnav { position:sticky; top:0; z-index:99; margin:-2rem -2rem 1.5rem; padding:.5rem 2rem;
  background:var(--accent); color:#fff; font-size:13px; line-height:1.7;
  display:flex; justify-content:space-between; align-items:center; gap:1rem; }
#pdmnav a { color:#fff; text-decoration:none; opacity:.85; }
#pdmnav a:hover { opacity:1; text-decoration:underline; }
#pdmnav .here { font-weight:700; }
#pdmnav .sep { opacity:.5; margin:0 .45rem; }
#pdmnav .crumbs { font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
#pdmnav a.busy { font-weight:700; opacity:1; }
#pdmnav a.busy::before { content:"CF"; margin-right:.35rem; }
/* An offer for a revision you are not looking at. Shown rather than hidden --
   "who sells this" answered with silence, when a quote for V5 is sitting in
   the file, is worse than an answer you have to read. Quiet, struck, and
   still legible. */
tr.stale-offer td { color:var(--muted); text-decoration:line-through; }
tr.stale-offer td:nth-child(3) { text-decoration:none; color:var(--warn); }
/* The "which one did you mean" picker. Styled HERE and not in server.py's
   sheet, even though only the server ever opens it: it appears on a GENERATED
   page, and a generated page carries this stylesheet and no other. Put in the
   server's and it would render as an unstyled white box on every part page. */
dialog.pick-open { background:var(--bg); color:var(--fg); border:1px solid var(--line);
  border-radius:8px; padding:1rem 1.2rem; max-width:min(92vw,660px); }
dialog.pick-open::backdrop { background:rgba(0,0,0,.5); }
dialog.pick-open p { margin:0 0 .6rem; font-size:.9rem; }
dialog.pick-open form { display:flex; flex-direction:column; gap:.35rem; }
dialog.pick-open button { font:inherit; font-size:.85rem; text-align:left;
  padding:.4rem .7rem; cursor:pointer; background:var(--card); color:var(--fg);
  border:1px solid var(--line); border-radius:5px;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace; }
dialog.pick-open button:hover, dialog.pick-open button:focus {
  border-color:var(--accent); color:var(--accent); outline:none; }
a.runmerge { display:inline-block; margin:.5rem 0; padding:.35rem .9rem;
  border:1px solid var(--accent); border-radius:5px; color:var(--accent);
  text-decoration:none; font-size:.85rem; }
a.runmerge:hover { background:var(--accent); color:#fff; }
.flip { display:flex; justify-content:space-between; align-items:center; gap:1rem;
  margin:.75rem 0; font-size:.85rem; }
kbd { font-family:ui-monospace,monospace; font-size:.75rem; padding:.05rem .35rem;
  border:1px solid var(--line); border-bottom-width:2px; border-radius:3px;
  background:var(--card); }
.rev { border-left:2px solid var(--line); margin-left:.5rem; padding:0 0 .25rem 1rem; }
.rev h3 { margin:.2rem 0; font-size:.95rem; font-family:ui-monospace,monospace; }
.rev .when { color:var(--muted); font-size:.8rem; }
.changed { font-family:ui-monospace,monospace; font-size:.8rem; color:var(--warn); }
.same { color:var(--muted); font-size:.8rem; }
""" + breakdown.CSS

SORT_JS = r"""
document.querySelectorAll('table.grid-t th').forEach((th,i)=>{
  th.addEventListener('click',()=>{
    const tb=th.closest('table').tBodies[0];
    const dir=th.dataset.dir==='asc'?-1:1;
    th.closest('tr').querySelectorAll('th').forEach(o=>delete o.dataset.dir);
    th.dataset.dir=dir===1?'asc':'desc';
    [...tb.rows].sort((a,b)=>{
      const x=a.cells[i]?.dataset.sort??a.cells[i]?.innerText??'';
      const y=b.cells[i]?.dataset.sort??b.cells[i]?.innerText??'';
      const nx=parseFloat(x), ny=parseFloat(y);
      const both=!isNaN(nx)&&!isNaN(ny);
      return (both? nx-ny : String(x).localeCompare(String(y)))*dir;
    }).forEach(r=>tb.appendChild(r));
  });
});
function showView(v){
  document.querySelectorAll('.tabs button').forEach(b=>{
    const panel=document.getElementById('view-'+b.dataset.view);
    if(panel) panel.hidden = b.dataset.view!==v;
    b.setAttribute('aria-selected', b.dataset.view===v);
  });
  try{ localStorage.setItem('slimpdm-view', v); }catch(e){}
}
document.querySelectorAll('.tabs button').forEach(b=>
  b.addEventListener('click',()=>showView(b.dataset.view)));
try{ showView(localStorage.getItem('slimpdm-view')||'table'); }catch(e){ showView('table'); }

// -- merge selection -------------------------------------------------------
// Built and downloaded entirely in the browser: a Blob and an <a download>,
// which works from file:// with no server. The textarea mirrors it because
// some browsers refuse a download from a local page.
(function(){
  // Built without a backslash escape on purpose: this JS is embedded in a
  // Python string, so a "\n" here has to survive Python's escaping as well as
  // the browser's, and getting that wrong produces a string literal broken
  // across a line -- which is a syntax error that takes the whole script with
  // it, including the view switcher.
  const NL = String.fromCharCode(10);
  const boxes = () => [...document.querySelectorAll('input.pick')];
  const chosen = () => boxes().filter(b => b.checked);
  const stamp = new Date().toISOString().replace(/\.\d+Z$/, 'Z');
  function build(){
    const picked = chosen();
    const lines = [
      '# slimpdm merge selection',
      '# slimpdm merge ' + SELECTION_DIR + ' --select <this file>'
        + (chosen().some(b => b.dataset.redline)
           ? '  --note "why"   (replaces frozen bytes -- say why)' : ''),
      'staging: ' + SELECTION_DIR,
      'created: ' + JSON.stringify(stamp),
      'select:'
    ];
    if(!picked.length) lines.push('  []');
    picked.forEach(b => {
      lines.push('  - pn: ' + JSON.stringify(b.dataset.pn));
      lines.push('    rev: ' + JSON.stringify(b.dataset.rev));
      if(b.dataset.redline) lines.push('    redline: true');
    });
    return lines.join(NL) + NL;
  }
  function refresh(){
    const n = chosen().length, total = boxes().filter(b => !b.disabled).length;
    const c = document.getElementById('pick-count');
    if(c) c.textContent = n + ' of ' + total + ' selected';
    const t = document.getElementById('pick-text');
    if(t) t.value = build();
  }
  document.querySelectorAll('[data-pick]').forEach(btn => btn.addEventListener('click', () => {
    const how = btn.dataset.pick;
    boxes().forEach(b => {
      if(b.disabled) return;
      b.checked = how === 'all' ? true
                : how === 'none' ? false
                : !b.dataset.redline;   // 'changed' leaves replacements alone
    });
    refresh();
  }));
  document.addEventListener('change', e => { if(e.target.classList.contains('pick')) refresh(); });
  const save = document.getElementById('pick-save');
  if(save) save.addEventListener('click', () => {
    const blob = new Blob([build()], {type: 'application/x-yaml'});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = SELECTION_DIR + '-selection.yaml';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
  refresh();
})();
"""


def _favicon() -> str:
    """
    The tab icon, as a data URI baked into the file.

    Same reasoning as _config_css: a generated page is meant to survive being
    zipped and mailed, and a link to a server that will not be there is worse
    than no icon at all.
    """
    from . import config

    return config.favicon_link()


def _config_css() -> str:
    """
    The project's own accent and color scheme, appended to the base sheet.

    Baked into the FILE, not injected when served, because a generated page is
    meant to survive being zipped and mailed and should look like the project
    it came from wherever it is opened.
    """
    from . import config

    css = config.css()
    return ("\n" + css) if css else ""


def _page(title: str, body: str, script: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(title)}</title>{_favicon()}<style>{CSS}{_config_css()}</style></head><body>
{body}
{f'<script>{script}</script>' if script else ''}
</body></html>
"""


# -- release mode ----------------------------------------------------------

def _tree_rows(recs: dict, roots: list) -> list:
    """
    (depth, pn, qty, cycle). Guards against a BOM that contains itself rather
    than trusting the data -- these are files a human can edit, and the
    alternative is a blown stack.
    """
    rows: list = []

    def walk(pn, depth, qty, seen):
        cycle = pn in seen
        rows.append((depth, pn, qty, cycle))
        if cycle or depth > 12:
            return
        for line in sorted(recs.get(pn, {}).get("bom", []), key=lambda k: str(k.get("pn"))):
            walk(str(line.get("pn")), depth + 1, line.get("qty"), seen | {pn})

    for r in roots:
        walk(r, 0, None, frozenset())
    return rows


def _tree_rows_vault(hist: dict, pn: str, rev) -> list:
    """
    (depth, pn, rev, qty, cycle) following the PINNED child revisions.

    A frozen BOM names the exact revision of each child it was built from, so
    the tree below a revision is deterministic and mixed revisions are the
    normal case. Walking `hist` by part number alone would show today's newest
    child under a historical parent, which is the wrong tree.
    """
    rows: list = []

    def rec_at(p, r):
        for x in hist.get(p, []):
            if x["_rev"] == r:
                return x
        return None

    def walk(p, r, depth, qty, seen):
        cycle = (p, r) in seen
        rows.append((depth, p, r, qty, cycle))
        if cycle or depth > 12:
            return
        node = rec_at(p, r)
        if not node:
            return
        for line in sorted(node.get("bom", []) or [], key=lambda k: str(k.get("pn"))):
            cr = _int(line.get("rev"))
            walk(str(line.get("pn")), cr, depth + 1, line.get("qty"), seen | {(p, r)})

    walk(pn, rev, 0, None, frozenset())
    return rows


def _tree_html(rows, href, describe, label_of=None) -> str:
    """
    Render tree rows as indented monospace. Shared by the index and every
    detail page so a BOM looks the same wherever it is shown.
    """
    out = []
    for row in rows:
        depth, key, qty, cycle = row[0], row[1], row[-2], row[-1]
        pad = "  " * depth
        q = f'<span class="qty">{_esc(qty)}&times; </span>' if qty else ""
        text = label_of(row) if label_of else str(key)
        target = href(row)
        label = (f'<a href="{target}">{_esc(text)}</a>' if target
                 else f'<span class="missing">{_esc(text)}</span>')
        note = ' <span class="note">&lt;- cycle</span>' if cycle else ""
        desc = describe(row)
        tail = f'  <span class="note">{_esc(desc)}</span>' if desc else ""
        out.append(f"<div>{pad}{q}{label}{note}{tail}</div>")
    return f'<div class="tree">{"".join(out)}</div>'


def _where_used(recs: dict, pn: str) -> list:
    """(parent, qty) for a release, where each part number appears once."""
    out = []
    for parent, r in sorted(recs.items()):
        for line in r.get("bom", []):
            if str(line.get("pn")) == pn:
                out.append((parent, line.get("qty")))
    return out


def _where_used_vault(hist: dict, pn: str) -> list:
    """
    (parent_pn, parent_rev, qty, child_rev) for EVERY revision of every parent
    that uses this part.

    A part is not used by an assembly, it is used by a REVISION of one, and a
    later revision may pin a different revision of the child or drop it
    entirely. Reporting only the latest parent would hide exactly the case
    somebody looks this up for: "what else has to change if I revise this."
    """
    out = []
    for parent, revs in sorted(hist.items()):
        for pr in revs:
            for line in pr.get("bom", []) or []:
                if str(line.get("pn")) == pn:
                    out.append((parent, pr["_rev"], line.get("qty"), line.get("rev")))
    return out


FLIP_JS = r"""
// J / L step through the parts, in the order the index lists them.
(function(){
  function go(u){ if(u) location.href = u; }
  addEventListener('keydown', function(e){
    if(e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target;
    if(t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
    if(t && t.isContentEditable) return;
    var k = (e.key || '').toLowerCase();
    if(k === 'j'){ e.preventDefault(); go(window.SC_PREV); }
    else if(k === 'l'){ e.preventDefault(); go(window.SC_NEXT); }
  }, true);

  // A browser's PDF viewer is a PLUGIN, not a document. While it holds focus
  // the page cannot see keystrokes at all, and no listener changes that -- so
  // the fix is to stop it KEEPING focus. Pointer events still reach it, so the
  // wheel scrolls the drawing exactly as before; it just never owns the
  // keyboard, and J/L keep working after you have clicked into it.
  setInterval(function(){
    var a = document.activeElement;
    if(a && a.tagName === 'IFRAME'){ a.blur(); window.focus(); }
  }, 200);
})();
"""


# PDF open parameters, appended to the URL of an embedded drawing.
#
# SolidWorks writes `/PageMode /UseOutlines` into the PDF catalog, so every
# viewer opens with the outline sidebar covering a third of a drawing that has
# one bookmark in it. These override that at VIEW time, which is the right
# place: the PDF is a frozen artifact and rewriting its catalog would change
# bytes the vault has hashed.
#
# Two spellings because the viewers disagree. `pagemode` is what PDF.js reads,
# so it is the one Firefox honours; `navpanes` is the Adobe open parameter that
# Chrome, Edge and Acrobat read. Each ignores the other's.
PDF_VIEW = "#pagemode=none&navpanes=0"


def _pdf_src(pdf, page):
    """The iframe source for a drawing, or None when there is none to show."""
    u = _art(pdf, page, "pdf")
    return u + PDF_VIEW if u else None


def _flip(prev, next_) -> str:
    """Previous/next links, and a reminder of the keys that do the same."""
    p = (f'<a href="{_esc(prev)}.html" title="J">&larr; {_esc(prev)}</a>' if prev
         else '<span class="note">&larr; first</span>')
    n = (f'<a href="{_esc(next_)}.html" title="L">{_esc(next_)} &rarr;</a>' if next_
         else '<span class="note">last &rarr;</span>')
    return (f'<div class="flip">{p}<span class="note">'
            f"<kbd>J</kbd> prev &middot; <kbd>L</kbd> next</span>{n}</div>")


def _flip_script(prev, next_) -> str:
    return (f"window.SC_PREV={json.dumps(prev + '.html') if prev else 'null'};"
            f"window.SC_NEXT={json.dumps(next_ + '.html') if next_ else 'null'};"
            + FLIP_JS)


def render_release_part(rec, recs, d, page, thumb, base, prev=None, next_=None) -> str:
    pn = rec["pn"]
    png = _pick(rec, base, "png")
    pdf = _pick(rec, base, "pdf")
    hero = (
        f'<div class="hero"><a href="{_rel(png, page)}"><img src="{_rel(thumb, page)}" alt="{_esc(pn)}"></a></div>'
        if thumb and png else
        (f'<div class="hero"><img src="{_rel(png, page)}" alt="{_esc(pn)}"></div>' if png else "")
    )
    links = " ".join(
        f'<a href="{u}">{_esc(label)}</a>'
        for u, label in ((_art(p, page, role), label)
                         for role, label, p in _files_of(rec, base))
        if u
    )
    kids_html = ""
    if rec.get("bom"):
        # The FULL nested structure, not just direct children -- the same tree
        # the index shows, rooted here. Reading a BOM one level at a time is
        # what the index view already exists to avoid.
        rows = _tree_rows(recs, [pn])[1:]   # drop the root; it is this page
        kids_html = "<h2>Bill of materials</h2>" + _tree_html(
            rows,
            href=lambda r: f"{r[1]}.html" if r[1] in recs else None,
            describe=lambda r: _desc_of(r[1], _rec_desc(recs)),
        )
    used = _where_used(recs, pn)
    used_html = ""
    if used:
        rows = "".join(
            f'<tr><td class="pn"><a href="{_esc(u)}.html">{_esc(u)}</a></td>'
            f'<td>{_esc(_desc_of(u, _rec_desc(recs)))}</td>'
            f'<td class="num">{_esc(q)}</td></tr>'
            for u, q in used
        )
        used_html = ('<h2>Used by</h2><div class="wrap"><table class="grid-t">'
                     "<thead><tr><th>assembly</th><th>description</th><th>qty</th></tr>"
                     f"</thead><tbody>{rows}</tbody></table></div>")
    else:
        used_html = '<h2>Used by</h2><p class="same">nothing in this release uses it</p>'
    pdf_src = _pdf_src(pdf, page) if pdf else None
    pdf_html = (
        f'<h2>Drawing</h2><iframe class="pdf" src="{pdf_src}" title="{_esc(pn)} drawing"></iframe>'
        if pdf_src else ""
    )
    # A staged part is priced against the revision it carries, the same way a
    # frozen one is against the revision it froze. `quotes/` is not in the
    # vault, so it is equally current for both.
    offers_html = render_offers(pn, rec.get("rev"), _OFFERS[0], _CONFIGS[0],
                                _LOTS[0])
    flag = ('<span class="flag" title="a modelling helper, not a catalog part">geometric rep</span>'
            if rec.get("geometric_rep") else "")
    body = f"""<a class="back" href="{_rel(base / 'index.html', page)}">&larr; index</a>
{_flip(prev, next_)}
<h1>{_esc(pn)} {flag}</h1>
<p class="sub">{_esc(_desc_of(pn, _rec_desc(recs)))}</p>
{_open_slot(rec)}
<div class="two">
  <div>{hero}<table class="kv">{_meta_rows(rec)}</table><p class="links">{links}</p></div>
  <div>{pdf_html}{kids_html}{used_html}</div>
</div>
{offers_html}
{_flip(prev, next_)}"""
    return _page(f"{pn} - {rec.get('description') or ''}", body,
                 _flip_script(prev, next_))


def _merge_view(d: Path, recs: dict, page: Path, thumbs: dict) -> tuple:
    """
    What `merge` would do with this staging directory, as a third view.

    Runs the same `compare.classify` the gate runs, so the page cannot drift
    from the command -- if this says a part is blocked, `merge` refuses it.
    """
    rows, counts = [], {}
    for _, rec in compare.load(d):
        pn = rec.get("pn") or "?"
        outcome, detail = compare.classify(d, rec)
        counts[outcome] = counts.get(outcome, 0) + 1
        # The vault's latest against what is staged: the pair is the whole
        # question at a glance -- V5 against V5 is a no-op, V5 against V6 is an
        # addition, and a blank vault column is a part the vault has never seen.
        have = vaultmod.revs_of(pn)
        rows.append((outcome in compare.BLOCKING, pn, outcome, detail,
                     max(have) if have else None, rec.get("rev")))
    rows.sort(key=lambda r: (not r[0], r[1]))

    body = ""
    for blk, pn, outcome, detail, vrev, srev in rows:
        t = thumbs.get(pn)
        mini = f'<img class="mini" src="{_rel(t, page)}" alt="" loading="lazy">' if t else ""
        link = (f'<a href="{PAGES}/{_esc(pn)}.html">{_esc(pn)}</a>'
                if pn in recs else _esc(pn))
        desc = _desc_of(pn, _rec_desc(recs))
        moved = vrev is not None and str(srev).strip().isdigit() and int(srev) != vrev
        # Anything mergeable is selectable. A part whose content differs
        # without a REV bump CAN be merged -- it replaces the frozen copy, and
        # what it replaces stays in the patch that introduced it -- so it gets
        # a box, just not a ticked one. Ticking it IS the warning: no command
        # refuses over it any more. Only a genuine no-op is disabled.
        redline = outcome in compare.REPLACES_FROZEN
        pickable = outcome != compare.UNCHANGED
        if pickable:
            box = (
                f'<input type="checkbox" class="pick" data-pn="{_esc(pn)}" '
                f'data-rev="{_esc(srev)}"'
                + (f' data-redline="1" title="REPLACES the frozen V{_esc(str(vrev))}'
                   " -- its content moved without a REV bump. The copy it replaces"
                   ' stays in the patch that introduced it."' if redline else " checked")
                + ">"
            )
        else:
            box = ('<input type="checkbox" disabled '
                   'title="already in the vault, identical -- nothing to merge">')
        body += (
            f"<tr><td>{box}</td><td>{mini}</td>"
            f'<td class="pn">{link}</td>'
            f"<td>{_esc(desc)}</td>"
            f'<td class="num">{("V" + str(vrev)) if vrev is not None else "&mdash;"}</td>'
            f'<td class="num {"warn-t" if moved else ""}">V{_esc(srev)}</td>'
            f'<td class="{"miss" if blk else ""}">{"&#9888; " if blk else ""}{_esc(outcome)}</td>'
            f"<td>{_esc(detail)}</td></tr>"
        )
    # Assemblies the vault already holds that will still point at the OLD
    # revision of something being staged. Not blocking, but the reason a
    # part-only release can leave a revision nothing reaches.
    stranded = compare.stranded_parents({r["pn"]: r for r in recs.values() if r.get("pn")})
    stranded_html = ""
    if stranded:
        srows = "".join(
            f'<tr><td class="pn">{_esc(parent)}</td><td class="num">V{_esc(prev)}</td>'
            f'<td class="pn">{_esc(child)}</td><td class="num">V{_esc(pinned)}</td>'
            f'<td class="num warn-t">V{_esc(want)}</td></tr>'
            for child, want, parent, prev, pinned in stranded
        )
        stranded_html = (
            '<div class="problems"><b>&#9888; '
            f"{len(stranded)} frozen assembly revision(s) will not reach "
            f"{len({c for c, *_ in stranded})} newly revised part(s).</b> "
            "Releasing a part on its own is legitimate, but nothing in the vault "
            "reaches the new revision until the parent is revised too."
            "</div><div class=\"wrap\"><table class=\"grid-t\"><thead><tr>"
            "<th>assembly</th><th>at</th><th>still pins</th><th>pinned</th>"
            "<th>staged</th></tr></thead>"
            f"<tbody>{srows}</tbody></table></div>"
        )

    blocked = sum(n for o, n in counts.items() if o in compare.BLOCKING)
    replacing = sum(n for o, n in counts.items() if o in compare.REPLACES_FROZEN)
    adds = counts.get(compare.NEW, 0)
    if blocked:
        banner = (f'<div class="problems"><b>{blocked} blocking problem(s) &mdash; '
                  f"merge will refuse.</b> Every other part is ready.</div>")
    else:
        banner = (f'<p class="same">Clean. <b>{adds}</b> revision(s) would be frozen as '
                  f"patch <code>{_esc(vaultmod.stamp())}-{_esc(vaultmod.slug(d.name))}</code>."
                  "</p>")
    if replacing:
        # Not a problem, and nothing refuses over it -- but it is the one thing
        # on this page you would want to have known before ticking the box.
        banner += (
            f'<div class="replacing"><b>{replacing} row(s) would REPLACE bytes already '
            "frozen.</b> Their content moved without a REV bump &mdash; and since "
            "SolidWorks rewrites a document completely on every save, that is more "
            "often a re-save than a design change. They are unticked by default. "
            "What they replace stays in the patch that introduced it and remains "
            "fetchable.</div>"
        )
    summary = " &middot; ".join(f"{n} {_esc(o)}" for o, n in sorted(counts.items()))
    # The selection is built and downloaded in the BROWSER -- a Blob and an
    # <a download>, which works from file:// and needs no server. The textarea
    # is there because some browsers refuse a download from a local file, and a
    # button that silently does nothing is worse than a box you can copy from.
    picker = (
        # Filled in by the server with a link that runs the merge; left empty
        # in a file on disk, where there would be nothing to run it.
        '<div id="merge-run"></div>'
        '<div class="picker">'
        '<button type="button" data-pick="all">all</button>'
        '<button type="button" data-pick="none">none</button>'
        '<button type="button" data-pick="changed">only changes</button>'
        '<button type="button" id="pick-save" class="primary">save selection&hellip;</button>'
        '<span id="pick-count" class="same"></span>'
        "<details><summary>or copy it</summary>"
        '<p class="same">If the browser blocks the download, paste this into a file '
        f"and run <code>slimpdm merge {_esc(d.name)} --select &lt;file&gt;</code>.</p>"
        '<textarea id="pick-text" rows="10" spellcheck="false" readonly></textarea>'
        "</details></div>"
    )
    html_ = (
        f"{banner}<p class=\"sub\">{summary}</p>{stranded_html}"
        '<div class="wrap"><table class="grid-t">'
        "<thead><tr><th></th><th></th><th>part</th><th>description</th>"
        "<th>in vault</th><th>staged</th><th>outcome</th><th>detail</th></tr></thead>"
        f"<tbody>{body}</tbody></table></div>"
        + picker
    )
    return html_, blocked, adds


def render_release_index(d, recs, export, thumbs, page) -> str:
    roots = [r["pn"] for r in (export or {}).get("roots", []) if r.get("pn") in recs]
    if not roots:
        children = {str(l.get("pn")) for r in recs.values() for l in r.get("bom", [])}
        roots = sorted(set(recs) - children)

    tree_html = _tree_html(
        _tree_rows(recs, roots),
        href=lambda r: f"{PAGES}/{r[1]}.html" if r[1] in recs else None,
        describe=lambda r: _desc_of(r[1], _rec_desc(recs)),
        label_of=lambda r: r[1] if r[1] in recs else f"{r[1]} (not in this release)",
    )

    trows = []
    for pn in sorted(recs):
        r = recs[pn]
        t = thumbs.get(pn)
        mini = f'<img class="mini" src="{_rel(t, page)}" alt="" loading="lazy">' if t else ""
        cells = _file_cells(r, d, page)
        w = str(r.get("weight") or "")
        wnum = re.match(r"[\d.]+", w)
        trows.append(
            f'<tr><td>{mini}</td>'
            f'<td class="pn"><a href="{PAGES}/{_esc(pn)}.html">{_esc(pn)}</a></td>'
            f'<td>{_esc(_desc_of(pn, _rec_desc(recs)))}</td>'
            f'<td>{_esc(r.get("material"))}</td>'
            f'<td class="num" data-sort="{wnum.group(0) if wnum else ""}">{_esc(w)}</td>'
            f'<td class="num">{_esc(r.get("rev"))}</td>'
            f'<td>{_esc(r.get("config"))}</td>'
            f'{cells}</tr>'
        )
    cards = []
    for pn in sorted(recs):
        r = recs[pn]
        t = thumbs.get(pn)
        img = (f'<img src="{_rel(t, page)}" alt="{_esc(pn)}" loading="lazy">'
               if t else '<div class="noimg">no image</div>')
        cards.append(
            f'<article class="card"><div class="thumb">'
            f'<a href="{PAGES}/{_esc(pn)}.html">{img}</a></div>'
            f'<h3><a href="{PAGES}/{_esc(pn)}.html">{_esc(pn)}</a></h3>'
            f'<p class="desc">{_esc(_desc_of(pn, _rec_desc(recs)))}</p>'
            f'<table class="kv">{_meta_rows(r)}</table></article>'
        )

    merge_html, blocked, adds = _merge_view(d, recs, page, thumbs)
    merge_badge = (f' <span class="flag warn">{blocked}</span>' if blocked
                   else f' <span class="flag">{adds}</span>')
    problems = (export or {}).get("problems") or []
    problems_html = (
        '<h2>Problems</h2><div class="problems"><ul>'
        + "".join(f"<li>{_esc(p)}</li>" for p in problems)
        + "</ul></div>"
    ) if problems else ""
    packets = sorted(d.glob("*.drawings.pdf"))
    packet_html = (
        '<p class="links">' + " &middot; ".join(
            f'<a href="{_rel(q, page)}">{_esc(q.name)}</a>' for q in packets)
        + " &mdash; every drawing in one PDF</p>"
    ) if packets else ""
    assemblies = sum(1 for r in recs.values() if r.get("bom"))
    n_art = sum(1 for r in recs.values() for f in r.get("files", [])
                if f.get("role") in ("step", "pdf", "dxf", "png"))
    body = f"""<h1>{_esc(d.name)}</h1>
<p class="sub">compiled {_esc((export or {}).get("compiled") or "unknown")}
 &middot; page generated {_esc(datetime.now(timezone.utc).isoformat(timespec="seconds"))}</p>
<ul class="stats">
  <li><b>{len(recs)}</b><span>part numbers</span></li>
  <li><b>{assemblies}</b><span>assemblies</span></li>
  <li><b>{n_art}</b><span>artifacts</span></li>
  <li><b>{len(roots)}</b><span>roots</span></li>
</ul>
{packet_html}
{problems_html}
<h2>Structure</h2>
{tree_html}
<h2>Parts</h2>
<div class="tabs">
  <button data-view="table" aria-selected="true">Table</button>
  <button data-view="cards" aria-selected="false">Cards</button>
  <button data-view="merge" aria-selected="false">Merge{merge_badge}</button>
</div>
<div id="view-table" class="wrap"><table class="grid-t">
<thead><tr><th></th><th>part</th><th>description</th><th>material</th><th>weight</th>
<th>rev</th><th>config</th><th>SLDPRT<br>SLDASM</th><th>SLDDRW</th><th>STEP</th><th>PDF</th><th>DXF</th><th>PNG</th></tr></thead>
<tbody>{"".join(trows)}</tbody></table></div>
<div id="view-cards" class="grid" hidden>{"".join(cards)}</div>
<div id="view-merge" hidden>{merge_html}</div>"""
    # The picker needs to name the staging directory in the file it writes, so
    # the saved selection carries the command it belongs to.
    prelude = "const SELECTION_DIR = " + json.dumps(d.name) + ";\n"
    return _page(d.name, body, prelude + SORT_JS)


# -- vault mode ------------------------------------------------------------

def _design_hashes(rec: dict) -> dict:
    return {f["name"]: f.get("sha256") for f in rec.get("files", [])
            if f.get("role") in compare.DESIGN_ROLES}


# Vendor offers are loaded ONCE per `site` run and shared by every page. A
# mutable holder rather than a module constant so the loader can fill it after
# printing whatever was wrong with the files -- 174 pages each re-reading
# quotes/ and each printing the same parse error is not a report, it is noise.
_OFFERS = [{}]

# The lots, beside the offers and loaded in the same breath: a set is priced
# as a set and belongs to no single part number, so it cannot live in `_OFFERS`
# -- see `quotes.load`.
_LOTS = [[]]

# The operations, beside the offers and loaded the same way and for the same
# reason. They are not in the vault -- an operation is not a revision, see
# `ops` -- so like a price they are read at the moment the page is written.
_TIMES = [None]

# Beside the offers, and for the same reason: {pn: SolidWorks configuration},
# loaded once per run. A handful of parts record their cut length only there --
# `SC-0245` with `config: SC-0245-12FT` -- and pricing them needs it. See
# `partnum.length_of`.
_CONFIGS = [{}]


def _vault_lookup(hist: dict):
    """
    `(pn, rev) -> record` over an already-loaded vault history.

    Built from `hist` rather than re-resolving the vault, because `site` has
    just done that work and resolving again per page turned a 40-second run
    into minutes the first time this was written the obvious way.
    """
    index: dict = {}
    for pn, revs in hist.items():
        for r in revs:
            index[(pn, str(r["_rev"]))] = r
        if revs:
            index[(pn, None)] = revs[0]

    def lookup(pn, rev):
        return index.get((pn, str(rev))) or index.get((pn, None))

    return lookup


def _money(v, cur: str) -> str:
    return "&mdash;" if v is None else (f"{v:,.2f} {cur}" if cur else f"{v:,.2f}")


def render_lots(pn, rev, lots) -> str:
    """
    The sets this part is sold inside, as a table under the Quotes one.

    Its own table rather than a row in the offers table, because a lot is not
    an offer for this part: the price on it buys several other parts too, and a
    figure in a `price breaks` column that you cannot pay for one of these
    would be the most misleading number on the page. What it shows instead is
    the set -- what is in it, what the set costs -- and leaves the arithmetic
    to a costing, which is the only place a set can honestly be turned into a
    number for one part.

    Sets that do not cover this revision are listed and labelled, for the same
    reason offers that do not are: it is the case where you most need to know
    the price exists.
    """
    from . import quotes as quotesmod

    s = quotesmod.sort_lots(lots, pn, rev, date.today())
    if not s:
        return ""
    rows = []
    for group, why in ((s.live, ""), (s.superseded, "superseded"),
                       (s.expired, "expired"), (s.future, "not yet"),
                       (s.other_rev, "other revision")):
        for lot in group:
            q = lot.quote
            breaks = ", ".join(f"{qy:g}+ @ {p:,.4g}" for qy, p in lot.breaks)
            holds = ", ".join(
                f'{i.qty:g}&times; <a href="{_esc(i.pn)}.html">{_esc(i.pn)}</a>'
                f' <span class="flag">{_esc(i.supplies)}</span>'
                for i in lot.items)
            note = {
                "": "",
                "superseded": "a later quote for this set replaced it",
                "expired": f"ran out {_esc(q.valid_through)}",
                "not yet": f"issued {_esc(q.issued)}, after this date",
                "other revision": f"the set is not a price for V{_esc(rev)} of "
                                  "this part",
            }[why]
            note = " &middot; ".join(x for x in (_esc(lot.notes), note,
                                                 _esc(q.reference)) if x)
            rows.append(
                ("<tr>" if not why else '<tr class="stale-offer">')
                + f'<td class="pn">{_esc(lot.label)}</td>'
                f"<td>{_esc(q.vendor)}</td>"
                f'<td class="num">{lot.qty_of(pn):g}</td>'
                f"<td>{holds}</td>"
                f'<td class="num">{lot.moq:g}</td>'
                f'<td>{_esc(lot.lead) or "&mdash;"}</td>'
                f"<td>{_esc(breaks)}</td>"
                f'<td class="note">{note}</td>'
                f'<td class="note">{_esc(q.where)}</td></tr>')
    return f"""<h3>Sold in a set</h3>
<p class="same">{len(s.live)} live set(s) hold this part. <b>The price is for the
whole set</b> and does not divide &mdash; a costing buys whole sets when that is
cheaper than buying the parts, and says so; it never invents a per-part share of
a set price.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>set</th><th>vendor</th><th>per set</th><th>the set holds</th><th>moq</th>
<th>lead</th><th>price per set</th><th></th><th>file</th>
</tr></thead><tbody>{"".join(rows)}</tbody></table></div>"""


def render_offers(pn, rev, offers, configs=None, lots=None) -> str:
    """
    Who sells this part, at what price, for which revisions.

    **On the part's own page, because that is where somebody looks.** This did
    not exist, and the effect was that vendor data was invisible on precisely
    the parts that had it: prices only ever appeared inside the Roll-up
    section, `render_rollup` returns nothing for a part with no children, and
    every purchased part is a leaf. A hundred and seventy pages of CAD
    metadata, ninety-eight parts with quotes on file, and no page showed one.

    Offers that do NOT cover this revision are listed too, greyed and labelled.
    Hiding them would answer "who sells this" with silence for a part whose
    vendor is right there in the file under another revision -- and that is
    the case where you most need to know a quote exists, because it is the one
    where somebody has to decide whether the change mattered.

    A cut-to-length part is asked about through `offers_for`, so `SC-0298-18FT`
    shows the price it gets from the per-foot quote on `SC-0298`. Testing
    `offers.get(pn)` instead would give every length variant in the tree a page
    with no Quotes section at all, which is the same silence in a different
    place -- the price is on file, nobody typed it against this number.
    """
    from . import quotes as quotesmod

    cfg = (configs or {}).get(pn)
    lst = quotesmod.offers_for(offers, pn, cfg)
    # A part nobody quoted on its own may still be sold inside a set, and that
    # is exactly the part whose page would otherwise say nothing about price.
    sets = render_lots(pn, rev, lots)
    if not lst:
        return f'<h2 id="quotes">Quotes</h2>{sets}' if sets else ""

    day = date.today()
    s = quotesmod.sort_offers(offers, pn, rev, day, cfg)
    # Usable first, then the reasons, each labelled with WHY it is not a
    # price. One table, because "who sells this" has one answer and the
    # qualifications belong beside it rather than in three tables you have to
    # notice.
    groups = ((s.live, ""), (s.superseded, "superseded"),
              (s.expired, "expired"), (s.future, "not yet"),
              (s.other_rev, "other revision"))

    rows = []
    for group, why in groups:
        for o in sorted(group, key=lambda x: min((p for _q, p in x.breaks), default=0.0)):
            q = o.quote
            # A derived offer's quantities are pieces where the vendor's were
            # feet, so they come out fractional. Two places, because
            # `5.55556+` reads as a defect rather than as an 18 ft cut off a
            # 100 ft break.
            breaks = ", ".join(
                (f"{qy:,.2f}+ @ {p:,.4g}" if o.stock else f"{qy:g}+ @ {p:,.4g}")
                for qy, p in o.breaks)
            sku = (f'<a href="{_esc(o.url)}">{_esc(o.sku or "link")}</a>'
                   if o.url else _esc(o.sku))
            valid = (f"{_esc(q.issued or '?')} &rarr; "
                     f"{_esc(q.valid_through) if q.valid_through else 'no end'}")
            note = {
                "": "",
                "superseded": "a later quote for this SKU replaced it",
                "expired": f"ran out {_esc(q.valid_through)}",
                "not yet": f"issued {_esc(q.issued)}, after this date",
                "other revision": f"not V{_esc(rev)}",
            }[why]
            # The reference travels WITH the reason, never instead of it. The
            # vendor's own quote number is most wanted on exactly the rows
            # that have a reason -- it is what you cite when you ring them
            # about the quote that ran out. The part's own note goes first:
            # "without mods -- pricing is for no holes" is the whole reason
            # two rows from one vendor are two prices and not a mistake.
            # A price nobody typed says so, first. It is the one row on the
            # page whose number cannot be found by opening the quote file and
            # looking for this part number.
            note = " · ".join(x for x in (_esc(o.notes), note,
                                          (o.stock.describe() if o.stock else ""),
                                          _esc(q.reference)) if x)
            rows.append(
                ("<tr>" if not why else '<tr class="stale-offer">')
                + f"<td>{_esc(q.vendor)}</td>"
                f'<td><span class="flag">{_esc(q.kind)}</span></td>'
                f"<td>{sku}</td>"
                f'<td class="num">{valid}</td>'
                f'<td class="num">{_esc(o.supplies)}</td>'
                f'<td class="num">{o.moq:g}</td>'
                f'<td>{_esc(o.lead) or "&mdash;"}</td>'
                f"<td>{_esc(breaks)}</td>"
                f'<td class="note">{note}</td>'
                f'<td class="note">{_esc(q.where)}</td></tr>'
            )

    if s.live:
        cheapest = min(min(p for _q, p in o.breaks) for o in s.live)
        cur = s.live[0].currency
        # Cheapest and soonest are stated side by side because they are often
        # different vendors, and a page that showed only the price would let
        # you pick the slow one without ever seeing the choice.
        quickest = quotesmod.soonest(s.live)
        speed = ("" if quickest is None else
                 f", soonest <b>{_esc(quickest.lead)}</b>")
        head = (f'<p class="same">{len(s.live)} live quote(s) for V{_esc(rev)} on '
                f"{_esc(day)}, from <b>{cheapest:,.4g} {_esc(cur)}</b> each at the "
                f"best break{speed}. A break is a floor, not a bracket: below the "
                "lowest quantity a vendor is not selling, so nothing is priced "
                "there.</p>")
    else:
        # Which kind of nothing, because the answer to "why can I not buy
        # this" is different in each case and all three look identical from a
        # total that simply omits the part.
        reason = ("every quote for it has run out &mdash; the vendors are below, "
                  "so ask again" if s.expired else
                  "the quotes on file name other revisions, so somebody has to "
                  "decide whether the change matters" if s.other_rev else
                  "nothing on file applies")
        head = (f'<p class="changed"><b>No live quote for V{_esc(rev)} on '
                f"{_esc(day)}</b> &mdash; {reason}.</p>")

    return f"""<h2 id="quotes">Quotes</h2>
{head}
<div class="wrap"><table class="grid-t"><thead><tr>
<th>vendor</th><th>kind</th><th>sku</th><th>issued &rarr; through</th>
<th>supplies</th><th>moq</th><th>lead</th><th>price breaks</th><th></th><th>file</th>
</tr></thead><tbody>{"".join(rows)}</tbody></table></div>
<p class="note">Each file in <code>quotes/</code> is a list of quotes, and a
quote is one priced document from one vendor on one day, for the revisions it
names. They are read at the moment a page is written, and they are <b>not</b>
in the vault &mdash; a price is not a revision, it changes without the part
changing, and freezing it write-once would mean a new revision of a bolt every
time a quote expired.</p>
{sets}"""


def _plain_desc(lookup):
    """
    `(pn, rev) -> description`, unescaped, for anything that is not HTML.

    The roll-up's own `desc` escapes on the way out because it lands in a
    table cell; the breakdown's descriptions land in a JSON blob and are escaped
    by the browser when it draws them, so escaping here would put `&amp;` in a
    tooltip. Same lookup, one round of escaping each, applied where the text
    actually goes.
    """
    def describe(cpn, crev=None):
        own = (lookup(cpn, crev) or {}).get("description") or ""
        if own:
            return own
        return _desc_of(cpn, lambda p: (lookup(p, None) or {}).get("description") or "")

    return describe


def render_rollup(pn, rev, lookup, offers, lots=None, times=None) -> str:
    """
    Weight, cost and shop time for one revision, rolled up through its BOM.

    Static: it is arithmetic over records already on disk, so it belongs in the
    generated page rather than behind a server.

    **Weight, money and hours are one section, not three.** They are the same
    tree with a different number on each line, so the breakdown block below
    carries all of them and a switch decides which the map, the tree and the two
    tables are about -- see `breakdown`. Time is the one that ADDS rather than
    decomposes, which the breakdown draws as a tile of its own for each
    assembly's bench work; the arithmetic is the same tree either way, and
    building a second set of views for it is how the two end up disagreeing
    about what is in the assembly. The detailed cost table stays underneath it
    in HTML, because
    "who do I buy this from, and when does it turn up" is a different question
    from "where is the money", and it is the one you print.

    **A generated page carries a LADDER of build quantities**, every rung a real
    costing: cost does not scale, so a page that multiplied a one-off total by
    ten would be wrong in exactly the place this tool exists to be right about.
    Any quantity that is not a rung is the server's (`/cost/<pn>`) or the
    command line's (`slimpdm cost <pn> --qty N`).
    """
    from . import quotes as quotesmod, rollup as rollupmod

    node = rollupmod.rollup(pn, rev, lookup)
    if not node.children:
        return ""      # a leaf part rolls up to itself; the table already says so

    diff = rollupmod.discrepancy(node)
    gap = ""
    if diff is not None and abs(diff) > 0.05:
        # A tenth of a pound is rounding; more than that means the BOM and the
        # solid model disagree about what is in this assembly.
        gap = (f'<p class="changed">SolidWorks and the BOM differ by '
               f"{diff:+.2f} lb &mdash; something is modelled but not listed, or "
               "listed but unweighed.</p>")
    unweighed = (f'<p class="changed">{node.unknown:g} line item(s) carry no weight '
                 "at all, so the roll-up is a lower bound.</p>"
                 if node.unknown else "")

    # A part number is a handle, not a name, and a column of thirty of them
    # asks you to know all thirty by heart. `lookup` has the record already --
    # it is what the roll-up walked -- so the description costs nothing here.
    def desc(cpn, crev=None):
        own = (lookup(cpn, crev) or {}).get("description") or ""
        if own:
            return _esc(own)
        # No description of its own: a cut length borrows the stock's, by the
        # same rule every other table on the site follows.
        return _esc(_desc_of(
            cpn, lambda p: (lookup(p, None) or {}).get("description") or ""))

    # Every rung of the ladder, costed here. The first is the build of one the
    # detailed table below is written for; the rest are what the switch on the
    # breakdown offers. See `breakdown.ladder`.
    rungs = breakdown.ladder(node, offers, lots, _CONFIGS[0])

    cost_html = ""
    c = rungs[0][1] if rungs else None
    cur = quotesmod.currency_of(offers, lots)
    if c is not None:
        lines, grand = c.lines, c.total
        priced = [ln for ln in lines if ln.total is not None]
        crows = "".join(
            f'<tr><td class="pn">{_esc(ln.label)}</td>'
            f"<td>{desc(ln.pn, ln.rev)}</td>"
            f'<td class="num">{ln.qty:g}</td>'
            f'<td class="num">{ln.bought:,.2f}</td>'
            f'<td class="num">{_money(ln.total, cur)}</td>'
            # Only where a minimum forced it. Repeating the same figure in two
            # columns on every ordinary line teaches you to stop reading both.
            + f'<td class="num">{_money(ln.outlay, cur) if ln.forced else ""}</td>'
            f'<td>{_esc(ln.offer.lead) or "&mdash;"}</td>'
            f"<td>{_esc(ln.offer.vendor)}</td>"
            f'<td class="note">{_esc(ln.offer.quote.describe())}'
            + (f" &middot; {_esc(ln.offer.stock.describe())}"
               if ln.offer.stock else "")
            + (f" &middot; {ln.from_lot:g} more came from "
               f"<b>{_esc(ln.lot.label)}</b>" if ln.from_lot > 1e-9 else "")
            + "</td></tr>"
            for ln in priced
        )
        # The sets, above the parts: a set is a purchase and the parts inside
        # it are not, so a table of lines that quietly omitted the money spent
        # on kits would not add up to the total beside it.
        lot_html = ""
        if c.lots:
            lrows = "".join(
                f'<tr><td class="pn">{_esc(ll.label)}</td>'
                f'<td class="num">{ll.count:g}</td>'
                f'<td>{_esc(", ".join(f"{q:g}x {p}" for p, _r, q in ll.supplied))}'
                + (f'<br><span class="note">spare: '
                   + _esc(", ".join(f"{q:g}x {p}" for p, q in ll.spare))
                   + "</span>" if ll.spare else "")
                + f'</td><td class="num">{_money(ll.total, cur)}</td>'
                f'<td class="num">{_money(ll.outlay, cur) if ll.forced else ""}</td>'
                f'<td>{_esc(ll.lot.lead) or "&mdash;"}</td>'
                f"<td>{_esc(ll.vendor)}</td>"
                f'<td class="note">{_esc(ll.lot.quote.describe())}</td></tr>'
                for ll in c.lots)
            saved = c.lot_saving
            how = (f"{_money(saved, cur)} less than those parts loose"
                   if saved > 0.005 else
                   (f"{_money(-saved, cur)} <b>more</b> than those parts would "
                    "cost loose &mdash; taken because nothing else prices all "
                    "of them" if saved < -0.005 else "the same either way"))
            lot_html = f"""<h4>Bought as sets</h4>
<p class="same">{len(c.lots)} set(s), {how}. A set is priced as a set; whole ones
are bought, and anything they do not cover is bought part by part below.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>set</th><th>sets</th><th>covers</th><th>cost, this build</th><th>to buy</th>
<th>lead</th><th>vendor</th><th>quote</th>
</tr></thead><tbody>{lrows}</tbody></table></div>"""
        missing = ""
        for items, why in (
            (c.unpriced, f"of {len(lines)} parts have no quote at all, so this is "
                         "what the quoted ones cost and nothing more"),
            (c.wrong_rev, "part(s) are sold, but not at the revision this build "
                          "pins &mdash; the quote on file names other revisions"),
            (c.expired, "part(s) have a quote that ran out, so it is not a price"),
            (c.not_yet, "part(s) were not quoted yet on this date &mdash; the "
                        "quote on file was issued later"),
        ):
            if items:
                shown = ", ".join(items[:8])
                missing += (f'<p class="changed">{len(items)} {why} '
                            f"&mdash; {_esc(shown)}"
                            + (f" +{len(items) - 8} more" if len(items) > 8 else "")
                            + ".</p>")
        # The longest lead, not the average: everything else arriving in a week
        # is still a ten-week build if one thing takes ten weeks.
        if c.lead_days is None:
            sched = ('<p class="note">No quote here states a lead time, so this '
                     "build has no schedule on file.</p>")
        else:
            bound = (" It is a lower bound &mdash; parts named above are "
                     "unpriced or carry no quoted lead time."
                     if c.lead_is_lower_bound else "")
            sched = (f'<p class="same">longest lead <b>{_esc(c.lead)}</b>, set by '
                     f"{_esc(', '.join(c.paced_by[:4]))}"
                     + (f" +{len(c.paced_by) - 4} more" if len(c.paced_by) > 4 else "")
                     + f" &mdash; all of it in hand by {_esc(c.ready_by())} if "
                     f"ordered {_esc(c.as_of)}.{bound}</p>")
        # The two figures, and only where they differ. See quotes.Priced.
        spend = (f' &middot; <b>{_money(c.outlay, cur)}</b> to buy, '
                 f"{_money(c.overbuy, cur)} of it material this build does not "
                 f"use" if c.overbuy > 0.005 else "")
        cost_html = f"""<h4>Cost and lead, one build</h4>
{missing}
<p class="same">priced parts total <b>{_money(grand, cur)}</b>
({len(c.priced_lines)} of {len(lines)}){spend}</p>
{sched}
{lot_html}
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>description</th><th>need</th><th>buy</th>
<th>cost, this build</th><th>to buy</th><th>lead</th><th>vendor</th><th>quote</th>
</tr></thead><tbody>{crows}</tbody></table></div>
<p class="note">Quotes live on {_esc(c.as_of)}. An expired quote is not a cheap
quote &mdash; it is left out of the total and named above. Lead times are the
vendor's own, in calendar days, and the build takes the longest of them. The
total is what this build <i>uses</i>; where a vendor minimum forces you to buy
more, <b>to buy</b> says what the purchase order costs.</p>"""

    # No stats row of its own up here: the breakdown carries one that says the
    # same things and keeps saying them as you switch measure, change the
    # quantity or zoom into a branch. Two rows agreeing at load and diverging
    # on the first click is worse than one.
    return f"""<h2>Roll-up</h2>
{gap}{unweighed}
{breakdown.render(node, rungs, _plain_desc(lookup), "%s.html", cur,
                  "Where the weight, the money and the hours are",
                  times=times)}
{cost_html}"""


def render_vault_part(pn, revs, vault, page, thumbs, hist=None, prev=None, next_=None) -> str:
    blocks = []
    for i, rec in enumerate(revs):
        older = revs[i + 1] if i + 1 < len(revs) else None
        key = rec["_stem"]
        t = thumbs.get(key)
        png = vault / rec["_patch"] / f"{key}.png"
        png_url = _art(png, page, "png") if png.exists() else None
        # The thumbnail is ours and always local; only what it links TO can be
        # somewhere else. A hero with no full-size to open is still a hero.
        hero = (f'<div class="hero">'
                + (f'<a href="{png_url}">' if png_url else "")
                + f'<img src="{_rel(t, page)}" alt="">'
                + ("</a>" if png_url else "") + "</div>") if t else ""
        # The vault names blobs by part number and revision, not by the source
        # filename: HHCS.SLDPRT backs three part numbers, so the original name
        # cannot identify a revision. `files[].name` records the original for
        # `fetch` to restore; here only the suffix is used.
        blobs = [(f, vault / rec["_patch"] / (key + Path(f["name"]).suffix))
                 for f in rec.get("files", [])]
        links = " ".join(
            f'<a href="{u}">{_esc(_ext_label(f["name"]))}</a>'
            for f, u in ((f, _art(b, page, f.get("role", "")) if b.exists() else None)
                         for f, b in blobs)
            if u
        )
        if older is None:
            change = '<p class="same">first frozen revision</p>'
        else:
            now, was = _design_hashes(rec), _design_hashes(older)
            diff = sorted(n for n in set(now) | set(was) if now.get(n) != was.get(n))
            change = (f'<p class="changed">changed since V{older["_rev"]}: {_esc(", ".join(diff))}</p>'
                      if diff else
                      f'<p class="same">design files identical to V{older["_rev"]}</p>')
        pdf = vault / rec["_patch"] / f"{key}.pdf"
        pdf_url = _pdf_src(pdf, page) if pdf.exists() else None
        pdf_html = (f'<iframe class="pdf" src="{pdf_url}" '
                    f'title="{_esc(key)}"></iframe>' if pdf_url else "")
        bom_html = ""
        if rec.get("bom"):
            # Follows the PINNED child revisions, so this is the tree as this
            # revision was built -- not today's newest children under it.
            rows = _tree_rows_vault(hist or {}, pn, rec["_rev"])[1:]
            bom_html = "<h4>Bill of materials</h4>" + _tree_html(
                rows,
                href=lambda r: f"{r[1]}.html" if r[1] in (hist or {}) else None,
                describe=lambda r: (next(
                    (x.get("description", "") for x in (hist or {}).get(r[1], [])
                     if x["_rev"] == r[2]), "")
                    or _desc_of(r[1], _hist_desc(hist))),
                label_of=lambda r: f'{r[1]} V{r[2]}' if r[2] is not None else str(r[1]),
            )
        blocks.append(f"""<div class="rev">
  <h3>V{_esc(rec["_rev"])}</h3>
  <p class="when">frozen {_esc(rec.get("frozen_at") or "unknown")}
   &middot; patch <a href="patches.html#{_esc(rec["_patch"])}">{_esc(rec["_patch"])}</a></p>
  {change}
  <div class="two"><div>{hero}<table class="kv">{_meta_rows(rec)}</table>
  <p class="links">{links}</p></div><div>{pdf_html}{bom_html}</div></div>
</div>""")
    # Weight and cost for the LATEST revision only. Every revision has its own
    # figures, but the question is almost always about the current one, and
    # thirteen roll-up tables down one page answers it worse than one does.
    rollup_html = ""
    try:
        rollup_html = render_rollup(pn, revs[0]["_rev"], _vault_lookup(hist or {}),
                                    _OFFERS[0], _LOTS[0], _TIMES[0])
    except Exception as exc:
        print(f"  {pn}: roll-up skipped -- {exc}")

    # Who sells it, for the latest revision -- same reasoning as the roll-up.
    offers_html = render_offers(pn, revs[0]["_rev"], _OFFERS[0], _CONFIGS[0],
                                _LOTS[0])
    # The cost link belongs to the PAGE, not to the roll-up, and used to be
    # emitted inside it. A purchased part has no roll-up, so the one kind of
    # part you would want to cost at a quantity was the one kind that could
    # not be. Emitted once, wherever there is anything to cost.
    cost_link = COST_SLOT % _esc(pn) if (rollup_html or offers_html) else ""
    # Unconditional, unlike the cost link: a part with no quote at all is
    # exactly the part somebody has just been emailed a price for.
    quote_link = QUOTE_SLOT % _esc(pn)

    used = _where_used_vault(hist or {}, pn)
    if used:
        rows = "".join(
            f'<tr><td class="pn"><a href="{_esc(u)}.html">{_esc(u)}</a></td>'
            f"<td>{_esc(_desc_of(u, _hist_desc(hist)))}</td>"
            f'<td class="num">V{_esc(ur)}</td>'
            f'<td class="num">{_esc(q)}</td>'
            f'<td class="num">V{_esc(cr)}</td></tr>'
            for u, ur, q, cr in used
        )
        used_html = (
            '<h2>Used by</h2><p class="same">every revision of every parent that '
            'pins this part &mdash; "pinned" is which revision of it that parent '
            'was built from.</p>'
            '<div class="wrap"><table class="grid-t"><thead><tr>'
            "<th>assembly</th><th>description</th><th>at</th><th>qty</th>"
            "<th>pinned</th>"
            f"</tr></thead><tbody>{rows}</tbody></table></div>"
        )
    else:
        used_html = '<h2>Used by</h2><p class="same">no frozen assembly uses it</p>'
    body = f"""<a class="back" href="index.html">&larr; vault</a>
{_flip(prev, next_)}
<h1>{_esc(pn)}</h1>
<p class="sub">{_esc(_desc_of(pn, _hist_desc(hist)))} &middot; {len(revs)} revision(s)</p>
{_open_slot(revs[0])}
{cost_link}
{quote_link}
{rollup_html}
{offers_html}
{used_html}
<h2>History</h2>
{"".join(blocks)}
{_flip(prev, next_)}"""
    return _page(f"{pn} - revisions", body,
                 _flip_script(prev, next_) + SORT_JS
                 + (breakdown.JS if 'class="bd"' in body else ""))


def render_patches(vault: Path, page: Path) -> str:
    """
    The vault as a history: what each merge froze, when, and why.

    This is the view a flat vault could not offer at all -- 175 revisions
    frozen in one act left no record of the act.
    """
    # A patch records `pn` and `rev` and nothing about what the part IS, so the
    # descriptions come from the records themselves. `resolve` is cached, so
    # this is a dictionary lookup rather than a second walk of the vault --
    # and a list of 174 bare part numbers is exactly the list that needs them.
    said = {pn: (r.record.get("description") or "")
            for (pn, _rev), r in vaultmod.resolve(vault).items()}
    blocks = []
    for patch in reversed(vaultmod.patch_dirs(vault)):
        meta = vaultmod.patch_meta(patch)
        revs = meta.get("revisions") or []
        rows = "".join(
            f'<tr><td class="pn"><a href="{_esc(r.get("pn"))}.html">{_esc(r.get("pn"))}</a></td>'
            f'<td>{_esc(_desc_of(r.get("pn"), said.get))}</td>'
            f'<td class="num">V{_esc(r.get("rev"))}</td>'
            f'<td>{_esc(r.get("source"))}</td></tr>'
            for r in sorted(revs, key=lambda r: str(r.get("pn")))
        )
        flag = ('<span class="flag warn">replaced frozen bytes</span>'
                if meta.get("redline") else "")
        # The parts list is COLLAPSED. A patch that froze 174 revisions puts
        # 174 rows between you and the next patch, which turns the one view
        # that answers "what happened, and when" into a scroll. The heading,
        # the date, the count and the note are what you read; the parts are
        # what you open when one of those makes you want to.
        blocks.append(f"""<div class="rev" id="{_esc(patch.name)}">
  <h3>{_esc(patch.name)} {flag}</h3>
  <p class="when">{_esc(meta.get("created") or "unknown")} &middot; {len(revs)} revision(s)</p>
  <p class="desc">{_esc(meta.get("note") or "")}</p>
  {FETCH_SLOT % _esc(patch.name)}
  <details class="parts">
    <summary>{len(revs)} part(s)</summary>
    <div class="wrap"><table class="grid-t">
    <thead><tr><th>part</th><th>description</th><th>rev</th><th>source</th></tr></thead>
    <tbody>{rows}</tbody></table></div>
  </details>
</div>""")
    body = f"""<a class="back" href="index.html">&larr; vault</a>
<h1>patches</h1>
<p class="sub">newest first &middot; a patch is what one merge froze</p>
{"".join(blocks)}"""
    return _page("vault patches", body, SORT_JS)


def _cheapest(pn: str, rev) -> tuple:
    """
    (cell, sort key) for the index's `buy` column: the best unit price on file.

    Four distinct answers, and the last three are why this is not just a
    number. Blank means nobody quoted it at all. A price means there is a live
    quote. **`V?` means somebody sells the part but the quote names other
    revisions**, and **`old` means every quote for it has run out** -- from a
    list view those are the findings, because both look exactly like a priced
    part until you open the page.
    """
    from . import quotes as quotesmod

    cfg = _CONFIGS[0].get(pn)
    if not quotesmod.offers_for(_OFFERS[0], pn, cfg):
        # Sold only inside a set. A blank here would read as "nobody quoted
        # it", which is the one thing it is not -- and there is no unit price
        # to put in this column, because that is what a set means.
        if quotesmod.lots_for(_LOTS[0], pn, rev):
            return ('<span class="flag" title="priced only as part of a set">'
                    "set</span>", "-0.5")
        return "", ""
    s = quotesmod.sort_offers(_OFFERS[0], pn, rev, None, cfg)
    if s.live:
        low = min(min(p for _q, p in o.breaks) for o in s.live)
        return f"{low:,.4g}", f"{low}"
    if s.expired:
        return ('<span class="miss" title="every quote for this has expired">old'
                "</span>", "-1")
    return ('<span class="miss" title="sold, but not at this revision">V?</span>',
            "-2")


def _who(pn: str, rev) -> tuple:
    """
    (cell, sort key) for the index's `from` column: who the `buy` price is from.

    A price with no name beside it is half an answer -- "24.53" and "24.53,
    OSHCUT, and two other people also sell it" are different situations, and
    the second one is the one where you have a decision. The cheapest live
    vendor is named because that is the figure in the column next door; the
    rest are counted rather than listed, since a list view has room for a name
    and not for five.
    """
    from . import quotes as quotesmod

    live = quotesmod.supplying(_OFFERS[0], pn, rev, None, _CONFIGS[0].get(pn))
    if not live:
        return "", ""
    best = min(live, key=lambda o: min(p for _q, p in o.breaks))
    others = len({o.vendor for o in live}) - 1
    more = (f' <span class="flag" title="other vendors with a live quote">'
            f"+{others}</span>" if others > 0 else "")
    return (f'<span title="{_esc(best.sku or best.vendor)}">'
            f"{_esc(best.vendor)}</span>{more}", best.vendor)


def _quote_count(pn: str, rev) -> tuple:
    """
    (cell, sort key) for the index's `quotes` column: how many, and how many
    of them are a price.

    `3/5` reads as "five quotes on file, three of them apply today" -- and the
    gap between those two numbers is the interesting part of this whole
    directory. A part with five quotes and none live is invisible in a `buy`
    column, because a blank there looks exactly like a part nobody ever
    quoted; here it says 0/5 and links to the five.
    """
    from . import quotes as quotesmod

    cfg = _CONFIGS[0].get(pn)
    all_of = quotesmod.offers_for(_OFFERS[0], pn, cfg)
    if not all_of:
        return "", "0"
    live = len(quotesmod.supplying(_OFFERS[0], pn, rev, None, cfg))
    cls = "" if live else ' class="miss"'
    return (f'<a{cls} href="{_esc(pn)}.html#quotes" '
            f'title="quotes on file, and how many are a price today">'
            f"{live}/{len(all_of)}</a>", f"{len(all_of)}")


def _soonest(pn: str, rev) -> tuple:
    """
    (cell, sort key) for the index's `lead` column: the shortest live lead.

    The shortest, where `buy` shows the cheapest, and they are frequently
    different vendors -- which is the point of having both in one row. A blank
    means no live quote says, and it sorts last rather than as zero: a part
    nobody has scheduled must not appear to be the quickest thing in the list.

    The cell is the vendor's own phrase and the sort key is the days read out
    of it, so a column of "in stock", "2 weeks" and "60-90 days" still sorts
    into the order those things actually arrive in.
    """
    from . import quotes as quotesmod

    quick = quotesmod.soonest(
        quotesmod.supplying(_OFFERS[0], pn, rev, None, _CONFIGS[0].get(pn)))
    if quick is None:
        return "", "999999"
    return quick.lead, f"{quick.lead_days}"


def render_vault_index(hist, vault, page, thumbs) -> str:
    rows = []
    for pn in sorted(hist):
        revs = hist[pn]
        latest = revs[0]
        t = thumbs.get(latest["_stem"])
        mini = f'<img class="mini" src="{_rel(t, page)}" alt="" loading="lazy">' if t else ""
        w = str(latest.get("weight") or "")
        wnum = re.match(r"[\d.]+", w)
        # What it costs to buy one, at the best break, from whoever supplies
        # THIS revision. A column rather than a page you have to open: the
        # question "which of these do we buy, and is anything unpriced" is
        # asked of the whole list at once, and sorting on it answers it.
        buy = _cheapest(pn, latest["_rev"])
        # Beside the price, because the two are chosen together and the
        # cheapest vendor is often the slow one. Sortable, so "what is going to
        # hold this build up" is a click rather than a reading of every page.
        lead = _soonest(pn, latest["_rev"])
        # Who it is from and how many quotes there are, beside the price. The
        # index is where you ask "which of these do we buy" of the whole list
        # at once, and a bare number answers that only for the parts where
        # there is nothing to decide.
        who = _who(pn, latest["_rev"])
        nq = _quote_count(pn, latest["_rev"])
        rows.append(
            f'<tr><td>{mini}</td>'
            f'<td class="pn"><a href="{_esc(pn)}.html">{_esc(pn)}</a></td>'
            f'<td>{_esc(_desc_of(pn, _hist_desc(hist)))}</td>'
            f'<td>{_esc(latest.get("material"))}</td>'
            f'<td class="num" data-sort="{wnum.group(0) if wnum else ""}">{_esc(w)}</td>'
            f'<td class="num" data-sort="{buy[1]}">{buy[0]}</td>'
            f'<td data-sort="{_esc(who[1])}">{who[0]}</td>'
            f'<td data-sort="{lead[1]}">{_esc(lead[0])}</td>'
            f'<td class="num" data-sort="{nq[1]}">{nq[0]}</td>'
            f'<td class="num">{_esc(latest["_rev"])}</td>'
            f'<td class="num">{len(revs)}</td>'
            + _file_cells(latest, vault / latest["_patch"], page, prefix=latest["_stem"])
            + '</tr>'
        )
    total_revs = sum(len(v) for v in hist.values())
    multi = sum(1 for v in hist.values() if len(v) > 1)
    npatch = len(vaultmod.patch_dirs(vault))
    body = f"""<h1>vault</h1>
<p class="sub">{_esc(str(vault))} &middot; page generated
{_esc(datetime.now(timezone.utc).isoformat(timespec="seconds"))}</p>
<ul class="stats">
  <li><b>{len(hist)}</b><span>part numbers</span></li>
  <li><b>{total_revs}</b><span>frozen revisions</span></li>
  <li><b>{multi}</b><span>with history</span></li>
  <li><b>{npatch}</b><span>patches</span></li>
</ul>
<p><a href="patches.html">browse by patch &rarr;</a></p>
<h2>Parts</h2>
<div class="wrap"><table class="grid-t">
<thead><tr><th></th><th>part</th><th>description</th><th>material</th><th>weight</th>
<th title="best unit price on file for the latest revision">buy</th>
<th title="the vendor that price is from, and how many others quote it">from</th>
<th title="shortest lead time on a live quote for the latest revision">lead</th>
<th title="quotes that are a price today / quotes on file">quotes</th>
<th>latest</th><th>revs</th><th>SLDPRT<br>SLDASM</th><th>SLDDRW</th><th>STEP</th><th>PDF</th><th>DXF</th><th>PNG</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>"""
    return _page("vault", body, SORT_JS)


# -- entry point -----------------------------------------------------------

def load_inputs(quiet: bool = False) -> None:
    """
    Read everything baked into a page that is not the records themselves.

    Once per run, not once per page, and reported once -- 212 pages each
    re-reading `quotes/` and each printing the same parse error is not a
    report, it is noise.

    **Lifted out of `run` so the server can call it too.** The live view and
    the written files have to be the same pages built from the same inputs; two
    copies of this setup is how one of them quietly starts reading something
    the other does not. See `server._live`.
    """
    from . import config as configmod, quotes as quotesmod
    from . import api as _api, ops as opsmod

    def say(msg):
        if not quiet:
            print(msg)

    for prob in configmod.load(force=True).get("_problems") or []:
        say(f"  config: {prob}")
    _OFFERS[0], _LOTS[0], vproblems = quotesmod.load()
    _CONFIGS[0] = _api.part_configs()
    _TIMES[0], tproblems = opsmod.load()
    for prob in vproblems:
        say(f"  quotes: {prob}")
    for prob in tproblems:
        say(f"  ops: {prob}")
    if _OFFERS[0]:
        say(f"  vendor prices for {len(_OFFERS[0])} part number(s)")
    if _LOTS[0]:
        say(f"  {len(_LOTS[0])} set(s) priced as a set")
    if _TIMES[0]:
        say(f"  shop times for {len({p for p, _r in _TIMES[0]})} part number(s)")


def prepare_vault(d: Path, outdir: Path, thumb: int = 400,
                  quiet: bool = False, rethumb: bool = False) -> tuple:
    """
    `(hist, thumbs, order)` for a vault, with every page input loaded.

    The expensive half of writing a site and the whole of what a single page
    needs. `run` calls it to write all of them and the server calls it to
    render one, which is what keeps the two the same pages.
    """
    load_inputs(quiet)
    hist = load_vault(d)
    if not hist:
        return {}, {}, []
    srcs = {r["_stem"]: d / r["_patch"] / f'{r["_stem"]}.png'
            for v in hist.values() for r in v}
    outdir.mkdir(parents=True, exist_ok=True)
    thumbs = thumbnails(srcs, outdir, thumb, force=rethumb)
    return hist, thumbs, sorted(hist)


def run(directory: str, out: str | None = None, thumb: int = 400,
        open_browser: bool = False, rethumb: bool = False) -> int:
    root = paths.repo_root()
    d = Path(directory)
    if not d.is_absolute():
        d = root / d
    if not d.is_dir():
        print(f"no such directory: {d}")
        return 2

    vault_mode = is_vault(d)
    if vault_mode:
        # Never write into the vault: it is write-once, and a generated page is
        # not a revision.
        outdir = Path(out) if out else paths.build_dir() / "vault-site"
        if not outdir.is_absolute():
            outdir = root / outdir
        if outdir.resolve() == d.resolve():
            print("refusing to write the page into the vault; pass -o <dir>")
            return 2
    else:
        outdir = Path(out) if out else d
        if not outdir.is_absolute():
            outdir = root / outdir
    outdir.mkdir(parents=True, exist_ok=True)

    if vault_mode:
        # **A written site is always a FULL run.** Every page is rendered and
        # rewritten from the inputs as they are right now, and the server's
        # in-memory cache is dropped first so nothing it is holding can reach a
        # file somebody is about to publish or mail. See `_drop_live`.
        _drop_live()
        hist, thumbs, order = prepare_vault(d, outdir, thumb, rethumb=rethumb)
        if not hist:
            print(f"no revisions in {d}")
            return 2
        print(f"{d.name}: {len(hist)} part numbers, {sum(len(v) for v in hist.values())} revisions")
        print(f"  {len(thumbs)} thumbnails")
        index = outdir / "index.html"
        index.write_text(render_vault_index(hist, d, index, thumbs),
                         encoding="utf-8", newline="\n")
        pp = outdir / "patches.html"
        pp.write_text(render_patches(d, pp), encoding="utf-8", newline="\n")
        print(f"  {len(vaultmod.patch_dirs(d))} patches")
        for i, pn in enumerate(order):
            p = outdir / f"{pn}.html"
            p.write_text(
                render_vault_part(
                    pn, hist[pn], d, p, thumbs, hist,
                    prev=order[i - 1] if i else None,
                    next_=order[i + 1] if i + 1 < len(order) else None,
                ),
                encoding="utf-8", newline="\n")
        print(f"  {len(hist)} detail pages")
    else:
        # The vault branch loads these inside `prepare_vault`, which is what
        # the server calls too; a staging directory has no such second caller
        # and loads them here.
        load_inputs()
        recs, export = load_release(d)
        if not recs:
            print(f"nothing staged in {d}")
            return 2
        print(f"{d.name}: {len(recs)} part numbers")
        srcs = {pn: _pick(r, d, "png") for pn, r in recs.items()}
        thumbs = thumbnails({k: v for k, v in srcs.items() if v}, outdir, thumb)
        print(f"  {len(thumbs)} thumbnails")
        index = outdir / "index.html"
        index.write_text(render_release_index(d, recs, export, thumbs, index),
                         encoding="utf-8", newline="\n")
        pages = outdir / PAGES
        pages.mkdir(parents=True, exist_ok=True)
        # Same order the index table lists them in, so J and L step through
        # what you just scrolled past rather than some other sequence.
        order = sorted(recs)
        for i, pn in enumerate(order):
            p = pages / f"{pn}.html"
            p.write_text(
                render_release_part(
                    recs[pn], recs, d, p, thumbs.get(pn), d,
                    prev=order[i - 1] if i else None,
                    next_=order[i + 1] if i + 1 < len(order) else None,
                ),
                encoding="utf-8", newline="\n")
        print(f"  {len(recs)} detail pages")

    print(f"\nwrote {index}")
    if open_browser:
        import webbrowser

        webbrowser.open(index.as_uri())
    return 0
