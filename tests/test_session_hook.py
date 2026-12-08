"""The session hook: what a session may do without asking the owner, and nothing more.

It lets a recursive remove through only inside the session's own scratchpad, and an
issue only in a repository of the session's own programme. Everything else it asks
about, or leaves to Claude Code's own rules."""

from __future__ import annotations

import ast
import functools
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from crash_guard import crash_refused
from homes import point_home

from claude_voice import session_hook

SID = "0f3c2a1b-1111-2222-3333-444455556666"
OTHER = "9e8d7c6b-1111-2222-3333-444455556666"
OWN = ("acme/bridge", "acme/garage")

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="Claude Code's scratchpad is a POSIX path")


@pytest.fixture
def tmp_root(tmp_path: Path) -> Path:
    root = tmp_path / "claude-1000"
    for sid in (SID, OTHER):
        (root / "-home-x-repo" / sid / "scratchpad" / "build" / "deep").mkdir(parents=True)
    return root


@pytest.fixture
def terms(tmp_path: Path) -> Path:
    file = tmp_path / "terms"
    file.write_text("zorblax\nquimbly\n", encoding="utf-8", newline="")
    return file


def pad(root: Path, sid: str = SID) -> Path:
    return root / "-home-x-repo" / sid / "scratchpad"


def decide(command: str, root: Path, terms: Path | None = None, cwd: Path | None = None) -> str | None:
    hook_input = {
        "tool_name": "Bash",
        "session_id": SID,
        "cwd": str(cwd or root),
        "tool_input": {"command": command},
    }
    return session_hook.decision(hook_input, tmp_root=root, repos=OWN, terms=terms)


# -- OpenCode, which acts with the owner's stored login ----------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "timeout 5 opencode api session.list",
        "env A=1 opencode api session.list",
        "A=1 opencode api session.list",
        "nice -n 5 /usr/local/bin/opencode api session.list",
        "stdbuf -o0 ~/.opencode/bin/opencode2 run x",
        "~/.opencode/bin/opencode api session.list",
        "$HOME/.opencode/bin/opencode2 run x",
        "setsid /home/x/.opencode/bin/opencode api session.list",
        "'opencode' api session.list",
        "cd /tmp && opencode --log-level debug api session.create",
        "echo '{}' | opencode api session.create",
        "x=$(opencode api session.list)",
        "bash -c 'opencode api session.list'",
        'sh -c "timeout 9 npx -y opencode-ai@latest api session.list"',
        "bunx opencode-ai api session.list",
        "pnpm dlx opencode-ai api session.list",
        "/home/x/proj/node_modules/.bin/opencode api session.list",
        "xargs -n1 opencode run < tasks.txt",
        "timeout -s KILL 5 opencode run x",
        "flock /tmp/lock opencode run x",
        "npm exec -- opencode-ai run x",
        "sudo -u x env A=1 timeout 9 opencode run x",
    ],
)
def test_a_command_whose_program_is_opencode_is_refused_however_it_is_reached(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git grep -n -e opencode",
        "grep -r opencode src",
        "uv run pytest tests/test_opencode.py",
        "cat src/claude_voice/harness/opencode.py",
        "ls ~/.config",
    ],
)
def test_a_command_that_only_names_opencode_is_left_to_the_rules(tmp_root, command):
    assert decide(command, tmp_root) is None


@pytest.mark.parametrize(
    "command",
    [
        "timeout 60 uv run pytest -k opencode",
        "xargs grep opencode",
        "git ls-files | xargs grep -l opencode",
        "nice -n 5 grep -n opencode src",
    ],
)
def test_after_a_launcher_only_the_program_it_runs_is_judged(tmp_root, command):
    assert decide(command, tmp_root) is None


