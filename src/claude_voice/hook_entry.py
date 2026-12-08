"""The start file both safety hooks run through, so a hook whose own file is broken still refuses.

Claude Code runs a hook as a command and reads its answer from what it prints. This file
loads the hook inside a try, so the hook's own file is checked too. When the hook cannot be
loaded or fails, this file prints a refusal and leaves a line in the bridge's box log, where
the doctor counts it.

It is run by its path, never with ``-m``, so the package need not be importable for this file
to answer.

- ``python3 -I hook_entry.py session --repos owner/name,... [--terms FILE]`` runs the session
  hook with the system's python3, the standard library only, as the hook always ran.
- ``<bridge python> -I hook_entry.py guard --upstream owner/name ...`` runs the push guard from
  the same copy of the code as this file.

Two rules keep it sound, and tests hold both:

- It stays protected: no session may edit it, like every other file a hook loads. A hook's
  answer can be trusted only as far as the code that starts it, so that code must stay as
  the owner installed it.
- It imports only Python's standard library, and nothing from the bridge. Its job is to answer
  when the hook's own code is broken, so it must load on its own, whatever state the rest is in.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import os
import shlex
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: The bridge's box log (boxes.LOG) and the cause the doctor counts (crash_line.CRASH_CAUSE).
#: Named again here, since this file may import nothing of the bridge's.
BOX_LOG = "~/.local/state/claude-voice/boxes.jsonl"
CRASH_CAUSE = "hook-crash"
# RULE: a start file line never follows a link
LOG_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
#: Each hook this file starts, by the word that names it, and how the refusal names it.
HOOKS = {"session": "session hook", "guard": "push guard"}
START_REFUSED = "the {name} could not start ({kind}), so this command is refused; tell the manager the exact command"


def _session() -> Callable[[Sequence[str]], int]:
    """The session hook's main, loaded by its path, as a script without a package: so it loads
    its helpers from beside it with the standard library only, as when it ran on its own."""
    why = unsafe_place(sys.argv[0])  # checks the place before anything beside it is loaded
    # RULE: a session hook start file in a bad place loads nothing beside it
    if why:
        raise UnsafePlace(why)
    path = Path(__file__).with_name("session_hook.py")
    spec = importlib.util.spec_from_file_location("_hook_entry_session_hook", path)
    if spec is None or spec.loader is None:
        raise ImportError("session_hook.py is not beside the start file")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main


PLACE_REFUSED = "the {name} could not start ({why}); fix: {fix}"
#: What `claude-voice permissions` writes is the start file's resolved path, so it mends a path
#: under a link or not written in full. A linked worktree stays one, so it needs a real clone.
WRITTEN_FIX = "run `claude-voice permissions`; it writes the resolved path"
WORKTREE = "linked worktree at "
WORKTREE_FIX = "install the bridge in a real clone, then run `claude-voice permissions` from it"


class UnsafePlace(ImportError):
    """The start file lies where no hook may be loaded from; the message names the spot."""


def unsafe_place(given: str) -> str | None:
    """Why a start file named by this path may not load a hook, naming the first part of the
    path at fault; None when it may. The path must be written in full, every part of it must read
    the same with links followed, and its checkout must not be a linked worktree, which a session
    may change. Both hooks, `claude-voice permissions --check`, the doctor and an update ask this one function."""
    if not os.path.isabs(given):
        return f"a path not written in full: {given}"
    lexical = Path(os.path.normpath(given))
    for part in [*reversed(lexical.parents), lexical]:
        # RULE: the guard package path is written in full and holds no link
        if Path(os.path.realpath(part)) != part:
            return f"symlink at {part}"
    checkout = lexical.parent.parent.parent
    # RULE: the guard package never comes from a linked worktree
    if (checkout / ".git").is_file():
        return f"{WORKTREE}{checkout}"
    return None


def place_fix(why: str) -> str:
    """The fix for a start file in a bad place, by what put it there."""
    # RULE: the fix for a start file in a bad place follows its cause
    return WORKTREE_FIX if why.startswith(WORKTREE) else WRITTEN_FIX


def bridge_src(given: str) -> Path:
    """The folder that holds the bridge's package, worked out from this file's path as Claude Code
    was given it, never from the folder the session is in."""
    why = unsafe_place(given)
    # RULE: a start file in a bad place loads nothing of the bridge
    if why:
        raise UnsafePlace(why)
    return Path(os.path.normpath(given)).parent.parent


def _guard() -> Callable[[Sequence[str]], int]:
    """The push guard's main, from the same copy of the code as this file, and from nowhere else."""
    src = bridge_src(sys.argv[0])  # checks the place before anything of the bridge is imported
    # RULE: the bridge folder goes first on the import path
    sys.path.insert(0, str(src))
    module = importlib.import_module("claude_voice.guard")
    # RULE: the guard is used only when it loaded from the same package as the start file
    if Path(str(module.__file__)).resolve().parent.parent != src:
        raise ImportError("the push guard loaded from another copy of the code")

    def run(argv: Sequence[str]) -> int:
        sys.argv = [sys.argv[0], *argv]  # the guard reads its options from the command line
        return int(module.main())

    return run


