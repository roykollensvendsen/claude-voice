"""The idle watch: what a programme's manager, and the voice, hear when builders sit idle.

build_server builds the three watches, since other parts read their state, and calls `register`
once, after every name these read is bound. The watch loop runs the `tell_idle` it returns; the
tests call it too.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from ... import claims, events, idle, org, quiet

log = logging.getLogger("claude_voice")  # the bridge's own log, as before the move


def register(
    *,
    watcher: events.LiveWatcher,
    looking: threading.Lock,
    in_flight: set[asyncio.Future[Any]],
    store: Any,
    org_now: Callable[[], org.Chart],
    reachable: Callable[[], list[dict[str, Any]]],
    address: Callable[[dict[str, Any]], str],
    deliver: Callable[[str, str], Awaitable[dict[str, Any]]],
    manager_delivery_seconds: float,
    watching_idle: idle.Watch,
    watching_one_idle: idle.RoleWatch,
    watching_quiet: quiet.Watch,
) -> Callable[[], Coroutine[Any, Any, None]]:
    """The idle step, as `tell_idle`."""

    def live_claims() -> list[dict[str, Any]] | None:
        """The live claims; None when the record cannot be read just now."""
        try:
            return claims.Claims(store, lambda _role: None).live()
        except sqlite3.Error:
            return None

    def idle_now() -> tuple[list[tuple[idle.Flag | idle.RoleFlag, list[str]]], list[idle.Flag]]:
        """Each flag for a manager with the names its sessions answer to, and each for the voice,
        recorded as news here."""
        chart = org_now()
        rows = reachable()
        place = chart.placer()
        whole, to_voice = watching_idle.look(chart, rows, place)
        one_idle = watching_one_idle.look(chart, rows, place, live_claims())
        # RULE: one idle builder holding nothing is told to its manager beside the whole programme flag
        to_managers: list[idle.Flag | idle.RoleFlag] = [*whole, *one_idle]
        silent = watching_quiet.look(chart, rows, place)
        with looking:  # a look writes the same database; wait for it rather than share it
            for flag in to_voice:
                watcher.record(flag.programme.code, "idle_builders", flag.to_voice())
            for quiet_flag in silent:
                watcher.record(quiet_flag.programme.code, "silent_manager", quiet_flag.to_voice())

        def managers(flag: idle.Flag | idle.RoleFlag) -> list[str]:
            def leads(d: dict[str, Any]) -> bool:
                at = place(d)
                return at.programme is flag.programme and at.role is not None and at.role.code == "manager"

            return [address(d) for d in rows if leads(d)]

        return [(flag, managers(flag)) for flag in to_managers], to_voice

    async def tell_idle() -> None:
        """Tell each programme's manager, and the voice where the programme asks, that every
        builder has sat idle while work waits (docs/org-chart.md, "Idle builders")."""
        to_managers, _ = await asyncio.to_thread(idle_now)
        for flag, names in to_managers:
            if not names:
                log.info("idle builders in %s; no manager is running to tell", flag.programme.code)
            for name in names:
                # RULE: a delivery to a manager never holds up the watch
                tell_manager(flag, name)

    def tell_manager(flag: idle.Flag | idle.RoleFlag, name: str) -> None:
        """Send one manager the flag on a task of its own, so a courier that hangs holds up
        nothing else; a message the courier never tried is tried again next minute."""

        async def bounded() -> dict[str, Any]:
            try:
                # RULE: a delivery to a manager gives up after its time
                return await asyncio.wait_for(deliver(name, flag.to_manager()), manager_delivery_seconds)
            except TimeoutError:  # it may still arrive, so it is not sent again
                return {"delivered": None, "detail": "no answer in time; it may have arrived"}

        sent = asyncio.ensure_future(bounded())
        in_flight.add(sent)

        def done(task: asyncio.Future[Any]) -> None:
            in_flight.discard(task)
            out = task.result() if not task.cancelled() and task.exception() is None else {}
            said = out.get("detail") if out.get("delivered") is None else out.get("delivered")
            log.info("idle builders in %s told to %s: %s", flag.programme.code, name, said)
            # RULE: a message the courier never tried is sent again next minute
            if not out.get("delivered") and out.get("attempted") is False:
                (watching_idle if isinstance(flag, idle.Flag) else watching_one_idle).again(flag.key)

        sent.add_done_callback(done)

    return tell_idle
