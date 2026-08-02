#sc

# slimpdm — Design

Design for replacing InvenTree with a file-based PDM. Companion to [`slimpdm.md`](SC%20PDM.md), which states the requirements. This document states the *shape*.

Status markers: **DECIDED** / **OPEN** / **DEFERRED**.

**This document is a record of reasoning, and much of it is historical.** V4 (see
[`DESIGN.md`](SC%20PDM%20V4.md)) replaced the shape described in §1–§12 while keeping the
arguments that produced it. §S below is what actually exists; where a section describes a
command or a layout that no longer exists, it is kept for *why*, not *what*. Decisions
that were made and then reversed are in [Appendix A](#appendix-a--abandoned-decisions),
with what displaced them.

---

## S. Status — 2026 August

**The whole cycle runs, from the command line or a browser.** `compile` is the
only operation that needs SolidWorks.

```
slimpdm compile cad-v5/V5.build.yaml     # CAD -> staging: index, BOM, artifacts, page
slimpdm compare build/V5                 # the review gate
slimpdm merge   build/V5 --name v5-seed  # freeze as a patch
slimpdm fetch   SC-A001 build/view       # materialize a revision, read-only
slimpdm site    vault                    # browsable pages
slimpdm server                           # all of the above, from a browser
```

Installed with `pip install -e hardware/scripts/pdm`.

**`api.py` is the only place an operation is orchestrated.** `cli.py` parses
arguments and calls in; `server.py` handles requests and calls in. Neither
front end reimplements a command or shells out to one, so neither can become
the path nobody tests.

| Piece | State |
|---|---|
| `compile` — index, BOM, artifacts, page | **works** — 163 files, 174 part numbers, 449 artifacts on the V5 generation |
| One open per (file, configuration) | **written, not yet run** — see below |
| Per-configuration artifacts | **works** — one `HHCS.SLDPRT` yields distinct STEP/PNG for SC-0303/0304/0305/0308/0321 |
| `compare` review gate | **works** — blocks on REV problems and missing artifacts; warns on revisions no assembly will reach |
| Patch vault | **works** — `vault/2026AUG01-1040-v5-seed/`, 174 revisions |
| `fetch` | **works** — SC-A001 → 148 parts / 572 files, written read-only |
| `site` | **works** — release and vault modes, table/cards/merge views, per-part pages, J/L navigation |
| `server` | **works** — browse, edit and run a spec, review and run a merge, fetch, job log |
| Build specs | **works** — `cad-v5/V5.build.yaml` names a release; sources share one closure |
| YAML index | **works** — 704 records converted, no value or type changed |

**Outstanding, in the order it matters:**

1. **No compile has run since the single-open restructure.** The walk was folded
   so that components, metadata and artifacts come out of one open per (file,
   configuration) instead of two passes. Statically verified only. It touches
   the core walk, so the first run is worth watching — check that the artifact
   set matches `build/V5`.
2. **`fetch --open` verification is broken**, not merely unused. It reads
   `IComponent2::GetPathName`, which returns the *stored* reference rather than
   where a document loaded from, so it cannot tell a real containment failure
   from a stale path. §14.7.
3. **`merge` does not enforce `EXPORT.yaml`'s base.** The hash is recorded and
   nothing reads it, so two people staging the same part concurrently is caught
   only by the content diff. With no checkout either (Appendix A), this is the
   whole of the concurrency story.
4. **`SC-A011`'s `Mirror` configuration has no part number** — it defers to its
   parent, so it cannot enter the vault. A data fix in SolidWorks.
5. **`cad/` is migrated but unmergeable.** `props --apply` rewrote all 456
   files, so every one differs from the frozen V5 by bytes. It needs `--rev 6`
   before it can merge as a generation of its own; §14.8.
6. **Job history is per-process.** Restarting the server loses it, so a
   compile's log is gone the next morning.
7. **Screenshot framing is loose** — SolidWorks uses print capture (6600×5100),
   not the viewport. Cosmetic; the fix needs the `swTiff*` preferences out of
   the constants typelib.

**`scripts/pdm/check_unbound.py`** reports names a function reads that nothing
binds. It exists because that failure — an edit deleting the line that *defined*
a local while leaving the lines using it — shipped twice in one day, compiling
and importing cleanly both times, and cost a compile run and a page load.
Run it after editing; `compileall` does not resolve names.

---

## 0. Why not "just use git for CAD"

An earlier draft proposed putting metadata in git next to the CAD and letting commits *be* the revision history. Rejected for one concrete reason:

**SolidWorks resolves references by path on disk, and `git checkout` is tree-wide.** An assembly at rev 5 normally contains children at rev 3, rev 7, rev 1 — a mix corresponding to no single commit. Git gives per-file *history* but not per-file *retrieval*: you can't materialize rev 4 of one part next to rev 5 of another.

**Revision is per-part and independent. The storage model has to reflect that.**

Note what this argument does *not* say. It's an objection to git commits as the revision mechanism — not to git as storage. Once revisions are encoded in *filenames* (`SC-1234.V5.SLDPRT`), every revision exists on disk simultaneously and retrieval never needs a checkout. Git underneath that is just sync and backup, which it does well. See §2.3.

---

## 1. The model

Three tiers, with a hard rule about who may write to each:

| Tier | Path | Mutability | Naming |
|---|---|---|---|
| **Working set** | `cad/` | editable, but **read-only until checked out** (§6) | `SC-1234.SLDPRT` — bare, no version |
| **Vault** | `vault/` | **write-once.** Never edited, ever. | `SC-1234.V5.SLDPRT` — version in the name |
| **Part** | `pdm/parts/` | tool-written, git-tracked, **mutable** | `SC-1234.json` |
| **Revision** | `pdm/revisions/` | tool-written, git-tracked, **immutable** | `SC-1234.V5.json` |

The invariant that makes assemblies work:

> **The version suffix exists only on frozen artifacts. Anything SolidWorks opens for editing uses bare filenames.**

`SC-A123.SLDASM` references `SC-1234.SLDPRT`, never `SC-1234.V5.SLDPRT`. Materializing a historical assembly means copying frozen files *out* of the vault while stripping the suffix. §5 is entirely about getting this right.

The same rule governs the index: **bare name = mutable, versioned name = frozen.** One idea, applied twice.

**DECIDED.**

---

## 2. Vault

```
vault/
  SC-1234.V5.SLDPRT
  SC-1234.V5.SLDDRW
  SC-1234.V5.pdf
  SC-1234.V5.step
  SC-A123.V5.SLDASM
  ...
```

- **Write-once, no exceptions.** Nothing ever modifies a file under `vault/`. New revision = new files, always.
- **Read-only on disk.** `checkin` sets the read-only attribute on every file it writes. Combined with git tracking the vault, an in-place modification shows up as *both* an attribute violation and a `git status` diff.
- **Integrity by hash.** Every file's `sha256` is recorded in the frozen index at check-in; `slimpdm check` re-verifies. Read-only is a speed bump; hashing is the actual detector.

### 2.1 Derivatives ARE frozen here

An earlier draft said derivatives are build artifacts that shouldn't be stored. That reasoning was entirely about git bloat and doesn't survive contact with the actual requirement:

- The released PDF of a drawing is the shop/legal record of what was manufactured. Regenerating it in three years from rev-5 CAD under a newer SolidWorks may not reproduce it.
- A STEP sent to a vendor is what they quoted and cut against.

So `vault/` stores frozen derivatives alongside frozen CAD. `build/` remains a gitignored scratch directory for regenerating derivatives of *working* files. Different purposes, different rules.

**What gets exported, per part:**

| Artifact | When | Notes |
|---|---|---|
| `.step` | always, if there's a CAD source | Sheet metal exports in the **bent** configuration. |
| `.pdf` | if a `.slddrw` exists | The shop/vendor drawing. |
| `.dxf` | `type == SHEETMETAL` | **Flat pattern** — this is what drives the laser. |

DXF was missing from an earlier draft of this document. It is not optional: 21 of the catalog's parts are sheet metal and a flat pattern is the only artifact that lets them be cut.

**Derivatives must exist before `checkin`, not after.** Write-once means a frozen revision's `files[]` list can never gain an entry — backfilling a missing DXF would mean editing a frozen file. So derivative export is a prerequisite of check-in, which is why `derive` lands before the vault in the phasing table.

### 2.1.1 `origin`: released vs regenerated

Each frozen file record carries an `origin`:

- **`released`** — the artifact produced by the actual release. The authoritative shop record.
- **`regenerated`** — exported later from frozen CAD of that same revision.

The distinction matters only for drawings. A PDF carries title-block state — `CHECKED BY`, `CHECKED DATE`, and the `WATERMARK` overlay, all of which the old InvenTree macro manipulated at export time — so a PDF regenerated today would stamp today's date onto a revision released months ago. STEP and DXF are pure geometry with nothing to sign; a STEP regenerated from frozen V5 CAD is exactly as valid as one exported the day V5 shipped.

Recording `origin` rather than refusing to regenerate lets the vault be complete *and* honest. `check` reports the counts; nothing is silently passed off as something it isn't.

### 2.2 Naming: `.V5.` not `-V5`

Existing files in `cad_export/` use `SC-0002-V5.pdf`. Switch to the dot form: hyphen is already a meaningful separator in part numbers, so `SC-0036-30IN-V5` is ambiguous to parse where `SC-0036-30IN.V5` is not.

Parsing rule: **split on the last `.` before the extension.** `SC-0036-30IN.V5.SLDPRT` → pn `SC-0036-30IN`, rev `5`.

### 2.3 The vault lives in git, via LFS

**DECIDED: git.** This is coherent (see §0) and buys real things:

- Off-machine backup and sync with no new infrastructure. Answers "where does the vault live" and "who backs it up" in one move.
- `git status` is a write-once violation detector, complementing the read-only attribute and the hash check.
- A second machine is `git clone`.

**The cost is that repo growth becomes structural rather than accidental.** SLDPRTs are binary and don't delta-compress, so every revision of every part lives in every clone forever. At ~640 parts, one full revision pass over the catalog is plausibly 1–3 GB. The repo is already at 7.3 GB from committed derivatives.

**DECIDED: git-lfs.** Pointers in git, blobs in an LFS store — clone doesn't drag the whole history, and `git lfs pull --include="SC-A123.*"` fetches only what's needed. Precisely the problem LFS was built for. ✅ **Stood up in Phase 4** on the self-hosted remote — `git.thadhughes.xyz/stockcropper/stockcropper-hw` (Gitea; LFS must be enabled per-repo in Settings → Advanced before the first push, or the push fails at the transfer stage after doing all the work).

**Recommended alongside: a separate vault repo** (`sc-vault` beside `sc-hardware`). Keeps the index repo small, fast, and cloneable by anyone who only needs BOMs and pricing — which is what purchasing touches. Cost is two repos to keep in step. This also sidesteps the existing 7.3 GB: a fresh vault repo starts clean, and the old repo's bloat becomes a separable problem rather than a blocker.

**NOT TAKEN, for the record.** Phase 4 seeded `vault/` into the existing `stockcropper-hw` repo rather than a separate `sc-vault`. That was the simpler path and it works, but it forgoes both benefits above: the index repo is not independently cloneable by purchasing, and the vault did not get a clean start — so the 7.3 GB below stays coupled to it. Revisit if clone times become the complaint; splitting later is a `filter-repo` job either way, which is the same cost as §11.

### 2.4 No redlines

*(Considered and dropped.)* An earlier draft proposed redlines as marked-up revisions with an `R` suffix (`SC-1234.V5R1`), carried over from InvenTree's `RELEASE_STATE=redline`.

Release state (§4.1) makes them redundant. "Provisional markup of a released part" is just **the next revision, unreleased** — same meaning, on an axis that has to exist anyway. The only thing the `R` suffix bought was not consuming a revision number, and revision numbers are free.

One axis: frozen → released. Two overlapping mechanisms for "not yet trustworthy" is how the InvenTree design got complicated in the first place.

### 2.5 Flat vault — a note

The vault is flat rather than sharded into `vault/SC-1234/` subdirectories. Simpler, and `SC-1234.V*` globs work fine.

Be aware of the arithmetic: ~640 parts × ~5 revisions × up to 4 files each ≈ **13,000 files in one directory.** NTFS handles that, and globbing is fine, but Explorer becomes unpleasant. Sharding is a one-line change to the path builder if it ever bites, so keep vault paths behind a single `vault_path(pn, rev, ext)` function rather than string-concatenating them at call sites.

---

## 3. Index

Two kinds of file, following §1's invariant.

### 3.1 The part — `pdm/parts/SC-A123.json`

Mutable, one per part number, lives as long as the part does.

```json
{
  "pn": "SC-A123",
  "latest_rev": 5,
  "released": [5],
  "suppliers": [
    { "vendor": "McMaster-Carr", "sku": "6338K417", "pack_qty": 1.0,
      "currency": "USD", "price_breaks": [{"qty": 1.0, "price": 1.84}] }
  ],
  "working": {
    "source": "cad/SC-A123.SLDASM",
    "drawing": "cad/SC-A123.SLDDRW",
    "sha256": "3f9a...",
    "extracted_at": "2026-07-27T14:32:11",
    "description": "SPOOL ASSEMBLY",
    "type": "WELDMENT",
    "material": "A36 STEEL",
    "weight": { "value": 12.4, "unit": "lb" },
    "bom": [
      { "pn": "SC-1234", "qty": 2 },
      { "pn": "SC-0036-30IN", "qty": 1 }
    ]
  }
}
```

**Split by lifetime, not by mutability.** Three different things used to be
flattened together here, and separating them is what makes the file readable:

| Field | Lifetime |
|---|---|
| `latest_rev`, `released` | part-level; spans every revision |
| `suppliers` | part-level; **re-quoting a part is not a design revision** |
| `working.*` | a *preview of the next revision*, scraped from whatever CAD is on disk now |

Everything under `working` is per-revision data that simply hasn't been frozen
yet — at check-in it becomes the revision snapshot verbatim. Keeping it nested
stops it being mistaken for part-level truth.

**Sourcing lives here, not in a separate tree.** An earlier draft had
`pdm/vendors/*.json`, justified by write-path separation (engineering writes
part files, purchasing writes vendor files). That was wrong on two counts: it
violated the design's own one-file-per-part rule, and the separation it bought
was illusory — `latest_rev` and `released` are *also* non-SolidWorks fields that
`extract` has to preserve, so extract must do targeted key updates regardless of
where sourcing lives.

**Working BOM lines carry no revision.** The working set is "whatever is on
disk," which §1 says is bare filenames. Pinning a revision here would also be
unwritable whenever a child is dirty, since a dirty child has no frozen
revision to name.

### 3.2 A revision — `pdm/revisions/SC-A123.V5.json`

**Immutable. Written once by `checkin`, never touched again.** Sits beside
`vault/SC-A123.V5.SLDASM`.

```json
{
  "pn": "SC-A123",
  "rev": 5,
  "date": "2026-07-20T11:04:00",
  "by": "thad",
  "note": "increased flange thickness",
  "description": "SPOOL ASSEMBLY",
  "type": "WELDMENT",
  "material": "A36 STEEL",
  "weight": { "value": 12.4, "unit": "lb" },
  "files": [
    { "name": "SC-A123.V5.SLDASM", "role": "source", "origin": "released", "sha256": "a1b2..." },
    { "name": "SC-A123.V5.pdf",    "role": "pdf",    "origin": "regenerated", "sha256": "e5f6..." }
  ],
  "bom": [
    { "pn": "SC-1234",      "rev": 3, "qty": 2 },
    { "pn": "SC-0036-30IN", "rev": 1, "qty": 1 }
  ]
}
```

**Separate directory, deliberately.** Revisions accumulate forever while parts
do not, so mixing them in one listing means `pdm/parts/` grows without bound and
stops being browsable. `pdm/revisions/` is append-only by construction: every
file in it is immutable, so a `git diff` touching one is always a bug.

Note `released` is *not* here. Blessing happens after freezing (§4.1), and a
mutable field inside an immutable file is a contradiction.

### 3.3 The critical field: frozen BOM lines carry child revisions

**`bom[].rev` in a frozen file is the single most important field in the design.**

Under the rejected git model, tree-pinning came free with a checkout. With independent per-part revisions, *nothing* provides it — so the as-built child revision must be recorded explicitly at check-in. This is the manifest `get` walks to know which frozen child files to pull, and it's what makes "open the assembly exactly as it shipped" possible at all.

Keep `pn` and `rev` as **separate fields**, not packed into one string (`"SC-1234.V4"`). Costing, `where-used`, and vendor joins all key on the bare PN, and every one of them would otherwise re-parse the string. The packed form is for *filenames*, where there's no alternative; JSON has structure, so use it.

The asymmetry is deliberate and worth restating: **working BOM lines never have a rev, frozen BOM lines always do.**

### 3.4 Formatting is a contract

Tool-written and git-tracked, so writers must emit: 2-space indent, **fixed key order** (per `schema.json` declaration order, not alphabetical), LF endings, trailing newline, numbers as numbers. Without this, every extraction produces a spurious whole-file diff.

One `write_part()` in the library enforces it; nothing else writes these files.

Frozen files never change after creation, so a clean `git diff` on `pdm/` shows exactly two things: rewritten working files, and newly added frozen ones. **A modification to an existing `*.V*.json` is always a bug.** `check` treats it as an error.

### 3.5 Field ownership — `pdm/schema.json`

```json
{
  "version": 1,
  "fields": {
    "description": { "type": "string", "owner": "sw" },
    "type":        { "type": "enum",   "owner": "sw",
                     "values": ["PURCHASED PART", "MACHINED PART", "MACHINED TUBE",
                                "SHEETMETAL", "SHEET PLASTIC", "WELDMENT", "3D PRINTED"] },
    "material":    { "type": "string", "owner": "sw", "computed": true },
    "weight":      { "type": "qty",    "owner": "sw", "computed": true },
    "finish":      { "type": "string", "owner": "pdm" },
    "vendor":      { "type": "string", "owner": "pdm", "file": "vendors" },
    "cost":        { "type": "qty",    "owner": "pdm", "file": "vendors" }
  }
}
```

- `sw` — SolidWorks custom property is authoritative; PDM mirrors it, never writes back.
- `pdm` — the JSON is authoritative; SolidWorks has no meaningful value.
- `computed: true` — SolidWorks *derives* it (mass properties, material assignment). Writing it back isn't just unwise, it's meaningless.

**DECIDED: unidirectional SW → PDM for v1.** No write-back is built. Ownership is declared now so enabling it later is config plus one function, not a redesign.

### 3.6 Conventions carried forward

- **Underscore = geometric representation.** Any PN containing `_` (`SC-0036_INNER`) is a modeling helper — skipped in BOM walks, never gets an index or vault entry.
- **Part numbers come from the SolidWorks BOM**, not filenames: config `AlternateName` → config `Name` → filename stem.
- **Length variants collapse to one field**, replacing four InvenTree rows plus a self-healing reconciler:
  ```json
  { "pn": "SC-0036-30IN", "stock_of": { "pn": "SC-0036", "qty": 2.5, "unit": "ft" } }
  ```
  Conversions: `FT ×1`, `IN ÷12`, `CM ÷30.48`, `MM ÷304.8`.
- **`-CUT{n}{unit}` is dropped outright**, not deprecated-with-warning. `check` errors on it.
- **Circuit boards are ordinary parts.** `SC-B001` gets an index entry, a revision sequence, and vault files (Gerbers, BOM, assembly drawing, STEP) exactly like a machined part. Its internal component BOM — every resistor and connector — stays in KiCAD and with the PCBA house, and never enters this system. `ecad/` already tracks board revisions by directory name (`SC-B001`, `SC-B001-V5`, `SC-B001-V6`), which maps onto revisions directly.

---

## 4. Check-in

`slimpdm checkin SC-A123 [--rev N] [--note "..."] [--cascade]`

1. Extract current metadata + BOM from SolidWorks (§7).
2. **Dirty check** — compare against the latest frozen revision on **two** axes: file hashes *and* the metadata block (description, type, material, finish, weight, BOM). Unchanged on both → refuse; nothing to check in. Changed on either → proceed.
3. **Child gate** — if any child's working file is dirty, refuse by default. `--cascade` freezes the whole dirty subtree bottom-up. *(An assembly frozen against unfrozen children has an unwritable `bom[].rev` — there'd be no child rev to name.)*
4. Export derivatives (PDF, STEP) from the working files.
5. Copy CAD + derivatives to `vault/` as `SC-A123.V{n}.*`. Abort if any target exists — write-once is enforced, not assumed. Set read-only on each.
6. Write `pdm/parts/SC-A123.V{n}.json` — files with hashes, resolved child revs, author, date, note.
7. Rewrite `pdm/parts/SC-A123.json` with the new `latest_rev`.
8. **Set `cad/SC-A123.SLDPRT` and its drawing back to read-only** (§6).
9. Commit `pdm/` (and `vault/`, if same repo).

