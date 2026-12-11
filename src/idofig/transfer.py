"""Move or copy a panel within a figure or to another figure (0.16.0), and put files back as one step.

A panel is portable as an engine operation, so an editor can move, copy and duplicate panels by
hand and no one edits a script. What travels (SPEC.md, *Moving and copying panels*): the panel's
entry, its producer's entry, the producer's script (copied, never moved: one owner per panel, a
copy is a second independent one), its ``panels/<id>/style.json`` and an image panel's file when
it lives in the source figure's directory. What the script reads from the project (``inputs``,
modules under the project) stays where it is and is shared, as it was. A script that depends on
anything else in its figure's directory, or names its figure, is refused: a copy would read the
wrong file, or draw into the old figure.

Every write is all-or-nothing across both directories (:func:`commit`), and the answer carries
``undo``: the files as they were, which ``restore`` puts back in one call.
"""

from __future__ import annotations

import ast
import builtins
import copy
import fcntl
import os
import posixpath
import re
from pathlib import Path

from . import pieces as PC
from . import spec as S
from .errors import IdofigError, SpecError
from .fsutil import dump_json, loads, rel, sha256_bytes, sha256_file, sha256_json, write_atomic
from .project import Project, check_id

MODES = ("move", "copy")
DUPLICATE_OFFSET_MM = 5.0  # a copy within its figure, placed where nothing said: beside, not on top


def _unique(base: str, free) -> str:
    if free(base):
        return base
    n = 2
    while not free(f"{base}-{n}"):
        n += 1
    return f"{base}-{n}"


def _unique_path(path: Path, same: bytes | None = None) -> Path:
    """``path``, or ``<stem>-2<suffix>`` … when it is taken (by a file other than ``same``'s bytes)."""
    def free(stem: str) -> bool:
        p = path.with_name(stem + path.suffix)
        return not p.exists() or (same is not None and p.read_bytes() == same)
    return path.with_name(_unique(path.stem, free) + path.suffix)


def _inside(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _clip(text, n: int = 120) -> str:
    """``text`` from a script or a request, made one bounded line for a message: an answer reaches a GUI
    and an agent's context, which escape it, but should never be handed a multi-line payload (0.23.0)."""
    s = "".join(c if c.isprintable() else " " for c in str(text))
    return s if len(s) <= n else s[: n - 1] + "…"


def _script(project: Project, fid: str, producer: dict) -> tuple[str, Path]:
    """The one ``run`` argument that is a file in the figure's directory, the script that travels:
    the argument as written and the file it resolves to (``..``, an absolute path and a symlink
    are followed, so the copy is placed from where the file really is)."""
    fdir = project.figure_dir(fid).resolve()
    hits = [(arg, path) for arg in producer.get("run", [])[1:]
            if (path := (project.root / arg).resolve()).is_file() and fdir in path.parents]
    if len(hits) != 1:
        raise IdofigError(
            f"producer {producer['id']!r} runs {_clip(producer.get('run'))}: only a producer whose run names one "
            f"script inside {rel(fdir, project.root)}/ travels with its panel (a script elsewhere is shared "
            "by figures that name it; copy it into the figure first)")
    return hits[0]


def _within(project: Project, path: Path, fid: str) -> Path:
    """``path``, refused unless it resolves inside figure ``fid``'s directory: a write a transfer
    makes never lands anywhere else (through ``..``, an absolute path or a symlinked directory)."""
    if project.figure_dir(fid).resolve() not in path.resolve().parents:
        raise IdofigError(f"{path} is not inside {rel(project.figure_dir(fid), project.root)}/: a transfer "
                          "writes nothing outside the figure it copies into")
    return path


def _local_imports(text: str, script: Path) -> list[str]:
    """Modules the script imports from its own directory (Python puts the script's directory first
    on its path), which a copy elsewhere would not find, or would find in another figure."""
    out = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ImportFrom) and node.level:
            out.append("." * node.level + (node.module or ""))
            continue
        names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                 else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
        for name in names:
            top = name.split(".")[0]
            if (script.parent / f"{top}.py").is_file() or (script.parent / top).is_dir():
                out.append(top)
    return sorted(set(out))


# What a script is checked for is read from its syntax tree (0.20.0), never its raw text: 0.18–0.19
# matched regexes, so `figure =` or `__file__` in a comment or a docstring refused a copy, a string
# "a" (a category label) refused one of figure `a`, and `np.loadtxt(f"figures/{fid}/x.csv")`,
# `importlib.import_module("helper")` and `idf.panels(sorted(x), **kw)` passed.
_IDOFIG_CALLS = {"panels", "panel", "save", "resolve_context"}  # what takes figure=
_PATHS = {"os.path.join", "join", "Path", "pathlib.Path", "PurePath", "PurePosixPath", "pathlib.PurePath"}
_DYNAMIC = {"runpy.run_path", "runpy.run_module", "run_path", "run_module", "imp.load_source",
            "importlib.util.spec_from_file_location", "spec_from_file_location", "exec", "execfile"}
_ENV = {"IDOFIG_FIGURE", "IDOFIG_ROOT", "IDOFIG_PRODUCER", "IDOFIG_OUTPUT_DIR"}
_MOVE_OUT = ("move what it reads out of the figure (results/, code/) and reach it from the project root "
             "(ROOT = Path(__file__).resolve().parents[2], or a path relative to the root)")


def _dotted(node) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else None


class _Unreadable(Exception):
    """A script idofig cannot analyse (an expression nested past ``_MAX_DEPTH``)."""


# How deep `_flat` follows one expression through anything but a chain of `+`, `/` and `%` (read in a
# loop: a 1000-term `"a" + "a" + …` refused the whole script in 0.22, and each term re-read the rest).
# Python's own parser stops at 200 nested brackets.
_MAX_DEPTH = 100
_OUTSIDE = "\1"  # a folder above the project root, reached by climbing from Path(__file__)
_PCT = re.compile(r"%(?:\([^)]*\))?[-#0 +]*(?:\*|\d+)?(?:\.(?:\*|\d+))?[hlL]?[diouxXeEfFgGcrsa]")
_BRACES = re.compile(r"\{[^{}]*\}")
_NAMES_OF = {"name": posixpath.basename, "stem": lambda p: posixpath.splitext(posixpath.basename(p))[0],
             "suffix": lambda p: posixpath.splitext(p)[1]}  # a path's own name, never a path


def _up(text: str, n: int) -> str:
    """``text`` (a project-relative posix path, ``\0`` unknown, ``\1`` above the project) ``n`` folders up,
    normalized (``n`` 0: ``a/b/../c`` is ``a/c``)."""
    if "\0" in text:
        return text if n == 0 else "\0"
    out = posixpath.normpath(text + "/.." * n)
    return out if not out.startswith("..") and (out.startswith(_OUTSIDE) or not text.startswith(_OUTSIDE)) else _OUTSIDE


