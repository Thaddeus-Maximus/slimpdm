"""
`slimpdm server` -- the same operations, driven from a browser.

    slimpdm server            http://127.0.0.1:8713

Navigate the vault, the builds, and the CAD directories; edit a build spec and
run it; review what a merge would do and run it; request a fetch.

**The CLI is not going anywhere.** Both front ends call `api`, which is the
only place an operation is orchestrated. Nothing here reimplements a command,
and nothing here shells out to one.

Three constraints shape it:

  - **127.0.0.1 only.** Every action writes to the tree and one of them writes
    to the vault. Nothing else on the network can reach it, which is why there
    is no login. `--host` exists but says what it is doing.
  - **One worker.** There is one SolidWorks and two compiles would fight over
    it; documents left open by one run resolve references for the other, which
    is the wrong-geometry hazard the whole system exists to prevent (design doc
    5.1). Everything goes through `jobs.RUNNER`.
  - **Every action is confirmed, server-side.** A POST without a matching
    `confirm` is refused whatever the page did, so a stray fetch or a
    mis-scripted request cannot freeze a revision.

Static pages come from `site`, generated on demand and served from disk -- the
browser view and the `slimpdm site` output are the same thing, so there is one
renderer to keep right.
"""

from __future__ import annotations

import html
import json
import mimetypes
import re
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import (api, breakdown as breakdownmod, jobs, partnum, paths,
               site as _site, spec as specmod, store, titleblock)

DEFAULT_PORT = 8713
_LOCK = threading.Lock()

# A spec name becomes both a filename and a release directory under build/, so
# it is whitelisted rather than sanitized -- no separators, no `..`, no drive
# letters, nothing a path join could reinterpret.
SPEC_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# The same rule for a quote file. It is a bare name inside `quotes/` and never
# a path: the editor addresses files by name, and a name that could contain a
# separator would let a URL edit anything in the tree.
QUOTE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")

# What a new spec starts as. The `sources:` key is already there because it is
# the only required one, and an empty textarea makes you go and look up what a
# build spec is shaped like.
NEW_SPEC_YAML = """sources:
  - <put your sources here>
"""

# What a new quote starts as. Every key the shape supports is here, filled in,
# because a quote is typed off an email once and then read for years -- and the
# fields nobody knew existed are the ones that turn out to matter (when it
# expires, which revisions it covers, how long it takes). Deleting a line you
# do not need is easier than discovering a line you did.
NEW_QUOTE_YAML = """# Every file here is a LIST of quotes. One per vendor is a habit, not a rule.
- vendor: VENDOR
  kind: manual          # standard (list price) | custom (to our drawing) | manual
  issued: {today}
  valid_through:        # blank never expires -- right for a catalog price
  reference:            # the vendor's own quote number
  currency: USD
  leadtime:             # the vendor's words: 6 weeks | 60-90 days | in stock
  parts:
    PART-NUMBER:
      rev: 5            # REQUIRED -- the revision this line prices (or [4, 5])
      sku:
      moq: 1
      leadtime:         # only if this part differs from the quote's
      notes:            # what the number does not say
      breaks:
        - {{qty: 1, price: 0.00}}
    # Raw stock priced by the length. `unit:` REPLACES `rev:` -- the metal is
    # not our drawing -- and every part cut from it (STOCK-NUMBER-18FT,
    # STOCK-NUMBER-30IN) gets a price from this one line. breaks and moq are
    # then per unit of length. Delete this if nothing here is cut to length.
    # STOCK-NUMBER:
    #   unit: ft
    #   moq: 100        # 100 FEET, not 100 pieces
    #   breaks:
    #     - {{qty: 1, price: 0.00}}

  # A LOT: several parts priced as one set, `breaks` counted in SETS. Delete
  # this unless a vendor quoted a kit -- and keep it whole if they did: a set
  # price does not divide into per-part numbers, which is the reason it lives
  # here rather than being spread across `parts:` above.
  # lots:
  #   - name: NAME OF THE SET
  #     moq: 1            # in SETS
  #     leadtime:         # only if the set differs from the quote's
  #     contents:
  #       PART-NUMBER:   {{rev: 5, qty: 2}}
  #       OTHER-NUMBER:  {{rev: [4, 5], qty: 3}}
  #     breaks:
  #       - {{qty: 1, price: 0.00}}

# The next quote is the next item. Delete this if there is only the one.
# - vendor: VENDOR
#   kind: custom
#   issued: {today}
#   currency: USD
#   parts:
#     PART-NUMBER:
#       rev: 5
#       breaks:
#         - {{qty: 1, price: 0.00}}
"""


# -- helpers ---------------------------------------------------------------

def _esc(v) -> str:
    return html.escape("" if v is None else str(v))


def _inside(root: Path, target: Path) -> bool:
    """Path-traversal guard: `target` must actually live under `root`."""
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _site_dir(kind: str, name: str):
    """(source directory, directory the pages live in) for a browsable thing."""
    root = paths.repo_root()
    if kind == "vault":
        return paths.vault_dir(), paths.build_dir() / "vault-site"
    d = (paths.build_dir() / name)
    if not _inside(paths.build_dir(), d) or not d.is_dir():
        return None, None
    return d, d


MERGE_SLOT = '<div id="merge-run"></div>'

# ctrl-O opens the model, ctrl-shift-O the drawing, on any part page the server
# is serving. Injected with the bar it belongs to (see `_open_bar`), so a page
# opened from disk carries neither the buttons nor the keys.
#
# The filenames stay in the DOM and are read back with `dataset`: they are
# already escaped once for the attribute, and putting them through a JS string
# literal as well is the kind of double-escaping that breaks on exactly one
# part in a hundred and seventy.
OPEN_JS = r"""
(function(){
  var dlg = document.getElementById('openpick'), pending = '';
  function say(t){ var s = document.getElementById('open-said'); if(s) s.textContent = t; }
  // Not `open`: that is window.open, and a later edit calling it by habit
  // would silently get this instead.
  function request(name, choose){
    pending = name;
    say('opening ' + name + '…');
    fetch('/api/open', {method:'POST', headers:{'Content-Type':'application/json'},
                        body: JSON.stringify({name: name, choose: choose || '',
                                              confirm: 'yes'})})
      .then(function(r){ return r.json().then(function(j){ return {ok:r.ok, j:j}; }); })
      .then(function(x){
        // A list of candidates is an ANSWER, not a failure -- ask, do not
        // report. Checked before r.ok, because 300 is not ok.
        if(x.j && x.j.choose && x.j.choose.length){ ask(name, x.j.choose); return; }
        say(x.ok ? ('opening ' + x.j.opened + ' — SolidWorks may take a minute')
                 : (x.j.error || 'could not open it'));
      })
      .catch(function(e){ say(String(e)); });
  }
  function ask(name, rows){
    if(!dlg || !dlg.showModal){    // no <dialog>: the message still says it all
      say(rows.length + ' files are called ' + name + ': '
          + rows.map(function(r){ return r.path; }).join(', '));
      return;
    }
    var f = document.createElement('form');
    f.method = 'dialog';
    var h = document.createElement('p');
    h.textContent = rows.length + ' files are called ' + name + '. Which one?';
    f.appendChild(h);
    rows.forEach(function(r, i){
      var b = document.createElement('button');
      b.type = 'submit';
      b.value = r.path;            // what comes back as returnValue
      b.textContent = (i + 1) + ' · ' + r.path + ' · ' + r.when + ' · ' + r.size
                      + (r.newest ? ' · newest' : '');
      if(r.newest) b.autofocus = true;   // so Enter takes the one last edited
      f.appendChild(b);
    });
    var n = document.createElement('p');
    n.className = 'note';
    n.textContent = 'A part number names a file, not which generation of it. '
                  + 'Press its number, or escape to open nothing.';
    f.appendChild(n);
    dlg.innerHTML = '';
    dlg.appendChild(f);
    dlg.returnValue = '';
    dlg.showModal();
  }
  if(dlg){
    // Bound once, to the element rather than to its contents, which are
    // rebuilt on every ask.
    dlg.addEventListener('close', function(){
      if(dlg.returnValue) request(pending, dlg.returnValue);
      else say('nothing opened');
    });
    dlg.addEventListener('keydown', function(e){
      if(e.key < '1' || e.key > '9') return;
      var b = dlg.querySelectorAll('button')[Number(e.key) - 1];
      if(b){ e.preventDefault(); b.click(); }
    });
  }
  function fire(role){
    var a = document.querySelector('#openbar [data-open][data-role="' + role + '"]');
    if(!a){ say('this part has no ' + role + ' to open'); return; }
    request(a.dataset.name, '');
  }
  document.querySelectorAll('#openbar [data-open]').forEach(function(a){
    a.addEventListener('click', function(e){ e.preventDefault(); fire(a.dataset.role); });
  });
  addEventListener('keydown', function(e){
    if(!(e.ctrlKey || e.metaKey) || e.altKey) return;
    if((e.key || '').toLowerCase() !== 'o') return;
    var t = e.target;
    if(t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)) return;
    if(dlg && dlg.open) return;   // it is already asking you which one
    e.preventDefault();          // ctrl-O is the browser's own Open File
    fire(e.shiftKey ? 'drawing' : 'source');
  }, true);
})();
"""


def _candidates(found: list) -> list:
    """
    What the picker shows: each file, when it was last written, how big it is,
    and which one is the most recent.

    The order is by PATH and stays that way, so the number beside a choice
    means the same file every time you are asked. What moves is which row is
    marked newest -- and that row takes the focus, so Enter opens the one most
    recently edited without the numbering having to shuffle to say so.
    Ordering by time would have made "2" a different file depending on what
    you last saved, which is the worst possible property for a list you pick
    from by touch.

    A date and a size because that is what tells two generations apart. The
    paths differ by one directory name, and `cad-v5` against `cad` says which
    is which only if you already knew.
    """
    from datetime import datetime

    rows = []
    for p in found:
        try:
            st = p.stat()
            when = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
            size = f"{st.st_size / 1e6:.1f} MB" if st.st_size >= 1e5 else f"{st.st_size} B"
            stamp = st.st_mtime
        except OSError:
            when, size, stamp = "?", "?", 0.0
        rows.append({"path": api.rel(p), "when": when, "size": size, "_t": stamp})
    newest = max((r["_t"] for r in rows), default=0.0)
    for r in rows:
        r["newest"] = r.pop("_t") == newest and newest > 0
    return rows


def _open_bar(source: str, drawing: str) -> str:
    """
    The "open the working copy" strip, and the keys that do the same.

    Both halves are the server's to add: the page names the files, this decides
    what can be done about them. `source` and `drawing` arrive already escaped
    -- they are read back out of the generated page -- so they go into the
    attributes and the labels as they are.

    A part with no drawing gets the fact said rather than a button that fails:
    most purchased parts have no SLDDRW at all, and a dead control on two
    thirds of the pages teaches you to stop pressing it.
    """
    def act(role, name, keys, what):
        if not name:
            return f'<span class="note">no {what}</span>'
        return (f'<a class="runmerge" href="#" data-open data-role="{role}" '
                f'data-name="{name}">{what} {name}</a> {keys}')

    return (
        '<div class="bar" id="openbar">'
        + act("source", source, "<kbd>ctrl</kbd>+<kbd>O</kbd>", "open")
        + act("drawing", drawing,
              "<kbd>ctrl</kbd>+<kbd>shift</kbd>+<kbd>O</kbd>", "drawing")
        + '<span class="note">the editable file in the working set, wherever it '
          "lives &mdash; not the copy beside this page, which is staged or "
          "frozen and is not what you edit</span>"
        '<div id="open-said" class="note"></div></div>'
        # Empty until something is ambiguous. A <dialog> rather than a div,
        # for escape-to-cancel and a focus trap that a hand-rolled panel gets
        # wrong -- and `method="dialog"` means each choice reports itself as
        # the return value with no click plumbing at all.
        '<dialog id="openpick" class="pick-open"></dialog>'
        f"<script>{OPEN_JS}</script>"
    )

# The header, defined once and used by BOTH the server's own pages and the
# generated ones it serves. Two headers that drift is how "which page am I on"
# becomes a question -- and the generated pages arrive with their own
# stylesheet, so the bar carries its own styling rather than depending on one.
def nav(crumbs, jobs_here: bool = False) -> str:
    """
    The header: a breadcrumb trail on the left, jobs on the right.

    `crumbs` is [(href or None, label)] from the root down to where you are.
    The last one is the current place and is not a link -- a breadcrumb that
    links to the page you are on is just a lie about where you can go.

    Defined once and used by both the server's own pages and the generated ones
    it serves, so there is one answer to what a page looks like.
    """
    trail = []
    for href, label in crumbs:
        trail.append(
            f'<a href="{href}">{_esc(label)}</a>' if href
            else f'<span class="here">{_esc(label)}</span>'
        )
    left = '<span class="sep">/</span>'.join(trail)
    busy = jobs.RUNNER.busy()
    n = jobs.RUNNER.waiting()
    tag = "jobs"
    if busy:
        tag = f"running{f' +{n}' if n else ''}"
    right = (f'<span class="here">{tag}</span>' if jobs_here
             else f'<a class="{"busy" if busy else ""}" href="/jobs">{tag}</a>')
    return f'<div id="pdmnav"><div class="crumbs">{left}</div><div>{right}</div></div>'


# **Every file whose content is baked into a generated page, in one list.**
#
# This used to be five hand-written loops inside `_stale`, and the sixth input
# -- `ops/`, once shop time started appearing on the pages -- was simply never
# added to it. Editing a bench time then did nothing you could see, which is
# precisely the failure the old docstring warned about two lines above the
# place it was happening.
#
# So the list is data, and everything that needs to know what a page was built
# from reads THIS: the staleness check, and the live renderer's cache key. A
# new input is one entry here rather than an edit to each of them, and there is
# one answer to "what makes a page out of date" rather than one per caller.
#
# Records only -- not artifacts. A STEP is regenerated on every compile with
# different bytes (DECISIONS.md 14.6), so watching those would rebuild the
# pages every time regardless of whether anything changed.
def _renderers(_src):
    """The code that writes the pages. A change here invalidates every one."""
    return [Path(__file__).with_name(n) for n in ("site.py", "breakdown.py")]


def _config_files(_src):
    """The project's colors and labels are baked into each generated file."""
    from . import config as configmod

    return list(configmod.present())


def _quote_files(_src):
    from . import quotes as quotesmod

    return list(quotesmod.quote_files())


def _ops_files(_src):
    from . import ops as opsmod

    return list(opsmod.ops_files())


def _record_files(src):
    return list(src.rglob("*.yaml"))


PAGE_INPUTS = (
    ("the renderers", _renderers),
    ("the project config", _config_files),
    ("vendor quotes", _quote_files),
    ("shop operations", _ops_files),
    ("the records", _record_files),
)


def page_inputs(src: Path):
    """Every file a generated page is built from. See `PAGE_INPUTS`."""
    for _label, source in PAGE_INPUTS:
        try:
            for f in source(src):
                yield f
        except Exception:
            # A source that cannot be listed is not a reason to serve nothing.
            continue


def inputs_key(src: Path) -> tuple:
    """
    A value that changes whenever any page input does.

    `(how many, newest mtime)` rather than a hash of the bytes: it is one stat
    per file, it catches an edit, an addition and a deletion, and the cost is
    paid on a request that was already going to walk these files to answer the
    same question a different way.
    """
    n, newest = 0, 0.0
    for f in page_inputs(src):
        try:
            m = f.stat().st_mtime
        except OSError:
            continue
        n += 1
        if m > newest:
            newest = m
    return (n, newest)


def _stale(src: Path, out: Path) -> bool:
    """
    Do the pages on disk need regenerating?

    True when `index.html` is missing, or older than any of `PAGE_INPUTS`.
    Whatever is not in that list is a thing you can edit and watch the browser
    ignore -- which is why the list is one place and not five.
    """
    index = out / "index.html"
    if not index.exists():
        return True
    try:
        page = index.stat().st_mtime
    except OSError:
        return True
    for f in page_inputs(src):
        try:
            if f.stat().st_mtime > page:
                return True
        except OSError:
            continue
    return False


# -- the live vault view -------------------------------------------------
#
# **A browsed page is RENDERED, not served.** Regenerating the whole site to
# answer one request meant a 1.8 s rebuild of 212 pages to look at one of them,
# and it only happened when `_stale` noticed -- so the alternative to the delay
# was a stale page. Neither is necessary: the expensive half is reading the
# vault (0.80 s of that 1.8 s) and it is the half that can be kept, while
# rendering one part off the result is 16 ms.
#
# So the history and the thumbnails are cached against `inputs_key`, and every
# HTML surface of the vault is drawn fresh on demand. Editing a bench time and
# reloading shows the new number, with no rebuild and nothing to press.
#
# The cache holds only what was READ FROM DISK, never a rendered page, which is
# what makes it safe to keep: the moment any input moves the key changes and it
# is thrown away wholesale. `site` and `publish` drop it outright -- see
# `site._DROP_CACHES` -- so nothing in memory can reach a file somebody mails.
class _Live:
    key = None
    src = None
    out = None
    hist: dict = {}
    thumbs: dict = {}
    order: list = []


def _drop_live_cache():
    _Live.key = _Live.src = _Live.out = None
    _Live.hist, _Live.thumbs, _Live.order = {}, {}, []


