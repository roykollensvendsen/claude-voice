"""The session hook: two routine steps a session may take without asking the owner.

Claude Code runs it before every shell command in the bridge's repositories (a
PreToolUse hook). It lets through:

- a plain remove whose every target lies inside the session's own scratchpad;
- an issue filed in one of the repositories of the session's own programme, whose
  title and body hold no variable, no secret's shape and none of the owner's
  personal terms, and whose body file is in the scratchpad or tracked by git.

Every other recursive remove, however it is spelled, and every other issue, it asks
the owner about. A single-file rm and `git rm` keep the rules they always had. It
refuses a git setting that runs code, and a push that deletes or forces a branch
on the remote. All other commands it leaves to Claude Code's own rules. When it
cannot tell, it asks.

It runs as ``python3 -I session_hook.py --repos owner/name,... [--terms FILE]``,
with the standard library only, so a broken bridge environment cannot stop it.
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any


def _beside(name: str) -> ModuleType:
    """A module of the bridge's that sits beside this file and uses the standard library only,
    loaded by its path: run as a script, this file has no package to import from."""
    # RULE: the session hook loads its helpers by path and registers none
    spec = importlib.util.spec_from_file_location(f"_session_hook_{name}", Path(__file__).with_name(f"{name}.py"))
    if spec is None or spec.loader is None:
        raise ImportError(f"{name}.py is not beside the session hook")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Claude Code runs this file with the system's python3, where the bridge's package isn't installed.
# RULE: the session hook runs with the standard library only
#: Why a file the hook loads from beside it failed to load; every shell command is then refused.
_LOAD_FAILED = ""
if __package__:
    from . import safe_git, shell_text, steering
else:
    try:
        safe_git = _beside("safe_git")
        shell_text = _beside("shell_text")
        steering = _beside("steering")
    except Exception as failed:  # noqa: BLE001 - the hook still answers, refusing
        # RULE: a helper that cannot load leaves every command refused
        _LOAD_FAILED = type(failed).__name__

ALLOW, ASK, DENY = "allow", "ask", "deny"

#: Anything that chains, pipes, redirects or substitutes: such a command is never let through.
CONTROL = re.compile(r"[;&|<>`\n\r]|\$\(")
#: Anything the shell would expand: the hook cannot know what it names, so it asks.
EXPANDS = re.compile(r"[*?\[\]{}~$]")
#: Quotes and backslashes, which the shell takes away before it runs a word.
QUOTING = re.compile(r"[\"'\\]")
#: What makes the shell build a word: a variable, a substitution or a glob.
BUILT = re.compile(r"[$`*?\[\]{}]")
#: A word that ends a shell command, so the next word is a command again.
SEPARATORS = re.compile(r"[;&|()`\n]")
REMOVE_OPTIONS = re.compile(r"-[rRf]+|--recursive|--force")
#: The secret files the rules refuse to read: the same list as permissions.json's secrets.files.
SECRET_FILES = (
    "*.config/claude-voice/env*",
    "*.config/claude-voice/machines/*",
    "*.config/claude-voice/page-secret*",
    "*.config/dreame*",
    "*.config/tv-mcp*",
    "*.config/heatpump-mcp*",
    "*.config/xbox-mcp*",
    "*.config/ams-mcp*",
    "*.config/mister-mcp*",
    "*.config/garage-door*",
    "*secrets.yaml*",
    "*.config/gh/hosts.yml*",
    "*.claude/.credentials.json*",
    "*.config/messages-mcp/*",
    "*.config/ntfy/*",
    "*.local/share/mautrix-meta/*",
    "*.local/share/synapse/*",
    "*.local/share/sms-bridge/*",
    "*.local/share/ntfy/*",
    "*.local/state/ntfy/*",
    "*.local/state/messages-mcp/sent.jsonl*",
    "*.config/opencode/*",
    "*.local/share/opencode/auth*",
    "*.local/state/opencode/service.json*",
)
#: What a secret looks like: tokens by their prefix, key headers, long hex or base64 runs,
#: and a secret's name set to a value. A 40-character hex run is a commit, and allowed.
SECRET_SHAPES = (
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,})"),
    re.compile(r"\b(?:xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{32,39}|[0-9a-fA-F]{41,})(?![0-9a-fA-F])"),
    re.compile(r"(?=[A-Za-z0-9+/]*[0-9])(?=[A-Za-z0-9+/]*[A-Z])(?=[A-Za-z0-9+/]*[a-z])[A-Za-z0-9+/]{40,}={0,2}"),
    re.compile(r"(?i)\b(?:token|secret|password|passwd|api[_-]?key|client[_-]?secret|access[_-]?key)\s*[:=]\s*\S{6,}"),
)
SESSION_ID = re.compile(r"[0-9a-f][0-9a-f-]{7,63}")
#: The issue commands the hook judges: filing one, and commenting on or closing one.
ISSUE = re.compile(r"\bgh\s+issue\s+(?:create|comment|close)\b")
#: A comment on or close of an issue; the hook asks about these or stays silent.
NOTE = re.compile(r"\bgh\s+issue\s+(?:comment|close)\b")
ISSUE_NUMBER = re.compile(r"[1-9][0-9]{0,6}")
#: A link or a hash: either names an issue apart from the repository flag.
ELSEWHERE = re.compile(r"://|github\.com|#")
#: The flags a comment or close may give, each as a word of its own before its value.
NOTE_FLAGS = {
    "comment": {"--body-file": "body_file", "-F": "body_file", "--repo": "repo", "-R": "repo"},
    "close": {"--reason": "reason", "-r": "reason", "--repo": "repo", "-R": "repo"},
}
CLOSE_REASONS = frozenset({"completed", "not planned"})
ISSUE_VALUES = {
    "--repo": "repo",
    "-R": "repo",
    "--title": "title",
    "-t": "title",
    "--body": "body",
    "-b": "body",
    "--body-file": "body_file",
    "-F": "body_file",
    "--label": "label",
    "-l": "label",
    "--assignee": "assignee",
    "-a": "assignee",
}


def _tmp_root() -> Path:
    uid = getattr(os, "getuid", lambda: 0)()
    return Path(f"/tmp/claude-{uid}")


def _in_own_scratchpad(target: str, cwd: str, session_id: str, tmp_root: Path) -> bool:
    """Whether `target`, with every link and `..` followed, lies strictly inside
    <tmp root>/<project>/<this session>/scratchpad."""
    if not SESSION_ID.fullmatch(session_id):
        return False
    path = Path(os.path.realpath(os.path.join(cwd, target)))
    try:
        parts = path.relative_to(os.path.realpath(tmp_root)).parts
    except ValueError:
        return False
    return len(parts) >= 4 and parts[1] == session_id and parts[2] == "scratchpad"


def _recursive(word: str) -> bool:
    if word.startswith("--"):
        # RULE: every abbreviation of recursive counts as recursive
        return len(word) >= 3 and "--recursive".startswith(word)
    return word.startswith("-") and bool(re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", word))


FIND_RUNS = ("-exec", "-execdir", "-ok", "-okdir")


def _rm_removes_a_tree(raw: list[str], at: int) -> bool:
    """Whether the rm at raw[at] removes a tree, or cannot be read plainly enough to say."""
    word = raw[at]
    before = QUOTING.sub("", raw[at - 1]) if at else ";"
    if before in FIND_RUNS:
        return True
    if before == "git" and raw[at - 1] == "git":
        return False
    # RULE: a single file rm is exempt only with a plain command word and plain flags
    if word.rsplit("/", 1)[-1] != "rm" or BUILT.search(word):
        return True
    rest = raw[at + 1 :]
    return _flags_may_recurse(rest[: rest.index(";")] if ";" in rest else rest)


def _flags_may_recurse(words: list[str]) -> bool:
    """Whether a command's flags ask for a tree, or are built or quoted so they cannot be read."""
    flags = [w for w in words if QUOTING.sub("", w).startswith(("-", "$"))]
    return any(BUILT.search(w) or QUOTING.search(w) or _recursive(QUOTING.sub("", w)) for w in flags)


