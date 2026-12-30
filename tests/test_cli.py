import json
import os
import re
import select
import sys
import time
from pathlib import Path

import pytest

from claude_voice import cli, restarts
from claude_voice.cli import COMMANDS, main


class Recorder:
    def __init__(self):
        self.configs = []

    def __call__(self, cfg):
        self.configs.append(cfg)


def env(tmp_path, **extra):
    return {"CLAUDE_VOICE_ROOT": str(tmp_path), **extra}


def test_the_command_has_these_verbs_in_this_order():
    assert COMMANDS == (
        "serve",
        "check",
        "plugins",
        "home",
        "agent",
        "machines",
        "permissions",
        "org",
        "restart",
        "setup",
        "repos",
        "roles",
        "set",
        "tracker",
        "decisions",
        "boxes",
        "phone-hook",
        "page-secret",
    )


def test_every_verb_with_a_parser_is_in_the_command_list(capsys):
    """A verb missing from COMMANDS is taken for serve's arguments, and serve refuses it."""
    with pytest.raises(SystemExit):
        main(["--help"], env={}, serve=Recorder(), login=signed_in)
    usage = capsys.readouterr().out
    parsed = set(usage[usage.index("{") + 1 : usage.index("}")].split(","))
    assert parsed == set(COMMANDS)


def test_each_verb_answers_help_with_its_own_usage(capsys):
    """Every verb the help lists, so one missing from COMMANDS shows as serve's usage."""
    with pytest.raises(SystemExit):
        main(["--help"], env={}, serve=Recorder(), login=signed_in)
    usage = capsys.readouterr().out
    wrong = []
    for verb in usage[usage.index("{") + 1 : usage.index("}")].split(","):
        with pytest.raises(SystemExit) as done:
            main([verb, "-h"], env={}, serve=Recorder(), login=signed_in)
        out = capsys.readouterr().out
        if done.value.code != 0 or not out.startswith(f"usage: claude-voice {verb} "):
            wrong.append(f"{verb}: {out.splitlines()[0] if out else done.value.code}")
    assert wrong == []


def test_page_secret_reaches_its_own_verb_and_never_serve(tmp_path, capsys):
    serve = Recorder()
    code = main(["page-secret", "status"], env={"HOME": str(tmp_path)}, serve=serve, login=signed_in)
    assert serve.configs == [] and code in (0, 1)
    assert "page" in capsys.readouterr().out.lower()


def test_every_command_a_text_names_exists():
    """A fix text, docstring or doc that names `claude-voice <verb>` names one the command has."""
    root = Path(__file__).resolve().parent.parent
    files = [*sorted((root / "src/claude_voice").rglob("*.py")), *sorted((root / "docs").glob("*.md"))]
    named = set()
    for path in [*files, root / "README.md", root / "CHANGELOG.md"]:
        for verb in re.findall(r"`claude-voice ([a-z][a-z-]*)", path.read_text(encoding="utf-8")):
            named.add((verb, path.relative_to(root).as_posix()))
    planned = {"new-plugin"}  # write-a-plugin.md says it will exist, and how to copy the template until then
    assert sorted(pair for pair in named if pair[0] not in {*COMMANDS, *planned}) == []


def test_the_nightly_report_is_one_command(tmp_path, monkeypatch, capsys):
    from claude_voice import boxes

    monkeypatch.setattr(boxes, "LOG", tmp_path / "boxes.jsonl")
    assert main(["boxes", "--day", "2026-11-24"]) == 0
    assert capsys.readouterr().out == "No boxes reached the owner on 2026-11-24.\n"
    assert main(["boxes", "--day", "yesterday"]) == 2


class Systemctl:
    """Stands in for systemctl, and looks for the reason file when it is asked to restart."""

    def __init__(self, state, code=0):
        self.state, self.code, self.calls = state, code, []

    def __call__(self, command):
        reason = self.state / restarts.REASON_FILE
        self.calls.append((command, json.loads(reason.read_text(encoding="utf-8")) if reason.exists() else None))
        return self.code


def test_claude_voice_restart_notes_why_before_it_restarts(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path)
    systemctl = Systemctl(tmp_path)
    assert main(["restart", "--why", "a new plugin"], env=env(tmp_path), systemctl=systemctl) == 0
    [(command, noted)] = systemctl.calls
    assert command == ["systemctl", "--user", "restart", "claude-voice"]
    assert (noted["reason"], noted["by"], noted["note"]) == ("planned", "cli", "a new plugin")


