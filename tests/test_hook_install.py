"""The phone hook is installed only from the clone the owner's settings name (#618).

The hook runs as the owner on every tool call. These tests pin each refusal of
`claude-voice phone-hook install`, and that a refusal writes nothing and keeps no .bak.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from homes import point_home
from test_permissions import decision

from claude_voice import cli, hook_install, permissions, phone_hook

HOOK = Path("src/claude_voice/phone_hook.py")
BEFORE = '{"model": "opus"}\n'
no_links_on_windows = pytest.mark.skipif(sys.platform == "win32", reason="links need privileges on Windows")


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)


def clone(folder: Path) -> Path:
    """A main checkout on main, with the hook committed.

    The hook is written with LF and the clone stores it as written, as a checkout on main has
    it. On Windows, write_text alone writes CRLF and the system git config converts it when
    added. The check reads no system config, so it would see a change nobody made."""
    (folder / HOOK).parent.mkdir(parents=True)
    (folder / HOOK).write_text("# the hook\n", encoding="utf-8", newline="\n")
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "core.autocrlf", "false")
    git(folder, "add", HOOK.as_posix())
    git(folder, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "Add the hook")
    return folder


def configure(home: Path, value: str | None) -> None:
    """The bridge's settings file under `home`, naming `value` as the clone, or no clone."""
    config = home / hook_install.CONFIG
    config.parent.mkdir(parents=True, exist_ok=True)
    paths = "" if value is None else f"[paths]\nclaude_voice = {json.dumps(value)}\n"
    config.write_text(paths, encoding="utf-8", newline="")


