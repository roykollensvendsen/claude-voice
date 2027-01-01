"""The news watch: each look at the running sessions, and what the open streams hear of it.

build_server calls `register` once, after every name a look reads is bound, and binds the two
functions it returns. The watch loop runs both, each inside `background_step`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ... import api, events, prompts
from ...transcript_files import transcript_path
from ...tree import SessionTree

log = logging.getLogger("claude_voice")  # the bridge's own log, as before the move


def register(
    *,
    watcher: events.LiveWatcher,
    tree: SessionTree,
    tree_version: list[str],
    last_check: list[str],
    looking: threading.Lock,
    prompt_book: prompts.Book,
    live_dir: Path,
    projects_dir: Path,
    built_at: float,
    keep_roster: Callable[[], None],
    tell_programmes: Callable[[], None],
    tell_hints: Callable[[dict[str, Any]], None],
    fleet_recap: Callable[[], dict[str, Any]],
    update_state: Callable[[], dict[str, Any]],
    live_sessions: Callable[[], list[dict[str, Any]]],
    numbered_turns: Callable[[dict[str, Any]], list[dict[str, Any]]],
) -> tuple[Callable[[], None], Callable[[], None]]:
    """The look and the prompt sweep, as `(check, sweep_prompts)`."""
    transcript_sizes: dict[str, int] = {}

    def sweep_prompts() -> None:
        """Close the prompts no hook waits on any more, so the phone stops showing them."""
        for prompt_id, how in prompt_book.sweep(events.read_live(live_dir)):
            log.info("prompt %s closed: %s", prompt_id, how)

    def check() -> None:
        """Look at the running sessions and the tree's shape; record what changed.
        Returns at once when a look is already under way, which records the same changes."""
        # RULE: a question about news does not wait for a look already under way
        if not looking.acquire(blocking=False):
            return
        try:
            watcher.check()
            keep_roster()
            version = tree.build()["version"]
            if tree_version and tree_version[0] != version:
                watcher.record("claude-voice", "tree_changed", version)
            tree_version[:] = [version]
            last_check[:] = [datetime.now(UTC).isoformat(timespec="seconds")]
            if api.HUB.listening():
                tell_programmes()
                recap = fleet_recap()  # notes each session's state, and announces the ones that changed
                tell_hints(recap)
                update_state()  # and each step of an update under way
                announce_new_turns()
        finally:
            looking.release()

    def announce_new_turns() -> None:
        """Tell open streams which running session wrote something new. A transcript is only
        read once it has grown, or on first sight when it was written since the bridge started,
        so a quiet session costs one look at its size."""
        for d in live_sessions():
            sid, cwd = str(d.get("sessionId")), str(d.get("cwd"))
            path = transcript_path(projects_dir, cwd, sid)
            try:
                stat = path.stat()
            except OSError:
                continue
            size = stat.st_size
            seen = transcript_sizes.get(sid)
            transcript_sizes[sid] = size
            # RULE: a quiet session costs one look at its size even on the first look
            if seen is None and stat.st_mtime < built_at:
                continue  # last written before the bridge started; the page has read it all
            # A session seen for the first time is announced too: after a restart the page reads
            # the open session as soon as the stream is back, while this first look takes seconds,
            # and a turn written in between would otherwise wait for the session's next one.
            # RULE: a turn written during the first look is still announced
            if seen is not None and size <= seen:
                continue
            turns = numbered_turns(d)
            if turns:
                api.HUB.publish("output", {"session": sid, "index": turns[-1]["index"], "role": turns[-1]["role"]})

    return check, sweep_prompts
