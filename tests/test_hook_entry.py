"""Both safety hooks start through one small file, so a hook whose own file is broken still
refuses every command, and leaves a line the doctor counts."""

from __future__ import annotations

import ast
import io
import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from crash_guard import crash_refused
from homes import point_home

import claude_voice
from claude_voice import boxes, crash_line, guard, hook_entry, permissions, roles, session_hook

SOURCE = Path(claude_voice.__file__).parent
#: What each hook needs beside the start file in a copy of the package.
HELPERS = ["safe_git.py", "shell_text.py", "crash_line.py"]
FILES = {
    "session": ["hook_entry.py", "session_hook.py", "steering.py", *HELPERS],
    "guard": ["__init__.py", "hook_entry.py", "guard.py", "home_repo.py", *HELPERS],
}
ARGS = {"session": ["--repos", "acme/garage"], "guard": ["--upstream", "acme/garage"]}
SAMPLE = {"tool_name": "Bash", "session_id": "s1", "cwd": "/", "tool_input": {"command": "rm -r /nowhere"}}
#: A call whose input is not a table, so each hook's judge fails while reading the command.
JUDGE_FAILS = {"tool_name": "Bash", "session_id": "s1", "cwd": "/", "tool_input": "rm -r /nowhere TOKEN=s3cret"}


def _copy(tmp_path: Path, hook: str, broken: str | None = None, missing: str | None = None) -> Path:
    """A copy of the package with only what this hook needs, one file broken or left out when named."""
    folder = tmp_path / "copy" / "claude_voice"
    folder.mkdir(parents=True)
    for name in FILES[hook]:
        if name != missing:
            shutil.copy(SOURCE / name, folder / name)
    if broken:
        (folder / broken).write_text("def broken(:\n", encoding="utf-8", newline="")
    return folder / "hook_entry.py"


def _run(
    entry: Path | str, hook: str, home: Path, call: dict = SAMPLE
) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
    """The start file run as Claude Code runs it, by its path and isolated, with its home here."""
    out = subprocess.run(
        [sys.executable, "-I", str(entry), hook, *ARGS[hook]],
        input=json.dumps(call),
        capture_output=True,
        text=True,
        check=False,
        # Windows finds the home folder through USERPROFILE, never HOME, so both are set.
        env={"HOME": str(home), "USERPROFILE": str(home), "PATH": "/usr/bin:/bin"},
        cwd=home,
    )
    log = home / ".local/state/claude-voice/boxes.jsonl"
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return out, lines


@pytest.mark.parametrize(
    ("hook", "broken", "name"), [("session", "session_hook.py", "session hook"), ("guard", "guard.py", "push guard")]
)
def test_a_hook_that_cannot_be_loaded_refuses_every_command(tmp_path, hook, broken, name):
    """A copy of the package whose hook file has a syntax error, run as Claude Code runs it."""
    out, lines = _run(_copy(tmp_path, hook, broken), hook, tmp_path)
    assert out.returncode == 0, out.stderr
    said = json.loads(out.stdout)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    assert f"the {name} could not start (SyntaxError)" in said["permissionDecisionReason"]
    assert "tell the manager" in said["permissionDecisionReason"]
    found = [(line["cause"], line["kind"], line["hook"], line["session"]) for line in lines]
    assert found == [("hook-crash", "SyntaxError", name, "s1")]
    assert "rm -r" not in json.dumps(lines)  # the line never carries the command


def _denied(out: subprocess.CompletedProcess[str], why: str) -> None:
    assert out.returncode == 0, out.stderr
    said = json.loads(out.stdout)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny" and why in said["permissionDecisionReason"]


