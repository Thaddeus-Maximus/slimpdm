# slimpdm

suckless pdm

because i'm not paying four figures for something that crashes, makes life harder, i have to maintain, yet still dont own. unreal.

## Philosophy
- user interfaces should make things easier, but not obscured.
- file systems are great for debugging what the heck is going wrong and generally grabbing outputs. wow, you still have an entire operating system, I don't need to supplant it!?
- plain text is awesome. YAML is awesome. It allows for rapid editing any hooking up external tools.
- open source is awesome, because you can add stuff you need to it
- being outside of the CAD system is awesome, because you can be CAD-agnostic (this was designed with SOLIDWORKS in mind, and KiCAD behind that, but you could make it work with about any CAD system)
- we need to have files for vendors so generating STEP, PDF, and DXF files is a huge win.
- filesystems are cheap so make a vault for every project. just `cd D:/directory && slimpdm server` and bam, you're doing PDM in that directory.


## Workflow
- the `vault` stores `patch`es. a `patch` has `revisions` of a `part`.
- we stack multiple `patch`es to arrive at a particular snapshot which can be `fetch`ed.
- to make `patch`es we must `build` them. this is done by making a `build spec` in a `.build.yaml` file. `build`ing consists of grabbing the source files (SOLIDWORKS part files, assembly files, etc) and making agnostic outputs from them like STEP, DXF, and PDF. The PDF files get timestamped and watermark removed to help control them.
- after making a `build` it gets `compare`d and then `merge`d into the `vault` as a `patch`.
- to top it all off, a `purchased part` can be gotten from a `vendor` with a particular `price structure` (`price` at different `quantity`). we store such information as lists of quotes in `.yaml` files in the `quotes/` folder

## Problems
- whenever you save a document in SOLIDWORKS it updates the timestamp or some hash or something in the doc and so it says it's "changed" in the binary even though nothing actually changed. so unless we do some fun read-only locking, you need to actually keep track of what parts you updated.
- you have to actually use the property fields you set up in SOLIDWORKS and adhere to templates and stuff.
- theres more footguns littered in here I'm sure

More fun technical details (mostly LLM generated) in:
- [`docs/DESIGN.md`](docs/DESIGN.md). Why it
- [`docs/DECISIONS.md`](docs/DECISIONS.md).

**One installation, any number of trees.** slimpdm is installed once and run
against the directory you are standing in:

```bash
cd /d/my/favorite/directory  && slimpdm server
```

**The project root is the working directory itself** — its `cad/`, `build/`,
`vault/` and `quotes/` are what every command reads and writes. Not the nearest
ancestor holding one of those: that would make the answer depend on what happens
to exist above you, so the same command from two places could disagree about
which project it is in. `cd` is the whole interface. No environment variables,
no config file.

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
`slimpdm compile V6TEST.build.yaml` → `build/V6TEST`.

**A build spec is any YAML file with a `sources:` list**, anywhere in the
project. Not a blessed directory and not a required filename — which folders
hold CAD is the project's business and changes as generations come and go.
Everything except the tool's own output (`build/`, `vault/`, `tmp/`, `quotes/`)
is searched, and a bare filename resolves by search, saying so if two of them
match.

**`drawing-package: true` in a spec also writes one PDF of every drawing** —
`build/V6TEST/V6TEST.drawings.pdf`, linked from the build's page. Ordered
root-first down the BOM (an assembly's drawing, then its children's), one
bookmark per part number, a drawing shared by several configurations included
once. It is concatenated from the per-part PDFs already in the build, never
re-rendered, and no record names it, so `merge` leaves it behind.
`compile --drawing-package` does the same without a spec; `slimpdm drawings build/V5`
makes one for a build that already exists.

A staging directory is the unit of work, and it is also a perfectly good deliverable on
its own — for a development release, `compile` alone is the whole job.