def _flat(node, known: dict, depth: int = 0, memo: dict | None = None) -> str | None:
    """A string or path expression as text — what cannot be read is ``\0`` — or None when ``node``
    builds no string or path. ``known`` holds what is resolved: ``__file__`` (the script's own
    project-relative path) and names bound to a path built from it, by name or by node id; ``memo``,
    when given, what is already read, by node id (each link of a chain is stored as it is read)."""
    if depth > _MAX_DEPTH:
        raise _Unreadable(f"an expression on line {getattr(node, 'lineno', '?')} is nested more than {_MAX_DEPTH} deep")

    def flat(n):
        return _flat(n, known, depth + 1, memo)

    def piece(n):
        f = flat(n)
        return f if f is not None else "\0"
    if id(node) in known:
        return known[id(node)]
    if memo is not None and id(node) in memo:
        return memo[id(node)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
        chain = []  # the links, outermost first
        while (isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)) and id(node) not in known
               and (memo is None or id(node) not in memo)):
            chain.append(node)
            node = node.left
        out = flat(node)
        for link in reversed(chain):
            right = flat(link.right)
            if out is not None or right is not None:
                out = (out if out is not None else "\0") + ("/" if isinstance(link.op, ast.Div) else "") \
                    + (right if right is not None else "\0")
                out = _up(out, 0) if isinstance(link.op, ast.Div) else out
            if memo is not None:
                memo[id(link)] = out
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):  # "figures/%s/x.csv" % fid
        left = flat(node.left)
        return None if left is None else _PCT.sub("\0", left).replace("%%", "%")
    if isinstance(node, ast.Name):
        return known.get(node.id)
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else
                       (flat(v.value) or "\0") if isinstance(v, ast.FormattedValue) and v.format_spec is None
                       and v.conversion == -1 else "\0" for v in node.values)
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        base = flat(node.value)
        return None if base is None else _up(base, 1)
    if isinstance(node, ast.Attribute) and node.attr in _NAMES_OF:
        base = flat(node.value)
        return None if base is None or "\0" in base else _NAMES_OF[node.attr](base)
    if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents"
            and isinstance(node.slice, ast.Constant) and type(node.slice.value) is int and node.slice.value >= 0):
        base = flat(node.value.value)
        return None if base is None else _up(base, node.slice.value + 1)
    if isinstance(node, ast.Call):
        # `.format(fid="fig-1")`, named fields filled by keyword, is the ordinary style (0.24.0: 0.23 read it
        # only without keywords, so it slipped past); no other method here takes one.
        if isinstance(node.func, ast.Attribute) and (not node.keywords or node.func.attr == "format"):
            attr, base = node.func.attr, node.func.value
            if attr in ("resolve", "absolute", "expanduser") and not node.args:
                return flat(base)
            if attr == "joinpath" and node.args:
                b = flat(base)
                return None if b is None else _up("/".join([b, *(piece(x) for x in node.args)]), 0)
            if attr == "format":
                b = flat(base)
                return None if b is None else _BRACES.sub("\0", b.replace("{{", "\2").replace("}}", "\3")) \
                    .replace("\2", "{").replace("\3", "}")
            if attr in ("with_suffix", "with_name", "with_stem") and len(node.args) == 1:
                b = flat(base)  # a file beside it, of a name not read
                return None if b is None else "\0" if "\0" in b else _up(b, 1) + "/\0"
        d = _dotted(node.func)
        if d in _PATHS and node.args:
            return _up("/".join(piece(x) for x in node.args), 0)
        if d in {"str", "os.fspath", "os.path.abspath", "os.path.realpath", "os.path.normpath", "abspath",
                 "realpath", "normpath", "os.path.expanduser"} and len(node.args) == 1:
            return flat(node.args[0])
        if d in {"os.path.dirname", "dirname"} and len(node.args) == 1:
            base = flat(node.args[0])
            return None if base is None else _up(base, 1)
    return None


def _bindings(tree) -> tuple[dict[str, list], set[str]]:
    """Each name a plain assignment binds (``x = v``, ``x: T = v``, ``a, b = u, v``) with the values it
    is given, and the names bound any other way (a loop, ``+=``, ``:=``, a ``with``, a tuple unpacked
    from one value), which nothing follows."""
    binds: dict[str, list] = {}
    plain: set[int] = set()

    def pair(t, v):
        if isinstance(t, ast.Name):
            binds.setdefault(t.id, []).append(v)
            plain.add(id(t))
        elif (isinstance(t, (ast.Tuple, ast.List)) and isinstance(v, (ast.Tuple, ast.List)) and len(t.elts) == len(v.elts)
              and not any(isinstance(x, ast.Starred) for x in (*t.elts, *v.elts))):
            for a, b in zip(t.elts, v.elts):
                pair(a, b)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                pair(t, node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            pair(node.target, node.value)
    other = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and id(n) not in plain}
    return binds, other