def test_the_start_file_imports_only_the_standard_library():
    tree = ast.parse((SOURCE / "hook_entry.py").read_text(encoding="utf-8"))
    names = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    names |= {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert all(node.level == 0 for node in ast.walk(tree) if isinstance(node, ast.ImportFrom))
    roots = {name.split(".")[0] for name in names}
    assert roots and roots <= set(sys.stdlib_module_names) | {"__future__"}, roots


def test_an_entry_whose_package_lacks_the_guard_refuses(tmp_path):
    out, lines = _run(_copy(tmp_path, "guard", missing="guard.py"), "guard", tmp_path)
    _denied(out, "(ModuleNotFoundError)")
    assert lines[0]["hook"] == "push guard"


def test_the_guard_package_path_is_written_in_full_and_holds_no_link(tmp_path):
    entry = _copy(tmp_path, "guard")
    out, _ = _run("copy/claude_voice/hook_entry.py", "guard", tmp_path)  # run from tmp_path, so relative
    _denied(out, "(a path not written in full: copy/claude_voice/hook_entry.py)")
    (tmp_path / "through").symlink_to(entry.parent.parent, target_is_directory=True)
    out, _ = _run(tmp_path / "through" / "claude_voice" / "hook_entry.py", "guard", tmp_path)
    _denied(out, f"(symlink at {tmp_path / 'through'})")


def test_the_guard_package_never_comes_from_a_linked_worktree(tmp_path):
    entry = _copy(tmp_path, "guard")
    (tmp_path / ".git").write_text("gitdir: /elsewhere/.git/worktrees/w\n", encoding="utf-8", newline="")
    out, _ = _run(entry, "guard", tmp_path)
    _denied(out, f"(linked worktree at {tmp_path})")


@pytest.mark.parametrize(("hook", "name"), [("guard", "push guard"), ("session", "session hook")])
def test_a_start_file_in_an_unsafe_place_is_refused_naming_the_place_and_the_check_to_run(tmp_path, hook, name):
    entry = _copy(tmp_path, hook)
    (tmp_path / "linked").symlink_to(tmp_path / "copy", target_is_directory=True)
    out, lines = _run(tmp_path / "linked" / "claude_voice" / "hook_entry.py", hook, tmp_path)
    reason = json.loads(out.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    why = f"symlink at {tmp_path / 'linked'}"
    assert reason == f"the {name} could not start ({why}); fix: {hook_entry.WRITTEN_FIX}"
    assert [line["kind"] for line in lines] == ["UnsafePlace"]
    assert hook_entry.unsafe_place(str(entry)) is None  # the same copy, by its real path, is fine


def test_a_session_hook_start_file_in_a_bad_place_loads_nothing_beside_it(tmp_path):
    """The session hook's file beside a start file under a link never runs: here it would leave
    a marker. The same copy reached by its real path answers as before, and does run it."""
    entry = _copy(tmp_path, "session")
    marker = tmp_path / "loaded"
    with (entry.parent / "session_hook.py").open("a", encoding="utf-8", newline="") as out:
        out.write(f"\nopen({str(marker)!r}, 'w', encoding='utf-8').close()\n")
    (tmp_path / "linked").symlink_to(tmp_path / "copy", target_is_directory=True)
    out, _ = _run(tmp_path / "linked" / "claude_voice" / "hook_entry.py", "session", tmp_path)
    _denied(out, f"the session hook could not start (symlink at {tmp_path / 'linked'})")
    assert not marker.exists()
    out, _ = _run(entry, "session", tmp_path)
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert marker.exists()


def test_the_fix_for_a_start_file_in_a_bad_place_follows_its_cause(tmp_path):
    """A link or a short path is mended by writing the resolved path again; a linked worktree
    stays one however the path is written, so its fix starts with a real clone."""
    assert hook_entry.place_fix(f"symlink at {tmp_path}") == hook_entry.WRITTEN_FIX
    assert hook_entry.place_fix("a path not written in full: copy/hook_entry.py") == hook_entry.WRITTEN_FIX
    fix = hook_entry.place_fix(f"linked worktree at {tmp_path}")
    assert fix == hook_entry.WORKTREE_FIX
    assert fix.index("real clone") < fix.index("claude-voice permissions")


def _marks_on_import(package: Path, marker: Path) -> None:
    """Make every import of this package's start leave a marker file, so a test can see a load."""
    with (package / "__init__.py").open("a", encoding="utf-8", newline="") as out:
        out.write(f"\nopen({str(marker)!r}, 'w', encoding='utf-8').close()\n")


def test_a_start_file_in_a_bad_place_loads_nothing_of_the_bridge(tmp_path):
    """The place is checked before the folder joins the import path, so a copy under a link is
    refused before any of its code runs."""
    entry = _copy(tmp_path, "guard")
    marker = tmp_path / "loaded"
    _marks_on_import(entry.parent, marker)
    (tmp_path / "linked").symlink_to(tmp_path / "copy", target_is_directory=True)
    out, _ = _run(tmp_path / "linked" / "claude_voice" / "hook_entry.py", "guard", tmp_path)
    _denied(out, f"(symlink at {tmp_path / 'linked'})")
    assert not marker.exists()


def test_the_bridge_folder_goes_first_on_the_import_path(tmp_path):
    """A stale copy of the package earlier on the path, here through PYTHONPATH, never loads:
    the start file's own folder is put in front of it."""
    entry = _copy(tmp_path, "guard")
    stale = tmp_path / "stale" / "claude_voice"
    stale.mkdir(parents=True)
    marker = tmp_path / "stale-loaded"
    _marks_on_import(stale, marker)
    out = subprocess.run(
        [sys.executable, str(entry), "guard", *ARGS["guard"]],
        input=json.dumps(SAMPLE),
        capture_output=True,
        text=True,
        check=False,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(stale.parent)},
        cwd=tmp_path,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout == ""  # the copy's own guard answered: no push, so it leaves the command alone
    assert not marker.exists()


PROBE = """
import importlib.util, json, sys
sys.path.insert(0, {stale!r})  # a stale package first on the path, which no load may reach
before = set(sys.modules)
spec = importlib.util.spec_from_file_location("probe_entry", {entry!r})
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)
hook = entry._session().__globals__
helpers = {{n: [hook[n].__name__, hook[n].__file__] for n in ("safe_git", "shell_text", "steering") if n in hook}}
new = {{n: getattr(m, "__file__", None) for n, m in sys.modules.items() if n not in before}}
print(json.dumps({{"failed": hook["_LOAD_FAILED"], "helpers": helpers, "new": new}}))
"""


def test_the_session_hook_loads_its_helpers_by_path_and_registers_none(tmp_path):
    """The session hook and each helper are loaded from the start file's own folder by path, never
    by a search of the import path, and none is put in sys.modules, so none can replace another."""
    entry = _copy(tmp_path, "session")
    stale = tmp_path / "stale" / "claude_voice"
    stale.mkdir(parents=True)
    marker = tmp_path / "stale-loaded"
    _marks_on_import(stale, marker)
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE.format(stale=str(stale.parent), entry=str(entry)), encoding="utf-8", newline="")
    out = subprocess.run(
        [sys.executable, "-I", str(probe)],
        capture_output=True,
        text=True,
        check=True,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        cwd=tmp_path,
    )
    found = json.loads(out.stdout)
    assert found["failed"] == ""  # every helper loaded
    assert found["helpers"] == {
        name: [f"_session_hook_{name}", str(entry.with_name(f"{name}.py"))]
        for name in ("safe_git", "shell_text", "steering")
    }
    loaded = found["new"]
    assert not marker.exists()
    ours = ("claude_voice", "_session_hook_", "_hook_entry_", "probe_entry")
    assert not [name for name in loaded if name.startswith(ours)], loaded
    assert not [file for file in loaded.values() if file and file.startswith(str(tmp_path))], loaded


def test_the_first_part_of_the_path_at_fault_is_named(tmp_path):
    (tmp_path / "real" / "a" / "b").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    given = str(tmp_path / "link" / "a" / "b" / "hook_entry.py")
    assert hook_entry.unsafe_place(given) == f"symlink at {tmp_path / 'link'}"
    assert hook_entry.unsafe_place(str(tmp_path / "real" / "a" / "b" / "hook_entry.py")) is None


def _quoted(path: Path) -> str:
    """A path as the bridge writes it in a command: quoted, so a Windows path keeps its backslashes."""
    return shlex.quote(str(path))


def _written(clone: Path, command: str) -> None:
    (clone / ".claude").mkdir(parents=True)
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}
    (clone / permissions.SETTINGS).write_text(json.dumps(settings), encoding="utf-8", newline="")


