"""The surface a bridge offers the voice, printed by scripts/tool_surface.py so that a commit
that only moves code can be shown to change none of it (split-build-server-v1, step 0)."""

import getpass
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import tool_surface  # noqa: E402

#: The surface check runs in its own CI job on Linux only, and its home-folder guard compares
#: paths as they appear in JSON text, where Windows doubles every backslash.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the tool-surface check runs on Linux only")


def dumped() -> tuple[dict, str]:
    """The surface and its sum, from a process of its own, as CI runs it."""
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "tool_surface.py"), "dump"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    text, total = out.rsplit(tool_surface.SUM, 1)
    return json.loads(text), total.strip()


@pytest.fixture(scope="module")
def surface():
    return dumped()


def names(shown: dict) -> set[str]:
    return {tool["name"] for tool in shown["tools"]}


def test_the_surface_holds_the_bridges_own_tools_and_the_fixtures_plugin_and_machine(surface):
    shown, _ = surface
    assert {"health", "whats_new", "porch_status", "porch_request", "desk-b_agent_info"} <= names(shown)


def test_the_surface_holds_the_web_routes_of_the_page_api_the_consent_page_and_the_health_check(surface):
    paths = {route[0] for route in surface[0]["routes"]}
    assert any(path.startswith("/api/v1/") for path in paths)
    assert {"/oauth/consent", "/healthz"} <= paths


def test_the_surface_holds_the_names_of_the_bridges_background_steps(surface):
    steps = surface[0]["background_steps"]
    assert {"background_step: look", "background_step: work board", "log_failure: the reader warm-up"} <= set(steps)
    assert steps == sorted(steps)


def test_renaming_one_background_step_changes_the_sum(surface, tmp_path):
    shutil.copytree(ROOT / "src", tmp_path / "src")
    server = tmp_path / "src" / "claude_voice" / "server.py"
    text, old = server.read_text(encoding="utf-8"), 'background_step("other machines"'
    assert text.count(old) == 1
    server.write_text(text.replace(old, 'background_step("other hosts"'), encoding="utf-8", newline="")
    script = [sys.executable, str(ROOT / "scripts" / "tool_surface.py"), "dump", "--src", str(tmp_path / "src")]
    out = subprocess.run(script, check=True, capture_output=True, text=True).stdout
    assert out.rsplit(tool_surface.SUM, 1)[1].strip() != surface[1]


def test_a_background_step_named_by_anything_but_plain_text_is_refused(tmp_path):
    steps = "with background_step('look', failures):\n    pass\n"
    (tmp_path / "steps.py").write_text(steps, encoding="utf-8", newline="")
    assert tool_surface.background_steps(tmp_path) == ["background_step: look"]
    (tmp_path / "named.py").write_text("task.add_done_callback(log_failure(what))\n", encoding="utf-8", newline="")
    with pytest.raises(RuntimeError, match=r"named\.py:1"):
        tool_surface.background_steps(tmp_path)


def test_losing_one_of_two_background_steps_with_the_same_name_is_seen(tmp_path):
    """Two steps may share a name; losing one of them must still change what the surface holds."""
    step = "with background_step('look', failures):\n    pass\n"
    (tmp_path / "one.py").write_text(step, encoding="utf-8", newline="")
    (tmp_path / "two.py").write_text(step, encoding="utf-8", newline="")
    both = tool_surface.background_steps(tmp_path)
    assert both == ["background_step: look", "background_step: look"]
    (tmp_path / "two.py").write_text("", encoding="utf-8", newline="")
    assert tool_surface.background_steps(tmp_path) != both


def test_two_dumps_of_the_same_code_have_the_same_sum(surface):
    assert dumped()[1] == surface[1]
    assert re.fullmatch(r"[0-9a-f]{64}", surface[1])


def test_the_surface_names_no_home_folder_user_or_host(surface):
    text = json.dumps(surface[0])
    assert tool_surface.MADE_UP_SECRET not in text
    for private in (str(pathlib.Path.home()), getpass.getuser(), socket.gethostname()):
        assert not re.search(rf"(?<![\w-]){re.escape(private)}(?![\w-])", text), private


