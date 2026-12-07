#!/usr/bin/env python3
"""Remove the merged branches and worktrees the organisation made, and nothing else.

Sessions make a branch and a worktree per job, and once the job is merged they are left
behind. This finds them, says for each what it would do and why, and does it only with
--apply. Run it from anywhere:

    python3 scripts/clean_merged.py [--repo PATH] [--base origin/main] [--apply]

A branch is deleted only when all of these hold:
- its name is one the organisation makes: <type>/... with a conventional-commit type, or
  worktree-..., or it is the branch of a worktree under .claude/worktrees/ that goes too;
- it is not the base, and not on the never-touch list
  (~/.config/claude-voice/never-touch-branches.txt, one name per line, # for comments);
- it has commits of its own, unless it goes with its worktree: a branch with none shows
  nothing of who made it;
- every commit of its own carries a Claude Co-Authored-By line, so none was made by hand.
  That line also marks a branch the owner made with Claude's help; once merged, nothing on
  it is lost, and the never-touch list keeps any the owner wants kept;
- every commit of its own is on the base, by `git cherry`, which sees a rebase merge; or else
  merging it into the base would change nothing, which sees a squash merge too;
- it is checked out in no worktree that stays.

A worktree is removed only when it lies under <repo>/.claude/worktrees/ or the shared worktree
folder (~/claude-voice-worktrees/, or --shared-worktrees), its folder exists,
its branch (or its detached commit) is merged as above, `git status` shows nothing
uncommitted, no ignored file in it is anything but a cache a tool makes again (CACHES), and
no running program has its working folder inside it, looked at again just before removal.
Removal uses plain `git worktree remove`, which refuses anything changed but deletes ignored
files; each removal line names the caches it takes. A branch is deleted only if it still
points at the commit that was judged. Only local branches and worktrees are touched, never a branch on GitHub. A missing
never-touch list stops the script before it looks at anything. Standard library only.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass

# The never-touch list has one reader, in the package; this loads it from the checkout, so the
# script still runs with a bare python3 and the standard library.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
from claude_voice.never_touch import NEVER_TOUCH, never_touch  # noqa: E402

TYPES = "feat|fix|docs|chore|ci|test|refactor|perf|build|style|revert"
ORGANISATION_NAME = re.compile(rf"^(?:(?:{TYPES})/.+|worktree-.+)$")
# Ignored folders a tool makes again by itself; any other ignored file keeps its worktree.
CACHES = frozenset(
    {".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", ".hypothesis"}
    | {"build", "dist"}
)
#: The folder outside any repository where sessions also make their worktrees.
SHARED_WORKTREES = pathlib.Path.home() / "claude-voice-worktrees"
CLAUDE_TRAILER = re.compile(r"^Co-Authored-By: Claude\b", re.MULTILINE | re.IGNORECASE)


@dataclass
class Worktree:
    path: pathlib.Path
    branch: str | None  # None when detached
    head: str
    locked: bool


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def worktrees(repo: pathlib.Path) -> list[Worktree]:
    found: list[Worktree] = []
    for block in _git(repo, "worktree", "list", "--porcelain").strip().split("\n\n"):
        fields = dict((line.split(" ", 1) + [""])[:2] for line in block.splitlines())
        branch = fields.get("branch", "").removeprefix("refs/heads/") or None
        found.append(Worktree(pathlib.Path(fields["worktree"]), branch, fields.get("HEAD", ""), "locked" in fields))
    return found


def session_cwds() -> list[pathlib.Path]:
    """The working folder of every running program this user can see (Linux /proc)."""
    proc = pathlib.Path("/proc")
    if not proc.is_dir():
        raise OSError("no /proc here, so the folders programs work in can't be seen")
    cwds = []
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                cwds.append(pathlib.Path(os.readlink(entry / "cwd")))
            except OSError:
                continue
    return cwds


def not_on_base(repo: pathlib.Path, base: str, ref: str) -> int:
    """How many of `ref`'s own commits have no equal change on `base`."""
    return sum(line.startswith("+") for line in _git(repo, "cherry", base, ref).splitlines())