def test_a_restart_systemctl_refuses_says_where_to_look(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path)
    assert main(["restart"], env=env(tmp_path), systemctl=Systemctl(tmp_path, code=5)) == 5
    assert "systemctl --user status claude-voice" in capsys.readouterr().err


def test_a_restart_that_cannot_note_why_still_restarts(tmp_path, monkeypatch, capsys):
    blocked = tmp_path / "a-file"
    blocked.write_text("", encoding="utf-8", newline="")
    monkeypatch.setattr(cli, "STATE_DIR", blocked)
    systemctl = Systemctl(tmp_path)
    assert main(["restart"], env=env(tmp_path), systemctl=systemctl) == 0
    assert len(systemctl.calls) == 1 and "health will say unplanned" in capsys.readouterr().err


def test_a_dry_run_restart_touches_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path)
    systemctl = Systemctl(tmp_path)
    assert main(["restart", "--dry-run"], env=env(tmp_path), systemctl=systemctl) == 0
    assert systemctl.calls == [] and not (tmp_path / restarts.REASON_FILE).exists()
    assert "would note a planned restart" in capsys.readouterr().out


def org_file(tmp_path, text):
    (tmp_path / "acme" / ".claude").mkdir(parents=True)
    (tmp_path / "acme" / ".claude" / "org.toml").write_text(text, encoding="utf-8", newline="")


ACME = '[programme]\ncode = "acme"\nname = "Acme"\n[roles.manager]\nsessions = ["acme"]\nsend_here = ["facts"]\n'


def test_org_check_warns_about_a_role_whose_session_is_not_running(tmp_path, capsys):
    org_file(tmp_path, ACME)
    code = main(["org", "check"], env=env(tmp_path, HOME=str(tmp_path)))
    assert code == 0
    assert "acme: role manager names session 'acme', which is not running" in capsys.readouterr().out


def test_org_check_never_reads_the_programme_file_of_the_checkout_the_suite_runs_in(tmp_path, monkeypatch, capsys):
    """A clone the bridge updates runs the suite in itself, next to its owner's own programme file,
    which git leaves out. That file must not change what a test sees."""
    from claude_voice import roles

    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    (checkout / ".claude").mkdir()
    (checkout / ".claude" / "org.toml").write_text("this is not toml [", encoding="utf-8", newline="")
    monkeypatch.setattr(roles, "__file__", str(checkout / "src" / "claude_voice" / "roles.py"))
    projects = tmp_path / "projects"
    org_file(projects, ACME)
    code = main(["org", "check"], env=env(projects, HOME=str(tmp_path)))
    assert code == 0, capsys.readouterr().out


def test_org_check_fails_on_a_file_it_cannot_use(tmp_path, capsys):
    org_file(tmp_path, '[programme]\nname = "no code"\n')
    assert main(["org", "check"], env=env(tmp_path, HOME=str(tmp_path))) == 1
    assert "code" in capsys.readouterr().out


def test_org_prints_the_chart_as_the_voice_hears_it(tmp_path, capsys):
    org_file(tmp_path, ACME)
    assert main(["org"], env=env(tmp_path, HOME=str(tmp_path))) == 0
    assert "Acme (acme): manager, acme, not running; send facts." in capsys.readouterr().out


def test_serve_starts_the_bridge_with_the_chosen_transport(tmp_path):
    serve = Recorder()
    code = main(["serve", "--transport", "stdio"], env=env(tmp_path), serve=serve)
    assert code == 0
    assert serve.configs[0].transport == "stdio"


def test_no_verb_means_serve_so_existing_service_files_keep_working(tmp_path):
    serve = Recorder()
    token = {"CLAUDE_VOICE_TOKEN": "x" * 32}
    main(["--transport", "http"], env=env(tmp_path, **token), serve=serve)
    assert serve.configs[0].transport == "http"


def signed_in():
    return True, "signed in to claude.ai"


def signed_out():
    return False, "Claude Code is not signed in"


