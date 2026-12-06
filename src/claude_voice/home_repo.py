"""A builder stays in its own repository (sessions-live-where-they-work v1.1, c3 to c5).

The push guard runs this check for a role with ``guard = true`` only, so reviewers and the
manager, who read across repositories, are never refused by it. It refuses a ``gh`` or
``git`` command that names a repository other than the role's upstream, or that runs
outside the role's own folder, and says where such a question goes instead.

It guards against habit and is not a boundary. Every session runs as the same user, with a
gh login that reaches every repository, so a session set on it can always get round a text
check. A real boundary would be a token per builder, limited to its upstream.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator

#: What ends one shell command, so the next word is a command again.
PARTS = re.compile(r"&&|\|\||;|\||\n|&|\$\(|[()`]")
#: The same, kept in the split, so the guard sees what stands between two commands.
SEPARATED = re.compile(f"({PARTS.pattern})")
#: What runs the command beside it in a shell of its own, so a cd there moves nothing after.
APART = frozenset({"|", "&"})
#: A gh or git command, or a gh repository set in the environment, anywhere on the line.
TOOLS = re.compile(r"(?:^|[\s;&|(`/])(?:gh|git)(?=\s|$)|\bGH_REPO=")
#: What the shell fills in after the guard has looked.
UNREADABLE = re.compile(r"[$`]|\beval\b")
#: A cd folder the shell would fill in: a variable, a command, or another user's home.
FILLED_IN = re.compile(r"[$`]|^~[^/]")
#: A line that may name a repository: any gh, and git commands that reach one or change folder.
NAMES_A_REPO = re.compile(
    r"\bgh\b|\bGH_REPO=|\bGIT_(?:DIR|WORK_TREE)="
    r"|\bgit\b.*(?:\s-C\b|\s--(?:git-dir|work-tree)\b|\b(?:clone|fetch|ls-remote|pull|remote)\b)"
)
GITHUB_PATH = re.compile(r"github\.com[/:]([^/\s]+/[^/\s#?]+)", re.IGNORECASE)
GITHUB_PREFIX = re.compile(r"^(?:[a-z+]+://)?(?:[^@/\s]+@)?(?:www\.)?github\.com[/:]", re.IGNORECASE)
#: How a git command names a repository by address rather than by a remote's name.
ADDRESS = re.compile(r"://|^[^/\s]+@[^:\s]+:|github\.com", re.IGNORECASE)
REPO_FLAGS = frozenset({"-R", "--repo"})
#: gh's own stand-in for the repository of the folder it runs in.
OWN_PLACEHOLDER = "{owner}/{repo}"
REPO_COMMANDS = frozenset({"clone", "view", "fork"})
FETCHING = frozenset({"clone", "fetch", "ls-remote", "pull"})
#: git options before the subcommand that take a value as the next word.
GIT_VALUES = frozenset({"-c", "--config-env", "--git-dir", "--work-tree", "--namespace"})
#: git options and variables that name the repository folder or work tree git uses.
PLACE_FLAGS = frozenset({"--git-dir", "--work-tree"})
PLACE_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE")
#: `git remote` commands that point a remote at an address.
POINTING = (["remote", "add"], ["remote", "set-url"])
WRAPPERS = frozenset({"env", "command", "exec", "builtin"})
#: Shell words that may stand before a command: a group, a test, a branch, a loop or a timer.
KEYWORDS = frozenset({"{", "!", "if", "then", "elif", "else", "while", "until", "do", "time"})
#: Shell words that open a loop, a branch or a group, whose commands may run many times or none.
OPENERS = frozenset({"{", "if", "case", "for", "select", "while", "until"})
#: The words that close one.
CLOSERS = frozenset({"}", "fi", "esac", "done"})
#: Shell words that set a variable for the commands after them.
DECLARERS = frozenset({"export", "declare", "typeset", "readonly", "local"})
#: Where a builder's task folders live, inside its own clone and kept out of git.
WORKTREES = ".worktrees"
#: `git worktree add` options that take a value as the next word.
WORKTREE_VALUES = frozenset({"-b", "-B", "--reason"})
ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)


def repo_name(text: str) -> str:
    """`owner/name` as GitHub reads it: no address in front, no `.git` or slash behind, any case."""
    text = GITHUB_PREFIX.sub("", text.strip()).strip("/")
    return text.removesuffix(".git").strip("/").lower()


def refusal(command: str, upstream: str, folder: str, cwd: str) -> str | None:
    """Why a builder's command is refused, or None when it stays with its own repository."""
    if not TOOLS.search(command):
        return None
    # RULE: a gh or git line whose repository cannot be read is refused
    if UNREADABLE.search(command) and NAMES_A_REPO.search(command):
        return _why(upstream, "the shell would fill in part of it after the guard has looked")
    try:
        for words, here in _commands(command, cwd):
            found = _elsewhere(words, upstream, folder, here)
            if found:
                return _why(upstream, found)
    except Unfollowed as exc:
        return _why(upstream, str(exc))
    except ValueError:
        return _why(upstream, "the guard could not read it word by word")
    return None


