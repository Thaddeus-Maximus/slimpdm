# slimpdm

"PDM that actually makes life easier"

## Workflow
- the `vault` stores `patch`es. a `patch` has `revisions` of a `part`.
- we stack multiple `patch`es to arrive at a particular snapshot which can be `fetch`ed.
- to make `patch`es we must `build` them. this is done by making a `build spec` in a `.build.yaml` file. `build`ing consists of grabbing the source files (SOLIDWORKS part files, assembly files, etc) and making agnostic outputs from them like STEP, DXF, and PDF. The PDF files get timestamped and watermark removed to help control them.
- after making a `build` it gets `compare`d and then `merge`d into the `vault` as a `patch`.
- to top it all off, a `purchased part` can be gotten from a `vendor` with a particular `price structure` (`price` at different `quantity`). we store such information in `.json` files in the `vendors/` folder

## Philosophy
- user interfaces should make things easier, but not obscured.
- file systems are great for debugging what the heck is going wrong and generally grabbing outputs
- plain text is awesome. YAML is awesome.


File-based PDM. What the system is: [`docs/DESIGN.md`](docs/DESIGN.md). Why it
is that, with the measurements and an appendix of abandoned decisions:
[`docs/DECISIONS.md`](docs/DECISIONS.md).

**One installation, any number of trees.** slimpdm is installed once and run
against the directory you are standing in:

```bash
cd /d/sc/hardware   && slimpdm server
cd /d/thf/thf-ssact && slimpdm server
```

The project root is the nearest directory at or above the working directory
holding a `vault/`, `cad/` or `build/`, so running from `cad/` works too. No
environment variables, no config file.

**SOLIDWORKS is the source of truth.** The `.SLDPRT`/`.SLDASM` holds the metadata, the BOM
and the revision; the JSON is an index, derived and regenerable from CAD at any time. If
they disagree, CAD wins.

**The unit of versioning is (file, configuration).** `HHCS.SLDPRT` is one file holding
`SC-0304`/`0305`/`0308` as configurations, each versioning independently. A part with one
configuration is the degenerate case, not the normal one — a great deal of V3 broke on
assuming otherwise.

| Tier | Path | Mutability | Naming |
|---|---|---|---|
| Working set | `cad/` | editable | `PN-1234.SLDPRT` |
| Staging | `build/…` | rebuilt at will | `PN-1234.yaml`, `PN-1234.step` |
| Vault | `vault/` | write-once | `PN-1234.V5.SLDPRT` |

All three are directories in the tree you run slimpdm from.

**Bare name = mutable, versioned name = frozen.**

## Install

```bash
pip install -e /d/HE/slimpdm
```

Editable, so code edits are live. Puts `slimpdm` on PATH. Needs `comtypes`
(pulled in automatically) and, for `compile` and `props`, a running SolidWorks.

## The cycle

```bash
cd /d/sc/hardware                                     # the tree IS the project

slimpdm compile cad/SC-A013.SLDASM -o build/dev-a013  # CAD -> staging directory
slimpdm compare build/dev-a013                        # the review gate
slimpdm merge   build/dev-a013 --name a013            # freeze as a patch
slimpdm fetch   SC-A013.V5 build/view-a013            # materialize a frozen revision
slimpdm site    vault                                 # browsable pages
slimpdm server                                        # all of it, from a browser
```

A build spec names a release and its sources, so the usual form is
`slimpdm compile cad/V6TEST.build.yaml` → `build/V6TEST`.

A staging directory is the unit of work, and it is also a perfectly good deliverable on
its own — for a development release, `compile` alone is the whole job.

| Verb | Needs SolidWorks | Does |
|---|---|---|
| `compile` | yes | walk the reference closure, index it, and produce STEP/PDF/DXF/PNG |
| `compare` | no | diff a staging directory against the vault; refuses to let bad data through |
| `merge` | no | apply it to the vault as new revisions |
| `fetch` | only for `--open` | materialize a revision and everything it pins, read-only |
| `props` | yes | one-time migration: document-level properties → configuration-specific, stamp `REV` |
| `site` | no | write browsable pages for a release or the vault |
| `server` | no | the same operations from a browser, on 127.0.0.1 |
| `usage` | no | which geometry an assembly actually references |
| `sw-probe` | yes | report what this SolidWorks install's COM surface really returns |

### `compile`