#: Programs that run the command after them, so the name to judge comes later.
WRAPPERS = frozenset({"command", "env", "nice", "time", "sudo", "doas", "busybox", "exec", "nohup"})
#: Options of those programs that take the next word as their value.
WRAPPER_VALUES = frozenset({"-u", "-g", "-n", "-C", "-p"})
#: The shell's own words before a command, which the name comes after.
KEYWORDS = frozenset({"{", "!", "if", "then", "elif", "else", "while", "until", "do"})
#: The test command's names: they hold a bracket, but the shell never builds them.
TESTS = frozenset({"[", "[["})
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
#: A flag rm reads as recursive: its own short options only, with r or R among them.
RM_RECURSIVE = re.compile(r"-[fiIdvrR]*[rR][fiIdvrR]*")


def _name_at(words: list[str]) -> int | None:
    """Where a command's name is among its words, past the shell's keywords, NAME=value words
    and wrappers."""
    at, wrapped = 0, False
    while at < len(words):
        plain = QUOTING.sub("", words[at])
        if ASSIGNMENT.match(plain) or words[at] in KEYWORDS:
            at += 1
        elif plain.rsplit("/", 1)[-1] in WRAPPERS:
            at, wrapped = at + 1, True
        elif wrapped and plain.startswith("-"):
            at += 2 if plain in WRAPPER_VALUES else 1
        else:
            return at
    return None


def _rm_would_recurse(word: str) -> bool:
    """Whether rm would read this word, with its quotes taken away, as a recursive flag, or the
    shell builds it so it can't be read: a cluster of rm's own short options with r or R in it
    (another letter makes rm refuse to run), or any start of --recursive, with or without a value."""
    plain = QUOTING.sub("", word)
    if not plain.startswith("-"):
        return False
    # RULE: a quoted word rm would not read as recursive is no flag
    if BUILT.search(word):
        return True
    name = plain.partition("=")[0]
    long = len(name) >= 3 and "--recursive".startswith(name)
    return long or RM_RECURSIVE.fullmatch(plain) is not None


def _built_name_may_recurse(raw: list[str]) -> bool:
    """Whether the shell builds a word, by a glob or a `$`, that may run rm with a tree to remove.
    What such a word names can't be known here. As a command's name, any flag that may recurse
    counts; anywhere else, a later flag rm itself would read as recursive. The second catches a
    name behind a wrapper or keyword this hook does not know."""
    return any(_built_command_may_recurse(words) for words in _commands(raw))


def _commands(raw: list[str]) -> list[list[str]]:
    """The words of each command in a line, split where a `;` stands."""
    commands: list[list[str]] = [[]]
    for word in raw:
        if word == ";":
            commands.append([])
        else:
            commands[-1].append(word)
    return commands


def _built_command_may_recurse(words: list[str]) -> bool:
    """Whether one command's built name, or a built word in it, may run rm with a tree to remove."""
    at = _name_at(words)
    name = words[at] if at is not None else "["  # no name: nothing the shell builds
    # RULE: a remove whose command name the shell builds asks
    if name not in TESTS and BUILT.search(name) and _flags_may_recurse(words[(at or 0) + 1 :]):
        return True
    built = [i for i, word in enumerate(words) if word not in TESTS and BUILT.search(word)]
    # RULE: a built word followed by a flag rm reads as recursive asks
    if any(_rm_would_recurse(later) for i in built for later in words[i + 1 :]):
        return True
    return _wrapped_built_may_recurse(words, at, built)


