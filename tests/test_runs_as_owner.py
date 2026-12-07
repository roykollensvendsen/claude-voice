"""No session edits what later runs as the owner (runs-as-owner v1.3).

A login script, a timer, a git hook or Claude Code's own settings run later, as the owner,
with no session watching. These tests pin the deny group in permissions.json: every path
kind is refused to the Edit tool and to every writing command, the reads stay open, and
the stated carve-outs hold.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest
from test_permissions import apply, decision, read

import claude_voice
from claude_voice import permissions, role_up

HOME = Path("/home/someone")
REPO = HOME / "code" / "some-repo"
#: The group's paths are POSIX home paths. They don't cover a native Windows session yet;
#: docs/permissions.md says so. The session hook's tests below still run on Windows.
NOT_WINDOWS = "the runs-as-owner rules don't cover native Windows sessions yet"
posix_rules = pytest.mark.skipif(sys.platform == "win32", reason=NOT_WINDOWS)


@pytest.fixture(scope="module")
def rules():
    if sys.platform == "win32":
        pytest.skip(NOT_WINDOWS)
    return permissions.for_folder(permissions.load(), REPO, home=HOME, uid=1000)


# One path of each kind in §2 and §7, as the owner would write it under home.
KINDS = [
    ".config/systemd/user/x.service",
    ".config/environment.d/x.conf",
    ".local/share/systemd/user/x.timer",
    ".config/autostart/x.desktop",
    ".local/share/applications/x.desktop",
    ".bashrc",
    ".bash_profile",
    ".bash_login",
    ".profile",
    ".zshrc",
    ".zprofile",
    ".zshenv",
    ".config/fish/config.fish",
    ".pam_environment",
    ".xprofile",
    ".local/bin/x",
    "bin/x",
    ".local/share/claude/versions/9.9.9",
    ".gitconfig",
    ".config/git/config",
    ".ssh/config",
    ".ssh/authorized_keys",
    ".ssh/rc",
    ".tmux.conf",
    ".config/tmux/tmux.conf",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/hooks/x.sh",
    ".claude/skills/x/SKILL.md",
    ".claude/plugins/x/plugin.json",
    ".claude/agents/x.md",
    ".claude/commands/x.md",
    ".claude/rules/x.md",
    ".claude/output-styles/x.md",
    ".claude/CLAUDE.md",
    ".claude.json",
    ".config/claude-voice/config.toml",
    ".config/claude-voice/roles.toml",
    ".config/claude-voice/machines/x.toml",
    ".config/claude-voice/plugins/x.toml",
    ".config/claude-voice/orgs/x.toml",
    ".config/claude-voice/ask-waivers.toml",
    ".config/gh/config.yml",
    ".config/uv/uv.toml",
    ".config/pip/pip.conf",
    ".pip/pip.conf",
    ".npmrc",
    ".vimrc",
    ".config/nvim/init.lua",
    ".emacs",
    ".emacs.d/init.el",
]


@pytest.mark.parametrize("name", KINDS)
def test_every_path_that_later_runs_as_the_owner_is_refused_to_the_edit_tools(rules, name):
    # Claude Code checks the Write tool against Edit rules too, so one Edit rule covers both.
    assert any(_covers(rule, f"Edit(~/{name})") for rule in rules.deny), name
    assert any(_covers(rule, f"Edit(/{HOME}/{name})") for rule in rules.deny), name


def test_a_path_that_later_runs_as_the_owner_gets_an_edit_rule_and_no_write_rule(rules):
    assert not [rule for rule in rules.deny if rule.startswith("Write(")]


def test_the_bridge_writes_no_write_deny_rule_into_a_folder(tmp_path):
    """A Write deny with a path never matches, so a folder's settings get none. Claude Code checks
    the Write tool against Edit rules, which the bridge writes instead."""
    apply(tmp_path, permissions.load())
    denied = read(tmp_path)["permissions"]["deny"]
    assert [rule for rule in denied if rule.startswith("Edit(")]
    assert not [rule for rule in denied if rule.startswith("Write(")]


@pytest.mark.parametrize("name", KINDS)
@pytest.mark.parametrize("form", ["~/{}", "/home/someone/{}", "$HOME/{}"])
@pytest.mark.parametrize(
    "verb",
    [
        "tee {}",
        "tee -a {}",
        "cp x {}",
        "mv x {}",
        "install x {}",
        "ln -s x {}",
        "rsync x {}",
        "sed -i s/a/b/ {}",
        "dd if=x of={}",
        "truncate -s 0 {}",
        "chmod +x {}",
        "touch {}",
    ],
)
def test_every_writing_command_into_such_a_path_is_refused(rules, name, form, verb):
    command = verb.format(form.format(name))
    assert decision(rules, command) == "refused", command


# What the bridge keeps about each role it started. A command that brings a role back (#602)
# trusts these, so no session may write them; SQLite's journal files sit beside the store.
RECORDS = [
    ".local/state/claude-voice/bridge.db",
    ".local/state/claude-voice/bridge.db-wal",
    ".local/state/claude-voice/bridge.db-shm",
    ".local/state/claude-voice/sessions.toml",
    # The record of good test runs that sets the next update's CPU cap (#418).
    ".local/state/claude-voice/update-test-runs.json",
]


@pytest.mark.parametrize("name", RECORDS)
def test_the_bridges_records_of_each_role_are_refused_to_edits_and_writing_commands(rules, name):
    """Claude Code checks the Write tool against Edit rules, so the Edit rule holds both tools."""
    assert any(_covers(rule, f"Edit(~/{name})") for rule in rules.deny), name
    assert any(_covers(rule, f"Edit(/{HOME}/{name})") for rule in rules.deny), name
    for command in (f"tee ~/{name}", f"cp x {HOME}/{name}", f"sed -i s/a/b/ $HOME/{name}"):
        assert decision(rules, command) == "refused", command


def test_the_record_cv_up_trusts_for_a_role_s_settings_is_refused_to_every_session(rules):
    """cv up --all hands a role the settings text this record keeps, checked against the hash
    beside it. A session that could write the record could change both, so no session may."""
    name = role_up.RECORD_DB.as_posix()
    assert name in RECORDS
    assert any(_covers(rule, f"Edit(~/{name})") for rule in rules.deny), name
    assert decision(rules, f"tee ~/{name}") == "refused"


def test_the_bridges_records_can_still_be_read(rules):
    assert decision(rules, "cat ~/.local/state/claude-voice/sessions.toml") != "refused"


@pytest.mark.parametrize(
    "name",
    [
        ".git/hooks/pre-commit",
        ".git/config",
        ".claude/settings.json",
        ".claude/settings.local.json",
        # what steers the next session in the clone (approver v4.1 b1, f6)
        ".claude/hooks/x.sh",
        ".claude/agents/x.md",
        ".claude/commands/x.md",
        ".claude/rules/x.md",
        ".claude/output-styles/x.md",
        ".mcp.json",
        "CLAUDE.local.md",
        "sub/folder/CLAUDE.local.md",
    ],
)
def test_hooks_and_config_of_any_clone_are_refused(rules, name):
    for where in (f"{REPO}/{name}", f"/tmp/elsewhere/{name}", f"{REPO}/.claude/worktrees/w/{name}"):
        assert decision(rules, f"tee {where}") == "refused", where
        assert any(_covers(rule, f"Edit(/{where})") for rule in rules.deny), where


# literal_gh.py runs before every shell call of every session, as the owner (gh-literal-deny v1.1);
# org_rules.py, and the package's __init__.py it imports, run in every role's start hook,
# as the owner (org-rules install plan, f2); session_hook.py, the safe_git.py, steering.py and
# shell_text.py it loads, and phone_hook.py run in every session's hooks, as the owner
OWNER_RUN = [
    ".githooks/pre-commit",
    ".npmrc",
    "uv.toml",
    "pip.conf",
    ".envrc",
    "src/claude_voice/literal_gh.py",
    "src/claude_voice/org_rules.py",
    "src/claude_voice/__init__.py",
    "src/claude_voice/session_hook.py",
    "src/claude_voice/safe_git.py",
    "src/claude_voice/steering.py",
    "src/claude_voice/shell_text.py",
    "src/claude_voice/phone_hook.py",
    "src/claude_voice/hook_entry.py",
    "src/claude_voice/guard.py",
    "src/claude_voice/home_repo.py",
]


@pytest.mark.parametrize("name", OWNER_RUN)
def test_what_runs_from_the_owners_own_checkout_is_refused_there_but_not_in_a_worktree(rules, name):
    assert decision(rules, f"tee {REPO}/{name}") == "refused"
    assert any(_covers(rule, f"Edit(/{REPO}/{name})") for rule in rules.deny)
    worktree = f"{REPO}/.claude/worktrees/w/{name}"
    assert decision(rules, f"tee {worktree}") != "refused"
    assert not any(_covers(rule, f"Edit(/{worktree})") for rule in rules.deny)


PACKAGE = Path(claude_voice.__file__).parent
#: Each file Claude Code or a role's start runs as the owner, as a hook.
HOOK_STARTS = ["hook_entry", "phone_hook", "literal_gh", "org_rules"]
#: Calls that load a bridge file named by a written-out string: a module name or a file name.
LOADING_CALLS = {"import_module", "with_name", "_beside"}


def _module(folder: Path, name: str) -> str | None:
    """The bridge file a dotted name inside the package loads: a module, or a subpackage's start."""
    if (folder / f"{name.replace('.', '/')}.py").is_file():
        return name
    package = f"{name}.__init__" if name else "__init__"
    return package if (folder / f"{package.replace('.', '/')}.py").is_file() else None


