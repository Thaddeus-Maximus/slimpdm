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
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import api, jobs, paths, site as _site, spec as specmod, store, titleblock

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


def _stale(src: Path, out: Path) -> bool:
    """
    Do the pages need regenerating?

    True when `index.html` is missing, or older than anything baked into it:
    the records, the quotes, the project's colors, or the renderer itself.
    That last one matters more than it sounds -- without it, every page written
    before a change to `site.py` keeps being served, and the fix looks like it
    did not work. The same goes for every other input here: whatever is not on
    this list is a thing you can edit and watch the browser ignore.

    Records only -- not artifacts. A STEP is regenerated on every compile with
    different bytes (DECISIONS.md 14.6), so comparing against those would mean
    rebuilding the pages every time regardless of whether anything changed.
    """
    index = out / "index.html"
    if not index.exists():
        return True
    try:
        page = index.stat().st_mtime
    except OSError:
        return True
    if Path(__file__).with_name("site.py").stat().st_mtime > page:
        return True
    # The project's colors are baked INTO each generated file, so editing the
    # config has to invalidate them too. Without this the server's own pages
    # pick up a new accent immediately and every browsed vault page keeps the
    # old one -- which reads as "the setting does not work".
    from . import config as configmod

    for cfg in configmod.present():
        try:
            if cfg.stat().st_mtime > page:
                return True
        except OSError:
            continue
    # Quotes are baked in as well -- the Quotes table on every part page, and
    # the buy/from/lead/quotes columns in the index -- so editing a price has
    # to invalidate the pages for exactly the reason editing the config does.
    # This is the one that actually bit: `quotes/` is read fresh everywhere
    # else, so a part page went on showing an offer that had been moved to
    # another part number and only the generated view disagreed with the files.
    from . import quotes as quotesmod

    for f in quotesmod.quote_files():
        try:
            if f.stat().st_mtime > page:
                return True
        except OSError:
            continue
    for p in src.rglob("*.yaml"):
        try:
            if p.stat().st_mtime > page:
                return True
        except OSError:
            continue
    return False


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
        f'<a class="btn" href="/regen/{_esc(b.name)}/">rebuild pages</a></div>'
        for b in api.builds()
    ) or '<p class="note">nothing compiled yet</p>'

    specs = "".join(
        f'<div class="row"><span class="name"><a href="/spec/{_esc(_relspec(p))}">'
        f"{_esc(_relspec(p))}</a></span>"
        f'<span class="meta">{len(_spec_sources(p))} sources</span>'
        f'<a class="btn" href="/spec/{_esc(_relspec(p))}">edit &amp; run</a></div>'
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
  <span class="note">required &mdash; goes into RELEASED BY and DRAWN BY</span>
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
</div>""", crumbs=[("/", paths.label()), (None, Path(rel).parent.name), (None, Path(rel).name)],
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
        node, c, offers, problems = api.price(pn, None, qty)
    except api.Refused as exc:
        return None
    cur = quotesmod.currency_of(offers)
    lines, grand = c.lines, c.total
    priced = [ln for ln in lines if ln.total is not None]

    def money(v):
        return "&mdash;" if v is None else (f"{v:,.2f} {cur}" if cur else f"{v:,.2f}")

    rows = "".join(
        f'<tr><td class="pn">{_esc(ln.label)}</td><td class="num">{ln.qty:g}</td>'
        f'<td class="num">{"" if ln.bought is None else format(ln.bought, "g")}</td>'
        f'<td class="num">{"" if ln.each is None else format(ln.each, ".4f")}</td>'
        f'<td class="num">{money(ln.total)}</td>'
        f'<td>{(_esc(ln.offer.lead) or "&mdash;") if ln.offer else ""}</td>'
        f"<td>{_esc(ln.offer.vendor) if ln.offer else ''}</td>"
        f"<td>{_esc(ln.offer.sku) if ln.offer else ''}</td>"
        f'<td class="note">{_esc(ln.offer.quote.describe()) if ln.offer else ""}</td>'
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
    weight = rollupmod.total(node)

    return _page(f"cost {pn}", f"""<h1>{_esc(pn)} &times; {qty:g}</h1>
<div class="bar">
  <label>build quantity <input id="q" type="number" min="1" step="1" value="{qty:g}"></label>
  <button class="go" onclick="go()">recost</button>
  <span class="note">price breaks and minimum order quantities mean this does
  not scale linearly</span>
</div>
{probs}{gap}
<ul class="stats">
  <li><b>{money(grand)}</b><span>priced parts</span></li>
  <li><b>{len(priced)}/{len(lines)}</b><span>parts priced</span></li>
  <li><b>{_esc(c.lead) or "&mdash;"}</b><span>longest lead</span></li>
  <li><b>{"&mdash;" if weight is None else format(weight * qty, ".1f")}</b><span>lb total</span></li>
</ul>
{sched}
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>need</th><th>buy</th><th>each</th><th>cost</th><th>lead</th>
<th>vendor</th><th>sku</th><th>quote</th><th></th>
</tr></thead><tbody>{rows}</tbody></table></div>
<p class="note">Only leaf parts are priced &mdash; a subassembly is made, not
bought, and pricing it as well as its contents would double every figure. Vendor
files live in <code>quotes/</code> and are read fresh on every request; they are
not in the vault, because a price is not a revision.</p>""",
        crumbs=[("/", paths.label()), ("/browse/vault/", "vault"), (None, f"cost {pn}")],
        script="""
function go(){
  const q = document.getElementById('q').value || '1';
  location.href = '/cost/' + %s + '?qty=' + encodeURIComponent(q);
}
document.getElementById('q').addEventListener('keydown', e => {
  if(e.key === 'Enter'){ e.preventDefault(); go(); }
});
""" % json.dumps(pn))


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


def _quotes_in(offers: list) -> list:
    """
    [(Quote, [Offer, ...])] for a file's offers, in the order they are written.

    `read_quotes` returns a flat list of offers because that is what pricing
    wants; a page wants the documents back. Grouped on the quote's position in
    the file rather than on the quote itself, since two quotes in one file can
    agree on every field and still be two quotes.
    """
    out: dict = {}
    for o in offers:
        out.setdefault(o.quote.pos, (o.quote, []))[1].append(o)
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
    problems, offers = [], {}
    rows, livecount = [], 0
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"{f.name}: unreadable -- {exc}")
            continue
        found, probs = quotesmod.read_quotes(text, f.name)
        problems.extend(probs)
        for o in found:
            offers.setdefault(o.pn, []).append(o)
        href = f"/quotes/{urllib.parse.quote(f.name)}"
        if not found:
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
        for q, parts in _quotes_in(found):
            label, cls = _quote_status(q, day)
            livecount += 1 if q.live_on(day) else 0
            slow = quotesmod.slowest(parts)
            lead = _esc(slow.lead) if slow is not None else "&mdash;"
            rows.append(
                f'<tr><td class="pn"><a href="{href}">{_esc(q.where)}</a></td>'
                f"<td>{_esc(q.vendor)}</td>"
                f'<td><span class="flag">{_esc(q.kind)}</span></td>'
                f'<td class="num">{_esc(q.issued or "?")} &rarr; '
                f'{_esc(q.valid_through) if q.valid_through else "no end"}</td>'
                f'<td class="{"warn-t" if cls else ""}">{label}</td>'
                f'<td class="num">{len(parts)}</td>'
                f'<td class="num">{lead}</td>'
                f'<td class="note">{_esc(q.reference)}</td></tr>')

    # **A vendor is not a record here, it is a roll-up.** The unit is the
    # quote, so there is nothing to store or edit about OSHCUT itself -- what
    # you can honestly say about a vendor is what its quotes say: how many, the
    # latest one, what it sells you and how long it takes. Derived on the way
    # past rather than kept in a file, because a vendor list maintained by hand
    # is a list that disagrees with the quotes within a month.
    vend: dict = {}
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
        for o in quotesmod.sort_offers(offers, pn, None, day).live:
            vend[o.vendor]["live"] += 1

    vrows = "".join(
        f'<tr><td class="pn">{_esc(name)}</td>'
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
    prows = []
    for pn in sorted(offers):
        s = quotesmod.sort_offers(offers, pn, None, day)
        live = s.live
        cheap = min((p for o in live for _q, p in o.breaks), default=None)
        quick = quotesmod.soonest(live)
        cur = live[0].currency if live else ""
        why = "" if live else ("every quote expired" if s.expired else
                               "not live today")
        prows.append(
            f'<tr><td class="pn">{_pn_link(pn, vault)}</td>'
            f'<td class="num">{len(offers[pn])}</td>'
            f'<td>{_esc(", ".join(sorted({o.vendor for o in live})))}</td>'
            f'<td class="num">{"&mdash;" if cheap is None else f"{cheap:,.4g} {_esc(cur)}"}</td>'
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
    missing = sorted(pn for pn, (_rev, is_asm) in vault.items()
                     if not is_asm and pn not in offers)
    mrows = "".join(
        f'<tr><td class="pn">{_pn_link(pn, vault)}</td>'
        f'<td class="num">V{_esc(vault[pn][0])}</td>'
        f'<td class="num"><a href="/quote/{urllib.parse.quote(pn)}">quote it'
        "</a></td></tr>"
        for pn in missing
    )
    nleaf = sum(1 for _pn, (_r, a) in vault.items() if not a)
    unquoted = (f"""<h2>Not quoted</h2>
<p class="note">{len(missing)} of {nleaf} purchased part(s) in the vault have no
quote on file at all &mdash; not an expired one, not one for another revision:
nothing. They are why a total is a lower bound, and they are the one thing a
directory of quotes cannot show you from the inside. Assemblies are not counted;
they are made, not bought.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>latest</th><th></th>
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
  <li><b>{len(offers)}</b><span>parts quoted</span></li>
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
the quotes are the thing that is true.</p>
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
expired quote is not a cheap quote.</p>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>quotes</th><th>vendors, live</th><th>from</th><th>soonest</th>
<th></th></tr></thead><tbody>{"".join(prows)}</tbody></table></div>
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
    found, probs = quotesmod.read_quotes(text, name)
    day = date.today()

    groups = _quotes_in(found)
    vault = api.vault_parts()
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
    for q, parts in groups:
        label, cls = _quote_status(q, day)
        title = (f'<p class="{"changed" if cls else "same"}">'
                 f"<b>{_esc(q.where)}</b> &middot; {_esc(q.vendor)} &middot; "
                 f"{_esc(q.describe())} &middot; {len(parts)} part(s) &middot; "
                 f"<b>{label}</b> on {_esc(day)}"
                 + (f" &middot; quote lead {_esc(q.leadtime)}"
                    if q.leadtime else "") + "</p>")
        prows = "".join(
            f'<tr><td class="pn">{_pn_link(o.pn, vault)}</td>'
            + (f'<td><a href="{_esc(o.url)}">{_esc(o.sku or "link")}</a></td>'
               if o.url else f"<td>{_esc(o.sku)}</td>")
            + f'<td class="num">{o.moq:g}</td>'
            f"<td>{_lead_read(o)}</td>"
            f'<td class="num">{_esc(o.supplies)}</td>'
            f'<td>{_esc(", ".join(f"{qy:g}+ @ {p:,.4g}" for qy, p in o.breaks))}</td>'
            f'<td class="num">{"&mdash;" if o.ready_by(day) is None else _esc(o.ready_by(day))}</td>'
            f'<td class="note">{_esc(o.notes)}</td>'
            "</tr>"
            for o in parts
        )
        blocks.append(f"""{title}
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>sku</th><th>moq</th><th>lead</th><th>supplies</th>
<th>price breaks</th><th>here by, if ordered today</th><th>notes</th>
</tr></thead><tbody>{prows}</tbody></table></div>""")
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
    # without it is reading a number for an unknown drawing.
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
    offers, _problems = quotesmod.load()
    day = date.today()
    s = quotesmod.sort_offers(offers, pn, None, day)

    have = "".join(
        f'<tr><td>{_esc(o.vendor)}</td><td>{_esc(o.sku)}</td>'
        f"<td>{_esc(o.quote.describe())}</td>"
        f"<td>{_lead_read(o)}</td>"
        f'<td>{_esc(", ".join(f"{q:g}+ @ {p:,.4g}" for q, p in o.breaks))}</td>'
        f'<td class="note">{_esc(o.notes)}</td>'
        f'<td class="note"><a href="/quotes/{urllib.parse.quote(o.source)}">'
        f"{_esc(o.quote.where)}</a></td></tr>"
        for o in s.live + s.expired + s.superseded
    )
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
    if pn in vault:
        rev, is_asm = vault[pn]
        known = (f'<p class="note"><a href="/browse/vault/'
                 f'{urllib.parse.quote(pn)}.html">{_esc(pn)}</a> is in the vault '
                 f"at V{_esc(rev)}"
                 + (" &mdash; and it is an <b>assembly</b>, which is made rather "
                    "than bought. Quoting it is a real thing to do for a bought "
                    "subassembly, and a mistake otherwise." if is_asm else "")
                 + ".</p>")
    else:
        known = ('<p class="changed">No part with this number is in the vault. '
                 "That is fine for something you buy but have never modelled "
                 "&mdash; and it is what a typo looks like too.</p>")

    return _page(f"quote {pn}", f"""<h1>quote {_esc(pn)}</h1>
{known}
<p class="note">Each file in <code>quotes/</code> is a list of quotes. This
writes one &mdash; it never edits a price that is already there, because a
vendor requoting a part is a new quote and the newest one for that SKU is what
prices a build.</p>
{have_html}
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
  <label>price breaks <input id="q-breaks" size="30" placeholder="1 @ 3.39, 25 @ 2.85"></label>
  <span class="note">quantity @ each, cheapest breaks last. A break is a floor:
  <code>25 @ 2.85</code> means 25 or more at 2.85, and below the lowest
  quantity nothing is priced at all</span>
</div>
<div class="bar">
  <label>moq <input id="q-moq" size="4" value="1"></label>
  <label>sku <input id="q-sku" size="14" placeholder="the vendor's number"></label>
  <label>rev <input id="q-revisions" size="8" placeholder="V5"></label>
  <span class="note"><b>required</b> &mdash; the revision of this part the price
  is for, on the part rather than on the quote because one email prices
  different parts at different revisions. There is no "any": a revision was
  bumped for a reason, so a price from before it needs confirming rather than
  quietly carrying over</span>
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

async function addQuote(){
  const num = id => document.getElementById(id).value.trim();
  const body = {
    pn: %s, file: F.value, as_new: !!(F.value && NEW.checked),
    vendor: V.value, kind: document.getElementById('q-kind').value,
    currency: num('q-cur'), issued: I.value, valid_through: num('q-through'),
    reference: num('q-ref'), breaks: num('q-breaks'), moq: num('q-moq'),
    leadtime: num('q-lead'), sku: num('q-sku'), url: num('q-url'),
    notes: num('q-notes'), revisions: num('q-revisions'), confirm: 'yes'};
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
        return self._404()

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
        # Regenerate when the data has moved on, rather than making someone
        # notice a stale page and press a button. A merge changes what the
        # vault holds; `--derive-only` adds artifacts to a build; editing
        # site.py invalidates every page ever written.
        with _LOCK:
            if _stale(src, out):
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
        return self._json({"error": "no such action"}, 404)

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
        problems = quotesmod.read_quotes(text, name)[1]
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
            }
        except ValueError as exc:
            return self._json({"error": str(exc)}, 400)

        into = (body.get("file") or "").strip()
        as_new = bool(body.get("as_new")) and bool(into)
        # The revision belongs to the line, so it is required on every path
        # here -- a part added to a quote that already exists still has to say
        # which drawing this price was for.
        if not fields["revisions"]:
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
            before, probs = quotesmod.read_quotes(old, path.name)
            if probs:
                return self._json(
                    {"error": f"{path.name} does not load as it stands, so "
                              f"nothing was added -- {probs[0]}"}, 400)
            had = _quotes_in(before)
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
        found, probs = quotesmod.read_quotes(text, path.name)
        landed = [o for o in found if o.pn == pn and o.quote.pos == want_quotes]
        if probs or not landed or len(_quotes_in(found)) != want_quotes:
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
        found, problems = quotesmod.read_quotes(text, name)
        if problems:
            return self._json(
                {"error": "not saved -- " + problems[0]
                          + (f" (+{len(problems) - 1} more)" if len(problems) > 1 else "")},
                400)
        if not found:
            return self._json(
                {"error": "not saved -- this prices nothing: `parts:` needs at "
                          "least one part number with a `breaks:` list"}, 400)
        path.write_text(text if text.endswith("\n") else text + "\n",
                        encoding="utf-8", newline="\n")
        return self._json({"ok": True, "parts": len(found)})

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