def _wrapped_built_may_recurse(words: list[str], at: int | None, built: list[int]) -> bool:
    """Whether a command run by a wrapper has a built word followed by any flag that may recurse.
    A wrapper's options are read loosely, so its name may be misplaced: every built word counts."""
    lead = words[: at if at is not None else len(words)]
    wrapped = any(QUOTING.sub("", word).rsplit("/", 1)[-1] in WRAPPERS for word in lead)
    # RULE: behind a wrapper a built word followed by a flag that may recurse asks
    return wrapped and any(_flags_may_recurse(words[i + 1 :]) for i in built)


def removes_a_tree(command: str) -> bool:
    """Whether the command, read after quotes and backslashes are taken away, removes a
    folder with everything in it: rm with a recursive option however rm is reached, a
    remove that find runs, or a tree removal inside another program. A command whose name
    the shell builds counts too, when its flags may ask for a tree. A single-file rm and
    `git rm` are not, and keep the rules they always had."""
    flat = QUOTING.sub("", command)
    if "rmtree" in flat or re.search(r"(?:^|\s)-delete(?=\s|$)", flat):
        return True
    raw = SEPARATORS.sub(" ; ", command).split()
    found = [at for at, word in enumerate(raw) if QUOTING.sub("", word).rsplit("/", 1)[-1] == "rm"]
    return any(_rm_removes_a_tree(raw, at) for at in found) or _built_name_may_recurse(raw)


def _removal(command: str, cwd: str, session_id: str, tmp_root: Path) -> str | None:
    # RULE: any recursive remove asks however it is spelled
    if not removes_a_tree(command):
        return None
    # RULE: a recursive remove is let through only inside the sessions own scratchpad
    if QUOTING.search(command) or CONTROL.search(command) or EXPANDS.search(command):
        return ASK
    targets = _remove_targets(command.split())  # no quoting is left: this is how the shell splits it
    if targets and all(_in_own_scratchpad(t, cwd, session_id, tmp_root) for t in targets):
        return ALLOW
    return ASK


def _remove_targets(words: list[str]) -> list[str]:
    """The paths a plain `rm` removes, or none when it is not one or has an unknown option."""
    if not words or words[0] != "rm":
        return []
    targets, options_done = [], False
    for word in words[1:]:
        if not options_done and word == "--":
            options_done = True
        elif not options_done and word.startswith("-"):
            if not REMOVE_OPTIONS.fullmatch(word):
                return []
        else:
            targets.append(word)
    return targets


def _repo_name(text: str) -> str:
    text = re.sub(r"^(?:https?://|git@)?(?:www\.)?github\.com[/:]", "", text.strip())
    return re.sub(r"\.git/?$", "", text).strip("/").lower()


def _names_a_term(terms: Path | None, texts: Sequence[str], files: Sequence[Path]) -> bool:
    """Whether any text or file holds one of the terms. Only grep's count is read, so the
    terms never reach this process's output. Anything it cannot check counts as a hit."""
    if terms is None or not terms.is_file() or not os.access(terms, os.R_OK):
        return True
    base = ["grep", "-c", "-i", "-F", "-f", str(terms)]
    try:
        for given, data in [([], "\n".join(texts)), *[([str(f)], None) for f in files]]:
            out = subprocess.run(
                [*base, "--", *given], input=data, capture_output=True, text=True, timeout=10, check=False
            )
            if out.returncode != 1 or out.stdout.strip() != "0":
                return True
    except (OSError, subprocess.SubprocessError):
        return True
    return False