# Registered once, at import: `site.run` calls every dropper before it writes
# anything, so a written site can never contain something this was holding.
def _register_dropper():
    from . import site as sitemod

    if _drop_live_cache not in sitemod._DROP_CACHES:
        sitemod._DROP_CACHES.append(_drop_live_cache)


def _live(src: Path, out: Path):
    """The vault history and thumbnails, re-read only when an input moved."""
    from . import site as sitemod

    _register_dropper()
    key = (str(src), str(out)) + inputs_key(src)
    if _Live.key != key:
        hist, thumbs, order = sitemod.prepare_vault(src, out, quiet=True)
        _Live.hist, _Live.thumbs, _Live.order = hist, thumbs, order
        _Live.src, _Live.out, _Live.key = src, out, key
    return _Live


def _live_page(src: Path, out: Path, tail: str):
    """
    One vault page, rendered now, or None if this is not one we draw.

    None rather than an error for anything else -- a thumbnail, a stylesheet,
    an artifact -- which falls through to being served off disk, where it
    belongs.
    """
    from . import site as sitemod

    name = tail or "index.html"
    if not name.endswith(".html") or "/" in name.strip("/"):
        return None
    L = _live(src, out)
    if not L.hist:
        return None
    page = out / name
    stem = name[:-len(".html")]
    if name == "index.html":
        return sitemod.render_vault_index(L.hist, src, page, L.thumbs)
    if name == "patches.html":
        return sitemod.render_patches(src, page)
    if stem in L.hist:
        i = L.order.index(stem)
        return sitemod.render_vault_part(
            stem, L.hist[stem], src, page, L.thumbs, L.hist,
            prev=L.order[i - 1] if i else None,
            next_=L.order[i + 1] if i + 1 < len(L.order) else None)
    return None


def _with_nav(data: bytes, name: str, target: Path, out: Path) -> bytes:
    """
    Add a navigation strip to a page as it is SERVED, not as it is written.

    The generated pages have to work two ways: opened from disk, and zipped and
    handed to a vendor. A link to `/` is meaningless in both of those, so it
    cannot be baked in -- but browsing without a way back up is its own kind of
    broken. Injecting here gives the server-driven view its backlinks and
    leaves the file on disk portable.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    if "<body>" not in text or 'id="pdmnav"' in text:
        return data
    # Depth below the served root, so "up" works from a detail page too.
    try:
        depth = len(target.relative_to(out).parts) - 1
    except ValueError:
        depth = 0
    up = "../" * depth
    label = "vault" if name == "vault" else name
    crumbs = [("/", paths.label())]
    leaf = target.stem
    if leaf == "index":
        crumbs.append((None, label))
    else:
        # Deeper than the index, so the section becomes a link and the page
        # itself is the end of the trail.
        crumbs.append((f"{up}index.html", label))
        crumbs.append((None, leaf))
    bar = nav(crumbs)
    text = text.replace("<body>", f"<body>{bar}", 1)

    # The only route to a merge is through the Merge view, where what would be
    # frozen is on the screen above it. It is not on the front page and not in
    # the nav: freezing into a write-once vault should cost a review, not a
    # click from a list. The page leaves a marker; only the server fills it,
    # so a copy opened from disk carries no dead action.
    if 'class="cost-slot"' in text:
        text = re.sub(
            r'<span class="cost-slot" data-pn="([^"]+)"></span>',
            lambda m: (f'<div class="bar"><a class="runmerge" href="/cost/{m.group(1)}">'
                       "cost this at any quantity&hellip;</a>"
                       '<span class="note">price breaks and minimums make the answer '
                       "for ten more than ten times the answer for one</span></div>"),
            text,
        )

    # Writing a price down is the other half of reading one, and this is the
    # page you are on when the vendor's email is still open. Unlike the cost
    # action it appears even when nothing prices the part, because that is
    # when it matters most.
    if 'class="quote-slot"' in text:
        text = re.sub(
            r'<span class="quote-slot" data-pn="([^"]+)"></span>',
            lambda m: (f'<div class="bar"><a class="btn" href="/quote/{m.group(1)}">'
                       "write down a quote for this&hellip;</a>"
                       '<span class="note">one file in quotes/ is a list of quotes &mdash; '
                       "a priced document from one vendor on one day</span></div>"),
            text,
        )

    # Every patch on the patches page gets a fetch action, same contract.
    if 'class="fetch-slot"' in text:
        text = re.sub(
            r'<span class="fetch-slot" data-patch="([^"]+)"></span>',
            lambda m: (
                f'<div class="bar"><a class="runmerge" href="/fetchpatch/{m.group(1)}">'
                "snapshot the tree here&hellip;</a>"
                '<span class="note">the working state as of this patch &mdash; it '
                "and all its priors, de-versioned so SolidWorks can open them, into "
                f"<code>tmp/{m.group(1)}</code></span></div>"
            ),
            text,
        )

    # Every part page offers to open the document it describes. Same contract
    # again: the page marks the spot and names the files, the server is what
    # can actually do something about them.
    if 'class="open-slot"' in text:
        text = re.sub(
            r'<span class="open-slot" data-source="([^"]*)" data-drawing="([^"]*)"></span>',
            lambda m: _open_bar(m.group(1), m.group(2)),
            text,
        )

    if name != "vault" and MERGE_SLOT in text:
        text = text.replace(
            MERGE_SLOT,
            f'<a class="runmerge" href="/merge/{_esc(name)}">'
            f"review and run this merge &rarr;</a>",
            1,
        )
    return text.encode("utf-8")


# ONE stylesheet. The shared look comes from `site`, which the generated pages
# already carry; this adds only what the server's own pages need on top, so a
# change to the palette or the header lands on every page at once.
CSS = _site.CSS + """
.row { display:flex; gap:.75rem; align-items:center; padding:.45rem .6rem;
  border-bottom:1px solid var(--line); }
.row:hover { background:var(--card); }
.row .name { font-family:ui-monospace,monospace; flex:1; }
.row .meta { color:var(--muted); font-size:.82rem; }
button, .btn { font:inherit; font-size:.85rem; padding:.3rem .8rem; cursor:pointer;
  text-decoration:none; background:var(--card); color:var(--fg);
  border:1px solid var(--line); border-radius:5px; }
button:hover, .btn:hover { border-color:var(--accent); color:var(--accent); }
button.go { border-color:var(--accent); color:var(--accent); font-weight:600; }
button.danger { border-color:var(--warn); color:var(--warn); }
h1.prompt { font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
  font-size:1.15rem; font-weight:500; letter-spacing:-.01em; word-break:break-all; }
h1.prompt .cwd { color:var(--muted); }
h1.prompt .sigil { color:var(--accent); font-weight:700; margin:0 .15rem; }
textarea { width:100%; min-height:260px; font-family:ui-monospace,monospace;
  font-size:.85rem; background:var(--card); color:var(--fg);
  border:1px solid var(--line); border-radius:6px; padding:.7rem; }
pre.log { background:var(--card); border:1px solid var(--line); border-radius:6px;
  padding:.8rem; font-size:.8rem; max-height:70vh; overflow:auto; white-space:pre-wrap; }
.state { font-size:.75rem; padding:.1rem .5rem; border-radius:3px; border:1px solid var(--line); }
.state.running { border-color:var(--accent); color:var(--accent); }
.state.failed { border-color:var(--warn); color:var(--warn); }
/* A footnote marker: the [1][2] beside a vendor with quotes in several files,
   and the quiet aside beside a price or a description that was derived rather
   than written down. Small and superscript, so a column of them reads as
   annotation rather than as more data. */
.ref { font-size:.72rem; vertical-align:super; color:var(--muted);
  text-decoration:none; margin-left:.15em; }
a.ref:hover { color:var(--accent); }
"""

CONFIRM_JS = """
// Every action is confirmed here AND refused server-side without a matching
// token, so a stray request cannot freeze a revision on its own.
async function act(url, body, what){
  if(!confirm(what)) return;
  body.confirm = 'yes';
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
                              body: JSON.stringify(body)});
  const j = await r.json().catch(() => ({}));
  if(!r.ok){ alert(j.error || ('failed: ' + r.status)); return; }
  if(j.job) location.href = '/jobs/' + j.job;
  else location.reload();
}

// Deleting is the one action nothing can undo, so it asks twice and the second
// question is the plain one. The first says WHAT goes and what survives -- a
// build is disposable output and the vault is not -- because "are you sure" on
// its own is a question nobody can answer. Both are still refused server-side
// without the token, like everything else.
async function wipe(url, body, what, then){
  if(!confirm(what)) return;
  if(!confirm('Are you absolutely sure? This is irreversible.')) return;
  body.confirm = 'yes';
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
                              body: JSON.stringify(body)});
  const j = await r.json().catch(() => ({}));
  if(!r.ok){ alert(j.error || ('failed: ' + r.status)); return; }
  location.href = then || '/';
}

// What each delete actually costs, spelled out. A build is disposable output
// and a spec is a short file you wrote, and in both cases the expensive thing
// -- the vault, the CAD -- is untouched. Saying so is what makes the second
// question answerable.
const NL2 = String.fromCharCode(10) + String.fromCharCode(10);
function delBuild(name){
  wipe('/api/delete-build', {name: name},
    'Delete the build "' + name + '"?' + NL2
    + 'Everything under build/' + name + ' goes: the staged records, the '
    + 'copied CAD, the rendered PDFs and the generated pages.' + NL2
    + 'The vault is NOT touched -- anything already merged stays merged -- and '
    + 'neither is the spec, so this build can be compiled again.');
}
function delSpec(path){
  wipe('/api/delete-spec', {path: path},
    'Delete the build spec "' + path + '"?' + NL2
    + 'The file goes. The CAD it names is NOT touched, and neither is anything '
    + 'it has already compiled into build/.');
}
"""


def _favicon() -> str:
    """The tab icon, re-read per request so a config edit shows immediately."""
    from . import config

    return config.favicon_link(config.load(force=True))


def _config_css() -> str:
    """
    The project's colors, re-read on every request.

    Unlike the generated pages, this one is cheap to re-read and the reason to
    is obvious: you edit slimpdm.config.json to see what a color looks like,
    and having to restart the server to find out defeats the exercise.
    """
    from . import config

    css = config.css(config.load(force=True))
    return ("\n" + css) if css else ""


def _page(title: str, body: str, script: str = "", refresh: int = 0,
          crumbs=None, jobs_here: bool = False) -> bytes:
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return (f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{meta}
<title>{_esc(title)}</title>{_favicon()}<style>{CSS}{_config_css()}</style></head><body>
{nav(crumbs or [(None, paths.label())], jobs_here)}
{body}
<script>{CONFIRM_JS}{script}</script></body></html>""").encode("utf-8")


# -- pages -----------------------------------------------------------------

def page_index() -> bytes:
    running = jobs.RUNNER.busy()
    waiting = jobs.RUNNER.waiting()
    banner = ""
    if running:
        banner = (f'<p class="running">running: <a href="/jobs/{running.id}">'
                  f"{_esc(running.label)}</a>"
                  + (f" &middot; {waiting} queued" if waiting else "") + "</p>")

    vault_row = (
        '<div class="row"><span class="name"><a href="/browse/vault/">vault</a></span>'
        f'<span class="meta">{len(__import__("slimpdm.vault", fromlist=["x"]).patch_dirs())} patches</span>'
        '<a class="btn" href="/regen/vault/">rebuild pages</a></div>'
        if api.vault_ready() else '<p class="note">no vault yet</p>'
    )

    # Counted from the files rather than parsed: the front page should say what
    # is there in the time it takes to list a directory, and the quotes page
    # is one click away for what any of it says.
    from . import quotes as quotesmod

    nfiles = len(quotesmod.quote_files())
    quotes_row = (
        '<div class="row"><span class="name"><a href="/quotes">quotes</a></span>'
        f'<span class="meta">{nfiles} file{"" if nfiles == 1 else "s"}</span>'
        '<a class="btn" href="/quotes">view &amp; edit</a></div>'
        if nfiles else
        '<p class="note">no quotes yet &mdash; each file in <code>quotes/</code> '
        'is a list of them. <a href="/quotes">start one</a></p>')

    builds = "".join(
        f'<div class="row"><span class="name"><a href="/browse/{_esc(b.name)}/">{_esc(b.name)}</a></span>'
        f'<span class="meta">{len(list(store.iter_indexes(b))) - 1} parts</span>'
        f'<a class="btn" href="/regen/{_esc(b.name)}/">rebuild pages</a>'
        f'<button class="danger" onclick="delBuild({_esc(json.dumps(b.name))})">delete</button>'
        "</div>"
        for b in api.builds()
    ) or '<p class="note">nothing compiled yet</p>'

    specs = "".join(
        f'<div class="row"><span class="name"><a href="/spec/{_esc(_relspec(p))}">'
        f"{_esc(_relspec(p))}</a></span>"
        f'<span class="meta">{len(_spec_sources(p))} sources</span>'
        f'<a class="btn" href="/spec/{_esc(_relspec(p))}">edit &amp; run</a>'
        f'<button class="danger" onclick="delSpec({_esc(json.dumps(_relspec(p)))})">'
        "delete</button></div>"
        for p in api.specs()
    ) or ('<p class="note">no build specs yet &mdash; a build spec is any YAML '
          'file with a <code>sources:</code> list, anywhere in the project</p>')

    # Every directory holding CAD, discovered -- a new generation should appear
    # the day it is created, without editing this file. An <option>'s LABEL is
    # its text content, not its value: written value-only they render as a
    # dropdown of blank rows, which is exactly how this shipped once.
    opts = "".join(
        f'<option value="{_esc(d)}">{_esc(d)} ({n} files)</option>'
        for d, n in _cad_dirs()
    )

    # The front page names itself the way you got here: the tree, then the
    # command. Both halves carry information -- WHICH project, and that this is
    # the server rather than a page someone generated and mailed you -- and a
    # browser tab shows enough of it to tell two open trees apart.
    # Reported, not ignored. A config file that silently does nothing is the
    # thing the whole validate-and-complain path exists to avoid, and this is
    # the page you are looking at when you edit it.
    from . import config as configmod

    cfgbad = "".join(
        f'<p class="warn">config: {_esc(x)}</p>'
        for x in (configmod.load(force=True).get("_problems") or [])
    )

    return _page(prompt(), crumbs=[(None, paths.label())],
                 body=f"""<h1 class="prompt"><span class="cwd">{_esc(paths.label())}</span>
<span class="sigil">&gt;</span> slimpdm server</h1>{cfgbad}{banner}
<h2>Vault</h2>{vault_row}
<h2>Quotes</h2>{quotes_row}
<h2>Builds</h2>{builds}
<h2>Build specs</h2>{specs}
<details id="newspec"><summary>new build spec</summary>
<div class="bar">
  <label>name <input id="ns-name" size="14" placeholder="V6TEST"></label>
  <label>in <select id="ns-dir">{opts}</select></label>
  <span class="note">saved as <code id="ns-path">cad/NAME.build.yaml</code>,
  compiles to <code id="ns-out">build/NAME</code></span>
</div>
<textarea id="ns-yaml" spellcheck="false">{_esc(NEW_SPEC_YAML)}</textarea>
<div class="bar">
  <button class="go" onclick="createSpec()">create &amp; open</button>
</div>
</details>""", script="""
const N = document.getElementById('ns-name'), D = document.getElementById('ns-dir');
function slug(){ return (N.value.trim() || 'NAME').replace(/[^A-Za-z0-9._-]/g,'-'); }
function echo(){
  document.getElementById('ns-path').textContent = D.value+'/'+slug()+'.build.yaml';
  document.getElementById('ns-out').textContent  = 'build/'+slug();
}
N.addEventListener('input', echo); D.addEventListener('change', echo); echo();

async function createSpec(){
  if(!N.value.trim()){ alert('the spec needs a name'); return; }
  const r = await fetch('/api/spec', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({name:N.value, dir:D.value,
                            text:document.getElementById('ns-yaml').value,
                            confirm:'yes'})});
  const j = await r.json().catch(()=>({}));
  if(!r.ok){ alert(j.error || 'could not create it'); return; }
  location.href = '/spec/' + j.path;
}
""")


def prompt() -> str:
    """`D:/SC/hardware > slimpdm server` -- what the front page calls itself."""
    return f"{paths.label()} > slimpdm server"


def _cad_dirs() -> list:
    """
    (relative path, file count) for every directory holding CAD, at any depth.

    Discovered rather than listed, so a new generation shows up the day it
    exists and no directory name is written down anywhere. It is also the
    whitelist `_new_spec` checks `dir` against -- one source for both, so the
    dropdown and the guard cannot disagree.

    The tool's own output is skipped: `build/` holds copies of every source
    file in the closure, and offering it as a place to put a build spec would
    be offering to build from a build.
    """
    root = paths.repo_root()
    out = []
    for q in sorted(root.rglob("*")):
        if not q.is_dir():
            continue
        rel = q.relative_to(root)
        if any(part in api.OUTPUT_DIRS or part.startswith(".") for part in rel.parts):
            continue
        n = sum(1 for f in q.iterdir()
                if f.is_file() and f.suffix.upper() in (".SLDASM", ".SLDPRT"))
        if n:
            out.append((rel.as_posix(), n))
    return out