@pytest.mark.parametrize(
    "command",
    [
        "timeout --signal KILL 5 opencode run x",
        "sudo --user root opencode run x",
        "env --chdir /tmp opencode run x",
        "sudo -E opencode run x",
        "sudo -k opencode run x",
        "time -p opencode run x",
        "xargs -o opencode run x",
        "unbuffer -p opencode run x",
        "taskset -c 0-3 opencode run x",
        "sudo --chroot /srv opencode run x",
    ],
)
def test_an_option_a_launcher_may_give_a_value_or_not_is_judged_both_ways(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        'env -S "opencode run x"',
        'env --split-string="opencode run x"',
        "env --split-string='opencode run x'",
        'flock /tmp/l -c "opencode run x"',
        'flock /tmp/l --command="opencode run x"',
        'npx -c "opencode run x"',
        'npx --call="timeout 5 opencode run x"',
    ],
)
def test_the_command_line_a_launcher_takes_as_a_value_is_judged_as_a_command(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        'env -S"opencode run x"',
        "env -Sopencode",
        "flock /tmp/l -c'opencode run x'",
        'npx -c"timeout 5 opencode run x"',
    ],
)
def test_a_command_line_written_onto_a_short_option_is_judged_as_a_command(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


def _nested(wrap: str, times: int, command: str) -> str:
    for _ in range(times):
        command = f"{wrap} {shlex.quote(command)}"
    return command


@pytest.mark.parametrize("wrap", ["env -S", "bash -c", "flock /tmp/l -c"])
def test_a_command_nested_past_the_depth_the_check_reads_is_refused(tmp_root, wrap):
    assert decide(_nested(wrap, 3, "opencode run x"), tmp_root) == "deny"
    assert decide(_nested(wrap, 6, "opencode run x"), tmp_root) == "deny"
    assert decide(_nested(wrap, 6, "ls"), tmp_root) == "deny"
    assert decide(_nested(wrap, 2, "ls"), tmp_root) != "deny"


def _reason(command: str, tmp_root) -> str:
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": command}}
    said = session_hook.answer(hook_input, tmp_root=tmp_root, repos=OWN, terms=None)
    return said["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize("wrap", ["env -S", "bash -c"])
def test_a_command_too_deep_to_read_is_refused_with_its_own_reason(tmp_root, wrap):
    assert "flatten" in _reason(_nested(wrap, 6, "ls"), tmp_root)
    assert "OpenCode" not in _reason(_nested(wrap, 6, "ls"), tmp_root)
    assert "OpenCode" in _reason(_nested(wrap, 6, "opencode run x"), tmp_root)


def test_a_command_too_deep_to_reread_counts_as_nested(tmp_root):
    assert "flatten" in _reason("eval " * 1000 + "ls", tmp_root)


def _broken(command: str) -> str:
    raise RecursionError(command[:10])


@pytest.mark.parametrize("broken", [False, True])
def test_choosing_the_reason_never_undoes_a_refusal(tmp_root, tmp_path, monkeypatch, broken):
    """Checked by the reason and the box log too: the hook's crash net would refuse here as well."""
    point_home(monkeypatch, tmp_path)
    if broken:
        monkeypatch.setattr(session_hook, "_deny_reason", _broken)
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": ""}}
    hook_input["tool_input"]["command"] = "eval " * 2000 + "opencode run x"
    said = session_hook.answer(hook_input, tmp_root=tmp_root, repos=OWN, terms=None)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    # The plain reason, never the one the hook gives when it fails: the reason was chosen.
    chosen = session_hook.REASONS[session_hook.DENY] if broken else session_hook.NESTED_REFUSED
    assert said["permissionDecisionReason"] == chosen
    assert not (tmp_path / ".local" / "state" / "claude-voice" / "boxes.jsonl").exists()


def test_the_refusal_says_opencode_acts_as_the_owner(tmp_root):
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": "opencode api x"}}
    said = session_hook.answer(hook_input, tmp_root=tmp_root, repos=OWN, terms=None)
    assert "OpenCode" in said["hookSpecificOutput"]["permissionDecisionReason"]


# -- recursive removes -------------------------------------------------------------------


@posix_only
def test_a_recursive_remove_is_let_through_only_inside_the_sessions_own_scratchpad(tmp_root):
    assert decide(f"rm -rf {pad(tmp_root)}/build", tmp_root) == "allow"
    assert decide(f"rm -r -f -- {pad(tmp_root)}/build/deep", tmp_root) == "allow"
    assert decide("rm -r build", tmp_root, cwd=pad(tmp_root)) == "allow"
    assert decide(f"rm -r {pad(tmp_root, OTHER)}/build", tmp_root) == "ask"
    assert decide(f"rm -r {pad(tmp_root)}", tmp_root) == "ask"  # the scratchpad itself
    assert decide("rm -r /home/x/repo/build", tmp_root) == "ask"
    assert decide(f"rm -rf {pad(tmp_root)}/*", tmp_root) == "ask"  # what a glob names is unknown
    assert decide(f"rm -rf {pad(tmp_root)}/build; ls", tmp_root) == "ask"  # nor what follows


@posix_only
def test_a_way_out_of_the_scratchpad_is_asked_about(tmp_root, tmp_path):
    assert decide(f"rm -r {pad(tmp_root)}/build/../../../{OTHER}/scratchpad/build", tmp_root) == "ask"
    outside = tmp_path / "precious"
    outside.mkdir()
    (pad(tmp_root) / "link").symlink_to(outside)
    assert decide(f"rm -r {pad(tmp_root)}/link", tmp_root) == "ask"
    assert decide(f"rm -r {pad(tmp_root)}/link/inner", tmp_root) == "ask"


@posix_only
@pytest.mark.parametrize(
    "tail",
    [
        "/build && rm -r /home/x",
        "/build; ls",
        "/build | cat",
        "/* ",
        "/b?ild",
        "/{build,deep}",
        "/$(echo build)",
        "/build > /dev/null",
    ],
)
def test_a_chained_or_globbed_remove_is_asked_about(tmp_root, tail):
    assert decide(f"rm -rf {pad(tmp_root)}{tail}", tmp_root) == "ask"


@posix_only
def test_any_other_recursive_remove_is_asked_about(tmp_root):
    assert decide("cd /home/x && rm -rf repo", tmp_root) == "ask"
    assert decide("find . | xargs rm -r", tmp_root) == "ask"
    assert decide("rm --recursive /home/x/repo", tmp_root) == "ask"
    assert decide('rm -r "unclosed', tmp_root) == "ask"
    assert decide(f"rm -ri {pad(tmp_root)}/build", tmp_root) == "ask"  # an option it does not know


def test_other_commands_are_left_to_claude_codes_own_rules(tmp_root):
    for command in ("ls -la", "git status", "docker run --rm alpine true", "uv run pytest -q"):
        assert decide(command, tmp_root) is None, command


@posix_only
@pytest.mark.parametrize(
    "command",
    [
        '"rm" -r /home/x/src',
        "\\rm -r /home/x/src",
        "r''m -r /home/x/src",
        "A=git rm -r /home/x/src",
        "command rm -r /home/x/src",
        "env rm -rf /home/x/src",
        "/bin/rm -r /home/x/src",
        "find /home/x/src -delete",
        "find . -exec rm {} +",
        "rm --recu /home/x/src",
        "rm --r /home/x/src",
        "python3 -c 'import shutil; shutil.rmtree(\"/home/x\")'",
    ],
)
def test_any_recursive_remove_asks_however_it_is_spelled(tmp_root, command):
    assert decide(command, tmp_root) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "/bin/r? -r /home/x/src",
        "/usr/bin/r[m] -r /home/x/src",
        "r$'\\155' -r /home/x/src",
        "$RM -rf /home/x/src",
        "A=1 sudo -u root /bin/r* -r /home/x/src",
        "env nice -n 5 /bin/r? -$'\\162' /home/x/src",
        "ls; /bin/r? -r /home/x/src",
        "{ /bin/r? -r /home/x/src; }",
        "if true; then /bin/r? -r /home/x/src; fi",
        "for f in a; do $RM -rf /home/x/src; done",
        "! /bin/r? -r /home/x/src",
        "$RM $FLAGS /home/x/src",
    ],
)
def test_a_remove_whose_command_name_the_shell_builds_asks(tmp_root, command):
    assert decide(command, tmp_root) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "timeout 5 /bin/r? -r /home/x/src",
        "xargs -n 1 /bin/r? -rf",
        "stdbuf -o L /bin/r? -r /home/x/src",
        "setsid /bin/r? -r /home/x/src",
        "ionice -c 3 /usr/bin/r[m] -R /home/x/src",
        "flock /tmp/lock $RM --recursive /home/x/src",
        "sudo --user root /bin/r? -r /home/x/src",
        # every spelling rm reads as recursive, quoted or not
        "timeout 5 /bin/r? -dr /home/x/src",
        "timeout 5 /bin/r? -fvIR /home/x/src",
        "timeout 5 /bin/r? '-rf' /home/x/src",
        'timeout 5 /bin/r? "-Rf" /home/x/src',
        "timeout 5 /bin/r? '--r' /home/x/src",
        "timeout 5 /bin/r? --re /home/x/src",
        "timeout 5 /bin/r? --recursive=yes /home/x/src",
        'timeout 5 /bin/r? "--recu"=x /home/x/src',
        # a built flag, and a recursive flag after a quoted end of options
        'timeout 5 /bin/r? "-$F" /home/x/src',
        'timeout 5 /bin/r? "--" -r /home/x/src',
    ],
)
def test_a_built_word_followed_by_a_flag_rm_reads_as_recursive_asks(tmp_root, command):
    assert decide(command, tmp_root) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        'gh issue view 628 --json body,comments --jq ".a[].b, \\"---\\", (.c[] | .d)" > notes.txt',
        'ls x[1] "---"',
        "timeout 5 /bin/l? '--color'",
    ],
)
def test_a_quoted_word_rm_would_not_read_as_recursive_is_no_flag(tmp_root, command):
    """A quoted dash after a word the shell builds is a flag only when rm would read it as one."""
    assert decide(command, tmp_root) is None


@pytest.mark.parametrize(
    "command",
    [
        "time -p /bin/r? $F /home/x/src",
        "sudo -n /bin/r? $F /home/x/src",
        "sudo -n $X -rf /home/x/src",
        "time -p $X -rf /home/x/src",
        "nice /bin/r? -$'\\162' /home/x/src",
    ],
)
def test_behind_a_wrapper_a_built_word_followed_by_a_flag_that_may_recurse_asks(tmp_root, command):
    assert decide(command, tmp_root) == "ask"


def test_a_built_command_name_without_a_recursive_flag_is_left_alone(tmp_root):
    for command in (
        "[ -f notes.txt ]",
        "$PYTHON -m pytest -q",
        "/bin/l? notes.txt",
        "{ ls; }",
        "find . -name '*.py' -print",
        "cp $SRC $DST",
        "timeout 5 $PYTHON -m pytest -rA",
    ):
        assert decide(command, tmp_root) is None, command