| Verb | Needs SolidWorks | Does |
|---|---|---|
| `compile` | yes | walk the reference closure, index it, and produce STEP/PDF/DXF/PNG |
| `drawings` | no | concatenate a build's drawing PDFs into `<name>.drawings.pdf` |
| `compare` | no | diff a staging directory against the vault; refuses to let bad data through |
| `merge` | no | apply it to the vault as new revisions |
| `fetch` | only for `--open` | materialize a revision and everything it pins, read-only |
| `props` | yes | one-time migration: document-level properties → configuration-specific, stamp `REV` |
| `prune` | yes | delete the document level outright, and cut the config level back to the keep list |
| `site` | no | write browsable pages for a release or the vault |
| `server` | no | the same operations from a browser, on 127.0.0.1 |
| `kicad` | no | zip a KiCAD project into a staging directory as a part |
| `fetch-patch` | no | copy out everything ONE patch froze |
| `weight` | no | roll a nested BOM up into a weight, and say where it comes from |
| `cost` | no | what an assembly costs to buy, from `quotes/` |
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
`WATERMARK` set to `--watermark` (empty by default); `CHECKED BY`, `CHECKED DATE`,
`ENGINEER` and `ENGINEER CHECKED DATE` cleared; `RELEASED BY` / `DRAFTED BY` /
`DRAWN BY` set to the initials; `RELEASED DATE` / `DRAFTED DATE` / `DRAWN DATE`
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
--rev N` writes the configuration level only, which is how they drift apart. Either set
both in SolidWorks and re-compile, or run `prune` and delete the document level for good.
The bump decision reads **design files only**
(`source`, `slddrw`) — SolidWorks derivative export is not byte-reproducible, so hashing
STEPs into it made re-compiling an untouched tree report every part as changed.

### `merge`

Freezes a staging directory into the vault as one timestamped patch.

**Write-once at the file level, not the revision level.** No patch is ever
edited. Re-staging a revision whose content moved does not rewrite anything
either: the new bytes land in a new patch, the old ones stay in the patch that
introduced them, and `resolve` prefers the later patch. That is the whole reason
the vault is a stack of patches rather than a directory of current files.

So replacing a frozen revision needs no flag. It used to need `--redline`, which
waived *every* blocking problem at once — including "no derivatives", which
freezes an incomplete revision into a vault that can never complete it. The fact
is still recorded (`redline` in the revision index, `redline: true` in
`PATCH.yaml`), the Merge view leaves those rows unticked and says what ticking
one does, and the merge page turns amber and names them. Saying so beforehand is
the front end's job; refusing is nobody's.

What still blocks is data that is *wrong* rather than newer: a REV that is not a
number, a REV the drawing contradicts, a record with no files, a revision with no
derivatives. No flag waives those.

### `kicad`

```bash
slimpdm kicad pcb/mainboard -o build/V6      # into an existing staging directory
```

Zips the whole project — schematic, layout, footprints, fab outputs — and that
zip *is* the part. Its role is `source`, not an artifact: edit the board and
`compare` says the content moved, exactly as it does for an `.SLDPRT`.

Identity comes from a sidecar, since there are no SolidWorks properties to read:

```yaml
# slimpdm.yaml, beside the .kicad_pro
pn: SC-E001
rev: 3
description: Main controller board
```

The zip is written with fixed member order and a fixed timestamp, so re-zipping
an unchanged project is byte-identical and reads as unchanged. Backups,
autosaves and `.kicad_prl` are excluded — they change without the design
changing.

### `fetch-patch`

```bash
slimpdm fetch-patch 2026AUG01-1536-test            # -> tmp/<patch>
slimpdm fetch-patch 2026AUG01-1536-test --all-revs
```

Writes the working state **as of** a patch — it and every patch before it, not
just what that one froze. A patch on its own is a delta: merging one revised
bracket produces a patch holding one bracket, and a directory containing one
bracket is not something anyone can open.

**Filenames are the originals.** The vault names blobs `SC-0250.V6.SLDPRT`
because a part number, not a filename, identifies a revision — but SolidWorks
resolves references by the name recorded inside the parent assembly, so a
directory of `.V6.SLDPRT` files opens as a pile of broken references.

Only the newest revision of each part, because two revisions cannot both be
called `SC-0250.SLDPRT`. `--all-revs` puts the superseded ones in
`superseded/`, keeping their versioned names — they are there to be read, not
opened.

### `prune`

```bash
slimpdm prune --from-build build/FULL          # dry run: exactly what goes
slimpdm prune --from-build build/FULL --apply  # write it
```

Deletes **every** document-level custom property, and every configuration-level
property outside the keep list:

    TYPE  WEIGHT  MATERIAL  REV  DESCRIPTION  FINISH  LENGTH  OD  WD

The first six are the record. `LENGTH` is how a wire or a cut tube is ordered
(`1.5 FT`, `40 IN`) and `OD`/`WD` are the conductor and insulation diameters on
the wire configurations; none of the three is derivable from anything else in
the tree, so they stay. Everything else is vendor download residue — McMaster
ships `Desc1`/`Desc2`/`Desc3`, `Copyright`,
`CAD Model Disclaimer and Terms of Use`, `radio_button32` and friends inside
every model you pull from it — or dead title-block fields (`drawnby`, `date`,
`01_rev_desc`) from before drawings resolved against the model.

**This is the fix for `rev_doclevel`.** Two revisions that both look
authoritative is not a problem you solve by keeping them in sync; it is a
problem you solve by having one. Deleting the document level leaves the
configuration's `REV` as the only answer, which is the one the versioning unit
already uses.

It **never writes a property value**. `REV` in particular is read and reported
but never stamped, so a configuration sitting at 6 comes through at 6 — the
opposite of `props --apply --rev N`, which would flatten it back to the default.

Two things to know before `--apply`:

- A drawing note written `$PRP:"DESCRIPTION"` reads the *document* level and
  goes blank when it disappears. `$PRPSHEET:"DESCRIPTION"` reads the model's
  and is unaffected, which is the spelling the title blocks here use.
- A keep-list property held **only** at document level would be deleted with
  nothing replacing it. The dry run lists these separately; `--rescue` copies
  them down to the configurations first. Placeholders (`-`, `FIXME`) and
  `SW-Material`/`SW-Mass` links are not rescued — a link copied out of the
  document level resolves against `Default` from every configuration.

`--from-build DIR` limits the run to the files `DIR/EXPORT.yaml` actually used.
Without it the whole of `cad/` is walked, which includes several hundred vendor
downloads and one-off imports no build has ever opened.

### `weight` and `cost`

```bash
slimpdm weight SC-A013            # where the 6.99 lb comes from
slimpdm cost   SC-A013 --qty 10   # what ten of them cost to buy
```

**Weight is measured; cost is accumulated.** SolidWorks computes an assembly's
mass from geometry, so an assembly already knows what it weighs and its BOM is a
*decomposition* of that figure — which is why both numbers are reported. When
they disagree, the gap is the finding: something modelled but not listed, or
listed but unweighed. Nothing computes a cost, so there the sum is the only
answer.

**Missing is never zero.** A part with no weight and a part weighing nothing are
different facts. Both commands report how many line items they could not value,
because a total over a partly-valued BOM is a lower bound wearing a total's
clothes.

Only leaves are priced: a subassembly is made, not bought, and pricing it as
well as its contents doubles every figure. **Cost lines name the revision** —
`SC-0303.V5` — because that is what a vendor either supplies or does not.

### The breakdown — which *branch* is the problem

A roll-up says how much and a contributors table says which parts, and between
them they still leave the question you actually have in front of a BOM: **which
branch of this thing is the weight, and which is the money.** Thirty rows
reading `SC-0421  0.83 lb` do not tell you that the whole cable tray is a
quarter of the machine.

So an assembly page carries one tree seen four ways, and **one switch decides
what all four are about** — weight, or money:

| view | what it answers |
|---|---|
| **map** | a treemap: which region of the machine is the problem, at a glance |
| **tree** | the BOM indented, each branch carrying its rolled figure, foldable |
| **its BOM lines** | this branch's own lines, biggest first |
| **every part below** | every line item under it, folded by part number |

Zooming in the map narrows the other three to the same branch, and the crumbs
above walk back out. Weight and cost are the same tree with a different number
on each line, so they are one section with a switch rather than two sections
that can disagree about what is in the assembly.

**The build quantity is a ladder of real costings.** Cost does not scale — that
is what a price break and a minimum *mean* — so a page that multiplied a
one-off total by ten would be wrong in exactly the place this tool exists to be
right about. Every rung on the bar (1, 5, 10, 25, 50, 100) is a full costing run
when the page is written, by the same code `slimpdm cost` calls; the browser
only picks between the answers. That is also why it is a short ladder rather
than a box you type into: a generated page cannot run the pricer, and
reimplementing breaks, minimums and lot selection in JavaScript would be a
second reading of the rules that can disagree with the first. **`/cost/<pn>` in
the server takes any quantity** and bakes that number in as a rung of its own.
Weight really does scale, so it is multiplied.

Five things it refuses to fudge:

- **A tile, a row and a line are the same thing: a place in the tree.** The same
  part number in three subassemblies is three of them, because the question is
  where the weight *sits*, and a part that is heavy in one branch and trivial in
  another answers it wrongly folded into one rectangle. `every part below` is
  the view that folds by part number, and it says so.
- **A parent is exactly the sum of its children**, which is what a treemap means
  and has one consequence worth stating: an assembly's *measured* weight is not
  what draws its tile. The picture is the decomposition — it has to be, or the
  children would not fill the parent — and the measured figure sits beside it in
  the tooltip and in the stats, where a gap between the two is the same finding
  `slimpdm weight` reports as a difference.
- **Money is spread evenly over the pieces of a row.** A costing prices a whole
  row at once, because breaks and minimums depend on the total quantity: five of
  `SC-0155` is one purchase however many places the tree reaches it from. The
  only division that invents nothing is per piece, so that is the division, and
  every tooltip and every `from` column names the row its share came out of.
- **A set gets its own row.** A lot prices several parts with one figure that
  does not divide, so smearing it across the parts it holds would be exactly the
  invention the lot shape exists to refuse. Sets sit beside the assembly, the
  parts they cover carry no money of their own and say so, and the total still
  reconciles with `slimpdm cost` to the penny. In weight mode a set is not there
  at all: a purchase does not weigh anything, the parts do.
- **Nothing missing is drawn as small.** A part with no weight and a part
  weighing nothing produce the same rectangle — none — so what could not be
  valued is counted under the views rather than left to be inferred from an
  absence.

**Which view you are looking at lives in the URL**, so a refresh brings it
back: `?m=c&v=tree&q=25&z=SC-A101.V3/SC-A199.V1` is the cost of twenty-five
builds, as a tree, zoomed into the weldment. That matters most on the server,
where the reason to refresh is that you have just edited a quote and want the
same view again with the new number in it. The zoom travels as part numbers
rather than positions, so a link says where it goes; one that no longer resolves
lands you as far down as it can get rather than nowhere.

There is exactly one place that decides which button looks pressed, and it reads
the state — the buttons do not remember anything about themselves, and the
markup does not bake a default in that would then argue with a URL you arrived
holding.

The map's layout is squarified, so tiles stay near square and comparable by eye;
below about 1% of the picture they become slivers, which is the honest limit of
the form and the reason the other three views exist beside it.


### `quotes/` — every file is a list of quotes

**The unit is a quote.** A quote is one priced document, from one vendor, on
one day, for particular revisions of particular parts. Every file in `quotes/`
is a **list** of them — YAML or JSON, nothing above the list, each item a whole
quote:

```yaml
# quotes/oshcut.yaml
- vendor: OSHCUT
  kind: custom            # standard | custom | manual
  issued: 2026-07-14
  valid_through: 2026-10-12
  reference: Q-88213      # the vendor's own quote number
  currency: USD
  leadtime: 2 weeks       # applies to every part below that omits one
  parts:
    SC-0155:
      rev: 5              # the revision of SC-0155 this line prices
      sku: LASER-0155
      moq: 1
      leadtime: 7-10 days # optional: this part beats the quote's
      breaks:
        - {qty: 1,  price: 3.39}
        - {qty: 25, price: 2.85}
    SC-0160:
      rev: [4, 5]         # unchanged between them, so it prices both
      breaks: [{qty: 1, price: 8.00}]