def _patch_dest(name: str) -> Path:
    from . import fetch as fetchmod

    return fetchmod.patch_dest(name)


def _today_iso() -> str:
    """What an `<input type=date>` wants. titleblock normalizes it back."""
    from datetime import date

    return date.today().isoformat()


def _relspec(p: Path) -> str:
    return str(p.relative_to(paths.repo_root())).replace("\\", "/")


def _spec_sources(p: Path) -> list:
    try:
        return specmod.load(str(p)).sources
    except Exception:
        return []


def page_spec(rel: str) -> bytes:
    path = paths.repo_root() / rel
    if not _inside(paths.repo_root(), path) or not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    try:
        s = specmod.load(str(path))
        summary = (f'<p class="note">{_esc(s.name)} &rarr; '
                   f"<code>{_esc(str(Path(s.output).name))}</code> &middot; "
                   f"{len(s.sources)} sources, "
                   f"{sum(1 for q in s.sources if not q.exists())} missing</p>")
    except Exception as exc:
        summary = f'<p class="note" style="color:var(--warn)">{_esc(exc)}</p>'
    return _page(rel, f"""<h1>{_esc(rel)}</h1>{summary}
<textarea id="spec">{_esc(text)}</textarea>
<h2>Title block</h2>
<p class="note">Written into every drawing PDF this build renders. In memory
only &mdash; the SLDDRW on disk never changes.</p>
<div class="bar">
  <label>released by <input id="relby" size="6" maxlength="8" placeholder="initials"></label>
  <span class="note">required &mdash; goes into RELEASED BY, DRAFTED BY and DRAWN BY</span>
</div>
<div class="bar">
  <label>release date <input id="reldate" type="date" value="{_esc(_today_iso())}"></label>
  <span class="note">printed as DDMONYYYY. Defaults to today; set it back when
  re-rendering something released earlier</span>
</div>
<div class="bar">
  <label>watermark <input id="relmark" size="28" placeholder="(none)"></label>
  <span class="note">blank is what makes a PDF a release. Fill it for a build
  that is not one &mdash; PRELIMINARY, FOR QUOTE</span>
</div>
<div class="bar">
  <button onclick="save()">save</button>
  <button class="go" onclick="save(true)">save &amp; compile</button>
  <span class="note">compile runs SolidWorks and can take hours</span>
</div>
<div class="bar">
  <button class="danger" onclick="delSpec({_esc(json.dumps(rel))})">delete this spec</button>
  <span class="note">deletes this file and nothing else &mdash; the CAD it names
  and anything it has already compiled both stay where they are</span>
</div>""",
        crumbs=[("/", paths.label()), (None, Path(rel).parent.name), (None, Path(rel).name)],
        script="""
const RB = document.getElementById('relby');
RB.value = localStorage.getItem('slimpdm-released-by') || '';
RB.addEventListener('change', () => {
  RB.value = RB.value.trim().toUpperCase();
  localStorage.setItem('slimpdm-released-by', RB.value);
});
async function save(run){
  const body = {text: document.getElementById('spec').value, confirm:'yes'};
  const r = await fetch(location.pathname, {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  const j = await r.json().catch(()=>({}));
  if(!r.ok){ alert(j.error || 'save failed'); return; }
  if(!run){ alert('saved'); return; }
  const rb = RB.value.trim().toUpperCase();
  if(!rb){ alert('initials are required to run a release'); RB.focus(); return; }
  localStorage.setItem('slimpdm-released-by', rb);
  const date = document.getElementById('reldate').value;
  const mark = document.getElementById('relmark').value.trim();
  const NL = String.fromCharCode(10);
  act('/api/compile',
      {spec: location.pathname.replace('/spec/',''), released_by: rb,
       released_date: date, watermark: mark},
      'Compile this spec? It runs SolidWorks and can take hours.' + NL + NL
      + 'Released by ' + rb + ' on ' + date + '.' + NL
      + (mark ? 'Watermarked "' + mark + '".' : 'No watermark, so these are release PDFs.'));
}
""")


def _replacing(d: Path) -> list:
    """
    Part numbers in this build whose merge would replace bytes already frozen.

    Nothing refuses over these any more -- the patch layout keeps what they
    replace -- so this exists purely to say so before the button is pressed.
    Computed from the same `classify` the merge itself runs, not from a
    separate rule that could drift away from it.
    """
    from . import compare

    out = []
    try:
        for _p, rec in compare.load(d):
            if "_error" in rec:
                continue
            outcome, _ = compare.classify(d, rec)
            if outcome in compare.REPLACES_FROZEN:
                out.append(f"{rec.get('pn')}.V{rec.get('rev')}")
    except Exception:
        # A build too broken to classify is a build `merge` will refuse
        # anyway; do not fail the page over it.
        return []
    return sorted(out)


def page_cost(pn: str, qty: float) -> bytes:
    """
    What a build of `qty` costs. Interactive because quantity is the question:
    price breaks and minimums mean the answer for ten is not ten times the
    answer for one, and a static page can only ever show one quantity.
    """
    from . import quotes as quotesmod, rollup as rollupmod

    try:
        node, c, offers, lots, problems = api.price(pn, None, qty)
    except api.Refused as exc:
        return None
    cur = quotesmod.currency_of(offers, lots)
    lines, grand = c.lines, c.total
    priced = c.priced_lines

    def money(v):
        return "&mdash;" if v is None else (f"{v:,.2f} {cur}" if cur else f"{v:,.2f}")

    descs = _descs()
    rows = "".join(
        f'<tr><td class="pn">{_esc(ln.label)}</td>'
        + _desc_cell(ln.pn, descs)
        + f'<td class="num">{ln.qty:g}</td>'
        # `buy` in the vendor's own terms, then the two costs: this build's
        # share, and what the purchase order says. A line with no minimum has
        # the same number twice, so the second is left blank there rather than
        # repeated -- a column of duplicates teaches you to stop reading it.
        + f'<td class="num">{"" if ln.bought is None else format(ln.bought, "g")}</td>'
        + f'<td class="num">{"" if ln.each is None else format(ln.each, ".4f")}</td>'
        + f'<td class="num">{money(ln.total)}</td>'
        + '<td class="num">'
        + (f'<span class="warn-t" title="the minimum forces {format(ln.bought, "g")}'
           f' where this build uses {ln.qty:g}">{money(ln.outlay)}</span>'
           if ln.forced else "") + "</td>" 
        f'<td>{(_esc(ln.offer.lead) or "&mdash;") if ln.offer else ""}</td>'
        f"<td>{_esc(ln.offer.vendor) if ln.offer else ''}</td>"
        f"<td>{_esc(ln.offer.sku) if ln.offer else ''}</td>"
        + f'<td class="note">{_esc(ln.offer.quote.describe()) if ln.offer else ""} '
        + _stock_note(ln.offer)
        + (f' <span class="ref" title="a set covered {ln.from_lot:g} of the '
           f'{ln.qty:g} this build needs">{ln.from_lot:g} from '
           f"{_esc(ln.lot.label)}</span>" if ln.from_lot > 1e-9 else "")
        + "</td>"
        # An unpriced line is a job, and the job is getting a number into
        # `quotes/`. The link is on every row rather than only the gaps,
        # because a fresh quote for a part that already has one is the
        # ordinary case -- that is what a requote is.
        f'<td class="num"><a href="/quote/{urllib.parse.quote(ln.pn)}">quote</a></td>'
        "</tr>"
        for ln in lines
    )
    probs = "".join(f'<p class="warn">quotes: {_esc(x)}</p>' for x in problems)

    # One banner per KIND of gap, never merged. Each is a different job: ask
    # for a quote, check whether the revision change mattered, or go back to
    # the same vendor for a fresh number.
    def banner(items, headline, why):
        if not items:
            return ""
        return (f'<p class="warn"><b>{len(items)} {headline}</b> {why}</p>'
                f'<p class="note">{_esc(", ".join(items[:30]))}'
                + (f" +{len(items) - 30} more" if len(items) > 30 else "") + "</p>")

    gap = (
        banner(c.unpriced, f"of {len(lines)} parts have no quote at all.",
               "The total below is what the quoted ones cost and nothing more "
               "&mdash; it is a lower bound, not an estimate.")
        + banner(c.wrong_rev, "part(s) are sold, but not at the revision this "
                              "build pins.",
                 "A quote names the revisions it supplies; these are not among "
                 "them, so it does not apply and they are not in the total.")
        + banner(c.expired, "part(s) have a quote that has run out.",
                 "It expired on or before this date, so it is not a price. The "
                 "vendor is on file &mdash; ask again.")
        + banner(c.not_yet, "part(s) were not quoted yet on this date.",
                 "The quote on file was issued later. It is not that the price "
                 "ran out &mdash; it did not exist.")
        # Only once something DOES state a lead. A project that has never
        # recorded one gets the quiet note below instead: a warning on every
        # page about a field nobody uses is a warning nobody reads, and the
        # mixed case is the one that actually misleads -- a schedule drawn
        # from the parts that happened to mention a number.
        + banner(list(c.unknown_lead) if c.lead_days is not None else [],
                 "priced part(s) have no lead time on their quote.",
                 "They are in the total but not in the schedule below, which "
                 "makes it a lower bound &mdash; an unasked lead time is the "
                 "most likely thing to be the real pacing item.")
    )

    # Time beside money, on the page where the quantity changes: a minimum
    # order that pushes you to the next price break can also push you onto a
    # different vendor with a different lead.
    if c.lead_days is None:
        sched = ('<p class="note">No quote in this build states a lead time.</p>')
    else:
        paced = ", ".join(c.paced_by[:6]) + (
            f" +{len(c.paced_by) - 6} more" if len(c.paced_by) > 6 else "")
        sched = (f'<p class="note">Longest lead is set by <b>{_esc(paced)}</b> '
                 f"&mdash; ordered today, the last of it lands "
                 f"{_esc(c.ready_by())}. The build takes the longest lead, not "
                 "the average.</p>")
    # The sets, above the parts table: a set is a purchase and the parts in it
    # are not, so a table of lines that omitted the money spent on kits would
    # not add up to the total beside it.
    kits = ""
    if c.lots:
        krows = "".join(
            f'<tr><td class="pn">{_esc(ll.label)}</td>'
            f'<td class="num">{ll.count:g}</td>'
            f'<td class="num">{"" if not ll.forced else format(ll.bought, "g")}</td>'
            f'<td class="num">{format(ll.each, ".4f")}</td>'
            f'<td class="num">{money(ll.total)}</td>'
            f'<td class="num">{money(ll.outlay) if ll.forced else ""}</td>'
            + "<td>" + ", ".join(
                f"{q:g}&times; {_esc(p)}" for p, _r, q in ll.supplied) + "</td>"
            + "<td>" + (", ".join(f"{q:g}&times; {_esc(p)}" for p, q in ll.spare)
                        or "&mdash;") + "</td>"
            + f'<td>{_esc(ll.lot.lead) or "&mdash;"}</td>'
            f"<td>{_esc(ll.vendor)}</td>"
            f'<td class="note">{_esc(ll.lot.quote.describe())}</td></tr>'
            for ll in c.lots)
        saved = c.lot_saving
        how = (f"<b>{money(saved)}</b> less than buying those parts loose"
               if saved > 0.005 else
               (f"<b>{money(-saved)}</b> more than those parts would cost loose "
                "&mdash; taken because nothing else on file prices all of them"
                if saved < -0.005 else "the same either way"))
        kits = f"""<h2>Bought as sets</h2>
<p class="note">{len(c.lots)} set(s), {how}. A set is priced as a set, so whole
ones are bought and anything they do not cover is bought part by part below.
<b>Spare</b> is what comes inside the sets that this build has no use for
&mdash; the same fact a minimum reports, in the shape a set has it.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>set</th><th>sets</th><th>buy</th><th>each</th><th>cost, this build</th>
<th>to buy</th><th>covers</th><th>spare</th><th>lead</th><th>vendor</th>
<th>quote</th>
</tr></thead><tbody>{krows}</tbody></table></div>"""

    # The same tree the tables below describe, as four views over it. The
    # quantity asked for is a rung of its own, alongside the standard ladder:
    # this page is where an odd quantity gets answered, and the breakdown must
    # be about the quantity the rest of the page is about.
    rungs = breakdownmod.ladder(
        node, offers, lots, api.part_configs(),
        set(breakdownmod.LADDER) | {qty}, as_of=c.as_of)
    # Read fresh on every request, exactly like the quotes above: an operation
    # is not a revision and is not in the vault, so a time somebody edited a
    # minute ago is the one this page should be showing.
    from . import ops as opsmod

    times, _tprobs = opsmod.load()
    tree_html = breakdownmod.render(
        node, rungs, lambda p, r=None: _describe(p, descs)[0], "", cur,
        "Where the weight, the money and the hours are", default_qty=qty,
        reload=f"/cost/{urllib.parse.quote(pn)}?qty=%s", times=times)

    # The breakdown carries the quantity ladder and a box to type one into, and
    # both land back here with a real costing -- so the page's own box would be
    # a second control doing the same thing. It stays for the parts that have
    # no breakdown to put it in: a purchased part has no BOM, and costing one
    # at a quantity is exactly what you want a page for.
    qty_bar = "" if tree_html else f"""<div class="bar">
  <label>build quantity <input id="q" type="number" min="1" step="1" value="{qty:g}"></label>
  <button class="go" onclick="go()">recost</button>
  <span class="note">price breaks and minimum order quantities mean this does
  not scale linearly</span>
</div>"""

    weight = rollupmod.total(node)

    return _page(f"cost {pn}", f"""<h1>{_esc(pn)} &times; {qty:g}</h1>
{qty_bar}
{probs}{gap}
<ul class="stats">
  <li><b>{money(grand)}</b><span>priced parts</span></li>
  <li><b>{money(c.outlay)}</b><span>to buy</span></li>
  <li><b>{len(priced)}/{len(lines)}</b><span>parts priced</span></li>
  <li><b>{_esc(c.lead) or "&mdash;"}</b><span>longest lead</span></li>
  <li><b>{"&mdash;" if weight is None else format(weight * qty, ".1f")}</b><span>lb total</span></li>
</ul>
{sched}
{tree_html}
{kits}
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>description</th><th>need</th><th>buy</th><th>each</th>
<th>cost, this build</th><th>to buy</th><th>lead</th><th>vendor</th><th>sku</th>
<th>quote</th><th></th>
</tr></thead><tbody>{rows}</tbody></table></div>
<p class="note"><b>Cost, this build</b> is what this build uses, at the price you
get for buying the minimum. <b>To buy</b> is filled in only where a vendor
minimum forces you past what you need, and is what the purchase order says. The
two answer different questions &mdash; the first is what the design is worth and
the one to compare two designs on, the second is what leaves the bank &mdash;
and charging the whole minimum to a build that uses three of a hundred would
report a pack size as though it were a design decision.</p>
<p class="note">Only leaf parts are priced &mdash; a subassembly is made, not
bought, and pricing it as well as its contents would double every figure. Vendor
files live in <code>quotes/</code> and are read fresh on every request; they are
not in the vault, because a price is not a revision.</p>
<p class="note">A line marked <span class="ref">derived from &hellip;</span> is
a length cut from stock that was quoted by the foot. Its <b>buy</b> can be a
fraction of a piece: a 100 ft minimum against an 18 ft length is 5.56 pieces'
worth of material, which is what the vendor sells you and what you pay for.</p>""",
        crumbs=[("/", paths.label()), ("/browse/vault/", "vault"), (None, f"cost {pn}")],
        script="""
function go(){
  const box = document.getElementById('q');
  location.href = '/cost/' + %s + '?qty=' + encodeURIComponent(box.value || '1');
}
// Only present on a page with no breakdown to carry it -- see `qty_bar`.
const QBOX = document.getElementById('q');
if(QBOX) QBOX.addEventListener('keydown', e => {
  if(e.key === 'Enter'){ e.preventDefault(); go(); }
});
""" % json.dumps(pn) + breakdownmod.JS)


def _quote_path(name: str):
    """
    The file `name` addresses inside `quotes/`, or None if it is not one.

    Name-only, checked against the whitelist AND re-checked against the
    directory after joining: the URL decides which quote is edited, and a
    server that writes wherever a path says is a server that edits your CAD
    from a link.
    """
    from . import quotes as quotesmod

    if not QUOTE_NAME.match(name) or not name.lower().endswith(quotesmod.SUFFIXES):
        return None
    d = quotesmod.quotes_dir()
    path = d / name
    return path if _inside(d, path) else None


def _pn_link(pn: str, vault: dict) -> str:
    """
    A part number as a link into the vault, or as plain text if it is not there.

    Quotes are keyed by OUR part number, so every one of them is a question
    about a part -- what it is, what it weighs, which revision is current --
    and the answer is one page away on the vault side. A quote for a part
    number the vault has never heard of stays plain text rather than becoming
    a link to a 404: that is usually a typo in the quote file, and a dead link
    hides it where plain text shows it.
    """
    if pn in vault:
        return (f'<a href="/browse/vault/{urllib.parse.quote(pn)}.html">'
                f"{_esc(pn)}</a>")
    return (f'<span class="miss" title="no part with this number in the vault">'
            f"{_esc(pn)}</span>")