@pytest.mark.parametrize(
    "command",
    ['"rm" notes.txt', "rm '-r' build", 'rm "-rf" build', "rm $FLAGS build", "rm -$X build", "/bin/r\\m build"],
)
def test_a_single_file_rm_is_exempt_only_with_a_plain_command_word_and_plain_flags(tmp_root, command):
    assert decide(command, tmp_root) == "ask"


def test_a_single_file_remove_and_git_rm_keep_their_old_result(tmp_root):
    for command in ("rm notes.txt", "git rm notes.txt", "git rm -r --cached build", 'rm "a file.txt"'):
        assert decide(command, tmp_root) is None, command


@posix_only
def test_a_quoted_remove_inside_the_scratchpad_still_asks(tmp_root):
    assert decide(f'rm -r "{pad(tmp_root)}/build"', tmp_root) == "ask"


# -- issues --------------------------------------------------------------------------------


def body(root: Path, text: str) -> Path:
    """An issue body in the session's own scratchpad, the one place a body file may come from
    besides the files git tracks."""
    file = pad(root) / "issue.md"
    file.write_text(text, encoding="utf-8", newline="")
    return file


@posix_only  # an allowed issue needs grep, which Windows lacks; there it asks
def test_an_issue_is_filed_without_asking_only_in_the_programmes_own_repositories(tmp_root, terms, tmp_path):
    file = body(tmp_root, "The garage door stops halfway.\n")
    ok = f'gh issue create --repo acme/garage --title "Door stops" --body-file {file}'
    assert decide(ok, tmp_root, terms) == "allow"
    assert decide('gh issue create -R Acme/Garage -t "Door stops" -b "It stops."', tmp_root, terms) == "allow"
    assert decide(ok.replace("acme/garage", "someone/else"), tmp_root, terms) == "ask"
    assert decide(f'gh issue create --title "Door stops" --body-file {file}', tmp_root, terms) == "ask"
    assert decide(ok + " && gh pr merge 1", tmp_root, terms) == "ask"
    assert decide('gh issue create --repo acme/garage --title "Door stops" --web', tmp_root, terms) == "ask"


def test_an_issue_that_names_a_personal_term_is_asked_about(tmp_root, terms, tmp_path):
    file = body(tmp_root, "Seen on Zorblax's laptop.\n")
    assert decide(f'gh issue create --repo acme/garage -t "Door" -F {file}', tmp_root, terms) == "ask"
    assert decide('gh issue create --repo acme/garage -t "quimbly door" -b "x"', tmp_root, terms) == "ask"
    assert decide('gh issue create --repo acme/garage -t "Door" -b "x"', tmp_root, None) == "ask"
    assert decide('gh issue create --repo acme/garage -t "Door" -b "x"', tmp_root, tmp_path / "gone") == "ask"


@posix_only  # an allowed issue needs grep, which Windows lacks; there it asks
@pytest.mark.parametrize("taken", ["--assignee @me", "--assignee=@me", "-a @me"])
def test_a_session_may_take_the_issue_it_files(tmp_root, terms, taken):
    assert decide(f'gh issue create -R acme/garage -t "Door" -b "x" {taken}', tmp_root, terms) == "allow"


@pytest.mark.parametrize(
    "given",
    ["--assignee bob", "-a bob", "--assignee @me,bob", "--assignee @me --assignee bob", "-a bob -a @me"],
)
def test_an_issue_assigned_to_anyone_but_the_session_itself_is_asked_about(tmp_root, terms, given):
    assert decide(f'gh issue create -R acme/garage -t "Door" -b "x" {given}', tmp_root, terms) == "ask"


def test_an_issue_that_gives_a_flag_twice_is_asked_about(tmp_root, terms):
    """Only the last of a repeated flag would be checked, while gh uses every one."""
    two = 'gh issue create -R acme/garage -t "Door" -b "x" -l quimbly -l bug'  # the last one alone is fine
    assert decide(two, tmp_root, terms) == "ask"


# -- the hook as Claude Code runs it ------------------------------------------------------


