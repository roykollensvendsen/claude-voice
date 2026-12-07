"""A guard on every `git push` from a session started for a role.

Claude Code runs it before every shell command of such a session (a PreToolUse
hook). It has two modes, and the role's entry in the owner's bridge settings
chooses between them; nothing in the clone, the environment or the command can:

- **Fork-only**, the default. A push that reaches the role's upstream
  repository, by remote name, by address or by a setting that redirects it, is
  refused; a push to the user's own fork goes through.
- **Own-clone**, when the role says `push_mode = "own-clone"`. The clone's push
  address must be the upstream repository the role names, or the push is
  refused. Every push still asks the owner, until the check that a branch is the
  session's own ships.

Run as ``python -m claude_voice.guard --upstream owner/name [--push-mode own-clone]``
with Claude Code's hook input on stdin.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

#: Why a file the guard imports failed to load; every shell command is then refused.
_LOAD_ERROR: BaseException | None = None
try:
    from claude_voice import home_repo, safe_git
    from claude_voice.shell_text import unquoted as _unquoted
except Exception as failed:  # noqa: BLE001 - the guard still answers, refusing
    # RULE: a guard whose helpers cannot load refuses every command
    _LOAD_ERROR = failed

#: Where one command ends and the next begins: the shell's joiners, a new line, a lone `&`, and
#: the marks of a subshell or a command substitution. They are kept in the split, so the guard
#: knows what joins each command to the next.
PARTS = re.compile(r"(&&|\|\||;|\||\n|&|\$\(|[()`])")
#: A redirection with its target, taken out before the line is split, so the `&` in `2>&1` or
#: `&> log` never splits a command and `2>` is never read as a remote: `N>&M`, `>&-`, `&> file`,
#: `>& file`, `N> file`, `>> file` and `>| file`. The target is a plain word only: bash runs a
#: command substitution in a target, so any other redirection stays in the text and fails the shape.
REDIRECTION = re.compile(
    r"\d*>&(?:\d+|-)|&>>?\s*[A-Za-z0-9._/+-]+|\d*>&\s*[A-Za-z0-9._/+-]+|\d*>>?\|?\s*[A-Za-z0-9._/+-]+"
)
#: A word that is still a redirection, such as one left by quoting, is never a remote.
REDIRECTION_WORD = re.compile(r"\d*[<>&]")
#: Marks that put a second command, a variable, a pattern or a subshell beside a push. The plain
#: shape has none of them, apart from one `&&` after a leading `cd`.
UNSAFE = re.compile(r"[;|&$`()<>\n\r*?\[\]{}\\!#]")
#: Options after `push` that keep the plain shape; any other option fails it.
PUSH_OPTIONS = frozenset({"-u", "--set-upstream", "-q", "--quiet", "-v", "--dry-run", "--force-with-lease"})
#: `--force-with-lease=<ref>:<sha>`, the one form of a lease with a value that keeps the shape.
LEASE = re.compile(r"--force-with-lease=[^\s:=]+:[0-9a-f]{4,40}")
#: Git variables in the hook's environment that never change where a push goes. Claude Code sets
#: GIT_EDITOR for every session; any other GIT_ variable fails the plain shape.
HARMLESS_GIT = frozenset({"GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER", "GIT_TERMINAL_PROMPT"})
#: What the guard tells a session whose push is not in the plain shape.
SHAPE = (
    "`git push <remote> <branch>`, `git -C <folder> push <remote> <branch>` or "
    "`cd <folder> && git push <remote> <branch>`, as a call of its own"
)
#: Shells that run a command line given to them with -c.
SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh"})
OWN_CLONE = "own-clone"
#: The mode for a builder: its own branches go to origin with no box, and every other push is
#: refused (sessions-live-where-they-work v1.4).
BRANCHES = "branches"
#: The only options a push may carry in branches mode; git's own options before `push` are refused.
BRANCH_OPTIONS = frozenset({"-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose"})
#: Branches no builder pushes, beside origin's default branch, which is read from the clone.
KEPT = frozenset({"main", "master"})
#: The manager's batch branches.
BATCH = "integration/"
#: A branch or source as a builder writes one: no glob, range, reflog or other ref syntax.
BRANCH_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
#: The mode for a role that brings its own settings and no guard: only branch deletes are judged.
NO_DELETES = "no-deletes"
#: Options of a push that delete branches on the remote, without their dashes. Git takes any
#: start of a long option that names one option alone, so `--del` is `--delete`.
DELETING = ("delete", "prune", "mirror")
#: Settings that make a push delete with no delete word in it: a configured refspec or mirror,
#: given on the command line with -c or --config-env, or set earlier in the clone.
DELETING_SETTING = re.compile(r"remote\..+\.(push|mirror)|push\..+", re.IGNORECASE)
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
#: The ways of writing a GitHub address, each leaving `owner/name` after it.
GITHUB = re.compile(r"(?:git@github\.com:|ssh://git@github\.com/|https://github\.com/)(.+)")
#: Options of `env` that take a word after them.
ENV_VALUES = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})
TURN_ON = f'push_mode = "{OWN_CLONE}"'
#: Git's own subcommands that never send a branch anywhere, from `git --list-cmds=builtins` and
#: `--list-cmds=main` of git 2.55. Git never lets an alias stand in for one of them. Left out on
#: purpose: push, send-pack, http-push and subtree, which push; filter-branch, which runs shell
#: text; and for-each-repo and submodule--helper, which run a git command named on the line.
#: Any other subcommand is an alias, a known extension, or taken as a push.
GIT_COMMANDS = frozenset(
    """
    add am annotate apply archive backfill bisect blame branch bugreport bundle cat-file check-attr
    check-ignore check-mailmap checkout checkout-index checkout--worker check-ref-format cherry
    cherry-pick clean clone column commit commit-graph commit-tree config count-objects credential
    credential-cache credential-cache--daemon credential-store describe diagnose diff diff-files
    diff-index diff-pairs difftool diff-tree fast-export fast-import fetch fetch-pack fmt-merge-msg
    for-each-ref format-patch format-rev fsck fsck-objects fsmonitor--daemon gc
    get-tar-commit-id grep hash-object help history hook index-pack init init-db interpret-trailers
    last-modified log ls-files ls-remote ls-tree mailinfo mailsplit maintenance merge merge-base
    merge-file merge-index merge-ours merge-recursive merge-recursive-ours merge-recursive-theirs
    merge-subtree merge-tree mktag mktree multi-pack-index mv name-rev notes pack-objects
    pack-redundant pack-refs patch-id pickaxe prune prune-packed pull range-diff read-tree rebase
    receive-pack reflog refs remote remote-ext remote-fd repack replace replay repo rerere reset
    restore revert rev-list rev-parse rm shortlog show show-branch show-index show-ref
    sparse-checkout stage stash status stripspace switch symbolic-ref tag
    unpack-file unpack-objects update-index update-ref update-server-info upload-archive
    upload-archive--writer upload-pack url-parse var verify-commit verify-pack verify-tag version
    whatchanged worktree write-tree
    citool difftool--helper gui instaweb mergetool request-pull send-email submodule
    lfs
    """.split()
)
#: Git's own subcommands left off that list on purpose, so each is taken as a push. A test holds
#: the list and these together against `git --list-cmds=builtins` and `--list-cmds=main`, so a git
#: with a new subcommand turns the tests red. The last line is Git for Windows' own.
LEFT_OUT = frozenset(
    """
    push send-pack for-each-repo submodule--helper http-push subtree filter-branch
    archimport credential-libsecret cvsexportcommit cvsimport cvsserver daemon gui--askpass
    gui--askyesno http-backend http-fetch imap-send merge-octopus merge-one-file merge-resolve p4
    quiltimport remote-ftp remote-ftps remote-http remote-https shell sh-i18n--envsubst svn
    web--browse
    credential-wincred gui.tcl survey update
    """.split()
)
#: Forms of a listed subcommand that run a command or shell text named on the line, by the
#: subcommand: an option, or the word that chooses the action.
RUNS_A_COMMAND = {
    "rebase": ("-x", "--exec"),
    "bisect": ("run",),
    "submodule": ("foreach",),
    "difftool": ("-x", "--extcmd"),
}
#: The mode for a role with neither the guard nor its own settings: only merges are judged.
MERGES_ONLY = "merges-only"
#: gh's options that take the next word as their value, for gh itself and for `gh api`.
GH_VALUES = frozenset(
    "-R --repo --hostname -X --method -f --raw-field -F --field -H --header --input -q --jq "
    "-t --template --cache -p --preview".split()
)
#: `gh api` options that send fields, which makes the call a POST unless it names a method.
GH_FIELDS = frozenset({"-f", "--raw-field", "-F", "--field", "--input"})
GH_FIELDS_JOINED = ("-f", "-F", "--raw-field=", "--field=", "--input=")
#: API paths that merge a pull request or a branch, or set a commit status or a check run.
#: The main branch's ref belongs here too: moving it is a merge by another name.
GH_PATH = re.compile(
    r"^/?repos/[^/]+/[^/]+/"
    r"(?:statuses/|pulls/[^/]+/merge/?$|merges/?$|check-runs|check-suites|git/refs/heads/main/?$)",
    re.IGNORECASE,
)
#: API paths that set the repository's protection or its own settings, which could take the
#: protection on `main` down: branch protection, rulesets, a branch's rename, the repository
#: itself, its Actions permissions and its webhooks.
GH_ADMIN = re.compile(
    r"^/?repos/[^/]+/[^/]+(?:/?$|/(?:branches/.+/(?:protection|rename)|rulesets|actions/permissions|hooks)(?:/|$))",
    re.IGNORECASE,
)
#: The GraphQL endpoint, on github.com and on GitHub Enterprise Server.
GH_GRAPHQL = ("graphql", "api/graphql")
#: What comes before an API path in a full address: the scheme, the host and any `/api/v3`.
GH_HOST = re.compile(r"^[a-z]+://[^/]+(?:/api/v3)?(?=/)", re.IGNORECASE)
#: `gh api` field values that read a file or stdin, where a GraphQL query could hide.
GH_FROM_FILE = re.compile(r"^(?:-F|--field=?)?query=@")
#: GraphQL mutations that merge or queue a merge, write to a branch or move a ref, set a status or
#: a check, or change the protection on main or the repository. Taken from GitHub's own schema;
#: it has no mutations for webhooks or Actions permissions.
GH_MUTATIONS = re.compile(
    r"mergePullRequest|enablePullRequest(?:Auto|Agent)Merge|enqueuePullRequest|mergeBranch"
    r"|createCommitOnBranch|updateRefs?\b|deleteRef\b"
    r"|createCommitStatus|createCheckRun|updateCheckRun|createCheckSuite"
    r"|(?:create|update|delete)BranchProtectionRule|(?:create|update|delete)RepositoryRuleset"
    r"|updateRepository\b|archiveRepository"
)
#: Options before git's subcommand that take the next word as their value.
GIT_VALUES = ("-C", "-c", "--config-env", "--git-dir", "--work-tree")


@dataclass
class Push:
    """One `git push` in a command line: the words after `push`, or none for a push behind a
    wrapper, which the guard does not read word by word."""

    args: list[str]
    #: The names of the settings given before `push` with -c or --config-env.
    settings: tuple[str, ...] = ()


#: How the guard reads one folder: a remote's push addresses by name, and the remote a bare
#: `git push` goes to.
Reader = tuple[Callable[[str], "str | None"], Callable[[], str]]
#: What a git alias runs, by its name and the folder git runs in (None for the session's own), or
#: None when there is no such alias.
Alias = Callable[[str, "str | None"], "str | None"]


def _without_environment(words: list[str]) -> tuple[list[str], bool]:
    """The command once leading `NAME=value` words and an `env` wrapper are taken off, and
    whether there were any."""
    rest, found = list(words), False
    while rest and ASSIGNMENT.match(rest[0]):
        rest, found = rest[1:], True
    if rest and rest[0] == "env":
        rest, found = rest[1:], True
        while rest and (rest[0].startswith("-") or ASSIGNMENT.match(rest[0])):
            rest = rest[2:] if rest[0] in ENV_VALUES else rest[1:]
    return rest, found


def _positional(args: list[str]) -> list[str]:
    """The words after `push` that name a remote or a branch: not an option, not a redirection."""
    return [a for a in args if not a.startswith("-") and not REDIRECTION_WORD.match(a)]


def _is_git(word: str) -> bool:
    return word.rsplit("/", 1)[-1] == "git"


def _inner(words: list[str]) -> list[str]:
    """The command lines that a shell's -c or an eval among these words would run."""
    lines = []
    for i, word in enumerate(words):
        name = word.rsplit("/", 1)[-1]
        if name in SHELLS and "-c" in words[i + 1 :]:
            at = words.index("-c", i + 1)
            lines += words[at + 1 : at + 2]
        elif name == "eval":
            lines.append(" ".join(words[i + 1 :]))
    return lines