- vendor: OSHCUT          # the same vendor, quoting again in August
  kind: standard
  issued: 2026-08-04
  currency: USD
  parts:
    SC-0155:
      rev: 6
      breaks: [{qty: 1, price: 3.55}]
```

**A file is a container, not a claim.** One per vendor is a good habit and
nothing depends on it: a file can hold one email's worth of quotes across four
vendors, or a project's, or a year's. What it cannot do is *add* anything to
what its quotes say, because there is nowhere left for it to say it. `vendor`,
`kind`, `issued`, `currency` and `leadtime` are all aspects of a
quote — a document has a vendor and a date, a folder does not. Every earlier
version of this shape let the file carry defaults, and every one of them ended
up with quotes whose provenance depended on which file somebody filed them in.

That also settles the case that kept coming back. One vendor quoting the same
part twice is **two items in the list**, and two prices for one part number
never have to pretend to be anything else — a catalog enclosure and the same
enclosure with our holes in it, four months apart, are simply two quotes.

**A key written twice is a reported problem, not a silent loss.** `parts:` is a
mapping, so one part appears once per quote; YAML and JSON both keep the last
of two identical keys, so a `parts:` block naming `SC-0172` twice quietly
discarded one of the prices — the file plainly said 23.60 and 41.21, the loader
saw 41.21, and nothing anywhere said so. Two of the real files were doing
exactly that when this was written. It is caught in the parser now, where both
keys are still visible, and named.

**`rev:` belongs to the PART, and every part needs one.** One number or a list
of them — `rev: 5`, `rev: [4, 5]`. A part number is not something you can buy; a
revision of one is, and a vendor tooled for V4 and V5 has nothing to sell you
when the drawing moves to V6.

It sits on the part rather than on the quote because that is what it is about:
one email prices SC-0007 at V5 and SC-0012 at V3, and which drawing each line
was for is a fact about that line. A quote-level `rev` would be a default, and a
default is how a part ends up priced at a revision nobody ever wrote down for
it — so it is refused rather than read.

**There is no "any revision".** A revision was bumped for a reason, so a price
from before it wants confirming, and a quote that quietly kept applying across
the bump is the expensive kind of wrong — it prices a build against a drawing
nobody is making. A part with no `rev:` is refused and prices nothing
until it says. That holds for catalog parts too: the bolt did not change, but
the assertion that this price is still the price is exactly what a requote is
for.

**A part cut from stock is quoted once, by the length.** `SC-0298-18FT` is
eighteen feet of `SC-0298` — the part number already says so, and that is what
the `-{n}{IN|MM|CM|FT}` convention is for. A vendor will sometimes quote the cut
piece, and then it is an ordinary quote like any other; far more often they
quote the raw stock per foot, and every length cut out of it is priced from that
one number. So a part in a quote may say `unit:` instead of `rev:`:

```yaml
- vendor: MCMASTER
  kind: standard
  issued: 2026-08-01
  currency: USD
  leadtime: in stock
  parts:
    SC-0298:
      unit: ft            # priced BY THE FOOT -- and so no `rev:`
      sku: 8975K21
      moq: 100            # 100 FEET, not 100 pieces
      breaks:
        - {qty: 1,   price: 4.10}
        - {qty: 100, price: 3.55}
