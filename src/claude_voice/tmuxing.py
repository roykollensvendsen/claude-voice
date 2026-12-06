"""Every tmux command the bridge runs is built here (#627, recovery design v3.2 §1, v3.5 k7).

The bridge is moving its sessions to a tmux server of its own, so another project's plain
`tmux kill-server` can't end them. That only holds if every call names its server, so no
module builds a tmux command but through `argv`, and a test scans the source for one that does.

The caller always says which server: a call aimed at a pane that already exists uses the
server recorded for that pane, and only a new session uses the bridge's own. Nothing here picks
a server by itself. With none given, the call goes to tmux's own default server, as before.
"""

from __future__ import annotations

from collections.abc import Callable

PROGRAM = "tmux"


def argv(*words: str, socket: str | None = None) -> list[str]:
    """tmux with `words`, on the server `socket`: a name (tmux -L), a socket path (tmux -S),
    or None for tmux's own default server."""
    if socket is None:
        return [PROGRAM, *words]
    # RULE: a tmux socket tmux could read as an option is refused
    if not socket or socket.startswith("-"):
        raise ValueError(f"not a tmux socket: {socket!r}")
    # RULE: a tmux socket path is given with -S and a name with -L
    flag = "-S" if "/" in socket else "-L"
    return [PROGRAM, flag, socket, *words]


def recorded(server: str) -> str | None:
    """The socket path of a tmux server as the sessions list records it ("socket,pid"), for
    `argv(socket=...)`; None, so tmux's default server, when none was recorded."""
    socket = server.partition(",")[0]
    # RULE: a recorded tmux server is used only as an absolute socket path
    return socket if socket.startswith("/") else None


def present(find: Callable[[str], str | None]) -> bool:
    """Whether tmux can be found, by `find` (shutil.which or the bridge's own)."""
    return bool(find(PROGRAM))