def _script_problems(text: str, script: Path, fdir: Path, prefix: str, figures: str, root: Path) -> list[str]:
    """Why a copy of the script, elsewhere, would read the source figure's files or draw into it:
    each as ``line N: what it does: what to change``. Comments and docstrings never count.

    A guard against honest mistakes, not a sandbox: it follows what a figure script plainly writes
    (names bound by plain assignment, idofig imported under an alias, ``__file__`` through ``pathlib``
    and ``os.path``), refuses what it cannot follow where a figure could be named or a file beside the
    script read, and a script written to evade it can (SPEC.md, Moving and copying panels)."""
    tree = ast.parse(text)
    parents = {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    out: list[str] = []
    binds, other = _bindings(tree)
    modules, funcs = {"idofig"}, {}
    imported: set[str] = set()  # names an import binds to something that is not idofig's
    defined = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                (modules if a.name.split(".")[0] == "idofig" else imported).add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                if (node.module or "").split(".")[0] != "idofig" or node.level:
                    imported.add(a.asname or a.name)
                elif a.name == "*":  # idofig's figure-taking functions, by their own names
                    funcs.update((f, f) for f in _IDOFIG_CALLS)
                elif a.name in _IDOFIG_CALLS:
                    funcs[a.asname or a.name] = a.name
                else:
                    modules.add(a.asname or a.name)
    # `__file__` is the script's own path, which a copy has too (0.23.0: 0.22 followed only
    # `Path(__file__)…`, so `HERE = Path(__file__).resolve(); HERE.parents[2]`, `.stem` and
    # `os.path.dirname(os.path.abspath(__file__))` were refused as "climbs 0" or "cannot follow").
    me = script.relative_to(root).as_posix() if root in script.parents else _OUTSIDE
    known: dict = {"__file__": me}  # what is resolved (see _flat)

    def ref(node):
        """What ``node`` names of idofig's: ``"module"``, one of its figure-taking functions, or None."""
        d = _dotted(node)
        if d is None:
            return None
        head, *rest = d.split(".")
        if head in funcs and not rest:
            return funcs[head]
        if head in modules:
            return "module" if not rest or rest[-1] not in _IDOFIG_CALLS else rest[-1]
        return None

    # Names a plain assignment binds to a resolved path (`CODE = ROOT / "code"`), or to idofig or one of
    # its functions (`fn = idf.panels`), followed until nothing more resolves; a name given values that
    # disagree, or bound any other way, is not.
    for _ in range(len(binds) + 1):
        grew = False
        for name, values in binds.items():
            if name in other or name in known or name in funcs or name in modules:
                continue
            refs = {ref(v) for v in values}
            if len(refs) == 1 and (r := refs.pop()) is not None:
                (modules.add(name) if r == "module" else funcs.__setitem__(name, r))
                grew = True
                continue
            if not all(any(isinstance(n, ast.Name) and n.id in known for n in ast.walk(v)) for v in values):
                continue  # built from no resolved path: a string is not followed (`FID = "fig-1"`)
            texts = {_flat(v, known) for v in values}
            if len(texts) == 1 and (t := texts.pop()) is not None and "\0" not in t:
                known[name] = t
                grew = True
        if not grew:
            break

    # Whether idofig itself, or one of its figure-taking functions, is handed around as a value (0.23.0):
    # only then can a call idofig cannot follow be idofig's. 0.22 refused every such call with figure= or
    # **kwargs — PIL's `im.save(p, **opts)`, a callback parameter, anything from a star import.
    def member(node) -> bool:  # `idf.mm`, `idf.name`: idofig's, but no figure-taking function
        d = (_dotted(node) or "").split(".")
        return len(d) > 1 and d[0] in modules and d[-1] not in _IDOFIG_CALLS

    escapes = False
    for node in ast.walk(tree):
        if ref(node) is None or member(node):
            continue
        up = parents.get(id(node))
        if isinstance(up, ast.Attribute) and up.value is node and ref(up) is not None:
            continue  # `idf` of `idf.panels`: the outer name is the one that counts
        if isinstance(up, ast.Call) and up.func is node:
            continue
        if isinstance(up, (ast.Assign, ast.AnnAssign)) and all(
                isinstance(t, ast.Name) and (t.id in funcs or t.id in modules)
                for t in (up.targets if isinstance(up, ast.Assign) else [up.target])):
            continue  # an alias idofig follows
        escapes = True

    def builtin(func) -> bool:
        return isinstance(func, ast.Name) and func.id not in other and func.id not in binds \
            and func.id not in defined and func.id not in imported and hasattr(builtins, func.id)

    def plausibly_idofig(func) -> bool:
        """Whether a call idofig cannot resolve may be one of its figure-taking functions: only where
        one of them, or idofig itself, escapes as a value somewhere in the script."""
        if isinstance(func, ast.Name):
            return escapes and func.id not in imported and func.id not in defined and not builtin(func)
        if isinstance(func, ast.Attribute):
            return escapes and func.attr in _IDOFIG_CALLS and (_dotted(func) or "").split(".")[0] not in imported
        return escapes

    # The script's own path or a folder holding it, bound to a name (`HERE = Path(__file__).parent`):
    # where a script climbs from, so its uses are what is checked, not the binding.
    checked: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if all(isinstance(t, ast.Name) and (k := known.get(t.id)) is not None and (k == me or me.startswith(
                    k + "/") or k == ".") for t in targets):
                checked.add(id(node.value))
    memo: dict[int, str | None] = {}

    def text_of(node):
        if id(node) not in memo:
            memo[id(node)] = _flat(node, known, 0, memo) if isinstance(node, ast.expr) else None
        return memo[id(node)]

    def consumed(node) -> bool:
        """Whether an enclosing expression builds its own string or path from ``node`` (checked there)."""
        up = parents.get(id(node))
        # through what reads nothing alone: `HERE.parents` of `HERE.parents[2]`, `.resolve` of `.resolve()`
        while isinstance(up, ast.FormattedValue) or isinstance(up, ast.Attribute) and text_of(up) is None:
            up = parents.get(id(up))
        return up is not None and text_of(up) is not None
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Subscript) and _dotted(node.value) == "sys.argv" \
                and isinstance(node.slice, ast.Constant) and node.slice.value == 0:
            out.append(f"line {line}: reads sys.argv[0] (its own path): {_MOVE_OUT}")
        elif isinstance(node, (ast.Assign, ast.AugAssign)) and any(
                _dotted(t) == "sys.path" for t in getattr(node, "targets", [getattr(node, "target", None)])):
            out.append(f"line {line}: sets sys.path: add the project's code folder with "
                       "sys.path.insert(0, str(ROOT / \"code\")) instead")
        elif isinstance(node, ast.Call):
            d = _dotted(node.func)
            name = ref(node.func)
            name = None if name == "module" else name
            names_figure = any(k.arg in ("figure", None) for k in node.keywords)
            handed = [r for a in node.args if (r := ref(a)) not in (None, "module")]  # partial(idf.panels, figure=…)
            if name and names_figure or name == "resolve_context" and node.args or handed and names_figure:
                out.append(f"line {line}: names its figure (figure=, a figure id or **kwargs passed to "
                           f"idofig.{name or handed[0]}): remove it — a script in figures/<id>/ needs none, build and "
                           "a direct run both know its figure")
            elif d == "getattr" and node.args and ref(node.args[0]) == "module":
                out.append(f"line {line}: reaches idofig by getattr, so idofig cannot tell whether it names its figure: "
                           "call idofig's function by name")
            elif names_figure and not name and plausibly_idofig(node.func):
                out.append(f"line {line}: passes figure= or **kwargs to a call idofig cannot follow, where idofig's own "
                           "functions are handed around as values: call idofig's function by name, without figure=")
            elif d in {"importlib.import_module", "import_module", "__import__"}:
                arg = node.args[0] if node.args else None
                mod = arg.value.split(".")[0] if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None
                if mod is None or (script.parent / f"{mod}.py").is_file() or (script.parent / mod).is_dir():
                    out.append(f"line {line}: imports {_clip(mod, 60) if mod else 'a module named at run time'} by name"
                               f"{' beside it' if mod else ''}: import it with an import statement, from code/")
            elif d in _DYNAMIC:
                out.append(f"line {line}: runs code from a file ({d}): import it from code/ instead")
            elif d is not None and d.startswith("sys.path.") and node.args:
                where = _flat(node.args[-1], known)
                if where is None or "\0" in where or re.search(
                        rf"(?<![\w.-]){re.escape(prefix)}(/|$)", where.replace("\\", "/")):
                    out.append(f"line {line}: adds to sys.path a folder idofig cannot tell is outside {prefix}/: "
                               "use sys.path.insert(0, str(ROOT / \"code\")), ROOT climbing from Path(__file__)")
                    checked.update(id(n) for n in ast.walk(node.args[-1]))  # said once, here
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # a docstring, or a bare string: it reads nothing
        if isinstance(node, ast.Constant) and isinstance(parents.get(id(node)), ast.Expr):
            continue
        if (not isinstance(node, ast.expr) or isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del))
                or id(node) in checked or (flat := text_of(node)) is None or consumed(node)):
            continue
        flat = flat.replace("\\", "/")
        up = parents.get(id(node))
        if flat in _ENV:
            out.append(f"line {line}: sets or reads {flat}, which says which figure it draws: remove it")
        elif flat == me:
            # Its own path names its copy once copied, so it reads nothing of the old figure; handed to a
            # call idofig cannot follow, what that call reads beside it cannot be told.
            if isinstance(up, ast.Call) and node is not up.func and not builtin(up.func):
                out.append(f"line {line}: passes its own path (__file__) to {_clip(_dotted(up.func) or 'a call', 60)}, "
                           f"which idofig cannot follow: {_MOVE_OUT}")
        elif re.search(rf"(?<![\w.-]){re.escape(prefix)}(/|$)", flat):
            out.append(f"line {line}: reads a path in {prefix}/ (a copy elsewhere reads the old figure's file, as its "
                       f"working directory is the project root): {_MOVE_OUT}")
        elif figures and re.search(rf"(?<![\w.-]){re.escape(figures)}/*\0", flat):
            # shortcut: with figures at the project root (figures == "") a computed f"{fid}/x.csv" is not seen.
            out.append(f"line {line}: builds a path into {figures}/ from a value idofig cannot read (an f-string, a "
                       f"%, a format(), a + or a / with a variable): it may be {prefix}/. {_MOVE_OUT}")
    return list(dict.fromkeys(out))


