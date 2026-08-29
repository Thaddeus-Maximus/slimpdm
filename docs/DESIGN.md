Sometimes you just have to throw out everything but with the lessons you've learned.

New idea; let's look at this from workflow and dataflow primarially.

## Principles

- **SOLIDWORKS is the truth.** The `.SLDPRT`/`.SLDASM` holds metadata, BOM, and rev. The `.json` is an index — derived, and regenerable from CAD at any time. If they disagree, CAD wins and the index is rebuilt.
- **The vault stores files; the unit of versioning is (file, configuration).** `HHCS.SLDPRT` is one file holding `SC-0303`/`0304`/`0305`/`0308` as configurations. Metadata and `REV` live in **configuration-specific properties**, so each config versions independently. A part with one config is just the degenerate case.
- **The part number is the configuration's BOM part number** — `IConfiguration::AlternateName` with `BOMPartNoSource`, i.e. "part number displayed when used in a bill of materials". Not a custom property. This is already set throughout `cad-v5/`, which is what makes SolidWorks a complete source of truth rather than a partial one.
- **A staging directory is the unit of work.** Export to it, review it, merge it. Nothing reaches the vault unreviewed.
- **Only `compile` needs SolidWorks** (and `props`, for the migration). `compare`/`merge`/`fetch` are file operations — they run anywhere, no seat required.
- **Write-once**, except redlines (§Redlines).

## Commands

Installed once with `pip install -e hardware/scripts/pdm`, which puts a real `slimpdm` on PATH. It is an editable install, so code edits are live.

### Compile
`slimpdm compile <input-file> <output-dir>`

Takes an assembly or a part `<input-file>`. Writes to `<output-dir>`:
- the source `.SLDASM`/`.SLDPRT` and its `.SLDDRW` — **and nothing else from the CAD tree**. The drawing travels because it is authored input whose hash votes in the REV-bump check, and because a PDF is rendered from it. Derivatives never travel; they are produced below, with their `origin` recorded.
- the same for every child in the reference closure
- `<part>.json` per **part number** — metadata, BOM, rev
- `EXPORT.json` — what was exported, the source file's sha256, and every problem found

A part's `rev` is the **configuration's** REV, per the versioning unit. A drawing's title block resolves `$PRPSHEET:"REV"` against the **document**, so when a part carries both and they differ, the PDF and the record shipped beside it state different revisions — measured on SC-0250, whose drawing printed REV 6 while its record said 5. `props --apply --rev N` stamps the configuration level and leaves the document level alone, which is how they drift apart. The compile records `rev_doclevel` when they disagree and `compare` blocks on its presence: which one is real is a question for whoever owns the part, not something to pick by rule. Measured on `build/FULL`, 34 of 184 records carried the split, every one of them a configuration at 6 against a document still at 5 — a bulk symptom, not 34 judgement calls. `prune` is the standing answer: it deletes the document level outright, so there is only ever one value to read. It writes no values at all, which is what keeps it from flattening the configuration revisions it exists to protect.

The closure is built by two passes run to a **fixed point**: a component walk (`GetComponents`) and a dependency scan (`GetDocumentDependencies2`). Neither subsumes the other, and each discovers work for the other — an assembly reached only through an in-context reference still has a BOM to walk. Running them once each left `SC-A029`, a real subassembly, indexed with no `bom` at all and reported no problem while doing it.

#### Artifacts

The second half of the same command produces the `.step` / `.pdf` / `.dxf` / `.png` each part needs and **attaches them to that part's record**, so `merge` freezes revisions that are already complete. There is no separate step, deliberately: the vault is write-once, so a revision frozen without its artifacts can never gain them, and when this was two commands that gap caught both people who used the tool on its first day.

**The unit is the part number, not the file.** Each record carries its `config`, and that configuration is activated before the model is exported — which is what makes one `HHCS.SLDPRT` yield a distinct STEP for `SC-0304` (`M8x20`) and `SC-0305` (`M8x60`). V3 derived per filename and so produced nothing at all for any multi-configuration part.

| Role | Source | Notes |
|---|---|---|
| `step` | the model | in its own configuration |
| `dxf` | the model's flat pattern | attempted for every part; "no flat pattern" *is* SolidWorks' answer to "is this sheet metal", and it cannot fall out of step with the CAD the way an index can |
| `pdf` | the drawing | rendered once per drawing and copied for the other part numbers backing it |
| `png` | the model | shaded isometric, zoom-to-fit. 6600×5100 (SolidWorks uses print capture, not the viewport) at roughly 60 kB and 2.8 s per part |

