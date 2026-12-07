"""Merged branches and their worktrees are cleaned up by a checked script; unmerged work never is."""

import importlib.util
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).parent.parent


@pytest.fixture(scope="module")
def cleaner():
    """The script, loaded by path: scripts/ is not a package."""
    spec = importlib.util.spec_from_file_location("clean_merged", ROOT / "scripts/clean_merged.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["clean_merged"] = module  # a dataclass looks its module up while it is made
    spec.loader.exec_module(module)
    return module


def _git(repo, *args):
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


CLAUDE = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"


def _commit(repo, name, text="x\n", *, by_claude=True):
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", f"add {name}", *(["-m", CLAUDE] if by_claude else []))


@pytest.fixture
def repo(tmp_path):
    """A repository whose main holds a rebase-merged feat/done; feat/open is not merged."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "base.txt")
    _git(repo, "checkout", "-q", "-b", "feat/done")
    _commit(repo, "done.txt")
    _git(repo, "checkout", "-q", "-b", "feat/open", "main")
    _commit(repo, "open.txt")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "meanwhile.txt")  # main moved on, so the pick below is a new commit
    _git(repo, "cherry-pick", "feat/done")  # a rebase merge: same change, new commit
    assert _git(repo, "rev-parse", "main~0") != _git(repo, "rev-parse", "feat/done")
    return repo


@pytest.fixture
def never(tmp_path):
    path = tmp_path / "never-touch-branches.txt"
    path.write_text("# the owner's own branches\n", encoding="utf-8")
    return path


def _branches(repo):
    return set(_git(repo, "branch", "--format=%(refname:short)").split())


def _run(cleaner, repo, never, *extra, cwds=()):
    return cleaner.main(
        ["--repo", str(repo), "--base", "main", "--never-touch", str(never), *extra], cwds=lambda: list(cwds)
    )


def test_a_branch_whose_every_commit_is_on_the_base_is_deleted(cleaner, repo, never, capsys):
    assert _run(cleaner, repo, never, "--apply") == 0
    assert "feat/done" not in _branches(repo)
    assert "delete branch feat/done" in capsys.readouterr().out


def test_git_branch_d_refuses_a_rebase_merged_branch(repo):
    """Why the script deletes with a compare-and-delete, not `git branch -d`: a rebase merge puts
    new commits on main, so the branch is never an ancestor of it, and -d refuses every one."""
    refused = subprocess.run(["git", "branch", "-d", "feat/done"], cwd=repo, capture_output=True, text=True)
    assert refused.returncode != 0 and "not fully merged" in refused.stderr


def test_a_branch_that_moved_since_it_was_judged_is_not_deleted(cleaner, repo):
    judged = _git(repo, "rev-parse", "feat/done").strip()
    _git(repo, "checkout", "-q", "feat/done")
    _commit(repo, "later.txt")
    _git(repo, "checkout", "-q", "main")
    with pytest.raises(subprocess.CalledProcessError):
        cleaner.delete_branch(repo, "feat/done", judged)
    assert "feat/done" in _branches(repo)


def test_a_branch_with_a_commit_not_on_the_base_is_kept(cleaner, repo, never, capsys):
    _run(cleaner, repo, never, "--apply")
    assert "feat/open" in _branches(repo)
    assert "keep branch feat/open: 1 commit not on main" in capsys.readouterr().out


def _squash_onto_main(repo, branch, *names):
    """Merge `branch` as one new commit, as a squash merge does, so no commit of it matches by patch."""
    _git(repo, "checkout", "-q", "-b", branch, "main")
    for name in names:
        _commit(repo, name)
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--squash", branch)
    _git(repo, "commit", "-q", "-m", f"squash {branch}", "-m", CLAUDE)


def test_a_branch_whose_changes_are_all_on_the_base_counts_as_merged(cleaner, repo, never, capsys):
    """A squash merge leaves no commit that `git cherry` can match, yet every change is on main."""
    _squash_onto_main(repo, "feat/squashed", "one.txt", "two.txt")
    assert "+" in _git(repo, "cherry", "main", "feat/squashed")
    _run(cleaner, repo, never, "--apply")
    assert "feat/squashed" not in _branches(repo)
    assert "delete branch feat/squashed" in capsys.readouterr().out


def test_a_branch_with_a_change_main_does_not_hold_is_kept_after_a_squash(cleaner, repo, never, capsys):
    _squash_onto_main(repo, "feat/more", "one.txt")
    _git(repo, "checkout", "-q", "feat/more")
    _commit(repo, "later.txt")
    _git(repo, "checkout", "-q", "main")
    _run(cleaner, repo, never, "--apply")
    assert "feat/more" in _branches(repo)
    assert "keep branch feat/more: 1 commit not on main" in capsys.readouterr().out


def test_without_apply_nothing_is_changed(cleaner, repo, never, capsys):
    assert _run(cleaner, repo, never) == 0
    assert "feat/done" in _branches(repo)
    out = capsys.readouterr().out
    assert "would delete branch feat/done at " in out and ": every change on it is on main" in out


def test_the_base_branch_is_never_touched(cleaner, repo, never):
    _run(cleaner, repo, never, "--apply")
    assert "main" in _branches(repo)


def test_only_a_name_the_organisation_makes_is_cleaned(cleaner, repo, never, capsys):
    _git(repo, "branch", "my-own-idea", "feat/done")
    _git(repo, "branch", "worktree-agent-1", "feat/done")
    _run(cleaner, repo, never, "--apply")
    assert "my-own-idea" in _branches(repo) and "worktree-agent-1" not in _branches(repo)
    assert "keep branch my-own-idea: not a name the organisation makes" in capsys.readouterr().out


def test_a_branch_on_the_never_touch_list_is_kept(cleaner, repo, never, capsys):
    never.write_text("# the owner's own branches\nfeat/done\n", encoding="utf-8")
    _run(cleaner, repo, never, "--apply")
    assert "feat/done" in _branches(repo)
    assert "keep branch feat/done: on the never-touch list" in capsys.readouterr().out


def test_a_branch_with_a_commit_made_by_hand_is_kept(cleaner, repo, never, capsys):
    """Such a commit was made by hand, whatever the never-touch list says."""
    _git(repo, "checkout", "-q", "-b", "fix/by-hand", "main")
    _commit(repo, "hand.txt", by_claude=False)
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "between.txt")  # so the pick below is a new commit, as a rebase merge makes
    _git(repo, "cherry-pick", "fix/by-hand")
    _run(cleaner, repo, never, "--apply")
    assert "fix/by-hand" in _branches(repo)
    assert "keep branch fix/by-hand: a commit on it was made by hand" in capsys.readouterr().out


def test_a_branch_with_no_commits_of_its_own_is_kept(cleaner, repo, never, capsys):
    """Nothing on it shows who made it: the owner may have made it a minute ago."""
    _git(repo, "branch", "feat/new", "main")
    _run(cleaner, repo, never, "--apply")
    assert "feat/new" in _branches(repo)
    assert "keep branch feat/new: no commits of its own, so nothing shows who made it" in capsys.readouterr().out


def test_a_worktree_branch_with_no_commits_of_its_own_goes_with_its_worktree(cleaner, repo, never):
    _git(repo, "branch", "worktree-agent-2", "main")
    place = _worktree(repo, "agent-2", "worktree-agent-2")
    _run(cleaner, repo, never, "--apply")
    assert not place.exists() and "worktree-agent-2" not in _branches(repo)


def test_a_worktree_whose_folder_is_gone_is_named_and_skipped(cleaner, repo, never, capsys):
    place = _worktree(repo, "gone", "feat/done")
    for f in sorted(place.rglob("*"), reverse=True):
        f.unlink() if f.is_file() or f.is_symlink() else f.rmdir()
    place.rmdir()
    assert _run(cleaner, repo, never, "--apply") == 0
    assert "its folder is gone; run git worktree prune" in capsys.readouterr().out


def _ignore(repo, *patterns):
    (repo / ".git/info").mkdir(exist_ok=True)
    (repo / ".git/info/exclude").write_text(
        "".join(f"{p}\n" for p in patterns), encoding="utf-8"
    )  # every worktree reads it


def test_the_ignored_caches_a_worktree_removal_takes_are_named(cleaner, repo, never, capsys):
    _ignore(repo, ".venv/", "__pycache__/")
    place = _worktree(repo, "done", "feat/done")
    (place / ".venv").mkdir()
    (place / ".venv/pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    _run(cleaner, repo, never)
    assert f"would remove worktree {place}" in (out := capsys.readouterr().out) and "takes ignored .venv/" in out


def test_a_worktree_holding_ignored_files_that_are_not_caches_is_kept(cleaner, repo, never, capsys):
    """`git worktree remove` deletes ignored files without asking; only a cache can be made again."""
    _ignore(repo, "CLAUDE.local.md", ".venv/")
    place = _worktree(repo, "done", "feat/done")
    (place / "CLAUDE.local.md").write_text("the owner's own notes\n", encoding="utf-8")
    (place / ".venv").mkdir()
    (place / ".venv/pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    _run(cleaner, repo, never, "--apply")
    assert (place / "CLAUDE.local.md").exists() and "feat/done" in _branches(repo)
    out = capsys.readouterr().out
    assert f"keep worktree {place}: it holds ignored files that are not caches: CLAUDE.local.md" in out


CACHEDIR_SIGNATURE = "Signature: 8a477f597d28d172789f06886806bc55\n# a cache, made again by its tool\n"


def test_an_ignored_folder_that_tags_itself_as_a_cache_is_taken_as_one(cleaner, repo, never, capsys):
    """A folder holding a CACHEDIR.TAG that starts with the standard signature is a cache."""
    _ignore(repo, ".tool-cache/")
    place = _worktree(repo, "done", "feat/done")
    (place / ".tool-cache").mkdir()
    (place / ".tool-cache/CACHEDIR.TAG").write_text(CACHEDIR_SIGNATURE, encoding="utf-8")
    (place / ".tool-cache/data").write_text("made again\n", encoding="utf-8")
    _run(cleaner, repo, never)
    assert f"would remove worktree {place}" in (out := capsys.readouterr().out) and "takes ignored .tool-cache/" in out


def test_a_cache_tag_without_the_standard_signature_does_not_make_a_cache(cleaner, repo, never, capsys):
    _ignore(repo, "keep-me/")
    place = _worktree(repo, "done", "feat/done")
    (place / "keep-me").mkdir()
    (place / "keep-me/CACHEDIR.TAG").write_text("not the signature\n", encoding="utf-8")
    _run(cleaner, repo, never, "--apply")
    assert place.exists()
    assert "it holds ignored files that are not caches: keep-me/" in capsys.readouterr().out


def test_a_worktree_a_program_started_working_in_is_kept(cleaner, repo, never, capsys):
    place = _worktree(repo, "done", "feat/done")
    looks = iter([[], [place]])  # nobody in it when planned; somebody by the time it would go
    cleaner.main(
        ["--repo", str(repo), "--base", "main", "--never-touch", str(never), "--apply"], cwds=lambda: next(looks)
    )
    assert place.exists() and "feat/done" in _branches(repo)
    assert f"keep worktree {place}: a program started working in it" in capsys.readouterr().out


def test_a_branch_whose_worktree_a_program_entered_stays_with_it(cleaner, repo, never, capsys):
    place = _worktree(repo, "done", "feat/done")
    looks = iter([[], [place]])
    cleaner.main(
        ["--repo", str(repo), "--base", "main", "--never-touch", str(never), "--apply"], cwds=lambda: next(looks)
    )
    out = capsys.readouterr().out.splitlines()
    assert out[-2:] == [
        f"keep worktree {place}: a program started working in it",
        "keep branch feat/done: checked out in a worktree that stays",
    ]


def test_a_list_of_working_folders_that_cannot_be_read_stops_everything(cleaner, repo, never, capsys):
    def unreadable():
        raise OSError("no /proc here")

    place = _worktree(repo, "done", "feat/done")
    argv = ["--repo", str(repo), "--base", "main", "--never-touch", str(never), "--apply"]
    assert cleaner.main(argv, cwds=unreadable) == 2
    assert place.exists() and "feat/done" in _branches(repo)
    assert capsys.readouterr().out == "stop: no /proc here\n"


def test_a_dry_run_says_each_removal_and_deletion_and_changes_nothing(cleaner, repo, never, capsys):
    place = _worktree(repo, "done", "feat/done")
    judged = _git(repo, "rev-parse", "feat/done").strip()
    assert _run(cleaner, repo, never) == 0
    assert place.exists() and "feat/done" in _branches(repo)
    assert capsys.readouterr().out.splitlines() == [
        "keep branch feat/open: 1 commit not on main",
        f"would remove worktree {place}: merged: every change on it is on main, nothing uncommitted, no program in it",
        f"would delete branch feat/done at {judged[:12]}: every change on it is on main",
    ]


def test_a_missing_never_touch_list_stops_everything(cleaner, repo, tmp_path, capsys):
    gone = tmp_path / "nowhere.txt"
    assert _run(cleaner, repo, gone, "--apply") == 2
    assert "feat/done" in _branches(repo)
    assert str(gone) in capsys.readouterr().out


def _worktree(repo, name, branch):
    place = repo / ".claude/worktrees" / name
    _git(repo, "worktree", "add", "-q", str(place), branch)
    return place


def test_a_merged_clean_worktree_and_its_branch_are_removed(cleaner, repo, never, capsys):
    place = _worktree(repo, "done", "feat/done")
    _run(cleaner, repo, never, "--apply")
    assert not place.exists() and "feat/done" not in _branches(repo)
    out = capsys.readouterr().out
    assert f"remove worktree {place}" in out


def test_a_worktree_holding_work_not_committed_is_kept(cleaner, repo, never, capsys):
    place = _worktree(repo, "done", "feat/done")
    (place / "notes.txt").write_text("mine\n", encoding="utf-8")
    _run(cleaner, repo, never, "--apply")
    assert (place / "notes.txt").exists() and "feat/done" in _branches(repo)
    assert f"keep worktree {place}: it holds work not committed" in capsys.readouterr().out


def test_a_worktree_a_program_is_working_in_is_kept(cleaner, repo, never, capsys):
    place = _worktree(repo, "done", "feat/done")
    _run(cleaner, repo, never, "--apply", cwds=[place / "sub"])
    assert place.exists() and "feat/done" in _branches(repo)
    assert f"keep worktree {place}: a program is working in it" in capsys.readouterr().out


def test_a_worktree_outside_claude_worktrees_is_never_removed(cleaner, repo, never, tmp_path, capsys):
    place = tmp_path / "elsewhere"
    _git(repo, "worktree", "add", "-q", str(place), "feat/done")
    _run(cleaner, repo, never, "--apply")
    assert place.exists() and "feat/done" in _branches(repo)
    assert "keep branch feat/done: checked out in a worktree that stays" in capsys.readouterr().out


def test_a_merged_worktree_in_the_shared_worktree_folder_is_removed(cleaner, repo, never, tmp_path, capsys):
    shared = tmp_path / "shared-worktrees"
    place = shared / "done"
    _git(repo, "worktree", "add", "-q", str(place), "feat/done")
    _run(cleaner, repo, never, "--apply", "--shared-worktrees", str(shared))
    assert not place.exists() and "feat/done" not in _branches(repo)
    assert f"remove worktree {place}" in capsys.readouterr().out


def test_an_unmerged_worktree_in_the_shared_worktree_folder_is_kept(cleaner, repo, never, tmp_path):
    shared = tmp_path / "shared-worktrees"
    place = shared / "open"
    _git(repo, "worktree", "add", "-q", str(place), "feat/open")
    _run(cleaner, repo, never, "--apply", "--shared-worktrees", str(shared))
    assert place.exists() and "feat/open" in _branches(repo)


def test_only_a_worktree_under_a_known_worktree_folder_is_removed(cleaner, repo, never, tmp_path, capsys):
    """The repository's own worktree folder and the shared one are known; any other place is not."""
    place = tmp_path / "elsewhere" / "done"
    _git(repo, "worktree", "add", "-q", str(place), "feat/done")
    _run(cleaner, repo, never, "--apply", "--shared-worktrees", str(tmp_path / "shared-worktrees"))
    assert place.exists() and "feat/done" in _branches(repo)
    out = capsys.readouterr().out
    assert f"keep worktree {place}: not under .claude/worktrees or the shared worktree folder" in out


def test_an_unmerged_worktree_is_kept(cleaner, repo, never):
    place = _worktree(repo, "open", "feat/open")
    _run(cleaner, repo, never, "--apply")
    assert place.exists() and "feat/open" in _branches(repo)


def test_a_worktree_with_any_branch_name_under_claude_worktrees_is_cleaned(cleaner, repo, never):
    _git(repo, "branch", "rebase-349", "feat/done")
    place = _worktree(repo, "rebase", "rebase-349")
    _run(cleaner, repo, never, "--apply")
    assert not place.exists() and "rebase-349" not in _branches(repo)