@posix_only
def test_the_hook_answers_claude_code_in_its_own_words(tmp_root, terms):
    script = Path(session_hook.__file__)
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": "rm -r /home/x"}}
    out = subprocess.run(
        [
            sys.executable,
            "-I",
            str(script),
            "--repos",
            ",".join(OWN),
            "--terms",
            str(terms),
            "--tmp-root",
            str(tmp_root),
        ],
        input=json.dumps(hook_input),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    said = json.loads(out.stdout)["hookSpecificOutput"]
    assert said["hookEventName"] == "PreToolUse" and said["permissionDecision"] == "ask"


def _boom(*args, **kwargs):
    raise RuntimeError("boom")


@pytest.mark.crash_path
@pytest.mark.parametrize("judge", ["_removal", "_push", "decision"])
@pytest.mark.parametrize("command", ["rm -r /x", "ls", "git push origin main"])
def test_a_hook_that_cannot_decide_refuses_and_says_what_to_do(tmp_root, monkeypatch, judge, command):
    monkeypatch.setattr(session_hook, judge, _boom)
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": command}}
    said = session_hook.answer(hook_input, tmp_root=tmp_root, repos=OWN, terms=None)["hookSpecificOutput"]
    crash_refused(said, "RuntimeError")
    assert "tell the manager" in said["permissionDecisionReason"]


@pytest.mark.crash_path
def test_a_hook_that_fails_outside_its_judges_still_refuses(monkeypatch, capsys):
    monkeypatch.setattr(session_hook, "_tmp_root", _boom)
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": "ls"}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hook_input)))
    assert session_hook.main(["--repos", ",".join(OWN)]) == 0
    crash_refused(json.loads(capsys.readouterr().out)["hookSpecificOutput"], "RuntimeError")


@pytest.mark.parametrize("hook", ["session", "guard"])
def test_a_hook_crash_fails_a_test_that_is_not_marked_as_a_crash_path(tmp_root, monkeypatch, hook):
    """The suite's fixture is on: in a test of a refusal rule, a hook that fails raises instead of
    passing for a refusal. Only a test marked `crash_path` sees the real crash refusal."""
    from claude_voice import guard

    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": "ls"}}
    if hook == "session":
        monkeypatch.setattr(session_hook, "decision", _boom)
        with pytest.raises(RuntimeError, match="boom"):
            session_hook.answer(hook_input, tmp_root=tmp_root, repos=OWN, terms=None)
    else:
        monkeypatch.setattr(guard, "decide", _boom)
        with pytest.raises(RuntimeError, match="boom"):
            guard.answer(hook_input, "acme/bridge")


@pytest.mark.parametrize("beside", [None, "raise ImportError('broken')\n"])
def test_a_helper_that_cannot_load_leaves_every_command_refused(tmp_path, beside):
    """The hook without the files it loads from beside it, or with one that fails to import,
    still answers: it refuses."""
    lone = tmp_path / "session_hook.py"
    lone.write_bytes(Path(session_hook.__file__).read_bytes())
    if beside is not None:
        (tmp_path / "safe_git.py").write_text(beside, encoding="utf-8", newline="")
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": "ls"}}
    out = subprocess.run(
        [sys.executable, "-I", "-S", str(lone)],
        input=json.dumps(hook_input),
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


@posix_only
def test_the_session_hook_runs_with_the_standard_library_only(tmp_path):
    """Claude Code starts the hook with the system's python3, where the bridge's package isn't
    installed. -S leaves out every installed package, as that python3 has none of ours."""
    here = functools.partial(subprocess.run, cwd=tmp_path)
    said = session_hook.self_check([sys.executable, "-I", "-S", session_hook.__file__], run=here)
    assert said["ok"], said


def test_the_session_hook_and_the_files_beside_it_import_only_the_standard_library():
    """Read from the source, so a new import can't stop the hook again while every test still
    runs it with the bridge's own Python. A file beside it must keep to the same rule."""
    seen, outside = imports_beyond_the_standard_library(Path(session_hook.__file__).parent, "session_hook")
    assert seen >= {"session_hook", "safe_git"}
    assert not outside, f"imports beyond the standard library: {outside}"


def test_a_file_imported_beside_the_hook_by_its_own_name_is_read_too(tmp_path):
    (tmp_path / "hook.py").write_text("from .helper import go\n", encoding="utf-8", newline="")
    (tmp_path / "helper.py").write_text("import requests\n\ndef go(): ...\n", encoding="utf-8", newline="")
    seen, outside = imports_beyond_the_standard_library(tmp_path, "hook")
    assert seen == {"hook", "helper"}
    assert outside == ["helper: requests"]


def test_a_file_imported_from_a_subfolder_beside_the_hook_is_read_too(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "hook.py").write_text("from .pkg.helper import go\n", encoding="utf-8", newline="")
    (tmp_path / "pkg" / "helper.py").write_text("import requests\n\ndef go(): ...\n", encoding="utf-8", newline="")
    seen, outside = imports_beyond_the_standard_library(tmp_path, "hook")
    assert seen == {"hook", "pkg.helper"}
    assert outside == ["pkg.helper: requests"]


def imports_beyond_the_standard_library(folder, start):
    """Each file the hook loads beside it, from `start`, and every import of theirs that is
    not in the standard library."""
    seen, todo, outside = set(), [start], []
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        path = folder / f"{name.replace('.', '/')}.py"  # from .a.b import c loads a/b.py
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                # from .x import y loads x.py; from . import x loads x.py
                todo += [node.module] if node.module else [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                outside += [f"{name}: {node.module}"] if node.module.split(".")[0] not in STDLIB else []
            elif isinstance(node, ast.Import):
                outside += [f"{name}: {a.name}" for a in node.names if a.name.split(".")[0] not in STDLIB]
            elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_beside":
                todo.append(node.args[0].value)  # loaded by its path: _beside("safe_git")
    return seen, outside


STDLIB = sys.stdlib_module_names | {"__future__"}


@posix_only
def test_a_hook_that_does_not_answer_is_shown_as_an_error_with_the_fix(tmp_path):
    good = session_hook.self_check([sys.executable, "-I", session_hook.__file__])
    assert good["ok"], good
    bad = session_hook.self_check([sys.executable, "-I", str(tmp_path / "missing.py")])
    assert not bad["ok"] and "permissions" in bad["fix"]


# -- written beside the rules -------------------------------------------------------------


def test_the_session_hook_is_written_once_beside_the_rules_and_every_other_hook_is_kept(tmp_path):
    from claude_voice import permissions

    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    own = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-own-hook"}]}
    (repo / permissions.SETTINGS).write_text(json.dumps({"hooks": {"PreToolUse": [own]}}), encoding="utf-8", newline="")
    rules = permissions.Rules(allow=[], deny=[])
    first = permissions.hook_command(["acme/garage"], None)
    out = permissions.apply(repo, rules, backup_root=tmp_path / "b", hook=first)
    assert "session hook" in out.line()
    second = permissions.hook_command(["acme/garage", "acme/tv"], tmp_path / "terms")
    permissions.apply(repo, rules, backup_root=tmp_path / "b", hook=second)
    written = json.loads((repo / permissions.SETTINGS).read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    commands = [h["command"] for entry in written for h in entry["hooks"]]
    assert commands == ["my-own-hook", second]
    again = permissions.apply(repo, rules, backup_root=tmp_path / "b", hook=second)
    assert again.line().endswith("already has every rule")


def test_the_session_hook_is_run_for_shell_commands_only(tmp_path):
    """A session hook that cannot start refuses only shell commands: reading, editing, messages
    and the bridge's own tools never pass through it, so a session can still say what broke."""
    from claude_voice import hook_entry, permissions

    repo = tmp_path / "repo"
    repo.mkdir()
    hook = permissions.hook_command(["acme/garage"], None)
    permissions.apply(repo, permissions.Rules(allow=[], deny=[]), backup_root=tmp_path / "b", hook=hook)
    written = json.loads((repo / permissions.SETTINGS).read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    ours = [entry for entry in written if any(hook_entry.is_session_hook(h["command"]) for h in entry["hooks"])]
    assert [entry["matcher"] for entry in ours] == ["Bash"]


def test_a_programmes_repositories_are_only_those_its_chart_lists():
    from claude_voice import org

    garage = org.Component("garage", "Garage", remotes=("Acme/Garage",))
    tv = org.Component("tv", "TV", folders=(Path("/x/tv"),))
    assert org.repositories(org.Programme("cv", "CV", components=(garage, tv))) == ["acme/garage"]
    assert org.repositories(None) == []


def test_the_terms_file_comes_from_the_bridges_own_settings(tmp_path):
    from claude_voice import config

    file = tmp_path / "config.toml"
    file.write_text('personal_terms_file = "~/private/terms"\n', encoding="utf-8", newline="")
    cfg = config.load(file, env={"HOME": str(tmp_path)})
    assert cfg.personal_terms_file == tmp_path / "private" / "terms"


def _hook_from_a_real_copy(tmp_path: Path, repos: list[str]) -> str:
    """The session hook as the bridge writes it, but starting a copy of the start file in a real
    tmp folder, so the hook check passes wherever this checkout itself lies."""
    from test_runs_as_owner import loaded_by

    from claude_voice import hook_entry, permissions

    source = Path(hook_entry.__file__).resolve()
    copy = Path(os.path.realpath(tmp_path)) / "bridge" / "src" / "claude_voice"
    # every file the hook process can load, from the one walk that also pins the owner-run list
    for name in loaded_by(source.parent, "hook_entry"):
        file = Path(*name.split(".")).with_suffix(".py")
        (copy / file).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source.parent / file, copy / file)
    written = permissions.hook_command(repos, None, python=sys.executable)
    return written.replace(shlex.quote(str(source)), shlex.quote(str(copy / "hook_entry.py")))


@posix_only
def test_permissions_check_runs_each_repositorys_hook_once(tmp_path, capsys):
    from claude_voice import cli, permissions

    good, bare = tmp_path / "good", tmp_path / "bare"
    for repo in (good, bare):
        repo.mkdir()
    hook = _hook_from_a_real_copy(tmp_path, ["acme/garage"])
    permissions.apply(good, permissions.Rules(allow=[], deny=[]), backup_root=tmp_path / "b", hook=hook)
    assert cli.main(["permissions", "--check", str(good)], env={}) == 0
    assert capsys.readouterr().out == f"{good}: the session hook answers\n"
    assert cli.main(["permissions", "--check", str(bare)], env={}) == 1
    assert "claude-voice permissions" in capsys.readouterr().out


@posix_only
def test_a_hook_that_answers_but_lists_no_repositories_says_every_issue_asks(tmp_path, capsys):
    from claude_voice import cli, permissions

    repo = tmp_path / "repo"
    repo.mkdir()
    hook = _hook_from_a_real_copy(tmp_path, [])
    permissions.apply(repo, permissions.Rules(allow=[], deny=[]), backup_root=tmp_path / "b", hook=hook)
    assert cli.main(["permissions", "--check", str(repo)], env={}) == 0
    said = capsys.readouterr().out
    assert said.startswith(f"{repo}: the session hook answers, but its session hook lists no repositories")
    assert "every new issue asks" in said and "org.toml" in said


def test_a_folder_whose_session_hook_knows_no_repositories_is_named_with_the_fix(tmp_path, capsys, monkeypatch):
    from claude_voice import cli, permissions

    known, lost = tmp_path / "known", tmp_path / "lost"
    hooks = {
        known: permissions.hook_command(["acme/garage"], None),
        lost: permissions.hook_command([], None),
    }
    for repo in hooks:
        repo.mkdir()
    monkeypatch.setattr(cli, "_session_hooks", lambda folders, env: hooks)
    monkeypatch.setattr(cli, "_machine_names", lambda env: [])
    monkeypatch.setattr(permissions, "backup_root", lambda home: tmp_path / "backups")
    monkeypatch.setattr(cli, "_waivers", lambda rules, home: SimpleNamespace(for_folder=lambda folder: None))
    home = tmp_path / "home"
    home.mkdir()
    assert cli.permissions_command([known, lost], dry_run=True, env={"HOME": str(home)}) == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"{lost}: {cli.NO_REPOS}" in lines
    assert not any(line.startswith(f"{known}: its session hook") for line in lines)


def test_the_repositories_a_written_hook_is_told_of_are_read_back():
    from claude_voice import permissions

    assert permissions.hook_repos(permissions.hook_command(["b/x", "a/y"], Path("/t"))) == ["a/y", "b/x"]
    assert permissions.hook_repos(permissions.hook_command([], None)) == []
    assert permissions.hook_repos("python3 -I session_hook.py") == []


def test_health_shows_a_session_hook_that_cannot_start(monkeypatch):
    from claude_voice import doctor

    class NoPython:
        def which(self, name):
            return None

    found = doctor._session_hook(NoPython())
    assert not found["ok"] and found["fix"]


# -- an issue never carries a secret ------------------------------------------------------


@posix_only  # an allowed issue needs grep, which Windows lacks; there it asks
def test_an_issue_whose_body_file_is_neither_tracked_nor_in_the_scratchpad_is_asked_about(tmp_root, terms, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("wifi.txt\n", encoding="utf-8", newline="")
    (repo / "notes.md").write_text("The door stops.\n", encoding="utf-8", newline="")
    (repo / "wifi.txt").write_text("the door's network\n", encoding="utf-8", newline="")
    (repo / "loose.md").write_text("Not added.\n", encoding="utf-8", newline="")
    subprocess.run(["git", "-C", str(repo), "add", "notes.md", ".gitignore"], check=True)
    env = tmp_path / ".config" / "claude-voice" / "env"
    env.parent.mkdir(parents=True)
    env.write_text("CLAUDE_VOICE_TOKEN=abc\n", encoding="utf-8", newline="")
    base = 'gh issue create -R acme/garage -t "Door" -F '
    assert decide(base + "notes.md", tmp_root, terms, cwd=repo) == "allow"
    assert decide(base + "wifi.txt", tmp_root, terms, cwd=repo) == "ask"  # ignored
    assert decide(base + "loose.md", tmp_root, terms, cwd=repo) == "ask"  # untracked
    assert decide(base + str(env), tmp_root, terms, cwd=repo) == "ask"
    assert decide(base + ".git/config", tmp_root, terms, cwd=repo) == "ask"
    assert decide(base + str(pad(tmp_root, OTHER) / "x.md"), tmp_root, terms, cwd=repo) == "ask"


def test_an_issue_that_names_a_variable_or_a_home_folder_is_asked_about(tmp_root, terms):
    assert decide('gh issue create -R acme/garage -t "Door" -b "$GH_TOKEN"', tmp_root, terms) == "ask"
    assert decide('gh issue create -R acme/garage -t "Door" -b "${X}"', tmp_root, terms) == "ask"
    assert decide("gh issue create -R acme/garage -t Door -F ~/.ssh/id_ed25519", tmp_root, terms) == "ask"


@pytest.mark.parametrize(
    "text",
    [
        "ghp_" + "a1B2" * 9,
        "github_pat_" + "a1B2" * 8,
        "sk-" + "a1B2c3" * 4,
        "xoxb-1234567890-abcdefghij",
        "AKIA" + "ABCDEFGHIJ234567",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "f" * 12 + "0123456789abcdef" * 2,
        "dGhpcyBpcyBhIHNlY3JldCB0aGF0IGxvb2tzIGxpa2UgYmFzZTY0IQ",
        "api_key = s3cr3tvalue",
    ],
)
def test_an_issue_that_holds_a_secret_shape_is_asked_about(tmp_root, terms, tmp_path, text):
    assert decide(f'gh issue create -R acme/garage -t "Door" -b "{text}"', tmp_root, terms) == "ask"
    file = body(tmp_root, f"Seen this:\n{text}\n")
    assert decide(f'gh issue create -R acme/garage -t "Door" -F {file}', tmp_root, terms) == "ask"


@posix_only  # an allowed issue needs grep, which Windows lacks; there it asks
def test_a_commit_named_in_an_issue_is_not_taken_for_a_secret(tmp_root, terms):
    sha = "0123456789abcdef0123456789abcdef01234567"
    assert decide(f'gh issue create -R acme/garage -t "Door" -b "Since {sha}."', tmp_root, terms) == "allow"


# -- comments on and closes of issues ------------------------------------------------------
#
# The hook never allows these: the folder's own narrow allow lines decide a clean one. The
# hook only asks about one that is not clean, or stays silent.


def note(root: Path, text: str = "Built; the change is on its branch.\n") -> str:
    return f"gh issue comment 5 --body-file {body(root, text)} --repo acme/garage"


@posix_only  # a clean body needs grep, which Windows lacks; there it asks
def test_the_hook_never_allows_a_comment_or_close_on_an_issue(tmp_root, terms):
    assert decide(note(tmp_root), tmp_root, terms) is None
    assert decide(f"gh issue comment 5 -F {body(tmp_root, 'Done.')} -R acme/bridge", tmp_root, terms) is None
    assert decide("gh issue close 5 --repo acme/garage", tmp_root, terms) is None
    assert decide("gh issue close 5 --reason completed -R acme/garage", tmp_root, terms) is None


def test_an_issue_comment_or_close_outside_the_programmes_own_repositories_is_asked_about(tmp_root, terms):
    assert decide(note(tmp_root).replace("acme/garage", "someone/else"), tmp_root, terms) == "ask"
    assert decide("gh issue close 5 --repo someone/else", tmp_root, terms) == "ask"
    assert decide(f"gh issue comment 5 --body-file {body(tmp_root, 'x')}", tmp_root, terms) == "ask"


@pytest.mark.parametrize("number", ["0", "05", "12345678", "5a", "five", "-5"])
def test_an_issue_comment_or_close_names_one_bare_issue_number(tmp_root, terms, number):
    assert decide(note(tmp_root).replace(" 5 ", f" {number} "), tmp_root, terms) == "ask"
    assert decide(f"gh issue close {number} --repo acme/garage", tmp_root, terms) == "ask"


def test_two_issue_numbers_are_asked_about(tmp_root, terms):
    assert decide("gh issue close 5 6 --repo acme/garage", tmp_root, terms) == "ask"


@pytest.mark.parametrize(
    "middle",
    [
        "--body=x y",
        "-bx y",
        "--body x",
        "-b x",
        "--editor x",
        "--web x",
        "--edit-last x",
        "--delete-last x",
        "--repo=acme/garage x",
        "-Racme/garage x",
        "-R someone/else",
        "--repo acme/garage",
    ],
)
def test_an_issue_comment_or_close_knows_only_its_own_flags_each_apart_from_its_value(tmp_root, terms, middle):
    file = body(tmp_root, "Done.\n")
    assert decide(f"gh issue comment 5 {middle} -F {file} -R acme/garage", tmp_root, terms) == "ask"
    assert decide(f"gh issue close 5 {middle} -R acme/garage", tmp_root, terms) == "ask"


@pytest.mark.parametrize("middle", ["-c done", "--comment done", "--comment=done x", "-cdone x"])
def test_an_issue_close_carries_no_text_of_its_own(tmp_root, terms, middle):
    assert decide(f"gh issue close 5 {middle} -R acme/garage", tmp_root, terms) == "ask"


def test_a_second_body_file_is_asked_about(tmp_root, terms):
    file = body(tmp_root, "Done.\n")
    assert decide(f"gh issue comment 5 -F {file} --body-file {file} -R acme/garage", tmp_root, terms) == "ask"


def test_an_issue_close_gives_only_a_reason_gh_knows(tmp_root, terms):
    assert decide("gh issue close 5 --reason because -R acme/garage", tmp_root, terms) == "ask"


def test_an_issue_comment_or_close_gives_its_repository_once_and_last(tmp_root, terms):
    file = body(tmp_root, "Done.\n")
    assert decide(f"gh issue comment 5 -R acme/garage -F {file}", tmp_root, terms) == "ask"
    assert decide("gh issue close 5 -R acme/garage --reason completed", tmp_root, terms) == "ask"
    assert decide(f"gh issue comment 5 -R someone/else -F {file} -R acme/garage", tmp_root, terms) == "ask"


def test_an_issue_comment_gives_exactly_one_body_file(tmp_root, terms):
    assert decide("gh issue comment 5 --repo acme/garage", tmp_root, terms) == "ask"


@pytest.mark.parametrize(
    "where",
    ["--repo https://github.com/acme/garage", "--repo github.com/acme/garage", "--repo acme/garage#1"],
)
def test_an_issue_comment_or_close_that_names_a_link_or_a_hash_is_asked_about(tmp_root, terms, where):
    assert decide(note(tmp_root).replace("--repo acme/garage", where), tmp_root, terms) == "ask"
    assert decide(f"gh issue close 5 {where}", tmp_root, terms) == "ask"


def test_an_issue_comment_or_close_that_names_a_variable_or_a_home_folder_is_asked_about(tmp_root, terms):
    assert decide("gh issue comment 5 --body-file ~/.config/gh/hosts.yml --repo acme/garage", tmp_root, terms) == "ask"
    assert decide("gh issue comment $N --body-file x.md --repo acme/garage", tmp_root, terms) == "ask"
    assert decide(note(tmp_root) + " && gh pr merge 1", tmp_root, terms) == "ask"


@pytest.mark.parametrize("given", ["-", "/dev/stdin"])
def test_a_body_file_read_from_standard_input_is_asked_about(tmp_root, terms, given):
    assert decide(f"gh issue comment 5 --body-file {given} --repo acme/garage", tmp_root, terms) == "ask"


def test_a_comment_body_file_that_git_does_not_track_is_asked_about(tmp_root, terms, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "loose.md").write_text("Not added.\n", encoding="utf-8", newline="")
    hosts = tmp_path / ".config" / "gh" / "hosts.yml"
    hosts.parent.mkdir(parents=True)
    hosts.write_text("github.com:\n  user: someone\n", encoding="utf-8", newline="")
    base = "gh issue comment 5 --body-file {} --repo acme/garage"
    assert decide(base.format("loose.md"), tmp_root, terms, cwd=repo) == "ask"
    assert decide(base.format(hosts), tmp_root, terms, cwd=repo) == "ask"
    assert decide(base.format(pad(tmp_root, OTHER) / "x.md"), tmp_root, terms, cwd=repo) == "ask"


def test_a_comment_that_holds_a_secret_shape_or_a_personal_term_is_asked_about(tmp_root, terms):
    assert decide(note(tmp_root, "ghp_" + "a1B2" * 9 + "\n"), tmp_root, terms) == "ask"
    assert decide(note(tmp_root, "Seen on Zorblax's laptop.\n"), tmp_root, terms) == "ask"


@posix_only  # a file under the config folder is found by its real path
def test_a_body_file_under_the_config_folder_is_asked_about(tmp_root, terms, tmp_path, monkeypatch):
    home = tmp_path / "home"
    config = home / ".config"
    config.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(config)], check=True)
    (config / "notes.md").write_text("A tracked note.\n", encoding="utf-8", newline="")
    subprocess.run(["git", "-C", str(config), "add", "notes.md"], check=True)
    point_home(monkeypatch, home)
    assert decide(f"gh issue comment 5 -F {config / 'notes.md'} -R acme/garage", tmp_root, terms) == "ask"
    assert decide(f'gh issue create -R acme/garage -t "Door" -F {config / "notes.md"}', tmp_root, terms) == "ask"


def test_an_asked_comment_or_close_says_what_passes(tmp_root, monkeypatch, tmp_path):
    reason = asked_reason("gh issue close x --repo acme/garage", tmp_root, monkeypatch, tmp_path)
    assert reason == session_hook.NOTE_ASKED


def asked_reason(command: str, tmp_root: Path, monkeypatch, tmp_path: Path) -> str:
    """The reason the hook gives for asking, checked to be a real ask and not a crash refusal."""
    point_home(monkeypatch, tmp_path)
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": command}}
    said = session_hook.answer(hook_input, tmp_root=tmp_root, repos=OWN, terms=None)["hookSpecificOutput"]
    assert said["permissionDecision"] == "ask"
    assert not (tmp_path / ".local" / "state" / "claude-voice" / "boxes.jsonl").exists()
    return said["permissionDecisionReason"]


@pytest.mark.parametrize(
    "command",
    [
        'gh issue create --repo acme/garage --title "A ~ folder" --body "Seen."',
        'gh issue create --repo acme/garage --title "Costs $5" --body "Seen."',
        "gh issue comment 5 --body-file ~/x.md --repo acme/garage",
    ],
)
def test_an_issue_asked_for_dollar_or_tilde_says_how_to_write_it(tmp_root, monkeypatch, tmp_path, command):
    reason = asked_reason(command, tmp_root, monkeypatch, tmp_path)
    assert reason == (
        "an issue command with $ or ~ in it is asked about, since the shell may change that text;"
        " write the title without $ or ~, and write paths in full, without ~"
    )


@pytest.mark.parametrize(
    "command",
    [
        'gh issue create --title "Door" --body "Seen."',
        "gh issue comment 5 --body-file x.md",
        "gh issue close 5",
    ],
)
def test_an_issue_asked_for_no_repository_says_to_name_it(tmp_root, monkeypatch, tmp_path, command):
    reason = asked_reason(command, tmp_root, monkeypatch, tmp_path)
    assert reason == "an issue runs unasked only in its own repository; name the repository with --repo owner/name"


def test_an_issue_in_another_repository_keeps_the_general_reason(tmp_root, monkeypatch, tmp_path):
    command = 'gh issue create --repo other/place --title "Door" --body "Seen."'
    assert asked_reason(command, tmp_root, monkeypatch, tmp_path) == session_hook.REASONS[session_hook.ASK]


def test_the_hooks_secret_files_are_the_rules_secret_files():
    from claude_voice import permissions

    raw = json.loads(Path(permissions.__file__).with_name("permissions.json").read_text(encoding="utf-8"))
    assert list(session_hook.SECRET_FILES) == raw["secrets"]["files"]


def test_every_abbreviation_of_recursive_counts_as_recursive(tmp_root):
    for flag in ("--r", "--re", "--recursive"):
        assert decide(f"rm {flag} /home/x/src", tmp_root) == "ask", flag
    assert decide("rm --force /home/x/notes.txt", tmp_root) is None


@pytest.mark.parametrize(
    "command",
    [
        "git push origin :b",
        "git push origin +b",
        "git push origin +HEAD:b",
        "git push origin a :b",
        "git push origin --delete b",
        "git push origin -d b",
        "git push --mirror origin",
        "git push --prune origin",
        "git push --all origin",
        "git push -fd origin b",
        "git push -nd origin b",
        "git push -uf origin b",
        "git push --del origin b",
        "git push --mir origin",
        "git push --pru origin",
        "git push --al origin",
        "git push origin -- :b",
        "git -C /x push origin :b",
        "git -c push.default=current push origin :b",
        "git --no-pager push origin -d b",
        "env GIT_TRACE=1 git push origin :b",
        "GIT_TRACE=1 git push origin :b",
        "env -u HOME git push origin :b",
        "timeout 60 git push origin :b",
        "/usr/bin/git push origin :b",
        "git status && git push origin :b",
        "git -c remote.origin.mirror=true push origin",
        "git -c remote.origin.push=:b push origin",
        "git push 'origin' ':b'",
    ],
)
def test_a_push_that_deletes_or_forces_a_remote_branch_is_refused(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git push origin b",
        "git push -u origin b",
        "git push --force-with-lease=b:abc origin b",
        "git push origin HEAD:b",
        "git push -o ci.skip origin b",
        "git push -od origin b",
        "git status",
        'echo "it\'s done"',
        "git push --push-option ci.skip origin b",
    ],
)
def test_a_plain_push_is_left_to_the_other_rules(tmp_root, command):
    assert decide(command, tmp_root) is None


def test_a_refused_push_says_who_deletes_a_branch(tmp_root):
    hook_input = {"tool_name": "Bash", "session_id": SID, "cwd": "/", "tool_input": {"command": "git push origin :b"}}
    out = session_hook.answer(hook_input, tmp_root=tmp_root, repos=OWN, terms=None)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "manager" in out["permissionDecisionReason"]


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'git push origin :b'",
        'sh -c "git push --delete origin b"',
        "bash -lc 'git push origin +b'",
        "eval git push origin :b",
        "env X=1 git -c alias.p='push --delete' p origin b",
        "X=1 git -c core.pager=less log",
    ],
)
def test_a_git_command_inside_a_shells_c_string_or_an_eval_is_read_like_any_other(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.mirror GIT_CONFIG_VALUE_0=true git push origin",
        "GIT_CONFIG_PARAMETERS=\"'remote.origin.mirror'='true'\" git push origin",
        "GIT_CONFIG_GLOBAL=/tmp/other git push origin b",
        "export GIT_CONFIG_COUNT=1",
    ],
)
def test_git_settings_handed_through_the_environment_are_refused(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


CONFIG_REMOVERS = ["GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null"]
GIT_READS = [
    "status",
    "diff HEAD",
    "log -1",
    "show HEAD",
    "ls-files",
    "ls-tree HEAD",
    "rev-parse HEAD",
    "cat-file -t HEAD",
    "check-attr -a x",
    "config --get core.autocrlf",
    "config --get-all core.autocrlf",
    "config --list",
]


@pytest.mark.parametrize("read", GIT_READS)
@pytest.mark.parametrize("setting", [*CONFIG_REMOVERS, " ".join(CONFIG_REMOVERS)])
def test_a_read_only_git_command_may_run_with_git_s_config_taken_away(tmp_root, setting, read):
    assert decide(f"{setting} git {read}", tmp_root) is None


@pytest.mark.parametrize(
    "command",
    [
        "GIT_CONFIG_NOSYSTEM=0 git status",
        "GIT_CONFIG_NOSYSTEM=true git status",
        "GIT_CONFIG_GLOBAL=/tmp/x git status",
        "GIT_CONFIG_SYSTEM=/tmp/x git status",
        "GIT_CONFIG_GLOBAL=/tmp/null git status",
        "GIT_CONFIG_GLOBAL=/dev/./null git status",
        "GIT_CONFIG_GLOBAL=/dev/null/ git status",
        "GIT_CONFIG_GLOBAL='/dev/null' git status",
        'GIT_CONFIG_GLOBAL="/dev/null" git status',
        "GIT_CONFIG_GLOBAL=/dev/'null' git status",
        "GIT_CONFIG_GLOBAL=NULL git status",
        "GIT_CONFIG_GLOBAL=~/x git status",
        "GIT_CONFIG_GLOBAL=/dev/nul* git status",
        "GIT_CONFIG_GLOBAL=/dev/nul? git status",
        "GIT_CONFIG_GLOBAL= git status",
        "GIT_CONFIG=/dev/null git status",
        "GIT_CONFIG_COUNT=0 git status",
        "GIT_CONFIG_PARAMETERS= git status",
        "GIT_CONFIG_KEY_0=x GIT_CONFIG_VALUE_0=y git status",
        "GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_COUNT=1 git status",
        "GIT_CONFIG_NOSYSTEM=1 GIT_PAGER=/tmp/x git log",
        "GIT_CONFIG_NOSYSTEM=1 X=1 git status",
    ],
)
def test_only_the_exact_values_that_take_git_s_config_away_pass(tmp_root, command):
    assert decide(command, tmp_root) == "deny"
    assert _reason(command, tmp_root) == session_hook.REASONS[session_hook.DENY]


@pytest.mark.parametrize("dollar_built", ["$N", "${N}", "$(echo /dev/null)", "`echo /dev/null`", "/dev/$N"])
def test_a_value_built_by_the_shell_never_takes_git_s_config_away(tmp_root, dollar_built):
    command = f"GIT_CONFIG_GLOBAL={dollar_built} git status"
    assert decide(command, tmp_root) == "deny"
    assert _reason(command, tmp_root) == session_hook.REASONS[session_hook.DENY]


@pytest.mark.parametrize(
    "command",
    [
        *(f"{setting} git push origin b" for setting in CONFIG_REMOVERS),
        *(f"{setting} git commit -m x" for setting in CONFIG_REMOVERS),
        "GIT_CONFIG_NOSYSTEM=1 git fetch origin",
        "GIT_CONFIG_NOSYSTEM=1 git pull",
        "GIT_CONFIG_NOSYSTEM=1 git merge x",
        "GIT_CONFIG_NOSYSTEM=1 git rebase main",
        "GIT_CONFIG_NOSYSTEM=1 git checkout x",
        "GIT_CONFIG_NOSYSTEM=1 git clone https://example.com/a.git",
        "GIT_CONFIG_NOSYSTEM=1 git submodule update",
        "GIT_CONFIG_NOSYSTEM=1 git st",
        "GIT_CONFIG_NOSYSTEM=1 git",
        "GIT_CONFIG_NOSYSTEM=1 git config core.autocrlf true",
        "GIT_CONFIG_NOSYSTEM=1 git config -l",
        "GIT_CONFIG_NOSYSTEM=1 git config --unset core.autocrlf",
        "GIT_CONFIG_NOSYSTEM=1 git -c core.pager=/tmp/x log",
        "GIT_CONFIG_NOSYSTEM=1 git -C /tmp/x status",
        "GIT_CONFIG_NOSYSTEM=1 git log --grep GIT_CONFIG_COUNT=1",
        "GIT_CONFIG_NOSYSTEM=1 git status; GIT_CONFIG_COUNT=1 git status",
        "GIT_CONFIG_NOSYSTEM=1 /tmp/git status",
        "export GIT_CONFIG_NOSYSTEM=1",
        "GIT_CONFIG_NOSYSTEM=1",
        "env GIT_CONFIG_NOSYSTEM=1 git status",
        "bash -c 'GIT_CONFIG_NOSYSTEM=1 git status'",
    ],
)
def test_git_s_config_goes_only_for_a_read_only_git_command(tmp_root, command):
    assert decide(command, tmp_root) == "deny"
    assert _reason(command, tmp_root) == session_hook.REASONS[session_hook.DENY]


@pytest.mark.parametrize(
    "command",
    [
        "GIT_SSH_COMMAND=/tmp/x git fetch origin",
        "GIT_SSH=/tmp/x git push origin b",
        "GIT_EXTERNAL_DIFF=/tmp/x git diff",
        "GIT_PAGER=/tmp/x git log",
        "GIT_EDITOR=/tmp/x git commit",
        "GIT_SEQUENCE_EDITOR=/tmp/x git rebase -i HEAD~2",
        "GIT_ASKPASS=/tmp/x git fetch",
        "export GIT_PAGER=/tmp/x",
        "env GIT_EDITOR=/tmp/x git commit",
        "bash -c 'GIT_SSH_COMMAND=/tmp/x git fetch'",
    ],
)
def test_a_program_git_would_run_from_the_environment_is_refused(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "echo $GIT_PAGER",
        "git --no-pager log",
        "git log --format=%s GIT_PAGER",
    ],
)
def test_a_mention_of_gits_program_variables_is_left_alone(tmp_root, command):
    assert decide(command, tmp_root) is None