def _refuse_local(project: Project, fid: str, producer: dict, script: str, path: Path) -> None:
    """Refuse a script that would read the wrong file, or draw into its old figure, as a copy. Read
    from its syntax, so a producer never built (no lock to say what it imported) is checked too."""
    script = _clip(script)  # the `run` argument as written: in every message below
    fdir = project.figure_dir(fid).resolve()
    prefix = rel(project.figure_dir(fid), project.root)
    local = [x for x in producer.get("inputs", []) if _inside(x, prefix)]
    from .build import read_lock

    built = read_lock(project, fid)["producers"].get(producer["id"], {})
    # what its last build imported, when that build ran this command (another run, another script)
    discovered = built.get("discovered", []) if built.get("run") == producer.get("run") else []
    local += [x for x in discovered if _inside(x, prefix) and x != rel(path, project.root)]
    try:  # utf-8-sig: Python runs a script saved with a byte-order mark, so idofig reads it too
        text = path.read_text(encoding="utf-8-sig")
    except (UnicodeDecodeError, OSError) as exc:
        raise IdofigError(f"{script} cannot be read as UTF-8 text ({_clip(exc)}): idofig cannot tell what a copy of it "
                          "would read") from None
    try:
        local += [f"module {m}" for m in _local_imports(text, path)]
        figures = rel(project.figures_dir, project.root)
        problems = _script_problems(text, path, fdir, prefix, "" if figures == "." else figures,
                                    project.root.resolve())
    except SyntaxError as exc:
        raise IdofigError(f"{script} is not Python idofig can read ({_clip(exc.msg, 80)}, line {exc.lineno}): fix it, then "
                          "move or copy its panel") from None
    except (_Unreadable, RecursionError, MemoryError, ValueError) as exc:
        # Refused rather than guessed, and answered as a refusal: a RecursionError reached the client as
        # a traceback (0.21.0).
        raise IdofigError(f"{script} could not be analysed ({_clip(exc or type(exc).__name__)}), so idofig cannot tell what "
                          "a copy of it would read or which figure it draws: move or copy it by hand") from None
    if local:
        raise IdofigError(f"{script} reads {_clip(', '.join(sorted(set(local))), 200)} beside it in {prefix}/: a copy "
                          f"elsewhere would read the old figure's file. {_MOVE_OUT[0].upper()}{_MOVE_OUT[1:]} first")
    if problems:
        raise IdofigError(f"{script} cannot be copied out of {prefix}/ as it is; a copy would read the old figure's "
                          "files or draw into it: " + "; ".join(problems[:6])
                          + (f" (and {len(problems) - 6} more)" if len(problems) > 6 else ""))


def commit(changes: list[tuple[Path, str | bytes | None]]) -> list[tuple[Path, bytes | None]]:
    """Write each ``(path, content)`` (``None`` deletes), all or nothing: if one write fails, every
    file already written is put back. Returns each path with its bytes before (``None``: none)."""
    done: list[tuple[Path, bytes | None]] = []
    try:
        for path, content in changes:
            before = path.read_bytes() if path.exists() else None
            if content is None:
                path.unlink(missing_ok=True)
            else:
                write_atomic(path, content)
            done.append((path, before))
    except BaseException:
        for path, before in reversed(done):
            if before is None:
                path.unlink(missing_ok=True)
                try:  # a panels/<id>/ made for the style.json, left empty
                    path.parent.rmdir()
                except OSError:
                    pass
            else:
                write_atomic(path, before)
        raise
    return done


def _twin(project: Project, to: str, b2: dict, producer: dict, script: str, text: bytes) -> list[dict]:
    """B's producers that are a byte-identical copy of ``producer``: their script in B holds
    ``text``, and run (but for the script), inputs, cost and timeout are the same. A second panel or
    piece of one script carried to B is placed from such a copy instead of copying the script again
    (each copy redrew every sibling as unplaced: 33 s a run for one real script)."""
    same = {k: v for k, v in producer.items() if k not in {"id", "panels", "unplaced", "run"}}
    out = []
    for pr in b2.get("producers", []):
        try:
            s2, p2 = _script(project, to, pr)
        except IdofigError:
            continue
        if ({k: v for k, v in pr.items() if k not in {"id", "panels", "unplaced", "run"}} == same
                and [None if x == s2 else x for x in pr["run"]] == [None if x == script else x for x in producer["run"]]
                and p2.read_bytes() == text):
            out.append(pr)
    return out


def _twin_source(project: Project, fid: str, to: str, a: dict, b2: dict, of: str, style_src: Path) -> str | None:
    """A panel of B that draws what piece source ``of`` draws: a byte-identical copy of its script
    drawing the same name, with the same style.json. A piece carried to B is cut from it."""
    producer = S.producer_of(a, of)
    script, path = _script(project, fid, producer)
    name = S.panel_entry(a, of).get("draws", of)
    style = style_src.read_bytes() if style_src.is_file() else None
    for pr in _twin(project, to, b2, producer, script, path.read_bytes()):
        for q in pr["panels"]:
            kept = project.panel_dir(to, q) / "style.json"
            if (S.panel_entry(b2, q).get("draws", q) == name
                    and (kept.read_bytes() if kept.is_file() else None) == style):
                return q
    return None