def test_check_reports_a_usable_configuration_without_serving(tmp_path, capsys):
    serve = Recorder()
    code = main(["check"], env=env(tmp_path), serve=serve, login=signed_in)
    assert code == 0
    assert serve.configs == []
    assert capsys.readouterr().out.strip() == (f"claude-voice: ready to serve over stdio; projects under {tmp_path}")


def test_check_refuses_when_claude_code_is_not_signed_in_and_says_how_to_sign_in(tmp_path, capsys):
    code = main(["check"], env=env(tmp_path), serve=Recorder(), login=signed_out)
    assert code == 1
    err = capsys.readouterr().err
    assert "Claude Code is not signed in" in err and "/login" in err


def test_a_missing_project_folder_says_how_to_make_or_choose_one(tmp_path, capsys):
    missing = tmp_path / "nowhere"
    code = main(["check"], env={"CLAUDE_VOICE_ROOT": str(missing)}, serve=Recorder(), login=signed_in)
    assert code == 1
    err = capsys.readouterr().err
    assert f"mkdir -p {missing}" in err and "CLAUDE_VOICE_ROOT" in err


def test_a_short_or_missing_secret_says_how_to_make_one(tmp_path, capsys):
    main(["check", "--transport", "http"], env=env(tmp_path), serve=Recorder(), login=signed_in)
    assert "secrets.token_urlsafe(32)" in capsys.readouterr().err


def test_a_missing_secret_names_the_file_the_bridge_reads_it_from(tmp_path, capsys):
    """Inside a session the bridge started there is no secret in the environment, on purpose; the fix
    says where the bridge and the phone hook find it, so the failing line does not mislead."""
    import json

    main(["check", "--json", "--transport", "http"], env=env(tmp_path), serve=Recorder(), login=signed_in)
    secret = {c["name"]: c for c in json.loads(capsys.readouterr().out)["checks"]}["secret"]
    assert secret["ok"] is False
    assert "~/.config/claude-voice/env" in secret["fix"] and "phone hook" in secret["fix"]
    assert "a session the bridge starts" in secret["fix"]


def test_check_can_answer_in_json_for_an_assistant_doing_the_setup(tmp_path, capsys):
    import json

    code = main(["check", "--json", "--transport", "http"], env=env(tmp_path), serve=Recorder(), login=signed_out)
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and out["ready"] is False
    by_name = {c["name"]: c for c in out["checks"]}
    assert by_name["signed_in"]["ok"] is False and "/login" in by_name["signed_in"]["fix"]
    assert by_name["secret"]["ok"] is False
    assert by_name["project_root"]["ok"] is True
    assert by_name["public_address"]["ok"] is False and by_name["public_address"]["required"] is False


def test_help_lists_every_command(capsys):
    import pytest

    with pytest.raises(SystemExit):
        main(["--help"], env={}, serve=Recorder(), login=signed_in)
    out = capsys.readouterr().out
    assert all(name in out for name in COMMANDS)


def test_a_bad_configuration_is_one_line_and_exit_code_one(tmp_path, capsys):
    code = main(["check"], env=env(tmp_path, ANTHROPIC_API_KEY="sk-x"), serve=Recorder(), login=signed_in)
    assert code == 1
    err = capsys.readouterr().err.strip()
    assert err.startswith("claude-voice: ANTHROPIC_API_KEY is set")
    assert "\n" not in err


def test_the_typed_answer_is_read_from_a_real_terminal(monkeypatch):
    """A terminal can't seek, so it is opened once to read and once to write. The test uses a
    real pseudo-terminal, not a stand-in, because a stand-in hid exactly this."""
    if sys.platform == "win32":
        pytest.skip("no pseudo-terminals on Windows")
    import pty

    main_end, terminal_end = pty.openpty()
    try:
        monkeypatch.setattr(cli, "TERMINAL", os.ttyname(terminal_end))
        os.write(main_end, b"accept 3\n")
        assert cli._read_from_terminal("Type accept 3: ").strip() == "accept 3"
        # The terminal echoes the typed line as well, and one read can return the echo alone,
        # with the prompt still to come. So read until the prompt shows, or five seconds pass.
        shown, deadline = "", time.monotonic() + 5
        while "Type accept 3: " not in shown and select.select([main_end], [], [], deadline - time.monotonic())[0]:
            shown += os.read(main_end, 1024).decode()
        assert "Type accept 3: " in shown, shown
    finally:
        os.close(main_end)
        os.close(terminal_end)
