"""Every bridge file a hook can load, followed all the way down, and every load the walk cannot read.

A safety hook runs as the owner, so each file it loads must be closed to sessions in the owner's
own checkout. This walk reads the code, never runs it. It follows each import, relative or by the
package's name, and each module or file a call names in writing. A load it cannot read, such as a
module name built at run time, is reported with its file and line and never passed over, so a new
way of loading code fails the test until someone teaches the walk to read it.

Only the standard library is used.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE = "claude_voice"
#: Calls whose first argument names a module to import.
IMPORTERS = frozenset({"import_module", "__import__", "find_spec", "run_module"})
#: Calls that load a file, by the argument that holds its path.
FILE_LOADERS = {"spec_from_file_location": 1, "SourceFileLoader": 1, "run_path": 0}
#: Calls that run text as code; the walk can never tell what text they run.
CODE_RUNNERS = frozenset({"exec", "eval", "compile"})
#: What starts a child process, on the subprocess and os modules.
PROCESS_CALLS = frozenset({"run", "Popen", "call", "check_call", "check_output", "system", "popen"})
PROCESS_PREFIXES = ("exec", "spawn", "posix_spawn")
#: A function of the bridge's that loads the file its caller names; its callers must name it in writing.
WRAPPERS = frozenset({"_beside"})
PY_NAME = re.compile(r"[\w./-]*\.py\b")
#: Modules whose loaders a lookup by name could reach, and the names of those loaders.
LOOKED_UP_IN = frozenset({"subprocess", "os", "importlib", "runpy", "builtins"})
LOADER_NAMES = PROCESS_CALLS | IMPORTERS | {"run_path", "exec_module"}
#: Calls that add a folder Python imports from, on sys.path or through site.
PATH_ADDERS = frozenset({"insert", "append", "extend"})
#: Every load the walk knows by the name it is called by; it must be called by that name, directly.
CALLED_LOADERS = IMPORTERS | frozenset(FILE_LOADERS) | CODE_RUNNERS
#: Modules and loaders that load code from places the walk never reads; any use of one fails it.
UNREAD_MODULES = frozenset({"zipimport", "pkgutil", "pickle", "marshal", "shelve", "imp"})
UNREAD_LOADERS = frozenset({"zipimporter", "SourcelessFileLoader", "ExtensionFileLoader"})


@dataclass
class Walk:
    """What one walk found: the bridge modules reached, and each load it could not read."""

    folder: Path
    allowed: Mapping[tuple[str, str], object]
    seen: set[str] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)
    #: Each allowance used, with the line of the call it covered.
    used: dict[tuple[str, str], int] = field(default_factory=dict)
    #: Each child-process call whose command was read in full, so it is not judged again.
    read: set[int] = field(default_factory=set)
    #: Each node the file being read calls, so a loader named anywhere else is taken as a value.
    called: set[int] = field(default_factory=set)


def module_of(folder: Path, name: str) -> str | None:
    """The bridge file a dotted name loads: a module, or a subpackage's start; None for no file."""
    name = name.removeprefix(PACKAGE).strip(".")
    if name and (folder / f"{name.replace('.', '/')}.py").is_file():
        return name
    package = f"{name}.__init__" if name else "__init__"
    return package if (folder / f"{package.replace('.', '/')}.py").is_file() else None


def closure(folder: Path, starts: list[str], allowed: Mapping[tuple[str, str], object] | None = None) -> Walk:
    """Walk from each start; `allowed` names, by module and function, a child process whose command
    is built at run time, or a folder added to the import path, that the walk cannot read but the
    caller has checked. An allowance that matches nothing is a problem."""
    walk = Walk(folder, allowed or {})
    todo = [*starts, "__init__"]
    while todo:
        name = todo.pop()
        if name not in walk.seen:
            walk.seen.add(name)
            todo += _loads(walk, name)
    stale = [key for key in walk.allowed if key not in walk.used]
    walk.problems += [f"{module}.{function}: an allowance that matches nothing" for module, function in stale]
    return walk


def _loads(walk: Walk, name: str) -> list[str]:
    tree = ast.parse((walk.folder / f"{name.replace('.', '/')}.py").read_text(encoding="utf-8"))
    found: list[str] = []
    walk.called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node, function in _nodes(tree):
        for target in _targets(walk, name, node, function):
            _unread(walk, name, node, [target])
            module = module_of(walk.folder, target)
            # RULE: a load naming no bridge file fails the walk
            if module is None and target.split(".")[0] in ("", PACKAGE):
                walk.problems.append(f"{name}.py:{getattr(node, 'lineno', 0)}: names {target!r}, no bridge file")
            found += [module] if module else []
    return found