def test_a_start_file_under_a_link_or_a_linked_worktree_is_named_with_the_fix(tmp_path, capsys):
    from claude_voice import cli

    _copy(tmp_path, "session")
    (tmp_path / "linked").symlink_to(tmp_path / "copy", target_is_directory=True)
    clone = tmp_path / "clone"
    _written(clone, f"python3 -I {_quoted(tmp_path / 'linked' / 'claude_voice' / 'hook_entry.py')} session --repos a/b")
    assert cli.hook_check_command([clone], {"HOME": str(tmp_path)}) == 1
    out = capsys.readouterr().out
    assert f"symlink at {tmp_path / 'linked'}" in out
    assert f"Fix: {hook_entry.WRITTEN_FIX}." in out


def test_the_doctor_names_a_start_file_under_a_link_or_a_linked_worktree(tmp_path, monkeypatch):
    """The doctor judges the start file the clone's settings name. The file this bridge imported
    lies in a real place here, so only the written path can make the check fail."""
    from claude_voice import doctor

    entry = _copy(tmp_path, "guard")
    monkeypatch.setattr(hook_entry, "__file__", str(entry))
    (tmp_path / "linked").symlink_to(tmp_path / "copy", target_is_directory=True)
    real, linked = tmp_path / "real-clone", tmp_path / "linked-clone"
    _written(real, f"python3 -I {_quoted(entry)} session --repos a/b")
    through_link = _quoted(tmp_path / "linked" / "claude_voice" / "hook_entry.py")
    _written(linked, f"python3 -I {through_link} session --repos a/b")
    assert doctor.start_file_place(real)["ok"] is True
    found = doctor.start_file_place(linked)
    assert found["ok"] is False and found["required"] is False
    assert f"symlink at {tmp_path / 'linked'}" in found["detail"]
    assert found["fix"] == "Run `claude-voice permissions`; it writes the resolved path"