@pytest.fixture
def home(tmp_path):
    """An owner's home with Claude Code settings in it, and a clone the settings name."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(BEFORE, encoding="utf-8", newline="")
    configure(home, str(clone(tmp_path / "claude-voice")))
    return home


def refused(home: Path, given: str | None = None) -> str:
    """Why the install was refused; it must have written nothing anywhere under tmp."""
    before = sorted(p for p in home.parent.rglob("*") if ".git" not in p.parts)
    with pytest.raises(hook_install.Refused) as why:
        hook_install.install(given, home)
    assert (home / ".claude" / "settings.json").read_text(encoding="utf-8") == BEFORE
    assert sorted(p for p in home.parent.rglob("*") if ".git" not in p.parts) == before  # no .bak, nothing new
    return str(why.value)


def written_command(settings: Path) -> str:
    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    return hooks["PreToolUse"][-1]["hooks"][0]["command"]


def test_the_hook_line_names_the_configured_clones_hook_never_the_running_file(home, tmp_path):
    assert hook_install.install(None, home) == home / ".claude" / "settings.json"
    configured = tmp_path / "claude-voice" / HOOK
    assert written_command(home / ".claude" / "settings.json") == shlex.join(["python3", "-I", "-S", str(configured)])
    assert str(Path(phone_hook.__file__).resolve()) != str(configured)
    assert json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))["model"] == "opus"


def test_a_tilde_in_the_settings_is_the_home_given_never_one_from_the_environment(home, tmp_path, monkeypatch):
    configure(home, "~/claude-voice")
    clone(home / "claude-voice")
    point_home(monkeypatch, tmp_path / "elsewhere")
    hook_install.install(None, home)
    assert str(home / "claude-voice" / HOOK) in written_command(home / ".claude" / "settings.json")


def test_the_phone_hook_is_installed_only_from_the_clone_the_settings_name(home):
    """An unset clone is refused, with no fallback to the copy the command runs from."""
    configure(home, None)
    assert "[paths] claude_voice is not set" in refused(home)


def test_a_clone_that_is_not_a_whole_path_is_refused(home):
    configure(home, "claude-voice")
    assert "not a whole path" in refused(home)


def test_the_phone_hook_is_installed_only_from_a_main_checkout(home, tmp_path):
    """A linked worktree, which a session may change, is refused, naming its main checkout."""
    main = tmp_path / "claude-voice"
    linked = tmp_path / "linked"
    git(main, "worktree", "add", "-q", "-b", "other", str(linked))
    configure(home, str(linked))
    said = refused(home)
    assert "linked worktree" in said and str(main) in said


def test_a_folder_that_is_not_a_git_checkout_is_refused(home, tmp_path):
    plain = tmp_path / "plain"
    (plain / HOOK).parent.mkdir(parents=True)
    (plain / HOOK).write_text("", encoding="utf-8", newline="")
    configure(home, str(plain))
    assert "not a git checkout" in refused(home)


def test_a_clone_named_with_dot_dot_is_refused(home, tmp_path):
    (tmp_path / "x").mkdir()
    configure(home, str(tmp_path / "x" / ".." / "claude-voice"))
    assert "does not lie inside" in refused(home)


@no_links_on_windows
def test_a_hook_that_is_a_link_is_refused(home, tmp_path):
    hook = tmp_path / "claude-voice" / HOOK
    (tmp_path / "other.py").write_text("", encoding="utf-8", newline="")
    hook.unlink()
    hook.symlink_to(tmp_path / "other.py")
    assert "does not lie inside" in refused(home)


@no_links_on_windows
def test_the_phone_hook_lies_in_the_clone_as_written_and_with_links_followed(home, tmp_path):
    """A hook whose folder links out of the clone is refused."""
    outside = tmp_path / "outside" / "claude_voice"
    outside.mkdir(parents=True)
    (outside / "phone_hook.py").write_text("", encoding="utf-8", newline="")
    package = tmp_path / "claude-voice" / "src" / "claude_voice"
    (package / "phone_hook.py").unlink()
    package.rmdir()
    package.symlink_to(outside)
    assert "does not lie inside" in refused(home)


def test_the_phone_hook_installed_is_a_plain_file_never_a_link(home, tmp_path):
    """A hook that is a folder, not a plain file, is refused."""
    hook = tmp_path / "claude-voice" / HOOK
    hook.unlink()
    hook.mkdir()
    assert "not a plain file" in refused(home)


def test_the_phone_hook_is_installed_only_from_a_clone_on_main(home, tmp_path):
    git(tmp_path / "claude-voice", "switch", "-q", "-c", "elsewhere")
    assert "not main" in refused(home)


def test_the_phone_hook_is_installed_only_as_it_is_committed(home, tmp_path):
    (tmp_path / "claude-voice" / HOOK).write_text("# changed\n", encoding="utf-8", newline="")
    assert "differs from what is committed" in refused(home)


def test_a_clean_clone_whose_hook_has_crlf_endings_is_installed(home, tmp_path):
    """A Windows clone checks the hook out with CRLF; that is not a change (#659)."""
    (tmp_path / "claude-voice" / HOOK).write_bytes(b"# the hook\r\n")
    assert hook_install.install(None, home) == home / ".claude" / "settings.json"


def test_a_real_change_is_refused_even_with_crlf_endings(home, tmp_path):
    (tmp_path / "claude-voice" / HOOK).write_bytes(b"# changed\r\n")
    said = refused(home)
    assert said == f"{tmp_path / 'claude-voice' / HOOK} differs from what is committed; restore it first"


def test_the_phone_hook_installed_has_a_committed_copy_to_match(home, tmp_path):
    """A hook HEAD no longer holds has no committed bytes to match, so it is refused."""
    folder = tmp_path / "claude-voice"
    git(folder, "rm", "-q", "--cached", HOOK.as_posix())
    git(folder, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "Untrack the hook")
    said = refused(home)
    assert said == f"{folder / HOOK} differs from what is committed; restore it first"


def committed_refusal(folder: Path) -> str:
    """Why the committed-copy check alone refuses `folder`'s hook.

    install() looks at links and folders earlier too; this check must not lean on that, since
    the hook can change between the two looks."""
    with pytest.raises(hook_install.Refused) as why:
        hook_install.committed_on_main(folder)
    return str(why.value)


@no_links_on_windows
def test_a_phone_hook_that_is_a_link_is_refused_before_it_is_read(home, tmp_path):
    """A link to a file with the committed bytes is still refused: what runs is the link's target."""
    folder = tmp_path / "claude-voice"
    target = folder / "src" / "elsewhere.py"
    target.write_bytes((folder / HOOK).read_bytes())
    (folder / HOOK).unlink()
    (folder / HOOK).symlink_to(target)
    said = committed_refusal(folder)
    assert said == f"{folder / HOOK} differs from what is committed; restore it first"


def test_a_phone_hook_that_cannot_be_read_is_refused(home, tmp_path):
    """A folder where the hook should be has no bytes to compare, so it is refused."""
    folder = tmp_path / "claude-voice"
    (folder / HOOK).unlink()
    (folder / HOOK).mkdir()
    said = committed_refusal(folder)
    assert said == f"{folder / HOOK} differs from what is committed; restore it first"


def test_the_phone_hook_goes_only_into_the_owner_s_settings_or_the_clone_s_local_settings(home):
    """The owner's own local settings have the right shape but are neither allowed file."""
    assert "is neither" in refused(home, "~/.claude/settings.local.json")


@pytest.mark.parametrize("given", ["{tmp}/settings.json", "~/.claude/x.json"])
def test_any_settings_file_but_the_two_allowed_is_refused(home, tmp_path, given):
    assert "is neither" in refused(home, given.format(tmp=tmp_path))


def test_a_settings_file_of_neither_shape_is_refused_before_anything_is_read(tmp_path):
    """No settings file and no clone: the refusal comes before either would be read."""
    assert "is neither" in refused_with_nothing(tmp_path / "home", str(tmp_path / "elsewhere.json"))


def refused_with_nothing(home: Path, given: str) -> str:
    with pytest.raises(hook_install.Refused) as why:
        hook_install.install(given, home)
    assert not home.exists()
    return str(why.value)


def test_the_clones_own_local_settings_are_allowed(home, tmp_path):
    local = tmp_path / "claude-voice" / ".claude" / "settings.local.json"
    assert hook_install.install(str(local), home) == local
    assert str(tmp_path / "claude-voice" / HOOK) in written_command(local)


def test_the_hook_s_own_file_never_installs_itself(tmp_path, monkeypatch):
    """Its --install writes nothing and names the command that checks the clone."""
    settings = tmp_path / "settings.json"
    monkeypatch.setattr("sys.argv", ["phone_hook", "--install", str(settings)])
    with pytest.raises(SystemExit) as stopped:
        phone_hook.main()
    assert "claude-voice phone-hook install" in str(stopped.value)
    assert not settings.exists()


def test_the_command_says_why_it_refused_and_that_nothing_was_written(home, capsys):
    configure(home, None)
    assert cli.phone_hook_command(None, home) == 1
    assert "Nothing was written" in capsys.readouterr().err


def test_the_command_installs_from_the_configured_clone(home, capsys, monkeypatch):
    monkeypatch.setattr(hook_install, "owner_home", lambda: home)  # never the real owner's home
    assert cli.main(["phone-hook", "install"]) == 0
    assert f"Installed the phone hook in {home / '.claude' / 'settings.json'}" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform == "win32", reason="the owner-path rules are POSIX paths")
def test_the_bridges_settings_file_stays_refused_to_sessions():
    """The install trusts [paths] claude_voice, so no session may write it."""
    home = Path("/home/someone")
    rules = permissions.for_folder(permissions.load(), home / "code" / "repo", home=home, uid=1000)
    assert decision(rules, "tee ~/.config/claude-voice/config.toml") == "refused"
    assert decision(rules, f"cp x {home}/.config/claude-voice/config.toml") == "refused"