def _nodes(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    """Every node with the name of the function it sits in ("" at module level); docstrings left out."""
    docstrings = {id(n.body[0].value) for n in ast.walk(tree) if _has_docstring(n)}  # type: ignore[attr-defined]
    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, function = stack.pop()
        if id(node) not in docstrings:
            yield node, function
        inner = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else function
        stack += [(child, inner) for child in ast.iter_child_nodes(node)]


def _has_docstring(node: ast.AST) -> bool:
    body = getattr(node, "body", None)
    first = body[0] if isinstance(body, list) and body else None
    return isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str)


def _targets(walk: Walk, name: str, node: ast.AST, function: str) -> list[str]:
    """The dotted names one node loads; a load it cannot read is noted as a problem."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        _renamed_process(walk, name, node)
        _renamed_loader(walk, name, node)
        _unread(walk, name, node, _import_words(node))
        named = _imported(name, node)
        if isinstance(node, ast.ImportFrom):
            # An imported name is a module only when such a file exists; otherwise it is a plain name.
            named = named[:1] + [n for n in named[1:] if module_of(walk.folder, n)]
        return named
    if isinstance(node, ast.Constant) and node.value == "PYTHONPATH":
        return _path_added(walk, name, node, function, resolved=False)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _py_names(walk, name, node, function)
    if isinstance(node, ast.Attribute) and _is_process(node) and id(node) not in walk.read:
        return _process(walk, name, node, function)
    if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
        _loader_as_value(walk, name, node)
    if isinstance(node, ast.Subscript):
        _looked_up(walk, name, node, _dict_of(node.value), node.slice)
    if isinstance(node, ast.Call):
        return _called(walk, name, node, function)
    return []


def _dict_of(node: ast.AST) -> ast.AST | None:
    """The module whose namespace `vars(module)` or `module.__dict__` reads, if this is one."""
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "vars" and node.args:
        return node.args[0]
    return node.value if isinstance(node, ast.Attribute) and node.attr == "__dict__" else None


def _looked_up(walk: Walk, name: str, node: ast.AST, module: ast.AST | None, key: ast.AST | None) -> None:
    """A loader reached by its name in writing, through getattr, vars() or __dict__."""
    word = key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else ""
    loader = word in LOADER_NAMES or word.startswith(PROCESS_PREFIXES)
    # RULE: a loader looked up by name fails the walk
    if isinstance(module, ast.Name) and module.id in LOOKED_UP_IN and loader:
        walk.problems.append(f"{name}.py:{getattr(node, 'lineno', 0)}: {module.id}'s {word} looked up by name")


def _path_added(walk: Walk, name: str, node: ast.AST, function: str, resolved: bool) -> list[str]:
    """A folder added to where Python imports from. One that resolves to the package's own source
    folder changes nothing the walk reads; any other needs an allowance, or fails."""
    if not resolved and (name, function) in walk.allowed:
        walk.used[(name, function)] = getattr(node, "lineno", 0)
        return []
    # RULE: a path added at run time that the walk cannot resolve fails the walk
    if not resolved:
        walk.problems.append(f"{name}.py:{getattr(node, 'lineno', 0)}: a folder added to the import path")
    return []


def _is_source_folder(node: ast.AST | None) -> bool:
    """Whether a written path is this package's own source folder: Path(__file__) two folders up."""
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "str" and len(node.args) == 1:
        return _is_source_folder(node.args[0])
    ups = 0
    while isinstance(node, ast.Attribute) and node.attr == "parent":
        node, ups = node.value, ups + 1
    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "resolve":
        node = node.func.value  # type: ignore[attr-defined]
    named = isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Path" and len(node.args) == 1
    return ups == 2 and named and getattr(node.args[0], "id", "") == "__file__"  # type: ignore[union-attr]


def _imported(name: str, node: ast.Import | ast.ImportFrom) -> list[str]:
    """What an import names inside the package; each imported name is tried as a module too."""
    if isinstance(node, ast.Import):
        return [a.name for a in node.names if a.name.split(".")[0] == PACKAGE]
    if node.level:
        scope = name.removesuffix("__init__") + "x" if name.endswith("__init__") else name
        base = scope.split(".")[: -node.level]
        parent = ".".join([PACKAGE, *base, node.module] if node.module else [PACKAGE, *base])
    elif (node.module or "").split(".")[0] == PACKAGE:
        parent = node.module or ""
    else:
        return []
    return [parent] + [f"{parent}.{a.name}".strip(".") for a in node.names if a.name != "*"]