def _descs() -> dict:
    """
    {pn: description} for the vault, with cut lengths falling back to stock.

    A part number is a handle and not a name. `SC-0298` and `SC-0928` are one
    keystroke apart, and a table of thirty of them asks you to know all thirty
    by heart -- so every list of parts here carries the description beside the
    number, out of this one lookup.

    **A length variant inherits the stock's description.** `SC-0298-18FT` is
    eighteen feet of `SC-0298` and usually has no DESCRIPTION property of its
    own; showing a blank there would be the page failing to say the one thing
    it knows. It is marked as inherited by the caller rather than silently
    presented as the variant's own -- see `_desc_cell`.
    """
    return api.part_descriptions()


def _describe(pn: str, descs: dict) -> tuple:
    """(description, was it the stock part's rather than this part's own)."""
    own = descs.get(pn) or ""
    if own:
        return own, False
    cut = partnum.parse_length_variant(pn)
    if cut is not None and descs.get(cut.pn):
        return descs[cut.pn], True
    return "", False


def _desc_cell(pn: str, descs: dict) -> str:
    """A description as a table cell. Empty is left empty, not filled in."""
    text, inherited = _describe(pn, descs)
    if not text:
        return "<td></td>"
    if inherited:
        cut = partnum.parse_length_variant(pn)
        return (f'<td class="note" title="{_esc(cut.pn)}\'s description &mdash; '
                f'{_esc(pn)} is {cut.qty:g} ft cut from it">{_esc(text)} '
                f'<span class="ref">({_esc(cut.pn)})</span></td>')
    return f"<td>{_esc(text)}</td>"


def _vendor_cell(name: str, sources) -> str:
    """
    A vendor, linked to the file its quotes are written in.

    A vendor here is a roll-up over quotes rather than a record, so the only
    honest thing to link it to is the quotes it was rolled up from. One file
    and the name itself is the link; several and the name carries a numbered
    reference per file, because a vendor who has quoted three times over two
    files has two places to go and look and picking one of them to hide would
    be the page deciding which of your files matters.
    """
    files = sorted(sources)
    if not files:
        return _esc(name)
    if len(files) == 1:
        return (f'<a href="/quotes/{urllib.parse.quote(files[0])}" '
                f'title="{_esc(files[0])}">{_esc(name)}</a>')
    marks = "".join(
        f'<a class="ref" href="/quotes/{urllib.parse.quote(f)}" '
        f'title="{_esc(f)}">[{i}]</a>'
        for i, f in enumerate(files, 1))
    return f"{_esc(name)} {marks}"


def _stock_note(offer) -> str:
    """
    Where a derived price came from, said on every page that shows one.

    A price nobody typed is exactly the price that has to be traceable, so a
    cut-to-length offer never appears as a bare number: it names the stock it
    was worked out from and the length that went into it.
    """
    if offer is None or offer.stock is None:
        return ""
    s = offer.stock
    return (f'<span class="ref" title="nobody quoted {_esc(offer.pn)}; this is '
            f'{_esc(s.stem)} priced by the {_esc(s.unit)}, times '
            f'{s.per_piece:g} {_esc(s.unit)} in one piece">'
            f"derived from {_esc(s.stem)}</span>")


def _breaks(offer) -> str:
    """
    An offer's price breaks, in the unit the thing is bought by.

    A derived offer's quantities are pieces where the vendor's were feet, so
    they come out fractional -- `5.56+ @ 63.90` is the 100 ft break, counted in
    18 ft lengths. Rounded to two places rather than printed at full width,
    because `5.55556+` reads as a defect, and the vendor's own terms go on the
    hover where they can be checked without widening every column.

    A `Lot` goes through here too: its breaks are counted in SETS and nothing
    else about them is different, which is why the one thing asked of the
    argument is whether it came from stock.
    """
    if getattr(offer, "stock", None) is None:
        return _esc(", ".join(f"{q:g}+ @ {p:,.4g}" for q, p in offer.breaks))
    s = offer.stock
    said = ", ".join(f"{q * s.per_piece:g} {s.unit}+ @ {p / s.per_piece:,.4g}"
                     for q, p in offer.breaks)
    shown = ", ".join(f"{q:,.2f}+ @ {p:,.4g}" for q, p in offer.breaks)
    return (f'<span title="{_esc(s.stem)} is quoted {_esc(said)} &mdash; '
            f'{s.per_piece:g} {_esc(s.unit)} in one piece">{_esc(shown)}</span>')


def _lead_read(offer) -> str:
    """
    A lead time with the reading of it attached: the words, and the days.

    Only where somebody is checking a file -- the derivation is the part you
    cannot see, and "60-90 days" quietly becoming 90 is exactly the kind of
    thing that should be inspectable rather than trusted. A phrase with no
    number in it is marked as scheduling nothing, since that is a fact about
    the build and not a blank.
    """
    if not offer.leadtime:
        return "&mdash;"
    days = offer.lead_days
    if days is None:
        return (f'<span class="miss" title="no number in it, so nothing can be '
                f'scheduled from it">{_esc(offer.leadtime)}</span>')
    return (f'<span title="read as {days} calendar day(s)">'
            f"{_esc(offer.leadtime)}</span>")


def _lead_cell(offer) -> str:
    """
    An offer's lead time as a cell: its own words, and who is waiting.

    The vendor's phrasing, with the part it belongs to on hover -- a column of
    lead times over a whole directory is only useful if you can see which of
    them is the one you are reading about.
    """
    if offer is None:
        return "&mdash;"
    return (f'<span title="{_esc(offer.pn)} &middot; {_esc(offer.vendor)}">'
            f"{_esc(offer.lead)}</span>")


def _quotes_in(offers: list, lots=()) -> list:
    """
    [(Quote, [Offer, ...], [Lot, ...])] for one file, in the order written.

    `read_quotes` returns flat lists because that is what pricing wants; a page
    wants the documents back. Grouped on the quote's position in the file
    rather than on the quote itself, since two quotes in one file can agree on
    every field and still be two quotes.

    The sets come back in the same grouping and not in a list of their own: a
    lot is part of a document, and a page that showed the sets away from the
    quote that carried them would show a price with no date on it.
    """
    out: dict = {}
    for o in offers:
        out.setdefault(o.quote.pos, (o.quote, [], []))[1].append(o)
    for lot in lots or ():
        out.setdefault(lot.quote.pos, (lot.quote, [], []))[2].append(lot)
    return [out[k] for k in sorted(out)]


def _quote_status(q, day) -> tuple:
    """(label, css class) for what a quote is TODAY, not what it says."""
    if q.expired_on(day):
        return "expired", "warn"
    if not q.live_on(day):
        return "not yet", "warn"
    return "live", ""


def page_quotes() -> bytes:
    """
    Every quote on file: the one page that was missing.

    Vendor data was readable only where a part happened to be -- a part page
    showed the quotes for that part, and nothing anywhere answered "what have
    we got", "what is about to run out" or "which file did that price come
    from" without opening files in an editor. Those are the questions you have
    when a quote arrives by email, which is the moment you are actually in
    here.

    Read fresh on every request, like every other use of `quotes/`. The
    directory is ordinary editable files and the point is that editing them
    from anywhere works; a page that cached would be a page that lied the
    moment you did.
    """
    from datetime import date

    from . import quotes as quotesmod

    day = date.today()
    files = quotesmod.quote_files()
    problems, offers, lots = [], {}, []
    rows, livecount = [], 0
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"{f.name}: unreadable -- {exc}")
            continue
        found, sets, probs = quotesmod.read_quotes(text, f.name)
        problems.extend(probs)
        lots.extend(sets)
        for o in found:
            offers.setdefault(o.pn, []).append(o)
        href = f"/quotes/{urllib.parse.quote(f.name)}"
        if not found and not sets:
            # A file that parses to nothing still gets a row. Leaving it out
            # would answer "why is this part unpriced" with an empty screen,
            # when the answer is sitting in a file you cannot see.
            rows.append(f'<tr><td class="pn"><a href="{href}">{_esc(f.name)}</a></td>'
                        '<td colspan="7" class="warn-t">nothing usable in it '
                        "&mdash; see the problems above</td></tr>")
            continue

        # A ROW PER QUOTE, not per file. A file holding three quotes has three
        # dates, three statuses and three sets of parts, and folding them into
        # one row would have to pick one of each to show -- which is the same
        # as saying the other two are not there.
        for q, parts, sets in _quotes_in(found, sets):
            label, cls = _quote_status(q, day)
            livecount += 1 if q.live_on(day) else 0
            slow = quotesmod.slowest(parts)
            lead = _esc(slow.lead) if slow is not None else "&mdash;"
            # Sets counted separately from parts. A quote holding one kit and
            # no loose lines is not an empty quote, and adding the two together
            # would say it prices four things when it prices one.
            n = f"{len(parts)}"
            if sets:
                n += (f' + <span class="flag" title="'
                      + _esc("; ".join(x.describe() for x in sets))
                      + f'">{len(sets)} set(s)</span>')
            rows.append(
                f'<tr><td class="pn"><a href="{href}">{_esc(q.where)}</a></td>'
                f"<td>{_esc(q.vendor)}</td>"
                f'<td><span class="flag">{_esc(q.kind)}</span></td>'
                f'<td class="num">{_esc(q.issued or "?")} &rarr; '
                f'{_esc(q.valid_through) if q.valid_through else "no end"}</td>'
                f'<td class="{"warn-t" if cls else ""}">{label}</td>'
                f'<td class="num">{n}</td>'
                f'<td class="num">{lead}</td>'
                f'<td class="note">{_esc(q.reference)}</td></tr>')

    # A few parts record their cut length only in the SolidWorks
    # configuration, so pricing them needs it. See `partnum.length_of`.
    cfgs = api.part_configs()

    # **A vendor is not a record here, it is a roll-up.** The unit is the
    # quote, so there is nothing to store or edit about OSHCUT itself -- what
    # you can honestly say about a vendor is what its quotes say: how many, the
    # latest one, what it sells you and how long it takes. Derived on the way
    # past rather than kept in a file, because a vendor list maintained by hand
    # is a list that disagrees with the quotes within a month.
    vend: dict = {}
    for lot in lots:
        v = vend.setdefault(lot.vendor, {"quotes": set(), "parts": set(),
                                         "latest": None, "leads": [], "live": 0})
        v["quotes"].add((lot.source, lot.quote.pos))
        v["parts"].update(lot.pns)
        if lot.quote.issued and (v["latest"] is None
                                 or lot.quote.issued > v["latest"]):
            v["latest"] = lot.quote.issued
    for lst in offers.values():
        for o in lst:
            v = vend.setdefault(o.vendor, {"quotes": set(), "parts": set(),
                                           "latest": None, "leads": [],
                                           "live": 0})
            # The quote, not the file: one file can hold several, and a vendor
            # that quoted three times has quoted three times whether or not
            # somebody kept them in one document.
            v["quotes"].add((o.source, o.quote.pos))
            v["parts"].add(o.pn)
            v["leads"].append(o)
            if o.quote.issued and (v["latest"] is None or o.quote.issued > v["latest"]):
                v["latest"] = o.quote.issued
    for pn in offers:
        for o in quotesmod.sort_offers(offers, pn, None, day,
                                       cfgs.get(pn)).live:
            vend[o.vendor]["live"] += 1

    vrows = "".join(
        f'<tr><td class="pn">'
        f'{_vendor_cell(name, {src for src, _pos in v["quotes"]})}</td>'
        f'<td class="num">{len(v["quotes"])}</td>'
        f'<td class="num">{len(v["parts"])}</td>'
        f'<td class="num">{v["live"]}</td>'
        f'<td class="num">{_esc(v["latest"]) if v["latest"] else "undated"}</td>'
        f'<td>{_lead_cell(quotesmod.slowest(v["leads"]))}</td>'
        "</tr>"
        for name, v in sorted(vend.items())
    )

    # The other half of the question: not "what quotes have we got" but "what
    # can we buy". Cheapest at the best break and soonest are separate columns
    # because they are frequently different vendors, and a single "best" column
    # would have to pick one of those meanings and hide the other.
    vault = api.vault_parts()
    descs = _descs()

    # Cut-to-length parts belong in this table even though nobody typed a quote
    # for them: `SC-0298-18FT` is priced the moment `SC-0298` is quoted by the
    # foot, and a "parts quoted" list that only shows what somebody typed would
    # answer "can we buy this" with a blank for every length in the tree.
    cut = quotesmod.derivable(offers, vault, cfgs)
    # A part sold only inside a kit is a part you can buy. It has no unit price
    # -- that is what a set means -- but leaving it out of this table and into
    # "not quoted" below would send somebody chasing a price that is already on
    # file, which is the one wrong answer these tables can give.
    inset = {pn for lot in lots for pn in lot.pns}
    prows = []
    for pn in sorted(set(offers) | cut | inset):
        s = quotesmod.sort_offers(offers, pn, None, day, cfgs.get(pn))
        live = s.live
        cheap = min((p for o in live for _q, p in o.breaks), default=None)
        quick = quotesmod.soonest(live)
        cur = live[0].currency if live else ""
        why = "" if live else ("every quote expired" if s.expired else
                               "not live today")
        # The offer count is what this part can be priced from, derived ones
        # included -- the whole point of the row is that there is something to
        # buy, and `len(offers[pn])` is zero for every length variant.
        n = len(quotesmod.offers_for(offers, pn, cfgs.get(pn)))
        stock = next((o for o in live if o.derived), None)
        sets = quotesmod.lots_for(lots, pn, None, day)
        if sets:
            n = f"{n} + {len(sets)}"
            why = ""
            # No price in the `from` column for a set: there is not one. What
            # goes there is what the set is, which is the honest answer to
            # "what would this cost" for a part sold in a kit.
            kits = ('<span class="ref" title="'
                    + _esc("; ".join(x.describe() for x in sets))
                    + '">in ' + _esc(", ".join(sorted({x.label for x in sets})))
                    + "</span>")
        else:
            kits = ""
        vendors = sorted({o.vendor for o in live} | {x.vendor for x in sets})
        prows.append(
            f'<tr><td class="pn">{_pn_link(pn, vault)}</td>'
            + _desc_cell(pn, descs)
            + f'<td class="num">{n}</td>'
            f'<td>{_esc(", ".join(vendors))} '
            f"{_stock_note(stock)}</td>"
            f'<td class="num">{"&mdash;" if cheap is None else f"{cheap:,.4g} {_esc(cur)}"}'
            f" {kits}</td>"
            f"<td>{_lead_cell(quick)}</td>"
            f'<td class="warn-t">{_esc(why)}</td></tr>')

    # **What is NOT here.** A directory of quotes can only show you what
    # somebody has already priced, and the useful question at the end of a
    # costing is the opposite one: which parts nobody has quoted at all. Those
    # are invisible in every table above by construction -- there is no row to
    # look at -- so they are counted from the vault side.
    #
    # Assemblies are left out: they are made, not bought, and listing them as
    # unquoted would bury the fifty parts you can actually do something about
    # under a hundred you cannot.
    # A length cut from quoted stock is NOT unquoted. Sending somebody to chase
    # a quote for `SC-0298-18FT` when the metal it comes out of already has a
    # price on file is the one wrong answer this table can give.
    #
    # Nor is a geometric representation. An underscore marks a modelling helper
    # -- `SC-0036_INNER` is part of how the chain was drawn, not a thing with a
    # supplier -- so listing it here asks somebody to go and get a quote for
    # something nobody sells. Same rule as assemblies, for the same reason.
    missing = sorted(pn for pn, (_rev, is_asm) in vault.items()
                     if not is_asm and pn not in offers and pn not in cut
                     and pn not in inset
                     and not partnum.is_geometric_rep(pn))
    mrows = "".join(
        f'<tr><td class="pn">{_pn_link(pn, vault)}</td>'
        + _desc_cell(pn, descs)
        + f'<td class="num">V{_esc(vault[pn][0])}</td>'
        f'<td class="num"><a href="/quote/{urllib.parse.quote(pn)}">quote it'
        "</a></td></tr>"
        for pn in missing
    )
    nleaf = sum(1 for _pn, (_r, a) in vault.items() if not a)
    unquoted = (f"""<h2>Not quoted</h2>
<p class="note">{len(missing)} of {nleaf} purchased part(s) in the vault have no
quote on file at all &mdash; not an expired one, not one for another revision:
nothing. They are why a total is a lower bound, and they are the one thing a
directory of quotes cannot show you from the inside. Three kinds are left out
because nobody sells them: assemblies, which are made rather than bought; a
length cut from stock somebody has already quoted by the foot; and geometric
representations, the underscore parts that are how something was modelled
rather than a thing with a supplier.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>description</th><th>latest</th><th></th>
</tr></thead><tbody>{mrows}</tbody></table></div>"""
                if missing else
                f'<h2>Not quoted</h2><p class="same">Every purchased part in the '
                f"vault ({nleaf}) has at least one quote on file.</p>"
                if vault else "")

    probs = "".join(f'<p class="warn">{_esc(x)}</p>' for x in problems)
    return _page("quotes", f"""<h1>quotes</h1>
<p class="note">Each file in <code>quotes/</code> is a list of quotes, and a
quote is one priced document from one vendor on one day, for the revisions it
names. They are ordinary editable files, read at the moment you ask &mdash;
<b>not</b> in the vault, because a price is not a revision and freezing it would
mean a new revision of a bolt every time a quote expired.</p>
{probs}
<ul class="stats">
  <li><b>{len(files)}</b><span>quote files</span></li>
  <li><b>{livecount}</b><span>quotes live today</span></li>
  <li><b>{len(set(offers) | cut | inset)}</b><span>parts priceable</span></li>
  <li><b>{len(lots)}</b><span>sets priced as sets</span></li>
  <li><b>{len(missing)}</b><span>parts not quoted</span></li>
</ul>
<div class="bar">
  <label>write down a quote for <input id="qp" size="16" placeholder="part number"></label>
  <button class="go" onclick="goQuote()">go</button>
  <span class="note">any part number, quoted before or not &mdash; the form
  writes the file</span>
</div>
<h2>By vendor</h2>
<p class="note">Not a record you maintain: a vendor is what its quotes say
about it, rolled up on the way past. There is nothing here to edit, because
the quotes are the thing that is true &mdash; so the name links to the file
those quotes are written in, and a vendor whose quotes are spread over several
files carries one <span class="ref">[n]</span> per file rather than a link to
whichever one happened to sort first.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>vendor</th><th>quotes</th><th>parts</th><th>live offers</th>
<th>latest quote</th><th>longest lead</th>
</tr></thead><tbody>{vrows}</tbody></table></div>
<h2>Quotes</h2>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>file</th><th>vendor</th><th>kind</th><th>issued &rarr; through</th>
<th>today</th><th>parts</th><th>longest lead</th><th>reference</th>
</tr></thead><tbody>{"".join(rows)}</tbody></table></div>
<h2>Parts quoted</h2>
<p class="note">Cheapest and soonest are separate columns because they are
often separate vendors. Both are over the quotes that are live today; an
expired quote is not a cheap quote. A part marked
<span class="ref">derived from &hellip;</span> was never quoted itself &mdash;
it is a length cut from stock that was, priced by the foot. A part marked
<span class="ref">in &hellip;</span> is sold inside a set: there is no unit
price for it, because the vendor priced the whole set and that number does not
divide.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>description</th><th>offers</th><th>vendors, live</th>
<th>from</th><th>soonest</th><th></th>
</tr></thead><tbody>{"".join(prows)}</tbody></table></div>
{unquoted}
<details id="newquote"><summary>new quote</summary>
<div class="bar">
  <label>file <input id="nq-name" size="26" placeholder="oshcut-{_today_iso()}.yaml"></label>
  <span class="note">name it for the vendor, or for whatever the file is going
  to hold &mdash; it is a list of quotes and nothing depends on how you split
  them up</span>
</div>
<textarea id="nq-yaml" spellcheck="false">{_esc(NEW_QUOTE_YAML.format(today=_today_iso()))}</textarea>
<div class="bar"><button class="go" onclick="createQuote()">create &amp; open</button></div>
</details>""", crumbs=[("/", paths.label()), (None, "quotes")], script="""
const QP = document.getElementById('qp');
function goQuote(){
  const pn = QP.value.trim();
  if(!pn){ alert('which part?'); QP.focus(); return; }
  location.href = '/quote/' + encodeURIComponent(pn);
}
QP.addEventListener('keydown', e => {
  if(e.key === 'Enter'){ e.preventDefault(); goQuote(); }
});

async function createQuote(){
  const n = document.getElementById('nq-name').value.trim();
  if(!n){ alert('the quote needs a filename'); return; }
  const r = await fetch('/api/quote-file', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({name:n, text:document.getElementById('nq-yaml').value,
                            confirm:'yes'})});
  const j = await r.json().catch(()=>({}));
  if(!r.ok){ alert(j.error || 'could not create it'); return; }
  location.href = '/quotes/' + encodeURIComponent(j.name);
}
""")