class _Shell:
    """Where the shell stands as the guard reads a line, separator by separator."""

    def __init__(self, cwd: str) -> None:
        self.here = cwd
        self.kept: list[str] = []
        self.ticking = False
        self.depth = 0  # how many loops, branches and groups the guard is inside

    def reads(self, words: list[str]) -> None:
        """A part that opens a loop, a branch or a group goes one deeper; one that closes it comes out."""
        first = words[0] if words else ""
        if first in OPENERS:
            self.depth += 1
        elif first in CLOSERS:
            self.depth = max(0, self.depth - 1)

    def follows(self, moved: str) -> str:
        """Where the shell stands after a plain cd to `moved`. Raises Unfollowed inside a block."""
        # RULE: a cd inside a loop branch or group is refused
        if self.depth:
            raise Unfollowed("it changes folder inside a loop, branch or group, which the guard cannot follow")
        return moved

    def passes(self, separator: str) -> None:
        """A ( or $( or opening backtick keeps where the shell stood; its close goes back there."""
        if separator in ("(", "$(") or (separator == "`" and not self.ticking):
            self.kept.append(self.here)
        # RULE: a cd inside parentheses holds only until they close
        elif separator in (")", "`") and self.kept:
            self.here = self.kept.pop()
        self.ticking ^= separator == "`"


def _commands(command: str, cwd: str) -> Iterator[tuple[list[str], str]]:
    """Each command on the line that is not a change of folder, with the folder it runs in.
    Raises ValueError when a part cannot be read word by word, Unfollowed for a cd it cannot follow."""
    pieces = SEPARATED.split(command)
    shell = _Shell(cwd)
    for at in range(0, len(pieces), 2):
        beside = {pieces[at - 1] if at else "", pieces[at + 1] if at + 1 < len(pieces) else ""}
        words = shlex.split(pieces[at])
        shell.reads(words)
        moved = _moved(words, shell.here)
        if moved is None:
            yield _unkeyworded(words), shell.here
        # RULE: a cd in a pipe or background part does not move the guard
        elif not beside & APART:
            shell.here = shell.follows(moved)
        if at + 1 < len(pieces):
            shell.passes(pieces[at + 1])


class Unfollowed(ValueError):
    """A change of folder the guard cannot follow, so it cannot tell where the next command runs."""


def _moved(words: list[str], here: str) -> str | None:
    """The folder one plain `cd <folder>` leads to, or None when the words change no folder.
    Raises Unfollowed for any other change of folder: a bare cd, cd -, an option, pushd or popd,
    a cd to a folder that is not there, or a line that sets where cd looks."""
    # RULE: a line that sets where cd looks is refused
    if any(word.startswith("CDPATH=") for word in words):
        raise Unfollowed("it sets CDPATH, so the guard cannot tell where a cd leads")
    # RULE: a cd behind a wrapper is followed
    _, plain = _environment(_unkeyworded(words))
    if plain[:1] not in (["cd"], ["pushd"], ["popd"]):
        return None
    # RULE: a cd behind a shell keyword is refused
    if words[0] in KEYWORDS:
        raise Unfollowed("it changes folder behind a shell keyword, which the guard cannot follow; put the cd alone")
    words = plain
    # RULE: a change of folder the guard cannot follow is refused
    if words[0] != "cd" or len(words) != 2 or words[1].startswith("-"):
        raise Unfollowed("it changes folder in a way the guard cannot follow; use one plain cd <folder>")
    # RULE: a cd whose folder the shell fills in is refused
    if FILLED_IN.search(words[1]):
        raise Unfollowed("the shell would fill in the folder it changes to; name the folder itself")
    target = os.path.join(here, os.path.expanduser(words[1]))
    # RULE: a cd to a folder that is not there is refused
    if not os.path.isdir(target):
        raise Unfollowed("it changes to a folder that is not there, so the shell would stay where it was")
    return target


