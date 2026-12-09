"""Every file the bridge writes as text keeps "\\n" as it is, so Windows writes the bytes Linux does.

Python's text mode turns each "\\n" into os.linesep as it writes, which is "\\r\\n" on Windows. A
reader that takes the file as bytes, or strips only "\\n", then finds a stray "\\r" and refuses the
file or never matches it. That broke the Windows checks more than once, in product code and in a
test fixture. This reads the code itself, so it fails on Linux too.

What it reads, in src, tests and scripts:
- open, io.open, Path.open and os.fdopen in a mode with w, a, x or +, given in place or as mode=,
  with no newline=;
- tempfile's NamedTemporaryFile, TemporaryFile and SpooledTemporaryFile in such a text mode;
- write_text with no newline=;
- logging.FileHandler and its subclasses, which take no newline= at all;
- codecs.open in a write mode. With no encoding it is a plain text open that turns "\\n" into
  "\\r\\n", and it takes no newline=, so use open instead. It is deprecated from Python 3.14.
A mode that is not a literal is counted too, since the guard can't tell it is binary.

A write that really wants the platform's line endings carries `# newline: <why>` on its line, so
each exception is visible where it is made.

Test files with writes from before this guard are on a known list, newline_known.txt, by file
and count; it only shrinks, and a later change drains it file by file. Any other file gets no
allowance. Known limit of the list: within one listed file, fixing an old write while adding a
new one keeps the count and passes. That is accepted, since the count can only go down.

Known limits of the walk: an alias of open (`o = open`), a call through getattr, and code held in
a string that is run later are not seen. A marker counts only on the line the call starts on.
"""

import ast
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
#: Test files with text writes from before this guard, each with how many it may still hold.
KNOWN = Path(__file__).with_name("newline_known.txt")
FOLDERS = ("src", "tests", "scripts")
MODE_LETTERS = set("rwxabt+U")
WRITE_LETTERS = set("wax+")
OPENS = ("open", "fdopen")
NOT_A_FILE_OPEN = {"os"}  # os.open takes flags and returns a descriptor, never text
TEMPORARY = ("NamedTemporaryFile", "TemporaryFile", "SpooledTemporaryFile")
HANDLERS = ("FileHandler", "RotatingFileHandler", "TimedRotatingFileHandler", "WatchedFileHandler")
EXCEPTION = "# newline:"


def _names_newline(call: ast.Call) -> bool:
    """Whether the call names newline=, or passes keywords on with ** where it may."""
    return any(k.arg == "newline" or k.arg is None for k in call.keywords)


def _is_mode(value: object) -> bool:
    return isinstance(value, str) and bool(value) and set(value) <= MODE_LETTERS


def _literal(node: ast.expr) -> str:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else "?"


def _mode(call: ast.Call, place: int, default: str) -> str:
    """The mode the call names, in place `place` or as mode=; `default` when it names none, or
    "?" when it is not a literal."""
    for k in call.keywords:
        if k.arg == "mode":
            return _literal(k.value)
    if len(call.args) > place:
        mode = _literal(call.args[place])
        return mode if mode == "?" or _is_mode(mode) else "?"
    return default


def _text_write_mode(mode: str) -> bool:
    return mode == "?" or ("b" not in mode and bool(set(mode) & WRITE_LETTERS))