def _hidden(words: list[str]) -> bool:
    """Whether a push sits behind a wrapper, such as `timeout 60 git push` or `sh -c '...'`.
    Words that `echo` or `printf` print are text, never run."""
    if words and words[0] in ("echo", "printf"):
        return False
    if any(_is_git(word) and "push" in words[i + 1 :] for i, word in enumerate(words)):
        return True
    return any(_pushes(line) for line in _inner(words))


def _is_gh(word: str) -> bool:
    return word.rsplit("/", 1)[-1] == "gh"


def _gh_words(words: list[str]) -> list[str]:
    """The words after gh that name what it does, with every option and its value left out."""
    out, i = [], 0
    while i < len(words):
        word = words[i]
        if word in GH_VALUES:
            i += 2
            continue
        if not word.startswith("-"):
            out.append(word)
        i += 1
    return out


def _gh_method(words: list[str]) -> str:
    """The HTTP method a `gh api` call uses: the one it names, else POST when it sends fields."""
    method, fields = None, False
    for i, word in enumerate(words):
        if word in ("-X", "--method") and i + 1 < len(words):
            method = words[i + 1]
        elif word.startswith("--method="):
            method = word.split("=", 1)[1]
        elif word.startswith("-X"):
            method = word[2:]
        elif word in GH_FIELDS or word.startswith(GH_FIELDS_JOINED):
            fields = True
    return (method or ("POST" if fields else "GET")).upper()