```

`SC-0298-18FT`, `SC-0298-4FT` and `SC-0298-30IN` now all have a price, and
nobody typed one. The breaks convert from per-foot to per-piece and keep the
shape of the deal — `100 ft @ 3.55` against an 18 ft piece becomes
`5.56 pieces @ 63.90`, so six pieces is 108 ft, which really does clear a 100 ft
break, and five is 90 ft, which really does not. The minimum converts the same
way and is deliberately **not** rounded up to a whole piece: a 100 ft minimum is
100 ft of material whatever you cut out of it, and charging for six 18 ft
lengths would invent nine feet nobody is buying.

`ft`, `in`, `cm`, `mm` and `m` are the units. The first four are exactly the
ones a part number can end in; `m` is there because vendors sell in it — an 89 m
coil is what the invoice says, and a file that could only record the 292 ft
somebody converted it to would be storing the conversion instead of the fact. No
part number ends in `-9M`, so the two sets are deliberately not the same set:
converting between them is the whole job.

**A part may say its length in the SolidWorks configuration instead**, and three
in the real vault do — `SC-0245` with `config: SC-0245-12FT` and `finish: CUT TO
LENGTH`. That part *is* twelve feet of wire rope however little its number
admits, and pricing it as one foot because of that is wrong by twelve times. So
a configuration naming a length variant **of its own part number** is read as
the cut, exactly as the suffix would be.

The check that it names *its own* part number is what keeps this from turning
every configuration in the tree into a claim about length: `SC-0245` /
`SC-0245-12FT` is the part telling you its own cut, while `Default`, or a config
naming some other part, says nothing. The part number still wins where it has
one — the suffix is the documented convention and a config that disagreed with
it would be the file arguing with itself. When the stock and the cut share a
number this way, the `unit:` line under it prices the *material* and the derived
offer prices the *piece*; only the second is offered as a price for the part,
since letting both compete would put two different units on one line and let
`cost` pick the smaller.

A quote written for the cut piece itself still competes: both are offers and
`cost` takes the cheaper, which is a real question, since pre-cut costs money
and so does the offcut.

Two consequences, and they are what makes it safe:

- **A `unit:` line names no revision, and `rev:` on one is refused.** This is
  the single exception to the rule below, and the reason it is not a loophole is
  that the price was never about our drawing. A revision of `SC-0298-18FT`
  describes the cut — the length, the ends, the finish — and the metal on the
  vendor's rack is the same metal whatever we did to the drawing. So a stock
  quote supplies every revision of the stock and of every length cut from it.
- **A derived offer says it is derived**, everywhere it appears: the stock it
  came from and the feet that went into one piece, on the part page, in the
  costing, on `/quotes`, and in `slimpdm cost`. A price nobody typed is exactly
  the price that has to be traceable.

**Several parts, one price: a lot.** A vendor quotes a set — two of SC-0155,
three of SC-0160 and one of SC-0161, 120.00 the set and 99.00 apiece if you take
five. There is no per-part price anywhere in that document, and manufacturing
one by splitting the 120 across the three would be inventing three numbers the
vendor never gave and then costing builds out of them. So a lot is recorded as
what it is — `lots:` beside `parts:`, its `breaks` counted in **sets**:

```yaml
- vendor: OSHCUT
  kind: custom
  issued: 2026-07-14
  currency: USD
  leadtime: 2 weeks
  lots:
    - name: bracket set     # what the vendor calls it; optional
      moq: 1                # in SETS
      leadtime: 3 weeks     # optional: this set beats the quote's
      contents:
        SC-0155: {rev: 5,      qty: 2}
        SC-0160: {rev: [4, 5], qty: 3}
        SC-0161: {rev: 1,      qty: 1}
      breaks:
        - {qty: 1, price: 120.00}   # one set
        - {qty: 5, price: 99.00}    # five sets or more, each