def _tracked(file: Path) -> bool:
    """Whether git tracks this file in the repository around it: never an ignored or loose one."""
    try:
        out = safe_git.run(
            "-C",
            str(file.parent),
            "ls-files",
            "--error-unmatch",
            "--",
            file.name,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


def _body_file_may_be_read(file: Path, session_id: str, tmp_root: Path) -> bool:
    real = Path(os.path.realpath(file))
    if any(fnmatch.fnmatchcase(str(real), pattern) for pattern in SECRET_FILES) or ".git" in real.parts:
        return False
    # RULE: a body file under the config folder is asked about
    if real.is_relative_to(os.path.realpath(Path.home() / ".config")):
        return False
    return _in_own_scratchpad(str(real), "/", session_id, tmp_root) or (real.is_file() and _tracked(real))


def _holds_a_secret(texts: Sequence[str], files: Sequence[Path]) -> bool:
    try:
        whole = "\n".join([*texts, *(f.read_text(encoding="utf-8", errors="replace") for f in files)])
    except OSError:
        return True
    return any(shape.search(whole) for shape in SECRET_SHAPES)


def _issue(
    command: str, cwd: str, repos: Sequence[str], terms: Path | None, session_id: str = "", tmp_root: Path = Path("/")
) -> str | None:
    if not ISSUE.search(command):
        return None
    if NOTE.match(command):
        return _issue_note(command, cwd, repos, terms, session_id, tmp_root)
    # RULE: an issue is filed without asking only in the programmes own repositories
    if CONTROL.search(command):
        return ASK
    # RULE: an issue that names a variable or a home folder is asked about
    if "$" in command or "~" in command:
        return ASK
    found = _issue_values(shlex.split(command))
    if found is None or _repo_name(found.get("repo", "")) not in {_repo_name(r) for r in repos}:
        return ASK
    files = [Path(cwd, found["body_file"])] if "body_file" in found else []
    return _issue_text(found, files, terms, session_id, tmp_root)


def _issue_note(
    command: str, cwd: str, repos: Sequence[str], terms: Path | None, session_id: str, tmp_root: Path
) -> str | None:
    """ask, or None to leave a clean comment or close to the folder's own narrow allow lines."""
    if CONTROL.search(command) or "$" in command or "~" in command:
        return ASK
    # RULE: an issue comment or close that names a link or a hash is asked about
    if ELSEWHERE.search(command):
        return ASK
    words = shlex.split(command)
    found = _note_values(words) if words[:3] in (["gh", "issue", "comment"], ["gh", "issue", "close"]) else None
    # RULE: an issue comment or close outside the programmes own repositories is asked about
    if found is None or _repo_name(found["repo"]) not in {_repo_name(r) for r in repos}:
        return ASK
    files = [Path(cwd, found["body_file"])] if "body_file" in found else []
    said = _issue_text(found, files, terms, session_id, tmp_root)
    # RULE: the hook never allows a comment or close on an issue
    return None if said == ALLOW else ASK


def _note_values(words: list[str]) -> dict[str, str] | None:
    """The values of a plain comment on or close of one issue, or None for any other shape."""
    verb, rest = words[2], words[3:]
    # RULE: an issue comment or close names one bare issue number
    if not rest or not ISSUE_NUMBER.fullmatch(rest[0]):
        return None
    pairs = rest[1:]
    if len(pairs) % 2:
        return None
    found: dict[str, str] = {}
    for flag, value in zip(pairs[::2], pairs[1::2], strict=True):
        key = NOTE_FLAGS[verb].get(flag)
        # RULE: an issue comment or close knows only its own flags each apart from its value
        if key is None or key in found or value.startswith("-"):
            return None
        found[key] = value
    # RULE: an issue comment or close gives its repository once and last
    if pairs[-2:-1] not in (["--repo"], ["-R"]):
        return None
    # RULE: an issue comment gives exactly one body file
    if verb == "comment" and "body_file" not in found:
        return None
    return found if found.get("reason", "completed") in CLOSE_REASONS else None


def _issue_values(words: list[str]) -> dict[str, str] | None:
    """The values of a plain `gh issue create` with a title and one body, or None."""
    if words[:3] != ["gh", "issue", "create"]:
        return None
    found: dict[str, str] = {}
    rest = words[3:]
    while rest:
        word = rest.pop(0)
        flag, _, value = word.partition("=") if word.startswith("--") else (word, "", "")
        key = ISSUE_VALUES.get(flag)
        if key is None or (not value and not rest):
            return None
        # RULE: an issue that gives a flag twice is asked about
        if key in found:
            return None
        found[key] = value or rest.pop(0)
    one_body = ("body" in found) != ("body_file" in found)
    if "title" not in found or not one_body or found.get("body_file") == "-":
        return None
    # RULE: an issue assigned to anyone but the session itself is asked about
    return found if found.get("assignee", "@me") == "@me" else None


def _issue_text(found: dict[str, str], files: list[Path], terms: Path | None, session_id: str, tmp_root: Path) -> str:
    """allow when what the issue would publish is safe to publish, else ask."""
    # RULE: an issue whose body file is neither tracked nor in the scratchpad is asked about
    if not all(_body_file_may_be_read(f, session_id, tmp_root) for f in files):
        return ASK
    texts = [found.get("title", ""), found.get("body", ""), found.get("label", "")]
    # RULE: an issue that holds a secret shape is asked about
    if _holds_a_secret(texts, files):
        return ASK
    # RULE: an issue that names a personal term is asked about
    if _names_a_term(terms, texts, files):
        return ASK
    return ALLOW


#: git settings whose value git runs as code, set from any command (runs-as-owner v1.4 §3).
RUNS_CODE = re.compile(
    r"(core\.(hookspath|fsmonitor|sshcommand|pager|editor|askpass|gitproxy)|sequence\.editor"
    r"|gpg\.program|gpg\..+\.program|(credential|alias|include|includeif|filter)\..+"
    r"|diff\.external|diff\..+\.(textconv|command)|(difftool|mergetool)\..+\.cmd|merge\..+\.driver"
    r"|remote\..+\.(uploadpack|receivepack))",
    re.IGNORECASE,
)
#: The one hooks folder a session may point git at: the tracked, reviewed one.
TRACKED_HOOKS = ".githooks"
#: git config options that read rather than set.
CONFIG_READS = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l", "--unset"})


def _sets_code(key: str, value: str | None) -> bool:
    # RULE: a setting that gives a push its branches or makes it a mirror is refused
    if PUSH_SETTINGS.fullmatch(key) and value is not None:
        return True
    if not RUNS_CODE.fullmatch(key) or value is None:
        return False
    # RULE: the session hook lets the contributing setup line through
    return not (key.lower() == "core.hookspath" and value == TRACKED_HOOKS)


def _config_sets_code(words: list[str]) -> bool:
    """Whether `git config ...` sets a key whose value runs."""
    rest = words[words.index("config") + 1 :]
    if CONFIG_READS.intersection(rest):
        return False
    plain, i = [], 0
    while i < len(rest):
        if rest[i] in ("-f", "--file", "--blob"):
            i += 2
            continue
        if not rest[i].startswith("-"):
            plain.append(rest[i])
        i += 1
    return bool(plain) and _sets_code(plain[0], plain[1] if len(plain) > 1 else None)


def _from_environment(words: list[str]) -> list[str]:
    """The keys `git --config-env=KEY=VAR` sets. Their value is unknown here, so even the
    tracked hooks folder can't be told apart from any other."""
    given = [w.removeprefix("--config-env=") for w in words if w.startswith("--config-env=")]
    given += [words[i + 1] for i, w in enumerate(words[:-1]) if w == "--config-env"]
    return [g.partition("=")[0] for g in given]


def _git_sets_code(words: list[str]) -> bool:
    """Whether one git command sets a setting git runs: with -c, from the environment, or by config."""
    overrides = [words[i + 1] for i, w in enumerate(words[:-1]) if w == "-c"]
    if any(_sets_code(*o.partition("=")[::2]) for o in overrides if "=" in o):
        return True
    # RULE: a setting taken from the environment is refused for every key that runs code
    if any(RUNS_CODE.fullmatch(key) for key in _from_environment(words)):
        return True
    if "remote" in words and "add" in words and any(w.startswith("--mirror") for w in words):
        return True
    return "config" in words and _config_sets_code(words)


def runs_code(command: str) -> bool:
    """Whether any git command in `command` sets, for good or for one run, a setting git runs,
    or the command hands git its settings through the environment."""
    # RULE: git settings handed through the environment are refused
    if GIT_CONFIG_VARIABLES.search(command) and not _only_takes_config_away(command):
        return True
    # RULE: a program git would run from the environment is refused
    if GIT_PROGRAM_VARIABLES.search(command):
        return True
    return any(_git_sets_code(["git", *words]) for words in _git_commands(command))


def _only_takes_config_away(command: str) -> bool:
    """Whether every git setting `command` hands through the environment only takes git's config
    away, written literally before one git command that only reads."""
    parts = [part for part in SEPARATORS.split(command) if GIT_CONFIG_VARIABLES.search(part)]
    return all(_takes_config_away(part.split()) for part in parts)


def _takes_config_away(words: list[str]) -> bool:
    """Whether one part of a command is `VAR=value ... git <read>`, with each VAR=value one that only
    takes config away. The words are read as written, so a quoted or built value never matches."""
    at = words.index("git") if "git" in words else len(words)
    prefix, rest = words[:at], words[at + 1 :]
    # RULE: only the exact values that take git's config away pass
    if not prefix or not CONFIG_REMOVERS.issuperset(prefix):
        return False
    if any(GIT_CONFIG_VARIABLES.search(word) for word in rest):
        return False
    # RULE: git's config goes only for a read-only git command
    return _only_reads(rest)


def _only_reads(rest: list[str]) -> bool:
    """Whether the words after `git` start with a subcommand on the read-only list."""
    if rest[:1] == ["config"]:
        return len(rest) > 1 and rest[1] in CONFIG_READ_ONLY
    return bool(rest) and rest[0] in GIT_READS


def _code_setting(command: str) -> str | None:
    # RULE: the session hook refuses any hooks path but the tracked folder
    return DENY if runs_code(command) else None


#: Long push options that remove or overwrite branches on the remote; git takes any unique prefix of one.
PUSH_REMOVES = ("delete", "mirror", "prune", "all")
#: Push options whose value is the next word.
PUSH_VALUES = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
#: git options before the subcommand whose value is the next word.
GIT_VALUES = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"})
#: Settings that give a push its branches or make it a mirror.
PUSH_SETTINGS = re.compile(r"remote\..+\.(push|mirror)", re.IGNORECASE)


#: Shells whose -c string is a command line of its own.
SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh"})
#: Environment variables that hand git settings or a settings file, like -c does.
GIT_CONFIG_VARIABLES = re.compile(r"\bGIT_CONFIG(?:_[A-Z0-9_]+)?\s*=")
#: The only settings of those variables that pass, each with the one value that takes config away.
CONFIG_REMOVERS = frozenset({"GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null"})
#: git subcommands that only read, which may run with git's config taken away.
GIT_READS = frozenset({"status", "diff", "log", "show", "ls-files", "ls-tree", "rev-parse", "cat-file", "check-attr"})
#: The only modes of `git config` that may run with its config taken away.
CONFIG_READ_ONLY = frozenset({"--get", "--get-all", "--list"})
#: Environment variables that name a program, or a folder of programs, git runs. git also falls
#: back on the general pager and editor ones, and less on LESSOPEN, git help on MANPAGER.
#: `git --no-pager` stays open for paging.
GIT_PROGRAM_VARIABLES = re.compile(
    r"\b(?:GIT_(?:SSH_COMMAND|SSH|EXTERNAL_DIFF|PAGER|EDITOR|SEQUENCE_EDITOR|ASKPASS"
    r"|EXEC_PATH|PROXY_COMMAND|TEMPLATE_DIR)|PAGER|EDITOR|VISUAL|SSH_ASKPASS|LESSOPEN|MANPAGER)\s*="
)


def _words(part: str) -> list[str]:
    try:
        return shlex.split(part)
    except ValueError:  # unbalanced quotes: read plainly, never asked about for that alone
        return part.split()


def _inner(words: list[str]) -> str | None:
    """The command line a shell's -c or an eval runs, or None when `words` runs none."""
    names = [os.path.basename(w) for w in words]
    if "eval" in names:
        return " ".join(words[names.index("eval") + 1 :])
    shell = next((i for i, name in enumerate(names) if name in SHELLS), None)
    if shell is None:
        return None
    for i in range(shell + 1, len(words) - 1):
        if words[i].startswith("-") and not words[i].startswith("--") and "c" in words[i]:
            return words[i + 1]
    return None


def _git_commands(command: str, depth: int = 0) -> list[list[str]]:
    """The words after `git` in every git command, whatever runs it: env, VAR=value, timeout and
    the like, a shell's -c string or an eval."""
    found = []
    for part in SEPARATORS.split(command):
        words = _words(part)
        inner = _inner(words)
        # RULE: a git command inside a shells -c string or an eval is read like any other
        if inner is not None and depth < 3:
            found += _git_commands(inner, depth + 1)
            continue
        at = next((i for i, w in enumerate(words) if os.path.basename(w) == "git"), None)
        if at is not None:
            found.append(words[at + 1 :])
    return found


def _push_words(words: list[str]) -> tuple[list[str], list[str]] | None:
    """git's own options and the push's words, or None when the command is not a push."""
    i = 0
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in GIT_VALUES else 1
    if i >= len(words) or words[i] != "push":
        return None
    return words[:i], words[i + 1 :]


def _short_flags_remove(word: str) -> bool:
    """Whether stuck-together short flags, such as -fd, hold one that deletes or forces.
    After -o the rest of the word is its value."""
    for flag in word[1:]:
        if flag == "o":
            return False
        if flag == "d" or (flag == "f" and len(word) > 2):
            return True
    return False


def _push_removes(args: list[str]) -> bool:
    skip = False
    for word in args:
        if skip:
            skip = False
            continue
        if word in PUSH_VALUES or (word.startswith("-") and not word.startswith("--") and word.endswith("o")):
            skip = True
        if _word_removes(word):
            return True
    return False


def _word_removes(word: str) -> bool:
    """Whether one word of a push deletes or forces a branch: a `:` or `+` refspec, or such a flag."""
    if word.startswith((":", "+")):
        return True
    name = word[2:].partition("=")[0]
    if word.startswith("--"):
        return bool(name) and any(full.startswith(name) for full in PUSH_REMOVES)
    return word.startswith("-") and _short_flags_remove(word)


def pushes_away(command: str) -> bool:
    """Whether a git push in `command` deletes or forces a branch on the remote, however it is spelled."""
    for words in _git_commands(command):
        found = _push_words(words)
        if found is None:
            continue
        options, args = found
        settings = [options[i + 1] for i, w in enumerate(options[:-1]) if w in ("-c", "--config-env")]
        settings += [w.partition("=")[2] for w in options if w.startswith("--config-env=")]
        if any(PUSH_SETTINGS.fullmatch(s.partition("=")[0]) for s in settings) or _push_removes(args):
            return True
    return False


def _push(command: str) -> str | None:
    # RULE: a push that deletes or forces a remote branch is refused
    return DENY if pushes_away(command) else None


def _part_words(part: str, depth: int) -> list[str]:
    """A part's words, with any word that is itself a command line read as its words in place:
    the string after a shell's -c, script's -c or the like."""
    found: list[str] = []
    for word in _words(part):
        if depth < 3 and any(c.isspace() for c in word):
            for inner in SEPARATORS.split(word):
                found += _part_words(inner, depth + 1)
        else:
            found.append(word)
    return found


def makes_page_secret(command: str) -> bool:
    """Whether `command` runs `page-secret new`, whatever runs it: a session that made the
    page secret would learn it. It reads command text, so it guards against slips; running each
    session as a system user of its own (#640) is the real fix."""
    for part in SEPARATORS.split(command):
        words = _part_words(part, 0)
        if "page-secret" in words and "new" in words[words.index("page-secret") + 1 :]:
            return True
    return False


def _page_secret(command: str) -> str | None:
    # RULE: the session hook refuses making a page secret in every form
    return DENY if makes_page_secret(command) else None


#: Programs that run a command given after them, often after a value of their own.
LAUNCHERS = WRAPPERS | {"timeout", "stdbuf", "setsid", "ionice", "flock", "xargs", "chrt", "taskset", "unbuffer"}
#: Package runners that fetch and run a program named after them.
RUNNERS = frozenset({"npx", "bunx", "pnpx", "pnpm", "npm", "yarn", "bun"})
#: A runner's own step before the program it fetches: `npm exec`, `pnpm dlx`, `bun x`.
RUNNER_STEPS = frozenset({"exec", "dlx", "x", "run"})
#: Each launcher's own options that take the next word as their value. The same letter means
#: different things to different launchers, so each has its own set.
LAUNCH_VALUES: dict[str, frozenset[str]] = {
    "command": frozenset(),
    "env": frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "time": frozenset({"-f", "-o", "--format", "--output"}),
    "sudo": frozenset({"-u", "-g", "-C", "-p", "-h", "-r", "-t", "-U", "-D", "-R", "-T", "--user", "--group"}),
    "doas": frozenset({"-u", "-C"}),
    "exec": frozenset({"-a"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "ionice": frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}),
    "flock": frozenset({"-w", "-E", "-c", "--timeout", "--conflict-exit-code", "--command"}),
    "xargs": frozenset({"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter"}),
    "chrt": frozenset({"-T", "-P", "-D"}),
    "npx": frozenset({"-p", "-c", "--package", "--call"}),
    "pnpm": frozenset({"-C", "--dir", "--filter"}),
    "npm": frozenset({"-w", "--workspace", "--prefix"}),
}
#: Launchers' options whose value is a whole command line, which is judged as a command.
COMMAND_VALUES: dict[str, frozenset[str]] = {
    "env": frozenset({"-S", "--split-string"}),
    "flock": frozenset({"-c", "--command"}),
    "npx": frozenset({"-c", "--call"}),
}
#: A launcher's own value: a time, a count, a priority, a CPU mask or a CPU list.
LAUNCH_VALUE = re.compile(r"(\d[\d.,-]*[smhd]?|0x[0-9a-fA-F]+)\Z")


def _option_steps(word: str, values: frozenset[str]) -> tuple[int, ...]:
    """How far past `word` the launcher's own words may reach: an option it may or may not give
    a value is read both ways."""
    if ASSIGNMENT.match(word) or LAUNCH_VALUE.match(word) or word == "--" or word.startswith("--") and "=" in word:
        return (1,)
    if word in values:
        return (2,)
    # RULE: an option a launcher may give a value or not is judged both ways
    return (1, 2)


def _past_options(words: list[str], at: int, values: frozenset[str]) -> set[int]:
    """Every place the next word that is no option, value or NAME=value may stand, from `at` on."""
    ends: set[int] = set()
    todo, seen = [at], set()
    while todo:
        at = todo.pop()
        if at in seen:
            continue
        seen.add(at)
        word = words[at] if at < len(words) else ""
        if word.startswith("-") or LAUNCH_VALUE.match(word) or ASSIGNMENT.match(word):
            todo += [at + step for step in _option_steps(word, values)]
        else:
            ends.add(at)
    return ends


def _launched_at(words: list[str], at: int) -> set[int]:
    """Every place the program that the launcher or runner at `at` runs may stand."""
    name = os.path.basename(words[at])
    values = LAUNCH_VALUES.get(name, frozenset())
    found = _past_options(words, at + 1, values)
    if name == "flock":  # flock takes its lock file first
        found = {end for f in found if f < len(words) for end in _past_options(words, f + 1, values)}
    if name in RUNNERS:
        found = {end for f in found for end in _runner_step(words, f, values)}
    return {f for f in found if f < len(words)}


def _runner_step(words: list[str], at: int, values: frozenset[str]) -> set[int]:
    """Past a runner's own step such as `exec` or `dlx`, if one stands at `at`."""
    if at < len(words) and words[at] in RUNNER_STEPS:
        return _past_options(words, at + 1, values)
    return {at}


def _command_values(words: list[str], at: int) -> list[str]:
    """The command lines the launcher at `at` takes as an option's value: given apart, after "=",
    or written straight onto a short option such as `-Sopencode`."""
    options = COMMAND_VALUES.get(os.path.basename(words[at]), frozenset())
    found = []
    for i, word in enumerate(words[at + 1 :], at + 1):
        option, equals, value = word.partition("=")
        if equals and option in options:
            found.append(value)
        elif word in options and i + 1 < len(words):
            found.append(words[i + 1])
        # RULE: a command line written onto a short option is judged as a command
        elif not word.startswith("--") and word[:2] in options and len(word) > 2:
            found.append(word[2:])
    return found


#: How many command lines inside command lines the check reads before it refuses outright.
MAX_DEPTH = 3
#: How deep the reason step reads again, to tell a command that is only too deep from one
#: that runs OpenCode further down. Deeper than this counts as too deep, never as a crash.
REREAD_LIMIT = 32


def _program_is_opencode(words: list[str], depth: int = 0, limit: int = MAX_DEPTH, past: bool = True) -> bool:
    """Whether a command's program is OpenCode: its own name, or the program a launcher or a
    package runner runs, whose base name starts with `opencode`, so `opencode2` and `opencode-ai` too.
    Every reading of the launchers' options is followed, and any that reaches OpenCode counts."""
    start = next((i for i, w in enumerate(words) if not ASSIGNMENT.match(w) and w not in KEYWORDS), None)
    todo, seen = ([] if start is None else [start]), set()
    while todo:
        at = todo.pop()
        if at in seen:
            continue
        seen.add(at)
        name = os.path.basename(words[at])
        if name in LAUNCHERS | RUNNERS:
            if _values_run_opencode(_command_values(words, at), depth, limit, past):
                return True
            # RULE: after a launcher only the program it runs is judged
            todo += _launched_at(words, at)
        elif name.startswith("opencode"):
            return True
    return False


def _too_deep(depth: int, limit: int) -> bool:
    # RULE: a command nested past the depth the check reads is refused
    return depth >= limit


def _values_run_opencode(lines: list[str], depth: int, limit: int, past: bool) -> bool:
    """Whether a launcher's command-line values run OpenCode; values too deep to read count as `past`."""
    if lines and _too_deep(depth, limit):
        return past
    # RULE: the command line a launcher takes as a value is judged as a command
    return any(runs_opencode(line, depth + 1, limit, past) for line in lines)


def _part_runs_opencode(part: str, depth: int, limit: int, past: bool) -> bool:
    words = _words(part)
    inner = _inner(words)
    if inner is None:
        return _program_is_opencode(words, depth, limit, past)
    if _too_deep(depth, limit):
        return past
    return runs_opencode(inner, depth + 1, limit, past)


def runs_opencode(command: str, depth: int = 0, limit: int = MAX_DEPTH, past: bool = True) -> bool:
    """Whether any command in `command`, a shell's -c string or an eval included, runs OpenCode.
    A command nested `limit` layers deep counts as `past`: as one that does, unless told otherwise."""
    return any(_part_runs_opencode(part, depth, limit, past) for part in SEPARATORS.split(command))


def nested_too_deep(command: str) -> bool:
    """Whether `command` is refused only for its depth: read again much deeper, it shows no OpenCode."""
    return runs_opencode(command) and not runs_opencode(command, limit=REREAD_LIMIT, past=False)


def _opencode(command: str) -> str | None:
    # RULE: a command whose program is opencode is refused however it is reached
    return DENY if runs_opencode(command) else None


def decision(hook_input: dict[str, Any], *, tmp_root: Path, repos: Sequence[str], terms: Path | None) -> str | None:
    """allow, ask, deny, or None to leave the command to Claude Code's own rules."""
    if hook_input.get("tool_name") != "Bash":
        return None
    command = str((hook_input.get("tool_input") or {}).get("command", ""))
    cwd = str(hook_input.get("cwd") or "/")
    session_id = str(hook_input.get("session_id") or "")
    for judge in (
        lambda: _opencode(command),
        lambda: _code_setting(command),
        lambda: _push(command),
        lambda: _page_secret(command),
        # RULE: a path spelled in the shell's own quoting is judged as bash reads it
        lambda: steering.judge(shell_text.unquoted(command), cwd, str(Path.home())),
        lambda: _removal(command, cwd, session_id, tmp_root),
        lambda: _issue(command, cwd, repos, terms, session_id, tmp_root),
    ):
        try:
            said = judge()
        except ValueError:  # shlex could not read it
            said = ASK
        if said:
            return said
    return None


REASONS = {
    ALLOW: "a routine step the owner allowed: inside this session's own scratchpad, or an issue in its own programme",
    ASK: "only a remove inside this session's own scratchpad, or a clean issue in its own programme, runs unasked;"
    " a tracked file that steers the next session (skills, CLAUDE.md, AGENTS.md) is only read unasked",
    DENY: "a git setting whose value runs as the owner later (only core.hooksPath .githooks may be set),"
    " or a file that steers the next session, which a session may only read with a plain reader",
}
NOTE_ASKED = (
    "an issue comment or close is left to the folder's rules only as one bare number,"
    " one tracked or scratchpad body file, and the programme's repository given last"
)
PUSH_REFUSED = (
    "a push that deletes or forces a branch on the remote; a branch is deleted only on the owner's yes, "
    "asked through the manager"
)
ISSUE_EXPANDS = (
    "an issue command with $ or ~ in it is asked about, since the shell may change that text;"
    " write the title without $ or ~, and write paths in full, without ~"
)
ISSUE_NO_REPO = "an issue runs unasked only in its own repository; name the repository with --repo owner/name"
#: The repository flag, given as a word of its own or with its value after "=".
REPO_GIVEN = re.compile(r"(?:^|\s)(?:--repo[\s=]|-R\s)")
PAGE_SECRET_REFUSED = "the phone page's secret is made only by the owner, typing `claude-voice page-secret new`"
OPENCODE_REFUSED = (
    "OpenCode, which signs in with the owner's stored login; only the bridge runs it, from its own process"
)
CRASH_REFUSED = (
    "the session hook failed ({kind}) while checking this command, so it is refused;"
    " run it in a simpler form, or tell the manager the exact command and this line"
)


def _note_crash(failed: BaseException, session: str) -> None:
    """One line in the box log for a refusal the hook gave because it failed: when, which session,
    and what failed where, never the command. The hooks' one writer is loaded here by its path, as
    the other helpers are, in a try of its own: a broken or missing writer costs only the line."""
    # RULE: a crash line that cannot be written never undoes the refusal
    with contextlib.suppress(Exception):
        writer = _beside("crash_line")
        # RULE: the session hook hands its crash to the one crash writer
        writer.write(failed, "session hook", session)


def _crashed(failed: BaseException, session: str = "") -> dict[str, Any]:
    kind = type(failed).__name__
    # RULE: a hook crash refusal leaves a line in the box log
    _note_crash(failed, session)
    return _said(DENY, CRASH_REFUSED.format(kind=kind))


NESTED_REFUSED = (
    "a command nested more than three layers deep (bash -c, eval or a launcher's command value),"
    " which the check cannot read; flatten it and run it again"
)


def _deny_reason(command: str) -> str:
    """Why a command was refused, by the judge that refused it."""
    if _push(command):
        return PUSH_REFUSED
    if makes_page_secret(command):
        return PAGE_SECRET_REFUSED
    # RULE: a command too deep to read is refused with its own reason
    if nested_too_deep(command):
        return NESTED_REFUSED
    # RULE: the refusal says opencode acts as the owner
    return OPENCODE_REFUSED if runs_opencode(command) else REASONS[DENY]


def _safe_deny_reason(command: str) -> str:
    """The reason for a refusal; choosing it never undoes the refusal, whatever goes wrong."""
    try:
        return _deny_reason(command)
    except Exception:  # noqa: BLE001 - the refusal stands with the plain reason
        # RULE: choosing the reason never undoes a refusal
        return REASONS[DENY]


def _asked_reason(command: str) -> str:
    """Why an issue command was asked about, naming the fix where one change would let it through."""
    # RULE: an issue asked for dollar or tilde says how to write it
    if set("$~") & set(command):
        return ISSUE_EXPANDS
    # RULE: an issue asked for no repository says to name it
    if not REPO_GIVEN.search(command):
        return ISSUE_NO_REPO
    return NOTE_ASKED if NOTE.search(command) else REASONS[ASK]


def _said(said: str, reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": said,
            "permissionDecisionReason": reason,
        }
    }


