"""The update watch: how the latest bridge update ended becomes news for the voice, once.

Taken out of build_server (ADR-CV-026, step 2). The watch loop calls what register returns.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ... import updater
from ..bridge import Bridge


def register(shared: Bridge, *, update_log: Path) -> Callable[[], None]:
    """The step the watch loop runs as "update ended", reading the update's log at update_log."""
    manager, watcher, looking = shared.manager, shared.watcher, shared.looking

    def tell_update_ended() -> None:
        """Tell whats_new how the latest update ended, once: the store keeps which one was told,
        so the restart a working update causes does not tell it again."""
        body = updater.read(update_log)
        if not body or body.get("running") or not body.get("finished_at"):
            return
        ended = str(body["finished_at"])
        # RULE: a finished update is news for the voice once
        if manager.store.get_setting("update:told") == ended:
            return
        said = updater.status(body, running=False)["say"]
        with looking:  # a look writes the same database; wait for it rather than share it
            watcher.record("claude-voice", "update", said)
        manager.store.set_setting("update:told", ended)

    return tell_update_ended