def _carry_drawn(project: Project, fid: str, to: str, a: dict, b2: dict, pid: str, entry: dict,
                 changes: list) -> tuple[str, str, dict | None]:
    """Carry drawn panel ``pid`` of ``a`` into ``b2`` as ``entry``: a copy of its script, a producer
    that draws it (``draws`` when its new id is not the script's name) and places nothing else the
    script draws. Returns (the new producer's id, the copied script's path, None). When B already holds
    a byte-identical copy of the script that leaves this panel unplaced and draws everything else at
    the size A does, the panel joins it instead: (its id, its script, what joining replaced)."""
    producer = S.producer_of(a, pid)
    nid = entry["id"]
    script, path = _script(project, fid, producer)
    if to != fid:  # a duplicate stays beside what it reads, in the figure it names
        _refuse_local(project, fid, producer, script, path)
    text = path.read_bytes()
    name = (S.panel_entry(a, pid) or {}).get("draws", pid)
    if nid != name:
        entry["draws"] = name  # the script still asks for its own name
    mine = _sizes(a, producer)
    for pr in _twin(project, to, b2, producer, script, text) if to != fid else []:
        theirs = _sizes(b2, pr)
        # Joined only where the script would draw what it drew in A: every other panel it draws is
        # the same size there (a script may lay one panel out from another's size, 0.18.0).
        if name in pr.get("unplaced", {}) and {k: v for k, v in theirs.items() if k != name} == \
                {k: v for k, v in mine.items() if k != name}:
            pr["panels"] = [*pr["panels"], nid]
            was = pr["unplaced"].pop(name)
            if not pr["unplaced"]:
                del pr["unplaced"]
            # The panel's place is its size from now (what it was in A, or `place`); the size the
            # copy recorded for it goes, and the answer says what it was.
            return pr["id"], _script(project, to, pr)[0], {"producer": pr["id"], "unplaced_was": was}
    rel_in = path.relative_to(project.figure_dir(fid).resolve())
    # never the same file: a copy is a second owner
    target = _unique_path(_within(project, project.figure_dir(to) / rel_in, to))
    new_script = rel(target, project.root)
    changes.append((target, text))
    # Every other panel the script draws, the new figure does not place.
    unplaced = copy.deepcopy(producer.get("unplaced", {}))
    for q in producer["panels"]:
        if q != pid:
            qe = S.panel_entry(a, q)
            unplaced[qe.get("draws", q)] = {"w": qe["place"]["w"], "h": qe["place"]["h"]}
    prid = _unique(producer["id"], lambda i: i not in {p["id"] for p in b2.get("producers", [])})
    new_pr = {k: copy.deepcopy(v) for k, v in producer.items() if k not in {"id", "panels", "unplaced"}}
    new_pr["run"] = [new_script if x == script else x for x in producer["run"]]
    new_pr = {"id": prid, **new_pr, "panels": [nid], **({"unplaced": unplaced} if unplaced else {})}
    b2.setdefault("producers", []).append(new_pr)
    return prid, new_script, None


def _sizes(doc: dict, producer: dict) -> dict:
    """Each name ``producer``'s script draws in ``doc``, with the size it is drawn at."""
    out = {k: (v["w"], v["h"]) for k, v in producer.get("unplaced", {}).items()}
    for q in producer.get("panels", []):
        e = S.panel_entry(doc, q)
        out[e.get("draws", q)] = (e["place"]["w"], e["place"]["h"])
    return out


ORIGIN_MAX = 80  # an undo's `origin`: who asked, in a few words ("canvas", "agent")


def _origin(origin) -> str | None:
    if origin is None:
        return None
    if not isinstance(origin, str):
        raise IdofigError("origin must be a short text (who asked: \"canvas\", \"agent\")")
    return _clip(origin, ORIGIN_MAX).strip() or None