def test_a_dump_writes_nothing_into_the_checkout(surface):
    status = ["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=all"]
    before = subprocess.run(status, check=True, capture_output=True, text=True).stdout
    dumped()
    assert subprocess.run(status, check=True, capture_output=True, text=True).stdout == before


def test_the_fixtures_names_are_made_up_and_kept_in_this_repository():
    settings = (tool_surface.FIXTURES / "settings.toml").read_text(encoding="utf-8")
    assert tool_surface.FIXTURES.is_relative_to(ROOT / "tests" / "fixtures")
    assert "porch" in settings and "desk-b" in settings and "garage" not in settings


# -- the guards --------------------------------------------------------------------------------


@pytest.fixture
def restored(monkeypatch):
    """Whatever the guards replace is put back after the test."""
    monkeypatch.setattr(socket.socket, "bind", socket.socket.bind)
    monkeypatch.setattr(subprocess.Popen, "__init__", subprocess.Popen.__init__)


def test_the_surface_bridge_binds_no_port(restored):
    tool_surface.guarded(set())
    with socket.socket() as s, pytest.raises(RuntimeError, match="bind"):
        s.bind(("127.0.0.1", 0))


def test_the_surface_bridge_starts_no_plugin_process(restored):
    tool_surface.guarded({"porch-light-mcp"})
    with pytest.raises(RuntimeError, match="porch-light-mcp"):
        subprocess.Popen(["/usr/bin/porch-light-mcp", "--simulated"])
    assert subprocess.run(["git", "--version"], capture_output=True, check=True).returncode == 0


def test_a_surface_that_names_its_own_home_folder_is_refused(monkeypatch):
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, os.environ.get(name, ""))

    async def naming_home(_server):
        return {"home": os.environ["HOME"]}

    monkeypatch.setattr(tool_surface, "bridge", lambda fixtures, home: None)
    monkeypatch.setattr(tool_surface, "listed", naming_home)
    with pytest.raises(RuntimeError, match="home folder"):
        tool_surface.surface()


# -- the check ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "checked"),
    [
        ("refactor: Move the watch\n\nTool-surface: unchanged\n", True),
        ("refactor: Move the watch\n\n  Tool-surface: unchanged  \n", True),
        ("refactor: Move the watch\n\nSays Tool-surface: unchanged in a sentence\n", False),
        ("feat: Add a tool\n", False),
    ],
)
def test_only_a_commit_whose_message_holds_the_move_line_on_a_line_of_its_own_is_checked(message, checked):
    assert tool_surface.marked(message) is checked


def test_a_move_commit_whose_surface_differs_from_its_parents_fails_the_check(monkeypatch):
    move = "a" * 40
    monkeypatch.setattr(tool_surface, "moves", lambda base, head: [move])
    said: list[str] = []
    assert tool_surface.check("b", "h", sum_of=lambda ref: "1" if ref.endswith("^") else "2", say=said.append) == 1
    assert any("changes what the voice is offered" in line for line in said)
    assert tool_surface.check("b", "h", sum_of=lambda ref: "1", say=said.append) == 0
    assert f"{move[:12]}: parent 1, commit 1" in said


def test_with_no_move_commit_the_check_passes_and_says_so(monkeypatch):
    monkeypatch.setattr(tool_surface, "moves", lambda base, head: [])
    said: list[str] = []
    assert tool_surface.check("b", "h", say=said.append) == 0
    assert "nothing to compare" in said[0]


def test_the_sum_of_a_commit_is_built_from_that_commits_own_code():
    assert re.fullmatch(r"[0-9a-f]{64}", tool_surface.sum_at("HEAD"))


def test_a_sum_is_taken_only_from_the_code_it_names(tmp_path):
    script = [sys.executable, str(ROOT / "scripts" / "tool_surface.py"), "dump", "--src", str(tmp_path)]
    ran = subprocess.run(script, capture_output=True, text=True)
    assert ran.returncode != 0 and "not from" in ran.stderr
