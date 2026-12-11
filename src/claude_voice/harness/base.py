"""The harness contract: what every coding harness's adapter gives the bridge.

A harness is a program the owner's coding sessions run in, such as Claude Code. Each one has
an adapter that lists its sessions, reads their turns, says whether one is still running, and
starts, sends to and stops one. The bridge reaches a harness only through its adapter, so a new
harness needs a new adapter and no change in any voice tool.

Starting, sending and stopping keep loose types until a second harness does them too.
"""

from __future__ import annotations

import builtins
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

State = Literal["working", "idle", "waiting", "ended"]


@dataclass(frozen=True)
class Session:
    """One session as any harness reports it."""

    harness: str
    id: str
    name: str
    folder: str
    state: State
    started: float | None
    pid: int | None


@dataclass(frozen=True)
class Turn:
    """One turn of a session's conversation. `mark` names it, so a later read can start after it."""

    role: Literal["user", "assistant"]
    text: str
    mark: str


@runtime_checkable
class Adapter(Protocol):
    """One coding harness, behind the contract."""

    harness: str

    def list(self) -> list[Session]: ...

    def read(self, session: str, since: str | None = None) -> builtins.list[Turn]: ...

    def alive(self, session: str) -> bool: ...

    def start(self, *args: Any, **kwargs: Any) -> Any: ...

    def send(self, *args: Any, **kwargs: Any) -> Any: ...

    def stop(self, *args: Any, **kwargs: Any) -> Any: ...
