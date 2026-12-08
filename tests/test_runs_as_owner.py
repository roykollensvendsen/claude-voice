"""No session edits what later runs as the owner (runs-as-owner v1.3).

A login script, a timer, a git hook or Claude Code's own settings run later, as the owner,
with no session watching. These tests pin the deny group in permissions.json: every path
kind is refused to the Edit tool and to every writing command, the reads stay open, and
the stated carve-outs hold.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest
from test_permissions import apply, decision, read

import claude_voice
from claude_voice import permissions, role_up, updater

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import load_closure  # noqa: E402 - scripts/ is not a package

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


#: What runs from the owner's own checkout, read from the one list the rules are written from,
#: so this test and the rules can never disagree. A folder's ** stands for one file in it.
OWNER_RUN = [
    path.replace("**", "pre-commit")
    for path in json.loads(Path(permissions.__file__).with_name("permissions.json").read_text(encoding="utf-8"))[
        "what later runs as the owner"
    ]["own checkout"]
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
#: Who notices when an allowed call changes: this test, since each allowance names its line.
NOTICED = "this test fails when the call moves or changes form, and the architect reviews the new line"
#: Each load in a hook file that the walk cannot read but has been checked by hand. A target is a
#: system program (program:) or a file already refused in the owner's checkout; never other code.
ALLOWED = {
    ("phone_hook", "_main_pid"): {
        "at": "phone_hook.py:374",
        "form": "a child process, its command built from a list",
        "target": "program:systemctl",
        "why": "asks systemd for the bridge's main process id, with an environment built in the hook",
        "noticed_by": NOTICED,
    },
    ("hook_entry", "_guard"): {
        "at": "hook_entry.py:112",
        "form": "a folder added to sys.path",
        "target": "src/claude_voice/guard.py",
        "why": "adds the start file's own source folder in front, checked for a link or a linked "
        "worktree before anything loads; the guard is used only when it loaded from that same folder",
        "noticed_by": NOTICED,
    },
    ("session_hook", "self_check"): {
        "at": "session_hook.py:1071",
        "form": "a child process, its command passed in",
        "target": "src/claude_voice/hook_entry.py",
        "why": "the doctor runs the written session hook once, whose start file is a start of this walk",
        "noticed_by": NOTICED,
    },
    ("session_hook", "_names_a_term"): {
        "at": "session_hook.py:338",
        "form": "a child process, its command built from a list",
        "target": "program:grep",
        "why": "runs grep -c -F on the terms file and reads only the count",
        "noticed_by": NOTICED,
    },
    ("safe_git", "run"): {
        "at": "safe_git.py:169",
        "form": "a child process, its command built from a list",
        "target": "program:git",
        "why": "runs git, skipped where a repository's own settings name a program",
        "noticed_by": NOTICED,
    },
    ("safe_git", "program_named"): {
        "at": "safe_git.py:131",
        "form": "a child process, its command built from a list",
        "target": "program:git",
        "why": "asks git only for the names of a repository's own settings, with no input and a time limit",
        "noticed_by": NOTICED,
    },
}


def loaded_by(folder: Path, start: str) -> set[str]:
    """Every bridge file a hook starting at `start` can load, followed all the way down. The
    package's own start is always in it, since importing anything of the package runs it."""
    return load_closure.closure(folder, [start], ALLOWED if folder == PACKAGE else {}).seen


@pytest.mark.parametrize("start", HOOK_STARTS)
def test_every_file_a_hook_loads_all_the_way_down_is_refused_in_the_owners_own_checkout(start):
    """A hook runs as the owner, so each file it loads, and each file those load, is as much the
    owner's as the hook itself."""
    loaded = {f"src/claude_voice/{name.replace('.', '/')}.py" for name in loaded_by(PACKAGE, start)}
    assert loaded - set(OWNER_RUN) == set()


def test_the_walk_over_the_hooks_reads_every_load_and_uses_every_allowance():
    """A load the walk cannot read is never passed over, and an allowance that no longer matches
    a child process is dropped rather than kept as a hole for the next one."""
    assert load_closure.closure(PACKAGE, HOOK_STARTS, ALLOWED).problems == []