def page_quote_file(name: str) -> bytes:
    """
    One quote, as text you can edit and as the offers it actually means.

    Both, because they answer different questions and the gap between them is
    where the mistakes live: `leadtime` on the document and `leadtime` on a
    part are not the same key, a part's `rev: 5` stops applying when the
    drawing moves to V6, and a break table reads as a bracket until you see it
    priced. The table below the editor is the loader's own reading of what you
    typed -- including what it made of "60-90 days" -- so what the page shows
    is what a costing run will do.
    """
    from datetime import date

    from . import quotes as quotesmod

    path = _quote_path(name)
    if path is None or not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    found, sets, probs = quotesmod.read_quotes(text, name)
    day = date.today()

    groups = _quotes_in(found, sets)
    vault = api.vault_parts()
    descs = _descs()
    if groups:
        head = (f'<p class="note">{len(groups)} quote(s) in this file. Part '
                "numbers link into the vault; one that does not is a number the "
                "vault has never heard of.</p>")
    else:
        head = '<p class="changed">Nothing in this file prices anything yet.</p>'

    # One block per quote, headed by what that quote IS. A file holding a
    # catalog price and a with-mods price has two documents in it, and a
    # single table of parts would put two different deals in one list with
    # nothing to say which row belongs to which.
    blocks = []
    for q, parts, kits in groups:
        label, cls = _quote_status(q, day)
        title = (f'<p class="{"changed" if cls else "same"}">'
                 f"<b>{_esc(q.where)}</b> &middot; {_esc(q.vendor)} &middot; "
                 f"{_esc(q.describe())} &middot; {len(parts)} part(s)"
                 + (f" &middot; {len(kits)} set(s)" if kits else "") + " &middot; "
                 f"<b>{label}</b> on {_esc(day)}"
                 + (f" &middot; quote lead {_esc(q.leadtime)}"
                    if q.leadtime else "") + "</p>")
        prows = "".join(
            f'<tr><td class="pn">{_pn_link(o.pn, vault)}</td>'
            + _desc_cell(o.pn, descs)
            + (f'<td><a href="{_esc(o.url)}">{_esc(o.sku or "link")}</a></td>'
               if o.url else f"<td>{_esc(o.sku)}</td>")
            + f'<td class="num">{o.moq:g}</td>'
            f"<td>{_lead_read(o)}</td>"
            f'<td class="num">{_esc(o.supplies)}</td>'
            # Per foot when the line says so, per piece otherwise. Rendering a
            # stock price the same way as a piece price is how "4.10" reads as
            # a bar of steel instead of a foot of one.
            + f"<td>{_breaks(o)}"
            + (f"/{_esc(o.unit)}" if o.unit else "") + "</td>"
            + f'<td class="num">{"&mdash;" if o.ready_by(day) is None else _esc(o.ready_by(day))}</td>'
            f'<td class="note">{_esc(o.notes)}</td>'
            "</tr>"
            for o in parts
        )
        # What a `unit:` line means, said where one is. Only when the quote
        # actually has one: a note about cut-to-length on every quote in the
        # directory is a note nobody reads by the third file.
        stocked = [o for o in parts if o.unit]
        stock_note = ('<p class="note">'
                      + ", ".join(f"<b>{_esc(o.pn)}</b>" for o in stocked)
                      + (" is" if len(stocked) == 1 else " are")
                      + " priced by the length, so every part cut from "
                      + ("it" if len(stocked) == 1 else "them")
                      + " &mdash; <code>-18FT</code>, <code>-30IN</code> &mdash; "
                      "gets a price from this quote without being listed here. "
                      "Such a line names no revision: the cut is our drawing, "
                      "the metal is not.</p>") if stocked else ""
        # The sets in this quote, as their own table. A set is not a part
        # with an odd price -- it is one price for several parts -- and a row
        # of it among the parts would put a figure in a `price breaks` column
        # that you cannot pay for any one of them.
        kit_html = ""
        if kits:
            krows = "".join(
                f'<tr><td class="pn">{_esc(lot.label)}</td>'
                + "<td>" + ", ".join(
                    f"{i.qty:g}&times; {_pn_link(i.pn, vault)} "
                    f'<span class="flag">{_esc(i.supplies)}</span>'
                    for i in lot.items) + "</td>"
                + f'<td class="num">{lot.moq:g}</td>'
                f"<td>{_lead_read(lot)}</td>"
                f"<td>{_breaks(lot)}</td>"
                f'<td class="note">{_esc(lot.notes)}</td></tr>'
                for lot in kits)
            kit_html = f"""<p class="note">{len(kits)} set(s) in this quote,
priced as sets. The breaks are counted in SETS, and the price does not divide
into the parts &mdash; a costing buys whole sets when that beats buying the
parts and says so, and never invents a per-part share.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>set</th><th>one set holds</th><th>moq</th><th>lead</th>
<th>price per set</th><th>notes</th>
</tr></thead><tbody>{krows}</tbody></table></div>"""
        parts_html = f"""<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>description</th><th>sku</th><th>moq</th><th>lead</th>
<th>supplies</th><th>price breaks</th><th>here by, if ordered today</th>
<th>notes</th>
</tr></thead><tbody>{prows}</tbody></table></div>""" if parts else ""
        blocks.append(f"{title}{stock_note}{parts_html}{kit_html}")
    bad = "".join(f'<p class="warn">{_esc(x)}</p>' for x in probs)

    return _page(name, f"""<h1>{_esc(name)}</h1>{head}{bad}
<textarea id="quote" spellcheck="false">{_esc(text)}</textarea>
<div class="bar">
  <button class="go" onclick="saveQuote()">save</button>
  <span class="note">refused if it will not load &mdash; a quote that only
  half-parses is a part that quietly stops being priced</span>
</div>
<h2>What it means</h2>
<p class="note">The loader's own reading: a part with no <code>leadtime</code>
inherits its quote's, every part states its own <code>rev</code> because that is
a fact about the part and not about the document, and a price break is a floor
rather than a bracket &mdash; below the lowest quantity nothing is priced at
all. Hover a lead time to see how many calendar days it was read as; a range
counts as its slow end.</p>
{"".join(blocks)}""",
        crumbs=[("/", paths.label()), ("/quotes", "quotes"), (None, name)],
        script="""
async function saveQuote(){
  const r = await fetch(location.pathname, {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({text: document.getElementById('quote').value,
                            confirm:'yes'})});
  const j = await r.json().catch(()=>({}));
  if(!r.ok){ alert(j.error || 'save failed'); return; }
  location.reload();
}
""")


def _num(raw, field: str, default=None) -> float:
    if raw in (None, ""):
        if default is None:
            raise ValueError(f"{field} is required")
        return default
    try:
        return float(str(raw).strip())
    except ValueError:
        raise ValueError(f"{field} must be a number, not {raw!r}") from None


def _lead_field(raw) -> str:
    """
    A typed lead time, kept as typed.

    Nothing is rejected here: the field takes what the vendor said, and a
    phrase this cannot read is a phrase that schedules nothing and still
    belongs in the file. `leadtime_days` decides separately what, if anything,
    it means in days -- and the form says which it got, so a `2 fortnights`
    that reads as nothing is visible rather than assumed.
    """
    return " ".join(str(raw or "").split())


def _parse_breaks(raw: str) -> list:
    """
    `1 @ 3.39, 25 @ 2.85` -> [(1.0, 3.39), (25.0, 2.85)].

    One field rather than a row of boxes you press + to grow. A price break
    table is copied out of an email in one motion, and typing it as it reads
    there is the difference between writing the quote down now and meaning to.
    `x`, `=` and a bare colon are accepted for `@` because everyone's email
    writes it differently.
    """
    pairs = []
    for chunk in re.split(r"[,;\n]+", raw.strip()):
        if not chunk.strip():
            continue
        bits = re.split(r"\s*[@x=:]\s*", chunk.strip(), maxsplit=1)
        if len(bits) != 2:
            raise ValueError(f"{chunk.strip()!r} is not a price break -- write "
                             "them as `1 @ 3.39, 25 @ 2.85`: quantity, then the "
                             "price each at that quantity")
        try:
            q = float(bits[0].strip())
            p = float(bits[1].strip().lstrip("$£€").replace(",", ""))
        except ValueError:
            raise ValueError(f"{chunk.strip()!r}: both halves must be numbers") from None
        if q <= 0 or p < 0:
            raise ValueError(f"{chunk.strip()!r}: quantity must be positive and "
                             "price cannot be negative")
        pairs.append((q, p))
    if not pairs:
        raise ValueError("a quote with no price is not a quote -- give at least "
                         "one break, e.g. `1 @ 3.39`")
    pairs.sort()
    return pairs


def _parse_revisions(raw: str) -> list:
    """`V5, 6` -> [5, 6]. Empty means every revision, which is the default."""
    out = []
    for bit in re.split(r"[,\s]+", raw.strip()):
        if not bit:
            continue
        try:
            out.append(int(bit.strip().lstrip("vV")))
        except ValueError:
            raise ValueError(f"{bit!r} is not a revision number. `rev` says "
                             "what this quote is a price for -- 5, or V5, or "
                             "V4 V5 for one that covers both") from None
    return out


# Words YAML reads as something other than themselves. A part number is not
# going to be one of these, but a `sku: NO` or a vendor called `Y` would parse
# as a boolean, and a quoted scalar is cheaper than that surprise.
_YAML_KEYWORDS = {"y", "n", "yes", "no", "true", "false", "on", "off", "null", "~"}


def _yaml_str(v) -> str:
    """
    A scalar safe to paste into a generated quote line, quoted only if needed.

    Quoting everything would be safer to write and worse to read, and these
    files are read far more often than this writes them: a part number in
    quotes here and bare on the line above says the two are different in some
    way that they are not, and a URL in quotes is just harder to read.

    What YAML actually cannot take bare is a colon-space, a trailing colon, a
    space-hash, a leading indicator character, or something that would come
    back as a number, a date or a boolean.
    """
    s = str(v)
    plain = (s and s[0].isalnum() and s == s.strip()
             and ": " not in s and not s.endswith(":") and " #" not in s
             and s.lower() not in _YAML_KEYWORDS and not _looks_numeric(s))
    if plain:
        return s
    return "'" + s.replace("'", "''") + "'"


def _looks_numeric(s: str) -> bool:
    """Would YAML read this as a number or a date rather than a string?"""
    try:
        float(s)
        return True
    except ValueError:
        return bool(re.match(r"^\d{4}-\d{2}-\d{2}$", s))


def _rev_scalar(revs) -> str:
    """`[5]` -> "5"; `[4, 5]` -> "[4, 5]".

    One revision is the common case and `rev: 5` is what a person writes, so
    that is what this writes back. The brackets appear only when they carry
    information."""
    revs = sorted(revs)
    return str(revs[0]) if len(revs) == 1 else "[" + ", ".join(map(str, revs)) + "]"


def _quote_entry(f: dict, dash: str = "") -> str:
    """
    A whole quote as one item in a file's list.

    Everything that identifies the document is on the item, because that is
    where it belongs now -- vendor included. A file is a container, so a quote
    that leaned on it for its vendor would mean something different the moment
    somebody split the file in two.

    `dash` is the column the existing items sit at. YAML will not take a
    sequence whose items are indented inconsistently, so this matches the file
    rather than imposing a house style on it.
    """
    key = dash + "  "
    lines = [f"{dash}- vendor: {_yaml_str(f['vendor'])}",
             f"{key}kind: {f['kind']}"]
    for k in ("issued", "valid_through"):
        if f.get(k):
            # Quoted, so the value stays the string it was typed as rather
            # than becoming a date object that some other writer renders back
            # differently.
            lines.append(f"{key}{k}: '{f[k]}'")
    if f.get("reference"):
        lines.append(f"{key}reference: {_yaml_str(f['reference'])}")
    lines.append(f"{key}currency: {_yaml_str(f['currency'] or 'USD')}")
    lines.append(f"{key}parts:")
    return "\n".join(lines) + "\n" + _part_block(f, indent=key + "  ")


def _append_quote(old: str, f: dict) -> str:
    """
    `old` with one more quote appended to its list, as text.

    A text append rather than a re-dump, for the same reason saving is: these
    files are typed off emails and carry comments that say why a number is
    what it is. Re-emitting the parse would take those out on the way past,
    and a file that comes back rearranged every time the tool touches it is a
    file people stop letting the tool touch.
    """
    # A blank line between items, because a file of quotes is read as a stack
    # of documents and two of them running together reads as one long one.
    body = "\n".join(old.rstrip("\n").splitlines()) + "\n\n"
    for line in body.splitlines():
        m = re.match(r"^(\s*)-", line)
        if m:
            # The file's own list column, whatever it is. Top-level sequences
            # are legal at column 0 and indented, and both are common.
            return body + _quote_entry(f, m.group(1))
    return body + _quote_entry(f)


def _parts_indent(text: str) -> str:
    """
    What one part is indented to, in the last `parts:` block of a file.

    Read off the file rather than assumed: how deep a part sits depends on how
    the list items are indented, which is the author's business. A wrong guess
    is caught either way -- the result is read back before it is written -- but
    reading it beats being refused.
    """
    for line in reversed(text.splitlines()):
        m = re.match(r"^(\s*)parts:\s*$", line)
        if m:
            return m.group(1) + "  "
    return "    "