**Regenerates by default.** `--recover-released` instead reuses an artifact from the V5 release in `cad_export/` where one exists (`origin: released`), which is right for exactly one job — compiling the generation that was actually released, where the released drawing PDF is the shop record, title block and all. For anything else it attaches a PDF describing geometry that has since moved, and it looks authoritative because it *is* authoritative, for a revision you are not compiling. The origin is recorded either way in `derive-manifest.json`.

Artifacts are rendered from the staging copies, not from the CAD tree, so a stray write during compilation cannot reach the source.

#### The title block

`--released-by XY`, `--release-date`, `--watermark` — input per run, not stored in the spec: who released a build, and when, is not a property of what the build contains. Before each PDF prints, every title-block field the tool controls is written **in memory** to a definite value:

| Field | Stamped | Not stamped |
|---|---|---|
| `WATERMARK` | `--watermark`, empty by default | same |
| `CHECKED BY`, `CHECKED DATE` | cleared | cleared |
| `ENGINEER`, `ENGINEER CHECKED DATE` | cleared | cleared |
| `RELEASED BY`, `DRAFTED BY`, `DRAWN BY` | the initials | cleared |
| `RELEASED DATE`, `DRAFTED DATE`, `DRAWN DATE` | `--release-date` or today, as `DDMONYYYY` | cleared |

**An empty watermark is what makes a PDF a release.** The drawings ship carrying "NOT RELEASED — NOT FOR PRODUCTION" and clearing it is the release act; setting it to anything else stamps that instead, for the builds that are not releases (`PRELIMINARY`, `FOR QUOTE`).

`--release-date` takes `YYYY-MM-DD` or `DDMONYYYY` and **refuses anything else**, at the front end, before SolidWorks opens. A misparsed date prints a wrong release date onto every drawing in the build and nothing downstream would ever question it.

Drawn and released take the same values because the release *is* the drawing event for this tree; the older drawings have no separate draftsman to credit. The drawing is closed without saving, so the on-disk SLDDRW is untouched — verified by mtime on every test.

Three of these are decisions rather than mechanics:

- **Omitted when re-rendering a historical revision.** Today's date on a drawing released months ago is a lie — or give `--release-date` the day it actually shipped. The web front end *requires* initials, because a build run from a browser is a release and an unsigned one is what the field exists to prevent; the CLI can omit them, which is how an unsigned re-render is done.
- **Cleared rather than left alone when omitted.** Measured on SC-0250: an untouched render prints the *blank drawing's* placeholders — `AAA` and `DDMONYYYY` — into the DRAWN row, where they read as a real signature to whoever holds the paper. Blank reads as unreleased, which is what a re-render is.
- **`CHECKED BY` is cleared, not filled with the releaser's initials** as it was under the InvenTree macro. The drawings carry both pairs and they are different claims: checking asserts a review a build has no way to know happened. The field prints blank for someone to sign.

Three name sets are written because the drawings carry three. Counted over all 130 drawings in `cad/`: `DRAFTED BY`/`DRAFTED DATE` on 95, `RELEASED BY`/`RELEASED DATE` on 35, `DRAWN BY`/`DRAWN DATE` on **none**. The two live spellings partition the set exactly — no drawing has both — and only `RELEASED` was being written, so the 95 older drawings printed whatever date was saved into the file (`02SEP2025`, `20JAN2026`, `00MON0000`) on every release, under a title block that had just been told a different one. `DRAWN` is kept despite matching nothing today: `Set2` creates a property that is absent, so an unused name costs one write into a document that is closed without saving, while a missing one costs a wrong date on paper.

`ENGINEER` and `ENGINEER CHECKED DATE` are cleared for the reason `CHECKED BY` is — the same claim, about a review the build cannot know happened. They are cleared rather than left alone because what sits in them is `-` beside `0000-00-00`, on all 73 drawings that have them, and a zeroed date in a signature row reads as a filled field.

The write is **not** wrapped in a blanket `except`, unlike the version it replaces. A failure there yields a PDF with "NOT RELEASED — NOT FOR PRODUCTION" across a released drawing, or an unstamped title block, and both look like ordinary output. It surfaces as a problem against the part instead.

