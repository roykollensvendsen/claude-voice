"""Claude Code behind the harness contract: today's code, moved, with no change in behaviour.

Each part it uses is handed in, as build_server is handed them, so a test's stand-ins reach it
unchanged. Module helpers are looked up at call time, so a patched one is the one that runs.

The voice tools still read Claude Code's own rows and transcripts through `rows` and
`transcript`. `list`, `read` and `alive` give the same sessions in the contract's words.
"""

from __future__ import annotations

import builtins
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import events
from .base import Session, State, Turn

#: Claude Code's own word for a running session's state, in the contract's words.
STATES: dict[str, State] = {"busy": "working", "waiting": "waiting", "idle": "idle"}


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, builtins.list) else []
    return "\n".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text")


@dataclass(frozen=True)
class ClaudeCode:
    """Claude Code's sessions on this machine: listed from its registry of running sessions,
    started and stopped through its own program, and reached by the courier."""

    live_dir: Path
    start_background: Callable[..., Awaitable[None]]
    stop_background: Callable[[str], Awaitable[None]]
    stop_window: Callable[[int], None]
    deliver: Callable[[str, str], Awaitable[dict[str, Any]]]
    read_transcript: Callable[[str, str | None], builtins.list[Any]]
    harness: str = "claude"

    def rows(self) -> builtins.list[dict[str, Any]]:
        """The running sessions, as Claude Code's registry has them, live processes only."""
        return events.read_live(self.live_dir)

    def list(self) -> builtins.list[Session]:
        """The running sessions, in the contract's words."""
        return [
            Session(
                harness=self.harness,
                id=str(row.get("sessionId") or ""),
                name=str(row.get("name") or ""),
                folder=str(row.get("cwd") or ""),
                state=STATES.get(str(row.get("status")), "idle"),
                started=row["startedAt"] / 1000 if isinstance(row.get("startedAt"), int | float) else None,
                pid=int(row["pid"]),
            )
            for row in self.rows()
        ]

    def alive(self, session: str) -> bool:
        """Whether a session with this id runs now."""
        return any(row.get("sessionId") == session for row in self.rows())

    def transcript(self, session_id: str, folder: str | None) -> builtins.list[Any]:
        """The session's conversation, as its transcript holds it."""
        return self.read_transcript(session_id, folder)

    def read(self, session: str, since: str | None = None) -> builtins.list[Turn]:
        """The session's turns, after the one marked `since` when it is given. A turn's mark is
        its place in the transcript, which Claude Code only ever adds to."""
        folder = next((str(r.get("cwd")) for r in self.rows() if r.get("sessionId") == session), None)
        turns = []
        for place, entry in enumerate(self.transcript(session, folder)):
            message = getattr(entry, "message", None) or {}
            role = message.get("role") or getattr(entry, "type", None)
            if role in ("user", "assistant"):
                turns.append(Turn(role=role, text=_text(message.get("content")), mark=str(place)))
        marks = [t.mark for t in turns]
        return turns[marks.index(since) + 1 :] if since in marks else turns

    async def start(self, folder: str, name: str, **how: Any) -> None:
        """Have Claude Code start a session named `name` in `folder`, as `how` asks."""
        await self.start_background(folder, name, **how)

    async def send(self, name: str, text: str) -> dict[str, Any]:
        """Deliver `text` to the running session named `name`, through the courier."""
        return await self.deliver(name, text)

    async def stop(self, session: dict[str, Any]) -> None:
        """Stop a running session: a background one through Claude Code, a window by its process."""
        if session.get("kind") == "bg":
            await self.stop_background(str(session.get("sessionId")))
        else:  # a window the bridge opened: ending its Claude Code closes it
            self.stop_window(int(session.get("pid") or 0))
