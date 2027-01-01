"""The temporary disk watch and the refusal queue: what managers and refused sessions hear.

build_server calls `register` once, after every name these read is bound, and binds the four
functions it returns. The watch loop runs the two `tell_` ones; the tests call all four.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from ... import events, hook_records, org, temp_disk

Tell = Callable[..., Awaitable[None]]


def register(
    *,
    watcher: events.LiveWatcher,
    temp_watch: temp_disk.Watch,
    looking: threading.Lock,
    in_flight: set[asyncio.Future[Any]],
    refusals: hook_records.Refusals | None,
    org_now: Callable[[], org.Chart],
    tell_one: Tell,
    reachable: Callable[[], list[dict[str, Any]]],
    address: Callable[[dict[str, Any]], str],
) -> tuple[
    Callable[[], list[tuple[str, str]]],
    Callable[[], Coroutine[Any, Any, None]],
    Callable[[], list[tuple[str, str]]],
    Callable[[], Coroutine[Any, Any, None]],
]:
    """The disk and refusal steps, as `(check_temp_disk, tell_temp_disk, queue_refusals, tell_refusals)`."""

    def check_temp_disk() -> list[tuple[str, str]]:
        """Measure the shared temporary disk, read-only, and tell whats_new when it passes a level.
        Returns what each programme's running manager is to hear then, as (address, text)."""
        said = temp_watch.look()
        # RULE: a temporary disk past a level is news for the voice
        if said:
            with looking:  # a look writes the same database; wait for it rather than share it
                watcher.record("claude-voice", "temp_disk", said)
        return temp_disk.to_managers(temp_watch, reachable(), org_now().placer(), address) if said else []

    async def tell_temp_disk() -> None:
        """Measure the disk, and send each manager its own folders on a task of its own. A level
        is said once, so a message that fails is only logged."""
        for name, text in await asyncio.to_thread(check_temp_disk):
            sent = asyncio.ensure_future(tell_one(name, text, what="the temporary disk"))
            in_flight.add(sent)
            sent.add_done_callback(in_flight.discard)

    def queue_refusals() -> list[tuple[str, str]]:
        """Read new refusals from the transcripts; each new row is news the voice reads. Returns
        what each refused session, still running, is to hear: (address, text)."""
        queued = refusals.scan() if refusals else []
        # RULE: a refused call that matches its record is news for the voice
        for row in queued:
            with looking:  # a look writes the same database; wait for it rather than share it
                watcher.record(row.session, "refused", hook_records.said(row))
        return hook_records.messages(queued, reachable(), address) if queued else []

    async def tell_refusals() -> None:
        """Queue new refusals, and tell each refused session on a task of its own that its call
        waits for the owner. A line that fails is only logged: the row still waits."""
        for name, text in await asyncio.to_thread(queue_refusals):
            sent = asyncio.ensure_future(tell_one(name, text, what="a queued refusal"))
            in_flight.add(sent)
            sent.add_done_callback(in_flight.discard)

    return check_temp_disk, tell_temp_disk, queue_refusals, tell_refusals