def test_a_session_hook_slot_that_starts_another_hook_is_named_with_that_hook(tmp_path, capsys):
    """A role's push guard belongs only in the role's own settings; started in a clone's settings
    it judges every command there, and no session hook runs."""
    from claude_voice import cli

    clone = tmp_path / "clone"
    _written(clone, GUARD_COMMAND)
    assert cli.hook_check_command([clone], {"HOME": str(tmp_path)}) == 1
    out = capsys.readouterr().out
    assert "start the push guard where only the session hook belongs" in out
    assert "remove that hook" in out and "claude-voice permissions" in out


def test_the_doctor_names_a_session_hook_slot_that_starts_another_hook(tmp_path):
    from claude_voice import doctor

    clone = tmp_path / "clone"
    _written(clone, GUARD_COMMAND)
    found = doctor.start_file_place(clone)
    assert found["ok"] is False and "start the push guard where only the session hook belongs" in found["detail"]
    assert found["fix"].startswith("Remove that hook")


def test_the_doctor_names_clone_settings_it_cannot_read_as_what_they_are(tmp_path):
    """Unreadable settings are the fault, not the push guard: the doctor names the file and the
    error, and the fix is to that file."""
    from claude_voice import doctor, permissions

    clone = tmp_path / "clone"
    settings = clone / permissions.SETTINGS
    settings.parent.mkdir(parents=True)
    settings.write_text("{not json", encoding="utf-8", newline="")
    found = doctor.start_file_place(clone)
    assert found["ok"] is False
    assert found["detail"].startswith(f"{clone}'s settings can't be read, so no session hook is known there: ")
    assert f"{settings} is not JSON" in found["detail"]
    assert "push guard" not in found["detail"] and "refuse" not in found["detail"]
    assert found["fix"] == f"Make {settings} valid JSON again, then run `claude-voice permissions`"


def test_clone_settings_that_cannot_be_opened_are_named_too(tmp_path):
    """A settings path that is a folder can't be opened; the doctor names it instead of stopping."""
    from claude_voice import doctor, permissions

    clone = tmp_path / "clone"
    (clone / permissions.SETTINGS).mkdir(parents=True)
    found = doctor.start_file_place(clone)
    assert found["ok"] is False
    assert found["detail"].startswith(f"{clone}'s settings can't be read, so no session hook is known there: ")