def _gh_write(words: list[str], substitutes: bool = False) -> str | None:
    """What a gh call, given the words after gh, does that only the manager may: None for anything
    else. `substitutes` says the line holds a command substitution, which splitting hides."""
    named = _gh_words(words)
    found = _gh_command_write(named, words)
    if found is not None or named[:1] != ["api"] or len(named) < 2:
        return found
    # RULE: the path of an api call is read without its host, query or fragment
    path = re.split(r"[?#]", GH_HOST.sub("", named[1]), maxsplit=1)[0]
    if path.strip("/").lower() in GH_GRAPHQL:
        return _graphql_write(words, substitutes)
    return _api_write(path, words)


def _gh_command_write(named: list[str], words: list[str]) -> str | None:
    """What a gh command other than `gh api` does that only the manager may, or None."""
    # RULE: the flags of gh never hide a merge
    if named[:2] == ["pr", "merge"]:
        return "merges a pull request"
    if named[:2] in (["alias", "set"], ["alias", "import"]):
        return "sets up a gh alias, which could stand for a merge"
    # RULE: gh's login is never handed to a role without merges
    if named[:2] == ["auth", "token"] or (named[:2] == ["auth", "status"] and {"-t", "--show-token"} & set(words)):
        return "hands out gh's login, which could make the same calls without gh"
    return None


def _graphql_write(words: list[str], substitutes: bool) -> str | None:
    """What a `gh api graphql` call does that only the manager may, or None."""
    # RULE: a graphql query from a file or stdin is refused to a role without merges
    if any(GH_FROM_FILE.search(w) or w == "--input" or w.startswith("--input=") for w in words):
        return "sends GitHub's API a query the guard cannot read, from a file or stdin"
    # RULE: a graphql query in a variable or a substitution is refused
    if substitutes or any("$" in w for w in words):
        return (
            "sends GitHub's API a query the guard cannot read, from a variable or a command"
            " (write the query, and any value it needs, inline)"
        )
    return "merges or sets a status through GitHub's API" if any(GH_MUTATIONS.search(w) for w in words) else None


def _api_write(path: str, words: list[str]) -> str | None:
    """What a REST `gh api` call to `path` does that only the manager may, or None."""
    writes = _gh_method(words) not in ("GET", "HEAD")
    # RULE: a writing api call to a merge or a status is refused
    if GH_PATH.search(path) and writes:
        return "merges or sets a status through GitHub's API"
    # RULE: a write to the repositorys protection or settings is refused
    if GH_ADMIN.search(path) and writes:
        return "changes the repository's protection or settings through GitHub's API"
    return None