```

Every key a part line has, a lot has, meaning the same thing counted in sets:
`rev:` per part inside `contents:` because the vendor priced particular
drawings, `moq:`, `leadtime:`, `sku:`, `notes:`, and breaks that are a floor
rather than a bracket. A quote may hold nothing but lots; a set of **one** part
is a pack price — `contents: {SC-0410: {rev: 2, qty: 100}}` is a box of a
hundred priced as a box, which is a different fact from a hundred-piece minimum
on a per-piece price.

**A lot prices a build only when the build wants all of it.** Every part in the
set has to be one the BOM needs, at a revision the set covers. A set with one
part in it this build has no use for is not a price for this build — buying a
kit for the two thirds of it you want is a decision, not something to infer from
a file — so it is reported as available and not used.

**You buy whole sets, and how many is decided by trying them.** A build needing
4/3/1 out of a 2/3/1 set can take one set and buy the two extra SC-0155 loose,
or take two sets and have three SC-0160 and one SC-0161 left over; which is
cheaper depends on the numbers, not on a principle. So every whole count from
one set up to the count that covers the build is costed, the remainder of each
priced from the ordinary per-part quotes, and the cheapest wins. The costing
says which count it chose, what the sets covered, and what came inside them that
this build has no use for — a figure that came out of a search is exactly the
one that has to show its working.

**A lot competes on outlay, like a vendor.** It is used only if buying the set
really is cheaper than buying the parts, against the same quotes `cost` would
otherwise have picked — with one thing ranked ahead of the money: a set that
prices a part nothing else prices closes a gap, and closing a gap beats saving
money on a build that could not be bought at all. Where several sets overlap
they are taken one at a time, biggest saving first, each decided against what
the build still needs after the ones before it; that is a stated rule rather
than a search over combinations, and it is exact whenever the sets do not
overlap.

**A set is consumed as a set.** `cost, this build` for a lot is the sets the
build needs at the price paid, and the pieces inside them that nothing uses are
reported as **spare** rather than amortized away — there is no honest fraction
of a kit to charge a build for. The row for a part a set covered keeps its place
in the costing with what the set supplied written on it, so "what does this BOM
contain" and "what did we buy it from" stay separate questions.

`kind` says what it would cost to get the number again: `standard` is a list
price anyone can look up, `custom` is work made to our drawing, `manual` is a
number somebody gave you over the phone. It changes no arithmetic, and it is
the first thing you want to know when a figure surprises you. An unrecognized
kind is reported, not ignored — the same rule the config file follows.

**A quote that ran out is not a cheap quote.** It is left out of the total and
reported as expired, rather than dropped (the vendor is right there and the
number was real last month) or counted (it is not a price). Absent
`valid_through` never expires, which is the honest reading rather than a
lenient one: a web list price has no expiry date, it just changes, and
inventing a window would refuse to price a catalog bolt over a date nobody
wrote down.

**The newest quote for a thing is that vendor's price for it.** An older one is
history, not competition. Without that rule an old cheap quote wins for ever,
since `cost` takes the lowest total and a January number a July quote replaced
is still the lowest number in the directory. Undated quotes lose to dated ones:
a file that does not say when it was written cannot be the newer of two.

**A thing is a SKU**, where the quotes name one. `RB66P06B16B` quoted in August
and `RB66P06B16B WITH MODS` quoted in February are not a requote — they are two
things you can buy, one with our holes in it, and superseding the second by the
first would price a modified part at the catalog price and say nothing about
it. Quotes naming no SKU fall back to one price per vendor, which is what a
pull out of a supplier system produces and what every older file means.

`notes:` on a part is what the number does not say — "without mods; pricing is
for without holes". It is shown beside the price everywhere a quote is listed,
because on a part with two live quotes it is the field that says which one you
actually want.

**`slimpdm cost <pn> --as-of 2026-06-01`** prices against the quotes that were
live on a given day, which is the only reason recording a date is worth
anything. "Not quoted yet on that date" is reported separately from "expired" —
they are opposite facts and both leave the part unpriced.

A break is a **floor, not a bracket**: `qty: 50` means "50 or more, each at that
price". A quantity below the lowest break is not priced at all rather than
extrapolated — vendors do not sell one at the hundred-off price.

**A minimum is recorded, and the cost is amortized.** `moq:` is a fact about the
vendor and it is kept — you cannot buy three of something sold in hundreds — but
charging the whole hundred to a build that uses three makes a BOM look wildly
expensive, makes the same part get *cheaper* as the build gets bigger, and
reports a pack size as though it were a design decision. Four crimp terminals
off a 2500-piece reel were the second most expensive line in a real build at
$63.85; they are 10¢ of terminals.

So every priced line carries **both** figures and each is labelled:

- **cost, this build** — what it uses, at the price you get for buying the
  minimum. This is what a BOM is worth and the number to compare two designs on.
  It is `Costing.total`.
- **to buy** — the whole minimum, because that is what the vendor will sell. It
  is what the purchase order says. `Costing.outlay`, and `overbuy` is the gap.

`each` is taken at the quantity actually **bought**: a minimum that pushes you
onto a better break really does buy the material more cheaply, and amortizing at
a price you did not pay would be wrong in the other direction. The two figures
are shown side by side, and **to buy** is left blank on lines where no minimum
forced anything, because a column repeating the one beside it teaches you to
stop reading both.

Several quotes may offer the same part; `cost` still picks the cheapest **by
outlay**, not by the amortized share, since a vendor with a 100-piece minimum
can quote the lowest each — and so the lowest amortized cost — and still be the
wrong place to buy three from, because buying three there means buying a
hundred.

**`rev:` scopes a line to what it is a price for.** Only the revisions it names
are priced from it; `V5` and `5` both parse. There is no way to say "any" — see
above.

A pull out of a supplier system that does not record which revision a quote was
for has to be told: `scripts/inventree-pull.py` never knew, because supplier
rows there attach to whichever part row was in front of whoever typed them, so
its output needs the revision writing in.

**`leadtime:` is what the vendor said, in their words.** `6 weeks`, `60-90 days
ARO`, `in stock`, `2-3 weeks, longer if they have to pour`. A string, because
that is what the fact is — a vendor does not tell you 42, they tell you
something hedged, and a numeric field pushed the hedge into a comment beside
it, which is exactly where every real file already had it.

The words are never rewritten. Calendar days are *derived* from them for
sorting and scheduling, by rules stated rather than clever:

| written | read as | why |
|---|---|---|
| `60-90 days` | 90 | a range means its **slow end** — the optimistic end is wrong in the expensive direction |
| `6 weeks` / `2 months` | 42 / 60 | weeks are 7 days, months 30, calendar — their factory does not keep our holidays |
| `10 business days` | 14 | converted at 7/5, the one guess here, made in the open |
| `in stock`, `same day` | 0 | a real answer, and different from saying nothing |
| `about a week`, `a couple of weeks` | 7 / 14 | quotes are written by people |
| `60-90 days, often in stock` | 90 | **a stated number beats the words around it** — scheduling the hope is how a build waits on stock nobody promised |
| `call for availability` | *unknown* | no number in it; still displayed, schedules nothing |
| `14` | 14 | a bare number is days |

**A build takes the longest lead.** Ten parts arriving in a week and one
arriving in ten weeks is a ten-week build, so `cost` reports the longest among
the offers it priced from, quotes **that offer's own phrasing**, and **names
the part that sets it** — an average would describe a delivery nobody is
waiting for. A priced part whose quote says nothing is listed as unknown rather
than counted as instant; it is the likeliest thing to be the real pacing item,
precisely because nobody asked.

Days rather than a date, because a quote says "ships in three weeks", not
"ships on the 4th" — the date depends on when you order. A `leadtime:` that
parses as a date is refused for that reason. The old `lead_days:` key is
refused too, naming its replacement: a key the tool ignores is a key you
believe is doing something.

**Cheapest and soonest are different questions**, and `cost` answers the first.
The lead it reports is the lead of the quotes the total was built from, not the
best available — so every page lists lead beside price, because paying more to
wait less is your call.

**"Sold, but not at this revision" is reported separately from "not priced".**
They are different jobs: the first is an engineering question — did the change
matter enough to need a new quote — and the second is a purchasing one. Rolled
together, the only distinction that tells you which is lost, and a part with a
vendor file that covers V5 looks priced until you read the revisions.

### Where prices show up

- **On the part's own page**, as a Quotes table: vendor, kind, SKU, the dates it
  runs between, which revisions, MOQ and every break. Quotes that are *not* a
  price are listed too — struck through, and each labelled with why: superseded,
  expired, not yet issued, or for another revision. Answering "who sells this"
  with silence, when a quote for V5 is sitting in the file, is worse than an
  answer you have to read.
- **In the vault index**, as four sortable columns: `buy` (the best unit price
  for the latest revision, blank where nobody quoted it, `V?` where somebody
  sells the part but named other revisions, `old` where every quote has run
  out), `from` (the vendor that price is from, `+2` where others also quote
  it), `lead` (the shortest live lead), and `quotes` (`3/5` — five on file,
  three of them a price today, linking to the part's own Quotes table). A blank
  `buy` used to be the only signal, and it looks identical whether nobody ever
  quoted the part or five quotes all expired.
- **Sold in a set**, on the part page and on `/quotes`, as its own table under
  the quotes: what the set holds, what a set costs, and who sells it. Never as a
  row among the offers — a price you cannot pay for one of these would be the
  most misleading number on the page. In the vault index a part sold only in a
  set reads `set` in the `buy` column rather than blank, because a blank there
  means nobody quoted it, which is the one thing it is not.
- **On an assembly**, in the Roll-up, as the rolled cost and lead of one build,
  with **Bought as sets** above the parts: which sets, how many, what they cover,
  what is spare, and how much they saved against buying those parts loose.
- **`cost this at any quantity…`** on any page with a price, since breaks and
  minimums make the answer for ten more than ten times the answer for one.
- **On `/quotes` in the server** — every quote on file, what each is *today*
  (live, expired, not yet issued), what each vendor adds up to, and which parts
  are covered. Editable in place, validated by the same loader that prices from
  it, so a file the page accepts is a file `cost` can read.
- **And what is NOT there.** `/quotes` ends with **Not quoted**: every purchased
  part in the vault that has no quote at all — not an expired one, not one for
  another revision, nothing. Those are invisible in every other table by
  construction, because there is no row to look at, so they are counted from the
  vault side and each links straight to the form. Assemblies are left out; they
  are made, not bought — and so is a length cut from stock somebody has already
  quoted by the foot, which is priced without ever being typed.
- **Part numbers on the quote pages link into the vault**, and one that does not
  is a number the vault has never heard of — usually a typo in a quote file,
  which plain text shows and a dead link would hide.
- **Beside every part number, its description.** A part number is a handle and
  not a name: `SC-0298` and `SC-0928` are one keystroke apart, and a table of
  thirty of them asks you to know all thirty by heart. So every list of parts
  carries the description — the quote pages, the costing, the roll-up tables,
  the BOM trees, both indexes. A length variant has none of its own (the length
  is already in the part number, and nobody types the material twice), so it
  shows the stock's, marked as the stock's.
- **On `/quotes`, each vendor links to the file its quotes are written in.** A
  vendor here is a roll-up over quotes rather than a record you maintain, so the
  only honest thing to link it to is the quotes it was rolled up from. One file
  and the name is the link; several and it carries one `[1]` `[2]` per file,
  because picking one of them to hide would be the page deciding which of your
  files matters.

Quote data is *baked into* the generated pages, so editing a quote invalidates
them: the server regenerates before serving whenever anything a page was built
from is newer than the page — records, quotes, `slimpdm.config.json`, or the
renderers themselves (`site.py`, `breakdown.py`). That list is the whole
contract. Anything missing from it is
something you can edit and watch the browser ignore, which is what `quotes/`
did until a part page went on showing an offer that had been moved to a
different part number.

That first one is the one that was missing. Prices used to appear only inside
the Roll-up section, which renders nothing for a part with no children — so
vendor data was invisible on precisely the parts that had it, since every
purchased part is a leaf.

### Writing a quote down

`slimpdm server` → **quotes**, or **write down a quote for this…** on any part
page. The form asks for the vendor, the day it was issued, when it stops being
true, the price breaks (`1 @ 3.39, 25 @ 2.85` — as it reads in the email), MOQ,
lead time, SKU, notes and which revisions it covers, and writes
`quotes/<vendor>-<issued>.yaml`.

**Priced** is the one question above the breaks: by the piece, or by the foot.
Choosing a length turns the revision field off — a per-length price names none —
and says so, rather than leaving a required field there that refuses whatever
you type into it. Opening the form on a part like `SC-0298-18FT` says up front
whether the stock it is cut from is already quoted: if it is, the price is
there and you only need this form if a vendor quoted the cut piece itself; if it
is not, it links to the form for the stock, where one quote prices every length
at once instead of this one.

Three things it can write, because they are three different facts:

- **A new file** — a vendor you have no quotes from yet.
- **A part added to the last quote in a file** — one email quoting six parts is
  *one* quote, so the other five go into the document that already exists.
- **A new quote inside a file** — the same vendor quoted again, or quoted a
  different version of the part. It lands as another item in the list of the
  file that already has their name on it, stating its own vendor and dates
  like every other item.

All of it is a text append, so your comments and ordering survive, and all of
it is read back through the loader before anything is written: the file must
end up holding the number of quotes expected with the part in the one it was
meant for, or nothing is saved and the message says to use the editor.

It never edits a price that is already there. A vendor requoting a part is a
new quote, and the newest one for that SKU is what prices a build; overwriting
the old entry would destroy the record that makes that work.

The document fields are on the form rather than assumed because they are what
makes a number mean something a year later. A form quick enough to skip them
would manufacture exactly the undated, never-expiring figures this shape exists
to stop.

Quote files are not in the vault, deliberately. A price is not a revision: it
changes without the part changing, and freezing it write-once would mean a new
revision of a bolt every time a quote expired. Nor is a quote a purchase
record — it is what you were offered, not what you paid or to whom.

### `slimpdm.config.json`

Optional, in the project root. `.yaml` and `.yml` are read too.

```json
{ "color": "0000A0", "color-scheme": "light" }
```

`color` is the accent — links, the header bar, the primary buttons; the `#` is
optional. `color-scheme` is `light`, `dark`, or `auto` (default, follows the
browser).