def test_each_allowance_names_its_line_and_covers_only_a_program_or_an_owner_run_file():
    """An allowance that hid other bridge code would leave that code open to sessions; such a
    file belongs in the owner-run list instead."""
    used = load_closure.closure(PACKAGE, HOOK_STARTS, ALLOWED).used
    for (module, function), allowance in ALLOWED.items():
        assert allowance["at"] == f"{module}.py:{used[(module, function)]}", (module, function)
        assert all(allowance[key] for key in ("form", "why", "noticed_by")), (module, function)
        target = allowance["target"]
        assert target.startswith("program:") or target in OWNER_RUN, (module, function)


def test_the_start_file_reaches_both_hooks_and_what_they_load():
    """Without this the walk could miss the hooks the start file loads by name, and pass on nothing."""
    assert {"session_hook", "guard", "home_repo", "safe_git", "__init__"} <= loaded_by(PACKAGE, "hook_entry")


def _read_real(name: str) -> str:
    return (PACKAGE / f"{name.replace('.', '/')}.py").read_text(encoding="utf-8")


def test_the_update_checks_the_same_files_the_walk_finds_from_the_start_file():
    """The update reads its list of hook files from the new version's code with a smaller reader;
    on the bridge's own code it must find what the full walk finds, both hooks' files included."""
    present = {path.stem for path in PACKAGE.glob("*.py")}
    found = updater.hook_files(_read_real, present, "hook_entry")
    assert sorted(found) == sorted(loaded_by(PACKAGE, "hook_entry"))
    assert {"session_hook", "guard", "home_repo", "crash_line", "__init__"} <= set(found)


def test_the_update_s_list_picks_up_a_file_a_hook_starts_to_load():
    """A load added to any file on the way is followed, with nothing else to change."""
    present = {path.stem for path in PACKAGE.glob("*.py")} | {"added", "deeper"}
    added = {
        "guard": _read_real("guard") + "\nfrom claude_voice import added\n",
        "added": "from . import deeper\n",
        "deeper": "",
    }
    found = updater.hook_files(lambda name: added[name] if name in added else _read_real(name), present, "hook_entry")
    assert {"added", "deeper"} <= set(found)


#: Everything the session hook loads, besides the package start the walk always counts: its three
#: helpers, and the one crash writer it loads only when it refuses because it failed.
SESSION_HOOK_LOADS = {"session_hook", "safe_git", "shell_text", "steering", "crash_line"}


