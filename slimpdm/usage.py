"""
`slimpdm usage` -- which geometry is actually referenced by an assembly?

The vault seeding gap (DECISIONS.md 14.3) is 270 files wide, but a file that no
assembly references is not a gap -- it is abandoned geometry, and freezing it
would only bloat the vault. This command separates the two so the seeding
decision is made against real numbers instead of filename patterns.

It uses `ISldWorks::GetDocumentDependencies2`, which walks an assembly's
reference tree **without opening it**. That matters: opening 64 assemblies to
answer a counting question would take a long time and would perturb the very
reference-resolution state §5.1 depends on.
"""

from __future__ import annotations

from pathlib import Path

from . import paths, solidworks

GEOM = (".sldprt", ".sldasm")


def _dependencies(sw, path: Path) -> set:
    """Kept as a name other modules import; the work lives on the session."""
    return sw.dependencies(path)


def run(cad_dir: Path | None = None, verbose: bool = False) -> int:
    root = paths.repo_root()
    cad = Path(cad_dir) if cad_dir else root / "cad-v5"
    # SolidWorks will not resolve a path relative to our cwd (swFileNotFound).
    if not cad.is_absolute():
        cad = root / cad
    if not cad.is_dir():
        print(f"no such directory: {cad}")
        return 2

    geometry = {p.stem.upper(): p for p in cad.iterdir() if p.suffix.lower() in GEOM}
    assemblies = sorted(p for p in cad.iterdir() if p.suffix.lower() == ".sldasm")
    print(f"{len(geometry)} geometry files, {len(assemblies)} assemblies in {cad.name}/")

    vaulted = {
        n.split(".V")[0].upper()
        for n in (p.name for p in (root / "vault").iterdir())
        if ".V" in n
    }

    referenced: set = set()
    child_of: dict = {}
    with solidworks.SolidWorks(visible=True) as sw:
        for i, asm in enumerate(assemblies, 1):
            deps = _dependencies(sw, asm)
            deps.discard(asm.stem.upper())
            child_of[asm.stem.upper()] = deps
            referenced |= deps
            if verbose:
                print(f"  [{i}/{len(assemblies)}] {asm.name}: {len(deps)} deps")

    if not referenced:
        print(
            "\nGetDocumentDependencies2 returned nothing for every assembly.\n"
            "That is an API-shape problem, not a real result -- do not read it\n"
            "as 'nothing is referenced'. Run `slimpdm sw-probe` on one assembly."
        )
        return 1

    # A top-level assembly is one no other assembly depends on.
    tops = [a for a in child_of if not any(a in d for d in child_of.values())]
    live = referenced | set(tops)

    used_frozen = sorted(n for n in live if n in geometry and n in vaulted)
    used_unfrozen = sorted(n for n in live if n in geometry and n not in vaulted)
    unused = sorted(n for n in geometry if n not in live)

    print(f"\n  top-level assemblies ......... {len(tops)}")
    print(f"  referenced geometry .......... {len(live & set(geometry))}")
    print(f"    already frozen ............. {len(used_frozen)}")
    print(f"    NOT frozen -- the real gap . {len(used_unfrozen)}")
    print(f"  never referenced (abandoned) . {len(unused)}")

    if used_unfrozen:
        print("\nreferenced but unfrozen -- these are what actually block `get`:")
        for n in used_unfrozen:
            print(f"  {n}")

    print(f"\nnever referenced by any assembly ({len(unused)}):")
    for n in unused:
        print(f"  {n}")

    return 0