**Dirty detection is by hash, not mtime** — comparing a saved file against a byte-for-byte copy of itself, so it's exact, and strictly better than InvenTree's deepest-mtime walk. One residual false positive: SolidWorks rewrites internal metadata on save, so opening a part and saving it without real changes reads as dirty. Same annoyance the mtime gate had, no worse.

Note that checkout does **not** imply change. A part can be checked out, examined, and checked back in untouched — step 2 catches it and `slimpdm undo-checkout` is the right exit.

**Metadata-only revisions are first-class.** A new vendor, a corrected description, a finish change — the CAD file is byte-identical but the revision is real, and step 2's second axis is what allows it. This is the normal case for purchased parts (§13, Q3), which get revisions without anyone ever editing their geometry. The frozen file records the same `sha256` as the prior revision; that's expected, not an error.

**A released revision can never be overwritten.** Not by policy — structurally. `checkin` always allocates `last + 1` and never targets an existing revision; step 5 aborts if any vault target already exists. `--rev N` may only *skip ahead* to an unused number, never reuse one. Combined with the vault's read-only attribute and the hash check, released files are protected three ways over.

### 4.1 Frozen ≠ released

Checking in **freezes** a revision: an immutable snapshot now exists. That is not the same as saying it's fit to manufacture. A revision gets **released** when someone decides it's production-ready — after review, first article, or test. Two events, separated in time, and the gap between them is where most engineering actually lives.