**The color is used exactly as given, in both schemes.** It briefly lightened it
for dark mode on the theory that a hex which reads well on white is too dark on
near-black — often true, and beside the point: `0000A0` came back as `#5959c1`
and the setting looked broken. A config value the tool improves on is a config
value you cannot use.

It exists because one installation serves several trees and every page in every
one of them otherwise looks identical. Two browser windows open on two projects
is the normal case.

The **favicon is generated from it** — an `s` in the accent color on a
background that follows the theme — so the tabs differ too, which is the part
you actually look at when picking between them. It is a `data:` URI baked into
each page, so a generated page keeps its icon after being zipped and mailed.

Scope is deliberately tiny and stays that way: an unknown key is **reported**,
not ignored, so a typo says so. Anything that changes *behavior* belongs on the
command line or in a build spec, where it is visible when it matters.

## Two front ends, one interface

`api.py` is the only place an operation is orchestrated — resolving a build
spec, deciding whether recovery is on, choosing the index-and-artifacts path or
the artifacts-only one. `cli.py` parses arguments and calls in; `server.py`
handles requests and calls in. **Neither reimplements a command and neither
shells out to one**, so neither can become the path nobody tests.

`slimpdm server` runs on 127.0.0.1 only, queues everything through one worker
(there is one SolidWorks), and confirms every action server-side. Merge is
reachable only from the Merge view, where what would be frozen is on screen.