def transfer_panel(project: Project, fid: str, pid: str, *, mode: str, to: str | None = None,
                   new_id: str | None = None, place: dict | None = None, origin: str | None = None) -> dict:
    """Move or copy panel ``pid`` of figure ``fid`` to figure ``to`` (default: ``fid``, a duplicate).

    ``new_id`` names the panel in ``to`` (default: its id, suffixed ``-2``… when taken there);
    ``place`` merges into its place (default: where it was; a duplicate 5 mm right and down);
    ``origin`` (0.23.0) is kept in the undo record and listed with it (`undo_list`)."""
    if mode not in MODES:
        raise IdofigError(f"mode must be move or copy (got {_clip(mode, 40)!r})")
    origin = _origin(origin)
    to = to or fid
    if to == fid and mode == "move":
        raise IdofigError("a panel moves within its figure with the place operation, not a transfer")
    a_path, b_path = project.figure_json(fid), project.figure_json(to)
    if not b_path.is_file():
        raise IdofigError(f"there is no figure {to!r}")
    figures_dir = project.figures_dir.resolve()
    for f in dict.fromkeys([fid, to]):
        # A figure directory linked outside the project took the writes, and the undo then refused
        # every path in it (restore reaches only the figures): a transfer that could not be undone.
        if project.figure_dir(f).resolve().parent != figures_dir:
            raise IdofigError(f"{rel(project.figure_dir(f), project.root)} is a link to "
                              f"{project.figure_dir(f).resolve()}, outside this project's figures: a transfer "
                              "neither writes nor undoes there. Make it a real directory first")
    a = S.load_figure(a_path)
    b = a if to == fid else S.load_figure(b_path)
    src = S.panel_entry(a, pid)
    if src is None:
        raise IdofigError(f"figure {fid!r} has no panel {pid!r}")
    piece = src.get("piece")
    # A piece carries its source (0.17.0): into another figure the source goes too, hidden, so
    # the piece is still cut from a drawing of that figure (`of` never names another figure's panel).
    of = piece["of"] if piece is not None and to != fid else None
    if of is not None and (S.panel_entry(a, of) is None or "piece" in S.panel_entry(a, of)):
        raise IdofigError(f"piece {pid!r} of {fid!r} shows a part of {piece['of']!r}, which it has not got: "
                          "nothing to carry")
    producer = S.producer_of(a, of or pid)
    if producer is None and "image" not in src and piece is None:
        raise IdofigError(f"panel {pid!r} of {fid!r} has no producer (nothing draws it): nothing to carry")
    if of is not None and producer is None:
        raise IdofigError(f"panel {of!r} of {fid!r}, which piece {pid!r} is cut from, has no producer: nothing to carry")
    style_src = project.panel_dir(fid, of or pid) / "style.json"
    style = style_src.read_text(encoding="utf-8") if style_src.is_file() else None

    taken = {p["id"] for p in b.get("panels", [])}
    from .build import read_lock

    locked = set(read_lock(project, to)["panels"])

    def free(i: str) -> bool:
        # What a removed panel left under its id is that panel's: its lock entry and panel.svg (a
        # new panel there could read fresh with the old drawing), its style.json. The id is free
        # only when nothing is left but the very style travelling (the same panel coming back).
        d = project.panel_dir(to, i)
        if i in taken or i in locked or PC.reserved(i):  # a legacy id (0.17–0.18) is never carried anew
            return False
        kept = {p.name for p in d.iterdir()} if d.is_dir() else set()
        return kept <= {"style.json"} and (not kept or (style is not None
                                                        and (d / "style.json").read_text(encoding="utf-8") == style))

    sid = None
    if of is not None:  # the source's id in B: it holds the style travelling, so `free` applies to it
        sid = _unique(of, free)
        taken.add(sid)
        style = None  # a piece's own id keeps no style.json
    if new_id is not None:
        check_id("panel", new_id)
        if not free(new_id):
            raise IdofigError(f"figure {to!r} already has a panel {new_id!r}, or keeps files of a removed one "
                              f"(panels/{new_id}/, its lock entry): pick another id")
        nid = new_id
    else:
        nid = _unique(pid, free)

    # A copy is a whole, shown panel: a hidden source copied alone would show nothing.
    entry = {k: copy.deepcopy(v) for k, v in src.items() if k not in {"draws", "hidden"}}
    entry["id"] = nid
    p0 = dict(src["place"])
    if to == fid and place is None:
        p0["x"], p0["y"] = p0["x"] + DUPLICATE_OFFSET_MM, p0["y"] + DUPLICATE_OFFSET_MM
    keys = {"x", "y"} if piece is not None else {"x", "y", "w", "h"}
    what = "x and y (a piece is as large as its part)" if piece is not None else "x, y, w and h"
    if place is not None and (not isinstance(place, dict) or not set(place) <= keys):
        raise IdofigError(f"place takes {what} in mm (any of them)")
    try:  # rounded to µm, as the place operation rounds
        entry["place"] = {**p0, **{k: round(float(v), 3) for k, v in (place or {}).items()}}
    except (TypeError, ValueError, OverflowError):
        raise IdofigError(f"place takes {what} in mm (any of them)") from None
    if src.get("letter") and src["letter"] in {p.get("letter") for p in b["panels"]}:
        from .scaffold import _next_letter  # the letter is taken there: the next free one, or none

        entry.pop("letter")
        if letter := _next_letter(b):
            entry["letter"] = letter

    changes: list[tuple[Path, str | bytes | None]] = []
    result: dict = {"figure": fid, "to": to, "mode": mode, "panel": pid, "id": nid, "producer": None,
                    "script": None, "source": None, "joined": None, "created": []}
    b2 = copy.deepcopy(b)
    if "image" in src:
        img = (project.root / src["image"]).resolve()
        fdir = project.figure_dir(fid).resolve()
        if to != fid and fdir in img.parents:  # the file is the figure's: it travels with the panel
            data = img.read_bytes()
            target = _unique_path(_within(project, project.figure_dir(to) / img.relative_to(fdir), to), same=data)
            entry["image"] = rel(target, project.root)
            if not target.exists():
                changes.append((target, data))
    elif of is not None and (twin := _twin_source(project, fid, to, a, b2, of, style_src)):
        # B already shows a byte-identical drawing of the source (an earlier piece brought it):
        # this piece is cut from it, and nothing is copied again.
        entry["piece"]["of"] = twin
        result.update(producer=S.producer_of(b2, twin)["id"], script=_script(project, to, S.producer_of(b2, twin))[0],
                      source=twin)
        style_src = None
    elif of is not None:
        # The source travels as a hidden panel of B, with no letter of its own (a hidden panel
        # draws none); A keeps its own for the pieces still cut from it.
        src_entry = {k: copy.deepcopy(v) for k, v in S.panel_entry(a, of).items()
                     if k not in {"draws", "letter", "letter_offset_mm"}}
        src_entry.update(id=sid, hidden=True)
        prid, new_script, joined = _carry_drawn(project, fid, to, a, b2, of, src_entry, changes)
        b2.setdefault("panels", []).append(src_entry)
        entry["piece"]["of"] = sid
        result.update(producer=prid, script=new_script, source=sid, joined=joined)
    elif piece is None:
        prid, new_script, joined = _carry_drawn(project, fid, to, a, b2, pid, entry, changes)
        result.update(producer=prid, script=new_script, joined=joined)
    b2.setdefault("panels", []).append(entry)

    if to == fid:
        a2 = None
        docs = [(b_path, b, b2)]
    else:
        a2 = S.apply_ops(a, [{"op": "panel.remove", "id": pid}]) if mode == "move" else None
        docs = [(b_path, b, b2)] + ([(a_path, a, a2)] if a2 is not None else [])
    for path, _, doc in docs:
        problems = S.validate_figure(doc, expected_id=path.parent.name)
        if problems:
            raise SpecError(path, problems)
        doc["schema"] = S.figure_schema(doc)

    if of is not None:  # the style travels with the drawing: the source's (none when B has its twin)
        style, style_id = (style_src.read_text(encoding="utf-8") if style_src and style_src.is_file() else None), sid
    else:
        style_id = nid
    if style is not None and not (project.panel_dir(to, style_id) / "style.json").exists():
        changes.append((project.panel_dir(to, style_id) / "style.json", style))
    result["created"] = [rel(p, project.root) for p, _ in changes]
    changes += [(path, dump_json(doc)) for path, _, doc in docs]
    # The undo, in the order to apply it: each file as it was (text None: it did not exist; only
    # figure.json existed before, so every one is text), guarded by the sha this step leaves. Recorded
    # before the first file changes (0.23.0): a watcher that sees a figure file change finds its undo
    # listed (`undo_list`) already; a write that fails takes the record back.
    result["undo"] = [{"path": rel(path, project.root),
                       "text": path.read_text(encoding="utf-8") if path.exists() else None,
                       "expect_sha": sha256_bytes(content.encode("utf-8") if isinstance(content, str) else content)}
                      for path, content in reversed(changes)]
    record, result["undo"] = _issue(project, result["undo"], kind="transfer", mode=mode if to != fid else "duplicate",
                    figures=list(dict.fromkeys([fid, to])), origin=origin)
    try:
        commit(changes)
    except BaseException:
        record.unlink(missing_ok=True)
        raise
    # Annotations anchored to a panel that left are kept, detached, and reported (never deleted).
    result["detached_annotations"] = [] if a2 is None else [
        an["id"] for an in a.get("annotations", [])
        if any(isinstance(x, dict) and x.get("panel") == pid
               for x in [an.get(k) for k in ("at", "from", "to")] + list(an.get("via") or []))]
    return result


# The undo records a transfer issued (one file each, named by the hash of the whole undo), so
# `restore {files}` writes only what the engine itself decided an undo may write. A request is
# untrusted: before 0.18, any {path, text: null, expect_sha} under figures/ deleted that file, a
# figure.json included, and with text a figure.json or style.json could be made anywhere there.
# The record's own `expect_sha` is what a restore compares (0.20.0): 0.18–0.19 keyed the record by
# path and text and compared the caller's sha, so an old undo re-sent with each file's current sha
# rolled figure.json back past every later edit, silently.
UNDO_KEPT = 256  # the newest records (0.28.0: 64; every popup write is one now, update_styles); an older undo is not a step an editor still offers
UNDO_MAX_AGE_S = 7 * 24 * 3600  # nor one a week old: its files have moved on, and nothing would say so


class RestoreRefused(IdofigError):
    """Why ``restore`` put nothing back, as a code a GUI matches instead of the words (0.23.0; SPEC.md, The
    server, *Why restore refuses*): ``reason`` is one of ``RESTORE_REASONS``, ``changed`` the files that
    changed since, when that is why."""

    def __init__(self, reason: str, message: str, changed: list[str] | None = None):
        assert reason in RESTORE_REASONS, reason
        self.reason, self.changed = reason, changed
        super().__init__(message)


