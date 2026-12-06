"""OpenCode's adapter, step 2 of the harness layer: list, read and alive, read-only.

The adapter talks to the owner's OpenCode server only through `opencode api <operation>`,
run from the bridge process as an argv list. It never handles the server's password or
address. The child gets PATH, HOME, XDG_* and LANG only, so no bridge token reaches it, and
the request goes in on stdin as one JSON value, so no text from the voice becomes an argv
word. An id from the voice must look like OpenCode's own before any call.

The JSON shapes read here are the adapter's reading of OpenCode's API. Step 0's recorded
fixtures pin them. Starting, sending and stopping come in step 3.

The contract's types sit here until the harness layer's base module lands.
"""

from __future__ import annotations

import builtins
import json
import re
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

State = Literal["working", "idle", "waiting", "ended"]

#: The operations step 2 uses. Each only reads.
READ_ONLY = frozenset({"session.list", "session.active", "session.message.list"})
OPERATION = re.compile(r"[a-z]+(?:\.[a-z]+)+")
SESSION_ID = re.compile(r"ses_[A-Za-z0-9]{1,64}")
KEPT = ("PATH", "HOME", "LANG")
SECONDS = 15.0


@dataclass(frozen=True)
class Session:
    harness: str
    id: str
    name: str
    folder: str
    state: State
    started: float | None
    pid: int | None


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "assistant"]
    text: str
    mark: str


class Unavailable(RuntimeError):
    """OpenCode did not answer; the message never carries its output."""


def environment(env: Mapping[str, str]) -> dict[str, str]:
    """The child's environment: PATH, HOME, XDG_* and LANG, nothing else."""
    # RULE: opencode runs with only path home xdg and lang
    return {k: v for k, v in env.items() if k in KEPT or k.startswith("XDG_")}


def api(
    operation: str,
    body: Mapping[str, Any],
    *,
    env: Mapping[str, str],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Any:
    """One `opencode api` call, its request on stdin, its JSON answer back."""
    if not OPERATION.fullmatch(operation):
        raise ValueError(f"not an OpenCode operation: {operation!r}")
    try:
        done = runner(
            ["opencode", "api", operation],
            input=json.dumps(dict(body)),
            capture_output=True,
            text=True,
            env=environment(env),
            timeout=SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unavailable(f"opencode api {operation} could not run ({type(e).__name__})") from None
    if done.returncode != 0:
        raise Unavailable(f"opencode api {operation} failed with exit code {done.returncode}")
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise Unavailable(f"opencode api {operation} gave no JSON") from None


def _checked(session: str) -> str:
    # RULE: an id that is not opencodes is refused before opencode is called
    if not SESSION_ID.fullmatch(session):
        raise ValueError(f"not an OpenCode session id: {session!r}")
    return session


def _text(message: Mapping[str, Any]) -> str:
    parts = message.get("parts") or []
    return "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("type") == "text")


class OpenCode:
    """The owner's OpenCode sessions, read through `run(operation, body)`."""

    harness = "opencode"

    def __init__(self, run: Callable[[str, Mapping[str, Any]], Any]) -> None:
        self._run = run

    def _active(self) -> set[str]:
        return {str(s) for s in self._run("session.active", {}) or []}

    def list(self) -> list[Session]:
        active = self._active()
        found = []
        for row in self._run("session.list", {}) or []:
            created = (row.get("time") or {}).get("created")
            state: State = "ended" if row.get("time_archived") else "working" if row["id"] in active else "idle"
            found.append(
                Session(
                    harness=self.harness,
                    id=str(row["id"]),
                    name=str(row.get("title") or ""),
                    folder=str(row.get("directory") or ""),
                    state=state,
                    started=created / 1000 if isinstance(created, int | float) else None,
                    pid=None,
                )
            )
        return found

    def read(self, session: str, since: str | None = None) -> builtins.list[Turn]:
        rows = self._run("session.message.list", {"sessionID": _checked(session)}) or []
        turns = []
        for row in rows:
            info = row.get("info") or {}
            role = info.get("role")
            if role in ("user", "assistant"):
                turns.append(Turn(role=role, text=_text(row), mark=str(info.get("id", ""))))
        marks = [t.mark for t in turns]
        return turns[marks.index(since) + 1 :] if since in marks else turns

    def alive(self, session: str) -> bool:
        return _checked(session) in self._active()

    def start(self, *args: object, **kwargs: object) -> str:
        raise NotImplementedError("starting an OpenCode session comes in step 3")

    def send(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("sending to an OpenCode session comes in step 3")

    def stop(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("stopping an OpenCode session comes in step 3")
