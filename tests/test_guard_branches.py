"""The push guard's branches mode (sessions-live-where-they-work v1.4).

A builder's own branch goes to origin with no box. Every other push is refused, never asked:
one to main, master, origin's default branch or a batch branch, one that is forced, deletes or
pushes many refs, and one that does not go to the role's own repository.
"""

import io
import json
import subprocess

import pytest

from claude_voice import guard

UPSTREAM = "roykollensvendsen/claude-voice"
OWNERS = f"https://github.com/{UPSTREAM}"
FORK = "git@github.com:someone/claude-voice.git"


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)


def clone(tmp_path, origin=OWNERS, default="main"):
    """A clone whose origin pushes to `origin`, on a branch feat/x, with origin's default branch
    known as `default` (None for a clone that does not know it), and a tag v1."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x")
    git(tmp_path, "remote", "add", "origin", origin)
    git(tmp_path, "branch", "trunk")
    git(tmp_path, "branch", "integration/b13")
    git(tmp_path, "tag", "v1")
    git(tmp_path, "switch", "-q", "-c", "feat/x")
    if default is not None:
        git(tmp_path, "update-ref", f"refs/remotes/origin/{default}", "HEAD")
        git(tmp_path, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{default}")
    return tmp_path


def judge(folder, command):
    hook = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(folder)}
    out = guard.answer(hook, UPSTREAM, branches=True)
    return out["hookSpecificOutput"]["permissionDecision"] if out else None


def reason(folder, command):
    hook = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(folder)}
    return guard.answer(hook, UPSTREAM, branches=True)["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize(
    "command",
    [
        "git push origin feat/x",
        "git push -u origin feat/x",
        "git push --set-upstream --quiet origin feat/x",
        "git push -v origin feat/x",
        "git push origin HEAD:refs/heads/feat/x",
        "git push origin feat/x:refs/heads/feat/y",
        "git push origin refs/heads/feat/x",
        "cd THERE && git push origin feat/x",
    ],
)
def test_a_builder_s_own_branch_goes_to_origin_with_no_box(tmp_path, command):
    folder = clone(tmp_path)
    assert judge(folder, command.replace("THERE", folder.as_posix())) is None


@pytest.mark.parametrize("command", ["git push origin HEAD:feat/y", "git push origin feat/x:feat/y"])
def test_a_destination_is_written_in_full_after_a_colon(tmp_path, command):
    """Without refs/heads/ git picks the kind of ref from the source, so only the full form goes."""
    assert judge(clone(tmp_path), command) == "deny"


def test_a_bare_branch_is_refused_while_origin_has_a_push_refspec_of_its_own(tmp_path):
    """git sends a bare branch where remote.origin.push maps it, which may be main."""
    folder = clone(tmp_path)
    git(folder, "config", "remote.origin.push", "refs/heads/feat/x:refs/heads/main")
    assert judge(folder, "git push origin feat/x") == "deny"
    assert judge(folder, "git push origin feat/x:refs/heads/feat/x") is None


@pytest.mark.parametrize(
    "command",
    [
        "git push origin main",
        "git push origin master",
        "git push origin HEAD:main",
        "git push origin feat/x:main",
        "git push origin feat/x:refs/heads/master",
        "git push origin integration/b13",
        "git push origin feat/x:integration/b13",
        "git push -u origin feat/x main",
    ],
)
def test_main_master_and_batch_branches_are_never_pushed(tmp_path, command):
    assert judge(clone(tmp_path), command) == "deny"


def test_origin_s_default_branch_is_never_pushed_whatever_its_name(tmp_path):
    folder = clone(tmp_path, default="trunk")
    assert judge(folder, "git push origin trunk") == "deny"
    assert judge(folder, "git push origin feat/x:trunk") == "deny"
    assert judge(folder, "git push origin feat/x") is None


def test_a_clone_that_does_not_know_origin_s_default_branch_pushes_nothing(tmp_path):
    assert judge(clone(tmp_path, default=None), "git push origin feat/x") == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git push -f origin feat/x",
        "git push -uf origin feat/x",
        "git push --force origin feat/x",
        "git push --force-with-lease origin feat/x",
        "git push --force-with-lease=feat/x:0123abc origin feat/x",
        "git push --force-if-includes origin feat/x",
        "git push origin +feat/x",
        "git push origin +feat/x:feat/x",
        "git push origin feat/x +HEAD:feat/y",
    ],
)
def test_a_forced_push_is_refused_in_any_spelling(tmp_path, command):
    assert judge(clone(tmp_path), command) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git push --delete origin feat/x",
        "git push -d origin feat/x",
        "git push origin :feat/x",
        "git push origin feat/x :feat/y",
        "git push --mirror origin",
        "git push --all origin",
        "git push --tags origin",
        "git push --prune origin feat/x",
        "git push origin 'refs/heads/*:refs/heads/*'",
    ],
)
def test_a_push_that_deletes_or_pushes_many_refs_is_refused(tmp_path, command):
    assert judge(clone(tmp_path), command) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git push origin v1",
        "git push origin refs/tags/v1",
        "git push origin HEAD:refs/tags/v2",
        "git push origin feat/x:refs/notes/x",
        "git push origin no-such-branch",
        "git push origin HEAD~1:feat/y",
    ],
)
def test_only_a_branch_of_this_clone_reaches_a_branch_of_origin(tmp_path, command):
    """The refusal comes from this check and names it, never from the guard failing on the way."""
    folder = clone(tmp_path)
    assert judge(folder, command) == "deny"
    assert "is not a branch of this clone" in reason(folder, command)


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push origin",
        f"git push {OWNERS} feat/x",
        "git push upstream feat/x",
        "git push origin feat/x 2>&1",
        "sh -c 'git push origin feat/x'",
        "make && git push origin feat/x",
        "git -c remote.origin.pushurl=x push origin feat/x",
    ],
)
def test_any_other_push_is_refused_not_asked(tmp_path, command):
    folder = clone(tmp_path)
    git(folder, "remote", "add", "upstream", OWNERS)
    assert judge(folder, command) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git push --forc origin feat/x",
        "git push --dry-run origin feat/x",
        "git push -o ci.skip origin feat/x",
        "git push --repo=origin feat/x",
        f"git push --repo={OWNERS} feat/x",
        "git push --receive-pack=x origin feat/x",
        "git push --exec=x origin feat/x",
        "git push --no-verify origin feat/x",
        "git -c core.sshCommand=x push origin feat/x",
        "git -C . push origin feat/x",
        "git --git-dir=.git push origin feat/x",
        "git --work-tree=. push origin feat/x",
        "git --exec-path=/x push origin feat/x",
        "git --config-env=core.sshCommand=X push origin feat/x",
    ],
)
def test_a_push_option_or_git_option_outside_the_few_is_refused(tmp_path, command):
    assert judge(clone(tmp_path), command) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "GIT_DIR=/elsewhere git push -u origin feat/x",
        "GIT_DIR=/elsewhere/.git git push origin feat/x",
        "env GIT_DIR=/elsewhere git push origin feat/x",
        "export GIT_DIR=/elsewhere; git push origin feat/x",
        "GIT_WORK_TREE=/elsewhere git push origin feat/x",
        "git --git-dir /elsewhere push origin feat/x",
    ],
)
def test_a_push_through_another_clone_s_git_folder_is_refused(tmp_path, command):
    """Another clone's origin may lead anywhere, so naming its folder refuses the push."""
    assert judge(clone(tmp_path), command) == "deny"