def _part_block(f: dict, indent: str = "  ") -> str:
    """
    The `parts:` entry a form describes, as YAML text.

    Text rather than a dumped object because these files are read by people:
    what goes in is what a person would have typed, in the order the shape
    documents, so a file half-written by this form and half by hand does not
    read like two different files.
    """
    i2 = indent + "  "
    out = [f"{indent}{_yaml_str(f['pn'])}:"]
    # `rev` first: it is what the line is a price FOR, and reading a price
    # without it is reading a number for an unknown drawing. A stock line says
    # `unit:` in the same seat and for the same reason -- it is what this
    # number is a price for, and here the answer is a foot of material rather
    # than a revision of a drawing.
    if f.get("unit"):
        out.append(f"{i2}unit: {f['unit']}")
    else:
        out.append(f"{i2}rev: {_rev_scalar(f['revisions'])}")
    # Then the order you would read them in, and `breaks` last because it is
    # the tallest. Same order the files themselves use, so one written here and
    # one written by hand do not look like two different kinds of file.
    for key in ("sku", "notes", "url"):
        if f.get(key):
            out.append(f"{i2}{key}: {_yaml_str(f[key])}")
    out.append(f"{i2}moq: {f['moq']:g}")
    if f.get("leadtime"):
        out.append(f"{i2}leadtime: {_yaml_str(f['leadtime'])}")
    out.append(f"{i2}breaks:")
    # Sequence items at the key's own column: YAML takes either, and this is
    # what the files look like.
    out.extend(f"{i2}- {{qty: {q:g}, price: {p:g}}}" for q, p in f["breaks"])
    return "\n".join(out) + "\n"


def _quote_doc(f: dict) -> str:
    """
    A whole new quote file: a list with one quote in it.

    A list even for the first one, because that is what the shape is -- a file
    that starts as a bare quote and has to be restructured the day the vendor
    quotes again is a file that will be restructured wrongly.
    """
    return _quote_entry(f)


def page_quote_part(pn: str) -> bytes:
    """
    Type in a price somebody just sent you, for one part, without leaving the
    browser or learning the file shape.

    The gap this fills is small and constant: a vendor emails a number, and
    writing it down means finding `quotes/`, remembering whether the key is
    `breaks` or `prices`, and getting the date format right. Enough friction
    that the number stays in the inbox, which is the same as not having it --
    a part with no quote and a part whose quote is in somebody's mail client
    price a build identically.

    **It writes a quote, not a price.** The date, the expiry and the kind are
    on the form because they are what makes the number mean something later,
    and a form that skipped them to be quick would manufacture exactly the
    undated figures this whole shape exists to stop.
    """
    from datetime import date

    from . import quotes as quotesmod

    pn = pn.strip()
    if not pn:
        return None
    offers, lots, _problems = quotesmod.load()
    day = date.today()
    cfg = api.part_configs().get(pn)
    s = quotesmod.sort_offers(offers, pn, None, day, cfg)
    kits = quotesmod.sort_lots(lots, pn, None, day)

    have = "".join(
        f'<tr><td>{_esc(o.vendor)}</td><td>{_esc(o.sku)}</td>'
        f"<td>{_esc(o.quote.describe())} {_stock_note(o)}</td>"
        f"<td>{_lead_read(o)}</td>"
        f"<td>{_breaks(o)}</td>"
        f'<td class="note">{_esc(o.notes)}</td>'
        f'<td class="note"><a href="/quotes/{urllib.parse.quote(o.source)}">'
        f"{_esc(o.quote.where)}</a></td></tr>"
        for o in s.live + s.expired + s.superseded
    )
    # Sets holding this part, before the form. A part already priced inside a
    # kit is one somebody may not need a loose quote for at all -- and if they
    # do want one, that it competes with a set is the thing to know first.
    in_sets = "".join(
        f'<tr><td class="pn">{_esc(lot.label)}</td><td>{_esc(lot.vendor)}</td>'
        f'<td class="num">{lot.qty_of(pn):g}</td>'
        + "<td>" + ", ".join(f"{i.qty:g}&times; {_esc(i.pn)}"
                             for i in lot.items) + "</td>"
        + f"<td>{_breaks(lot)}</td>"
        f'<td class="note">{_esc(lot.quote.describe())}</td>'
        f'<td class="note"><a href="/quotes/{urllib.parse.quote(lot.source)}">'
        f"{_esc(lot.quote.where)}</a></td></tr>"
        for lot in kits.live + kits.expired + kits.superseded)
    sets_html = (f"""<h2>Sold in a set</h2>
<p class="note">{len(kits.live)} live set(s) hold this part. The price is for the
whole set and does not divide into a price for this part &mdash; a costing buys
whole sets where that beats buying the parts. Writing a loose quote here is
still worth doing: the two compete, and the cheaper wins.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>set</th><th>vendor</th><th>per set</th><th>the set holds</th>
<th>price per set</th><th>quote</th><th>quote file</th>
</tr></thead><tbody>{in_sets}</tbody></table></div>""" if in_sets else "")

    have_html = (f"""<h2>What is already on file</h2>
<p class="note">The SKU and the note are what tell two quotes for one part
number apart &mdash; the catalog item and the same item with our holes in it are
not the same thing to buy.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>vendor</th><th>sku</th><th>quote</th><th>lead</th><th>price breaks</th>
<th>notes</th><th>quote file</th>
</tr></thead><tbody>{have}</tbody></table></div>"""
                 if have else
                 '<p class="note">Nothing quotes this part yet.</p>')

    # Adding to an existing document is offered because one email quoting six
    # parts is ONE quote, and six files would be six documents that never
    # existed. Choosing a file takes its vendor and its dates -- that is what
    # makes it the same quote rather than a new one wearing the same name.
    opts = "".join(
        f'<option value="{_esc(f.name)}">{_esc(f.name)}</option>'
        for f in quotesmod.quote_files())

    # One vendor per file is how a directory stays navigable, so a vendor
    # requoting a part has to be able to land in the file that already has
    # their name on it -- as a second quote inside it, never as an edit of the
    # first. That is the difference between "they quoted this again" and "the
    # old number was wrong", and only one of those is usually true.
    same_file = ('<div class="bar">'
                 '<label><input type="checkbox" id="q-asnew"> as a <b>new quote</b> '
                 "in that file</label>"
                 '<span class="note">tick this when the vendor quoted again, or '
                 "quoted a different version of the part &mdash; a file holds as "
                 "many quotes as the vendor has given you. Leave it clear to add "
                 "this part to the last quote already in the file, which is what "
                 "one email quoting several parts means.</span></div>")

    # What the vault knows about this part, said before you type a price for
    # it: a part number with no page behind it is usually a typo, and finding
    # that out after writing the quote means writing it twice.
    vault = api.vault_parts()
    descs = _descs()
    desc, inherited = _describe(pn, descs)
    # The description beside the number, before you type a price against it.
    # `SC-0298` and `SC-0928` are one keystroke apart, and the moment to find
    # out you are quoting the wrong one is before the quote is written.
    said = (f" &mdash; {_esc(desc)}"
            + (" <span class=\"ref\">(the stock's description)</span>"
               if inherited else "")) if desc else ""
    if pn in vault:
        rev, is_asm = vault[pn]
        known = (f'<p class="note"><a href="/browse/vault/'
                 f'{urllib.parse.quote(pn)}.html">{_esc(pn)}</a> is in the vault '
                 f"at V{_esc(rev)}{said}"
                 + (" &mdash; and it is an <b>assembly</b>, which is made rather "
                    "than bought. Quoting it is a real thing to do for a bought "
                    "subassembly, and a mistake otherwise." if is_asm else "")
                 + ".</p>")
    else:
        known = ('<p class="changed">No part with this number is in the vault. '
                 "That is fine for something you buy but have never modelled "
                 "&mdash; and it is what a typo looks like too.</p>")

    # A length variant gets told, before the form, that it may not need a quote
    # at all. Quoting the stock once prices every length cut from it, and
    # writing this one by hand is the version that goes stale the day the next
    # length appears.
    cut = partnum.length_of(pn, cfg)
    if cut is not None:
        # Where the cut came from the CONFIG, the stock and the piece share one
        # part number and "12 ft of SC-0245" would link SC-0245 to itself. Say
        # where it was read from instead -- that is the surprising part, and it
        # is the thing to go and check if the figure looks wrong.
        same = cut.pn == pn
        of = (f"its configuration <code>{_esc(cfg)}</code>" if same else
              f'<a href="/quote/{urllib.parse.quote(cut.pn)}">{_esc(cut.pn)}</a>')
        derived = quotesmod.derive(offers, pn, cfg)
        if derived:
            src = ", ".join(sorted({o.stock.stem for o in derived}))
            known += (f'<p class="same">This is <b>{cut.qty:g} ft</b>, '
                      + (f"according to {of}" if same else f"cut from {of}")
                      + ", and it is <b>already priced</b> from the per-length "
                      f"quote on {_esc(src)} &mdash; see the table below. Write "
                      "a quote here only if a vendor priced the cut piece "
                      "itself; both will compete and the cheaper wins.</p>")
        else:
            known += (f'<p class="note">This looks like <b>{cut.qty:g} ft</b>, '
                      + (f"according to {of}" if same else f"cut from {of}")
                      + ". Nobody has quoted "
                      + ("it" if same else _esc(cut.pn))
                      + " by the length yet &mdash; "
                      f'<a href="/quote/{urllib.parse.quote(cut.pn)}">quote '
                      f"{_esc(cut.pn)} with <code>unit: ft</code></a> and every "
                      "length cut from it gets a price at once, this one "
                      "included. Quoting the cut piece here prices this length "
                      "and no other.</p>")

    return _page(f"quote {pn}", f"""<h1>quote {_esc(pn)}</h1>
{known}
<p class="note">Each file in <code>quotes/</code> is a list of quotes. This
writes one &mdash; it never edits a price that is already there, because a
vendor requoting a part is a new quote and the newest one for that SKU is what
prices a build.</p>
{have_html}
{sets_html}
<h2>Add a quote</h2>
<div class="bar">
  <label>into <select id="q-file"><option value="">a new file</option>{opts}</select></label>
  <span class="note" id="q-newname-note">named <code id="q-path">quotes/vendor-{_today_iso()}.yaml</code></span>
</div>
<div id="q-same">{same_file}</div>
<div id="q-doc">
  <div class="bar">
    <label>vendor <input id="q-vendor" size="14" placeholder="OSHCUT"></label>
    <label>kind <select id="q-kind">
      <option value="manual">manual &mdash; somebody quoted it</option>
      <option value="standard">standard &mdash; a list price</option>
      <option value="custom">custom &mdash; made to our drawing</option>
    </select></label>
    <label>currency <input id="q-cur" size="4" value="USD"></label>
  </div>
  <div class="bar">
    <label>issued <input id="q-issued" type="date" value="{_today_iso()}"></label>
    <label>valid through <input id="q-through" type="date"></label>
    <label>reference <input id="q-ref" size="10" placeholder="Q-88213"></label>
    <span class="note">blank expiry never runs out &mdash; right for a list
    price, wrong for a negotiated one</span>
  </div>
</div>
<div class="bar">
  <label>priced <select id="q-unit">
    <option value="">by the piece &mdash; an ordinary part you count</option>
    <option value="ft">by the foot &mdash; raw stock, cut to length</option>
    <option value="in">by the inch &mdash; raw stock, cut to length</option>
    <option value="mm">by the millimetre &mdash; raw stock, cut to length</option>
    <option value="cm">by the centimetre &mdash; raw stock, cut to length</option>
  </select></label>
  <span class="note" id="q-unit-note">the usual answer. Choose a length to
  quote raw stock: every part cut from it &mdash; <code>-18FT</code>,
  <code>-30IN</code> &mdash; is priced from this one number, and the breaks and
  minimum below are then per unit of length</span>
</div>
<div class="bar">
  <label>price breaks <input id="q-breaks" size="30" placeholder="1 @ 3.39, 25 @ 2.85"></label>
  <span class="note">quantity @ each, cheapest breaks last. A break is a floor:
  <code>25 @ 2.85</code> means 25 or more at 2.85, and below the lowest
  quantity nothing is priced at all</span>
</div>
<div class="bar">
  <label>moq <input id="q-moq" size="4" value="1"></label>
  <label>sku <input id="q-sku" size="14" placeholder="the vendor's number"></label>
  <label id="q-rev-label">rev <input id="q-revisions" size="8" placeholder="V5"></label>
  <span class="note" id="q-rev-note"><b>required</b> &mdash; the revision of this
  part the price is for, on the part rather than on the quote because one email
  prices different parts at different revisions. There is no "any": a revision
  was bumped for a reason, so a price from before it needs confirming rather
  than quietly carrying over</span>
  <span class="note" id="q-stock-note" style="display:none">a per-length price
  names <b>no revision</b>, and that is not a gap. The cut is our drawing; the
  metal on their rack is not, so it supplies every revision of every length cut
  from it</span>
</div>
<div class="bar">
  <label>lead time <input id="q-lead" size="26" placeholder="6 weeks, 60-90 days, in stock"></label>
  <span class="note">as the vendor put it, hedges and all. Days are read out of
  it for scheduling &mdash; a range counts as its slow end, working days convert
  at 7/5, and a phrase with no number in it schedules nothing but still
  shows</span>
</div>
<div class="bar">
  <label>url <input id="q-url" size="40" placeholder="the page this came from"></label>
</div>
<div class="bar">
  <label>notes <input id="q-notes" size="52" placeholder="what the number does not say"></label>
  <span class="note">"without mods &mdash; this price is for no holes" is what
  makes two quotes for one part number two different things</span>
</div>
<div class="bar"><button class="go" onclick="addQuote()">write it</button></div>""",
        crumbs=[("/", paths.label()), ("/quotes", "quotes"), (None, f"quote {pn}")],
        script="""
const F = document.getElementById('q-file'), DOC = document.getElementById('q-doc');
const V = document.getElementById('q-vendor'), I = document.getElementById('q-issued');
const SAME = document.getElementById('q-same'), NEW = document.getElementById('q-asnew');
function slug(s){ return (s||'vendor').trim().toLowerCase().replace(/[^a-z0-9]+/g,'-')
                    .replace(/^-|-$/g,'') || 'vendor'; }
function echo(){
  const into = F.value;
  // Adding a part to a quote that already exists makes the document fields
  // that quote's business: its vendor and its dates are what make the part
  // part of it. Starting a new quote needs them again, wherever it lands.
  SAME.style.display = into ? '' : 'none';
  DOC.style.display = (!into || NEW.checked) ? '' : 'none';
  document.getElementById('q-newname-note').style.display = into ? 'none' : '';
  document.getElementById('q-path').textContent =
    'quotes/' + slug(V.value) + '-' + (I.value || 'undated') + '.yaml';
}
F.addEventListener('change', echo); V.addEventListener('input', echo);
NEW.addEventListener('change', echo); I.addEventListener('change', echo); echo();

// A per-length price names no revision, so the field goes away rather than
// sitting there refusing what you type into it. See `covers`.
const U = document.getElementById('q-unit');
function unitEcho(){
  const stock = !!U.value;
  document.getElementById('q-rev-label').style.display = stock ? 'none' : '';
  document.getElementById('q-rev-note').style.display  = stock ? 'none' : '';
  document.getElementById('q-stock-note').style.display = stock ? '' : 'none';
  document.getElementById('q-unit-note').textContent = stock
    ? 'breaks and moq below are per ' + U.value + '. Every part cut from this '
      + 'one -- named -18FT, -30IN and so on -- is priced from it.'
    : 'the usual answer. Choose a length to quote raw stock instead.';
}
U.addEventListener('change', unitEcho); unitEcho();

async function addQuote(){
  const num = id => document.getElementById(id).value.trim();
  const body = {
    pn: %s, file: F.value, as_new: !!(F.value && NEW.checked),
    vendor: V.value, kind: document.getElementById('q-kind').value,
    currency: num('q-cur'), issued: I.value, valid_through: num('q-through'),
    reference: num('q-ref'), breaks: num('q-breaks'), moq: num('q-moq'),
    leadtime: num('q-lead'), sku: num('q-sku'), url: num('q-url'),
    notes: num('q-notes'), unit: U.value,
    revisions: U.value ? '' : num('q-revisions'), confirm: 'yes'};
  const r = await fetch('/api/quote', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  const j = await r.json().catch(()=>({}));
  if(!r.ok){ alert(j.error || 'could not write it'); return; }
  location.href = '/quotes/' + encodeURIComponent(j.name);
}
""" % json.dumps(pn))