Finishes by writing the release's own page (§Site), so a staging directory arrives browsable. `--no-site` skips it.

`--no-derive` indexes only, for iterating on structure where the slow half is pure cost; `merge` then refuses the result (§Compare). `--derive-only` is the inverse and the reason no separate `derive` command is needed — it generates artifacts into an existing staging directory, resuming after SolidWorks dies partway through, using **the same command line as a full run plus the flag**.

### Compare
`slimpdm compare <dir>`

Diffs `<dir>` against the vault. Outcomes, worst first — the first four block `merge`:

| Outcome | Meaning |
|---|---|
| **content changed, REV not bumped** | the main event; you owe a rev bump |
| **REV is not a positive integer** | `-`, `ANY`, blank — cannot be ordered |
| **no files listed** | the staging directory is incomplete |
| **no artifacts** | run `compile --derive-only`; the vault is write-once so a revision cannot gain them later |
| vault already has a higher revision | staged is behind; re-compile |
| new revision | will be added |
| already in the vault, identical | no-op |

**The bump decision reads design files only** — `role` in `source`, `slddrw`. Derivative hashes are recorded but do not vote, because SolidWorks derivative export is not byte-reproducible: 24 STEPs regenerated twice from identical unedited CAD came out 24 different files. Hashing them into the decision made re-exporting an untouched tree report every part as changed. Design doc §14.6.

**Warns when a staged revision is one no assembly will reach.** A frozen BOM names the exact child revisions it was built from, so revising a part in isolation does not propagate: `SC-0019.V6` can be frozen while every assembly containing it still resolves `SC-0019.V5`. Compiling only the parts you edited — which is what a build spec is *for* — is exactly when this happens. Reported, not blocked: releasing a part on its own is legitimate, and so is revising parents in a later patch.

Not implemented, though earlier drafts of this document promised them: "REV bumped, content identical", "files no longer referenced", and index/CAD staleness detection.

### Merge
`slimpdm merge <dir>`

Runs `compare` first, implicitly. Refuses on any blocking outcome. Otherwise applies `<dir>` to the vault as new revisions.
- `--redline` required to overwrite an existing revision (§Redlines).
- `--select <file>` freezes only the revisions a selection file names — saved from the Merge view, which is where you tick them. A malformed or empty selection is refused rather than treated as "no filter".
- `--name` and `--note` describe the patch; both land in `PATCH.yaml`.
- **Not implemented:** refusing when the vault moved past `EXPORT.json`'s base. `EXPORT.json` records the base hash, but nothing checks it, so two people staging the same part concurrently is currently detected only by the content diff — see §Deferred.

### Fetch
`slimpdm fetch SC-A001.V4 <dir>`

Materializes that revision and everything it pins into `<dir>`, version suffixes stripped so SolidWorks resolves them.

Materialized files are set **read-only** — they are a historical record, and the attribute makes an accidental save fail loudly rather than silently producing a file belonging to no revision.

**Verification (`--open`) does not currently work, and the reason matters.** It walks components and asserts every resolved path lives inside `<dir>`, but it reads `IComponent2::GetPathName`, which returns the reference **stored** in the parent — not where the document actually loaded from. Measured: with `cad/` renamed away entirely, all 17 affected components still reported `D:\SC\hardware\cad\...`, paths that did not exist, for components that had not loaded at all. So the check cannot presently distinguish "loaded from outside the set" from "carries a stale stored path", and it reports 25 of 287 on a set whose files are all present. Fixing it means asking `GetModelDoc2()` where the document really came from, and treating "not loaded" as a failure rather than a pass. Until then `fetch` is useful and `--open` is not; see design doc §14.7.

## Data model

```
vault/SC-0002.V3.SLDPRT      # write-once, LFS
vault/SC-0002.V3.json        # index for that revision
```