LOADERS: dict[str, Callable[[], Callable[[Sequence[str]], int]]] = {"session": _session, "guard": _guard}


def _note_crash(kind: str, hook: str, session: str) -> None:
    """One line in the box log for a refusal given because the hook could not run: when, which
    session, which hook and what failed, never the command. Writing it never undoes the refusal.
    It loads no file to write it, since the files beside it may be the ones that are broken or
    lie in a place a session may change; crash_line.py writes the same line for the hooks."""
    at = datetime.now(UTC).isoformat(timespec="seconds")
    line = {"at": at, "session": session, "tool": "Bash", "cause": CRASH_CAUSE, "kind": kind, "hook": hook}
    # RULE: a start file line that cannot be written never undoes the refusal
    with contextlib.suppress(Exception):
        path = os.path.expanduser(BOX_LOG)
        # RULE: a start file line with no home folder is skipped
        if not os.path.isabs(path):
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with os.fdopen(os.open(path, LOG_FLAGS, 0o600), "a", encoding="utf-8", newline="") as out:
            out.write(json.dumps(line) + "\n")


def _session_id() -> str:
    """The session id from the hook's input, when it is still there to read."""
    try:
        return str(json.load(sys.stdin).get("session_id") or "")
    except Exception:  # noqa: BLE001 - input that cannot be read names no session
        return ""


def _refused(kind: str, hook: str, failed: BaseException | None = None) -> dict[str, Any]:
    _note_crash(kind, hook, _session_id())
    # RULE: a start file in an unsafe place is refused naming the place and the check to run
    if isinstance(failed, UnsafePlace):
        reason = PLACE_REFUSED.format(name=hook, why=failed, fix=place_fix(str(failed)))
    else:
        reason = START_REFUSED.format(name=hook, kind=kind)
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


#: The session hook's own options, each given with a value.
SESSION_OPTIONS = frozenset({"--repos", "--terms", "--tmp-root"})


def session_hook_form(command: str) -> str | None:
    """Which form of the session hook a whole written command is: "new" through this file,
    "old" when it names the hook's own file, or None when it is not the session hook at all.
    The whole command must have the shape the bridge writes; a name found inside it is not enough."""
    found = _form_and_options(command)
    if found is None:
        return None
    form, rest = found
    # RULE: only the whole command the bridge writes counts as the session hook
    if len(rest) % 2 or any(flag not in SESSION_OPTIONS for flag in rest[::2]):
        return None
    return form


def _form_and_options(command: str) -> tuple[str, list[str]] | None:
    """The form a command's start names, and the words after it, when it starts as the bridge writes it."""
    words = _words(command)
    shape = [Path(word).name for word in words[2:4]] if words[1:2] == ["-I"] else []
    if shape == ["hook_entry.py", "session"]:
        return "new", words[4:]
    return ("old", words[3:]) if shape[:1] == ["session_hook.py"] else None


def _words(command: str) -> list[str]:
    """The command's words as the shell splits them; none when it cannot be split."""
    try:
        return shlex.split(command)
    except ValueError:
        return []


def is_session_hook(command: str) -> bool:
    """Whether a written hook command runs the session hook, through this file or on its own."""
    return session_hook_form(command) is not None


def start_kind(command: str) -> str | None:
    """Which hook a written command starts through this file: "session", "guard", or None when
    it does not start through it. The session hook's command must have the whole shape the
    bridge writes; a role's push guard starts the very same file with the word guard."""
    if session_hook_form(command) == "new":
        return "session"
    words = _words(command)
    shape = [Path(word).name for word in words[2:3]] + words[3:4] if words[1:2] == ["-I"] else []
    return "guard" if shape == ["hook_entry.py", "guard"] else None


def start_path(command: str, kind: str) -> str | None:
    """The start file a written command names, as written, when it starts the hook its slot
    holds, "session" or "guard"; None for any other command, the other hook's included."""
    # RULE: a start path is read only from a command of the kind its slot holds
    if start_kind(command) != kind:
        return None
    return _words(command)[2]


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    word = args[0] if args else ""
    hook = HOOKS.get(word, "safety hook")
    try:
        run = LOADERS[word]()
    except Exception as failed:  # noqa: BLE001 - whatever stops the hook loading, the command is refused
        # RULE: a hook that cannot be loaded refuses every command
        out = _refused(type(failed).__name__ if word in LOADERS else "UnknownHook", hook, failed)
        sys.stdout.write(json.dumps(out))
        return 0
    try:
        return run(args[1:])
    except Exception as failed:  # noqa: BLE001 - the hooks catch their own failures; this is the last net
        # RULE: a hook that fails after loading still refuses
        sys.stdout.write(json.dumps(_refused(type(failed).__name__, hook)))
        return 0


if __name__ == "__main__":
    sys.exit(main())
