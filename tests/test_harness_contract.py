"""The harness contract: every adapter gives the bridge the same six things.

Claude Code's adapter is today's code behind the contract. These tests build it from stand-ins,
as build_server is given its parts, so no real session or transcript is touched.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from claude_voice.harness import base
from claude_voice.harness.claude_code import ClaudeCode


def live_row(directory: Path, pid: int, sid: str, status: str, **extra: Any) -> None:
    row = {"pid": pid, "sessionId": sid, "cwd": "/work/app", "name": f"s-{sid}", "status": status, **extra}
    (directory / f"{pid}.json").write_text(json.dumps(row), encoding="utf-8", newline="")


def adapter(live_dir: Path, **parts: Any) -> ClaudeCode:
    async def nothing(*args: Any, **kwargs: Any) -> None:
        return None

    defaults: dict[str, Any] = {
        "live_dir": live_dir,
        "start_background": nothing,
        "stop_background": nothing,
        "stop_window": lambda pid: None,
        "deliver": nothing,
        "read_transcript": lambda sid, folder: [],
    }
    return ClaudeCode(**(defaults | parts))


def said(role: str, content: Any) -> SimpleNamespace:
    return SimpleNamespace(type=role, message={"role": role, "content": content})


def test_claude_code_meets_the_contract(tmp_path):
    assert isinstance(adapter(tmp_path), base.Adapter)


def test_a_running_claude_session_is_listed_in_the_contracts_words(tmp_path, monkeypatch):
    monkeypatch.setattr("claude_voice.procs.alive", lambda pid: True)
    live_row(tmp_path, 101, "a", "busy", startedAt=1_700_000_000_000)
    live_row(tmp_path, 102, "b", "waiting")
    live_row(tmp_path, 103, "c", "idle")

    found = sorted(adapter(tmp_path).list(), key=lambda s: s.id)

    assert found[0] == base.Session(
        harness="claude", id="a", name="s-a", folder="/work/app", state="working", started=1_700_000_000.0, pid=101
    )
    assert [(s.id, s.state, s.started) for s in found[1:]] == [("b", "waiting", None), ("c", "idle", None)]


def test_a_claude_session_whose_process_has_ended_is_not_listed_or_alive(tmp_path, monkeypatch):
    monkeypatch.setattr("claude_voice.procs.alive", lambda pid: pid == 101)
    live_row(tmp_path, 101, "a", "busy")
    live_row(tmp_path, 102, "gone", "busy")
    claude = adapter(tmp_path)

    assert [s.id for s in claude.list()] == ["a"]
    assert claude.alive("a") is True
    assert claude.alive("gone") is False


def test_a_claude_transcript_is_read_as_turns_after_a_mark(tmp_path, monkeypatch):
    monkeypatch.setattr("claude_voice.procs.alive", lambda pid: True)
    live_row(tmp_path, 101, "a", "idle")
    asked: list[tuple[str, str | None]] = []
    entries = [
        said("user", "Fix the test"),
        said("assistant", [{"type": "text", "text": "Looking."}, {"type": "tool_use", "name": "Bash"}]),
        said("assistant", [{"type": "text", "text": "Fixed."}]),
    ]

    def transcript(sid: str, folder: str | None) -> list[Any]:
        asked.append((sid, folder))
        return entries

    claude = adapter(tmp_path, read_transcript=transcript)

    assert claude.read("a") == [
        base.Turn(role="user", text="Fix the test", mark="0"),
        base.Turn(role="assistant", text="Looking.", mark="1"),
        base.Turn(role="assistant", text="Fixed.", mark="2"),
    ]
    assert [t.text for t in claude.read("a", since="1")] == ["Fixed."]
    assert asked[0] == ("a", "/work/app")


async def test_sending_and_starting_go_through_the_parts_claude_code_is_given(tmp_path):
    calls: list[tuple[Any, ...]] = []

    async def deliver(name: str, text: str) -> dict[str, Any]:
        calls.append(("send", name, text))
        return {"sent": True}

    async def start_background(folder: str, name: str, **how: Any) -> None:
        calls.append(("start", folder, name, how))

    claude = adapter(tmp_path, deliver=deliver, start_background=start_background)

    assert await claude.send("app-fix", "hello") == {"sent": True}
    await claude.start("/work/app", "app-fix", model="m")
    assert calls == [("send", "app-fix", "hello"), ("start", "/work/app", "app-fix", {"model": "m"})]


@pytest.mark.parametrize(
    ("session", "expected"),
    [
        ({"kind": "bg", "sessionId": "a", "pid": 7}, [("background", "a")]),
        ({"kind": "interactive", "pid": 7}, [("window", 7)]),
    ],
)
async def test_stopping_ends_a_background_session_or_a_window_by_its_process(tmp_path, session, expected):
    calls: list[tuple[str, Any]] = []

    async def stop_background(sid: str) -> None:
        calls.append(("background", sid))

    claude = adapter(tmp_path, stop_background=stop_background, stop_window=lambda pid: calls.append(("window", pid)))

    await claude.stop(session)

    assert calls == expected