def _judged(hook_input: dict[str, Any], *, tmp_root: Path, repos: Sequence[str], terms: Path | None) -> dict[str, Any]:
    if _LOAD_FAILED and hook_input.get("tool_name") == "Bash":
        raise ImportError(_LOAD_FAILED)
    command = str((hook_input.get("tool_input") or {}).get("command", ""))
    said = decision(hook_input, tmp_root=tmp_root, repos=repos, terms=terms)
    if said is None:
        return {}
    reason = _safe_deny_reason(command) if said == DENY else REASONS[said]
    if said == ASK and ISSUE.search(command) and not removes_a_tree(command):
        reason = _asked_reason(command)
    return _said(said, reason)


def answer(hook_input: dict[str, Any], *, tmp_root: Path, repos: Sequence[str], terms: Path | None) -> dict[str, Any]:
    """Claude Code's hook answer. A hook that fails anywhere while judging refuses, saying what to do."""
    try:
        return _judged(hook_input, tmp_root=tmp_root, repos=repos, terms=terms)
    except Exception as failed:  # noqa: BLE001 - whatever went wrong, the command is refused with the next step
        # RULE: a hook that cannot decide refuses and says what to do
        return _crashed(failed, str(hook_input.get("session_id") or ""))


SAMPLE = {"tool_name": "Bash", "session_id": "0" * 8, "cwd": "/", "tool_input": {"command": "rm -r /nowhere"}}