def page_fetch_patch(name: str) -> bytes:
    """Confirm what a snapshot contains before writing several hundred files."""
    from . import fetch as fetchmod, vault as vaultmod

    if name not in api.patches():
        return None
    meta = vaultmod.patch_meta(paths.vault_dir() / name)
    snap = vaultmod.snapshot(name)
    every = vaultmod.snapshot(name, all_revs=True)
    older = len(every) - len(snap)
    applied = [p.name for p in vaultmod.patch_dirs()]
    applied = applied[:applied.index(name) + 1]

    default = fetchmod.patch_dest(name)
    try:
        shown = default.relative_to(paths.repo_root()).as_posix()
    except ValueError:
        shown = default.as_posix()

    return _page(f"snapshot {name}", f"""<h1>snapshot at {_esc(name)}</h1>
<p class="note">{_esc(meta.get("created") or "")}
{" &middot; " + _esc(meta.get("note")) if meta.get("note") else ""}</p>
<ul class="stats">
  <li><b>{len(snap)}</b><span>parts</span></li>
  <li><b>{len(applied)}</b><span>patches applied</span></li>
  <li><b>{older}</b><span>superseded revisions</span></li>
</ul>
<p class="note">This writes the working state <b>as of</b> this patch &mdash; it
and every patch before it, not just what this one froze. A patch on its own is a
delta: one revised bracket in a directory is not something you can open.
Filenames are the <b>originals</b>, so SolidWorks resolves them.</p>
<div class="bar">
  <label>into <input id="into" size="42" value="{_esc(shown)}"></label>
  <button class="go" onclick="go()">write it</button>
</div>
<div class="bar">
  <label><input type="checkbox" id="allrevs"{" disabled" if not older else ""}>
  also write the {older} superseded revision(s)</label>
  <span class="note">into <code>superseded/</code>, keeping their versioned
  names &mdash; two revisions of one part cannot both be called
  <code>SC-0250.SLDPRT</code>, which is the whole reason the working set is
  de-versioned</span>
</div>
<p class="note">Files are written read-only: what comes out of a write-once
vault is a historical record, and saving over one produces a file belonging to
no revision.</p>""",
        crumbs=[("/", paths.label()), ("/browse/vault/patches.html", "patches"),
                (None, name)],
        script="""
function go(){
  const all = document.getElementById('allrevs').checked;
  act('/api/fetch-patch',
      {name: %s, into: document.getElementById('into').value.trim(), all_revs: all},
      'Write this snapshot out?');
}
""" % json.dumps(name))


def page_merge(name: str) -> bytes:
    d = paths.build_dir() / name
    if not _inside(paths.build_dir(), d) or not d.is_dir():
        return None

    over = _replacing(d)
    warn = ""
    if over:
        shown = ", ".join(over[:8]) + (f" and {len(over) - 8} more" if len(over) > 8 else "")
        warn = (f'<p class="warn"><b>{len(over)} revision(s) would replace bytes '
                f"already frozen:</b> {_esc(shown)}."
                "<br>Their content moved without a REV bump. SolidWorks rewrites a "
                "document completely on every save, so this is more often a re-save "
                "than a design change. What they replace is kept in the patch that "
                "introduced it, and stays fetchable.</p>")

    return _page(f"merge {name}", f"""<h1>merge {_esc(name)}</h1>
<p class="note">The review is on the build's own page &mdash;
<a href="/browse/{_esc(name)}/">open it</a> and read the <b>Merge</b> tab first.</p>
{warn}
<div class="bar">
  <label>patch name <input id="pname" value="{_esc(name)}"></label>
  <label>note <input id="pnote" size="40" placeholder="what this patch is for"></label>
</div>
<div class="bar">
  <button class="{'danger' if over else 'go'}" onclick="go()">merge</button>
  <span class="note">a note is worth writing &mdash; it is what the patch list
  shows{' , and these replacements are what it explains' if over else ''}</span>
</div>""",
        crumbs=[("/", paths.label()), (f"/browse/{name}/", name), (None, "merge")],
        script="""
const OVER = %s;
function go(){
  const NL = String.fromCharCode(10);
  const note = document.getElementById('pnote').value.trim();
  act('/api/merge', {dir: %s, name: document.getElementById('pname').value,
                     note: note},
      'Merge into the vault?' + NL + NL
      + (OVER ? OVER + ' revision(s) will REPLACE bytes already frozen.' + NL
                + 'What they replace stays in the patch that introduced it.'
              : 'Every revision in this build is new to the vault.'));
}
""" % (len(over), json.dumps(name)))


def page_jobs() -> bytes:
    rows = "".join(
        f'<div class="row"><span class="name"><a href="/jobs/{j.id}">#{j.id} {_esc(j.label)}</a></span>'
        f'<span class="state {j.state}">{j.state}</span>'
        f'<span class="meta">{_esc(j.started_at or j.queued_at)}</span></div>'
        for j in jobs.RUNNER.all()
    ) or '<p class="note">nothing has run yet</p>'
    return _page("jobs", f"<h1>jobs</h1>{rows}", refresh=5,
                 crumbs=[("/", paths.label())], jobs_here=True)


def _job_output(j) -> str:
    """
    Where a finished job's result lives.

    A job page that ends in "done" and stops is a dead end -- the whole reason
    to run one is what it produced, so link forward to it.
    """
    if j.state not in (jobs.DONE, jobs.FAILED):
        return ""
    links = []
    if j.kind == "compile":
        out = Path(j.detail.get("out", ""))
        if out.name:
            # The build, and only the build. A finished compile is not an
            # invitation to merge: the Merge view is reached from the build's
            # own page, after reading it, which is the point of having one
            # place merge is offered from.
            links.append((f"/browse/{out.name}/", f"the {out.name} build"))
    elif j.kind == "merge":
        links.append(("/browse/vault/", "the vault"))
        links.append(("/browse/vault/patches.html", "its patches"))
    elif j.kind == "fetch":
        into = Path(j.detail.get("into", ""))
        if into.is_dir():
            links.append((None, f"materialized into {into}"))
    if not links:
        return ""
    body = " &middot; ".join(
        f'<a href="{u}">{_esc(t)}</a>' if u else f'<span class="note">{_esc(t)}</span>'
        for u, t in links
    )
    return f'<p class="bar">&rarr; {body}</p>'


def page_job(jid: int) -> bytes:
    j = jobs.RUNNER.get(jid)
    if j is None:
        return None
    live = j.state in (jobs.QUEUED, jobs.RUNNING)
    return _page(
        f"job {jid}",
        f"""<p><a href="/jobs">&larr; all jobs</a></p>
<h1>#{j.id} {_esc(j.label)}</h1>
<p><span class="state {j.state}">{j.state}</span>
<span class="note">queued {_esc(j.queued_at)}"""
        + (f" &middot; finished {_esc(j.finished_at)} &middot; rc={j.rc}" if not live else "")
        + f"""</span></p>
{_job_output(j)}
<pre class="log">{_esc(j.log) or "(no output yet)"}</pre>""",
        refresh=3 if live else 0,
        crumbs=[("/", paths.label()), ("/jobs", "jobs"), (None, f"#{j.id}")],
        jobs_here=True,
    )