```bash
slimpdm compile cad/SC-A013.SLDASM build/dev-a013
slimpdm compile cad/SC-A013.SLDASM build/dev-a013 --derive-only   # resume after a crash
slimpdm compile cad/SC-A013.SLDASM build/dev-a013 --no-derive     # index only, fast
```

Two phases in one command, deliberately. The vault is write-once, so a revision frozen
without its artifacts can never gain them; when these were two commands that gap caught
both people who used the tool on its first day. `--derive-only` re-runs just the slow half
over an existing staging directory, using the same command line plus the flag.

Artifacts are **regenerated** from the CAD you point at. `--recover-released` reuses
artifacts from the V5 release in `cad_export/` instead, and is only correct when compiling
the generation that was actually released — otherwise it attaches a released drawing PDF
to geometry that has since moved, and it looks authoritative because it is, for a revision
you are not compiling.

Every step closes all open SolidWorks documents **without saving** first. Reference
resolution depends on it (design doc §5.1), so save your work before running.

**`--released-by XY` stamps the drawings.** Every title-block field the tool controls is
written in memory before the PDF prints, on every render, to a definite value:
`WATERMARK` set to `--watermark` (empty by default); `CHECKED BY` and `CHECKED DATE`
cleared; `RELEASED BY` / `DRAWN BY` set to the initials; `RELEASED DATE` / `DRAWN DATE`
set to `--release-date`, or today, as `DDMONYYYY`. The SLDDRW is closed without saving,
so on-disk values never change. See `titleblock.py`.

An empty watermark is what makes a PDF a release — the drawings ship carrying "NOT
RELEASED - NOT FOR PRODUCTION". Fill it for a build that is not one: `PRELIMINARY`.

Omit `--released-by` when re-rendering a historical revision — today's date on a drawing
released months ago is a lie. It clears the fields rather than leaving them: measured on
SC-0250, an untouched render prints the *blank drawing's* placeholders (`AAA`,
`DDMONYYYY`) into the DRAWN row, which reads as a real signature to whoever holds the
paper. The web front end requires initials; the CLI is where an unsigned re-render is done.

`CHECKED BY` is cleared, not filled with the releaser's initials, because checking is a
review a build has no way to know happened.

### `compare`

The gate. It blocks on: content changed with no `REV` bump, a `REV` that is not a positive
integer, **a `REV` that disagrees with the document-level one**, no files, and no
artifacts.

That third one: the record versions (file, configuration) and so reads the configuration's
`REV`, while a drawing's title block resolves `$PRPSHEET:"REV"` against the document. When
a part carries both and they differ, the PDF and the record shipped beside it state
different revisions — SC-0250's drawing printed 6 while its record said 5. `props --apply
--rev N` writes the configuration level only, which is how they drift apart. Set both in
SolidWorks and re-compile. The bump decision reads **design files only**
(`source`, `slddrw`) — SolidWorks derivative export is not byte-reproducible, so hashing
STEPs into it made re-compiling an untouched tree report every part as changed.

## Two front ends, one interface

`api.py` is the only place an operation is orchestrated — resolving a build
spec, deciding whether recovery is on, choosing the index-and-artifacts path or
the artifacts-only one. `cli.py` parses arguments and calls in; `server.py`
handles requests and calls in. **Neither reimplements a command and neither
shells out to one**, so neither can become the path nobody tests.

`slimpdm server` runs on 127.0.0.1 only, queues everything through one worker
(there is one SolidWorks), and confirms every action server-side. Merge is
reachable only from the Merge view, where what would be frozen is on screen.

The front page creates build specs — a name, a directory (discovered, not listed, and the
same list guards the request), and the spec's YAML pre-seeded with `sources:`. A source
that is not there is refused rather than written into a spec that fails an hour into a
compile. It creates and opens the spec; it does not compile.

The spec page carries the title-block fields — released by (**required**), release date
(defaults to today), watermark (blank) — and the confirmation states what is about to be
stamped onto every drawing.

A finished compile links to its build and not to merge; the Merge view is reached from the
build's own page, after reading it.

## Before you commit

```bash
python check_unbound.py
```

Reports names a function reads that nothing binds. `compileall` does not
resolve names, so this class of edit — deleting the line that *defined* a local
while leaving the lines using it — imports and compiles perfectly and fails
only when that branch runs. It shipped twice in one day.

## Layout

The tree slimpdm is *run against*:

```
<anywhere>/
  cad/                  working set
  vault/                write-once -- patches
  build/                staging directories, rebuilt at will
  vendors/              purchased-part pricing