def _why(upstream: str, what: str) -> str:
    return (
        f"Refused: {what}. A builder works only in {upstream}, from its own folder. "
        "A question or change for another repository goes as one message to your programme's "
        "manager: the repository, what is needed, and why. Then carry on with your own work."
    )


def _elsewhere(words: list[str], upstream: str, folder: str, here: str) -> str | None:
    env, words = _environment(words)
    if not words or words[0] in DECLARERS:
        return _later(env, words, upstream) or _later_place(env, words, folder, here)
    tool = os.path.basename(words[0])
    if tool == "gh":
        return _gh(env, words[1:], upstream, folder, here)
    if tool == "git":
        return _git(env, words[1:], upstream, folder, here)
    return None


def _later(env: dict[str, str], words: list[str], upstream: str) -> str | None:
    """Why a part that only sets variables, alone or by export or declare, is refused, or None."""
    env = env | _environment([word for word in words[1:] if not word.startswith("-")])[0]
    # RULE: a gh repo set for later commands names the builders own repository
    if "GH_REPO" in env and repo_name(env["GH_REPO"]) != repo_name(upstream):
        return f"it sets GH_REPO to {env['GH_REPO'] or 'nothing'} for the commands after it"
    return None


def _later_place(env: dict[str, str], words: list[str], folder: str, here: str) -> str | None:
    """Why a part that sets git's folder or work tree for the commands after it is refused, or None."""
    env = env | _environment([word for word in words[1:] if not word.startswith("-")])[0]
    for place in _git_places(env, [], here):
        # RULE: a git folder set for later commands lies inside the builders own folder
        if not inside(place, folder):
            return f"it sets git to use {place} for the commands after it, outside {folder}"
    return None


def _unkeyworded(words: list[str]) -> list[str]:
    """The command itself, without the shell keywords in front of it."""
    # RULE: a command behind a shell keyword is read as the command itself
    while words and words[0] in KEYWORDS:
        words = words[1:]
    return words


def _environment(words: list[str]) -> tuple[dict[str, str], list[str]]:
    """The variables set in front of a command, and the command after them and any wrapper."""
    env: dict[str, str] = {}
    while words:
        assigned = ASSIGNMENT.fullmatch(words[0])
        if assigned:
            env[assigned.group(1)] = assigned.group(2)
        elif words[0] not in WRAPPERS:
            break
        words = words[1:]
    return env, words


def inside(path: str, folder: str) -> bool:
    """Whether `path` lies in `folder`, read both as written and with every link followed."""
    folder = os.path.expanduser(folder)
    for seen, home in (
        (os.path.normpath(path), os.path.normpath(folder)),
        (os.path.realpath(path), os.path.realpath(folder)),
    ):
        if seen != home and not seen.startswith(home.rstrip(os.sep) + os.sep):
            return False
    return True


def _gh(env: dict[str, str], args: list[str], upstream: str, folder: str, here: str) -> str | None:
    # RULE: a builders gh run outside its own folder is refused
    if not inside(here, folder):
        return f"gh would run in {here}, outside {folder}, and take its repository from there"
    # RULE: gh search and gh api graphql are refused to a builder
    if args[:1] == ["search"] or (args[:1] == ["api"] and any(_graphql(a) for a in args[1:])):
        return "it reaches more than one repository at once"
    for named in _gh_repos(env, args):
        if repo_name(named) != repo_name(upstream):
            return f"it names {named or 'a repository it leaves empty'}"
    return None


def _graphql(word: str) -> bool:
    return word.strip("/").lower().endswith("graphql")


def _gh_repos(env: dict[str, str], args: list[str]) -> list[str]:
    """Every repository a gh command names, in each form gh reads one."""
    named: list[str] = []
    # RULE: a builders gh with another repository in GH_REPO is refused
    named += [env["GH_REPO"]] if "GH_REPO" in env else []
    # RULE: a builders gh with another repository after its repo flag is refused
    named += list(_flag_values(args))
    # RULE: a builders gh api call to another repositorys path is refused
    named += list(_api_repos(args))
    # RULE: a builders gh with a link to another repository is refused
    named += [m.group(1) for a in args for m in GITHUB_PATH.finditer(a)]
    # RULE: a builders gh repo clone view or fork of another repository is refused
    named += list(_repo_command(args))
    return named