def test_the_session_hook_loads_exactly_its_three_helpers_and_they_use_the_standard_library_only():
    """Run as a hook the session hook has no package, so it loads these by path from its own
    folder; anything more would be found through the import path instead. The crash writer is
    loaded the same way, and is checked the same way."""
    # __init__ is left out only because the walk adds a package's __init__ for any file under it.
    # The session hook path never runs it: test_hook_entry's
    # test_the_session_hook_loads_its_helpers_by_path_and_registers_none is the proof at run time.
    assert loaded_by(PACKAGE, "session_hook") - {"__init__"} == SESSION_HOOK_LOADS
    for name in SESSION_HOOK_LOADS - {"session_hook"}:
        tree = ast.parse((PACKAGE / f"{name}.py").read_text(encoding="utf-8"))
        roots = {
            alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
        }
        roots |= {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert roots <= set(sys.stdlib_module_names) | {"__future__"}, (name, roots)


def _package(folder: Path, files: dict[str, str]) -> Path:
    for name, text in {"__init__.py": "", **files}.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8", newline="")
    return folder


@pytest.mark.parametrize(
    ("files", "found"),
    [
        ({"hook.py": "from . import helper\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "from claude_voice.helper import x\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "from claude_voice import helper\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "import claude_voice.helper\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "importlib.import_module('claude_voice.helper')\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "Path(__file__).with_name('helper.py')\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "def f():\n    from . import helper\n", "helper.py": ""}, {"hook", "helper"}),
        (
            {"hook.py": "try:\n    from . import helper\nexcept ImportError:\n    pass\n", "helper.py": ""},
            {"hook", "helper"},
        ),
        ({"hook.py": "if TYPE_CHECKING:\n    from . import helper\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "if sys.platform == 'win32':\n    from . import helper\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "__import__('claude_voice.helper')\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "importlib.__import__('claude_voice.helper')\n", "helper.py": ""}, {"hook", "helper"}),
        (
            {"hook.py": "s = spec_from_file_location('h', 'helper.py')\nmodule_from_spec(s)\n", "helper.py": ""},
            {"hook", "helper"},
        ),
        ({"hook.py": "SourceFileLoader('h', 'helper.py').load_module()\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "runpy.run_path('helper.py')\n", "helper.py": ""}, {"hook", "helper"}),
        ({"hook.py": "runpy.run_module('claude_voice.helper')\n", "helper.py": ""}, {"hook", "helper"}),
        (
            {"hook.py": "subprocess.run([sys.executable, '-m', 'claude_voice.helper'])\n", "helper.py": ""},
            {"hook", "helper"},
        ),
        (
            {
                "hook.py": "subprocess.Popen([sys.executable, str(Path(__file__).with_name('helper.py'))])\n",
                "helper.py": "",
            },
            {"hook", "helper"},
        ),
        (
            {"hook.py": "subprocess.run(['git', 'status'])\n", "helper.py": "from . import last\n", "last.py": ""},
            {"hook"},
        ),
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
    walk = load_closure.closure(_package(tmp_path, files), ["hook"])
    assert (walk.seen, walk.problems) == (found | {"__init__"}, [])


def _problems(folder: Path, text: str) -> list[str]:
    return load_closure.closure(_package(folder, {"hook.py": text, "helper.py": ""}), ["hook"]).problems


@pytest.mark.parametrize(
    "text",
    [
        "importlib.import_module(name)\n",
        "importlib.import_module('claude_voice.' + name)\n",
        "__import__(f'claude_voice.{name}')\n",
        "spec_from_file_location('h', Path(__file__).parent / name)\n",
        "SourceFileLoader('h', where)\n",
        "runpy.run_path(where)\n",
        "runpy.run_module(name)\n",
    ],
)
def test_a_load_the_walk_cannot_read_fails_the_walk(tmp_path, text):
    assert [p for p in _problems(tmp_path, text) if "hook.py:1: a load the walk cannot read" in p]


@pytest.mark.parametrize(
    "text", ["exec(Path('helper.py').read_text())\n", "eval(text)\n", "compile(text, 'h', 'exec')\n"]
)
def test_text_run_as_code_fails_the_walk(tmp_path, text):
    assert [p for p in _problems(tmp_path, text) if "runs text the walk cannot read" in p]


def test_text_run_as_code_leaves_a_pattern_compiled_by_re_alone(tmp_path):
    assert _problems(tmp_path, "re.compile('x')\n") == []


@pytest.mark.parametrize(
    "text",
    [
        "subprocess.run(command)\n",
        "subprocess.Popen([sys.executable, where])\n",
        "os.system(line)\n",
        "os.execv(a, b)\n",
    ],
)
def test_a_child_process_the_walk_cannot_read_fails_the_walk(tmp_path, text):
    assert _problems(tmp_path, text) == ["hook.py:1: a child process the walk cannot read, in the module"]


def test_a_child_python_started_on_text_fails_the_walk(tmp_path):
    problems = _problems(tmp_path, "subprocess.run([sys.executable, '-c', 'import claude_voice'])\n")
    assert problems == ["hook.py:1: a child Python runs text the walk cannot read"]


@pytest.mark.parametrize("text", ["Path(__file__).with_suffix('.py')\n", "name + '.py'\n"])
def test_a_file_name_built_at_run_time_fails_the_walk(tmp_path, text):
    assert _problems(tmp_path, text) == ["hook.py:1: a file name built at run time"]


@pytest.mark.parametrize(
    "text",
    [
        "importlib.import_module('claude_voice.gone')\n",
        "Path(__file__).with_name('gone.py')\n",
        "from .gone import x\n",
        "from claude_voice.gone import x\n",
    ],
)
def test_a_load_naming_no_bridge_file_fails_the_walk(tmp_path, text):
    assert [p for p in _problems(tmp_path, text) if "no bridge file" in p]


@pytest.mark.parametrize(
    "text",
    ["from subprocess import run\n", "import subprocess as sp\n", "from os import system\n", "from os import execv\n"],
)
def test_a_process_call_imported_under_another_name_fails_the_walk(tmp_path, text):
    assert [p for p in _problems(tmp_path, text) if "imported under another name" in p]


@pytest.mark.parametrize("loader", sorted(load_closure.CALLED_LOADERS))
def test_a_loader_imported_under_another_name_fails_the_walk(tmp_path, loader):
    problems = _problems(tmp_path, f"from somewhere import {loader} as other\n")
    assert f"hook.py:1: {loader} imported under another name" in problems


@pytest.mark.parametrize("loader", sorted(load_closure.CALLED_LOADERS))
@pytest.mark.parametrize("form", ["other = {}\n", "other = somewhere.{}\n", "partial({}, 'x')\n", "[{}][0]('x')\n"])
def test_a_loader_taken_as_a_value_fails_the_walk(tmp_path, loader, form):
    problems = _problems(tmp_path, form.format(loader))
    assert f"hook.py:1: {loader} taken as a value, not called" in problems


def test_a_loader_called_by_its_own_name_or_imported_as_itself_is_not_taken_as_a_value(tmp_path):
    text = "from importlib import import_module as import_module\nimport_module('claude_voice.helper')\n"
    assert _problems(tmp_path, text + "pattern = re.compile\n") == []


@pytest.mark.parametrize(
    "text",
    [
        *(f"import {module}\n" for module in sorted(load_closure.UNREAD_MODULES)),
        *(f"from {module} import x\n" for module in sorted(load_closure.UNREAD_MODULES)),
        *(f"importlib.import_module('{module}')\n" for module in sorted(load_closure.UNREAD_MODULES)),
        *(f"from somewhere import {loader}\n" for loader in sorted(load_closure.UNREAD_LOADERS)),
        *(f"somewhere.{loader}('x')\n" for loader in sorted(load_closure.UNREAD_LOADERS)),
    ],
)
def test_a_loader_the_walk_never_reads_fails_the_walk(tmp_path, text):
    assert [p for p in _problems(tmp_path, text) if p.startswith("hook.py:1: ") and "cannot read" in p]


@pytest.mark.parametrize(
    "text",
    [
        "getattr(subprocess, 'run')(x)\n",
        "getattr(os, 'execv')(a, b)\n",
        "getattr(importlib, 'import_module')(x)\n",
        "getattr(builtins, '__import__')(x)\n",
        "vars(runpy)['run_path'](x)\n",
        "subprocess.__dict__['Popen'](x)\n",
    ],
)
def test_a_loader_looked_up_by_name_fails_the_walk(tmp_path, text):
    assert [p for p in _problems(tmp_path, text) if "looked up by name" in p]


def test_a_plain_lookup_by_name_is_not_taken_for_a_loader(tmp_path):
    assert _problems(tmp_path, "getattr(os, 'sep')\nvars(x)['run']\ngetattr(thing, 'run')\n") == []


@pytest.mark.parametrize(
    "text",
    [
        "sys.path.insert(0, where)\n",
        "sys.path.append(str(Path(__file__).parent))\n",
        "sys.path.extend([where])\n",
        "site.addsitedir(where)\n",
        "subprocess.run(['git'], env={'PYTHONPATH': where})\n",
        "os.environ['PYTHONPATH'] = where\n",
    ],
)
def test_a_path_added_at_run_time_that_the_walk_cannot_resolve_fails_the_walk(tmp_path, text):
    assert [p for p in _problems(tmp_path, text) if "a folder added to the import path" in p]


def test_the_packages_own_source_folder_added_to_the_path_is_resolved(tmp_path):
    text = "sys.path.insert(0, str(Path(__file__).resolve().parent.parent))\nfrom claude_voice import helper\n"
    walk = load_closure.closure(_package(tmp_path, {"hook.py": text, "helper.py": ""}), ["hook"])
    assert (walk.seen, walk.problems) == ({"hook", "helper", "__init__"}, [])


def test_an_allowance_that_matches_no_child_process_fails_the_walk(tmp_path):
    folder = _package(tmp_path, {"hook.py": ""})
    assert load_closure.closure(folder, ["hook"], {("hook", "gone"): "why"}).problems == [
        "hook.gone: an allowance that matches nothing"
    ]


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
