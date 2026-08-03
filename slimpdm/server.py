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

# What a new spec starts as. The `sources:` key is already there because it is
# the only required one, and an empty textarea makes you go and look up what a
# build spec is shaped like.
NEW_SPEC_YAML = """sources:
  - <put your sources here>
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

    True when `index.html` is missing, older than any record it was built from,
    or older than the renderer itself. That last one matters more than it
    sounds: without it, every page written before a change to `site.py` keeps
    being served, and the fix looks like it did not work.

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
    from . import rollup as rollupmod, vendors as vendorsmod

    try:
        node, lines, grand, unpriced, offers, problems = api.price(pn, None, qty)
    except api.Refused as exc:
        return None
    cur = vendorsmod.currency_of(offers)
    priced = [ln for ln in lines if ln.total is not None]

    def money(v):
        return "&mdash;" if v is None else (f"{v:,.2f} {cur}" if cur else f"{v:,.2f}")

    rows = "".join(
        f'<tr><td class="pn">{_esc(ln.pn)}</td><td class="num">{ln.qty:g}</td>'
        f'<td class="num">{"" if ln.bought is None else format(ln.bought, "g")}</td>'
        f'<td class="num">{"" if ln.each is None else format(ln.each, ".4f")}</td>'
        f'<td class="num">{money(ln.total)}</td>'
        f"<td>{_esc(ln.offer.vendor) if ln.offer else ''}</td>"
        f"<td>{_esc(ln.offer.sku) if ln.offer else ''}</td></tr>"
        for ln in lines
    )
    probs = "".join(f'<p class="warn">vendors: {_esc(x)}</p>' for x in problems)
    gap = ""
    if unpriced:
        gap = (f'<p class="warn"><b>{len(unpriced)} of {len(lines)} parts have no '
               f"vendor entry.</b> The total below is what the priced ones cost and "
               f"nothing more &mdash; it is a lower bound, not an estimate.</p>"
               f'<p class="note">{_esc(", ".join(unpriced[:30]))}'
               + (f" +{len(unpriced) - 30} more" if len(unpriced) > 30 else "") + "</p>")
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
  <li><b>{"&mdash;" if weight is None else format(weight * qty, ".1f")}</b><span>lb total</span></li>
</ul>
<div class="wrap"><table class="grid-t"><thead><tr>
<th>part</th><th>need</th><th>buy</th><th>each</th><th>cost</th>
<th>vendor</th><th>sku</th></tr></thead><tbody>{rows}</tbody></table></div>
<p class="note">Only leaf parts are priced &mdash; a subassembly is made, not
bought, and pricing it as well as its contents would double every figure. Vendor
files live in <code>vendors/</code> and are read fresh on every request; they are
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