def _flag_values(args: list[str]) -> Iterator[str]:
    for at, word in enumerate(args):
        if word in REPO_FLAGS:
            yield args[at + 1] if at + 1 < len(args) else ""
        elif word.startswith("--repo="):
            yield word.partition("=")[2]
        elif word.startswith("-R"):
            yield word[2:]


def _api_repos(args: list[str]) -> Iterator[str]:
    if args[:1] != ["api"]:
        return
    for word in args[1:]:
        parts = word.lstrip("/").split("/")
        if parts[0] == "repos" and "/".join(parts[1:3]) != OWN_PLACEHOLDER:
            yield "/".join(parts[1:3])


def _repo_command(args: list[str]) -> Iterator[str]:
    if args[:1] == ["repo"] and args[1:2] and args[1] in REPO_COMMANDS:
        yield from [word for word in args[2:] if not word.startswith("-")][:1]


def _git(env: dict[str, str], args: list[str], upstream: str, folder: str, here: str) -> str | None:
    rest, path = _git_folder(args, here)
    # RULE: a builders git run outside its own folder is refused
    if not inside(path, folder):
        return f"git would run in {path}, outside {folder}"
    for place in _git_places(env, args, path):
        # RULE: a builders git dir or work tree outside its own folder is refused
        if not inside(place, folder):
            return f"git would use {place}, outside {folder}"
    if rest[:2] == ["worktree", "add"]:
        target = _worktree_target(rest[2:])
        # RULE: a builders new worktree lies inside its own worktrees folder
        if target is None or not _in_worktrees(os.path.join(path, os.path.expanduser(target)), folder):
            return f"a new worktree goes in {os.path.join(folder, WORKTREES)}/<task>, inside the folder"
    for word in _reached(rest):
        # RULE: a builders clone or fetch of another repository is refused
        if ADDRESS.search(word) and repo_name(word) != repo_name(upstream):
            return f"it reaches {word}"
    return None


def _git_places(env: dict[str, str], args: list[str], path: str) -> list[str]:
    """The repository folder and work tree git is told to use, by option or variable."""
    named = [env[name] for name in PLACE_VARIABLES if name in env]
    named += [value for flag, value in _git_options(args) if flag in PLACE_FLAGS]
    return [os.path.join(path, os.path.expanduser(place)) for place in named]


def _git_options(args: list[str]) -> Iterator[tuple[str, str]]:
    """git's options before its subcommand, each with its value, given after = or as the next word."""
    while args and args[0].startswith("-"):
        flag, equals, value = args[0].partition("=")
        takes = not equals and flag in GIT_VALUES | {"-C"}
        yield flag, value if equals else "".join(args[1:2])
        args = args[2 if takes else 1 :]


def _reached(rest: list[str]) -> list[str]:
    """The words by which a git command may reach a repository: a fetch's, or a remote it points."""
    if rest[:1] and rest[0] in FETCHING:
        return rest[1:]
    # RULE: a builders remote pointed at another repository is refused
    if rest[:2] in POINTING:
        return rest[2:]
    return []


def _worktree_target(args: list[str]) -> str | None:
    """The folder `git worktree add` makes, or None when it gives none."""
    while args:
        if args[0] in WORKTREE_VALUES:
            args = args[2:]
        elif args[0].startswith("-"):
            args = args[1:]
        else:
            return args[0]
    return None


def _in_worktrees(path: str, folder: str) -> bool:
    """Whether `path` is a task folder strictly inside the folder's own worktrees folder, and
    still inside the folder once links are followed, so a linked worktrees folder never counts."""
    worktrees = os.path.join(os.path.expanduser(folder), WORKTREES)
    beneath = inside(path, worktrees) and inside(path, folder)
    return beneath and os.path.normpath(path) != os.path.normpath(worktrees)


def _git_folder(args: list[str], here: str) -> tuple[list[str], str]:
    """git's words from its subcommand on, and the folder it runs in."""
    while args and args[0].startswith("-"):
        if args[0] == "-C" and len(args) > 1:
            here = os.path.join(here, os.path.expanduser(args[1]))
            args = args[2:]
        elif args[0] in GIT_VALUES:
            args = args[2:]
        else:
            args = args[1:]
    return args, here