It opens a browser on start; **`--nolaunch`** (also spelled `--no-launch` or
`--no-open`) just listens, which is what you want when it is already open in a
tab, or when something else is starting it.

The front page creates build specs — a name, a directory (discovered, not listed, and the
same list guards the request), and the spec's YAML pre-seeded with `sources:`. A source
that is not there is refused rather than written into a spec that fails an hour into a
compile. It creates and opens the spec; it does not compile.

The spec page carries the title-block fields — released by (**required**), release date
(defaults to today), watermark (blank) — and the confirmation states what is about to be
stamped onto every drawing.

A finished compile links to its build and not to merge; the Merge view is reached from the
build's own page, after reading it.

**Builds and build specs can be deleted, and nothing else can.** A build is
output — copied CAD, staged records, rendered PDFs, generated pages — every byte
of it reproducible by compiling the spec again, so the cost of being wrong is an
hour of SolidWorks rather than a lost drawing. A spec is a short file you wrote.
The vault deliberately has no such button: a frozen revision is the one thing in
the tree that is meant to be permanent.

Both ask twice. The first question names what goes and what survives — deleting
a build does not touch the vault, so anything already merged stays merged, and
does not touch the spec, so it can be compiled again; deleting a spec does not
touch the CAD it names or anything it has already compiled. The second is the
plain one: *are you absolutely sure? this is irreversible.* "Are you sure" on
its own is a question nobody can answer, which is why the first one exists.
Deleting a build is refused while a job holds the worker — a compile writing
into the directory being deleted is a half-deleted build — and a spec is
identified by having a `sources:` list, the same rule the front page lists them
by, so this cannot be pointed at an arbitrary YAML.