def test_a_clone_whose_origin_is_not_the_role_s_repository_pushes_nothing(tmp_path):
    assert judge(clone(tmp_path, origin=FORK), "git push origin feat/x") == "deny"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("remote.origin.pushurl", FORK),
        (f"url.{FORK}.pushInsteadOf", OWNERS),
        (f"url.{FORK}.insteadOf", OWNERS),
    ],
)
def test_origin_is_judged_by_where_its_pushes_really_go(tmp_path, key, value):
    """A push address, or a rewrite of the address, that leads elsewhere refuses the push."""
    folder = clone(tmp_path)
    git(folder, "config", key, value)
    assert judge(folder, "git push origin feat/x") == "deny"


def test_a_push_from_another_clone_is_judged_by_that_clone(tmp_path):
    here, there = clone(tmp_path / "here", origin=FORK), clone(tmp_path / "there")
    assert judge(here, f"cd {there.as_posix()} && git push origin feat/x") is None
    assert judge(here, f"cd {there.as_posix()} && git push origin main") == "deny"
    assert judge(there, f"cd {here.as_posix()} && git push origin feat/x") == "deny"


def test_the_guard_s_command_line_turns_branches_mode_on(tmp_path, monkeypatch, capsys):
    folder = clone(tmp_path)
    hook = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}, "cwd": str(folder)}
    monkeypatch.setattr("sys.argv", ["guard", "--upstream", UPSTREAM, "--push-mode", "branches"])
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(hook)))
    assert guard.main() == 0
    assert '"deny"' in capsys.readouterr().out
    hook["tool_input"]["command"] = "git push origin feat/x"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(hook)))
    assert guard.main() == 0
    assert capsys.readouterr().out == ""