`SC-0002.V3.json`:
- `pn` — from the configuration's BOM part number, not a custom property
- `rev`, `source` (file name), `config` (configuration this pn *is*), `files[]` (name + `role` + sha256). `role` is `source`, `slddrw`, `step`, `pdf` or `dxf`, and the split between the first two and the rest is what `compare` reasons with.
- `description`, `material`, `finish`, `weight` — read from that config's properties
- **`prop_*`** — a custom property whose name collides with a structural key above, kept rather than dropped. These models carry a make/buy property named `SOURCE`; spreading metadata last let it overwrite the source *filename* on 14 part numbers, and `fetch` reads `source` to find the root file.
- `bom[]` — `{pn, rev, qty}`. **`rev` is what pins the tree**: `SC-A001.V4` names the exact child revisions it was built from, so `fetch` is deterministic and mixed revisions are the normal case, not an edge case.
- `refs[]` — `{pn, rev}` for files this one needs that are **not** components: mirror sources, derived parts, in-context references. `GetComponents` cannot see these, so on SC-A019 twelve of them sat outside the closure — and a missing parent is worse than it looks, because SolidWorks then loads it from `cad/` and resolves *its* children there too. Twelve gaps pulled 25 of 287 references out of the materialized set. `fetch` walks `bom[]` **and** `refs[]`; a file reachable through neither materializes as a reference dangling back at the working tree.
- `geometric_rep: true` — a modelling helper (`SC-0036_INNER`), flagged rather than omitted. It has to travel, because the assembly will not open without the geometry, but costing and purchasing must skip it.

One file can back several part numbers: `SC-0303.V5.json` and `SC-0304.V5.json` both have `source: HHCS.SLDPRT` with different `config`. Because the vault is write-once, editing config `M8-60` bumps only `SC-0305` — `SC-0304` keeps pointing at the file blob it was frozen with. LFS dedupes the unchanged blobs.

No release-tag files. `SC-A001` rev 4 *is* V4 of the machine (V3 §12.2 — that part was right).

## Revisions — SOLIDWORKS `REV` is the source

The human bumps `REV` in SolidWorks before exporting. `merge` records it; it never assigns one. `compare` exists largely to catch the case where you forgot.

**⚠️ The existing `REV` data will not support this as-is.** Distribution across 376 rows of `cad/PARTS.csv` (V3 §12.1):

| `1` | `-` | `2` | `ANY` | `3` | `0` | blank |
|---|---|---|---|---|---|---|
| 303 | 49 | 12 | 9 | 1 | 1 | 1 |

Two thirds say `1`; **59 rows are non-numeric and cannot be ordered at all**. This is why V3 rejected `REV` and had `checkin` assign `last+1` instead.

Under V4 this is a *data* problem rather than a design flaw — CAD is the truth, so the fix is to clean the truth. Handled by a one-time migration (§Migration). `compile` records whatever `REV` it finds, including blank; **`compare` is what refuses to order a non-numeric one**, so nothing rotten reaches the vault. That split matters in practice: a staging directory is still useful for a development release when the revisions are not merge-ready.

## Migration — `slimpdm props`

A pass over a CAD directory — `--cad-dir` (default `cad-v5/`), in this order:

1. For every part/assembly, for every configuration: copy metadata from **document-level custom properties** into **configuration-specific properties**.
2. Stamp `REV` on every configuration — `--rev`, default 5.
3. **Only with `--delete-doc-props`:** delete the migrated names from document-level custom properties. Left in place by default, because of the drawing-annotation risk below.

Read-only by default; `--apply` to write.

**It rewrites and saves every file it touches, so every one of them changes bytes.** That is not incidental: it means the migrated tree can no longer be compared by hash against a vault seeded from the unmigrated one. Running it over `cad/` on 2026-07-30 rewrote 456 files, after which every part of `SC-A013` reported "content changed" against the frozen V5 — true, and not what you want it to mean. **Migrate a working tree with the `--rev` of the generation it is becoming**, not the one it came from.

**Risk: drawing annotations.** Notes using `$PRP:"DESCRIPTION"` read document-level properties; `$PRPSHEET:` reads the referenced model's, honouring the view's configuration. Deleting document-level properties can blank a note that used `$PRP:`. Check a drawing with linked notes before running `--apply` over everything.

## Redlines

Write-once is the norm. A redline overwrites an existing revision in place and needs `--redline` plus explicit confirmation. It should be recorded in the revision's `.json` — who, when, why — because it breaks the guarantee everything else relies on.

## Deferred

- **Locking / checkout.** Punted. Export-and-compare covers most of what it protected — detection after the fact rather than exclusion. There is no `checkout` command and working files are not read-only.
- **`EXPORT.json` base enforcement in `merge`** (§Merge). The one piece of concurrency protection the design assumed and does not have.
- **`fetch --open` verification** (§Fetch). Broken rather than missing.

