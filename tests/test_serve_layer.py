"""The modules taken out of build_server get what they need as arguments, never from server.

A module in claude_voice/serve that imported server would load it twice over, or in a circle,
and could reach names build_server binds only later. So none may import server, nor the
command lines above it.

This is a stand-in. The ratchet's layer check reads only the package's top modules, so it
does not see serve/ yet. Branch fix/ratchet-layers-in-subpackages makes it read sub-packages,
with serve given its own layer. Once that lands, this file stays as a second check.
"""

import ast
from pathlib import Path

import claude_voice

SERVE = Path(claude_voice.__file__).parent / "serve"
ABOVE = {"server", "cli", "cv"}  # the layers that put the bridge together, and the command lines


def _package_imports(path: Path, depth: int = 1) -> set[str]:
    """The claude_voice modules `path` names in its imports, at any depth in the file.

    `depth` is how many folders below claude_voice the module sits: 1 for serve/x.py, 2 for
    serve/watches/x.py. A relative import that climbs that far plus one reaches claude_voice.
    """
    top = depth + 1
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level == top and not base:
                found.update(alias.name for alias in node.names)
            elif node.level == top or base.startswith("claude_voice."):
                found.add(base.removeprefix("claude_voice.").split(".")[0])
            elif base == "claude_voice":
                found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(a.name.split(".")[1] for a in node.names if a.name.startswith("claude_voice."))
    return found


def test_no_serve_module_imports_server_while_the_ratchet_cannot_see_serve():
    modules = sorted(SERVE.rglob("*.py"))
    assert [m.name for m in modules if m.name != "__init__.py"], "no module in serve to check"
    reached = {str(m.relative_to(SERVE)): _package_imports(m, len(m.relative_to(SERVE).parts)) & ABOVE for m in modules}
    assert all(not used for used in reached.values()), reached


def test_a_module_in_a_sub_folder_of_serve_that_imports_server_is_caught(tmp_path):
    """A part in serve/watches/ climbs one more level to reach server; the check climbs with it."""
    module = tmp_path / "m.py"
    for text in ("from ... import server", "from ...server import build_server"):
        module.write_text(text + "\n", encoding="utf-8", newline="")
        assert "server" in _package_imports(module, 2), text
    module.write_text("from .. import bridge\n", encoding="utf-8", newline="")
    assert "server" not in _package_imports(module, 2)


def test_the_check_sees_each_way_of_importing_server(tmp_path):
    """Each spelling of an import of server is caught, so the test above cannot pass by missing one."""
    spellings = [
        "from .. import server",
        "from ..server import build_server",
        "from claude_voice.server import build_server",
        "from claude_voice import server",
        "import claude_voice.server",
        "def late():\n    from ..server import build_server\n",
    ]
    for text in spellings:
        module = tmp_path / "m.py"
        module.write_text(text + "\n", encoding="utf-8", newline="")
        assert "server" in _package_imports(module), text
