"""
Flag names a function reads but never binds -- the NameError you only find by
running the thing.

Twice in one session an edit removed the line that DEFINED a local while
leaving the lines that used it, and both times the code imported and compiled
perfectly: `python -m compileall` does not resolve names, and the failure
surfaced only when that branch actually ran, an hour into a compile once and on
the first page load the other time.

    python scripts/pdm/check_unbound.py

Deliberately conservative: it reports a name only when nothing in the function,
the module, or the builtins binds it. Comprehension and lambda scopes are
folded into the enclosing function, so a name bound in either counts as bound.
False negatives are fine; a false positive would make the check ignorable.
"""

from __future__ import annotations

import ast
import builtins
import sys
from pathlib import Path

BUILTINS = set(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__package__", "__spec__",
}


def module_names(tree: ast.Module) -> set:
    """
    Everything bound at module level, at any nesting that is not a function or
    class body.

    Descending matters: `HAVE_COM` is assigned inside a module-level `try`, so
    scanning only `tree.body` reported it missing from every method that reads
    it. Function and class bodies are skipped because a name bound there is
    local to them, not to the module.
    """
    out = {n.name for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue                      # its bindings are its own
            if isinstance(child, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                out.update(t.id for t in ast.walk(child) if isinstance(t, ast.Name))
            elif isinstance(child, (ast.Import, ast.ImportFrom)):
                out.update(a.asname or a.name.split(".")[0] for a in child.names)
            elif isinstance(child, ast.Global):
                out.update(child.names)
            elif isinstance(child, ast.ExceptHandler) and child.name:
                out.add(child.name)
            visit(child)

    visit(tree)
    # Imports inside functions are still module-visible names to a reader of
    # this check; keep them so a lazily-imported module is not reported.
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            out |= {a.asname or a.name.split(".")[0] for a in n.names}
    return out


def bound_in(fn: ast.AST) -> set:
    """
    Every name this function binds, INCLUDING inside nested functions.

    Deliberately over-broad: a closure reads names bound by the function that
    encloses it, so treating each nested function in isolation reported every
    one of them. Over-counting bindings costs false negatives, which is the
    side to err on -- a check that cries wolf is a check nobody runs.
    """
    bound = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.arg):
            bound.add(n.arg)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bound.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if n is not fn:
                bound.add(n.name)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            bound |= {a.asname or a.name.split(".")[0] for a in n.names}
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            bound |= set(n.names)
    return bound


def check_function(fn: ast.AST, mod: set) -> list:
    bound, read = set(), set()
    for n in ast.walk(fn):
        if isinstance(n, ast.arg):
            bound.add(n.arg)
        elif isinstance(n, ast.Name):
            (bound if isinstance(n.ctx, (ast.Store, ast.Del)) else read).add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if n is not fn:
                bound.add(n.name)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            bound |= {a.asname or a.name.split(".")[0] for a in n.names}
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            bound |= set(n.names)
    return sorted(read - bound - mod - BUILTINS)


def check(path: Path) -> list:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [(path, "<module>", [f"syntax error: {exc}"])]
    out = []

    def visit(node, available):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                missing = check_function(child, available)
                if missing:
                    out.append((path, child.name, missing))
                # A nested function may read anything this one binds.
                visit(child, available | bound_in(child))
            else:
                visit(child, available)

    visit(tree, module_names(tree))
    return out


def main(argv=None) -> int:
    args = list(argv or sys.argv[1:])
    roots = [Path(a) for a in args] or [Path(__file__).parent / "slimpdm"]
    files = []
    for r in roots:
        files += sorted(r.rglob("*.py")) if r.is_dir() else [r]
    files = [f for f in files if "__pycache__" not in f.parts]

    problems = []
    for f in files:
        problems += check(f)
    for path, fn, names in problems:
        print(f"{path}: {fn}() reads but never binds: {', '.join(names)}")
    print(f"\n{len(files)} files, {len(problems)} function(s) with unbound names")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