@pytest.mark.parametrize(
    "command",
    [
        "GIT_EXEC_PATH=/tmp/x git status",
        "GIT_PROXY_COMMAND=/tmp/x git fetch origin",
        "GIT_TEMPLATE_DIR=/tmp/x git init y",
        "PAGER=/tmp/x git log",
        "EDITOR=/tmp/x git commit",
        "VISUAL=/tmp/x git commit",
        "SSH_ASKPASS=/tmp/x git fetch",
        # less runs LESSOPEN's program on each file it shows, and man pages through MANPAGER
        "LESSOPEN='|/tmp/x %s' git log",
        "MANPAGER=/tmp/x git help log",
        "export LESSOPEN='|/tmp/x %s'",
        "export PAGER=/tmp/x",
        "env VISUAL=/tmp/x git commit",
        "bash -c 'GIT_PROXY_COMMAND=/tmp/x git fetch'",
    ],
)
def test_a_program_git_takes_from_a_general_or_further_variable_is_refused(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "echo $EDITOR",
        "MYPAGER=less true",
        "NO_PAGER=1 true",
    ],
)
def test_a_name_that_only_ends_like_a_program_variable_is_left_alone(tmp_root, command):
    assert decide(command, tmp_root) is None


@pytest.mark.parametrize(
    "command",
    [
        "git config remote.origin.mirror true",
        "git config remote.origin.push :b",
        "git remote add --mirror=push copy https://example.com/a.git",
    ],
)
def test_a_setting_that_gives_a_push_its_branches_or_makes_it_a_mirror_is_refused(tmp_root, command):
    assert decide(command, tmp_root) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'git push origin b'",
        "eval git status",
        "echo $GIT_CONFIG_COUNT",
        "git config --get remote.origin.mirror",
        "git remote add fork https://example.com/a.git",
    ],
)
def test_a_wrapped_plain_command_is_still_left_alone(tmp_root, command):
    assert decide(command, tmp_root) is None