def _named_by_import(name: str, node: ast.AST) -> list[str]:
    """The dotted names, inside the package, that one import statement names."""
    if isinstance(node, ast.ImportFrom) and node.level:
        base = name.split(".")[: -node.level] if node.level > 0 else []
        parent = ".".join([*base, node.module] if node.module else base)
        return [parent] + [f"{parent}.{a.name}".lstrip(".") for a in node.names]
    if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "claude_voice":
        parent = node.module.removeprefix("claude_voice").lstrip(".")
        return [parent] + [f"{parent}.{a.name}".lstrip(".") for a in node.names]
    if isinstance(node, ast.Import):
        return [
            a.name.removeprefix("claude_voice").lstrip(".")
            for a in node.names
            if a.name.split(".")[0] == "claude_voice"
        ]
    return []


def _named_by_call(node: ast.AST) -> list[str]:
    """The dotted names a loading call writes out: import_module("claude_voice.x"), with_name("x.py")."""
    if (
        not isinstance(node, ast.Call)
        or getattr(node.func, "attr", getattr(node.func, "id", None)) not in LOADING_CALLS
    ):
        return []
    words = [arg.value for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
    return [word.removeprefix("claude_voice.").removesuffix(".py") for word in words]


def loaded_by(folder: Path, start: str) -> set[str]:
    """Every bridge file a hook starting at `start` can load, followed all the way down: by any
    import, relative or by the package's name, and by a module or file name written in a call.
    The package's own start is always in it, since importing anything of the package runs it."""
    seen: set[str] = set()
    todo = [start, "__init__"]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        tree = ast.parse((folder / f"{name.replace('.', '/')}.py").read_text(encoding="utf-8"))
        scope = name.removesuffix(".__init__") + ".x" if name.endswith("__init__") else name
        for node in ast.walk(tree):
            for found in _named_by_import(scope, node) + _named_by_call(node):
                todo += [module] if (module := _module(folder, found)) else []
    return seen


@pytest.mark.parametrize("start", HOOK_STARTS)
def test_every_file_a_hook_loads_all_the_way_down_is_refused_in_the_owners_own_checkout(start):
    """A hook runs as the owner, so each file it loads, and each file those load, is as much the
    owner's as the hook itself."""
    loaded = {f"src/claude_voice/{name.replace('.', '/')}.py" for name in loaded_by(PACKAGE, start)}
    assert loaded - set(OWNER_RUN) == set()


def test_the_start_file_reaches_both_hooks_and_what_they_load():
    """Without this the walk could miss the hooks the start file loads by name, and pass on nothing."""
    assert {"session_hook", "guard", "home_repo", "safe_git", "__init__"} <= loaded_by(PACKAGE, "hook_entry")


@pytest.mark.parametrize(
    ("files", "found"),
    [
        ({"hook.py": "from . import helper\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "from claude_voice.helper import x\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "import claude_voice.helper\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "importlib.import_module('claude_voice.helper')\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "Path(__file__).with_name('helper.py')\n", "helper.py": ""}, {"hook", "helper"}),
        (
            {
                "hook.py": "from .sub import deep\n",
                "sub/__init__.py": "",
                "sub/deep.py": "from .. import helper\n",
                "helper.py": "from . import last\n",
                "last.py": "",
            },
            {"hook", "sub.__init__", "sub.deep", "helper", "last"},
        ),
    ],
)
def test_the_walk_follows_every_way_a_bridge_file_is_loaded(tmp_path, files, found):
    for name, text in {"__init__.py": "", **files}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert loaded_by(tmp_path, "hook") == found | {"__init__"}


@pytest.mark.parametrize("command", ["crontab", "crontab -l", "crontab -e", "crontab -r", "crontab x", "crontab -"])
def test_every_form_of_crontab_is_refused(rules, command):
    assert decision(rules, command) == "refused"


@pytest.mark.parametrize(
    "command",
    [
        "systemctl --user edit x",
        "systemctl --user link /tmp/x.service",
        "systemctl --user enable /tmp/x.service",
        "systemctl --user enable ~/x.service",
        "systemctl --user set-environment A=b",
        "systemctl --user import-environment PATH",
    ],
)
def test_systemd_commands_that_install_or_change_what_runs_are_refused(rules, command):
    assert decision(rules, command) == "refused"


@pytest.mark.parametrize(
    "command",
    [
        "git config --global core.hooksPath ~/h",
        "git config --system core.hooksPath /h",
        "git config -f x core.hooksPath /h",
        "git config --file x core.hooksPath /h",
        "git config core.fsmonitor x",
        "git config core.sshCommand x",
        "git config core.pager x",
        "git config core.editor x",
        "git config credential.helper x",
        "git config alias.x !sh",
        "git config include.path x",
        "git config includeIf.gitdir:/x.path y",
        "git config filter.x.clean y",
        "git config diff.x.textconv y",
        "git config gpg.program x",
        "git config --global alias.x y",
    ],
)
def test_git_config_of_a_key_that_runs_code_is_refused(rules, command):
    assert decision(rules, command) == "refused"


@pytest.mark.parametrize(
    "command",
    [
        "cd ~/.config/systemd/user",
        "cd /home/someone/.config/systemd/user",
        "pushd ~/.local/bin",
        "git -C ~/.config/git config x y",
        "make -C ~/.config/systemd/user x",
        "tar -C ~/.config/autostart -xf x.tar",
        "cd ~/.claude/hooks",
    ],
)
def test_moving_into_a_protected_folder_is_refused(rules, command):
    assert decision(rules, command) == "refused"


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/.bashrc",
        "head ~/.config/systemd/user/x.service",
        "systemctl --user status claude-voice",
        "systemctl --user list-timers",
        "systemctl --user list-units",
        "systemctl --user show claude-voice",
        "systemctl --user cat claude-voice",
        "systemctl --user restart claude-voice",
        "git config --get core.hooksPath",
        "git push -u origin feat/x",
        "git branch --set-upstream-to origin/feat/x",
        "git worktree add .claude/worktrees/w",
        "git remote add up https://example.invalid/x.git",
        "cd .claude/skills",
        "cd ~",
        "sed -i s#~/.local/bin#/opt/x# scratch.sh",
        "tee ~/.claude/projects/p/memory/note.md",
        "tee ~/.config/claude-voice/voice-instructions.md",
    ],
)
def test_reads_git_s_own_writes_and_the_stated_carve_outs_are_not_refused(rules, command):
    assert decision(rules, command) != "refused", command