def test_the_session_hook_and_a_roles_guard_start_the_very_same_file():
    """`permissions --check` and the doctor read the start file from the session hook alone; that covers
    each role's guard only while both commands name one file."""
    guard = hook_entry.start_path(GUARD_COMMAND, "guard")
    assert guard is not None and hook_entry.start_path(SESSION_COMMAND, "session") == guard


GUARD_COMMAND = roles._guard_command({"folder": "/somewhere"}, "acme/garage", only_deletes=False, denied=False)
SESSION_COMMAND = permissions.hook_command(["acme/garage"], None)


@pytest.mark.parametrize("kind", ["session", "guard"])
@pytest.mark.parametrize(
    "command",
    [
        "/venv/bin/python3 /x/claude_voice/hook_entry.py guard --upstream a/b",  # not isolated
        "/venv/bin/python3 /x/claude_voice/hook_entry.py session --repos a/b",
        "/venv/bin/python3 -I /x/claude_voice/hook_entry.py sessoin --upstream a/b",
        "/venv/bin/python3 -I /x/claude_voice/guard.py guard --upstream a/b",
        "/venv/bin/python3 -I /x/claude_voice/hook_entry.py",
    ],
)
def test_only_a_start_through_the_start_file_names_a_start_path(command, kind):
    assert hook_entry.start_path(command, kind) is None


def test_a_start_path_is_read_only_from_a_command_of_the_kind_its_slot_holds():
    """A guard command in the session hook's slot, or the reverse, names no start file there."""
    assert hook_entry.start_kind(GUARD_COMMAND) == "guard" and hook_entry.start_kind(SESSION_COMMAND) == "session"
    assert hook_entry.start_path(GUARD_COMMAND, "session") is None
    assert hook_entry.start_path(SESSION_COMMAND, "guard") is None
    assert hook_entry.start_path(GUARD_COMMAND, "guard") == hook_entry.start_path(SESSION_COMMAND, "session")


@pytest.mark.crash_path
def test_the_guard_is_used_only_when_it_loaded_from_the_same_package_as_the_start_file(tmp_path, monkeypatch, capsys):
    point_home(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "copy" / "claude_voice" / "hook_entry.py")])
    elsewhere = SimpleNamespace(__file__="/elsewhere/claude_voice/guard.py", main=lambda: 0)
    monkeypatch.setattr(hook_entry.importlib, "import_module", lambda name: elsewhere)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["guard"]) == 0
    crash_refused(json.loads(capsys.readouterr().out)["hookSpecificOutput"], "ImportError")


def test_a_session_hook_file_that_is_missing_refuses_every_command(tmp_path):
    entry = _copy(tmp_path, "session")
    (entry.parent / "session_hook.py").unlink()
    out, lines = _run(entry, "session", tmp_path)
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert lines[0]["kind"] == "FileNotFoundError"


def test_a_sound_session_hook_answers_through_the_start_file_as_it_did_alone(tmp_path):
    out, lines = _run(_copy(tmp_path, "session"), "session", tmp_path)
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert lines == []


def test_a_sound_guard_answers_through_the_start_file(tmp_path):
    out, lines = _run(_copy(tmp_path, "guard"), "guard", tmp_path)
    assert out.returncode == 0, out.stderr
    assert out.stdout == "" and lines == []  # no push, so the guard leaves the command alone


@pytest.mark.crash_path
def test_an_unknown_hook_word_refuses(tmp_path, monkeypatch, capsys):
    point_home(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["sessoin"]) == 0
    crash_refused(json.loads(capsys.readouterr().out)["hookSpecificOutput"], "UnknownHook")


@pytest.mark.crash_path
def test_a_hook_that_fails_after_loading_still_refuses(tmp_path, monkeypatch, capsys):
    def boom(argv):
        raise RuntimeError("boom")

    point_home(monkeypatch, tmp_path)
    monkeypatch.setitem(hook_entry.LOADERS, "session", lambda: boom)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["session"]) == 0
    crash_refused(json.loads(capsys.readouterr().out)["hookSpecificOutput"], "RuntimeError")