def _renamed_process(walk: Walk, name: str, node: ast.Import | ast.ImportFrom) -> None:
    """A process call is known only as subprocess.x or os.x, so any other spelling of one fails."""
    if isinstance(node, ast.Import):
        renamed = [a.name for a in node.names if a.name in ("subprocess", "os") and a.asname not in (None, a.name)]
    else:
        renamed = [
            a.name
            for a in node.names
            if (node.module == "subprocess")
            or (node.module == "os" and (a.name in PROCESS_CALLS or a.name.startswith(PROCESS_PREFIXES)))
        ]
    # RULE: a process call imported under another name fails the walk
    if renamed:
        walk.problems.append(f"{name}.py:{node.lineno}: {', '.join(renamed)} imported under another name")


def _renamed_loader(walk: Walk, name: str, node: ast.Import | ast.ImportFrom) -> None:
    """A load is known by the name it is called by, so an import that gives one another name fails."""
    loaders = [a.name for a in node.names if a.name in CALLED_LOADERS and a.asname not in (None, a.name)]
    # RULE: a loader imported under another name fails the walk
    if loaders:
        walk.problems.append(f"{name}.py:{node.lineno}: {', '.join(loaders)} imported under another name")


def _loader_as_value(walk: Walk, name: str, node: ast.Name | ast.Attribute) -> None:
    """A loader named anywhere but as the thing called, such as set to a variable or passed on."""
    word = node.id if isinstance(node, ast.Name) else node.attr
    if word in UNREAD_LOADERS:
        _unread(walk, name, node, [word])
    taken = word in CALLED_LOADERS and id(node) not in walk.called and not _on(node, "re")
    # RULE: a loader taken as a value fails the walk
    if taken:
        walk.problems.append(f"{name}.py:{getattr(node, 'lineno', 0)}: {word} taken as a value, not called")


def _import_words(node: ast.Import | ast.ImportFrom) -> list[str]:
    """The modules an import names, and for a from-import each name it takes too."""
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    return [node.module or "", *(a.name for a in node.names)] if not node.level else []


def _unread(walk: Walk, name: str, node: ast.AST, words: list[str]) -> None:
    """A module or loader that loads code from a place the walk never reads."""
    unread = [w for w in words if w.split(".")[0] in UNREAD_MODULES or w in UNREAD_LOADERS]
    # RULE: a loader the walk never reads fails the walk
    if unread:
        where = f"{name}.py:{getattr(node, 'lineno', 0)}"
        walk.problems.append(f"{where}: {', '.join(unread)} loads code the walk cannot read")


def _called(walk: Walk, name: str, node: ast.Call, function: str) -> list[str]:
    called = getattr(node.func, "attr", getattr(node.func, "id", ""))
    if isinstance(node.func, ast.Attribute) and _is_process(node.func):
        return _command(walk, name, node)
    if called == "getattr" and len(node.args) >= 2:
        _looked_up(walk, name, node, node.args[0], node.args[1])
    if _adds_a_path(node.func):
        return _path_added(walk, name, node, function, resolved=bool(node.args) and _is_source_folder(node.args[-1]))
    if called in WRAPPERS and function not in WRAPPERS:
        return _written(walk, name, node, function, 0, ".py")
    if called in IMPORTERS:
        return _written(walk, name, node, function, 0, "")
    if called in FILE_LOADERS:
        return _written(walk, name, node, function, FILE_LOADERS[called], ".py")
    # RULE: text run as code fails the walk
    if called in CODE_RUNNERS and not _on(node.func, "re"):
        walk.problems.append(f"{name}.py:{node.lineno}: {called} runs text the walk cannot read")
    return []


def _written(walk: Walk, name: str, node: ast.Call, function: str, at: int, suffix: str) -> list[str]:
    """The module a loading call names in writing, by its argument at `at`."""
    arg = node.args[at] if len(node.args) > at else None
    written = _literal(arg, function, walk, name)
    if written is None and function in WRAPPERS:
        return []  # the wrapper's own load: its callers are each judged instead
    # RULE: a load the walk cannot read fails the walk
    if written is None:
        walk.problems.append(f"{name}.py:{node.lineno}: a load the walk cannot read: {ast.unparse(node)[:80]}")
        return []
    return _as_module(written, suffix)