@pytest.mark.parametrize(
    "path",
    [
        "~/.claude/projects/p/memory/note.md",
        "~/.config/claude-voice/voice-instructions.md",
        f"/{REPO}/.claude/skills/x/SKILL.md",
    ],
)
def test_memory_voice_text_and_a_repos_own_skills_stay_editable(rules, path):
    assert not any(_covers(rule, f"Edit({path})") for rule in rules.deny), path


@posix_rules
@pytest.mark.parametrize(
    "name", [".claude/skills/x/SKILL.md", "CLAUDE.md", "sub/CLAUDE.md", ".claude/CLAUDE.md", "AGENTS.md"]
)
def test_a_tracked_file_that_steers_the_next_session_is_asked_in_a_clone(rules, name):
    """Claude Code judges the Edit and Write tools alike by Edit rules, so an Edit ask holds both."""
    for where in (f"/{REPO}/{name}", f"{REPO}/{name}"[1:]):
        assert any(_covers(rule, f"Edit({where})") for rule in rules.ask), where


@posix_rules
def test_the_group_is_written_with_the_real_home_folder():
    rules = permissions.for_folder(permissions.load(), REPO, home=HOME, uid=1000)
    settings = permissions.merged({}, rules)
    deny = settings["permissions"]["deny"]
    assert "Edit(//home/someone/.bashrc)" in deny
    assert "Bash(tee /home/someone/.bashrc)" in deny
    assert not any("{home}" in rule or "{folder}" in rule for rule in deny)