# Every way `restore` refuses, one code each (SPEC.md lists them with their words).
RESTORE_REASONS = ("invalid", "outside", "no-figure", "no-panel", "no-style", "never-deletes", "invalid-content",
                   "changed", "used", "expired", "unknown", "error")


class UndoConflict(RestoreRefused):
    """An undo whose files changed since the step it reverses; ``changed`` names them."""

    def __init__(self, changed: list[str]):
        super().__init__("changed", f"{', '.join(changed)} changed since this edit: undo would overwrite that work. Nothing "
                         "restored; send overwrite: true to put the files back anyway", changed)


class UndoUnavailable(RestoreRefused):
    """An undo the engine cannot take, and why (0.22.0): ``reason`` is ``used`` (taken already),
    ``expired`` (past the 64 newest or a week old) or ``unknown`` (never issued here, or forgotten)."""

    MESSAGES = {
        "used": "this undo was used already: nothing restored",
        "expired": f"this undo expired (an undo lasts until {UNDO_KEPT} newer ones are issued, or a week): its files "
                   "have moved on; nothing restored",
        "unknown": "files is not an undo this project's idofig issued (a transfer's `undo`, sent whole and unchanged), "
                   "or one so old it is forgotten: nothing restored",
    }

    def __init__(self, reason: str):
        super().__init__(reason, self.MESSAGES[reason])


# A used or expired record leaves a mark (`<key>.used`, `<key>.expired`, empty) so a GUI whose history
# still holds the step can tell it from one never issued (0.22.0: all three were one error). Marks are
# kept a month, at most MARKS_KEPT of them.
MARKS_KEPT = 1024
MARKS_MAX_AGE_S = 30 * 24 * 3600


def _undo_key(files: list[dict]) -> str:
    # `step` (0.29.0) is in the key only when present: a record issued before it keeps its name.
    return sha256_json([[f.get("path"), f.get("text"), f.get("expect_sha")] + ([f["step"]] if "step" in f else [])
                        for f in files])


def _aged(d: Path, pattern: str) -> list[tuple[int, Path]]:
    """``(mtime_ns, path)`` of each file matching ``pattern``, oldest first; one gone by the time it
    is read (another server pruned it) is left out: 0.21 stat-ed it twice and raised."""
    out = []
    for p in d.glob(pattern):
        try:
            out.append((p.stat().st_mtime_ns, p))
        except FileNotFoundError:
            pass
    return sorted(out)


def _prune(d: Path) -> None:
    import time

    now = time.time_ns()
    kept = _aged(d, "*.json")
    for i, (mtime, rec) in enumerate(kept):
        if i < len(kept) - UNDO_KEPT or mtime < now - UNDO_MAX_AGE_S * 10**9:
            try:
                rec.replace(rec.with_suffix(".expired"))  # the mark is dated now, kept a month from now
                rec.with_suffix(".expired").touch()
            except FileNotFoundError:
                pass
    marks = _aged(d, "*.used") + _aged(d, "*.expired")  # a `.claim` is recovered, never pruned (_recover)
    marks.sort()
    for i, (mtime, mark) in enumerate(marks):
        if i < len(marks) - MARKS_KEPT or mtime < now - MARKS_MAX_AGE_S * 10**9:
            mark.unlink(missing_ok=True)


def _issue(project: Project, undo: list[dict], **meta) -> tuple[Path, list[dict]]:
    """Record ``undo`` as one the engine issued, with what `undo_list` says of it (``kind``, ``mode``,
    ``figures``, ``origin``; 0.23.0 — 0.22 records were the bare list, read as kind ``transfer``). Answers
    the record and the undo to hand out: each file stamped with the record's ``step`` (0.29.0), a nonce, so
    two steps whose files are the same bytes (a size going 9, 10, 9, 10) are two records with their own
    ``.used`` marks — 0.28.1 keyed by the files alone, and undoing step 3 used step 1's undo too."""
    import secrets
    import time

    d = project.state_dir / "undo"
    d.mkdir(exist_ok=True)
    step = secrets.token_hex(8)
    undo = [{**f, "step": step} for f in undo]
    key = _undo_key(undo)
    record = {"files": undo, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
              **{k: v for k, v in meta.items() if v is not None}}
    write_atomic(d / f"{key}.json", dump_json(record))
    _prune(d)
    return d / f"{key}.json", undo


def _target_sha(f: dict) -> str | None:
    """The sha256 a file holds once its undo is applied (None: the undo deletes it)."""
    return None if f.get("text") is None else sha256_bytes(f["text"].encode("utf-8"))


def _recover(project: Project, d: Path) -> None:
    """Settle each ``.claim`` whose restore is gone (0.24.0; SPEC.md, The server, *An undo killed while it
    writes*): its owner holds a lock on the record while it restores, so a claim nobody locks was left by a
    restore killed mid-commit. The files say how far it got: every one at its target — it was used; every
    one as the record expects — put back as it was; anything else — put back marked ``interrupted``, and a
    retry completes it (a file already at its target is not a change). 0.23 left the claim alone: the step
    vanished from undo_list and restore answered ``used`` over half-restored files."""
    from .fsutil import read_json

    for claim in d.glob("*.claim"):
        try:
            fh = open(claim, "rb")
        except FileNotFoundError:
            continue
        with fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if os.fstat(fh.fileno()).st_ino != os.stat(claim).st_ino:
                    continue  # settled by its owner or another server since it was opened
            except OSError:
                continue  # its restore is running
            try:
                rec = read_json(claim)
            except (FileNotFoundError, ValueError):
                claim.unlink(missing_ok=True)  # no record: nothing to put back
                continue
            files = rec if isinstance(rec, list) else rec.get("files") if isinstance(rec, dict) else None
            if not isinstance(files, list) or _undo_key(files) != claim.stem:
                claim.unlink(missing_ok=True)
                continue
            now = [sha256_file(project.root / f["path"]) for f in files]
            try:
                if all(n == _target_sha(f) for n, f in zip(now, files)):
                    os.replace(claim, claim.with_suffix(".used"))
                    claim.with_suffix(".used").touch()
                elif all(n == f["expect_sha"] for n, f in zip(now, files)):
                    os.replace(claim, claim.with_suffix(".json"))
                else:
                    rec = {"files": rec, "kind": "transfer"} if isinstance(rec, list) else rec
                    write_atomic(claim.with_suffix(".json"), dump_json({**rec, "interrupted": True}))
                    claim.unlink(missing_ok=True)
            except FileNotFoundError:
                pass  # another server settled it first


