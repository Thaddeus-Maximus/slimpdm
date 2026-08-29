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
import re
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




# -- the same check, for the JavaScript these modules carry -----------------
#
# The pages embed their behaviour as Python string constants, which nothing
# compiles until a browser does -- so a rename that leaves one reader behind is
# a ReferenceError that surfaces on a click, in a branch, on somebody else's
# machine. That is exactly what happened when `qi` became `S.q`: the weight
# half of a breakdown kept working and the cost half silently stopped
# redrawing, because the dead name was only reached from one of them.
#
# Deliberately as conservative as the Python half. Names that could be object
# keys, property accesses or declarations are dropped rather than guessed at:
# a false negative costs a bug this would have caught, a false positive costs
# the whole check, because a check that cries wolf is a check nobody runs.

JS_GLOBALS = {
    "window", "document", "location", "history", "navigator", "console",
    "localStorage", "sessionStorage", "JSON", "Math", "Date", "Object",
    "Array", "String", "Number", "Boolean", "RegExp", "Error", "Map", "Set",
    "Promise", "Blob", "URL", "URLSearchParams", "FormData", "Infinity",
    "NaN", "undefined", "null", "true", "false", "this", "arguments",
    "parseInt", "parseFloat", "isNaN", "isFinite", "encodeURIComponent",
    "decodeURIComponent", "encodeURI", "decodeURI", "setTimeout",
    "clearTimeout", "setInterval", "clearInterval", "requestAnimationFrame",
    "alert", "confirm", "prompt", "fetch", "event", "Element", "Node",
    "HTMLElement", "getComputedStyle", "structuredClone",
    # Reached without `window.` in front of them, which is how these scripts
    # write them.
    "addEventListener", "removeEventListener", "dispatchEvent", "matchMedia",
    "scrollTo", "getSelection", "postMessage", "open", "close", "focus",
    "blur", "print", "atob", "btoa",
}

JS_KEYWORDS = {
    "var", "let", "const", "function", "return", "if", "else", "for", "while",
    "do", "break", "continue", "switch", "case", "default", "try", "catch",
    "finally", "throw", "new", "delete", "typeof", "instanceof", "in", "of",
    "void", "class", "extends", "super", "yield", "await", "async", "static",
    "get", "set", "import", "export", "from", "as", "debugger", "with",
}

_ID = r"[A-Za-z_$][A-Za-z0-9_$]*"


def js_blobs(tree: ast.Module) -> list:
    """
    [(name, source)] for every module-level constant that holds JavaScript.

    Found by NAME -- `JS`, `SORT_JS`, `CONFIRM_JS` -- because that is the
    convention these modules already follow, and by the string it ends up as
    rather than by the expression that builds it: a raw literal with a
    `.replace()` chain hung off it is still one string once the substitutions
    are done, and a substitution cannot introduce an identifier.
    """
    out = []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if not any(n == "JS" or n.endswith("_JS") for n in names):
            continue
        text = "".join(s.value for s in ast.walk(node.value)
                       if isinstance(s, ast.Constant) and isinstance(s.value, str))
        if text.strip():
            out.append((names[0], text))
    return out


def js_strip(code: str) -> str:
    """
    The code with comments, strings and regex literals blanked out.

    They are where an identifier is not an identifier, and reading them as code
    is how `'.bd-measure'` becomes a report about a variable called `measure`.
    """
    out, i, n = [], 0, len(code)
    while i < n:
        c = code[i]
        if c == "/" and i + 1 < n and code[i + 1] == "/":
            while i < n and code[i] != "\n":
                i += 1
        elif c == "/" and i + 1 < n and code[i + 1] == "*":
            i += 2
            while i + 1 < n and not (code[i] == "*" and code[i + 1] == "/"):
                i += 1
            i += 2
        elif c in "'\"`":
            q, i = c, i + 1
            while i < n and code[i] != q:
                i += 2 if code[i] == "\\" else 1
            i += 1
            out.append(" ")
        elif c == "/" and _regex_here(out):
            i += 1
            while i < n and code[i] != "/":
                i += 2 if code[i] == "\\" else 1
            i += 1
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _regex_here(out: list) -> bool:
    """Is this `/` the start of a literal, or a division sign?"""
    for c in reversed(out):
        if c.isspace():
            continue
        # After a value, `/` divides. After an operator or an opening bracket,
        # it opens a pattern.
        return c in "(,=:[!&|?{};+-*%~^<>"
    return True