def merge_or_status(command: str) -> str | None:
    """What a command line does through gh that only a role with `merges` may, or None. A gh call
    behind a wrapper, `env`, or a shell's -c or eval is read too."""
    substitutes = "$(" in command or "`" in command
    for raw in _segments(command):
        words, _ = _without_environment(raw)
        if words[:1] in (["echo"], ["printf"]):
            continue
        for i, word in enumerate(words):
            found = _gh_write(words[i + 1 :], substitutes) if _is_gh(word) else None
            if found:
                return found
        for line in _inner(words):
            found = merge_or_status(line)
            if found:
                return found
    return None


def _join(base: str | None, folder: str) -> str:
    """Where `git -C folder` lands from `base`, None being the session's own folder."""
    if base is None or folder.startswith(("/", "~")):
        return folder
    return posixpath.join(base, folder)


def _literal(folder: str) -> bool:
    """Whether a folder after `cd` or -C is written out as it is: no option, no `~user`. Under
    CDPATH a relative folder may be found elsewhere, so only `./` and `../` keep it literal."""
    if (
        not folder
        or folder.startswith("-")
        or (folder.startswith("~") and not folder.startswith(("~/",)) and folder != "~")
    ):
        return False
    relative = not folder.startswith(("/", "~", "./", "../")) and folder not in (".", "..")
    # RULE: a relative cd under cdpath is never followed
    if relative and "CDPATH" in os.environ:
        return False
    return True


def _shape(command: str) -> tuple[bool, str | None]:
    """Whether the command is a plain push the guard can judge, and the folder it runs in: None
    for the session's own folder. The plain shape is `git push <words>` or
    `git -C <folder> push <words>`, after at most one `cd <folder> &&`, on one line, with nothing
    else in it: not even a redirection."""
    # RULE: a git variable in the hook environment fails the plain shape
    if any(name.startswith("GIT_") and name not in HARMLESS_GIT for name in os.environ):
        return False, None
    words = _plain_lines(command)
    if words is None:
        return False, None
    after_cd, folder = _cd_folder(words)
    if not after_cd:
        return False, None
    return _plain_push(words, folder)


def _plain_lines(command: str) -> list[list[str]] | None:
    """The words of the command's one or two lines, split at `&&`, or None when a line holds
    anything unsafe or cannot be read."""
    # The raw command, so a redirection, whose target bash may run as a command, fails the shape.
    text = command.strip(" \t")
    head, joiner, tail = text.partition("&&")
    lines = [head, tail] if joiner else [head]
    # RULE: a second command never rides on a plain push
    if any(UNSAFE.search(line) for line in lines):
        return None
    try:
        return [shlex.split(line) for line in lines]
    except ValueError:
        return None


def _cd_folder(words: list[list[str]]) -> tuple[bool, str | None]:
    """Whether a first line is a plain `cd <folder>`, and that folder; True and None with no
    first line."""
    folder = None
    if len(words) == 2:
        if len(words[0]) != 2 or words[0][0] != "cd" or not _literal(words[0][1]):
            return False, None
        # RULE: a push is judged by the remotes of the folder it runs in
        folder = words[0][1]
    return True, folder


def _plain_push(words: list[list[str]], folder: str | None) -> tuple[bool, str | None]:
    """Whether the last line is `git push <words>` or `git -C <folder> push <words>` in the
    plain shape, and the folder it runs in."""
    # RULE: a git setting given in the environment on the line fails the plain shape
    rest = words[-1][1:] if words[-1][:1] == ["git"] else []
    if rest[:1] == ["-C"]:
        if len(rest) < 2 or not _literal(rest[1]):
            return False, None
        folder, rest = _join(folder, rest[1]), rest[2:]
    if rest[:1] != ["push"]:
        return False, None
    return (True, folder) if _plain_args(rest[1:]) else (False, None)


def _plain_args(args: list[str]) -> bool:
    """Whether every word after `push` is an allowed option or a plain name."""
    for word in args:
        # RULE: a push option outside the allowed few fails the plain shape
        if word.startswith("-") and word not in PUSH_OPTIONS and not LEASE.fullmatch(word):
            return False
        if word.startswith((":", "+", "~")):
            return False
    return True


def _segments(command: str) -> list[list[str]]:
    """The words of each command in a line, with the shell's own quoting read as bash reads it."""
    out = []
    # RULE: a push spelled in the shells own quoting is found
    for segment in PARTS.split(REDIRECTION.sub(" ", _unquoted(command)))[::2]:
        try:
            out.append(shlex.split(segment))
        except ValueError:
            out.append(segment.split())
    return out


def _pushes(
    command: str, alias: Alias | None = None, base: str | None = None, seen: frozenset[str] = frozenset()
) -> list[Push]:
    """Every `git push` in a command line, `git -C dir push` and `NAME=value git push` included.
    A push behind any other wrapper or a git alias is found too, with no words, as one the guard
    could not read word by word. `alias` reads what an alias runs; `base` is the folder the line
    starts in."""
    found = []
    segments = _segments(command)
    alone = _alone(segments)
    for raw in segments:
        words, set_here = _without_environment(raw)
        if len(words) == 2 and words[0] == "cd":
            base = _join(base, words[1])
        elif not words or not _is_git(words[0]):
            # RULE: a push behind a wrapper is never let through unjudged
            if _hidden(words):
                found.append(Push([]))
        else:
            push = _git_push(words[1:], alias if alone and not set_here else None, base, seen)
            if push is not None:
                found.append(push)
    return found


def _alone(segments: list[list[str]]) -> bool:
    """Whether a line runs no command but git and `cd`. Another command on the line may set up
    an alias before git runs, so an alias is followed only on such a line."""
    return sum(1 for words in segments if words[:1] not in ([], ["cd"])) <= 1


