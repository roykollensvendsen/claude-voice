"""Every tmux command the bridge runs is built by one helper (#627, recovery design v3.2 §1, v3.5 k7, f4).

Another project's `tmux kill-server` once ended every voice session. The fix is a tmux server of
the bridge's own, and that only holds if no call slips past the helper onto tmux's default
server. So a scan of the source fails on any tmux command built anywhere else, the way the git
scan does for safe_git.
"""

import ast
import pathlib
import re

import pytest

from claude_voice import tmuxing

SRC = pathlib.Path(__file__).parent.parent / "src" / "claude_voice"

#: A string that starts tmux in a shell: "tmux" and then an option or one of its commands.
SHELL = re.compile(r"^\s*tmux\s+(-|[a-z]+-[a-z]+\b|attach\b|ls\b|new\b|kill)")


def _tmux_word(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == tmuxing.PROGRAM


def _argv(parts: list[ast.expr]) -> bool:
    """Whether a list or tuple runs tmux: "tmux" alone, or "tmux" then an option, a tmux
    command, or anything worked out at run time. ("tmux", "window") is a pair of labels."""
    for at, part in enumerate(parts):
        if not _tmux_word(part):
            continue
        after = parts[at + 1 : at + 2]
        if len(parts) == 1:
            return True
        if after and not isinstance(after[0], ast.Constant):
            return True
        if after and isinstance(after[0].value, str) and SHELL.match(f"tmux {after[0].value}"):
            return True
    return False


def _shell_text(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr) and node.values:
        node = node.values[0]
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(SHELL.match(node.value))


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            found.add(id(body[0].value))
    return found


def tmux_built_outside(source: str) -> list[int]:
    """The lines of `source` that build a tmux command without the helper."""
    tree = ast.parse(source)
    skip = _docstrings(tree)
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)) and _argv(node.elts):
            lines.append(node.lineno)
        elif isinstance(node, ast.Call) and node.args and _tmux_word(node.args[0]):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name in ("which", "find"):
                lines.append(node.lineno)
        elif isinstance(node, (ast.Constant, ast.JoinedStr)) and id(node) not in skip and _shell_text(node):
            lines.append(node.lineno)
    return sorted(set(lines))


def test_no_module_builds_a_tmux_command_but_through_the_helper():
    """A new tmux call that skips the helper is caught here, not in review."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "tmuxing.py":
            continue
        found += [f"{path.relative_to(SRC)}:{line}" for line in tmux_built_outside(path.read_text(encoding="utf-8"))]
    assert found == [], f"a tmux command built without tmuxing at {found}"


@pytest.mark.parametrize(
    "source",
    [
        'run(["tmux", "capture-pane", "-p"])',
        'run(("tmux", "has-session"))',
        'spawn([*NEW_TERMINAL, "tmux", "attach-session"])',
        'TMUX = ["tmux", "new-session", "-d"]',
        'run(["tmux"])',
        'run(["tmux", *words])',
        'run(["tmux", "ls"])',
        'if shutil.which("tmux"): pass',
        'if find("tmux"): pass',
        'os.system("tmux kill-server")',
        'subprocess.run("tmux -L voice ls", shell=True)',
        'subprocess.run(f"tmux attach -t {name}", shell=True)',
    ],
)
def test_the_scan_catches_each_way_of_starting_tmux(source):
    assert tmux_built_outside(source) == [1]


@pytest.mark.parametrize(
    "source",
    [
        'say = "tmux could not show it"',
        'kind = "tmux"',
        'TMUX, WINDOW = "tmux", "window"',
        'return command, "tmux"',
        'if part[0] == "tmux": pass',
        'detail = "No desktop, so new sessions open in tmux (attach with `tmux attach`)"',
        'def f():\n    """tmux new-session is built by the helper."""',
    ],
)
def test_the_scan_leaves_words_about_tmux_alone(source):
    assert tmux_built_outside(source) == []


def test_a_call_with_no_socket_goes_to_tmux_s_own_default_server():
    assert tmuxing.argv("capture-pane", "-p", "-t", "%1") == ["tmux", "capture-pane", "-p", "-t", "%1"]


def test_a_named_socket_is_given_with_dash_l():
    assert tmuxing.argv("has-session", "-t", "=voice", socket="voice") == [
        "tmux",
        "-L",
        "voice",
        "has-session",
        "-t",
        "=voice",
    ]


def test_a_tmux_socket_path_is_given_with_s_and_a_name_with_l():
    path = "/tmp/tmux-1000/default"
    assert tmuxing.argv("list-panes", "-a", socket=path) == ["tmux", "-S", path, "list-panes", "-a"]


@pytest.mark.parametrize("socket", ["", "-f/etc/evil.conf", "-L"])
def test_a_tmux_socket_tmux_could_read_as_an_option_is_refused(socket):
    with pytest.raises(ValueError, match="socket"):
        tmuxing.argv("ls", socket=socket)


@pytest.mark.parametrize(
    ("server", "socket"),
    [
        ("/run/user/1000/tmux-1000/voice,4242,0", "/run/user/1000/tmux-1000/voice"),
        ("/tmp/tmux-1000/default,77", "/tmp/tmux-1000/default"),
        ("/tmp/a,b/default,4242", "/tmp/a"),
    ],
)
def test_a_recorded_tmux_server_gives_its_socket_path(server, socket):
    assert tmuxing.recorded(server) == socket


@pytest.mark.parametrize("server", ["", ",4242", "voice,4242", "-L,4242"])
def test_a_recorded_tmux_server_is_used_only_as_an_absolute_socket_path(server):
    """No recorded server, or one that is not a full path, leaves the call on tmux's default server."""
    assert tmuxing.recorded(server) is None


def test_tmux_is_found_by_its_one_name():
    asked = []
    assert tmuxing.present(lambda name: asked.append(name) or "/usr/bin/tmux") is True
    assert asked == ["tmux"]
    assert tmuxing.present(lambda _name: None) is False