# -- the smaller doors, each answered the careful way -------------------------------------


def _fails(*args, **kwargs):
    raise OSError("not there")


def test_a_session_id_of_another_shape_owns_no_scratchpad(tmp_root):
    assert session_hook._in_own_scratchpad(str(pad(tmp_root) / "build"), "/", SID, tmp_root)
    assert not session_hook._in_own_scratchpad(str(pad(tmp_root) / "build"), "/", "../../x", tmp_root)


def test_a_term_check_that_cannot_run_counts_as_naming_a_term(terms, monkeypatch):
    monkeypatch.setattr(session_hook.subprocess, "run", _fails)
    assert session_hook._names_a_term(terms, ["plain words"], [])


def test_a_file_git_cannot_be_asked_about_counts_as_untracked(tmp_path, monkeypatch):
    file = tmp_path / "notes.md"
    file.write_text("plain\n", encoding="utf-8", newline="")
    monkeypatch.setattr(session_hook.safe_git, "run", _fails)
    assert not session_hook._tracked(file)


def test_a_body_file_that_cannot_be_read_counts_as_holding_a_secret(tmp_path):
    assert session_hook._holds_a_secret(["plain words"], [tmp_path / "gone.md"])
    assert not session_hook._holds_a_secret(["plain words"], [])


