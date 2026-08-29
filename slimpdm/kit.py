"""
Kits -- parts that are nothing but a bill of materials.

`SC-FULLKIT` is one SC-A001, one SC-A011 and one SC-A013. There is no CAD for
it, there never will be, and it is still exactly the thing you want to weigh,
cost and browse: a shipment, a spares pack, a machine that is three assemblies
in a crate rather than one model with mates.

    slimpdm kit kits/SC-FULLKIT.kit.yaml     ->  build/SC-FULLKIT/
    slimpdm compare build/SC-FULLKIT
    slimpdm merge   build/SC-FULLKIT --note "full kit"

Then `weight`, `cost`, `fetch` and every page treat it like any other part,
because by the time it reaches the vault it *is* any other part -- a record
with a `pn`, a `rev` and a `bom`.

**The definition file is the kit's source.** Same move as a KiCAD project,
where the zip is the design rather than a derivative of one: the `.kit.yaml`
you write is copied into the staging directory and its hash votes in the
REV-bump check. Without a source file a kit would have nothing to hash, and
`compare` -- which decides "did the content move?" by comparing file digests --
would call every edited BOM unchanged and refuse to merge it. A kit that could
silently stop matching its own definition is worse than no kit.

```yaml
# kits/SC-FULLKIT.kit.yaml
pn: SC-FULLKIT
rev: 1
description: FULL KIT -- SC-A001, SC-A011 and SC-A013
type: KIT
bom:
  - {pn: SC-A001, qty: 1}
  - {pn: SC-A011, qty: 1}
  - {pn: SC-A013, rev: 5, qty: 1}    # pinned by hand
```

**`rev:` on a line is optional, and the written record always has one.** Left
out, it pins to the newest revision in the vault at the moment you run this,
and the pinned number is what lands in the record -- the same thing a compile
does when it walks an assembly, and the reason `bom[].rev` can be trusted to
mean something later. What you cannot do is leave it unpinned in the vault: a
kit whose contents drift silently is a shipment nobody can reconstruct.

A line naming a part the vault has never frozen is refused rather than pinned
to nothing. Everything else in the file -- `description`, `type`, `material` --
is carried into the record as metadata, exactly as a custom property would be.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import paths, store

SUFFIX = ".kit.yaml"      # what you write, in kits/

# What travels, beside the index -- and NOT `.kit.yaml`, because
# `store.iter_indexes` globs `*.yaml` and would read the definition as a second
# index record for the same part number: one with no files, which `compare`
# correctly calls incomplete and blocks on. The extension is the only thing
# separating "a record about a part" from "a file belonging to one", so the
# copy drops the `.yaml`.
STAGED = ".kit"

RESERVED = {"pn", "rev", "bom", "files", "source", "config", "kind", "compiled_at"}


def _pin(pn: str, want, latest: dict) -> tuple:
    """(rev, why) for one BOM line -- (None, why) when it cannot be pinned."""
    if want is not None:
        rev = str(want).strip()
        if not rev.isdigit() or int(rev) <= 0:
            return None, f"rev must be a positive integer, got {want!r}"
        if (pn, int(rev)) not in latest["all"]:
            return None, f"the vault has no {pn}.V{rev}"
        return rev, "as written"
    best = latest["newest"].get(pn)
    if best is None:
        return None, "not in the vault, so there is no revision to pin to"
    return str(best), "newest in the vault"


def load(path: Path) -> tuple:
    """(record fields, bom lines, problems) from a `.kit.yaml`."""
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        return {}, [], [f"{path.name}: must be a mapping"]

    problems = []
    pn = str(data.get("pn") or "").strip()
    rev = str(data.get("rev") or "").strip()
    if not pn:
        problems.append(f"{path.name}: needs a `pn:`")
    if not rev.isdigit() or int(rev) <= 0:
        # The same rule `compare` enforces, applied here so it fails at the
        # point you can fix it rather than two commands later.
        problems.append(f"{path.name}: `rev:` must be a positive integer, got {rev!r}")

    raw = data.get("bom")
    if not isinstance(raw, list) or not raw:
        problems.append(f"{path.name}: `bom:` must be a non-empty list -- a kit "
                        "with no contents is not a kit")
        raw = []

    lines = []
    for i, line in enumerate(raw, 1):
        if not isinstance(line, dict) or not line.get("pn"):
            problems.append(f"{path.name}: bom[{i}] needs a `pn:`")
            continue
        qty = line.get("qty", 1)
        try:
            qty = float(qty)
        except (TypeError, ValueError):
            problems.append(f"{path.name}: bom[{i}] {line['pn']}: qty {qty!r} is not a number")
            continue
        if qty <= 0:
            problems.append(f"{path.name}: bom[{i}] {line['pn']}: qty must be positive")
            continue
        lines.append((str(line["pn"]).strip(), line.get("rev"), qty))

    seen = {}
    for p, _r, _q in lines:
        seen[p] = seen.get(p, 0) + 1
    for p, n in seen.items():
        if n > 1:
            # One part, one line, with a qty -- two lines for the same part
            # would make the record say two different things about it.
            problems.append(f"{path.name}: {p} appears {n} times; give it one line "
                            "with the total qty")

    meta = {k: v for k, v in data.items() if k not in RESERVED}
    return {"pn": pn, "rev": rev, **meta}, lines, problems


def run(definition: str, out: str = "", name: str = "") -> int:
    """
    Stage a kit definition as a part.

    Writes into an EXISTING staging directory when pointed at one, so a kit and
    the assemblies it names can be merged as one patch.
    """
    from . import vault as vaultmod

    root = paths.repo_root()
    src = Path(definition)
    if not src.is_absolute():
        src = root / src
    if not src.is_file():
        print(f"no such kit definition: {src}")
        return 2

    fields, lines, problems = load(src)
    if problems:
        for p in problems:
            print(p)
        return 2

    res = vaultmod.resolve()
    latest = {"all": set(res), "newest": {}}
    for (pn, rev) in res:
        if rev > latest["newest"].get(pn, 0):
            latest["newest"][pn] = rev

    bom, bad = [], []
    for pn, want, qty in lines:
        rev, why = _pin(pn, want, latest)
        if rev is None:
            bad.append(f"  {pn}: {why}")
            continue
        bom.append({"pn": pn, "rev": rev, "qty": qty})
        print(f"  {pn}.V{rev} x{qty:g}   ({why})")
    if bad:
        print(f"\n{len(bad)} line(s) could not be pinned:")
        for b in bad:
            print(b)
        return 2

    pn, rev = fields["pn"], fields["rev"]
    outdir = Path(out or (paths.build_dir() / (name or pn)))
    if not outdir.is_absolute():
        outdir = root / outdir
    outdir.mkdir(parents=True, exist_ok=True)

    # The definition travels with the part, and its hash is what `compare`
    # reads to decide the content moved. See the module docstring.
    dest = outdir / f"{pn}{STAGED}"
    if dest.resolve() != src.resolve():
        shutil.copyfile(src, dest)
    digest = store.sha256_file(dest)

    record = {
        **{k: v for k, v in fields.items() if k not in ("pn", "rev")},
        "pn": pn,
        "rev": rev,
        # Read by `compare`: a kit IS its definition and has no STEP/PDF/DXF
        # that could be missing, so the derivative gate does not apply.
        "kind": "kit",
        "source": dest.name,
        "config": "",
        "files": [{"name": dest.name, "role": "source", "sha256": digest,
                   "bytes": dest.stat().st_size}],
        "bom": sorted(bom, key=lambda k: k["pn"]),
        "compiled_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    store.write_index(outdir / f"{pn}.yaml", record)

    print(f"\n{pn}.V{rev}: {len(bom)} line(s), {digest[:12]}")
    print(f"wrote {outdir}")
    return 0
