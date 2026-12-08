"""Every file read or written as text names its encoding, so Windows reads back what Linux wrote.

Ruff's PLW1514 catches this only where it can see the receiver is a pathlib.Path. A path built
from an untyped pytest fixture, such as `(tmp_path / "x").write_text(text)`, slips past it, and on
Windows the default encoding is not UTF-8. So this reads the code itself, whatever the receiver.

A call named open or read_text that is not a file, such as a client's own open(), carries
`# no encoding: <why>` on its line, so each exception is visible where it is made.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = ("src", "tests", "scripts")
TEXT_METHODS = ("read_text", "write_text")
MODE_LETTERS = set("rwxabt+U")
OPENS = ("open", "fdopen")
NOT_A_FILE_OPEN = {"os"}  # os.open takes flags and returns a descriptor, never text
EXCEPTION = "# no encoding:"


def _names_encoding(call: ast.Call) -> bool:
    """Whether the call names an encoding, or passes keywords on with ** where it may."""
    return any(k.arg == "encoding" or k.arg is None for k in call.keywords)


def _is_mode(value: object) -> bool:
    return isinstance(value, str) and bool(value) and set(value) <= MODE_LETTERS


def _mode(call: ast.Call) -> str:
    """The open mode the call names, or "r" when it names none."""
    for k in call.keywords:
        if k.arg == "mode":
            return k.value.value if isinstance(k.value, ast.Constant) and isinstance(k.value.value, str) else ""
    for arg in call.args:
        if isinstance(arg, ast.Constant) and _is_mode(arg.value):
            return str(arg.value)
    return "r"


def _opens_text(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        named = func.id == "open"
    elif isinstance(func, ast.Attribute) and func.attr in OPENS:
        named = func.attr == "fdopen" or not (isinstance(func.value, ast.Name) and func.value.id in NOT_A_FILE_OPEN)
    else:
        return False
    return named and "b" not in _mode(call)


def unnamed_encodings(root: Path = ROOT) -> list[str]:
    """Each text read or write under src, tests and scripts that names no encoding, as path:line."""
    found = []
    for folder in FOLDERS:
        for path in sorted(p for p in (root / folder).rglob("*.py") if p.is_file()):  # rows sit in .py folders
            source = path.read_text(encoding="utf-8")
            lines = source.splitlines()
            calls = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and not _names_encoding(n)]
            for line in sorted({c.lineno for c in calls if _reads_or_writes_text(c)}):
                if EXCEPTION not in lines[line - 1]:
                    found.append(f"{path.relative_to(root).as_posix()}:{line}")
    return found


def _reads_or_writes_text(call: ast.Call) -> bool:
    text_method = isinstance(call.func, ast.Attribute) and call.func.attr in TEXT_METHODS
    return text_method or _opens_text(call)


def test_every_text_read_or_write_names_its_encoding():
    """A read_text, write_text or text-mode open with no encoding= reads differently on Windows."""
    missing = unnamed_encodings()
    assert missing == [], f"{len(missing)} text reads or writes name no encoding:\n" + "\n".join(missing)


def test_the_guard_sees_a_fixture_path_and_lets_bytes_and_named_encodings_pass(tmp_path):
    """A path from a fixture is caught; binary modes, bytes and a named encoding are not."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text(
        "def f(tmp_path):\n"
        "    (tmp_path / 'a').write_text('x')\n"
        "    (tmp_path / 'a').read_text()\n"
        "    open(tmp_path / 'a')\n"
        "    (tmp_path / 'a').open('w')\n"
        "    (tmp_path / 'a').write_text('x', encoding='utf-8')\n"
        "    (tmp_path / 'a').read_bytes()\n"
        "    open(tmp_path / 'a', 'rb')\n"
        "    (tmp_path / 'a').open(mode='wb')\n"
        "    os.open(tmp_path / 'a', 0)\n"
        "    os.fdopen(3, 'w')\n"
        "    client.open()  # no encoding: a client, not a file\n",
        encoding="utf-8",
        newline="",
    )
    assert unnamed_encodings(tmp_path) == ["src/m.py:2", "src/m.py:3", "src/m.py:4", "src/m.py:5", "src/m.py:11"]
