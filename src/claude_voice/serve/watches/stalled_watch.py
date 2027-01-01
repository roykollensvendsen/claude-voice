"""The waiting-question watch: what a manager, and the voice, hear of a question left waiting.

build_server builds the stalled watch and its tmux reader, and calls `register` once, after every
name these read is bound. The watch loop runs the `tell_stalled` it returns; the tests call it too.
"""

from __future__ import annotations

import asyncio
import functools
import subprocess
import threading
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

from ... import answers, api, config, events, org, prompts, renames, stalled
from ...presence import Presence
from ...sessions import SessionManager
from ...store import SessionNotFound, Store

Placer = Callable[[dict[str, Any]], Any]
ManagersOf = Callable[[org.Programme | None, list[dict[str, Any]], Any], list[str]]


def _text_ok(programme: org.Programme | None) -> bool:
    """Whether a waiting question's own text may go into the line about it."""
    return programme is None or programme.stalled_prompt_text


def _session_wait(
    d: dict[str, Any],
    rows: list[dict[str, Any]],
    place: Placer,
    managers_of: ManagersOf,
    live_question: Callable[[dict[str, Any]], stalled.Asked | None],
    holds: Callable[[str], bool],
) -> tuple[stalled.Waiting, list[str]]:
    """A running session waiting on a box, with the names its manager answers to."""
    changed = d["statusUpdatedAt"]
    at = place(d)
    names = managers_of(at.programme, rows, place)
    sid = str(d.get("sessionId"))
    item = stalled.Waiting(
        f"{sid}:{changed}",
        str(d.get("name")),
        changed / 1000,
        functools.partial(live_question, d),
        holds(sid),
        _text_ok(at.programme),
        bool(names),
    )
    return item, names


def _approval_wait(
    req: dict[str, Any],
    since: float,
    store: Store,
    rows: list[dict[str, Any]],
    place: Placer,
    managers_of: ManagersOf,
) -> tuple[stalled.Waiting, list[str]]:
    """One of the bridge's own sessions waiting on an approval, with its manager's names."""
    # RULE: an approval for an unknown session does not silence the others
    try:
        own = store.get_session(req["session_id"])
    except SessionNotFound:
        own = {}
    at = place({"cwd": own.get("project_path"), "name": own.get("label")})
    names = managers_of(at.programme, rows, place)
    asked = stalled.Asked(f"{req.get('tool')}: {req.get('input')}", ["Yes", "No"])
    path = own.get("project_path")
    label = str(own.get("label") or (Path(str(path)).name if path else "a session"))
    read = functools.partial(stalled.same, asked)
    item = stalled.Waiting(f"approval:{req['id']}", label, since, read, True, _text_ok(at.programme), bool(names))
    return item, names


def register(
    *,
    watcher: events.LiveWatcher,
    looking: threading.Lock,
    in_flight: set[asyncio.Future[Any]],
    prompt_book: prompts.Book,
    projects_dir: Path,
    manager: SessionManager,
    store: Store,
    presence: list[Presence],
    org_now: Callable[[], org.Chart],
    managers_of: Callable[[org.Programme | None, list[dict[str, Any]], Any], list[str]],
    reachable: Callable[[], list[dict[str, Any]]],
    tell_one: Callable[..., Awaitable[None]],
    stalled_settings: config.StalledPrompt,
    watching_stalled: stalled.Watch,
    read_tmux: Callable[[list[str]], str],
) -> Callable[[], Coroutine[Any, Any, None]]:
    """The waiting-question step, as `tell_stalled`. `presence` is the bridge's own one-item list,
    read when the step runs."""
    panes = renames.Tmux(run=read_tmux)  # only ever asked where a session runs, never to type
    approvals_seen: dict[str, float] = {}  # when each of the bridge's own approvals was first seen

    def pane_question(d: dict[str, Any]) -> stalled.Asked | None:
        """The question on the session's tmux pane, read and never typed into; None when it is
        in no pane or shows none."""
        found = panes.pane(int(d["pid"])) if d.get("pid") else None
        if found is None:
            return None
        try:
            return stalled.parse_pane(stalled.read_pane(found[1], read_tmux))
        except (OSError, subprocess.SubprocessError):
            return None

    def live_question(d: dict[str, Any]) -> stalled.Asked | None:
        """What a waiting session asks: from the prompt the bridge holds or its transcript, else
        from its pane."""
        box = answers.waiting_on(d, prompt_book, projects_dir)
        if box and box.get("question"):
            return stalled.Asked(str(box["question"]), [str(o.get("label")) for o in box["options"]])
        held = prompt_book.items.get(box["prompt_id"]) if box and box.get("prompt_id") else None
        if held is not None:
            return stalled.Asked(f"{held.get('tool')}: {held.get('input')}", ["Yes", "No"])
        return pane_question(d)

    def holds(sid: str) -> bool:
        """Whether a hook holds a prompt of this session, so it can be answered by voice."""
        open_ones = (p for p in prompt_book.items.values() if p["session"] == sid and prompt_book.answerable(p))
        return any(prompt_book.hook_waits(p) for p in open_ones)

    def waiting_now() -> list[tuple[stalled.Waiting, list[str]]]:
        """Each prompt a session waits on, with the names its manager answers to."""
        rows = reachable()
        place = org_now().placer()
        out = [
            _session_wait(d, rows, place, managers_of, live_question, holds)
            for d in rows
            if d.get("status") == "waiting" and isinstance(d.get("statusUpdatedAt"), int | float)
        ]
        pending = manager.approvals.pending() if manager.approvals is not None else []
        now = manager.clock()
        for key in list(approvals_seen):
            if key not in {r["id"] for r in pending}:
                del approvals_seen[key]
        for req in pending:
            since = approvals_seen.setdefault(req["id"], now)
            out.append(_approval_wait(req, since, store, rows, place, managers_of))
        return out

    def stalled_now() -> list[tuple[str, str]]:
        """Each line for a manager, with the name it goes to; the voice's lines are recorded here."""
        found = waiting_now()
        names = {item.key: who for item, who in found}
        away = presence[0].away(app_open=api.HUB.listening())
        to_managers, to_voice = watching_stalled.look([item for item, _ in found], away)
        with looking:  # a look writes the same database; wait for it rather than share it
            for text in to_voice:
                watcher.record("claude-voice", "stalled_prompt", text)
        return [(name, line) for item, line in to_managers for name in names.get(item.key, [])]

    async def tell_stalled() -> None:
        """Say once that a session has waited past the limit on a question while nobody is at
        the laptop (docs/event-api.md, "A question left waiting")."""
        if not stalled_settings.enabled:
            return
        for name, line in await asyncio.to_thread(stalled_now):
            # RULE: a line to a manager about a waiting question never holds up the watch
            sent = asyncio.ensure_future(tell_one(name, line))
            in_flight.add(sent)
            sent.add_done_callback(in_flight.discard)

    return tell_stalled