def changes_already_on(repo: pathlib.Path, base: str, ref: str) -> bool:
    """Whether merging `ref` into `base` would change nothing: every change on it is there already.

    This sees a squash merge, or a rebase merge whose conflicts were mended, where `git cherry`
    finds no commit with the same change. A merge that conflicts counts as changing something."""
    merged = subprocess.run(  # noqa: S603
        ["git", "merge-tree", "--write-tree", base, ref],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    tree = merged.stdout.split("\n", 1)[0].strip()
    # RULE: a branch whose changes are all on the base counts as merged
    return merged.returncode == 0 and tree == _git(repo, "rev-parse", f"{base}^{{tree}}").strip()


def made_by_hand(repo: pathlib.Path, base: str, ref: str) -> bool:
    bodies = _git(repo, "log", "--format=%B%x00", f"{base}..{ref}").split("\0")
    return any(body.strip() and not CLAUDE_TRAILER.search(body) for body in bodies)


def _inside(path: pathlib.Path, folder: pathlib.Path) -> bool:
    return path == folder or folder in path.parents


def _plural(n: int) -> str:
    return f"{n} commit{'s' if n != 1 else ''}"


def plan(
    repo: pathlib.Path,
    base: str,
    never: set[str],
    cwds: Iterable[pathlib.Path],
    shared: pathlib.Path | None = None,
) -> tuple[list[pathlib.Path], list[tuple[str, str]], list[str]]:
    """What to remove: worktrees, branches, and a line per decision."""
    homes = [(repo / ".claude" / "worktrees").resolve()]
    if shared is not None:
        homes.append(shared.resolve())
    working = [p.resolve() for p in cwds]
    gone, staying, said = _plan_worktrees(repo, base, never, homes, working)
    going_with_tree = {t.branch for t in worktrees(repo) if t.path in gone and t.branch}
    branches, kept = _plan_branches(repo, base, never, staying, going_with_tree)
    return gone, branches, said + kept


def why_branch_kept(repo: pathlib.Path, base: str, never: set[str], branch: str, *, own_worktree: bool) -> str | None:
    """Why `branch` stays, or None when it may go."""
    if branch in (base.removeprefix("origin/"), "main"):
        return "it is the base"
    # RULE: only a name the organisation makes is cleaned
    if not own_worktree and not ORGANISATION_NAME.match(branch):
        return "not a name the organisation makes"
    # RULE: a branch on the never-touch list is kept
    if branch in never:
        return "on the never-touch list"
    # RULE: a branch with no commits of its own is kept
    if not own_worktree and not int(_git(repo, "rev-list", "--count", f"{base}..{branch}")):
        return "no commits of its own, so nothing shows who made it"
    # RULE: a branch with a commit made by hand is kept
    if made_by_hand(repo, base, branch):
        return "a commit on it was made by hand"
    missing = not_on_base(repo, base, branch)
    # RULE: a branch with a commit not on the base is kept
    if missing and not changes_already_on(repo, base, branch):
        return f"{_plural(missing)} not on {base}"
    return None


def why_worktree_kept(
    repo: pathlib.Path,
    base: str,
    never: set[str],
    tree: Worktree,
    homes: list[pathlib.Path],
    cwds: list[pathlib.Path],
) -> str | None:
    """Why `tree` stays, or None when it may go. `homes` and `cwds` are resolved already."""
    where = tree.path.resolve()
    # RULE: only a worktree under a known worktree folder is removed
    if not any(_inside(where, home) for home in homes):
        return "not under .claude/worktrees or the shared worktree folder"
    # RULE: a worktree whose folder is gone is named and skipped
    if not tree.path.is_dir():
        return "its folder is gone; run git worktree prune"
    if tree.locked:
        return "it is locked"
    if tree.branch:
        if reason := why_branch_kept(repo, base, never, tree.branch, own_worktree=True):
            return reason
    elif not_on_base(repo, base, tree.head):
        return f"its commit is not on {base}"
    # RULE: a worktree holding work not committed is kept
    if _git(tree.path, "status", "--porcelain", "--untracked-files=all").strip():
        return "it holds work not committed"
    # RULE: a worktree holding ignored files that are not caches is kept
    if precious := [p for p in ignored(tree.path) if not is_cache(p, tree.path)]:
        return f"it holds ignored files that are not caches: {', '.join(precious)}"
    # RULE: a worktree a program is working in is kept
    if any(_inside(cwd, where) for cwd in cwds):
        return "a program is working in it"
    return None


def _plan_worktrees(
    repo: pathlib.Path,
    base: str,
    never: set[str],
    homes: list[pathlib.Path],
    cwds: list[pathlib.Path],
) -> tuple[list[pathlib.Path], set[str], list[str]]:
    """The worktrees that go, the branches checked out in one that stays, and a line per kept one."""
    gone: list[pathlib.Path] = []
    staying: set[str] = set()
    said: list[str] = []
    for tree in worktrees(repo):
        if tree.path.resolve() == repo.resolve():
            reason: str | None = "the repository's own checkout"
        else:
            reason = why_worktree_kept(repo, base, never, tree, homes, cwds)
            if reason:
                said.append(f"keep worktree {tree.path}: {reason}")
            else:
                gone.append(tree.path)
        if reason and tree.branch:
            staying.add(tree.branch)
    return gone, staying, said


def _plan_branches(
    repo: pathlib.Path,
    base: str,
    never: set[str],
    staying: set[str],
    going_with_tree: set[str],
) -> tuple[list[tuple[str, str]], list[str]]:
    """The branches that go, each with the commit judged, and a line per kept one worth naming."""
    branches: list[tuple[str, str]] = []
    said: list[str] = []
    for line in _git(repo, "branch", "--format=%(refname:short) %(objectname)").splitlines():
        branch, judged = line.split()
        if branch in staying:
            if ORGANISATION_NAME.match(branch):
                said.append(f"keep branch {branch}: checked out in a worktree that stays")
            continue
        reason = why_branch_kept(repo, base, never, branch, own_worktree=branch in going_with_tree)
        if not reason:
            branches.append((branch, judged))
        elif ORGANISATION_NAME.match(branch) or reason == "not a name the organisation makes":
            said.append(f"keep branch {branch}: {reason}")
    return branches, said


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parent.parent)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--never-touch", type=pathlib.Path, default=NEVER_TOUCH)
    parser.add_argument(
        "--shared-worktrees",
        type=pathlib.Path,
        default=SHARED_WORKTREES,
        help="the folder outside the repository where sessions also make worktrees",
    )
    parser.add_argument("--apply", action="store_true", help="remove; without it, only say what would go")
    return parser