def js_declared(code: str) -> set:
    """Every name this code binds: declarations, parameters, function names."""
    out = set()
    out |= set(re.findall(r"\bfunction\s+(" + _ID + r")", code))
    out |= set(re.findall(r"\bcatch\s*\(\s*(" + _ID + r")", code))
    # Parameter lists, of both spellings.
    # `(?:ID)?` and not `ID?`: the second makes the NAME lazy rather than
    # optional, so an anonymous `function(e){` matched nothing and every
    # callback parameter in the codebase read as undeclared.
    lists = re.findall(r"\bfunction\s*(?:" + _ID + r")?\s*\(([^)]*)\)", code)
    lists += re.findall(r"\(([^()]*)\)\s*=>", code)
    for one in re.findall(r"(?<![\w$.])(" + _ID + r")\s*=>", code):
        out.add(one)
    for group in lists:
        out |= {p.strip().lstrip(".") for p in group.split(",") if p.strip()}
    # `var a = 1, b = 2;` -- every name at the top level of the declaration,
    # not just the first, or a page's worth of locals reads as undeclared.
    for m in re.finditer(r"\b(?:var|let|const)\s", code):
        out |= _declared_run(code, m.end())
    return {o for o in out if re.fullmatch(_ID, o)}


def _declared_run(code: str, start: int) -> set:
    """The names a single `var`/`let`/`const` statement introduces."""
    out, depth, i, expect = set(), 0, start, True
    while i < len(code):
        c = code[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break                      # `for (var p in l)` ends here
            depth -= 1
        elif depth == 0 and c == ";":
            break
        elif depth == 0 and c == ",":
            expect = True
        elif expect and (c.isalpha() or c in "_$"):
            m = re.match(_ID, code[i:])
            out.add(m.group(0))
            i += m.end()
            expect = False
            continue
        elif not c.isspace():
            expect = False
        i += 1
    return out


def js_read(code: str) -> set:
    """
    Names this code reads as values, as far as this can tell.

    An occurrence after a dot is a property and an occurrence before a colon is
    a key or a label, and neither is a name that has to exist -- so both are
    skipped, at the cost of missing a genuine read spelled the same way.
    """
    out = set()
    for m in re.finditer(r"(?<![\w$])(" + _ID + r")", code):
        if m.start() and code[m.start() - 1] == ".":
            continue
        if re.match(r"\s*:", code[m.end():]):
            continue
        out.add(m.group(1))
    return out


def check_js(path: Path) -> list:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return []                          # the Python half reports that
    out = []
    for name, text in js_blobs(tree):
        code = js_strip(text)
        # A SCREAMING_CASE name is a constant the PAGE writes in beside the
        # script rather than one the script declares -- `SELECTION_DIR` is
        # composed in Python and emitted just above it. The convention is the
        # only thing that can tell the two apart from here, and it is one this
        # codebase already keeps.
        missing = sorted(n for n in js_read(code) - js_declared(code)
                         - JS_GLOBALS - JS_KEYWORDS
                         if n != n.upper() or n.lower() == n)
        if missing:
            out.append((path, name, missing))
    return out


def main(argv=None) -> int:
    args = list(argv or sys.argv[1:])
    roots = [Path(a) for a in args] or [Path(__file__).parent / "slimpdm"]
    files = []
    for r in roots:
        files += sorted(r.rglob("*.py")) if r.is_dir() else [r]
    files = [f for f in files if "__pycache__" not in f.parts]

    problems, js = [], []
    for f in files:
        problems += check(f)
        js += check_js(f)
    for path, fn, names in problems:
        print(f"{path}: {fn}() reads but never binds: {', '.join(names)}")
    for path, const, names in js:
        print(f"{path}: {const} (JavaScript) reads but never declares: "
              f"{', '.join(names)}")
    print(f"\n{len(files)} files, {len(problems)} function(s) with unbound "
          f"names, {len(js)} script(s) with undeclared ones")
    return 1 if (problems or js) else 0


if __name__ == "__main__":
    sys.exit(main())