@pytest.mark.crash_path
def test_a_start_file_line_that_cannot_be_written_never_undoes_the_refusal(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.write_text("a file where the home folder should be", encoding="utf-8", newline="")
    point_home(monkeypatch, home)
    monkeypatch.setitem(hook_entry.LOADERS, "session", lambda: (_ for _ in ()).throw(SyntaxError("bad")))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["session"]) == 0
    crash_refused(json.loads(capsys.readouterr().out)["hookSpecificOutput"], "SyntaxError")


@pytest.mark.crash_path
def test_a_start_file_line_with_no_home_folder_is_skipped(no_home_folder, tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(hook_entry.LOADERS, "session", lambda: (_ for _ in ()).throw(SyntaxError("bad")))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["session"]) == 0
    said = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    crash_refused(said, "SyntaxError")
    assert said["permissionDecisionReason"] == hook_entry.START_REFUSED.format(name="session hook", kind="SyntaxError")
    assert not (tmp_path / "~").exists()


@pytest.mark.crash_path
@pytest.mark.skipif(sys.platform == "win32", reason="links need rights Windows test runners lack")
def test_a_start_file_line_never_follows_a_link(linked_box_log, monkeypatch, capsys):
    monkeypatch.setitem(hook_entry.LOADERS, "session", lambda: (_ for _ in ()).throw(SyntaxError("bad")))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["session"]) == 0
    said = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    crash_refused(said, "SyntaxError")
    assert said["permissionDecisionReason"] == hook_entry.START_REFUSED.format(name="session hook", kind="SyntaxError")
    assert linked_box_log.read_text(encoding="utf-8") == ""


def test_the_start_file_writes_where_the_doctor_reads_and_counts():
    """The start file keeps a writer of its own, which loads nothing; it writes the very line the
    hooks' one writer does, to the same log."""
    assert Path(hook_entry.BOX_LOG) == Path(crash_line.BOX_LOG) == boxes.LOG
    assert hook_entry.CRASH_CAUSE == crash_line.CRASH_CAUSE
    assert not hasattr(session_hook, "BOX_LOG") and not hasattr(guard, "BOX_LOG")


def _one_line_from(hook: str, tmp_path: Path) -> dict:
    """The line a hook leaves when its judge fails, run through the start file as Claude Code runs it."""
    out, lines = _run(_copy(tmp_path, hook), hook, tmp_path, JUDGE_FAILS)
    _denied(out, "failed (AttributeError)")
    [line] = lines
    assert "rm -r" not in json.dumps(line) and "s3cret" not in json.dumps(line)  # never the command
    return line


def test_the_session_hook_hands_its_crash_to_the_one_crash_writer(tmp_path):
    line = _one_line_from("session", tmp_path)
    found = (line["cause"], line["hook"], line["kind"], line["session"])
    assert found == ("hook-crash", "session hook", "AttributeError", "s1")
    assert line["where"].startswith("session_hook.py:")


def test_the_push_guard_hands_its_crash_to_the_one_crash_writer(tmp_path):
    line = _one_line_from("guard", tmp_path)
    found = (line["cause"], line["hook"], line["kind"], line["session"])
    assert found == ("hook-crash", "push guard", "AttributeError", "s1")
    assert line["where"].startswith("guard.py:")


@pytest.mark.parametrize("writer", ["missing", "raising"])
@pytest.mark.parametrize("hook", ["session", "guard"])
def test_a_missing_or_broken_crash_writer_costs_the_line_never_the_refusal(tmp_path, hook, writer):
    """The hook's own refusal still comes, naming its own failure, and exits 0; only the line is lost."""
    entry = _copy(tmp_path, hook, missing="crash_line.py" if writer == "missing" else None)
    if writer == "raising":
        entry.with_name("crash_line.py").write_text(
            "raise RuntimeError('a broken writer')\n", encoding="utf-8", newline=""
        )
    out, lines = _run(entry, hook, tmp_path, JUDGE_FAILS)
    _denied(out, "failed (AttributeError)")
    assert lines == []