def main(argv: list[str] | None = None, cwds: Callable[[], Iterable[pathlib.Path]] = session_cwds) -> int:
    args = _parser().parse_args(argv)
    # RULE: a missing never-touch list stops everything
    if not args.never_touch.is_file():
        print(f"stop: {args.never_touch} is missing. Write the owner's own branches there, one per line.")
        return 2
    try:
        working = list(cwds())
    except OSError as exc:
        print(f"stop: {exc}")
        return 2
    gone, branches, said = plan(
        args.repo.resolve(), args.base, never_touch(args.never_touch), working, args.shared_worktrees
    )
    for line in said:
        print(line)
    entered = _remove_worktrees(args, gone, cwds)
    held = {tree.branch for tree in worktrees(args.repo) if tree.path in entered}
    _delete_branches(args, branches, held)
    return 0


def _remove_worktrees(
    args: argparse.Namespace, gone: list[pathlib.Path], cwds: Callable[[], Iterable[pathlib.Path]]
) -> set[pathlib.Path]:
    """Say, and with --apply do, each worktree removal; give back those a program entered since."""
    verb = "" if args.apply else "would "
    merged = f"merged: every change on it is on {args.base}, nothing uncommitted, no program in it"
    entered: set[pathlib.Path] = set()
    for path in gone:
        # RULE: a worktree a program started working in is kept
        if args.apply and any(_inside(cwd.resolve(), path.resolve()) for cwd in cwds()):
            print(f"keep worktree {path}: a program started working in it")
            entered.add(path)
            continue
        caches = ignored(path)
        print(f"{verb}remove worktree {path}: {merged}" + (f"; takes ignored {', '.join(caches)}" if caches else ""))
        if args.apply:
            _git(args.repo, "worktree", "remove", str(path))
    return entered


def _delete_branches(args: argparse.Namespace, branches: list[tuple[str, str]], held: set[str | None]) -> None:
    """Say, and with --apply do, each branch deletion, keeping any a remaining worktree holds."""
    verb = "" if args.apply else "would "
    for branch, judged in branches:
        if branch in held:
            print(f"keep branch {branch}: checked out in a worktree that stays")
            continue
        print(f"{verb}delete branch {branch} at {judged[:12]}: every change on it is on {args.base}")
        if args.apply:
            delete_branch(args.repo, branch, judged)


def ignored(path: pathlib.Path) -> list[str]:
    """The ignored files and folders in a worktree, which `git worktree remove` deletes without asking."""
    lines = _git(path, "status", "--porcelain", "--ignored=matching").splitlines()
    return [line[3:] for line in lines if line.startswith("!! ")]


def is_cache(entry: str, root: pathlib.Path | None = None) -> bool:
    """Whether an ignored entry is something a tool makes again by itself: a known name, or a
    folder under `root` that tags itself as a cache with a CACHEDIR.TAG."""
    name = pathlib.PurePosixPath(entry.rstrip("/")).name
    if name in CACHES or fnmatch.fnmatch(name, "*.egg-info") or fnmatch.fnmatch(name, ".coverage*"):
        return True
    # RULE: an ignored folder that tags itself as a cache is taken as one
    return root is not None and tags_itself_as_cache(root / entry.rstrip("/"))


#: The first bytes of a CACHEDIR.TAG, by the convention at https://bford.info/cachedir/.
CACHEDIR_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"


def tags_itself_as_cache(folder: pathlib.Path) -> bool:
    """Whether `folder` holds a CACHEDIR.TAG file that starts with the standard signature."""
    tag = folder / "CACHEDIR.TAG"
    if tag.is_symlink() or not tag.is_file():
        return False
    with tag.open("rb") as f:
        return f.read(len(CACHEDIR_SIGNATURE)) == CACHEDIR_SIGNATURE


def delete_branch(repo: pathlib.Path, branch: str, judged: str) -> None:
    """Delete `branch` only if it still points at `judged`, the commit the checks looked at.

    `git branch -d` can't be the backstop: a rebase merge leaves the branch off main's history,
    so -d refuses every merged branch. This refuses instead if the branch moved since."""
    # RULE: a branch that moved since it was judged is not deleted
    _git(repo, "update-ref", "-d", f"refs/heads/{branch}", judged)


if __name__ == "__main__":
    sys.exit(main())