def _git_options(rest: list[str], folder: str | None) -> tuple[list[str], str | None, tuple[str, ...]]:
    """The words from git's subcommand on, the folder git runs in, and the names of the settings
    the line gives git with -c or --config-env. Such a setting may define an alias the guard
    cannot read, or make a push delete."""
    settings = []
    while rest and rest[0].startswith("-"):
        option, joined, value = rest[0].partition("=")
        if not joined:
            value = rest[1] if option in GIT_VALUES and len(rest) > 1 else ""
        if option in ("-C", "--git-dir"):
            folder = _join(folder, value)
        if option in ("-c", "--config-env"):
            settings.append(value.split("=", 1)[0])
        rest = rest[2:] if not joined and option in GIT_VALUES else rest[1:]
    return rest, folder, tuple(settings)


def _runs_a_command(rest: list[str]) -> bool:
    """Whether git's own subcommand, with its words, runs a command or shell text from the line:
    `rebase -x`, `bisect run`, `submodule foreach` or `difftool --extcmd`, in any spelling."""
    forms = RUNS_A_COMMAND.get(rest[0], ())
    for word in rest[1:]:
        name = word.partition("=")[0]
        # a short `-x` may be joined to other letters or to its value, as in `-ix` or `-xmake`
        short = "-x" in forms and word.startswith("-") and not word.startswith("--") and "x" in word
        # git takes any unambiguous start of a long option, so `--ex` is `--exec`; `--e` is not
        shortened = name.startswith("--") and len(name) > 3 and any(form.startswith(name) for form in forms)
        if name in forms or short or shortened:
            return True
    return False


def _git_push(words: list[str], alias: Alias | None, base: str | None, seen: frozenset[str]) -> Push | None:
    """The push one `git` command runs, with the words after `push`, or None when it runs none.
    `alias` is None when the line may have set up an alias the guard cannot read. A push through
    an alias, or through a subcommand the guard cannot place, comes back with no words, so it is
    never in the plain shape."""
    rest, folder, settings = _git_options(words, base)
    if not rest:
        return None
    if rest[0] == "push":
        return Push(rest[1:], settings)
    if rest[0] in GIT_COMMANDS:
        # RULE: a git subcommand that runs a command named on the line is taken as a push
        return Push([]) if _runs_a_command(rest) else None
    name = rest[0].lower()
    runs = alias(rest[0], folder) if alias is not None and not settings and name not in seen else None
    # RULE: a subcommand the guard cannot place is taken as a push
    if runs is None:
        return Push([])
    line = runs[1:] if runs.startswith("!") else f"git {runs}"
    # RULE: a git alias is judged by what it runs
    return Push([]) if _pushes(line, alias, folder, seen | {name}) else None


def _flags(args: list[str]) -> tuple[str, list[str]]:
    """The letters of a push's short options, run together, and the names of its long ones,
    each without its value."""
    flags = [a for a in args if a.startswith("-")]
    short = "".join(f[1:] for f in flags if not f.startswith("--"))
    names = [f[2:].split("=", 1)[0] for f in flags if f.startswith("--")]
    return short, names


def _deletes(push: Push) -> bool:
    """Whether a push deletes a branch: by option, by the start of one, by a setting given with
    it, or by a refspec with nothing before its colon."""
    short, names = _flags(push.args)
    # RULE: any start of a deleting long option deletes
    if any(name and full.startswith(name) for name in names for full in DELETING) or "d" in short:
        return True
    # RULE: a deleting setting given before push deletes
    if any(DELETING_SETTING.fullmatch(name) for name in push.settings):
        return True
    return any(word.lstrip("+").startswith(":") for word in _positional(push.args)[1:])


def _set_up_to_delete(
    plain: bool, folder: str | None, push: Push, deletes_set_up: Callable[[str | None, str | None], bool] | None
) -> bool:
    """Whether the clone a plain push runs in has a deleting refspec or a mirror set up for its
    remote. A push in any other shape is refused or asked on its shape alone."""
    if not plain or deletes_set_up is None:
        return False
    positional = _positional(push.args)
    # RULE: a delete set up in the clones own settings is refused
    return deletes_set_up(folder, positional[0] if positional else None)


def _configured_deletes(git: Callable[..., str | None], remote: str) -> bool:
    """Whether a remote's settings make a push to it delete: a refspec with nothing before its
    colon, or a mirror."""
    refspecs = (git("config", "--get-all", f"remote.{remote}.push") or "").splitlines()
    mirror = (git("config", "--bool", "--get", f"remote.{remote}.mirror") or "").strip()
    return mirror == "true" or any(r.strip().lstrip("+").startswith(":") for r in refspecs)


def same_repository(url: str, repository: str) -> bool:
    """Whether a push address is the GitHub repository `owner/name`: the owner compared as
    GitHub does, without case, the name exactly, and the whole path, never a part of it."""
    # RULE: a push address is the same repository only when its whole GitHub path matches
    match = GITHUB.fullmatch(url.strip())
    if not match:
        return False
    path = match.group(1).removesuffix("/").removesuffix(".git")
    owner, _, name = repository.partition("/")
    return path.count("/") == 1 and path.split("/")[0].lower() == owner.lower() and path.split("/")[1] == name


def _owner_of(url: str) -> str | None:
    """The owner a GitHub push address names, without case, or None for any other address."""
    match = GITHUB.fullmatch(url.strip())
    return match.group(1).split("/")[0].lower() if match else None


