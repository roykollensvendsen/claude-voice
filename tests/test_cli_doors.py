"""The command line's smaller doors, where a wrong answer would mislead the owner: whether
Claude Code is signed in, a page secret that is missing, a plugin that did not start, and
settings that cannot be read. Every test runs with stand-ins and a home folder of its own, so
nothing reaches Claude Code, a plugin, the owner's files or a running bridge."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_voice import accepted, cli, permissions, plugin_tools, plugins, settings_edit
from claude_voice.config import PluginSpec

SPEC = PluginSpec(name="fuel", command="fuel-mcp", args=[], cwd="/x", tools=["fuel_price"])


def _answered(stdout: str):
    def run(*args, **kwargs):
        return SimpleNamespace(stdout=stdout)

    return run


def _fails(*args, **kwargs):
    raise OSError("no such program")


@pytest.mark.parametrize(
    ("found", "run", "said"),
    [
        (None, _answered("{}"), (False, "Claude Code was not found")),
        ("/x/claude", _fails, (False, "Claude Code did not say whether it is signed in")),
        ("/x/claude", _answered("not json"), (False, "Claude Code did not say whether it is signed in")),
        ("/x/claude", _answered('{"loggedIn": false}'), (False, "Claude Code is not signed in")),
        (
            "/x/claude",
            _answered('{"loggedIn": true, "authMethod": "claude.ai"}'),
            (True, "Claude Code is signed in (claude.ai)"),
        ),
        ("/x/claude", _answered('{"loggedIn": true}'), (True, "Claude Code is signed in (unknown method)")),
    ],
)
def test_claude_code_is_called_signed_in_only_when_it_says_so_itself(monkeypatch, found, run, said):
    monkeypatch.setattr(cli.procs, "claude", lambda: found)
    monkeypatch.setattr(subprocess, "run", run)
    assert cli.claude_code_login() == said


def test_an_allowed_api_key_counts_as_signed_in_without_asking_claude_code(tmp_path):
    def never(*args, **kwargs):
        raise AssertionError("Claude Code was asked")

    settings = tmp_path / "config.toml"
    settings.write_text("", encoding="utf-8")
    env = {
        "HOME": str(tmp_path),
        "CLAUDE_VOICE_CONFIG": str(settings),
        "CLAUDE_VOICE_ROOT": str(tmp_path),
        "ANTHROPIC_API_KEY": "k",
        "CLAUDE_VOICE_ALLOW_API_KEY": "1",
    }
    _, found = cli.checks(env, "stdio", never, env_file=cli._env_file_unread)
    signed_in = next(c for c in found if c["name"] == "signed_in")
    assert (signed_in["ok"], signed_in["detail"]) == (True, "Claude Code uses the API key")


def test_a_configuration_error_naming_no_known_setting_is_the_configuration_check():
    assert cli._config_check_name("the [paths] table is not a table") == "configuration"


def test_a_missing_page_secret_is_named_and_fails_the_status(tmp_path, capsys):
    assert cli.page_secret_command("status", {"HOME": str(tmp_path)}) == 1
    said = capsys.readouterr().out
    assert said.strip() and "in place" not in said


def test_a_plugin_that_did_not_start_is_never_approved(monkeypatch, capsys):
    approved = []
    monkeypatch.setattr("builtins.input", lambda prompt: "fuel")
    monkeypatch.setattr(plugins, "Plugin", lambda spec, client: SimpleNamespace(listing=lambda: {}))
    monkeypatch.setattr(plugins, "approve", lambda *args, **kwargs: approved.append(args))
    assert cli._approve(SPEC) == 1
    assert approved == []
    assert "did not start, so nothing was approved" in capsys.readouterr().out


def test_revoking_with_no_plugin_named_says_how(capsys):
    assert cli._revoke(None) == 1
    assert "plugins revoke garage" in capsys.readouterr().err


def test_a_plugins_tools_from_its_manifest_are_said_line_by_line(monkeypatch, capsys):
    monkeypatch.setattr(settings_edit, "files", lambda env: ("settings", "approvals", None))
    monkeypatch.setattr(plugin_tools, "from_manifest", lambda *args, **kwargs: ["fuel: tools fuel_price", "done"])
    options = SimpleNamespace(values=[], from_manifest=True)
    assert cli._tools_command("fuel", options, {}) == 0
    assert capsys.readouterr().out == "fuel: tools fuel_price\ndone\n"


def test_a_platform_that_cannot_be_read_fails_the_repos_check(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_platform", lambda env: "claude-voice: the profile cannot be read")
    assert cli.repos_command(True, {}) == 1
    assert capsys.readouterr().err == "claude-voice: the profile cannot be read\n"


def _unreadable(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("this is = = not toml", encoding="utf-8")
    return {"HOME": str(tmp_path), "CLAUDE_VOICE_CONFIG": str(path), "CLAUDE_VOICE_ROOT": str(tmp_path)}


@pytest.mark.parametrize(
    "command",
    [
        lambda env: cli.plugins_command("list", None, env),
        lambda env: cli.hook_check_command([], env),
        lambda env: cli.permissions_command([], False, env),
        lambda env: cli.shipped_command([], env),
        lambda env: cli.org_command("show", env),
        lambda env: cli.agent_command("serve", env),
    ],
    ids=["plugins list", "hook check", "permissions", "shipped", "org", "agent"],
)
def test_settings_that_cannot_be_read_fail_each_command_in_one_line(tmp_path, capsys, command):
    assert command(_unreadable(tmp_path)) == 1
    said = capsys.readouterr().err
    assert said.startswith("claude-voice: ") and said.count("\n") == 1


def test_an_approved_machine_is_told_how_to_refuse_its_voice_only_confirms(monkeypatch, capsys):
    monkeypatch.setattr(cli, "machines_command", lambda action, name, env: 0)
    monkeypatch.setattr(permissions, "reapply_note", lambda machine, command: f"{machine}: run permissions")
    assert cli._machines(SimpleNamespace(action="approve", name="laptop", values=[]), {}) == 0
    assert capsys.readouterr().out == "laptop: run permissions\n"


def test_an_accept_whose_record_finds_a_file_changed_accepts_nothing(tmp_path, monkeypatch, capsys):
    shown = tmp_path / "settings.json"
    shown.write_text("{}", encoding="utf-8")

    def changed(files):
        raise accepted.Changed(f"{shown} changed while it was recorded")

    monkeypatch.setattr(accepted, "accept", changed)
    assert cli._record_accept([SimpleNamespace(path=Path(shown), body=b"{}")]) == 1
    assert "changed while it was recorded" in capsys.readouterr().err