@pytest.mark.parametrize("command", ["gh issue list", "gh issue create --title t --body-file -"])
def test_an_issue_command_that_is_no_plain_create_gives_no_values(command):
    assert session_hook._issue_values(shlex.split(command)) is None


def test_a_code_setting_given_after_a_file_option_is_still_refused(tmp_root):
    assert decide("git config --file other.cfg core.fsmonitor x", tmp_root) == "deny"
    assert decide("git config --file other.cfg user.name x", tmp_root) is None


def test_a_shell_run_without_a_command_string_has_no_inner_line():
    assert session_hook._inner(["bash", "script.sh"]) is None
    assert session_hook._inner(["bash", "-c", "ls"]) == "ls"


def test_a_tool_that_is_not_the_shell_is_left_to_claude_codes_rules(tmp_root):
    hook_input = {"tool_name": "Read", "session_id": SID, "cwd": "/", "tool_input": {"file_path": "/x"}}
    assert session_hook.decision(hook_input, tmp_root=tmp_root, repos=OWN, terms=None) is None
    assert session_hook.answer(hook_input, tmp_root=tmp_root, repos=OWN, terms=None) == {}


def test_making_the_page_secret_is_refused_with_its_own_reason(tmp_root):
    assert _reason("claude-voice page-secret new", tmp_root) == session_hook.PAGE_SECRET_REFUSED


def test_input_that_is_not_json_is_judged_as_a_recursive_remove(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert session_hook.main([]) == 0
    said = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert said["permissionDecision"] == "ask"
