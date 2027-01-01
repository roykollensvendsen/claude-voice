"""The temporary disk step of the watch: a level passed is news once, and each manager is told
its own folders on a task of its own."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from claude_voice.serve.watches import refusal_watch


class Watcher:
    def __init__(self):
        self.news = []

    def record(self, session, kind, said):
        self.news.append((session, kind, said))


def _steps(monkeypatch, said, told):
    watcher, in_flight = Watcher(), set()
    monkeypatch.setattr(
        refusal_watch.temp_disk, "to_managers", lambda watch, rows, placer, address: [("work", "disk is 91% full")]
    )

    async def tell_one(name, text, what):
        told.append((name, text, what))

    steps = refusal_watch.register(
        watcher=watcher,
        temp_watch=SimpleNamespace(look=lambda: said),
        looking=threading.Lock(),
        in_flight=in_flight,
        refusals=None,
        org_now=lambda: SimpleNamespace(placer=lambda: None),
        tell_one=tell_one,
        reachable=list,
        address=lambda row: "",
    )
    return steps, watcher, in_flight


async def test_each_manager_is_told_of_a_full_temporary_disk_on_a_task_of_its_own(monkeypatch):
    told = []
    (_, tell_temp_disk, _, _), watcher, in_flight = _steps(monkeypatch, "the temporary disk is 91% full", told)
    await tell_temp_disk()
    await asyncio.gather(*list(in_flight))
    assert told == [("work", "disk is 91% full", "the temporary disk")]
    assert watcher.news == [("claude-voice", "temp_disk", "the temporary disk is 91% full")]
    assert not in_flight  # a finished message leaves the set it was kept in


async def test_a_disk_below_every_level_tells_nobody(monkeypatch):
    told = []
    (_, tell_temp_disk, _, _), watcher, in_flight = _steps(monkeypatch, None, told)
    await tell_temp_disk()
    assert told == [] and watcher.news == [] and not in_flight


def test_no_refusal_log_queues_nothing(monkeypatch):
    (_, _, queue_refusals, _), watcher, _ = _steps(monkeypatch, None, [])
    assert queue_refusals() == [] and watcher.news == []
