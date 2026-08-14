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
extrapolated — vendors do not sell one at the hundred-off price. Several quotes
may offer the same part; `cost` picks the cheapest **by total**, since a vendor
with a 100-piece minimum can quote the lowest each and still be wrong for a build
of three.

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
- **On an assembly**, in the Roll-up, as the rolled cost and lead of one build.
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
  are made, not bought.
- **Part numbers on the quote pages link into the vault**, and one that does not
  is a number the vault has never heard of — usually a typo in a quote file,
  which plain text shows and a dead link would hide.

Quote data is *baked into* the generated pages, so editing a quote invalidates
them: the server regenerates before serving whenever anything a page was built
from is newer than the page — records, quotes, `slimpdm.config.json`, or
`site.py` itself. That list is the whole contract. Anything missing from it is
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
`quotes/<vendor>-<issued>.yaml`. Three things it can write, because they are
three different facts:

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

The front page creates build specs — a name, a directory (discovered, not listed, and the
same list guards the request), and the spec's YAML pre-seeded with `sources:`. A source
that is not there is refused rather than written into a spec that fails an hour into a
compile. It creates and opens the spec; it does not compile.

The spec page carries the title-block fields — released by (**required**), release date
(defaults to today), watermark (blank) — and the confirmation states what is about to be
stamped onto every drawing.

A finished compile links to its build and not to merge; the Merge view is reached from the
build's own page, after reading it.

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
      kicad.py          KiCAD projects as parts
      rollup.py         nested-BOM traversal: weight, cost, counts
      quotes.py         quotes, price breaks, lead times, cheapest offer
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

- [x] Migrate this to a standalone repo. Rename to 'slimpdm'. Make it its own repo. It would be invoked as: `cd /d/sc/hardware && slimpdm <command>` ; thus the same folder structure could be propped up somewhere else (/d/thf/thf-ssact/ for instance) and slimpdm could be ran from there.
    - [x] the base title should be /d/working/directory then, not sc-pdm
    - [x] make sure everything is scrubbed of references to 'sc' and 'stockcropper'. **Except measured examples** — "SC-0250's drawing printed REV 6 while its record said 5" is evidence, and a comment citing a part number nobody can look up is worth less than one that does.