```

This repo:

```
slimpdm/
  pyproject.toml        the console_scripts entry point
  check_unbound.py      pre-commit check -- see above
  docs/
    DESIGN.md           what the system is
    DECISIONS.md        why, with the measurements
  slimpdm/
      cli.py            argument parsing and dispatch, nothing else
      paths.py          where the project is -- the only place paths are built
      partnum.py        PN conventions: .V5. suffix, underscore rule, length variants
      solidworks.py     ALL COM. comtypes, not pywin32 -- see below
      props.py          custom-property reading and the migration
      export.py         the closure walk and the index
      derive.py         STEP / PDF / DXF / PNG
      compare.py        the review gate
      merge.py          write-once application to the vault
      fetch.py          materialization
      vault.py          the patch layout -- resolve(), find(), new_patch()
      site.py           the browsable pages
      server.py         the web front end
      api.py            the ONLY place operations are orchestrated
      jobs.py           one worker, one queue
      spec.py           build specs
      titleblock.py     what goes into a drawing's title block at PDF time
      store.py          hashing, and YAML/JSON index reading and writing
```

## comtypes, not pywin32 — and that is load-bearing

pywin32 always calls through `IDispatch::Invoke`, including its "early binding".
`GetPackAndGo` has a broken dispatch implementation and a working vtable entry, so it
fails under pywin32 in every mode and works under comtypes. Switching back would silently
lose it. Two consequences worth knowing before touching `solidworks.py`:

- **comtypes returns `[out params…, retval]`** — out params *first*. pywin32 returns the
  retval first. `_ret` and `_outs` exist for this, and each is wrong on the other's member
  shape; both shipped as live bugs.
- **`IModelDoc2` is not the coclass.** `GetComponents` (`IAssemblyDoc`), `ExportToDWG2`
  (`IPartDoc`) and array elements arriving as bare `IDispatch` (`IComponent2`) are simply
  *absent* — an `AttributeError`, not a COM error. `_cast` narrows.

**Never wrap a COM call in a blanket `except`.** Every one of the above landed inside one
and was converted into false data: "this assembly has zero components", "this part has no
flat pattern". One of them indexed all 122 parts of an assembly with empty BOMs and exited
0. Design doc §14.5.

## Trust the file, not the return value

`ExportToDWG2` routinely writes a perfectly good flat pattern and returns `False`; `SaveAs`
does the same on large assembly drawings. `_verdict` decides from the file on disk. This is
SolidWorks behaviour, not a marshalling artefact — it survived the move to comtypes.

Related, and measured: **SolidWorks writes STEP in inches**
(`CONVERSION_BASED_UNIT('INCH')`). A bounding-box check assuming millimetres will conclude
a 2 lb steel bracket is 2.5 mm long.

## TODO

- [x] Migrate this to a standalone repo. Rename to 'slimpdm'. Make it its own repo. It would be invoked as: `cd /d/sc/hardware && slimpdm <command>` ; thus the same folder structure could be propped up somewhere else (/d/thf/thf-ssact/ for instance) and slimpdm could be ran from there.
    - [x] the base title should be /d/working/directory then, not sc-pdm
    - [x] make sure everything is scrubbed of references to 'sc' and 'stockcropper'. **Except measured examples** — "SC-0250's drawing printed REV 6 while its record said 5" is evidence, and a comment that cites a part number nobody can look up is worth less than one that does.
- [ ] Better command line doc; make it clear that `slimpdm server` is preferable
- [ ] In patches view, collapse the parts list unless expanded.
- [ ] Anything that's a tooltip should be faint, e.g. the "saved as cad/NAME.build.yaml..." text in the new build spec, the "paths are relative to the spec....", "required -- goes into RELEASED BY..."
- [ ] have a way to actually fetch a particular patch into a folder (default to tmp/patch_name)
- [ ] KiCAD export (.zip the whole thing, for now, I guess?)
- [ ] weight viewer breakdown
- [ ] vendor data (see above ideas on vendors; needs much more fleshed out). objective: build price structure, answer how much an entire assembly costs. basically.
- [ ] `merge --redline` waives the **whole** review gate, not just "a frozen revision exists and differs". It lets `no derivatives`, `REV is not a positive integer` and `REV disagrees with the document-level one` through too — so a note explaining a redline also buys you an incomplete revision frozen forever. It should waive only `content differs, REV not bumped`.