**A part page opens the file it describes.** <kbd>ctrl-O</kbd> opens the model,
<kbd>ctrl-shift-O</kbd> the drawing. What opens is the **editable** copy in the
working set, found by filename wherever it lives — not the copy sitting beside
the page, which is staged or frozen and is not what you edit.

**Two files of that name asks which one**, in a dialog listing each with its
date and size. A record names a file, not which generation of it, and two
generations each holding `SC-0250.SLDPRT` is the ordinary state of a tree that
has shipped once — so this is a question, not an error, and refusing it was
just making you go and find the file yourself. Press a number, or <kbd>esc</kbd>
to open nothing. The rows are ordered by path and stay put, so a number means
the same file every time you are asked; the **most recently edited** one is
what <kbd>enter</kbd> takes, which is the one you usually want and the one that
moves. Picking is a selection among what the search found, never a path handed
to the server, so nothing outside the working set is reachable through it.

It is the shell association — what a double-click does — rather than COM. The
batch session closes what it opened, suppresses dialogs and turns
external-reference loading off, all of which are right for a compile and wrong
for a person about to edit; and the association lands in the SolidWorks that is
already running, which is the one you are looking at. It is refused while a
compile holds that seat, because a document opened behind a running build
resolves references for it. Only the server offers it: a generated page mailed
to a vendor has no working set to open, so there the page simply has one fewer
action.

## Before you commit

```bash
python check_unbound.py
```

Reports names a function reads that nothing binds. `compileall` does not
resolve names, so this class of edit — deleting the line that *defined* a local
while leaving the lines using it — imports and compiles perfectly and fails
only when that branch runs. It shipped twice in one day.

**It reads the embedded JavaScript too**, on the same terms and for a worse
version of the same problem: the pages carry their behaviour as Python string
constants, so nothing compiles them until a browser does, and a rename that
leaves one reader behind is a `ReferenceError` that surfaces on a click, in one
branch, on somebody else's machine. It shipped once — renaming a rung index to
a state field left the set-building helper reading the old name, and because
that helper is only reached in cost mode, the weight half of a breakdown kept
working while the cost half silently stopped redrawing. Same rule as the Python
half: names that might be object keys, property accesses or page-injected
constants are dropped rather than guessed at, because a check that cries wolf
is a check nobody runs.

## Layout

The tree slimpdm is *run against*:

```
<anywhere>/
  cad/                  working set
  vault/                write-once -- patches
  build/                staging directories, rebuilt at will
  tmp/                  where `fetch-patch` lands by default
  slimpdm.config.json   optional: accent color, color scheme
  quotes/               purchased-part pricing, editable, NOT versioned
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
      props.py          custom-property reading, the migration, and `prune`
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
      drawings.py       one PDF of every drawing in a build
      titleblock.py     what goes into a drawing's title block at PDF time
      kicad.py          KiCAD projects as parts
      rollup.py         nested-BOM traversal: weight, cost, counts
      quotes.py         quotes, price breaks, lead times, cheapest offer, lots
      breakdown.py      the weight/cost views: the data, the CSS, the script
      config.py         slimpdm.config.json -- accent color and scheme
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
SolidWorks behavior, not a marshalling artifact — it survived the move to comtypes.

Related, and measured: **SolidWorks writes STEP in inches**
(`CONVERSION_BASED_UNIT('INCH')`). A bounding-box check assuming millimetres will conclude
a 2 lb steel bracket is 2.5 mm long.

## TODO

- [ ] `cost` prices leaves only, so a subassembly you *buy* is priced correctly only because it has no BOM in the index. If a bought subassembly ever gets one, it will be priced as though it were made. WHAT NEEDS TO HAPPEN: if cost is not given, (or is given as a string like "unorderable" or "assembly") compute it from children. but if cost for a subassembly is given, then that overrides.
- [ ] `fetch --open` verification reads `IComponent2::GetPathName`, which returns the *stored* reference rather than where a document loaded from, so it cannot tell a real containment failure from a stale path.
- [ ] on build/weight page allow these sizes: 1, 10, 100, 1000, or a custom (numeric input).
- [ ] in weight/cost heatmap, report the weight (or cost) in the header of child/grandchild assemblies; not just direct children

### pause

- [ ] KiCAD is a zip and nothing more — no netlist parsing, no BOM extraction, so a board contributes no line items to the cost of the assembly holding it.