- [x] Better command line doc; make it clear that `slimpdm server` is preferable
- [x] In patches view, collapse the parts list unless expanded.
- [x] Anything that's a tooltip should be faint — `.note` had no CSS rule at all, so every one rendered at full body weight.
- [x] have a way to actually fetch a particular patch into a folder (default to tmp/patch_name)
- [x] KiCAD export (.zip the whole thing, for now, I guess?)
- [x] weight viewer breakdown
- [x] vendor data — `quotes/*.yaml`, price breaks, MOQ, cheapest-by-total, assembly cost at any build quantity
- [x] Redlines are no longer a gate. `--redline` waived the *whole* review gate, not just "a frozen revision exists and differs"; the warning is now purely front-end.
- [x] hotkey in the part view to open the base file (e.g. the one in cad/ ) in SOLIDWORKS. ctrl-o to open sldprt/asm, ctrl-shift-o to open slddrw. It is possible: the shell association, not COM, and only from the server — the page names the files and the server finds the working copy. Several files of that name put up a picker rather than refusing.
- [x] pull data from sc-inventree.thadhughes.xyz to populate /d/SC/hardware with vendor data, and give diffs on any properties (this is a one-off task, not something we'd ever do again). Run 2026-08-03: 18 vendor files, 98 priced parts, and a 52-part property report. `/d/SC/hardware/scripts/inventree-pull.py` reads `INVENTREE_URL` / `INVENTREE_TOKEN` from the environment and is deliberately NOT a slimpdm verb — nothing here should know InvenTree existed. It wrote `vendors/*.yaml` (one file per vendor and currency, never over a file it did not write; that directory is now `quotes/` and the shape is a list, so re-running it would need updating first) and *reports* property differences against the vault rather than applying them, because the vault is write-once and the fix belongs in SolidWorks.
    - [x] **A price break is quoted in the supplier's units.** McMaster's `qty: 1, price: 13.57` is a box of 100, so quantities multiply by `pack_quantity` and prices divide by it. Copied across unchanged it said a screw costs 13.57. Measured, not assumed: every pack SKU in the catalog carries one break between 12 and 14, while the SKUs with no pack quantity in the same file carry ordinary per-piece prices.
    - [x] The pull reads the quote files back through slimpdm's own loader afterwards and names every part offered by two files, because `cost` takes the cheapest total and a leftover file wins silently. It caught the shipped example files pricing SC-0303 at 1.26 against the real 13.57; they were illustrative by their own admission and are gone.
- [x] respect a slimpdm.config.json file in the root dir with these properties: `color` (accent, `#` optional) and `color-scheme` (light/dark/auto). `.yaml` accepted too. Editing it invalidates the generated pages, which bake it in.
- [x] writing patches out is now a **snapshot**: that patch and all priors, de-versioned to the original filenames so SolidWorks can open them, newest revision of each part only, with a checkbox to also write superseded ones into `superseded/`.
- [x] build specs are found anywhere in the project, by content (`sources:`), not in a hardcoded list of folders.
- [x] **lead time.** `leadtime:` on a quote and on a part (the part wins, the document's applies to the rest), holding the vendor's own words — `60-90 days ARO`, `in stock`, `about a week`. It started as `lead_days: <int>` and that was wrong: every real file had already pushed the hedge into a comment beside the number, which is the file telling you the fact is a phrase. Calendar days are derived for sorting and scheduling — slow end of a range, 7/5 for business days, a stated number beating "often in stock" — and never shown in place of what the vendor actually said. `cost` reports the longest among the offers it priced from and names the part that sets it; a priced part whose quote is silent is reported as unknown rather than counted as instant, which is what would let a schedule quietly rest on the parts that happened to mention a number.
- [x] **`/quotes` in the server** — every quote on file with what it is *today*, a by-vendor roll-up (derived, not stored: the unit is the quote), the parts covered, and an editor per file. Saving is validated by `quotes.read_quotes`, the same function `load` calls, so the page cannot accept a file that costing will later reject.
- [x] **a revision on every quoted part, required.** `rev:` — one number or a list — says what that line is a price FOR. It lives on the part, not on the quote: one email prices SC-0007 at V5 and SC-0012 at V3, and a quote-level default is how a part gets priced at a revision nobody wrote down for it, so one is refused rather than read. There is no "any revision" either — a rev was bumped for a reason, so a price from before it needs confirming rather than quietly carrying over, catalog parts included. All 102 lines in the 20 real files carry `rev: 5`, which is the whole vault.
- [x] **`/quotes` says what is missing.** A directory of quotes can only show what somebody already priced; the question at the end of a costing is the opposite one. The page ends with the purchased parts in the vault that have no quote at all (53 of 148 when this was written), each linking to the form, assemblies excluded because they are made rather than bought. Part numbers everywhere on those pages link into the vault, and one that does not is a number the vault has never heard of.
- [x] **several quotes in one file.** First as a `quotes:` list under a file header, then — once it was clear the header was the problem — as the whole shape: `vendors/` became `quotes/`, and every file in it is a plain list of quote objects with no header above them, each carrying its own vendor, kind, dates, currency, lead time and `revisions`. A file is a container and adds nothing; the earlier versions all let provenance depend on which file something was filed in. `parts:` is a mapping, so a part written twice in one quote was silently losing a price — both YAML and JSON keep the last of two identical keys. That is now caught in the parser and named; it had eaten a price in two of the eighteen real files (SERPAC's un-modded enclosure, AutomationDirect's second sensor variant), both since restructured. Superseding now keys on vendor AND sku, because "RB66P06B16B WITH MODS" is not a requote of "RB66P06B16B" and pricing a modified part at the catalog price is the silent kind of wrong.
- [x] **writing a quote down from the browser.** `write down a quote for this…` on any part page, and a part box on `/quotes`. Breaks are typed as they read in the email (`1 @ 3.39, 25 @ 2.85`). One email quoting six parts is one quote, so it can append a part into an existing file — as text, comments intact, refused if `parts:` is not where the lines would land. It never overwrites a price: a requote is a new quote, and the newest from a vendor is what prices a build.


### pause

- [ ] Vendor data is one round of design, not a finished system. No on-hand stock, no reservations, no currency conversion (a mixed-currency total refuses to label itself rather than adding dollars to euros), no quote expiry, no "who did we actually buy from last time".
- [ ] `cost` prices leaves only, so a subassembly you *buy* is priced correctly only because it has no BOM in the index. If a bought subassembly ever gets one, it will be priced as though it were made. WHAT NEEDS TO HAPPEN: if cost is not given, (or is given as a string like "unorderable" or "assembly") compute it from children. but if cost for a subassembly is given, then that overrides.
- [ ] KiCAD is a zip and nothing more — no netlist parsing, no BOM extraction, so a board contributes no line items to the cost of the assembly holding it.
- [ ] Job history is per-process; restarting the server loses it.
- [ ] `fetch --open` verification reads `IComponent2::GetPathName`, which returns the *stored* reference rather than where a document loaded from, so it cannot tell a real containment failure from a stale path.