def self_check(command: Sequence[str], run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """Run the hook once, as Claude Code would, and say whether it answers. A hook that
    cannot start leaves every recursive remove inside a repository unasked."""
    try:
        out = run(list(command), input=json.dumps(SAMPLE), capture_output=True, text=True, timeout=10, check=False)
        said = json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        said = None
    # RULE: a hook that does not answer is shown as an error with the fix
    ok = said == ASK
    return {
        "id": "session_hook",
        "title": "The session hook answers",
        "ok": ok,
        "required": False,
        "affects": "the owner's question before a session removes a folder in a repository",
        "detail": "the session hook asked about a sample remove, as it should"
        if ok
        else "the session hook did not answer, so a session could remove folders in a repository unasked",
        "fix": "" if ok else "Run `claude-voice permissions` to write the hook again, and check that python3 runs",
        "fix_url": None,
    }


def _answered(args: argparse.Namespace) -> dict[str, Any]:
    try:
        hook_input = json.load(sys.stdin)
    except ValueError:
        hook_input = {"tool_name": "Bash", "tool_input": {"command": "rm -r"}}
    repos = [r for r in args.repos.split(",") if r]
    return answer(hook_input, tmp_root=args.tmp_root or _tmp_root(), repos=repos, terms=args.terms)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="session_hook.py")
    parser.add_argument("--repos", default="", help="owner/name of each repository of the session's programme")
    parser.add_argument("--terms", type=Path, default=None, help="the owner's personal terms, one per line")
    parser.add_argument("--tmp-root", type=Path, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        out = _answered(args)
    except Exception as failed:  # noqa: BLE001 - the command is refused with the next step
        # RULE: a hook that fails outside its judges still refuses
        out = _crashed(failed)
    if out:
        sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