def _fork_only(push: Push, upstream: str, remote_url: Callable[[str], str | None], default: str) -> str | None:
    """Why a push in fork-only mode is refused, or None when it may go. Any repository of the
    upstream's owner is refused, not only the upstream itself."""
    positional = _positional(push.args)
    target = positional[0] if positional else default
    # RULE: a fork-only push to an address written in the command is refused
    if "/" in target or ":" in target:
        return (
            f"Pushing to the address {target} is refused: name the remote instead, such as `fork`, "
            "so the guard can read where it really goes."
        )
    urls = remote_url(target)
    # RULE: a push whose address cannot be read is refused
    if urls is None:
        return (
            f"Pushing to {target} is refused: the guard could not read where it goes. "
            "Check the remote with `git remote -v` and the clone's settings with `git config --list --local`."
        )
    unread = [url for url in urls.splitlines() if _owner_of(url) is None]
    # RULE: a fork-only push to an address that is not plainly on GitHub is refused
    if unread or not urls.strip():
        return (
            f"Pushing to {target} ({unread[0] if unread else 'no address'}) is refused: the guard could not "
            "read where it goes. A contribute session pushes to a fork named by a plain GitHub address, "
            "such as git@github.com:<you>/<repo>.git or https://github.com/<you>/<repo>."
        )
    return _reaches_upstream(urls, upstream)


def _reaches_upstream(urls: str, upstream: str) -> str | None:
    """Why a push to these addresses is refused when one is a repository of the upstream's
    owner, or None."""
    owner = upstream.partition("/")[0].lower()
    reached = [url for url in urls.splitlines() if _owner_of(url) == owner]
    # RULE: a contribute session never pushes to the upstream repository
    if reached:
        url = reached[0]
        return (
            f"Pushing to {url} is refused: it is a repository of {owner}, who owns {upstream}, and a "
            "contribute session pushes only to your own fork. "
            "Fork it with `gh repo fork --remote --remote-name fork`, push there, "
            f"then `gh pr create --repo {upstream}`. "
            f"For a role that works on the owner's own repository, the owner sets {TURN_ON} in its role entry."
        )
    return None


def _named_elsewhere(push: Push, folder: str | None) -> str | None:
    """What an own-clone push names besides origin in the session's own folder, or None."""
    positional = _positional(push.args)
    if positional and positional[0] != "origin":
        return f"the target {positional[0]} instead of origin"
    if folder is not None:
        return f"another folder, {folder}"
    return None


def _own_clone(
    push: Push, upstream: str, remote_url: Callable[[str], str | None], folder: str | None = None
) -> tuple[str, str]:
    """A push in own-clone mode: refused when the clone does not push to the role's repository,
    and otherwise asked. `folder` is where it runs, when that is not the session's own folder."""
    origin = remote_url("origin")
    pushes_to = origin.splitlines() if origin else []
    # RULE: in own-clone mode a clone that does not push to the role's repository is refused
    if not pushes_to or not all(same_repository(url, upstream) for url in pushes_to):
        return (
            "deny",
            f"Pushing is refused: this role's settings name {upstream}, "
            f"but the clone's origin pushes to {origin or 'an address the guard could not read'}. "
            "Check it with `git remote get-url --push origin`.",
        )
    own = _named_elsewhere(push, folder)
    why = (
        f"This push names {own}, so it needs your yes."
        if own
        else "Pushes ask you until the guard can tell this session's own branches."
    )
    # RULE: in own-clone mode every push asks the owner
    return ("ask", why)


def _kept(git: Callable[..., str | None]) -> frozenset[str] | None:
    """The branches no builder pushes: main, master and origin's default branch as the clone
    knows it, or None when the clone does not know that branch."""
    head = git("symbolic-ref", "--short", "refs/remotes/origin/HEAD") or ""
    return KEPT | {head.removeprefix("origin/")} if head.startswith("origin/") else None


def _destination(spec: str, git: Callable[..., str | None]) -> str | None:
    """The branch of origin a refspec writes, or None when it may write anything else: a full
    `<src>:refs/heads/<name>`, or a bare branch of this clone while origin has no push refspec."""
    src, colon, dst = spec.partition(":")
    if colon:
        name = dst.removeprefix("refs/heads/")
        full = dst.startswith("refs/heads/") and BRANCH_NAME.fullmatch(src) and BRANCH_NAME.fullmatch(name)
        return name if full else None
    name = spec.removeprefix("refs/heads/")
    # RULE: a bare branch is refused while origin has a push refspec of its own
    if git("config", "--get-all", "remote.origin.push") is not None or not BRANCH_NAME.fullmatch(name):
        return None
    branch = git("rev-parse", "--verify", "--quiet", f"refs/heads/{name}")
    tag = git("rev-parse", "--verify", "--quiet", f"refs/tags/{name}")
    return name if branch is not None and tag is None else None


def _own_branch_push(
    command: str, push: Push, upstream: str, remote_url: Callable[[str], str | None], git: Callable[..., str | None]
) -> str | None:
    """Why a push in branches mode is refused, or None when it goes with no box."""
    why = _options_refused(command, push)
    if why:
        return why
    positional = _positional(push.args)
    if positional[:1] != ["origin"] or len(positional) < 2:
        return "it does not name origin and a branch"
    return _origin_refused(remote_url, upstream) or _specs_refused(positional[1:], git)


def _options_refused(command: str, push: Push) -> str | None:
    """Why a branches-mode push carries too much: a git option before `push`, or a push option
    beyond the few."""
    # RULE: a push option or git option outside the few is refused
    if _segments(command)[-1][:2] != ["git", "push"] or any(
        word.startswith("-") and word not in BRANCH_OPTIONS for word in push.args
    ):
        return "it carries an option beyond -u, -q and -v, or a git option before push"
    return None


def _origin_refused(remote_url: Callable[[str], str | None], upstream: str) -> str | None:
    """Why origin is not the role's own repository, by every address a push to it really uses."""
    urls = (remote_url("origin") or "").splitlines()
    # RULE: a clone whose origin is not the role's repository pushes nothing
    if not urls or not all(same_repository(url, upstream) for url in urls):
        return f"origin does not push only to {upstream}"
    return None