```
checkin  →  V6 frozen (immutable snapshot, not yet trustworthy)
   ...review, test, first article...
release  →  V6 released (purchasing and the shop may act on it)
```

**Where the status lives.** It cannot live in the frozen file — that file is immutable by definition, and release happens after it's written. So release state lives in the **mutable working index file**, `pdm/parts/SC-A001.json`:

```json
{
  "pn": "SC-A001",
  "latest_rev": 7,
  "released": [5, 6]
}
```

A list, not a single value, so a revision can be skipped — V7 frozen but never blessed, while V5 and V6 both shipped. Since `pdm/` is git-tracked, **git supplies the audit trail for free**: who released what and when is `git log -- pdm/parts/SC-A001.json`. No hand-rolled event log needed.

*(Alternative considered: append-only release-event files, `pdm/releases/SC-A001.V6.json`, whose existence is the state — congruent with §6.1's "the attribute is the state." Rejected as ceremony: it hand-rolls an audit trail git already provides, and adds a file kind to maintain. Revisit only if release records ever need to be self-contained outside the repo.)*

**What it gates:**

| Command | Behavior |
|---|---|
| `bom` | **Released revisions only, by default.** `--include-unreleased` to see work in progress. |
| `pack` | Refuses on an unreleased revision without `--force`. Data packs go to vendors and the shop. |
| `get` | Works on anything. Inspecting a draft is a normal thing to want. |
| `checkin` | Never auto-releases. Freezing and blessing stay separate acts. |
| `site` | Shows state per revision — released or frozen-only. |

This is InvenTree's `RELEASE_STATE` reduced to what it was actually for. There, it needed a tri-state plus mtime gates plus attachment backups because the underlying files were mutable and could drift. Here immutability is handled by the vault, so all that's left is the one bit that carried real meaning: **is this fit to build?**

---

## 5. Materialization — `slimpdm get`

`slimpdm get SC-A123 [V5] [--into DIR] [--open]`

Reads `pdm/parts/SC-A123.V5.json`, walks its `bom[]` recursively resolving each child's pinned rev, and copies every required file out of the vault into one flat directory, **stripping the version suffix**:

```
vault/SC-A123.V5.SLDASM   →   <tmp>/SC-A123.SLDASM
vault/SC-1234.V3.SLDPRT   →   <tmp>/SC-1234.SLDPRT
vault/SC-0036.V1.SLDPRT   →   <tmp>/SC-0036.SLDPRT
```

Flat, because SolidWorks searches the parent document's folder and a flat set is what Pack and Go produces. A `MANIFEST.json` alongside records exactly which (pn, rev) each file came from.

**Materialized files are set read-only.** They're a historical record; nothing should ever save over them, and the attribute makes accidental edits fail loudly rather than silently producing a file that belongs to no revision.

### 5.1 The hazard, and why it's manageable

**The working file `cad/SC-1234.SLDPRT` still exists.** SolidWorks stores the last-saved path inside the parent assembly, and that stored path *still resolves*. So opening `<tmp>/SC-A123.SLDASM` could load the **current working children instead of the frozen rev-3 ones** — and look completely normal. You'd believe you were seeing rev 5 as-built and be wrong.

**This is largely retired by direct evidence.** Opening assemblies out of `cad-v5/` already works today, provided other versions are closed first — and that's exactly the collision case, since `cad-v5/` and `cad/` hold the same bare filenames. In-memory documents are what actually win; disk resolution follows the parent's folder.

So the mechanism, in order:

1. **Close all open documents first — this is the real mechanism**, not a weak first layer. SolidWorks resolves against already-loaded documents ahead of anything on disk, so a working `SC-1234` open in another window wins outright. `get` should refuse to run with documents open rather than trying to work around it.
2. **Prepend the temp dir** to File Locations → Referenced Documents via the API before opening. Cheap insurance.
3. **Verify after opening — the backstop.** Walk the loaded assembly over COM (`IAssemblyDoc` → components → `GetPathName()`) and assert every resolved path lives under the temp dir. Anything resolving back to `cad/` means resolution went wrong: **abort loudly, don't warn.**

Keep step 3 even though step 1 is proven. It's a few lines, and it converts the design's worst failure mode — silently loading the wrong revision — into a caught error.

**One case the evidence doesn't yet cover:** `cad-v5/` is an internally *consistent* set, all one generation. A materialized mixed set (rev 3 of one part beside rev 5 of another) exercises resolution differently. Worth confirming during Phase 3, but there's no reason to expect it behaves differently — path resolution doesn't know or care what revision a file claims to be.

If it ever does misbehave, the fallback is rewriting stored references — `ISldWorks.ReplaceReferencedDocument` after open, or Pack and Go at check-in. Both are more invasive; don't reach for them speculatively.

---

## 6. Read-only enforcement and checkout

**Requirement: working files stay read-only until deliberately checked out, and the CLI manages this.**

This is classic PDM check-out/check-in semantics, and it closes the main hole in a file-based system — nothing else stops you from editing a released part by accident and discovering three weeks later that `cad/` no longer matches any frozen revision.

### 6.1 The attribute is the state — no state file

`slimpdm checkout SC-1234` clears the Windows read-only attribute. `checkin` and `undo-checkout` restore it. **That attribute *is* the checkout record.** Scanning `cad/` for writable files answers "what do I have open" directly, with nothing to desync and no `.checkouts.json` to corrupt or forget to commit.

This is the same principle the rest of the document runs on: prefer the state you can't get out of step with.

In Python, `os.chmod(path, stat.S_IREAD)` maps to exactly the Windows read-only attribute — no `ctypes`, no `attrib` shelling.

### 6.2 Commands

| Verb | Does |
|---|---|
| `checkout <pn> [--cascade]` | Clear read-only on the model + its drawing. `--cascade` for a whole subtree. |
| `undo-checkout <pn>` | Restore working file from the latest frozen rev, discarding changes; set read-only. |
| `status` | List everything currently writable, with dirty/clean per file. |

`checkin` (§4 step 8) always ends with read-only restored.

### 6.3 What this does and does not give you

**Does:** prevents accidental edits; makes "am I working on this?" a filesystem fact; makes SolidWorks refuse to save over a released part (it opens read-only files fine, showing Read-Only in the title bar); catches the case where SW wants to save a child you didn't intend to modify — a prompt you *want* to see.

**Does not:** stop anyone who clears the attribute in Explorer. It's an accident-preventer, not a lock, and shouldn't be described as security. The hash check in §2 is what actually detects a violation after the fact.

### 6.4 Cases to handle explicitly

- **Never-checked-in parts** have no frozen rev to restore from. They stay writable, and `status` reports them as *uncontrolled* rather than *checked out* — a real distinction worth surfacing, since it's the set of files with no recovery path. This is not an edge case: seeding leaves **176 files** in exactly this state (§12).
- **Drawings move with their model.** `.SLDDRW` read-only state always matches its `.SLDPRT`/`.SLDASM`.
- **Assemblies.** A writable assembly with read-only children is normal and fine — that's how Toolbox and library parts have always behaved.
- **SolidWorks may dirty a document just by opening it** (units, reference resolution, rebuild state). With read-only set this surfaces as a save prompt instead of a silent write. Mildly annoying, and strictly more informative than the alternative.

---

## 7. Tooling: Python, not VBA — and comtypes, not pywin32

```python
import comtypes.client as cc
sw = cc.GetActiveObject("SldWorks.Application")
model = sw.ActiveDoc
```

Same `ISldWorks` / `IModelDoc2` surface the VBA macro uses.

**This section originally specified pywin32, and that was wrong** — see §14.5. The Python-over-VBA reasoning below stands unchanged; only the COM library moved. Buys: one language, testable and diffable, no `.frm`/`.frx` binary form pairing, no 32-vs-64-bit OCX traps — the current design already lost its TreeView to exactly that (`mscomctl.ocx` is 32-bit; 64-bit SolidWorks 2025 can't load it, hence the ListBox-with-indentation fallback). And no more "re-importing `InvenTree.bas` creates a stale `InvenTree1` duplicate module."

Costs: SolidWorks must be running (fine — check-in is designer-initiated), and COM is flakier than in-process VBA over long batches. Mitigation: keep extraction (fast, metadata only) separate from derivative export (slow, per-file), and make derivative export resumable with per-file retry.

**Carry forward the known gotcha:** `ExportToDWG2` returns `False` even when it successfully wrote the file. Check for the file, not the return value. Identical under COM.

A ~30-line VBA stub on a toolbar button shells out to Python, so the designer-facing UX stays one click. That's the only VBA that survives, down from 2660 lines.

**Prerequisite:** `pip install comtypes`. Python here is 3.13.3 64-bit, matching 64-bit SolidWorks. pywin32 is no longer required by `slimpdm`.

---

## 8. Commands

| Verb | Does |
|---|---|
| `extract [pn]` | Walk active doc + tree over COM, rewrite the working index file |
| `checkout <pn>` | §6 — clear read-only for editing |
| `undo-checkout <pn>` | §6 — restore from latest frozen rev, discard changes |
| `checkin <pn>` | §4 — freeze a revision into the vault |
| `release <pn> V6` | §4.1 — bless a frozen revision as production-ready |
| `unrelease <pn> V6` | §4.1 — revoke. Rare, visible in git history. |
| `get <pn> [rev]` | §5 — materialize a flat, openable, read-only set. Works on any revision. |
| `status` | Writable files, dirty/clean, uncontrolled parts, frozen-but-unreleased revs |
| `check` | Vault hashes, modified frozen files, schema conformance, dangling BOM children, orphans, missing CAD, `-CUT` usage, `latest_rev` / `released` agreement with the vault |
| `revs <pn>` | Revision table from `SC-*.V*.json` — date, author, note, child revs, released or not |
| `bom <pn> [rev]` | Flatten; `--costed` joins `vendors/`; **released revs only** unless `--include-unreleased` |
| `diff <pn> V4 V5` | What changed between revisions — metadata and BOM |
| `where-used <pn>` | Reverse BOM lookup |
| `derive <pn>` | Regenerate STEP/PDF/PNG for working files into `build/` |
| `pack <pn> [rev]` | Zip a data pack from the vault into `packs/`. Refuses unreleased revs without `--force`. |
| `site` | Static HTML from the index |
| `vendors export\|import` | §9 round-trip |

`check` is the most important verb and should be built early — it's what replaces the schema enforcement InvenTree gave for free, and it can run as a pre-commit hook.

**Reusable from `hardware/scripts/py/`:** `bom_processor.py` (681 lines, BOMTree), `cmd_release_pack.py`, `cmd_release_pack_delta.py`, `length_converter.py`, `file_io.py`. Iteration-1 code that was retired but never deleted — `bom` and `pack` are substantially written already.

---

## 9. Purchasing round-trip

Engineering is one person. Purchasing is not. That asymmetry is where drift can still creep in, and drift is what killed iteration 1.

**The `suppliers` block on each part file is truth (§3.1). Spreadsheets are a checkout/checkin transaction, never a parallel truth.**

```bash
slimpdm vendors export -o purchasing.ods
#   ... someone edits, mails it back ...
slimpdm vendors import purchasing.ods    # field-level diff, confirm, write, commit
```

The importer **must** print a field-level diff and require confirmation, and **must** refuse a sheet exported from a different commit than `HEAD` unless forced. That staleness check is the specific thing that stops two people silently clobbering each other.

`SC-PARTDB.xlsx`'s `PRICES` sheet already has the right columns (`PN, DESCRIPTION, MANUFACTURER, MFR PN, VENDOR, VENDOR PN, PACKSIZE, PRICE, STATUS, LEAD TIME`) — match it so the format is familiar.

Note this is the same checkout/checkin shape as §6, applied to data instead of files. Worth keeping the vocabulary consistent.

---

## 10. Inventory — DEFERRED, interface fixed now

Requirement, stated: *"where we have how much stock, and of what revision, and what's on order."*

Mutable transactional state. It doesn't go in git and it doesn't go in the vault. Not built in v1 — but two things are decided now so deferring stays cheap:

1. **PDM is upstream of inventory, never the reverse.** Inventory reads part identity, revision, and BOM from the PDM. PDM never reads stock.
2. **The join key is `(pn, rev)`** — which the revision-aware requirement demands, and which the frozen index files provide directly: `pdm/parts/SC-1234.V*.json` *is* the revision list. This is a place the vault model beats the git model outright — revisions are files you can glob, not commits to excavate.

Later, decided separately: a stripped InvenTree for stock + POs only (the `sc_po_pack` plugin already exists), or a local SQLite ledger. *(User: "that might be the move. but not right now.")*

---

## 11. What git tracks

| Path | Tracked | Why |
|---|---|---|
| `pdm/` | **yes** | Text, small, diffable, mergeable. The catalog's history. |
| `vault/` | **yes**, via LFS (§2.3) | Durable record. Immutable, so history never rewrites — it only grows. |
| `cad/` | **no** | Working set. Churns constantly, pre-release, superseded on every check-in. |
| `build/`, `packs/` | **no** | Regenerable scratch. |

Consequences to accept deliberately:

- **The working set has no version-control safety net.** Between check-ins, `cad/SC-1234.SLDPRT` is protected only by file-level backup and by `undo-checkout` restoring from the last frozen rev. Read-only-by-default (§6) narrows the window considerably.
- **Vault backup is not optional** — it's the whole system. Same obligation MinIO carried, minus Docker, Caddy, S3 signing, and dual-hostname routing.

**OPEN — the existing 7.3 GB.** Committed blobs include a 412 MB zip, a 314 MB zip, and 90 MB STEPs duplicated across `cad/exported/` and `cad-v5/exported/`. Excising them needs `git filter-repo`, which rewrites history and invalidates every clone. This interacts with §2.3: if the vault becomes a fresh separate repo, it starts clean and the old repo's bloat becomes a smaller, separable problem. **Decide alongside the LFS question.**

---

## 12. Seeding: `cad-v5` becomes V5, `cad/` moves forward

**DECIDED.** Everything in `cad-v5/` is frozen into the vault as V5. `cad/` is the working set from then on. This is what makes Phase 3 concrete, and the two directories stop being an unresolved fork.

Measured state of the two trees today:

| | Count | Becomes |
|---|---|---|
| In `cad-v5/`, byte-identical to `cad/` | **522** | V5 in vault; working file **clean**, set read-only |
| In `cad-v5/`, differs from `cad/` | **69** | V5 in vault; working file **dirty on day one** — V6 work already in flight |
| In `cad/` only, absent from `cad-v5/` | **176** | **uncontrolled** (§6.4) — no V5, no restore path until first check-in |
| In `cad-v5/` only, deleted from `cad/` | **0** | nothing to handle — `cad-v5` ⊂ `cad` |

Every seeded V5 is marked **released** (§4.1) — V5 shipped, so it's production-proven by definition. Everything frozen after seeding starts unreleased and has to be blessed explicitly.

InvenTree's own `RELEASE_STATE` disagrees — it reports 158 released and 14 draft. **That state is stale and is not carried forward**; seeding marks everything released. The raw values are preserved under `imported.release_state` in each index file for the record, and are not read by anything.

Consequences worth planning for:

- **`status` is not empty on day one.** 69 files come up dirty immediately. That's correct and honest — it's genuine in-flight V6 work (`SC-0002`, `SC-0006`, `SC-0036`, the `SC-04xx` series). Don't try to make the first `status` clean.
- **The 176 uncontrolled files are the risk surface.** No frozen copy means `undo-checkout` has nothing to restore. Getting them to a first check-in should be an early goal, and `status` should keep them visibly separate from merely-checked-out files.
	- **Note:** the Phase 4 `get` failure (§14.3) is a *different* population — 270 parts of `cad-v5/` geometry that were never frozen because the seed was driven by the index rather than the tree. Do not conflate the two. By direct count this uncontrolled set is 36 files, not 176; the 176 figure predates the seed and should be re-derived.
- **Derivatives have to be generated, not just gathered.** Measured coverage against what V5 actually needs:

  | | Needed | Already exist | Missing |
  |---|---|---|---|
  | STEP | 150 | 109 | **41** |
  | PDF | 73 | 52 | **21** |
  | DXF (sheet metal flat pattern) | 21 | 1 | **20** |

  Seeding from existing files alone would leave a vault that can't drive production — and because of write-once, the gaps could never be filled in afterwards. So seeding runs `derive` over `cad-v5/` first, and every file lands with an `origin` of `released` or `regenerated` (§2.1.1). Recovered artifacts are preferred wherever they exist; the rest are exported from the frozen V5 CAD.
- **Loose derivatives in `cad/`.** `SC-0404.DXF`, `SC-0404.STEP`, `SC-0408.STEP` are build outputs sitting in the working directory. Sweep to `build/` during seeding.
- **`cad/PARTS.csv` is latin-1, not UTF-8** (a `0xae` ® byte at offset 12899). Legacy CSV readers must specify the encoding; everything written going forward is UTF-8.

### 12.1 This settles Q6 — `checkin` assigns revisions

The `REV` custom property in the live files cannot be the revision source. Actual distribution across 376 rows of `cad/PARTS.csv`:

| REV value | Count |
|---|---|
| `1` | 303 |
| `-` | 49 |
| `2` | 12 |
| `ANY` | 9 |
| `3` | 1 |
| `0` | 1 |
| *(blank)* | 1 |

**Nothing is at 5.** Two thirds of the catalog says `1`, and 59 rows say `-`, `ANY`, `0`, or nothing at all. `checkin` assigns `last + 1`; `check` flags disagreement with the SW property as a warning rather than trying to reconcile it.

### 12.2 A machine is just a part

There is no "product generation" concept and no release-tag file. **`SC-A001` is a part like any other, and its revision is the machine's version.** `SC-A001` rev 6 *is* V6 of the machine, and `pdm/parts/SC-A001.V6.json` already carries the complete `(pn, rev)` manifest of everything in it via `bom[].rev`, recursively.

A separate `pdm/releases/V6.json` listing those pairs would be a second source of truth for information the frozen assembly file already holds. Don't build one.

Seeding at V5 is therefore just a starting number, not a claim about product generations. After seeding, `SC-0002` and `SC-A001` increment independently, and the top-level assembly's rev is self-documenting as the machine version.

`SC-A002` and any other top-level assembly work identically — each is a machine, each has its own rev sequence.

---

## 13. Open questions

All resolved. Kept here as a record of what was asked and why.

- **Q1 — LFS or plain sync?** ✅ **LFS**, with a separate `sc-vault` repo recommended alongside. §2.3.
- **Q2 — Reference resolution.** ✅ **Works in practice.** Assemblies open correctly out of `cad-v5/` as long as other versions are closed first — which is the same filename-collision case `get` creates. Closing open documents is the mechanism; post-open verification stays as a backstop. §5.1. *Residual — STILL OPEN, and now demonstrated to fail:* `get SC-A019` in Phase 4 aborted with 124 of 287 components resolving back to `cad/`. The cause is coverage, not resolution order — see §14.3.
- **Q3 — Purchased parts.** ✅ **Yes, they get vault entries and revisions**, mostly driven by metadata edits rather than geometry. This is why §4's dirty check tests metadata as well as file hashes — otherwise a vendor change on `HHCS-M6-20` would be unable to produce a revision.
- **Q4 — KiCAD.** ✅ **Option (a).** Boards are ordinary parts with revisions (`SC-B001` at a rev); component-level BOM stays with the PCBA house. Option (b) — a second extractor emitting index files per resistor — is explicitly out of scope. §3.6.
- **Q5 — What triggers `extract`?** ✅ **Manual.** Read-only-by-default (§6) already shrinks the set of things that can silently go stale; `check` in a pre-commit hook can warn without blocking.
- **Q6 — Rev numbering.** ✅ `checkin` assigns `last + 1`. §12.1. The follow-on concern — *never write over a released file* — is answered structurally in §4: `checkin` only ever allocates a new number, vault writes abort on an existing target, and `--rev N` may skip ahead but never reuse.
- **Q7 — Do redlines survive release state?** ✅ **No — dropped entirely.** §2.4.
- **Q8 — Does `release` need a reason/approver?** ✅ **No.** Release information is just a field in the part's own JSON (`released: [5, 6]` in `pdm/parts/SC-A123.json`), and git already records who changed it and when. No approval workflow, no event log, no separate file.

---

## 14. Phasing

| Phase | Outcome |
| --- | --- |
| **1. Index** | ❌ **abandoned.** 340 InvenTree rows became 172 part files, and the whole tier was then removed: seeding the vault from a catalog is what made V3's `get` unable to produce a self-contained set. Appendix A. |
| **2. Consume** | ❌ **abandoned with the index.** `check`, `bom`, `where-used` went with it. `site` now answers the questions `bom`/`where-used` did, from the closure rather than from a catalog. |
| **3. Derive** | ✅ **done, then absorbed.** Rebuilt configuration-aware and folded into `compile`; a separate `derive` command no longer exists. §14.9. |
| **4. Vault + seed** | ✅ **done.** Re-seeded from the `cad-v5/` geometry closure rather than the index, and restructured as patches. 174 revisions in `2026AUG01-1040-v5-seed`. |
| **5. Lock** | ❌ **abandoned.** No `checkout`; working files are not read-only. Export-and-compare covers most of what it protected — detection after the fact rather than exclusion. Appendix A. |
| **6. Extract** | ✅ **done as `compile`.** Metadata and BOM come straight out of SolidWorks; `import-inventree` is gone. |
| **7. Site** | ✅ **done.** Release and vault modes, per-part pages, revision timeline. |
| **8. Decommission** | Outstanding. InvenTree is no longer read by anything here. |

The phase numbering is kept for the notes below that reference it. Two phases were
abandoned outright rather than completed, which is the more useful fact: **both were the
parts that treated a catalog as the source of truth.** What survived is the half that
treats SOLIDWORKS as the source of truth.

### 14.1 Phase 2 validation against InvenTree

The point of Phase 2 was to prove the file schema carries everything InvenTree did. It does.

**Flattened BOMs match exactly.** Walking `pdm/parts/*.json` and walking InvenTree's `BomItem` graph produce identical leaf sets and quantities:

| Assembly | Leaves from files | Leaves from InvenTree | Differences |
|---|---|---|---|
| `SC-A019` | 92 | 92 | **0** |
| `SC-A001` | 105 | 105 | **0** |
| `SC-A002` | 27 | 27 | **0** |
| `SC-W001` | 9 | 9 | **0** |

This also validates the `stock_of` substitution (§3.6): InvenTree modelled length variants as a synthetic BOM row to the stem, the index models them as one field, and both flatten to the same raw-stock consumption.

**Pricing differs by design, and the difference is understood.** Comparing per-unit cost at qty 1: 82 parts match, 16 differ, and in all 16 InvenTree is cheaper. InvenTree's `pricing_min` is the *cheapest break at any volume* — confirmed exactly, 98 of 98 parts, `pricing_min == min(price_breaks)`. `slimpdm bom --costed` instead prices at **the quantity actually required**, picking the largest break ≤ that quantity. For costing a build, that's the correct question; `pricing_min` answers a different one.

A further 40 parts have InvenTree pricing but no vendor file. 39 are assemblies, which InvenTree prices by rolling up their BOM — `--costed` gets the same total by costing leaves, without the risk of double counting. The one real gap is `SC-B001`, the PCBA, which has no supplier row.

**Known data-quality findings**, surfaced by `check` and left as-is because they're upstream facts rather than import bugs: 25 parts have suppliers but no price (14 of them "In-House Fabrication", whose cost is material plus machine time and out of scope here), and 6 purchased consumables have no InvenTree revision at all.

### 14.2 Phase 3 notes — pywin32 COM marshalling

> **Retired by §14.5.** Problems 1–3 were artifacts of dispatch calling, and the move to comtypes deleted the retry apparatus that worked around them. Kept because they are the evidence that led there, and because the *shape* of the lesson recurred: under comtypes the errors changed but did not stop being unhelpful.

Three separate marshalling problems, each surfacing as an unhelpful error. Recorded because they will recur in Phase 6 when metadata extraction is added.

1. **Zero-arg methods resolve as properties.** `doc.GetTitle` evaluates straight to a `str`, so calling it raises `'str' object is not callable`. Which members do this varies by install, so every zero-arg accessor goes through a helper that works either way.
2. **VBA `Nothing` has no single Python spelling.** Passing `None` for `ModelDocExtension::SaveAs`'s `ExportData` argument gives `DISP_E_TYPEMISMATCH`. `VARIANT(VT_DISPATCH, None)` works here.
3. **VBA `Null` likewise** — `ExportToDWG2`'s trailing argument wants `VARIANT(VT_NULL, None)`.

Rather than hard-code a guess per call site, ambiguous arguments declare their candidate spellings and the first that works is cached for the run. Retrying is safe: type mismatches fail during argument marshalling, before the call does any work.

`ExportToDWG2` needs its own retry loop rather than the shared helper, because it raises *even when it succeeds* — so "did it throw" cannot decide whether to try the next spelling. Only the file on disk can.

**`slimpdm sw-probe`** exists for exactly this: it opens a document, reports what each accessor returned and whether it resolved as a method or a property, and exports nothing. It settled the second problem in one run after a wrong hypothesis (`OpenDoc6` was fine all along).

**Validating exported artifacts: STEP is in inches.** SolidWorks writes `CONVERSION_BASED_UNIT('INCH')` for these models. A bounding-box check that assumes millimetres will conclude a 2 lb steel bracket is 2.5 mm long. On `SC-0139` the bent STEP is 2.53 × 23.75 × 1.00 in and the flat DXF is 35.75 × 10.00 in — the flat pattern being the larger footprint is the expected relationship, and confirms the bent-configuration switch worked.

### 14.3 Phase 4 notes — LFS seeding and the renormalize trap

The V5 freeze went in as two commits against `git.thadhughes.xyz`: a baseline
(index, sourcing, tooling, vault) and a repair. The repair is the interesting one.

**`git add` does not retroactively apply a new filter.** Adding `cad-v5/** filter=lfs`
to `.gitattributes` converts a tracked file only if git already considers that file
changed — the clean filter runs on the add path, and an unmodified, stat-clean file
never takes it. The baseline commit therefore captured 1200 LFS pointers instead of
1885: `cad/` converted because its mtimes were stale, while 688 of 689 `cad-v5/`
files carried their pre-existing raw blobs straight through. Exactly one cad-v5 file
converted, because exactly one had a real edit pending.

The symptom is quiet. `git check-attr` reports `filter: lfs` on every one of those
files, and `git status` is clean, so nothing looks wrong until you count pointers.
`git add --renormalize <paths>` is the fix and the thing to reach for whenever an
LFS pattern is added to an existing tree; without it the pattern applies only to
files you happen to touch afterward, and the tree diverges silently over time.

**Verification that actually catches this** is a pointer census, not a status check —
diff the tracked set against `git lfs ls-files`:

```sh
comm -23 <(git ls-files cad cad-v5 vault | sort) <(git lfs ls-files -n | sort)
```

Six files legitimately fall out: four archive `.md` docs (explicitly `!filter`'d,
since the `*.md text` rule would otherwise combine with an inherited `filter=lfs` to
make a pointer and then CRLF-normalize the pointer itself), and two zero-byte
`SC-A006-TMP.SLDASM` stubs — git-lfs never pointers an empty file.

**Mixed-revision resolution FAILS today — Q2 stays open.** `get SC-A019 --into
build/verify --open` materialized 113 parts / 146 files, then opened the assembly and
aborted: **124 of 287 components resolved outside the materialized set**, back to
`cad/SC-PADDING2.SLDPRT`, `cad/NUT.SLDPRT`, `cad/SHCS.SLDPRT`, `cad/HHCS.SLDPRT` and
friends.

**The backstop worked, and that is the main finding.** This is precisely the
silent-wrong-revision hazard of §5.1, and the post-open verification caught it loudly
instead of handing over a plausible-looking wrong set. Keep that check unconditional;
it is the only thing standing between a mixed set and a bad drawing package.

**The cause is coverage, not resolution order.** `resolve_tree()` walks the BOM in
`pdm/`, so it can only materialize parts the index knows about. `NUT`, `HHCS`, `SHCS`
and `SC-PADDING2` have no `pdm/parts/*.json`, no vault files, and exist only in `cad/`
— so they never enter the tree, and SolidWorks falls back to each component's stored
path. Closing open documents (the §5.1 mechanism) cannot help: it only disambiguates
between files that are *in* the set, and these never arrive.

**The seed was driven by the wrong source set.** This is not the 176 uncontrolled files
of §12 — those are `cad/`-only and number 36 by direct count, and `NUT`/`HHCS` are not
among them. The actual arithmetic:

| Set | Count |
| --- | --- |
| Unique parts with geometry in `cad-v5/` | **420** |
| Parts in the index (`pdm/parts/*.json`, from InvenTree) | 172 |
| …of those, ones that have `cad-v5/` geometry | **150** |
| Unique parts in `vault/` | **150** |
| **Geometry in `cad-v5/` that was never frozen** | **270** |

`checkin` did its job perfectly: all 150 indexed parts that have geometry were frozen,
with no misses. It was simply pointed at the wrong population. The vault is a faithful
freeze of *the purchasable-parts index*, and §12 specifies a freeze of *the `cad-v5/`
tree* — "522 files land clean, 69 dirty, 176 uncontrolled, 0 orphaned" describes seeding
the geometry, not the catalog. The implementation diverged from the design here.

**Underneath the miscount are two independent gaps, with different fixes.**

*Gap 1 — configured library geometry breaks the one-part-one-file assumption.* `HHCS`
is not missing from InvenTree at all. InvenTree holds `HHCS, M6x40, CLASS 8` = `SC-0303`,
`HHCS, M8-16, CLASS 8.8` = `SC-0304`, `HHCS, M8-60` = `SC-0305`, `HHCS, M8-80` = `SC-0308`,
and so on — every row has an IPN (0 of 340 lack one). All of them resolve to a **single**
`cad-v5/HHCS.SLDPRT` carrying configurations. The vault is keyed part-number → file, so
it looks for `cad-v5/SC-0303.SLDPRT`, finds nothing, and freezes nothing — while the
assembly references `HHCS.SLDPRT`, which is in no vault. The same holds for `NUT`,
`SHCS`, and the `_MIRROR` variants.

This is a modeling mismatch, not a bug: **N catalog part numbers map to 1 CAD file**, and
neither the index nor the vault can currently express that. It has to be decided before
a re-seed, because it determines what the vault is keyed by. Options are to key the vault
by *file* rather than part number for configured geometry, to give each configured file
its own identity that part numbers point at, or to explode configurations into real
per-number files — the last being the most faithful to the existing schema and by far the
most work in SolidWorks.

*Gap 2 — genuinely uncatalogued geometry.* `SC-0001`, `SC-0003`, `SC-0004`, `SC-0005`,
`SC-0008` are absent from InvenTree's 340 rows entirely, so `import-inventree` did not
drop them — they were never catalogued. This is a source-data gap and is fixed in
InvenTree (or by whatever replaces it), not in the importer. It needs a full reconciliation
pass of `cad-v5/` geometry against the catalog before any re-seed, or the re-seed inherits
the hole.

**Consequence for `get`.** A frozen revision cannot be materialized self-contained while
any of its constituent geometry is unfrozen, so `get` is untrustworthy for any assembly
reaching into the 270 — which, on the evidence of `SC-A019` needing fasteners, is
essentially all of them. This is a Phase 4 blocker, not a Phase 5 cleanup item.

**The fix is to re-seed from the geometry closure**, per §12 as originally written:
enumerate `cad-v5/`, not the index. But Gap 1 has to be settled first, because it decides
what the vault is keyed by — re-seeding before that just refreezes the same broken
identity model at greater scale.

**Do not paper over it in `get`.** Materializing the COM reference closure — vault version
where one exists, current `cad/` copy otherwise — makes `get` succeed immediately and is
the most dangerous option available, because the result *looks* frozen while containing
live working files. If it is used as an interim measure, the manifest must record which
members were unfrozen and the verification must say so out loud rather than passing.

**What this run actually validated**, and it is not nothing: LFS storage, `checkin`,
the 150-part freeze, `get`'s materialization and manifest, and — most importantly — the
§5.1 post-open verification. The backstop is the reason this is a caught design flaw
rather than a wrong drawing package six months from now.

**Note that this does not shrink the repository.** Only future revisions are on LFS;
the raw blobs remain in history from earlier commits. That is the same `git filter-repo`
question as the 550 MB of duplicate STEPs in `cad/exported/` + `cad-v5/exported/` —
still open, see §11.

### 14.5 Phase 5 notes — the COM library is the wrong abstraction to guess at

**`slimpdm` runs on comtypes, and that is load-bearing.** §7 originally specified pywin32
and it took a real failure to find out why that was wrong.

`ModelDocExtension::GetPackAndGo` fails with `DISP_E_PARAMNOTOPTIONAL` under pywin32 in
every mode — late binding, `EnsureDispatch`, generated `swtypes.py`, `CastTo`. It has no
arguments, so "parameter not optional" is nonsense on its face. **pywin32 always calls
through `IDispatch::Invoke`**, including its "early binding", which is Invoke with type
info attached. comtypes calls through the COM **vtable**, which is what VBA does with
typed declarations.

The experiment that settled it was VBA, not Python: the same call declared
`As Object` (late-bound) fails identically, and declared `As SldWorks.PackAndGo`
(early-bound, vtable) works. That isolated the variable to the calling convention and
ruled out the document, the install, and Python. **When a COM member fails
unaccountably, test the binding mode in VBA before rewriting Python** — it is a
five-line macro and it answers the question directly.

What the move bought, beyond Pack and Go:

- The whole argument-spelling retry apparatus of §14.2 is **gone**. `Nothing` and `Null`
  are both `None` over the vtable.
- Zero-arg-method-vs-property ambiguity is gone; the vtable makes the distinction real.

What it cost, and both are sharp edges worth knowing before touching `solidworks.py`:

- **Return-value order inverts.** comtypes returns `[out params..., retval]` — out
  params *first*. pywin32 returns the retval first. `_ret` and `_outs` exist for this,
  and each is wrong on the other's member shape: `_ret` on an array-returning member
  with no out params yields one string that then iterates as characters, and `_outs` on
  a *void* member eats a real out param. Both of those shipped as live bugs.
- **`IModelDoc2` is not the coclass.** Vtable calls reach only what the interface
  declares, so `GetComponents` (`IAssemblyDoc`), `ExportToDWG2` (`IPartDoc`) and array
  elements arriving as bare `IDispatch` (`IComponent2`) are simply *absent* — an
  `AttributeError`, not a COM error. Under `IDispatch::Invoke` name resolution spanned
  the whole coclass, so the same code worked untouched. `solidworks._cast` narrows.

**This is the real lesson, and it is not about COM.** Every one of these landed inside a
`try/except Exception` that returned an empty list or skipped a file, so each read as a
*fact about the model* rather than a bug in the caller: "this assembly has zero
components", "this part has no flat pattern". One of them indexed all 122 parts of
SC-A019 with empty BOMs and exited 0. **A blanket except around a COM call converts a
broken call into false data**, which is strictly worse than a crash in a tool whose
entire purpose is to be trusted about what an assembly contains. `component_paths` and
`export._components` now raise, and say why in their docstrings.

### 14.6 Pack and Go cannot produce vault blobs — it is not reproducible

Measured on `SC-0036.SLDASM` (`build/pgstable.py`), packing the same source assembly
twice **into the identical destination directory**:

| | `SC-0036.SLDASM` | `SC-0036_INNER.SLDPRT` | `SC-0036_OUTER.SLDPRT` |
|---|---|---|---|
| same path, twice | **differs** | **differs** | **differs** |
| two different paths | differs | differs | differs |

So the output is not merely path-dependent — it is **not byte-reproducible at all**.
SolidWorks embeds something per-save (timestamp, session GUID) on every document it
rewrites. Only files it passes through untouched keep their bytes.

**This rules Pack and Go out of the check-in path, and the reason generalizes.**
`compare` decides "content changed, REV not bumped" by sha256, and `merge` decides
"already in the vault, identical" the same way. Freezing packed bytes would mean
re-exporting untouched CAD reports the *entire tree* as content-changed — blocking
every merge, and destroying the one signal the review gate exists to carry. A
write-once vault keyed on content hashes requires that **vault blobs are verbatim
copies of the CAD originals**. That constraint was implicit; it is now explicit, and it
is why `export` copies rather than transforms.

The containment problem Pack and Go was reached for is real and unfixed: with the
reference closure complete and all 25 files present in the materialized set, `fetch
--open` still resolves 25 of 287 references back to `cad/` and `cad-v5/`. But the fix
has to leave the frozen bytes alone, which leaves §5.1's other two options — the search
folder (untried) and `ISldWorks::ReplaceReferencedDocument` applied to the
*materialized* set at fetch time, where nothing is being frozen and reproducibility
does not apply.

**Secondary finding:** `IPackAndGo::GetDocumentNames` reported 2 documents for a pack
that then wrote 4 files. It is read before `SetSaveToName`, and does not appear to be a
trustworthy manifest of what will land. Do not use it as the cross-check.

**The same non-reproducibility applies to derivatives, and it was already live.**
Deriving `build/export-a019` and `build/export-proof` from identical, unedited CAD
produced **24 of 24 regenerated STEPs differing between runs** — different bytes and
different lengths, because the STEP header carries an export timestamp. Comparing a
second build against a vault seeded from the first therefore reported **all 130 parts as
"content changed, REV not bumped"**, every one of them differing only in `.step` /
`.pdf` / `.dxf` and never in a `.SLDPRT` / `.SLDASM` / `.SLDDRW`. With the vault seeded,
that would have blocked the next real merge outright.

So the bump decision is taken over **design files only** (`role` in `source`, `slddrw`)
— `compare.DESIGN_ROLES`. Derivative hashes stay in the index, because they are the
integrity record for what was actually frozen; they simply do not vote on whether the
design changed. This follows the document's own first principle: SOLIDWORKS is the
truth, and a derivative is output, not design. Verified both ways — a tampered
`.SLDPRT` hash blocks, a tampered `.step` hash does not.

### 14.7 The containment failure is mostly a `cad-v5/` data defect, not a `fetch` bug

`fetch --open` reports 25 of 287 references outside the materialized set. Decomposing
that number is what matters, and two measurements do it.

**Search folders do not help** (`build/sftest.py`). Setting Referenced Documents to the
materialized directory before opening left the count at exactly 25 → 25. The reason is
structural, so this is not worth retrying: a search folder is consulted when a reference
**fails** to resolve. These resolve successfully against their stored absolute path, so
SolidWorks never reaches the fallback. §5.1 step 2 is therefore ineffective as written —
it is insurance against *missing* references, not an override for *wrong* ones.

**`cad-v5/` is not a self-contained generation** (`build/srctest.py`). Opening
`cad-v5/SC-A019.SLDASM` directly, with no materialization anywhere in the picture:

```
287 components resolved
   270  D:\SC\hardware\cad-v5
    17  D:\SC\hardware\cad          <-- the OLD generation
```

Nine distinct parts — `SC-0121`, `SC-0177`, `SC-0182`, `SC-0185`, `SC-0186`, `SC-0187`,
`SC-0221`, `SC-STIFFENER`, `SC-STRUT` — load out of `cad/`, and **all nine also exist in
`cad-v5/` with different content**. The V5 assemblies store absolute references into the
previous generation.

So 17 of the 25 are not a materialization defect at all. `fetch` is faithfully
reproducing a reference the assembly genuinely holds; no amount of rewriting *at fetch*
addresses the fact that the frozen source asks for the wrong file. The remaining 8 are
the real materialization problem — references correctly pointing at `cad-v5/` where the
local copy loses to the stored absolute path.

**`export` gets the right bytes anyway, but by luck rather than design.** All nine were
exported from the `cad-v5/` copy, because `_scan` resolves a dependency by filename
within the parent's folder instead of trusting SolidWorks' resolution. The two walks
disagree by construction: `export` opens each subassembly *standalone*, where
parent-folder search finds the `cad-v5/` copy, while `fetch --open` loads the whole tree
at once, where the stored path wins. **Two code paths in the same tool resolve the same
reference to different files.** That is worth removing on its own, independent of the
repair — the closure should record which file it actually read, not a name.

**The fix is a one-time repair of `cad-v5/`**, in the same spirit as the `props`
migration: `ISldWorks::ReplaceReferencedDocument` repointing those references at the
`cad-v5/` copies, after which the generation is self-contained and both walks agree.

### 14.8 The `props` migration makes a tree unmergeable against what preceded it

`props --apply` rewrites and SAVES every file it touches -- 456 of them in `cad/` on
2026-07-30. SolidWorks rewrites a document completely on save, so **every file then
differs by bytes from the frozen V5**, whether or not any geometry moved. `compare` duly
reported all 26 parts of SC-A013 as "content changed, REV not bumped", which is true and
useless.

Two consequences worth carrying:

- **Migrate a working tree with the `--rev` of the generation it is BECOMING**, not the
  one it came from. `cad/` was stamped `REV=5` and needs `--rev 6` before it can merge.
- The migration also destroyed the ability to tell "genuinely edited" from "merely
  re-saved" for that generation, by hashing. Before it, 7 parts in `cad/` had a usable
  REV and 5 of those genuinely differed from `cad-v5/`. That comparison had to happen
  before the `--apply`, and did not.

### 14.9 One open per file, and the collision that forced it

Compiling two parts of one assembly died with `could not open SC-0038.SLDPRT
(err=65536)` -- `swFileWithSameTitleAlreadyOpen`, confirmed from `swconst.tlb`.

Opening a single `SC-0015.SLDPRT` brought **27 documents** into memory: the part carries
an in-context reference to `SC-A002`, and SolidWorks resolved it by loading that assembly
and every component. `CloseDoc` does not unload them, so a batch accumulated documents
until an open collided with the `cad/` copy of a name it wanted. The quieter half is
worse -- when it does not collide, the already-open document wins over disk (§5.1), and
an artifact is rendered from a file nobody asked for.

Two fixes, both needed:

- `swLoadExternalReferences = 82` set to `_None = 2` for the session, and **restored on
  exit** because it is a persisted global preference. 27 documents becomes 1.
- Artifacts are rendered in the **same open as the metadata read, from the file in
  place**, and the CAD is copied out afterwards with `shutil` -- never SolidWorks Save As,
  which would rewrite bytes that `compare` hashes. This removes the second copy of the
  filename from the picture entirely.

The constants came from `comtypes.client.GetModule(r"...\SOLIDWORKS\swconst.tlb")`.
**Generate the typelib rather than guessing preference IDs** -- §14.5 is what guessing
costs.

### 14.10 In-context parents are provenance, not structure

`GetDocumentDependencies2` reports the assembly a part was modelled *inside*. Feeding
that into the component walk turned a 7-item release into most of the machine:
`SC-0019.SLDPRT` references `SC-A002`, and following it expanded a whole assembly nobody
asked for.

An assembly reached **only** by the dependency scan is an in-context parent -- provenance,
not product structure -- and the geometry does not need it, because an in-context feature
is already baked. A dependency that is a **part** is the opposite case: a mirror or
derived source the component walk cannot see and the geometry genuinely does need. Those
still travel. The exclusion is printed rather than silent.

### 14.11 The weight had no unit, and the unit was measured rather than assumed

`WEIGHT` resolves through the link `"SW-Mass@@<cfg>@<file>"` to a bare number -- `2.29` --
which is pounds here and says so nowhere. SolidWorks can emit the unit via the two-part
`"SW-Mass@@..." "SW-MassUnit"` form; these models do not use it.

`GetMassProperties2` reports in system units (kg) whatever the document displays, so the
ratio between it and the resolved property names the unit: SC-0002 is 2.29 against
1.038971 kg, ratio 2.2041 -- pounds. Established once per FILE, since the unit is a
document setting. Where the ratio matches no known unit the value is left unlabelled and
the file named, because an absent unit is recoverable and a wrong one is not.

---

## 15. Decision log

Entries below marked ~~struck~~ were later reversed; see
[Appendix A](#appendix-a--abandoned-decisions) for what replaced them and why.

**Added in V4:**

- **The working set is the reference closure**, never a catalog. The single most expensive
  lesson in this document.
- **`compile` is one command**, not export-then-derive. Write-once makes a missing
  artifact unrecoverable, so the ordering is enforced structurally rather than remembered
  — and `compare` refuses a new revision that carries none.
- **The vault is an ordered series of timestamped patches.** A patch is what one merge
  froze. Redlines become a later patch rather than an overwrite, so what they replaced
  survives in the system rather than only in git.
- **git is redundancy, not machinery.** Nothing reads it; the system works without it.
  That is why history has to live in the vault.
- **Vault blobs are verbatim copies of the CAD originals**, never transformed on the way
  in. Content hashes are what `compare` and `merge` reason with, and SolidWorks rewrites
  are not byte-reproducible even to the same path — §14.6.
- **The REV bump decision reads design files only** (`source`, `slddrw`). Derivative
  hashes are recorded but do not vote, because derivative export is not reproducible
  either.
- **Artifacts are per PART NUMBER, in that part's configuration.** One `HHCS.SLDPRT`
  yields a distinct STEP and PNG for each of SC-0303/0304/0305/0308/0321. V3 derived per
  filename and produced nothing at all for any multi-configuration part.
- **A configuration name is a part number only when it names the part** — equal to the
  document stem, or a variant of it. `Default`, `Mirror` and `.3125 Plain` are
  configurations nobody numbered, and taking one wrote a vault entry called `Default`.
- **A configuration that defers to its parent is not an independent part**, so it does not
  make a file count as multi-configuration.
- **Units are measured, not assumed** — the weight's unit is established by comparing the
  property against `GetMassProperties2`, and left off when it cannot be established.
- **Nothing is ever written into the vault by a reporting command.** `site` writes to
  `build/vault-site`.

- **Not git-commits-for-CAD.** SolidWorks resolves by path and checkout is tree-wide, so per-part revision mixing is impossible. This is an objection to git as the *revision mechanism*, not to git as *storage* — see §0 and §2.3.
- **Three tiers:** working set (`cad/`, bare names, read-only until checked out), write-once vault (`vault/`, `.V5.` names), index (`pdm/`).
- **Bare name = mutable, versioned name = frozen.** One invariant, applied to both CAD and index files.
- **One index file per revision** — `SC-A123.V5.json` beside `SC-A123.V5.SLDASM` — not a `revs[]` array inside one file. Immutability becomes "never written again," which is stronger than "append-only."
- **`bom[].rev` on frozen files** replaces git's tree-pinning and is what makes `get` possible. `pn` and `rev` stay separate fields; the packed `SC-1234.V4` form is for filenames only.
- **Working BOM lines carry no rev; frozen BOM lines always do.**
- **No redlines.** Release state makes them redundant — an unreleased revision says the same thing. One axis, not two.
- **Derivatives ARE frozen in the vault.** `build/` stays scratch.
- **Vault in git via LFS**, in a separate `sc-vault` repo. Growth is structural, so it's planned for rather than discovered — and a fresh repo sidesteps the existing 7.3 GB.
- **Integrity by sha256** at check-in, verified by `check`. Read-only is a speed bump; hashing is enforcement.
- **Read-only until checked out**, and **the attribute is the checkout state** — no state file to desync.
- **Dirty detection on two axes** — file hashes *and* metadata — so metadata-only revisions (the normal case for purchased parts) are possible. Hash, not mtime: exact, and strictly better than the deepest-mtime walk.
- **Released revisions can never be overwritten**, structurally: `checkin` only allocates new numbers, vault writes abort on existing targets, `--rev` may skip but never reuse.
- **`checkin` refuses on dirty children**; `--cascade` freezes the subtree bottom-up.
- **Close open documents before `get`** — that's the actual reference-resolution mechanism, confirmed in practice. Post-open verification stays as a backstop; silent wrong-revision loading is the design's worst failure mode.
- **Circuit boards are ordinary parts.** Component-level BOM stays with KiCAD and the PCBA house.
- **Materialized sets are read-only** — historical records, never editable. *(Specified in §5; not yet implemented in `fetch`.)*
- **Vault blobs are verbatim copies of the CAD originals** — never transformed on the way in. Content hashes are what `compare` and `merge` reason with, and SolidWorks rewrites are not byte-reproducible even to the same path (§14.6). This is what rules Pack and Go out of check-in.
- **Unidirectional SW → PDM for v1**, ownership declared per field so write-back is later config, not redesign.
- **Computed fields (weight, material) are never written back** — one-way by definition.
- **Python over VBA**, with a ~30-line toolbar stub for one-click UX. ~~pywin32~~ **comtypes** — vtable calls, not `IDispatch::Invoke`; §14.5.
- **Vendor data is a checkout/checkin transaction** with mandatory confirm-diff and a same-commit staleness check.
- **Inventory deferred**, interface fixed: PDM upstream, join key `(pn, rev)`.
- **Parts and revisions live in separate directories** — `pdm/parts/` and `pdm/revisions/`. Revisions accumulate forever, parts do not; mixing them makes one listing grow without bound.
- **Sourcing is part-level, on the part file** — not a separate `vendors/` tree, and not on a revision. Re-quoting a part is not a design revision.
- **`working` is nested, not flattened** — it is a preview of the next revision, and nesting keeps it from being mistaken for part-level truth.
- **`.V5.` naming over `-V5`** — hyphen is already meaningful in part numbers (`SC-0036-30IN`). Parse by splitting on the last `.` before the extension.
- **`-CUT{n}{unit}` dropped outright.**
- **Seed from `cad-v5/` as V5**; `cad/` is the working set thereafter. 522 files land clean, 69 land dirty (in-flight V6 work), 176 land uncontrolled, 0 orphaned. V5 is marked released at seed time — it shipped.
- **Seed only derivatives that actually exist.** Regenerating missing V5 PDFs from today's CAD would produce authoritative-looking files that were never released. *(Now `--recover-released`, opt-in: correct only for the generation that was released.)*
- ~~**`checkin` assigns revisions**, settled by data — the `REV` custom property is unusable (303 rows say `1`, 59 say `-`/`ANY`/`0`/blank, none say `5`).~~ Reversed: `REV` is the source, and the data was fixed by the `props` migration.
- **A machine is just a part.** `SC-A001`'s revision *is* the machine's version, and its frozen `bom[].rev` is the complete manifest. No product-generation concept, no release-tag files — that would be a second source of truth for what the frozen assembly already holds.
- **Frozen ≠ released.** `checkin` freezes; `release` blesses. Separate acts, separate times. `bom` and `pack` see only released revisions by default; `get` sees anything.
- **Release state lives in the mutable working index file** (`released: [5, 6]`), because the frozen file can't hold state that changes after it's written. Git supplies the who/when audit trail, so no event log is hand-rolled.

---

## Appendix A — abandoned decisions

Every row here was decided, built or half-built, and then reversed. They are kept because
the reasoning that produced them was usually sound and the reason they failed is usually
the more valuable fact. Ordered roughly by how much they cost.

### Structural

| Decided | Why it seemed right | Why it was abandoned |
|---|---|---|
| **Seed the vault from the InvenTree index** (Phase 1/4) | The catalog already knew part numbers, sourcing and cost. | It knew 150 of 420 parts, so `get` could never produce a self-contained set — `get SC-A019` gave 146 plausible files while 124 references silently resolved back to `cad/`. **The working set is the reference closure, not a catalog** is V4's first principle, and it exists because of this. |
| **`checkin` assigns `last + 1`** | The `REV` property was unusable: 303 rows said `1`, 59 said `-`/`ANY`/`0`/blank. | Made the tool the source of revision truth while claiming SOLIDWORKS was. V4 reads `REV` and refuses non-numeric; the data was fixed by the `props` migration instead. §12.1 records the old reasoning. |
| **`checkout` / read-only working files** (Phase 5) | Classic PDM check-out semantics; the read-only attribute *is* the state, so nothing can desync. | Punted. Export-and-compare catches the same mistakes after the fact, and nothing stops two people editing one file. This is a real hole, not a solved problem — see §S item 2. |
| **A flat vault of `<pn>.V<n>` files** | Revisions are per-part and independent, so per-part files are the honest storage. | Recorded revisions but not *events*: 174 revisions frozen in one act left no trace of the act, and **a redline overwrote the frozen file with the prior content recoverable only from git**. Since git here is redundancy and not machinery, that meant gone. Replaced by timestamped patches. |
| **Numbered patches (`0001-`, `0002-`)** | Obvious ordering, obvious sequence. | Implies the *vault* is versioned. Parts carry revisions; the vault does not. Replaced by `YYYYMONDD-HHMM` — which **must be sorted by parsed date, never lexically**: `AUG` < `DEC` < `FEB`. |
| **JSON index files** | Stdlib, no dependency, unambiguous types. | Nothing to read by hand and no comments. Replaced by YAML after measuring the risk: all 704 records round-tripped with no value and no type changing, because `safe_dump` quotes exactly the ambiguous scalars. The residual hazard is a **human** dropping the quotes — `rev: 5` becomes an int, `config: NO` becomes `False`. |

### Tooling

| Decided | Why it seemed right | Why it was abandoned |
|---|---|---|
| **pywin32 for COM** (§7, §14.2) | One language, testable, no `.frm` binaries, no 32-bit OCX traps. | pywin32 always calls through `IDispatch::Invoke`, including its "early binding". `GetPackAndGo` has a broken dispatch entry and a working vtable entry, so it fails there in every mode. Replaced by comtypes — which deleted the whole argument-spelling retry apparatus and introduced two new traps. §14.5. |
| **Pack and Go to make a set self-contained** | The only mechanism that rewrites stored references, so the copies actually win. | **Not byte-reproducible** — packing one assembly twice to the *same* destination gives different bytes each time. The vault is content-hashed, so packed bytes as frozen content would report the whole tree as changed on every re-export. It also writes to the source document. §14.6. |
| **Search folders to fix reference resolution** (§5.1 step 2) | Cheap insurance; prepend the materialized directory and the local copy wins. | Measured 25 → 25, no change. Structural: a search folder is consulted when a reference **fails** to resolve. These resolve — to the wrong file. Insurance against *missing* references, not *wrong* ones. §14.7. |
| **`export` scavenges derivatives beside the model** | If a STEP is already sitting there, use it. | Picked up 10 STEPs and a DXF of unknown vintage next to parts that had since changed. Only the `.SLDDRW` travels now; everything else is produced, with its `origin` recorded. |
| **Recover released artifacts by default** | A released drawing PDF is the shop record, title block and all. | Correct for exactly one job — compiling the generation that *was* released. For anything else it attaches a PDF describing geometry that has since moved, and it looks authoritative because it **is**, for a revision you are not compiling. Now opt-in via `--recover-released`. |
| **`derive` as a separate command** | Different failure characteristics: slow, per-artifact-failing, idempotent, resumable. | The gap caught both people who used the tool on its first day — a vault seeded without artifacts and thrown away, and an export that came back "I don't see any STEP files". Write-once means a revision can never gain them. Folded into `compile`; `--derive-only` keeps the resumability. |
| **`ViewDisplayShaded()` before a screenshot** | Named like the thing we wanted. | Sets `DisplayMode` to 4 (Shaded), *dropping* the edges these documents are already saved with at 5. Probing first is what caught it. |

### The shape of the mistakes

Three patterns account for nearly all of the above, and are worth reading as warnings
rather than history:

1. **A catalog was treated as the source of truth.** Phases 1, 2 and the original seed all
   failed this way. SOLIDWORKS is the truth; anything else is an index, and an index that
   can disagree will.
2. **A blanket `except` turned a broken call into a fact about the model.** "This assembly
   has zero components", "this part has no flat pattern" — one of these indexed all 122
   parts of an assembly with empty BOMs and exited 0. §14.5.
3. **An API was guessed at instead of measured.** Every expensive item in the Tooling
   table above was settled in minutes once someone probed it — the VBA binding test, the
   image-format probe, `swconst.tlb`, the reproducibility measurement. None of them were
   settled by reasoning about what the API ought to do.