## Inventory
- have SC-1234.V4.vendor.json files in `vendors/`
- these files should be auto-started with info from a prior version and any changes made in the version bump
- but then we'll manually tweak each one

## Web interface

Two commands, sharing one renderer.

### Site
`slimpdm site <dir>`

Writes a browsable `index.html` — for a staging directory, or for the vault. Needs no SolidWorks, no server and no network: open the file, or zip the directory and hand it to a vendor. `compile` runs it automatically.

**Release mode** — sortable table with a column per file type (so a missing DXF is a gap you can see down a column, not something you notice by counting), a card view, and a **Merge** view showing what `merge` would do: the vault's revision beside the staged one, per part, with checkboxes and a button that saves a selection file. A part whose content differs without a REV bump is selectable as a redline, unchecked by default.

**Vault mode** — every part number with its revision history, a timeline per part saying which patch froze each revision and which design files changed since the one before, and a patches view of what each merge froze. Never writes into the vault; output goes to `build/vault-site`.

**Detail page per part** — the drawing PDF in a frame, the full nested BOM (following pinned revisions in vault mode), every parent that uses it, and links to every artifact. **J** and **L** step to the previous and next part, and keep working with focus in the PDF, because a browser's PDF viewer is a plugin the page cannot read keys from — so the page simply does not let it keep focus.

Thumbnails are generated here rather than by `compile`: the full-resolution PNG is the artifact and belongs in the vault; a 400px JPEG is presentation, and generating it at compile time would freeze it into a revision as though it were a deliverable.

### Server
`slimpdm server`  → `http://127.0.0.1:8713`, opens a browser

Browse the vault and the builds, create a build spec, edit one and run it, review and execute a merge, request a fetch, watch a job's log as it runs.

**New build specs** come from the front page: a name, a directory (every top-level directory holding CAD, discovered — the same list guards the request), and the spec's YAML, pre-seeded with the `sources:` key. It refuses a source that is not there rather than writing a spec that fails an hour into a compile, saves the text as typed rather than a re-dump of the parse, and creates and opens the spec **without compiling** — naming a release and spending an hour of SolidWorks are separate decisions.

The spec page carries the title-block fields — released by (required, remembered between runs), release date (defaults to today), watermark (blank) — and the confirmation states what is about to be stamped onto every drawing in the build.

A finished compile links to its build and **not** to merge. The Merge view is reached from the build's own page, after reading it.

**The CLI is not going anywhere.** Both front ends call `api.py`, which is the only place an operation is orchestrated — the server neither reimplements a command nor shells out to one, so neither path can rot while the other is used.

- **127.0.0.1 only.** Every action writes to the tree and one writes to the write-once vault, so nothing else can reach it and there is no login to get wrong. `--host` exists and warns.
- **One worker.** There is one SolidWorks and two compiles would fight over it — documents left open by one run resolving references for the other is the hazard the whole system exists to prevent (design doc §5.1). Even fast operations queue, because `merge` reads a vault a running compile may be about to write.
- **Every action is confirmed server-side.** A POST without a matching token is refused whatever the page did.
- **Merge is reachable from one place**: the Merge view, where what would be frozen is on the screen above it. Not the front page, not the header.

Pages are regenerated when the records are newer than the page — or when the renderer is, without which every page written before a change keeps being served and the fix looks broken.

## Carry over from V3

`solidworks.py` (COM export — `ExportToDWG2` reporting failure on success, STEP being in inches). Exactly what `compile` needs.

`derive.py` was **rewritten, not carried over**. V3's version located CAD as `cad_dir/{pn}.SLDPRT`, which cannot express one file holding several part numbers, so every multi-configuration part got no derivatives at all; and once the V3 index was removed its `run()` raised `SystemExit` unconditionally, leaving the command entirely dead. It now drives off the staging directory and activates each record's configuration.

`solidworks.py` has since been ported from pywin32 to **comtypes**, which was not a tidy-up: `GetPackAndGo` is unreachable through `IDispatch::Invoke` and works over the vtable. That deleted the marshalling-retry apparatus, and introduced two new sharp edges — inverted return-value order, and `IModelDoc2` not reaching `IAssemblyDoc`/`IPartDoc`/`IComponent2` members. Design doc §14.5.

Discard: the InvenTree importer, the part-number-keyed vault, index-driven seeding.