def _specs_refused(specs: list[str], git: Callable[..., str | None]) -> str | None:
    """Why a refspec of a branches-mode push may write a ref no builder writes, or None."""
    kept = _kept(git)
    if kept is None:
        return "the clone does not know origin's default branch; run `git remote set-head origin --auto`"
    for spec in specs:
        name = _destination(spec, git)
        # RULE: only a branch of this clone reaches a branch of origin
        if name is None:
            return f"{spec} is not a branch of this clone, or `<src>:refs/heads/<name>` in full"
        # RULE: main master and batch branches are never pushed
        if name in kept or name.startswith(BATCH):
            return f"{name} is not a builder's branch"
    return None


def _in_branches(
    command: str,
    push: Push,
    plain: bool,
    reader: Reader | None,
    git: Callable[..., str | None] | None,
    upstream: str,
) -> tuple[str, str] | None:
    """A push in branches mode: None for a builder's own branch, and otherwise a refusal."""
    if not plain or reader is None or git is None:
        why: str | None = f"it is not a lone push the guard can read, such as {SHAPE}"
    else:
        why = _own_branch_push(command, push, upstream, reader[0], git)
    # RULE: any other push is refused not asked
    return ("deny", f"This push is refused: {why}. A builder pushes `git push -u origin <branch>`.") if why else None


def decide(
    command: str,
    upstream: str,
    own_clone: bool,
    remote_url: Callable[[str], str | None],
    default_remote: Callable[[], str],
    in_folder: Callable[[str], Reader | None] | None = None,
    alias: Alias | None = None,
    only_deletes: bool = False,
    deletes_set_up: Callable[[str | None, str | None], bool] | None = None,
    merges: bool = False,
    merges_only: bool = False,
    branches: Callable[[str | None], Callable[..., str | None]] | None = None,
) -> tuple[str, str] | None:
    """("deny" or "ask", why) for a command with a push or a merge in it, or None when it may run.
    `branches`, given in branches mode, runs git in the folder a push runs in.
    `in_folder` reads another folder's remotes, or answers None when it cannot; `alias` reads
    what a git alias runs. With `only_deletes`, a readable push is judged only on whether it
    deletes a branch. `deletes_set_up(folder, remote)` says whether the clone's own settings
    make a push delete. Without `merges`, a merge or a status write through gh is refused; with
    `merges_only`, nothing else is judged."""
    found = None if merges else merge_or_status(command)
    # RULE: a merge or a status write through gh is refused to a role without merges
    if found is not None:
        return ("deny", f"This command {found}. Only the manager merges or sets a check result: ask the manager.")
    if merges_only:
        return None
    pushes = _pushes(command, alias)
    if not pushes:
        return None
    plain, folder = _shape(command)
    # RULE: a push that deletes a branch is refused in every mode
    if any(_deletes(push) for push in pushes) or _set_up_to_delete(plain, folder, pushes[0], deletes_set_up):
        return ("deny", "This push would delete a branch, and sessions never delete branches. Ask the owner.")
    if only_deletes:
        # RULE: without the guard a push the guard cannot read is refused
        return None if plain else ("deny", f"This push is not in a plain shape the guard can judge. Run {SHAPE}.")
    if branches is not None:
        reader = _reader_for(folder, (remote_url, default_remote), in_folder)
        return _in_branches(command, pushes[0], plain, reader, branches(folder), upstream)
    return _by_remotes(pushes[0], plain, folder, upstream, own_clone, (remote_url, default_remote), in_folder)


def _reader_for(folder: str | None, own: Reader, in_folder: Callable[[str], Reader | None] | None) -> Reader | None:
    """How to read the remotes of the folder a push runs in, or None when they cannot be read."""
    if folder is None:
        return own
    return in_folder(folder) if in_folder is not None else None


def _by_remotes(
    push: Push,
    plain: bool,
    folder: str | None,
    upstream: str,
    own_clone: bool,
    own: Reader,
    in_folder: Callable[[str], Reader | None] | None,
) -> tuple[str, str] | None:
    """A push judged by where it goes: asked or refused when it is not plain or its folder's
    remotes cannot be read, and otherwise by the role's push mode. `own` reads the session's
    own folder, `in_folder` any other."""
    # RULE: only a push in the plain shape is judged by its remotes
    if not plain:
        if own_clone:
            return ("ask", f"This push is not in a plain shape the guard can judge, such as {SHAPE}.")
        return (
            "deny",
            f"This push is refused: the guard can tell whether a push reaches {upstream}, not your own "
            f"fork, only in a plain shape. Run {SHAPE}.",
        )
    reader = _reader_for(folder, own, in_folder)
    if reader is None:
        if own_clone:
            return ("ask", f"This push runs in another folder, {folder}, whose remotes the guard could not read.")
        return (
            "deny",
            f"Pushing from another folder, {folder}, is refused: the guard could not read whether it "
            f"pushes to {upstream}. Check that the folder is a clone, then push again.",
        )
    if own_clone:
        return _own_clone(push, upstream, reader[0], folder)
    reason = _fork_only(push, upstream, reader[0], reader[1]())
    return ("deny", reason) if reason else None


def refusal(
    command: str,
    upstream: str,
    remote_url: Callable[[str], str | None],
    default_remote: Callable[[], str],
) -> str | None:
    """Why `command` must not run in fork-only mode, or None when it may."""
    verdict = decide(command, upstream, False, remote_url, default_remote)
    return verdict[1] if verdict else None


def _git_at(path: str) -> Callable[..., str | None]:
    """Git in the clone at `path`, through the bridge's safe git: its output, or None."""

    def git(*args: str) -> str | None:
        try:
            out = safe_git.run("-C", path, *args, capture_output=True, text=True, timeout=10, check=True)
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() or None

    return git