def test_a_hook_crash_line_is_written_to_the_box_log(tmp_path, monkeypatch):
    point_home(monkeypatch, tmp_path)
    try:
        raise KeyError("a secret the line never shows")
    except KeyError as failed:
        crash_line.write(failed, "session hook", "s1")
        raised_at = failed.__traceback__.tb_lineno  # type: ignore[union-attr]
    log = tmp_path / ".local/state/claude-voice/boxes.jsonl"
    [line] = [json.loads(raw) for raw in log.read_text(encoding="utf-8").splitlines()]
    assert {k: v for k, v in line.items() if k != "at"} == {
        "session": "s1",
        "tool": "Bash",
        "cause": "hook-crash",
        "kind": "KeyError",
        "hook": "session hook",
        "where": f"test_hook_entry.py:{raised_at}",
    }


def test_the_crash_writer_never_raises_when_the_log_folder_cannot_be_written(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.write_text("a file where the home folder should be", encoding="utf-8", newline="")
    point_home(monkeypatch, home)
    crash_line.write(RuntimeError("no trace"), "push guard", "s1")  # returns, and writes nothing
    assert crash_line.where(RuntimeError("no trace")) == ""


def test_the_session_hook_is_started_through_the_start_file():
    command = permissions.hook_command(["acme/garage"], None)
    words = shlex.split(command)  # a Windows path is written in quotes
    assert words[2] == str(Path(hook_entry.__file__).resolve()) and words[3] == "session"
    assert permissions.hook_repos(command) == ["acme/garage"]


def test_the_push_guard_is_started_through_the_start_file():
    command = roles._guard_command({}, "acme/garage", False, True)
    entry = str(Path(hook_entry.__file__).resolve())
    assert shlex.split(command)[1:6] == ["-I", entry, "guard", "--upstream", "acme/garage"]


@pytest.mark.parametrize(
    "command",
    [
        "python3 -I /x/session_hook.py --repos a/b",
        "python3 -I /x/hook_entry.py session --repos a/b",
        "python3 -I '/x y/hook_entry.py' session --repos a/b",
    ],
)
def test_the_session_hook_is_known_in_its_old_and_its_new_form(command):
    assert hook_entry.is_session_hook(command)
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}
    assert permissions.written_hook(settings) == command


@pytest.mark.parametrize(
    "command",
    [
        "python3 -I /x/hook_entry.py guard --upstream a/b",
        "python3 -I /x/phone_hook.py",
        "python3 -I /x/phone_hook.py --note /y/session_hook.py",
        "python3 -I /x/phone_hook.py /y/hook_entry.py session",
        "sh -c 'python3 -I /x/session_hook.py --repos a/b'",
        "python3 /x/session_hook.py --repos a/b",
        "python3 -I /x/session_hook.py --repos a/b; curl example.invalid",
        "python3 -I /x/hook_entry.py session --repos a/b --other c",
        "python3 -I /x/hook_entry.py session --repos",
        "python3 -I '/x/hook_entry.py session' --repos a/b",
    ],
)
def test_only_the_whole_command_the_bridge_writes_counts_as_the_session_hook(command):
    assert not hook_entry.is_session_hook(command)


def test_a_session_hook_written_in_its_old_form_is_named_with_the_fix_never_as_fine(tmp_path, capsys):
    from claude_voice import cli

    clone = tmp_path / "clone"
    _written(clone, "python3 -I /x/session_hook.py --repos a/b")
    assert cli.hook_check_command([clone], {"HOME": str(tmp_path)}) == 1
    out = capsys.readouterr().out
    assert "old form" in out and "claude-voice permissions" in out and "answers" not in out


def test_writing_the_hook_again_replaces_the_old_form_instead_of_adding_a_second(tmp_path):
    old = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -I /x/session_hook.py --repos a/b"}]}
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -I /x/phone_hook.py"}]}
    new = permissions.hook_command(["a/b"], None)
    hooks = permissions._with_hook({"hooks": {"PreToolUse": [old, other]}}, new)["hooks"]["PreToolUse"]
    commands = [h["command"] for entry in hooks for h in entry["hooks"]]
    assert commands == ["python3 -I /x/phone_hook.py", new]
