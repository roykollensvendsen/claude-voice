"""The stuck, role-stall and no-record watches: what peers, managers and the voice hear of a
session that can't ask and is stuck, a role with no movement, and a builder with no record.

build_server builds the stuck watch, since a refusal it counts reads it at once, and calls
`register` once, after every name these read is bound. The watch loop runs the three `tell_`
steps it returns; the tests call them too.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

from ... import api, backlog, binding_gap, claims, config, denials, events, idle, org, redact, role_stall, roles, stuck
from ...presence import Presence
from ...sessions import SessionManager
from ...transcript_files import transcript_path

Step = Callable[[], Coroutine[Any, Any, None]]


def register(
    *,
    watcher: events.LiveWatcher,
    looking: threading.Lock,
    in_flight: set[asyncio.Future[Any]],
    projects_dir: Path,
    manager: SessionManager,
    presence: list[Presence],
    role_table: Callable[[], dict[str, dict[str, Any]]],
    launched_roles: Callable[[], dict[str, tuple[str, denials.Proc]]],
    stuck_settings: config.Stuck,
    watching_stuck: stuck.Watch,
    watching_idle: idle.Watch,
    org_now: Callable[[], org.Chart],
    managers_of: Callable[[org.Programme | None, list[dict[str, Any]], Any], list[str]],
    reachable: Callable[[], list[dict[str, Any]]],
    address: Callable[[dict[str, Any]], str],
    tell_one: Callable[..., Awaitable[None]],
    roles_off: bool = False,
) -> tuple[Step, Step, Step]:
    """The three steps, as `(tell_stuck, tell_role_stall, tell_unbound)`. `presence` is the
    bridge's own one-item list, read when a step runs. With `roles_off` the two steps that
    watch roles do nothing (ADR-CV-029)."""

    def never_asks(entry: dict[str, Any]) -> bool:
        """Whether a roles entry starts its session in the mode that never asks."""
        try:
            return roles.permission_mode(entry) == roles.DONT_ASK
        except LookupError:
            return False

    def stuck_looks(rows: list[dict[str, Any]], place: Any) -> list[stuck.Seen]:
        """One look at each running session the bridge launched from a role that never asks."""
        launched, table = launched_roles(), role_table()
        out = []
        for d in rows:
            sid = str(d.get("sessionId"))
            name = launched.get(sid, ("", None))[0]
            # RULE: only a session launched from a role that never asks is watched for being stuck
            if not name or not never_asks(table.get(name, {})):
                continue
            size, open_tool = stuck.transcript_state(transcript_path(projects_dir, d["cwd"], sid))
            at = place(d)
            code = at.programme.code if at.programme else ""
            out.append(stuck.Seen(sid, name, code, str(d.get("status")), size, open_tool))
        return out

    def stuck_now() -> list[tuple[str, str]]:
        """Each peer line with the name it goes to; the voice's lines are recorded here."""
        chart, rows = org_now(), reachable()
        place = chart.placer()
        spells = watching_stuck.look(stuck_looks(rows, place))
        if not spells:
            return []
        away = presence[0].away(app_open=api.HUB.listening())
        running = [
            stuck.Peer(str(d.get("sessionId")), getattr(place(d).programme, "code", ""), address(d)) for d in rows
        ]
        out = []
        for spell in spells:
            # RULE: a stuck session that is quiet reaches the voice only while the owner is away
            if not spell.needs_away or away:
                with looking:  # a look writes the same database; wait for it rather than share it
                    watcher.record(spell.seen.session, "stuck", redact.mask(spell.to_voice(watching_stuck.limits)))
            out += [(name, spell.peer_line()) for name in stuck.peers(spell, running)]
        return out

    async def tell_stuck() -> None:
        """Say once that a session that can't ask is stuck, and tell the others of its programme
        not to wait on it (docs/event-api.md, "A session that can't ask, stuck")."""
        if not stuck_settings.enabled:
            return
        for name, line in await asyncio.to_thread(stuck_now):
            # on a task of its own, like a line about a waiting question, so it holds up nothing
            peer_told = asyncio.ensure_future(tell_one(name, line))
            in_flight.add(peer_told)
            peer_told.add_done_callback(in_flight.discard)

    watching_roles = role_stall.Watch(clock=manager.clock)

    def session_look(d: dict[str, Any]) -> role_stall.Session:
        sid = str(d.get("sessionId"))
        size, open_tool = stuck.transcript_state(transcript_path(projects_dir, d["cwd"], sid))
        return role_stall.Session(sid, str(d.get("status")), size, open_tool)

    def taken_codes(p: org.Programme) -> set[str]:
        """The roles holding a live claim, and the codes on the taken lines of `p`'s work list.
        Only a code that is one of `p`'s roles is used after this; a holder is never text a
        session wrote, only the role the claims door proved."""
        # RULE: a live claim with no movement for 30 min tells the manager once
        held = {str(c["holder"]) for c in claims.Claims(manager.store, lambda _role: None).live()}
        if not p.backlog:
            return held
        try:
            return held | backlog.taken(backlog.text(watching_idle.state, p.backlog))
        except (backlog.Outside, OSError):
            return held

    def taken_roles(chart: org.Chart, rows: list[dict[str, Any]], place: Any) -> list[role_stall.Taken]:
        """Each role a taken item names, with its running sessions."""
        out = []
        for p in chart.programmes:
            codes = taken_codes(p)
            # RULE: a taken mark names a role only by its exact code in that programme
            for r in (r for r in p.roles if r.code in codes):
                mine = [d for d in rows if place(d).programme is p and place(d).role is r]
                out.append(role_stall.Taken(p.code, r.code, r.name, tuple(session_look(d) for d in mine)))
        return out

    def role_stall_now() -> list[tuple[str, str]]:
        """Each line for a manager about a role with no movement, with the name it goes to."""
        chart, rows = org_now(), reachable()
        place = chart.placer()
        flags = watching_roles.look(taken_roles(chart, rows, place))
        by_code = {p.code: p for p in chart.programmes}
        return [(name, f.to_manager()) for f in flags for name in managers_of(by_code[f.programme], rows, place)]

    async def tell_role_stall() -> None:
        """Tell a programme's manager once that a role has shown no movement on a taken item
        (docs/org-chart.md, "A role with no movement")."""
        for name, line in await asyncio.to_thread(role_stall_now):
            # on a task of its own, like the other lines to a manager, so it holds up nothing
            role_told = asyncio.ensure_future(tell_one(name, line))
            in_flight.add(role_told)
            role_told.add_done_callback(in_flight.discard)

    unbound_told = binding_gap.Gap()

    def unbound_now() -> list[tuple[str, str]]:
        """(manager, line) for each builder newly seen running with no record from the bridge."""
        chart, rows = org_now(), reachable()
        place, bound = chart.placer(), launched_roles()
        found: dict[str, org.Programme | None] = {}
        for d in rows:
            at = place(d)
            if at.role is not None and at.role.builds() and str(d.get("sessionId")) not in bound:
                found[str(d.get("name") or d.get("sessionId"))] = at.programme
        fresh = unbound_told.new(found)
        return [(lead, binding_gap.line(name)) for name in fresh for lead in managers_of(found[name], rows, place)]

    async def tell_unbound() -> None:
        """Tell a programme's manager once of each builder that runs with no record (#403)."""
        for name, line in await asyncio.to_thread(unbound_now):
            sent = asyncio.ensure_future(tell_one(name, line, what="a builder with no record"))
            in_flight.add(sent)
            sent.add_done_callback(in_flight.discard)

    # RULE: with roles off the watchers of roles tell no one
    if roles_off:
        return tell_stuck, _quiet, _quiet
    return tell_stuck, tell_role_stall, tell_unbound


async def _quiet() -> None:
    """A watch step of a group that is switched off: it looks at nothing and tells no one."""