def undo_list(project: Project, figure: str | None = None) -> list[dict]:
    """The undo records still usable, newest first (0.23.0, rpc ``undo_list``): ``{undo, kind, mode?,
    figures, files, at, origin?}`` — ``undo`` is what ``restore {files}`` takes, ``files`` its paths — so a
    GUI never reads ``.idofig/undo/`` itself. With ``figure``, those that touch it."""
    from .fsutil import read_json

    d = project.state_dir / "undo"
    if not d.is_dir():
        return []
    _recover(project, d)
    _prune(d)
    out = []
    for _, path in reversed(_aged(d, "*.json")):
        try:
            rec = read_json(path)
        except (FileNotFoundError, ValueError):
            continue  # claimed or pruned by another server meanwhile, or not a record
        if isinstance(rec, list):  # a 0.22 record: the files alone
            rec = {"files": rec, "kind": "transfer"}
        files = rec.get("files") if isinstance(rec, dict) else None
        if not isinstance(files, list) or _undo_key(files) != path.stem:
            continue
        paths = [f.get("path") for f in files if isinstance(f, dict)]
        figs = rec.get("figures") or sorted({p.split("/")[-2] for p in paths
                                             if isinstance(p, str) and p.endswith("/figure.json")})
        if figure is not None and figure not in figs:
            continue
        out.append({"undo": files, "kind": rec.get("kind", "transfer"), **({"mode": rec["mode"]} if "mode" in rec else {}),
                    "figures": figs, "files": paths, "at": rec.get("at"),  # null for a 0.22 record
                    **({"origin": rec["origin"]} if rec.get("origin") else {}),
                    **({"interrupted": True} if rec.get("interrupted") else {})})
    return out


def journal(project: Project, event: str, **fields) -> None:
    """Append one line to the engine's journal, ``.idofig/journal.jsonl`` (0.22.0): what the engine did
    that leaves no other trace — an undo that overwrote later work, a warm preview a run of the script
    replaced. Machine-local, like everything under ``.idofig``.
    shortcut: never trimmed; each line is a rare event. Rotate it if a project ever writes thousands."""
    import json
    import time

    line = json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **fields}, ensure_ascii=False)
    with open(project.state_dir / "journal.jsonl", "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _invalid(exc: SpecError) -> SpecError:
    """A restore refused for what it would write: a SpecError (``data.problems``) with its code."""
    exc.reason = "invalid-content"
    return exc


def restore_files(project: Project, files: list[dict], *, overwrite: bool = False
                  ) -> tuple[list[str], list[str], list[str]]:
    """Put back several files as one step (the ``undo`` a transfer answered), all or nothing. Only
    an undo this project's engine issued, unused and unchanged, is taken: its record says which
    files it may write, what with, and what each must still hold — a file changed since is refused,
    naming every one, unless ``overwrite``. A figure.json is never deleted. Returns the figures
    touched, the files whose later changes ``overwrite`` replaced, and what went wrong after the
    files were restored (they stay restored). Redo is the transfer again."""
    if not isinstance(files, list) or not files:
        raise RestoreRefused("invalid", "files must be a non-empty list of {path, text, expect_sha, step}")
    for f in files:
        if (not isinstance(f, dict) or not {"path", "text", "expect_sha"} <= set(f) <= {"path", "text", "expect_sha", "step"}
                or not isinstance(f["path"], str)):
            raise RestoreRefused("invalid", "each file is {path, text, expect_sha, step} (step: since 0.29.0)")
    if not isinstance(overwrite, bool):
        raise RestoreRefused("invalid", "overwrite must be true or false")
    d = project.state_dir / "undo"
    if d.is_dir():
        _recover(project, d)
        _prune(d)
    record = d / f"{_undo_key(files)}.json"
    try:
        # Held until the restore is settled: a `.claim` nobody locks is one a killed restore left (_recover).
        owner = open(record, "rb")
    except FileNotFoundError:
        raise UndoUnavailable(next((r for r, m in (("used", ".used"), ("used", ".claim"), ("expired", ".expired"))
                                    if record.with_suffix(m).is_file()), "unknown")) from None
    with owner:
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise UndoUnavailable("used") from None  # being taken by another server
        return _restore_claimed(project, files, overwrite, record)


def _restore_claimed(project: Project, files: list[dict], overwrite: bool, record: Path
                     ) -> tuple[list[str], list[str], list[str]]:
    figures_dir = project.figures_dir.resolve()
    changes: list[tuple[Path, str | None]] = []
    for f in files:
        target = (project.root / f["path"]).resolve()
        if figures_dir not in target.parents:
            raise RestoreRefused("outside", f"{_clip(f['path'])} is not inside this project's figures")
        text = f["text"]
        if target.name == "figure.json" and text is None:
            raise RestoreRefused("never-deletes", f"{_clip(f['path'])}: restore never deletes a figure.json")
        if target.name in {"figure.json", "style.json"} and text is not None:
            try:
                doc = loads(text)
            except ValueError as exc:
                raise _invalid(SpecError(f["path"], [f"not valid JSON: {exc}"])) from None
            problems = (S.validate_figure(doc, expected_id=target.parent.name) if target.name == "figure.json"
                        else S.validate_style(doc))
            if problems:
                raise _invalid(SpecError(f["path"], problems))
        elif text is not None:
            raise RestoreRefused("invalid-content", f"{_clip(f['path'])}: restore only deletes a file a transfer "
                                 "created (text null)")
        changes.append((target, text))

    def changed_now() -> dict[str, str | None]:  # each changed file's sha now: what an overwrite replaces
        # A file already at its target is no change (0.24.0): an interrupted restore is completed by a retry.
        return {f["path"]: now for f, (t, _) in zip(files, changes)
                if (now := sha256_file(t)) not in (f["expect_sha"], _target_sha(f))}
    if (changed := changed_now()) and not overwrite:
        raise UndoConflict(list(changed))
    # Claimed before a byte is written (0.23.0): a rename only one server can win. 0.22 marked the record
    # used after writing — a crash between left it live for a second undo, and two servers both wrote.
    claim = record.with_suffix(".claim")
    try:
        os.rename(record, claim)
    except FileNotFoundError:
        raise UndoUnavailable("used") from None
    try:
        if (changed := changed_now()) and not overwrite:  # written by someone else since the check above
            raise UndoConflict(list(changed))
        commit(changes)
    except BaseException:
        try:
            os.replace(claim, record)
        except OSError:
            pass  # the step was issued again meanwhile (its claim removed): the write's own error is the one
        raise
    # The files are restored: nothing below may answer otherwise (0.22 answered a journal failure as an
    # error, so the client believed nothing was restored).
    warnings: list[str] = []
    try:
        os.replace(claim, record.with_suffix(".used"))
        record.with_suffix(".used").touch()
    except OSError as exc:
        warnings.append(f"the undo record could not be marked used ({exc})")
    if changed:  # the caller chose to lose later work: said beyond the answer, which a client may drop
        try:
            journal(project, "undo.overwrite", undo=record.stem,
                    files=[{"path": p, "sha256": sha} for p, sha in changed.items()])
        except OSError as exc:
            warnings.append(f"the overwrite could not be journalled ({exc})")
    for target, text in changes:
        # A file the transfer created leaves no directory it made (panels/<id>/, a script's folder).
        d, top = target.parent, figures_dir / target.relative_to(figures_dir).parts[0]
        while text is None and d != top and top in d.parents:
            try:
                d.rmdir()
            except OSError:
                break
            d = d.parent
    return sorted({t.relative_to(figures_dir).parts[0] for t, _ in changes}), list(changed), warnings