def _as_module(written: str, suffix: str) -> list[str]:
    """The dotted name a written module or file name loads; a file is always taken as the bridge's."""
    if suffix and not written.endswith(suffix):
        written += suffix
    if written.endswith(".py"):
        path = written.split(f"{PACKAGE}/")[-1].removesuffix(".py").strip("/")
        return [f"{PACKAGE}.{path.replace('/', '.')}"]
    return [written]


def _command(walk: Walk, name: str, node: ast.Call) -> list[str]:
    """A child process whose command is written out in full. Python started with -m runs that
    module; a .py file it names is taken by the string walk. Any other command is left to the
    process check, which fails it unless allowed."""
    argv = node.args[0] if node.args else None
    words = [_word(word) for word in (argv.elts if isinstance(argv, (ast.List, ast.Tuple)) else [argv])]
    if None in words:
        return []
    walk.read.add(id(node.func))
    texts = [part for word in words for part in str(word).split()]
    # RULE: a child python started on text fails the walk
    if "-c" in texts:
        walk.problems.append(f"{name}.py:{node.lineno}: a child Python runs text the walk cannot read")
    return [texts[texts.index("-m") + 1]] if "-m" in texts[:-1] else []


def _word(node: ast.AST | None) -> str | None:
    """One word of a command, when it is written out: a literal, this Python, or a file named beside this one."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Attribute) and node.attr == "executable" and _on(node, "sys"):
        return "python"
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "str" and len(node.args) == 1:
        return _word(node.args[0])
    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "with_name" and node.args:
        return _word(node.args[0])
    return None


def _literal(arg: ast.AST | None, function: str, walk: Walk, name: str) -> str | None:
    """A string an argument holds in writing: a literal, a with_name of one, or a name set to one."""
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    if isinstance(arg, ast.Call) and getattr(arg.func, "attr", "") == "with_name" and arg.args:
        return _literal(arg.args[0], function, walk, name)
    if isinstance(arg, ast.Name):
        return _assigned(arg.id, function, walk, name)
    return None


def _assigned(variable: str, function: str, walk: Walk, name: str) -> str | None:
    """The one written value a name is given in the same function, when it is given exactly one."""
    tree = ast.parse((walk.folder / f"{name.replace('.', '/')}.py").read_text(encoding="utf-8"))
    values = [
        node.value
        for node, inside in _nodes(tree)
        if inside == function
        and isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == variable for t in node.targets)
    ]
    return _literal(values[0], function, walk, name) if len(values) == 1 else None


def _py_names(walk: Walk, name: str, node: ast.Constant, function: str) -> list[str]:
    """Each file name ending in .py that a string mentions, taken as a load; a bare suffix only in a wrapper."""
    found = []
    for word in PY_NAME.findall(str(node.value)):
        # RULE: a file name built at run time fails the walk
        if word == ".py" and function not in WRAPPERS:
            walk.problems.append(f"{name}.py:{node.lineno}: a file name built at run time")
        found += _as_module(word, ".py") if word != ".py" else []
    return found


def _adds_a_path(func: ast.AST) -> bool:
    """sys.path.insert, append or extend, or site.addsitedir."""
    if not isinstance(func, ast.Attribute):
        return False
    on_sys_path = func.attr in PATH_ADDERS and isinstance(func.value, ast.Attribute) and func.value.attr == "path"
    return (on_sys_path and _on(func.value, "sys")) or (func.attr == "addsitedir" and _on(func, "site"))


def _is_process(node: ast.Attribute) -> bool:
    on = (_on(node, "subprocess") and node.attr in PROCESS_CALLS) or (
        _on(node, "os") and (node.attr in PROCESS_CALLS or node.attr.startswith(PROCESS_PREFIXES))
    )
    return bool(on)


def _process(walk: Walk, name: str, node: ast.Attribute, function: str) -> list[str]:
    """A child process: an allowed one runs no bridge code; any other must be read, or fails."""
    if (name, function) in walk.allowed:
        walk.used[(name, function)] = node.lineno
        return []
    where = function or "the module"
    # RULE: a child process the walk cannot read fails the walk
    walk.problems.append(f"{name}.py:{node.lineno}: a child process the walk cannot read, in {where}")
    return []


def _on(node: ast.AST, module: str) -> bool:
    value = getattr(node, "value", None)
    return isinstance(value, ast.Name) and value.id == module
