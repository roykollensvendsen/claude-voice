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

It uses the standard library only, and nothing from the bridge, so the hooks' own failures
cannot reach it.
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

#: The bridge's box log (boxes.LOG) and the cause the doctor counts (session_hook.CRASH_CAUSE).
#: Named again here, since this file may import nothing of the bridge's.
BOX_LOG = "~/.local/state/claude-voice/boxes.jsonl"
CRASH_CAUSE = "hook-crash"
#: Each hook this file starts, by the word that names it, and how the refusal names it.
HOOKS = {"session": "session hook", "guard": "push guard"}
START_REFUSED = "the {name} could not start ({kind}), so this command is refused; tell the manager the exact command"


def _session() -> Callable[[Sequence[str]], int]:
    """The session hook's main, loaded by its path, as a script without a package: so it loads
    its helpers from beside it with the standard library only, as when it ran on its own."""
    path = Path(__file__).with_name("session_hook.py")
    spec = importlib.util.spec_from_file_location("_hook_entry_session_hook", path)
    if spec is None or spec.loader is None:
        raise ImportError("session_hook.py is not beside the start file")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main


def _guard() -> Callable[[Sequence[str]], int]:
    """The push guard's main, from the same copy of the code as this file."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    module = importlib.import_module("claude_voice.guard")

    def run(argv: Sequence[str]) -> int:
        sys.argv = [sys.argv[0], *argv]  # the guard reads its options from the command line
        return int(module.main())

    return run


LOADERS: dict[str, Callable[[], Callable[[Sequence[str]], int]]] = {"session": _session, "guard": _guard}


def _note_crash(kind: str, hook: str, session: str) -> None:
    """One line in the box log for a refusal given because the hook could not run: when, which
    session, which hook and what failed, never the command. Writing it never undoes the refusal."""
    at = datetime.now(UTC).isoformat(timespec="seconds")
    line = {"at": at, "session": session, "tool": "Bash", "cause": CRASH_CAUSE, "kind": kind, "hook": hook}
    # RULE: a start file line that cannot be written never undoes the refusal
    with contextlib.suppress(Exception):
        path = os.path.expanduser(BOX_LOG)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as out:
            out.write(json.dumps(line) + "\n")


def _session_id() -> str:
    """The session id from the hook's input, when it is still there to read."""
    try:
        return str(json.load(sys.stdin).get("session_id") or "")
    except Exception:  # noqa: BLE001 - input that cannot be read names no session
        return ""


def _refused(kind: str, hook: str) -> dict[str, Any]:
    _note_crash(kind, hook, _session_id())
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": START_REFUSED.format(name=hook, kind=kind),
        }
    }


def is_session_hook(command: str) -> bool:
    """Whether a written hook command runs the session hook, through this file or on its own."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    names = [Path(word).name for word in words]
    through = any(a == "hook_entry.py" and b == "session" for a, b in zip(names, names[1:], strict=False))
    return through or "session_hook.py" in names


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    word = args[0] if args else ""
    hook = HOOKS.get(word, "safety hook")
    try:
        run = LOADERS[word]()
    except Exception as failed:  # noqa: BLE001 - whatever stops the hook loading, the command is refused
        # RULE: a hook that cannot be loaded refuses every command
        out = _refused(type(failed).__name__ if word in LOADERS else "UnknownHook", hook)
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