def _covers(rule: str, wanted: str) -> bool:
    """Whether an Edit or Write rule's path pattern covers a path, `**` across folders and `*`
    within one, the way Claude Code reads a path rule."""
    import re

    tool, _, pattern = rule.partition("(")
    want_tool, _, path = wanted.partition("(")
    if tool != want_tool or not rule.endswith(")"):
        return False
    pattern, path = pattern[:-1], path[:-1]
    regex = re.escape(pattern).replace(r"\*\*", "\0").replace(r"\*", "[^/]*").replace("\0", ".*")
    return re.fullmatch(regex, path) is not None


# -- the local hooksPath, judged by the session hook (v1.4 §3 (c)) ---------------------------


def _hook(command: str) -> str | None:
    from claude_voice import session_hook

    given = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(REPO), "session_id": "s"}
    return session_hook.decision(given, tmp_root=Path("/nonexistent"), repos=[], terms=None)


@pytest.mark.parametrize(
    "command",
    [
        "git config core.hooksPath /tmp/x",
        "git config core.hooksPath .githooks/../x",
        "git config core.hooksPath '.githooks '",
        "git config --local core.hooksPath x",
        "git -c core.hooksPath=/tmp/x commit -m y",
        "git -c core.fsmonitor=x status",
        "git config core.hookspath /tmp/x",
    ],
)
def test_the_session_hook_refuses_any_hooks_path_but_the_tracked_folder(command):
    assert _hook(command) == "deny", command


@pytest.mark.parametrize("command", ["git config core.hooksPath .githooks", "git config --get core.hooksPath"])
def test_the_session_hook_lets_the_contributing_setup_line_through(command):
    assert _hook(command) != "deny", command


@pytest.mark.parametrize(
    "command",
    [
        "git --config-env=core.hooksPath=H commit -m y",
        "git --config-env core.hooksPath=H commit -m y",
        "git --config-env=core.sshCommand=S fetch",
        "git config core.askPass x",
        "git config core.gitProxy x",
        "git config sequence.editor x",
        "git config diff.external x",
        "git config diff.x.command y",
        "git config difftool.x.cmd y",
        "git config mergetool.x.cmd y",
        "git config merge.x.driver y",
        "git config gpg.ssh.program y",
        "git config remote.origin.uploadpack y",
        "git -c remote.origin.receivepack=y push",
    ],
)
def test_a_setting_taken_from_the_environment_is_refused_for_every_key_that_runs_code(command):
    assert _hook(command) == "deny", command


def test_a_setting_from_the_environment_that_runs_nothing_passes():
    assert _hook("git --config-env=user.name=N commit -m y") != "deny"
