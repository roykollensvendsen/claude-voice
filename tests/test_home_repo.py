"""A builder stays in its own repository (sessions-live-where-they-work v1.1, c3 to c5).

The guard refuses a builder's gh or git command that names another repository, or runs
outside the builder's own folder. The repositories and folders here are made up.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest

from claude_voice import guard, home_repo, roles

UPSTREAM = "acme/bridge"
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the folders here are POSIX paths")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "bridge-clone"
    (folder / ".worktrees" / "task").mkdir(parents=True)
    return folder


def said(command: str, home: Path, cwd: Path | None = None) -> str | None:
    return home_repo.refusal(command, UPSTREAM, str(home), str(cwd or home))


# -- what stays home ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git -C .worktrees/task log --oneline -3",
        "gh pr view 12",
        "gh pr view 12 --repo acme/bridge",
        "gh pr view 12 -R ACME/Bridge.git",
        "gh pr view 12 --repo=https://github.com/acme/bridge/",
        "gh api repos/acme/bridge/pulls/12",
        "gh api repos/{owner}/{repo}/pulls",
        "git fetch origin",
        "git ls-remote https://github.com/acme/bridge.git",
        "uv run pytest -q",
        "cd .worktrees/task && gh pr checks 12",
    ],
)
def test_a_builders_own_repository_and_folder_pass(home, command):
    assert said(command, home) is None


def test_a_command_with_no_gh_or_git_is_left_alone(home, tmp_path):
    assert said("ls /elsewhere && cat $HOME/x", home, cwd=tmp_path) is None


# -- what is refused ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "gh pr view 1 -R other/repo",
        "gh pr diff 1 -Rother/repo",
        "gh pr list --repo other/repo",
        "gh pr list --repo=other/repo",
    ],
)
def test_a_builders_gh_with_another_repository_after_its_repo_flag_is_refused(home, command):
    assert "other/repo" in said(command, home)


def test_a_repo_flag_with_no_value_is_refused(home):
    assert said("gh pr list --repo", home)


def test_a_builders_gh_with_another_repository_in_gh_repo_is_refused(home):
    assert said("GH_REPO=other/repo gh pr list", home)
    assert said("env GH_REPO=other/repo gh pr list", home)
    assert said("GH_REPO=acme/bridge gh pr list", home) is None


@pytest.mark.parametrize(
    "sets", ["export GH_REPO=other/repo", "GH_REPO=other/repo", "declare -x GH_REPO=other/repo", "export GH_REPO="]
)
def test_a_gh_repo_set_for_later_commands_names_the_builders_own_repository(home, sets):
    assert said(f"{sets}; gh pr list", home)
    assert said("export GH_REPO=acme/bridge; gh pr list", home) is None


@pytest.mark.parametrize(
    "sets",
    [
        "export GIT_DIR=/elsewhere/.git",
        "GIT_WORK_TREE=/elsewhere",
        "declare -x GIT_DIR=/elsewhere/.git",
        "typeset -x GIT_WORK_TREE=/elsewhere",
        "export GIT_DIR=../other/.git",
    ],
)
def test_a_git_dir_or_work_tree_set_for_later_commands_lies_inside_the_builders_folder(home, sets):
    assert "outside" in (said(f"{sets}; git status", home) or "")
    assert said("export GIT_DIR=.git GIT_WORK_TREE=.; git status", home) is None


@pytest.mark.parametrize("path", ["repos/other/repo/pulls", "/repos/other/repo/contents/x"])
def test_a_builders_gh_api_call_to_another_repositorys_path_is_refused(home, path):
    assert "other/repo" in said(f"gh api {path}", home)


def test_a_builders_gh_with_a_link_to_another_repository_is_refused(home):
    assert said("gh pr view https://github.com/other/repo/pull/3", home)
    assert said("gh issue view github.com/other/repo/issues/3", home)


@pytest.mark.parametrize("verb", ["clone", "view", "fork"])
def test_a_builders_gh_repo_clone_view_or_fork_of_another_repository_is_refused(home, verb):
    assert said(f"gh repo {verb} other/repo", home)
    assert said(f"gh repo {verb} acme/bridge", home) is None


@pytest.mark.parametrize("command", ["gh search code token", "gh api graphql -f query=x", "gh api /graphql"])
def test_gh_search_and_gh_api_graphql_are_refused_to_a_builder(home, command):
    assert "more than one repository" in said(command, home)


@pytest.mark.parametrize(
    "command",
    ["gh pr list -R $REPO", "gh pr list -R $(cat r)", "eval gh pr list", "gh pr list -R `cat r`", "git -C $X log"],
)
def test_a_gh_or_git_line_whose_repository_cannot_be_read_is_refused(home, command):
    assert "fill in" in said(command, home)


def test_a_variable_beside_a_plain_git_commit_is_left_alone(home):
    assert said('git commit -m "costs $5"', home) is None


def test_a_builders_gh_run_outside_its_own_folder_is_refused(home, tmp_path):
    assert said("gh pr list", home, cwd=tmp_path)
    assert said(f"cd {shlex.quote(str(tmp_path))} && gh pr list", home)  # quoted, as a shell needs a \ to be
    assert said("cd .. && gh pr list", home)


@pytest.mark.parametrize("move", ["cd", "cd -", "cd -P {away}", "cd {away} more", "pushd {away}", "popd"])
def test_a_change_of_folder_the_guard_cannot_follow_is_refused(home, tmp_path, move):
    line = move.format(away=shlex.quote(str(tmp_path))) + " && gh pr list"
    assert "cannot follow" in (said(line, home) or "")


def test_a_cd_to_a_folder_that_is_not_there_is_refused(home, tmp_path):
    # the cd fails, so the shell stays outside while the guard would think it inside
    line = f"cd {shlex.quote(str(home / 'missing'))}; gh pr list"
    assert "not there" in (said(line, home, cwd=tmp_path) or "")


@pytest.mark.parametrize("wrapper", ["command", "builtin"])
def test_a_cd_behind_a_wrapper_is_followed(home, tmp_path, wrapper):
    assert said(f"{wrapper} cd {shlex.quote(str(tmp_path))} && gh pr list", home)


@pytest.mark.parametrize(
    "line",
    [
        "{{ cd {away}; }} && gh pr list",
        "! cd {away}; gh pr list",
        "if cd {away}; then gh pr list; fi",
        "if true; then cd {away}; fi; gh pr list",
        "if false; then true; else cd {away}; fi; gh pr list",
        "if false; then true; elif cd {away}; then gh pr list; fi",
        "while cd {away}; do gh pr list; break; done",
        "until cd {away}; do true; done; gh pr list",
        "time cd {away}; gh pr list",
        "time -p cd {away}; gh pr list",
    ],
)
def test_a_cd_behind_a_shell_keyword_is_followed(home, tmp_path, line):
    assert said(line.format(away=shlex.quote(str(tmp_path))), home)


@pytest.mark.parametrize("keyword", ["then", "do", "else", "{", "!", "time"])
def test_a_command_behind_a_shell_keyword_is_read_as_the_command_itself(home, keyword):
    assert said(f"if true; {keyword} gh pr list -R other/repo; fi", home)


def test_a_plain_cd_behind_a_shell_keyword_inside_the_folder_still_passes(home):
    assert said("if cd .worktrees/task; then gh pr list; fi", home) is None


@pytest.mark.parametrize(
    "line",
    [
        "for i in 1 2; do true; cd {away}; done; gh pr list",
        "while true; do true; cd {away}; break; done; gh pr list",
        "if false; then true; cd {away}; fi; gh pr list",
        "case x in x) true; cd {away};; esac; gh pr list",
        "{{ true; cd {away}; }}; gh pr list",
        "f() {{ true; cd {away}; }}; f; f; gh pr list",
        # a cd right behind a case pattern, a loop's head or inside brackets within one
        "case x in x) cd {away};; esac; gh pr list",
        "case x in y) true;; x) cd {away};; esac; gh pr list",
        "for i in 1 2; do cd {away}; done; gh pr list",
        "select i in 1; do cd {away}; break; done; gh pr list",
        "for i in 1; do (cd {away}; gh pr list); done",
        "(case x in x) cd {away};; esac; gh pr list)",
    ],
)
def test_a_cd_inside_a_loop_branch_or_group_is_refused(home, tmp_path, line):
    # the shell may run such a cd more than once, or not at all, so the guard cannot tell where it ends
    assert "cannot follow" in (said(line.format(away=shlex.quote(str(tmp_path))), home) or "")
    assert said("for i in 1 2; do git status; done; cd .worktrees/task && gh pr list", home) is None


def test_a_cd_a_branch_skips_or_a_loop_repeats_cannot_let_a_command_out(home, tmp_path):
    # the guard used to follow each cd once: here the shell ends outside while the guard thought it inside
    skipped = f"if false; then true; cd {shlex.quote(str(home))}; fi; gh pr list"
    assert said(skipped, home, cwd=tmp_path)
    repeated = "for i in 1 2 3; do true; cd ..; done; gh pr list"
    assert said(repeated, home, cwd=home / ".worktrees" / "task")


@pytest.mark.parametrize("move", ["cd $AWAY", "cd ~other", "cd `echo x`", 'cd "$(echo x)"', "cd .worktrees/$T"])
def test_a_cd_whose_folder_the_shell_fills_in_is_refused(home, move):
    # folders named as the words are written, so only the shell's filling in can tell them apart
    for name in ("$AWAY", ".worktrees/$T"):  # a folder named ~other upsets the test cleanup
        (home / name).mkdir(parents=True, exist_ok=True)
    # git status names no repository, so only the cd decides where it runs
    assert said(f"{move} && git status", home)


@pytest.mark.parametrize("sets", ["CDPATH={away} cd .worktrees", "export CDPATH={away}; cd .worktrees"])
def test_a_line_that_sets_where_cd_looks_is_refused(home, tmp_path, sets):
    line = sets.format(away=shlex.quote(str(tmp_path))) + " && gh pr list"
    assert "CDPATH" in (said(line, home) or "")


@pytest.mark.parametrize("line", ["(cd {home}); gh pr list", "(cd {home}) && git status"])
def test_a_cd_inside_parentheses_holds_only_until_they_close(home, tmp_path, line):
    # the shell starts outside, and the cd inside ( ) never moves it
    assert said(line.format(home=shlex.quote(str(home))), home, cwd=tmp_path)


def test_a_cd_inside_parentheses_moves_the_commands_beside_it(home, tmp_path):
    assert said(f"(cd {shlex.quote(str(tmp_path))} && gh pr list)", home)


@pytest.mark.parametrize("line", ["cd {home} | true; gh pr list", "cd {home} & gh pr list"])
def test_a_cd_in_a_pipe_or_background_part_does_not_move_the_guard(home, tmp_path, line):
    # each runs in a shell of its own, so the next command still runs outside
    assert said(line.format(home=shlex.quote(str(home))), home, cwd=tmp_path)


def test_one_plain_cd_inside_the_folder_still_passes(home):
    assert said("cd .worktrees/task && gh pr list", home) is None


@posix_only
def test_a_link_inside_the_folder_to_somewhere_else_counts_as_outside(home, tmp_path):
    away = tmp_path / "away"
    away.mkdir()
    (home / "out").symlink_to(away, target_is_directory=True)
    assert said("cd out && gh pr list", home)
    assert said("git -C out log", home)


@pytest.mark.parametrize("command", ["git -C /elsewhere log", "git -C ../other status", "git -C ~ status"])
def test_a_builders_git_run_outside_its_own_folder_is_refused(home, command):
    assert "outside" in said(command, home)


@pytest.mark.parametrize(
    "command",
    [
        "git clone https://github.com/other/repo",
        "git fetch git@github.com:other/repo.git main",
        "git ls-remote https://gitlab.com/x/y",
        "git pull https://github.com/other/repo main",
    ],
)
def test_a_builders_clone_or_fetch_of_another_repository_is_refused(home, command):
    assert said(command, home)


@pytest.mark.parametrize(
    "command",
    [
        "git --git-dir=/elsewhere/.git log",
        "git --git-dir /elsewhere/.git log",
        "git --work-tree=/elsewhere status",
        "GIT_DIR=/elsewhere/.git git log",
        "git --git-dir=$OTHER log",
    ],
)
def test_a_builders_git_dir_or_work_tree_outside_its_own_folder_is_refused(home, command):
    assert said(command, home)
    assert said("git --git-dir=.git --work-tree=. status", home) is None


@pytest.mark.parametrize(
    "command",
    [
        "git remote add other https://github.com/other/repo",
        "git remote set-url origin git@github.com:other/repo.git",
        'git remote add other "$URL"',
    ],
)
def test_a_builders_remote_pointed_at_another_repository_is_refused(home, command):
    assert said(command, home)
    assert said("git remote add upstream https://github.com/acme/bridge.git", home) is None


def test_a_refusal_says_where_the_question_goes(home):
    reason = said("gh pr view 1 -R other/repo", home)
    assert "one message to your programme's manager" in reason
    assert "the repository, what is needed, and why" in reason


def test_a_line_the_guard_cannot_split_is_refused(home):
    assert said('gh pr view "1', home)


# -- task folders -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "git worktree add .worktrees/fix-x -b fix/x origin/main",
        "git worktree add -b fix/x .worktrees/fix-x origin/main",
        "git -C .worktrees worktree add new-task -b fix/y",
    ],
)
def test_a_new_worktree_inside_the_folders_own_worktrees_folder_passes(home, command):
    assert said(command, home) is None


@pytest.mark.parametrize(
    "target",
    ["../x", ".worktrees/../../x", "/elsewhere/x", "worktrees/x", ".worktrees", ".worktrees/", "~/x"],
)
def test_a_builders_new_worktree_lies_inside_its_own_worktrees_folder(home, target):
    assert ".worktrees/<task>" in said(f"git worktree add {target} -b fix/x", home)


def test_a_worktree_add_with_no_folder_is_refused(home):
    assert said("git worktree add -b fix/x", home)


@posix_only
def test_a_worktrees_folder_linked_to_somewhere_else_is_refused(tmp_path):
    folder = tmp_path / "clone"
    away = tmp_path / "away"
    folder.mkdir()
    away.mkdir()
    (folder / ".worktrees").symlink_to(away, target_is_directory=True)
    assert said("git worktree add .worktrees/fix-x -b fix/x", folder)


# -- who is held to it --------------------------------------------------------------------


def hook(role: dict) -> list[str]:
    settings = json.loads(roles.guard_settings(role) or "{}")
    return shlex.split(settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"])


def test_a_role_with_the_guard_is_held_to_its_own_folder_and_repository(home):
    words = hook({"guard": True, "upstream": UPSTREAM, "folder": str(home)})
    assert words[words.index("--stay-in") + 1] == str(home)
    assert "--stay-in" not in hook({"upstream": UPSTREAM, "folder": str(home), "settings": "x.json"})


def run_guard(home: Path, command: str, stay_in: str | None) -> dict:
    hook_input = {"tool_name": "Bash", "cwd": str(home), "tool_input": {"command": command}}
    return guard.answer(hook_input, UPSTREAM, merges=True, stay_in=stay_in)


def test_only_a_role_that_keeps_to_its_own_folder_is_held_to_its_own_repository(home):
    """A reviewer or the manager reads across repositories; a builder is refused."""
    assert run_guard(home, "gh pr diff 1 -R other/repo", None) == {}
    out = run_guard(home, "gh pr diff 1 -R other/repo", str(home))["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "other/repo" in out["permissionDecisionReason"]