# -- request handling ------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "slimpdm"

    def log_message(self, fmt, *args):    # quieter than the default
        pass

    def _send(self, body: bytes, code: int = 200, ctype: str = "text/html; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(json.dumps(obj).encode("utf-8"), code, "application/json")

    def _404(self, what="not found"):
        self._send(_page("404", f"<h1>404</h1><p class='note'>{_esc(what)}</p>",
                         crumbs=[("/", paths.label()), (None, "not found")]), 404)

    # -- GET ---------------------------------------------------------------
    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        route = urllib.parse.unquote(p.path)

        if route == "/":
            return self._send(page_index())
        if route == "/jobs":
            return self._send(page_jobs())
        if route.startswith("/jobs/"):
            try:
                page = page_job(int(route.split("/")[2]))
            except (ValueError, IndexError):
                page = None
            return self._send(page) if page else self._404("no such job")
        if route.startswith("/api/jobs"):
            bits = route.split("/")
            if len(bits) > 3 and bits[3]:
                j = jobs.RUNNER.get(int(bits[3]))
                return self._json(j.as_dict(with_log=True)) if j else self._json(
                    {"error": "no such job"}, 404)
            return self._json([j.as_dict() for j in jobs.RUNNER.all()])
        if route.startswith("/spec/"):
            page = page_spec(route[len("/spec/"):])
            return self._send(page) if page else self._404("no such build spec")
        if route.startswith("/cost/"):
            q = urllib.parse.parse_qs(p.query).get("qty", ["1"])[0]
            try:
                qty = max(1.0, float(q))
            except ValueError:
                qty = 1.0
            page = page_cost(route[len("/cost/"):].strip("/"), qty)
            return self._send(page) if page else self._404("not in the vault")
        if route in ("/quotes", "/quotes/"):
            return self._send(page_quotes())
        if route in ("/vendors", "/vendors/") or route.startswith("/vendors/"):
            # The page was `/vendors` for about a week. A bookmark that 404s
            # teaches you nothing about where the thing went.
            self.send_response(303)
            self.send_header("Location",
                             "/quotes" + route[len("/vendors"):].rstrip("/"))
            return self.end_headers()
        if route.startswith("/quote/"):
            page = page_quote_part(route[len("/quote/"):].strip("/"))
            return self._send(page) if page else self._404("no part named")
        if route.startswith("/quotes/"):
            page = page_quote_file(route[len("/quotes/"):].strip("/"))
            return self._send(page) if page else self._404("no such quote file")
        if route.startswith("/fetchpatch/"):
            page = page_fetch_patch(route[len("/fetchpatch/"):].strip("/"))
            return self._send(page) if page else self._404("no such patch")
        if route.startswith("/merge/"):
            page = page_merge(route[len("/merge/"):].strip("/"))
            return self._send(page) if page else self._404("no such build")
        if route.startswith("/regen/"):
            return self._regen(route[len("/regen/"):].strip("/"))
        if route.startswith("/browse/"):
            return self._browse(route[len("/browse/"):])
        if route.startswith("/vault/"):
            return self._vault_blob(route[len("/vault/"):])
        return self._404()

    def _vault_blob(self, rest: str):
        """
        A blob where it actually lies, under `/vault/<patch>/<file>`.

        The pages link artifacts by a path relative to the page --
        `../../vault/<patch>/SC-A001.V6.pdf` -- because on disk `build/vault-site`
        sits two levels under the repo root and that path is the file. Served,
        the same page lives at `/browse/vault/...`, so the browser resolves the
        link to `/vault/...`: a URL nothing answered, and every artifact link on
        every part page 404'd. Serve the vault at the URL the links already name
        rather than rewriting a link that is right on disk.

        Read-only, and guarded: the vault is write-once, and a request must not
        walk out of it.
        """
        root = paths.vault_dir()
        target = root / rest
        if not rest or not _inside(root, target) or not target.is_file():
            return self._404(f"not in the vault: {rest}")
        ctype, _enc = mimetypes.guess_type(str(target))
        self._send(target.read_bytes(), 200,
                   ctype or "application/octet-stream")

    def _regen(self, name: str):
        """
        Force a rebuild of the pages. Normally unnecessary -- `_browse`
        regenerates when the records are newer -- so this is for when you have
        changed something the staleness check cannot see.
        """
        kind = "vault" if name == "vault" else "build"
        src, _ = _site_dir(kind, name)
        if src is None:
            return self._404("nothing to regenerate")
        api.site(str(src))
        self.send_response(303)
        self.send_header("Location", f"/browse/{name}/")
        self.end_headers()

    def _browse(self, rest: str):
        """
        Serve the pages `site` generates. Generated on demand if absent, so the
        browser view and the `slimpdm site` output stay the same thing.
        """
        name, _, tail = rest.partition("/")
        kind = "vault" if name == "vault" else "build"
        src, out = _site_dir(kind, name)
        if src is None or out is None:
            return self._404("no such build")
        index = out / "index.html"
        # **The vault is drawn on demand; a staging build is still written.**
        # For the vault there is nothing to be stale -- the page is rendered
        # from the files as they are when you ask -- so an edit to a quote or a
        # bench time shows up on the next reload with no rebuild at all. A
        # staging directory has no live renderer, and falls back to the old
        # rule: regenerate when the data has moved on, rather than making
        # somebody notice a stale page and press a button.
        with _LOCK:
            if kind == "vault":
                try:
                    html = _live_page(src, out, tail)
                except Exception as exc:
                    # A renderer that throws must not take the browser down
                    # with it: fall through to whatever is on disk and say so
                    # in the log, which is where a traceback is useful.
                    traceback.print_exc()
                    html = None
                if html is not None:
                    data = _with_nav(html.encode("utf-8"), name,
                                     (out / (tail or "index.html")), out)
                    return self._send(data, 200, "text/html; charset=utf-8")
                # Not a page we draw (a thumbnail, an artifact). It still has
                # to EXIST, and the first request after a fresh clone is what
                # writes the ones nobody has generated yet.
                if not index.exists():
                    api.site(str(src))
            elif _stale(src, out):
                api.site(str(src))
        target = (out / tail) if tail else index
        if not _inside(out, target):
            return self._404("outside the served directory")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return self._404(f"no such file: {tail}")
        ctype, _enc = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        if (ctype or "").startswith("text/html"):
            data = _with_nav(data, name, target, out)
        self._send(data, 200, ctype or "application/octet-stream")

    # -- POST --------------------------------------------------------------
    def do_POST(self):
        p = urllib.parse.urlparse(self.path)
        route = urllib.parse.unquote(p.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception as exc:
            return self._json({"error": f"bad request: {exc}"}, 400)

        # Server-side confirmation. The page asks too, but a POST that reaches
        # here without it is refused regardless of what any page did.
        if body.get("confirm") != "yes":
            return self._json({"error": "unconfirmed"}, 403)

        if route == "/api/spec":
            return self._new_spec(body)
        if route.startswith("/spec/"):
            return self._save_spec(route[len("/spec/"):], body)
        if route == "/api/quote-file":
            return self._new_quote_file(body)
        if route == "/api/quote":
            return self._add_quote(body)
        if route.startswith("/quotes/"):
            return self._save_quote(route[len("/quotes/"):].strip("/"), body)
        if route == "/api/compile":
            return self._compile(body)
        if route == "/api/merge":
            return self._merge(body)
        if route == "/api/fetch":
            return self._fetch(body)
        if route == "/api/fetch-patch":
            return self._fetch_patch(body)
        if route == "/api/open":
            return self._open(body)
        if route == "/api/delete-build":
            return self._delete_build(body)
        if route == "/api/delete-spec":
            return self._delete_spec(body)
        return self._json({"error": "no such action"}, 404)

    def _delete_build(self, body: dict):
        """
        Remove a staging directory under `build/`, and nothing else.

        **A build is output, which is what makes this deletable at all.** It is
        copied CAD, staged records and rendered PDFs, every one of them
        reproducible by compiling the spec again -- so the cost of being wrong
        here is an hour of SolidWorks, not a lost drawing. The vault is a
        different kind of thing and there is deliberately no button for it: a
        frozen revision is the one thing in the tree that is supposed to be
        permanent.

        Refused while a job holds the worker. A compile writing into the
        directory being deleted is a half-deleted build and a job that fails
        somewhere unhelpful, and the queue exists precisely so two things are
        never in that directory at once.
        """
        import shutil

        name = (body.get("name") or "").strip()
        # The same whitelist a spec name passes: this becomes a path segment,
        # and a name that could hold a separator would delete by URL.
        if not name or not SPEC_NAME.match(name):
            return self._json({"error": "not a build name"}, 400)
        d = paths.build_dir() / name
        # Re-checked after joining, not just validated before it. `_inside`
        # resolves, so a symlink pointing out of `build/` is caught here too.
        if not _inside(paths.build_dir(), d) or not d.is_dir():
            return self._json({"error": f"no such build: {name}"}, 400)
        if d.resolve() == paths.vault_dir().resolve():
            return self._json({"error": "that is the vault, not a build"}, 400)

        running = jobs.RUNNER.busy()
        if running:
            return self._json(
                {"error": f"#{running.id} {running.label} is running. Deleting a "
                          "build directory out from under a job is how you get a "
                          "half-written one."}, 409)
        with _LOCK:
            try:
                shutil.rmtree(d)
            except OSError as exc:
                # Almost always a file open in SolidWorks or a PDF viewer.
                # Saying which beats "failed".
                return self._json({"error": f"could not delete it: {exc}"}, 500)
        return self._json({"deleted": name})

    def _delete_spec(self, body: dict):
        """
        Remove one build spec. The CAD it names is not touched.

        Guarded by `api.is_spec` rather than by the filename: a spec is a spec
        because of what is in it, which is the rule the front page lists them
        by, and the two must agree or this deletes a file that was never
        offered. That check also means this cannot be pointed at an arbitrary
        YAML -- `slimpdm.config.json`, an export index, a record in the vault --
        because none of those has a `sources:` list.
        """
        rel = (body.get("path") or "").strip()
        if not rel:
            return self._json({"error": "no path"}, 400)
        path = paths.repo_root() / rel
        if not _inside(paths.repo_root(), path) or not path.is_file():
            return self._json({"error": f"no such file: {rel}"}, 400)
        if not api.is_spec(path):
            return self._json(
                {"error": f"{rel} is not a build spec -- it has no `sources:` "
                          "list, and this only deletes files that do"}, 400)
        try:
            path.unlink()
        except OSError as exc:
            return self._json({"error": f"could not delete it: {exc}"}, 500)
        return self._json({"deleted": rel})

    def _open(self, body: dict):
        """
        Open a document's working copy in whatever the shell opens it with.

        **Not queued.** A key that takes effect when the compile ahead of it
        finishes is not a key, it is a surprise three hours later. So it runs
        now or not at all -- and while the worker holds SolidWorks it is not
        at all: there is one seat, and a document opened behind a running
        compile resolves references for it, which is the wrong-geometry hazard
        the queue exists to prevent (design doc 5.1).

        It is also the one action here that writes nothing. The confirmation
        token is still required, because `do_POST` requires it of everything
        and an exception is how that stops being true; the browser does not
        also stop and ask, because a hotkey that opens a modal every time is a
        hotkey nobody presses twice.
        """
        running = jobs.RUNNER.busy()
        if running:
            return self._json(
                {"error": f"#{running.id} {running.label} has SolidWorks. Opening a "
                          "document now would change what that build resolves."}, 409)
        try:
            target = api.open_working(body.get("name") or "",
                                      choose=body.get("choose") or "")
        except api.Ambiguous as exc:
            # 300, and a list -- not an error. Two generations holding one
            # filename is the ordinary state of a tree that has shipped, so
            # the answer is a question. Caught before `Refused`, which it
            # subclasses.
            return self._json({"error": str(exc), "name": exc.name,
                               "choose": _candidates(exc.candidates)}, 300)
        except api.Refused as exc:
            return self._json({"error": str(exc)}, 400)
        except OSError as exc:
            # No association for .SLDPRT, or the file went away between the
            # search and the open. Either way it is the shell's answer, and
            # saying it beats "failed".
            return self._json({"error": str(exc)}, 500)
        return self._json({"opened": api.rel(target)})

    def _new_spec(self, body: dict):
        """
        Create a build spec and hand back its path; the page then opens it for
        editing. Deliberately does NOT compile -- naming a release and running
        an hour of SolidWorks are separate decisions.
        """
        import yaml

        name = (body.get("name") or "").strip()
        if not name or not SPEC_NAME.match(name):
            return self._json(
                {"error": "the name must be letters, digits, dot, dash or "
                          "underscore -- it becomes both the filename and the "
                          "release name"}, 400)

        d = (body.get("dir") or "").strip()
        # Only a directory the front page actually offered. `dir` arrives from
        # a form field, and joining it unchecked would write a spec anywhere.
        if d not in {name_ for name_, _ in _cad_dirs()}:
            return self._json({"error": f"not a CAD directory: {d}"}, 400)
        parent = paths.repo_root() / d

        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return self._json({"error": "no spec text"}, 400)
        try:
            data = yaml.safe_load(text)
            if not isinstance(data, dict):
                raise ValueError("a build spec is a mapping with a `sources:` list")
            sources = data.get("sources")
            if isinstance(sources, str):
                sources = [sources]
            if not sources or not isinstance(sources, list):
                raise ValueError("`sources:` must be a non-empty list of CAD files")
        except Exception as exc:
            return self._json({"error": f"not valid: {exc}"}, 400)

        # Report the ones that are not there instead of writing a spec that
        # fails an hour into a compile. Named relative to the spec, per spec.py.
        missing = [s for s in sources if not (parent / str(s)).exists()]
        if missing:
            return self._json(
                {"error": f"not in {d}/: {', '.join(str(m) for m in missing[:5])}"
                          + (f" (+{len(missing) - 5} more)" if len(missing) > 5 else "")},
                400)

        path = parent / f"{name}.build.yaml"
        if path.exists():
            return self._json({"error": f"{d}/{path.name} already exists"}, 409)

        # The text as typed, not a re-dump of the parse: comments and ordering
        # are the author's, and a spec that comes back reformatted the moment
        # it is created teaches you not to bother writing any.
        path.write_text(text if text.endswith("\n") else text + "\n",
                        encoding="utf-8", newline="\n")
        return self._json({"path": _relspec(path)})

    def _save_spec(self, rel: str, body: dict):
        path = paths.repo_root() / rel
        if not _inside(paths.repo_root(), path) or path.suffix.lower() not in (".yaml", ".yml"):
            return self._json({"error": "not a build spec"}, 400)
        text = body.get("text")
        if not isinstance(text, str):
            return self._json({"error": "no text"}, 400)
        # Parse BEFORE writing: a spec that will not load is one that cannot be
        # run, and saving it would leave the tree in that state silently.
        import yaml

        try:
            data = yaml.safe_load(text)
            if not isinstance(data, dict) or not data.get("sources"):
                raise ValueError("a build spec needs a `sources:` list")
        except Exception as exc:
            return self._json({"error": f"not valid: {exc}"}, 400)
        path.write_text(text, encoding="utf-8", newline="\n")
        return self._json({"ok": True})

    def _new_quote_file(self, body: dict):
        """
        Create a quote file. Refuses to overwrite one that exists.

        **A new quote never replaces an old one**, which is the whole shape of
        this directory: one vendor quoting the same part twice is two files
        with two dates, and the newer one wins by being newer. Silently writing
        over the January file would destroy the record that made that work.
        """
        from . import quotes as quotesmod

        name = (body.get("name") or "").strip()
        # A bare `.yaml` is the common slip -- typing the vendor and forgetting
        # the suffix -- so say which suffixes exist rather than "bad name".
        if not name.lower().endswith(quotesmod.SUFFIXES):
            name += ".yaml"
        path = _quote_path(name)
        if path is None:
            return self._json(
                {"error": "the filename must be letters, digits, dot, dash or "
                          "underscore, ending in "
                          + " / ".join(quotesmod.SUFFIXES)
                          + " -- it is a file inside quotes/, not a path"}, 400)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return self._json({"error": "no quote text"}, 400)
        if path.exists():
            return self._json(
                {"error": f"quotes/{name} already exists. A second quote from "
                          "the same vendor is a second file -- name it for the "
                          "day it was issued."}, 409)
        problems = quotesmod.read_quotes(text, name)[2]
        if problems:
            return self._json({"error": problems[0]}, 400)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if text.endswith("\n") else text + "\n",
                        encoding="utf-8", newline="\n")
        return self._json({"name": name})

    def _add_quote(self, body: dict):
        """
        Write one priced part: a new quote file, or a part added to one.

        Validated by loading what it wrote before it writes it -- the form
        composes text, `quotes.read_quotes` reads it back, and only text that
        prices the part reaches the disk. So a field this does not understand
        cannot produce a file that looks saved and quietly prices nothing.

        Appending is a TEXT append, comments and order untouched, and it is
        checked rather than trusted: if the file's `parts:` block is not where
        the appended lines would land, the result will not contain the part and
        this refuses instead of silently attaching it to some other key.
        """
        from . import quotes as quotesmod

        pn = (body.get("pn") or "").strip()
        if not pn:
            return self._json({"error": "which part is this a quote for?"}, 400)

        try:
            breaks = _parse_breaks(body.get("breaks") or "")
            fields = {
                "pn": pn,
                "breaks": breaks,
                "moq": _num(body.get("moq"), "moq", default=1.0),
                "leadtime": _lead_field(body.get("leadtime")),
                "sku": (body.get("sku") or "").strip(),
                "url": (body.get("url") or "").strip(),
                "notes": (body.get("notes") or "").strip(),
                "revisions": _parse_revisions(body.get("revisions") or ""),
                # Validated by the loader's own normalizer, so the form cannot
                # accept a unit the file format will not.
                "unit": quotesmod._norm_unit(body.get("unit"), pn),
            }
        except ValueError as exc:
            return self._json({"error": str(exc)}, 400)

        into = (body.get("file") or "").strip()
        as_new = bool(body.get("as_new")) and bool(into)
        # The revision belongs to the line, so it is required on every path
        # here -- a part added to a quote that already exists still has to say
        # which drawing this price was for. A stock line is the exception and
        # the only one: it prices material by the length, which was never a
        # price for one of our drawings. It must not claim both.
        if fields["unit"] and fields["revisions"]:
            return self._json(
                {"error": f"this is priced by the {fields['unit']}, so it names "
                          "no revision -- the metal is the same metal whatever "
                          "revision the cut is on. Clear the rev, or clear the "
                          "per-length unit and quote this as a part you buy by "
                          "the piece."}, 400)
        if not fields["unit"] and not fields["revisions"]:
            return self._json(
                {"error": "which revision is this a price for? Every part in a "
                          "quote says -- there is no 'any revision', because a "
                          "revision was bumped for a reason and a price from "
                          "before it needs confirming."}, 400)
        want_quotes = 1     # how many quotes the file should hold afterwards
        if into:
            path = _quote_path(into)
            if path is None or not path.is_file():
                return self._json({"error": f"no such quote file: {into}"}, 400)
            old = path.read_text(encoding="utf-8")
            before, had_lots, probs = quotesmod.read_quotes(old, path.name)
            if probs:
                return self._json(
                    {"error": f"{path.name} does not load as it stands, so "
                              f"nothing was added -- {probs[0]}"}, 400)
            had = _quotes_in(before, had_lots)
            want_quotes = len(had) + (1 if as_new else 0)
            if as_new:
                # A new quote in an existing file states everything about
                # itself, including its vendor -- the file it lands in tells
                # you nothing. Where the form left the vendor blank, the file's
                # last quote is the sensible reading of "the same people".
                fields.update(
                    vendor=((body.get("vendor") or "").strip()
                            or (had[-1][0].vendor if had else "")),
                    kind=(body.get("kind") or "manual").strip().lower(),
                    issued=(body.get("issued") or "").strip(),
                    valid_through=(body.get("valid_through") or "").strip(),
                    reference=(body.get("reference") or "").strip(),
                    currency=((body.get("currency") or "").strip().upper()
                              or (had[-1][0].currency if had else "USD")),
                )
                if not fields["vendor"]:
                    return self._json({"error": "a quote needs a vendor"}, 400)
                text = _append_quote(old, fields)
            else:
                # Into the LAST quote in the file: the one you just wrote, which
                # is what "the same email quoted these too" means. An earlier
                # quote in the file is a closed document, and adding a part to
                # it now would be claiming it said something it did not.
                last = had[-1][0] if had else None
                if last is not None and any(
                        o.pn == pn for o in had[-1][1]):
                    return self._json(
                        {"error": f"{last.where} already prices {pn}. A vendor "
                                  "quoting it again is a NEW quote -- tick 'as a "
                                  "new quote in that file', and the newer one "
                                  "wins by being newer."}, 409)
                text = (old if old.endswith("\n") else old + "\n") + _part_block(
                    fields, indent=_parts_indent(old))
        else:
            vendor = (body.get("vendor") or "").strip()
            if not vendor:
                return self._json({"error": "a quote needs a vendor"}, 400)
            issued = (body.get("issued") or "").strip()
            fields.update(
                vendor=vendor,
                kind=(body.get("kind") or "manual").strip().lower(),
                currency=(body.get("currency") or "USD").strip().upper() or "USD",
                issued=issued,
                valid_through=(body.get("valid_through") or "").strip(),
                reference=(body.get("reference") or "").strip(),
            )
            text = _quote_doc(fields)
            # Named for the vendor and the day, because that is what tells two
            # quotes from one vendor apart -- the same thing the shape is for.
            stem = re.sub(r"[^a-z0-9]+", "-", vendor.lower()).strip("-") or "vendor"
            path = _quote_path(f"{stem}-{issued or 'undated'}.yaml")
            if path is None:
                return self._json({"error": f"{vendor!r} does not make a usable "
                                            "filename -- name the file yourself "
                                            "from the quotes page"}, 400)
            if path.exists():
                return self._json(
                    {"error": f"quotes/{path.name} already exists. If it is the "
                              "same quote, add the part into it; if it is a new "
                              "one, it needs its own date."}, 409)

        # **Read back what would be written, before writing it.** The append is
        # text, so the only honest test of where it landed is the loader's own
        # answer: the file must hold the number of quotes expected, and the
        # part must be in the one it was meant for. Anything else -- a `parts:`
        # block that is not at the end, a `quotes:` list somewhere unexpected
        # -- fails here with the file untouched.
        found, new_lots, probs = quotesmod.read_quotes(text, path.name)
        landed = [o for o in found if o.pn == pn and o.quote.pos == want_quotes]
        if probs or not landed or len(_quotes_in(found, new_lots)) != want_quotes:
            if probs:
                why = probs[0]
            elif into:
                why = (f"{path.name} does not end where the new lines would go "
                       f"-- its last quote's `parts:` is not last in the file, so "
                       f"{pn} would land under the wrong key. Open it and add the "
                       "part there.")
            else:
                why = f"the result does not price {pn}"
            return self._json({"error": f"nothing written -- {why}"}, 400)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return self._json({"name": path.name, "parts": len(found)})

    def _save_quote(self, name: str, body: dict):
        """
        Overwrite a quote file, but only with something that loads.

        Validated by `quotes.read_quotes` -- the same function `load` uses, not
        a second reading of the same rules. A file saved here and rejected at
        costing time would be the worst of both: the page said fine, and the
        part quietly has no price.

        The text as typed is what lands. Re-dumping the parse would strip the
        comments and reorder the keys of a document somebody copied out of an
        email, and a file that comes back rearranged every time you touch it
        teaches you to stop editing it here.
        """
        from . import quotes as quotesmod

        path = _quote_path(name)
        if path is None or not path.is_file():
            return self._json({"error": "not a quote file in quotes/"}, 400)
        text = body.get("text")
        if not isinstance(text, str):
            return self._json({"error": "no text"}, 400)
        found, sets, problems = quotesmod.read_quotes(text, name)
        if problems:
            return self._json(
                {"error": "not saved -- " + problems[0]
                          + (f" (+{len(problems) - 1} more)" if len(problems) > 1 else "")},
                400)
        if not found and not sets:
            return self._json(
                {"error": "not saved -- this prices nothing: `parts:` needs at "
                          "least one part number with a `breaks:` list, or "
                          "`lots:` a set with `contents:` and `breaks:`"}, 400)
        path.write_text(text if text.endswith("\n") else text + "\n",
                        encoding="utf-8", newline="\n")
        return self._json({"ok": True, "parts": len(found), "lots": len(sets)})

    def _compile(self, body: dict):
        targets = body.get("targets") or ([body["spec"]] if body.get("spec") else None)
        if not targets:
            return self._json({"error": "nothing to compile"}, 400)
        try:
            sources, out, s = api.resolve_targets(targets, body.get("out"))
        except Exception as exc:
            return self._json({"error": str(exc)}, 400)
        # Initials go into RELEASED BY on every drawing PDF, so they are a
        # claim about who released it. Required here, not merely asked for by
        # the page: a build run from a browser is a release, and an unsigned
        # one is the thing this field exists to prevent. The CLI can still omit
        # them, which is how a historical revision is re-rendered.
        stamp = (body.get("released_by") or "").strip().upper()[:8]
        if not stamp:
            return self._json(
                {"error": "initials are required to run a release. To re-render "
                          "a historical revision unsigned, use the command line "
                          "without --released-by."}, 400)
        # Validated before the job is queued, so a bad date fails in the form
        # rather than an hour into a compile.
        try:
            marks = titleblock.Stamp.build(by=stamp, on=body.get("released_date") or "",
                                           watermark=body.get("watermark") or "")
        except ValueError as exc:
            return self._json({"error": str(exc)}, 400)

        label = f"compile {s.name if s else Path(out).name}"
        job = jobs.RUNNER.submit(
            "compile", label,
            lambda: api.compile(targets=targets, out=body.get("out"),
                                stamp=marks.by, released_date=marks.on,
                                watermark=marks.watermark,
                                recover_released=bool(body.get("recover_released"))),
            {"targets": targets, "out": str(out), "stamp": marks.describe()},
        )
        return self._json({"job": job.id})

    def _merge(self, body: dict):
        name = body.get("dir") or ""
        d = paths.build_dir() / name
        if not _inside(paths.build_dir(), d) or not d.is_dir():
            return self._json({"error": "no such build"}, 400)
        note = (body.get("note") or "").strip()
        over = len(_replacing(d))
        job = jobs.RUNNER.submit(
            "merge", f"merge {name}" + (f" ({over} replaced)" if over else ""),
            lambda: api.merge(str(d), note=note,
                              patch_name=body.get("name") or name,
                              select=body.get("select") or ""),
            {"dir": name, "note": note, "replacing": over},
        )
        return self._json({"job": job.id})

    def _fetch_patch(self, body: dict):
        name = (body.get("name") or "").strip()
        if name not in api.patches():
            return self._json({"error": f"no such patch: {name}"}, 400)
        into = (body.get("into") or "").strip()
        all_revs = bool(body.get("all_revs"))
        job = jobs.RUNNER.submit(
            "fetch-patch", f"snapshot at {name}",
            lambda: api.fetch_patch(name, into, all_revs=all_revs),
            {"name": name, "into": into or str(_patch_dest(name)),
             "all_revs": all_revs},
        )
        return self._json({"job": job.id})

    def _fetch(self, body: dict):
        target = (body.get("target") or "").strip()
        if not target:
            return self._json({"error": "no revision named"}, 400)
        into = body.get("into") or str(paths.build_dir() / f"fetch-{target}")
        job = jobs.RUNNER.submit(
            "fetch", f"fetch {target}",
            lambda: api.fetch(target, into),
            {"target": target, "into": into},
        )
        return self._json({"job": job.id})


def run(host: str = "127.0.0.1", port: int = DEFAULT_PORT,
        open_browser: bool = True) -> int:
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"slimpdm server on {url}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("  WARNING: bound beyond this machine. Anything that can reach this")
        print("  port can compile, merge and fetch. There is no authentication.")
    print("  the CLI is unaffected; this drives the same functions")
    print("  ctrl-c to stop")
    if open_browser:
        # After the socket is listening, so the first request cannot race the
        # server into existence. In a thread because webbrowser.open blocks on
        # some Windows setups while it hands off.
        import threading as _t
        import webbrowser

        _t.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()
    return 0