def _name(call: ast.Call) -> tuple[str, str]:
    """The called name, and the plain name it is reached through, if any."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id, ""
    if isinstance(func, ast.Attribute):
        return func.attr, func.value.id if isinstance(func.value, ast.Name) else ""
    return "", ""


def _writes_text(call: ast.Call) -> bool:
    name, through = _name(call)
    if name in HANDLERS:
        return True  # a log file handler opens in text mode and takes no newline=
    if name == "open" and through == "codecs":
        # With no encoding it is a plain text open, with translation; it takes no newline=.
        return _text_write_mode(_mode(call, 1, "r"))
    if _names_newline(call):
        return False
    if name == "write_text":
        return True
    if name in TEMPORARY:
        return _text_write_mode(_mode(call, 0, "w+b"))
    plain = isinstance(call.func, ast.Name)
    if name == "fdopen" or (name == "open" and (plain or through == "io")):
        return _text_write_mode(_mode(call, 1, "r"))  # open(file, mode), os.fdopen(fd, mode)
    if name == "open" and through not in NOT_A_FILE_OPEN:
        return _text_write_mode(_mode(call, 0, "r"))  # a path's own open(mode)
    return False


def crlf_writes(root: Path = ROOT) -> list[str]:
    """Each text write that would turn "\\n" into "\\r\\n" on Windows, as path:line."""
    found = []
    for folder in FOLDERS:
        for path in sorted(p for p in (root / folder).rglob("*.py") if p.is_file()):  # rows sit in .py folders
            source = path.read_text(encoding="utf-8")
            lines = source.splitlines()
            calls = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)]
            for line in sorted({c.lineno for c in calls if _writes_text(c)}):
                if EXCEPTION not in lines[line - 1]:
                    found.append(f"{path.relative_to(root).as_posix()}:{line}")
    return found


def known(file: Path = KNOWN) -> dict[str, int]:
    """The test files still allowed their text writes, and how many: a list that only shrinks."""
    pairs = (line.rsplit(" ", 1) for line in file.read_text(encoding="utf-8").splitlines() if line.strip())
    return {path: int(count) for path, count in pairs}


def off_the_known_list(found: list[str], allowed: dict[str, int]) -> list[str]:
    """What differs from the known list: a file over its count, under it, or not on it."""
    counts = Counter(spot.rsplit(":", 1)[0] for spot in found)
    said = []
    for path in sorted(counts.keys() | allowed.keys()):
        have, may = counts.get(path, 0), allowed.get(path, 0)
        if have > may:
            said += [f"{spot} names no newline=" for spot in found if spot.rsplit(":", 1)[0] == path]
        elif have < may:
            drop = "" if have else ", or drop it"
            said.append(f"{path} now has {have}; lower its count in {KNOWN.name} to {have}{drop}")
    return said


def test_no_text_write_turns_newlines_into_crlf():
    """A text-mode write with no newline= writes "\\r\\n" on Windows; tests drain a known list."""
    said = off_the_known_list(crlf_writes(), known())
    assert said == [], f"{len(said)} text writes differ from {KNOWN.name}:\n" + "\n".join(said)


def caught(tmp_path: Path, *lines: str) -> list[int]:
    """The lines of a small module under tests/ that the guard counts."""
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests" / "m.py").write_text(
        "def f(p, fd, m):\n" + "".join(f"    {line}\n" for line in lines), encoding="utf-8", newline=""
    )
    return [int(spot.rsplit(":", 1)[1]) for spot in crlf_writes(tmp_path)]


def test_open_in_a_write_mode_is_caught_in_place_or_as_mode(tmp_path):
    assert caught(tmp_path, "open(p, 'w')", "open(p, mode='a')", "open(p, 'r+')", "open(p, 'x')") == [2, 3, 4, 5]


def test_io_open_and_path_open_are_caught(tmp_path):
    assert caught(tmp_path, "io.open(p, 'w')", "p.open('a', encoding='utf-8')") == [2, 3]


def test_os_fdopen_is_caught(tmp_path):
    assert caught(tmp_path, "os.fdopen(fd, 'w', encoding='utf-8')") == [2]


def test_write_text_is_caught(tmp_path):
    assert caught(tmp_path, "p.write_text('x', encoding='utf-8')") == [2]


def test_a_temporary_file_in_text_mode_is_caught(tmp_path):
    assert caught(
        tmp_path,
        "tempfile.NamedTemporaryFile('w')",
        "tempfile.TemporaryFile(mode='w+')",
        "SpooledTemporaryFile(mode='w')",
        "tempfile.NamedTemporaryFile()",
    ) == [2, 3, 4]


def test_a_log_file_handler_is_caught(tmp_path):
    assert caught(tmp_path, "logging.FileHandler(p)", "RotatingFileHandler(p)") == [2, 3]


def test_codecs_open_in_a_write_mode_is_caught(tmp_path):
    """With no encoding, codecs.open is a plain text open, and it takes no newline= at all."""
    assert caught(tmp_path, "codecs.open(p, 'w')", "codecs.open(p, mode='a', encoding='utf-8')") == [2, 3]


def test_a_mode_that_is_not_a_literal_is_caught(tmp_path):
    assert caught(tmp_path, "open(p, m)", "open(p, mode=m)") == [2, 3]


def test_reads_binary_modes_and_newline_pass(tmp_path):
    assert (
        caught(
            tmp_path,
            "open(p, encoding='utf-8')",
            "open(p, 'wb')",
            "os.fdopen(fd, 'ab')",
            "p.write_bytes(b'x')",
            "os.open(p, 0)",
            "codecs.open(p, encoding='utf-8')",
            "open(p, 'w', encoding='utf-8', newline='')",
            "p.write_text('x', newline='')",
        )
        == []
    )


def test_a_marked_line_passes(tmp_path):
    assert caught(tmp_path, "open(p, 'w')  # newline: a terminal, the platform's endings are wanted") == []


def test_only_test_files_may_be_on_the_known_list():
    assert [path for path in known() if not path.startswith("tests/")] == []


def test_no_file_on_the_known_list_sits_at_zero():
    assert [path for path, count in known().items() if count < 1] == []


def test_a_file_not_on_the_known_list_gets_no_allowance():
    assert off_the_known_list(["tests/b.py:4"], {"tests/a.py": 1, "tests/b.py": 0}) == [
        "tests/a.py now has 0; lower its count in newline_known.txt to 0, or drop it",
        "tests/b.py:4 names no newline=",
    ]
    assert off_the_known_list(["src/c.py:2"], {}) == ["src/c.py:2 names no newline="]


def test_a_file_over_its_known_count_fails_with_each_spot():
    assert off_the_known_list(["tests/a.py:3", "tests/a.py:9"], {"tests/a.py": 1}) == [
        "tests/a.py:3 names no newline=",
        "tests/a.py:9 names no newline=",
    ]


def test_a_file_under_its_known_count_fails_until_the_count_is_lowered():
    assert off_the_known_list(["tests/a.py:3"], {"tests/a.py": 2}) == [
        f"tests/a.py now has 1; lower its count in {KNOWN.name} to 1"
    ]
    assert off_the_known_list([], {"tests/a.py": 2}) == [
        f"tests/a.py now has 0; lower its count in {KNOWN.name} to 0, or drop it"
    ]
    assert off_the_known_list(["tests/a.py:3"], {"tests/a.py": 1}) == []


def test_the_guard_walks_src_tests_and_scripts(tmp_path):
    for folder in ("src", "tests", "scripts"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "m.py").write_text("open('x', 'w')\n", encoding="utf-8", newline="")
    assert crlf_writes(tmp_path) == ["src/m.py:1", "tests/m.py:1", "scripts/m.py:1"]