def _reader(path: str) -> Reader:
    """How to read the remotes of the clone at `path`, through the bridge's safe git."""
    git = _git_at(path)

    def default_remote() -> str:
        pushed = git("rev-parse", "--abbrev-ref", "@{push}")
        return pushed.split("/", 1)[0] if pushed else "origin"

    return (lambda name: git("remote", "get-url", "--push", "--all", name)), default_remote


def answer(
    hook_input: dict[str, Any],
    upstream: str,
    own_clone: bool = False,
    only_deletes: bool = False,
    merges: bool = False,
    merges_only: bool = False,
    stay_in: str | None = None,
    branches: bool = False,
) -> dict[str, Any]:
    """Claude Code's hook answer: a refusal, a question, or nothing so the command runs.
    `stay_in` is a builder's own folder: its gh and git stay with the upstream there. With
    `branches`, a builder's own branch goes to origin and any other push is refused.
    A guard that fails anywhere while judging refuses, saying what to do."""
    if hook_input.get("tool_name") != "Bash":
        return {}
    if _LOAD_ERROR is not None:
        return _crashed(_LOAD_ERROR, hook_input)
    try:
        modes = {"merges": merges, "merges_only": merges_only, "stay_in": stay_in, "branches": branches}
        return _judged(hook_input, upstream, own_clone, only_deletes, **modes)
    except Exception as failed:  # noqa: BLE001 - whatever went wrong, the command is refused with the next step
        # RULE: a guard that cannot decide refuses and says what to do
        return _crashed(failed, hook_input)


CRASH_REFUSED = (
    "the push guard failed ({kind}) while checking this command, so it is refused;"
    " run it in a simpler form, or tell the manager the exact command and this line"
)


def _beside(name: str) -> ModuleType:
    """A file of the bridge's beside this one that uses the standard library only, loaded by its
    path from this file's own folder and put in no list of loaded modules."""
    spec = importlib.util.spec_from_file_location(f"_guard_{name}", Path(__file__).with_name(f"{name}.py"))
    if spec is None or spec.loader is None:
        raise ImportError(f"{name}.py is not beside the push guard")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _note_crash(failed: BaseException, hook_input: dict[str, Any]) -> None:
    """One line in the box log for a crash refusal: when, which session, and what failed where,
    never the command. The hooks' one writer is loaded here, in a try of its own, so a broken or
    missing writer costs the line and never the refusal."""
    session = str(hook_input.get("session_id") or "")
    # RULE: a guard crash line that cannot be written never undoes the refusal
    with contextlib.suppress(Exception):
        writer = _beside("crash_line")
        # RULE: the push guard hands its crash to the one crash writer
        writer.write(failed, "push guard", session)


def _crashed(failed: BaseException, hook_input: dict[str, Any] | None = None) -> dict[str, Any]:
    kind = type(failed).__name__
    # RULE: a push guard crash refusal leaves a line in the box log
    _note_crash(failed, hook_input or {})
    return _said(("deny", CRASH_REFUSED.format(kind=kind)))


def _judged(
    hook_input: dict[str, Any],
    upstream: str,
    own_clone: bool,
    only_deletes: bool,
    *,
    merges: bool,
    merges_only: bool,
    stay_in: str | None,
    branches: bool,
) -> dict[str, Any]:
    command = str((hook_input.get("tool_input") or {}).get("command", ""))
    cwd = str(hook_input.get("cwd") or ".")
    # RULE: only a role that keeps to its own folder is held to its own repository
    elsewhere = home_repo.refusal(command, upstream, stay_in, cwd) if stay_in else None
    if elsewhere:
        return _said(("deny", elsewhere))

    def in_folder(folder: str) -> Reader | None:
        path = os.path.join(cwd, os.path.expanduser(folder))
        return _reader(path) if os.path.isdir(path) else None

    def alias(name: str, folder: str | None) -> str | None:
        path = cwd if folder is None else os.path.join(cwd, os.path.expanduser(folder))
        return _git_at(path)("config", "--get", f"alias.{name}")

    def deletes_set_up(folder: str | None, remote: str | None) -> bool:
        path = cwd if folder is None else os.path.join(cwd, os.path.expanduser(folder))
        return _configured_deletes(_git_at(path), remote or _reader(path)[1]())

    def git_in(folder: str | None) -> Callable[..., str | None]:
        return _git_at(cwd if folder is None else os.path.join(cwd, os.path.expanduser(folder)))

    remote_url, default_remote = _reader(cwd)
    verdict = decide(
        command,
        upstream,
        own_clone,
        remote_url,
        default_remote,
        in_folder,
        alias=alias,
        only_deletes=only_deletes,
        deletes_set_up=deletes_set_up,
        merges=merges,
        merges_only=merges_only,
        branches=git_in if branches else None,
    )
    return _said(verdict)


def _said(verdict: tuple[str, str] | None) -> dict[str, Any]:
    if verdict is None:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": verdict[0],
            "permissionDecisionReason": verdict[1],
        }
    }


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m claude_voice.guard")
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--push-mode", default="fork-only")
    parser.add_argument("--merges", action="store_true")
    parser.add_argument("--stay-in", default=None)
    options = parser.parse_args()
    try:
        hook_input = json.load(sys.stdin)
    except ValueError:
        return 0
    mode = options.push_mode
    try:
        out = answer(
            hook_input,
            options.upstream,
            own_clone=mode == OWN_CLONE,
            only_deletes=mode == NO_DELETES,
            merges=options.merges,
            merges_only=mode == MERGES_ONLY,
            stay_in=options.stay_in,
            branches=mode == BRANCHES,
        )
    except Exception as failed:  # noqa: BLE001 - the command is refused with the next step
        # RULE: a guard that fails outside its judges still refuses
        out = _crashed(failed, hook_input)
    if out:
        sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
